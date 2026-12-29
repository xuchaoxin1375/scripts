from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

import pytest
from feishu_fakes import FakeFeishuClient
from wp_site_deploy.errors import ConfigError
from wp_site_deploy.feishu import source, writeback
from wp_site_deploy.feishu.client import FeishuError

RESULT_FIELDS = [
    "domain",
    "errors",
    "ns_action",
    "bt_status",
    "activation",
    "zone_status",
    "provision_email",
    "provision_error",
]


def _write_result(path: Path, rows: list[dict[str, Any]]) -> Path:
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=RESULT_FIELDS, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key, "") for key in RESULT_FIELDS})
    return path


def _header() -> list[str]:
    return [
        "域名",
        "注册商",
        "数据采集员",
        "模板",
        "服务器",
        "部署状态",
        "部署结果",
        "部署时间",
        "备注",
    ]


def _make_client(rows: list[list[Any]]) -> FakeFeishuClient:
    client = FakeFeishuClient()
    client.add_sheet("sht1", "s01", title="待部署登记", rows=rows, revision=20)
    return client


def _server_config(tmp_path: Path) -> Path:
    path = tmp_path / "server_config.json"
    path.write_text(
        json.dumps({"servers": {"server1": {"ip": "192.0.2.20"}}}),
        encoding="utf-8",
    )
    return path


def _pull(client: FakeFeishuClient, tmp_path: Path) -> source.PullOutcome:
    return source.pull_sheet(
        client,
        url="https://sample.feishu.cn/sheets/sht1?sheet=s01",
        server_config=_server_config(tmp_path),
        output_dir=tmp_path / "round",
    )


def _base_rows() -> list[list[Any]]:
    return [
        _header(),
        ["example.com", "飞船", "张三", "1.fr", "server1", "待部署", "", "", ""],
        ["example.org", "飞船", "李四", "1.fr", "server1", "待部署", "", "", ""],
    ]


def _cell(rows: list[list[Any]], row: int, col: int) -> Any:
    return rows[row][col]


def test_classify_result_states() -> None:
    success = {
        "errors": "",
        "ns_action": "updated",
        "bt_status": "created",
        "activation": "active",
        "zone_status": "active",
        "provision_email": "ok",
    }
    status, summary = writeback.classify_result(success, round_id="20261229-100000")
    assert status == writeback.STATUS_DEPLOYED
    assert "20261229-100000" in summary

    # 邮箱转发等待验证不阻塞已部署，但写入摘要
    success_email = dict(success, provision_email="pending_verification")
    status, summary = writeback.classify_result(success_email)
    assert status == writeback.STATUS_DEPLOYED
    assert "pending_verification" in summary

    for ns_action, text in (
        ("manual", "需手动改 NS"),
        ("blocked", "DNSSEC"),
        ("unverified", "NS 写入未确认"),
    ):
        status, summary = writeback.classify_result(
            dict(success, ns_action=ns_action)
        )
        assert status == writeback.STATUS_MANUAL
        assert text in summary

    status, summary = writeback.classify_result(
        dict(success, ns_action="skipped", activation="pending:pending", zone_status="pending")
    )
    assert status == writeback.STATUS_MANUAL
    assert "CF 未激活" in summary

    status, summary = writeback.classify_result(
        dict(success, bt_status="error")
    )
    assert status == writeback.STATUS_FAILED

    status, summary = writeback.classify_result(
        dict(success, errors="zone: denied" + "；x" * 500)
    )
    assert status == writeback.STATUS_FAILED
    assert summary.startswith("部署失败:")
    assert len(summary) <= writeback.SUMMARY_MAX_LENGTH


def test_writeback_preview_apply_and_idempotent_rerun(tmp_path: Path) -> None:
    client = _make_client(_base_rows())
    outcome = _pull(client, tmp_path)
    manifest_path = outcome.manifest_path
    assert manifest_path is not None
    result = _write_result(
        tmp_path / "result.csv",
        [
            {
                "domain": "example.com",
                "ns_action": "updated",
                "bt_status": "created",
                "activation": "active",
                "zone_status": "active",
            },
            {
                "domain": "example.org",
                "errors": "bt: 创建站点失败",
            },
        ],
    )

    preview = writeback.run_writeback(
        client,
        manifest_path=manifest_path,
        result_paths=[result],
        apply=False,
        now="2026-12-29 10:00:00",
    )
    assert preview.preview is True
    assert preview.ok is True
    assert [item["domain"] for item in preview.planned] == ["example.com", "example.org"]
    assert preview.applied == []
    assert client.batch_update_calls == []
    assert not (tmp_path / "round" / "writeback.json").exists()

    applied = writeback.run_writeback(
        client,
        manifest_path=manifest_path,
        result_paths=[result],
        apply=True,
        now="2026-12-29 10:00:00",
    )
    assert applied.ok is True
    assert [item["domain"] for item in applied.applied] == ["example.com", "example.org"]
    assert applied.journal_path == tmp_path / "round" / "writeback.json"
    assert applied.journal_path.exists()
    rows = client.rows_by_token["sht1"]["s01"]
    assert _cell(rows, 1, 5) == "已部署"
    assert "轮次 round" in str(_cell(rows, 1, 6))
    assert _cell(rows, 1, 7) == "2026-12-29 10:00:00"
    assert _cell(rows, 2, 5) == "部署失败"
    assert "bt: 创建站点失败" in str(_cell(rows, 2, 6))
    assert len(client.batch_update_calls) == 1
    assert len(client.batch_update_calls[0]) == 6
    assert all(
        ":" in item["range"] for item in client.batch_update_calls[0]
    )

    calls_before = len(client.batch_update_calls)
    rerun = writeback.run_writeback(
        client,
        manifest_path=manifest_path,
        result_paths=[result],
        apply=True,
        now="2026-12-29 11:00:00",
    )
    assert rerun.ok is True
    assert rerun.planned == []
    assert {item["reason"] for item in rerun.skipped} == {"already_applied"}
    assert len(client.batch_update_calls) == calls_before


def test_writeback_relocates_rows_by_domain_after_sheet_change(tmp_path: Path) -> None:
    client = _make_client(_base_rows())
    outcome = _pull(client, tmp_path)
    rows = client.rows_by_token["sht1"]["s01"]
    # 管理员在表头下插入一行，原有行号整体下移
    rows.insert(1, ["new.example", "飞船", "新人", "1.fr", "server1", "已部署", "", "", ""])
    result = _write_result(
        tmp_path / "result.csv",
        [
            {
                "domain": "example.com",
                "ns_action": "updated",
                "bt_status": "created",
                "activation": "active",
                "zone_status": "active",
            }
        ],
    )
    applied = writeback.run_writeback(
        client,
        manifest_path=outcome.manifest_path,
        result_paths=[result],
        apply=True,
        now="2026-12-29 10:00:00",
    )
    assert applied.ok is True
    assert [item["row_number"] for item in applied.applied] == [3]
    rows_after = client.rows_by_token["sht1"]["s01"]
    assert _cell(rows_after, 2, 5) == "已部署"
    assert _cell(rows_after, 1, 5) == "已部署"  # 新插入的行未被修改


def test_writeback_conflict_status_changed_and_missing_domain(tmp_path: Path) -> None:
    client = _make_client(_base_rows())
    outcome = _pull(client, tmp_path)
    # pull 后人工把第一行改成人工处理中；删除第二行制造 not_found
    rows = client.rows_by_token["sht1"]["s01"]
    rows[1][5] = "人工处理中"
    del rows[2]
    result = _write_result(
        tmp_path / "result.csv",
        [
            {
                "domain": "example.com",
                "ns_action": "updated",
                "bt_status": "created",
                "activation": "active",
            },
            {
                "domain": "example.org",
                "ns_action": "updated",
                "bt_status": "created",
                "activation": "active",
            },
        ],
    )
    outcome = writeback.run_writeback(
        client,
        manifest_path=outcome.manifest_path,
        result_paths=[result],
        apply=True,
        now="2026-12-29 10:00:00",
    )
    assert outcome.ok is False
    reasons = {item["domain"]: item["reason"] for item in outcome.conflicts}
    assert reasons["example.com"] == "status_changed"
    assert reasons["example.org"] == "not_found"
    assert outcome.planned == []
    assert outcome.applied == []
    assert client.batch_update_calls == []


def test_writeback_duplicate_domain_conflict(tmp_path: Path) -> None:
    client = _make_client(_base_rows())
    outcome = _pull(client, tmp_path)
    rows = client.rows_by_token["sht1"]["s01"]
    rows.insert(2, ["example.com", "飞船", "重复", "1.fr", "server1", "待部署", "", "", ""])
    result = _write_result(
        tmp_path / "result.csv",
        [
            {
                "domain": "example.com",
                "ns_action": "updated",
                "bt_status": "created",
                "activation": "active",
            }
        ],
    )
    out = writeback.run_writeback(
        client,
        manifest_path=outcome.manifest_path,
        result_paths=[result],
    )
    assert out.conflicts[0]["reason"] == "duplicate_domain"


def test_writeback_missing_result_rows_skipped_and_no_result_error(tmp_path: Path) -> None:
    client = _make_client(_base_rows())
    outcome = _pull(client, tmp_path)
    result = _write_result(
        tmp_path / "result.csv",
        [
            {
                "domain": "example.org",
                "ns_action": "updated",
                "bt_status": "created",
                "activation": "active",
            }
        ],
    )
    out = writeback.run_writeback(
        client,
        manifest_path=outcome.manifest_path,
        result_paths=[result],
        apply=False,
    )
    assert out.missing_result_domains == ["example.com"]
    assert {item["reason"] for item in out.skipped} == {"no_result"}
    assert [item["domain"] for item in out.planned] == ["example.org"]
    with pytest.raises(ConfigError, match="未提供部署结果"):
        writeback.run_writeback(
            client, manifest_path=outcome.manifest_path, result_paths=[]
        )
    # 空 manifest results 且未传 result 也报错
    manifest = json.loads(outcome.manifest_path.read_text(encoding="utf-8"))
    manifest["results"] = []
    outcome.manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
    )
    with pytest.raises(ConfigError, match="未提供部署结果"):
        writeback.run_writeback(client, manifest_path=outcome.manifest_path)


def test_writeback_fills_missing_summary_when_status_already_final(tmp_path: Path) -> None:
    client = _make_client(_base_rows())
    outcome = _pull(client, tmp_path)
    rows = client.rows_by_token["sht1"]["s01"]
    rows[1][5] = "已部署"
    result = _write_result(
        tmp_path / "result.csv",
        [
            {
                "domain": "example.com",
                "ns_action": "updated",
                "bt_status": "created",
                "activation": "active",
            }
        ],
    )
    out = writeback.run_writeback(
        client,
        manifest_path=outcome.manifest_path,
        result_paths=[result],
        apply=True,
        now="2026-12-29 10:00:00",
    )
    assert out.ok is True
    assert len(out.applied) == 1
    assert set(out.applied[0]["changes"]) == {"result", "time"}
    rows_after = client.rows_by_token["sht1"]["s01"]
    assert rows_after[1][5] == "已部署"
    assert rows_after[1][6] != ""
    assert rows_after[1][7] == "2026-12-29 10:00:00"


def test_writeback_request_error_is_reported_and_resumable(tmp_path: Path) -> None:
    client = _make_client(_base_rows())
    outcome = _pull(client, tmp_path)
    result = _write_result(
        tmp_path / "result.csv",
        [
            {
                "domain": "example.com",
                "ns_action": "updated",
                "bt_status": "created",
                "activation": "active",
            }
        ],
    )
    client.fail_batch_update = FeishuError("code=99991672")
    failed = writeback.run_writeback(
        client,
        manifest_path=outcome.manifest_path,
        result_paths=[result],
        apply=True,
    )
    assert failed.ok is False
    assert failed.errors
    assert failed.applied == []
    assert failed.journal_path is not None and failed.journal_path.exists()
    client.fail_batch_update = None
    resumed = writeback.run_writeback(
        client,
        manifest_path=outcome.manifest_path,
        result_paths=[result],
        apply=True,
    )
    assert resumed.ok is True
    assert len(resumed.applied) == 1


def test_load_results_duplicate_domain_raises(tmp_path: Path) -> None:
    first = _write_result(
        tmp_path / "a.csv", [{"domain": "example.com", "errors": ""}]
    )
    second = _write_result(
        tmp_path / "b.csv", [{"domain": "example.com", "errors": ""}]
    )
    with pytest.raises(ConfigError, match="重复域名"):
        writeback.load_results([first, second])
