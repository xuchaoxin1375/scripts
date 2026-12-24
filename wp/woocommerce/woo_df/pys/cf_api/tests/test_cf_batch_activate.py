"""cf_batch_activate 的离线测试（标准库 unittest，不发起网络请求）。

运行：
    python -m unittest discover -s wp/woocommerce/woo_df/pys/cf_api/tests -p "test_cf_batch_activate.py" -v
"""

from __future__ import annotations

import contextlib
import csv
import importlib.util
import io
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

SCRIPT_PATH = os.path.join(
    os.path.dirname(__file__), "..", "..", "cf_batch_activate.py"
)


def load_script():
    spec = importlib.util.spec_from_file_location("cf_batch_activate", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["cf_batch_activate"] = module
    spec.loader.exec_module(module)
    return module


batch = load_script()


class FakeUpdater:
    def __init__(self, zones=None, fail_create=None):
        self.account_name = "cf-test"
        self.zones = {str(zone["name"]).lower(): dict(zone) for zone in (zones or [])}
        self.created: list[str] = []
        self.triggered: list[str] = []
        self.fail_create = set(fail_create or [])

    def get_all_zones(self):
        return [dict(zone) for zone in self.zones.values()]

    def create_zone(self, domain):
        self.created.append(domain)
        if domain in self.fail_create:
            raise RuntimeError("create failed")
        zone = {
            "id": f"id-{domain}",
            "name": domain,
            "status": "pending",
            "name_servers": [f"ns1.{domain}", f"ns2.{domain}"],
        }
        self.zones[domain] = zone
        return {"result": zone}

    def get_zone_by_name(self, domain):
        return self.zones.get(domain)

    def get_zone(self, zone_id):
        for zone in self.zones.values():
            if zone["id"] == zone_id:
                return {"result": dict(zone)}
        raise KeyError(zone_id)

    def trigger_activation_check(self, zone_id):
        self.triggered.append(zone_id)


class FakeSSClient:
    def __init__(self, current=None, fail=None):
        self.account = "ss-test"
        self.current = current or {}
        self.fail = set(fail or [])
        self.updated: list[tuple[str, str, list[str]]] = []
        self.updated_accounts: list[str | None] = []

    def get_nameservers(self, domain):
        if domain in self.fail:
            raise RuntimeError("domain not found")
        return self.current.get(domain)

    def get_domain_from_all_accounts(self, domain):
        return {
            "account": "ss-test",
            "domain_info": {"nameservers": self.current.get(domain)},
        }

    def update_nameservers(self, domain, provider, hosts, account=None):
        self.updated.append((domain, provider, list(hosts)))
        self.updated_accounts.append(account)


def make_options(domains_path, **overrides):
    base = {
        "cf_config": "unused",
        "cf_account": "cf-test",
        "domains": domains_path,
        "ss_config": "",
        "ss_account": "",
        "output": "",
        "apply": False,
        "skip_ns": False,
        "wait": False,
        "trigger_check": False,
        "activation_timeout": 0,
        "poll_interval": 1,
        "offset": 0,
        "limit": 0,
        "threads": 1,
        "cf_interval": 0.5,
        "verbose": False,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def write_domains(text: str) -> str:
    """把每行域名写入统一主表 CSV，供批量流程测试使用。"""
    lines = [
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    with tempfile.NamedTemporaryFile(
        "w", suffix=".csv", delete=False, encoding="utf-8", newline=""
    ) as handle:
        writer = csv.writer(handle)
        writer.writerow(["域名"])
        for line in lines:
            writer.writerow([line])
        return handle.name


def run_quiet(options, **kwargs):
    with contextlib.redirect_stdout(io.StringIO()):
        return batch.run_batch(options, **kwargs)


class TestDomainLoading(unittest.TestCase):
    def test_load_unified_table_normalizes_domains(self):
        path = write_domains("# comment\nhttps://www.Example.com/path\nexample.org\n\n")
        try:
            self.assertEqual(batch.load_domains(path), ["example.com", "example.org"])
        finally:
            os.unlink(path)

    def test_load_limit(self):
        path = write_domains("a.com\nb.com\nc.com\n")
        try:
            self.assertEqual(batch.load_domains(path, limit=2), ["a.com", "b.com"])
        finally:
            os.unlink(path)

    def test_load_offset_and_limit(self):
        path = write_domains("a.com\nb.com\nc.com\nd.com\n")
        try:
            self.assertEqual(
                batch.load_domains(path, offset=1, limit=2), ["b.com", "c.com"]
            )
        finally:
            os.unlink(path)

    def test_load_unified_chinese_csv(self):
        with tempfile.NamedTemporaryFile(
            "w", suffix=".csv", delete=False, encoding="utf-8"
        ) as handle:
            handle.write(
                "域名,注册商,数据采集员,模板,网站标题,限制品类等级,服务器\n"
                "https://www.Example.co.uk/path,飞船,张三,7.es,,0,192.0.2.10\n"
                "example.org,ultahost,李四,2.us,,1,192.0.2.10\n"
            )
            path = handle.name
        try:
            self.assertEqual(batch.load_domains(path), ["example.co.uk", "example.org"])
        finally:
            os.unlink(path)

    def test_load_unified_table_rejects_duplicates(self):
        with tempfile.NamedTemporaryFile(
            "w", suffix=".csv", delete=False, encoding="utf-8"
        ) as handle:
            handle.write("域名\nexample.com\nexample.com\n")
            path = handle.name
        try:
            with self.assertRaisesRegex(ValueError, "重复"):
                batch.load_domains(path)
        finally:
            os.unlink(path)

    def test_load_rejects_headerless_legacy_site_tables(self):
        with tempfile.NamedTemporaryFile(
            "w", suffix=".conf", delete=False, encoding="utf-8"
        ) as handle:
            handle.write("https://www.example.com\t张三\t7.es\n")
            path = handle.name
        try:
            with self.assertRaisesRegex(ValueError, "旧格式建站表"):
                batch.load_domains(path)
        finally:
            os.unlink(path)

    def test_load_english_table_with_extra_columns(self):
        with tempfile.NamedTemporaryFile(
            "w", suffix=".csv", delete=False, encoding="utf-8"
        ) as handle:
            handle.write(
                "note,server,domain,user,template,notes\n"
                "x, A(192.0.2.10), https://www.example.com,张三,7.es,主站\n"
            )
            path = handle.name
        try:
            self.assertEqual(batch.load_domains(path), ["example.com"])
        finally:
            os.unlink(path)

    def test_load_table_with_explicit_table_config(self):
        with tempfile.NamedTemporaryFile(
            "w", suffix=".csv", delete=False, encoding="utf-8"
        ) as handle:
            handle.write("site_address,server\nexample.com,192.0.2.10\n")
            table_path = handle.name
        with tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8"
        ) as handle:
            handle.write('{"columns": {"site_address": "domain"}}')
            config_path = handle.name
        try:
            self.assertEqual(
                batch.load_domains(table_path, table_config=config_path),
                ["example.com"],
            )
        finally:
            os.unlink(table_path)
            os.unlink(config_path)


class TestNameserverComparison(unittest.TestCase):
    def test_normalize_and_equal(self):
        self.assertEqual(
            batch.normalize_nameservers(
                ["NS1.Example.com.", "ns2.example.com", "ns1.example.com"]
            ),
            ("ns1.example.com", "ns2.example.com"),
        )
        self.assertTrue(
            batch.nameservers_equal(
                ["NS2.Example.com.", "ns1.example.com"],
                ["ns1.example.com", "ns2.example.com"],
            )
        )
        self.assertFalse(
            batch.nameservers_equal(
                ["ns1.example.com", "old.example.com"],
                ["ns1.example.com", "ns2.example.com"],
            )
        )


class TestAccountSelection(unittest.TestCase):
    def test_by_name_email_and_index(self):
        accounts = [
            {"name": "cfz1", "email": "one@example.com"},
            {"name": "cfz2", "email": "two@example.com"},
        ]
        self.assertEqual(batch.pick_cf_account(accounts, "cfz2")["name"], "cfz2")
        self.assertEqual(
            batch.pick_cf_account(accounts, "one@example.com")["name"], "cfz1"
        )
        self.assertEqual(batch.pick_cf_account(accounts, "1")["name"], "cfz1")
        with self.assertRaises(ValueError):
            batch.pick_cf_account(accounts, "missing")


class TestSsConfigResolution(unittest.TestCase):
    def test_explicit_wins(self):
        self.assertEqual(batch.resolve_ss_config("explicit.csv"), "explicit.csv")

    def test_csv_then_fallback_then_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            standard = os.path.join(tmp, "spaceship_config.csv")
            fallback_dir = os.path.join(tmp, "domain_accounts")
            os.makedirs(fallback_dir)
            fallback = os.path.join(fallback_dir, "spaceship.csv")
            json_path = os.path.join(tmp, "spaceship_config.json")
            for path in (standard, fallback, json_path):
                with open(path, "w", encoding="utf-8") as handle:
                    handle.write("")
            with mock.patch.dict(
                os.environ, {"DEPLOY_CONFIGS": tmp, "SP_CONFIG_PATH": ""}
            ):
                self.assertEqual(batch.resolve_ss_config(""), standard)
                os.unlink(standard)
                self.assertEqual(batch.resolve_ss_config(""), fallback)
                os.unlink(fallback)
                self.assertEqual(batch.resolve_ss_config(""), json_path)


class TestParser(unittest.TestCase):
    def test_default_is_write_and_preview_aliases(self):
        parser = batch.build_parser()
        base = ["--cf-config", "cfg", "--cf-account", "acc", "--domains", "domains"]
        self.assertFalse(parser.parse_args(base).what_if)
        self.assertTrue(parser.parse_args(base + ["--what-if"]).what_if)
        self.assertTrue(parser.parse_args(base + ["--dry-run"]).what_if)
        self.assertEqual(parser.parse_args(base + ["--offset", "5"]).offset, 5)
        self.assertEqual(
            parser.parse_args(base + ["--cf-interval", "0.2"]).cf_interval, 0.2
        )


class TestBatchFlow(unittest.TestCase):
    def test_dry_run_plan_does_not_create_or_update(self):
        path = write_domains("new.com\nexisting.com\n")
        updater = FakeUpdater(
            zones=[
                {
                    "id": "id-existing.com",
                    "name": "existing.com",
                    "status": "active",
                    "name_servers": ["ns1.existing.com", "ns2.existing.com"],
                }
            ]
        )
        client = FakeSSClient(
            current={
                "existing.com": {
                    "provider": "custom",
                    "hosts": ["NS1.existing.com.", "ns2.existing.com"],
                }
            }
        )
        options = make_options(path, apply=False)
        try:
            rows, exit_code = run_quiet(options, updater=updater, ss_client=client)
        finally:
            os.unlink(path)
        self.assertEqual(exit_code, 0)
        self.assertEqual(updater.created, [])
        self.assertEqual(client.updated, [])
        by_domain = {row.domain: row for row in rows}
        self.assertEqual(by_domain["new.com"].zone_action, "would-create")
        self.assertEqual(by_domain["new.com"].ns_action, "skipped")
        self.assertEqual(by_domain["existing.com"].zone_action, "reused")
        self.assertEqual(by_domain["existing.com"].ns_action, "unchanged")
        self.assertEqual(by_domain["existing.com"].activation, "skipped")

    def test_apply_creates_updates_and_snapshots(self):
        path = write_domains("new.com\n")
        updater = FakeUpdater()
        client = FakeSSClient()
        options = make_options(path, apply=True)
        try:
            rows, exit_code = run_quiet(options, updater=updater, ss_client=client)
        finally:
            os.unlink(path)
        self.assertEqual(exit_code, 0)
        self.assertEqual(updater.created, ["new.com"])
        self.assertEqual(
            client.updated,
            [("new.com", "custom", ["ns1.new.com", "ns2.new.com"])],
        )
        self.assertEqual(rows[0].zone_action, "created")
        self.assertEqual(rows[0].ns_action, "updated")
        self.assertEqual(rows[0].activation, "pending:pending")

    def test_ns_unchanged_skips_update(self):
        path = write_domains("same.com\n")
        updater = FakeUpdater(
            zones=[
                {
                    "id": "id-same.com",
                    "name": "same.com",
                    "status": "active",
                    "name_servers": ["ns1.same.com", "ns2.same.com"],
                }
            ]
        )
        client = FakeSSClient(
            current={
                "same.com": {
                    "provider": "custom",
                    "hosts": ["NS2.same.com.", "ns1.same.com"],
                }
            }
        )
        options = make_options(path, apply=True)
        try:
            rows, exit_code = run_quiet(options, updater=updater, ss_client=client)
        finally:
            os.unlink(path)
        self.assertEqual(exit_code, 0)
        self.assertEqual(client.updated, [])
        self.assertEqual(rows[0].ns_action, "unchanged")
        self.assertEqual(rows[0].activation, "active")

    def test_cross_account_nameserver_fallback(self):
        class CrossAccountClient(FakeSSClient):
            def get_nameservers(self, domain):
                return None

            def get_domain_from_all_accounts(self, domain):
                return {
                    "account": "other",
                    "domain_info": {
                        "nameservers": {
                            "provider": "custom",
                            "hosts": ["ns2.same.com.", "ns1.same.com"],
                        }
                    },
                }

        path = write_domains("same.com\n")
        updater = FakeUpdater(
            zones=[
                {
                    "id": "id-same.com",
                    "name": "same.com",
                    "status": "active",
                    "name_servers": ["ns1.same.com", "ns2.same.com"],
                }
            ]
        )
        client = CrossAccountClient()
        options = make_options(path, apply=True)
        try:
            rows, exit_code = run_quiet(options, updater=updater, ss_client=client)
        finally:
            os.unlink(path)
        self.assertEqual(exit_code, 0)
        self.assertEqual(client.updated, [])
        self.assertEqual(rows[0].ns_action, "unchanged")

    def test_update_uses_known_owner_without_scan(self):
        class CountingClient(FakeSSClient):
            def __init__(self, current=None):
                super().__init__(current=current)
                self.scan_count = 0

            def get_domain_from_all_accounts(self, domain):
                self.scan_count += 1
                return super().get_domain_from_all_accounts(domain)

        path = write_domains("owner.com\n")
        updater = FakeUpdater(
            zones=[
                {
                    "id": "id-owner.com",
                    "name": "owner.com",
                    "status": "pending",
                    "name_servers": ["ns1.owner.com", "ns2.owner.com"],
                }
            ]
        )
        client = CountingClient(
            current={"owner.com": {"hosts": ["old1.example.com", "old2.example.com"]}}
        )
        options = make_options(path, apply=True)
        try:
            rows, exit_code = run_quiet(options, updater=updater, ss_client=client)
        finally:
            os.unlink(path)
        self.assertEqual(exit_code, 0)
        self.assertEqual(rows[0].ns_action, "updated")
        self.assertEqual(client.scan_count, 0)
        self.assertEqual(client.updated_accounts, ["ss-test"])

    def test_update_fallback_scans_once_and_uses_owner(self):
        class OwnerClient(FakeSSClient):
            def __init__(self):
                super().__init__()
                self.scan_count = 0

            def get_nameservers(self, domain):
                return None

            def get_domain_from_all_accounts(self, domain):
                self.scan_count += 1
                return {
                    "account": "other",
                    "domain_info": {
                        "nameservers": {
                            "hosts": ["old1.example.com", "old2.example.com"]
                        }
                    },
                }

        path = write_domains("other.com\n")
        updater = FakeUpdater(
            zones=[
                {
                    "id": "id-other.com",
                    "name": "other.com",
                    "status": "pending",
                    "name_servers": ["ns1.other.com", "ns2.other.com"],
                }
            ]
        )
        client = OwnerClient()
        options = make_options(path, apply=True)
        try:
            rows, exit_code = run_quiet(options, updater=updater, ss_client=client)
        finally:
            os.unlink(path)
        self.assertEqual(exit_code, 0)
        self.assertEqual(rows[0].ns_action, "updated")
        self.assertEqual(client.scan_count, 1)
        self.assertEqual(client.updated_accounts, ["other"])

    def test_wait_timeout_triggers_and_exits_2(self):
        path = write_domains("pending.com\n")
        updater = FakeUpdater(
            zones=[
                {
                    "id": "id-pending.com",
                    "name": "pending.com",
                    "status": "pending",
                    "name_servers": ["ns1.pending.com", "ns2.pending.com"],
                }
            ]
        )
        client = FakeSSClient(
            current={
                "pending.com": {
                    "provider": "custom",
                    "hosts": ["ns1.pending.com", "ns2.pending.com"],
                }
            }
        )
        options = make_options(
            path,
            apply=True,
            wait=True,
            trigger_check=True,
            activation_timeout=0,
        )
        try:
            rows, exit_code = run_quiet(options, updater=updater, ss_client=client)
        finally:
            os.unlink(path)
        self.assertEqual(exit_code, 2)
        self.assertEqual(updater.triggered, ["id-pending.com"])
        self.assertEqual(rows[0].activation, "pending:pending")

    def test_create_error_does_not_stop_batch(self):
        path = write_domains("bad.com\ngood.com\n")
        updater = FakeUpdater(fail_create={"bad.com"})
        client = FakeSSClient()
        options = make_options(path, apply=True)
        try:
            rows, exit_code = run_quiet(options, updater=updater, ss_client=client)
        finally:
            os.unlink(path)
        self.assertEqual(exit_code, 1)
        by_domain = {row.domain: row for row in rows}
        self.assertEqual(by_domain["bad.com"].zone_action, "error")
        self.assertTrue(by_domain["bad.com"].errors)
        self.assertEqual(by_domain["good.com"].zone_action, "created")
        self.assertEqual(by_domain["good.com"].ns_action, "updated")

    def test_parallel_creation(self):
        path = write_domains("a.com\nb.com\nc.com\n")
        updater = FakeUpdater()
        client = FakeSSClient()
        options = make_options(path, apply=True, threads=2)
        try:
            rows, exit_code = run_quiet(options, updater=updater, ss_client=client)
        finally:
            os.unlink(path)
        self.assertEqual(exit_code, 0)
        self.assertEqual(sorted(updater.created), ["a.com", "b.com", "c.com"])
        self.assertEqual({row.zone_action for row in rows}, {"created"})
        self.assertEqual({row.ns_action for row in rows}, {"updated"})

    def test_skip_ns_only_creates(self):
        path = write_domains("only.com\n")
        updater = FakeUpdater()
        options = make_options(path, apply=True, skip_ns=True)
        try:
            rows, exit_code = run_quiet(options, updater=updater)
        finally:
            os.unlink(path)
        self.assertEqual(exit_code, 0)
        self.assertEqual(updater.created, ["only.com"])
        self.assertEqual(rows[0].zone_action, "created")
        self.assertEqual(rows[0].ns_action, "skipped")
        self.assertEqual(rows[0].activation, "pending:pending")


class TestLoggingAndProgress(unittest.TestCase):
    def test_log_format_has_timestamp_and_level(self):
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            batch.configure_logging()
            batch.log("[zone] test")
        line = buffer.getvalue().strip()
        self.assertRegex(
            line,
            r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} \[INFO\] \[zone\] test$",
        )

    def test_default_output_contains_indexed_domain_events(self):
        path = write_domains("one.com\ntwo.com\n")
        updater = FakeUpdater()
        client = FakeSSClient()
        options = make_options(path, apply=True)
        buffer = io.StringIO()
        try:
            with contextlib.redirect_stdout(buffer):
                _, exit_code = batch.run_batch(
                    options, updater=updater, ss_client=client
                )
        finally:
            os.unlink(path)
        output = buffer.getvalue()
        self.assertEqual(exit_code, 0)
        self.assertIn("[1/2] one.com 创建成功", output)
        self.assertIn("[2/2] two.com 创建成功", output)
        self.assertIn("[1/2] one.com 更新 NS", output)
        self.assertIn("[1/2] one.com NS 已更新", output)
        self.assertRegex(
            output.splitlines()[0],
            r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} \[INFO\] ",
        )

    def test_wait_output_shows_activation_trigger_and_result(self):
        path = write_domains("pending.com\n")
        updater = FakeUpdater(
            zones=[
                {
                    "id": "id-pending.com",
                    "name": "pending.com",
                    "status": "pending",
                    "name_servers": ["ns1.pending.com", "ns2.pending.com"],
                }
            ]
        )
        client = FakeSSClient(
            current={
                "pending.com": {
                    "provider": "custom",
                    "hosts": ["ns1.pending.com", "ns2.pending.com"],
                }
            }
        )
        options = make_options(
            path,
            apply=True,
            wait=True,
            trigger_check=True,
            activation_timeout=0,
        )
        buffer = io.StringIO()
        try:
            with contextlib.redirect_stdout(buffer):
                _, exit_code = batch.run_batch(
                    options, updater=updater, ss_client=client
                )
        finally:
            os.unlink(path)
        output = buffer.getvalue()
        self.assertEqual(exit_code, 2)
        self.assertIn("催激活=开启", output)
        self.assertIn("[1/1] pending.com 已触发激活检查", output)
        self.assertIn("[激活] 第 1 轮：active=0/1 pending=1", output)


class TestCsvOutput(unittest.TestCase):
    def test_write_csv_has_bom_and_fields(self):
        path = write_domains("example.com\n")
        with tempfile.NamedTemporaryFile(suffix=".csv", delete=False) as handle:
            output = handle.name
        row = batch.Row(domain="example.com", zone_action="reused")
        row.add_error("ns: failed")
        try:
            batch.write_result_csv(output, [row], "cf-test")
            with open(output, "rb") as file_obj:
                self.assertTrue(file_obj.read(3) == b"\xef\xbb\xbf")
            with open(output, "r", encoding="utf-8-sig", newline="") as file_obj:
                reader = csv.DictReader(file_obj)
                self.assertEqual(reader.fieldnames, batch.CSV_FIELDNAMES)
                record = next(reader)
                self.assertEqual(record["domain"], "example.com")
                self.assertEqual(record["account"], "cf-test")
                self.assertEqual(record["error"], "ns: failed")
        finally:
            os.unlink(path)
            os.unlink(output)


if __name__ == "__main__":
    unittest.main()
