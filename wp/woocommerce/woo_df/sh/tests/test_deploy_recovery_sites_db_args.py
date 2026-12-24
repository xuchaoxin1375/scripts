"""deploy_recovery_sites.sh 数据库连接参数回归测试。

运行：
    python -X utf8 -m unittest discover -s wp/woocommerce/woo_df/sh/tests -p "test_deploy_recovery_sites_db_args.py" -v
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SH_DIR = Path(__file__).resolve().parent.parent
RECOVERY_SCRIPT = SH_DIR / "backup_sites" / "deploy_recovery_sites.sh"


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


class DeployRecoveryDbArgsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.script_text = RECOVERY_SCRIPT.read_text(encoding="utf-8")

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="deploy-recovery-db-"))
        # 去掉末尾 main "$@"，只加载函数与全局变量
        lines = self.script_text.rstrip().splitlines()
        if lines[-1].strip() != 'main "$@"':
            raise AssertionError("deploy_recovery_sites.sh 末尾应为 main \"$@\"")
        self.functions_copy = self.tmp / "recovery_functions.sh"
        self.functions_copy.write_text(
            "\n".join(lines[:-1]) + "\n",
            encoding="utf-8",
            newline="\n",
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_parse(
        self,
        args: list[str],
        *,
        env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        helper = self.tmp / "helper.sh"
        script = (
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            f"source {self.functions_copy.as_posix()!s}\n"
            'parse_args "$@"\n'
            "forwarded=()\n"
            "append_db_deploy_args forwarded\n"
            "printf 'USER=%s\\nHOST=%s\\nPORT=%s\\nPASS_ENV=%s\\n' "
            '"$DB_USER_OPT" "$DB_HOST_OPT" "$DB_PORT_OPT" "${DB_PASSWORD-}"\n'
            "printf 'ARGS=%s\\n' \"${forwarded[*]}\"\n"
        )
        helper.write_text(script, encoding="utf-8", newline="\n")
        run_env = os.environ.copy()
        for name in ("DB_USER_OPT", "DB_HOST_OPT", "DB_PORT_OPT", "DB_USER", "DB_HOST", "DB_PORT", "DB_PASSWORD"):
            run_env.pop(name, None)
        if env:
            run_env.update(env)
        return run_bash([str(helper), *args], env=run_env)

    def parse_values(self, result: subprocess.CompletedProcess[str]) -> dict[str, str]:
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        values: dict[str, str] = {}
        for line in result.stdout.splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                values[key] = value
        return values

    def test_db_options_are_forwarded_and_password_uses_env(self) -> None:
        result = self.run_parse(
            [
                "--db-user",
                "dbuser",
                "--db-host",
                "db.example.invalid",
                "--db-port",
                "3307",
                "--db-password",
                "s3cr et",
            ]
        )
        values = self.parse_values(result)
        self.assertEqual(values["USER"], "dbuser")
        self.assertEqual(values["HOST"], "db.example.invalid")
        self.assertEqual(values["PORT"], "3307")
        self.assertEqual(values["PASS_ENV"], "s3cr et")
        self.assertIn("--db-user dbuser", values["ARGS"])
        self.assertIn("--db-host db.example.invalid", values["ARGS"])
        self.assertIn("--db-port 3307", values["ARGS"])
        self.assertNotIn("--db-pass", values["ARGS"])
        self.assertNotIn("s3cr et", values["ARGS"])

    def test_db_pass_and_db_password_aliases(self) -> None:
        for option in ("--db-pass", "--db-password"):
            with self.subTest(option=option):
                values = self.parse_values(
                    self.run_parse([option, "cli-secret"])
                )
                self.assertEqual(values["PASS_ENV"], "cli-secret")

    def test_existing_environment_password_is_preserved_without_cli_option(self) -> None:
        values = self.parse_values(
            self.run_parse([], env={"DB_PASSWORD": "env-secret"})
        )
        self.assertEqual(values["PASS_ENV"], "env-secret")

    def test_cli_password_overrides_environment(self) -> None:
        values = self.parse_values(
            self.run_parse(
                ["--db-pass", "cli-secret"],
                env={"DB_PASSWORD": "env-secret"},
            )
        )
        self.assertEqual(values["PASS_ENV"], "cli-secret")

    def test_invalid_or_missing_db_option_values_fail(self) -> None:
        cases = [
            (["--db-port", "0"], "正整数"),
            (["--db-port", "70000"], "1-65535"),
            (["--db-port", "abc"], "正整数"),
            (["--db-user"], "需要一个非空参数"),
            (["--db-host"], "需要一个非空参数"),
            (["--db-port"], "需要一个非空参数"),
            (["--db-pass"], "需要一个非空参数"),
            (["--db-password"], "需要一个非空参数"),
        ]
        for args, expected in cases:
            with self.subTest(args=args):
                result = self.run_parse(args)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(expected, result.stderr)

    def test_help_lists_db_options(self) -> None:
        result = run_bash([str(RECOVERY_SCRIPT), "--help"])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        output = result.stdout + result.stderr
        for option in (
            "--db-user",
            "--db-pass",
            "--db-password",
            "--db-host",
            "--db-port",
        ):
            self.assertIn(option, output)


if __name__ == "__main__":
    unittest.main()
