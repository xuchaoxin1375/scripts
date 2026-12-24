"""deploy_wp_full.sh 数据库连接参数解析与传递回归测试。

运行：
    python -X utf8 -m unittest discover -s wp/woocommerce/woo_df/sh/tests -p "test_deploy_db_options.py" -v
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SH_DIR = Path(__file__).resolve().parent.parent
DEPLOY_SCRIPT = SH_DIR / "deploy_wp_full.sh"
DB_VARIABLES = (
    "DB_HOST",
    "DB_USER",
    "DB_PASSWORD",
    "DB_PORT",
)


def run_bash(
    args: list[str], *, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", *args],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
    )


class DeployDbOptionsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        script_text = DEPLOY_SCRIPT.read_text(encoding="utf-8")
        cls.script_text = script_text
        variable_lines: list[str] = []
        for name in DB_VARIABLES:
            match = None
            for line in script_text.splitlines():
                if line.startswith(f"{name}="):
                    match = line
                    break
            if match is None:
                raise AssertionError(f"脚本中缺少变量定义: {name}")
            variable_lines.append(match)
        cls.variables_text = "\n".join(variable_lines)

        validate_start = script_text.index("validate_db_config() {")
        validate_end = script_text.index("export -f validate_db_config", validate_start)
        validate_end = script_text.index("\n", validate_end) + 1
        cls.validate_body = script_text[validate_start:validate_end]

        parse_start = script_text.index("parse_args() {")
        parse_end = script_text.index("# === 函数：校验数据库连接参数 ===", parse_start)
        cls.parse_body = script_text[parse_start:parse_end].rstrip() + "\n"

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="deploy-db-options-"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def clean_env(self) -> dict[str, str]:
        env = os.environ.copy()
        for name in DB_VARIABLES:
            env.pop(name, None)
        return env

    def run_parser(
        self,
        args: list[str],
        *,
        env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        helper = self.tmp / "helper.sh"
        # 将参数直接写进脚本，避免 Windows Git Bash 传参时改写引号/反斜杠
        parse_args_line = " ".join(shlex.quote(arg) for arg in args)
        script = (
            "#!/usr/bin/env bash\n"
            "set -u\n"
            + self.variables_text
            + "\n"
            + self.validate_body
            + "\n"
            + self.parse_body
            + "\n"
            + f"parse_args {parse_args_line}\n"
            + "validate_db_config\n"
            + "printf 'HOST=%s\\nUSER=%s\\nPASS=%s\\nPORT=%s\\n' \"$DB_HOST\" \"$DB_USER\" \"$DB_PASSWORD\" \"$DB_PORT\"\n"
        )
        helper.write_text(script, encoding="utf-8", newline="\n")
        return run_bash([str(helper)], env=env)

    def parse_output(self, result: subprocess.CompletedProcess[str]) -> dict[str, str]:
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        values: dict[str, str] = {}
        for line in result.stdout.splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                values[key] = value
        return values

    def test_defaults_and_no_hardcoded_password(self) -> None:
        password_lines = [
            line
            for line in self.script_text.splitlines()
            if line.startswith("DB_PASSWORD=")
        ]
        self.assertEqual(password_lines, ['DB_PASSWORD="${DB_PASSWORD:-}"'])
        values = self.parse_output(
            self.run_parser([], env=self.clean_env())
        )
        self.assertEqual(
            values,
            {
                "HOST": "localhost",
                "USER": "root",
                "PASS": "",
                "PORT": "3306",
            },
        )

    def test_environment_values_and_cli_overrides(self) -> None:
        env = self.clean_env()
        env.update(
            {
                "DB_HOST": "env-host",
                "DB_USER": "env-user",
                "DB_PASSWORD": "env-pass",
                "DB_PORT": "3307",
            }
        )
        values = self.parse_output(self.run_parser([], env=env))
        self.assertEqual(
            values,
            {
                "HOST": "env-host",
                "USER": "env-user",
                "PASS": "env-pass",
                "PORT": "3307",
            },
        )

        values = self.parse_output(
            self.run_parser(
                [
                    "--db-host",
                    "cli-host",
                    "--db-user",
                    "cli-user",
                    "--db-password",
                    "cli-pass",
                    "--db-port",
                    "3308",
                ],
                env=env,
            )
        )
        self.assertEqual(
            values,
            {
                "HOST": "cli-host",
                "USER": "cli-user",
                "PASS": "cli-pass",
                "PORT": "3308",
            },
        )

    def test_db_pass_alias_and_password_with_special_characters(self) -> None:
        password = "pa/ss&wo'rd\\x"
        for option in ("--db-pass", "--db-password"):
            with self.subTest(option=option):
                values = self.parse_output(
                    self.run_parser(
                        [option, password],
                        env=self.clean_env(),
                    )
                )
                self.assertEqual(values["PASS"], password)

    def test_invalid_port_and_missing_values_fail(self) -> None:
        cases = [
            (["--db-port", "70000"], "1-65535"),
            (["--db-port", "0"], "1-65535"),
            (["--db-user"], "需要一个非空参数值"),
            (["--db-host"], "需要一个非空参数值"),
            (["--db-port"], "需要一个非空参数值"),
            (["--db-pass"], "需要一个参数值"),
        ]
        for args, expected in cases:
            with self.subTest(args=args):
                result = self.run_parser(args, env=self.clean_env())
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(expected, result.stderr)

        env = self.clean_env()
        env["DB_PORT"] = "abc"
        result = self.run_parser([], env=env)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("1-65535", result.stderr)

    def test_mysql_calls_do_not_pass_password_on_command_line(self) -> None:
        self.assertNotIn('-p"$DB_PASSWORD"', self.script_text)
        self.assertNotIn("-p\"${DB_PASSWORD}\"", self.script_text)
        self.assertIn("MYSQL_PWD=", self.script_text)
        self.assertIn("--db-password", self.script_text)


if __name__ == "__main__":
    unittest.main()
