from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import wp_site_table
from wp_site_deploy import config, site_table, stage_cli, tables
from wp_site_deploy.cli import build_options, build_parser, main
from wp_site_deploy.errors import ConfigError, StageError
from wp_site_deploy.logging_utils import StageLogger
from wp_site_deploy.models import DomainRow, ReverseTarget, ZoneState
from wp_site_deploy.pipeline import Deployment
from wp_site_deploy.stage_cli import _resolve_reverse_plan
from wp_site_deploy.stages import cloudflare, routes
from wp_site_deploy.stages.routes import RoutesConfig


def _logger(stage: str) -> StageLogger:
    logger = logging.getLogger("wp_site_deploy.tests.reverse")
    logger.addHandler(logging.NullHandler())
    return StageLogger(logger, stage)


def _server_config() -> dict[str, Any]:
    return {
        "servers": {
            "server2": {
                "ip": "192.0.2.20",
                "ip_reverse": "198.51.100.30",
                "ssh": {"user": "root", "port": "22"},
            },
            "server5": {"ip": "192.0.2.50"},
            "proxyA": {"ip": "203.0.113.50"},
            "other": {"ip": "203.0.113.70"},
        },
        "vps": {
            "vps_set": {
                "vps1": {
                    "ips": ["198.51.100.30"],
                    "ssh": {"user": "ops", "port": "2222"},
                    "nginx": {"prefix": "/etc/nginx"},
                },
                "vps2": {
                    "ips": ["203.0.113.40"],
                    "ssh": {"user": "root", "port": "22"},
                    "nginx": {"prefix": "/etc/nginx2"},
                },
                "proxyVps": {
                    "ips": ["203.0.113.50"],
                    "ssh": {"user": "root", "port": "22"},
                    "nginx": {"prefix": "/etc/nginx3"},
                },
                "multi": {
                    "ips": ["203.0.113.60", "203.0.113.61"],
                    "nginx": {"prefix": "/etc/nginx"},
                },
                "empty": {
                    "ips": [],
                    "nginx": {"prefix": "/etc/nginx"},
                },
            }
        },
    }


def _write_mixed_table(tmp_path: Path) -> tuple[Path, Path]:
    table = tmp_path / "table.tsv"
    table.write_text(
        "域名\t服务器\t反代服务器\n"
        "a.example.com\t192.0.2.20\t\n"
        "b.example.com\t192.0.2.20\tserver2\n"
        "c.example.com\t192.0.2.20\tvps2\n",
        encoding="utf-8",
    )
    server_config = tmp_path / "server_config.json"
    server_config.write_text(
        json.dumps(_server_config(), ensure_ascii=False), encoding="utf-8"
    )
    return table, server_config


def test_resolve_reverse_targets_mixed_rows_and_groups() -> None:
    cfg = _server_config()
    rows = [
        DomainRow(domain="a.example.com", server="server2", has_server_column=True),
        DomainRow(
            domain="b.example.com",
            server="server2",
            has_server_column=True,
            reverse_server="server2",
        ),
        DomainRow(
            domain="c.example.com",
            server="server2",
            has_server_column=True,
            reverse_server="192.0.2.20",
        ),
        DomainRow(
            domain="d.example.com",
            server="server2",
            has_server_column=True,
            reverse_server="vps2",
        ),
        DomainRow(
            domain="e.example.com",
            server="server2",
            has_server_column=True,
            reverse_server="203.0.113.40",
        ),
        DomainRow(
            domain="f.example.com",
            server="server2",
            has_server_column=True,
            reverse_server="proxyA",
        ),
    ]
    server = config.resolve_site_server(rows, cfg)
    targets = config.resolve_reverse_targets(rows, server, cfg)

    assert [target.ip for target in targets] == [
        "198.51.100.30",
        "192.0.2.20",
        "203.0.113.40",
        "203.0.113.50",
    ]
    assert [row.domain for row in targets[0].rows] == ["a.example.com"]
    assert targets[0].is_direct is False
    assert targets[0].vps is not None and targets[0].vps.name == "vps1"
    assert targets[1].is_direct is True
    assert targets[1].vps is None
    assert [row.domain for row in targets[1].rows] == [
        "b.example.com",
        "c.example.com",
    ]
    assert [row.domain for row in targets[2].rows] == [
        "d.example.com",
        "e.example.com",
    ]
    assert targets[2].vps is not None and targets[2].vps.name == "vps2"
    assert targets[3].vps is not None and targets[3].vps.name == "proxyVps"
    assert [row.reverse_ip for row in rows] == [
        "198.51.100.30",
        "192.0.2.20",
        "192.0.2.20",
        "203.0.113.40",
        "203.0.113.40",
        "203.0.113.50",
    ]
    summary = config.format_reverse_targets(targets)
    assert "基础方案(反代=后端 192.0.2.20)=2行" in summary
    assert "反代 vps1(198.51.100.30)=1行" in summary


def test_resolve_reverse_targets_for_mixed_backend_servers() -> None:
    cfg = _server_config()
    rows = [
        DomainRow(domain="a.example.com", server="server2", has_server_column=True),
        DomainRow(domain="b.example.com", server="server5", has_server_column=True),
        DomainRow(
            domain="c.example.com",
            server="server5",
            has_server_column=True,
            reverse_server="vps2",
        ),
        DomainRow(
            domain="d.example.com",
            server="server2",
            has_server_column=True,
            reverse_server="server2",
        ),
    ]
    groups = config.resolve_server_groups(rows, cfg)
    assert [group.server.name for group in groups] == ["server2", "server5"]
    assert [row.ip for row in rows] == [
        "192.0.2.20",
        "192.0.2.50",
        "192.0.2.50",
        "192.0.2.20",
    ]
    targets = config.resolve_reverse_targets_for_groups(rows, groups, cfg)
    assert [target.ip for target in targets] == [
        "198.51.100.30",
        "192.0.2.50",
        "203.0.113.40",
        "192.0.2.20",
    ]
    assert [target.is_direct for target in targets] == [
        False,
        True,
        False,
        True,
    ]
    assert [row.domain for row in targets[0].rows] == ["a.example.com"]
    assert [row.domain for row in targets[1].rows] == ["b.example.com"]
    assert [row.domain for row in targets[2].rows] == ["c.example.com"]
    assert [row.domain for row in targets[3].rows] == ["d.example.com"]
    assert [row.reverse_ip for row in rows] == [
        "198.51.100.30",
        "192.0.2.50",
        "203.0.113.40",
        "192.0.2.20",
    ]


def test_routes_mixed_backend_servers_use_each_row_ip(tmp_path: Path) -> None:
    cfg = _server_config()
    rows = [
        DomainRow(
            domain="a.example.com",
            server="server2",
            has_server_column=True,
            reverse_server="vps2",
        ),
        DomainRow(
            domain="b.example.com",
            server="server5",
            has_server_column=True,
            reverse_server="vps2",
        ),
    ]
    groups = config.resolve_server_groups(rows, cfg)
    targets = config.resolve_reverse_targets_for_groups(rows, groups, cfg)
    base = tmp_path / "routes.map.conf"
    route_config = RoutesConfig(
        map_path=base,
        scheme="http",
        reverse_mode="tenants",
        admin_id="admin1",
    )
    maps = routes.write_local_maps(
        targets=targets, config=route_config, logger=_logger("ROUTES")
    )
    assert len(maps) == 1
    assert maps[0].path == base
    assert base.read_text(encoding="utf-8") == (
        ".a.example.com http://192.0.2.20;\n"
        ".b.example.com http://192.0.2.50;\n"
    )


def test_resolve_reverse_targets_server_without_ip_reverse_defaults_direct() -> None:
    cfg = _server_config()
    rows = [
        DomainRow(domain="a.example.com", server="server5", has_server_column=True),
    ]
    server = config.resolve_site_server(rows, cfg)
    targets = config.resolve_reverse_targets(rows, server, cfg)
    assert len(targets) == 1
    assert targets[0].ip == "192.0.2.50"
    assert targets[0].is_direct is True
    assert targets[0].vps is None


@pytest.mark.parametrize(
    ("reverse_value", "message"),
    [
        ("unknown-target", "无法匹配"),
        ("203.0.113.99", "vps.vps_set"),
        ("other", "vps.vps_set"),
        ("multi", "多个 IP"),
        ("empty", "未配置 ips"),
    ],
)
def test_resolve_reverse_targets_rejects_invalid_explicit_value(
    reverse_value: str, message: str
) -> None:
    cfg = _server_config()
    rows = [
        DomainRow(
            domain="a.example.com",
            server="server2",
            has_server_column=True,
            reverse_server=reverse_value,
        )
    ]
    server = config.resolve_site_server(rows, cfg)
    with pytest.raises(ConfigError, match=message):
        config.resolve_reverse_targets(rows, server, cfg)


def test_validate_reverse_record_types_supports_mixed_families() -> None:
    v4 = ReverseTarget(ip="192.0.2.20", is_direct=True)
    v6 = ReverseTarget(ip="2001:db8::1")
    config.validate_reverse_record_types([v4, v6], "auto")
    with pytest.raises(ConfigError, match="--record-type A 不能用于 IPv6"):
        config.validate_reverse_record_types([v4, v6], "A")
    with pytest.raises(ConfigError, match="--record-type AAAA 不能用于 IPv4"):
        config.validate_reverse_record_types([v4], "AAAA")
    with pytest.raises(ConfigError, match="反代 IP 不是合法 IP"):
        config.validate_reverse_record_types([ReverseTarget(ip="not-an-ip")], "auto")


def test_site_table_reverse_server_column_parse_export_and_alias(
    tmp_path: Path,
) -> None:
    table = tmp_path / "table.tsv"
    table.write_text(
        "域名\t服务器\t反代服务器\n"
        "example.com\t192.0.2.20\tvps3\n"
        "example.org\t192.0.2.20\t\n"
        "example.net\t192.0.2.20\t[2001:db8::1]\n",
        encoding="utf-8",
    )
    rows, warnings = tables.parse_domain_table(table)
    assert warnings == []
    assert [row.reverse_server for row in rows] == [
        "vps3",
        "",
        "2001:db8::1",
    ]
    assert all(row.has_reverse_server_column for row in rows)
    records = site_table.export_rows(rows)
    assert [record["reverse_server"] for record in records] == [
        "vps3",
        "",
        "2001:db8::1",
    ]

    alias_table = tmp_path / "alias.tsv"
    alias_table.write_text(
        "域名\t服务器\t反向代理服务器\n"
        "example.com\t192.0.2.20\tserver2\n",
        encoding="utf-8",
    )
    alias_rows, _ = tables.parse_domain_table(alias_table)
    assert alias_rows[0].reverse_server == "server2"

    bad_table = tmp_path / "bad.tsv"
    bad_table.write_text(
        "域名\t服务器\t反代服务器\n"
        "example.com\t192.0.2.20\tnot an ip!\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="反代服务器取值"):
        tables.parse_domain_table(bad_table)


def test_routes_write_local_maps_groups_skip_direct_and_derive_paths(
    tmp_path: Path,
) -> None:
    cfg = _server_config()
    rows = [
        DomainRow(domain="a.example.com", server="server2", has_server_column=True),
        DomainRow(
            domain="b.example.com",
            server="server2",
            has_server_column=True,
            reverse_server="server2",
        ),
        DomainRow(
            domain="c.example.com",
            server="server2",
            has_server_column=True,
            reverse_server="vps2",
        ),
    ]
    server = config.resolve_site_server(rows, cfg)
    targets = config.resolve_reverse_targets(rows, server, cfg)
    base = tmp_path / "routes.map.conf"
    route_config = RoutesConfig(
        map_path=base,
        scheme="auto",
        reverse_mode="tenants",
        admin_id="admin1",
    )
    maps = routes.write_local_maps(
        targets=targets, config=route_config, logger=_logger("ROUTES")
    )
    assert len(maps) == 2
    assert not base.exists()
    by_ip = {item.target.ip: item for item in maps}
    vps1_path = tmp_path / "routes.map.198.51.100.30.conf"
    vps2_path = tmp_path / "routes.map.203.0.113.40.conf"
    assert by_ip["198.51.100.30"].path == vps1_path
    assert by_ip["203.0.113.40"].path == vps2_path
    vps1_content = vps1_path.read_text(encoding="utf-8")
    vps2_content = vps2_path.read_text(encoding="utf-8")
    assert vps1_content == ".a.example.com 192.0.2.20;\n"
    assert vps2_content == ".c.example.com 192.0.2.20;\n"
    assert "b.example.com" not in vps1_content + vps2_content


def test_routes_single_independent_target_keeps_base_path_and_all_direct_skips(
    tmp_path: Path,
) -> None:
    cfg = _server_config()
    rows = [
        DomainRow(domain="a.example.com", server="server2", has_server_column=True),
        DomainRow(
            domain="b.example.com",
            server="server2",
            has_server_column=True,
            reverse_server="server2",
        ),
    ]
    server = config.resolve_site_server(rows, cfg)
    targets = config.resolve_reverse_targets(rows, server, cfg)
    base = tmp_path / "routes.map.conf"
    route_config = RoutesConfig(
        map_path=base,
        scheme="http",
        reverse_mode="tenants",
        admin_id="admin1",
    )
    maps = routes.write_local_maps(
        targets=targets, config=route_config, logger=_logger("ROUTES")
    )
    assert len(maps) == 1
    assert maps[0].path == base
    assert base.read_text(encoding="utf-8") == ".a.example.com http://192.0.2.20;\n"

    all_direct_base = tmp_path / "direct-map.conf"
    direct_rows = [
        DomainRow(
            domain="c.example.com",
            server="server2",
            has_server_column=True,
            reverse_server="server2",
        )
    ]
    direct_server = config.resolve_site_server(direct_rows, cfg)
    direct_targets = config.resolve_reverse_targets(direct_rows, direct_server, cfg)
    direct_config = RoutesConfig(
        map_path=all_direct_base,
        scheme="auto",
        reverse_mode="tenants",
        admin_id="admin1",
    )
    assert (
        routes.write_local_maps(
            targets=direct_targets, config=direct_config, logger=_logger("ROUTES")
        )
        == []
    )
    assert not all_direct_base.exists()


def test_routes_ipv6_map_path_is_sanitized(tmp_path: Path) -> None:
    base = tmp_path / "routes.map.conf"
    target = ReverseTarget(ip="2001:db8::1")
    assert routes.route_map_path(base, target, multiple=True) == (
        tmp_path / "routes.map.2001-db8--1.conf"
    )
    assert routes.route_map_path(base, target, multiple=False) == base


def test_routes_validate_targets_requires_prefix_and_admin() -> None:
    target = ReverseTarget(ip="203.0.113.40")
    config_ok = RoutesConfig(
        map_path=Path("routes.map.conf"),
        scheme="auto",
        reverse_mode="tenants",
        admin_id="admin1",
        reverse_nginx_conf_dir="/etc/nginx",
    )
    routes.validate_route_targets(targets=[target], config=config_ok)
    config_missing_prefix = RoutesConfig(
        map_path=Path("routes.map.conf"),
        scheme="auto",
        reverse_mode="tenants",
        admin_id="admin1",
    )
    with pytest.raises(ConfigError, match="nginx.prefix"):
        routes.validate_route_targets(targets=[target], config=config_missing_prefix)
    config_missing_admin = RoutesConfig(
        map_path=Path("routes.map.conf"),
        scheme="auto",
        reverse_mode="tenants",
        reverse_nginx_conf_dir="/etc/nginx",
    )
    with pytest.raises(ConfigError, match="管理员 ID"):
        routes.validate_route_targets(targets=[target], config=config_missing_admin)


class _FakeDnsUpdater:
    def __init__(self) -> None:
        self.dns_calls: list[tuple[str, str, str, str]] = []

    def ensure_dns_record(
        self,
        zone_id: str,
        zone_name: str,
        record_name: str,
        record_type: str,
        content: str,
        **_: Any,
    ) -> tuple[str, str]:
        self.dns_calls.append((zone_name, record_name, record_type, content))
        return "ok", ""


def _cf_config(**overrides: Any) -> cloudflare.CloudflareConfig:
    values: dict[str, Any] = {
        "config_path": Path("cf_config.csv"),
        "account_selector": "account1",
        "workers": 1,
        "rate_interval": 0.0,
    }
    values.update(overrides)
    return cloudflare.CloudflareConfig(**values)


def test_cloudflare_apply_uses_per_row_target_ips_and_record_types() -> None:
    updater = _FakeDnsUpdater()
    states = [
        ZoneState(
            domain="v4.example.com",
            zone_id="id-v4",
            zone_action="reused",
            nameservers=("ns1.example.net", "ns2.example.net"),
        ),
        ZoneState(
            domain="v6.example.com",
            zone_id="id-v6",
            zone_action="reused",
            nameservers=("ns1.example.net", "ns2.example.net"),
        ),
    ]
    context = cloudflare.CloudflareContext(
        updater=updater, account={"name": "account1"}, states=states
    )
    cloudflare.apply(
        context,
        reverse_ips={
            "v4.example.com": "198.51.100.30",
            "v6.example.com": "2001:db8::1",
        },
        config=_cf_config(),
        logger=_logger("CF"),
    )
    v4_calls = [call for call in updater.dns_calls if call[0] == "v4.example.com"]
    v6_calls = [call for call in updater.dns_calls if call[0] == "v6.example.com"]
    assert [call[1] for call in v4_calls] == ["@", "www"]
    assert all(call[2] == "A" and call[3] == "198.51.100.30" for call in v4_calls)
    assert [call[1] for call in v6_calls] == ["@", "www"]
    assert all(call[2] == "AAAA" and call[3] == "2001:db8::1" for call in v6_calls)

    with pytest.raises(StageError, match="缺少反代目标 IP"):
        cloudflare.apply(
            context,
            reverse_ips={"v4.example.com": "198.51.100.30"},
            config=_cf_config(),
            logger=_logger("CF"),
        )


def test_cloudflare_provision_uses_per_row_target_ips(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[tuple[str, list[tuple[str, str, str]]]] = []

    class FakeCloudflareModule:
        class ZoneProvisionOptions:
            def __init__(self, **kwargs: Any) -> None:
                self.records = kwargs["records"]

        @staticmethod
        def load_cf_globals(path: str) -> dict[str, Any]:
            return {}

        @staticmethod
        def provision_zone(
            updater: Any,
            zone_id: str,
            zone_name: str,
            domain: str,
            options: Any,
        ) -> dict[str, str]:
            created.append(
                (
                    domain,
                    [
                        (record["name"], record["type"], record["content"])
                        for record in options.records
                    ],
                )
            )
            return {
                "activation": "skipped",
                "record_status": "ok",
                "email_status": "skipped",
                "ssl_status": "skipped",
                "security_status": "skipped",
                "error": "",
            }

    monkeypatch.setattr(cloudflare.deps, "cloudflare", lambda: FakeCloudflareModule)
    states = [
        ZoneState(domain="v4.example.com", zone_id="id-v4"),
        ZoneState(domain="v6.example.com", zone_id="id-v6"),
    ]
    cloudflare.provision_with_updater(
        updater=object(),
        states=states,
        config=_cf_config(),
        reverse_ips={
            "v4.example.com": "198.51.100.30",
            "v6.example.com": "2001:db8::1",
        },
        logger=_logger("PROVISION"),
    )
    by_domain = dict(created)
    assert by_domain["v4.example.com"] == [
        ("@", "A", "198.51.100.30"),
        ("www", "A", "198.51.100.30"),
    ]
    assert by_domain["v6.example.com"] == [
        ("@", "AAAA", "2001:db8::1"),
        ("www", "AAAA", "2001:db8::1"),
    ]


def test_local_debug_mixed_reverse_targets_generates_grouped_maps(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    table, server_config = _write_mixed_table(tmp_path)
    routes_map = tmp_path / "routes.map.conf"
    exit_code = main(
        [
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--routes-map",
            str(routes_map),
            "--ns-table",
            str(tmp_path / "ns.csv"),
            "--reverse-mode",
            "tenants",
            "--admin-id",
            "admin1",
            "--local-debug",
            "--no-result-csv",
        ]
    )
    captured = capsys.readouterr()
    assert exit_code == 0
    assert not routes_map.exists()
    vps1_map = tmp_path / "routes.map.198.51.100.30.conf"
    vps2_map = tmp_path / "routes.map.203.0.113.40.conf"
    assert vps1_map.read_text(encoding="utf-8") == ".a.example.com 192.0.2.20;\n"
    assert vps2_map.read_text(encoding="utf-8") == ".c.example.com 192.0.2.20;\n"
    assert "反代目标：" in captured.out
    assert "基础方案(反代=后端 192.0.2.20)=1行" in captured.out
    assert "反代 vps1(198.51.100.30)=1行" in captured.out
    assert "反代 vps2(203.0.113.40)=1行" in captured.out
    assert "LocalDebug" in captured.out


def test_local_debug_all_direct_needs_no_routes_or_vps_set(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    table = tmp_path / "direct.tsv"
    table.write_text(
        "域名\t服务器\t反代服务器\n"
        "a.example.com\t192.0.2.50\t\n"
        "b.example.com\t192.0.2.50\tserver5\n",
        encoding="utf-8",
    )
    server_config = tmp_path / "server_config.json"
    server_config.write_text(
        json.dumps(
            {"servers": {"server5": {"ip": "192.0.2.50"}}}, ensure_ascii=False
        ),
        encoding="utf-8",
    )
    routes_map = tmp_path / "routes.map.conf"
    exit_code = main(
        [
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--routes-map",
            str(routes_map),
            "--ns-table",
            str(tmp_path / "ns.csv"),
            "--local-debug",
            "--no-result-csv",
        ]
    )
    captured = capsys.readouterr()
    assert exit_code == 0
    assert not routes_map.exists()
    assert "无需生成" in captured.out
    assert "基础方案(反代=后端 192.0.2.50)=2行" in captured.out
    assert "vps.vps_set" not in captured.out


def test_validate_full_run_routes_rules_follow_mixed_targets(
    tmp_path: Path,
) -> None:
    table, server_config = _write_mixed_table(tmp_path)
    logger = logging.getLogger("wp_site_deploy.tests.reverse.validate")
    logger.addHandler(logging.NullHandler())
    parser = build_parser()

    direct_table = tmp_path / "direct.tsv"
    direct_table.write_text(
        "域名\t服务器\t反代服务器\n"
        "a.example.com\t192.0.2.50\t\n",
        encoding="utf-8",
    )
    direct_config = tmp_path / "direct_server_config.json"
    direct_config.write_text(
        json.dumps({"servers": {"server5": {"ip": "192.0.2.50"}}}),
        encoding="utf-8",
    )
    direct_args = parser.parse_args(
        [
            "--table",
            str(direct_table),
            "--server-config",
            str(direct_config),
            "--skip-cf",
            "--skip-bt",
            "--skip-nginx",
            "--skip-ns",
            "--skip-provision",
            "--skip-activation",
            "--no-result-csv",
        ]
    )
    direct_deployment = Deployment(build_options(direct_args), logger)
    direct_deployment._load_local()
    direct_deployment._validate_full_run()

    mixed_args = parser.parse_args(
        [
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--admin-id",
            "",
            "--skip-cf",
            "--skip-bt",
            "--skip-nginx",
            "--skip-ns",
            "--skip-provision",
            "--skip-activation",
            "--no-result-csv",
        ]
    )
    mixed_deployment = Deployment(build_options(mixed_args), logger)
    mixed_deployment._load_local()
    with pytest.raises(ConfigError, match="管理员 ID"):
        mixed_deployment._validate_full_run()

    mixed_args = parser.parse_args(
        [
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--admin-id",
            "admin1",
            "--skip-cf",
            "--skip-bt",
            "--skip-nginx",
            "--skip-ns",
            "--skip-provision",
            "--skip-activation",
            "--no-result-csv",
        ]
    )
    mixed_deployment = Deployment(build_options(mixed_args), logger)
    mixed_deployment._load_local()
    mixed_deployment._validate_full_run()


def test_stage_resolve_reverse_plan_and_reverse_ip_checks(tmp_path: Path) -> None:
    table, server_config = _write_mixed_table(tmp_path)
    parser = stage_cli.build_parser()
    rows, _ = tables.parse_domain_table(table)
    args = parser.parse_args(
        [
            "cf-zone-dns",
            "--table",
            str(table),
            "--server-config",
            str(server_config),
        ]
    )
    server, targets = _resolve_reverse_plan(args, rows)
    assert server.name == "server2"
    assert [target.ip for target in targets] == [
        "198.51.100.30",
        "192.0.2.20",
        "203.0.113.40",
    ]
    assert [row.reverse_ip for row in rows] == [
        "198.51.100.30",
        "192.0.2.20",
        "203.0.113.40",
    ]

    mixed_with_reverse_ip = parser.parse_args(
        [
            "cf-zone-dns",
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--reverse-ip",
            "198.51.100.30",
        ]
    )
    rows, _ = tables.parse_domain_table(table)
    with pytest.raises(ConfigError, match="多个反代目标"):
        _resolve_reverse_plan(mixed_with_reverse_ip, rows)

    single_table = tmp_path / "single.tsv"
    single_table.write_text(
        "域名\t服务器\n"
        "a.example.com\t192.0.2.20\n",
        encoding="utf-8",
    )
    single_rows, _ = tables.parse_domain_table(single_table)
    matching = parser.parse_args(
        [
            "cf-zone-dns",
            "--table",
            str(single_table),
            "--server-config",
            str(server_config),
            "--reverse-ip",
            "198.51.100.30",
        ]
    )
    server, targets = _resolve_reverse_plan(matching, single_rows)
    assert server.name == "server2"
    assert [target.ip for target in targets] == ["198.51.100.30"]

    single_rows, _ = tables.parse_domain_table(single_table)
    mismatched = parser.parse_args(
        [
            "cf-zone-dns",
            "--table",
            str(single_table),
            "--server-config",
            str(server_config),
            "--reverse-ip",
            "203.0.113.40",
        ]
    )
    with pytest.raises(ConfigError, match="不一致"):
        _resolve_reverse_plan(mismatched, single_rows)


def test_stage_cf_zone_dns_passes_per_row_reverse_ips(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    table, server_config = _write_mixed_table(tmp_path)
    args = stage_cli.build_parser().parse_args(
        [
            "cf-zone-dns",
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--ns-table",
            str(tmp_path / "ns.csv"),
            "--no-result-csv",
        ]
    )
    captured: dict[str, Any] = {}

    def fake_prepare(rows: Any, cfg: Any, stop: Any, log: Any) -> Any:
        return SimpleNamespace(
            states=[
                ZoneState(domain=row.domain, zone_id=f"id-{row.domain}")
                for row in rows
            ],
            updater=object(),
            updaters={},
        )

    def fake_apply(
        context: Any,
        *,
        reverse_ips: Any,
        config: Any,
        logger: Any,
        on_done: Any = None,
    ) -> None:
        captured["reverse_ips"] = reverse_ips

    monkeypatch.setattr(stage_cli, "_cf_config_from_args", lambda args: object())
    monkeypatch.setattr(stage_cli.cloudflare, "prepare", fake_prepare)
    monkeypatch.setattr(stage_cli.cloudflare, "apply", fake_apply)
    monkeypatch.setattr(
        stage_cli.tables, "write_nameservers_csv", lambda path, states: (0, [])
    )
    exit_code = stage_cli._run_cf_zone_dns(
        args, logging.getLogger("wp_site_deploy.tests.reverse.stage")
    )
    assert exit_code == 0
    assert captured["reverse_ips"] == {
        "a.example.com": "198.51.100.30",
        "b.example.com": "192.0.2.20",
        "c.example.com": "203.0.113.40",
    }


def test_table_cli_validate_and_export_reverse_server_column(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    table, server_config = _write_mixed_table(tmp_path)
    code = wp_site_table.main(
        [
            "validate",
            "--table",
            str(table),
            "--server-config",
            str(server_config),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "反代目标：" in captured.out
    assert "基础方案(反代=后端 192.0.2.20)=1行" in captured.out
    assert "反代 vps1(198.51.100.30)=1行" in captured.out
    assert "反代 vps2(203.0.113.40)=1行" in captured.out

    output = tmp_path / "export.json"
    export_code = wp_site_table.main(
        [
            "export",
            "--table",
            str(table),
            "--format",
            "json",
            "--output",
            str(output),
        ]
    )
    assert export_code == 0
    records = json.loads(output.read_text(encoding="utf-8"))
    assert [record["reverse_server"] for record in records] == [
        "",
        "server2",
        "vps2",
    ]

    bad_table = tmp_path / "bad.tsv"
    bad_table.write_text(
        "域名\t服务器\t反代服务器\n"
        "a.example.com\t192.0.2.20\tmissing-target\n",
        encoding="utf-8",
    )
    bad_code = wp_site_table.main(
        [
            "validate",
            "--table",
            str(bad_table),
            "--server-config",
            str(server_config),
        ]
    )
    bad_captured = capsys.readouterr()
    assert bad_code == 1
    assert "反代服务器" in bad_captured.err
