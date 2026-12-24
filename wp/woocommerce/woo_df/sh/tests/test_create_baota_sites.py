"""create_baota_sites.py --new-site 模式回归测试。

运行：
    python -X utf8 -m unittest discover -s wp/woocommerce/woo_df/sh/tests -p "test_create_baota_sites.py" -v
"""

from __future__ import annotations

import importlib.util
import io
import sys
import tempfile
import types
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

SCRIPT = (
    Path(__file__).resolve().parent.parent
    / "backup_sites"
    / "create_baota_sites.py"
)


def load_create_baota_module() -> Any:
    fake_fcntl = types.ModuleType("fcntl")
    fake_fcntl.LOCK_EX = 2  # type: ignore[attr-defined]
    fake_fcntl.LOCK_NB = 1  # type: ignore[attr-defined]
    fake_fcntl.LOCK_UN = 8  # type: ignore[attr-defined]
    fake_fcntl.flock = lambda *args: None  # type: ignore[attr-defined]
    previous = sys.modules.get("fcntl")
    sys.modules["fcntl"] = fake_fcntl
    try:
        spec = importlib.util.spec_from_file_location(
            "create_baota_sites_under_test", SCRIPT
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        return module
    finally:
        if previous is None:
            sys.modules.pop("fcntl", None)
        else:
            sys.modules["fcntl"] = previous


class FakeBackend:
    def __init__(self) -> None:
        self.sites_by_name: dict[str, dict[str, Any]] = {}
        self.sites_by_path: dict[str, dict[str, Any]] = {}
        self.sites_by_id: dict[str, dict[str, Any]] = {}
        self.domains_by_name: dict[str, dict[str, Any]] = {}
        self.site_count_value = 0
        self.domain_count_value = 0
        self.added: list[tuple[str, str, str]] = []

    def add_site(self, site: Any, php: str) -> dict[str, Any]:
        self.added.append((site.target, str(site.root), php))
        return {"siteStatus": True, "siteId": "101"}

    def site_for_domain(
        self, domain: str, port: str = "80"
    ) -> dict[str, Any] | None:
        row = self.domains_by_name.get(f"{domain.lower()}:{port}")
        if not row:
            return None
        return self.sites_by_id.get(str(row.get("pid", "")))


class FakePanelBackend(FakeBackend):
    def __init__(self, rewrite_dir: Path, nginx_dir: Path) -> None:
        super().__init__()
        self.rewrite_dir = rewrite_dir
        self.nginx_dir = nginx_dir

    def reload_maps(self) -> None:
        return None

    def add_site(self, site: Any, php: str) -> dict[str, Any]:
        self.added.append((site.target, str(site.root), php))
        site.root.mkdir(parents=True, exist_ok=True)
        (site.root / ".user.ini").write_text(
            f"open_basedir={site.root}:/tmp/\n", encoding="utf-8"
        )
        (self.rewrite_dir / f"{site.target}.conf").write_bytes(b"")
        (self.nginx_dir / f"{site.target}.conf").write_text(
            f"root {site.root};\n"
            f"server_name {' '.join(site.all_domains)};\n"
            f"include enable-php-{php}.conf;\n",
            encoding="utf-8",
        )
        site_id = str(len(self.added))
        row = {
            "id": site_id,
            "name": site.target,
            "path": str(site.root),
            "status": "1",
        }
        self.sites_by_name[site.target.lower()] = row
        self.sites_by_path[str(site.root)] = row
        self.sites_by_id[site_id] = row
        for domain in site.all_domains:
            self.domains_by_name[f"{domain.lower()}:80"] = {
                "pid": site_id,
                "name": domain,
                "port": "80",
            }
        return {"siteStatus": True, "siteId": site_id}

    def site_count(self) -> int:
        return len(self.sites_by_id)

    def domain_count(self) -> int:
        return len(self.domains_by_name)


class CreateBaotaSitesNewSiteTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = load_create_baota_module()

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.logger = self.mod.Logger(quiet=True)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_merge_user_ini_keeps_original_and_adds_missing_open_basedir(
        self,
    ) -> None:
        merged = self.mod.merge_user_ini_content(
            "memory_limit=256M\n",
            "open_basedir=/www/wwwroot/a/:/tmp/\n",
        )
        self.assertEqual(
            merged,
            "open_basedir=/www/wwwroot/a/:/tmp/\nmemory_limit=256M\n",
        )
        original_with_open = (
            "open_basedir=/www/wwwroot/a/:/tmp/:/www\n"
            "memory_limit=256M\n"
        )
        self.assertEqual(
            self.mod.merge_user_ini_content(
                original_with_open,
                "open_basedir=/www/wwwroot/a/:/tmp/\n",
            ),
            original_with_open,
        )

    def test_resolve_rewrite_config_new_site_default_and_custom(self) -> None:
        batch = self.root / "sites.txt"
        batch.write_text(
            "example.com,www.example.com|/www/wwwroot/example.com/wordpress|0|0|85\n",
            encoding="utf-8",
        )
        parser = self.mod.build_parser()
        args = parser.parse_args(
            ["--batch-file", str(batch), "--new-site", "--dry-run"]
        )
        self.mod.validate_common(args, parser)
        self.assertIsNone(args._rewrite_template_path)
        self.assertEqual(
            args._rewrite_bytes,
            self.mod.DEFAULT_WP_REWRITE_CONTENT.encode("utf-8"),
        )

        template = self.root / "rewrite.conf"
        template.write_text("location / { try_files $uri $uri/ /index.php; }\n", encoding="utf-8")
        custom = parser.parse_args(
            [
                "--batch-file",
                str(batch),
                "--new-site",
                "--dry-run",
                "--rewrite-template",
                str(template),
            ]
        )
        self.mod.validate_common(custom, parser)
        self.assertEqual(custom._rewrite_template_path, template)
        self.assertIsNone(custom._rewrite_bytes)

    def test_validate_migration_mode_requires_rewrite_template(self) -> None:
        batch = self.root / "sites.txt"
        batch.write_text(
            "example.com,www.example.com|/www/wwwroot/example.com/wordpress|0|0|85\n",
            encoding="utf-8",
        )
        parser = self.mod.build_parser()
        args = parser.parse_args(["--batch-file", str(batch), "--dry-run"])
        missing_template = self.root / "missing-template.conf"
        with mock.patch.object(
            self.mod, "DEFAULT_REWRITE_TEMPLATE", missing_template
        ):
            with mock.patch("sys.stderr", new_callable=io.StringIO) as stderr:
                with self.assertRaises(SystemExit):
                    self.mod.validate_common(args, parser)
            self.assertIn("rewrite 模板不存在", stderr.getvalue())

    def test_new_site_classifier_accepts_empty_root_and_skips_wp_config(self) -> None:
        site = self.mod.SitePlan(
            source="",
            target="example.com",
            user="",
            layer="",
            root=self.root / "wwwroot" / "example.com" / "wordpress",
            aliases=("www.example.com",),
            php="85",
        )
        state_dir = self.root / "state"
        backend = FakeBackend()
        rewrite_dir = self.root / "rewrite"
        nginx_dir = self.root / "nginx"
        rewrite_dir.mkdir()
        nginx_dir.mkdir()
        with (
            mock.patch.object(self.mod, "DEFAULT_REWRITE_DIR", rewrite_dir),
            mock.patch.object(self.mod, "DEFAULT_NGINX_CONF_DIR", nginx_dir),
        ):
            classifier = self.mod.SiteClassifier(
                backend=backend,
                state_dir=state_dir,
                rewrite_template=None,
                open_basedir_extra="/www",
                logger=self.logger,
                new_site=True,
                rewrite_bytes=self.mod.DEFAULT_WP_REWRITE_CONTENT.encode("utf-8"),
            )
            item = classifier.classify(site, "85")
            self.assertEqual(item.action, "create")
            self.assertEqual(item.report_status, "missing")

            migration = self.mod.SiteClassifier(
                backend=backend,
                state_dir=state_dir,
                rewrite_template=None,
                open_basedir_extra="/www",
                logger=self.logger,
                new_site=False,
                rewrite_bytes=self.mod.DEFAULT_WP_REWRITE_CONTENT.encode("utf-8"),
            )
            migration_item = migration.classify(site, "85")
            self.assertEqual(migration_item.action, "conflict")
            self.assertIn("site_root_missing", migration_item.note)
            self.assertIn("wp_config_missing", migration_item.note)

    def test_new_site_classifier_reports_existing_ok_and_repair(self) -> None:
        root = self.root / "wwwroot" / "example.com" / "wordpress"
        site = self.mod.SitePlan(
            source="",
            target="example.com",
            user="",
            layer="",
            root=root,
            aliases=("www.example.com",),
            php="85",
        )
        state_dir = self.root / "state"
        rewrite_dir = self.root / "rewrite"
        nginx_dir = self.root / "nginx"
        rewrite_dir.mkdir()
        nginx_dir.mkdir()
        rewrite = rewrite_dir / "example.com.conf"
        rewrite.write_text("location / { try_files $uri $uri/ /index.php; }\n", encoding="utf-8")
        (nginx_dir / "example.com.conf").write_text(
            f"root {root};\n"
            "server_name example.com www.example.com;\n"
            "include enable-php-85.conf;\n",
            encoding="utf-8",
        )
        backend = FakeBackend()
        site_row = {"id": "1", "name": "example.com", "path": str(root), "status": "1"}
        backend.sites_by_name["example.com"] = site_row
        backend.sites_by_path[str(root)] = site_row
        backend.sites_by_id["1"] = site_row
        backend.domains_by_name["example.com:80"] = {"pid": "1", "name": "example.com", "port": "80"}
        backend.domains_by_name["www.example.com:80"] = {"pid": "1", "name": "www.example.com", "port": "80"}
        with (
            mock.patch.object(self.mod, "DEFAULT_REWRITE_DIR", rewrite_dir),
            mock.patch.object(self.mod, "DEFAULT_NGINX_CONF_DIR", nginx_dir),
        ):
            classifier = self.mod.SiteClassifier(
                backend=backend,
                state_dir=state_dir,
                rewrite_template=None,
                open_basedir_extra="/www",
                logger=self.logger,
                new_site=True,
                rewrite_bytes=self.mod.DEFAULT_WP_REWRITE_CONTENT.encode("utf-8"),
            )
            item = classifier.classify(site, "85")
            self.assertEqual(item.action, "skip")
            self.assertEqual(item.report_status, "ok")
            rewrite.write_text("", encoding="utf-8")
            item = classifier.classify(site, "85")
            self.assertEqual(item.action, "repair")
            self.assertIn("rewrite_empty", item.note)

    def _run_new_site_main(
        self,
        *,
        preexisting_user_ini: str | None = None,
    ) -> tuple[int, Path, Path, Any]:
        root = self.root / "wwwroot" / "example.com" / "wordpress"
        if preexisting_user_ini is not None:
            root.mkdir(parents=True)
            (root / ".user.ini").write_text(
                preexisting_user_ini, encoding="utf-8"
            )
        rewrite_dir = self.root / "rewrite"
        nginx_dir = self.root / "nginx"
        rewrite_dir.mkdir()
        nginx_dir.mkdir()
        batch = self.root / "sites.txt"
        batch.write_text(
            f"example.com,www.example.com|{root}|0|0|85\n",
            encoding="utf-8",
        )
        state_dir = self.root / "state"
        log_dir = self.root / "logs"
        results = self.root / "results.tsv"
        backend = FakePanelBackend(rewrite_dir, nginx_dir)
        with (
            mock.patch.object(self.mod, "DEFAULT_REWRITE_DIR", rewrite_dir),
            mock.patch.object(self.mod, "DEFAULT_NGINX_CONF_DIR", nginx_dir),
            mock.patch.object(self.mod, "PanelBackend", lambda: backend),
            mock.patch.object(
                self.mod, "validate_php_version", lambda php: None
            ),
            mock.patch.object(
                self.mod,
                "normalize_batch_root",
                lambda raw, target, wwwroot, number: Path(raw),
            ),
            mock.patch.object(self.mod, "run_command", lambda *a, **k: (0, "ok")),
            mock.patch.object(
                self.mod.os, "geteuid", create=True, return_value=0
            ),
        ):
            code = self.mod.main(
                [
                    "--batch-file",
                    str(batch),
                    "--new-site",
                    "--state-dir",
                    str(state_dir),
                    "--log-dir",
                    str(log_dir),
                    "--results",
                    str(results),
                    "--quiet",
                ]
            )
        return code, rewrite_dir, results, backend

    def test_new_site_main_empty_site_keeps_default_user_ini_and_writes_rewrite(
        self,
    ) -> None:
        code, rewrite_dir, results, backend = self._run_new_site_main()
        self.assertEqual(code, 0)
        root = self.root / "wwwroot" / "example.com" / "wordpress"
        self.assertEqual(len(backend.added), 1)
        self.assertEqual(
            (root / ".user.ini").read_text(encoding="utf-8"),
            f"open_basedir={root}:/tmp/\n",
        )
        self.assertEqual(
            (rewrite_dir / "example.com.conf").read_bytes(),
            self.mod.DEFAULT_WP_REWRITE_CONTENT.encode("utf-8"),
        )
        self.assertIn("\tsuccess\t", results.read_text(encoding="utf-8"))

    def test_new_site_main_restores_existing_user_ini_after_add_site(
        self,
    ) -> None:
        original = (
            "open_basedir=/www/wwwroot/example.com/:/tmp/:/www\n"
            "memory_limit=256M\n"
        )
        code, rewrite_dir, results, backend = self._run_new_site_main(
            preexisting_user_ini=original
        )
        self.assertEqual(code, 0)
        root = self.root / "wwwroot" / "example.com" / "wordpress"
        self.assertEqual(len(backend.added), 1)
        self.assertEqual((root / ".user.ini").read_text(encoding="utf-8"), original)
        self.assertEqual(
            (rewrite_dir / "example.com.conf").read_bytes(),
            self.mod.DEFAULT_WP_REWRITE_CONTENT.encode("utf-8"),
        )
        self.assertIn("\tsuccess\t", results.read_text(encoding="utf-8"))

    def test_new_site_creator_writes_wp_rewrite_and_restores_user_ini(self) -> None:
        root = self.root / "wwwroot" / "example.com" / "wordpress"
        root.mkdir(parents=True)
        site = self.mod.SitePlan(
            source="",
            target="example.com",
            user="",
            layer="",
            root=root,
            aliases=("www.example.com",),
            php="85",
        )
        rewrite_dir = self.root / "rewrite"
        rewrite_dir.mkdir()
        original_ini = (
            "open_basedir=/www/wwwroot/example.com/:/tmp/:/www\n"
            "memory_limit=256M\n"
        )
        (root / ".user.ini").write_text(original_ini, encoding="utf-8")
        backend = FakeBackend()
        with (
            mock.patch.object(self.mod, "DEFAULT_REWRITE_DIR", rewrite_dir),
            mock.patch.object(self.mod, "DEFAULT_NGINX_CONF_DIR", self.root / "nginx"),
        ):
            classifier = self.mod.SiteClassifier(
                backend=backend,
                state_dir=self.root / "state",
                rewrite_template=None,
                open_basedir_extra="/www",
                logger=self.logger,
                new_site=True,
                rewrite_bytes=self.mod.DEFAULT_WP_REWRITE_CONTENT.encode("utf-8"),
            )
            creator = self.mod.SiteCreator(
                backend=backend,
                classifier=classifier,
                rewrite_template=None,
                open_basedir_extra="/www",
                logger=self.logger,
                new_site=True,
                rewrite_bytes=self.mod.DEFAULT_WP_REWRITE_CONTENT.encode("utf-8"),
            )
            snapshot = creator.snapshot_user_ini(site)
            self.assertIsNotNone(snapshot)
            (root / ".user.ini").write_text(
                "open_basedir=/www/wwwroot/example.com/:/tmp/\n",
                encoding="utf-8",
            )
            creator.restore_user_ini(site, snapshot)
            self.assertEqual(
                (root / ".user.ini").read_text(encoding="utf-8"),
                original_ini,
            )
            creator.restore_rewrite(site)
            self.assertEqual(
                (rewrite_dir / "example.com.conf").read_bytes(),
                self.mod.DEFAULT_WP_REWRITE_CONTENT.encode("utf-8"),
            )

            (root / ".user.ini").write_text("keep=1\n", encoding="utf-8")
            creator.restore_user_ini(site, None)
            self.assertEqual(
                (root / ".user.ini").read_text(encoding="utf-8"),
                "keep=1\n",
            )


if __name__ == "__main__":
    unittest.main()
