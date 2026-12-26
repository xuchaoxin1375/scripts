"""deploy_wp_full.sh 进度状态、续跑标记与中断处理回归测试。

运行：
    python -X utf8 -m unittest discover -s wp/woocommerce/woo_df/sh/tests -p "test_deploy_progress.py" -v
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
PROGRESS_FUNCTIONS = (
    "site_tag_file_path",
    "is_site_completed",
    "mark_site_completed",
    "handle_interrupt",
    "wait_for_job",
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


class DeployProgressTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.script_text = DEPLOY_SCRIPT.read_text(encoding="utf-8")
        cls.functions = "\n".join(
            extract_function(cls.script_text, name) for name in PROGRESS_FUNCTIONS
        )

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="deploy-progress-"))
        self.tag_dir = self.tmp / "status_tags"

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write_helper(self, body: str, *, status_tag_dir: Path | None = None) -> Path:
        tag_dir = status_tag_dir if status_tag_dir is not None else self.tag_dir
        helper = self.tmp / "helper.sh"
        script = (
            "#!/usr/bin/env bash\n"
            "log() { printf '%s\\n' \"$*\"; }\n"
            f"STATUS_TAG_DIR={shlex.quote(str(tag_dir))}\n"
            "INTERRUPTED=false\n"
            "INTERRUPT_SIGNAL=\"\"\n"
            + self.functions
            + "\n"
            + body
        )
        helper.write_text(script, encoding="utf-8", newline="\n")
        return helper

    def test_help_documents_progress_and_tag_defaults(self) -> None:
        result = run_bash([str(DEPLOY_SCRIPT), "--help"])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        output = result.stdout
        self.assertIn("--disable-tag, --no-tag", output)
        self.assertIn("默认启用持久化逐站完成标记", output)
        self.assertIn("本批次", output)
        self.assertIn("130/143", output)

    def test_mark_and_check_site_completed_uses_final_domain(self) -> None:
        helper = self.write_helper(
            "is_site_completed new.example.com\n"
            "printf 'before=%s\\n' \"$?\"\n"
            "mark_site_completed old.example.com new.example.com alice alice_new.example.com\n"
            "printf 'mark=%s\\n' \"$?\"\n"
            "is_site_completed new.example.com\n"
            "printf 'after=%s\\n' \"$?\"\n"
            "is_site_completed old.example.com\n"
            "printf 'source=%s\\n' \"$?\"\n"
            "mark_site_completed old.example.com new.example.com alice alice_new.example.com\n"
            "printf 'mark2=%s\\n' \"$?\"\n"
        )
        result = run_bash([str(helper)])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("before=1", result.stdout)
        self.assertIn("mark=0", result.stdout)
        self.assertIn("after=0", result.stdout)
        self.assertIn("source=1", result.stdout)
        self.assertIn("mark2=0", result.stdout)

        tag_file = self.tag_dir / "new.example.com"
        self.assertTrue(tag_file.is_file())
        self.assertFalse((self.tag_dir / "old.example.com").exists())
        content = tag_file.read_text(encoding="utf-8")
        for expected in (
            "source_domain=old.example.com",
            "final_domain=new.example.com",
            "user_name=alice",
            "db_name=alice_new.example.com",
            "completed_at=",
        ):
            self.assertIn(expected, content)
        leftovers = list(self.tag_dir.glob("*.tmp.*"))
        self.assertEqual(leftovers, [])

    def test_mark_failure_leaves_no_partial_tag(self) -> None:
        blocker = self.tmp / "blocker"
        blocker.write_text("file", encoding="utf-8")
        blocked_dir = blocker / "status_tags"
        helper = self.write_helper(
            "mark_site_completed old.example.com new.example.com alice alice_new.example.com\n"
            "printf 'mark=%s\\n' \"$?\"\n",
            status_tag_dir=blocked_dir,
        )
        result = run_bash([str(helper)])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("创建部署状态目录失败", result.stdout)
        self.assertIn("mark=1", result.stdout)
        self.assertFalse(blocked_dir.exists())

    def test_handle_interrupt_sets_signal_and_keeps_original(self) -> None:
        helper = self.write_helper(
            "handle_interrupt INT\n"
            "printf 'first=%s:%s\\n' \"$INTERRUPTED\" \"$INTERRUPT_SIGNAL\"\n"
            "handle_interrupt TERM\n"
            "printf 'second=%s:%s\\n' \"$INTERRUPTED\" \"$INTERRUPT_SIGNAL\"\n"
        )
        result = run_bash([str(helper)])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("first=true:INT", result.stdout)
        self.assertIn("second=true:INT", result.stdout)
        self.assertIn("停止派发新站点", result.stdout)

    def test_wait_for_job_returns_child_exit_code(self) -> None:
        helper = self.write_helper(
            "(exit 7) &\n"
            "wait_for_job $!\n"
            "printf 'rc=%s\\n' \"$?\"\n"
        )
        result = run_bash([str(helper)])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("rc=7", result.stdout)

    def test_parse_tag_options(self) -> None:
        parse_func = self.script_text[
            self.script_text.index("parse_args() {") : self.script_text.index(
                "# === 函数：校验数据库连接参数 ==="
            )
        ]
        helper = self.tmp / "parse_tag_helper.sh"
        helper.write_text(
            "#!/usr/bin/env bash\n"
            "set -u\n"
            "ENABLE_TAG=true\n"
            f"STATUS_TAG_DIR={shlex.quote(str(self.tag_dir))}\n"
            "STATUS_TAG_DIR_ORIG=\"$STATUS_TAG_DIR\"\n"
            "DISK_USAGE_LIMIT=90\n"
            f"{parse_func}\n"
            'parse_args "$@"\n'
            'printf "ENABLE_TAG=%s\\nTAG_DIR=%s\\n" "$ENABLE_TAG" "$STATUS_TAG_DIR"\n',
            encoding="utf-8",
            newline="\n",
        )
        default_result = run_bash([str(helper)])
        self.assertEqual(default_result.returncode, 0, default_result.stdout + default_result.stderr)
        self.assertIn("ENABLE_TAG=true", default_result.stdout)

        disabled = run_bash(
            [str(helper), "--disable-tag", "--tag-dir", str(self.tmp / "other")]
        )
        self.assertEqual(disabled.returncode, 0, disabled.stdout + disabled.stderr)
        self.assertIn("ENABLE_TAG=false", disabled.stdout)
        self.assertIn(f"TAG_DIR={self.tmp / 'other'}", disabled.stdout)

        enabled = run_bash([str(helper), "--no-tag", "--enable-tag"])
        self.assertEqual(enabled.returncode, 0, enabled.stdout + enabled.stderr)
        self.assertIn("ENABLE_TAG=true", enabled.stdout)

        missing_tag_dir = run_bash([str(helper), "--tag-dir"])
        self.assertNotEqual(missing_tag_dir.returncode, 0)
        self.assertIn("需要一个非空参数值", missing_tag_dir.stderr)

    def test_mark_completed_precedes_package_removal_in_deploy_site(self) -> None:
        start = self.script_text.index("deploy_site() {")
        end = self.script_text.index("process_sql_file() {", start)
        deploy_body = self.script_text[start:end]
        mark_pos = deploy_body.index("mark_site_completed")
        remove_pos = deploy_body.index('REMOVE_AFTER_DEPLOY == "true"')
        self.assertLess(mark_pos, remove_pos)
        self.assertNotIn('touch "$tag_file"', deploy_body)
        self.assertIn("is_site_completed", deploy_body)

    def test_wrapper_disables_deploy_tags_to_avoid_own_status_conflict(self) -> None:
        wrapper = (
            SH_DIR / "backup_sites" / "deploy_recovery_sites.sh"
        ).read_text(encoding="utf-8")
        self.assertIn("--disable-tag", wrapper)

    def test_dry_run_prints_batch_plan_and_skips_completed_site(self) -> None:
        pack_root = self.tmp / "packs"
        user_dir = pack_root / "alice"
        user_dir.mkdir(parents=True)
        for name in ("a.example.com.zst", "a.example.com.sql.zst", "b.example.com.zst", "b.example.com.sql.zst"):
            (user_dir / name).write_bytes(b"")
        self.tag_dir.mkdir()
        (self.tag_dir / "b.example.com").write_text("done\n", encoding="utf-8")

        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        for command in ("mysql", "zstd", "tar"):
            path = bin_dir / command
            path.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8", newline="\n")
            path.chmod(0o755)
        df_stub = bin_dir / "df"
        df_stub.write_text(
            "#!/usr/bin/env bash\n"
            "printf 'Filesystem 1024-blocks Used Available Capacity Mounted on\\n'\n"
            "printf 'mockdev 1000 500 500 50%% /mockfs\\n'\n",
            encoding="utf-8",
            newline="\n",
        )
        df_stub.chmod(0o755)

        home_dir = self.tmp / "home"
        sh_dir = home_dir / "repos/scripts/wp/woocommerce/woo_df/sh"
        sh_dir.mkdir(parents=True)
        (sh_dir / "shell_utils.sh").write_text(
            "check_mysql() { return 0; }\nconfirm() { return 0; }\n",
            encoding="utf-8",
            newline="\n",
        )
        project_home = self.tmp / "www"
        tmpdir = self.tmp / "tmpdir"
        project_home.mkdir()
        tmpdir.mkdir()
        env = os.environ.copy()
        env.update(
            {
                "HOME": str(home_dir),
                "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
                "TMPDIR": str(tmpdir),
            }
        )
        result = run_bash(
            [
                str(DEPLOY_SCRIPT),
                "--pack-root",
                str(pack_root),
                "--project-home",
                str(project_home),
                "--tag-dir",
                str(self.tag_dir),
                "--dry-run",
            ],
            env=env,
        )
        output = result.stdout + result.stderr
        self.assertIn("⏭️ 站点[b.example.com]已有完成标记", output)
        self.assertIn("发现站点 2 个，已完成跳过 1 个，待部署 1 个", output)
        self.assertIn("🚀 派发任务 1/1: 用户[alice] 站点[a.example.com]", output)
        self.assertNotIn("[b.example.com]📦 正在处理网站", output)
        self.assertIn("[task_1/1][a.example.com]", output)


if __name__ == "__main__":
    unittest.main()
