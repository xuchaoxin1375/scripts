"""repair_wp_elementor_migration.py 的纯逻辑与文件操作回归测试。

运行：
    python -X utf8 -m unittest discover -s wp/woocommerce/woo_df/sh/tests -p "test_repair_wp_elementor_migration.py" -v
"""

from __future__ import annotations

import io
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import MagicMock, patch

SH_DIR = Path(__file__).resolve().parent.parent
if str(SH_DIR) not in sys.path:
    sys.path.insert(0, str(SH_DIR))

from repair_wp_elementor_migration import (
    build_elementor_cache_delete_sql,
    build_elementor_update_sql,
    classify_elementor_hosts,
    cleanup_generated_css,
    derive_old_domains,
    discover_sites,
    is_auto_legacy_host,
    load_domain_map,
    main,
    normalize_hosts,
    parse_wp_config,
    replace_widget_option_urls,
    run_mysqldump,
    scan_generated_css_hosts,
)


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


class RepairElementorMigrationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="wp-elementor-repair-"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_update_sql_replaces_boundary_variants_and_escaped_json(self) -> None:
        sql = build_elementor_update_sql("old.example.com", "new.example.org")
        for variant in (
            "http://old.example.com",
            "https://old.example.com",
            "http://www.old.example.com",
            "https://www.old.example.com",
        ):
            self.assertIn(f"'{variant}/'", sql)
            self.assertIn(f"'{variant}?',", sql)
            self.assertIn(f"'{variant}\"',", sql)
            self.assertIn(f"'{variant}<'", sql)
            self.assertIn(f"CONCAT('{variant}', CHAR(92))", sql)
        for scheme in ("http", "https"):
            for host in ("old.example.com", "www.old.example.com"):
                escaped_old = (
                    f"CONCAT('{scheme}:', CHAR(92), '/', CHAR(92), '/', '{host}')"
                )
                self.assertIn(f"CONCAT({escaped_old}, CHAR(92))", sql)
                self.assertIn(f"CONCAT({escaped_old}, '\"')", sql)
                self.assertIn(f"CONCAT({escaped_old}, '<')", sql)
        self.assertIn("'__ELEMENTOR_MIGRATION_URL__'", sql)
        self.assertIn("'__ELEMENTOR_MIGRATION_ESCAPED_URL__'", sql)
        self.assertIn("'https://www.new.example.org'", sql)
        self.assertIn(
            "CONCAT('https:', CHAR(92), '/', CHAR(92), '/', 'www.new.example.org')",
            sql,
        )
        self.assertIn("WHERE meta_key = '_elementor_data'", sql)
        self.assertIn("meta_value LIKE '%old.example.com%'", sql)

    def test_cache_delete_sql_and_validation(self) -> None:
        delete_sql = build_elementor_cache_delete_sql("custom_")
        self.assertIn("DELETE FROM custom_postmeta", delete_sql)
        for key in (
            "_elementor_css",
            "_elementor_element_cache",
            "_elementor_page_assets",
        ):
            self.assertIn(f"'{key}'", delete_sql)
        with self.assertRaises(ValueError):
            build_elementor_update_sql("bad domain", "new.example.org")
        with self.assertRaises(ValueError):
            build_elementor_update_sql("old.example.com", "new.example.org", "wp_;drop")

    def test_replace_widget_option_urls_round_trips_serialized_php(self) -> None:
        import shutil

        if shutil.which("php") is None:
            self.skipTest("php 命令不可用")
        content = (
            '<figure><img src="https://www.old.example.com/a.png">'
            '<a href="http://old.example.com/b">x</a>'
            '<p>mail support@old.example.com</p></figure>'
        )
        serialized = (
            f'a:2:{{i:1;a:1:{{s:7:"content";s:{len(content)}:"{content}";}}'
            f'i:2;a:1:{{s:7:"content";s:0:"";}}}}'
        )
        updated = replace_widget_option_urls(
            serialized,
            ["old.example.com", "old.example.com"],
            "new.example.org",
        )
        self.assertIn('https://www.new.example.org/a.png', updated)
        self.assertIn('https://www.new.example.org/b', updated)
        self.assertIn("support@old.example.com", updated)
        self.assertNotIn("old.example.com/a.png", updated)
        self.assertNotIn("old.example.com/b", updated)
        # PHP 序列化字符串长度由 unserialize/serialize 重算，可再次反序列化。
        verify = subprocess.run(
            ["php", "-r", "$v=unserialize(stream_get_contents(STDIN)); echo $v[1]['content'];"],
            input=updated.encode("utf-8"),
            capture_output=True,
            check=True,
        )
        self.assertEqual(verify.stdout.decode("utf-8"), content.replace(
            "https://www.old.example.com/a.png", "https://www.new.example.org/a.png"
        ).replace(
            "http://old.example.com/b", "https://www.new.example.org/b"
        ))

    def test_normalize_hosts_handles_escaped_slashes(self) -> None:
        raw = (
            '[{"url":"http:\\/\\/old.example.com\\/a.png"},'
            '{"url":"https://www.new.example.org/b.png"}]'
        )
        hosts = normalize_hosts(raw)
        self.assertEqual(hosts["old.example.com"], 1)
        self.assertEqual(hosts["www.new.example.org"], 1)

    def test_auto_detects_reserved_test_hosts_and_ignores_w3_org(self) -> None:
        for host in ("muban5.test", "www.muban1.test", "site.local", "x.invalid"):
            self.assertTrue(is_auto_legacy_host(host), host)
        for host in ("www.w3.org", "cdn.example.com", "ukhomepartsclub.com", "wp.test."):
            self.assertFalse(is_auto_legacy_host(host), host)

        raw = (
            "http://muban5.test/a.jpg http://www.muban1.test/b.jpg "
            "http://ukhomeparts.test/c.jpg https://old.example.com/d.jpg "
            "https://cdn.example.com/e.jpg https://www.w3.org/2000/svg "
            "http://wp.test."
        )
        hosts = normalize_hosts(raw)
        old_hosts, other_hosts, auto_domains = classify_elementor_hosts(
            hosts,
            {"www.ukhomepartsclub.com"},
            ["old.example.com", "ukhomepartsclub.com"],
        )
        self.assertEqual(
            auto_domains,
            ["muban1.test", "muban5.test", "ukhomeparts.test"],
        )
        self.assertEqual(old_hosts["muban5.test"], 1)
        self.assertEqual(old_hosts["www.muban1.test"], 1)
        self.assertEqual(old_hosts["ukhomeparts.test"], 1)
        self.assertEqual(old_hosts["old.example.com"], 1)
        self.assertNotIn("www.w3.org", old_hosts)
        self.assertNotIn("www.w3.org", other_hosts)
        self.assertNotIn("wp.test.", old_hosts)
        self.assertNotIn("wp.test.", other_hosts)
        self.assertEqual(dict(other_hosts), {"cdn.example.com": 1})

    def test_scan_generated_css_hosts_lists_old_css_hosts(self) -> None:
        site = self.tmp / "site"
        css_dir = site / "wp-content" / "uploads" / "elementor" / "css"
        write_text(
            css_dir / "post-10.css",
            'body{background:url("https://www.ukhomeparts.com/a.jpg")}'
            'div{background:url("https://www.ukhomepartsclub.com/b.jpg")}'
            'svg{background:url("https://www.w3.org/c.svg")}',
        )
        write_text(
            css_dir / "post-414.css",
            'body{background:url("https://www.ukhomeparts.com/d.jpg")}',
        )
        write_text(css_dir / "post-10.css.bak", "https://ignored.example.com/x.jpg")
        write_text(css_dir / "nested" / "keep.css", "https://nested.example.com/x.jpg")
        hosts = scan_generated_css_hosts(site)
        self.assertEqual(hosts["www.ukhomeparts.com"], 2)
        self.assertEqual(hosts["www.ukhomepartsclub.com"], 1)
        self.assertEqual(hosts["www.w3.org"], 1)
        self.assertNotIn("ignored.example.com", hosts)
        self.assertNotIn("nested.example.com", hosts)
        self.assertEqual(scan_generated_css_hosts(self.tmp / "missing"), {})

    def test_cleanup_only_removes_direct_css_files(self) -> None:
        site = self.tmp / "site"
        css_dir = site / "wp-content" / "uploads" / "elementor" / "css"
        post_css = css_dir / "post-13.css"
        global_css = css_dir / "global.css"
        keep_php = css_dir / "index.php"
        nested_css = css_dir / "nested" / "keep.css"
        outside_css = self.tmp / "outside.css"
        link_css = css_dir / "linked.css"
        for path in (post_css, global_css, keep_php, nested_css, outside_css):
            write_text(path, "body{}")
        link_css.symlink_to(outside_css)

        removed = cleanup_generated_css(site)
        self.assertEqual({p.name for p in removed}, {"post-13.css", "global.css"})
        self.assertFalse(post_css.exists())
        self.assertFalse(global_css.exists())
        self.assertTrue(keep_php.is_file())
        self.assertTrue(nested_css.is_file())
        self.assertTrue(outside_css.is_file())
        self.assertTrue(link_css.is_symlink())
        self.assertEqual(cleanup_generated_css(site), [])
        self.assertEqual(cleanup_generated_css(self.tmp / "missing"), [])

    def test_domain_map_and_site_discovery(self) -> None:
        map_file = self.tmp / "map.txt"
        write_text(
            map_file,
            "# comment\nnew.example.org old.example.com www.old.example.com\n",
        )
        mapping = load_domain_map(map_file)
        self.assertEqual(
            mapping["new.example.org"],
            ["old.example.com", "www.old.example.com"],
        )
        bad_map = self.tmp / "bad.txt"
        write_text(bad_map, "onlyonecolumn\n")
        with self.assertRaises(ValueError):
            load_domain_map(bad_map)

        site_root = self.tmp / "www" / "alice" / "new.example.org" / "wordpress"
        config = site_root / "wp-config.php"
        write_text(
            config,
            "<?php\ndefine( 'DB_NAME','alice_new_example_org');\n"
            "$table_prefix = 'wp_';\n",
        )
        write_text(site_root.parent / "old.example.com" / ".keep", "")
        sites = discover_sites(self.tmp / "www")
        self.assertEqual(len(sites), 1)
        site = sites[0]
        self.assertEqual(site.user, "alice")
        self.assertEqual(site.domain, "new.example.org")
        self.assertEqual(site.db_name, "alice_new_example_org")
        self.assertEqual(parse_wp_config(config), ("alice_new_example_org", "wp_"))
        self.assertEqual(
            derive_old_domains(site, {}),
            ["old.example.com", "new.example.org"],
        )
        self.assertEqual(
            derive_old_domains(site, {"new.example.org": ["mapped.example.com"]}),
            ["mapped.example.com", "new.example.org"],
        )

    def test_mysqldump_backup_uses_safe_replace_format(self) -> None:
        out = self.tmp / "postmeta.sql.gz"
        proc = MagicMock()
        proc.stdout = io.BytesIO(b"-- MySQL dump\n")
        proc.stderr = io.BytesIO(b"")
        proc.wait.return_value = 0
        with patch(
            "repair_wp_elementor_migration.subprocess.Popen", return_value=proc
        ) as popen:
            run_mysqldump(
                "test_db", "wp_", "localhost", 3306, "root", "secret", out
            )
        cmd = popen.call_args[0][0]
        for option in ("--no-create-info", "--replace", "--skip-add-drop-table"):
            self.assertIn(option, cmd)
        self.assertNotIn("secret", " ".join(cmd))

    def test_apply_requires_explicit_selection(self) -> None:
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            rc = main(["--root", str(self.tmp), "--apply"])
        self.assertEqual(rc, 2)
        self.assertIn("--apply 需要", stderr.getvalue())

    def test_invalid_root_returns_nonzero(self) -> None:
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            rc = main(["--root", str(self.tmp / "missing")])
        self.assertEqual(rc, 2)
        self.assertIn("站点根目录不存在", stderr.getvalue())


class RepairElementorMigrationIntegrationMetadataTest(unittest.TestCase):
    def test_cli_help_does_not_connect_mysql(self) -> None:
        script = SH_DIR / "repair_wp_elementor_migration.py"
        result = subprocess.run(
            [sys.executable, str(script), "--help"],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--apply", result.stdout)
        self.assertIn("--site-file", result.stdout)
        self.assertIn("--warm", result.stdout)

    def test_discover_rejects_invalid_wp_config(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="wp-elementor-repair-"))
        try:
            site = tmp / "www" / "alice" / "bad.example.com" / "wordpress"
            write_text(site / "wp-config.php", "<?php\n")
            self.assertEqual(discover_sites(tmp / "www"), [])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
