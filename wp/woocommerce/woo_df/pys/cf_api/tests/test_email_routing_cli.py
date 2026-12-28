# -*- coding: utf-8 -*-
"""cloudflare_email_routing_tool.py CLI 行为测试（不访问真实 API）。"""

from __future__ import annotations

import io
import json
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from threading import Event
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cloudflare_dns_tool as cf  # noqa: E402
import cloudflare_email_routing_tool as cli  # noqa: E402


class FakeUpdater:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.addresses: list[dict] = [
            {
                "id": "addr_verified",
                "email": "inbox@example.org",
                "verified": "2026-01-01T00:00:00Z",
            },
            {"id": "addr_pending", "email": "pending@example.org", "verified": None},
        ]
        self.zone = {"id": "zone1", "name": "example.com", "status": "active"}
        self.settings = {
            "enabled": True,
            "support_subaddress": False,
            "skip_wizard": True,
        }
        self.catch_all = {
            "enabled": True,
            "name": "catch-all",
            "matchers": [{"type": "all"}],
            "actions": [{"type": "forward", "value": ["inbox@example.org"]}],
        }
        self.rules = [
            {
                "id": "rule1",
                "enabled": True,
                "name": "support",
                "matchers": [
                    {
                        "type": "literal",
                        "field": "to",
                        "value": "support@example.com",
                    }
                ],
                "actions": [{"type": "forward", "value": ["inbox@example.org"]}],
            }
        ]
        self.required_records = [
            {
                "type": "MX",
                "name": "example.com",
                "content": "route1.mx.cloudflare.net",
                "priority": 10,
            }
        ]
        self.configure_result = (
            "ok",
            "邮箱转发已配置到 inbox@example.org",
            ["MX example.com: added"],
        )

    def get_zone_by_name(self, domain: str):
        self.calls.append(("get_zone_by_name", domain))
        if domain.strip().lower() == self.zone["name"]:
            return dict(self.zone)
        return None

    def list_email_routing_addresses(self, account_id=None):
        self.calls.append(("list_email_routing_addresses",))
        return [dict(item) for item in self.addresses]

    def find_email_routing_address(self, email: str, account_id=None):
        self.calls.append(("find_email_routing_address", email))
        target = email.strip().lower()
        for item in self.addresses:
            if item["email"].lower() == target:
                return dict(item)
        return None

    def create_email_routing_address(self, email: str, account_id=None):
        self.calls.append(("create_email_routing_address", email))
        item = {"id": "addr_new", "email": email, "verified": None}
        self.addresses.append(item)
        return {"result": item}

    def delete_email_routing_address(self, address_id: str, account_id=None):
        self.calls.append(("delete_email_routing_address", address_id))
        return {"result": {"id": address_id}}

    def get_email_routing_settings(self, zone_id: str, *, raise_errors=False):
        self.calls.append(("get_email_routing_settings", zone_id, raise_errors))
        return dict(self.settings)

    def get_email_routing_catch_all(self, zone_id: str):
        self.calls.append(("get_email_routing_catch_all", zone_id))
        return dict(self.catch_all)

    def get_email_routing_required_records(self, zone_id: str):
        self.calls.append(("get_email_routing_required_records", zone_id))
        return [dict(item) for item in self.required_records]

    def list_email_routing_rules(self, zone_id: str, enabled=None):
        self.calls.append(("list_email_routing_rules", zone_id, enabled))
        return [dict(rule) for rule in self.rules]

    def get_email_routing_rule(self, zone_id: str, rule_id: str):
        self.calls.append(("get_email_routing_rule", zone_id, rule_id))
        for rule in self.rules:
            if rule["id"] == rule_id:
                return dict(rule)
        raise Exception(f"HTTP 404, API 请求失败: rule {rule_id} not found")

    def create_email_routing_rule(self, zone_id: str, address: str, **kwargs):
        self.calls.append(
            ("create_email_routing_rule", zone_id, address, dict(kwargs))
        )
        rule = {
            "id": "rule_new",
            "enabled": kwargs.get("enabled", True),
            "name": kwargs.get("name", ""),
            "matchers": [{"type": "literal", "field": "to", "value": address}],
            "actions": (
                [{"type": "drop"}]
                if kwargs.get("drop")
                else [
                    {
                        "type": "forward",
                        "value": [kwargs.get("forward_email")],
                    }
                ]
            ),
        }
        self.rules.append(rule)
        return {"result": rule}

    def update_email_routing_rule(self, zone_id: str, rule_id: str, **kwargs):
        self.calls.append(
            ("update_email_routing_rule", zone_id, rule_id, dict(kwargs))
        )
        rule = next(rule for rule in self.rules if rule["id"] == rule_id)
        if kwargs.get("enabled") is not None:
            rule["enabled"] = bool(kwargs["enabled"])
        if kwargs.get("forward_email") is not None:
            rule["actions"] = [
                {"type": "forward", "value": [kwargs["forward_email"]]}
            ]
        return {"result": dict(rule)}

    def delete_email_routing_rule(self, zone_id: str, rule_id: str):
        self.calls.append(("delete_email_routing_rule", zone_id, rule_id))
        return {"result": {"id": rule_id}}

    def update_email_routing_settings(self, zone_id: str, **kwargs):
        self.calls.append(("update_email_routing_settings", zone_id, dict(kwargs)))
        if kwargs.get("support_subaddress") is not None:
            self.settings["support_subaddress"] = bool(kwargs["support_subaddress"])
        return {"result": dict(self.settings)}

    def set_email_routing_catch_all(self, zone_id: str, **kwargs):
        self.calls.append(("set_email_routing_catch_all", zone_id, dict(kwargs)))
        self.catch_all["enabled"] = bool(kwargs.get("enabled", True))
        if kwargs.get("drop"):
            self.catch_all["actions"] = [{"type": "drop"}]
        elif kwargs.get("forward_email"):
            self.catch_all["actions"] = [
                {"type": "forward", "value": [kwargs["forward_email"]]}
            ]
        return {"result": dict(self.catch_all)}

    def configure_email_routing(
        self, zone_id: str, zone_name: str, forward_email: str, catch_all=True
    ):
        self.calls.append(
            (
                "configure_email_routing",
                zone_id,
                zone_name,
                forward_email,
                catch_all,
            )
        )
        return self.configure_result


class EmailRoutingCliTest(unittest.TestCase):
    def tearDown(self) -> None:
        cf.QUIET = False

    def parse(self, argv: list[str]):
        return cli.build_parser().parse_args(argv)

    def accounts(self, count: int = 1) -> list[dict]:
        return [
            {
                "name": f"acct{index + 1}",
                "auth_method": "token",
                "token": "dummy",
            }
            for index in range(count)
        ]

    def run_handler(self, handler, argv: list[str], fake: FakeUpdater | None = None):
        fake = fake or FakeUpdater()
        args = self.parse(argv)
        accounts = self.accounts()
        with mock.patch.object(cli, "build_updater", return_value=fake):
            code = handler(args, accounts, Event(), None, None)
        return code, fake

    def test_parser_supports_commands_and_global_options(self):
        args = self.parse(
            [
                "--json",
                "--quiet",
                "-s",
                "acct1",
                "rules",
                "add",
                "example.com",
                "--address",
                "support",
                "--forward-to",
                "inbox@example.org",
                "--disabled",
            ]
        )
        self.assertEqual(args.command, "rules")
        self.assertEqual(args.rules_action, "add")
        self.assertEqual(args.select_account, "acct1")
        self.assertTrue(args.json)
        self.assertTrue(args.quiet)
        self.assertEqual(args.address, "support")
        self.assertEqual(args.forward_to, "inbox@example.org")
        self.assertTrue(args.disabled)

        setup = self.parse(
            ["-s", "acct1", "setup", "example.com", "--forward-to", "inbox@example.org"]
        )
        self.assertEqual(setup.command, "setup")
        self.assertFalse(setup.no_catch_all)

        catch_all = self.parse(
            ["-s", "acct1", "catch-all", "set", "example.com", "--drop"]
        )
        self.assertEqual(catch_all.catch_all_action, "set")
        self.assertTrue(catch_all.drop)

        subaddress = self.parse(["-s", "acct1", "subaddress", "example.com", "on"])
        self.assertEqual(subaddress.state, "on")

    def test_email_validation_and_rule_address_normalization(self):
        self.assertEqual(
            cli.normalize_email(" Inbox@Example.Org "), "inbox@example.org"
        )
        self.assertEqual(
            cli.normalize_rule_address("Support", "example.com"),
            "support@example.com",
        )
        self.assertEqual(
            cli.normalize_rule_address("support@example.com", "example.com"),
            "support@example.com",
        )
        with self.assertRaises(ValueError):
            cli.normalize_email("not-an-email")
        with self.assertRaises(ValueError):
            cli.normalize_email(f"{'a' * 90}@example.com")
        with self.assertRaises(ValueError):
            cli.normalize_rule_address("   ", "example.com")

    def test_addresses_add_existing_and_new_states(self):
        code, fake = self.run_handler(
            cli.handle_addresses,
            ["-s", "acct1", "addresses", "add", "inbox@example.org"],
        )
        self.assertEqual(code, cli.EXIT_OK)
        self.assertNotIn("create_email_routing_address", [c[0] for c in fake.calls])

        code, fake = self.run_handler(
            cli.handle_addresses,
            ["-s", "acct1", "addresses", "add", "pending@example.org"],
        )
        self.assertEqual(code, cli.EXIT_PENDING)
        self.assertNotIn("create_email_routing_address", [c[0] for c in fake.calls])

        code, fake = self.run_handler(
            cli.handle_addresses,
            ["-s", "acct1", "addresses", "add", "new@example.org"],
        )
        self.assertEqual(code, cli.EXIT_PENDING)
        self.assertIn(
            ("create_email_routing_address", "new@example.org"), fake.calls
        )

    def test_addresses_list_multiple_accounts_and_errors(self):
        fake_a = FakeUpdater()
        fake_b = FakeUpdater()
        fake_b.addresses = []
        args = self.parse(["--json", "addresses", "list"])
        output = io.StringIO()
        with mock.patch.object(
            cli, "build_updater", side_effect=[fake_a, fake_b]
        ), redirect_stdout(output):
            code = cli.handle_addresses(
                args, self.accounts(2), Event(), None, None
            )
        self.assertEqual(code, cli.EXIT_OK)
        payload = json.loads(output.getvalue())
        self.assertEqual(len(payload["accounts"]), 2)
        self.assertEqual(
            payload["accounts"][0]["addresses"][0]["email"], "inbox@example.org"
        )

    def test_addresses_delete_dry_run_real_and_missing(self):
        code, fake = self.run_handler(
            cli.handle_addresses,
            [
                "-s",
                "acct1",
                "addresses",
                "delete",
                "inbox@example.org",
                "--dry-run",
            ],
        )
        self.assertEqual(code, cli.EXIT_OK)
        self.assertNotIn("delete_email_routing_address", [c[0] for c in fake.calls])

        code, fake = self.run_handler(
            cli.handle_addresses,
            ["-s", "acct1", "addresses", "delete", "inbox@example.org"],
        )
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn(
            ("delete_email_routing_address", "addr_verified"), fake.calls
        )

        stderr = io.StringIO()
        with redirect_stderr(stderr):
            code, _ = self.run_handler(
                cli.handle_addresses,
                ["-s", "acct1", "addresses", "delete", "missing@example.org"],
            )
        self.assertEqual(code, cli.EXIT_ERROR)
        self.assertIn("不存在", stderr.getvalue())

    def test_rules_add_requires_verified_target_and_normalizes_address(self):
        code, fake = self.run_handler(
            cli.handle_rules,
            [
                "-s",
                "acct1",
                "rules",
                "add",
                "example.com",
                "--address",
                "Support",
                "--forward-to",
                "inbox@example.org",
            ],
        )
        self.assertEqual(code, cli.EXIT_OK)
        create_calls = [c for c in fake.calls if c[0] == "create_email_routing_rule"]
        self.assertEqual(len(create_calls), 1)
        self.assertEqual(create_calls[0][2], "support@example.com")
        self.assertEqual(
            create_calls[0][3]["forward_email"], "inbox@example.org"
        )

        fake = FakeUpdater()
        args = self.parse(
            [
                "-s",
                "acct1",
                "rules",
                "add",
                "example.com",
                "--address",
                "support",
                "--forward-to",
                "pending@example.org",
            ]
        )
        with mock.patch.object(cli, "build_updater", return_value=fake):
            with self.assertRaisesRegex(ValueError, "尚未验证"):
                cli.handle_rules(args, self.accounts(), Event(), None, None)
        self.assertNotIn(
            "create_email_routing_rule", [c[0] for c in fake.calls]
        )

        code, fake = self.run_handler(
            cli.handle_rules,
            [
                "-s",
                "acct1",
                "rules",
                "add",
                "example.com",
                "--address",
                "spam",
                "--drop",
            ],
        )
        self.assertEqual(code, cli.EXIT_OK)
        create_calls = [c for c in fake.calls if c[0] == "create_email_routing_rule"]
        self.assertTrue(create_calls[0][3]["drop"])

    def test_rules_list_update_delete(self):
        args = self.parse(["--json", "-s", "acct1", "rules", "list", "example.com"])
        fake = FakeUpdater()
        output = io.StringIO()
        with mock.patch.object(
            cli, "build_updater", return_value=fake
        ), redirect_stdout(output):
            code = cli.handle_rules(args, self.accounts(), Event(), None, None)
        self.assertEqual(code, cli.EXIT_OK)
        payload = json.loads(output.getvalue())
        self.assertEqual(payload["rules"][0]["id"], "rule1")

        code, fake = self.run_handler(
            cli.handle_rules,
            [
                "-s",
                "acct1",
                "rules",
                "update",
                "example.com",
                "rule1",
                "--disable",
                "--dry-run",
            ],
        )
        self.assertEqual(code, cli.EXIT_OK)
        self.assertNotIn(
            "update_email_routing_rule", [c[0] for c in fake.calls]
        )

        code, fake = self.run_handler(
            cli.handle_rules,
            [
                "-s",
                "acct1",
                "rules",
                "update",
                "example.com",
                "rule1",
                "--disable",
            ],
        )
        self.assertEqual(code, cli.EXIT_OK)
        update_calls = [c for c in fake.calls if c[0] == "update_email_routing_rule"]
        self.assertEqual(update_calls[0][3]["enabled"], False)

        args = self.parse(
            ["-s", "acct1", "rules", "update", "example.com", "rule1"]
        )
        with mock.patch.object(cli, "build_updater", return_value=FakeUpdater()):
            with self.assertRaisesRegex(ValueError, "至少需要指定"):
                cli.handle_rules(args, self.accounts(), Event(), None, None)

        code, fake = self.run_handler(
            cli.handle_rules,
            [
                "-s",
                "acct1",
                "rules",
                "delete",
                "example.com",
                "rule1",
                "--dry-run",
            ],
        )
        self.assertEqual(code, cli.EXIT_OK)
        self.assertNotIn(
            "delete_email_routing_rule", [c[0] for c in fake.calls]
        )

        code, fake = self.run_handler(
            cli.handle_rules,
            ["-s", "acct1", "rules", "delete", "example.com", "rule1"],
        )
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn(("delete_email_routing_rule", "zone1", "rule1"), fake.calls)

    def test_setup_handles_active_pending_zone_and_no_catch_all(self):
        code, fake = self.run_handler(
            cli.handle_setup,
            [
                "-s",
                "acct1",
                "setup",
                "example.com",
                "--forward-to",
                "inbox@example.org",
                "--no-catch-all",
            ],
        )
        self.assertEqual(code, cli.EXIT_OK)
        configure_calls = [c for c in fake.calls if c[0] == "configure_email_routing"]
        self.assertEqual(configure_calls[0][4], False)

        fake = FakeUpdater()
        fake.configure_result = ("pending_verification", "未验证", [])
        code, _ = self.run_handler(
            cli.handle_setup,
            ["-s", "acct1", "setup", "example.com", "--forward-to", "inbox@example.org"],
            fake=fake,
        )
        self.assertEqual(code, cli.EXIT_PENDING)

        fake = FakeUpdater()
        fake.zone["status"] = "pending"
        code, _ = self.run_handler(
            cli.handle_setup,
            ["-s", "acct1", "setup", "example.com", "--forward-to", "inbox@example.org"],
            fake=fake,
        )
        self.assertEqual(code, cli.EXIT_PENDING)
        self.assertNotIn("configure_email_routing", [c[0] for c in fake.calls])

    def test_subaddress_catch_all_and_status(self):
        code, fake = self.run_handler(
            cli.handle_subaddress,
            ["-s", "acct1", "subaddress", "example.com", "on"],
        )
        self.assertEqual(code, cli.EXIT_OK)
        settings_call = [
            c for c in fake.calls if c[0] == "update_email_routing_settings"
        ][0]
        self.assertEqual(settings_call[2], {"support_subaddress": True})

        code, fake = self.run_handler(
            cli.handle_catch_all,
            [
                "-s",
                "acct1",
                "catch-all",
                "set",
                "example.com",
                "--forward-to",
                "inbox@example.org",
            ],
        )
        self.assertEqual(code, cli.EXIT_OK)
        catch_calls = [c for c in fake.calls if c[0] == "set_email_routing_catch_all"]
        self.assertEqual(catch_calls[0][2]["forward_email"], "inbox@example.org")

        code, fake = self.run_handler(
            cli.handle_catch_all,
            ["-s", "acct1", "catch-all", "set", "example.com", "--drop"],
        )
        self.assertEqual(code, cli.EXIT_OK)
        catch_calls = [c for c in fake.calls if c[0] == "set_email_routing_catch_all"]
        self.assertTrue(catch_calls[0][2]["drop"])

        code, fake = self.run_handler(
            cli.handle_catch_all,
            ["-s", "acct1", "catch-all", "set", "example.com", "--disable"],
        )
        self.assertEqual(code, cli.EXIT_OK)
        catch_calls = [c for c in fake.calls if c[0] == "set_email_routing_catch_all"]
        self.assertTrue(catch_calls[0][2]["enabled"] is False)

        args = self.parse(
            [
                "-s",
                "acct1",
                "catch-all",
                "set",
                "example.com",
                "--forward-to",
                "pending@example.org",
            ]
        )
        with mock.patch.object(cli, "build_updater", return_value=FakeUpdater()):
            with self.assertRaisesRegex(ValueError, "尚未验证"):
                cli.handle_catch_all(args, self.accounts(), Event(), None, None)

        args = self.parse(["--json", "-s", "acct1", "status", "example.com"])
        output = io.StringIO()
        with mock.patch.object(
            cli, "build_updater", return_value=FakeUpdater()
        ), redirect_stdout(output):
            code = cli.handle_status(args, self.accounts(), Event(), None, None)
        self.assertEqual(code, cli.EXIT_OK)
        payload = json.loads(output.getvalue())
        self.assertEqual(payload["zone"], "example.com")
        self.assertTrue(payload["routing_enabled"])
        self.assertEqual(payload["catch_all"]["enabled"], True)
        self.assertEqual(payload["rules"][0]["id"], "rule1")
        self.assertEqual(payload["warnings"], [])

    def test_rejects_same_zone_targets_and_warns_in_status(self):
        cases = [
            (
                cli.handle_rules,
                [
                    "-s",
                    "acct1",
                    "rules",
                    "add",
                    "example.com",
                    "--address",
                    "support",
                    "--forward-to",
                    "loop@example.com",
                ],
                "create_email_routing_rule",
            ),
            (
                cli.handle_rules,
                [
                    "-s",
                    "acct1",
                    "rules",
                    "update",
                    "example.com",
                    "rule1",
                    "--forward-to",
                    "loop@example.com",
                ],
                "update_email_routing_rule",
            ),
            (
                cli.handle_catch_all,
                [
                    "-s",
                    "acct1",
                    "catch-all",
                    "set",
                    "example.com",
                    "--forward-to",
                    "loop@example.com",
                ],
                "set_email_routing_catch_all",
            ),
        ]
        for handler, argv, forbidden_call in cases:
            with self.subTest(argv=argv):
                args = self.parse(argv)
                fake = FakeUpdater()
                with mock.patch.object(cli, "build_updater", return_value=fake):
                    with self.assertRaisesRegex(ValueError, "转发循环"):
                        handler(args, self.accounts(), Event(), None, None)
                self.assertNotIn(
                    "find_email_routing_address", [c[0] for c in fake.calls]
                )
                self.assertNotIn(forbidden_call, [c[0] for c in fake.calls])

        fake = FakeUpdater()
        fake.addresses.append(
            {
                "id": "addr_loop",
                "email": "loop@example.com",
                "verified": "2026-01-01T00:00:00Z",
            }
        )
        fake.catch_all["actions"] = [
            {"type": "forward", "value": ["loop@example.com"]}
        ]
        args = self.parse(["--json", "-s", "acct1", "status", "example.com"])
        output = io.StringIO()
        with mock.patch.object(
            cli, "build_updater", return_value=fake
        ), redirect_stdout(output):
            code = cli.handle_status(args, self.accounts(), Event(), None, None)
        self.assertEqual(code, cli.EXIT_OK)
        payload = json.loads(output.getvalue())
        self.assertTrue(
            any(
                "转发循环" in warning and "loop@example.com" in warning
                for warning in payload["warnings"]
            )
        )

    def test_multiple_accounts_rejected_for_single_account_commands(self):
        args = self.parse(
            [
                "rules",
                "add",
                "example.com",
                "--address",
                "support",
                "--forward-to",
                "inbox@example.org",
            ]
        )
        with self.assertRaisesRegex(ValueError, "单个 Cloudflare 账号"):
            cli.handle_rules(args, self.accounts(2), Event(), None, None)

    def test_main_converts_errors_to_exit_code(self):
        stderr = io.StringIO()
        with (
            mock.patch.object(cf, "build_accounts", return_value=self.accounts()),
            mock.patch.object(cli, "dispatch", side_effect=ValueError("boom")),
            redirect_stderr(stderr),
        ):
            code = cli.main(["-s", "acct1", "status", "example.com"])
        self.assertEqual(code, cli.EXIT_ERROR)
        self.assertIn("boom", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
