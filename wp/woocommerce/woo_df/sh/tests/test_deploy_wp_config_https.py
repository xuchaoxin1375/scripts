"""deploy_wp_full.sh 的 wp-config.php HTTPS 托管配置块回归测试。

运行：
    python -X utf8 -m unittest discover -s wp/woocommerce/woo_df/sh/tests -p "test_deploy_wp_config_https.py" -v
"""

from __future__ import annotations

import re
import shlex
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SH_DIR = Path(__file__).resolve().parent.parent
DEPLOY_SCRIPT = SH_DIR / "deploy_wp_full.sh"
FUNCTIONS = (
    "build_wp_config_https_block",
    "normalize_wp_config_https_block",
    "php_escape_single_quoted",
    "update_wp_config",
)
CONSTANT_NAMES = (
    "APPEND_MARKER",
    "WP_SETTINGS_ANCHOR_REGEX",
    "WP_CONFIG_HTTPS_START_MARKER",
    "WP_CONFIG_HTTPS_END_MARKER",
)
START_MARKER = "/* >>> deploy-managed:https:start >>> */"
END_MARKER = "/* <<< deploy-managed:https:end <<< */"
ACTIVE_ADMIN_DEFINE = re.compile(
    r"""^\s*define\s*\(\s*['"]FORCE_SSL_ADMIN['"]\s*,"""
)


def run_bash(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", *args],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


class DeployWpConfigHttpsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        script_text = DEPLOY_SCRIPT.read_text(encoding="utf-8")
        const_lines: list[str] = []
        for name in CONSTANT_NAMES:
            match = re.search(rf"^{name}=.*$", script_text, flags=re.MULTILINE)
            if not match:
                raise AssertionError(f"脚本中缺少常量定义: {name}")
            const_lines.append(match.group(0))
        cls.constants_text = "\n".join(const_lines)

        blocks: list[str] = []
        for name in FUNCTIONS:
            start = script_text.index(f"{name}() {{")
            end_marker = f"export -f {name}"
            end = script_text.index(end_marker, start)
            end = script_text.index("\n", end) + 1
            blocks.append(script_text[start:end])
        cls.function_body = "\n".join(blocks)

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="wp-config-https-"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_function(self, body: str) -> subprocess.CompletedProcess[str]:
        helper = self.tmp / "helper.sh"
        script = (
            "#!/usr/bin/env bash\n"
            "set -u\n"
            "log() { printf '%s\\n' \"$*\"; }\n"
            + self.constants_text
            + "\n"
            + self.function_body
            + "\n"
            + body
        )
        helper.write_text(script, encoding="utf-8", newline="\n")
        return run_bash([str(helper)])

    def write_config(self, text: str, *, newline: str = "\n") -> Path:
        path = self.tmp / "wp-config.php"
        path.write_bytes(text.replace("\n", newline).encode("utf-8"))
        return path

    def assert_php_lint_ok(self, path: Path) -> None:
        if not shutil.which("php"):
            return
        result = subprocess.run(
            ["php", "-l", str(path)],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def assert_no_temp_files(self) -> None:
        leftovers = list(self.tmp.glob("wp-config.php.tmp.*"))
        self.assertEqual(leftovers, [])

    def assert_single_active_admin_define(self, text: str) -> None:
        active = [
            line
            for line in text.splitlines()
            if ACTIVE_ADMIN_DEFINE.match(line)
        ]
        self.assertEqual(len(active), 1, "\n".join(active))

    def test_inserts_managed_block_once_and_is_idempotent(self) -> None:
        config = self.write_config(
            "<?php\n"
            '/* Add any custom values between this line and the "stop editing" line. */\n'
            "define( 'WP_DEBUG', false );\n"
            "/* That's all, stop editing! Happy publishing. */\n"
            "require_once ABSPATH . 'wp-settings.php';\n"
        )
        body = f'normalize_wp_config_https_block "{config}"\n'

        first = self.run_function(body)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        text = config.read_text(encoding="utf-8")
        self.assertEqual(text.count(START_MARKER), 1)
        self.assertEqual(text.count(END_MARKER), 1)
        self.assert_single_active_admin_define(text)
        self.assertIn("FORCE_SSL_ADMIN', true", text)
        self.assertNotIn("FORCE_SSL_LOGIN", text)
        self.assertIn("isset( $_SERVER['HTTP_X_FORWARDED_PROTO'] )", text)
        self.assertLess(
            text.index(START_MARKER), text.index("require_once ABSPATH")
        )
        self.assert_php_lint_ok(config)
        first_bytes = config.read_bytes()

        second = self.run_function(body)
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertIn("跳过写入", second.stdout)
        self.assertEqual(config.read_bytes(), first_bytes)
        self.assert_no_temp_files()

    def test_normalizes_legacy_combined_line_and_standalone_duplicate(self) -> None:
        config = self.write_config(
            "<?php\n"
            '/* Add any custom values between this line and the "stop editing" line. */\n'
            "$_SERVER['HTTPS'] = 'on'; define('FORCE_SSL_LOGIN', true); define('FORCE_SSL_ADMIN', true);\n"
            "define( 'DISABLE_WP_CRON', true );\n"
            "if ( ! defined( 'ABSPATH' ) ) {\n"
            "\tdefine( 'ABSPATH', __DIR__ . '/' );\n"
            "}\n"
            "\n"
            "define('FORCE_SSL_ADMIN', true);\n"
            "if ($_SERVER['HTTP_X_FORWARDED_PROTO'] == 'https') {\n"
            "    $_SERVER['HTTPS'] = 'on';\n"
            "}\n"
            "\n"
            "require_once ABSPATH . 'wp-settings.php';\n"
        )
        result = self.run_function(
            f'normalize_wp_config_https_block "{config}"\n'
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        text = config.read_text(encoding="utf-8")
        self.assertEqual(text.count(START_MARKER), 1)
        self.assert_single_active_admin_define(text)
        self.assertNotIn("FORCE_SSL_LOGIN", text)
        self.assertNotIn("== 'https'", text)
        self.assertNotIn("$_SERVER['HTTPS'] = 'on'; define(", text)
        self.assertIn("isset( $_SERVER['HTTP_X_FORWARDED_PROTO'] )", text)
        self.assert_php_lint_ok(config)

        first_bytes = config.read_bytes()
        second = self.run_function(
            f'normalize_wp_config_https_block "{config}"\n'
        )
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual(config.read_bytes(), first_bytes)

    def test_crlf_file_is_normalized_and_idempotent(self) -> None:
        config = self.write_config(
            "<?php\n"
            '/* Add any custom values between this line and the "stop editing" line. */\n'
            "$_SERVER['HTTPS'] = 'on'; define('FORCE_SSL_LOGIN', true); define('FORCE_SSL_ADMIN', true);\n"
            "define( 'WP_DEBUG', false );\n"
            "require_once ABSPATH . 'wp-settings.php';\n",
            newline="\r\n",
        )
        result = self.run_function(
            f'normalize_wp_config_https_block "{config}"\n'
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        raw = config.read_bytes()
        self.assertIn(b"define( 'WP_DEBUG', false );\r\n", raw)
        text = raw.decode("utf-8")
        self.assertEqual(text.count(START_MARKER), 1)
        self.assert_single_active_admin_define(text)
        self.assert_php_lint_ok(config)

        first_bytes = config.read_bytes()
        second = self.run_function(
            f'normalize_wp_config_https_block "{config}"\n'
        )
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual(config.read_bytes(), first_bytes)

    def test_fallback_inserts_before_wp_settings_without_stop_marker(self) -> None:
        config = self.write_config(
            "<?php\n"
            "define( 'WP_DEBUG', false );\n"
            "if ( ! defined( 'ABSPATH' ) ) {\n"
            "\tdefine( 'ABSPATH', __DIR__ . '/' );\n"
            "}\n"
            "require_once ABSPATH . 'wp-settings.php';\n"
        )
        result = self.run_function(
            f'normalize_wp_config_https_block "{config}"\n'
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        text = config.read_text(encoding="utf-8")
        self.assertEqual(text.count(START_MARKER), 1)
        self.assert_single_active_admin_define(text)
        block_start = text.index(START_MARKER)
        block_end = text.index(END_MARKER)
        settings_pos = text.index("require_once ABSPATH . 'wp-settings.php';")
        self.assertLess(block_start, settings_pos)
        self.assertLess(block_end, settings_pos)
        self.assert_php_lint_ok(config)

        first_bytes = config.read_bytes()
        second = self.run_function(
            f'normalize_wp_config_https_block "{config}"\n'
        )
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual(config.read_bytes(), first_bytes)

    def test_commented_placeholders_are_kept_and_not_counted_active(self) -> None:
        config = self.write_config(
            "<?php\n"
            '/* Add any custom values between this line and the "stop editing" line. */\n'
            "// define('FORCE_SSL_ADMIN', true);\n"
            "// $_SERVER['HTTPS'] = 'on'; define('FORCE_SSL_LOGIN', true); define('FORCE_SSL_ADMIN', true);\n"
            "require_once ABSPATH . 'wp-settings.php';\n"
        )
        result = self.run_function(
            f'normalize_wp_config_https_block "{config}"\n'
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        text = config.read_text(encoding="utf-8")
        self.assertIn("// define('FORCE_SSL_ADMIN', true);", text)
        self.assertEqual(text.count(START_MARKER), 1)
        self.assert_single_active_admin_define(text)
        self.assert_php_lint_ok(config)

    def test_missing_anchor_fails_without_touching_file(self) -> None:
        original = "<?php\necho 'hi';\n"
        config = self.write_config(original)
        result = self.run_function(
            f'normalize_wp_config_https_block "{config}"\n'
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("未找到", result.stdout)
        self.assertEqual(config.read_text(encoding="utf-8"), original)
        self.assert_no_temp_files()

    def test_unclosed_managed_block_fails_without_touching_file(self) -> None:
        original = (
            "<?php\n"
            '/* Add any custom values between this line and the "stop editing" line. */\n'
            f"{START_MARKER}\n"
            "define( 'FORCE_SSL_ADMIN', true );\n"
            "require_once ABSPATH . 'wp-settings.php';\n"
        )
        config = self.write_config(original)
        result = self.run_function(
            f'normalize_wp_config_https_block "{config}"\n'
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("缺少结束标记", result.stderr)
        self.assertEqual(config.read_text(encoding="utf-8"), original)
        self.assert_no_temp_files()

    def test_update_wp_config_keeps_db_rewrite_and_normalizes_https(self) -> None:
        config = self.write_config(
            "<?php\n"
            "define( 'DB_NAME', 'old_db' );\n"
            "define( 'DB_USER', 'old_user' );\n"
            "define( 'DB_PASSWORD', 'old_pass' );\n"
            "define( 'DB_HOST', 'old_host' );\n"
            '/* Add any custom values between this line and the "stop editing" line. */\n'
            "$_SERVER['HTTPS'] = 'on'; define('FORCE_SSL_LOGIN', true); define('FORCE_SSL_ADMIN', true);\n"
            "define('FORCE_SSL_ADMIN', true);\n"
            "if ($_SERVER['HTTP_X_FORWARDED_PROTO'] == 'https') {\n"
            "    $_SERVER['HTTPS'] = 'on';\n"
            "}\n"
            "require_once ABSPATH . 'wp-settings.php';\n"
        )
        body = (
            'DB_HOST="db.internal"\n'
            'DB_USER="new_user"\n'
            'DB_PASSWORD="new_pass"\n'
            'db_name="user_site"\n'
            f'update_wp_config "{config}"\n'
        )
        result = self.run_function(body)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        text = config.read_text(encoding="utf-8")
        self.assertIn("define( 'DB_HOST', 'db.internal' );", text)
        self.assertIn("define( 'DB_NAME', 'user_site' );", text)
        self.assertIn("define( 'DB_USER', 'new_user' );", text)
        self.assertIn("define( 'DB_PASSWORD', 'new_pass' );", text)
        self.assertEqual(text.count(START_MARKER), 1)
        self.assert_single_active_admin_define(text)
        self.assertNotIn("FORCE_SSL_LOGIN", text)
        self.assert_php_lint_ok(config)

        first_bytes = config.read_bytes()
        second = self.run_function(body)
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual(config.read_bytes(), first_bytes)

    def test_update_wp_config_preserves_password_when_not_provided(self) -> None:
        config = self.write_config(
            "<?php\n"
            "define('DB_NAME', 'old_db');\n"
            'define("DB_USER", "old_user");\n'
            "define( 'DB_PASSWORD', 'keep_pass' );\n"
            "define( 'DB_HOST', 'old_host' );\n"
            '/* Add any custom values between this line and the "stop editing" line. */\n'
            "require_once ABSPATH . 'wp-settings.php';\n"
        )
        body = (
            'DB_HOST="db.internal"\n'
            'DB_PORT="3306"\n'
            'DB_USER="new_user"\n'
            "DB_PASSWORD=''\n"
            'db_name="user_site"\n'
            f'update_wp_config "{config}"\n'
        )
        result = self.run_function(body)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        text = config.read_text(encoding="utf-8")
        self.assertIn("define( 'DB_HOST', 'db.internal' );", text)
        self.assertIn("define( 'DB_USER', 'new_user' );", text)
        self.assertIn("define( 'DB_PASSWORD', 'keep_pass' );", text)
        self.assertIn("保留 wp-config.php 中原有 DB_PASSWORD", result.stdout)
        self.assert_php_lint_ok(config)

    def test_update_wp_config_appends_non_default_port_and_escapes_values(self) -> None:
        config = self.write_config(
            "<?php\n"
            "define('DB_NAME', 'old_db');\n"
            'define("DB_USER", "old_user");\n'
            "define( 'DB_PASSWORD', 'old_pass' );\n"
            "define( 'DB_HOST', 'old_host' );\n"
            '/* Add any custom values between this line and the "stop editing" line. */\n'
            "require_once ABSPATH . 'wp-settings.php';\n"
        )
        password = "pa/ss&wo'rd\\x"
        body = (
            'DB_HOST="db.internal"\n'
            'DB_PORT="3307"\n'
            'DB_USER="new_user"\n'
            f"DB_PASSWORD={shlex.quote(password)}\n"
            'db_name="user_site"\n'
            f'update_wp_config "{config}"\n'
        )
        result = self.run_function(body)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        text = config.read_text(encoding="utf-8")
        self.assertIn("define( 'DB_HOST', 'db.internal:3307' );", text)
        self.assertIn("define( 'DB_NAME', 'user_site' );", text)
        self.assertIn("define( 'DB_USER', 'new_user' );", text)
        self.assertIn("define( 'DB_PASSWORD', 'pa/ss&wo\\'rd\\\\x' );", text)
        self.assertEqual(text.count(START_MARKER), 1)
        self.assert_php_lint_ok(config)

        first_bytes = config.read_bytes()
        second = self.run_function(body)
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual(config.read_bytes(), first_bytes)


if __name__ == "__main__":
    unittest.main()
