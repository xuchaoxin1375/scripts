from __future__ import annotations

import csv
from pathlib import Path

import pytest
from wp_site_deploy.errors import ConfigError
from wp_site_deploy.models import DomainRow, ZoneState
from wp_site_deploy.tables import (
    build_routes_map_lines,
    extract_ip,
    normalize_domain,
    parse_domain_table,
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


def test_write_result_csv(tmp_path: Path) -> None:
    state = ZoneState(domain="example.com", user="张三")
    state.zone_action = "created"
    state.dns_status = "@:added;www:added;*:added"
    state.add_error("bt: boom")
    output = write_result_csv(tmp_path / "result.csv", [state])
    with output.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert rows[0]["domain"] == "example.com"
    assert rows[0]["zone_action"] == "created"
    assert "bt: boom" in rows[0]["errors"]
