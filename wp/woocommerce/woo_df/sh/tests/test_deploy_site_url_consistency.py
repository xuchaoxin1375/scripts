"""deploy_wp_full.sh 的站点地址一致性审计回归测试。

运行：
    python -X utf8 -m unittest discover -s wp/woocommerce/woo_df/sh/tests -p "test_deploy_site_url_consistency.py" -v
"""

from __future__ import annotations

import shlex
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SH_DIR = Path(__file__).resolve().parent.parent
DEPLOY_SCRIPT = SH_DIR / "deploy_wp_full.sh"
FUNCTIONS = (
    "wp_site_url_consistency_issues",
    "mysql_cmd",
    "audit_site_url_consistency",
)


def run_bash(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", *args],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


class DeploySiteUrlConsistencyTest(unittest.TestCase):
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
        self.tmp = Path(tempfile.mkdtemp(prefix="wp-site-url-"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_function(self, body: str) -> subprocess.CompletedProcess[str]:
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
        return run_bash([str(helper)])

    def write_config(self, text: str) -> Path:
        path = self.tmp / "wp-config.php"
        path.write_text(text, encoding="utf-8", newline="\n")
        return path

    def write_fake_mysql(self, body: str) -> Path:
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir(exist_ok=True)
        mysql = bin_dir / "mysql"
        mysql.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8", newline="\n")
        mysql.chmod(0o755)
        return bin_dir

    def assert_issues(
        self,
        config: Path,
        expected: str,
        db_home: str,
        db_siteurl: str,
    ) -> subprocess.CompletedProcess[str]:
        body = (
            "wp_site_url_consistency_issues "
            f"{shlex.quote(str(config))} {shlex.quote(expected)} "
            f"{shlex.quote(db_home)} {shlex.quote(db_siteurl)}\n"
        )
        return self.run_function(body)

    def test_missing_config_is_skipped(self) -> None:
        result = self.assert_issues(
            self.tmp / "missing.php",
            "https://www.example.com",
            "https://www.example.com",
            "https://www.example.com",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("跳过站点地址一致性检查", result.stdout)

    def test_no_constants_uses_database_and_accepts_trailing_slash(self) -> None:
        config = self.write_config(
            "<?php\n"
            "define( 'DB_NAME', 'example' );\n"
            "require_once ABSPATH . 'wp-settings.php';\n"
        )
        result = self.assert_issues(
            config,
            "https://www.example.com/",
            "https://www.example.com/",
            "https://www.example.com",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("未定义活跃 WP_HOME/WP_SITEURL", result.stdout)

    def test_matching_constants_and_database_pass(self) -> None:
        config = self.write_config(
            "<?php\n"
            "define( 'WP_HOME', 'https://www.example.com' );\n"
            'define( "WP_SITEURL", "https://www.example.com/" ); // trailing slash\n'
            "require_once ABSPATH . 'wp-settings.php';\n"
        )
        result = self.assert_issues(
            config,
            "https://www.example.com",
            "https://www.example.com",
            "https://www.example.com",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("自定义站点地址常量与数据库", result.stdout)

    def test_single_matching_constant_passes(self) -> None:
        config = self.write_config(
            "<?php\n"
            "define('WP_HOME', 'https://www.example.com');\n"
        )
        result = self.assert_issues(
            config,
            "https://www.example.com",
            "https://www.example.com",
            "https://www.example.com",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_mismatched_constant_fails(self) -> None:
        config = self.write_config(
            "<?php\n"
            "define( 'WP_HOME', 'https://www.example.com' );\n"
            "define( 'WP_SITEURL', 'https://old.example.com' );\n"
        )
        result = self.assert_issues(
            config,
            "https://www.example.com",
            "https://www.example.com",
            "https://www.example.com",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("WP_SITEURL=[https://old.example.com]", result.stdout)
        self.assertIn("https://www.example.com", result.stdout)

    def test_commented_constants_are_ignored(self) -> None:
        config = self.write_config(
            "<?php\n"
            "// define( 'WP_HOME', 'https://old.example.com' );\n"
            "# define( 'WP_SITEURL', 'https://old.example.com' );\n"
            "/* define( 'WP_HOME', 'https://old2.example.com' ); */\n"
        )
        result = self.assert_issues(
            config,
            "https://www.example.com",
            "https://www.example.com",
            "https://www.example.com",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("未定义活跃 WP_HOME/WP_SITEURL", result.stdout)

    def test_dynamic_constant_is_reported_as_unparsed(self) -> None:
        config = self.write_config(
            "<?php\n"
            "define( 'WP_HOME', 'https://' . $_SERVER['HTTP_HOST'] );\n"
        )
        result = self.assert_issues(
            config,
            "https://www.example.com",
            "https://www.example.com",
            "https://www.example.com",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("不是可静态核对的字符串常量", result.stdout)
        self.assertIn("WP_HOME", result.stdout)

    def test_multiline_constant_is_reported_as_unparsed(self) -> None:
        config = self.write_config(
            "<?php\n"
            "define(\n"
            "    'WP_SITEURL',\n"
            "    'https://www.example.com'\n"
            ");\n"
        )
        result = self.assert_issues(
            config,
            "https://www.example.com",
            "https://www.example.com",
            "https://www.example.com",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("不是可静态核对的字符串常量", result.stdout)
        self.assertIn("WP_SITEURL", result.stdout)

    def test_database_mismatch_fails_even_without_constants(self) -> None:
        config = self.write_config("<?php\n")
        result = self.assert_issues(
            config,
            "https://www.example.com",
            "https://old.example.com",
            "https://www.example.com/old",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("wp_options.home=[https://old.example.com]", result.stdout)
        self.assertIn("wp_options.siteurl=[https://www.example.com/old]", result.stdout)

    def test_audit_queries_database_and_checks_constants(self) -> None:
        config = self.write_config(
            "<?php\n"
            "define( 'WP_HOME', 'https://www.example.com' );\n"
            "define( 'WP_SITEURL', 'https://www.example.com' );\n"
        )
        bin_dir = self.write_fake_mysql(
            "printf 'home\\thttps://www.example.com\\nsiteurl\\thttps://www.example.com\\n'\n"
        )
        body = (
            "DB_HOST='localhost'\n"
            "DB_USER='root'\n"
            "DB_PASSWORD='test-pass'\n"
            "DB_PORT='3306'\n"
            f"export PATH={shlex.quote(str(bin_dir))}:\"$PATH\"\n"
            f"audit_site_url_consistency {shlex.quote(str(config))} "
            "user_example example.com\n"
        )
        result = self.run_function(body)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("均指向最终站点地址: https://www.example.com", result.stdout)

    def test_audit_reports_database_query_failure(self) -> None:
        config = self.write_config("<?php\n")
        bin_dir = self.write_fake_mysql(
            "echo 'mock mysql failure' >&2\n"
            "exit 1\n"
        )
        body = (
            "DB_HOST='localhost'\n"
            "DB_USER='root'\n"
            "DB_PASSWORD='test-pass'\n"
            "DB_PORT='3306'\n"
            f"export PATH={shlex.quote(str(bin_dir))}:\"$PATH\"\n"
            f"audit_site_url_consistency {shlex.quote(str(config))} "
            "user_example example.com\n"
        )
        result = self.run_function(body)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("查询数据库[user_example]", result.stdout)
        self.assertIn("mock mysql failure", result.stdout)


if __name__ == "__main__":
    unittest.main()
