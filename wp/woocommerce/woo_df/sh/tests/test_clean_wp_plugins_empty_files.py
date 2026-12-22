"""清理 WordPress 插件目录 0 字节文件脚本回归测试。

运行：
    python -X utf8 -m unittest discover -s wp/woocommerce/woo_df/sh/tests -p "test_clean_wp_plugins_empty_files.py" -v
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SH_DIR = Path(__file__).resolve().parent.parent
SCRIPT = SH_DIR / "clean_wp_plugins_empty_files.sh"


def run_script(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(SCRIPT), *args],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def make_plugins(root: Path, group: str, domain: str) -> Path:
    plugin_dir = root / group / domain / "wordpress" / "wp-content" / "plugins"
    plugin_dir.mkdir(parents=True, exist_ok=True)
    return plugin_dir


class CleanWpPluginsEmptyFilesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="clean-wp-empty-"))
        self.root = self.tmp / "wwwroot"
        self.root.mkdir()

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_deletes_empty_files_and_keeps_other_entries(self) -> None:
        plugins_a = make_plugins(self.root, "zw", "example.com")
        zero_php = plugins_a / "zero.php"
        write_bytes(zero_php, b"")
        whitespace_only = plugins_a / "my plugin" / "whitespace only.txt"
        write_bytes(whitespace_only, b" \t\r\n\v\f")
        newline_only = plugins_a / "nested" / "only-newline.php"
        write_bytes(newline_only, b"\n")

        keep_php = plugins_a / "keep.php"
        write_bytes(keep_php, b"<?php echo 1;\n")
        binary = plugins_a / "binary.dat"
        write_bytes(binary, b"\x00")
        bom_only = plugins_a / "bom.txt"
        write_bytes(bom_only, b"\xef\xbb\xbf")
        empty_dir = plugins_a / "empty-dir"
        empty_dir.mkdir()
        nested_zero = plugins_a / "nested-plugin" / "nested-zero.php"
        write_bytes(nested_zero, b"")

        outside_blank = self.tmp / "outside-blank.php"
        write_bytes(outside_blank, b"")
        file_link = plugins_a / "blank-link.php"
        file_link.symlink_to(outside_blank)

        external = self.tmp / "external"
        external_blank = external / "blank.txt"
        write_bytes(external_blank, b"")
        dir_link = plugins_a / "linked-plugin"
        dir_link.symlink_to(external, target_is_directory=True)

        plugins_b = make_plugins(self.root, "other", "fresh.example")
        second_blank = plugins_b / "remove.php"
        write_bytes(second_blank, b"")

        ignored_plugins = (
            self.root / "example.net" / "wordpress" / "wp-content" / "plugins"
        )
        ignored_blank = ignored_plugins / "not-scanned.txt"
        write_bytes(ignored_blank, b"")

        result = run_script(["--root", str(self.root)])
        self.assertEqual(result.returncode, 0, result.stderr)
        for blank in (zero_php, second_blank):
            self.assertFalse(blank.exists(), blank)
            self.assertIn(f"删除: {blank}\n", result.stdout)
        self.assertNotIn(str(whitespace_only), result.stdout)
        self.assertNotIn(str(newline_only), result.stdout)
        self.assertNotIn(str(nested_zero), result.stdout)
        self.assertNotIn(str(ignored_blank), result.stdout)
        self.assertIn("完成: 删除 0 字节文件 2 个，失败 0 个。", result.stdout)

        for kept in (
            keep_php,
            binary,
            bom_only,
            whitespace_only,
            newline_only,
            nested_zero,
            outside_blank,
            external_blank,
        ):
            self.assertTrue(kept.is_file(), kept)
        self.assertEqual(whitespace_only.read_bytes(), b" \t\r\n\v\f")
        self.assertTrue(empty_dir.is_dir())
        self.assertTrue(file_link.is_symlink())
        self.assertTrue(dir_link.is_symlink())
        self.assertTrue(ignored_blank.is_file())

    def test_dry_run_lists_without_deleting(self) -> None:
        plugins = make_plugins(self.root, "zw", "example.com")
        zero = plugins / "zero.php"
        whitespace = plugins / "nested" / "spaces.txt"
        write_bytes(zero, b"")
        write_bytes(whitespace, b" \t\n")
        keep = plugins / "keep.php"
        write_bytes(keep, b"<?php\n")

        result = run_script(["--root", str(self.root), "--dry-run"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"[dry-run] 将删除: {zero}\n", result.stdout)
        self.assertNotIn(str(whitespace), result.stdout)
        self.assertNotIn(f"将删除: {keep}", result.stdout)
        self.assertIn("发现 0 字节文件 1 个，未删除", result.stdout)
        self.assertTrue(zero.is_file())
        self.assertTrue(whitespace.is_file())
        self.assertTrue(keep.is_file())

    def test_explicit_dirs_override_default_root(self) -> None:
        plugins_a = self.tmp / "custom-a" / "plugins"
        plugins_b = self.tmp / "custom-b" / "plugins"
        blank_a = plugins_a / "a.txt"
        blank_b = plugins_b / "b.txt"
        write_bytes(blank_a, b"")
        write_bytes(blank_b, b"")
        nested_blank = plugins_b / "nested" / "c.txt"
        write_bytes(nested_blank, b"")

        result = run_script(
            [
                "--dir",
                f"{plugins_a}/",
                "--dir",
                str(plugins_b),
            ]
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(blank_a.exists())
        self.assertFalse(blank_b.exists())
        self.assertTrue(nested_blank.is_file())
        self.assertNotIn(str(nested_blank), result.stdout)
        self.assertIn("完成: 删除 0 字节文件 2 个，失败 0 个。", result.stdout)

    def test_symlinked_plugins_dir_is_skipped(self) -> None:
        external = self.tmp / "external-plugins"
        external_blank = external / "blank.txt"
        write_bytes(external_blank, b"")
        site_wp_content = self.root / "zw" / "link.example" / "wordpress" / "wp-content"
        site_wp_content.mkdir(parents=True)
        (site_wp_content / "plugins").symlink_to(external, target_is_directory=True)

        result = run_script(["--root", str(self.root)])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("跳过符号链接目录", result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertTrue(external_blank.is_file())

    def test_no_matches_is_silent(self) -> None:
        plugins = make_plugins(self.root, "zw", "example.com")
        keep = plugins / "keep.php"
        write_bytes(keep, b"<?php\n")
        nested_zero = plugins / "nested" / "zero.php"
        write_bytes(nested_zero, b"")

        for extra_args in ([], ["--dry-run"]):
            with self.subTest(extra_args=extra_args):
                result = run_script(["--root", str(self.root), *extra_args])
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertEqual(result.stderr, "")
                self.assertTrue(keep.is_file())
                self.assertTrue(nested_zero.is_file())

    def test_outputs_only_directories_with_matches(self) -> None:
        plugins_hit = make_plugins(self.root, "zw", "hit.example")
        hit_file = plugins_hit / "hit.txt"
        write_bytes(hit_file, b"")
        plugins_miss = make_plugins(self.root, "zw", "miss.example")
        write_bytes(plugins_miss / "keep.php", b"<?php\n")
        write_bytes(plugins_miss / "nested" / "zero.php", b"")

        result = run_script(["--root", str(self.root), "--dry-run"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.count("扫描: "), 1)
        self.assertIn(f"扫描: {plugins_hit}\n", result.stdout)
        self.assertIn(f"[dry-run] 将删除: {hit_file}\n", result.stdout)
        self.assertNotIn(str(plugins_miss), result.stdout)
        self.assertIn("发现 0 字节文件 1 个，未删除", result.stdout)

    def test_help_and_invalid_arguments(self) -> None:
        help_result = run_script(["--help"])
        self.assertEqual(help_result.returncode, 0, help_result.stderr)
        self.assertIn("用法:", help_result.stdout)
        self.assertIn(
            "/www/wwwroot/*/*/wordpress/wp-content/plugins", help_result.stdout
        )
        self.assertIn("--dry-run", help_result.stdout)

        bad_name_dir = self.tmp / "custom"
        bad_name_dir.mkdir()
        cases = (
            (["--unknown"], "未知参数"),
            (["--dir"], "缺少取值"),
            (["--dir", "relative/plugins"], "必须是绝对路径"),
            (["--dir", str(self.tmp / "missing")], "扫描目录不存在"),
            (["--root", str(self.tmp / "missing-root")], "扫描根目录不存在"),
            (["--dir", "/"], "不能直接扫描根目录"),
            (["--dir", str(bad_name_dir)], "必须指向名为 plugins 的目录"),
            (
                ["--root", str(self.root), "--dir", str(self.root / "plugins")],
                "不能同时使用",
            ),
        )
        for args, expected in cases:
            with self.subTest(args=args):
                result = run_script(args)
                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertIn(expected, result.stderr)

        empty_root = self.tmp / "empty-root"
        empty_root.mkdir()
        no_match = run_script(["--root", str(empty_root)])
        self.assertEqual(no_match.returncode, 0, no_match.stderr)
        self.assertEqual(no_match.stdout, "")
        self.assertEqual(no_match.stderr, "")


if __name__ == "__main__":
    unittest.main()
