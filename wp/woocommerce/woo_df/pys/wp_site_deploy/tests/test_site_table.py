from __future__ import annotations

import json
from pathlib import Path

import pytest

from wp_site_deploy import config, tables
from wp_site_deploy.errors import ConfigError
from wp_site_deploy.models import DomainRow
from wp_site_deploy.site_table import load_site_table_config

HEADER_TSV = (
    '域名\t注册商\t数据采集员\t模板\t网站标题\t'
    '"mallpay/xpaid品类\r\n限制移除插件2"\t服务器\r\n'
)


def _write_tsv(path: Path, rows: list[str], *, bom: bool = False) -> Path:
    text = HEADER_TSV + "\r\n".join(rows) + "\r\n"
    path.write_bytes((b"\xef\xbb\xbf" if bom else b"") + text.encode("utf-8"))
    return path


def test_parse_chinese_tsv_with_quoted_newline_header(tmp_path: Path) -> None:
    table = _write_tsv(
        tmp_path / "table.csv",
        [
            "example.com\t飞船\t张三\t1.fr\t\t0\t192.0.2.20",
            "example.org\tultahost\t李四\t2.uk\tSite Title\t1\t192.0.2.20",
            "example.net\t\t王五\tlegacy\t\t\t192.0.2.20",
        ],
        bom=True,
    )
    rows, warnings = tables.parse_domain_table(table)
    assert warnings == []
    assert [row.domain for row in rows] == ["example.com", "example.org", "example.net"]
    assert all(row.unified and row.has_server_column for row in rows)
    assert rows[0].registrar == "spaceship"
    assert rows[0].user == "张三"
    assert rows[0].template == "1.fr"
    assert rows[0].title == "example.com"
    assert rows[0].remove_mall is False
    assert rows[0].server == "192.0.2.20"
    assert rows[0].ip == "192.0.2.20"
    assert rows[1].registrar == "ultahost"
    assert rows[1].title == "Site Title"
    assert rows[1].remove_mall is True
    assert rows[2].registrar == ""
    assert rows[2].remove_mall is False
    assert rows[2].title == "example.net"


def test_parse_unsupported_registrar_aliases_for_manual_flow(tmp_path: Path) -> None:
    table = _write_tsv(
        tmp_path / "table.csv",
        [
            "example.com\t西部数码\t张三\t1.fr\t\t0\t192.0.2.20",
            "example.org\tWix\t李四\t2.uk\t\t1\t192.0.2.20",
            "example.net\ttruehost\t王五\t3.us\t\t0\t192.0.2.20",
        ],
    )
    rows, warnings = tables.parse_domain_table(table)
    assert warnings == []
    assert [row.registrar for row in rows] == ["westcn", "wix", "truehost"]
    assert load_site_table_config().resolve_registrar("西部数码") == "westcn"
    assert load_site_table_config().resolve_registrar("west.cn") == "westcn"


def test_parse_chinese_comma_csv_and_gb18030(tmp_path: Path) -> None:
    csv_table = tmp_path / "table.csv"
    csv_table.write_text(
        '域名,注册商,数据采集员,模板,网站标题,"mallpay/xpaid品类\n限制移除插件2",服务器\n'
        "example.com,飞船,张三,1.fr,,1,192.0.2.20\n",
        encoding="utf-8-sig",
    )
    rows, warnings = tables.parse_domain_table(csv_table)
    assert warnings == []
    assert rows[0].remove_mall is True
    assert rows[0].title == "example.com"

    gbk_table = tmp_path / "gbk.conf"
    gbk_table.write_bytes((HEADER_TSV + "example.com\t飞船\t张三\t1.fr\t\t0\t192.0.2.20\r\n").encode("gb18030"))
    rows, warnings = tables.parse_domain_table(gbk_table)
    assert rows[0].domain == "example.com"
    assert rows[0].registrar == "spaceship"
    assert warnings and "GB18030" in warnings[0]


def test_table_config_adds_column_and_registrar_aliases(tmp_path: Path) -> None:
    cfg = tmp_path / "site_table.json"
    cfg.write_text(
        json.dumps(
            {
                "columns": {"站点地址": "domain", "定制标记": "remove_mall"},
                "registrars": {"我的商": "spaceship"},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    table = tmp_path / "custom.tsv"
    table.write_text(
        "站点地址\t注册商\t数据采集员\t模板\t网站标题\t定制标记\t服务器\n"
        "example.com\t我的商\t张三\t1.fr\t\t1\t192.0.2.20\n",
        encoding="utf-8",
    )
    rows, warnings = tables.parse_domain_table(table, table_config=cfg)
    assert warnings == []
    assert rows[0].registrar == "spaceship"
    assert rows[0].remove_mall is True


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (
            "域名\t未知列\t服务器\nexample.com\tx\t192.0.2.20\n",
            "未知列",
        ),
        (
            "域名\tdomain\t服务器\nexample.com\texample.org\t192.0.2.20\n",
            "重复语义列",
        ),
        ("注册商\t服务器\n飞船\t192.0.2.20\n", "缺少必需列"),
        ("域名\t服务器\nexample.com\t192.0.2.20\nexample.com\t192.0.2.20\n", "重复"),
        ("域名\t服务器\nnot-a-domain\t192.0.2.20\n", "无法解析"),
        ("域名\t限制品类等级\t服务器\nexample.com\t2\t192.0.2.20\n", "限制品类等级"),
        ("域名\t注册商\t服务器\nexample.com\t未知商\t192.0.2.20\n", "注册商无法识别"),
        ("域名\t服务器\nexample.com\tnot an ip!\n", "服务器取值"),
        (
            "域名\t服务器\nexample.com\t192.0.2.20\nexample.org\t192.0.2.21\n",
            "多个取值",
        ),
        ("域名\t服务器\nexample.com\t192.0.2.20\textra\n", "字段数"),
        ("域名\t\t服务器\nexample.com\t\t192.0.2.20\n", "空列名"),
    ],
)
def test_unified_table_rejects_invalid_content(
    tmp_path: Path, content: str, message: str
) -> None:
    table = tmp_path / "bad.tsv"
    table.write_text(content, encoding="utf-8")
    with pytest.raises(ConfigError, match=message):
        tables.parse_domain_table(table)


def test_invalid_table_config_rejected(tmp_path: Path) -> None:
    cfg = tmp_path / "site_table.json"
    cfg.write_text(
        json.dumps({"columns": {"别名": "unknown_field"}}), encoding="utf-8"
    )
    with pytest.raises(ConfigError, match="不合法"):
        load_site_table_config(cfg)

    cfg.write_text(json.dumps({"unknown": {}}), encoding="utf-8")
    with pytest.raises(ConfigError, match="未知字段"):
        load_site_table_config(cfg)


def test_resolve_site_server_from_table() -> None:
    server_config = {
        "servers": {
            "server2": {"ip": "192.0.2.20", "ip_reverse": "198.51.100.30"},
            "legacy": {"ip": "192.0.2.21"},
        }
    }
    rows = [
        DomainRow(domain="example.com", server="192.0.2.20", ip="192.0.2.20", unified=True, has_server_column=True),
        DomainRow(domain="example.org", server="server2", unified=True, has_server_column=True),
    ]
    server = config.resolve_site_server(rows, server_config)
    assert server.name == "server2"
    assert all(row.ip == "192.0.2.20" for row in rows)

    with pytest.raises(ConfigError, match="不一致"):
        config.resolve_site_server(rows, server_config, "legacy")

    legacy_rows = [DomainRow(domain="example.com")]
    with pytest.raises(ConfigError, match="--server"):
        config.resolve_site_server(legacy_rows, server_config)
    assert config.resolve_site_server(legacy_rows, server_config, "server2").name == "server2"

    missing_column = [DomainRow(domain="example.com", unified=True)]
    with pytest.raises(ConfigError, match="缺少服务器列"):
        config.resolve_site_server(missing_column, server_config)

    empty_server = [
        DomainRow(domain="example.com", unified=True, has_server_column=True)
    ]
    with pytest.raises(ConfigError, match="服务器列为空"):
        config.resolve_site_server(empty_server, server_config)

    unknown_ip = [
        DomainRow(
            domain="example.com",
            server="192.0.2.99",
            unified=True,
            has_server_column=True,
        )
    ]
    with pytest.raises(ConfigError, match="未出现在"):
        config.resolve_site_server(unknown_ip, server_config)
