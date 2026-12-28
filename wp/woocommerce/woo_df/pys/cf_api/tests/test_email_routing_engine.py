# -*- coding: utf-8 -*-
"""邮箱路由引擎安全边界：未验证目标地址不得改动 DNS/MX/路由。"""

from __future__ import annotations

import os
import sys
import unittest
from threading import Event

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cloudflare_dns_tool import CloudflareDNSUpdater  # noqa: E402


class EmailRoutingEngineSafetyTest(unittest.TestCase):
    def make_updater(
        self,
        verified: bool,
        *,
        dns_result: tuple[str, str] = ("added", ""),
    ):
        updater = object.__new__(CloudflareDNSUpdater)
        calls: list[str] = []

        def ensure(email: str) -> tuple[bool, str]:
            calls.append("ensure")
            return verified, "verified" if verified else "unverified"

        def records(zone_id: str) -> list[dict]:
            calls.append("records")
            return [
                {
                    "type": "MX",
                    "name": "example.com",
                    "content": "route1.mx.cloudflare.net",
                    "priority": 10,
                }
            ]

        def ensure_dns(*args, **kwargs) -> tuple[str, str]:
            calls.append("dns")
            return dns_result

        def settings(zone_id: str) -> dict:
            calls.append("settings")
            return {"enabled": False}

        def enable(zone_id: str) -> dict:
            calls.append("enable")
            return {}

        def catch_all(zone_id: str, email: str) -> dict:
            calls.append("catch_all")
            return {}

        def list_rules(zone_id: str) -> list[dict]:
            calls.append("list_rules")
            return []

        updater.ensure_email_routing_address = ensure  # type: ignore[method-assign]
        updater.get_email_routing_required_records = records  # type: ignore[method-assign]
        updater.ensure_dns_record = ensure_dns  # type: ignore[method-assign]
        updater.get_email_routing_settings = settings  # type: ignore[method-assign]
        updater.enable_email_routing = enable  # type: ignore[method-assign]
        updater.update_email_routing_catch_all = catch_all  # type: ignore[method-assign]
        updater.list_email_routing_rules = list_rules  # type: ignore[method-assign]
        return updater, calls

    def test_unverified_target_returns_before_any_dns_or_route_change(self):
        updater, calls = self.make_updater(verified=False)

        status, message, records = CloudflareDNSUpdater.configure_email_routing(
            updater, "z1", "example.com", "new@example.org"
        )

        self.assertEqual(status, "pending_verification")
        self.assertIn("未修改 DNS、MX 或路由", message)
        self.assertEqual(records, [])
        self.assertEqual(calls, ["ensure"])

    def test_verified_target_still_configures_dns_routing_and_catch_all(self):
        updater, calls = self.make_updater(verified=True)

        status, message, records = CloudflareDNSUpdater.configure_email_routing(
            updater, "z1", "example.com", "owner@example.org"
        )

        self.assertEqual(status, "ok")
        self.assertIn("owner@example.org", message)
        self.assertEqual(records, ["MX example.com: added"])
        self.assertEqual(
            calls,
            [
                "ensure",
                "records",
                "dns",
                "settings",
                "enable",
                "catch_all",
                "list_rules",
            ],
        )

    def test_empty_target_is_rejected_without_touching_network(self):
        updater, calls = self.make_updater(verified=False)

        status, message, records = CloudflareDNSUpdater.configure_email_routing(
            updater, "z1", "example.com", "   "
        )

        self.assertEqual(status, "error")
        self.assertEqual(message, "邮箱转发目标为空")
        self.assertEqual(records, [])
        self.assertEqual(calls, [])

    def test_same_zone_target_rejected_without_touching_network(self):
        updater, calls = self.make_updater(verified=True)
        for zone, target in (
            ("example.com", "owner@example.com"),
            ("Example.COM.", "Owner@Example.com"),
            ("t.top", "a1@t.top"),
        ):
            with self.subTest(zone=zone, target=target):
                status, message, records = (
                    CloudflareDNSUpdater.configure_email_routing(
                        updater, "z1", zone, target
                    )
                )
                self.assertEqual(status, "error")
                self.assertIn("转发循环", message)
                self.assertIn("当前域名之外", message)
                self.assertEqual(records, [])
        self.assertEqual(calls, [])

    def test_dns_record_failure_returns_error_before_enabling_routing(self):
        updater, calls = self.make_updater(
            verified=True, dns_result=("error", "API 写入失败")
        )

        status, message, records = CloudflareDNSUpdater.configure_email_routing(
            updater, "z1", "example.com", "owner@example.org"
        )

        self.assertEqual(status, "error")
        self.assertIn("邮箱路由所需 DNS 记录写入失败", message)
        self.assertIn("MX example.com", message)
        self.assertEqual(records, ["MX example.com: error（API 写入失败）"])
        self.assertEqual(calls, ["ensure", "records", "dns"])


class EmailPrefixWhitelistTest(unittest.TestCase):
    def make_updater(
        self,
        *,
        rules: list[dict] | None = None,
        catch_all_enabled: bool = True,
        fail_create: bool = False,
    ):
        updater = object.__new__(CloudflareDNSUpdater)
        state = {
            "rules": list(rules or []),
            "catch_all": {
                "enabled": catch_all_enabled,
                "actions": [
                    {"type": "forward", "value": ["owner@example.org"]}
                ],
            },
            "calls": [],
            "fail_create": fail_create,
            "next_id": 1,
        }

        def ensure(email: str) -> tuple[bool, str]:
            state["calls"].append(("ensure", email))
            return True, "verified"

        def records(zone_id: str) -> list[dict]:
            return []

        def ensure_dns(*args, **kwargs) -> tuple[str, str]:
            return "unchanged", ""

        def settings(zone_id: str) -> dict:
            return {"enabled": True}

        def enable(zone_id: str) -> dict:
            state["calls"].append(("enable", zone_id))
            return {}

        def list_rules(zone_id: str, enabled=None) -> list[dict]:
            return [dict(item) for item in state["rules"]]

        def create_rule(
            zone_id: str,
            address: str,
            *,
            forward_email=None,
            drop=False,
            name: str = "",
            enabled: bool = True,
            priority=None,
        ) -> dict:
            if state["fail_create"]:
                raise RuntimeError("create boom")
            rule = {
                "id": f"rule-{state['next_id']}",
                "name": name,
                "enabled": enabled,
                "matchers": [{"type": "literal", "field": "to", "value": address}],
                "actions": (
                    [{"type": "drop"}]
                    if drop
                    else [{"type": "forward", "value": [forward_email]}]
                ),
            }
            state["next_id"] += 1
            state["rules"].append(rule)
            state["calls"].append(("create", address, name))
            return {"result": rule}

        def update_rule(
            zone_id: str,
            rule_id: str,
            *,
            enabled=None,
            forward_email=None,
        ) -> dict:
            target = next(item for item in state["rules"] if item["id"] == rule_id)
            if enabled is not None:
                target["enabled"] = bool(enabled)
            if forward_email is not None:
                target["actions"] = [
                    {"type": "forward", "value": [forward_email]}
                ]
            state["calls"].append(("update", rule_id, enabled, forward_email))
            return {"result": target}

        def set_catch_all(
            zone_id: str,
            *,
            enabled: bool = True,
            forward_email=None,
            drop: bool = False,
            name: str = "",
        ) -> dict:
            if forward_email:
                state["catch_all"]["actions"] = [
                    {"type": "forward", "value": [forward_email]}
                ]
            state["catch_all"]["enabled"] = bool(enabled)
            state["calls"].append(("set_catch_all", bool(enabled)))
            return {"result": state["catch_all"]}

        def get_catch_all(zone_id: str) -> dict:
            return dict(state["catch_all"])

        def update_catch_all(zone_id: str, email: str) -> dict:
            state["catch_all"]["enabled"] = True
            state["catch_all"]["actions"] = [
                {"type": "forward", "value": [email]}
            ]
            state["calls"].append(("update_catch_all", email))
            return {"result": state["catch_all"]}

        updater.ensure_email_routing_address = ensure  # type: ignore[method-assign]
        updater.get_email_routing_required_records = records  # type: ignore[method-assign]
        updater.ensure_dns_record = ensure_dns  # type: ignore[method-assign]
        updater.get_email_routing_settings = settings  # type: ignore[method-assign]
        updater.enable_email_routing = enable  # type: ignore[method-assign]
        updater.list_email_routing_rules = list_rules  # type: ignore[method-assign]
        updater.create_email_routing_rule = create_rule  # type: ignore[method-assign]
        updater.update_email_routing_rule = update_rule  # type: ignore[method-assign]
        updater.set_email_routing_catch_all = set_catch_all  # type: ignore[method-assign]
        updater.get_email_routing_catch_all = get_catch_all  # type: ignore[method-assign]
        updater.update_email_routing_catch_all = update_catch_all  # type: ignore[method-assign]
        return updater, state

    def test_prefix_whitelist_creates_rules_then_disables_catch_all(self):
        updater, state = self.make_updater()
        status, message, records = CloudflareDNSUpdater.configure_email_routing(
            updater,
            "z1",
            "example.com",
            "owner@example.org",
            email_prefixes="Support, contact",
        )
        self.assertEqual(status, "ok")
        self.assertIn("support", message)
        self.assertIn("catch-all 已禁用", message)
        self.assertFalse(state["catch_all"]["enabled"])
        self.assertEqual(len(state["rules"]), 2)
        self.assertEqual(
            [rule["name"] for rule in state["rules"]],
            ["wp-site:prefix:support", "wp-site:prefix:contact"],
        )
        self.assertTrue(
            all(
                rule["enabled"]
                and rule["actions"]
                == [{"type": "forward", "value": ["owner@example.org"]}]
                for rule in state["rules"]
            )
        )
        self.assertTrue(any("CATCH-ALL: disabled" in item for item in records))

    def test_prefix_rule_failure_keeps_catch_all_enabled(self):
        updater, state = self.make_updater(fail_create=True)
        status, message, _records = CloudflareDNSUpdater.configure_email_routing(
            updater,
            "z1",
            "example.com",
            "owner@example.org",
            email_prefixes="support",
        )
        self.assertEqual(status, "error")
        self.assertIn("创建前缀规则", message)
        self.assertTrue(state["catch_all"]["enabled"])
        self.assertEqual(state["rules"], [])

    def test_non_managed_conflict_aborts_before_changing_catch_all(self):
        existing = {
            "id": "user-1",
            "name": "my spam rule",
            "enabled": True,
            "matchers": [
                {"type": "literal", "field": "to", "value": "spam@example.com"}
            ],
            "actions": [
                {"type": "forward", "value": ["owner@example.org"]}
            ],
        }
        updater, state = self.make_updater(rules=[existing])
        status, message, _records = CloudflareDNSUpdater.configure_email_routing(
            updater,
            "z1",
            "example.com",
            "owner@example.org",
            email_prefixes="support",
        )
        self.assertEqual(status, "error")
        self.assertIn("非托管", message)
        self.assertTrue(state["catch_all"]["enabled"])
        self.assertEqual(len(state["rules"]), 1)

    def test_switch_back_to_catch_all_disables_managed_prefix_rules(self):
        managed = {
            "id": "managed-1",
            "name": "wp-site:prefix:support",
            "enabled": True,
            "matchers": [
                {"type": "literal", "field": "to", "value": "support@example.com"}
            ],
            "actions": [
                {"type": "forward", "value": ["owner@example.org"]}
            ],
        }
        updater, state = self.make_updater(
            rules=[managed], catch_all_enabled=False
        )
        status, _message, records = CloudflareDNSUpdater.configure_email_routing(
            updater,
            "z1",
            "example.com",
            "owner@example.org",
        )
        self.assertEqual(status, "ok")
        self.assertTrue(state["catch_all"]["enabled"])
        self.assertFalse(state["rules"][0]["enabled"])
        self.assertTrue(any("RULE support@example.com: disabled" in item for item in records))

    def test_invalid_prefix_rejected_before_network_calls(self):
        updater, state = self.make_updater()
        status, message, _records = CloudflareDNSUpdater.configure_email_routing(
            updater,
            "z1",
            "example.com",
            "owner@example.org",
            email_prefixes="support@example.com",
        )
        self.assertEqual(status, "error")
        self.assertIn("邮箱前缀配置无效", message)
        self.assertEqual(state["calls"], [])

    def test_dns_record_failure_keeps_prefix_rules_and_catch_all_unchanged(self):
        updater, state = self.make_updater()
        updater.get_email_routing_required_records = lambda zone_id: [  # type: ignore[method-assign]
            {
                "type": "MX",
                "name": "example.com",
                "content": "route1.mx.cloudflare.net",
                "priority": 10,
            }
        ]
        updater.ensure_dns_record = lambda *args, **kwargs: (  # type: ignore[method-assign]
            "error",
            "DNS 写入失败",
        )
        status, message, records = CloudflareDNSUpdater.configure_email_routing(
            updater,
            "z1",
            "example.com",
            "owner@example.org",
            email_prefixes="support",
        )
        self.assertEqual(status, "error")
        self.assertIn("DNS 记录写入失败", message)
        self.assertTrue(state["catch_all"]["enabled"])
        self.assertEqual(state["rules"], [])
        self.assertEqual(state["calls"], [("ensure", "owner@example.org")])
        self.assertTrue(any("error" in item for item in records))


class EmailRoutingReadTest(unittest.TestCase):
    def make_updater(self, handler):
        updater = object.__new__(CloudflareDNSUpdater)
        calls = []

        def request(method, endpoint, **kwargs):
            item = (method, endpoint, kwargs)
            calls.append(item)
            return handler(method, endpoint, kwargs)

        updater._request = request  # type: ignore[method-assign]
        return updater, calls

    def test_settings_can_raise_errors_for_status_checks(self):
        def handler(method, endpoint, kwargs):
            raise Exception("HTTP 403 邮箱路由不可读")

        updater, _ = self.make_updater(handler)
        with self.assertRaisesRegex(Exception, "HTTP 403"):
            updater.get_email_routing_settings("z1", raise_errors=True)
        self.assertEqual(updater.get_email_routing_settings("z1"), {})

    def test_catch_all_reads_get_endpoint(self):
        rule = {
            "enabled": True,
            "actions": [{"type": "forward", "value": ["inbox@example.com"]}],
        }

        def handler(method, endpoint, kwargs):
            return {"result": rule}

        updater, calls = self.make_updater(handler)
        result = updater.get_email_routing_catch_all("z1")
        self.assertEqual(result, rule)
        self.assertEqual(
            calls,
            [
                (
                    "GET",
                    "/zones/z1/email/routing/rules/catch_all",
                    {},
                )
            ],
        )


class EmailRoutingManageTest(unittest.TestCase):
    def make_updater(self, handler):
        updater = object.__new__(CloudflareDNSUpdater)
        calls = []

        def request(method, endpoint, **kwargs):
            item = (method, endpoint, kwargs)
            calls.append(item)
            return handler(method, endpoint, kwargs)

        updater._request = request  # type: ignore[method-assign]
        updater._check_stop = lambda: None  # type: ignore[method-assign]
        updater._stop_event = Event()
        return updater, calls

    def test_find_address_matches_case_insensitive_and_normalizes_legacy_string(self):
        updater = object.__new__(CloudflareDNSUpdater)
        addresses = [
            {"id": "a1", "email": "Inbox@Example.org", "verified": "2026-01-01T00:00:00Z"},
            "legacy@example.org",
        ]
        updater.list_email_routing_addresses = lambda account_id=None: addresses  # type: ignore[method-assign]
        self.assertEqual(
            CloudflareDNSUpdater.find_email_routing_address(
                updater, "inbox@example.org"
            ),
            addresses[0],
        )
        self.assertEqual(
            CloudflareDNSUpdater.find_email_routing_address(
                updater, "LEGACY@example.org"
            ),
            {"email": "legacy@example.org", "verified": None},
        )
        self.assertIsNone(
            CloudflareDNSUpdater.find_email_routing_address(updater, "missing@example.org")
        )
        self.assertIsNone(CloudflareDNSUpdater.find_email_routing_address(updater, " "))

    def test_ensure_address_reuses_find_result_without_new_create(self):
        updater = object.__new__(CloudflareDNSUpdater)
        updater.list_email_routing_addresses = lambda account_id=None: [  # type: ignore[method-assign]
            {"id": "a1", "email": "inbox@example.org", "verified": None}
        ]
        calls = []
        updater.create_email_routing_address = lambda email, account_id=None: calls.append(  # type: ignore[method-assign]
            email
        )
        self.assertEqual(
            CloudflareDNSUpdater.ensure_email_routing_address(
                updater, "inbox@example.org"
            ),
            (False, "unverified"),
        )
        self.assertEqual(calls, [])

    def test_delete_address_uses_account_endpoint_and_rejects_empty_id(self):
        updater, calls = self.make_updater(lambda method, endpoint, kwargs: {"success": True})
        updater.get_account_id = lambda: "acc123"  # type: ignore[method-assign]
        self.assertEqual(
            CloudflareDNSUpdater.delete_email_routing_address(updater, " addr1 "),
            {"success": True},
        )
        self.assertEqual(
            calls,
            [("DELETE", "/accounts/acc123/email/routing/addresses/addr1", {})],
        )
        with self.assertRaises(ValueError):
            CloudflareDNSUpdater.delete_email_routing_address(updater, "  ")

    def test_list_rules_paginates_and_passes_enabled_filter(self):
        def handler(method, endpoint, kwargs):
            page = kwargs["params"]["page"]
            return {
                "result": [{"id": f"r{page}"}],
                "result_info": {"total_pages": 2},
            }

        updater, calls = self.make_updater(handler)
        rules = CloudflareDNSUpdater.list_email_routing_rules(
            updater, "z1", enabled=True
        )
        self.assertEqual([rule["id"] for rule in rules], ["r1", "r2"])
        self.assertEqual(calls[0][1], "/zones/z1/email/routing/rules")
        self.assertEqual(calls[0][2]["params"]["enabled"], "true")
        self.assertEqual(calls[1][2]["params"]["page"], 2)

    def test_create_rule_builds_forward_and_drop_payloads(self):
        updater, calls = self.make_updater(lambda method, endpoint, kwargs: {"result": {}})
        CloudflareDNSUpdater.create_email_routing_rule(
            updater,
            "z1",
            "support@example.com",
            forward_email="inbox@example.org",
            name="support",
        )
        forward_payload = calls[-1][2]["json"]
        self.assertEqual(calls[-1][0], "POST")
        self.assertEqual(calls[-1][1], "/zones/z1/email/routing/rules")
        self.assertEqual(forward_payload["name"], "support")
        self.assertEqual(
            forward_payload["matchers"],
            [{"type": "literal", "field": "to", "value": "support@example.com"}],
        )
        self.assertEqual(
            forward_payload["actions"],
            [{"type": "forward", "value": ["inbox@example.org"]}],
        )
        CloudflareDNSUpdater.create_email_routing_rule(
            updater, "z1", "spam@example.com", drop=True, enabled=False
        )
        drop_payload = calls[-1][2]["json"]
        self.assertEqual(drop_payload["actions"], [{"type": "drop"}])
        self.assertFalse(drop_payload["enabled"])
        with self.assertRaises(ValueError):
            CloudflareDNSUpdater.create_email_routing_rule(
                updater, "z1", "no-at-sign", drop=True
            )
        with self.assertRaises(ValueError):
            CloudflareDNSUpdater.create_email_routing_rule(
                updater, "z1", "a@example.com"
            )
        with self.assertRaises(ValueError):
            CloudflareDNSUpdater.create_email_routing_rule(
                updater,
                "z1",
                "a@example.com",
                forward_email="inbox@example.org",
                drop=True,
            )

    def test_update_rule_preserves_matcher_and_changes_state_or_target(self):
        current = {
            "id": "r1",
            "enabled": True,
            "name": "support",
            "priority": 2,
            "matchers": [{"type": "literal", "field": "to", "value": "support@example.com"}],
            "actions": [{"type": "forward", "value": ["inbox@example.org"]}],
        }
        responses = [{"result": current}, {"result": {}}, {"result": {}}]
        updater, calls = self.make_updater(
            lambda method, endpoint, kwargs: responses.pop(0)
        )
        CloudflareDNSUpdater.update_email_routing_rule(
            updater, "z1", "r1", enabled=False, forward_email="new@example.org"
        )
        put_call = calls[-1]
        self.assertEqual(put_call[0], "PUT")
        self.assertEqual(put_call[1], "/zones/z1/email/routing/rules/r1")
        payload = put_call[2]["json"]
        self.assertFalse(payload["enabled"])
        self.assertEqual(payload["name"], "support")
        self.assertEqual(payload["priority"], 2)
        self.assertEqual(
            payload["matchers"],
            [{"type": "literal", "field": "to", "value": "support@example.com"}],
        )
        self.assertEqual(
            payload["actions"],
            [{"type": "forward", "value": ["new@example.org"]}],
        )
        with self.assertRaises(ValueError):
            CloudflareDNSUpdater.update_email_routing_rule(updater, "z1", "r1")

        drop_updater, _ = self.make_updater(
            lambda method, endpoint, kwargs: {
                "result": {
                    "enabled": True,
                    "matchers": [{"type": "literal", "value": "x@example.com"}],
                    "actions": [{"type": "drop"}],
                }
            }
        )
        with self.assertRaises(ValueError):
            CloudflareDNSUpdater.update_email_routing_rule(
                drop_updater,
                "z1",
                "r2",
                forward_email="inbox@example.org",
            )

    def test_delete_rule_and_update_settings_and_catch_all(self):
        updater, calls = self.make_updater(
            lambda method, endpoint, kwargs: {
                "result": {
                    "name": "existing-catch",
                    "actions": [{"type": "forward", "value": ["inbox@example.org"]}],
                }
            }
        )
        CloudflareDNSUpdater.delete_email_routing_rule(updater, "z1", "r1")
        self.assertEqual(
            calls[-1],
            ("DELETE", "/zones/z1/email/routing/rules/r1", {}),
        )
        with self.assertRaises(ValueError):
            CloudflareDNSUpdater.delete_email_routing_rule(updater, "z1", " ")

        CloudflareDNSUpdater.update_email_routing_settings(
            updater, "z1", support_subaddress=True
        )
        self.assertEqual(
            calls[-1],
            ("PATCH", "/zones/z1/email/routing", {"json": {"support_subaddress": True}}),
        )
        with self.assertRaises(ValueError):
            CloudflareDNSUpdater.update_email_routing_settings(updater, "z1")

        CloudflareDNSUpdater.set_email_routing_catch_all(
            updater, "z1", enabled=True, forward_email="inbox@example.org"
        )
        self.assertEqual(calls[-1][2]["json"]["enabled"], True)
        self.assertEqual(
            calls[-1][2]["json"]["actions"],
            [{"type": "forward", "value": ["inbox@example.org"]}],
        )
        CloudflareDNSUpdater.set_email_routing_catch_all(
            updater, "z1", enabled=False
        )
        self.assertEqual(calls[-1][2]["json"]["enabled"], False)
        self.assertEqual(
            calls[-1][2]["json"]["actions"],
            [{"type": "forward", "value": ["inbox@example.org"]}],
        )
        self.assertEqual(calls[-1][2]["json"]["name"], "existing-catch")
        CloudflareDNSUpdater.set_email_routing_catch_all(
            updater, "z1", enabled=True, drop=True
        )
        self.assertEqual(calls[-1][2]["json"]["actions"], [{"type": "drop"}])
        with self.assertRaises(ValueError):
            CloudflareDNSUpdater.set_email_routing_catch_all(updater, "z1")
        with self.assertRaises(ValueError):
            CloudflareDNSUpdater.set_email_routing_catch_all(
                updater,
                "z1",
                enabled=True,
                forward_email="inbox@example.org",
                drop=True,
            )


if __name__ == "__main__":
    unittest.main()
