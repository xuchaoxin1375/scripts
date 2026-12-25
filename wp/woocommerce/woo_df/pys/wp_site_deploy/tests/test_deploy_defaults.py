from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from wp_site_deploy import defaults, site_table, stage_cli
from wp_site_deploy.cli import build_options, build_parser
from wp_site_deploy.errors import ConfigError
from wp_site_deploy.registrars import registry
from wp_site_deploy.registrars.providers import ultahost
from wp_site_deploy.registrars.providers._common import HttpResult
from wp_site_deploy.stage_cli import build_parser as build_stage_parser


def _write_json(path: Path, data: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return path


def _write_minimal_inputs(tmp_path: Path) -> dict[str, Path]:
    configs = tmp_path / "deploy_configs"
    configs.mkdir(parents=True, exist_ok=True)
    table = tmp_path / "table.csv"
    table.write_text(
        "域名,注册商,数据采集员,服务器\n"
        "example.com,ultahost,张三,192.0.2.20\n",
        encoding="utf-8",
    )
    other_table = tmp_path / "other.csv"
    other_table.write_text(
        "域名,注册商,数据采集员,服务器\n"
        "example.org,ultahost,李四,192.0.2.20\n",
        encoding="utf-8",
    )
    server_config = configs / "server_config.json"
    server_config.write_text(
        json.dumps(
            {
                "servers": {
                    "server2": {
                        "ip": "192.0.2.20",
                        "ip_reverse": "192.0.2.20",
                        "ssh": {"user": "root", "port": 22},
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    cf_config = configs / "cf_config.csv"
    cf_config.write_text(
        "account,cf_api_email,password,cf_api_key\n"
        "cf10,user10@example.com,,key-10\n"
        "cf20,user20@example.com,,key-20\n",
        encoding="utf-8",
    )
    cf_defaults = configs / "cf_config.json"
    cf_defaults.write_text(
        json.dumps(
            {
                "ssl_mode": "flexible",
                "security_mode": 1,
                "default_forward_email": "cf-default@example.com",
            }
        ),
        encoding="utf-8",
    )
    ultahost_config = configs / "domain_accounts" / "ultahost.csv"
    ultahost_config.parent.mkdir(parents=True, exist_ok=True)
    ultahost_config.write_text(
        "account,api_key\nacc1,test-key\n", encoding="utf-8"
    )
    spaceship_config = configs / "domain_accounts" / "spaceship.csv"
    spaceship_config.write_text(
        "account,api_key\nsp1,test-key\n", encoding="utf-8"
    )
    return {
        "root": tmp_path,
        "configs": configs,
        "table": table,
        "other_table": other_table,
        "server_config": server_config,
        "cf_config": cf_config,
        "cf_defaults": cf_defaults,
        "ultahost_config": ultahost_config,
        "spaceship_config": spaceship_config,
    }


def _base_profile(inputs: dict[str, Path], tmp_path: Path) -> dict[str, Any]:
    return {
        "version": 1,
        "table": "table.csv",
        "paths": {
            "server_config": "deploy_configs/server_config.json",
            "cf_config": "deploy_configs/cf_config.csv",
            "cf_defaults": "deploy_configs/cf_config.json",
            "ns_table": "deploy_configs/ns.csv",
            "routes_map": "deploy_configs/routes.map.conf",
            "ledger": "deploy_results/table.deploy-ledger.json",
        },
        "deploy": {
            "cf_account": "cf10",
            "workers": 5,
            "bt_interval": 0.5,
            "cf_rate_interval": 0.5,
            "max_retries": 20,
            "retry_gap": 30,
            "wait_basic": 0,
            "progress_interval": 2,
            "wait_log_interval": 10,
            "trigger_check": True,
            "php_version": "8.5",
            "sites_home": "/www/wwwroot",
            "remote_site_table": "/www/site_table.conf",
            "scheme": "none",
            "reverse_mode": "base",
            "admin_id": "admin1",
            "reverse_nginx_conf_dir": "",
        },
        "cloudflare": {
            "ssl_mode": "flexible",
            "security_mode": 1,
            "default_forward_email": "profile@example.com",
            "default_email_prefixes": "Support, info",
            "optimize": True,
            "proxied": False,
            "record_type": "a",
            "ttl": 1,
            "include_wildcard": True,
        },
        "registrars": {
            "ultahost": {
                "config": "deploy_configs/domain_accounts/ultahost.csv",
                "account": "acc1",
                "proxy": "http://127.0.0.1:7897",
            },
            "spaceship": {
                "config": "deploy_configs/domain_accounts/spaceship.csv",
                "proxy": "http://127.0.0.1:7891",
            },
        },
        "output": {
            "results_dir": "deploy_results",
            "log_dir": "deploy_results/logs",
        },
    }


def test_load_deploy_defaults_resolves_paths_and_maps_fields(
    tmp_path: Path,
) -> None:
    inputs = _write_minimal_inputs(tmp_path)
    profile_path = _write_json(
        tmp_path / "configs" / "deploy_defaults.json",
        _base_profile(inputs, tmp_path),
    )
    profile = defaults.load_deploy_defaults(profile_path)
    assert profile.path == profile_path
    assert profile.source == "explicit"
    assert profile.scalar["table"] == str(
        (profile_path.parent / "table.csv").resolve()
    )
    assert profile.scalar["cf_account"] == "cf10"
    assert profile.scalar["php_version"] == "85"
    assert profile.scalar["scheme"] == ""
    assert profile.scalar["record_type"] == "A"
    assert profile.scalar["security"] is True
    assert profile.scalar["proxied"] is False
    assert profile.scalar["include_wildcard"] is True
    assert profile.scalar["forward_email"] == "profile@example.com"
    assert profile.scalar["default_email_prefixes"] == "support,info"
    assert profile.registrar_configs["ultahost"] == str(
        (profile_path.parent / "deploy_configs/domain_accounts/ultahost.csv").resolve()
    )
    assert profile.registrar_accounts["ultahost"] == "acc1"
    assert profile.registrar_proxies["ultahost"] == "http://127.0.0.1:7897"
    assert profile.results_dir == str(
        (profile_path.parent / "deploy_results").resolve()
    )
    assert profile.log_dir == str(
        (profile_path.parent / "deploy_results/logs").resolve()
    )


def test_empty_optional_defaults_are_ignored_with_warnings(tmp_path: Path) -> None:
    inputs = _write_minimal_inputs(tmp_path)
    data = _base_profile(inputs, tmp_path)
    data["table"] = ""
    data["paths"] = {
        "table_config": "",
        "ns_table": None,
        "routes_map": "  ",
        "server_config": "",
        "cf_config": None,
        "cf_defaults": "",
        "spaceship_config": "",
        "team_json": None,
        "ledger": "",
    }
    data["deploy"].update(
        {
            "cf_account": "  ",
            "workers": None,
            "retry_gap": "",
            "php_version": "",
            "sites_home": "",
            "scheme": "",
            "admin_id": None,
            "reverse_nginx_conf_dir": None,
        }
    )
    data["cloudflare"] = {
        "ssl_mode": "",
        "security_mode": None,
        "default_forward_email": "",
        "optimize": None,
        "proxied": "",
        "record_type": None,
        "ttl": "",
        "include_wildcard": None,
    }
    data["local"] = {
        "templates_dir": "",
        "nginx_home": None,
        "db_port": "",
        "archive_mode": None,
        "site_image_dir_relative": "",
    }
    data["registrars"] = {
        "ultahost": {"config": "", "account": None, "proxy": "  "},
        "spaceship": None,
    }
    data["output"] = {"results_dir": None, "log_dir": ""}
    profile_path = _write_json(
        tmp_path / "deploy_configs" / "deploy_defaults.json", data
    )
    profile = defaults.load_deploy_defaults(profile_path)

    assert profile.loaded is True
    assert profile.scalar["cf_account"] == ""
    assert profile.scalar["scheme"] == ""
    assert profile.scalar["admin_id"] == ""
    assert profile.scalar["reverse_nginx_conf_dir"] == ""
    for key in (
        "table",
        "table_config",
        "ns_table",
        "routes_map",
        "workers",
        "retry_gap",
        "php_version",
        "ssl_mode",
        "forward_email",
        "security",
        "record_type",
        "ttl",
    ):
        assert key not in profile.scalar
    assert profile.local.get("templates_dir") is None
    assert profile.local.get("nginx_home") is None
    assert profile.local.get("db_port") is None
    assert profile.local.get("archive_mode") is None
    assert profile.local.get("site_image_dir_relative") is None
    assert profile.registrar_configs == {}
    assert profile.registrar_accounts == {}
    assert profile.registrar_proxies == {}
    assert profile.results_dir == "" and profile.log_dir == ""

    joined = "\n".join(profile.warnings)
    for expected in (
        "deploy.cf_account",
        "deploy.workers",
        "paths.table_config",
        "cloudflare.ssl_mode",
        "local.templates_dir",
        "registrars.ultahost.proxy",
        "registrars.spaceship",
        "output.results_dir",
        "table",
    ):
        assert expected in joined


def test_empty_defaults_fall_back_to_builtin_and_empty_cf_account_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inputs = _write_minimal_inputs(tmp_path)
    for name in ("SERVER_ADMIN_ID", "WP_TEAM_JSON", "SP_CONFIG_PATH", "ULTAHOST_PROXY"):
        monkeypatch.delenv(name, raising=False)
    data = _base_profile(inputs, tmp_path)
    data["deploy"] = {
        "cf_account": "",
        "workers": None,
        "php_version": "",
    }
    data["cloudflare"] = {
        "ssl_mode": "",
        "security_mode": None,
        "default_forward_email": "",
    }
    profile_path = _write_json(tmp_path / "deploy_defaults.json", data)
    args, profile = defaults.parse_args_with_defaults(
        build_parser(),
        ["--defaults", str(profile_path), "--local-debug", "--no-result-csv"],
        program="deploy_wpsitesonline",
    )
    assert profile.warnings
    assert args.cf_account == ""
    assert args.workers == 5
    assert args.php_version == "85"
    assert args.ssl_mode == ""
    options = build_options(args)
    assert options.cf_account == ""
    assert options.workers == 5
    assert options.php_version == "85"


def test_empty_defaults_are_resolved_include_warnings(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from wp_site_deploy import cli

    inputs = _write_minimal_inputs(tmp_path)
    data = _base_profile(inputs, tmp_path)
    data["deploy"]["cf_account"] = ""
    profile_path = _write_json(tmp_path / "deploy_defaults.json", data)
    code = cli.main(
        ["--defaults", str(profile_path), "--show-effective-config"]
    )
    captured = capsys.readouterr()
    assert code == 0, captured.err
    payload = json.loads(captured.out)
    assert payload["options"]["cf_account"] == ""
    assert any(
        "deploy.cf_account" in message
        for message in payload["defaults"]["warnings"]
    )


def test_main_local_debug_with_empty_cf_account_and_table_column(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from wp_site_deploy import cli

    inputs = _write_minimal_inputs(tmp_path)
    inputs["table"].write_text(
        "域名,注册商,数据采集员,服务器,cf_account\n"
        "example.com,ultahost,张三,192.0.2.20,cf10\n"
        "example.org,ultahost,李四,192.0.2.20,cf20\n",
        encoding="utf-8",
    )
    data = _base_profile(inputs, tmp_path)
    data["deploy"]["cf_account"] = ""
    profile_path = _write_json(tmp_path / "deploy_defaults.json", data)
    monkeypatch.setenv("DEPLOY_CONFIGS", str(inputs["configs"]))
    for name in ("SERVER_ADMIN_ID", "WP_TEAM_JSON", "SP_CONFIG_PATH", "ULTAHOST_PROXY"):
        monkeypatch.delenv(name, raising=False)

    code = cli.main(
        ["--defaults", str(profile_path), "--local-debug", "--no-result-csv"]
    )
    captured = capsys.readouterr()
    assert code == 0, captured.out + captured.err
    assert "LocalDebug" in captured.out
    assert "deploy.cf_account 为空" in captured.out
    assert "CF 账号默认=(未设置，按主表 CF账号 列)" in captured.out


def test_template_deploy_defaults_is_valid() -> None:
    template = (
        Path(__file__).resolve().parents[6]
        / "Config"
        / "deploy_configs_templates"
        / "deploy_defaults.json"
    )
    profile = defaults.load_deploy_defaults(template)
    assert profile.loaded is True
    assert profile.scalar["cf_account"] == "cf10"
    assert profile.scalar["php_version"] == "85"
    assert profile.registrar_proxies["ultahost"] == "http://127.0.0.1:8080"


def test_repo_config_templates_are_valid() -> None:
    templates = Path(__file__).resolve().parents[6] / "Config" / "deploy_configs_templates"
    assert (templates / "README.md").is_file()
    assert (templates / "SpiderTeam.json").is_file()
    for path in templates.rglob("*.json"):
        json.loads(path.read_text(encoding="utf-8-sig"))
    site_config = site_table.load_site_table_config(templates / "site_table.json")
    assert site_config.resolve_column("domain") == "domain"
    assert site_config.resolve_column("reverse_server") == "reverse_server"
    assert site_config.resolve_registrar("spaceship") == "spaceship"


def test_load_deploy_defaults_auto_discovery_and_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DEPLOY_CONFIGS", str(tmp_path))
    assert not defaults.load_deploy_defaults().loaded

    _write_json(tmp_path / "deploy_defaults.json", {"version": 1})
    profile = defaults.load_deploy_defaults()
    assert profile.loaded is True
    assert profile.source == "auto"
    assert profile.path == tmp_path / "deploy_defaults.json"

    monkeypatch.setenv("DEPLOY_CONFIGS", str(tmp_path / "empty"))
    with pytest.raises(ConfigError, match="不存在"):
        defaults.load_deploy_defaults(tmp_path / "missing.json")

    not_json = tmp_path / "defaults.txt"
    not_json.write_text("{}", encoding="utf-8")
    with pytest.raises(ConfigError, match="JSON"):
        defaults.load_deploy_defaults(not_json)

    bad = _write_json(tmp_path / "bad.json", {"unknown": {}})
    with pytest.raises(ConfigError, match="未知配置项"):
        defaults.load_deploy_defaults(bad)

    bad = _write_json(tmp_path / "bad.json", {"version": 2})
    with pytest.raises(ConfigError, match="不支持的版本"):
        defaults.load_deploy_defaults(bad)

    bad = _write_json(
        tmp_path / "bad.json", {"deploy": {"workers": 0}}
    )
    with pytest.raises(ConfigError, match="1"):
        defaults.load_deploy_defaults(bad)

    bad = _write_json(
        tmp_path / "bad.json",
        {"registrars": {"ultahost": {"proxy": "socks5://127.0.0.1:1080"}}},
    )
    with pytest.raises(ConfigError, match="http://"):
        defaults.load_deploy_defaults(bad)

    for invalid_version in ("abc", "00", "8.5.1"):
        bad = _write_json(
            tmp_path / "bad.json",
            {"deploy": {"php_version": invalid_version}},
        )
        with pytest.raises(ConfigError, match="deploy\\.php_version"):
            defaults.load_deploy_defaults(bad)


def test_full_cli_profile_defaults_and_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inputs = _write_minimal_inputs(tmp_path)
    profile_path = _write_json(
        tmp_path / "deploy_defaults.json", _base_profile(inputs, tmp_path)
    )
    profile_dir = tmp_path
    for name in ("SERVER_ADMIN_ID", "WP_TEAM_JSON", "SP_CONFIG_PATH", "ULTAHOST_PROXY"):
        monkeypatch.delenv(name, raising=False)

    args, profile = defaults.parse_args_with_defaults(
        build_parser(),
        [
            "--defaults",
            str(profile_path),
            "--local-debug",
            "--no-result-csv",
        ],
        program="deploy_wpsitesonline",
    )
    assert profile.loaded
    assert args.table == str(profile_dir / "table.csv")
    assert args.cf_account == "cf10"
    assert args.workers == 5
    assert args.trigger_check is True
    assert args.php_version == "85"
    assert args.ssl_mode == "flexible"
    assert args.security is True
    assert args.optimize is True
    assert args.proxied is False
    assert args.record_type == "A"
    assert args.include_wildcard is True
    assert args.scheme == ""
    assert args.admin_id == "admin1"
    assert args.log_file.startswith(
        str((profile_dir / "deploy_results/logs").resolve())
    )
    options = build_options(args)
    assert options.table == (profile_dir / "table.csv").resolve()
    assert options.cf_account == "cf10"
    assert options.ssl_mode == "flexible"
    assert options.forward_email == ""
    assert options.forward_email_fallback == "profile@example.com"
    assert options.security is True
    assert options.optimize is True
    assert options.proxied is False
    assert options.record_type == "A"
    assert options.include_wildcard is True
    assert options.registrar_accounts["ultahost"] == "acc1"
    assert options.registrar_proxies["ultahost"] == "http://127.0.0.1:7897"
    assert options.registrar_proxies["spaceship"] == "http://127.0.0.1:7891"
    assert options.workers == 5
    assert options.trigger_check is True
    assert options.php_version == "85"
    assert options.scheme == ""
    assert options.reverse_mode == "base"
    assert options.ns_table == (tmp_path / "deploy_configs/ns.csv").resolve()
    assert options.ledger_path == (
        tmp_path / "deploy_results/table.deploy-ledger.json"
    ).resolve()

    # 命令行显式参数覆盖部署默认参数（含反向布尔开关与代理覆盖）
    monkeypatch.delenv("ULTAHOST_PROXY", raising=False)
    cli_args, _ = defaults.parse_args_with_defaults(
        build_parser(),
        [
            "--defaults",
            str(profile_path),
            "--table",
            str(inputs["other_table"]),
            "--cf-account",
            "cf20",
            "--workers",
            "3",
            "--ssl-mode",
            "strict",
            "--forward-email",
            "cli@example.com",
            "--no-security",
            "--no-optimize",
            "--proxied",
            "--no-include-wildcard",
            "--no-trigger-check",
            "--php-version",
            "7.4",
            "--ultahost-proxy",
            "http://127.0.0.1:1080",
            "--log-file",
            str(tmp_path / "custom.log"),
            "--result-csv",
            str(tmp_path / "custom.csv"),
            "--local-debug",
        ],
        program="deploy_wpsitesonline",
    )
    cli_options = build_options(cli_args)
    assert cli_options.table == inputs["other_table"]
    assert cli_options.cf_account == "cf20"
    assert cli_options.workers == 3
    assert cli_options.ssl_mode == "strict"
    assert cli_options.forward_email == "cli@example.com"
    assert cli_options.forward_email_fallback == ""
    assert cli_options.security is False
    assert cli_options.optimize is False
    assert cli_options.proxied is True
    assert cli_options.include_wildcard is False
    assert cli_options.trigger_check is False
    assert cli_options.php_version == "74"
    assert cli_options.registrar_proxies["ultahost"] == "http://127.0.0.1:1080"
    assert cli_args.log_file == str(tmp_path / "custom.log")
    assert cli_options.result_csv == tmp_path / "custom.csv"


def test_profile_auto_discovery_and_no_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inputs = _write_minimal_inputs(tmp_path)
    configs = inputs["configs"]
    _write_json(configs / "deploy_defaults.json", _base_profile(inputs, tmp_path))
    monkeypatch.setenv("DEPLOY_CONFIGS", str(configs))
    monkeypatch.delenv("SERVER_ADMIN_ID", raising=False)
    monkeypatch.delenv("ULTAHOST_PROXY", raising=False)
    monkeypatch.delenv("SP_CONFIG_PATH", raising=False)

    args, profile = defaults.parse_args_with_defaults(
        build_parser(),
        ["--local-debug", "--no-result-csv"],
    )
    assert profile.source == "auto"
    assert args.cf_account == "cf10"
    assert args.workers == 5

    with pytest.raises(ConfigError, match="不能与"):
        defaults.parse_args_with_defaults(
            build_parser(),
            ["--no-defaults", "--defaults", str(configs / "deploy_defaults.json")],
        )

    with pytest.raises(SystemExit):
        defaults.parse_args_with_defaults(
            build_parser(),
            ["--no-defaults", "--local-debug", "--no-result-csv"],
        )


def test_environment_precedence_over_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inputs = _write_minimal_inputs(tmp_path)
    profile_path = _write_json(
        tmp_path / "deploy_defaults.json", _base_profile(inputs, tmp_path)
    )
    monkeypatch.setenv("ULTAHOST_PROXY", "http://127.0.0.1:9999")
    monkeypatch.setenv("SP_CONFIG_PATH", str(inputs["spaceship_config"]))
    monkeypatch.setenv("SERVER_ADMIN_ID", "env-admin")
    monkeypatch.setenv("WP_TEAM_JSON", str(tmp_path / "env_team.json"))

    args, _ = defaults.parse_args_with_defaults(
        build_parser(),
        ["--defaults", str(profile_path), "--local-debug", "--no-result-csv"],
    )
    assert args.admin_id == "env-admin"
    assert args.team_json == ""
    configs, accounts, proxies = defaults.effective_registrar_options(args)
    assert configs["spaceship"] == inputs["spaceship_config"]
    assert "ultahost" not in proxies
    assert accounts["ultahost"] == "acc1"

    # 命令行代理优先于环境变量与部署默认参数
    cli_args, _ = defaults.parse_args_with_defaults(
        build_parser(),
        [
            "--defaults",
            str(profile_path),
            "--ultahost-proxy",
            "http://127.0.0.1:1080",
            "--spaceship-config",
            str(inputs["spaceship_config"]),
            "--local-debug",
            "--no-result-csv",
        ],
    )
    _, _, cli_proxies = defaults.effective_registrar_options(cli_args)
    assert cli_proxies["ultahost"] == "http://127.0.0.1:1080"


def test_stage_cli_reads_profile_defaults_and_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inputs = _write_minimal_inputs(tmp_path)
    profile_path = _write_json(
        tmp_path / "deploy_defaults.json", _base_profile(inputs, tmp_path)
    )
    monkeypatch.delenv("ULTAHOST_PROXY", raising=False)
    monkeypatch.delenv("SP_CONFIG_PATH", raising=False)

    args, profile = defaults.parse_args_with_defaults(
        build_stage_parser(),
        [
            "cf-provision",
            "--defaults",
            str(profile_path),
            "--workers",
            "2",
        ],
        program="wp_site_stage",
    )
    assert profile.loaded
    assert args.table == str((tmp_path / "table.csv").resolve())
    assert args.cf_account == "cf10"
    assert args.workers == 2
    assert args.ssl_mode == "flexible"
    assert args.forward_email == "profile@example.com"
    assert args.security is True
    assert args.optimize is True
    assert args.proxied is False
    assert args.record_type == "A"
    assert args.include_wildcard is True

    act_args, _ = defaults.parse_args_with_defaults(
        build_stage_parser(),
        [
            "activation",
            "--defaults",
            str(profile_path),
            "--no-trigger-check",
        ],
        program="wp_site_stage",
    )
    assert act_args.table == str((tmp_path / "table.csv").resolve())
    assert act_args.trigger_check is False

    bt_args, _ = defaults.parse_args_with_defaults(
        build_stage_parser(),
        [
            "bt",
            "--defaults",
            str(profile_path),
            "--no-result-csv",
        ],
        program="wp_site_stage",
    )
    assert bt_args.php_version == "85"
    bt_override_args, _ = defaults.parse_args_with_defaults(
        build_stage_parser(),
        [
            "bt",
            "--defaults",
            str(profile_path),
            "--php-version",
            "8.2",
            "--no-result-csv",
        ],
        program="wp_site_stage",
    )
    assert bt_override_args.php_version == "82"

    ns_args, _ = defaults.parse_args_with_defaults(
        build_stage_parser(),
        [
            "ns",
            "--defaults",
            str(profile_path),
            "--ns-table",
            str(tmp_path / "ns.csv"),
            "--dry-run",
        ],
        program="wp_site_stage",
    )
    captured: dict[str, Any] = {}

    def fake_build_providers(specs: Any, **kwargs: Any) -> list[Any]:
        captured["specs"] = list(specs)
        captured.update(kwargs)
        return []

    monkeypatch.setattr(stage_cli, "build_providers", fake_build_providers)
    providers = stage_cli._build_stage_registrar_providers(ns_args)
    assert providers == []
    assert captured["proxies"]["ultahost"] == "http://127.0.0.1:7897"
    assert captured["proxies"]["spaceship"] == "http://127.0.0.1:7891"
    assert any(spec.name == "ultahost" for spec in captured["specs"])


class _FakeProxyTransport:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Any = None,
        params: Any = None,
        json_body: Any = None,
        proxies: Any = None,
    ) -> HttpResult:
        self.calls.append({"method": method, "proxies": proxies})
        return HttpResult(
            status=200,
            text="",
            data={
                "status": 200,
                "data": [{"id": 1, "domain": "example.com"}],
                "meta": {"total_records": 1, "has_more": False},
            },
            headers={"content-type": "application/json"},
        )

    def close(self) -> None:
        pass


def test_ultahost_explicit_proxy_overrides_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ULTAHOST_PROXY", "http://127.0.0.1:1080")
    transport = _FakeProxyTransport()
    provider = ultahost.UltahostProvider(
        [ultahost.UltahostAccount("acc1", "key")],
        transport=transport,
        request_interval=0.0,
        proxy="http://127.0.0.1:7897",
    )
    assert provider.find_domain("example.com") is not None
    assert transport.calls[0]["proxies"] == {
        "http": "http://127.0.0.1:7897",
        "https": "http://127.0.0.1:7897",
    }


def test_mask_proxy_url_hides_credentials() -> None:
    assert defaults.mask_proxy_url("http://127.0.0.1:7897") == "http://127.0.0.1:7897"
    assert (
        defaults.mask_proxy_url("http://user:pass@127.0.0.1:7897")
        == "http://***@127.0.0.1:7897"
    )


def test_main_uses_auto_profile_and_show_effective_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from wp_site_deploy import cli

    inputs = _write_minimal_inputs(tmp_path)
    configs = inputs["configs"]
    profile_data = _base_profile(inputs, tmp_path)
    profile_data["table"] = "../table.csv"
    profile_data["paths"] = {
        "server_config": "server_config.json",
        "cf_config": "cf_config.csv",
        "cf_defaults": "cf_config.json",
        "ns_table": "ns.csv",
        "routes_map": "routes.map.conf",
        "ledger": "../deploy_results/table.deploy-ledger.json",
    }
    profile_data["registrars"]["ultahost"]["config"] = (
        "domain_accounts/ultahost.csv"
    )
    profile_data["registrars"]["spaceship"]["config"] = (
        "domain_accounts/spaceship.csv"
    )
    profile_data["output"] = {
        "results_dir": "../deploy_results",
        "log_dir": "../deploy_results/logs",
    }
    _write_json(configs / "deploy_defaults.json", profile_data)
    monkeypatch.setenv("DEPLOY_CONFIGS", str(configs))
    for name in ("SERVER_ADMIN_ID", "WP_TEAM_JSON", "SP_CONFIG_PATH", "ULTAHOST_PROXY"):
        monkeypatch.delenv(name, raising=False)

    code = cli.main(["--local-debug", "--no-result-csv"])
    out = capsys.readouterr().out
    assert code == 0, out
    assert "LocalDebug" in out

    code = cli.main(["--show-effective-config"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["defaults"]["source"] == "auto"
    assert payload["options"]["cf_account"] == "cf10"
    assert payload["options"]["php_version"] == "85"
    assert payload["options"]["registrar_proxies"]["ultahost"] == (
        "http://127.0.0.1:7897"
    )


def test_registry_passes_registrar_proxy_to_provider(tmp_path: Path) -> None:
    config_path = tmp_path / "ultahost.csv"
    config_path.write_text("account,api_key\nacc1,key\n", encoding="utf-8")
    providers = registry.build_providers(
        [registry.RegistrarSpec("ultahost", config_path)],
        discover_defaults=False,
        proxies={"ultahost": "http://127.0.0.1:7897"},
    )
    try:
        assert len(providers) == 1
        assert providers[0]._explicit_proxy == {  # type: ignore[attr-defined]
            "http": "http://127.0.0.1:7897",
            "https": "http://127.0.0.1:7897",
        }
    finally:
        registry.close_providers(providers)
