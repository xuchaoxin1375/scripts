from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from wp_site_deploy import tables
from wp_site_deploy.cli import build_options, build_parser, main
from wp_site_deploy.errors import ConfigError
from wp_site_deploy.models import ServerInfo
from wp_site_deploy.pipeline import Deployment
from wp_site_deploy.stages.routes import remote_routes_path


def _prepare_inputs(tmp_path: Path) -> tuple[Path, Path]:
    table = tmp_path / "table.csv"
    table.write_text(
        "域名\t注册商\t数据采集员\t模板\t网站标题\t限制品类等级\t服务器\r\n"
        "example.com\t飞船\t张三\t7.es\t\t0\t192.0.2.20\r\n"
        "example.org\tultahost\t李四\t2.us\t\t0\t192.0.2.20\r\n",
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
                        "ssh": {"user": "root", "port": "22"},
                    }
                },
                "vps": {
                    "vps_set": {
                        "vps1": {
                            "ips": ["198.51.100.30"],
                            "ssh": {"user": "root", "port": "22"},
                            "nginx": {"prefix": "/etc/nginx"},
                        }
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    return table, server_config


def test_remote_routes_path() -> None:
    assert (
        remote_routes_path(
            reverse_mode="base", nginx_prefix="/etc/nginx", admin_id=""
        )
        == "/etc/nginx/gateway/maps/routes.map.conf"
    )
    assert (
        remote_routes_path(
            reverse_mode="tenants", nginx_prefix="/etc/nginx", admin_id="admin1"
        )
        == "/etc/nginx/tenants/admin1/routes.map"
    )
    with pytest.raises(ConfigError):
        remote_routes_path(reverse_mode="tenants", nginx_prefix="/etc/nginx", admin_id="")


def test_one_by_one_forces_workers(tmp_path: Path) -> None:
    table, server_config = _prepare_inputs(tmp_path)
    parser = build_parser()
    args = parser.parse_args(
        [
            "--server",
            "server2",
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--local-debug",
            "--one-by-one",
            "--workers",
            "5",
        ]
    )
    options = build_options(args)
    assert options.workers == 1
    assert options.cf_workers == 1
    assert options.ss_workers == 1
    assert options.bt_workers == 1
    assert options.activation_workers == 1
    assert options.include_wildcard is False


def test_include_wildcard_is_opt_in(tmp_path: Path) -> None:
    table, server_config = _prepare_inputs(tmp_path)
    args = build_parser().parse_args(
        [
            "--server",
            "server2",
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--local-debug",
            "--include-wildcard",
        ]
    )
    assert build_options(args).include_wildcard is True


def test_local_debug_main(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    table, server_config = _prepare_inputs(tmp_path)
    routes_map = tmp_path / "routes.map.conf"
    exit_code = main(
        [
            "--server",
            "server2",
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
    assert routes_map.exists()
    assert ".example.com 192.0.2.20;" in routes_map.read_text(encoding="utf-8")
    assert ".example.org 192.0.2.20;" in routes_map.read_text(encoding="utf-8")
    assert "LocalDebug" in captured.out


def test_local_debug_main_with_csv_table(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _, server_config = _prepare_inputs(tmp_path)
    table = tmp_path / "sites.csv"
    table.write_text(
        "域名,注册商,数据采集员,模板,网站标题,限制品类等级,服务器\n"
        "https://www.example.co.uk/path,飞船,张三,7.es,,0,192.0.2.20\n"
        "example.org,ultahost,李四,2.us,,0,192.0.2.20\n",
        encoding="utf-8",
    )
    routes_map = tmp_path / "routes.map.conf"
    exit_code = main(
        [
            "--server",
            "server2",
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
    content = routes_map.read_text(encoding="utf-8")
    assert ".example.co.uk 192.0.2.20;" in content
    assert ".example.org 192.0.2.20;" in content
    assert "LocalDebug" in captured.out


def test_nginx_stage_uploads_legacy_site_table_for_csv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, server_config = _prepare_inputs(tmp_path)
    table = tmp_path / "sites.csv"
    table.write_text(
        "域名,注册商,数据采集员,模板,网站标题,限制品类等级,服务器\n"
        "https://www.example.co.uk/path,飞船,张三,7.es,,0,192.0.2.20\n"
        "example.org,ultahost,李四,2.us,,0,192.0.2.20\n",
        encoding="utf-8",
    )
    args = build_parser().parse_args(
        [
            "--server",
            "server2",
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--routes-map",
            str(tmp_path / "routes.map.conf"),
            "--ns-table",
            str(tmp_path / "ns.csv"),
            "--skip-cf",
            "--skip-ns",
            "--skip-bt",
            "--skip-routes",
            "--skip-activation",
            "--no-result-csv",
        ]
    )
    options = build_options(args)
    rows, _ = tables.parse_domain_table(table)
    logger = logging.getLogger("wp_site_deploy.tests")
    logger.addHandler(logging.NullHandler())
    deployment = Deployment(options, logger)
    deployment.rows = rows
    deployment.server = ServerInfo(
        name="server2",
        ip="192.0.2.20",
        reverse_ip="198.51.100.30",
    )
    uploaded: list[str] = []

    def fake_update(*, local_table: Path, config: object, logger: object) -> None:
        uploaded.append(local_table.read_text(encoding="utf-8"))

    monkeypatch.setattr(
        "wp_site_deploy.pipeline.nginx.update_nginx_vhosts", fake_update
    )
    deployment._run_nginx()
    assert uploaded == ["example.co.uk\nexample.org\n"]


def test_main_missing_table(tmp_path: Path) -> None:
    _, server_config = _prepare_inputs(tmp_path)
    exit_code = main(
        [
            "--server",
            "server2",
            "--table",
            str(tmp_path / "missing.conf"),
            "--server-config",
            str(server_config),
            "--local-debug",
        ]
    )
    assert exit_code == 1


def test_invalid_workers(tmp_path: Path) -> None:
    table, server_config = _prepare_inputs(tmp_path)
    args = build_parser().parse_args(
        [
            "--server",
            "server2",
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--local-debug",
            "--workers",
            "0",
        ]
    )
    with pytest.raises(ConfigError):
        build_options(args)


def test_local_debug_offset_and_limit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    table, server_config = _prepare_inputs(tmp_path)
    with table.open("a", encoding="utf-8") as handle:
        handle.write("example.net\t飞船\t王五\t1.fr\t\t0\t192.0.2.20\r\n")
    routes_map = tmp_path / "routes.map.conf"
    exit_code = main(
        [
            "--server",
            "server2",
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
            "--offset",
            "1",
            "--limit",
            "1",
            "--local-debug",
            "--no-result-csv",
        ]
    )
    captured = capsys.readouterr()
    assert exit_code == 0
    content = routes_map.read_text(encoding="utf-8")
    assert ".example.org 192.0.2.20;" in content
    assert "example.com" not in content
    assert "example.net" not in content
    assert "offset=1，limit=1，本次处理=1" in captured.out


def test_offset_limit_validation(tmp_path: Path) -> None:
    table, server_config = _prepare_inputs(tmp_path)
    for option, value in (
        ("--offset", "-1"),
        ("--limit", "-1"),
        ("--progress-interval", "-0.1"),
        ("--wait-log-interval", "-1"),
    ):
        args = build_parser().parse_args(
            [
                "--server",
                "server2",
                "--table",
                str(table),
                "--server-config",
                str(server_config),
                "--local-debug",
                option,
                value,
            ]
        )
        with pytest.raises(ConfigError):
            build_options(args)


def test_logging_and_progress_options(tmp_path: Path) -> None:
    table, server_config = _prepare_inputs(tmp_path)
    args = build_parser().parse_args(
        [
            "--server",
            "server2",
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--local-debug",
            "--progress-interval",
            "5",
            "--wait-log-interval",
            "0",
        ]
    )
    options = build_options(args)
    assert options.progress_interval == 5
    assert options.wait_log_interval == 0


def test_registrar_options_parsing(tmp_path: Path) -> None:
    table, server_config = _prepare_inputs(tmp_path)
    registrar_config = tmp_path / "dummy.json"
    registrar_config.write_text("{}", encoding="utf-8")
    args = build_parser().parse_args(
        [
            "--server",
            "server2",
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--local-debug",
            "--registrar-config",
            f"dummy={registrar_config}",
            "--registrar-account",
            "dummy=acct1",
        ]
    )
    options = build_options(args)
    assert options.registrar_configs == {"dummy": str(registrar_config)}
    assert options.registrar_accounts == {"dummy": "acct1"}

    with pytest.raises(ConfigError):
        build_options(
            build_parser().parse_args(
                [
                    "--server",
                    "server2",
                    "--table",
                    str(table),
                    "--server-config",
                    str(server_config),
                    "--local-debug",
                    "--registrar-config",
                    "bad",
                ]
            )
        )


def test_allow_dnssec_risk_option(tmp_path: Path) -> None:
    table, server_config = _prepare_inputs(tmp_path)
    args = build_parser().parse_args(
        [
            "--server",
            "server2",
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--local-debug",
            "--allow-dnssec-risk",
        ]
    )
    options = build_options(args)
    assert options.allow_dnssec_risk is True


def test_pipeline_builds_registrar_providers_from_explicit_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    table, server_config = _prepare_inputs(tmp_path)
    monkeypatch.setenv("DEPLOY_CONFIGS", str(tmp_path / "no_configs"))
    monkeypatch.delenv("SP_CONFIG_PATH", raising=False)
    spaceship_config = tmp_path / "spaceship_config.csv"
    spaceship_config.write_text(
        "account,api_key,api_secret\naccount1,key1,secret1\n",
        encoding="utf-8",
    )
    args = build_parser().parse_args(
        [
            "--server",
            "server2",
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--local-debug",
            "--spaceship-config",
            str(spaceship_config),
        ]
    )
    options = build_options(args)
    logger = logging.getLogger("wp_site_deploy.tests")
    logger.addHandler(logging.NullHandler())
    deployment = Deployment(options, logger)
    providers = deployment._build_registrar_providers()
    try:
        assert [provider.name for provider in providers] == ["spaceship"]
    finally:
        from wp_site_deploy.registrars.registry import close_providers

        close_providers(providers)


def test_provision_and_bt_options(tmp_path: Path) -> None:
    table, server_config = _prepare_inputs(tmp_path)
    args = build_parser().parse_args(
        [
            "--server",
            "server2",
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--local-debug",
            "--ssl-mode",
            "flexible",
            "--forward-email",
            "owner@example.com",
            "--security",
            "--no-optimize",
            "--bt-interval",
            "0.2",
        ]
    )
    options = build_options(args)
    assert options.ssl_mode == "flexible"
    assert options.forward_email == "owner@example.com"
    assert options.security is True
    assert options.optimize is False
    assert options.bt_interval == 0.2


def _write_chinese_table(path: Path, rows: list[str]) -> Path:
    path.write_text(
        '域名\t注册商\t数据采集员\t模板\t网站标题\t'
        '"mallpay/xpaid品类\r\n限制移除插件2"\t服务器\r\n'
        + "\r\n".join(rows)
        + "\r\n",
        encoding="utf-8",
    )
    return path


def test_parser_requires_table_argument() -> None:
    with pytest.raises(SystemExit) as exc:
        build_parser().parse_args(["--local-debug"])
    assert exc.value.code == 2


def test_local_debug_chinese_table_derives_server_without_server_flag(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _, server_config = _prepare_inputs(tmp_path)
    table = _write_chinese_table(
        tmp_path / "table.csv",
        [
            "example.com\t飞船\t张三\t1.fr\t\t0\t192.0.2.20",
            "example.org\tultahost\t李四\t2.uk\tDemo\t1\t192.0.2.20",
        ],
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
    content = routes_map.read_text(encoding="utf-8")
    assert ".example.com 192.0.2.20;" in content
    assert ".example.org 192.0.2.20;" in content
    assert "服务器=server2" in captured.out


def test_local_debug_chinese_table_rejects_explicit_server_mismatch(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _, server_config = _prepare_inputs(tmp_path)
    cfg = json.loads(server_config.read_text(encoding="utf-8"))
    cfg["servers"]["server3"] = {"ip": "192.0.2.30", "ip_reverse": "198.51.100.31"}
    server_config.write_text(json.dumps(cfg), encoding="utf-8")
    table = _write_chinese_table(
        tmp_path / "table.csv",
        ["example.com\t飞船\t张三\t1.fr\t\t0\t192.0.2.20"],
    )
    routes_map = tmp_path / "routes.map.conf"
    exit_code = main(
        [
            "--server",
            "server3",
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
    assert exit_code == 1
    assert "不一致" in capsys.readouterr().out
    assert not routes_map.exists()


def test_local_debug_rejects_legacy_table_format(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _, server_config = _prepare_inputs(tmp_path)
    table = tmp_path / "table-old.conf"
    table.write_text(
        "example.com\t张三\t7.es\t\t0\t4(192.0.2.20)\n",
        encoding="utf-8",
    )
    exit_code = main(
        [
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--local-debug",
            "--no-result-csv",
        ]
    )
    assert exit_code == 1
    assert "旧格式建站表" in capsys.readouterr().out


def test_local_debug_chinese_table_requires_server_column(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _, server_config = _prepare_inputs(tmp_path)
    table = tmp_path / "table.csv"
    table.write_text(
        "域名\t数据采集员\nexample.com\t张三\n",
        encoding="utf-8",
    )
    exit_code = main(
        [
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--routes-map",
            str(tmp_path / "routes.map.conf"),
            "--ns-table",
            str(tmp_path / "ns.csv"),
            "--local-debug",
            "--no-result-csv",
        ]
    )
    assert exit_code == 1
    assert "缺少服务器列" in capsys.readouterr().out
