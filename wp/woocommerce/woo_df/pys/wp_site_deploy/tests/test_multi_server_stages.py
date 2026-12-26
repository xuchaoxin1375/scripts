from __future__ import annotations

import csv
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import wp_site_table
from wp_site_deploy import stage_cli
from wp_site_deploy.models import ZoneState
from wp_site_deploy.stages import bt, nginx, routes


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def _write_config(tmp_path: Path) -> tuple[Path, Path, Path]:
    table = tmp_path / "sites.csv"
    table.write_text(
        "domain,user,server,reverse_server\n"
        "a.example.com,张三,192.0.2.20,\n"
        "b.example.com,张三,server5,\n",
        encoding="utf-8",
    )
    server_config = tmp_path / "server_config.json"
    server_config.write_text(
        json.dumps(
            {
                "servers": {
                    "server2": {
                        "ip": "192.0.2.20",
                        "ip_reverse": "198.51.100.30",
                        "bt": {
                            "bt_panel": "http://192.0.2.20:8888",
                            "bt_key": "key2",
                        },
                    },
                    "server5": {
                        "ip": "192.0.2.50",
                        "bt": {
                            "bt_panel": "http://192.0.2.50:8888",
                            "bt_key": "key5",
                        },
                    },
                },
                "vps": {
                    "vps_set": {
                        "vps2": {
                            "ips": ["203.0.113.40"],
                            "ssh": {"user": "root", "port": 22},
                            "nginx": {"prefix": "/etc/nginx2"},
                        }
                    }
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    team_json = tmp_path / "team.json"
    team_json.write_text(json.dumps({"张三": "zs"}, ensure_ascii=False), encoding="utf-8")
    return table, server_config, team_json


def test_bt_stage_multi_server_groups_clients_and_result_servers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    table, server_config, team_json = _write_config(tmp_path)
    client_servers: list[str] = []
    create_calls: list[tuple[str, list[str]]] = []

    def fake_make_client(config: bt.BtConfig) -> Any:
        client_servers.append(config.server.name)
        return SimpleNamespace(check_connection=lambda: None)

    def fake_create_sites(
        *,
        client: Any,
        states: list[ZoneState],
        config: bt.BtConfig,
        logger: Any,
        on_done: Any = None,
    ) -> None:
        create_calls.append(
            (config.server.name, [state.domain for state in states])
        )
        for state in states:
            state.bt_status = "created"

    monkeypatch.setattr(bt, "make_client", fake_make_client)
    monkeypatch.setattr(bt, "create_sites", fake_create_sites)
    result_csv = tmp_path / "bt-result.csv"
    code = stage_cli.main(
        [
            "bt",
            "--no-defaults",
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--team-json",
            str(team_json),
            "--no-deploy-ledger",
            "--result-csv",
            str(result_csv),
        ]
    )
    assert code == 0
    assert client_servers == ["server2", "server5"]
    assert create_calls == [
        ("server2", ["a.example.com"]),
        ("server5", ["b.example.com"]),
    ]
    rows = _read_csv(result_csv)
    assert [(row["domain"], row["server"], row["bt_status"]) for row in rows] == [
        ("a.example.com", "server2", "created"),
        ("b.example.com", "server5", "created"),
    ]

    # 显式 --server 作为筛选器，仅处理该服务器的行
    client_servers.clear()
    create_calls.clear()
    filtered_csv = tmp_path / "bt-filtered.csv"
    code = stage_cli.main(
        [
            "bt",
            "--no-defaults",
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--team-json",
            str(team_json),
            "--server",
            "server5",
            "--no-deploy-ledger",
            "--result-csv",
            str(filtered_csv),
        ]
    )
    assert code == 0
    assert client_servers == ["server5"]
    assert create_calls == [("server5", ["b.example.com"])]
    filtered_rows = _read_csv(filtered_csv)
    assert [(row["domain"], row["server"]) for row in filtered_rows] == [
        ("b.example.com", "server5")
    ]


def test_bt_stage_multi_server_preflight_failure_isolated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    table, server_config, team_json = _write_config(tmp_path)
    create_calls: list[str] = []

    def fake_make_client(config: bt.BtConfig) -> Any:
        if config.server.name == "server5":
            raise RuntimeError("panel unreachable")
        return SimpleNamespace(check_connection=lambda: None)

    def fake_create_sites(
        *,
        client: Any,
        states: list[ZoneState],
        config: bt.BtConfig,
        logger: Any,
        on_done: Any = None,
    ) -> None:
        create_calls.append(config.server.name)
        for state in states:
            state.bt_status = "created"

    monkeypatch.setattr(bt, "make_client", fake_make_client)
    monkeypatch.setattr(bt, "create_sites", fake_create_sites)
    result_csv = tmp_path / "bt-failed.csv"
    code = stage_cli.main(
        [
            "bt",
            "--no-defaults",
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--team-json",
            str(team_json),
            "--no-deploy-ledger",
            "--result-csv",
            str(result_csv),
        ]
    )
    assert code == 1
    assert create_calls == ["server2"]
    rows = {row["domain"]: row for row in _read_csv(result_csv)}
    assert rows["a.example.com"]["server"] == "server2"
    assert rows["a.example.com"]["bt_status"] == "created"
    assert rows["b.example.com"]["server"] == "server5"
    assert rows["b.example.com"]["bt_status"] == "error"
    assert "panel unreachable" in rows["b.example.com"]["errors"]


def test_nginx_stage_multi_server_uploads_per_group_and_keeps_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    table, server_config, _team_json = _write_config(tmp_path)
    calls: list[tuple[str, str]] = []

    def fake_update(
        *, local_table: Path, config: nginx.NginxConfig, logger: Any
    ) -> None:
        calls.append(
            (config.server.name, Path(local_table).read_text(encoding="utf-8"))
        )

    monkeypatch.setattr(nginx, "update_nginx_vhosts", fake_update)
    result_csv = tmp_path / "nginx-result.csv"
    code = stage_cli.main(
        [
            "nginx",
            "--no-defaults",
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--no-deploy-ledger",
            "--result-csv",
            str(result_csv),
        ]
    )
    assert code == 0
    assert calls == [
        ("server2", "a.example.com\n"),
        ("server5", "b.example.com\n"),
    ]
    rows = _read_csv(result_csv)
    assert [(row["domain"], row["server"]) for row in rows] == [
        ("a.example.com", "server2"),
        ("b.example.com", "server5"),
    ]


def test_nginx_stage_multi_server_failure_isolated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    table, server_config, _team_json = _write_config(tmp_path)
    called: list[str] = []

    def fake_update(
        *, local_table: Path, config: nginx.NginxConfig, logger: Any
    ) -> None:
        called.append(config.server.name)
        if config.server.name == "server5":
            raise RuntimeError("nginx reload failed")

    monkeypatch.setattr(nginx, "update_nginx_vhosts", fake_update)
    result_csv = tmp_path / "nginx-failed.csv"
    code = stage_cli.main(
        [
            "nginx",
            "--no-defaults",
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--no-deploy-ledger",
            "--result-csv",
            str(result_csv),
        ]
    )
    assert code == 1
    assert called == ["server2", "server5"]
    rows = {row["domain"]: row for row in _read_csv(result_csv)}
    assert rows["a.example.com"]["errors"] == ""
    assert "nginx reload failed" in rows["b.example.com"]["errors"]


def test_routes_stage_multi_server_uses_each_row_backend_ip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    table = tmp_path / "sites.csv"
    table.write_text(
        "domain,user,server,reverse_server\n"
        "a.example.com,张三,192.0.2.20,vps2\n"
        "b.example.com,张三,server5,vps2\n",
        encoding="utf-8",
    )
    server_config = tmp_path / "server_config.json"
    server_config.write_text(
        json.dumps(
            {
                "servers": {
                    "server2": {"ip": "192.0.2.20"},
                    "server5": {"ip": "192.0.2.50"},
                },
                "vps": {
                    "vps_set": {
                        "vps2": {
                            "ips": ["203.0.113.40"],
                            "ssh": {"user": "root", "port": 22},
                            "nginx": {"prefix": "/etc/nginx2"},
                        }
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    captured: list[Any] = []

    def fake_push_maps(
        *,
        local_maps: list[Any],
        config: routes.RoutesConfig,
        logger: Any,
        on_done: Any = None,
    ) -> None:
        captured.extend(local_maps)

    monkeypatch.setattr(routes, "push_maps", fake_push_maps)
    routes_map = tmp_path / "routes.map.conf"
    code = stage_cli.main(
        [
            "routes",
            "--no-defaults",
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--routes-map",
            str(routes_map),
            "--scheme",
            "http",
            "--reverse-mode",
            "tenants",
            "--admin-id",
            "admin1",
            "--no-deploy-ledger",
            "--no-result-csv",
        ]
    )
    assert code == 0
    assert len(captured) == 1
    assert routes_map.read_text(encoding="utf-8") == (
        ".a.example.com http://192.0.2.20;\n"
        ".b.example.com http://192.0.2.50;\n"
    )


def test_cf_zone_dns_multi_server_uses_per_row_reverse_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    table, server_config, _team = _write_config(tmp_path)
    # 添加 vps 配置，让 server2 的默认反代目标可解析
    data = json.loads(server_config.read_text(encoding="utf-8"))
    data["vps"]["vps_set"]["vps1"] = {
        "ips": ["198.51.100.30"],
        "ssh": {"user": "root", "port": 22},
        "nginx": {"prefix": "/etc/nginx"},
    }
    server_config.write_text(json.dumps(data), encoding="utf-8")
    captured: dict[str, Any] = {}

    def fake_prepare(rows: Any, cfg: Any, stop: Any, log: Any) -> Any:
        captured["rows"] = rows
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
        captured["states"] = context.states

    monkeypatch.setattr(stage_cli, "_cf_config_from_args", lambda args: object())
    monkeypatch.setattr(stage_cli.cloudflare, "prepare", fake_prepare)
    monkeypatch.setattr(stage_cli.cloudflare, "apply", fake_apply)
    monkeypatch.setattr(
        stage_cli.tables, "write_nameservers_csv", lambda path, states: (0, [])
    )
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
    exit_code = stage_cli._run_cf_zone_dns(
        args, logging.getLogger("wp_site_deploy.tests.multi.cf")
    )
    assert exit_code == 0
    assert captured["reverse_ips"] == {
        "a.example.com": "198.51.100.30",
        "b.example.com": "192.0.2.50",
    }
    assert {row.domain: row.ip for row in captured["rows"]} == {
        "a.example.com": "192.0.2.20",
        "b.example.com": "192.0.2.50",
    }
    assert {state.domain: state.server for state in captured["states"]} == {
        "a.example.com": "server2",
        "b.example.com": "server5",
    }


def test_cf_provision_multi_server_uses_per_row_reverse_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    table, server_config, _team = _write_config(tmp_path)
    captured: dict[str, Any] = {}

    def fake_prepare(rows: Any, cfg: Any, stop: Any, log: Any) -> Any:
        captured["rows"] = rows
        return SimpleNamespace(
            states=[
                ZoneState(domain=row.domain, zone_id=f"id-{row.domain}")
                for row in rows
            ],
            updater=object(),
            updaters={},
            accounts={},
        )

    def fake_provision(**kwargs: Any) -> None:
        captured["reverse_ips"] = kwargs["reverse_ips"]
        captured["states"] = kwargs["states"]

    monkeypatch.setattr(
        stage_cli, "_cf_config_from_args", lambda args: object()
    )
    monkeypatch.setattr(
        stage_cli.cloudflare,
        "resolve_provision_settings",
        lambda cfg: SimpleNamespace(
            ssl_mode="",
            forward_email_for=lambda account: "",
            email_prefixes_for=lambda value, explicit=False: "",
            security=False,
            optimize=True,
        ),
    )
    monkeypatch.setattr(
        stage_cli.cloudflare, "missing_provision_settings", lambda cfg: []
    )
    monkeypatch.setattr(stage_cli.cloudflare, "prepare", fake_prepare)
    monkeypatch.setattr(
        stage_cli.cloudflare, "provision_with_updater", fake_provision
    )
    args = stage_cli.build_parser().parse_args(
        [
            "cf-provision",
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--no-deploy-ledger",
            "--no-result-csv",
        ]
    )
    exit_code = stage_cli._run_cf_provision(
        args, logging.getLogger("wp_site_deploy.tests.multi.provision")
    )
    assert exit_code == 0
    assert captured["reverse_ips"] == {
        "a.example.com": "198.51.100.30",
        "b.example.com": "192.0.2.50",
    }
    assert {state.domain: state.server for state in captured["states"]} == {
        "a.example.com": "server2",
        "b.example.com": "server5",
    }


def test_table_validate_accepts_multi_server_table(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    table, server_config, _team = _write_config(tmp_path)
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
    assert "服务器分组：2 台" in captured.out
    assert "服务器：server2" in captured.out
    assert "服务器：server5" in captured.out
    assert "校验通过" in captured.out
