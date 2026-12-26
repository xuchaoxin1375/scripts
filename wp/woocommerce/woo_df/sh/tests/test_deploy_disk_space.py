"""deploy_wp_full.sh 磁盘空间保护回归测试。

运行：
    python -X utf8 -m unittest discover -s wp/woocommerce/woo_df/sh/tests -p "test_deploy_disk_space.py" -v
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SH_DIR = Path(__file__).resolve().parent.parent
DEPLOY_SCRIPT = SH_DIR / "deploy_wp_full.sh"
DISK_FUNCTIONS = (
    "log_disk_space_tip",
    "resolve_disk_check_path",
    "get_disk_usage_info",
    "check_disk_space",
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


def extract_function(script_text: str, name: str) -> str:
    start = script_text.index(f"{name}() {{")
    end_marker = f"export -f {name}"
    end = script_text.index(end_marker, start)
    end = script_text.index("\n", end) + 1
    return script_text[start:end]


class DeployDiskSpaceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.script_text = DEPLOY_SCRIPT.read_text(encoding="utf-8")
        cls.disk_functions = "\n".join(
            extract_function(cls.script_text, name) for name in DISK_FUNCTIONS
        )
        cls.main_function = cls.extract_main(cls.script_text)

    @staticmethod
    def extract_main(script_text: str) -> str:
        start = script_text.index("main() {")
        end = script_text.index('\nif [ "$DRY_RUN" == "true" ]; then', start)
        return script_text[start:end]

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="deploy-disk-space-"))
        self.bin_dir = self.tmp / "bin"
        self.bin_dir.mkdir()
        self.home_dir = self.tmp / "home"
        sh_dir = self.home_dir / "repos/scripts/wp/woocommerce/woo_df/sh"
        sh_dir.mkdir(parents=True)
        (sh_dir / "shell_utils.sh").write_text(
            "check_mysql() { return 0; }\nconfirm() { return 0; }\n",
            encoding="utf-8",
            newline="\n",
        )
        self.fake_df = self.bin_dir / "df"
        self.fake_df.write_text(
            "#!/usr/bin/env bash\n"
            'if [[ -n "${MOCK_DF_CALL_LOG:-}" ]]; then\n'
            '    printf \'%s\\n\' "$*" >> "$MOCK_DF_CALL_LOG"\n'
            "fi\n"
            'if [[ "${MOCK_DF_FAIL:-0}" == "1" ]]; then\n'
            "    exit 1\n"
            "fi\n"
            'path=""\n'
            'for arg in "$@"; do path="$arg"; done\n'
            'percent="${MOCK_DF_PERCENT:-50}"\n'
            'mount="${MOCK_DF_MOUNT:-/mockfs}"\n'
            'if [[ -n "${MOCK_DF_RULES:-}" && -f "${MOCK_DF_RULES}" ]]; then\n'
            "    while IFS=$'\\t' read -r prefix rule_percent rule_mount; do\n"
            '        [[ -n "$prefix" ]] || continue\n'
            '        if [[ "$path" == "$prefix"* ]]; then\n'
            '            percent="$rule_percent"\n'
            '            mount="$rule_mount"\n'
            "            break\n"
            "        fi\n"
            '    done < "$MOCK_DF_RULES"\n'
            "fi\n"
            "printf 'Filesystem 1024-blocks Used Available Capacity Mounted on\\n'\n"
            'printf \'mockdev 1000 500 500 %s%% %s\\n\' "$percent" "$mount"\n',
            encoding="utf-8",
            newline="\n",
        )
        self.fake_df.chmod(0o755)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def make_env(self, **extra: str) -> dict[str, str]:
        env = os.environ.copy()
        for name in (
            "DISK_USAGE_LIMIT",
            "MOCK_DF_FAIL",
            "MOCK_DF_PERCENT",
            "MOCK_DF_MOUNT",
            "MOCK_DF_RULES",
            "MOCK_DF_CALL_LOG",
        ):
            env.pop(name, None)
        env["PATH"] = f"{self.bin_dir}:{os.environ.get('PATH', '')}"
        env["HOME"] = str(self.home_dir)
        env.update(extra)
        return env

    def make_helper(self, body: str, *, with_main: bool = False) -> Path:
        helper = self.tmp / "helper.sh"
        functions = self.disk_functions
        if with_main:
            functions = functions + "\n" + self.main_function
        script = (
            "#!/usr/bin/env bash\n"
            "set -u\n"
            "VERBOSE=false\n"
            "log() { printf '%s\\n' \"$*\"; }\n"
            "verbose() { return 1; }\n"
            "check_commands() { return 0; }\n"
            + functions
            + "\n"
            + body
        )
        helper.write_text(script, encoding="utf-8", newline="\n")
        return helper

    def run_disk_check(
        self,
        *,
        percent: str = "50",
        limit: str = "90",
        pack_root: Path | None = None,
        project_home: Path | None = None,
        tmpdir: Path | None = None,
        extra_env: dict[str, str] | None = None,
        stage: str = "测试",
    ) -> subprocess.CompletedProcess[str]:
        if pack_root is None:
            pack_root = self.tmp / "packs"
            pack_root.mkdir(exist_ok=True)
        if project_home is None:
            project_home = self.tmp / "www"
            project_home.mkdir(exist_ok=True)
        if tmpdir is None:
            tmpdir = self.tmp / "tmpdir"
            tmpdir.mkdir(exist_ok=True)
        helper = self.make_helper(
            f"PACK_ROOT={shlex.quote(str(pack_root))}\n"
            f"PROJECT_HOME={shlex.quote(str(project_home))}\n"
            f"TMPDIR={shlex.quote(str(tmpdir))}\n"
            f"DISK_USAGE_LIMIT={shlex.quote(limit)}\n"
            f"check_disk_space {shlex.quote(stage)}\n"
        )
        env = self.make_env(
            MOCK_DF_PERCENT=percent,
            **(extra_env or {}),
        )
        return run_bash([str(helper)], env=env)

    def test_help_documents_disk_limit_tips_and_progress(self) -> None:
        result = run_bash([str(DEPLOY_SCRIPT), "--help"], env=self.make_env())
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        output = result.stdout
        self.assertIn("--disk-usage-limit PERCENT", output)
        self.assertIn("DISK_USAGE_LIMIT", output)
        self.assertIn("默认:90", output)
        self.assertIn("--remove-after-deploy", output)
        self.assertIn("清理建议(按优先级)", output)
        self.assertIn("高优先级", output)
        self.assertIn("--disable-tag, --no-tag", output)
        self.assertIn("本批次", output)

    def test_threshold_parse_default_env_cli_and_validation(self) -> None:
        limit_line = re.search(
            r"^DISK_USAGE_LIMIT=.*$", self.script_text, flags=re.MULTILINE
        )
        self.assertIsNotNone(limit_line)
        parse_func = self.script_text[
            self.script_text.index("parse_args() {") : self.script_text.index(
                "# === 函数：校验数据库连接参数 ==="
            )
        ]
        validate_func = extract_function(self.script_text, "validate_disk_usage_limit")
        helper = self.tmp / "parse_helper.sh"
        helper.write_text(
            "#!/usr/bin/env bash\n"
            "set -u\n"
            f"{limit_line.group(0)}\n"
            f"{parse_func}\n"
            f"{validate_func}\n"
            'parse_args "$@"\n'
            "validate_disk_usage_limit\n"
            'printf "%s\\n" "$DISK_USAGE_LIMIT"\n',
            encoding="utf-8",
            newline="\n",
        )

        def parse(args: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
            return run_bash([str(helper), *args], env=env)

        clean_env = self.make_env()
        clean_env.pop("DISK_USAGE_LIMIT", None)
        value = parse([], clean_env)
        self.assertEqual(value.returncode, 0, value.stdout + value.stderr)
        self.assertEqual(value.stdout.strip(), "90")

        value = parse([], self.make_env(DISK_USAGE_LIMIT="85"))
        self.assertEqual(value.returncode, 0, value.stdout + value.stderr)
        self.assertEqual(value.stdout.strip(), "85")

        value = parse(
            ["--disk-usage-limit", "75"], self.make_env(DISK_USAGE_LIMIT="85")
        )
        self.assertEqual(value.returncode, 0, value.stdout + value.stderr)
        self.assertEqual(value.stdout.strip(), "75")

        invalid_cases = [
            ["--disk-usage-limit", "0"],
            ["--disk-usage-limit", "101"],
            ["--disk-usage-limit", "abc"],
            ["--disk-usage-limit", "09"],
            ["--disk-usage-limit", "-1"],
            ["--disk-usage-limit", "100", "--disk-usage-limit", "101"],
        ]
        for args in invalid_cases:
            with self.subTest(args=args):
                result = parse(args, clean_env)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("1-100", result.stderr)

        for value_text in ("0", "101", "abc"):
            with self.subTest(env=value_text):
                result = parse([], self.make_env(DISK_USAGE_LIMIT=value_text))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("1-100", result.stderr)

        result = parse(["--disk-usage-limit"], clean_env)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("需要一个非空参数值", result.stderr)

    def test_check_disk_space_pass_and_fail_at_threshold(self) -> None:
        passed = self.run_disk_check(percent="50", limit="90")
        self.assertEqual(passed.returncode, 0, passed.stdout + passed.stderr)
        self.assertIn("通过", passed.stdout)
        self.assertIn("最高使用率 50%", passed.stdout)

        failed = self.run_disk_check(percent="90", limit="90")
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("未通过", failed.stdout)
        self.assertIn("使用率 90%", failed.stdout)
        self.assertIn("阈值 90%", failed.stdout)
        self.assertIn("--remove-after-deploy", failed.stdout)
        self.assertIn("清理建议[高优先级]", failed.stdout)

        custom_pass = self.run_disk_check(percent="69", limit="70")
        self.assertEqual(custom_pass.returncode, 0, custom_pass.stdout)
        custom_fail = self.run_disk_check(percent="70", limit="70")
        self.assertNotEqual(custom_fail.returncode, 0)

    def test_nonexistent_paths_use_existing_ancestor_and_dedup_mount(self) -> None:
        root = self.tmp / "shared"
        root.mkdir()
        call_log = self.tmp / "df_calls.log"
        result = self.run_disk_check(
            percent="40",
            pack_root=root / "missing1" / "nested",
            project_home=root / "missing2",
            tmpdir=root,
            extra_env={"MOCK_DF_CALL_LOG": str(call_log)},
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("已检查 1 个文件系统", result.stdout)
        calls = call_log.read_text(encoding="utf-8")
        self.assertNotIn("missing1", calls)
        self.assertNotIn("missing2", calls)
        self.assertIn(str(root), calls)

    def test_multiple_mounts_fail_if_any_exceeds_limit(self) -> None:
        dir_a = self.tmp / "site-a"
        dir_b = self.tmp / "site-b"
        dir_c = self.tmp / "site-c"
        for directory in (dir_a, dir_b, dir_c):
            directory.mkdir()
        rules = self.tmp / "df_rules.tsv"
        rules.write_text(
            f"{dir_a}\t40\t/mnt/a\n"
            f"{dir_b}\t90\t/mnt/b\n"
            f"{dir_c}\t50\t/mnt/c\n",
            encoding="utf-8",
            newline="\n",
        )
        failed = self.run_disk_check(
            limit="90",
            pack_root=dir_a,
            project_home=dir_b,
            tmpdir=dir_c,
            extra_env={"MOCK_DF_RULES": str(rules)},
        )
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("/mnt/b", failed.stdout)
        self.assertIn("使用率 90%", failed.stdout)

        passed = self.run_disk_check(
            limit="91",
            pack_root=dir_a,
            project_home=dir_b,
            tmpdir=dir_c,
            extra_env={"MOCK_DF_RULES": str(rules)},
        )
        self.assertEqual(passed.returncode, 0, passed.stdout + passed.stderr)
        self.assertIn("已检查 3 个文件系统", passed.stdout)
        self.assertIn("最高使用率 90%", passed.stdout)

    def test_df_failure_fails_closed_with_tip(self) -> None:
        result = self.run_disk_check(extra_env={"MOCK_DF_FAIL": "1"})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("无法读取路径", result.stdout)
        self.assertIn("--remove-after-deploy", result.stdout)

    def test_extract_archive_refuses_before_creating_target(self) -> None:
        archive = self.tmp / "example.tar"
        archive.write_bytes(b"not-a-real-tar")
        target = self.tmp / "extract-target"
        tmpdir = self.tmp / "tmpdir"
        tmpdir.mkdir()
        extract_func = extract_function(self.script_text, "extract_archive")
        helper = self.make_helper(
            "PACK_ROOT=" + shlex.quote(str(self.tmp)) + "\n"
            "PROJECT_HOME=" + shlex.quote(str(self.tmp)) + "\n"
            "TMPDIR=" + shlex.quote(str(tmpdir)) + "\n"
            "DISK_USAGE_LIMIT=90\n"
            + extract_func
            + "\n"
            f"extract_archive {shlex.quote(str(archive))} {shlex.quote(str(target))}\n"
        )
        result = run_bash(
            [str(helper)],
            env=self.make_env(MOCK_DF_PERCENT="95"),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("解压前磁盘空间检查未通过", result.stdout)
        self.assertFalse(target.exists())

    def test_main_startup_precheck_refuses_and_dry_run_skips(self) -> None:
        pack_root = self.tmp / "packs"
        project_home = self.tmp / "www"
        tmpdir = self.tmp / "tmpdir"
        tag_dir = self.tmp / "tags"
        for directory in (pack_root, project_home, tmpdir):
            directory.mkdir()
        body = (
            "PACK_ROOT=" + shlex.quote(str(pack_root)) + "\n"
            "PROJECT_HOME=" + shlex.quote(str(project_home)) + "\n"
            "TMPDIR=" + shlex.quote(str(tmpdir)) + "\n"
            "STATUS_TAG_DIR=" + shlex.quote(str(tag_dir)) + "\n"
            "DISK_USAGE_LIMIT=90\n"
            "ENABLE_TAG=false\n"
            "DRY_RUN=false\n"
            "main\n"
        )
        helper = self.make_helper(body, with_main=True)
        result = run_bash(
            [str(helper)],
            env=self.make_env(MOCK_DF_PERCENT="95"),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("磁盘空间检查[启动预检]未通过", result.stdout)
        self.assertIn("拒绝执行部署", result.stdout)
        self.assertFalse(tag_dir.exists())

        call_log = self.tmp / "dry_df_calls.log"
        dry_body = body.replace("DRY_RUN=false", "DRY_RUN=true").replace(
            'PACK_ROOT=' + shlex.quote(str(pack_root)),
            'PACK_ROOT=' + shlex.quote(str(self.tmp / "missing-pack-root")),
        )
        dry_helper = self.make_helper(dry_body, with_main=True)
        dry = run_bash(
            [str(dry_helper)],
            env=self.make_env(MOCK_DF_PERCENT="95", MOCK_DF_CALL_LOG=str(call_log)),
        )
        self.assertNotEqual(dry.returncode, 0)
        self.assertIn("跳过磁盘空间预检", dry.stdout)
        self.assertNotIn("磁盘空间检查[启动预检]", dry.stdout)
        self.assertFalse(call_log.exists() and call_log.read_text(encoding="utf-8").strip())

    def test_runtime_check_stages_exist_in_script(self) -> None:
        for marker in (
            "check_disk_space \"站点开始[",
            "check_disk_space \"数据库处理[",
            "check_disk_space \"站点解压[",
            "check_disk_space \"解压前[",
            "check_disk_space \"派发前[",
        ):
            self.assertIn(marker, self.script_text)


if __name__ == "__main__":
    unittest.main()
