from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest
from feishu_fakes import FakeFeishuClient
from wp_site_deploy.errors import ConfigError
from wp_site_deploy.feishu import source
from wp_site_deploy.feishu.client import FeishuError

HEADER = [
    "域名",
    "注册商",
    "数据采集员",
    "模板",
    "网站标题",
    "限制品类等级",
    "服务器",
    "反代服务器",
    "部署状态",
    "部署结果",
    "部署时间",
    "备注",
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


def _rows() -> list[list[object]]:
    return [
        HEADER,
        [
            "https://www.Example.com/path",
            "飞船",
            "张三",
            "1.fr",
            "Demo",
            0,
            "server1",
            "",
            "待部署",
            "",
            "",
            "备注一",
        ],
        [
            {"type": "url", "text": "example.org", "link": "https://example.org"},
            "ultahost",
            "李四",
            "2.uk",
            "",
            "1",
            "server2",
            "",
            " 待部署 ",
            "旧结果",
            "旧时间",
            "",
        ],
        [
            "example.net",
            "飞船",
            "张三",
            "1.fr",
            "",
            0,
            "server1",
            "",
            "已部署",
            "",
            "",
            "",
        ],
        [
            "example.info",
            "飞船",
            "王五",
            "1.fr",
            "",
            0,
            "server1",
            "",
            "待部署",
            "",
            "",
            "",
        ],
    ]


def _setup_client(rows: list[list[object]] | None = None, **kwargs: object) -> FakeFeishuClient:
    client = FakeFeishuClient()
    client.add_sheet(
        "sht1",
        "s01",
        title="待部署登记",
        rows=rows if rows is not None else _rows(),
        revision=12,
    )
    client.set_wiki_node("node1", obj_token="sht1", obj_type="sheet", title="登记表")
    return client


def test_parse_sheet_link_variants() -> None:
    link = source.parse_sheet_link("https://sample.feishu.cn/wiki/node1?sheet=s01")
    assert link.kind == "wiki"
    assert link.token == "node1"
    assert link.sheet_id == "s01"

    link = source.parse_sheet_link("https://sample.feishu.cn/sheets/sht1?sheet=s01")
    assert link.kind == "sheet"
    assert link.token == "sht1"
    assert link.sheet_id == "s01"

    link = source.parse_sheet_link("https://sample.feishu.cn/spreadsheets/sht1")
    assert link.kind == "sheet"
    assert link.token == "sht1"
    assert link.sheet_id is None

    with pytest.raises(ConfigError, match="无法从链接识别"):
        source.parse_sheet_link("https://sample.feishu.cn/base/app1?table=t1")
    with pytest.raises(ConfigError, match="链接为空"):
        source.parse_sheet_link(" ")


def test_resolve_sheet_target_wiki_and_sheet_selection() -> None:
    client = _setup_client()
    target = source.resolve_sheet_target(
        client, url="https://sample.feishu.cn/wiki/node1?sheet=s01"
    )
    assert target.spreadsheet_token == "sht1"
    assert target.sheet_id == "s01"
    assert target.sheet_title == "待部署登记"
    assert target.revision == 12
    assert target.row_count == 5
    assert target.column_count == 12
    assert target.wiki_title == "登记表"

    # 多个子表时缺少 sheet 参数应报错
    client.add_sheet(
        "sht1",
        "s02",
        title="另一个子表",
        rows=[["域名"], ["example.com"]],
    )
    with pytest.raises(ConfigError, match="多个子表"):
        source.resolve_sheet_target(client, url="https://sample.feishu.cn/sheets/sht1")
    target2 = source.resolve_sheet_target(
        client, url="https://sample.feishu.cn/sheets/sht1", sheet_id="s02"
    )
    assert target2.sheet_id == "s02"
    target3 = source.resolve_sheet_target(
        client, url="https://sample.feishu.cn/sheets/sht1", sheet_name="另一个子表"
    )
    assert target3.sheet_id == "s02"

    client.set_wiki_node("node2", obj_token="app1", obj_type="bitable", title="多维表格")
    with pytest.raises(ConfigError, match="不是电子表格"):
        source.resolve_sheet_target(client, url="https://sample.feishu.cn/wiki/node2")


def test_extract_pending_rows_filters_and_metadata_columns() -> None:
    table_cfg = source.SiteTableConfig()
    extraction = source.extract_pending_rows(
        _rows(), table_config=table_cfg
    )
    assert [item["source_row"] for item in extraction.pending_rows] == [2, 3, 5]
    assert [item["values"]["domain"] for item in extraction.pending_rows] == [
        "https://www.Example.com/path",
        "example.org",
        "example.info",
    ]
    assert extraction.pending_rows[1]["raw_status"] == "待部署"
    assert extraction.pending_rows[1]["values"]["template"] == "2.uk"
    assert extraction.pending_rows[1]["values"]["remove_mall"] == "1"
    assert extraction.canonical_fields == [
        "domain",
        "registrar",
        "user",
        "template",
        "title",
        "remove_mall",
        "server",
        "reverse_server",
    ]
    assert extraction.ignored_columns == ["备注"]


def test_extract_pending_rows_missing_columns() -> None:
    rows = [["域名", "服务器"], ["example.com", "server1"]]
    with pytest.raises(ConfigError, match="缺少部署状态列"):
        source.extract_pending_rows(rows, table_config=source.SiteTableConfig())
    rows = [
        ["域名", "服务器", "部署状态"],
        ["example.com", "server1", "待部署"],
    ]
    with pytest.raises(ConfigError, match="缺少部署结果列"):
        source.extract_pending_rows(rows, table_config=source.SiteTableConfig())
    with pytest.raises(ConfigError, match="缺少部署时间列"):
        source.extract_pending_rows(
            rows,
            table_config=source.SiteTableConfig(),
            result_column="",
        )
    ok = source.extract_pending_rows(
        rows,
        table_config=source.SiteTableConfig(),
        result_column="",
        time_column="",
    )
    assert len(ok.pending_rows) == 1


def test_flatten_cell_variants() -> None:
    assert source.flatten_cell(None) == ""
    assert source.flatten_cell(1) == "1"
    assert source.flatten_cell(True) == "TRUE"
    url_cell = [{"type": "url", "text": "example.com", "link": "https://example.com"}]
    assert source.flatten_cell(url_cell) == "example.com"
    assert source.flatten_cell({"text": "名称"}) == "名称"
    assert source.flatten_cell({"name": "名称"}) == "名称"


def test_pull_dry_run_does_not_create_files(tmp_path: Path) -> None:
    client = _setup_client()
    server_cfg = _server_config(tmp_path)
    output_dir = tmp_path / "round"
    outcome = source.pull_sheet(
        client,
        url="https://sample.feishu.cn/wiki/node1?sheet=s01",
        server_config=server_cfg,
        output_dir=output_dir,
        dry_run=True,
    )
    assert outcome.dry_run is True
    assert outcome.pending_count == 3
    assert outcome.domains == ["example.com", "example.org", "example.info"]
    assert outcome.server_groups == [
        {"server": "server1", "rows": 2},
        {"server": "server2", "rows": 1},
    ]
    assert outcome.manifest_path is None
    assert not output_dir.exists()
    assert outcome.warnings
    assert "备注" in outcome.warnings[0]


def test_pull_writes_multi_server_snapshots_and_manifest(tmp_path: Path) -> None:
    client = _setup_client()
    server_cfg = _server_config(tmp_path)
    output_dir = tmp_path / "round"
    outcome = source.pull_sheet(
        client,
        url="https://sample.feishu.cn/wiki/node1?sheet=s01",
        server_config=server_cfg,
        output_dir=output_dir,
    )
    assert outcome.pending_count == 3
    assert outcome.manifest is not None
    assert outcome.manifest_path == output_dir / "manifest.json"
    assert outcome.manifest["source"]["revision"] == 12
    assert outcome.manifest["source"]["sheet_id"] == "s01"
    assert outcome.manifest["source"]["writeback_columns"] == {
        "status": "部署状态",
        "result": "部署结果",
        "time": "部署时间",
    }
    snapshots = outcome.manifest["snapshots"]
    assert [(item["server"], item["file"], item["rows"]) for item in snapshots] == [
        ("server1", "table-server1.csv", 2),
        ("server2", "table-server2.csv", 1),
    ]
    for item in snapshots:
        assert (output_dir / item["file"]).exists()
    rows = outcome.manifest["rows"]
    assert [(item["source_row"], item["domain"], item["server"], item["snapshot_file"], item["snapshot_row"]) for item in rows] == [
        (2, "example.com", "server1", "table-server1.csv", 1),
        (3, "example.org", "server2", "table-server2.csv", 1),
        (5, "example.info", "server1", "table-server1.csv", 2),
    ]
    assert outcome.manifest["ledger_path"].endswith("sht1-s01.deploy-ledger.json")

    # 快照为规范英文列且只包含建站相关列；原始表未被修改
    with (output_dir / "table-server1.csv").open(
        "r", newline="", encoding="utf-8-sig"
    ) as handle:
        reader = list(csv.reader(handle))
    assert reader[0] == [
        "domain",
        "registrar",
        "user",
        "template",
        "title",
        "remove_mall",
        "server",
        "reverse_server",
    ]
    assert reader[1][0] == "https://www.Example.com/path"
    assert reader[2][0] == "example.info"
    assert client.rows_by_token["sht1"]["s01"][1][8] == "待部署"


def test_pull_single_server_uses_table_csv(tmp_path: Path) -> None:
    rows = [
        HEADER,
        ["example.com", "飞船", "张三", "1.fr", "", 0, "server1", "", "待部署", "", "", ""],
    ]
    client = _setup_client(rows)
    outcome = source.pull_sheet(
        client,
        url="https://sample.feishu.cn/sheets/sht1?sheet=s01",
        server_config=_server_config(tmp_path),
        output_dir=tmp_path / "round",
    )
    assert outcome.manifest["snapshots"][0]["file"] == "table.csv"
    assert (tmp_path / "round" / "table.csv").exists()


def test_pull_zero_pending_rows(tmp_path: Path) -> None:
    rows = [
        HEADER,
        ["example.com", "飞船", "张三", "1.fr", "", 0, "server1", "", "已部署", "", "", ""],
    ]
    client = _setup_client(rows)
    outcome = source.pull_sheet(
        client,
        url="https://sample.feishu.cn/sheets/sht1?sheet=s01",
        server_config=_server_config(tmp_path),
        output_dir=tmp_path / "round",
    )
    assert outcome.pending_count == 0
    assert outcome.manifest is None
    assert not (tmp_path / "round").exists()


def test_pull_revision_change_aborts(tmp_path: Path) -> None:
    client = _setup_client()
    client.revision_stack["sht1"] = [12, 13]
    with pytest.raises(ConfigError, match="版本发生变化"):
        source.pull_sheet(
            client,
            url="https://sample.feishu.cn/sheets/sht1?sheet=s01",
            server_config=_server_config(tmp_path),
            output_dir=tmp_path / "round",
        )
    assert not (tmp_path / "round").exists()


def test_pull_validation_error_maps_to_source_row(tmp_path: Path) -> None:
    rows = [
        HEADER,
        ["example.com", "飞船", "张三", "1.fr", "", 0, "server1", "", "待部署", "", "", ""],
        ["", "飞船", "李四", "1.fr", "", 0, "server1", "", "待部署", "", "", ""],
    ]
    client = _setup_client(rows)
    with pytest.raises(ConfigError) as exc_info:
        source.pull_sheet(
            client,
            url="https://sample.feishu.cn/sheets/sht1?sheet=s01",
            server_config=_server_config(tmp_path),
            output_dir=tmp_path / "round",
        )
    message = str(exc_info.value)
    assert "第 3 行（源表行号）" in message
    assert "domain 为空" in message
    assert not (tmp_path / "round").exists()


def test_pull_duplicate_domain_reports_source_row(tmp_path: Path) -> None:
    rows = [
        HEADER,
        ["example.com", "飞船", "张三", "1.fr", "", 0, "server1", "", "待部署", "", "", ""],
        ["example.com", "飞船", "李四", "1.fr", "", 0, "server1", "", "待部署", "", "", ""],
    ]
    client = _setup_client(rows)
    with pytest.raises(ConfigError, match="第 3 行（源表行号）"):
        source.pull_sheet(
            client,
            url="https://sample.feishu.cn/sheets/sht1?sheet=s01",
            server_config=_server_config(tmp_path),
            output_dir=tmp_path / "round",
        )


def test_pull_rejects_unknown_server_and_non_empty_output_dir(tmp_path: Path) -> None:
    rows = [
        HEADER,
        ["example.com", "飞船", "张三", "1.fr", "", 0, "unknown", "", "待部署", "", "", ""],
    ]
    client = _setup_client(rows)
    with pytest.raises(ConfigError, match="服务器"):
        source.pull_sheet(
            client,
            url="https://sample.feishu.cn/sheets/sht1?sheet=s01",
            server_config=_server_config(tmp_path),
            output_dir=tmp_path / "round",
        )
    rows = [
        HEADER,
        ["example.com", "飞船", "张三", "1.fr", "", 0, "server1", "unknown-reverse", "待部署", "", "", ""],
    ]
    client = _setup_client(rows)
    with pytest.raises(ConfigError, match="反代"):
        source.pull_sheet(
            client,
            url="https://sample.feishu.cn/sheets/sht1?sheet=s01",
            server_config=_server_config(tmp_path),
            output_dir=tmp_path / "round-bad-reverse",
        )
    rows = [
        HEADER,
        ["example.com", "飞船", "张三", "1.fr", "", 0, "server1", "", "待部署", "", "", ""],
    ]
    client = _setup_client(rows)
    output_dir = tmp_path / "existing"
    output_dir.mkdir()
    (output_dir / "keep.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(ConfigError, match="非空"):
        source.pull_sheet(
            client,
            url="https://sample.feishu.cn/sheets/sht1?sheet=s01",
            server_config=_server_config(tmp_path),
            output_dir=output_dir,
        )


def test_pull_wiki_node_enot_sheet_error(tmp_path: Path) -> None:
    client = FakeFeishuClient()
    client.set_wiki_node("node3", obj_token="app1", obj_type="bitable")
    with pytest.raises(ConfigError, match="不是电子表格"):
        source.pull_sheet(
            client,
            url="https://sample.feishu.cn/wiki/node3",
            server_config=_server_config(tmp_path),
        )
    assert isinstance(FeishuError("x"), Exception)
