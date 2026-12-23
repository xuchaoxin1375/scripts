"""precheck_wp_php_runtime.py 的回归测试。

运行：
    python -X utf8 -m unittest discover -s wp/woocommerce/woo_df/sh/tests -p "test_precheck_wp_php_runtime.py" -v
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

SH_DIR = Path(__file__).resolve().parent.parent
if str(SH_DIR) not in sys.path:
    sys.path.insert(0, str(SH_DIR))

from precheck_wp_php_runtime import (
    LogSummary,
    SiteCheck,
    SiteInfo,
    detect_heavy_stack,
    evaluate_risk,
    format_bytes,
    infer_php_version,
    main,
    parse_error_log,
    parse_ini_values,
    parse_size_bytes,
    parse_vhost_php_version,
    parse_wp_memory_constants,
    resolve_effective_memory,
    resolve_setting,
)


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


class PrecheckPhpRuntimeLogicTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="wp-php-precheck-"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_parse_size_bytes_and_format(self) -> None:
        self.assertEqual(parse_size_bytes("128M"), 128 * 1024**2)
        self.assertEqual(parse_size_bytes("1G"), 1024**3)
        self.assertEqual(parse_size_bytes("512K"), 512 * 1024)
        self.assertEqual(parse_size_bytes("-1"), -1)
        self.assertIsNone(parse_size_bytes(""))
        self.assertIsNone(parse_size_bytes("abc"))
        self.assertEqual(format_bytes(128 * 1024**2), "128M")
        self.assertEqual(format_bytes(1024**3), "1G")
        self.assertEqual(format_bytes(-1), "unlimited")
        self.assertEqual(format_bytes(None), "")

    def test_parse_ini_values_handles_comments_sections_and_quotes(self) -> None:
        values = parse_ini_values(
            "; comment\n"
            "[www]\n"
            "memory_limit = 1G ; inline\n"
            "max_execution_time = \"300\"\n"
            "php_admin_value[memory_limit] = 128M\n"
            "open_basedir=/www/:/tmp/\n"
        )
        self.assertEqual(values["memory_limit"], "1G")
        self.assertEqual(values["max_execution_time"], "300")
        self.assertEqual(values["php_admin_value[memory_limit]"], "128M")
        self.assertEqual(values["open_basedir"], "/www/:/tmp/")
        self.assertNotIn("www", values)

    def test_parse_wp_memory_constants_skips_comments(self) -> None:
        config = self.tmp / "wp-config.php"
        write_text(
            config,
            "<?php\n"
            "// define('WP_MEMORY_LIMIT', '64M');\n"
            "/* define('WP_MAX_MEMORY_LIMIT', '128M'); */\n"
            "define( 'WP_MEMORY_LIMIT', '512M' );\n"
            "define(\"WP_MAX_MEMORY_LIMIT\", \"1G\");\n",
        )
        self.assertEqual(
            parse_wp_memory_constants(config), ("512M", "1G")
        )
        self.assertEqual(parse_wp_memory_constants(self.tmp / "missing.php"), ("", ""))

    def test_resolve_setting_precedence(self) -> None:
        php_ini = {"memory_limit": "128M"}
        pool = {
            "php_value[memory_limit]": "256M",
            "php_admin_value[memory_limit]": "512M",
        }
        user_ini = {"memory_limit": "1G"}
        self.assertEqual(
            resolve_setting("memory_limit", php_ini, pool, user_ini),
            ("512M", "php_admin_value", True),
        )
        pool.pop("php_admin_value[memory_limit]")
        self.assertEqual(
            resolve_setting("memory_limit", php_ini, pool, user_ini),
            ("1G", ".user.ini", False),
        )
        user_ini.pop("memory_limit")
        self.assertEqual(
            resolve_setting("memory_limit", php_ini, pool, user_ini),
            ("256M", "php-fpm pool", False),
        )
        pool.pop("php_value[memory_limit]")
        self.assertEqual(
            resolve_setting("memory_limit", php_ini, pool, user_ini),
            ("128M", "php.ini", False),
        )
        self.assertEqual(
            resolve_setting("post_max_size", php_ini, pool, user_ini),
            ("", "", False),
        )

    def test_resolve_effective_memory_respects_wp_raise_and_admin_fix(self) -> None:
        self.assertEqual(
            resolve_effective_memory("128M", "php.ini", False, "512M"),
            ("512M", "WP_MEMORY_LIMIT"),
        )
        self.assertEqual(
            resolve_effective_memory("1G", "php.ini", False, "512M"),
            ("1G", "php.ini"),
        )
        self.assertEqual(
            resolve_effective_memory("128M", "php_admin_value", True, "512M"),
            ("128M", "php_admin_value"),
        )
        self.assertEqual(
            resolve_effective_memory("-1", "php.ini", False, "512M"),
            ("unlimited", "php.ini"),
        )

    def test_vhost_php_version_and_single_install_fallback(self) -> None:
        vhost = self.tmp / "example.com.conf"
        write_text(vhost, "server {\n include enable-php-85.conf;\n}\n")
        self.assertEqual(parse_vhost_php_version(vhost), "85")
        php_root = self.tmp / "php"
        (php_root / "85").mkdir(parents=True)
        self.assertEqual(infer_php_version("missing.com", self.tmp, php_root), "85")
        self.assertEqual(infer_php_version("example.com", self.tmp, php_root), "85")

    def test_parse_error_log_counts_only_window_and_config_split(self) -> None:
        log_path = self.tmp / "example.com.error.log"
        write_text(
            log_path,
            "2026/12/23 14:00:00 [error] PHP Fatal error: Allowed memory size of "
            "134217728 bytes exhausted (tried to allocate 2097152 bytes)\n"
            "2026/12/23 15:50:00 [error] PHP Fatal error: Allowed memory size of "
            "134217728 bytes exhausted (tried to allocate 2097152 bytes)\n"
            "2026/12/23 15:51:00 [error] PHP Fatal error: Maximum execution time of "
            "30 seconds exceeded in /tmp/a.php\n"
            "2026/12/23 15:52:00 [error] open() \"/tmp/favicon.ico\" failed\n",
        )
        summary = parse_error_log(
            log_path,
            since=dt.datetime(2026, 12, 23, 12, 0, 0),
            config_mtime=dt.datetime(2026, 12, 23, 15, 0, 0),
            tail_bytes=1_000_000,
        )
        self.assertEqual(summary.mem_fatals, 2)
        self.assertEqual(summary.mem_fatals_since_config, 1)
        self.assertEqual(summary.last_mem_fatal, "2026-12-23 15:50:00")
        self.assertEqual(summary.exec_fatals, 1)
        self.assertEqual(summary.exec_fatals_since_config, 1)
        self.assertEqual(summary.last_exec_fatal, "2026-12-23 15:51:00")

        limited = parse_error_log(
            log_path,
            since=dt.datetime(2026, 12, 23, 15, 45, 0),
            config_mtime=dt.datetime(2026, 12, 23, 16, 0, 0),
            tail_bytes=1_000_000,
        )
        self.assertEqual(limited.mem_fatals, 1)
        self.assertEqual(limited.mem_fatals_since_config, 0)

    def test_detect_heavy_stack(self) -> None:
        site = self.tmp / "site"
        write_text(
            site / "wp-content" / "plugins" / "woocommerce" / "woocommerce.php",
            "<?php\n",
        )
        write_text(
            site / "wp-content" / "plugins" / "elementor" / "elementor.php",
            "<?php\n",
        )
        self.assertEqual(detect_heavy_stack(site), ["woocommerce", "elementor"])
        self.assertEqual(detect_heavy_stack(self.tmp / "missing"), [])

    def test_evaluate_risk_rules(self) -> None:
        site = SiteInfo(root=self.tmp, user="alice", domain="example.com")

        def check(**kwargs: object) -> SiteCheck:
            base = SiteCheck(
                site=site,
                effective_memory_limit="1G",
                max_execution_time="300",
                stack=["woocommerce", "elementor"],
                log=LogSummary(),
            )
            for key, value in kwargs.items():
                setattr(base, key, value)
            return base

        risk, _detail = evaluate_risk(check(), 256, 128)
        self.assertEqual(risk, "ok")
        risk, detail = evaluate_risk(
            check(effective_memory_limit="128M"), 256, 128
        )
        self.assertEqual(risk, "fail")
        self.assertIn("128M", detail)
        risk, _detail = evaluate_risk(
            check(effective_memory_limit="192M"), 256, 128
        )
        self.assertEqual(risk, "fail")
        risk, _detail = evaluate_risk(
            check(effective_memory_limit="192M", stack=[]), 256, 128
        )
        self.assertEqual(risk, "warn")
        risk, _detail = evaluate_risk(
            check(log=LogSummary(mem_fatals=3, last_mem_fatal="2026-12-23 15:00:00")),
            256,
            128,
        )
        self.assertEqual(risk, "warn")
        risk, _detail = evaluate_risk(
            check(
                log=LogSummary(
                    mem_fatals=1,
                    mem_fatals_since_config=1,
                    last_mem_fatal="2026-12-23 15:50:00",
                )
            ),
            256,
            128,
        )
        self.assertEqual(risk, "fail")
        risk, _detail = evaluate_risk(
            check(max_execution_time="30"), 256, 128
        )
        self.assertEqual(risk, "warn")

    def test_cli_end_to_end_and_report(self) -> None:
        root = self.tmp / "www"
        site_root = root / "alice" / "example.com" / "wordpress"
        write_text(
            site_root / "wp-config.php",
            "<?php\ndefine('DB_NAME', 'alice_example_com');\n",
        )
        write_text(
            site_root / "wp-content" / "plugins" / "woocommerce" / "woocommerce.php",
            "<?php\n",
        )
        write_text(site_root / ".user.ini", "memory_limit=128M\n")
        vhost_dir = self.tmp / "vhost"
        write_text(vhost_dir / "example.com.conf", "include enable-php-85.conf;\n")
        php_ini = self.tmp / "php" / "85" / "etc" / "php.ini"
        write_text(
            php_ini,
            "memory_limit = 1G\nmax_execution_time = 300\n"
            "post_max_size = 50M\nupload_max_filesize = 50M\n",
        )
        log_dir = self.tmp / "logs"
        log_dir.mkdir()
        report = self.tmp / "report.tsv"

        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = main(
                [
                    "--root", str(root),
                    "--vhost-dir", str(vhost_dir),
                    "--php-root", str(self.tmp / "php"),
                    "--log-dir", str(log_dir),
                    "--report", str(report),
                ]
            )
        self.assertEqual(rc, 1)
        self.assertIn("fail 1", out.getvalue())
        with report.open(encoding="utf-8") as handle:
            rows = list(csv.DictReader(handle, delimiter="\t"))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["domain"], "example.com")
        self.assertEqual(rows[0]["memory_source"], ".user.ini")
        self.assertEqual(rows[0]["effective_memory_limit"], "128M")
        self.assertEqual(rows[0]["risk"], "fail")

        write_text(site_root / ".user.ini", "memory_limit=512M\n")
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = main(
                [
                    "--root", str(root),
                    "--vhost-dir", str(vhost_dir),
                    "--php-root", str(self.tmp / "php"),
                    "--log-dir", str(log_dir),
                    "--site", "example.com",
                ]
            )
        self.assertEqual(rc, 0)
        self.assertIn("ok 1", out.getvalue())

        err = io.StringIO()
        with redirect_stderr(err):
            rc = main(["--root", str(self.tmp / "missing")])
        self.assertEqual(rc, 2)
        self.assertIn("站点根目录不存在", err.getvalue())

    def test_cli_help_and_threshold_validation(self) -> None:
        script = SH_DIR / "precheck_wp_php_runtime.py"
        result = subprocess.run(
            [sys.executable, str(script), "--help"],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--report", result.stdout)
        self.assertIn("--critical-memory-mb", result.stdout)
        err = io.StringIO()
        with redirect_stderr(err):
            rc = main(
                [
                    "--root", str(self.tmp),
                    "--min-memory-mb", "128",
                    "--critical-memory-mb", "256",
                ]
            )
        self.assertEqual(rc, 2)
        self.assertIn("不能大于", err.getvalue())


if __name__ == "__main__":
    unittest.main()
