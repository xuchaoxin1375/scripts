from __future__ import annotations

import csv
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from wp_site_deploy import stage_cli
from wp_site_deploy.errors import ConfigError
from wp_site_deploy.registrars.base import RegistrarDomain, RegistrarProvider
from wp_site_deploy.stages import cf_status, cloudflare


@pytest.fixture(autouse=True)
def _isolate_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name in (
        "CF_API_TOKEN",
        "CF_API_EMAIL",
        "CF_API_KEY",
        "CLOUDFLARE_API_TOKEN",
        "CLOUDFLARE_EMAIL",
        "CLOUDFLARE_API_KEY",
        "SP_CONFIG_PATH",
        "DESKTOP",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DEPLOY_CONFIGS", str(tmp_path / "deploy_configs"))


def _write_cf_config(path: Path, accounts: Sequence[str]) -> None:
    data = {
        "accounts": {
            name: {"cf_api_token": f"token-{name}"} for name in accounts
        }
    }
    path.write_text(json.dumps(data), encoding="utf-8")


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


class FakeUpdater:
    def __init__(
        self,
        zones: list[dict[str, Any]],
        *,
        dns_records: dict[str, list[dict[str, Any]]] | None = None,
        settings: dict[str, list[dict[str, Any]]] | None = None,
        email_settings: dict[str, dict[str, Any]] | None = None,
        catch_all: dict[str, dict[str, Any]] | None = None,
        rules: dict[str, list[dict[str, Any]]] | None = None,
        required_records: dict[str, list[dict[str, Any]]] | None = None,
        addresses: list[dict[str, Any]] | None = None,
        failures: dict[str, str] | None = None,
        account_id: str = "acct-1",
    ) -> None:
        self.zones = [dict(zone) for zone in zones]
        self.dns_records = dns_records or {}
        self.settings = settings or {}
        self.email_settings = email_settings or {}
        self.catch_all = catch_all or {}
        self.rules = rules or {}
        self.required_records = required_records or {}
        self.addresses = addresses if addresses is not None else []
        self.failures = failures or {}
        self.account_id = account_id
        self.calls: list[str] = []

    def get_all_zones(self) -> list[dict[str, Any]]:
        self.calls.append("get_all_zones")
        if "get_all_zones" in self.failures:
            raise RuntimeError(self.failures["get_all_zones"])
        return [dict(zone) for zone in self.zones]

    def get_dns_records(
        self, zone_id: str, record_type: str | None = None
    ) -> list[dict[str, Any]]:
        self.calls.append("get_dns_records")
        if "get_dns_records" in self.failures:
            raise RuntimeError(self.failures["get_dns_records"])
        return [dict(item) for item in self.dns_records.get(zone_id, [])]

    def get_zone_settings(self, zone_id: str) -> list[dict[str, Any]]:
        self.calls.append("get_zone_settings")
        if "get_zone_settings" in self.failures:
            raise RuntimeError(self.failures["get_zone_settings"])
        return [dict(item) for item in self.settings.get(zone_id, [])]

    def get_email_routing_settings(
        self, zone_id: str, *, raise_errors: bool = False
    ) -> dict[str, Any]:
        self.calls.append("get_email_routing_settings")
        if "get_email_routing_settings" in self.failures:
            if raise_errors:
                raise RuntimeError(self.failures["get_email_routing_settings"])
            return {}
        return dict(self.email_settings.get(zone_id, {}))

    def get_email_routing_catch_all(self, zone_id: str) -> dict[str, Any]:
        self.calls.append("get_email_routing_catch_all")
        if "get_email_routing_catch_all" in self.failures:
            raise RuntimeError(self.failures["get_email_routing_catch_all"])
        return dict(self.catch_all.get(zone_id, {}))

    def list_email_routing_rules(self, zone_id: str) -> list[dict[str, Any]]:
        self.calls.append("list_email_routing_rules")
        if "list_email_routing_rules" in self.failures:
            raise RuntimeError(self.failures["list_email_routing_rules"])
        return [dict(item) for item in self.rules.get(zone_id, [])]

    def get_email_routing_required_records(
        self, zone_id: str
    ) -> list[dict[str, Any]]:
        self.calls.append("get_email_routing_required_records")
        if "get_email_routing_required_records" in self.failures:
            raise RuntimeError(self.failures["get_email_routing_required_records"])
        return [dict(item) for item in self.required_records.get(zone_id, [])]

    def list_email_routing_addresses(
        self, account_id: str | None = None
    ) -> list[dict[str, Any]]:
        self.calls.append("list_email_routing_addresses")
        if "list_email_routing_addresses" in self.failures:
            raise RuntimeError(self.failures["list_email_routing_addresses"])
        return [dict(item) for item in self.addresses]

    def get_account_id(self) -> str:
        return self.account_id


class FakeRegistrarProvider(RegistrarProvider):
    name = "spaceship"

    def __init__(
        self,
        domains: dict[str, tuple[str, ...]],
        *,
        errors: dict[str, str] | None = None,
    ) -> None:
        self.domains = domains
        self.errors = errors or {}

    def find_domain(self, domain: str) -> RegistrarDomain | None:
        if domain in self.errors:
            raise RuntimeError(self.errors[domain])
        hosts = self.domains.get(domain)
        if hosts is None:
            return None
        return RegistrarDomain(domain=domain, account="acct", nameservers=hosts)

    def update_nameservers(
        self,
        domain: str,
        nameservers: Sequence[str],
        *,
        account: str = "",
    ) -> None:
        raise AssertionError("cf-status 不应调用更新接口")


def _active_zone(domain: str, zone_id: str = "zone-1") -> dict[str, Any]:
    return {
        "id": zone_id,
        "name": domain,
        "status": "active",
        "name_servers": ["ns1.cloudflare.com", "ns2.cloudflare.com"],
        "account": {"id": "acct-1"},
    }


def _settings_entries() -> list[dict[str, Any]]:
    return [
        {"id": "ssl", "value": "flexible"},
        {"id": "always_use_https", "value": "on"},
        {"id": "browser_check", "value": "on"},
        {"id": "speed_brain", "value": "on"},
        {"id": "0rtt", "value": "on"},
        {"id": "early_hints", "value": "on"},
        {"id": "security_level", "value": "medium"},
        {"id": "development_mode", "value": "off"},
    ]


def _dns_and_email_fixture() -> dict[str, Any]:
    records = [
        {
            "type": "A",
            "name": "example.com",
            "content": "198.51.100.30",
            "proxied": True,
            "ttl": 1,
        },
        {
            "type": "A",
            "name": "www.example.com",
            "content": "198.51.100.30",
            "proxied": True,
            "ttl": 1,
        },
        {
            "type": "MX",
            "name": "example.com",
            "content": "route1.mx.cloudflare.net",
            "priority": 10,
        },
        {
            "type": "TXT",
            "name": "example.com",
            "content": "v=spf1 include:_spf.mx.cloudflare.net ~all",
        },
    ]
    return {
        "dns_records": {"zone-1": records},
        "settings": {"zone-1": _settings_entries()},
        "email_settings": {"zone-1": {"enabled": True}},
        "catch_all": {
            "zone-1": {
                "enabled": True,
                "actions": [
                    {"type": "forward", "value": ["inbox@example.org"]}
                ],
            }
        },
        "required_records": {
            "zone-1": [
                {
                    "type": "MX",
                    "name": "example.com",
                    "content": "route1.mx.cloudflare.net",
                    "priority": 10,
                },
                {
                    "type": "TXT",
                    "name": "example.com",
                    "content": "v=spf1 include:_spf.mx.cloudflare.net ~all",
                },
            ]
        },
        "addresses": [{"email": "inbox@example.org", "verified": True}],
    }


def test_cf_status_reports_full_readonly_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    table = tmp_path / "table.csv"
    table.write_text(
        "域名,注册商,数据采集员\n"
        "example.com,飞船,张三\n",
        encoding="utf-8",
    )
    cf_config = tmp_path / "cf_config.json"
    _write_cf_config(cf_config, ["account1"])
    fixture = _dns_and_email_fixture()
    updater = FakeUpdater([_active_zone("example.com")], **fixture)
    provider = FakeRegistrarProvider(
        {"example.com": ("ns1.cloudflare.com", "ns2.cloudflare.com")}
    )
    captured: dict[str, Any] = {}

    def fake_make_updater(account: Any, config: Any, stop_event: Any) -> Any:
        captured["account"] = account["name"]
        return updater

    monkeypatch.setattr(cloudflare, "make_updater", fake_make_updater)
    monkeypatch.setattr(stage_cli, "build_providers", lambda *a, **k: [provider])
    monkeypatch.setattr(
        cf_status,
        "fetch_public_nameservers",
        lambda domain: cf_status.PublicNsResult(
            ("ns1.cloudflare.com", "ns2.cloudflare.com")
        ),
    )
    result_csv = tmp_path / "status.csv"

    code = stage_cli.main(
        [
            "cf-status",
            "--cf-config",
            str(cf_config),
            "--cf-account",
            "account1",
            "--table",
            str(table),
            "--result-csv",
            str(result_csv),
            "--progress-interval",
            "0",
        ]
    )
    output = capsys.readouterr().out
    assert code == 0
    assert "cf-status 阶段汇总" in output
    assert str(result_csv) in output
    assert "域名检查明细（1 个）" in output
    assert (
        "example.com | result=ok | cf_account=- | account=account1 | "
        "zone_status=active"
    ) in output
    assert "NS: cf=ns1.cloudflare.com;ns2.cloudflare.com" in output
    assert "public=ns1.cloudflare.com;ns2.cloudflare.com (match)" in output
    assert "DNS: count=4 | proxy=@=on,www=on | A example.com 198.51.100.30" in output
    assert "EMAIL: enabled=yes | status=enabled | catch_all=yes" in output
    assert "FEATURES: ssl=flexible | always_use_https=on" in output
    assert captured["account"] == "account1"

    rows = _read_csv(result_csv)
    assert len(rows) == 1
    row = rows[0]
    assert set(row) == set(cf_status.CF_STATUS_FIELDS)
    assert row["result"] == "ok"
    assert row["domain"] == "example.com"
    assert row["user"] == "张三"
    assert row["registrar"] == "spaceship"
    assert row["cf_account"] == ""
    assert row["account"] == "account1"
    assert row["zone_id"] == "zone-1"
    assert row["zone_status"] == "active"
    assert row["cf_ns"] == "ns1.cloudflare.com;ns2.cloudflare.com"
    assert row["public_ns"] == "ns1.cloudflare.com;ns2.cloudflare.com"
    assert row["public_ns_status"] == "match"
    assert row["registrar_ns"] == "ns1.cloudflare.com;ns2.cloudflare.com"
    assert row["registrar_ns_provider"] == "spaceship:acct"
    assert row["registrar_ns_status"] == "match"
    assert row["dns_record_count"] == "4"
    assert row["dns_proxy"] == "@=on,www=on"
    assert "A example.com 198.51.100.30 proxied=yes ttl=1" in row["dns_records"]
    assert "MX example.com route1.mx.cloudflare.net" in row["dns_records"]
    assert row["email_routing_enabled"] == "yes"
    assert row["email_routing_status"] == "enabled"
    assert row["email_mode"] == "catch-all"
    assert row["email_prefixes"] == ""
    assert row["email_catch_all_enabled"] == "yes"
    assert row["email_catch_all_targets"] == "inbox@example.org"
    assert row["email_target_verified"] == "inbox@example.org=yes"
    assert row["email_required_dns"] == "present"
    assert row["ssl_mode"] == "flexible"
    assert row["always_use_https"] == "on"
    assert row["browser_check"] == "on"
    assert row["speed_brain"] == "on"
    assert row["0rtt"] == "on"
    assert row["early_hints"] == "on"
    assert row["security_level"] == "medium"
    assert row["development_mode"] == "off"
    assert row["warnings"] == ""
    assert row["errors"] == ""
    assert row["checked_at"]
    assert "update_nameservers" not in updater.calls
    assert "trigger_activation_check" not in updater.calls


def test_account_plan_env_priority_table_column_and_fallbacks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from wp_site_deploy.models import DomainRow

    monkeypatch.setenv("CF_API_TOKEN", "env-token")
    rows = [DomainRow(domain="example.com")]
    plan = cf_status.resolve_status_account_plan(rows)
    assert plan.default_account is not None
    assert plan.default_account["auth_method"] == "token"
    assert plan.default_account["token"] == "env-token"
    assert plan.accounts_by_domain["example.com"] is plan.default_account
    assert plan.config_accounts == []
    assert "环境变量" in plan.source

    cf_config = tmp_path / "cf_config.json"
    _write_cf_config(cf_config, ["account1", "account2"])
    explicit = cf_status.resolve_status_account_plan(
        rows, cf_config=str(cf_config), cf_account="account2"
    )
    assert explicit.default_account is not None
    assert explicit.default_account["name"] == "account2"
    assert explicit.default_account["token"] == "token-account2"

    mixed = cf_status.resolve_status_account_plan(
        [
            DomainRow(domain="named.example", cf_account="account2"),
            DomainRow(domain="blank.example"),
        ],
        cf_config=str(cf_config),
    )
    assert mixed.accounts_by_domain["named.example"]["name"] == "account2"
    assert mixed.default_account is not None
    assert mixed.default_account["name"] == "env"
    assert mixed.accounts_by_domain["blank.example"]["name"] == "env"

    data = json.loads(cf_config.read_text(encoding="utf-8"))
    data["accounts"]["account-env"] = {"cf_api_token": "env-token"}
    cf_config.write_text(json.dumps(data), encoding="utf-8")
    fallback = cf_status.resolve_status_account_plan(
        rows, cf_config=str(cf_config), fallback_other_accounts=True
    )
    assert fallback.default_account is not None
    assert fallback.default_account["name"] == "env"
    assert [item["name"] for item in fallback.config_accounts] == [
        "account1",
        "account2",
        "account-env",
    ]

    named_only = cf_status.resolve_status_account_plan(
        [DomainRow(domain="named.example", cf_account="account2")],
        cf_config=str(cf_config),
    )
    assert named_only.default_account is None
    assert named_only.accounts_by_domain["named.example"]["name"] == "account2"
    assert "CF账号" in named_only.source

    with pytest.raises(ConfigError, match="CF账号 校验失败"):
        cf_status.resolve_status_account_plan(
            [DomainRow(domain="bad.example", cf_account="missing-account")],
            cf_config=str(cf_config),
        )

    monkeypatch.delenv("CF_API_TOKEN")
    monkeypatch.setenv("CF_API_EMAIL", "owner@example.com")
    with pytest.raises(ConfigError, match="凭据不完整"):
        cf_status.resolve_status_account_plan(rows)


def test_cf_status_uses_environment_credentials_and_skip_flags(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    table = tmp_path / "table.csv"
    table.write_text("域名,注册商,数据采集员\nexample.com,,张三\n", encoding="utf-8")
    monkeypatch.setenv("CF_API_TOKEN", "env-token")
    updater = FakeUpdater(
        [_active_zone("example.com")],
        dns_records={"zone-1": _dns_and_email_fixture()["dns_records"]["zone-1"]},
        settings={"zone-1": _settings_entries()},
        email_settings={"zone-1": {"enabled": False}},
    )
    captured: dict[str, Any] = {}

    def fake_make_updater(account: Any, config: Any, stop_event: Any) -> Any:
        captured["account"] = account
        return updater

    monkeypatch.setattr(cloudflare, "make_updater", fake_make_updater)
    result_csv = tmp_path / "env-status.csv"
    code = stage_cli.main(
        [
            "cf-status",
            "--table",
            str(table),
            "--skip-public-ns",
            "--skip-registrar-ns",
            "--summary-only",
            "--result-csv",
            str(result_csv),
            "--progress-interval",
            "0",
        ]
    )
    output = capsys.readouterr().out
    assert code == 0
    assert "cf-status 阶段汇总" in output
    assert "域名检查明细" not in output
    assert "example.com | result=" not in output
    assert captured["account"]["name"] == "env"
    assert captured["account"]["token"] == "env-token"
    row = _read_csv(result_csv)[0]
    assert row["account"] == "env"
    assert row["public_ns_status"] == "skipped:disabled"
    assert row["registrar_ns_status"] == "skipped:disabled"
    assert row["email_routing_status"] == "disabled"
    assert row["result"] == "warn"
    assert "邮箱转发未启用" in row["warnings"]


def test_cf_status_falls_back_to_other_account(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    table = tmp_path / "table.csv"
    table.write_text("域名,注册商,数据采集员\nexample.com,,张三\n", encoding="utf-8")
    cf_config = tmp_path / "cf_config.json"
    _write_cf_config(cf_config, ["account1", "account2"])
    primary = FakeUpdater([])
    fallback_fixture = _dns_and_email_fixture()
    fallback_zone = _active_zone("example.com")
    fallback = FakeUpdater([fallback_zone], **fallback_fixture)
    created: list[str] = []

    def fake_make_updater(account: Any, config: Any, stop_event: Any) -> Any:
        created.append(account["name"])
        return primary if account["name"] == "account1" else fallback

    monkeypatch.setattr(cloudflare, "make_updater", fake_make_updater)
    result_csv = tmp_path / "fallback.csv"
    code = stage_cli.main(
        [
            "cf-status",
            "--cf-config",
            str(cf_config),
            "--cf-account",
            "account1",
            "--fallback-other-accounts",
            "--table",
            str(table),
            "--skip-public-ns",
            "--skip-registrar-ns",
            "--result-csv",
            str(result_csv),
            "--progress-interval",
            "0",
        ]
    )
    assert code == 0
    assert created == ["account1", "account2"]
    row = _read_csv(result_csv)[0]
    assert row["account"] == "account2"
    assert row["zone_status"] == "active"
    assert row["result"] == "ok"
    assert "未在查询的 Cloudflare 账号中找到 zone" not in row["warnings"]


def test_cf_status_missing_zone_and_pending_zone_are_warnings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    table = tmp_path / "table.csv"
    table.write_text(
        "域名,注册商,数据采集员\n"
        "missing.example,,张三\n"
        "pending.example,,李四\n",
        encoding="utf-8",
    )
    cf_config = tmp_path / "cf_config.json"
    _write_cf_config(cf_config, ["account1"])

    pending_zone = {
        "id": "zone-pending",
        "name": "pending.example",
        "status": "pending",
        "name_servers": ["ns1.cloudflare.com", "ns2.cloudflare.com"],
        "account": {"id": "acct-1"},
    }
    updater = FakeUpdater([pending_zone])
    monkeypatch.setattr(
        cloudflare, "make_updater", lambda account, config, stop_event: updater
    )
    monkeypatch.setattr(
        cf_status,
        "fetch_public_nameservers",
        lambda domain: cf_status.PublicNsResult(("old1.example.net", "old2.example.net")),
    )
    result_csv = tmp_path / "missing-pending.csv"
    code = stage_cli.main(
        [
            "cf-status",
            "--cf-config",
            str(cf_config),
            "--cf-account",
            "account1",
            "--table",
            str(table),
            "--skip-registrar-ns",
            "--result-csv",
            str(result_csv),
            "--progress-interval",
            "0",
        ]
    )
    assert code == 0
    rows = {row["domain"]: row for row in _read_csv(result_csv)}
    missing = rows["missing.example"]
    assert missing["result"] == "warn"
    assert missing["zone_status"] == "missing"
    assert missing["account"] == "account1"
    assert "未在 CF 账号 account1 中找到 zone" in missing["warnings"]
    assert missing["errors"] == ""
    pending = rows["pending.example"]
    assert pending["result"] == "warn"
    assert pending["zone_status"] == "pending"
    assert pending["public_ns_status"] == "mismatch"
    assert "公共 DNS 实际 NS 与 CF 分配 NS 不一致" in pending["warnings"]
    assert pending["email_routing_status"] == "skipped:zone-not-active"
    assert "get_email_routing_settings" not in updater.calls


def test_cf_status_read_error_returns_nonzero(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    table = tmp_path / "table.csv"
    table.write_text("域名,数据采集员\nexample.com,张三\n", encoding="utf-8")
    cf_config = tmp_path / "cf_config.json"
    _write_cf_config(cf_config, ["account1"])
    updater = FakeUpdater(
        [_active_zone("example.com")],
        failures={"get_dns_records": "boom"},
    )
    monkeypatch.setattr(
        cloudflare, "make_updater", lambda account, config, stop_event: updater
    )
    result_csv = tmp_path / "error.csv"
    code = stage_cli.main(
        [
            "cf-status",
            "--cf-config",
            str(cf_config),
            "--cf-account",
            "account1",
            "--table",
            str(table),
            "--skip-public-ns",
            "--skip-registrar-ns",
            "--result-csv",
            str(result_csv),
            "--progress-interval",
            "0",
        ]
    )
    assert code == 1
    row = _read_csv(result_csv)[0]
    assert row["result"] == "error"
    assert "dns-records: boom" in row["errors"]


def test_fetch_public_nameservers_falls_back_between_endpoints(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    responses: list[Any] = [
        TimeoutError("blocked"),
        {
            "Status": 0,
            "Answer": [
                {"type": 2, "data": "ns2.cloudflare.com."},
                {"type": 5, "data": "unrelated.example."},
                {"type": 2, "data": "ns1.cloudflare.com."},
            ],
        },
    ]

    def fake_get(url: str, timeout: float) -> dict[str, Any]:
        calls.append(url)
        item = responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(cf_status, "_get_doh_json", fake_get)
    result = cf_status.fetch_public_nameservers("example.com")
    assert result.error == ""
    assert result.nameservers == ("ns1.cloudflare.com", "ns2.cloudflare.com")
    assert len(calls) == 2
    assert "cloudflare-dns.com" in calls[0]
    assert "dns.google" in calls[1]

    monkeypatch.setattr(
        cf_status, "_get_doh_json", lambda url, timeout: {"Status": 3}
    )
    nxdomain = cf_status.fetch_public_nameservers("missing.example")
    assert nxdomain.error == ""
    assert nxdomain.nameservers == ()

    monkeypatch.setattr(
        cf_status,
        "_get_doh_json",
        lambda url, timeout: (_ for _ in ()).throw(TimeoutError("down")),
    )
    failed = cf_status.fetch_public_nameservers("example.com")
    assert failed.nameservers == ()
    assert "cloudflare-dns.com" in failed.error
    assert "dns.google" in failed.error


def test_registrar_lookup_error_marks_row_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    table = tmp_path / "table.csv"
    table.write_text("域名,注册商,数据采集员\nexample.com,飞船,张三\n", encoding="utf-8")
    cf_config = tmp_path / "cf_config.json"
    _write_cf_config(cf_config, ["account1"])
    updater = FakeUpdater(
        [_active_zone("example.com")],
        dns_records={"zone-1": _dns_and_email_fixture()["dns_records"]["zone-1"]},
        settings={"zone-1": _settings_entries()},
        email_settings={"zone-1": {"enabled": False}},
    )
    provider = FakeRegistrarProvider({}, errors={"example.com": "auth failed"})
    monkeypatch.setattr(
        cloudflare, "make_updater", lambda account, config, stop_event: updater
    )
    monkeypatch.setattr(stage_cli, "build_providers", lambda *a, **k: [provider])
    result_csv = tmp_path / "registrar-error.csv"
    code = stage_cli.main(
        [
            "cf-status",
            "--cf-config",
            str(cf_config),
            "--cf-account",
            "account1",
            "--table",
            str(table),
            "--skip-public-ns",
            "--result-csv",
            str(result_csv),
            "--progress-interval",
            "0",
        ]
    )
    assert code == 1
    row = _read_csv(result_csv)[0]
    assert row["registrar_ns_status"] == "error"
    assert row["result"] == "error"
    assert "registrar-ns: spaceship: auth failed" in row["errors"]


def test_cf_status_routes_rows_by_table_cf_account(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    table = tmp_path / "table.csv"
    table.write_text(
        "域名,CF账号,数据采集员\n"
        "alpha.example,account2,张三\n"
        "beta.example,,李四\n",
        encoding="utf-8",
    )
    cf_config = tmp_path / "cf_config.json"
    _write_cf_config(cf_config, ["account1", "account2"])
    updater1 = FakeUpdater(
        [_active_zone("beta.example", "zone-beta")],
        settings={"zone-beta": _settings_entries()},
        email_settings={"zone-beta": {"enabled": False}},
        account_id="acct-1",
    )
    updater2 = FakeUpdater(
        [_active_zone("alpha.example", "zone-alpha")],
        settings={"zone-alpha": _settings_entries()},
        email_settings={"zone-alpha": {"enabled": False}},
        account_id="acct-2",
    )
    by_name = {"account1": updater1, "account2": updater2}
    created: list[str] = []

    def fake_make_updater(account: Any, config: Any, stop_event: Any) -> Any:
        created.append(account["name"])
        return by_name[account["name"]]

    monkeypatch.setattr(cloudflare, "make_updater", fake_make_updater)
    result_csv = tmp_path / "routed.csv"
    code = stage_cli.main(
        [
            "cf-status",
            "--cf-config",
            str(cf_config),
            "--cf-account",
            "account1",
            "--table",
            str(table),
            "--skip-public-ns",
            "--skip-registrar-ns",
            "--summary-only",
            "--result-csv",
            str(result_csv),
            "--progress-interval",
            "0",
        ]
    )
    assert code == 0
    assert sorted(created) == ["account1", "account2"]
    rows = {row["domain"]: row for row in _read_csv(result_csv)}
    assert rows["alpha.example"]["cf_account"] == "account2"
    assert rows["alpha.example"]["account"] == "account2"
    assert rows["alpha.example"]["zone_status"] == "active"
    assert rows["beta.example"]["cf_account"] == ""
    assert rows["beta.example"]["account"] == "account1"
    assert rows["beta.example"]["zone_status"] == "active"
    assert all(row["zone_status"] == "active" for row in rows.values())


def test_cf_status_table_account_mismatch_uses_fallback_with_warning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    table = tmp_path / "table.csv"
    table.write_text(
        "域名,CF账号,数据采集员\n"
        "example.com,account2,张三\n",
        encoding="utf-8",
    )
    cf_config = tmp_path / "cf_config.json"
    _write_cf_config(cf_config, ["account1", "account2"])
    updater1 = FakeUpdater(
        [_active_zone("example.com", "zone-1")],
        settings={"zone-1": _settings_entries()},
        email_settings={"zone-1": {"enabled": False}},
    )
    updater2 = FakeUpdater([])
    by_name = {"account1": updater1, "account2": updater2}
    created: list[str] = []

    def fake_make_updater(account: Any, config: Any, stop_event: Any) -> Any:
        created.append(account["name"])
        return by_name[account["name"]]

    monkeypatch.setattr(cloudflare, "make_updater", fake_make_updater)
    result_csv = tmp_path / "mismatch.csv"
    code = stage_cli.main(
        [
            "cf-status",
            "--cf-config",
            str(cf_config),
            "--table",
            str(table),
            "--fallback-other-accounts",
            "--skip-public-ns",
            "--skip-registrar-ns",
            "--summary-only",
            "--result-csv",
            str(result_csv),
            "--progress-interval",
            "0",
        ]
    )
    assert code == 0
    assert created == ["account2", "account1"]
    row = _read_csv(result_csv)[0]
    assert row["cf_account"] == "account2"
    assert row["account"] == "account1"
    assert row["zone_status"] == "active"
    assert row["result"] == "warn"
    assert "表内 CF账号=account2，实际 zone 位于账号 account1" in row["warnings"]


def test_cf_status_rejects_unknown_table_cf_account(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    table = tmp_path / "table.csv"
    table.write_text(
        "域名,CF账号,数据采集员\n"
        "example.com,bad-account,张三\n",
        encoding="utf-8",
    )
    cf_config = tmp_path / "cf_config.json"
    _write_cf_config(cf_config, ["account1"])

    def fail_make_updater(account: Any, config: Any, stop_event: Any) -> Any:
        raise AssertionError("账号名校验失败时不应初始化 CF 客户端")

    monkeypatch.setattr(cloudflare, "make_updater", fail_make_updater)
    result_csv = tmp_path / "invalid.csv"
    code = stage_cli.main(
        [
            "cf-status",
            "--cf-config",
            str(cf_config),
            "--table",
            str(table),
            "--skip-public-ns",
            "--skip-registrar-ns",
            "--result-csv",
            str(result_csv),
            "--progress-interval",
            "0",
        ]
    )
    output = capsys.readouterr().out
    assert code == 1
    assert "CF账号 校验失败" in output
    assert "bad-account" in output
    assert "account1" in output
    assert not result_csv.exists()


def test_cf_status_parser_requires_table() -> None:
    parser = stage_cli.build_parser()
    with pytest.raises(SystemExit) as exc:
        parser.parse_args(["cf-status"])
    assert exc.value.code == 2


def test_cf_status_normalizes_mx_dot_and_split_dkim_txt() -> None:
    required = [
        {
            "type": "MX",
            "name": "example.com",
            "content": "route1.mx.cloudflare.net.",
            "priority": 10,
        },
        {
            "type": "TXT",
            "name": "cf2024-1._domainkey.example.com",
            "content": '"v=DKIM1; k=rsa; p=ABC"',
        },
    ]
    actual = [
        {
            "type": "MX",
            "name": "example.com",
            "content": "route1.mx.cloudflare.net",
            "priority": 10,
        },
        {
            "type": "TXT",
            "name": "cf2024-1._domainkey.example.com",
            "content": '"v=DKIM1; k=rsa; " "p=ABC"',
        },
    ]
    assert {cf_status._normalize_record_key(item) for item in required} == {
        cf_status._normalize_record_key(item) for item in actual
    }


def test_cf_status_missing_speed_brain_setting_is_not_warned() -> None:
    settings = [
        entry
        for entry in _settings_entries()
        if entry.get("id") != "speed_brain"
    ]
    updater = FakeUpdater(
        [_active_zone("example.com")],
        dns_records={"zone-1": []},
        settings={"zone-1": settings},
    )
    row = cf_status.CfStatusRow(domain="example.com", zone_status="active")
    cf_status._fetch_dns_and_settings(row, updater, "zone-1", "example.com")
    assert row.speed_brain == ""
    assert row.warnings == []


def _managed_prefix_rule(
    prefix: str,
    domain: str = "example.com",
    target: str = "inbox@example.org",
) -> dict[str, Any]:
    return {
        "id": f"rule-{prefix}",
        "name": f"wp-site:prefix:{prefix}",
        "enabled": True,
        "matchers": [
            {"type": "literal", "field": "to", "value": f"{prefix}@{domain}"}
        ],
        "actions": [{"type": "forward", "value": [target]}],
    }


def _prefix_only_fixture(
    rules: list[dict[str, Any]],
) -> dict[str, Any]:
    fixture = _dns_and_email_fixture()
    fixture["catch_all"] = {
        "zone-1": {
            "enabled": False,
            "actions": [{"type": "forward", "value": ["inbox@example.org"]}],
        }
    }
    fixture["rules"] = {"zone-1": rules}
    return fixture


def test_cf_status_verifies_prefix_only_managed_rules(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    table = tmp_path / "table.csv"
    table.write_text(
        '域名,邮箱前缀\nexample.com,"support,contact"\n',
        encoding="utf-8",
    )
    cf_config = tmp_path / "cf_config.json"
    _write_cf_config(cf_config, ["account1"])
    updater = FakeUpdater(
        [_active_zone("example.com")],
        **_prefix_only_fixture(
            [_managed_prefix_rule("support"), _managed_prefix_rule("contact")]
        ),
    )
    monkeypatch.setattr(
        cloudflare, "make_updater", lambda account, config, stop_event: updater
    )
    result_csv = tmp_path / "prefix-only.csv"
    code = stage_cli.main(
        [
            "cf-status",
            "--cf-config",
            str(cf_config),
            "--cf-account",
            "account1",
            "--table",
            str(table),
            "--skip-public-ns",
            "--skip-registrar-ns",
            "--result-csv",
            str(result_csv),
            "--progress-interval",
            "0",
        ]
    )
    assert code == 0
    row = _read_csv(result_csv)[0]
    assert row["result"] == "ok"
    assert row["email_mode"] == "prefix-only"
    assert row["email_prefixes"] == "contact,support"
    assert row["email_catch_all_enabled"] == "no"
    assert row["email_target_verified"] == "inbox@example.org=yes"
    assert row["warnings"] == ""
    assert row["errors"] == ""


def test_cf_status_prefix_mismatch_and_non_managed_conflict_warn(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    table = tmp_path / "table.csv"
    table.write_text(
        '域名,邮箱前缀\nexample.com,"support,contact"\n',
        encoding="utf-8",
    )
    cf_config = tmp_path / "cf_config.json"
    _write_cf_config(cf_config, ["account1"])
    non_managed = {
        "id": "rule-sales",
        "name": "manual sales rule",
        "enabled": True,
        "matchers": [
            {"type": "literal", "field": "to", "value": "sales@example.com"}
        ],
        "actions": [{"type": "forward", "value": ["inbox@example.org"]}],
    }
    updater = FakeUpdater(
        [_active_zone("example.com")],
        **_prefix_only_fixture(
            [
                _managed_prefix_rule("support"),
                _managed_prefix_rule("old"),
                non_managed,
            ]
        ),
    )
    monkeypatch.setattr(
        cloudflare, "make_updater", lambda account, config, stop_event: updater
    )
    result_csv = tmp_path / "prefix-mismatch.csv"
    code = stage_cli.main(
        [
            "cf-status",
            "--cf-config",
            str(cf_config),
            "--cf-account",
            "account1",
            "--table",
            str(table),
            "--skip-public-ns",
            "--skip-registrar-ns",
            "--result-csv",
            str(result_csv),
            "--progress-interval",
            "0",
        ]
    )
    assert code == 0
    row = _read_csv(result_csv)[0]
    assert row["result"] == "warn"
    assert row["email_mode"] == "custom"
    assert row["email_prefixes"] == "old,support"
    assert row["email_target_verified"] == "inbox@example.org=yes"
    assert "邮箱转发缺少已启用的托管前缀规则: contact" in row["warnings"]
    assert "存在不在期望前缀名单中的已启用托管规则: old" in row["warnings"]
    assert (
        "存在启用的非托管命名规则，无法保证仅接受指定前缀: sales@example.com"
        in row["warnings"]
    )


def test_cf_status_uses_default_email_prefixes_from_cf_config_and_option(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    table = tmp_path / "table.csv"
    table.write_text("域名\nexample.com\n", encoding="utf-8")
    cf_config = tmp_path / "cf_config.json"
    _write_cf_config(cf_config, ["account1"])
    data = json.loads(cf_config.read_text(encoding="utf-8"))
    data["default_email_prefixes"] = "support"
    cf_config.write_text(json.dumps(data), encoding="utf-8")
    updater = FakeUpdater(
        [_active_zone("example.com")],
        **_prefix_only_fixture([_managed_prefix_rule("support")]),
    )
    monkeypatch.setattr(
        cloudflare, "make_updater", lambda account, config, stop_event: updater
    )
    result_csv = tmp_path / "default-prefix.csv"
    code = stage_cli.main(
        [
            "cf-status",
            "--cf-config",
            str(cf_config),
            "--cf-account",
            "account1",
            "--table",
            str(table),
            "--skip-public-ns",
            "--skip-registrar-ns",
            "--result-csv",
            str(result_csv),
            "--progress-interval",
            "0",
        ]
    )
    assert code == 0
    row = _read_csv(result_csv)[0]
    assert row["result"] == "ok"
    assert row["email_mode"] == "prefix-only"
    assert row["email_prefixes"] == "support"
    assert row["warnings"] == ""

    defaults = tmp_path / "defaults.json"
    defaults.write_text(
        json.dumps({"default_email_prefixes": "support,contact"}),
        encoding="utf-8",
    )
    override_csv = tmp_path / "defaults-prefix.csv"
    code = stage_cli.main(
        [
            "cf-status",
            "--cf-config",
            str(cf_config),
            "--cf-defaults",
            str(defaults),
            "--cf-account",
            "account1",
            "--table",
            str(table),
            "--skip-public-ns",
            "--skip-registrar-ns",
            "--result-csv",
            str(override_csv),
            "--progress-interval",
            "0",
        ]
    )
    assert code == 0
    override_row = _read_csv(override_csv)[0]
    assert override_row["result"] == "warn"
    assert (
        "邮箱转发缺少已启用的托管前缀规则: contact"
        in override_row["warnings"]
    )


def test_cf_status_warns_when_forward_target_uses_same_zone(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    table = tmp_path / "table.csv"
    table.write_text("域名\nexample.com\n", encoding="utf-8")
    cf_config = tmp_path / "cf_config.json"
    _write_cf_config(cf_config, ["account1"])
    fixture = _dns_and_email_fixture()
    fixture["catch_all"] = {
        "zone-1": {
            "enabled": True,
            "actions": [{"type": "forward", "value": ["root@example.com"]}],
        }
    }
    fixture["rules"] = {
        "zone-1": [_managed_prefix_rule("support", target="alias@example.com")]
    }
    fixture["addresses"] = [
        {"email": "root@example.com", "verified": True},
        {"email": "alias@example.com", "verified": True},
    ]
    updater = FakeUpdater([_active_zone("example.com")], **fixture)
    monkeypatch.setattr(
        cloudflare, "make_updater", lambda account, config, stop_event: updater
    )
    result_csv = tmp_path / "same-zone-target.csv"
    code = stage_cli.main(
        [
            "cf-status",
            "--cf-config",
            str(cf_config),
            "--cf-account",
            "account1",
            "--table",
            str(table),
            "--skip-public-ns",
            "--skip-registrar-ns",
            "--result-csv",
            str(result_csv),
            "--progress-interval",
            "0",
        ]
    )
    assert code == 0
    row = _read_csv(result_csv)[0]
    assert row["result"] == "warn"
    assert "当前域名下的地址" in row["warnings"]
    assert "转发循环" in row["warnings"]
    assert "root@example.com" in row["warnings"]
    assert "alias@example.com" in row["warnings"]


def test_cf_status_prefix_expected_but_catch_all_enabled_warns(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    table = tmp_path / "table.csv"
    table.write_text(
        "域名,邮箱前缀\nexample.com,support\n",
        encoding="utf-8",
    )
    cf_config = tmp_path / "cf_config.json"
    _write_cf_config(cf_config, ["account1"])
    updater = FakeUpdater(
        [_active_zone("example.com")],
        **_dns_and_email_fixture(),
    )
    monkeypatch.setattr(
        cloudflare, "make_updater", lambda account, config, stop_event: updater
    )
    result_csv = tmp_path / "catch-all-expected-prefix.csv"
    code = stage_cli.main(
        [
            "cf-status",
            "--cf-config",
            str(cf_config),
            "--cf-account",
            "account1",
            "--table",
            str(table),
            "--skip-public-ns",
            "--skip-registrar-ns",
            "--result-csv",
            str(result_csv),
            "--progress-interval",
            "0",
        ]
    )
    assert code == 0
    row = _read_csv(result_csv)[0]
    assert row["result"] == "warn"
    assert row["email_mode"] == "catch-all"
    assert "期望邮箱前缀白名单（support），但 catch-all 仍处于启用状态" in row["warnings"]
