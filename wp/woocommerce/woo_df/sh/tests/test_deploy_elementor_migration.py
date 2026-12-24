"""deploy_wp_full.sh 的 Elementor 迁移修复函数回归测试。

运行：
    python -X utf8 -m unittest discover -s wp/woocommerce/woo_df/sh/tests -p "test_deploy_elementor_migration.py" -v
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SH_DIR = Path(__file__).resolve().parent.parent
DEPLOY_SCRIPT = SH_DIR / "deploy_wp_full.sh"
FUNCTIONS = (
    "is_valid_domain_name",
    "build_elementor_migration_sql",
    "mysql_cmd",
    "update_elementor_after_import",
    "cleanup_elementor_generated_css",
)


def run_bash(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", *args],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


class DeployElementorMigrationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        script_text = DEPLOY_SCRIPT.read_text(encoding="utf-8")
        blocks: list[str] = []
        for name in FUNCTIONS:
            start = script_text.index(f"{name}() {{")
            end_marker = f"export -f {name}"
            end = script_text.index(end_marker, start)
            end = script_text.index("\n", end) + 1
            blocks.append(script_text[start:end])
        cls.function_body = "\n".join(blocks)

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="wp-elementor-migration-"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_function(
        self, body: str, extra_env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        helper = self.tmp / "helper.sh"
        script = (
            "#!/usr/bin/env bash\n"
            "set -u\n"
            "log() { printf '%s\\n' \"$*\"; }\n"
            + self.function_body
            + "\n"
            + body
        )
        helper.write_text(script, encoding="utf-8", newline="\n")
        if not extra_env:
            return run_bash([str(helper)])
        env = {"PATH": "/usr/bin:/bin", **extra_env}
        return subprocess.run(
            ["bash", str(helper)],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
        )

    def test_sql_rewrites_plain_and_escaped_variants(self) -> None:
        body = (
            "sql=\"$(build_elementor_migration_sql old.example.com new.example.org)\" || exit 1\n"
            "printf '%s\\n' \"$sql\"\n"
        )
        result = self.run_function(body)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        sql = result.stdout
        for variant in (
            "http://old.example.com",
            "https://old.example.com",
            "http://www.old.example.com",
            "https://www.old.example.com",
        ):
            self.assertIn(f"'{variant}/'", sql)
            self.assertIn(f"'{variant}?',", sql)
            self.assertIn(f"'{variant}\"',", sql)
            self.assertIn(f"CONCAT('{variant}', CHAR(92))", sql)
        for scheme in ("http", "https"):
            for host in ("old.example.com", "www.old.example.com"):
                escaped_old = (
                    f"CONCAT('{scheme}:', CHAR(92), '/', CHAR(92), '/', '{host}')"
                )
                self.assertIn(f"CONCAT({escaped_old}, CHAR(92))", sql)
                self.assertIn(f"CONCAT({escaped_old}, '\"')", sql)
        self.assertIn("'__ELEMENTOR_MIGRATION_URL__'", sql)
        self.assertIn("'__ELEMENTOR_MIGRATION_ESCAPED_URL__'", sql)
        self.assertIn("'https://www.new.example.org'", sql)
        self.assertIn(
            "CONCAT('https:', CHAR(92), '/', CHAR(92), '/', 'www.new.example.org')",
            sql,
        )
        self.assertIn("WHERE meta_key = '_elementor_data'", sql)
        self.assertIn("meta_value LIKE '%old.example.com%'", sql)
        self.assertIn("DELETE FROM wp_postmeta", sql)
        for meta_key in (
            "_elementor_css",
            "_elementor_element_cache",
            "_elementor_page_assets",
        ):
            self.assertIn(f"'{meta_key}'", sql)
        # 先映射到占位符，再把占位符落到最终地址，避免新旧域名包含时递归替换。
        self.assertLess(
            sql.index("'__ELEMENTOR_MIGRATION_URL__', 'https://www.new.example.org'"),
            sql.index("WHERE meta_key = '_elementor_data'"),
        )

    def test_sql_handles_same_domain_and_custom_table_prefix(self) -> None:
        body = (
            "build_elementor_migration_sql example.com example.com custom_ || exit 1\n"
        )
        result = self.run_function(body)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("UPDATE custom_postmeta", result.stdout)
        self.assertIn("DELETE FROM custom_postmeta", result.stdout)
        self.assertIn("'https://www.example.com'", result.stdout)
        self.assertIn("'http://example.com/'", result.stdout)

    def test_invalid_domains_and_table_prefix_are_rejected(self) -> None:
        cases = (
            ("", "new.example.org", "wp_"),
            ("old.example.com", "", "wp_"),
            ("old.example.com; DROP TABLE wp_posts", "new.example.org", "wp_"),
            ("old.example.com", "new.example.org' --", "wp_"),
            ("old.example.com", "new.example.org", "wp_; DELETE"),
        )
        body = 'build_elementor_migration_sql "$OLD_DOMAIN" "$NEW_DOMAIN" "$PREFIX"\n'
        for old_domain, new_domain, prefix in cases:
            with self.subTest(
                old_domain=old_domain, new_domain=new_domain, prefix=prefix
            ):
                result = self.run_function(
                    body,
                    {
                        "OLD_DOMAIN": old_domain,
                        "NEW_DOMAIN": new_domain,
                        "PREFIX": prefix,
                    },
                )
                self.assertNotEqual(
                    result.returncode, 0, result.stdout + result.stderr
                )
                self.assertIn("Error", result.stdout + result.stderr)

    def test_update_elementor_after_import_executes_sql(self) -> None:
        capture = self.tmp / "captured.sql"
        args_file = self.tmp / "mysql-args.txt"
        body = (
            "DB_HOST=localhost\n"
            "DB_USER=root\n"
            "DB_PORT=3306\n"
            "DB_PASSWORD=secret\n"
            "mysql() {\n"
            f"    printf '%s\\n' \"$*\" > '{args_file}'\n"
            f"    cat > '{capture}'\n"
            "    return 0\n"
            "}\n"
            "update_elementor_after_import testdb old.example.com new.example.org || exit 1\n"
        )
        result = self.run_function(body)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        sql = capture.read_text(encoding="utf-8")
        self.assertIn("UPDATE wp_postmeta", sql)
        self.assertIn("'http://old.example.com'", sql)
        self.assertIn("testdb", args_file.read_text(encoding="utf-8"))
        self.assertIn("Elementor", result.stdout)

    def test_update_elementor_after_import_reports_mysql_failure(self) -> None:
        body = (
            "DB_HOST=localhost\n"
            "DB_USER=root\n"
            "DB_PORT=3306\n"
            "DB_PASSWORD=secret\n"
            "mysql() { cat >/dev/null; return 1; }\n"
            "update_elementor_after_import testdb old.example.com new.example.org\n"
        )
        result = self.run_function(body)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Error", result.stdout + result.stderr)

    def test_cleanup_removes_only_direct_css_files_and_is_idempotent(self) -> None:
        site = self.tmp / "site"
        css_dir = site / "wp-content" / "uploads" / "elementor" / "css"
        old_css = css_dir / "post-13.css"
        other_css = css_dir / "global.css"
        keep_php = css_dir / "index.php"
        keep_note = css_dir / "readme.txt"
        nested_css = css_dir / "nested" / "keep.css"
        outside_css = self.tmp / "outside.css"
        link_css = css_dir / "linked.css"
        for path in (old_css, other_css, keep_php, keep_note, nested_css, outside_css):
            write_text(path, "body{}")
        link_css.symlink_to(outside_css)

        body = (
            f"site='{site}'\n"
            'cleanup_elementor_generated_css "$site" || exit 1\n'
        )
        first = self.run_function(body)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.assertFalse(old_css.exists())
        self.assertFalse(other_css.exists())
        self.assertTrue(keep_php.is_file())
        self.assertTrue(keep_note.is_file())
        self.assertTrue(nested_css.is_file())
        self.assertTrue(outside_css.is_file())
        self.assertTrue(link_css.is_symlink())
        self.assertIn("2", first.stdout)

        second = self.run_function(body)
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertIn("0", second.stdout)

        missing = self.run_function(
            f"cleanup_elementor_generated_css '{self.tmp}/missing' || exit 1\n"
        )
        self.assertEqual(missing.returncode, 0, missing.stdout + missing.stderr)
        self.assertIn("跳过", missing.stdout)

        invalid = self.run_function("cleanup_elementor_generated_css ''\n")
        self.assertNotEqual(invalid.returncode, 0)
        self.assertIn("Warning", invalid.stdout + invalid.stderr)

    def test_domain_validation(self) -> None:
        body = (
            "is_valid_domain_name example.com || exit 1\n"
            "is_valid_domain_name sub-domain.example.org || exit 1\n"
            "is_valid_domain_name xn--bcher-kva.example || exit 1\n"
            "! is_valid_domain_name 'bad.example.com;drop' || exit 1\n"
            "! is_valid_domain_name 'bad example.com' || exit 1\n"
            "! is_valid_domain_name '' || exit 1\n"
        )
        result = self.run_function(body)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
