from __future__ import annotations

import csv
from pathlib import Path

import pytest

from wp_site_deploy.errors import ConfigError
from wp_site_deploy.models import DomainRow, ZoneState
from wp_site_deploy.tables import (
    build_routes_map_lines,
    extract_ip,
    manual_ns_todo_path,
    normalize_domain,
    normalize_domain_full,
    parse_domain_csv,
    parse_domain_table,
    read_nameservers_csv,
    write_legacy_site_table,
    write_manual_ns_todo,
    write_nameservers_csv,
    write_result_csv,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://www.Example.com/path", "example.com"),
        ("https://sub.example.org", "example.org"),
        ("*.example.net", "example.net"),
        ("http://example.com", "example.com"),
        ("not-a-domain", ""),
    ],
)
def test_normalize_domain(raw: str, expected: str) -> None:
    assert normalize_domain(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("192.0.2.10", "192.0.2.10"),
        ("4(192.0.2.10)", "192.0.2.10"),
        ("A(2001:db8::1)", "2001:db8::1"),
        ("title-only", ""),
    ],
)
def test_extract_ip(raw: str, expected: str) -> None:
    assert extract_ip(raw) == expected


def test_parse_domain_table(tmp_path: Path) -> None:
    table = tmp_path / "table.conf"
    table.write_text(
        "# comment\n"
        "https://www.Example.com/path\t张三\t7.es\t4(192.0.2.10)\n"
        "example.org 李四 2.us\n"
        "example.com 王五 1.fr\n",
        encoding="utf-8",
    )
    rows, warnings = parse_domain_table(table)
    assert [row.domain for row in rows] == ["example.com", "example.org"]
    assert rows[0].user == "张三"
    assert rows[0].ip == "192.0.2.10"
    assert rows[1].ip == ""
    assert warnings and "重复" in warnings[0]


def test_parse_domain_table_empty(tmp_path: Path) -> None:
    table = tmp_path / "empty.conf"
    table.write_text("# only comment\n\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        parse_domain_table(table)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://www.Example.co.uk/path", "example.co.uk"),
        ("https://sub.example.org/path", "sub.example.org"),
        ("*.example.net", "example.net"),
        ("example.com.", "example.com"),
        ("example.com:8080", "example.com"),
        ("192.0.2.10", ""),
        ("not-a-domain", ""),
    ],
)
def test_normalize_domain_full(raw: str, expected: str) -> None:
    assert normalize_domain_full(raw) == expected


def test_parse_domain_csv(tmp_path: Path) -> None:
    table = tmp_path / "sites.csv"
    table.write_text(
        "domain,user,template,backend_ip,notes\n"
        "https://www.Example.co.uk/path,张三,7.es,192.0.2.10,\"主站,备注\"\n"
        "*.example.org,李四,2.us,,\n",
        encoding="utf-8-sig",
    )
    rows, warnings = parse_domain_table(table)
    assert warnings == []
    assert [row.domain for row in rows] == ["example.co.uk", "example.org"]
    assert rows[0].user == "张三"
    assert rows[0].template == "7.es"
    assert rows[0].ip == "192.0.2.10"
    assert rows[1].ip == ""


def test_parse_domain_csv_header_case_and_optional_columns(tmp_path: Path) -> None:
    table = tmp_path / "minimal.csv"
    table.write_text("Domain\nExample.COM\n", encoding="utf-8")
    rows, warnings = parse_domain_csv(table)
    assert warnings == []
    assert [(row.domain, row.user, row.ip) for row in rows] == [
        ("example.com", "", "")
    ]


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("domain,unknown\nexample.com,x\n", "未知列"),
        ("domain,user\n", "解析到任何域名"),
        ("domain\nexample.com\nexample.com\n", "重复"),
        ("domain\nnot-a-domain\n", "无法解析"),
        ("domain,backend_ip\nexample.com,999.1.1.1\n", "backend_ip"),
        ("user\nexample.com\n", "缺少必需列"),
        ("domain,user\nexample.com,a,b\n", "字段数"),
    ],
)
def test_parse_domain_csv_rejects_invalid_rows(
    tmp_path: Path, content: str, message: str
) -> None:
    table = tmp_path / "bad.csv"
    table.write_text(content, encoding="utf-8")
    with pytest.raises(ConfigError, match=message):
        parse_domain_csv(table)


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
    missing.write_text("domain,nameserver1\nexample.com,ns1.example.net\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="缺少必需列"):
        read_nameservers_csv(missing)


def test_write_nameservers_csv(tmp_path: Path) -> None:
    states = [
        ZoneState(domain="example.com", nameservers=("ns1.example.net", "ns2.example.net")),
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


def test_read_nameservers_csv_preserves_result_registrar_and_user(tmp_path: Path) -> None:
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
    state = ZoneState(domain="example.com", user="张三", registrar_hint="spaceship")
    state.zone_action = "created"
    state.dns_status = "@:added;www:added;*:added"
    state.ns_action = "updated"
    state.ns_provider = "spaceship:account1"
    state.add_error("bt: boom")
    output = write_result_csv(tmp_path / "result.csv", [state])
    with output.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert rows[0]["domain"] == "example.com"
    assert rows[0]["registrar"] == "spaceship"
    assert rows[0]["zone_action"] == "created"
    assert rows[0]["ns_action"] == "updated"
    assert rows[0]["ns_provider"] == "spaceship:account1"
    assert rows[0]["ns_manual_reason"] == ""
    assert "bt: boom" in rows[0]["errors"]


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
