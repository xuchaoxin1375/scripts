from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any, ClassVar

import pytest

from wp_site_deploy.logging_utils import StageLogger
from wp_site_deploy.models import ZoneState
from wp_site_deploy.registrars import engine, registry
from wp_site_deploy.registrars.base import (
    RegistrarAuthError,
    RegistrarConfigError,
    RegistrarConnectionError,
    RegistrarDnssecResult,
    RegistrarDnssecSnapshot,
    RegistrarDomain,
    RegistrarError,
    RegistrarProvider,
    RegistrarRateLimitError,
    RegistrarUpdateResult,
)
from wp_site_deploy.registrars.options import specs_from_options
from wp_site_deploy.registrars.providers import (
    hostinger,
    namesilo,
    openprovider,
    ultahost,
)
from wp_site_deploy.registrars.providers._common import (
    HttpResult,
    RequestGuard,
    account_config_candidates,
    load_config_records,
    normalize_header,
)


def _json_result(
    data: Any,
    status: int = 200,
    headers: dict[str, str] | None = None,
) -> HttpResult:
    text = json.dumps(data, ensure_ascii=False)
    return HttpResult(
        status=status,
        text=text,
        data=data,
        headers=headers or {"content-type": "application/json"},
    )


class FakeTransport:
    def __init__(self, handler: Any) -> None:
        self.handler = handler
        self.calls: list[dict[str, Any]] = []
        self.closed = False

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, Any] | None = None,
        json_body: Any = None,
        proxies: Mapping[str, str] | None = None,
    ) -> HttpResult:
        call = {
            "method": method,
            "url": url,
            "headers": dict(headers or {}),
            "params": dict(params or {}),
            "json_body": json_body,
            "proxies": dict(proxies) if proxies else None,
        }
        self.calls.append(call)
        result = self.handler(call)
        if isinstance(result, HttpResult):
            return result
        return _json_result(result)

    def close(self) -> None:
        self.closed = True


def _logger() -> StageLogger:
    import logging

    logger = logging.getLogger("wp_site_deploy.tests.registrar_providers")
    logger.addHandler(logging.NullHandler())
    return StageLogger(logger, "NS")


def test_request_guard_paces_and_trips_on_auth_or_rate_limit() -> None:
    now = [0.0]
    sleeps: list[float] = []

    def clock() -> float:
        return now[0]

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    guard = RequestGuard(1.0, clock=clock, sleep=sleep)
    with guard.slot():
        now[0] += 0.2
    with guard.slot():
        pass
    assert sleeps == [pytest.approx(0.8)]

    guard.trip(RegistrarAuthError("bad key"))
    with pytest.raises(RegistrarAuthError, match="bad key"), guard.slot():
        pass
    assert len(sleeps) == 1

    guard2 = RequestGuard(0.0)
    guard2.trip(RegistrarRateLimitError("slow down"))
    with pytest.raises(RegistrarRateLimitError, match="slow down"), guard2.slot():
        pass


def test_config_records_and_domain_accounts_candidates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DEPLOY_CONFIGS", str(tmp_path))
    accounts_dir = tmp_path / "domain_accounts"
    accounts_dir.mkdir()
    hostinger_csv = accounts_dir / "hostiginer.csv"
    hostinger_csv.write_text(
        "account,password,api_token\nacct-h1,ignored,h-token-1\n",
        encoding="utf-8",
    )
    namesilo_csv = accounts_dir / "namesilo.csv"
    namesilo_csv.write_text(
        "account,password,api_key\nacct-n1,ignored,n-key-1\n",
        encoding="utf-8",
    )
    openprovider_csv = accounts_dir / "openprovider.csv"
    openprovider_csv.write_text(
        "account,password,endpoint\nuser@example.com,secret,\n",
        encoding="utf-8",
    )
    ultahost_json = accounts_dir / "ultahost.json"
    ultahost_json.write_text(
        json.dumps(
            {
                "account": "acct-u1",
                "password": "ignored",
                "api_key": "u-key-1",
                "endpoint": "https://bill.ultahost.com/client-api/v1",
            }
        ),
        encoding="utf-8",
    )

    records = load_config_records(hostinger_csv, label="Hostinger")
    assert records[0][normalize_header("api_token")] == "h-token-1"
    assert normalize_header("api-key") == "apikey"

    hostinger_accounts = hostinger._parse_accounts(
        load_config_records(hostinger_csv, label="Hostinger"), hostinger_csv
    )
    assert hostinger_accounts == [
        hostinger.HostingerAccount(name="acct-h1", token="h-token-1")
    ]
    namesilo_accounts = namesilo._parse_accounts(
        load_config_records(namesilo_csv, label="NameSilo"), namesilo_csv
    )
    assert namesilo_accounts[0].api_key == "n-key-1"
    op_accounts = openprovider._parse_accounts(
        load_config_records(openprovider_csv, label="OpenProvider"),
        openprovider_csv,
    )
    assert op_accounts[0].username == "user@example.com"
    assert op_accounts[0].password == "secret"
    assert op_accounts[0].endpoint == "https://api.openprovider.eu/v1"
    u_accounts = ultahost._parse_accounts(
        load_config_records(ultahost_json, label="Ultahost"), ultahost_json
    )
    assert u_accounts[0].name == "acct-u1"
    assert u_accounts[0].api_key == "u-key-1"

    assert hostinger_csv in account_config_candidates("hostinger", aliases=("hostiginer",))
    assert accounts_dir / "namesilo.csv" in account_config_candidates("namesilo")

    bad = tmp_path / "bad.csv"
    bad.write_text("account,password\nacct,secret\n", encoding="utf-8")
    with pytest.raises(RegistrarConfigError):
        hostinger._parse_accounts(
            load_config_records(bad, label="Hostinger"), bad
        )


def test_load_config_records_accepts_gbk_csv_and_json(tmp_path: Path) -> None:
    csv_path = tmp_path / "hostinger_gbk.csv"
    csv_path.write_bytes(
        "account,api_token\n账号1,token-1\n".encode("gbk")
    )
    records = load_config_records(csv_path, label="Hostinger")
    assert any("账号1" in record.values() for record in records)

    json_path = tmp_path / "ultahost_gbk.json"
    json_path.write_bytes(
        json.dumps(
            {"account": "账号2", "api_key": "key-2"},
            ensure_ascii=False,
        ).encode("gbk")
    )
    records = load_config_records(json_path, label="Ultahost")
    assert any("账号2" in record.values() for record in records)


def test_openprovider_endpoint_validation_and_account_selection(tmp_path: Path) -> None:
    with pytest.raises(RegistrarConfigError, match="https"):
        openprovider._normalize_endpoint("http://api.openprovider.eu")
    with pytest.raises(RegistrarConfigError, match="主机不受支持"):
        openprovider._normalize_endpoint("https://evil.example.com")
    assert (
        openprovider._normalize_endpoint("api.sandbox.openprovider.nl")
        == "https://api.sandbox.openprovider.nl/v1"
    )

    config = tmp_path / "openprovider.csv"
    config.write_text(
        "account,password,endpoint\nuser@example.com,secret,\n",
        encoding="utf-8",
    )
    # create_provider 在构造时校验指定账号是否存在
    with pytest.raises(RegistrarConfigError, match="不存在账号"):
        openprovider.create_provider(config, "missing")


def test_hostinger_find_update_readback_mismatch_and_circuit() -> None:
    detail_state = {
        "owned.com": {
            "domain": "owned.com",
            "status": "active",
            "name_servers": {
                "ns1": "old1.example.net",
                "ns2": "old2.example.net",
                "ns3": "",
            },
        },
        "mismatch.com": {
            "domain": "mismatch.com",
            "status": "active",
            "name_servers": {
                "ns1": "old1.example.net",
                "ns2": "old2.example.net",
            },
        },
    }

    def handler(call: dict[str, Any]) -> Any:
        url = str(call["url"])
        if call["method"] == "GET" and url.endswith("/portfolio"):
            return _json_result(
                [
                    {"domain": "owned.com", "status": "active"},
                    {"domain": "mismatch.com", "status": "active"},
                ]
            )
        if call["method"] == "GET" and url.endswith("/portfolio/missing.com"):
            return _json_result({"message": "not found"}, status=404)
        for name in ("owned.com", "mismatch.com"):
            if url.endswith(f"/portfolio/{name}"):
                return _json_result(detail_state[name])
        if call["method"] == "PUT" and url.endswith("/portfolio/owned.com/nameservers"):
            detail_state["owned.com"]["name_servers"] = {
                "ns1": "ns1.example.net",
                "ns2": "ns2.example.net",
            }
            return _json_result({}, status=200)
        if call["method"] == "PUT" and url.endswith("/portfolio/mismatch.com/nameservers"):
            return _json_result({}, status=200)
        raise AssertionError(f"unexpected call: {call}")

    transport = FakeTransport(handler)
    provider = hostinger.HostingerProvider(
        [hostinger.HostingerAccount("acc1", "token-123")],
        transport=transport,
        request_interval=0.0,
    )
    found = provider.find_domain("owned.com")
    assert found is not None
    assert found.account == "acc1"
    assert found.nameservers == ("old1.example.net", "old2.example.net")
    calls_after_lookup = len(transport.calls)
    assert provider.find_domain("owned.com") is not None
    assert len(transport.calls) == calls_after_lookup
    assert provider.find_domain("missing.com") is None

    updated = provider.update_nameservers(
        "owned.com", ["ns1.example.net", "ns2.example.net"], account="acc1"
    )
    assert updated == RegistrarUpdateResult(
        verified=True,
        nameservers=("ns1.example.net", "ns2.example.net"),
    )
    put_call = next(c for c in transport.calls if c["method"] == "PUT")
    assert put_call["json_body"] == {
        "ns1": "ns1.example.net",
        "ns2": "ns2.example.net",
    }
    assert put_call["headers"]["Authorization"] == "Bearer token-123"

    mismatch = provider.update_nameservers(
        "mismatch.com", ["ns1.example.net", "ns2.example.net"], account="acc1"
    )
    assert mismatch.verified is False
    assert mismatch.nameservers == ("old1.example.net", "old2.example.net")
    assert "不一致" in mismatch.message

    count = len(transport.calls)
    with pytest.raises(RegistrarError, match="最多支持 4 个"):
        provider.update_nameservers(
            "owned.com",
            ["ns1.example.net", "ns2.example.net", "ns3.example.net", "ns4.example.net", "ns5.example.net"],
            account="acc1",
        )
    assert len(transport.calls) == count

    auth_transport = FakeTransport(
        lambda _call: _json_result({"message": "bad token"}, status=401)
    )
    auth_provider = hostinger.HostingerProvider(
        [hostinger.HostingerAccount("acc1", "bad")],
        transport=auth_transport,
        request_interval=0.0,
    )
    with pytest.raises(RegistrarAuthError):
        auth_provider.find_domain("owned.com")
    with pytest.raises(RegistrarAuthError):
        auth_provider.find_domain("other.com")
    assert len(auth_transport.calls) == 1
    provider.close()
    assert transport.closed is True


def test_namesilo_business_codes_update_readback_and_secret_redaction() -> None:
    nameserver_state = {
        "owned.com": ["OLD1.example.net.", "old2.example.net"],
    }

    def handler(call: dict[str, Any]) -> Any:
        url = str(call["url"])
        operation = url.rsplit("/", 1)[-1]
        params = call["params"]
        if operation == "listDomains":
            return _json_result(
                {
                    "reply": {
                        "code": 300,
                        "detail": "success",
                        "domains": [
                            {"domain": "owned.com"},
                            {"domain": "missing.com"},
                            {"domain": "auth.com"},
                        ],
                        "pager": {"total": 3},
                    }
                }
            )
        if operation == "getDomainInfo":
            domain = params.get("domain")
            if domain == "owned.com":
                return _json_result(
                    {
                        "reply": {
                            "code": 300,
                            "detail": "success",
                            "nameservers": {
                                "nameserver": list(
                                    nameserver_state["owned.com"]
                                )
                            },
                        }
                    }
                )
            if domain == "missing.com":
                return _json_result({"reply": {"code": 200, "detail": "not found"}})
            if domain == "auth.com":
                return _json_result({"reply": {"code": 110, "detail": "bad key"}})
            raise AssertionError(domain)
        if operation == "changeNameServers":
            assert params["domain"] == "owned.com"
            nameserver_state["owned.com"] = [params["ns1"], params["ns2"]]
            return _json_result({"reply": {"code": 300, "detail": "success"}})
        raise AssertionError(call)

    transport = FakeTransport(handler)
    provider = namesilo.NamesiloProvider(
        [namesilo.NamesiloAccount("acc1", "n-key-secret")],
        transport=transport,
        request_interval=0.0,
        base_url="https://www.namesilo.com/apibatch",
    )
    found = provider.find_domain("owned.com")
    assert found is not None
    assert found.nameservers == ("old1.example.net", "old2.example.net")
    assert provider.find_domain("missing.com") is None

    updated = provider.update_nameservers(
        "owned.com", ["ns1.example.net", "ns2.example.net"], account="acc1"
    )
    assert updated.verified is True
    assert updated.nameservers == ("ns1.example.net", "ns2.example.net")
    write_call = next(
        c for c in transport.calls if str(c["url"]).endswith("/changeNameServers")
    )
    assert write_call["params"]["version"] == "1"
    assert write_call["params"]["type"] == "json"
    assert write_call["params"]["ns1"] == "ns1.example.net"
    assert write_call["params"]["ns2"] == "ns2.example.net"

    auth_provider = namesilo.NamesiloProvider(
        [namesilo.NamesiloAccount("acc1", "super-secret-key")],
        transport=transport,
        request_interval=0.0,
    )
    with pytest.raises(RegistrarAuthError) as excinfo:
        auth_provider.find_domain("auth.com")
    assert "super-secret-key" not in str(excinfo.value)
    calls = len(transport.calls)
    with pytest.raises(RegistrarAuthError):
        auth_provider.find_domain("owned.com")
    assert len(transport.calls) == calls
    provider.close()


def test_namesilo_account_hint_queries_directly_without_listing_domains() -> None:
    def handler(call: dict[str, Any]) -> Any:
        operation = str(call["url"]).rsplit("/", 1)[-1]
        if operation == "listDomains":
            raise AssertionError("账号提示命中时不应拉取完整域名列表")
        if operation == "getDomainInfo":
            if call["params"].get("key") == "key-a":
                return _json_result(
                    {
                        "reply": {
                            "code": 300,
                            "detail": "success",
                            "nameservers": {
                                "nameserver": [
                                    "old1.example.net",
                                    "old2.example.net",
                                ]
                            },
                        }
                    }
                )
            return _json_result({"reply": {"code": 200, "detail": "not found"}})
        raise AssertionError(call)

    provider = namesilo.NamesiloProvider(
        [
            namesilo.NamesiloAccount("acc-a", "key-a"),
            namesilo.NamesiloAccount("acc-b", "key-b"),
        ],
        transport=FakeTransport(handler),
        request_interval=0.0,
    )
    found = provider.find_domain_with_account_hint("owned.com", "acc-a")
    assert found is not None
    assert found.account == "acc-a"
    assert found.nameservers == ("old1.example.net", "old2.example.net")


def test_namesilo_account_hint_unknown_account_falls_back_to_full_lookup() -> None:
    def handler(call: dict[str, Any]) -> Any:
        operation = str(call["url"]).rsplit("/", 1)[-1]
        if operation == "listDomains":
            return _json_result(
                {
                    "reply": {
                        "code": 300,
                        "detail": "success",
                        "domains": [{"domain": "owned.com"}],
                        "pager": {"total": 1},
                    }
                }
            )
        if operation == "getDomainInfo":
            return _json_result(
                {
                    "reply": {
                        "code": 300,
                        "detail": "success",
                        "nameservers": {
                            "nameserver": ["old1.example.net", "old2.example.net"]
                        },
                    }
                }
            )
        raise AssertionError(call)

    provider = namesilo.NamesiloProvider(
        [namesilo.NamesiloAccount("acc-a", "key-a")],
        transport=FakeTransport(handler),
        request_interval=0.0,
    )
    found = provider.find_domain_with_account_hint("owned.com", "other")
    assert found is not None
    assert found.account == "acc-a"


def test_namesilo_5xx_circuit_breaker_fast_fails() -> None:
    transport = FakeTransport(
        lambda _call: HttpResult(
            status=502,
            text="<html><title>namesilo.com | 502: Bad gateway</title></html>",
            data=None,
            headers={"content-type": "text/html"},
        )
    )
    provider = namesilo.NamesiloProvider(
        [namesilo.NamesiloAccount("acc1", "secret-key")],
        transport=transport,
        request_interval=0.0,
        service_failure_threshold=1,
    )
    with pytest.raises(RegistrarConnectionError) as first:
        provider.find_domain("owned.example.com")
    assert "熔断" in str(first.value)
    calls_after_first = len(transport.calls)
    assert calls_after_first == 1
    with pytest.raises(RegistrarConnectionError) as second:
        provider.find_domain("other.example.com")
    assert "熔断" in str(second.value)
    assert len(transport.calls) == calls_after_first
    provider.close()


def test_namesilo_readback_failure_marks_unverified() -> None:
    def handler(call: dict[str, Any]) -> Any:
        operation = str(call["url"]).rsplit("/", 1)[-1]
        if operation == "listDomains":
            return _json_result(
                {
                    "reply": {
                        "code": 300,
                        "detail": "success",
                        "domains": [{"domain": "owned.com"}],
                        "pager": {"total": 1},
                    }
                }
            )
        if operation == "changeNameServers":
            return _json_result({"reply": {"code": 300, "detail": "success"}})
        if operation == "getDomainInfo":
            return _json_result({"reply": {"code": 108, "detail": "busy"}})
        raise AssertionError(call)

    provider = namesilo.NamesiloProvider(
        [namesilo.NamesiloAccount("acc1", "key")],
        transport=FakeTransport(handler),
        request_interval=0.0,
    )
    # 写入前不查询；update 内部只做写入后回读
    result = provider.update_nameservers(
        "owned.com", ["ns1.example.net", "ns2.example.net"], account="acc1"
    )
    assert result.verified is False
    assert "回读失败" in result.message


def test_openprovider_token_cache_update_ns_group_and_relogin() -> None:
    logins = {"count": 0}
    token_sequence = ["token-1", "token-2"]
    detail_state = {
        "domain": {"name": "example", "extension": "com"},
        "id": 123,
        "name_servers": [
            {"seq_nr": 1, "name": "old1.example.net"},
            {"seq_nr": 2, "name": "old2.example.net"},
        ],
        "ns_group": "legacy-group",
    }

    def handler(call: dict[str, Any]) -> Any:
        url = str(call["url"])
        if url.endswith("/auth/login"):
            logins["count"] += 1
            token = token_sequence[min(logins["count"] - 1, len(token_sequence) - 1)]
            return _json_result(
                {"code": 0, "desc": "ok", "data": {"token": token}}
            )
        if call["method"] == "GET" and url.endswith("/domains"):
            assert call["headers"]["Authorization"] == "Bearer token-1"
            return _json_result(
                {
                    "code": 0,
                    "desc": "ok",
                    "data": {
                        "results": [
                            detail_state
                            | {
                                "name_servers": [
                                    {"seq_nr": 2, "name": "old2.example.net"},
                                    {"seq_nr": 1, "name": "old1.example.net"},
                                ],
                                "ns_group": "legacy-group",
                            }
                        ],
                        "total": 1,
                    },
                }
            )
        if call["method"] == "PUT" and url.endswith("/domains/123"):
            body = call["json_body"]
            assert body["ns_group"] == ""
            assert body["name_servers"] == [
                {"name": "ns1.example.net", "seq_nr": 1},
                {"name": "ns2.example.net", "seq_nr": 2},
            ]
            detail_state["name_servers"] = [
                {"seq_nr": 1, "name": "ns1.example.net"},
                {"seq_nr": 2, "name": "ns2.example.net"},
            ]
            detail_state["ns_group"] = ""
            return _json_result({"code": 0, "desc": "ok", "data": {"id": 123}})
        if call["method"] == "GET" and url.endswith("/domains/123"):
            return _json_result(
                {"code": 0, "desc": "ok", "data": detail_state}
            )
        raise AssertionError(call)

    transport = FakeTransport(handler)
    account = openprovider.OpenProviderAccount(
        name="acc1",
        username="user@example.com",
        password="secret",
        token="",
        endpoint="https://api.openprovider.eu/v1",
    )
    provider = openprovider.OpenProviderProvider(
        [account], transport=transport, request_interval=0.0
    )
    found = provider.find_domain("example.com")
    assert found is not None
    assert found.account == "acc1"
    assert found.nameservers == ("old1.example.net", "old2.example.net")
    assert provider.find_domain("other.com") is None
    list_calls = [c for c in transport.calls if str(c["url"]).endswith("/domains")]
    assert len(list_calls) == 1
    assert logins["count"] == 1

    result = provider.update_nameservers(
        "example.com", ["ns1.example.net", "ns2.example.net"], account="acc1"
    )
    assert result.verified is True
    assert result.nameservers == ("ns1.example.net", "ns2.example.net")
    assert logins["count"] == 1

    # 401 时用户名/密码模式清除缓存并重新登录一次
    relogin_calls = {"domains": 0}

    def relogin_handler(call: dict[str, Any]) -> Any:
        url = str(call["url"])
        if url.endswith("/auth/login"):
            logins["count"] += 1
            return _json_result(
                {"code": 0, "desc": "ok", "data": {"token": "fresh-token"}}
            )
        if url.endswith("/domains"):
            relogin_calls["domains"] += 1
            if relogin_calls["domains"] == 1:
                return _json_result({"code": 0, "desc": "expired"}, status=401)
            assert call["headers"]["Authorization"] == "Bearer fresh-token"
            return _json_result(
                {
                    "code": 0,
                    "desc": "ok",
                    "data": {"results": [], "total": 0},
                }
            )
        raise AssertionError(call)

    login_count_before = logins["count"]
    relogin_provider = openprovider.OpenProviderProvider(
        [account],
        transport=FakeTransport(relogin_handler),
        request_interval=0.0,
    )
    assert relogin_provider.find_domain("none.com") is None
    assert logins["count"] == login_count_before + 2
    assert relogin_provider.find_domain("none.com") is None


@pytest.mark.parametrize(
    ("item", "expected"),
    [
        ({"is_dnssec_enabled": True, "dnssec": "signedDelegation"}, "enabled"),
        ({"is_dnssec_enabled": True, "dnssec": "unsigned"}, "enabled"),
        ({"is_dnssec_enabled": False, "dnssec": "signedDelegation"}, "enabled"),
        ({"is_dnssec_enabled": False, "dnssec": "unsigned"}, "disabled"),
        ({"is_dnssec_enabled": False, "dnssec": None}, "disabled"),
        ({"is_dnssec_enabled": None, "dnssec": "unsigned"}, "disabled"),
        ({}, "unknown"),
        ({"is_dnssec_enabled": None, "dnssec": None}, "unknown"),
        ({"is_dnssec_enabled": "yes", "dnssec": "other"}, "unknown"),
    ],
)
def test_openprovider_dnssec_status_resolution(
    item: dict[str, Any], expected: str
) -> None:
    assert openprovider._dnssec_snapshot(item).status == expected


def _openprovider_test_account() -> openprovider.OpenProviderAccount:
    return openprovider.OpenProviderAccount(
        name="acc1",
        username="",
        password="",
        token="test-token",
        endpoint="https://api.openprovider.eu/v1",
    )


def test_openprovider_dnssec_read_disable_idempotent() -> None:
    item: dict[str, Any] = {
        "domain": {"name": "example", "extension": "com"},
        "id": 123,
        "name_servers": [
            {"seq_nr": 1, "name": "old1.example.net"},
            {"seq_nr": 2, "name": "old2.example.net"},
        ],
        "is_dnssec_enabled": True,
        "dnssec": "signedDelegation",
        "dnssec_keys": [{"flags": 257, "protocol": 3, "alg": 13, "pub_key": "abc"}],
    }
    puts: list[Any] = []

    def handler(call: dict[str, Any]) -> Any:
        url = str(call["url"])
        if call["method"] == "GET" and url.endswith("/domains"):
            return _json_result(
                {
                    "code": 0,
                    "desc": "ok",
                    "data": {"results": [dict(item)], "total": 1},
                }
            )
        if call["method"] == "GET" and url.endswith("/domains/123"):
            return _json_result({"code": 0, "desc": "ok", "data": dict(item)})
        if call["method"] == "PUT" and url.endswith("/domains/123"):
            puts.append(call["json_body"])
            item["is_dnssec_enabled"] = False
            item["dnssec"] = "unsigned"
            item["dnssec_keys"] = []
            return _json_result({"code": 0, "desc": "ok", "data": {"id": 123}})
        raise AssertionError(call)

    provider = openprovider.OpenProviderProvider(
        [_openprovider_test_account()],
        transport=FakeTransport(handler),
        request_interval=0.0,
    )
    assert provider.find_domain("example.com") is not None

    snapshot = provider.read_dnssec("example.com", account="acc1")
    assert snapshot.status == "enabled"
    assert snapshot.is_dnssec_enabled is True
    assert snapshot.dnssec == "signedDelegation"
    assert puts == []

    first = provider.disable_dnssec("example.com", account="acc1")
    assert first == RegistrarDnssecResult(
        verified=True,
        changed=True,
        before="enabled",
        readback="disabled",
    )
    assert puts == [{"is_dnssec_enabled": False, "dnssec_keys": []}]

    second = provider.disable_dnssec("example.com", account="acc1")
    assert second == RegistrarDnssecResult(
        verified=True,
        changed=False,
        before="disabled",
        readback="disabled",
    )
    assert len(puts) == 1


def test_openprovider_dnssec_disable_failure_modes() -> None:
    def build(mode: str) -> tuple[openprovider.OpenProviderProvider, list[Any]]:
        item: dict[str, Any] = {
            "domain": {"name": "example", "extension": "com"},
            "id": 123,
            "name_servers": [
                {"seq_nr": 1, "name": "old1.example.net"},
                {"seq_nr": 2, "name": "old2.example.net"},
            ],
            "is_dnssec_enabled": True,
            "dnssec": "signedDelegation",
        }
        puts: list[Any] = []

        def handler(call: dict[str, Any]) -> Any:
            url = str(call["url"])
            if call["method"] == "GET" and url.endswith("/domains"):
                return _json_result(
                    {
                        "code": 0,
                        "desc": "ok",
                        "data": {"results": [dict(item)], "total": 1},
                    }
                )
            if call["method"] == "GET" and url.endswith("/domains/123"):
                if mode == "read_fail" or (mode == "readback_fail" and puts):
                    return _json_result(
                        {"code": 500, "desc": "unavailable", "data": None},
                        status=500,
                    )
                return _json_result({"code": 0, "desc": "ok", "data": dict(item)})
            if call["method"] == "PUT" and url.endswith("/domains/123"):
                puts.append(call["json_body"])
                if mode == "reject":
                    return _json_result(
                        {"code": 0, "desc": "rejected", "data": None}, status=422
                    )
                if mode == "timeout":
                    raise RegistrarConnectionError(
                        "请求域名商 API 超时，请检查网络或代理配置。"
                    )
                if mode != "ignore_put":
                    item["is_dnssec_enabled"] = False
                    item["dnssec"] = "unsigned"
                return _json_result(
                    {"code": 0, "desc": "ok", "data": {"id": 123}}
                )
            raise AssertionError(call)

        provider = openprovider.OpenProviderProvider(
            [_openprovider_test_account()],
            transport=FakeTransport(handler),
            request_interval=0.0,
        )
        assert provider.find_domain("example.com") is not None
        return provider, puts

    provider, puts = build("reject")
    with pytest.raises(RegistrarError, match="HTTP 422"):
        provider.disable_dnssec("example.com", account="acc1")
    assert len(puts) == 1

    provider, puts = build("timeout")
    timeout_result = provider.disable_dnssec("example.com", account="acc1")
    assert timeout_result.verified is False
    assert timeout_result.changed is False
    assert timeout_result.before == "enabled"
    assert timeout_result.readback == ""
    assert "未收到响应" in timeout_result.message

    provider, puts = build("readback_fail")
    failed_readback = provider.disable_dnssec("example.com", account="acc1")
    assert failed_readback.verified is False
    assert failed_readback.before == "enabled"
    assert failed_readback.readback == ""
    assert "回读失败" in failed_readback.message

    provider, puts = build("ignore_put")
    mismatch = provider.disable_dnssec("example.com", account="acc1")
    assert mismatch.verified is False
    assert mismatch.changed is False
    assert mismatch.before == "enabled"
    assert mismatch.readback == "enabled"
    assert "未确认" in mismatch.message

    provider, puts = build("read_fail")
    with pytest.raises(RegistrarConnectionError):
        provider.read_dnssec("example.com", account="acc1")
    with pytest.raises(RegistrarConnectionError):
        provider.disable_dnssec("example.com", account="acc1")
    assert puts == []


def test_ultahost_unknown_nameservers_echo_and_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ULTAHOST_PROXY", raising=False)

    def updater(echo_matches: bool = True) -> Any:
        def handler(call: dict[str, Any]) -> Any:
            if call["method"] == "GET":
                assert call["params"]["action"] == "get_domains"
                return _json_result(
                    {
                        "status": 200,
                        "message": "ok",
                        "meta": {"total_records": 1, "has_more": False},
                        "data": [{"id": 117404, "domain": "Example.com"}],
                    }
                )
            if call["method"] == "POST":
                body = call["json_body"]
                assert body["action"] == "update_nameservers"
                assert body["domainid"] == 117404
                assert call["headers"]["x-api-key"] == "u-key"
                ns1 = "wrong.example.net" if not echo_matches else body["ns1"]
                return _json_result(
                    {
                        "status": 200,
                        "message": "ok",
                        "data": {
                            "domainid": 117404,
                            "ns1": ns1,
                            "ns2": body["ns2"],
                        },
                    }
                )
            raise AssertionError(call)

        return handler

    transport = FakeTransport(updater())
    provider = ultahost.UltahostProvider(
        [ultahost.UltahostAccount("acc1", "u-key")],
        transport=transport,
        request_interval=0.0,
    )
    found = provider.find_domain("example.com")
    assert found is not None
    assert found.nameservers == ()
    assert found.nameservers_known is False
    list_calls = len(transport.calls)
    assert provider.find_domain("example.com") is not None
    assert len(transport.calls) == list_calls

    result = provider.update_nameservers(
        "example.com", ["ns1.example.net", "ns2.example.net"], account="acc1"
    )
    assert result.verified is True
    assert "已接受名称服务器更新请求" in result.message
    assert "无回读接口" in result.message

    mismatch_provider = ultahost.UltahostProvider(
        [ultahost.UltahostAccount("acc1", "u-key")],
        transport=FakeTransport(updater(echo_matches=False)),
        request_interval=0.0,
    )
    mismatch_provider.find_domain("example.com")
    mismatch = mismatch_provider.update_nameservers(
        "example.com", ["ns1.example.net", "ns2.example.net"], account="acc1"
    )
    assert mismatch.verified is False
    assert "回显与目标不一致" in mismatch.message

    challenge = FakeTransport(
        lambda _call: HttpResult(
            status=403,
            text="<html><title>Just a moment...</title></html>",
            data=None,
            headers={
                "content-type": "text/html",
                "cf-mitigated": "challenge",
            },
        )
    )
    challenge_provider = ultahost.UltahostProvider(
        [ultahost.UltahostAccount("acc1", "u-key")],
        transport=challenge,
        request_interval=0.0,
    )
    with pytest.raises(RegistrarConnectionError, match="Cloudflare"):
        challenge_provider.find_domain("example.com")
    assert len(challenge.calls) == 1

    rate_limited = FakeTransport(
        lambda _call: _json_result(
            {
                "status": 429,
                "message": "rate limited",
                "retry_after": 30,
            },
            status=429,
        )
    )
    rate_provider = ultahost.UltahostProvider(
        [ultahost.UltahostAccount("acc1", "u-key")],
        transport=rate_limited,
        request_interval=0.0,
    )
    with pytest.raises(RegistrarRateLimitError, match="30"):
        rate_provider.find_domain("example.com")
    with pytest.raises(RegistrarRateLimitError):
        rate_provider.find_domain("example.com")
    assert len(rate_limited.calls) == 1

    monkeypatch.setenv("ULTAHOST_PROXY", "socks5://127.0.0.1:1080")
    invalid_proxy = FakeTransport(lambda _call: _json_result({}))
    proxy_provider = ultahost.UltahostProvider(
        [ultahost.UltahostAccount("acc1", "u-key")],
        transport=invalid_proxy,
        request_interval=0.0,
    )
    with pytest.raises(RegistrarConnectionError, match="ULTAHOST_PROXY 配置无效"):
        proxy_provider.find_domain("example.com")
    assert invalid_proxy.calls == []


class _ResultProvider(RegistrarProvider):
    name = "result"
    capabilities = frozenset(
        {"nameservers.read", "nameservers.update", "domains.lookup"}
    )
    nameserver_limits = (2, 6)

    def __init__(
        self,
        *,
        nameservers: tuple[str, ...] = ("old1.example.net", "old2.example.net"),
        nameservers_known: bool = True,
        update_result: RegistrarUpdateResult | None = None,
        result_value: RegistrarUpdateResult | None | object = ...,
    ) -> None:
        self.nameservers = nameservers
        self.nameservers_known = nameservers_known
        self.result = update_result
        self.result_value = result_value
        self.updates = 0

    def find_domain(self, domain: str) -> RegistrarDomain | None:
        if domain == "missing.com":
            return None
        return RegistrarDomain(
            domain=domain,
            account="acc1",
            nameservers=self.nameservers,
            nameservers_known=self.nameservers_known,
        )

    def update_nameservers(
        self, domain: str, nameservers: Any, *, account: str = ""
    ) -> RegistrarUpdateResult | None:
        self.updates += 1
        if self.result_value is not ...:
            return self.result_value  # type: ignore[return-value]
        return self.result


def test_engine_accepted_without_readback_is_updated() -> None:
    state = ZoneState(
        domain="accepted.com",
        nameservers=("ns1.example.net", "ns2.example.net"),
    )
    provider = _ResultProvider(
        nameservers=(),
        nameservers_known=False,
        update_result=RegistrarUpdateResult(
            verified=True,
            message="API 已接受更新请求（无回读接口，按成功处理）。",
        ),
    )
    summary = engine.update_nameservers(
        providers=[provider],
        states=[state],
        progress_interval=0,
        logger=_logger(),
    )
    assert state.ns_action == "updated"
    assert state.errors == []
    assert summary.updated == 1
    assert summary.unverified == 0


def test_engine_unverified_unknown_nameservers_limits_and_fallback() -> None:
    state = ZoneState(
        domain="example.com",
        nameservers=("ns1.example.net", "ns2.example.net"),
    )
    provider = _ResultProvider(
        update_result=RegistrarUpdateResult(
            verified=False, message="已受理但未回读确认。"
        )
    )
    summary = engine.update_nameservers(
        providers=[provider], states=[state], progress_interval=0, logger=_logger()
    )
    assert state.ns_action == "unverified"
    assert state.errors and "已受理但未回读确认" in state.errors[0]
    assert summary.unverified == 1
    assert summary.failed == 0
    assert summary.updated == 0

    unknown_state = ZoneState(
        domain="unknown.com",
        nameservers=("ns1.example.net", "ns2.example.net"),
    )
    unknown_provider = _ResultProvider(
        nameservers=(),
        nameservers_known=False,
        update_result=RegistrarUpdateResult(verified=True, nameservers=("ns1.example.net", "ns2.example.net")),
    )
    dry_summary = engine.update_nameservers(
        providers=[unknown_provider],
        states=[unknown_state],
        dry_run=True,
        progress_interval=0,
        logger=_logger(),
    )
    assert unknown_state.ns_action == "would-update"
    assert unknown_provider.updates == 0
    assert dry_summary.dry_run is True
    live_summary = engine.update_nameservers(
        providers=[unknown_provider],
        states=[unknown_state],
        progress_interval=0,
        logger=_logger(),
    )
    assert unknown_state.ns_action == "updated"
    assert live_summary.updated == 1

    mismatch_state = ZoneState(
        domain="example.com",
        nameservers=("ns1.example.net", "ns2.example.net"),
    )
    mismatch_provider = _ResultProvider(
        update_result=RegistrarUpdateResult(
            verified=True,
            nameservers=("old1.example.net", "old2.example.net"),
        )
    )
    engine.update_nameservers(
        providers=[mismatch_provider],
        states=[mismatch_state],
        progress_interval=0,
        logger=_logger(),
    )
    assert mismatch_state.ns_action == "unverified"
    assert "不一致" in mismatch_state.errors[0]

    limit_state = ZoneState(
        domain="example.com",
        nameservers=("ns1.example.net", "ns2.example.net"),
    )
    class _LimitProvider(_ResultProvider):
        nameserver_limits = (3, 4)

    limit_provider = _LimitProvider(update_result=RegistrarUpdateResult())
    engine.update_nameservers(
        providers=[limit_provider],
        states=[limit_state],
        progress_interval=0,
        logger=_logger(),
    )
    assert limit_state.ns_action == "error"
    assert "不符合 result 限制" in limit_state.errors[0]
    assert limit_provider.updates == 0

    fallback_state = ZoneState(
        domain="example.com",
        nameservers=("ns1.example.net", "ns2.example.net"),
    )

    class _NoReadProvider(_ResultProvider):
        capabilities = frozenset({"nameservers.update", "domains.lookup"})

    no_read = _NoReadProvider(result_value=None)
    engine.update_nameservers(
        providers=[no_read],
        states=[fallback_state],
        progress_interval=0,
        logger=_logger(),
    )
    assert fallback_state.ns_action == "unverified"
    assert "未提供 NS 回读能力" in fallback_state.errors[0]


class _DnssecProvider(RegistrarProvider):
    name = "op"
    capabilities = frozenset(
        {
            "nameservers.read",
            "nameservers.update",
            "domains.lookup",
            "dnssec.read",
            "dnssec.disable",
        }
    )
    nameserver_limits = (2, 6)

    def __init__(
        self,
        statuses: dict[str, str],
        *,
        disable_results: dict[str, RegistrarDnssecResult | Exception] | None = None,
        fail_read: set[str] | None = None,
    ) -> None:
        self.statuses = dict(statuses)
        self.disable_results = dict(disable_results or {})
        self.fail_read = set(fail_read or ())
        self.updates = 0
        self.disable_calls: list[str] = []

    def find_domain(self, domain: str) -> RegistrarDomain | None:
        if domain not in self.statuses:
            return None
        return RegistrarDomain(
            domain=domain,
            account="acc1",
            nameservers=("old1.example.net", "old2.example.net"),
        )

    def update_nameservers(
        self, domain: str, nameservers: Any, *, account: str = ""
    ) -> RegistrarUpdateResult:
        self.updates += 1
        return RegistrarUpdateResult(
            verified=True,
            nameservers=tuple(str(item) for item in nameservers),
        )

    def read_dnssec(
        self, domain: str, *, account: str = ""
    ) -> RegistrarDnssecSnapshot:
        if domain in self.fail_read:
            raise RegistrarError("dnssec read boom")
        return RegistrarDnssecSnapshot(status=self.statuses[domain])

    def disable_dnssec(
        self, domain: str, *, account: str = ""
    ) -> RegistrarDnssecResult:
        self.disable_calls.append(domain)
        outcome = self.disable_results.get(domain)
        if isinstance(outcome, Exception):
            raise outcome
        if isinstance(outcome, RegistrarDnssecResult):
            return outcome
        return RegistrarDnssecResult(
            verified=True,
            changed=True,
            before="enabled",
            readback="disabled",
        )


class _NoDnssecProvider(_DnssecProvider):
    name = "plain"
    capabilities = frozenset(
        {"nameservers.read", "nameservers.update", "domains.lookup"}
    )


def _ns_state(domain: str) -> ZoneState:
    return ZoneState(
        domain=domain,
        nameservers=("ns1.example.net", "ns2.example.net"),
    )


def test_engine_ns_gate_blocks_dnssec_risk_and_allows_override() -> None:
    blocked_provider = _DnssecProvider(
        {
            "enabled.com": "enabled",
            "unknown.com": "unknown",
            "disabled.com": "disabled",
            "broken.com": "enabled",
        },
        fail_read={"broken.com"},
    )
    states = {
        "enabled.com": _ns_state("enabled.com"),
        "unknown.com": _ns_state("unknown.com"),
        "disabled.com": _ns_state("disabled.com"),
        "broken.com": _ns_state("broken.com"),
    }
    summary = engine.update_nameservers(
        providers=[blocked_provider],
        states=list(states.values()),
        workers=1,
        progress_interval=0,
        logger=_logger(),
    )
    assert states["enabled.com"].ns_action == "blocked"
    assert states["enabled.com"].dnssec_status == "enabled"
    assert states["enabled.com"].ns_provider == "op:acc1"
    assert "已阻止更新 NS" in states["enabled.com"].errors[0]
    assert states["unknown.com"].ns_action == "blocked"
    assert states["unknown.com"].dnssec_status == "unknown"
    assert states["disabled.com"].ns_action == "updated"
    assert states["disabled.com"].dnssec_status == "disabled"
    assert states["disabled.com"].errors == []
    assert states["broken.com"].ns_action == "error"
    assert "读取 DNSSEC 状态失败" in states["broken.com"].errors[0]
    assert blocked_provider.updates == 1
    assert summary.blocked == 2
    assert summary.updated == 1
    assert summary.failed == 1

    override_provider = _DnssecProvider(
        {"enabled.com": "enabled", "unknown.com": "unknown"}
    )
    override_states = [
        _ns_state("enabled.com"),
        _ns_state("unknown.com"),
    ]
    override_summary = engine.update_nameservers(
        providers=[override_provider],
        states=override_states,
        workers=1,
        progress_interval=0,
        allow_dnssec_risk=True,
        logger=_logger(),
    )
    assert [state.ns_action for state in override_states] == ["updated", "updated"]
    assert [state.dnssec_status for state in override_states] == [
        "enabled",
        "unknown",
    ]
    assert all(state.errors == [] for state in override_states)
    assert override_provider.updates == 2
    assert override_summary.updated == 2
    assert override_summary.blocked == 0


def test_engine_process_dnssec_check_mode_and_manual_error() -> None:
    provider = _DnssecProvider(
        {
            "disabled.com": "disabled",
            "enabled.com": "enabled",
            "unknown.com": "unknown",
            "broken.com": "enabled",
        },
        fail_read={"broken.com"},
    )
    plain_provider = _NoDnssecProvider({"plain.com": "enabled"})
    states = [
        _ns_state("disabled.com"),
        _ns_state("enabled.com"),
        _ns_state("unknown.com"),
        _ns_state("broken.com"),
        _ns_state("plain.com"),
        _ns_state("missing.com"),
    ]
    summary = engine.process_dnssec(
        providers=[provider, plain_provider],
        states=states,
        workers=1,
        progress_interval=0,
        logger=_logger(),
    )
    by_domain = {state.domain: state for state in states}
    assert by_domain["disabled.com"].dnssec_action == "unchanged"
    assert by_domain["disabled.com"].dnssec_status == "disabled"
    assert by_domain["enabled.com"].dnssec_action == "would-disable"
    assert by_domain["enabled.com"].dnssec_status == "enabled"
    assert by_domain["unknown.com"].dnssec_action == "would-disable"
    assert by_domain["unknown.com"].dnssec_status == "unknown"
    assert by_domain["broken.com"].dnssec_action == "error"
    assert "dnssec read boom" in by_domain["broken.com"].errors[0]
    assert by_domain["plain.com"].dnssec_action == "manual"
    assert by_domain["plain.com"].dnssec_provider == "plain:acc1"
    assert by_domain["missing.com"].dnssec_action == "manual"
    assert by_domain["missing.com"].dnssec_provider == "manual"
    assert provider.disable_calls == []
    assert summary.total == 6
    assert summary.unchanged == 1
    assert summary.would_disable == 2
    assert summary.manual == 2
    assert summary.failed == 1
    assert summary.disable is False


def test_engine_process_dnssec_disable_mode_results() -> None:
    provider = _DnssecProvider(
        {
            "off.com": "disabled",
            "on.com": "enabled",
            "mismatch.com": "enabled",
            "broken.com": "enabled",
        },
        disable_results={
            "off.com": RegistrarDnssecResult(
                verified=True,
                changed=False,
                before="disabled",
                readback="disabled",
            ),
            "on.com": RegistrarDnssecResult(
                verified=True,
                changed=True,
                before="enabled",
                readback="disabled",
            ),
            "mismatch.com": RegistrarDnssecResult(
                verified=False,
                changed=False,
                before="enabled",
                readback="enabled",
                message="回读仍为 enabled",
            ),
            "broken.com": RegistrarError("write rejected"),
        },
    )
    states = [
        _ns_state("off.com"),
        _ns_state("on.com"),
        _ns_state("mismatch.com"),
        _ns_state("broken.com"),
    ]
    summary = engine.process_dnssec(
        providers=[provider],
        states=states,
        workers=1,
        progress_interval=0,
        disable=True,
        logger=_logger(),
    )
    by_domain = {state.domain: state for state in states}
    assert by_domain["off.com"].dnssec_action == "unchanged"
    assert by_domain["off.com"].dnssec_status == "disabled"
    assert by_domain["on.com"].dnssec_action == "disabled"
    assert by_domain["on.com"].dnssec_status == "disabled"
    assert by_domain["mismatch.com"].dnssec_action == "unverified"
    assert by_domain["mismatch.com"].dnssec_status == "enabled"
    assert "回读仍为 enabled" in by_domain["mismatch.com"].errors[0]
    assert by_domain["broken.com"].dnssec_action == "error"
    assert "write rejected" in by_domain["broken.com"].errors[0]
    assert set(provider.disable_calls) == {
        "off.com",
        "on.com",
        "mismatch.com",
        "broken.com",
    }
    assert summary.disabled == 1
    assert summary.unchanged == 1
    assert summary.unverified == 1
    assert summary.failed == 1
    assert summary.disable is True


def test_registry_discovers_new_providers_from_domain_accounts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DEPLOY_CONFIGS", str(tmp_path))
    monkeypatch.delenv("SP_CONFIG_PATH", raising=False)
    accounts = tmp_path / "domain_accounts"
    accounts.mkdir()
    (accounts / "spaceship.csv").write_text(
        "account,api_key,api_secret\nacc-sp,sp-key,sp-secret\n",
        encoding="utf-8",
    )
    (accounts / "hostiginer.csv").write_text(
        "account,password,api_token\nacc-h,ignored,h-token\n",
        encoding="utf-8",
    )
    (accounts / "namesilo.csv").write_text(
        "account,password,api_key\nacc-n,ignored,n-key\n",
        encoding="utf-8",
    )
    (accounts / "openprovider.csv").write_text(
        "account,password,endpoint\nuser@example.com,secret,\n",
        encoding="utf-8",
    )
    (accounts / "ultahost.csv").write_text(
        "account,password,api_key\nacc-u,ignored,u-key\n",
        encoding="utf-8",
    )
    (accounts / "wix.csv").write_text(
        "account,password,api_key,account_id,domains\n"
        "acc-w,ignored,w-key,11111111-1111-1111-1111-111111111111,example.com\n",
        encoding="utf-8",
    )

    providers = registry.build_providers([], discover_defaults=True)
    try:
        names = [provider.name for provider in providers]
        assert names[0] == "spaceship"
        assert set(names) == {
            "spaceship",
            "hostinger",
            "namesilo",
            "openprovider",
            "ultahost",
            "wix",
        }
    finally:
        registry.close_providers(providers)

    specs = specs_from_options(
        registrar_configs={"hostinger": str(accounts / "hostiginer.csv")},
        registrar_accounts={"hostinger": "missing"},
    )
    with pytest.raises(RegistrarConfigError):
        registry.build_providers(specs, discover_defaults=False)


def test_guarded_read_retries_transient_errors_but_not_non_retryable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dataclasses import dataclass

    from wp_site_deploy.registrars.providers import _common

    @dataclass
    class Runtime:
        name: str
        guard: RequestGuard

    monkeypatch.setattr(_common.time, "sleep", lambda _seconds: None)
    runtime = Runtime("acc1", RequestGuard(0.0))
    calls: list[int] = []

    def flaky() -> str:
        calls.append(1)
        if len(calls) == 1:
            raise RegistrarRateLimitError("slow", retry_after=0.0)
        if len(calls) == 2:
            raise RegistrarConnectionError("blip")
        return "ok"

    assert _common.guarded_read(runtime, flaky) == "ok"
    assert len(calls) == 3

    non_retryable_calls: list[int] = []

    def blocked_egress() -> None:
        non_retryable_calls.append(1)
        raise RegistrarConnectionError("challenge", retryable=False)

    with pytest.raises(RegistrarConnectionError, match="challenge"):
        _common.guarded_read(runtime, blocked_egress)
    assert len(non_retryable_calls) == 1


def test_hostinger_ambiguous_write_reconciles_by_readback() -> None:
    state = {
        "owned.com": {
            "domain": "owned.com",
            "status": "active",
            "name_servers": {
                "ns1": "ns1.example.net",
                "ns2": "ns2.example.net",
            },
        }
    }

    def handler(call: dict[str, Any]) -> Any:
        url = str(call["url"])
        if call["method"] == "GET" and url.endswith("/portfolio"):
            return _json_result([{"domain": "owned.com"}])
        if call["method"] == "GET" and url.endswith("/portfolio/owned.com"):
            return _json_result(state["owned.com"])
        if call["method"] == "PUT" and url.endswith("/nameservers"):
            raise RegistrarConnectionError("timeout")
        raise AssertionError(call)

    transport = FakeTransport(handler)
    provider = hostinger.HostingerProvider(
        [hostinger.HostingerAccount("acc1", "token")],
        transport=transport,
        request_interval=0.0,
    )
    found = provider.find_domain("owned.com")
    assert found is not None and found.nameservers == (
        "ns1.example.net",
        "ns2.example.net",
    )
    result = provider.update_nameservers(
        "owned.com", ["ns1.example.net", "ns2.example.net"], account="acc1"
    )
    assert result.verified is True
    assert "回读" in result.message
    assert sum(1 for c in transport.calls if c["method"] == "PUT") == 1


def test_ultahost_ambiguous_write_marks_unverified_without_retry() -> None:
    calls: list[str] = []

    def handler(call: dict[str, Any]) -> Any:
        if call["method"] == "GET":
            return _json_result(
                {
                    "status": 200,
                    "data": [{"id": 117404, "domain": "example.com"}],
                    "meta": {"total_records": 1, "has_more": False},
                }
            )
        calls.append(call["method"])
        return _json_result({"status": 500, "message": "upstream error"}, status=500)

    provider = ultahost.UltahostProvider(
        [ultahost.UltahostAccount("acc1", "key")],
        transport=FakeTransport(handler),
        request_interval=0.0,
    )
    provider.find_domain("example.com")
    result = provider.update_nameservers(
        "example.com", ["ns1.example.net", "ns2.example.net"], account="acc1"
    )
    assert result.verified is False
    assert "结果未知" in result.message
    assert calls == ["POST"]


def test_namesilo_ambiguous_write_reconciles_by_readback() -> None:
    state = {"nameservers": ["ns1.example.net", "ns2.example.net"]}

    def handler(call: dict[str, Any]) -> Any:
        operation = str(call["url"]).rsplit("/", 1)[-1]
        if operation == "listDomains":
            return _json_result(
                {
                    "reply": {
                        "code": 300,
                        "domains": [{"domain": "owned.com"}],
                        "pager": {"total": 1},
                    }
                }
            )
        if operation == "getDomainInfo":
            return _json_result(
                {
                    "reply": {
                        "code": 300,
                        "nameservers": {"nameserver": list(state["nameservers"])},
                    }
                }
            )
        if operation == "changeNameServers":
            raise RegistrarConnectionError("timeout")
        raise AssertionError(call)

    transport = FakeTransport(handler)
    provider = namesilo.NamesiloProvider(
        [namesilo.NamesiloAccount("acc1", "key")],
        transport=transport,
        request_interval=0.0,
    )
    provider.find_domain("owned.com")
    result = provider.update_nameservers(
        "owned.com", ["ns1.example.net", "ns2.example.net"], account="acc1"
    )
    assert result.verified is True
    assert "回读" in result.message
    assert sum(
        1 for c in transport.calls if str(c["url"]).endswith("/changeNameServers")
    ) == 1


def test_spaceship_provider_indexes_accounts_and_honors_filter() -> None:
    from wp_site_deploy.registrars.providers.spaceship import SpaceshipProvider

    class Child:
        def __init__(self, name: str, outer: Any) -> None:
            self.name = name
            self.outer = outer

        def list_domains(self, take: int = 0) -> dict[str, Any]:
            self.outer.list_calls.append(self.name)
            items = []
            if self.name == "acc2":
                items = [
                    {
                        "name": "owned.com",
                        "nameservers": {
                            "provider": "custom",
                            "hosts": ["old1.example.net", "old2.example.net"],
                        },
                    }
                ]
            return {"items": items, "total": len(items)}

        def get_nameservers(self, domain: str) -> Any:
            return self.outer.ns_state.get(domain)

    class Client:
        account = "acc1"
        accounts: ClassVar[dict[str, dict[str, str]]] = {"acc1": {}, "acc2": {}}

        def __init__(self) -> None:
            self.list_calls: list[str] = []
            self.updates: list[tuple[str, tuple[str, ...], str | None]] = []
            self.ns_state: dict[str, dict[str, Any]] = {}

        def for_account(self, name: str) -> Child:
            return Child(name, self)

        def update_nameservers(
            self,
            domain: str,
            provider: str,
            hosts: list[str],
            account: str | None = None,
        ) -> dict[str, Any]:
            self.updates.append((domain, tuple(hosts), account))
            self.ns_state[domain] = {"provider": provider, "hosts": list(hosts)}
            return {"ok": True}

    client = Client()
    provider = SpaceshipProvider(
        client, request_interval=0.0, account_filter="acc2"
    )
    found = provider.find_domain("owned.com")
    assert found is not None
    assert found.account == "acc2"
    assert found.nameservers == ("old1.example.net", "old2.example.net")
    assert client.list_calls == ["acc2"]
    assert provider.find_domain("owned.com") is found
    assert provider.find_domain("missing.com") is None
    assert client.list_calls == ["acc2"]
    result = provider.update_nameservers(
        "owned.com", ["ns1.example.net", "ns2.example.net"], account="acc2"
    )
    assert result.verified is True
    assert client.updates == [
        ("owned.com", ("ns1.example.net", "ns2.example.net"), "acc2")
    ]
