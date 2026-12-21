"""Cloudflare 安全与爬虫配置只读审计测试（标准库 unittest，无网络请求）。"""

from __future__ import annotations

import argparse
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOL_PATH = os.path.join(os.path.dirname(__file__), "..", "cloudflare_dns_tool.py")


def load_tool():
    spec = importlib.util.spec_from_file_location("cf_dns_tool_audit", TOOL_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["cf_dns_tool_audit"] = module
    spec.loader.exec_module(module)
    return module


tool = load_tool()


class FakeUpdater:
    account_name = "acct-a"

    def __init__(
        self,
        *,
        settings: list[dict] | None = None,
        records: list[dict] | None = None,
        rules: list[dict] | None = None,
        bot: dict | None = None,
        fail: set[str] | None = None,
    ) -> None:
        self.settings = settings
        self.records = records
        self.rules = rules if rules is not None else []
        self.bot = bot or {}
        self.fail = fail or set()

    def get_zone_settings(self, zone_id: str):
        if "settings" in self.fail:
            raise RuntimeError("HTTP 403, API 请求失败: forbidden")
        return self.settings if self.settings is not None else []

    def get_dns_records(self, zone_id: str, record_type=None):
        if "dns" in self.fail:
            raise RuntimeError("HTTP 403, API 请求失败: forbidden")
        return self.records if self.records is not None else []

    def get_custom_firewall_rules(self, zone_id: str):
        if "waf" in self.fail:
            raise RuntimeError("HTTP 403, API 请求失败: forbidden")
        return self.rules

    def get_bot_management_config(self, zone_id: str):
        if "bot" in self.fail:
            raise RuntimeError("HTTP 403, API 请求失败: forbidden")
        return self.bot


def good_settings() -> list[dict]:
    return [
        {"id": "browser_check", "value": "on"},
        {"id": "always_use_https", "value": "on"},
        {"id": "security_level", "value": "medium"},
    ]


def good_bot() -> dict:
    return {
        "fight_mode": False,
        "ai_search": "disabled",
        "ai_user": "disabled",
        "ai_training": "disallow",
        "bot_preference_sync_enabled": False,
        "crawler_protection": "disabled",
    }


def good_robots(zone: str = "example.com") -> bytes:
    rows = [
        "User-agent: *",
        "Disallow: /",
        "",
        f"Sitemap: https://www.{zone}/sitemap_index.xml",
        f"Sitemap: https://www.{zone}/sitemap_more.xml",
        f"Sitemap: https://www.{zone}/sitemap_new.xml",
    ]
    return ("\n".join(rows) + "\n").encode("ascii")


def zone(zone_id: str = "a" * 32, name: str = "example.com", status: str = "active"):
    return {"id": zone_id, "name": name, "status": status}


class AuditZoneSecurityTest(unittest.TestCase):
    def test_good_zone_has_no_warnings(self) -> None:
        updater = FakeUpdater(
            settings=good_settings(),
            records=[
                {"name": "example.com", "type": "A", "proxied": True},
                {"name": "www.example.com", "type": "A", "proxied": True},
            ],
            rules=[{"action": "managed_challenge", "expression": "true"}],
            bot=good_bot(),
        )
        row = tool.audit_zone_security(
            updater,
            zone(),
            robots_fetcher=lambda _zone: (200, good_robots(), ""),
        )
        self.assertEqual(row["result"], "ok", row)
        self.assertEqual(row["warnings"], "")
        self.assertEqual(row["errors"], "")
        self.assertEqual(row["dns_proxy"], "@=on,www=on")
        self.assertEqual(row["browser_check"], "on")
        self.assertEqual(row["always_use_https"], "on")
        self.assertEqual(row["security_level"], "medium")
        self.assertEqual(row["waf_rule_count"], "1")
        self.assertEqual(row["waf_actions"], "managed_challenge=1")
        self.assertEqual(row["ai_training"], "disallow")
        self.assertEqual(row["robots_ascii"], "yes")
        self.assertEqual(row["robots_sitemap_ok"], "yes")
        self.assertEqual(row["robots_managed_content"], "no")

    def test_bad_zone_collects_warnings(self) -> None:
        updater = FakeUpdater(
            settings=[
                {"id": "browser_check", "value": "off"},
                {"id": "always_use_https", "value": "off"},
                {"id": "security_level", "value": "under_attack"},
            ],
            records=[
                {"name": "example.com", "type": "A", "proxied": True},
                {"name": "www.example.com", "type": "A", "proxied": False},
            ],
            rules=[{"action": "block", "expression": "true"}],
            bot={
                "fight_mode": True,
                "ai_search": "block",
                "ai_user": "only_on_ad_pages",
                "ai_training": "disabled",
                "bot_preference_sync_enabled": True,
                "crawler_protection": "enabled",
            },
        )
        robots = (
            "User-agent: *\n"
            "Disallow: /中文/\n"
            "Sitemap: https://www.old.example/sitemap.xml\n"
            "# BEGIN Cloudflare Managed content\n"
        ).encode()
        row = tool.audit_zone_security(
            updater,
            zone(),
            robots_fetcher=lambda _zone: (200, robots, ""),
        )
        self.assertEqual(row["result"], "warn", row)
        self.assertEqual(row["errors"], "")
        for keyword in (
            "Browser Integrity Check",
            "Always Use HTTPS",
            "Under Attack Mode",
            "www 记录代理状态为 off",
            "未发现 WAF 自定义挑战规则",
            "Bot Fight Mode 已开启",
            "AI Search 策略",
            "AI Agent 策略",
            "AI Training 策略",
            "Bot Preference Sync 已开启",
            "非 ASCII",
            "Sitemap 与最终域名不一致",
            "Cloudflare 托管内容",
        ):
            self.assertIn(keyword, row["warnings"])
        self.assertEqual(row["robots_ascii"], "no")
        self.assertEqual(row["robots_sitemap_ok"], "no")
        self.assertEqual(row["robots_managed_content"], "yes")
        self.assertEqual(row["ai_labyrinth"], "enabled")

    def test_api_errors_are_reported_without_aborting(self) -> None:
        updater = FakeUpdater(fail={"settings", "dns", "waf", "bot"})
        row = tool.audit_zone_security(
            updater,
            zone(),
            robots_fetcher=lambda _zone: (0, b"", "connection timed out"),
        )
        self.assertEqual(row["result"], "error")
        for keyword in (
            "读取 zone 设置失败",
            "读取 DNS 记录失败",
            "读取 WAF 自定义规则失败",
            "读取 Bot Management 配置失败",
        ):
            self.assertIn(keyword, row["errors"])
        self.assertIn("robots.txt 读取失败", row["warnings"])
        self.assertEqual(row["robots_http_status"], "error")

    def test_non_200_robots_and_no_http_option(self) -> None:
        updater = FakeUpdater(
            settings=good_settings(),
            records=[],
            rules=[{"action": "managed_challenge"}],
            bot=good_bot(),
        )
        row = tool.audit_zone_security(
            updater,
            zone(),
            robots_fetcher=lambda _zone: (403, b"", ""),
        )
        self.assertEqual(row["robots_http_status"], "403")
        self.assertIn("robots.txt 返回 HTTP 403", row["warnings"])

        skipped = tool.audit_zone_security(updater, zone(), fetch_robots=False)
        self.assertEqual(skipped["robots_http_status"], "")
        self.assertNotIn("robots.txt", skipped["warnings"])


class RunSecurityAuditModeTest(unittest.TestCase):
    def make_args(self, **overrides):
        values = {
            "workers": 1,
            "api_max_retries": 1,
            "api_retry_base_delay": 0.0,
            "api_retry_max_sleep": 0.0,
            "zone_status": "active",
            "audit_domain": None,
            "audit_output": None,
            "audit_no_http": True,
            "request_interval": 0,
            "rate_limit_scope": "account",
        }
        values.update(overrides)
        return argparse.Namespace(**values)

    def test_filters_domain_and_writes_csv(self) -> None:
        class FakeCtorUpdater(FakeUpdater):
            def __init__(self, **kwargs):
                super().__init__(
                    settings=good_settings(),
                    records=[
                        {"name": "example.com", "type": "A", "proxied": True},
                        {"name": "www.example.com", "type": "A", "proxied": True},
                    ],
                    rules=[{"action": "managed_challenge"}],
                    bot=good_bot(),
                )

            def get_all_zones(self):
                return [zone(name="example.com"), zone(name="other.example")]

        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "audit.csv"
            args = self.make_args(
                audit_domain=["example.com"], audit_output=str(output)
            )
            with mock.patch.object(tool, "CloudflareDNSUpdater", FakeCtorUpdater):
                code = tool.run_security_audit_mode(
                    accounts=[{"name": "acct", "auth_method": "token", "token": "x"}],
                    args=args,
                    stop_event=tool.Event(),
                    rate_limiter=None,
                )
            self.assertEqual(code, 0)
            csv_text = output.read_text(encoding="utf-8-sig")
            self.assertIn("result,account,zone,zone_id", csv_text)
            self.assertIn("ok,acct-a,example.com", csv_text)
            self.assertNotIn("other.example", csv_text)

    def test_missing_requested_domain_returns_nonzero(self) -> None:
        class EmptyUpdater(FakeUpdater):
            def __init__(self, **kwargs):
                super().__init__()

            def get_all_zones(self):
                return []

        args = self.make_args(audit_domain=["missing.example"])
        with mock.patch.object(tool, "CloudflareDNSUpdater", EmptyUpdater):
            code = tool.run_security_audit_mode(
                accounts=[{"name": "acct", "auth_method": "token", "token": "x"}],
                args=args,
                stop_event=tool.Event(),
                rate_limiter=None,
            )
        self.assertEqual(code, 1)


class UpdaterAuditEndpointsTest(unittest.TestCase):
    def test_custom_firewall_rules_handles_404_and_extracts_rules(self) -> None:
        updater = object.__new__(tool.CloudflareDNSUpdater)
        with mock.patch.object(
            updater,
            "_request",
            side_effect=RuntimeError("HTTP 404, API 请求失败: not found"),
        ):
            self.assertEqual(updater.get_custom_firewall_rules("a" * 32), [])
        with mock.patch.object(
            updater,
            "_request",
            return_value={
                "result": {
                    "rules": [
                        {"action": "managed_challenge", "expression": "true"},
                        "invalid",
                    ]
                }
            },
        ):
            rules = updater.get_custom_firewall_rules("a" * 32)
        self.assertEqual(rules, [{"action": "managed_challenge", "expression": "true"}])

    def test_zone_settings_and_bot_management_normalize_shapes(self) -> None:
        updater = object.__new__(tool.CloudflareDNSUpdater)
        with mock.patch.object(
            updater,
            "_request",
            return_value={"result": [{"id": "browser_check", "value": "on"}]},
        ):
            self.assertEqual(
                updater.get_zone_settings("a" * 32),
                [{"id": "browser_check", "value": "on"}],
            )
        with mock.patch.object(
            updater, "_request", return_value={"result": {"fight_mode": False}}
        ):
            self.assertEqual(
                updater.get_bot_management_config("a" * 32), {"fight_mode": False}
            )
        with mock.patch.object(updater, "_request", return_value={"result": []}):
            self.assertEqual(updater.get_bot_management_config("a" * 32), {})


class AuditCliTest(unittest.TestCase):
    def test_parser_accepts_audit_flags(self) -> None:
        argv = [
            "cloudflare_dns_tool.py",
            "--audit-security",
            "--audit-domain",
            "example.com",
            "--audit-domain",
            "example.org",
            "--audit-output",
            "audit.csv",
            "--audit-no-http",
        ]
        with mock.patch.object(sys, "argv", argv):
            args = tool.parse_args()
        self.assertTrue(args.audit_security)
        self.assertEqual(args.audit_domain, ["example.com", "example.org"])
        self.assertEqual(args.audit_output, "audit.csv")
        self.assertTrue(args.audit_no_http)

    def test_audit_domain_requires_audit_mode(self) -> None:
        args = argparse.Namespace(
            audit_security=False,
            audit_domain=["example.com"],
            audit_output=None,
            audit_no_http=False,
            list_dns=None,
            find_domain=None,
            new_content=None,
            delete_wildcard=False,
            delete_ip=None,
            delete_zone=False,
            export=None,
            set_proxied=None,
            set_ttl=None,
            add_domain=None,
            add_record=None,
            list_zones=False,
            provision=False,
        )
        with self.assertRaises(SystemExit):
            tool.validate_action_args(args)


if __name__ == "__main__":
    unittest.main()
