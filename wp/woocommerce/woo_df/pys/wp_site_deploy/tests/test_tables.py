from __future__ import annotations

import csv
from pathlib import Path

import pytest

from wp_site_deploy.errors import ConfigError
from wp_site_deploy.models import DomainRow, ZoneState
from wp_site_deploy.tables import (
    build_routes_map_lines,
    manual_ns_todo_path,
    normalize_domain_full,
    parse_domain_table,
    read_nameservers_csv,
    write_legacy_site_table,
    write_manual_ns_todo,
    write_nameservers_csv,
    write_result_csv,
)


def test_parse_domain_table_unified_csv(tmp_path: Path) -> None:
    table = tmp_path / "sites.csv"
    table.write_text(
        "域名,注册商,数据采集员,模板,网站标题,限制品类等级,服务器\n"
        "https://www.Example.co.uk/path,飞船,张三,7.es,,0,192.0.2.20\n"
        "*.example.org,ultahost,李四,2.us,Demo,1,192.0.2.20\n",
        encoding="utf-8-sig",
    )
    rows, warnings = parse_domain_table(table)
    assert warnings == []
    assert [row.domain for row in rows] == ["example.co.uk", "example.org"]
    assert rows[0].user == "张三"
    assert rows[0].template == "7.es"
    assert rows[0].ip == "192.0.2.20"
    assert rows[0].registrar == "spaceship"
    assert rows[1].title == "Demo"
    assert rows[1].remove_mall is True


def test_parse_domain_table_optional_cf_account_column(tmp_path: Path) -> None:
    table = tmp_path / "sites.csv"
    table.write_text(
        "域名,注册商,CF账号,数据采集员,模板,网站标题,限制品类等级,服务器\n"
        "example.com,飞船,account2,张三,7.es,,0,192.0.2.20\n"
        "example.org,ultahost,,李四,2.us,,0,192.0.2.20\n",
        encoding="utf-8",
    )
    rows, warnings = parse_domain_table(table)
    assert warnings == []
    assert rows[0].cf_account == "account2"
    assert rows[1].cf_account == ""
    assert rows[0].registrar == "spaceship"
    assert rows[1].domain == "example.org"

    alias_table = tmp_path / "alias.tsv"
    alias_table.write_text(
        "域名\tcf_account\t服务器\n"
        "example.net\tAccount2\t192.0.2.20\n",
        encoding="utf-8",
    )
    alias_rows, _ = parse_domain_table(alias_table)
    assert alias_rows[0].cf_account == "Account2"


@pytest.mark.parametrize(
    ("filename", "content"),
    [
        (
            "table-old.conf",
            (
                "https://www.Example.com/path\t张三\t7.es\t4(192.0.2.10)\n"
                "example.org 李四 2.us\n"
            ),
        ),
        (
            "table-old.txt",
            "example.com\t张三\t7.es\t192.0.2.10\n",
        ),
    ],
)
def test_parse_domain_table_rejects_headerless_legacy_formats(
    tmp_path: Path, filename: str, content: str
) -> None:
    table = tmp_path / filename
    table.write_text(content, encoding="utf-8")
    with pytest.raises(ConfigError, match="旧格式建站表"):
        parse_domain_table(table)


def test_parse_domain_table_accepts_english_headers_with_extra_columns(
    tmp_path: Path,
) -> None:
    table = tmp_path / "legacy.csv"
    table.write_text(
        "domain,notes,backend_ip,user,template\n"
        "example.com,主站,A(192.0.2.10),张三,7.es\n",
        encoding="utf-8",
    )
    rows, warnings = parse_domain_table(table)
    assert rows[0].domain == "example.com"
    assert rows[0].user == "张三"
    assert rows[0].template == "7.es"
    assert rows[0].server == "192.0.2.10"
    assert rows[0].ip == "192.0.2.10"
    assert warnings and "notes" in warnings[0]


def test_parse_domain_table_empty_csv(tmp_path: Path) -> None:
    table = tmp_path / "empty.csv"
    table.write_text("", encoding="utf-8")
    with pytest.raises(ConfigError, match="缺少表头"):
        parse_domain_table(table)


def test_parse_domain_table_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="不存在"):
        parse_domain_table(tmp_path / "missing.csv")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://www.Example.co.uk/path", "example.co.uk"),
        ("https://sub.example.org/path", "sub.example.org"),
        ("*.example.net", "example.net"),
        ("example.com.", "example.com"),
        ("example.com:8080", "example.com"),
        ("example.com,备注", "example.com"),
        ("192.0.2.10", ""),
        ("not-a-domain", ""),
    ],
)
def test_normalize_domain_full(raw: str, expected: str) -> None:
    assert normalize_domain_full(raw) == expected


def test_write_legacy_site_table(tmp_path: Path) -> None:
    rows = [
        DomainRow(domain="example.com", user="张三"),
        DomainRow(domain="example.org", user="李四", ip="192.0.2.10"),
    ]
    output = write_legacy_site_table(tmp_path / "site_table.conf", rows)
    assert output.read_text(encoding="utf-8") == "example.com\nexample.org\n"


def test_build_routes_map_lines() -> None:
    rows = [
        DomainRow(domain="example.com", ip="192.0.2.10"),
        DomainRow(domain="example.org", ip=""),
    ]
    lines, fallback, missing = build_routes_map_lines(
        rows, reverse_ip="198.51.100.20", scheme="auto", reverse_mode="tenants"
    )
    assert lines == [
        ".example.com 192.0.2.10;",
        ".example.org 198.51.100.20;",
    ]
    assert fallback == 1
    assert missing == 0

    base_lines, _, _ = build_routes_map_lines(
        rows, reverse_ip="198.51.100.20", scheme="auto", reverse_mode="base"
    )
    assert base_lines[0] == ".example.com http://192.0.2.10;"

    https_lines, _, _ = build_routes_map_lines(
        rows, reverse_ip="198.51.100.20", scheme="https", reverse_mode="tenants"
    )
    assert https_lines[0] == ".example.com https://192.0.2.10;"


def test_read_nameservers_csv_accepts_result_columns_and_warns_incomplete(
    tmp_path: Path,
) -> None:
    source = tmp_path / "result.csv"
    source.write_text(
        "domain,nameserver1,nameserver2,ns_action\n"
        "Example.COM,NS1.Example.NET.,ns2.example.net,manual\n"
        "incomplete.com,ns1.example.net,,manual\n",
        encoding="utf-8-sig",
    )
    states, warnings = read_nameservers_csv(source)
    assert [(state.domain, state.nameservers) for state in states] == [
        ("example.com", ("ns1.example.net", "ns2.example.net"))
    ]
    assert warnings and "NS 不完整" in warnings[0]


def test_read_nameservers_csv_rejects_duplicate_and_missing_columns(
    tmp_path: Path,
) -> None:
    duplicate = tmp_path / "dup.csv"
    duplicate.write_text(
        "domain,nameserver1,nameserver2\n"
        "example.com,ns1.example.net,ns2.example.net\n"
        "example.com,ns1.example.net,ns2.example.net\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="重复"):
        read_nameservers_csv(duplicate)

    missing = tmp_path / "missing.csv"
    missing.write_text(
        "domain,nameserver1\nexample.com,ns1.example.net\n", encoding="utf-8"
    )
    with pytest.raises(ConfigError, match="缺少必需列"):
        read_nameservers_csv(missing)


def test_read_nameservers_csv_gbk_utf16_and_invalid_encoding(tmp_path: Path) -> None:
    gbk = tmp_path / "ns_gbk.csv"
    gbk.write_bytes(
        (
            "domain,user,nameserver1,nameserver2\n"
            "example.com,张三,ns1.example.net,ns2.example.net\n"
        ).encode("gbk")
    )
    states, warnings = read_nameservers_csv(gbk)
    assert states[0].user == "张三"
    assert warnings and "GB18030" in warnings[0] and "GB2312" in warnings[0]

    utf16 = tmp_path / "ns_utf16.csv"
    utf16.write_bytes(
        (
            "domain,nameserver1,nameserver2\n"
            "example.org,ns1.example.net,ns2.example.net\n"
        ).encode("utf-16")
    )
    states, warnings = read_nameservers_csv(utf16)
    assert states[0].domain == "example.org"
    assert warnings and "UTF-16" in warnings[0]

    invalid = tmp_path / "ns_invalid.csv"
    invalid.write_bytes(b"\xff\xff\xff")
    with pytest.raises(ConfigError, match="编码无法识别"):
        read_nameservers_csv(invalid)


def test_write_nameservers_csv(tmp_path: Path) -> None:
    states = [
        ZoneState(
            domain="example.com", nameservers=("ns1.example.net", "ns2.example.net")
        ),
        ZoneState(domain="example.org"),
    ]
    output = tmp_path / "ns.csv"
    count, missing = write_nameservers_csv(output, states)
    assert count == 1
    assert missing == ["example.org"]
    with output.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert rows == [
        {
            "domain": "example.com",
            "nameserver1": "ns1.example.net",
            "nameserver2": "ns2.example.net",
        }
    ]


def test_write_nameservers_csv_merges_existing_rows(tmp_path: Path) -> None:
    output = tmp_path / "ns.csv"
    output.write_text(
        "domain,nameserver1,nameserver2\n"
        "old.example.com,old-ns1.example.net,old-ns2.example.net\n"
        "updated.example.com,old-ns1.example.net,old-ns2.example.net\n",
        encoding="utf-8-sig",
    )
    states = [
        ZoneState(
            domain="updated.example.com",
            nameservers=("new-ns1.example.net", "new-ns2.example.net"),
        ),
        ZoneState(
            domain="new.example.com",
            nameservers=("new-ns1.example.net", "new-ns2.example.net"),
        ),
    ]
    count, missing = write_nameservers_csv(output, states)
    assert count == 3
    assert missing == []
    with output.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert rows == [
        {
            "domain": "old.example.com",
            "nameserver1": "old-ns1.example.net",
            "nameserver2": "old-ns2.example.net",
        },
        {
            "domain": "updated.example.com",
            "nameserver1": "new-ns1.example.net",
            "nameserver2": "new-ns2.example.net",
        },
        {
            "domain": "new.example.com",
            "nameserver1": "new-ns1.example.net",
            "nameserver2": "new-ns2.example.net",
        },
    ]


def test_write_nameservers_csv_can_overwrite_existing_rows(tmp_path: Path) -> None:
    output = tmp_path / "ns.csv"
    output.write_text(
        "domain,nameserver1,nameserver2\n"
        "old.example.com,old-ns1.example.net,old-ns2.example.net\n",
        encoding="utf-8-sig",
    )
    states = [
        ZoneState(
            domain="new.example.com",
            nameservers=("new-ns1.example.net", "new-ns2.example.net"),
        )
    ]
    count, missing = write_nameservers_csv(
        output, states, merge_existing=False
    )
    assert count == 1
    assert missing == []
    with output.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert [row["domain"] for row in rows] == ["new.example.com"]


def test_read_nameservers_csv_ignores_extra_and_blank_columns_in_any_order(
    tmp_path: Path,
) -> None:
    source = tmp_path / "result.csv"
    source.write_text(
        ",ns_action,nameserver2,extra,domain,nameserver1\n"
        ",manual,ns2.example.net,foo,example.com,ns1.example.net\n",
        encoding="utf-8-sig",
    )
    states, warnings = read_nameservers_csv(source)
    assert warnings == []
    assert states[0].domain == "example.com"
    assert states[0].nameservers == ("ns1.example.net", "ns2.example.net")


def test_read_nameservers_csv_preserves_result_registrar_and_user(
    tmp_path: Path,
) -> None:
    source = tmp_path / "result.csv"
    source.write_text(
        "domain,user,registrar,ns_action,nameserver1,nameserver2\n"
        "example.com,张三,westcn,manual,ns1.example.net,ns2.example.net\n",
        encoding="utf-8-sig",
    )
    states, warnings = read_nameservers_csv(source)
    assert warnings == []
    assert states[0].user == "张三"
    assert states[0].registrar_hint == "westcn"
    assert states[0].nameservers == ("ns1.example.net", "ns2.example.net")


def test_write_result_csv(tmp_path: Path) -> None:
    state = ZoneState(
        domain="example.com",
        user="张三",
        server="server2",
        registrar_hint="spaceship",
        cf_account="account2",
    )
    state.zone_action = "created"
    state.dns_status = "@:added;www:added"
    state.ns_action = "updated"
    state.ns_provider = "spaceship:account1"
    state.add_error("bt: boom")
    output = write_result_csv(tmp_path / "result.csv", [state])
    with output.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert rows[0]["domain"] == "example.com"
    assert rows[0]["registrar"] == "spaceship"
    assert rows[0]["cf_account"] == "account2"
    assert rows[0]["zone_action"] == "created"
    assert rows[0]["ns_action"] == "updated"
    assert rows[0]["ns_provider"] == "spaceship:account1"
    assert rows[0]["ns_manual_reason"] == ""
    assert "bt: boom" in rows[0]["errors"]
    assert rows[0]["server"] == "server2"


def test_write_manual_ns_todo_only_includes_manual_rows(tmp_path: Path) -> None:
    manual = ZoneState(
        domain="west.example",
        user="张三",
        registrar_hint="westcn",
        nameservers=("ns1.example.net", "ns2.example.net"),
    )
    manual.ns_action = "manual"
    manual.ns_manual_reason = "registrar-not-integrated"
    updated = ZoneState(
        domain="ok.example",
        user="李四",
        registrar_hint="spaceship",
        nameservers=("ns1.example.net", "ns2.example.net"),
    )
    updated.ns_action = "updated"
    result_csv = tmp_path / "result.csv"
    output, count = write_manual_ns_todo(result_csv, [manual, updated])
    assert output == manual_ns_todo_path(result_csv)
    assert output.name == "result-manual-ns.csv"
    assert count == 1
    with output.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 1
    row = rows[0]
    assert row["domain"] == "west.example"
    assert row["nameserver1"] == "ns1.example.net"
    assert row["nameserver2"] == "ns2.example.net"
    assert row["registrar"] == "westcn"
    assert row["registrar_name"] == "西部数码"
    assert row["user"] == "张三"
    assert row["ns_manual_reason"] == "registrar-not-integrated"
    assert "注册商未接入 API 适配器" in row["ns_manual_reason_text"]
    assert "--trigger-check" in row["next_step"]
