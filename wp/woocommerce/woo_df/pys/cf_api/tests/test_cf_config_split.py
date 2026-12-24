"""Cloudflare 账号配置与默认参数独立加载的离线测试。"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

SCRIPT_PATH = os.path.join(
    os.path.dirname(__file__), "..", "cloudflare_dns_tool.py"
)


def load_tool():
    module_name = "cloudflare_dns_tool_cf_config_test"
    spec = importlib.util.spec_from_file_location(module_name, SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


cf = load_tool()


class CloudflareConfigSplitTest(unittest.TestCase):
    def test_csv_accounts_and_sibling_json_defaults_are_independent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            accounts_csv = os.path.join(tmp, "cf_config.csv")
            defaults_json = os.path.join(tmp, "cf_config.json")
            with open(accounts_csv, "w", encoding="utf-8") as handle:
                handle.write(
                    "account,cf_api_email,cf_api_key,default_server_ip\n"
                    "account1,user1@example.com,key-1,192.0.2.10\n"
                )
            with open(defaults_json, "w", encoding="utf-8") as handle:
                json.dump(
                    {
                        "ssl_mode": "strict",
                        "security_mode": 1,
                        "default_forward_email": "inbox@example.com",
                    },
                    handle,
                )

            accounts = cf.get_cf_accounts(accounts_csv)
            self.assertEqual(len(accounts), 1)
            self.assertEqual(accounts[0]["name"], "account1")
            self.assertEqual(accounts[0]["default_server_ip"], "192.0.2.10")
            self.assertEqual(
                cf.resolve_cf_defaults_path(accounts_csv), defaults_json
            )
            self.assertEqual(
                cf.load_cf_globals(defaults_json),
                {
                    "ssl_mode": "strict",
                    "security_mode": 1,
                    "default_forward_email": "inbox@example.com",
                },
            )

    def test_explicit_defaults_override_sibling_and_legacy_json_still_works(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            accounts_csv = os.path.join(tmp, "cf_config.csv")
            sibling = os.path.join(tmp, "cf_config.json")
            custom = os.path.join(tmp, "custom.json")
            with open(accounts_csv, "w", encoding="utf-8") as handle:
                handle.write(
                    "account,cf_api_email,cf_api_key\n"
                    "account1,user1@example.com,key-1\n"
                )
            with open(sibling, "w", encoding="utf-8") as handle:
                json.dump({"ssl_mode": "flexible"}, handle)
            with open(custom, "w", encoding="utf-8") as handle:
                json.dump({"ssl_mode": "strict"}, handle)
            self.assertEqual(
                cf.resolve_cf_defaults_path(accounts_csv, custom), custom
            )

            legacy = os.path.join(tmp, "legacy.json")
            with open(legacy, "w", encoding="utf-8") as handle:
                json.dump(
                    {
                        "ssl_mode": "flexible",
                        "accounts": {
                            "account1": {"cf_api_token": "token-1"}
                        },
                    },
                    handle,
                )
            accounts = cf.get_cf_accounts(legacy)
            self.assertEqual(accounts[0]["name"], "account1")
            self.assertEqual(accounts[0]["token"], "token-1")
            self.assertEqual(cf.resolve_cf_defaults_path(legacy), legacy)
            self.assertEqual(
                cf.load_cf_globals(legacy), {"ssl_mode": "flexible"}
            )

    def test_defaults_only_json_rejected_as_accounts_and_bad_json_raises(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            defaults_json = os.path.join(tmp, "cf_config.json")
            with open(defaults_json, "w", encoding="utf-8") as handle:
                json.dump({"ssl_mode": "flexible"}, handle)
            with (
                mock.patch.object(cf, "log_print"),
                self.assertRaises(SystemExit),
            ):
                cf.get_cf_accounts(defaults_json)

            bad_json = os.path.join(tmp, "bad.json")
            with open(bad_json, "w", encoding="utf-8") as handle:
                handle.write("{broken")
            with self.assertRaises(ValueError):
                cf.load_cf_globals(bad_json)
            with self.assertRaises(ValueError):
                cf.resolve_cf_defaults_path(
                    defaults_json, os.path.join(tmp, "missing.json")
                )
            with self.assertRaises(ValueError):
                cf.resolve_cf_defaults_path(
                    defaults_json, os.path.join(tmp, "defaults.txt")
                )

    def test_gbk_csv_json_and_provision_table_fallbacks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            accounts_csv = os.path.join(tmp, "cf_config_gbk.csv")
            defaults_json = os.path.join(tmp, "cf_config_gbk.json")
            with open(accounts_csv, "wb") as handle:
                handle.write(
                    (
                        "account,cf_api_email,cf_api_key,forward_email\n"
                        "账号1,user1@example.com,key-1,转发@example.com\n"
                    ).encode("gbk")
                )
            with open(defaults_json, "wb") as handle:
                handle.write(
                    json.dumps(
                        {
                            "ssl_mode": "strict",
                            "default_forward_email": "转发@example.com",
                        },
                        ensure_ascii=False,
                    ).encode("gbk")
                )

            accounts = cf.get_cf_accounts(accounts_csv)
            self.assertEqual(len(accounts), 1)
            self.assertEqual(accounts[0]["name"], "账号1")
            self.assertEqual(
                cf.load_cf_globals(defaults_json),
                {
                    "ssl_mode": "strict",
                    "default_forward_email": "转发@example.com",
                },
            )

            provision = os.path.join(tmp, "provision_gbk.csv")
            with open(provision, "wb") as handle:
                handle.write(
                    (
                        "domain,ip,forward\n"
                        "example.com,192.0.2.10,转发@example.com\n"
                    ).encode("gbk")
                )
            parsed = cf.load_provision_table(provision)
            self.assertEqual(parsed["example.com"]["ip"], "192.0.2.10")
            self.assertEqual(parsed["example.com"]["forward"], "转发@example.com")

            resume = os.path.join(tmp, "resume_gbk.csv")
            with open(resume, "wb") as handle:
                handle.write("account,zone\n账号1,Example.COM\n".encode("gbk"))
            self.assertEqual(cf.load_resume_entries(resume), [("账号1", "example.com")])

            # 精确复现 0xd3 位于文件首字节的 GBK 中文表头。
            text, encoding = cf._decode_text_bytes("域名,ip\n".encode("gbk"))
            self.assertEqual(text, "域名,ip\n")
            self.assertEqual(encoding, "gb18030")


if __name__ == "__main__":
    unittest.main()
