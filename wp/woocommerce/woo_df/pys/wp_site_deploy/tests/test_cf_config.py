from __future__ import annotations

import json
from pathlib import Path

import pytest

from wp_site_deploy import config, deps
from wp_site_deploy.cli import build_options, build_parser
from wp_site_deploy.errors import ConfigError
from wp_site_deploy.stage_cli import _cf_config_from_args
from wp_site_deploy.stage_cli import build_parser as build_stage_parser
from wp_site_deploy.stages import cloudflare


def _write_accounts_csv(path: Path) -> None:
    path.write_text(
        "account,cf_api_email,password,cf_api_key,email_routing_verified\n"
        "account1,user1@example.com,,key-1,true\n"
        "account2,user2@example.com,,key-2,false\n",
        encoding="utf-8",
    )


def _write_defaults_json(path: Path) -> None:
    path.write_text(
        json.dumps(
            {
                "ssl_mode": "strict",
                "security_mode": 1,
                "default_forward_email": "inbox@example.com",
            }
        ),
        encoding="utf-8",
    )


def test_resolve_cf_defaults_path_with_independent_files(tmp_path: Path) -> None:
    accounts_csv = tmp_path / "cf_config.csv"
    _write_accounts_csv(accounts_csv)
    defaults_json = tmp_path / "cf_config.json"
    _write_defaults_json(defaults_json)

    assert (
        config.resolve_cf_defaults_path(None, accounts_path=accounts_csv)
        == defaults_json
    )

    custom_defaults = tmp_path / "custom.json"
    custom_defaults.write_text("{}", encoding="utf-8")
    assert (
        config.resolve_cf_defaults_path(
            custom_defaults, accounts_path=accounts_csv
        )
        == custom_defaults
    )

    legacy_json = tmp_path / "legacy.json"
    legacy_json.write_text(
        json.dumps(
            {"accounts": {"account1": {"cf_api_token": "token-1"}}}
        ),
        encoding="utf-8",
    )
    assert (
        config.resolve_cf_defaults_path(None, accounts_path=legacy_json)
        == legacy_json
    )

    nested_csv = tmp_path / "nested" / "accounts.csv"
    nested_csv.parent.mkdir()
    _write_accounts_csv(nested_csv)
    assert config.resolve_cf_defaults_path(None, accounts_path=nested_csv) is None

    with pytest.raises(ConfigError, match="不存在"):
        config.resolve_cf_defaults_path(tmp_path / "missing.json")
    not_json = tmp_path / "defaults.txt"
    not_json.write_text("{}", encoding="utf-8")
    with pytest.raises(ConfigError, match="JSON"):
        config.resolve_cf_defaults_path(not_json)


def test_default_discovery_accounts_csv_and_defaults_json_independent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DEPLOY_CONFIGS", str(tmp_path))
    accounts_csv = tmp_path / "cf_config.csv"
    _write_accounts_csv(accounts_csv)
    defaults_json = tmp_path / "cf_config.json"
    _write_defaults_json(defaults_json)

    accounts = config.resolve_cf_config_path(None)
    assert accounts == accounts_csv
    accounts = config.resolve_cf_config_path(None)
    assert (
        config.resolve_cf_defaults_path(None, accounts_path=accounts)
        == defaults_json
    )


def test_cloudflare_loader_separates_accounts_and_defaults(
    tmp_path: Path,
) -> None:
    cloudflare_tool = deps.cloudflare()
    accounts_csv = tmp_path / "cf_config.csv"
    accounts_csv.write_text(
        "account,cf_api_email,cf_api_key,default_server_ip\n"
        "account1,user1@example.com,key-1,192.0.2.10\n",
        encoding="utf-8",
    )
    defaults_json = tmp_path / "cf_config.json"
    _write_defaults_json(defaults_json)

    accounts = cloudflare_tool.get_cf_accounts(str(accounts_csv))
    assert len(accounts) == 1
    assert accounts[0]["name"] == "account1"
    assert accounts[0]["email"] == "user1@example.com"
    assert accounts[0]["key"] == "key-1"
    assert accounts[0]["default_server_ip"] == "192.0.2.10"

    defaults_path = cloudflare_tool.resolve_cf_defaults_path(str(accounts_csv))
    assert defaults_path == str(defaults_json)
    assert cloudflare_tool.load_cf_globals(defaults_path) == {
        "ssl_mode": "strict",
        "security_mode": 1,
        "default_forward_email": "inbox@example.com",
    }

    # 仅含默认参数的 JSON 不能当作账号配置使用
    with pytest.raises(SystemExit):
        cloudflare_tool.get_cf_accounts(str(defaults_json))

    legacy = tmp_path / "legacy.json"
    legacy.write_text(
        json.dumps(
            {
                "ssl_mode": "flexible",
                "accounts": {"account1": {"cf_api_token": "token-1"}},
            }
        ),
        encoding="utf-8",
    )
    legacy_accounts = cloudflare_tool.get_cf_accounts(str(legacy))
    assert legacy_accounts[0]["name"] == "account1"
    assert legacy_accounts[0]["token"] == "token-1"
    assert cloudflare_tool.resolve_cf_defaults_path(str(legacy)) == str(legacy)
    assert cloudflare_tool.load_cf_globals(str(legacy)) == {
        "ssl_mode": "flexible"
    }

    bad = tmp_path / "bad.json"
    bad.write_text("{broken", encoding="utf-8")
    with pytest.raises(ValueError, match="读取"):
        cloudflare_tool.load_cf_globals(str(bad))


def test_cloudflare_default_email_prefixes_and_row_resolution(
    tmp_path: Path,
) -> None:
    defaults_json = tmp_path / "cf_config.json"
    defaults_json.write_text(
        json.dumps(
            {
                "ssl_mode": "flexible",
                "security_mode": 1,
                "default_email_prefixes": "Support, info",
            }
        ),
        encoding="utf-8",
    )
    assert deps.cloudflare().load_cf_globals(str(defaults_json)) == {
        "ssl_mode": "flexible",
        "security_mode": 1,
        "default_email_prefixes": "Support, info",
    }
    config_obj = cloudflare.CloudflareConfig(
        config_path=tmp_path / "cf_config.csv",
        account_selector="account1",
        defaults_path=defaults_json,
    )
    settings = cloudflare.resolve_provision_settings(config_obj)
    assert settings.default_email_prefixes == "support,info"
    assert (
        settings.email_prefixes_for("", explicit=False) == "support,info"
    )
    assert settings.email_prefixes_for("", explicit=True) == ""
    assert (
        settings.email_prefixes_for("Contact", explicit=True)
        == "contact"
    )
    assert (
        settings.email_prefixes_for("Contact", explicit=False)
        == "contact"
    )

    invalid_json = tmp_path / "bad_prefix.json"
    invalid_json.write_text(
        json.dumps({"default_email_prefixes": "support@example.com"}),
        encoding="utf-8",
    )
    bad_obj = cloudflare.CloudflareConfig(
        config_path=tmp_path / "cf_config.csv",
        account_selector="account1",
        defaults_path=invalid_json,
    )
    with pytest.raises(ConfigError, match="邮箱前缀"):
        cloudflare.resolve_provision_settings(bad_obj)


def test_cf_account_loader_passes_through_forward_email(
    tmp_path: Path,
) -> None:
    accounts_csv = tmp_path / "cf_config.csv"
    accounts_csv.write_text(
        "account,cf_api_email,cf_api_key,forward_email\n"
        "account1,user1@example.com,key-1,extra@example.org\n"
        "account2,user2@example.com,key-2,\n",
        encoding="utf-8",
    )
    accounts = deps.cloudflare().get_cf_accounts(str(accounts_csv))
    by_name = {account["name"]: account for account in accounts}
    assert by_name["account1"]["email"] == "user1@example.com"
    assert by_name["account1"]["forward_email"] == "extra@example.org"
    assert by_name["account2"]["email"] == "user2@example.com"
    assert "forward_email" not in by_name["account2"]


def test_provision_settings_use_independent_defaults_and_cli_override(
    tmp_path: Path,
) -> None:
    defaults_json = tmp_path / "cf_config.json"
    _write_defaults_json(defaults_json)
    accounts_csv = tmp_path / "cf_config.csv"
    config_obj = cloudflare.CloudflareConfig(
        config_path=accounts_csv,
        account_selector="account1",
        defaults_path=defaults_json,
    )
    settings = cloudflare.resolve_provision_settings(config_obj)
    assert settings.ssl_mode == "strict"
    assert settings.security is True
    assert settings.forward_email == ""
    assert settings.fallback_forward_email == "inbox@example.com"
    assert (
        settings.forward_email_for(
            {"name": "account1", "email": "user1@example.com"}
        )
        == "user1@example.com"
    )
    assert settings.optimize is True

    override = cloudflare.CloudflareConfig(
        config_path=accounts_csv,
        account_selector="account1",
        defaults_path=defaults_json,
        ssl_mode="flexible",
        forward_email="cli@example.com",
        security=False,
        optimize=False,
    )
    cli_settings = cloudflare.resolve_provision_settings(override)
    assert cli_settings.ssl_mode == "flexible"
    assert cli_settings.forward_email == "cli@example.com"
    assert cli_settings.security is False
    assert cli_settings.optimize is False

    bad = tmp_path / "bad.json"
    bad.write_text("{broken", encoding="utf-8")
    bad_obj = cloudflare.CloudflareConfig(
        config_path=accounts_csv,
        account_selector="account1",
        defaults_path=bad,
    )
    with pytest.raises(ConfigError, match="无效"):
        cloudflare.resolve_provision_settings(bad_obj)


def test_build_options_resolves_separate_cf_defaults(
    tmp_path: Path,
) -> None:
    table = tmp_path / "table.csv"
    table.write_text(
        "域名,数据采集员,服务器\n"
        "example.com,张三,192.0.2.20\n",
        encoding="utf-8",
    )
    server_config = tmp_path / "server_config.json"
    server_config.write_text("{}", encoding="utf-8")
    accounts_csv = tmp_path / "cf_config.csv"
    _write_accounts_csv(accounts_csv)
    defaults_json = tmp_path / "cf_config.json"
    _write_defaults_json(defaults_json)
    custom_defaults = tmp_path / "custom.json"
    custom_defaults.write_text("{}", encoding="utf-8")

    args = build_parser().parse_args(
        [
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--cf-config",
            str(accounts_csv),
            "--local-debug",
            "--no-result-csv",
        ]
    )
    options = build_options(args)
    assert options.cf_config == accounts_csv
    assert options.cf_defaults == defaults_json

    custom_args = build_parser().parse_args(
        [
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--cf-config",
            str(accounts_csv),
            "--cf-defaults",
            str(custom_defaults),
            "--local-debug",
            "--no-result-csv",
        ]
    )
    custom_options = build_options(custom_args)
    assert custom_options.cf_defaults == custom_defaults


def test_stage_cf_provision_resolves_cf_defaults(tmp_path: Path) -> None:
    table = tmp_path / "table.csv"
    table.write_text(
        "域名,数据采集员,服务器\n"
        "example.com,张三,192.0.2.20\n",
        encoding="utf-8",
    )
    accounts_csv = tmp_path / "cf_config.csv"
    _write_accounts_csv(accounts_csv)
    defaults_json = tmp_path / "cf_config.json"
    _write_defaults_json(defaults_json)
    custom_defaults = tmp_path / "custom.json"
    custom_defaults.write_text("{}", encoding="utf-8")

    parser = build_stage_parser()
    args = parser.parse_args(
        [
            "cf-provision",
            "--table",
            str(table),
            "--cf-config",
            str(accounts_csv),
        ]
    )
    config_obj = _cf_config_from_args(args)
    assert config_obj.config_path == accounts_csv
    assert config_obj.defaults_path == defaults_json

    custom_args = parser.parse_args(
        [
            "cf-provision",
            "--table",
            str(table),
            "--cf-config",
            str(accounts_csv),
            "--cf-defaults",
            str(custom_defaults),
        ]
    )
    custom_config = _cf_config_from_args(custom_args)
    assert custom_config.defaults_path == custom_defaults
