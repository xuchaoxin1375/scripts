from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

import pytest
import wp_site_feishu
from feishu_fakes import FakeFeishuClient
from wp_site_deploy.feishu import source

RESULT_FIELDS = [
    "domain",
    "errors",
    "ns_action",
    "bt_status",
    "activation",
    "zone_status",
    "provision_email",
]


@pytest.fixture(autouse=True)
def _isolate_feishu_config(
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """避免测试读取本机 deploy_configs 下的真实飞书配置。"""
    monkeypatch.setenv(
        "DEPLOY_CONFIGS", str(tmp_path_factory.mktemp("deploy-configs"))
    )
    monkeypatch.delenv("FEISHU_CONFIG_PATH", raising=False)
    monkeypatch.delenv("FEISHU_APP_ID", raising=False)
    monkeypatch.delenv("FEISHU_APP_SECRET", raising=False)


def _write_result(path: Path, rows: list[dict[str, Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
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
    ]


def _rows() -> list[list[Any]]:
    return [
        _header(),
        ["example.com", "飞船", "张三", "1.fr", "server1", "待部署", "", ""],
        ["example.org", "飞船", "李四", "1.fr", "server2", "待部署", "", ""],
    ]


def _server_config(tmp_path: Path) -> Path:
    path = tmp_path / "server_config.json"
    path.write_text(
        json.dumps(
            {
                "servers": {
                    "server1": {"ip": "192.0.2.20"},
                    "server2": {"ip": "198.51.100.30"},
                }
            }
        ),
        encoding="utf-8",
    )
    return path


def _client(rows: list[list[Any]] | None = None) -> FakeFeishuClient:
    client = FakeFeishuClient()
    client.add_sheet(
        "sht1", "s01", title="待部署登记", rows=rows or _rows(), revision=30
    )
    return client


def _pull(client: FakeFeishuClient, tmp_path: Path) -> source.PullOutcome:
    return source.pull_sheet(
        client,
        url="https://sample.feishu.cn/sheets/sht1?sheet=s01",
        server_config=_server_config(tmp_path),
        output_dir=tmp_path / "round",
    )


def test_cli_pull_dry_run_and_real(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    client = _client()
    monkeypatch.setattr(wp_site_feishu, "build_client", lambda *args, **kwargs: client)
    server_cfg = _server_config(tmp_path)
    url = "https://sample.feishu.cn/sheets/sht1?sheet=s01"
    code = wp_site_feishu.main(
        [
            "pull",
            "--url",
            url,
            "--server-config",
            str(server_cfg),
            "--output-dir",
            str(tmp_path / "round"),
            "--dry-run",
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "待部署行：2" in captured.out
    assert "预览模式" in captured.out
    assert not (tmp_path / "round").exists()
    assert client.closed is True

    client2 = _client()
    monkeypatch.setattr(wp_site_feishu, "build_client", lambda *args, **kwargs: client2)
    code = wp_site_feishu.main(
        [
            "pull",
            "--url",
            url,
            "--server-config",
            str(server_cfg),
            "--output-dir",
            str(tmp_path / "round"),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "快照目录" in captured.out
    assert (tmp_path / "round" / "manifest.json").exists()
    assert (tmp_path / "round" / "table-server1.csv").exists()
    assert (tmp_path / "round" / "table-server2.csv").exists()


def test_cli_pull_missing_credentials(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("FEISHU_APP_ID", raising=False)
    monkeypatch.delenv("FEISHU_APP_SECRET", raising=False)
    code = wp_site_feishu.main(
        ["pull", "--url", "https://sample.feishu.cn/sheets/sht1?sheet=s01"]
    )
    captured = capsys.readouterr()
    assert code == 1
    assert "缺少飞书应用凭据" in captured.err


def test_cli_writeback_preview_and_apply(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    client = _client()
    outcome = _pull(client, tmp_path)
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
            {"domain": "example.org", "errors": "预检失败"},
        ],
    )
    monkeypatch.setattr(wp_site_feishu, "build_client", lambda *args, **kwargs: client)
    code = wp_site_feishu.main(
        [
            "writeback",
            "--manifest",
            str(outcome.manifest_path),
            "--result",
            str(result),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "回写预览" in captured.out
    assert client.batch_update_calls == []

    code = wp_site_feishu.main(
        [
            "writeback",
            "--manifest",
            str(outcome.manifest_path),
            "--result",
            str(result),
            "--apply",
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "回写写入" in captured.out
    rows = client.rows_by_token["sht1"]["s01"]
    assert rows[1][5] == "已部署"
    assert rows[2][5] == "部署失败"
    assert (tmp_path / "round" / "writeback.json").exists()


def test_cli_run_single_and_multi_server(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    client = _client()
    monkeypatch.setattr(wp_site_feishu, "build_client", lambda *args, **kwargs: client)
    calls: list[dict[str, Any]] = []

    def fake_runner(
        table_path: Path,
        ledger_path: Path,
        result_csv: Path,
        extra_args: list[str],
    ) -> int:
        calls.append(
            {
                "table": table_path,
                "ledger": ledger_path,
                "result": result_csv,
                "extra": list(extra_args),
            }
        )
        with table_path.open("r", newline="", encoding="utf-8-sig") as handle:
            rows = list(csv.DictReader(handle))
        _write_result(
            result_csv,
            [
                {
                    "domain": row["domain"],
                    "ns_action": "updated",
                    "bt_status": "created",
                    "activation": "active",
                    "zone_status": "active",
                }
                for row in rows
            ],
        )
        return 0

    monkeypatch.setattr(wp_site_feishu, "run_full_deploy", fake_runner)
    code = wp_site_feishu.main(
        [
            "run",
            "--url",
            "https://sample.feishu.cn/sheets/sht1?sheet=s01",
            "--server-config",
            str(_server_config(tmp_path)),
            "--output-dir",
            str(tmp_path / "round"),
            "--",
            "--cf-account",
            "account2",
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "开始部署服务器分组 server1" in captured.out
    assert "开始部署服务器分组 server2" in captured.out
    assert len(calls) == 2
    assert calls[0]["table"].name == "table-server1.csv"
    assert calls[1]["table"].name == "table-server2.csv"
    assert calls[0]["extra"] == ["--cf-account", "account2"]
    assert calls[0]["result"].name == "result-server1.csv"
    assert calls[1]["result"].name == "result-server2.csv"
    assert calls[0]["ledger"] == calls[1]["ledger"]
    rows = client.rows_by_token["sht1"]["s01"]
    assert rows[1][5] == "已部署"
    assert rows[2][5] == "已部署"
    manifest = json.loads((tmp_path / "round" / "manifest.json").read_text(encoding="utf-8"))
    assert len(manifest["results"]) == 2


def test_cli_run_no_writeback_and_failure_exit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    client = _client()
    monkeypatch.setattr(wp_site_feishu, "build_client", lambda *args, **kwargs: client)

    def failing_runner(
        table_path: Path,
        ledger_path: Path,
        result_csv: Path,
        extra_args: list[str],
    ) -> int:
        with table_path.open("r", newline="", encoding="utf-8-sig") as handle:
            rows = list(csv.DictReader(handle))
        _write_result(
            result_csv,
            [
                {
                    "domain": row["domain"],
                    "errors": "zone: 权限不足",
                }
                for row in rows
            ],
        )
        return 1

    monkeypatch.setattr(wp_site_feishu, "run_full_deploy", failing_runner)
    code = wp_site_feishu.main(
        [
            "run",
            "--url",
            "https://sample.feishu.cn/sheets/sht1?sheet=s01",
            "--server-config",
            str(_server_config(tmp_path)),
            "--output-dir",
            str(tmp_path / "round-no-wb"),
            "--no-writeback",
        ]
    )
    assert code == 1
    rows = client.rows_by_token["sht1"]["s01"]
    assert rows[1][5] == "待部署"
    assert rows[2][5] == "待部署"

    # 自动回写后：部署失败状态写入，但部署退出码仍使 CLI 返回 1
    client2 = _client()
    monkeypatch.setattr(wp_site_feishu, "build_client", lambda *args, **kwargs: client2)
    code = wp_site_feishu.main(
        [
            "run",
            "--url",
            "https://sample.feishu.cn/sheets/sht1?sheet=s01",
            "--server-config",
            str(_server_config(tmp_path)),
            "--output-dir",
            str(tmp_path / "round-fail"),
        ]
    )
    captured = capsys.readouterr()
    assert code == 1
    assert "回写写入" in captured.out
    rows2 = client2.rows_by_token["sht1"]["s01"]
    assert rows2[1][5] == "部署失败"
    assert "zone: 权限不足" in rows2[1][6]


def test_cli_run_dry_run_and_interrupt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client()
    monkeypatch.setattr(wp_site_feishu, "build_client", lambda *args, **kwargs: client)
    called: list[str] = []

    def runner(*args: Any) -> int:
        called.append("called")
        return 130

    monkeypatch.setattr(wp_site_feishu, "run_full_deploy", runner)
    code = wp_site_feishu.main(
        [
            "run",
            "--url",
            "https://sample.feishu.cn/sheets/sht1?sheet=s01",
            "--server-config",
            str(_server_config(tmp_path)),
            "--output-dir",
            str(tmp_path / "dry"),
            "--dry-run",
        ]
    )
    assert code == 0
    assert called == []
    assert not (tmp_path / "dry").exists()

    code = wp_site_feishu.main(
        [
            "run",
            "--url",
            "https://sample.feishu.cn/sheets/sht1?sheet=s01",
            "--server-config",
            str(_server_config(tmp_path)),
            "--output-dir",
            str(tmp_path / "interrupt"),
        ]
    )
    assert code == 130
    assert called == ["called"]
    rows = client.rows_by_token["sht1"]["s01"]
    assert rows[1][5] == "待部署"
