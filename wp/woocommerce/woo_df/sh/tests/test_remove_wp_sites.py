"""remove_wp_sites.py 回归测试。

运行：
    python3 -X utf8 -m unittest discover -s wp/woocommerce/woo_df/sh/tests -p "test_remove_wp_sites.py" -v
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import signal
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

SCRIPT = Path(__file__).resolve().parent.parent / "remove_wp_sites.py"


def load_module() -> Any:
    spec = importlib.util.spec_from_file_location("remove_wp_sites_under_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class FakeBackend:
    def __init__(
        self,
        sites: list[dict[str, str]] | None = None,
        databases: list[dict[str, str]] | None = None,
    ) -> None:
        self.sites = [dict(row) for row in (sites or [])]
        self.databases = [dict(row) for row in (databases or [])]
        self.delete_calls: list[tuple[str, str]] = []
        self.database_record_delete_calls: list[str] = []
        self.fail_panel_ids: set[str] = set()
        self.nginx_test_ok = True
        self.reload_ok = True
        self.nginx_test_calls = 0
        self.reload_calls = 0
        self.site_delete_delay = 0.0

    def list_sites(self) -> list[dict[str, str]]:
        return [dict(row) for row in self.sites]

    def list_database_records(self) -> list[dict[str, str]]:
        return [dict(row) for row in self.databases]

    def delete_site(self, site_id: str, site_name: str) -> tuple[bool, str]:
        self.delete_calls.append((site_id, site_name))
        if self.site_delete_delay:
            time.sleep(self.site_delete_delay)
        if site_id in self.fail_panel_ids:
            return False, "mock panel failure"
        self.sites = [row for row in self.sites if row.get("id") != site_id]
        return True, "SITE_DEL_SUCCESS"

    def delete_database_record(self, db_name: str) -> tuple[bool, str]:
        self.database_record_delete_calls.append(db_name)
        self.databases = [row for row in self.databases if row.get("name") != db_name]
        return True, "removed"

    def check_nginx_config(self) -> tuple[bool, str]:
        self.nginx_test_calls += 1
        return self.nginx_test_ok, "nginx: configuration file test is successful"

    def reload_webserver(self) -> tuple[bool, str]:
        self.reload_calls += 1
        return self.reload_ok, "reloaded"


class FakeDb:
    def __init__(self, databases: list[str] | None = None) -> None:
        self.databases = set(databases or [])
        self.drop_calls: list[str] = []
        self.fail_names: set[str] = set()
        self.stubborn_names: set[str] = set()
        self.drop_delay = 0.0
        self.list_calls = 0

    def test_connection(self) -> str:
        return "8.0-fake"

    def list_databases(self) -> set[str]:
        self.list_calls += 1
        return set(self.databases)

    def drop_database(
        self,
        db_name: str,
        *,
        stop_event: threading.Event | None = None,
        registry: Any = None,
        log_cb: Any = None,
    ) -> tuple[bool, str]:
        self.drop_calls.append(db_name)
        if self.drop_delay:
            time.sleep(self.drop_delay)
        if stop_event is not None and stop_event.is_set():
            raise InterruptedError("mock interrupted")
        if log_cb is not None:
            log_cb(f"fake drop {db_name}")
        if db_name in self.fail_names:
            return False, "mock drop failure"
        if db_name not in self.stubborn_names:
            self.databases.discard(db_name)
        return True, "dropped"


class RemoveWpSitesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = load_module()

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.wwwroot = self.root / "wwwroot"
        self.panel_dir = self.root / "panel"
        self.nginx_dir = self.panel_dir / "vhost" / "nginx"
        self.apache_dir = self.panel_dir / "vhost" / "apache"
        self.rewrite_dir = self.panel_dir / "vhost" / "rewrite"
        self.cert_dir = self.panel_dir / "vhost" / "cert"
        self.open_basedir_dir = self.panel_dir / "vhost" / "open_basedir" / "nginx"
        self.ols_dir = self.panel_dir / "vhost" / "openlitespeed"
        self.logs_dir = self.root / "wwwlogs"
        self.create_state_dir = self.root / "create_status"
        self.state_dir = self.root / "state"
        self.log_dir = self.root / "logs"
        for path in (
            self.wwwroot,
            self.nginx_dir,
            self.apache_dir,
            self.rewrite_dir,
            self.cert_dir,
            self.open_basedir_dir,
            self.ols_dir,
            self.logs_dir,
            self.create_state_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)
        self.input_path = self.root / "sites.txt"
        self.input_path.write_text("example.com\n", encoding="utf-8")
        patches = [
            mock.patch.object(self.mod, "DEFAULT_NGINX_CONF_DIR", self.nginx_dir),
            mock.patch.object(self.mod, "DEFAULT_APACHE_CONF_DIR", self.apache_dir),
            mock.patch.object(self.mod, "DEFAULT_REWRITE_DIR", self.rewrite_dir),
            mock.patch.object(self.mod, "DEFAULT_CERT_DIR", self.cert_dir),
            mock.patch.object(
                self.mod, "DEFAULT_OPEN_BASEDIR_NGINX_DIR", self.open_basedir_dir
            ),
            mock.patch.object(self.mod, "DEFAULT_OLS_DIR", self.ols_dir),
            mock.patch.object(self.mod, "DEFAULT_WWWLOGS_DIR", self.logs_dir),
            mock.patch.object(
                self.mod, "DEFAULT_CREATE_STATE_DIR", self.create_state_dir
            ),
            mock.patch.object(self.mod, "DEFAULT_PROJECT_ROOTS", (self.wwwroot,)),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.logger = self.mod.Logger(quiet=True)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def create_site_file(self, owner: str, domain: str, extra: str = "") -> Path:
        site_dir = self.wwwroot / owner / domain
        (site_dir / "wordpress" / "wp-content").mkdir(parents=True, exist_ok=True)
        (site_dir / "wordpress" / "wp-content" / "index.php").write_text(
            "<?php\n", encoding="utf-8"
        )
        (site_dir / ".user.ini").write_text("open_basedir=/tmp/\n", encoding="utf-8")
        if extra:
            extra_path = site_dir / extra
            extra_path.parent.mkdir(parents=True, exist_ok=True)
            extra_path.write_text("extra\n", encoding="utf-8")
        return site_dir

    def create_residuals(self, domain: str) -> list[Path]:
        files = [
            self.nginx_dir / f"{domain}.conf",
            self.nginx_dir / f"{domain}.conf.bak",
            self.nginx_dir / "well-known" / f"{domain}.conf",
            self.nginx_dir / "extension" / domain / "site_total.conf",
            self.apache_dir / f"{domain}.conf",
            self.rewrite_dir / f"{domain}.conf",
            self.open_basedir_dir / f"{domain}.conf",
            self.cert_dir / domain / f"{domain}.pem",
            self.ols_dir / f"{domain}.conf",
            self.logs_dir / f"{domain}.log",
            self.logs_dir / f"{domain}.error.log",
            self.logs_dir / f"{domain}-access.log",
            self.create_state_dir / f"{domain}.done",
            self.create_state_dir / f"{domain}.failed",
        ]
        for path in files:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x\n", encoding="utf-8")
        return files

    def run_cli(
        self,
        backend: FakeBackend,
        db: FakeDb,
        extra_args: list[str] | None = None,
        *,
        root: bool = True,
    ) -> tuple[int, str, str]:
        argv = [
            "-s",
            str(self.input_path),
            "-r",
            str(self.wwwroot),
            "--create-state-dir",
            str(self.create_state_dir),
            "--state-dir",
            str(self.state_dir),
            "--log-dir",
            str(self.log_dir),
            "--progress-interval",
            "3600",
            "--heartbeat-interval",
            "3600",
        ]
        if extra_args:
            argv.extend(extra_args)
        stdout = io.StringIO()
        stderr = io.StringIO()
        old_int = signal.getsignal(signal.SIGINT)
        old_term = signal.getsignal(signal.SIGTERM)
        try:
            with (
                mock.patch.object(self.mod, "PanelBackend", return_value=backend),
                mock.patch.object(self.mod, "MysqlClient", return_value=db),
                mock.patch.object(
                    self.mod.os, "geteuid", return_value=0 if root else 1000
                ),
                contextlib.redirect_stdout(stdout),
                contextlib.redirect_stderr(stderr),
            ):
                rc = self.mod.main(argv)
        finally:
            signal.signal(signal.SIGINT, old_int)
            signal.signal(signal.SIGTERM, old_term)
        return rc, stdout.getvalue(), stderr.getvalue()

    def test_help_documents_options_defaults_and_examples(self) -> None:
        help_text = self.mod.build_parser().format_help()
        for expected in (
            "--site-list-file",
            "--project-root",
            "--db-host",
            "--db-password",
            "--jobs",
            "--dry-run",
            "--report",
            "--state-dir",
            "--log-dir",
            "--create-state-dir",
            "--progress-interval",
            "--heartbeat-interval",
            "--quiet",
            "--verbose",
            "btpython /path/to/remove_wp_sites.py",
            "默认: 4",
        ):
            self.assertIn(expected, help_text)

    def test_parse_site_list_bom_crlf_comments_duplicates_and_only(self) -> None:
        self.input_path.write_bytes(
            "\ufeff# comment\r\n\r\nExample.COM \r\nwww.example.com\r\nexample.com\r\n".encode(
                "utf-8"
            )
        )
        domains, warnings = self.mod.parse_site_list(self.input_path, "www.example.com")
        self.assertEqual(domains, ["www.example.com"])
        self.assertTrue(any("重复域名" in item for item in warnings))

        self.input_path.write_text("example.com\nbad/domain\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.mod.parse_site_list(self.input_path)
        self.input_path.write_text("example.com\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.mod.parse_site_list(self.input_path, "missing.example.com")

    def test_build_plans_resolves_owner_panel_database_and_residuals(self) -> None:
        site_dir = self.create_site_file("alice", "example.com")
        residuals = self.create_residuals("example.com")
        panel_rows = [
            {
                "id": "7",
                "name": "example.com",
                "path": str(site_dir / "wordpress"),
            }
        ]
        plans = self.mod.build_plans(
            ["example.com"],
            project_roots=[self.wwwroot],
            paths=self.mod.default_paths(),
            create_state_dirs=[self.create_state_dir],
            panel_rows=panel_rows,
            panel_db_rows=[{"id": "1", "name": "alice_example.com"}],
            db_names={"alice_example.com"},
            state_dir=self.state_dir,
            logger=self.logger,
        )
        self.assertEqual(len(plans), 1)
        plan = plans[0]
        self.assertEqual(plan.owner, "alice")
        self.assertEqual(plan.site_path, site_dir)
        self.assertEqual(plan.db_name, "alice_example.com")
        self.assertTrue(plan.db_exists)
        self.assertTrue(plan.panel_db_record)
        self.assertEqual(plan.panel_site_id, "7")
        self.assertEqual(plan.action, "remove")
        self.assertEqual(plan.issues, [])
        for path in residuals:
            self.assertTrue(
                any(path == item or item in path.parents for item in plan.residuals),
                f"未识别残留: {path}",
            )

    def test_dry_run_prints_plan_and_creates_no_state_or_log(self) -> None:
        site_dir = self.create_site_file("alice", "example.com")
        self.create_residuals("example.com")
        backend = FakeBackend(
            [
                {
                    "id": "1",
                    "name": "example.com",
                    "path": str(site_dir / "wordpress"),
                }
            ]
        )
        db = FakeDb(["alice_example.com"])
        rc, stdout, stderr = self.run_cli(backend, db, ["--dry-run"])
        self.assertEqual(rc, 0, stderr)
        self.assertIn(self.mod.PLAN_HEADER, stdout)
        self.assertIn("example.com\talice\t", stdout)
        self.assertIn("\talice_example.com\t1\t1\t1\t1\t14\tremove\t", stdout)
        self.assertFalse(self.state_dir.exists())
        self.assertFalse(self.log_dir.exists())
        self.assertTrue(site_dir.exists())
        self.assertIn("alice_example.com", db.databases)
        self.assertEqual(backend.delete_calls, [])
        self.assertEqual(db.drop_calls, [])

    def test_dry_run_conflict_returns_one_and_report_is_readonly(self) -> None:
        self.create_site_file("alice", "example.com")
        self.create_site_file("bob", "example.com")
        backend = FakeBackend()
        db = FakeDb()
        rc, stdout, stderr = self.run_cli(backend, db, ["--dry-run"])
        self.assertEqual(rc, 1)
        self.assertIn("conflict", stdout)
        self.assertIn("multiple_site_dirs", stderr)
        self.assertFalse(self.state_dir.exists())
        self.assertFalse(self.log_dir.exists())

        rc, report_out, report_err = self.run_cli(backend, db, ["--report"])
        self.assertEqual(rc, 0, report_err)
        self.assertIn(self.mod.REPORT_HEADER, report_out)
        self.assertIn("conflict", report_out)
        self.assertFalse(self.state_dir.exists())
        self.assertFalse(self.log_dir.exists())

    def test_full_cleanup_flow_cleans_all_artifacts_and_writes_state(self) -> None:
        site_dir = self.create_site_file("alice", "example.com")
        residuals = self.create_residuals("example.com")
        backend = FakeBackend(
            [
                {
                    "id": "1",
                    "name": "example.com",
                    "path": str(site_dir / "wordpress"),
                }
            ],
            [{"id": "9", "name": "alice_example.com"}],
        )
        db = FakeDb(["alice_example.com"])
        rc, stdout, stderr = self.run_cli(backend, db, ["--jobs", "2"])
        self.assertEqual(rc, 0, stderr)
        self.assertEqual(stdout, "")
        self.assertFalse(site_dir.exists())
        for path in residuals:
            self.assertFalse(path.exists(), f"残留未清理: {path}")
        self.assertEqual(db.drop_calls, ["alice_example.com"])
        self.assertNotIn("alice_example.com", db.databases)
        self.assertEqual(backend.delete_calls, [("1", "example.com")])
        self.assertEqual(backend.database_record_delete_calls, ["alice_example.com"])
        self.assertEqual(backend.nginx_test_calls, 1)
        self.assertEqual(backend.reload_calls, 1)

        state_file = self.state_dir / "sites" / "example.com.json"
        state = json.loads(state_file.read_text(encoding="utf-8"))
        self.assertEqual(state["status"], "success")
        self.assertEqual(state["owner"], "alice")
        self.assertEqual(state["db_name"], "alice_example.com")
        result_file = self.log_dir / "results.d" / "example.com.tsv"
        self.assertTrue(result_file.is_file())
        self.assertIn("\tsuccess\t", result_file.read_text(encoding="utf-8"))
        results = (self.log_dir / "results.tsv").read_text(encoding="utf-8")
        self.assertIn("example.com\talice\t", results)
        self.assertTrue((self.log_dir / "example.com.log").is_file())
        self.assertIn("[worker 1/", stderr)
        self.assertIn("[汇总] 输入站点=1 待移除=1 成功=1", stderr)

    def test_panel_delete_failure_keeps_site_and_records_failure(self) -> None:
        site_dir = self.create_site_file("alice", "example.com")
        backend = FakeBackend(
            [
                {
                    "id": "1",
                    "name": "example.com",
                    "path": str(site_dir / "wordpress"),
                }
            ]
        )
        backend.fail_panel_ids.add("1")
        db = FakeDb(["alice_example.com"])
        rc, _stdout, stderr = self.run_cli(backend, db)
        self.assertEqual(rc, 1)
        self.assertTrue(site_dir.exists())
        self.assertIn("alice_example.com", db.databases)
        self.assertEqual(db.drop_calls, [])
        self.assertEqual(backend.reload_calls, 0)
        state = json.loads(
            (self.state_dir / "sites" / "example.com.json").read_text(encoding="utf-8")
        )
        self.assertEqual(state["status"], "failed")
        self.assertIn("panel_delete_failed", state["note"])
        self.assertIn("失败: domain=example.com", stderr)

    def test_reload_failure_aborts_cleanup_but_keeps_panel_changes(self) -> None:
        site_dir = self.create_site_file("alice", "example.com")
        backend = FakeBackend(
            [
                {
                    "id": "1",
                    "name": "example.com",
                    "path": str(site_dir / "wordpress"),
                }
            ]
        )
        backend.nginx_test_ok = False
        db = FakeDb(["alice_example.com"])
        rc, _stdout, stderr = self.run_cli(backend, db)
        self.assertEqual(rc, 1)
        self.assertTrue(site_dir.exists())
        self.assertIn("alice_example.com", db.databases)
        self.assertEqual(backend.reload_calls, 0)
        state = json.loads(
            (self.state_dir / "sites" / "example.com.json").read_text(encoding="utf-8")
        )
        self.assertEqual(state["status"], "failed")
        self.assertIn("webserver_reload_failed", state["note"])
        self.assertIn("Web 服务重载失败", stderr)

    def test_resume_skips_completed_and_retries_failed_site(self) -> None:
        self.input_path.write_text(
            "one.example.com\ntwo.example.com\n", encoding="utf-8"
        )
        site_one = self.create_site_file("alice", "one.example.com")
        site_two = self.create_site_file("alice", "two.example.com")
        self.create_residuals("one.example.com")
        self.create_residuals("two.example.com")
        backend = FakeBackend(
            [
                {
                    "id": "1",
                    "name": "one.example.com",
                    "path": str(site_one / "wordpress"),
                },
                {
                    "id": "2",
                    "name": "two.example.com",
                    "path": str(site_two / "wordpress"),
                },
            ]
        )
        db = FakeDb(["alice_one.example.com", "alice_two.example.com"])
        db.fail_names.add("alice_two.example.com")
        rc, _stdout, _stderr = self.run_cli(backend, db, ["--jobs", "1"])
        self.assertEqual(rc, 1)
        self.assertFalse(site_one.exists())
        self.assertFalse(site_two.exists())
        state_one = json.loads(
            (self.state_dir / "sites" / "one.example.com.json").read_text(
                encoding="utf-8"
            )
        )
        state_two = json.loads(
            (self.state_dir / "sites" / "two.example.com.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(state_one["status"], "success")
        self.assertEqual(state_two["status"], "failed")
        self.assertIn("alice_two.example.com", db.databases)
        self.assertEqual(len(backend.delete_calls), 2)

        db.fail_names.clear()
        backend.delete_calls.clear()
        rc, _stdout, stderr = self.run_cli(backend, db, ["--jobs", "1"])
        self.assertEqual(rc, 0, stderr)
        self.assertEqual(backend.delete_calls, [])
        self.assertEqual(db.drop_calls.count("alice_one.example.com"), 1)
        self.assertEqual(db.drop_calls.count("alice_two.example.com"), 2)
        state_two = json.loads(
            (self.state_dir / "sites" / "two.example.com.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(state_two["status"], "success")
        results = (self.log_dir / "results.tsv").read_text(encoding="utf-8")
        self.assertIn("one.example.com", results)
        self.assertIn("two.example.com", results)
        self.assertIn("already_removed", results)

    def test_state_success_but_recreated_artifact_conflicts_without_delete(
        self,
    ) -> None:
        site_dir = self.create_site_file("alice", "example.com")
        mgr = self.mod
        state = mgr.SiteState(
            domain="example.com",
            owner="alice",
            site_path=str(site_dir),
            db_name="alice_example.com",
            panel_site_id="1",
            status="success",
            stage="verify",
        )
        self.state_dir.mkdir(parents=True, exist_ok=True)
        mgr.write_state_file(self.state_dir, state)
        backend = FakeBackend()
        db = FakeDb()
        rc, _stdout, stderr = self.run_cli(backend, db)
        self.assertEqual(rc, 1)
        self.assertTrue(site_dir.exists())
        self.assertEqual(backend.delete_calls, [])
        self.assertEqual(db.drop_calls, [])
        self.assertIn("state_success_but_artifacts_remain", stderr)
        self.assertFalse(self.log_dir.exists())

    def test_final_verification_catches_stubborn_database(self) -> None:
        site_dir = self.create_site_file("alice", "example.com")
        backend = FakeBackend(
            [
                {
                    "id": "1",
                    "name": "example.com",
                    "path": str(site_dir / "wordpress"),
                }
            ]
        )
        db = FakeDb(["alice_example.com"])
        db.stubborn_names.add("alice_example.com")
        rc, _stdout, stderr = self.run_cli(backend, db)
        self.assertEqual(rc, 1)
        self.assertFalse(site_dir.exists())
        state = json.loads(
            (self.state_dir / "sites" / "example.com.json").read_text(encoding="utf-8")
        )
        self.assertEqual(state["status"], "failed")
        self.assertIn("final_verification_failed", state["note"])
        self.assertIn("database_still_exists", state["note"])
        self.assertIn("最终校验失败", stderr)

    def test_concurrent_workers_progress_peaks_above_one(self) -> None:
        self.input_path.write_text("a.example.com\nb.example.com\n", encoding="utf-8")
        site_a = self.create_site_file("alice", "a.example.com")
        site_b = self.create_site_file("alice", "b.example.com")
        backend = FakeBackend(
            [
                {"id": "1", "name": "a.example.com", "path": str(site_a / "wordpress")},
                {"id": "2", "name": "b.example.com", "path": str(site_b / "wordpress")},
            ]
        )
        db = FakeDb(["alice_a.example.com", "alice_b.example.com"])
        db.drop_delay = 0.2
        rc, _stdout, stderr = self.run_cli(backend, db, ["--jobs", "2"])
        self.assertEqual(rc, 0, stderr)
        self.assertIn("[worker 1/2]", stderr)
        self.assertIn("[worker 2/2]", stderr)
        self.assertRegex(stderr, r"实际并发峰值=[2-9]")

    def test_panel_backend_delete_site_uses_zero_flags_and_single_reload_skip(
        self,
    ) -> None:
        recorded: list[Any] = []

        class FakeArgs:
            pass

        class FakePanelSite:
            def DeleteSite(self, args: Any, multiple: Any = None) -> dict[str, Any]:
                recorded.append((args.__dict__.copy(), multiple))
                return {"status": True, "msg": "SITE_DEL_SUCCESS"}

        class FakePublic:
            @staticmethod
            def dict_obj() -> FakeArgs:
                return FakeArgs()

            @staticmethod
            def M(table: str) -> Any:
                return FakeM()

        class FakeM:
            def field(self, *_args: Any) -> FakeM:
                return self

            def select(self) -> list[dict[str, Any]]:
                return [
                    {
                        "id": 1,
                        "name": "example.com",
                        "path": "/www/wwwroot/a/example.com/wordpress",
                    }
                ]

            def where(self, *_args: Any) -> FakeM:
                return self

        fake_public = types.ModuleType("public")
        fake_public.dict_obj = FakePublic.dict_obj  # type: ignore[attr-defined]
        fake_public.M = FakePublic.M  # type: ignore[attr-defined]
        fake_panel_site = types.ModuleType("panelSite")
        fake_panel_site.panelSite = FakePanelSite  # type: ignore[attr-defined]
        fake_database = types.ModuleType("database")
        saved = {
            name: sys.modules.get(name) for name in ("public", "panelSite", "database")
        }
        sys.modules["public"] = fake_public
        sys.modules["panelSite"] = fake_panel_site
        sys.modules["database"] = fake_database
        try:
            backend = self.mod.PanelBackend()
            ok, msg = backend.delete_site("1", "example.com")
            self.assertTrue(ok)
            self.assertEqual(msg, "SITE_DEL_SUCCESS")
            args, multiple = recorded[0]
            self.assertEqual(multiple, 1)
            self.assertEqual(args["id"], "1")
            self.assertEqual(args["webname"], "example.com")
            self.assertEqual(args["path"], "0")
            self.assertEqual(args["database"], "0")
            self.assertEqual(args["ftp"], "0")
        finally:
            for name, module in saved.items():
                if module is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = module

    def test_mysql_drop_sql_escapes_and_password_not_in_argv(self) -> None:
        sql = self.mod.MysqlClient.build_drop_sql("alice_example.com")
        self.assertIn("DROP DATABASE IF EXISTS `alice_example.com`", sql)
        self.assertIn("SCHEMA_NAME='alice_example.com'", sql)
        escaped = self.mod.MysqlClient.build_drop_sql("a'b`c\\d")
        self.assertIn("`a'b``c\\d`", escaped)
        self.assertIn("SCHEMA_NAME='a''b`c\\\\d'", escaped)

        with mock.patch.object(self.mod.shutil, "which", return_value="/usr/bin/mysql"):
            client = self.mod.MysqlClient(
                host="127.0.0.1", port="3306", user="root", password="secret-value"
            )
        argv = client._base_command()
        self.assertIn("-h", argv)
        self.assertIn("127.0.0.1", argv)
        self.assertIn("-P", argv)
        self.assertIn("3306", argv)
        self.assertIn("-u", argv)
        self.assertIn("root", argv)
        self.assertNotIn("secret-value", " ".join(argv))
        self.assertEqual(client.env.get("MYSQL_PWD"), "secret-value")

    def test_run_tracked_command_respects_stop_event(self) -> None:
        stop_event = threading.Event()
        timer = threading.Timer(0.2, stop_event.set)
        timer.start()
        started = time.monotonic()
        try:
            result = self.mod.run_tracked_command(
                ["bash", "-c", "sleep 5"], timeout=10, stop_event=stop_event
            )
        finally:
            timer.cancel()
        elapsed = time.monotonic() - started
        self.assertTrue(result.interrupted)
        self.assertLess(elapsed, 2.5)

    def test_progress_line_marks_unknown_eta_when_sample_insufficient(self) -> None:
        stats = self.mod.RunStats(total=10)
        stats.set_phase("并行清理", 10)
        stats.record_result("success")
        line = self.mod.build_progress_line(stats.snapshot(), time.monotonic())
        self.assertIn("阶段=并行清理", line)
        self.assertIn("成功=1", line)
        self.assertIn("未知(样本不足)", line)

        for _ in range(8):
            stats.record_result("success")
        line2 = self.mod.build_progress_line(stats.snapshot(), time.monotonic() + 60)
        self.assertIn("约", line2)

    def test_progress_reporter_emits_progress_and_heartbeat(self) -> None:
        stats = self.mod.RunStats(total=1)
        stats.set_phase("并行清理", 1)
        stats.set_active(
            "worker:1",
            label="worker 1/1",
            task_index=1,
            task_total=1,
            domain="example.com",
            stage="files",
        )
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            reporter = self.mod.ProgressReporter(
                stats,
                self.mod.Logger(),
                progress_interval=1,
                heartbeat_interval=1,
                quiet=False,
            )
            reporter.start()
            time.sleep(2.2)
            reporter.stop()
        output = stderr.getvalue()
        self.assertIn("[进度] 阶段=并行清理", output)
        self.assertIn("[心跳] worker 1/1", output)
        self.assertIn("domain=example.com", output)
        self.assertIn("阶段=files", output)

    def test_interrupt_marks_site_interrupted_and_rerun_resumes(self) -> None:
        site_dir = self.create_site_file("alice", "example.com")
        backend = FakeBackend(
            [
                {
                    "id": "1",
                    "name": "example.com",
                    "path": str(site_dir / "wordpress"),
                }
            ]
        )

        class InterruptingDb(FakeDb):
            def __init__(self, databases: list[str]) -> None:
                super().__init__(databases)
                self.interrupt_once = True

            def drop_database(
                self,
                db_name: str,
                *,
                stop_event: threading.Event | None = None,
                registry: Any = None,
                log_cb: Any = None,
            ) -> tuple[bool, str]:
                if self.interrupt_once and stop_event is not None:
                    self.interrupt_once = False
                    stop_event.set()
                    raise InterruptedError("mock signal")
                return super().drop_database(
                    db_name,
                    stop_event=stop_event,
                    registry=registry,
                    log_cb=log_cb,
                )

        db = InterruptingDb(["alice_example.com"])
        rc, _stdout, stderr = self.run_cli(backend, db)
        self.assertEqual(rc, 130)
        state = json.loads(
            (self.state_dir / "sites" / "example.com.json").read_text(encoding="utf-8")
        )
        self.assertEqual(state["status"], "interrupted")
        self.assertIn("中断=1", stderr)
        self.assertIn("alice_example.com", db.databases)

        rc2, _stdout, stderr2 = self.run_cli(backend, db)
        self.assertEqual(rc2, 0, stderr2)
        self.assertNotIn("alice_example.com", db.databases)
        state2 = json.loads(
            (self.state_dir / "sites" / "example.com.json").read_text(encoding="utf-8")
        )
        self.assertEqual(state2["status"], "success")
        self.assertFalse(site_dir.exists())


if __name__ == "__main__":
    unittest.main()
