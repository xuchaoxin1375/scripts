"""audit_wp_missing_media.py 的回归测试。

运行：
    python -X utf8 -m unittest discover -s wp/woocommerce/woo_df/sh/tests -p "test_audit_wp_missing_media.py" -v
"""

from __future__ import annotations

import csv
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

SH_DIR = Path(__file__).resolve().parent.parent
if str(SH_DIR) not in sys.path:
    sys.path.insert(0, str(SH_DIR))

import audit_wp_missing_media as audit
from audit_wp_missing_media import (
    END_MARKER,
    REPORT_FIELDS,
    START_MARKER,
    SiteInfo,
    SiteResult,
    discover_sites,
    load_site_file,
    main,
    normalize_issue,
    parse_args,
    parse_helper_output,
    report_format_for,
    run_site_audit,
    write_report,
)


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


class AuditMissingMediaLogicTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="wp-media-audit-"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_discover_sites_and_filters(self) -> None:
        write_text(self.tmp / "u1" / "a.example.com" / "wordpress" / "wp-config.php", "<?php\n")
        write_text(self.tmp / "u2" / "b.example.org" / "wordpress" / "wp-config.php", "<?php\n")
        write_text(self.tmp / "u1" / "bad name" / "wordpress" / "wp-config.php", "<?php\n")
        sites = discover_sites(self.tmp)
        self.assertEqual(
            [(s.user, s.domain) for s in sites],
            [("u1", "a.example.com"), ("u2", "b.example.org")],
        )

    def test_load_site_file_ignores_comments_and_rejects_invalid(self) -> None:
        site_file = self.tmp / "sites.txt"
        site_file.write_text("# comment\nExample.COM\n\nb.example.org\n", encoding="utf-8")
        self.assertEqual(
            load_site_file(site_file), {"example.com", "b.example.org"}
        )
        site_file.write_text("not a domain\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            load_site_file(site_file)

    def test_parse_helper_output_markers_and_errors(self) -> None:
        payload = {"ok": True, "issues": [], "stats": {"posts": 1}}
        stdout = (
            "PHP Warning: something\n"
            + START_MARKER
            + "\n"
            + json.dumps(payload)
            + "\n"
            + END_MARKER
            + "\n"
        )
        self.assertEqual(parse_helper_output(stdout), payload)
        with self.assertRaises(ValueError):
            parse_helper_output("no markers")
        with self.assertRaises(TypeError):
            parse_helper_output(START_MARKER + "[]" + END_MARKER)
        with self.assertRaises(TypeError):
            parse_helper_output(START_MARKER + '{"ok": true}' + END_MARKER)

    def test_normalize_issue_has_all_report_fields(self) -> None:
        site = SiteInfo(root=self.tmp, user="u1", domain="a.example.com")
        row = normalize_issue(
            site,
            {
                "issue_type": "elementor_missing_file",
                "post_id": 13,
                "candidate_files": "2025/09/itbanner1.png",
            },
        )
        self.assertEqual(row["user"], "u1")
        self.assertEqual(row["domain"], "a.example.com")
        self.assertEqual(row["post_id"], "13")
        self.assertEqual(row["candidate_files"], "2025/09/itbanner1.png")
        self.assertEqual(row["detail"], "")
        self.assertEqual(list(row.keys()), REPORT_FIELDS)

    def test_run_site_audit_parses_result_and_errors(self) -> None:
        site = SiteInfo(root=self.tmp / "site", user="u1", domain="a.example.com")
        helper = self.tmp / "helper.php"
        helper.write_text("<?php", encoding="utf-8")
        payload = {
            "ok": True,
            "issues": [
                {
                    "issue_type": "site_logo_missing",
                    "scope": "site_logo",
                    "attachment_id": 91425,
                    "candidate_files": "2025/12/frlogo3.png",
                }
            ],
            "stats": {"attachments": 12},
        }
        stdout = START_MARKER + "\n" + json.dumps(payload) + "\n" + END_MARKER + "\n"
        completed = subprocess.CompletedProcess(
            args=["wp"], returncode=0, stdout=stdout, stderr=""
        )
        with patch.object(audit.subprocess, "run", return_value=completed) as mocked:
            result = run_site_audit(
                site,
                wp_cli="wp",
                timeout=10,
                helper_path=helper,
                include_unused=True,
                include_templates=True,
            )
        self.assertEqual(result.error, "")
        self.assertEqual(len(result.issues), 1)
        self.assertEqual(result.issues[0]["issue_type"], "site_logo_missing")
        self.assertEqual(result.issues[0]["candidate_files"], "2025/12/frlogo3.png")
        self.assertEqual(result.stats, {"attachments": 12})
        command = mocked.call_args.args[0]
        self.assertIn(f"--path={site.root}", command)
        self.assertIn("--skip-themes", command)
        self.assertIn("--skip-plugins", command)
        self.assertEqual(mocked.call_args.kwargs["env"]["WP_MEDIA_AUDIT_INCLUDE_UNUSED"], "1")
        self.assertEqual(mocked.call_args.kwargs["env"]["WP_MEDIA_AUDIT_INCLUDE_TEMPLATES"], "1")

        failed = subprocess.CompletedProcess(
            args=["wp"], returncode=1, stdout="", stderr="Error: db down"
        )
        with patch.object(audit.subprocess, "run", return_value=failed):
            result = run_site_audit(
                site, wp_cli="wp", timeout=10, helper_path=helper
            )
        self.assertIn("WP-CLI 退出码 1", result.error)
        with patch.object(
            audit.subprocess, "run", side_effect=subprocess.TimeoutExpired("wp", 10)
        ):
            result = run_site_audit(
                site, wp_cli="wp", timeout=10, helper_path=helper
            )
        self.assertIn("超时", result.error)
        with patch.object(audit.subprocess, "run", side_effect=FileNotFoundError):
            result = run_site_audit(
                site, wp_cli="missing-wp", timeout=10, helper_path=helper
            )
        self.assertIn("找不到 WP-CLI", result.error)

    def test_report_formats(self) -> None:
        rows = [
            {
                "user": "u1",
                "domain": "a.example.com",
                "issue_type": "elementor_missing_file",
                "post_title": "首页",
                "detail": "missing banner",
            }
        ]
        tsv = self.tmp / "report.tsv"
        csv_path = self.tmp / "report.csv"
        jsonl = self.tmp / "report.jsonl"
        self.assertEqual(report_format_for(tsv), "tsv")
        self.assertEqual(report_format_for(csv_path), "csv")
        self.assertEqual(report_format_for(jsonl), "jsonl")
        write_report(tsv, rows)
        write_report(csv_path, rows)
        write_report(jsonl, rows)
        self.assertIn("\t", tsv.read_text(encoding="utf-8"))
        with csv_path.open(encoding="utf-8-sig", newline="") as handle:
            parsed = list(csv.DictReader(handle))
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["post_title"], "首页")
        lines = jsonl.read_text(encoding="utf-8").splitlines()
        self.assertEqual(json.loads(lines[0])["domain"], "a.example.com")

    def test_parse_args_validates_workers_and_defaults(self) -> None:
        args = parse_args(["--site", "example.com"])
        self.assertEqual(args.workers, audit.DEFAULT_WORKERS)
        self.assertFalse(args.include_templates)
        self.assertFalse(args.include_unused_attachments)
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            parse_args(["--workers", "99"])

    def test_main_writes_unified_report_and_exit_codes(self) -> None:
        write_text(self.tmp / "u1" / "ok.example.com" / "wordpress" / "wp-config.php", "<?php\n")
        write_text(self.tmp / "u1" / "bad.example.org" / "wordpress" / "wp-config.php", "<?php\n")
        site_ok = SiteInfo(
            root=self.tmp / "u1" / "ok.example.com" / "wordpress",
            user="u1",
            domain="ok.example.com",
        )
        site_bad = SiteInfo(
            root=self.tmp / "u1" / "bad.example.org" / "wordpress",
            user="u1",
            domain="bad.example.org",
        )
        result_ok = SiteResult(
            site=site_ok,
            issues=[
                normalize_issue(
                    site_ok,
                    {
                        "issue_type": "site_icon_missing",
                        "scope": "site_icon",
                        "candidate_files": "2025/12/frlogo3.png",
                    },
                )
            ],
        )
        result_bad = SiteResult(site=site_bad, error="WP-CLI 退出码 1")

        def fake_run(site: SiteInfo, **kwargs: object) -> SiteResult:
            return result_bad if site.domain == "bad.example.org" else result_ok

        report = self.tmp / "unified.csv"
        out = io.StringIO()
        err = io.StringIO()
        with (
            patch.object(audit, "run_site_audit", side_effect=fake_run),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            code = main(
                [
                    "--root",
                    str(self.tmp),
                    "--workers",
                    "2",
                    "--report",
                    str(report),
                ]
            )
        self.assertEqual(code, 1)
        self.assertIn("扫描站点=2", out.getvalue())
        self.assertIn("失败=1", out.getvalue())
        with report.open(encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual({row["issue_type"] for row in rows}, {"site_icon_missing", "site_error"})
        self.assertIn("site_icon_missing", err.getvalue())

        # 仅有问题、无失败站点：默认退出码 0，--fail-on-issues 返回 1。
        out2 = io.StringIO()
        with (
            patch.object(
                audit,
                "run_site_audit",
                side_effect=lambda site, **kwargs: result_ok if site.domain == "ok.example.com" else SiteResult(site=site),
            ),
            redirect_stdout(out2),
            redirect_stderr(io.StringIO()),
        ):
            code_default = main(["--root", str(self.tmp), "--site", "ok.example.com"])
            code_fail = main(
                [
                    "--root",
                    str(self.tmp),
                    "--site",
                    "ok.example.com",
                    "--fail-on-issues",
                ]
            )
        self.assertEqual(code_default, 0)
        self.assertEqual(code_fail, 1)

    def test_main_input_errors(self) -> None:
        err = io.StringIO()
        with redirect_stderr(err):
            code = main(["--root", str(self.tmp / "missing")])
        self.assertEqual(code, 2)
        self.assertIn("站点根目录不存在", err.getvalue())
        write_text(self.tmp / "u1" / "x.example.com" / "wordpress" / "wp-config.php", "<?php\n")
        with redirect_stderr(io.StringIO()):
            code = main(["--root", str(self.tmp), "--site", "absent.example.org"])
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
