#!/usr/bin/env python3
"""robots 模板、批量同步脚本与服务端 Sitemap 函数回归测试。

运行：
    python -X utf8 -m unittest discover -s wp/woocommerce/woo_df/sh/tests -p "test_robots.py" -v
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SH_DIR = Path(__file__).resolve().parent.parent
TEMPLATE_PATH = SH_DIR / "robots.txt"
BATCH_SCRIPT = SH_DIR / "update_robots.sh"
DEPLOY_SCRIPT = SH_DIR / "deploy_wp_full.sh"


def run_bash(
    args: list[str], *, check: bool = False
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", *args],
        check=check,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def write_text(path: Path, text: str, *, newline: str = "\n") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.replace("\n", newline).encode("utf-8"))


class RobotsTemplateTest(unittest.TestCase):
    def test_template_is_ascii_without_sitemap_rows(self) -> None:
        raw = TEMPLATE_PATH.read_bytes()
        self.assertTrue(raw)
        self.assertFalse(
            raw.startswith(b"\xef\xbb\xbf"), "template must not contain UTF-8 BOM"
        )
        self.assertNotIn(b"\r", raw, "template must use LF line endings")
        self.assertTrue(
            all(byte <= 0x7F for byte in raw), "template must be ASCII-only"
        )
        text = raw.decode("ascii")
        for line_no, line in enumerate(text.splitlines(), start=1):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            self.assertRegex(
                stripped,
                r"^(User-agent|Allow|Disallow):\s*\S",
                f"line {line_no} is not a robots directive: {line!r}",
            )
            self.assertFalse(
                stripped.lower().startswith("sitemap:"),
                f"line {line_no}: template must not contain Sitemap rows",
            )
        self.assertIn("User-agent: *\nDisallow: /\n", text)
        for allowed in (
            "Googlebot",
            "Bingbot",
            "OAI-SearchBot",
            "Claude-SearchBot",
            "PerplexityBot",
            "ChatGPT-User",
            "Perplexity-User",
        ):
            self.assertIn(f"User-agent: {allowed}\n", text)
        for denied in ("GPTBot", "ClaudeBot", "Google-Extended", "CCBot", "AhrefsBot"):
            self.assertIn(f"User-agent: {denied}\n", text)
        self.assertIn("Disallow: /*?*", text)


class UpdateRobotsBatchScriptTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="robots-batch-"))
        self.root = self.tmp / "www"
        self.site_a = self.root / "alice" / "example.com" / "wordpress"
        self.site_b = self.root / "bob" / "fresh.org" / "wordpress"
        self.old_a = (
            "User-agent: *\nDisallow: /\nSitemap: https://www.old.example/sitemap.xml\n"
        )
        self.old_b = "User-agent: *\nDisallow: /private/\n"
        write_text(self.site_a / "robots.txt", self.old_a, newline="\r\n")
        write_text(self.site_b / "robots.txt", self.old_b, newline="\r\n")
        self.template_text = TEMPLATE_PATH.read_text(encoding="ascii")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_dry_run_does_not_write_and_apply_updates_with_backup(self) -> None:
        before_a = (self.site_a / "robots.txt").read_bytes()
        before_b = (self.site_b / "robots.txt").read_bytes()

        dry = run_bash([str(BATCH_SCRIPT), "--root", self.root.as_posix()])
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn("预览模式", dry.stdout)
        self.assertEqual((self.site_a / "robots.txt").read_bytes(), before_a)
        self.assertEqual((self.site_b / "robots.txt").read_bytes(), before_b)

        backup_dir = self.tmp / "backup"
        applied = run_bash(
            [
                str(BATCH_SCRIPT),
                "--root",
                self.root.as_posix(),
                "--apply",
                "--backup-dir",
                backup_dir.as_posix(),
            ]
        )
        self.assertEqual(applied.returncode, 0, applied.stderr)

        expected_a = (
            self.template_text.rstrip("\n")
            + "\n\n"
            + "Sitemap: https://www.example.com/sitemap_index.xml\n"
            + "Sitemap: https://www.example.com/sitemap_more.xml\n"
            + "Sitemap: https://www.example.com/sitemap_new.xml\n"
        )
        expected_b = (
            self.template_text.rstrip("\n")
            + "\n\n"
            + "Sitemap: https://www.fresh.org/sitemap_index.xml\n"
            + "Sitemap: https://www.fresh.org/sitemap_more.xml\n"
            + "Sitemap: https://www.fresh.org/sitemap_new.xml\n"
        )
        content_a = (self.site_a / "robots.txt").read_text(encoding="utf-8")
        content_b = (self.site_b / "robots.txt").read_text(encoding="utf-8")
        self.assertEqual(content_a, expected_a)
        self.assertEqual(content_b, expected_b)
        self.assertNotIn("\r", content_a)
        self.assertEqual(
            (backup_dir / "alice/example.com/wordpress/robots.txt").read_bytes(),
            before_a,
        )
        self.assertEqual(
            (backup_dir / "bob/fresh.org/wordpress/robots.txt").read_bytes(),
            before_b,
        )

        rerun = run_bash(
            [
                str(BATCH_SCRIPT),
                "--root",
                self.root.as_posix(),
                "--apply",
                "--backup-dir",
                backup_dir.as_posix(),
            ]
        )
        self.assertEqual(rerun.returncode, 0, rerun.stderr)
        self.assertIn("未变更", rerun.stdout)
        self.assertEqual(
            (self.site_a / "robots.txt").read_text(encoding="utf-8"), expected_a
        )

    def test_domain_map_overrides_path_derived_domain(self) -> None:
        weird = self.root / "alice" / "not_a_domain" / "wordpress"
        write_text(weird / "robots.txt", "User-agent: *\nDisallow: /\n")
        map_file = self.tmp / "domain-map.txt"
        write_text(
            map_file,
            f"{weird.as_posix()} https://www.Mapped.Example/path\n",
        )
        applied = run_bash(
            [
                str(BATCH_SCRIPT),
                "--root",
                self.root.as_posix(),
                "--domain-map",
                map_file.as_posix(),
                "--apply",
                "--backup-dir",
                (self.tmp / "backup-map").as_posix(),
            ]
        )
        self.assertEqual(applied.returncode, 0, applied.stderr)
        content = (weird / "robots.txt").read_text(encoding="utf-8")
        self.assertIn(
            "Sitemap: https://www.mapped.example/sitemap_index.xml\n", content
        )
        self.assertNotIn("not_a_domain", content)

    def test_template_validation_rejects_non_ascii_and_sitemap_rows(self) -> None:
        bad_ascii = self.tmp / "bad-ascii.txt"
        write_text(bad_ascii, "User-agent: *\nDisallow: /中文/\n")
        result = run_bash(
            [
                str(BATCH_SCRIPT),
                "--root",
                self.root.as_posix(),
                "--template",
                bad_ascii.as_posix(),
            ]
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("非 ASCII", result.stderr)

        bad_sitemap = self.tmp / "bad-sitemap.txt"
        write_text(
            bad_sitemap,
            "User-agent: *\nDisallow: /\nSitemap: https://x.example/s.xml\n",
        )
        result = run_bash(
            [
                str(BATCH_SCRIPT),
                "--root",
                self.root.as_posix(),
                "--template",
                bad_sitemap.as_posix(),
            ]
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Sitemap", result.stderr)

    def test_deeper_wordpress_robots_outside_layout_is_ignored(self) -> None:
        deep = self.root / "alice" / "example.com" / "wordpress" / "wp-content" / "wordpress"
        deep_robots = deep / "robots.txt"
        write_text(deep_robots, "User-agent: *\nDisallow: /\n")
        before_deep = deep_robots.read_bytes()
        backup_dir = self.tmp / "backup-layout"
        applied = run_bash(
            [
                str(BATCH_SCRIPT),
                "--root",
                self.root.as_posix(),
                "--apply",
                "--backup-dir",
                backup_dir.as_posix(),
            ]
        )
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertIn("扫描 2 个文件", applied.stdout)
        self.assertEqual(deep_robots.read_bytes(), before_deep)

    def test_sitemap_mode_only_rewrites_sitemap_lines_and_is_idempotent(self) -> None:
        old_a = (
            "# 中文说明\n"
            "User-agent: *\n"
            "Disallow: /private/\n"
            "Sitemap: https://www.old.example/sitemap.xml\n"
            "\n"
            "User-agent: CustomBot\n"
            "Disallow: /secret/\n"
        )
        write_text(self.site_a / "robots.txt", old_a, newline="\r\n")
        before_a = (self.site_a / "robots.txt").read_bytes()
        backup_dir = self.tmp / "backup-sitemap"
        args = [
            str(BATCH_SCRIPT),
            "--root",
            self.root.as_posix(),
            "--mode",
            "sitemap",
            "--template",
            (self.tmp / "missing-template.txt").as_posix(),
            "--apply",
            "--backup-dir",
            backup_dir.as_posix(),
        ]
        applied = run_bash(args)
        self.assertEqual(applied.returncode, 0, applied.stderr)
        expected_a = (
            "# 中文说明\n"
            "User-agent: *\n"
            "Disallow: /private/\n"
            "\n"
            "User-agent: CustomBot\n"
            "Disallow: /secret/\n"
            "\n"
            "Sitemap: https://www.example.com/sitemap_index.xml\n"
            "Sitemap: https://www.example.com/sitemap_more.xml\n"
            "Sitemap: https://www.example.com/sitemap_new.xml\n"
        )
        content_a = (self.site_a / "robots.txt").read_text(encoding="utf-8")
        self.assertEqual(content_a, expected_a)
        self.assertNotIn("\r", content_a)
        content_b = (self.site_b / "robots.txt").read_text(encoding="utf-8")
        self.assertEqual(
            content_b,
            "User-agent: *\n"
            "Disallow: /private/\n"
            "\n"
            "Sitemap: https://www.fresh.org/sitemap_index.xml\n"
            "Sitemap: https://www.fresh.org/sitemap_more.xml\n"
            "Sitemap: https://www.fresh.org/sitemap_new.xml\n",
        )
        self.assertEqual(
            (backup_dir / "alice/example.com/wordpress/robots.txt").read_bytes(),
            before_a,
        )
        rerun = run_bash(args)
        self.assertEqual(rerun.returncode, 0, rerun.stderr)
        self.assertIn("未变更", rerun.stdout)
        self.assertEqual(
            (self.site_a / "robots.txt").read_text(encoding="utf-8"), expected_a
        )

    def test_root_and_depth_limit_scan_scope(self) -> None:
        before_b = (self.site_b / "robots.txt").read_bytes()
        backup_dir = self.tmp / "backup-depth"
        applied = run_bash(
            [
                str(BATCH_SCRIPT),
                "--root",
                (self.root / "alice").as_posix(),
                "--depth",
                "3",
                "--apply",
                "--backup-dir",
                backup_dir.as_posix(),
            ]
        )
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertIn("扫描 1 个文件", applied.stdout)
        self.assertEqual((self.site_b / "robots.txt").read_bytes(), before_b)
        self.assertIn(
            "Sitemap: https://www.example.com/sitemap_index.xml",
            (self.site_a / "robots.txt").read_text(encoding="utf-8"),
        )

    def test_depth_is_maximum_depth(self) -> None:
        shallow = self.root / "shallow.example" / "wordpress"
        write_text(
            shallow / "robots.txt",
            "User-agent: *\nDisallow: /\nSitemap: https://www.old.example/sitemap.xml\n",
        )
        backup_dir = self.tmp / "backup-max-depth"
        applied = run_bash(
            [
                str(BATCH_SCRIPT),
                "--root",
                self.root.as_posix(),
                "--depth",
                "4",
                "--mode",
                "sitemap",
                "--apply",
                "--backup-dir",
                backup_dir.as_posix(),
            ]
        )
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertIn("扫描 3 个文件", applied.stdout)
        content = (shallow / "robots.txt").read_text(encoding="utf-8")
        self.assertIn(
            "Sitemap: https://www.shallow.example/sitemap_index.xml", content
        )
        self.assertIn(
            "Sitemap: https://www.example.com/sitemap_index.xml",
            (self.site_a / "robots.txt").read_text(encoding="utf-8"),
        )

    def test_robots_without_wordpress_prefix_is_processed(self) -> None:
        site_dir = self.root / "carol" / "plain.example"
        write_text(
            site_dir / "robots.txt",
            "User-agent: *\nDisallow: /x/\nSitemap: https://www.old.example/sitemap.xml\n",
        )
        backup_dir = self.tmp / "backup-plain-root"
        applied = run_bash(
            [
                str(BATCH_SCRIPT),
                "--root",
                self.root.as_posix(),
                "--depth",
                "4",
                "--mode",
                "sitemap",
                "--apply",
                "--backup-dir",
                backup_dir.as_posix(),
            ]
        )
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertIn("扫描 3 个文件", applied.stdout)
        content = (site_dir / "robots.txt").read_text(encoding="utf-8")
        self.assertNotIn("old.example", content)
        self.assertIn(
            "Sitemap: https://www.plain.example/sitemap_index.xml", content
        )
        self.assertIn(
            "Sitemap: https://www.plain.example/sitemap_new.xml", content
        )

    def test_unknown_argument_and_missing_root_fail(self) -> None:
        result = run_bash([str(BATCH_SCRIPT), "--not-a-real-option"])
        self.assertNotEqual(result.returncode, 0)
        result = run_bash(
            [str(BATCH_SCRIPT), "--root", (self.tmp / "missing-root").as_posix()]
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("不存在", result.stderr)
        for bad_args in (["--mode", "bad"], ["--depth", "0"], ["--depth", "4x"]):
            result = run_bash([str(BATCH_SCRIPT), *bad_args])
            self.assertNotEqual(result.returncode, 0)


class DeployRobotsFunctionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        script_text = DEPLOY_SCRIPT.read_text(encoding="utf-8")
        start = script_text.index("update_robots_sitemap() {")
        end = script_text.index("export -f update_robots_sitemap", start)
        cls.function_body = script_text[start:end]

    def run_function(self, body: str) -> subprocess.CompletedProcess[str]:
        helper = self.tmp / "helper.sh"
        script = (
            "#!/usr/bin/env bash\n"
            "set -u\n"
            'SH=""\n'
            "log() { printf '%s\\n' \"$*\"; }\n" + self.function_body + "\n" + body
        )
        helper.write_text(script, encoding="utf-8", newline="\n")
        return run_bash([str(helper)])

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="robots-fn-"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_rewrites_old_sitemap_and_is_idempotent(self) -> None:
        site = self.tmp / "site"
        site.mkdir()
        write_text(
            site / "robots.txt",
            "User-agent: *\nDisallow: /admin/\nSitemap: https://www.old.example/sitemap.xml\n",
            newline="\r\n",
        )
        body = (
            f"site={self.tmp.as_posix()}/site\n"
            'update_robots_sitemap "$site" "new.example" || exit 1\n'
            'update_robots_sitemap "$site" "new.example" || exit 1\n'
        )
        result = self.run_function(body)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        content = (site / "robots.txt").read_text(encoding="utf-8")
        self.assertEqual(content.count("Sitemap:"), 3)
        self.assertIn("Sitemap: https://www.new.example/sitemap_index.xml", content)
        self.assertNotIn("old.example", content)
        self.assertIn("Disallow: /admin/", content)
        self.assertNotIn("\r", content)

    def test_missing_file_copies_template(self) -> None:
        site = self.tmp / "site"
        site.mkdir()
        body = (
            f'SH="{SH_DIR.as_posix()}"\n'
            f"site={self.tmp.as_posix()}/site\n"
            'update_robots_sitemap "$site" "fresh.example" || exit 1\n'
        )
        result = self.run_function(body)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        content = (site / "robots.txt").read_text(encoding="ascii")
        self.assertIn("User-agent: *\nDisallow: /\n", content)
        self.assertIn("Sitemap: https://www.fresh.example/sitemap_new.xml", content)

    def test_missing_template_creates_sitemap_only_file(self) -> None:
        site = self.tmp / "site"
        site.mkdir()
        body = (
            f'SH="{self.tmp.as_posix()}/no-template"\n'
            f"site={self.tmp.as_posix()}/site\n"
            'update_robots_sitemap "$site" "bare.example" || exit 1\n'
        )
        result = self.run_function(body)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Warning", result.stdout)
        lines = (site / "robots.txt").read_text(encoding="ascii").splitlines()
        self.assertEqual(len(lines), 3)
        self.assertTrue(lines[0].startswith("Sitemap: https://www.bare.example/"))

    def test_invalid_arguments_return_nonzero(self) -> None:
        body = 'update_robots_sitemap "" "example.com"\n'
        result = self.run_function(body)
        self.assertEqual(result.returncode, 1)
        self.assertIn("参数无效", result.stdout)


if __name__ == "__main__":
    unittest.main()
