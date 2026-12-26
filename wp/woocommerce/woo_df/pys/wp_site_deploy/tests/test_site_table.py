from __future__ import annotations

import json
from pathlib import Path

import pytest

from wp_site_deploy import config, tables
from wp_site_deploy.errors import ConfigError
from wp_site_deploy.models import DomainRow
from wp_site_deploy.site_table import load_site_table_config

HEADER_TSV = (
    "域名\t注册商\t数据采集员\t模板\t网站标题\t"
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
    assert all(row.has_server_column for row in rows)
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

    gb2312_table = tmp_path / "gb2312.csv"
    gb2312_table.write_bytes(
        (HEADER_TSV + "example.com\t飞船\t张三\t1.fr\t\t0\t192.0.2.20\r\n").encode(
            "gb2312"
        )
    )
    rows, warnings = tables.parse_domain_table(gb2312_table)
    assert rows[0].domain == "example.com"
    assert rows[0].registrar == "spaceship"
    assert rows[0].user == "张三"
    assert warnings and "GB18030" in warnings[0] and "GB2312" in warnings[0]

    english_gbk = tmp_path / "english_gbk.csv"
    english_gbk.write_bytes(
        ("domain,user,server\nexample.com,张三,A(192.0.2.20)\n").encode("gbk")
    )
    rows, warnings = tables.parse_domain_table(english_gbk)
    assert rows[0].user == "张三"
    assert rows[0].server == "192.0.2.20"
    assert warnings and "GB18030" in warnings[0] and "GB2312" in warnings[0]

    utf16_table = tmp_path / "excel_unicode.txt"
    utf16_table.write_bytes(
        ("domain\tuser\tserver\r\nexample.com\t张三\tA(192.0.2.20)\r\n").encode(
            "utf-16"
        )
    )
    rows, warnings = tables.parse_domain_table(utf16_table)
    assert rows[0].user == "张三"
    assert rows[0].server == "192.0.2.20"
    assert warnings and "UTF-16" in warnings[0]

    unknown_encoding = tmp_path / "unknown.csv"
    unknown_encoding.write_bytes(b"\xff\xff\xff")
    with pytest.raises(ConfigError, match="编码无法识别"):
        tables.parse_domain_table(unknown_encoding)


def test_table_config_accepts_gbk_json(tmp_path: Path) -> None:
    cfg = tmp_path / "site_table_gbk.json"
    cfg.write_bytes(
        json.dumps(
            {"columns": {"我的域名": "domain"}}, ensure_ascii=False
        ).encode("gbk")
    )
    table_config = load_site_table_config(cfg)
    assert table_config.resolve_column("我的域名") == "domain"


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


def test_parse_default_english_headers_reordered_and_extra_columns(
    tmp_path: Path,
) -> None:
    table = tmp_path / "sites.csv"
    table.write_text(
        "note,reverse_server,server,remove_mall,title,template,user,cf_account,"
        "registrar,domain,extra\n"
        "ignore me,198.51.100.30,192.0.2.20,1,Demo Title,7.es,张三,account2,"
        "spaceship,https://www.Example.co.uk/path,anything\n",
        encoding="utf-8-sig",
    )
    rows, warnings = tables.parse_domain_table(table)
    assert warnings and "已忽略" in warnings[0]
    assert "note" in warnings[0] and "extra" in warnings[0]
    row = rows[0]
    assert row.domain == "example.co.uk"
    assert row.registrar == "spaceship"
    assert row.cf_account == "account2"
    assert row.user == "张三"
    assert row.template == "7.es"
    assert row.title == "Demo Title"
    assert row.remove_mall is True
    assert row.server == "192.0.2.20"
    assert row.ip == "192.0.2.20"
    assert row.reverse_server == "198.51.100.30"
    assert row.has_reverse_server_column is True


def test_parse_english_header_variants_ignore_case_and_separators(
    tmp_path: Path,
) -> None:
    table = tmp_path / "sites.csv"
    table.write_text(
        "Domain,CF-Account,User,Template,Site Title,RemoveMall,Server IP,Reverse Server\n"
        "example.com,account1,张三,1.fr,Title,0,192.0.2.20,server2\n",
        encoding="utf-8",
    )
    rows, warnings = tables.parse_domain_table(table)
    assert warnings == []
    assert rows[0].cf_account == "account1"
    assert rows[0].title == "Title"
    assert rows[0].remove_mall is False
    assert rows[0].ip == "192.0.2.20"
    assert rows[0].reverse_server == "server2"


def test_parse_blank_header_column_ignored_with_warning(tmp_path: Path) -> None:
    table = tmp_path / "sites.csv"
    table.write_text(
        "domain,,server\n"
        "example.com,junk,192.0.2.20\n"
        "example.org,junk,192.0.2.20\n",
        encoding="utf-8",
    )
    rows, warnings = tables.parse_domain_table(table)
    assert len(rows) == 2
    assert rows[0].server == "192.0.2.20"
    assert warnings and "(空列名)" in warnings[0]


@pytest.mark.parametrize(
    "server_value",
    [
        "192.0.2.20",
        "A(192.0.2.20)",
        "A192.0.2.20",
        "1(192.0.2.20)",
        "Ａ（192.0.2.20）",
        " node-A (192.0.2.20) ",
        "[192.0.2.20]",
    ],
)
def test_server_value_extracts_ip_from_decorations(
    tmp_path: Path, server_value: str
) -> None:
    table = tmp_path / "sites.csv"
    table.write_text(
        "domain,server,reverse_server\n"
        f"example.com,A({server_value}),1(198.51.100.30)\n"
        f"example.org,A{server_value},A198.51.100.30\n",
        encoding="utf-8",
    )
    rows, warnings = tables.parse_domain_table(table)
    assert warnings == []
    assert all(row.server == "192.0.2.20" for row in rows)
    assert all(row.ip == "192.0.2.20" for row in rows)
    assert all(row.reverse_server == "198.51.100.30" for row in rows)


def test_server_value_extracts_decorated_ipv6_and_leaves_server_name(
    tmp_path: Path,
) -> None:
    table = tmp_path / "sites.csv"
    table.write_text(
        "domain,server,reverse_server\n"
        "example.com,A(2001:db8::1),server2\n",
        encoding="utf-8",
    )
    rows, warnings = tables.parse_domain_table(table)
    assert warnings == []
    assert rows[0].server == "2001:db8::1"
    assert rows[0].ip == "2001:db8::1"
    assert rows[0].reverse_server == "server2"


def test_csv_without_recognized_header_columns_reports_clear_error(
    tmp_path: Path,
) -> None:
    table = tmp_path / "bad.csv"
    table.write_text(
        "foo,bar\nexample.com,192.0.2.20\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="没有可识别的列"):
        tables.parse_domain_table(table)


def test_legacy_english_header_csv_is_read_by_unified_mapping(tmp_path: Path) -> None:
    table = tmp_path / "legacy.csv"
    table.write_text(
        "domain,user,template,backend_ip,notes\n"
        "example.com,张三,7.es,192.0.2.10,主站\n",
        encoding="utf-8",
    )
    rows, warnings = tables.parse_domain_table(table)
    assert rows[0].domain == "example.com"
    assert rows[0].user == "张三"
    assert rows[0].template == "7.es"
    assert rows[0].server == "192.0.2.10"
    assert warnings and "notes" in warnings[0]


def test_row_with_trailing_empty_extra_fields_is_tolerated(tmp_path: Path) -> None:
    table = tmp_path / "sites.csv"
    table.write_text(
        "domain,server\n"
        "example.com,192.0.2.20,,\n",
        encoding="utf-8",
    )
    rows, warnings = tables.parse_domain_table(table)
    assert warnings == []
    assert rows[0].server == "192.0.2.20"


@pytest.mark.parametrize(
    ("content", "message"),
    [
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
        ("域名\t服务器\nexample.com\tA(999.1.1.1)\n", "非法 IP"),
        ("域名\t服务器\nexample.com\t1.2.3.4.5\n", "不是合法 IP"),
        (
            "域名\t服务器\nexample.com\tA(192.0.2.20)/192.0.2.21\n",
            "多个 IP",
        ),
        ("域名\t服务器\nexample.com\t192.0.2.20\textra\n", "字段数"),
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
    cfg.write_text(json.dumps({"columns": {"别名": "unknown_field"}}), encoding="utf-8")
    with pytest.raises(ConfigError, match="不合法"):
        load_site_table_config(cfg)

    cfg.write_text(json.dumps({"unknown": {}}), encoding="utf-8")
    with pytest.raises(ConfigError, match="未知字段"):
        load_site_table_config(cfg)

    cfg.write_text(
        json.dumps({"columns": {"反代ip": "reverse_server", "反代IP": "reverse_server"}}),
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="归一化后键重复"):
        load_site_table_config(cfg)

    cfg.write_text(
        json.dumps({"registrars": {"我的商": "spaceship", "我的 商": "spaceship"}}),
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="归一化后别名重复"):
        load_site_table_config(cfg)


def test_table_config_merge_and_override_builtin_alias(tmp_path: Path) -> None:
    cfg = tmp_path / "site_table.json"
    cfg.write_text(
        json.dumps(
            {"columns": {"域名": "title", "site_address": "domain"}},
            ensure_ascii=False,
        ),
        encoding="utf-8-sig",
    )
    table = tmp_path / "table.csv"
    table.write_text(
        "site_address,域名,server\n"
        "example.com,自定义标题,192.0.2.20\n",
        encoding="utf-8",
    )
    rows, warnings = tables.parse_domain_table(table, table_config=cfg)
    assert warnings == []
    assert rows[0].domain == "example.com"
    assert rows[0].title == "自定义标题"
    assert load_site_table_config(cfg).resolve_registrar("飞船") == "spaceship"


def test_parse_multi_server_table_defers_server_resolution(tmp_path: Path) -> None:
    table = tmp_path / "sites.tsv"
    table.write_text(
        "域名\t服务器\t反代服务器\n"
        "a.example.com\t192.0.2.20\t\n"
        "b.example.com\tserver5\tvps2\n"
        "c.example.com\tA(192.0.2.20)\tserver2\n",
        encoding="utf-8",
    )
    rows, warnings = tables.parse_domain_table(table)
    assert warnings == []
    assert [row.domain for row in rows] == [
        "a.example.com",
        "b.example.com",
        "c.example.com",
    ]
    assert [row.server for row in rows] == [
        "192.0.2.20",
        "server5",
        "192.0.2.20",
    ]
    assert rows[0].ip == "192.0.2.20"
    assert rows[1].ip == ""
    assert rows[1].reverse_server == "vps2"
    assert all(row.resolved_server == "" for row in rows)


def _server_config() -> dict:
    return {
        "servers": {
            "server2": {"ip": "192.0.2.20", "ip_reverse": "198.51.100.30"},
            "server5": {"ip": "192.0.2.50"},
            "legacy": {"ip": "192.0.2.21"},
        }
    }


def test_resolve_site_server_from_table() -> None:
    server_config = _server_config()
    rows = [
        DomainRow(
            domain="example.com",
            server="192.0.2.20",
            ip="192.0.2.20",
            has_server_column=True,
        ),
        DomainRow(domain="example.org", server="server2", has_server_column=True),
    ]
    server = config.resolve_site_server(rows, server_config)
    assert server.name == "server2"
    assert all(row.ip == "192.0.2.20" for row in rows)

    with pytest.raises(ConfigError, match="不一致"):
        config.resolve_site_server(rows, server_config, "legacy")

    missing_column = [DomainRow(domain="example.com")]
    with pytest.raises(ConfigError, match="缺少服务器列"):
        config.resolve_site_server(missing_column, server_config)

    empty_server = [DomainRow(domain="example.com", has_server_column=True)]
    with pytest.raises(ConfigError, match="服务器列为空"):
        config.resolve_site_server(empty_server, server_config)

    unknown_ip = [
        DomainRow(
            domain="example.com",
            server="192.0.2.99",
            has_server_column=True,
        )
    ]
    with pytest.raises(ConfigError, match="未出现在"):
        config.resolve_site_server(unknown_ip, server_config)


def test_resolve_server_groups_mixed_servers_and_filter() -> None:
    server_config = _server_config()
    rows = [
        DomainRow(domain="a.example.com", server="192.0.2.20", has_server_column=True),
        DomainRow(domain="b.example.com", server="server5", has_server_column=True),
        DomainRow(domain="c.example.com", server="server2", has_server_column=True),
    ]
    groups = config.resolve_server_groups(rows, server_config)
    assert [group.server.name for group in groups] == ["server2", "server5"]
    assert [row.domain for row in groups[0].rows] == [
        "a.example.com",
        "c.example.com",
    ]
    assert [row.domain for row in groups[1].rows] == ["b.example.com"]
    assert [row.resolved_server for row in rows] == [
        "server2",
        "server5",
        "server2",
    ]
    assert [row.ip for row in rows] == ["192.0.2.20", "192.0.2.50", "192.0.2.20"]

    filtered = config.resolve_server_groups(rows, server_config, "server5")
    assert [group.server.name for group in filtered] == ["server5"]
    assert [row.domain for row in filtered[0].rows] == ["b.example.com"]

    filtered_ip = config.resolve_server_groups(rows, server_config, "192.0.2.20")
    assert [group.server.name for group in filtered_ip] == ["server2"]

    with pytest.raises(ConfigError, match="不一致"):
        config.resolve_server_groups(rows, server_config, "legacy")

    single_rows = [
        DomainRow(domain="a.example.com", server="server2", has_server_column=True),
    ]
    with pytest.raises(ConfigError, match="不一致"):
        config.resolve_server_groups(single_rows, server_config, "legacy")

    missing_column = [DomainRow(domain="example.com")]
    with pytest.raises(ConfigError, match="缺少服务器列"):
        config.resolve_server_groups(missing_column, server_config)

    empty_server = [DomainRow(domain="example.com", has_server_column=True)]
    with pytest.raises(ConfigError, match="服务器列为空"):
        config.resolve_server_groups(empty_server, server_config)

    unknown_ip = [
        DomainRow(
            domain="example.com",
            server="192.0.2.99",
            has_server_column=True,
        )
    ]
    with pytest.raises(ConfigError, match="未出现在"):
        config.resolve_server_groups(unknown_ip, server_config)
