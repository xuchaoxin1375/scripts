"""spaceship_api 的行为测试(全部离线,不发起真实网络请求)。

运行:
    python -m pytest tests/test_spaceship_api.py -q
或:
    python -m unittest discover -s tests -v
"""

from __future__ import annotations

import contextlib
import csv
import io
import json
import logging
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections import Counter
from datetime import UTC, datetime
from typing import ClassVar
from unittest import mock

import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import spaceship_api as ss

# ---------------------------------------------------------------- 测试替身


class FakeResponse:
    def __init__(self, status: int = 200, payload=None, headers=None, text=None):
        self.status_code = status
        self._payload = payload
        self.headers = dict(headers or {})
        if text is not None:
            self.text = text
            self.content = text.encode("utf-8")
        elif payload is None:
            self.text = ""
            self.content = b""
        else:
            self.text = json.dumps(payload)
            self.content = self.text.encode("utf-8")
            self.headers.setdefault("Content-Type", "application/json")

    def json(self):
        if self._payload is not None:
            return self._payload
        if not self.text:
            raise ValueError("empty body")
        return json.loads(self.text)


class FakeSession:
    """按 router(method, url, kwargs) 返回响应;记录所有调用。"""

    def __init__(self, router):
        self.router = router
        self.calls: list[tuple[str, str, dict]] = []
        self.headers: dict[str, str] = {}

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        result = self.router(method, url, kwargs)
        if isinstance(result, Exception):
            raise result
        return result

    def mount(self, *_args, **_kwargs):
        return None

    def close(self):
        return None


def _ok(payload=None, **headers):
    return FakeResponse(200, payload, headers=headers)


def _client(router, **kwargs):
    """构造注入了 FakeSession 的客户端。"""
    return ss.APIClient(
        "key-1234", "secret-5678", account="acct-a",
        session=FakeSession(router), **kwargs,
    )


# ---------------------------------------------------------------- 基础契约


class TestModuleContract(unittest.TestCase):
    def test_import_has_no_side_effects_on_stdout(self):
        """导入模块不应往 stdout 打印任何东西(旧版会打印版本号)。"""
        proc = subprocess.run(
            [sys.executable, "-c", "import spaceship_api"],
            cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "")

    def test_backward_compatible_names_exist(self):
        """domain_fix / update_nameservers 依赖的符号必须仍在。"""
        for name in (
            "APIClient", "get_auth", "filter_domains_by_status", "filter_out_expired",
            "export_domains_to_csv", "DEPLOY_CONFIGS", "DEFAULT_CONFIG_PATH", "TIMEOUT",
        ):
            self.assertTrue(hasattr(ss, name), f"缺少符号 {name}")

    def test_apiclient_old_positional_signature(self):
        client = ss.APIClient("k" * 20, "s" * 64, auth={"account": "x", "accounts": []})
        self.assertEqual(client.api_key, "k" * 20)
        self.assertEqual(client.api_secret, "s" * 64)


# ---------------------------------------------------------------- 请求层


class TestRequestLayer(unittest.TestCase):
    def test_204_returns_none(self):
        client = _client(lambda m, u, k: FakeResponse(204))
        self.assertIsNone(client._request("DELETE", "/domains/x.com"))

    def test_json_and_text_decoding(self):
        client = _client(lambda m, u, k: FakeResponse(200, {"a": 1}))
        self.assertEqual(client._request("GET", "/x"), {"a": 1})

        client = _client(lambda m, u, k: FakeResponse(200, text="plain", headers={}))
        self.assertEqual(client._request("GET", "/x"), "plain")

    def test_error_mapping(self):
        cases = {
            401: ss.SpaceshipAuthError,
            403: ss.SpaceshipForbiddenError,
            404: ss.SpaceshipNotFoundError,
            429: ss.SpaceshipRateLimitError,
            500: ss.SpaceshipAPIError,
            422: ss.SpaceshipAPIError,
        }
        for status, expected in cases.items():
            with self.subTest(status=status):
                client = _client(
                    lambda m, u, k, s=status: FakeResponse(
                        s, {"detail": "boom"}, headers={"spaceship-request-id": "rid-1"}
                    ),
                    max_retries=0,
                )
                with self.assertRaises(expected) as ctx:
                    client._request("GET", "/x")
                self.assertEqual(ctx.exception.status_code, status)
                self.assertIn("boom", str(ctx.exception))
                self.assertEqual(ctx.exception.request_id, "rid-1")

    def test_retry_429_then_success_honours_retry_after(self):
        responses = [FakeResponse(429, {"detail": "slow"}, headers={"Retry-After": "2"}),
                     _ok({"ok": True})]
        client = _client(lambda m, u, k: responses.pop(0), max_retries=2)
        with mock.patch.object(ss.time, "sleep") as sleeper:
            self.assertEqual(client._request("GET", "/x"), {"ok": True})
        sleeper.assert_called_once_with(2.0)

    def test_post_is_never_retried(self):
        session = FakeSession(lambda m, u, k: FakeResponse(503, {"detail": "down"}))
        client = ss.APIClient("k" * 8, "s" * 8, session=session, max_retries=3)
        with self.assertRaises(ss.SpaceshipAPIError):
            client._request("POST", "/domains/x.com", json={"a": 1})
        self.assertEqual(len(session.calls), 1)

    def test_connection_error_becomes_typed_error(self):
        client = _client(lambda m, u, k: requests.ConnectionError("no route"), max_retries=0)
        with self.assertRaises(ss.SpaceshipConnectionError):
            client._request("GET", "/x")

    def test_missing_credentials_raises_auth_error(self):
        client = ss.APIClient(session=FakeSession(lambda m, u, k: _ok()))
        with self.assertRaises(ss.SpaceshipAuthError):
            client._request("GET", "/x")

    def test_headers_are_read_live_from_instance(self):
        """兼容 domain_fix 直接改写 client.api_key 的用法。"""
        session = FakeSession(lambda m, u, k: _ok({}))
        client = ss.APIClient("old", "old", session=session)
        client.api_key, client.api_secret = "new-key", "new-secret"
        client._request("GET", "/x")
        sent = session.calls[0][2]["headers"]
        self.assertEqual(sent["X-API-Key"], "new-key")
        self.assertEqual(sent["X-API-Secret"], "new-secret")


# ---------------------------------------------------------------- 分页


class TestPagination(unittest.TestCase):
    def _router(self, total=150):
        names = [{"name": f"d{i}.com"} for i in range(total)]

        def router(method, url, kwargs):
            skip = kwargs["params"]["skip"]
            take = kwargs["params"]["take"]
            return _ok({"items": names[skip:skip + take], "total": total})

        return router

    def test_fetch_all_pages(self):
        client = _client(self._router())
        result = client.list_domains(take=0)
        self.assertEqual(len(result["items"]), 150)
        self.assertEqual(result["accountTotal"], 150)

    def test_take_limits_result(self):
        client = _client(self._router())
        self.assertEqual(len(client.list_domains(take=7)["items"]), 7)

    def test_skip_is_applied_once(self):
        """旧实现会 skip 两次,导致漏数据。"""
        client = _client(self._router())
        result = client.list_domains(take=0, skip=120)
        self.assertEqual(len(result["items"]), 30)
        self.assertEqual(result["items"][0]["name"], "d120.com")

    def test_names_only(self):
        client = _client(self._router(total=3))
        self.assertEqual(client.list_domains_names_only(take=0), ["d0.com", "d1.com", "d2.com"])

    def test_stops_when_short_page(self):
        session = FakeSession(lambda m, u, k: _ok({"items": [{"name": "a.com"}]}))
        client = ss.APIClient("k", "s", session=session)
        client.list_domains(take=0)
        self.assertEqual(len(session.calls), 1)

    def test_progress_callback_reports_each_page(self):
        client = _client(self._router(total=150))
        seen: list[tuple[int, int, int | None]] = []
        client.list_domains(
            take=0,
            progress=lambda pages, fetched, total: seen.append(
                (pages, fetched, total)
            ),
        )
        self.assertEqual(seen, [(1, 100, 150), (2, 150, 150)])

    def test_full_pagination_uses_stable_name_order(self):
        domains = [
            {"name": "b.com", "expirationDate": "2027-01-02T00:00:00Z"},
            {"name": "a.com", "expirationDate": "2027-01-01T00:00:00Z"},
            {"name": "c.com", "expirationDate": "2027-01-01T00:00:00Z"},
        ]
        calls: list[dict] = []

        def router(method, url, kwargs):
            calls.append(dict(kwargs["params"]))
            skip = kwargs["params"]["skip"]
            take = kwargs["params"]["take"]
            ordered = sorted(domains, key=lambda item: item["name"])
            return _ok({"items": ordered[skip:skip + take], "total": len(ordered)})

        client = _client(router)
        result = client.list_domains(take=0, order_by="expirationDate")
        self.assertTrue(calls)
        self.assertTrue(all(call["orderBy"] == "name" for call in calls))
        self.assertEqual(
            [item["name"] for item in result["items"]],
            ["a.com", "c.com", "b.com"],
        )

    def test_single_page_uses_requested_order(self):
        calls: list[dict] = []

        def router(method, url, kwargs):
            calls.append(dict(kwargs["params"]))
            return _ok({"items": [{"name": "a.com"}], "total": 1})

        client = _client(router)
        client.list_domains(take=3, order_by="expirationDate")
        self.assertEqual(calls[0]["orderBy"], "expirationDate")


# ---------------------------------------------------------------- 健康检查


class TestAccountHealth(unittest.TestCase):
    def test_healthy(self):
        client = _client(lambda m, u, k: _ok({"items": [], "total": 0}))
        health = client.check_account_health()
        self.assertIs(health.status, ss.HealthStatus.HEALTHY)
        self.assertTrue(health.usable)
        self.assertEqual(health.http_status, 200)

    def test_invalid_credentials(self):
        client = _client(lambda m, u, k: FakeResponse(401, {"detail": "bad key"}), max_retries=0)
        health = client.check_account_health()
        self.assertIs(health.status, ss.HealthStatus.INVALID_CREDENTIALS)
        self.assertFalse(health.usable)

    def test_forbidden_but_authorized_means_scope_problem(self):
        """403 + 探测域名返回 404 => 鉴权通过,只是 scope 不足。"""

        def router(method, url, kwargs):
            if url.endswith("/domains"):
                return FakeResponse(403, {"detail": "forbidden"})
            return FakeResponse(404, {"detail": "not found"})

        health = _client(router, max_retries=0).check_account_health()
        self.assertIs(health.status, ss.HealthStatus.FORBIDDEN)
        self.assertIn("scope", health.detail)

    def test_forbidden_everywhere_means_suspected_ban(self):
        client = _client(lambda m, u, k: FakeResponse(403, {"detail": "blocked"}), max_retries=0)
        health = client.check_account_health()
        self.assertIs(health.status, ss.HealthStatus.SUSPECTED_BANNED)
        self.assertFalse(health.usable)

    def test_rate_limited_is_still_usable(self):
        client = _client(
            lambda m, u, k: FakeResponse(429, {"detail": "slow"}, headers={"Retry-After": "30"}),
            max_retries=0,
        )
        health = client.check_account_health()
        self.assertIs(health.status, ss.HealthStatus.RATE_LIMITED)
        self.assertTrue(health.usable)
        self.assertIn("30", health.detail)

    def test_unreachable(self):
        client = _client(lambda m, u, k: requests.Timeout("timed out"), max_retries=0)
        health = client.check_account_health()
        self.assertIs(health.status, ss.HealthStatus.UNREACHABLE)
        self.assertIn("代理", health.detail)

    def test_deep_all_suspended_is_suspected_ban(self):
        def router(method, url, kwargs):
            params = kwargs.get("params") or {}
            if params.get("take") == 1:
                return _ok({"items": [{"name": "a.com"}], "total": 2})
            return _ok({
                "items": [
                    {"name": "a.com", "suspensions": [{"reasonCode": "abuse"}]},
                    {"name": "b.com", "suspensions": [{"reasonCode": "abuse"}]},
                ],
                "total": 2,
            })

        health = _client(router).check_account_health(deep=True)
        self.assertIs(health.status, ss.HealthStatus.SUSPECTED_BANNED)
        self.assertEqual(health.suspended_count, 2)
        self.assertEqual(health.suspension_reasons, {"abuse": 2})

    def test_deep_partial_suspended_is_degraded(self):
        def router(method, url, kwargs):
            params = kwargs.get("params") or {}
            if params.get("take") == 1:
                return _ok({"items": [{"name": "a.com"}], "total": 3})
            return _ok({
                "items": [
                    {"name": "a.com", "suspensions": [{"reasonCode": "raaVerification"}]},
                    {"name": "b.com"},
                    {"name": "c.com"},
                ],
                "total": 3,
            })

        health = _client(router).check_account_health(deep=True)
        self.assertIs(health.status, ss.HealthStatus.DEGRADED)
        self.assertEqual(health.suspended_count, 1)
        self.assertTrue(health.usable)

    def test_all_accounts_health(self):
        auth = {
            "account": "a",
            "accounts": [
                {"account": "a", "api_key": "k1", "api_secret": "s1"},
                {"account": "b", "api_key": "k2", "api_secret": "s2"},
            ],
        }

        def router(method, url, kwargs):
            key = kwargs["headers"]["X-API-Key"]
            if key == "k1":
                return _ok({"items": [], "total": 0})
            return FakeResponse(401, {"detail": "bad"})

        client = ss.APIClient("k1", "s1", account="a", auth=auth)
        client._session = FakeSession(router)
        client._owns_session = False

        original = ss.APIClient._build_session
        ss.APIClient._build_session = lambda self: FakeSession(router)  # type: ignore[assignment]
        try:
            results = client.check_all_accounts_health()
        finally:
            ss.APIClient._build_session = original  # type: ignore[assignment]

        self.assertEqual([r.account for r in results], ["a", "b"])
        self.assertIs(results[0].status, ss.HealthStatus.HEALTHY)
        self.assertIs(results[1].status, ss.HealthStatus.INVALID_CREDENTIALS)


# ---------------------------------------------------------------- 配置解析


class TestConfig(unittest.TestCase):
    def _write(self, payload) -> str:
        fd, path = tempfile.mkstemp(suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False)
        self.addCleanup(os.unlink, path)
        return path

    def test_missing_file_raises_config_error(self):
        with self.assertRaises(ss.ConfigError) as ctx:
            ss.get_auth(os.path.join(tempfile.gettempdir(), "definitely-missing-xyz.json"))
        self.assertIsInstance(ctx.exception, ValueError)  # domain_fix 依赖

    def test_precedence_cli_over_env_over_account(self):
        path = self._write({
            "account": "a",
            "accounts": [
                {"account": "a", "api_key": "ka", "api_secret": "sa"},
                {"account": "b", "api_key": "kb", "api_secret": "sb"},
            ],
        })
        args = mock.Mock(account="", api_key="", api_secret="", list_accounts=False)

        auth = ss.get_auth(path, args)
        self.assertEqual((auth["api_key"], auth["api_secret"]), ("ka", "sa"))

        args.account = "b"
        auth = ss.get_auth(path, args)
        self.assertEqual((auth["api_key"], auth["api_secret"], auth["account"]), ("kb", "sb", "b"))

        with mock.patch.dict(os.environ, {"SP_KEY": "ek", "SP_SECRET": "es"}):
            auth = ss.get_auth(path, args)
            self.assertEqual((auth["api_key"], auth["api_secret"]), ("ek", "es"))

            args.api_key, args.api_secret = "ck", "cs"
            auth = ss.get_auth(path, args)
            self.assertEqual((auth["api_key"], auth["api_secret"]), ("ck", "cs"))

    def test_unknown_account_without_tty_raises(self):
        path = self._write({"accounts": [{"account": "a", "api_key": "k", "api_secret": "s"}]})
        args = mock.Mock(account="nope", api_key="", api_secret="", list_accounts=False)
        with (
            mock.patch.object(sys.stdin, "isatty", return_value=False),
            self.assertRaises(ss.ConfigError),
        ):
            ss.get_auth(path, args)

    def test_legacy_account_formats_normalized(self):
        cases = [
            [{"account": "a", "api_key": "k", "api_secret": "s"}],
            {"a": {"api_key": "k", "api_secret": "s"}},
            [{"a": {"api_key": "k", "api_secret": "s"}}],
            {"a": ["k", "s"]},
        ]
        for raw in cases:
            with self.subTest(raw=raw):
                self.assertEqual(
                    ss._normalize_accounts(raw),
                    [{"account": "a", "api_key": "k", "api_secret": "s"}],
                )

    def test_default_config_prefers_csv(self):
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = os.path.join(tmp, "spaceship_config.csv")
            json_path = os.path.join(tmp, "spaceship_config.json")
            for path in (csv_path, json_path):
                with open(path, "w", encoding="utf-8") as handle:
                    handle.write("")
            with mock.patch.object(ss, "DEPLOY_CONFIGS", tmp):
                self.assertEqual(ss.resolve_default_config_path(), csv_path)

    def test_config_accepts_gbk_csv_and_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = os.path.join(tmp, "spaceship_config.csv")
            with open(csv_path, "wb") as handle:
                handle.write(
                    (
                        "account,api_key,api_secret\n"
                        "账号1,key-1,secret-1\n"
                    ).encode("gbk")
                )
            csv_config = ss.load_config(csv_path)
            self.assertEqual(csv_config["account"], "账号1")
            self.assertEqual(csv_config["api_key"], "key-1")

            json_path = os.path.join(tmp, "spaceship_config.json")
            with open(json_path, "wb") as handle:
                handle.write(
                    json.dumps(
                        {
                            "account": "账号2",
                            "api_key": "key-2",
                            "api_secret": "secret-2",
                        },
                        ensure_ascii=False,
                    ).encode("gbk")
                )
            json_config = ss.load_config(json_path)
            self.assertEqual(json_config["account"], "账号2")
            self.assertEqual(json_config["api_secret"], "secret-2")

    def test_default_config_falls_back_to_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            json_path = os.path.join(tmp, "spaceship_config.json")
            with open(json_path, "w", encoding="utf-8") as handle:
                handle.write("")
            with mock.patch.object(ss, "DEPLOY_CONFIGS", tmp):
                self.assertEqual(ss.resolve_default_config_path(), json_path)

    def test_default_config_uses_domain_accounts_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            fallback_dir = os.path.join(tmp, "domain_accounts")
            os.makedirs(fallback_dir)
            fallback = os.path.join(fallback_dir, "spaceship.csv")
            with open(fallback, "w", encoding="utf-8") as handle:
                handle.write("")
            with mock.patch.object(ss, "DEPLOY_CONFIGS", tmp):
                self.assertEqual(ss.resolve_default_config_path(), fallback)

    def test_default_config_returns_csv_when_missing(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(ss, "DEPLOY_CONFIGS", tmp),
        ):
            self.assertEqual(
                ss.resolve_default_config_path(),
                os.path.join(tmp, "spaceship_config.csv"),
            )

    def test_parser_uses_resolved_default_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = os.path.join(tmp, "spaceship_config.csv")
            with open(csv_path, "w", encoding="utf-8") as handle:
                handle.write("")
            with mock.patch.object(ss, "DEPLOY_CONFIGS", tmp):
                args = ss.build_parser().parse_args(["list-domains"])
            self.assertEqual(args.config, csv_path)

    def _write_csv(self, content: str, suffix: str = ".csv") -> str:
        fd, path = tempfile.mkstemp(suffix=suffix)
        with os.fdopen(fd, "w", encoding="utf-8-sig", newline="") as handle:
            handle.write(content)
        self.addCleanup(os.unlink, path)
        return path

    def _write_xlsx(self, rows) -> str:
        try:
            from openpyxl import Workbook
        except ImportError:  # pragma: no cover - 环境问题
            self.skipTest("openpyxl 未安装")
        fd, path = tempfile.mkstemp(suffix=".xlsx")
        os.close(fd)
        workbook = Workbook()
        sheet = workbook.active
        for row in rows:
            sheet.append(list(row))
        workbook.save(path)
        workbook.close()
        self.addCleanup(os.unlink, path)
        return path

    def test_csv_config_first_row_is_default(self):
        path = self._write_csv(
            "account,api_key,api_secret\n"
            "a,ka,sa\n"
            "b,kb,sb\n"
        )
        auth = ss.get_auth(path)
        self.assertEqual(
            (auth["account"], auth["api_key"], auth["api_secret"]), ("a", "ka", "sa")
        )
        self.assertEqual([item["account"] for item in auth["accounts"]], ["a", "b"])

    def test_csv_config_account_selection_and_list(self):
        path = self._write_csv(
            "account,api_key,api_secret\n"
            "a,ka,sa\n"
            "b,kb,sb\n"
        )
        args = mock.Mock(account="b", api_key="", api_secret="", list_accounts=False)
        auth = ss.get_auth(path, args)
        self.assertEqual(
            (auth["account"], auth["api_key"], auth["api_secret"]), ("b", "kb", "sb")
        )
        args.list_accounts = True
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            ss.get_auth(path, args)
        self.assertIn("a", out.getvalue())
        self.assertIn("b", out.getvalue())

    def test_csv_config_header_normalization_and_blank_rows(self):
        path = self._write_csv(
            "Account,API Key,API Secret\n"
            "\n"
            ",,\n"
            "  a  ,  ka  ,  sa  \n"
        )
        auth = ss.get_auth(path)
        self.assertEqual(
            (auth["account"], auth["api_key"], auth["api_secret"]), ("a", "ka", "sa")
        )

    def test_csv_config_ignores_extra_columns(self):
        path = self._write_csv(
            "account,api_key,api_secret,take,skip,order_by\n"
            "a,ka,sa,100,0,expirationDate\n"
        )
        auth = ss.get_auth(path)
        self.assertNotIn("take", auth)
        self.assertNotIn("skip", auth)
        self.assertNotIn("order_by", auth)

    def test_csv_config_missing_columns_raises(self):
        path = self._write_csv("account,api_key\na,ka\n")
        with self.assertRaises(ss.ConfigError) as ctx:
            ss.get_auth(path)
        self.assertIn("api_secret", str(ctx.exception))

    def test_csv_config_missing_secret_raises(self):
        path = self._write_csv("account,api_key,api_secret\na,ka,\n")
        with self.assertRaises(ss.ConfigError) as ctx:
            ss.get_auth(path)
        self.assertIn("api_secret", str(ctx.exception))

    def test_csv_config_duplicate_account_last_wins(self):
        path = self._write_csv(
            "account,api_key,api_secret\n"
            "a,ka,sa\n"
            "a,kb,sb\n"
        )
        auth = ss.get_auth(path)
        self.assertEqual(len(auth["accounts"]), 1)
        self.assertEqual(auth["api_key"], "kb")

    def test_xlsx_config_uses_first_sheet(self):
        try:
            from openpyxl import Workbook
        except ImportError:  # pragma: no cover - 环境问题
            self.skipTest("openpyxl 未安装")
        fd, path = tempfile.mkstemp(suffix=".xlsx")
        os.close(fd)
        self.addCleanup(os.unlink, path)
        workbook = Workbook()
        first = workbook.active
        first.append(["account", "api_key", "api_secret"])
        first.append(["first", "k1", "s1"])
        second = workbook.create_sheet("second")
        second.append(["account", "api_key", "api_secret"])
        second.append(["second", "k2", "s2"])
        workbook.save(path)
        workbook.close()

        auth = ss.get_auth(path)
        self.assertEqual(
            (auth["account"], auth["api_key"], auth["api_secret"]), ("first", "k1", "s1")
        )
        self.assertEqual([item["account"] for item in auth["accounts"]], ["first"])

    def test_unknown_extension_json_is_detected(self):
        fd, path = tempfile.mkstemp(suffix=".conf")
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(
                {
                    "account": "a",
                    "accounts": [
                        {"account": "a", "api_key": "ka", "api_secret": "sa"}
                    ],
                },
                handle,
            )
        self.addCleanup(os.unlink, path)
        auth = ss.get_auth(path)
        self.assertEqual((auth["account"], auth["api_key"]), ("a", "ka"))

    def test_unknown_extension_csv_is_detected(self):
        path = self._write_csv(
            "account,api_key,api_secret\na,ka,sa\n", suffix=".conf"
        )
        auth = ss.get_auth(path)
        self.assertEqual((auth["account"], auth["api_key"]), ("a", "ka"))

    def test_xls_config_rejected_with_hint(self):
        fd, path = tempfile.mkstemp(suffix=".xls")
        os.close(fd)
        self.addCleanup(os.unlink, path)
        with self.assertRaises(ss.ConfigError) as ctx:
            ss.get_auth(path)
        self.assertIn(".xlsx", str(ctx.exception))

    def test_list_accounts_exits_cleanly(self):
        path = self._write({"accounts": [{"account": "a", "api_key": "k", "api_secret": "s"}]})
        args = mock.Mock(account="", api_key="", api_secret="", list_accounts=True)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            ss.get_auth(path, args)
        self.assertIn("a", out.getvalue())


# ---------------------------------------------------------------- 域名操作


class TestDomainOps(unittest.TestCase):
    def test_update_nameservers_does_not_mutate_self(self):
        """旧实现会改写 self.api_key,并发时串号。"""
        auth = {
            "account": "a",
            "accounts": [
                {"account": "a", "api_key": "ka", "api_secret": "sa"},
                {"account": "b", "api_key": "kb", "api_secret": "sb"},
            ],
        }

        def router(method, url, kwargs):
            key = kwargs["headers"]["X-API-Key"]
            if method == "GET" and url.endswith("/domains/example.com"):
                return _ok({"name": "example.com"}) if key == "kb" else FakeResponse(404, {})
            if method == "PUT" and url.endswith("/nameservers"):
                return _ok({"provider": "custom", "by": key})
            return FakeResponse(404, {})

        client = ss.APIClient("ka", "sa", account="a", auth=auth)
        original = ss.APIClient._build_session
        ss.APIClient._build_session = lambda self: FakeSession(router)  # type: ignore[assignment]
        try:
            client._session = FakeSession(router)
            result = client.update_nameservers(
                "example.com", "custom", ["ns1.x.com", "ns2.x.com"], auth=auth
            )
        finally:
            ss.APIClient._build_session = original  # type: ignore[assignment]

        self.assertEqual(result["by"], "kb")  # 用了归属账号 b 的凭证
        self.assertEqual(client.api_key, "ka")  # 自身凭证未被改写
        self.assertEqual(client.account, "a")

    def test_update_nameservers_known_account_skips_owner_scan(self):
        auth = {
            "account": "a",
            "accounts": [
                {"account": "a", "api_key": "ka", "api_secret": "sa"},
                {"account": "b", "api_key": "kb", "api_secret": "sb"},
            ],
        }
        client = ss.APIClient("ka", "sa", account="a", auth=auth)
        with (
            mock.patch.object(
                client,
                "get_domain_from_all_accounts",
                side_effect=AssertionError("不应再次扫描归属"),
            ) as scan,
            mock.patch.object(ss.APIClient, "_request", autospec=True) as request,
        ):
            request.return_value = {"ok": True}
            result = client.update_nameservers(
                "example.com",
                "custom",
                ["ns1.x.com", "ns2.x.com"],
                account="b",
            )
        self.assertEqual(result, {"ok": True})
        scan.assert_not_called()
        request.assert_called_once()
        target, method, url = request.call_args.args[:3]
        self.assertEqual(method, "PUT")
        self.assertTrue(url.endswith("/domains/example.com/nameservers"))
        self.assertEqual(target.account, "b")
        self.assertEqual(target.api_key, "kb")

    def test_update_nameservers_requires_two_hosts(self):
        client = _client(lambda m, u, k: _ok({"name": "x.com"}))
        with self.assertRaises(ValueError):
            client.update_nameservers("x.com", "custom", ["only-one.com"])

    def test_update_nameservers_unknown_domain_raises(self):
        client = _client(lambda m, u, k: FakeResponse(404, {}), max_retries=0)
        client.auth = {}
        with self.assertRaises(ss.DomainNotFoundError):
            client.update_nameservers("nope.com", "basic")

    def test_update_nameservers_propagates_auth_error_from_owner_scan(self):
        auth = {
            "account": "a",
            "accounts": [{"account": "a", "api_key": "ka", "api_secret": "sa"}],
        }
        router = lambda m, u, k: FakeResponse(401, {"detail": "bad key"})
        client = ss.APIClient(
            "ka", "sa", account="a", auth=auth,
            session=FakeSession(router), max_retries=0,
        )
        with self.assertRaises(ss.SpaceshipAuthError) as ctx:
            client.update_nameservers("nope.com", "basic")
        self.assertIn("无法确认域名 nope.com 的归属", str(ctx.exception))

    def test_get_domain_returns_none_on_404(self):
        client = _client(lambda m, u, k: FakeResponse(404, {}), max_retries=0)
        self.assertIsNone(client.get_domain("nope.com"))

    def test_get_domain_propagates_auth_error(self):
        client = _client(lambda m, u, k: FakeResponse(401, {}), max_retries=0)
        with self.assertRaises(ss.SpaceshipAuthError):
            client.get_domain("x.com")

    def test_get_nameservers_returns_nameservers_object(self):
        payload = {"name": "x.com", "nameservers": {"provider": "basic", "hosts": ["a", "b"]}}
        client = _client(lambda m, u, k: _ok(payload))
        self.assertEqual(client.get_nameservers("x.com")["provider"], "basic")

    def test_save_contact_maps_to_camel_case(self):
        session = FakeSession(lambda m, u, k: _ok({"ok": True}))
        client = ss.APIClient("k", "s", session=session)
        client.save_contact(first_name="三", last_name="张", email="a@b.c",
                            state_province="GD", account="ignored", command="save-contact")
        body = session.calls[0][2]["json"]
        self.assertEqual(body["firstName"], "三")
        self.assertEqual(body["stateProvince"], "GD")
        self.assertNotIn("account", body)
        self.assertNotIn("command", body)


# ---------------------------------------------------------------- 转移码


class TestTransferCodes(unittest.TestCase):
    def test_lock_status_detection(self):
        self.assertEqual(
            ss.domain_transfer_lock_status(
                {"eppStatuses": ["clientTransferProhibited"]}
            ),
            "locked",
        )
        self.assertEqual(
            ss.domain_transfer_lock_status({"eppStatuses": ["clientHold"]}),
            "unlocked",
        )
        self.assertEqual(ss.domain_transfer_lock_status({}), "unknown")
        self.assertEqual(ss.domain_transfer_lock_status(None), "unknown")

    def test_get_transfer_auth_code_endpoint(self):
        session = FakeSession(
            lambda m, u, k: _ok({"authCode": "CODE-1", "expires": "2030-01-01T00:00:00Z"})
        )
        client = ss.APIClient("k", "s", account="a", session=session)
        payload = client.get_transfer_auth_code("x.com")
        self.assertEqual(payload["authCode"], "CODE-1")
        self.assertEqual(payload["expires"], "2030-01-01T00:00:00Z")
        method, url, _kwargs = session.calls[0]
        self.assertEqual(method, "GET")
        self.assertTrue(url.endswith("/domains/x.com/transfer/auth-code"))

    def test_collect_fetches_code_then_unlocks(self):
        calls = []

        def router(method, url, kwargs):
            calls.append((method, url))
            if method == "GET" and url.endswith("/transfer/auth-code"):
                return _ok({"authCode": "CODE-1"})
            if method == "PUT" and url.endswith("/transfer/lock"):
                self.assertEqual(kwargs["json"], {"isLocked": False})
                return _ok({})
            return FakeResponse(404, {})

        client = _client(router)
        rows, fatal = client.collect_transfer_codes(
            [{"name": "a.com", "eppStatuses": ["clientTransferProhibited"]}],
            unlock=True,
        )
        self.assertEqual(fatal, "")
        self.assertEqual(rows[0]["status"], "ok")
        self.assertEqual(rows[0]["authCode"], "CODE-1")
        self.assertEqual(rows[0]["lockStatusBefore"], "locked")
        self.assertEqual(rows[0]["unlockResult"], "unlocked")
        self.assertEqual(rows[0]["lockStatusAfter"], "unlocked")
        self.assertEqual([method for method, _url in calls], ["GET", "PUT"])

    def test_collect_read_only_does_not_touch_lock(self):
        calls = []

        def router(method, url, kwargs):
            calls.append(method)
            if method == "GET" and url.endswith("/transfer/auth-code"):
                return _ok({"authCode": "CODE-1"})
            return FakeResponse(404, {})

        client = _client(router)
        rows, fatal = client.collect_transfer_codes(
            [{"name": "a.com", "eppStatuses": ["clientTransferProhibited"]}],
            unlock=False,
        )
        self.assertEqual(fatal, "")
        self.assertEqual(rows[0]["status"], "ok")
        self.assertEqual(rows[0]["unlockResult"], "skipped")
        self.assertEqual(rows[0]["lockStatusAfter"], "locked")
        self.assertEqual(calls, ["GET"])

    def test_collect_does_not_unlock_when_code_fails(self):
        calls = []

        def router(method, url, kwargs):
            calls.append(method)
            return FakeResponse(422, {"detail": "domain is expired"})

        rows, fatal = _client(router).collect_transfer_codes(
            [{"name": "expired.com", "eppStatuses": ["clientTransferProhibited"]}],
            unlock=True,
        )
        self.assertEqual(fatal, "")
        self.assertEqual(rows[0]["status"], "error")
        self.assertEqual(rows[0]["unlockResult"], "skipped")
        self.assertEqual(calls, ["GET"])

    def test_collect_deduplicates_domains_by_name(self):
        calls = []

        def router(method, url, kwargs):
            calls.append(url)
            if method == "GET" and url.endswith("/transfer/auth-code"):
                return _ok({"authCode": "CODE-1"})
            return FakeResponse(404, {})

        rows, fatal = _client(router).collect_transfer_codes(
            [{"name": "x.com"}, {"name": "X.COM"}, {"name": "y.com"}],
            unlock=False,
        )
        self.assertEqual(fatal, "")
        self.assertEqual([row["name"] for row in rows], ["x.com", "y.com"])
        self.assertEqual(len(calls), 2)

    def test_collect_aborts_account_on_fatal_error(self):
        calls = []

        def router(method, url, kwargs):
            calls.append(method)
            return FakeResponse(403, {"detail": "scope missing"})

        rows, fatal = _client(router).collect_transfer_codes(
            [{"name": "a.com"}, {"name": "b.com"}], unlock=True
        )
        self.assertTrue(fatal)
        self.assertEqual(rows[0]["status"], "error")
        self.assertEqual(rows[1]["status"], "skipped")
        self.assertIn("账号级失败", rows[1]["error"])
        self.assertEqual(calls, ["GET"])

    def test_progress_logs_periodically(self):
        clock = iter([100.0, 106.0, 106.0, 106.0])
        with (
            mock.patch.object(ss.time, "monotonic", side_effect=lambda: next(clock)),
            self.assertLogs(ss.LOG, level=ss.NOTICE_LEVEL) as captured,
        ):
            progress = ss._TransferProgress(2)
            progress.advance("ok")
        self.assertTrue(any("进度 1/2" in line for line in captured.output))

    def test_eta_format(self):
        self.assertEqual(ss._format_eta(0), "00:00")
        self.assertEqual(ss._format_eta(65), "01:05")
        self.assertEqual(ss._format_eta(3661), "1:01:01")

    def test_export_transfer_codes_csv(self):
        tmpdir = tempfile.mkdtemp()
        try:
            path = os.path.join(tmpdir, "codes.csv")
            written, count = ss.export_transfer_codes_to_csv(
                [{"account": "a", "name": "x.com", "authCode": "SECRET", "status": "ok"}],
                path,
            )
            self.assertEqual(count, 1)
            with open(written, encoding="utf-8-sig") as fh:
                content = fh.read()
            self.assertIn("authCode", content)
            self.assertIn("SECRET", content)
        finally:
            import shutil

            shutil.rmtree(tmpdir, ignore_errors=True)


# ---------------------------------------------------------------- 过滤/导出


class TestFilterAndExport(unittest.TestCase):
    def test_status_filters(self):
        items = [
            {"name": "a.com", "suspensions": [{"reasonCode": "abuse"}]},
            {"name": "b.com", "suspensions": ""},
        ]
        self.assertEqual(len(ss.filter_domains_by_status(items, "all")), 2)
        self.assertEqual([d["name"] for d in ss.filter_domains_by_status(items, "normal")], ["b.com"])
        self.assertEqual([d["name"] for d in ss.filter_domains_by_status(items, "suspended")], ["a.com"])

    def test_invalid_status_raises(self):
        with self.assertRaises(ValueError):
            ss.filter_domains_by_status([], "bogus")

    def test_expiration_parsing(self):
        for text in ("2026-01-02T03:04:05Z", "2026-01-02T03:04:05.123Z",
                     "2026-01-02 03:04:05", "2026-01-02"):
            with self.subTest(text=text):
                self.assertIsNotNone(ss.parse_expiration_date(text))
        self.assertIsNone(ss.parse_expiration_date("not-a-date"))
        self.assertIsNone(ss.parse_expiration_date(None))

    def test_expired_filter_keeps_unparsable(self):
        items = [
            {"name": "old.com", "expirationDate": "2000-01-01T00:00:00Z"},
            {"name": "new.com", "expirationDate": "2999-01-01T00:00:00Z"},
            {"name": "weird.com", "expirationDate": "???"},
            {"name": "none.com"},
        ]
        kept, dropped = ss.filter_out_expired(items)
        self.assertEqual([d["name"] for d in dropped], ["old.com"])
        self.assertEqual(len(kept), 3)

    def test_csv_export_roundtrip(self):
        payload = {
            "account": "acct-a",
            "domains": {"items": [
                {
                    "name": "a.com",
                    "expirationDate": "2027-01-01T00:00:00Z",
                    "suspensions": [{"reasonCode": "abuse"}, {"reasonCode": "raaVerification"}],
                    "nameservers": {"provider": "custom", "hosts": ["ns1.x.com", "ns2.x.com"]},
                    "privacyProtection": {"level": "high"},
                }
            ]},
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "out.csv")
            _, count = ss.export_domains_to_csv(payload, path, fields=["account", "name", "suspensions", "nameservers"])
            self.assertEqual(count, 1)
            with open(path, encoding="utf-8-sig") as fh:
                rows = list(__import__("csv").DictReader(fh))
        self.assertEqual(rows[0]["account"], "acct-a")
        self.assertEqual(rows[0]["suspensions"], "abuse;raaVerification")
        self.assertEqual(rows[0]["nameservers"], "ns1.x.com;ns2.x.com")

    def test_health_csv_export(self):
        health = ss.AccountHealth(
            account="a", status=ss.HealthStatus.DEGRADED, domain_total=3,
            suspended_count=1, suspension_reasons={"abuse": 1}, checked_at="2026-01-01T00:00:00Z",
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "h.csv")
            _, count = ss.export_health_to_csv([health], path)
            self.assertEqual(count, 1)
            with open(path, encoding="utf-8-sig") as fh:
                rows = list(__import__("csv").DictReader(fh))
        self.assertEqual(rows[0]["status"], "degraded")
        self.assertEqual(rows[0]["suspensionReasons"], "abuse:1")


# ---------------------------------------------------------------- CLI 契约


class TestCliContract(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.config = os.path.join(self.tmpdir, "spaceship_config.json")
        with open(self.config, "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "account": "a",
                    "accounts": [{"account": "a", "api_key": "k", "api_secret": "s"}],
                },
                fh,
            )

    def tearDown(self):
        import shutil

        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _run(self, argv, router, config=None):
        config = config or self.config
        original = ss.APIClient._build_session
        ss.APIClient._build_session = lambda self: FakeSession(router)  # type: ignore[assignment]
        out, err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = ss.main(["--config", config, *argv])
        finally:
            ss.APIClient._build_session = original  # type: ignore[assignment]
        return code, out.getvalue(), err.getvalue()

    def test_stdout_is_pure_json(self):
        router = lambda m, u, k: _ok({"items": [{"name": "a.com"}], "total": 1})
        code, out, _err = self._run(["list-domains", "--names-only"], router)
        self.assertEqual(code, ss.EXIT_OK)
        self.assertEqual(out.strip(), "a.com")
        self.assertNotIn("正在", out)

    def test_json_output_parsable(self):
        router = lambda m, u, k: _ok({"items": [{"name": "a.com"}], "total": 1})
        code, out, _ = self._run(["list-domains"], router)
        self.assertEqual(code, ss.EXIT_OK)
        self.assertEqual(json.loads(out)["items"][0]["name"], "a.com")

    def test_csv_config_cli(self):
        config = os.path.join(self.tmpdir, "spaceship_config.csv")
        with open(config, "w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(["account", "api_key", "api_secret"])
            writer.writerow(["a", "k", "s"])
        router = lambda m, u, k: _ok({"items": [{"name": "a.com"}], "total": 1})
        code, out, err = self._run(
            ["list-domains", "--names-only"], router, config=config
        )
        self.assertEqual(code, ss.EXIT_OK, err)
        self.assertEqual(out.strip(), "a.com")

    def test_health_exit_code_on_bad_account(self):
        router = lambda m, u, k: FakeResponse(401, {"detail": "bad"})
        code, out, _ = self._run(["check-account-health", "--json"], router)
        self.assertEqual(code, ss.EXIT_ERROR)
        self.assertEqual(json.loads(out)[0]["status"], "invalid_credentials")

    def test_health_table_output(self):
        router = lambda m, u, k: _ok({"items": [], "total": 0})
        code, out, _ = self._run(["health"], router)
        self.assertEqual(code, ss.EXIT_OK)
        self.assertIn("ACCOUNT", out)
        self.assertIn("healthy", out)

    def test_missing_config_returns_config_exit(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = ss.main(["--config", os.path.join(self.tmpdir, "nope.json"), "list-domains"])
        self.assertEqual(code, ss.EXIT_CONFIG)
        self.assertIn("配置文件不存在", err.getvalue())

    def test_auth_error_maps_to_exit_code(self):
        router = lambda m, u, k: FakeResponse(401, {"detail": "nope"})
        code, _, _ = self._run(["get-domain", "--domain", "x.com"], router)
        self.assertEqual(code, ss.EXIT_AUTH)

    def test_not_found_maps_to_exit_code(self):
        router = lambda m, u, k: FakeResponse(404, {"detail": "nope"})
        code, _, _ = self._run(["get-domain", "--domain", "x.com"], router)
        self.assertEqual(code, ss.EXIT_NOT_FOUND)

    def test_get_domain_all_accounts(self):
        router = lambda m, u, k: _ok({"name": "x.com"})
        code, out, err = self._run(
            ["get-domain", "--all-accounts", "--domain", "x.com"], router
        )
        self.assertEqual(code, ss.EXIT_OK)
        self.assertEqual(json.loads(out)["domain_info"]["name"], "x.com")
        self.assertIn("命中域名 x.com", err)

    def _multi_account_config(self):
        config = os.path.join(self.tmpdir, "multi_accounts.json")
        with open(config, "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "account": "good1",
                    "accounts": [
                        {"account": "good1", "api_key": "k1", "api_secret": "s1"},
                        {"account": "bad", "api_key": "k2", "api_secret": "s2"},
                        {"account": "good2", "api_key": "k3", "api_secret": "s3"},
                    ],
                },
                fh,
            )
        return config

    def test_get_domain_all_accounts_auth_failure_is_not_masked(self):
        config = self._multi_account_config()

        def router(method, url, kwargs):
            key = kwargs["headers"]["X-API-Key"]
            if key == "k2":
                return FakeResponse(401, {"detail": "unauthorized"})
            return FakeResponse(404, {"detail": "not found"})

        code, out, err = self._run(
            ["get-domain", "--all-accounts", "--domain", "x.com"],
            router,
            config=config,
        )
        self.assertEqual(code, ss.EXIT_AUTH)
        self.assertEqual(out.strip(), "")
        self.assertIn("无法确认域名 x.com 的归属", err)
        self.assertIn("bad", err)
        self.assertIn("401", err)
        self.assertNotIn("不在任何已配置账号下", err)
        # 默认 INFO 就能看到逐账号搜索细节
        self.assertIn("账号 good1 中不存在域名 x.com", err)
        self.assertIn("账号 good2 中不存在域名 x.com", err)
        self.assertIn("账号 bad 探测 x.com 失败", err)

    def test_get_domain_all_accounts_network_failure_returns_unreachable(self):
        config = self._multi_account_config()

        def router(method, url, kwargs):
            key = kwargs["headers"]["X-API-Key"]
            if key == "k2":
                return requests.ConnectionError("boom")
            return FakeResponse(404, {"detail": "not found"})

        code, _, err = self._run(
            ["--retries", "0", "get-domain", "--all-accounts", "--domain", "x.com"],
            router,
            config=config,
        )
        self.assertEqual(code, ss.EXIT_UNREACHABLE)
        self.assertIn("无法确认域名 x.com 的归属", err)
        self.assertIn("bad", err)

    def test_get_domain_all_accounts_found_still_warns_failed_accounts(self):
        config = self._multi_account_config()

        def router(method, url, kwargs):
            key = kwargs["headers"]["X-API-Key"]
            if key == "k2":
                return FakeResponse(401, {"detail": "unauthorized"})
            if key == "k3":
                return _ok({"name": "x.com"})
            return FakeResponse(404, {"detail": "not found"})

        code, out, err = self._run(
            ["get-domain", "--all-accounts", "--domain", "x.com"],
            router,
            config=config,
        )
        self.assertEqual(code, ss.EXIT_OK)
        payload = json.loads(out)
        self.assertEqual(payload["account"], "good2")
        self.assertEqual(payload["domain_info"]["name"], "x.com")
        self.assertIn("账号 bad 探测 x.com 失败", err)
        self.assertIn("另有 1 个账号探测失败", err)

    def test_get_domain_all_accounts_all_404_returns_not_found(self):
        config = self._multi_account_config()
        router = lambda m, u, k: FakeResponse(404, {"detail": "not found"})
        code, _, err = self._run(
            ["get-domain", "--all-accounts", "--domain", "x.com"],
            router,
            config=config,
        )
        self.assertEqual(code, ss.EXIT_NOT_FOUND)
        self.assertIn("不在任何已配置账号下", err)

    def test_export_transfer_codes_cli_unlocks_and_writes_csv(self):
        csv_path = os.path.join(self.tmpdir, "codes.csv")
        calls = []

        def router(method, url, kwargs):
            calls.append(method)
            if method == "GET" and url.endswith("/domains"):
                return _ok(
                    {
                        "items": [
                            {
                                "name": "a.com",
                                "eppStatuses": ["clientTransferProhibited"],
                            }
                        ],
                        "total": 1,
                    }
                )
            if method == "GET" and url.endswith("/transfer/auth-code"):
                return _ok({"authCode": "CODE-1"})
            if method == "PUT" and url.endswith("/transfer/lock"):
                return _ok({})
            return FakeResponse(404, {})

        code, out, err = self._run(
            ["export-transfer-codes", "--unlock", "--csv", csv_path], router
        )
        self.assertEqual(code, ss.EXIT_OK, err)
        self.assertEqual(out.strip(), "")
        self.assertIn("开始导出转移码", err)
        self.assertIn("拉取域名 1/1 个账号", err)
        self.assertIn("开始取码并解锁", err)
        self.assertIn("并发汇总", err)
        self.assertIn("单账号并发=4", err)
        with open(csv_path, encoding="utf-8-sig") as fh:
            rows = list(__import__("csv").DictReader(fh))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["name"], "a.com")
        self.assertEqual(rows[0]["authCode"], "CODE-1")
        self.assertEqual(rows[0]["unlockResult"], "unlocked")
        self.assertIn("PUT", calls)

    def test_export_transfer_codes_cli_processes_domains_concurrently(self):
        csv_path = os.path.join(self.tmpdir, "codes.csv")
        lock = threading.Lock()
        active = 0
        max_active = 0

        def router(method, url, kwargs):
            nonlocal active, max_active
            if method == "GET" and url.endswith("/domains"):
                return _ok(
                    {
                        "items": [
                            {"name": "c.com"},
                            {"name": "a.com"},
                            {"name": "b.com"},
                            {"name": "d.com"},
                        ],
                        "total": 4,
                    }
                )
            if method == "GET" and url.endswith("/transfer/auth-code"):
                with lock:
                    active += 1
                    max_active = max(max_active, active)
                time.sleep(0.1)
                with lock:
                    active -= 1
                return _ok({"authCode": "CODE-1"})
            return FakeResponse(404, {})

        code, _out, err = self._run(
            [
                "export-transfer-codes",
                "--workers",
                "4",
                "--account-workers",
                "4",
                "--csv",
                csv_path,
            ],
            router,
        )
        self.assertEqual(code, ss.EXIT_OK, err)
        self.assertGreaterEqual(max_active, 2)
        with open(csv_path, encoding="utf-8-sig") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual(
            [row["name"] for row in rows],
            ["c.com", "a.com", "b.com", "d.com"],
        )

    def test_export_transfer_codes_cli_marks_fatal_remainder_skipped(self):
        csv_path = os.path.join(self.tmpdir, "codes.csv")

        def router(method, url, kwargs):
            if method == "GET" and url.endswith("/domains"):
                return _ok(
                    {
                        "items": [{"name": f"d{index}.com"} for index in range(4)],
                        "total": 4,
                    }
                )
            if method == "GET" and url.endswith("/transfer/auth-code"):
                return FakeResponse(403, {"detail": "scope missing"})
            return FakeResponse(404, {})

        code, _out, err = self._run(
            [
                "export-transfer-codes",
                "--workers",
                "4",
                "--account-workers",
                "4",
                "--unlock",
                "--csv",
                csv_path,
            ],
            router,
        )
        self.assertEqual(code, ss.EXIT_ERROR, err)
        with open(csv_path, encoding="utf-8-sig") as fh:
            rows = list(csv.DictReader(fh))
        statuses = Counter(row["status"] for row in rows)
        self.assertEqual(statuses["error"], 1)
        self.assertEqual(statuses["skipped"], 3)

    def test_export_transfer_codes_cli_read_only_by_default(self):
        csv_path = os.path.join(self.tmpdir, "codes.csv")
        calls = []

        def router(method, url, kwargs):
            calls.append(method)
            if method == "GET" and url.endswith("/domains"):
                return _ok(
                    {
                        "items": [
                            {
                                "name": "a.com",
                                "eppStatuses": ["clientTransferProhibited"],
                            }
                        ],
                        "total": 1,
                    }
                )
            if method == "GET" and url.endswith("/transfer/auth-code"):
                return _ok({"authCode": "CODE-1"})
            return FakeResponse(404, {})

        code, out, err = self._run(
            ["export-transfer-codes", "--csv", csv_path], router
        )
        self.assertEqual(code, ss.EXIT_OK, err)
        self.assertEqual(out.strip(), "")
        self.assertNotIn("PUT", calls)
        with open(csv_path, encoding="utf-8-sig") as fh:
            rows = list(__import__("csv").DictReader(fh))
        self.assertEqual(rows[0]["unlockResult"], "skipped")
        self.assertEqual(rows[0]["lockStatusAfter"], "locked")

    def test_export_transfer_codes_cli_records_account_error(self):
        config = os.path.join(self.tmpdir, "multi.json")
        with open(config, "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "account": "good",
                    "accounts": [
                        {"account": "good", "api_key": "good", "api_secret": "s"},
                        {"account": "bad", "api_key": "bad", "api_secret": "s"},
                    ],
                },
                fh,
            )
        csv_path = os.path.join(self.tmpdir, "codes.csv")

        def router(method, url, kwargs):
            if kwargs["headers"]["X-API-Key"] == "bad":
                return FakeResponse(401, {"detail": "bad key"})
            if method == "GET" and url.endswith("/domains"):
                return _ok({"items": [{"name": "good.com"}], "total": 1})
            if method == "GET" and url.endswith("/transfer/auth-code"):
                return _ok({"authCode": "CODE-1"})
            return FakeResponse(404, {})

        original = ss.APIClient._build_session
        ss.APIClient._build_session = lambda self: FakeSession(router)  # type: ignore[assignment]
        out, err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = ss.main(
                    [
                        "--config",
                        config,
                        "export-transfer-codes",
                        "--all-accounts",
                        "--csv",
                        csv_path,
                    ]
                )
        finally:
            ss.APIClient._build_session = original  # type: ignore[assignment]
        self.assertEqual(code, ss.EXIT_ERROR)
        with open(csv_path, encoding="utf-8-sig") as fh:
            rows = list(__import__("csv").DictReader(fh))
        statuses = {row["account"]: row["status"] for row in rows}
        self.assertEqual(statuses["good"], "ok")
        self.assertEqual(statuses["bad"], "account-error")

    def test_export_transfer_codes_reports_incomplete_pagination(self):
        csv_path = os.path.join(self.tmpdir, "codes.csv")

        def router(method, url, kwargs):
            if method == "GET" and url.endswith("/domains"):
                return _ok(
                    {
                        "items": [{"name": "a.com", "eppStatuses": []}],
                        "total": 2,
                    }
                )
            if method == "GET" and url.endswith("/transfer/auth-code"):
                return _ok({"authCode": "CODE-1"})
            return FakeResponse(404, {})

        code, _out, err = self._run(
            ["export-transfer-codes", "--csv", csv_path], router
        )
        self.assertEqual(code, ss.EXIT_ERROR, err)
        self.assertIn("完整性核对", err)
        self.assertIn("差值=+1", err)
        self.assertIn("完整性核对未通过", err)

    def _write_unlock_csv(self, name="locked.csv", include_account=True):
        path = os.path.join(self.tmpdir, name)
        with open(path, "w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.writer(fh)
            header = ["name", "lockStatusBefore"]
            if include_account:
                header.insert(0, "account")
            writer.writerow(header)
            writer.writerow(
                (["a"] if include_account else [])
                + ["locked.com", "locked"]
            )
            writer.writerow(
                (["a"] if include_account else [])
                + ["open.com", "unlocked"]
            )
        return path

    def test_unlock_domains_csv_dry_run_plans_without_writes(self):
        source = self._write_unlock_csv()
        report = os.path.join(self.tmpdir, "unlock.csv")
        calls = []

        def router(method, url, kwargs):
            calls.append((method, url))
            return _ok({})

        code, _out, err = self._run(
            [
                "unlock-domains",
                "--from-csv",
                source,
                "--csv",
                report,
            ],
            router,
        )
        self.assertEqual(code, ss.EXIT_OK, err)
        self.assertEqual(calls, [])
        self.assertIn("dry-run 完成:计划解锁 1 个", err)
        self.assertIn("解锁并发=0", err)
        with open(report, encoding="utf-8-sig") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual(rows[0]["status"], "planned")
        self.assertEqual(rows[0]["unlockResult"], "planned")
        self.assertEqual(rows[1]["status"], "ok")
        self.assertEqual(rows[1]["unlockResult"], "already-unlocked")

    def test_unlock_domains_csv_without_account_uses_accounts_option(self):
        source = self._write_unlock_csv(include_account=False)
        report = os.path.join(self.tmpdir, "unlock.csv")

        code, _out, err = self._run(
            [
                "unlock-domains",
                "--from-csv",
                source,
                "--accounts",
                "a",
                "--csv",
                report,
            ],
            lambda m, u, k: _ok({}),
        )
        self.assertEqual(code, ss.EXIT_OK, err)
        with open(report, encoding="utf-8-sig") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual([row["account"] for row in rows], ["a", "a"])

    def test_unlock_domains_csv_apply_unlocks_locked_only(self):
        source = self._write_unlock_csv()
        report = os.path.join(self.tmpdir, "unlock.csv")
        calls = []

        def router(method, url, kwargs):
            calls.append((method, url, kwargs))
            if method == "PUT" and url.endswith("/transfer/lock"):
                return _ok({})
            return FakeResponse(404, {})

        code, _out, err = self._run(
            [
                "unlock-domains",
                "--from-csv",
                source,
                "--apply",
                "--csv",
                report,
            ],
            router,
        )
        self.assertEqual(code, ss.EXIT_OK, err)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "PUT")
        self.assertIn("locked.com", calls[0][1])
        self.assertIn("解锁完成:成功 2(原本已解锁 1)", err)
        with open(report, encoding="utf-8-sig") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual(rows[0]["unlockResult"], "unlocked")
        self.assertEqual(rows[0]["lockStatusAfter"], "unlocked")
        self.assertEqual(rows[1]["unlockResult"], "already-unlocked")

    def test_unlock_domains_csv_apply_records_failure(self):
        source = os.path.join(self.tmpdir, "locked.csv")
        with open(source, "w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(["account", "name", "lockStatusBefore"])
            writer.writerow(["a", "locked.com", "locked"])
        report = os.path.join(self.tmpdir, "unlock.csv")

        def router(method, url, kwargs):
            if method == "PUT" and url.endswith("/transfer/lock"):
                return FakeResponse(422, {"detail": "domain is expired"})
            return FakeResponse(404, {})

        code, _out, err = self._run(
            [
                "unlock-domains",
                "--from-csv",
                source,
                "--apply",
                "--csv",
                report,
            ],
            router,
        )
        self.assertEqual(code, ss.EXIT_ERROR, err)
        with open(report, encoding="utf-8-sig") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual(rows[0]["status"], "error")
        self.assertEqual(rows[0]["unlockResult"], "failed")
        self.assertIn("422", rows[0]["error"])

    def test_unlock_domains_scan_only_locked_domains(self):
        report = os.path.join(self.tmpdir, "unlock.csv")
        calls = []

        def router(method, url, kwargs):
            calls.append((method, url))
            if method == "GET" and url.endswith("/domains"):
                return _ok(
                    {
                        "items": [
                            {
                                "name": "locked.com",
                                "eppStatuses": ["clientTransferProhibited"],
                            },
                            {"name": "open.com", "eppStatuses": []},
                        ],
                        "total": 2,
                    }
                )
            if method == "PUT" and url.endswith("/transfer/lock"):
                return _ok({})
            return FakeResponse(404, {})

        code, _out, err = self._run(
            [
                "unlock-domains",
                "--all-accounts",
                "--apply",
                "--csv",
                report,
            ],
            router,
        )
        self.assertEqual(code, ss.EXIT_OK, err)
        self.assertIn("扫描账号 1 个", err)
        with open(report, encoding="utf-8-sig") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual([row["name"] for row in rows], ["locked.com"])
        self.assertEqual(rows[0]["unlockResult"], "unlocked")

    def test_unlock_domains_csv_unknown_account_fails(self):
        source = os.path.join(self.tmpdir, "unknown.csv")
        with open(source, "w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(["account", "name", "lockStatusBefore"])
            writer.writerow(["b", "locked.com", "locked"])
        code, _out, err = self._run(
            ["unlock-domains", "--from-csv", source],
            lambda m, u, k: _ok({}),
        )
        self.assertEqual(code, ss.EXIT_CONFIG, err)
        self.assertIn("CSV 中的账号不存在", err)

    def test_all_accounts_flag_means_all_accounts(self):
        router = lambda m, u, k: _ok({"items": [{"name": "a.com"}], "total": 1})
        code, out, _ = self._run(
            ["list-domains", "--all-accounts", "--names-only"], router
        )
        self.assertEqual(code, ss.EXIT_OK)
        self.assertEqual(out.strip(), "a.com")

    def test_all_accounts_with_csv_export(self):
        router = lambda m, u, k: _ok({"items": [{"name": "a.com"}], "total": 1})
        csv_path = os.path.join(self.tmpdir, "all_accounts.csv")
        code, _, _ = self._run(
            ["list-domains", "--all-accounts", "--export-csv", csv_path], router
        )
        self.assertEqual(code, ss.EXIT_OK)
        self.assertTrue(os.path.exists(csv_path))
        with open(csv_path, encoding="utf-8-sig") as fh:
            self.assertIn("a.com", fh.read())

    def test_deprecated_from_all_accounts_still_works_with_warning(self):
        router = lambda m, u, k: _ok({"items": [{"name": "a.com"}], "total": 1})
        code, out, err = self._run(
            ["list-domains", "--from-all-accounts", "--names-only"], router
        )
        self.assertEqual(code, ss.EXIT_OK)
        self.assertEqual(out.strip(), "a.com")
        self.assertIn("--from-all-accounts 已弃用", err)

    def test_deprecated_from_all_accounts_csv_filename_still_works(self):
        router = lambda m, u, k: _ok({"items": [{"name": "a.com"}], "total": 1})
        csv_path = os.path.join(self.tmpdir, "legacy.csv")
        code, _, err = self._run(
            ["list-domains", "--from-all-accounts", csv_path], router
        )
        self.assertEqual(code, ss.EXIT_OK)
        self.assertTrue(os.path.exists(csv_path))
        self.assertIn("--from-all-accounts 已弃用", err)

    # -- 停用原因过滤(CLI 层) --

    def _suspended_router(self):
        items = [
            {"name": "a.com", "suspensions": [{"reasonCode": "abuse"}]},
            {"name": "b.com", "suspensions": [{"reasonCode": "raaVerification"}]},
            {"name": "c.com"},
        ]
        return lambda m, u, k: _ok({"items": items, "total": 3})

    def test_suspension_reason_filters_names(self):
        code, out, _ = self._run(
            ["list-domains", "--all", "--suspension-reason", "raa", "--names-only"],
            self._suspended_router(),
        )
        self.assertEqual(code, ss.EXIT_OK)
        self.assertEqual(out.strip(), "b.com")

    def test_suspension_reason_accepts_comma_list(self):
        code, out, _ = self._run(
            [
                "list-domains", "--all",
                "--suspension-reason", "abuse,raaVerification", "--names-only",
            ],
            self._suspended_router(),
        )
        self.assertEqual(code, ss.EXIT_OK)
        self.assertEqual(out.strip().splitlines(), ["a.com", "b.com"])

    def test_suspension_reason_csv_contains_reason_column(self):
        path = os.path.join(self.tmpdir, "raa.csv")
        code, _, _ = self._run(
            [
                "list-domains", "--all", "--suspension-reason", "raaVerification",
                "--export-csv", path,
            ],
            self._suspended_router(),
        )
        self.assertEqual(code, ss.EXIT_OK)
        with open(path, encoding="utf-8-sig") as fh:
            rows = list(__import__("csv").DictReader(fh))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["name"], "b.com")
        self.assertEqual(rows[0]["suspensions"], "raaVerification")

    def test_legacy_suspended_brief_json_has_reason_codes(self):
        path = os.path.join(self.tmpdir, "sus.json")
        code, _, _ = self._run(
            [
                "list-domains", "--list-suspended-domains", "current", path,
                "--brief", "--suspension-reason", "abuse",
            ],
            self._suspended_router(),
        )
        self.assertEqual(code, ss.EXIT_OK)
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        self.assertEqual(len(data), 1)
        self.assertEqual(data[0]["domain"], "a.com")
        self.assertEqual(data[0]["reasonCodes"], ["abuse"])

    def test_unknown_reason_yields_empty_result(self):
        code, out, _ = self._run(
            ["list-domains", "--all", "--suspension-reason", "nope", "--names-only"],
            self._suspended_router(),
        )
        self.assertEqual(code, ss.EXIT_OK)
        self.assertEqual(out.strip(), "")

    def test_single_account_filter_without_all_warns_truncated(self):
        """单账号过滤未加 --all 时,只取回默认 12 条,应提示结果可能不完整。"""
        items = [{"name": f"d{i}.com"} for i in range(12)]
        items[0] = {"name": "abuse.com", "suspensions": [{"reasonCode": "abuse"}]}
        router = lambda m, u, k: _ok({"items": items, "total": 593})
        code, out, err = self._run(
            ["list-domains", "--suspension-reason", "abuse", "--names-only"], router
        )
        self.assertEqual(code, ss.EXIT_OK)
        self.assertEqual(out.strip(), "abuse.com")
        self.assertIn("可能不完整", err)
        self.assertIn("593", err)
        self.assertIn("--all", err)

    def test_single_account_filter_with_all_does_not_warn(self):
        """加 --all 拉全量后,不应出现截断警告。"""
        items = [{"name": f"d{i}.com"} for i in range(12)]
        items[0] = {"name": "abuse.com", "suspensions": [{"reasonCode": "abuse"}]}
        router = lambda m, u, k: _ok({"items": items, "total": 12})
        code, out, err = self._run(
            ["list-domains", "--suspension-reason", "abuse", "--all", "--names-only"],
            router,
        )
        self.assertEqual(code, ss.EXIT_OK)
        self.assertEqual(out.strip(), "abuse.com")
        self.assertNotIn("可能不完整", err)

    def test_single_account_unfiltered_does_not_warn(self):
        """未加过滤时,默认 12 条是预期行为,不应提示截断。"""
        items = [{"name": f"d{i}.com"} for i in range(12)]
        router = lambda m, u, k: _ok({"items": items, "total": 593})
        code, out, err = self._run(["list-domains", "--names-only"], router)
        self.assertEqual(code, ss.EXIT_OK)
        self.assertEqual(len(out.strip().splitlines()), 12)
        self.assertNotIn("可能不完整", err)

    def test_lifecycle_filter_cli(self):
        items = [
            {"name": "reg.com", "lifecycleStatus": "registered"},
            {"name": "g1.com", "lifecycleStatus": "grace1"},
            {"name": "g2.com", "lifecycleStatus": "grace2"},
            {"name": "red.com", "lifecycleStatus": "redemption"},
        ]

        def router(method, url, kwargs):
            return _ok({"items": items, "total": 4})

        code, out, _ = self._run(
            ["list-domains", "--all", "--lifecycle", "grace", "--names-only"], router
        )
        self.assertEqual(code, ss.EXIT_OK)
        self.assertEqual(out.strip().splitlines(), ["g1.com", "g2.com"])


# ---------------------------------------------------------------- 停用原因过滤


class TestReasonFilter(unittest.TestCase):
    DOMAINS: ClassVar[list[dict]] = [
        {"name": "a.com", "suspensions": [{"reasonCode": "abuse"}]},
        {"name": "b.com", "suspensions": [{"reasonCode": "raaVerification"}]},
        {
            "name": "c.com",
            "suspensions": [{"reasonCode": "abuse"}, {"reasonCode": "raaVerification"}],
        },
        {"name": "d.com"},
    ]

    def test_parse_reason_tokens(self):
        self.assertEqual(
            ss.parse_reason_tokens(["RAA, abuse", "abuse"]), ["raa", "abuse"]
        )
        self.assertEqual(ss.parse_reason_tokens(None), [])
        self.assertEqual(ss.parse_reason_tokens(""), [])
        self.assertEqual(ss.parse_reason_tokens(["  "]), [])

    def test_match_is_substring_and_case_insensitive(self):
        tokens = ss.parse_reason_tokens(["RAA"])
        self.assertTrue(ss.domain_matches_reasons(self.DOMAINS[1], tokens))
        self.assertTrue(ss.domain_matches_reasons(self.DOMAINS[2], tokens))
        self.assertFalse(ss.domain_matches_reasons(self.DOMAINS[0], tokens))
        self.assertFalse(ss.domain_matches_reasons(self.DOMAINS[3], tokens))

    def test_empty_tokens_match_everything(self):
        self.assertTrue(ss.domain_matches_reasons(self.DOMAINS[3], []))

    def test_reason_filter_implies_suspended(self):
        names = [
            d["name"]
            for d in ss.filter_domains_by_status(self.DOMAINS, "all", reasons=["raa"])
        ]
        self.assertEqual(names, ["b.com", "c.com"])

    def test_no_reason_filter_keeps_previous_behavior(self):
        self.assertEqual(len(ss.filter_domains_by_status(self.DOMAINS, "all")), 4)
        self.assertEqual(
            len(ss.filter_domains_by_status(self.DOMAINS, "suspended")), 3
        )

    def test_suspended_brief_includes_reason_codes(self):
        client = _client(lambda m, u, k: _ok({"items": self.DOMAINS, "total": 4}))
        result = client.list_suspended_domains(mode="current", brief=True, reasons=["raa"])
        self.assertEqual([r["domain"] for r in result], ["b.com", "c.com"])
        self.assertEqual(result[0]["reasonCodes"], ["raaVerification"])
        self.assertEqual(result[0]["account"], "acct-a")

    def test_suspended_full_keeps_domain_object(self):
        client = _client(lambda m, u, k: _ok({"items": self.DOMAINS, "total": 4}))
        result = client.list_suspended_domains(mode="current", brief=False)
        self.assertEqual(len(result), 3)
        self.assertIn("suspensions", result[0]["domain"])

    def test_suspended_exclude_expired(self):
        items = [
            {
                "name": "old.com",
                "suspensions": [{"reasonCode": "abuse"}],
                "expirationDate": "2000-01-01T00:00:00Z",
            },
            {"name": "new.com", "suspensions": [{"reasonCode": "abuse"}]},
        ]
        client = _client(lambda m, u, k: _ok({"items": items, "total": 2}))
        result = client.list_suspended_domains(
            mode="current", brief=True, exclude_expired=True
        )
        self.assertEqual([r["domain"] for r in result], ["new.com"])

    def test_brief_rows_export_reasons_to_csv(self):
        payload = [
            {"account": "a", "domain": "x.com", "reasonCodes": ["abuse"]},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "s.csv")
            ss.export_domains_to_csv(
                payload, path, fields=["account", "name", "suspensions"]
            )
            with open(path, encoding="utf-8-sig") as fh:
                row = next(__import__("csv").DictReader(fh))
        self.assertEqual(row["suspensions"], "abuse")
        self.assertEqual(row["name"], "x.com")


# ---------------------------------------------------------------- 异常/过期状态


class TestAbnormalStatus(unittest.TestCase):
    """异常 = 不可用 = 被停用 ∪ 已过期(能不能建站访问是唯一标准)。"""

    DOMAINS: ClassVar[list[dict]] = [
        {
            "name": "ok.com",
            "expirationDate": "2030-01-01T00:00:00Z",
            "lifecycleStatus": "registered",
            "verificationStatus": "success",
        },
        {
            "name": "susp.com",
            "expirationDate": "2030-01-01T00:00:00Z",
            "lifecycleStatus": "registered",
            "verificationStatus": "success",
            "suspensions": [{"reasonCode": "abuse"}],
        },
        {
            "name": "exp.com",
            "expirationDate": "2020-01-01T00:00:00Z",
            "lifecycleStatus": "registered",
            "verificationStatus": "success",
        },
        {
            "name": "redemption.com",
            "expirationDate": "2020-01-01T00:00:00Z",
            "lifecycleStatus": "redemption",
        },
        {
            "name": "verifyfail.com",
            "expirationDate": "2030-01-01T00:00:00Z",
            "lifecycleStatus": "registered",
            "verificationStatus": "failed",
        },
        {
            "name": "both.com",
            "expirationDate": "2020-01-01T00:00:00Z",
            "lifecycleStatus": "grace2",
            "suspensions": [{"reasonCode": "abuse"}],
        },
    ]

    def test_problem_labels(self):
        by_name = {d["name"]: ss.domain_problems(d) for d in self.DOMAINS}
        self.assertEqual(by_name["ok.com"], [])
        self.assertEqual(by_name["susp.com"], ["suspended"])
        self.assertEqual(by_name["exp.com"], ["expired"])
        self.assertEqual(by_name["redemption.com"], ["expired"])
        self.assertEqual(by_name["both.com"], ["suspended", "expired"])

    def test_expired_is_abnormal(self):
        """核心规则:过期就不能继续提供服务,算异常。"""
        expired = next(d for d in self.DOMAINS if d["name"] == "exp.com")
        self.assertTrue(ss.is_expired_domain(expired))
        self.assertTrue(ss.is_abnormal_domain(expired))
        self.assertIn("expired", ss.domain_problems(expired))

    def test_lifecycle_stage_does_not_change_verdict(self):
        """宽限期/赎回期只是"过期多久",不改变"已过期即不可用"。"""
        for name in ("exp.com", "redemption.com"):
            domain = next(d for d in self.DOMAINS if d["name"] == name)
            with self.subTest(domain=name):
                self.assertEqual(ss.domain_problems(domain), ["expired"])

    def test_verification_failure_alone_is_still_usable(self):
        """验证失败但没被停用,此刻还能访问,不算不可用。"""
        domain = next(d for d in self.DOMAINS if d["name"] == "verifyfail.com")
        self.assertEqual(ss.domain_problems(domain), [])
        self.assertFalse(ss.is_abnormal_domain(domain))

    def test_pending_verification_is_not_flagged(self):
        domain = {"name": "p.com", "verificationStatus": "pending"}
        self.assertEqual(ss.domain_problems(domain), [])

    def test_is_abnormal_domain(self):
        abnormal = {d["name"] for d in self.DOMAINS if ss.is_abnormal_domain(d)}
        self.assertEqual(
            abnormal, {"susp.com", "exp.com", "redemption.com", "both.com"}
        )

    def test_abnormal_includes_expired(self):
        names = [d["name"] for d in ss.filter_domains_by_status(self.DOMAINS, "abnormal")]
        self.assertEqual(names, ["susp.com", "exp.com", "redemption.com", "both.com"])

    def test_expired_status_is_subset(self):
        names = [d["name"] for d in ss.filter_domains_by_status(self.DOMAINS, "expired")]
        self.assertEqual(names, ["exp.com", "redemption.com", "both.com"])

    def test_normal_excludes_expired(self):
        """normal = 未停用且未过期,过期域名默认不算正常。"""
        names = [d["name"] for d in ss.filter_domains_by_status(self.DOMAINS, "normal")]
        self.assertEqual(names, ["ok.com", "verifyfail.com"])
        self.assertNotIn("exp.com", names)
        self.assertNotIn("redemption.com", names)

    def test_is_normal_domain_requires_unexpired(self):
        by_name = {d["name"]: d for d in self.DOMAINS}
        self.assertTrue(ss.is_normal_domain(by_name["ok.com"]))
        self.assertTrue(ss.is_normal_domain(by_name["verifyfail.com"]))
        self.assertFalse(ss.is_normal_domain(by_name["exp.com"]))
        self.assertFalse(ss.is_normal_domain(by_name["susp.com"]))
        self.assertFalse(ss.is_normal_domain(by_name["both.com"]))

    def test_normal_and_abnormal_are_complements(self):
        normal = {d["name"] for d in ss.filter_domains_by_status(self.DOMAINS, "normal")}
        abnormal = {
            d["name"] for d in ss.filter_domains_by_status(self.DOMAINS, "abnormal")
        }
        self.assertEqual(normal | abnormal, {d["name"] for d in self.DOMAINS})
        self.assertFalse(normal & abnormal)

    def test_suspended_and_expired_appears_in_both_views(self):
        """既停用又过期的域名,abnormal 与 expired 都能查到。"""
        both = next(d for d in self.DOMAINS if d["name"] == "both.com")
        self.assertIn(
            "both.com",
            [d["name"] for d in ss.filter_domains_by_status([both], "abnormal")],
        )
        self.assertIn(
            "both.com",
            [d["name"] for d in ss.filter_domains_by_status([both], "expired")],
        )

    def test_abnormal_with_exclude_expired_keeps_only_suspended(self):
        names = [
            d["name"]
            for d in ss.filter_domains_by_status(
                self.DOMAINS, "abnormal", exclude_expired=True
            )
        ]
        self.assertEqual(names, ["susp.com"])

    def test_problem_summary_is_mutually_exclusive(self):
        # 标签计数可重叠:both.com 同时被停用和过期
        self.assertEqual(
            ss.summarize_problems(self.DOMAINS), {"expired": 3, "suspended": 2}
        )
        # 摘要按主因互斥归类,合计等于域名数(4)
        text = ss.format_problem_summary(self.DOMAINS)
        self.assertIn("共 4 个", text)
        self.assertIn("停用 2", text)
        self.assertIn("过期 2", text)

    def test_csv_has_problems_column(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "a.csv")
            ss.export_domains_to_csv(
                self.DOMAINS, path, fields=["name", "problems"]
            )
            with open(path, encoding="utf-8-sig") as fh:
                rows = {r["name"]: r["problems"] for r in __import__("csv").DictReader(fh)}
        self.assertEqual(rows["ok.com"], "")
        self.assertEqual(rows["exp.com"], "expired")
        self.assertEqual(rows["susp.com"], "suspended")
        self.assertEqual(rows["both.com"], "suspended;expired")
        self.assertEqual(rows["verifyfail.com"], "")

    def test_problems_column_is_allowed_by_default(self):
        self.assertIn("problems", ss.DEFAULT_CSV_FIELDS)
        self.assertIn("problems", ss.resolve_csv_fields("name,problems"))


# ---------------------------------------------------------------- 导出字段增强


class TestDomainCsvEnrichment(unittest.TestCase):
    """默认 CSV 的派生状态列与 API 原始字段补充。"""

    NOW = datetime(2026, 1, 1, tzinfo=UTC)

    DOMAIN: ClassVar[dict] = {
        "name": "active.com",
        "expirationDate": "2026-01-10T00:00:00Z",
        "eppStatuses": ["clientTransferProhibited"],
        "suspensions": [],
        "privacyProtection": {"level": "high", "contactForm": True},
        "contacts": {
            "registrant": "r1",
            "admin": "a1",
            "tech": "t1",
            "billing": "b1",
            "attributes": ["attr1", "attr2"],
        },
    }

    def test_default_csv_fields_include_enrichment(self):
        for name in (
            "isExpired",
            "daysUntilExpiry",
            "isSuspended",
            "lockStatus",
            "privacyContactForm",
            "registrantContactId",
            "adminContactId",
            "techContactId",
            "billingContactId",
            "contactAttributes",
            "exportedAt",
        ):
            self.assertIn(name, ss.DEFAULT_CSV_FIELDS)
            self.assertIn(name, ss.resolve_csv_fields(f"name,{name}"))

    def test_derived_columns_use_fixed_now(self):
        row = ss.domain_to_csv_row(
            self.DOMAIN, now=self.NOW, exported_at="2026-01-01T00:00:00+00:00"
        )
        self.assertEqual(row["isExpired"], "FALSE")
        self.assertEqual(row["daysUntilExpiry"], 9)
        self.assertEqual(row["isSuspended"], "FALSE")
        self.assertEqual(row["lockStatus"], "locked")
        self.assertEqual(row["privacyContactForm"], "TRUE")
        self.assertEqual(row["registrantContactId"], "r1")
        self.assertEqual(row["adminContactId"], "a1")
        self.assertEqual(row["techContactId"], "t1")
        self.assertEqual(row["billingContactId"], "b1")
        self.assertEqual(row["contactAttributes"], "attr1;attr2")
        self.assertEqual(row["exportedAt"], "2026-01-01T00:00:00+00:00")

    def test_expired_and_suspended_columns(self):
        domain = dict(self.DOMAIN)
        domain.update(
            {
                "name": "old.com",
                "expirationDate": "2025-12-30T12:00:00Z",
                "suspensions": [{"reasonCode": "abuse"}],
                "eppStatuses": [],
            }
        )
        row = ss.domain_to_csv_row(domain, now=self.NOW)
        self.assertEqual(row["isExpired"], "TRUE")
        self.assertEqual(row["daysUntilExpiry"], -2)  # 过期 1.5 天向下取整
        self.assertEqual(row["isSuspended"], "TRUE")
        self.assertEqual(row["lockStatus"], "unlocked")
        self.assertEqual(row["problems"], "suspended;expired")

    def test_missing_expiration_date(self):
        row = ss.domain_to_csv_row({"name": "unknown.com"}, now=self.NOW)
        self.assertEqual(row["isExpired"], "FALSE")
        self.assertIsNone(row["daysUntilExpiry"])
        self.assertEqual(row["lockStatus"], "unknown")

    def test_days_until_expiration_rounding(self):
        def domain(value):
            return {"name": "x.com", "expirationDate": value}

        self.assertEqual(
            ss.days_until_expiration(domain("2026-01-01T06:00:00Z"), now=self.NOW), 1
        )
        self.assertEqual(
            ss.days_until_expiration(domain("2026-01-02T00:00:00Z"), now=self.NOW), 1
        )
        self.assertEqual(
            ss.days_until_expiration(domain("2025-12-31T12:00:00Z"), now=self.NOW), -1
        )
        self.assertIsNone(ss.days_until_expiration(domain("not-a-date"), now=self.NOW))

    def test_export_uses_single_timestamp(self):
        domains = [
            {"account": "a", "name": "x.com", "expirationDate": "2030-01-01T00:00:00Z"},
            {"account": "a", "name": "y.com", "expirationDate": "2020-01-01T00:00:00Z"},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "d.csv")
            ss.export_domains_to_csv(domains, path)
            with open(path, encoding="utf-8-sig") as fh:
                rows = list(csv.DictReader(fh))
        self.assertEqual({r["exportedAt"] for r in rows}, {rows[0]["exportedAt"]})
        self.assertTrue(rows[0]["exportedAt"])
        by_name = {r["name"]: r for r in rows}
        self.assertEqual(by_name["x.com"]["isExpired"], "FALSE")
        self.assertGreater(int(by_name["x.com"]["daysUntilExpiry"]), 0)
        self.assertEqual(by_name["y.com"]["isExpired"], "TRUE")
        self.assertLess(int(by_name["y.com"]["daysUntilExpiry"]), 0)


# ---------------------------------------------------------------- 生命周期过滤


class TestLifecycleFilter(unittest.TestCase):
    DOMAINS: ClassVar[list[dict]] = [
        {"name": "reg.com", "lifecycleStatus": "registered",
         "expirationDate": "2030-01-01T00:00:00Z"},
        {"name": "g1.com", "lifecycleStatus": "grace1",
         "expirationDate": "2020-01-01T00:00:00Z"},
        {"name": "g2.com", "lifecycleStatus": "grace2",
         "expirationDate": "2020-01-01T00:00:00Z"},
        {"name": "red.com", "lifecycleStatus": "redemption",
         "expirationDate": "2020-01-01T00:00:00Z"},
    ]

    def test_substring_match(self):
        self.assertTrue(ss.domain_matches_lifecycle(self.DOMAINS[1], ["grace"]))
        self.assertTrue(ss.domain_matches_lifecycle(self.DOMAINS[2], ["grace"]))
        self.assertFalse(ss.domain_matches_lifecycle(self.DOMAINS[3], ["grace"]))
        self.assertFalse(ss.domain_matches_lifecycle(self.DOMAINS[0], ["grace"]))

    def test_case_insensitive(self):
        self.assertTrue(ss.domain_matches_lifecycle(self.DOMAINS[3], ["REDEMPTION"]))

    def test_empty_tokens_match_everything(self):
        self.assertTrue(ss.domain_matches_lifecycle(self.DOMAINS[0], []))

    def test_filter_by_lifecycle(self):
        names = [
            d["name"]
            for d in ss.filter_domains_by_status(self.DOMAINS, "all", lifecycle=["grace"])
        ]
        self.assertEqual(names, ["g1.com", "g2.com"])

    def test_combined_with_status(self):
        """生命周期只是"过期多久"的细节,与 expired 过滤可叠加。"""
        names = [
            d["name"]
            for d in ss.filter_domains_by_status(
                self.DOMAINS, "expired", lifecycle=["redemption"]
            )
        ]
        self.assertEqual(names, ["red.com"])

    def test_comma_separated_tokens(self):
        names = [
            d["name"]
            for d in ss.filter_domains_by_status(
                self.DOMAINS, "all", lifecycle=ss.parse_filter_tokens("grace1,redemption")
            )
        ]
        self.assertEqual(names, ["g1.com", "red.com"])

    def test_parse_alias_kept(self):
        self.assertIs(ss.parse_reason_tokens, ss.parse_filter_tokens)


# ---------------------------------------------------------------- 日志


class TestLogging(unittest.TestCase):
    """日志子系统的行为:幂等、级别过滤、按模块覆盖、JSON、颜色、滚动文件。"""

    def setUp(self):
        self._orig_level = ss.LOG.level
        self._orig_propagate = ss.LOG.propagate
        self._orig_noisy = {
            name: logging.getLogger(name).level for name in ss._NOISY_LOGGERS
        }

    def tearDown(self):
        ss._clear_handlers()
        ss.LOG.setLevel(self._orig_level)
        ss.LOG.propagate = self._orig_propagate
        ss._reset_child_levels()
        for name, level in self._orig_noisy.items():
            logging.getLogger(name).setLevel(level)

    def _stream(self) -> io.StringIO:
        return io.StringIO()

    def test_setup_is_idempotent(self):
        stream = self._stream()
        ss.setup_logging(level="INFO", stream=stream)
        ss.setup_logging(level="INFO", stream=stream)
        installed = [
            h for h in ss.LOG.handlers if not isinstance(h, logging.NullHandler)
        ]
        self.assertEqual(len(installed), 1, "重复配置不应叠加 handler")

    def test_level_filtering_and_quiet(self):
        stream = self._stream()
        ss.setup_logging(level="INFO", stream=stream)
        ss.LOG.info("info-line")
        ss.LOG.debug("debug-line")
        output = stream.getvalue()
        self.assertIn("info-line", output)
        self.assertNotIn("debug-line", output)

        stream = self._stream()
        ss.setup_logging(quiet=True, stream=stream)
        ss.LOG.info("info-hidden")
        ss.LOG.warning("warn-shown")
        output = stream.getvalue()
        self.assertNotIn("info-hidden", output)
        self.assertIn("warn-shown", output)

    def test_verbose_selects_debug(self):
        stream = self._stream()
        level = ss.setup_logging(verbose=2, stream=stream)
        self.assertEqual(level, logging.DEBUG)
        ss.LOG.debug("debug-shown")
        self.assertIn("debug-shown", stream.getvalue())

    def test_single_verbose_is_debug(self):
        self.assertEqual(ss.setup_logging(verbose=1, stream=self._stream()), logging.DEBUG)

    def test_default_level_is_info(self):
        """默认显示过程与结果摘要,不显示请求明细。"""
        stream = self._stream()
        level = ss.setup_logging(stream=stream)
        self.assertEqual(level, logging.INFO)
        ss.LOG.info("info-shown")
        ss.LOG.debug("debug-hidden")
        ss.notice("notice-shown")
        output = stream.getvalue()
        self.assertIn("info-shown", output)
        self.assertNotIn("debug-hidden", output)
        self.assertIn("notice-shown", output)

    def test_quiet_hides_notice_too(self):
        stream = self._stream()
        ss.setup_logging(quiet=True, stream=stream)
        ss.notice("notice-hidden")
        ss.LOG.warning("warn-shown")
        output = stream.getvalue()
        self.assertNotIn("notice-hidden", output)
        self.assertIn("warn-shown", output)

    def test_parse_notice_level(self):
        self.assertEqual(ss.parse_level("notice"), ss.NOTICE_LEVEL)
        self.assertEqual(ss.parse_level("NOTICE"), ss.NOTICE_LEVEL)

    def test_explicit_level_beats_verbose(self):
        level = ss.setup_logging(level="WARNING", verbose=True, stream=self._stream())
        self.assertEqual(level, logging.WARNING)

    def test_child_logger_override_passes_through_global_info(self):
        """handler 不能设级别,否则子模块 DEBUG 会被全局 INFO 挡掉。"""
        stream = self._stream()
        ss.setup_logging(level="INFO", stream=stream, level_overrides=["http=DEBUG"])
        ss.LOG_HTTP.debug("http-debug")
        ss.LOG.info("root-info")
        output = stream.getvalue()
        self.assertIn("http-debug", output)
        self.assertIn("root-info", output)

    def test_level_override_accepts_full_logger_name(self):
        stream = self._stream()
        ss.setup_logging(
            level="WARNING", stream=stream,
            level_overrides=["spaceship_api.health=DEBUG"],
        )
        ss.LOG_HEALTH.debug("health-debug")
        self.assertIn("health-debug", stream.getvalue())

    def test_json_logs_are_parseable(self):
        stream = self._stream()
        ss.setup_logging(level="INFO", json_logs=True, stream=stream)
        ss.LOG.warning("disk %s", "full")
        payload = json.loads(stream.getvalue().strip())
        self.assertEqual(payload["level"], "WARNING")
        self.assertEqual(payload["message"], "disk full")
        self.assertEqual(payload["logger"], "spaceship_api")
        self.assertIn("ts", payload)

    def test_json_logs_include_traceback(self):
        stream = self._stream()
        ss.setup_logging(level="INFO", json_logs=True, stream=stream)
        try:
            raise RuntimeError("kaboom")
        except RuntimeError:
            ss.LOG.exception("failed")
        payload = json.loads(stream.getvalue().strip())
        self.assertIn("RuntimeError", payload["exception"])

    def test_color_formatter_pads_and_colors(self):
        record = logging.LogRecord(
            "spaceship_api", logging.INFO, __file__, 1, "hi", None, None
        )
        plain = ss._ColorFormatter("%(levelname)s|%(message)s", "%H:%M:%S", use_color=False)
        self.assertEqual(plain.format(record), "INFO   |hi")

        colored = ss._ColorFormatter("%(levelname)s|%(message)s", "%H:%M:%S", use_color=True)
        text = colored.format(record)
        self.assertIn("\x1b[", text)
        self.assertIn("INFO", text)
        # 原 record 不应被改写
        self.assertEqual(record.levelname, "INFO")

    def test_no_color_when_stream_is_not_a_tty(self):
        stream = self._stream()
        ss.setup_logging(level="INFO", stream=stream)
        ss.LOG.info("plain")
        self.assertNotIn("\x1b[", stream.getvalue())

    def test_noisy_third_party_loggers_suppressed(self):
        ss.setup_logging(level="DEBUG", stream=self._stream())
        for name in ss._NOISY_LOGGERS:
            self.assertGreaterEqual(
                logging.getLogger(name).level, logging.WARNING, name
            )

    def test_rotating_file_handler_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "logs", "ss.log")
            ss.setup_logging(
                level="INFO", log_file=path, max_bytes=1024, backups=2,
                stream=self._stream(),
            )
            try:
                handlers = [
                    h
                    for h in ss.LOG.handlers
                    if isinstance(h, logging.handlers.RotatingFileHandler)
                ]
                self.assertEqual(len(handlers), 1)
                self.assertEqual(handlers[0].backupCount, 2)
                self.assertEqual(handlers[0].maxBytes, 1024)
                ss.LOG.info("to-file")
                handlers[0].flush()
                with open(path, encoding="utf-8") as fh:
                    self.assertIn("to-file", fh.read())
            finally:
                # Windows 上必须先关句柄,否则临时目录删不掉
                ss._clear_handlers()

    def test_invalid_level_raises(self):
        with self.assertRaises(ValueError):
            ss.setup_logging(level="NOT_A_LEVEL", stream=self._stream())
        with self.assertRaises(ValueError):
            ss.setup_logging(level_overrides=["http=NOPE"], stream=self._stream())
        with self.assertRaises(ValueError):
            ss.setup_logging(level_overrides=["badformat"], stream=self._stream())

    def test_parse_level_aliases(self):
        self.assertEqual(ss.parse_level("warn"), logging.WARNING)
        self.assertEqual(ss.parse_level("dbg"), logging.DEBUG)
        self.assertEqual(ss.parse_level("30"), logging.WARNING)
        self.assertIsNone(ss.parse_level("nope", default=None))


class TestLoggingCli(unittest.TestCase):
    """CLI 层的日志开关。"""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.config = os.path.join(self.tmpdir, "spaceship_config.json")
        with open(self.config, "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "account": "a",
                    "accounts": [{"account": "a", "api_key": "k", "api_secret": "s"}],
                },
                fh,
            )

    def tearDown(self):
        import shutil

        shutil.rmtree(self.tmpdir, ignore_errors=True)
        ss._clear_handlers()
        ss.LOG.setLevel(logging.NOTSET)
        ss._reset_child_levels()

    def _run(self, argv, router):
        original = ss.APIClient._build_session
        ss.APIClient._build_session = lambda self: FakeSession(router)  # type: ignore[assignment]
        out, err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = ss.main(["--config", self.config, *argv])
        finally:
            ss.APIClient._build_session = original  # type: ignore[assignment]
        return code, out.getvalue(), err.getvalue()

    def _router(self):
        return lambda m, u, k: _ok({"items": [{"name": "a.com"}], "total": 1})

    def test_default_logging_hides_http_debug(self):
        code, _, err = self._run(["list-domains"], self._router())
        self.assertEqual(code, ss.EXIT_OK)
        self.assertNotIn("-> 200", err)

    def test_default_output_shows_progress_but_not_http_for_plain_listing(self):
        """默认 INFO:过程日志可见,请求明细(DEBUG)仍隐藏。"""
        code, out, err = self._run(["list-domains", "--names-only"], self._router())
        self.assertEqual(code, ss.EXIT_OK)
        self.assertEqual(out.strip(), "a.com")
        self.assertIn("拉取域名", err)
        self.assertNotIn("-> 200", err)

    def test_bulk_listing_shows_stage_progress_by_default(self):
        code, _, err = self._run(
            ["list-domains", "--all", "--status", "normal"], self._router()
        )
        self.assertEqual(code, ss.EXIT_OK)
        self.assertIn("开始查询域名", err)
        self.assertIn("拉取域名:第 1 页", err)
        self.assertIn("过滤完成", err)

    def test_all_accounts_shows_stage_progress_by_default(self):
        code, _, err = self._run(
            ["list-domains", "--all-accounts", "--status", "normal"], self._router()
        )
        self.assertEqual(code, ss.EXIT_OK)
        self.assertIn("账号=全部(1)", err)
        self.assertIn("拉取完成:1/1 个账号", err)
        self.assertIn("最近完成:a(1 个)", err)

    def test_v_shows_http_detail(self):
        code, _, err = self._run(["-v", "list-domains", "--all"], self._router())
        self.assertEqual(code, ss.EXIT_OK)
        self.assertIn("拉取域名", err)
        self.assertIn("-> 200", err)  # -v 提升到 DEBUG

    def test_vv_shows_http_detail(self):
        code, _, err = self._run(["-vv", "list-domains", "--all"], self._router())
        self.assertEqual(code, ss.EXIT_OK)
        self.assertIn("-> 200", err)

    def test_export_prints_absolute_path(self):
        """写文件后必须在最后给出绝对路径。"""
        raw = os.path.join(self.tmpdir, "sub", "..", "out.csv")
        code, _, err = self._run(
            ["list-domains", "--all", "--export-csv", raw], self._router()
        )
        expected = os.path.abspath(raw)
        self.assertEqual(code, ss.EXIT_OK)
        self.assertIn("已导出 1 个域名", err)
        self.assertIn(expected, err)
        self.assertEqual(err.strip().splitlines()[-1].endswith(expected), True)

    def test_json_output_prints_absolute_path(self):
        raw = os.path.join(self.tmpdir, "nested", "..", "out.json")
        code, _, err = self._run(
            ["list-domains", "--all", "--output", raw], self._router()
        )
        self.assertEqual(code, ss.EXIT_OK)
        self.assertIn(os.path.abspath(raw), err)

    def test_quiet_hides_summary(self):
        path = os.path.join(self.tmpdir, "q.csv")
        code, _, err = self._run(
            ["-q", "list-domains", "--all", "--export-csv", path], self._router()
        )
        self.assertEqual(code, ss.EXIT_OK)
        self.assertEqual(err.strip(), "")

    def test_per_module_debug_shows_http_trace(self):
        code, _, err = self._run(
            ["--log-level", "http=DEBUG", "list-domains"], self._router()
        )
        self.assertEqual(code, ss.EXIT_OK)
        self.assertIn("GET /domains -> 200", err)

    def test_quiet_keeps_stdout_data(self):
        code, out, err = self._run(["-q", "list-domains", "--names-only"], self._router())
        self.assertEqual(code, ss.EXIT_OK)
        self.assertEqual(out.strip(), "a.com")
        self.assertEqual(err.strip(), "")

    def test_json_logs_on_stderr(self):
        code, out, err = self._run(
            ["--log-json", "-v", "list-domains", "--names-only"], self._router()
        )
        self.assertEqual(code, ss.EXIT_OK)
        self.assertEqual(out.strip(), "a.com")
        for line in [x for x in err.splitlines() if x.strip()]:
            json.loads(line)  # 每行都是合法 JSON

    def test_invalid_log_level_returns_config_exit(self):
        code, _, err = self._run(["--log-level", "NOPE", "list-domains"], self._router())
        self.assertEqual(code, ss.EXIT_CONFIG)
        self.assertIn("日志配置错误", err)

    def test_log_file_created(self):
        path = os.path.join(self.tmpdir, "logs", "run.log")
        csv_path = os.path.join(self.tmpdir, "out.csv")
        code, _, _ = self._run(
            ["--log-file", path, "list-domains", "--all", "--export-csv", csv_path],
            self._router(),
        )
        self.assertEqual(code, ss.EXIT_OK)
        self.assertTrue(os.path.exists(path))
        with open(path, encoding="utf-8") as fh:
            content = fh.read()
        self.assertIn("已导出 1 个域名", content)
        self.assertIn(csv_path, content)


class TestAllAccountsPruning(unittest.TestCase):
    """--all-accounts 默认省略无命中账号,避免结果被空账号淹没。"""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.config = os.path.join(self.tmpdir, "spaceship_config.json")
        with open(self.config, "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "account": "hit",
                    "accounts": [
                        {"account": "hit", "api_key": "kh", "api_secret": "sh"},
                        {"account": "empty", "api_key": "ke", "api_secret": "se"},
                        {"account": "broken", "api_key": "kb", "api_secret": "sb"},
                    ],
                },
                fh,
            )

    def tearDown(self):
        import shutil

        shutil.rmtree(self.tmpdir, ignore_errors=True)
        ss._clear_handlers()
        ss.LOG.setLevel(logging.NOTSET)
        ss._reset_child_levels()

    def _router(self):
        def router(method, url, kwargs):
            key = kwargs["headers"]["X-API-Key"]
            if key == "kh":
                return _ok({
                    "items": [
                        {"name": "court.com", "suspensions": [{"reasonCode": "suspendCourt"}]}
                    ],
                    "total": 1,
                })
            if key == "ke":
                return _ok({"items": [], "total": 0})
            return FakeResponse(401, {"detail": "bad key"})

        return router

    def _run(self, argv):
        router = self._router()
        original = ss.APIClient._build_session
        ss.APIClient._build_session = lambda self: FakeSession(router)  # type: ignore[assignment]
        out, err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = ss.main(["--config", self.config, *argv])
        finally:
            ss.APIClient._build_session = original  # type: ignore[assignment]
        return code, out.getvalue(), err.getvalue()

    def test_empty_accounts_pruned_by_default(self):
        code, out, err = self._run(
            ["list-domains", "--all-accounts", "--suspension-reason", "suspendCourt"]
        )
        data = json.loads(out)
        # hit 有命中;broken 查询失败必须保留;empty 无命中被省略
        self.assertEqual([entry["account"] for entry in data], ["broken", "hit"])
        hit = next(e for e in data if e["account"] == "hit")
        self.assertEqual(hit["domains"]["items"][0]["name"], "court.com")
        self.assertIn("已省略", err)
        self.assertEqual(code, ss.EXIT_ERROR)  # broken 账号 401 仍算失败

    def test_include_empty_restores_all_accounts(self):
        _code, out, _ = self._run(
            ["list-domains", "--all-accounts", "--include-empty",
             "--suspension-reason", "suspendCourt"]
        )
        data = json.loads(out)
        self.assertEqual({e["account"] for e in data}, {"hit", "empty", "broken"})

    def test_failed_account_is_never_pruned(self):
        code, out, _ = self._run(["list-domains", "--all-accounts", "--status", "normal"])
        accounts = {e["account"] for e in json.loads(out)}
        self.assertIn("broken", accounts, "查询失败的账号必须保留")
        self.assertNotIn("empty", accounts)
        self.assertEqual(code, ss.EXIT_ERROR)

    def test_notice_reports_omitted_count(self):
        _, _, err = self._run(
            ["list-domains", "--all-accounts", "--suspension-reason", "suspendCourt"]
        )
        self.assertIn("另有 1 个账号无命中已省略", err)

    def test_csv_export_reports_account_count(self):
        path = os.path.join(self.tmpdir, "court.csv")
        _code, _, err = self._run(
            ["list-domains", "--all-accounts", "--suspension-reason", "suspendCourt",
             "--export-csv", path]
        )
        self.assertIn("来自 1 个账号", err)
        self.assertIn(os.path.abspath(path), err)
        with open(path, encoding="utf-8-sig") as fh:
            rows = list(__import__("csv").DictReader(fh))
        self.assertEqual([r["name"] for r in rows], ["court.com"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
