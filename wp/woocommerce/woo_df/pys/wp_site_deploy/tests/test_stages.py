from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any

import pytest

from wp_site_deploy.errors import ConfigError
from wp_site_deploy.logging_utils import StageLogger
from wp_site_deploy.models import ZoneState
from wp_site_deploy.stages import activation, bt, cloudflare, spaceship


def _logger(stage: str) -> StageLogger:
    logger = logging.getLogger("wp_site_deploy.tests")
    logger.addHandler(logging.NullHandler())
    return StageLogger(logger, stage)


class FakeCloudflareUpdater:
    def __init__(self, zones: dict[str, dict[str, Any]] | None = None):
        self.zones = dict(zones or {})
        self.dns_calls: list[tuple[str, str, str, str]] = []
        self.create_calls: list[str] = []

    def get_all_zones(self) -> list[dict[str, Any]]:
        return [dict(zone) for zone in self.zones.values()]

    def get_zone_by_name(self, domain: str) -> dict[str, Any] | None:
        return self.zones.get(domain)

    def create_zone(self, domain: str) -> dict[str, Any]:
        self.create_calls.append(domain)
        zone = {
            "id": f"id-{domain}",
            "name": domain,
            "status": "pending",
            "name_servers": ["ns1.example.net", "ns2.example.net"],
        }
        self.zones[domain] = zone
        return {"result": zone}

    def get_zone(self, zone_id: str) -> dict[str, Any]:
        for zone in self.zones.values():
            if zone.get("id") == zone_id:
                return {"result": zone}
        return {"result": {}}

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
        return ("added", "")


def _cf_config() -> cloudflare.CloudflareConfig:
    return cloudflare.CloudflareConfig(
        config_path=Path("cf_config.csv"),
        account_selector="account1",
        workers=3,
        rate_interval=0.0,
    )


def test_cloudflare_pick_account() -> None:
    accounts = [
        {"name": "account1", "email": "one@example.com"},
        {"name": "account2", "email": "two@example.com"},
    ]
    assert cloudflare.pick_account(accounts, "account2")["name"] == "account2"
    assert cloudflare.pick_account(accounts, "two@example.com")["name"] == "account2"
    assert cloudflare.pick_account(accounts, "2")["name"] == "account2"
    with pytest.raises(ConfigError):
        cloudflare.pick_account(accounts, "missing")


def test_plan_row_accounts_uses_table_column_and_default_selector() -> None:
    from wp_site_deploy.models import DomainRow

    accounts = [
        {"name": "account1", "email": "one@example.com"},
        {"name": "account2", "email": "two@example.com"},
    ]
    rows = [
        DomainRow(domain="a.example.com", cf_account="account2"),
        DomainRow(domain="b.example.com"),
        DomainRow(domain="c.example.com", cf_account="ACCOUNT2"),
    ]
    plan = cloudflare.plan_row_accounts(rows, accounts, "account1")
    assert plan.accounts_by_domain["a.example.com"]["name"] == "account2"
    assert plan.accounts_by_domain["b.example.com"]["name"] == "account1"
    assert plan.accounts_by_domain["c.example.com"]["name"] == "account2"
    assert plan.default_account is not None
    assert plan.default_account["name"] == "account1"
    assert [account["name"] for account in plan.ordered_accounts] == [
        "account2",
        "account1",
    ]

    named_only = cloudflare.plan_row_accounts(
        [DomainRow(domain="a.example.com", cf_account="account2")],
        accounts,
        "missing-default",
    )
    assert named_only.default_account is None
    assert named_only.accounts_by_domain["a.example.com"]["name"] == "account2"

    with pytest.raises(ConfigError, match="CF账号 校验失败"):
        cloudflare.plan_row_accounts(
            [DomainRow(domain="bad.example.com", cf_account="missing")],
            accounts,
            "account1",
        )


def test_plan_row_accounts_allows_empty_default_when_rows_have_cf_account() -> None:
    from wp_site_deploy.models import DomainRow

    accounts = [
        {"name": "account1", "email": "one@example.com"},
        {"name": "account2", "email": "two@example.com"},
    ]
    rows = [
        DomainRow(domain="a.example.com", cf_account="account2"),
        DomainRow(domain="b.example.com", cf_account="account1"),
    ]
    plan = cloudflare.plan_row_accounts(rows, accounts, "")
    assert plan.default_account is None
    assert plan.used_default is False
    assert plan.accounts_by_domain["a.example.com"]["name"] == "account2"
    assert plan.accounts_by_domain["b.example.com"]["name"] == "account1"

    mixed = [
        DomainRow(domain="a.example.com", cf_account="account2"),
        DomainRow(domain="b.example.com"),
    ]
    with pytest.raises(ConfigError, match="未填写 cf_account"):
        cloudflare.plan_row_accounts(mixed, accounts, "")


def test_plan_row_accounts_empty_default_requires_cf_account_for_blank_rows() -> None:
    from wp_site_deploy.models import DomainRow

    accounts = [{"name": "account1", "email": "one@example.com"}]
    rows = [DomainRow(domain="a.example.com")]
    with pytest.raises(ConfigError, match="--cf-account"):
        cloudflare.plan_row_accounts(rows, accounts, "")


def test_cloudflare_prepare_with_empty_default_uses_row_accounts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from wp_site_deploy.models import DomainRow

    accounts = [
        {
            "name": "account1",
            "auth_method": "token",
            "token": "token-account1",
            "email": None,
            "key": None,
        },
        {
            "name": "account2",
            "auth_method": "token",
            "token": "token-account2",
            "email": None,
            "key": None,
        },
    ]
    updaters = {
        "account1": FakeCloudflareUpdater(),
        "account2": FakeCloudflareUpdater(),
    }
    monkeypatch.setattr(cloudflare, "load_accounts", lambda path: accounts)
    monkeypatch.setattr(
        cloudflare,
        "make_updater",
        lambda account, config, stop_event: updaters[account["name"]],
    )
    config = cloudflare.CloudflareConfig(
        config_path=Path("cf_config.csv"),
        account_selector="",
        workers=2,
        rate_interval=0.0,
    )
    rows = [
        DomainRow(domain="a.example.com", cf_account="account2"),
        DomainRow(domain="b.example.com", cf_account="account1"),
    ]
    context = cloudflare.prepare(rows, config, threading.Event(), _logger("CF"))
    states = {state.domain: state for state in context.states}
    assert states["a.example.com"].cf_account == "account2"
    assert states["b.example.com"].cf_account == "account1"
    assert set(context.updaters) == {"account1", "account2"}


def test_cloudflare_prepare_and_apply_route_rows_by_cf_account(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from wp_site_deploy.models import DomainRow

    accounts = [
        {
            "name": "account1",
            "auth_method": "token",
            "token": "token-account1",
            "email": None,
            "key": None,
        },
        {
            "name": "account2",
            "auth_method": "token",
            "token": "token-account2",
            "email": None,
            "key": None,
        },
    ]
    updater1 = FakeCloudflareUpdater(
        {
            "b.example.com": {
                "id": "id-b",
                "name": "b.example.com",
                "status": "active",
                "name_servers": ["ns1.example.net", "ns2.example.net"],
            }
        }
    )
    updater2 = FakeCloudflareUpdater()
    updaters_by_name = {"account1": updater1, "account2": updater2}
    monkeypatch.setattr(cloudflare, "load_accounts", lambda path: accounts)
    monkeypatch.setattr(
        cloudflare,
        "make_updater",
        lambda account, config, stop_event: updaters_by_name[account["name"]],
    )
    rows = [
        DomainRow(domain="a.example.com", cf_account="account2"),
        DomainRow(domain="b.example.com"),
        DomainRow(domain="c.example.com", cf_account="account2"),
    ]
    context = cloudflare.prepare(
        rows, _cf_config(), threading.Event(), _logger("CF")
    )
    states = {state.domain: state for state in context.states}
    assert states["a.example.com"].cf_account == "account2"
    assert states["a.example.com"].zone_action == "would-create"
    assert states["b.example.com"].cf_account == "account1"
    assert states["b.example.com"].zone_action == "reused"
    assert states["b.example.com"].zone_id == "id-b"
    assert states["c.example.com"].cf_account == "account2"
    assert set(context.updaters) == {"account1", "account2"}
    assert set(context.accounts) == {"account1", "account2"}

    cloudflare.apply(
        context,
        reverse_ip="198.51.100.30",
        config=_cf_config(),
        logger=_logger("CF"),
    )
    assert updater1.create_calls == []
    assert sorted(updater2.create_calls) == ["a.example.com", "c.example.com"]
    assert {call[0] for call in updater1.dns_calls} == {"b.example.com"}
    assert {call[0] for call in updater2.dns_calls} == {
        "a.example.com",
        "c.example.com",
    }


def test_cloudflare_apply_creates_and_reuses() -> None:
    existing = {
        "id": "id-existing.com",
        "name": "existing.com",
        "status": "active",
        "name_servers": ["ns1.example.net", "ns2.example.net"],
    }
    updater = FakeCloudflareUpdater({"existing.com": existing})
    states = [
        ZoneState(
            domain="existing.com",
            zone_id="id-existing.com",
            zone_action="reused",
            nameservers=("ns1.example.net", "ns2.example.net"),
        ),
        ZoneState(domain="new.com", zone_action="would-create"),
    ]
    context = cloudflare.CloudflareContext(
        updater=updater, account={"name": "account1"}, states=states
    )
    cloudflare.apply(
        context,
        reverse_ip="198.51.100.30",
        config=_cf_config(),
        logger=_logger("CF"),
    )

    assert updater.create_calls == ["new.com"]
    assert states[0].zone_action == "reused"
    assert states[1].zone_action == "created"
    assert states[1].zone_id == "id-new.com"
    assert states[1].nameservers == ("ns1.example.net", "ns2.example.net")
    assert sorted((call[0], call[1]) for call in updater.dns_calls) == [
        ("existing.com", "@"),
        ("existing.com", "www"),
        ("new.com", "@"),
        ("new.com", "www"),
    ]
    assert all(call[2] == "A" for call in updater.dns_calls)
    assert all(call[3] == "198.51.100.30" for call in updater.dns_calls)


def test_cloudflare_apply_stops_creating_zones_after_1118_limit() -> None:
    class LimitUpdater(FakeCloudflareUpdater):
        def __init__(self, allowed: int):
            super().__init__()
            self.allowed = allowed

        def create_zone(self, domain: str) -> dict[str, Any]:
            self.create_calls.append(domain)
            if len(self.create_calls) > self.allowed:
                raise RuntimeError(
                    "zone: HTTP 429: {\"success\":false,\"errors\":[{\"code\":1118,"
                    "\"message\":\"You have exceeded the limit for adding zones. "
                    "Please activate some zones.\"}]}"
                )
            zone = {
                "id": f"id-{domain}",
                "name": domain,
                "status": "pending",
                "name_servers": ["ns1.example.net", "ns2.example.net"],
            }
            self.zones[domain] = zone
            return {"result": zone}

    updater = LimitUpdater(allowed=1)
    states = [
        ZoneState(
            domain=f"d{index}.example.com",
            cf_account="account1",
            zone_action="would-create",
        )
        for index in range(4)
    ]
    context = cloudflare.CloudflareContext(
        updater=updater,
        account={"name": "account1"},
        states=states,
        updaters={"account1": updater},
        accounts={"account1": {"name": "account1"}},
    )
    config = cloudflare.CloudflareConfig(
        config_path=Path("cf_config.csv"),
        account_selector="account1",
        workers=1,
        rate_interval=0.0,
    )
    cloudflare.apply(
        context,
        reverse_ip="198.51.100.30",
        config=config,
        logger=_logger("CF"),
    )

    assert updater.create_calls == ["d0.example.com", "d1.example.com"]
    assert states[0].zone_action == "created"
    assert states[1].zone_action == "error"
    assert "1118" in states[1].error_text()
    assert states[2].zone_action == "skipped-zone-limit"
    assert states[3].zone_action == "skipped-zone-limit"
    assert "1118" in states[2].error_text()
    assert len(updater.dns_calls) == 2
    assert cloudflare.is_zone_limit_error(
        RuntimeError('{"code":1118,"message":"You have exceeded the limit for adding zones."}')
    )
    assert not cloudflare.is_zone_limit_error(RuntimeError("HTTP 429 rate limited"))


def test_cloudflare_apply_logs_each_dns_record_by_default(caplog) -> None:
    existing = {
        "id": "id-example.com",
        "name": "example.com",
        "status": "pending",
        "name_servers": ["ns1.example.net", "ns2.example.net"],
    }
    updater = FakeCloudflareUpdater({"example.com": existing})
    states = [
        ZoneState(
            domain="example.com",
            zone_id="id-example.com",
            zone_action="reused",
            nameservers=("ns1.example.net", "ns2.example.net"),
        )
    ]
    context = cloudflare.CloudflareContext(
        updater=updater, account={"name": "account1"}, states=states
    )
    with caplog.at_level(logging.INFO, logger="wp_site_deploy.tests"):
        cloudflare.apply(
            context,
            reverse_ip="198.51.100.30",
            config=_cf_config(),
            logger=_logger("CF"),
        )
    messages = [record.getMessage() for record in caplog.records]
    assert any(
        "example.com DNS A @ -> 198.51.100.30 [added]" in message
        for message in messages
    )
    assert any(
        "example.com DNS A www -> 198.51.100.30 [added]" in message
        for message in messages
    )


def test_cloudflare_apply_include_wildcard_is_opt_in() -> None:
    updater = FakeCloudflareUpdater(
        {
            "example.com": {
                "id": "id-example.com",
                "name": "example.com",
                "status": "active",
                "name_servers": ["ns1.example.net", "ns2.example.net"],
            }
        }
    )
    state = ZoneState(
        domain="example.com",
        zone_id="id-example.com",
        zone_action="reused",
        nameservers=("ns1.example.net", "ns2.example.net"),
    )
    context = cloudflare.CloudflareContext(
        updater=updater, account={"name": "account1"}, states=[state]
    )
    config = cloudflare.CloudflareConfig(
        config_path=Path("cf_config.csv"),
        account_selector="account1",
        workers=1,
        rate_interval=0.0,
        include_wildcard=True,
    )
    cloudflare.apply(
        context,
        reverse_ip="198.51.100.30",
        config=config,
        logger=_logger("CF"),
    )
    assert [call[1] for call in updater.dns_calls] == ["@", "www", "*"]
    assert cloudflare.dns_record_names(_cf_config()) == ("@", "www")
    assert cloudflare.dns_record_names(config) == ("@", "www", "*")


def test_provision_dns_record_names_follow_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[list[str]] = []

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
            created.append([record["name"] for record in options.records])
            return {
                "activation": "skipped",
                "record_status": "ok",
                "email_status": "skipped",
                "ssl_status": "skipped",
                "security_status": "skipped",
                "error": "",
            }

    monkeypatch.setattr(cloudflare.deps, "cloudflare", lambda: FakeCloudflareModule)
    state = ZoneState(domain="example.com", zone_id="id-example.com")
    cloudflare.provision_with_updater(
        updater=object(),
        states=[state],
        config=_cf_config(),
        reverse_ip="198.51.100.30",
        logger=_logger("PROVISION"),
    )
    with_wildcard = cloudflare.CloudflareConfig(
        config_path=Path("cf_config.csv"),
        account_selector="account1",
        workers=1,
        rate_interval=0.0,
        include_wildcard=True,
    )
    cloudflare.provision_with_updater(
        updater=object(),
        states=[state],
        config=with_wildcard,
        reverse_ip="198.51.100.30",
        logger=_logger("PROVISION"),
    )
    assert created == [["@", "www"], ["@", "www", "*"]]


class FakeSpaceshipClient:
    account = "account1"

    def __init__(self) -> None:
        self.updates: list[tuple[str, tuple[str, ...], str | None]] = []
        self.nameservers: dict[str, list[str] | None] = {}

    def get_nameservers(self, domain: str) -> dict[str, Any] | None:
        hosts = self.nameservers.get(domain)
        if hosts is None:
            return None
        return {"provider": "custom", "hosts": hosts}

    def for_account(self, account: str) -> FakeSpaceshipClient:
        return self

    def get_domain_from_all_accounts(self, domain: str) -> dict[str, Any] | None:
        return None

    def update_nameservers(
        self,
        domain: str,
        provider: str,
        hosts: list[str],
        account: str | None = None,
    ) -> dict[str, Any]:
        self.updates.append((domain, tuple(hosts), account))
        self.nameservers[domain] = list(hosts)
        return {"ok": True}


def test_spaceship_update_nameservers() -> None:
    client = FakeSpaceshipClient()
    client.nameservers["unchanged.com"] = ["ns1.example.net", "ns2.example.net"]
    client.nameservers["changed.com"] = ["old1.example.net", "old2.example.net"]
    states = [
        ZoneState(
            domain="unchanged.com",
            nameservers=("ns1.example.net", "ns2.example.net"),
        ),
        ZoneState(
            domain="changed.com",
            nameservers=("ns1.example.net", "ns2.example.net"),
        ),
        ZoneState(domain="missing.com", nameservers=("ns1.example.net", "ns2.example.net")),
        ZoneState(domain="no-ns.com"),
    ]
    spaceship.update_nameservers(
        client=client,
        states=states,
        config=spaceship.SpaceshipConfig(
            config_path=Path("spaceship.csv"), workers=3
        ),
        logger=_logger("NS"),
    )

    assert states[0].ns_action == "unchanged"
    assert states[1].ns_action == "updated"
    assert states[2].ns_action == "manual"
    assert states[2].errors == []
    assert states[3].ns_action == "skipped"
    assert client.updates == [
        (
            "changed.com",
            ("ns1.example.net", "ns2.example.net"),
            "account1",
        )
    ]


class FakeBtClient:
    def __init__(self) -> None:
        self.sites: list[tuple[str, str]] = []
        self.rewrites: list[tuple[str, str]] = []
        self.list_calls = 0
        self.add_kwargs: list[dict[str, Any]] = []

    def get_sites(self, limit: int = 0, **_: Any) -> list[dict[str, Any]]:
        self.list_calls += 1
        return [{"name": "exists.com"}]

    def add_site(self, webname: dict[str, Any], path: str, **kwargs: Any) -> dict[str, Any]:
        domain = str(webname.get("domain"))
        self.sites.append((domain, path))
        self.add_kwargs.append(kwargs)
        if domain == "exists.com":
            return {"status": False, "msg": "站点已存在"}
        if domain == "bad.com":
            raise RuntimeError("boom")
        return {"status": True}

    def set_filebody(self, path: str, content: str) -> dict[str, Any]:
        self.rewrites.append((path, content))
        return {"status": True}


def test_bt_create_sites_prechecks_existing_without_rewrite() -> None:
    client = FakeBtClient()
    states = [
        ZoneState(domain="example.com", user="张三"),
        ZoneState(domain="exists.com", user="李四"),
        ZoneState(domain="bad.com", user="王五"),
        ZoneState(domain="no-user.com", user=""),
    ]
    bt.create_sites(
        client=client,
        states=states,
        config=bt.BtConfig(
            server=bt.ServerInfo(
                name="server2",
                ip="192.0.2.20",
                reverse_ip="198.51.100.30",
                bt_panel="http://192.0.2.20:8888",
                bt_key="key",
            ),
            workers=2,
            interval=0,
            team_mapping={"张三": "zs"},
        ),
        logger=_logger("BT"),
    )

    assert client.list_calls == 1
    assert states[0].bt_status == "created"
    assert states[1].bt_status == "exists"
    assert states[2].bt_status == "error"
    assert states[3].bt_status == "skipped"
    assert ("example.com", "/www/wwwroot/zs/example.com/wordpress") in client.sites
    assert all(domain != "exists.com" for domain, _ in client.sites)
    assert client.add_kwargs[0]["php_version"] == "85"
    rewrite_domains = {Path(path).stem for path, _ in client.rewrites}
    assert rewrite_domains == {"example.com"}


class FakeBtClientWithPhp(FakeBtClient):
    def __init__(self, versions: list[dict[str, Any]]) -> None:
        super().__init__()
        self._versions = versions

    def get_phpversion(self) -> list[dict[str, Any]]:
        return self._versions


def test_bt_create_sites_uses_highest_installed_php_when_default_missing() -> None:
    client = FakeBtClientWithPhp(
        [
            {"version": "00", "name": "纯静态", "status": True},
            {"version": "74", "name": "PHP-74", "status": True},
            {"version": "82", "name": "PHP-82", "status": True},
        ]
    )
    state = ZoneState(domain="example.org", user="张三")
    bt.create_sites(
        client=client,
        states=[state],
        config=bt.BtConfig(
            server=bt.ServerInfo(
                name="server2",
                ip="192.0.2.20",
                reverse_ip="198.51.100.30",
                bt_panel="http://192.0.2.20:8888",
                bt_key="key",
            ),
            workers=1,
            interval=0,
            team_mapping={"张三": "zs"},
        ),
        logger=_logger("BT"),
    )

    assert state.bt_status == "created"
    assert client.add_kwargs[0]["php_version"] == "82"
    assert bt.resolve_php_version(client, _logger("BT")) == "82"


def test_bt_create_sites_uses_configured_php_version_when_installed() -> None:
    client = FakeBtClientWithPhp(
        [
            {"version": "74", "name": "PHP-74", "status": True},
            {"version": "85", "name": "PHP-85", "status": True},
        ]
    )
    state = ZoneState(domain="example.net", user="张三")
    bt.create_sites(
        client=client,
        states=[state],
        config=bt.BtConfig(
            server=bt.ServerInfo(
                name="server2",
                ip="192.0.2.20",
                reverse_ip="198.51.100.30",
                bt_panel="http://192.0.2.20:8888",
                bt_key="key",
            ),
            workers=1,
            interval=0,
            team_mapping={"张三": "zs"},
            php_version="7.4",
        ),
        logger=_logger("BT"),
    )

    assert state.bt_status == "created"
    assert client.add_kwargs[0]["php_version"] == "74"
    assert bt.resolve_php_version(client, _logger("BT"), "7.4") == "74"


class FakeActivationUpdater:
    def __init__(self, statuses: list[str]):
        self.statuses = statuses
        self.calls = 0

    def get_zone(self, zone_id: str) -> dict[str, Any]:
        index = min(self.calls, len(self.statuses) - 1)
        self.calls += 1
        return {"result": {"id": zone_id, "status": self.statuses[index]}}


def test_activation_returns_true_when_all_active() -> None:
    updater = FakeActivationUpdater(["pending", "active"])
    state = ZoneState(domain="example.com", zone_id="id-1")
    ok = activation.wait_for_activation(
        updater=updater,
        states=[state],
        config=activation.ActivationConfig(
            retry_gap=0, max_retries=2, wait_basic=0, workers=1
        ),
        logger=_logger("ACTIVATE"),
        stop_event=threading.Event(),
    )
    assert ok is True
    assert state.activation == "active"


def test_split_activation_targets_skips_ns_errors() -> None:
    from wp_site_deploy.pipeline import split_activation_targets

    error_state = ZoneState(
        domain="error.example.com", zone_id="zone-1", ns_action="error"
    )
    blocked_state = ZoneState(
        domain="blocked.example.com", zone_id="zone-2", ns_action="blocked"
    )
    updated_state = ZoneState(
        domain="ok.example.com", zone_id="zone-3", ns_action="updated"
    )
    manual_state = ZoneState(
        domain="manual.example.com", zone_id="zone-4", ns_action="manual"
    )
    wait, skipped = split_activation_targets(
        [error_state, blocked_state, updated_state, manual_state]
    )
    assert wait == [updated_state, manual_state]
    assert skipped == [error_state, blocked_state]
    assert error_state.activation == "skipped:ns-error"
    assert blocked_state.activation == "skipped:ns-blocked"
    assert updated_state.activation == "skipped"
    assert manual_state.activation == "skipped"


def test_reconcile_active_ns_states_clears_unverified_when_active() -> None:
    from wp_site_deploy.pipeline import reconcile_active_ns_states

    active = ZoneState(
        domain="active.example.com",
        zone_id="zone-1",
        nameservers=("ns1.example.net", "ns2.example.net"),
        ns_action="unverified",
        activation="active",
    )
    active.add_error("ns: 写入请求已成功，但回读失败")
    active.add_error("provision: other")
    pending = ZoneState(
        domain="pending.example.com",
        zone_id="zone-2",
        nameservers=("ns1.example.net", "ns2.example.net"),
        ns_action="unverified",
        activation="pending:pending",
    )
    pending.add_error("ns: 尚未确认")
    reconciled = reconcile_active_ns_states([active, pending])
    assert reconciled == [active]
    assert active.ns_action == "updated"
    assert active.errors == ["provision: other"]
    assert pending.ns_action == "unverified"
    assert pending.errors == ["ns: 尚未确认"]


def test_activation_reports_timeout() -> None:
    updater = FakeActivationUpdater(["pending"])
    state = ZoneState(domain="example.com", zone_id="id-1")
    ok = activation.wait_for_activation(
        updater=updater,
        states=[state],
        config=activation.ActivationConfig(
            retry_gap=0, max_retries=1, wait_basic=0, workers=1
        ),
        logger=_logger("ACTIVATE"),
        stop_event=threading.Event(),
    )
    assert ok is False
    assert state.activation.startswith("pending:")


def test_provision_with_updater_uses_per_account_updaters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[Any, str]] = []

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
            calls.append((updater, zone_id))
            return {
                "activation": "skipped",
                "record_status": "ok",
                "email_status": "skipped",
                "ssl_status": "skipped",
                "security_status": "skipped",
                "error": "",
            }

    monkeypatch.setattr(cloudflare.deps, "cloudflare", lambda: FakeCloudflareModule)
    default_updater = object()
    updater_a = object()
    updater_b = object()
    states = [
        ZoneState(
            domain="a.example.com", zone_id="zone-a", cf_account="account1"
        ),
        ZoneState(
            domain="b.example.com", zone_id="zone-b", cf_account="account2"
        ),
    ]
    cloudflare.provision_with_updater(
        updater=default_updater,
        updaters={"account1": updater_a, "account2": updater_b},
        states=states,
        config=_cf_config(),
        reverse_ip="198.51.100.30",
        logger=_logger("PROVISION"),
    )
    assert set(calls) == {(updater_a, "zone-a"), (updater_b, "zone-b")}


def test_activation_wait_routes_by_account_updaters() -> None:
    class RecordingUpdater:
        def __init__(self) -> None:
            self.zone_ids: list[str] = []

        def get_zone(self, zone_id: str) -> dict[str, Any]:
            self.zone_ids.append(zone_id)
            return {"result": {"id": zone_id, "status": "active"}}

    updater_a = RecordingUpdater()
    updater_b = RecordingUpdater()
    states = [
        ZoneState(domain="a.example.com", zone_id="zone-a", cf_account="account1"),
        ZoneState(domain="b.example.com", zone_id="zone-b", cf_account="account2"),
    ]
    ok = activation.wait_for_activation(
        updater=object(),
        updaters={"account1": updater_a, "account2": updater_b},
        states=states,
        config=activation.ActivationConfig(
            retry_gap=0, max_retries=1, wait_basic=0, workers=2
        ),
        logger=_logger("ACTIVATE"),
        stop_event=threading.Event(),
    )
    assert ok is True
    assert updater_a.zone_ids == ["zone-a"]
    assert updater_b.zone_ids == ["zone-b"]
    assert all(state.activation == "active" for state in states)


def test_provision_settings_precedence(tmp_path: Path) -> None:
    json_config = tmp_path / "cf_config.json"
    json_config.write_text(
        '{"ssl_mode": "strict", "security_mode": 1, '
        '"default_forward_email": "config@example.com"}',
        encoding="utf-8",
    )
    config = cloudflare.CloudflareConfig(
        config_path=json_config, account_selector="account1"
    )
    settings = cloudflare.resolve_provision_settings(config)
    assert settings.ssl_mode == "strict"
    assert settings.security is True
    assert settings.optimize is True
    assert settings.forward_email == ""
    assert settings.fallback_forward_email == "config@example.com"

    override = cloudflare.CloudflareConfig(
        config_path=json_config,
        account_selector="account1",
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

    csv_config = cloudflare.CloudflareConfig(
        config_path=tmp_path / "cf_config.csv", account_selector="account1"
    )
    csv_settings = cloudflare.resolve_provision_settings(csv_config)
    assert csv_settings.ssl_mode == ""
    assert csv_settings.forward_email == ""
    assert csv_settings.fallback_forward_email == ""
    assert csv_settings.security is False
    assert csv_settings.optimize is True
    assert cloudflare.missing_provision_settings(csv_config)


def test_provision_settings_resolve_per_account_forward_email() -> None:
    settings = cloudflare.ProvisionSettings(
        fallback_forward_email="legacy@example.com"
    )
    assert (
        settings.forward_email_for({"email": "User@Example.com"})
        == "user@example.com"
    )
    assert (
        settings.forward_email_for(
            {
                "email": "user@example.com",
                "forward_email": "Extra@Example.com",
            }
        )
        == "extra@example.com"
    )
    assert settings.forward_email_for(None) == "legacy@example.com"

    override = cloudflare.ProvisionSettings(
        forward_email="CLI@Example.com",
        fallback_forward_email="legacy@example.com",
    )
    assert (
        override.forward_email_for(
            {"email": "user@example.com", "forward_email": "extra@example.com"}
        )
        == "cli@example.com"
    )
    assert cloudflare.ProvisionSettings().forward_email_for(None) == ""


def test_provision_with_updater_uses_per_account_forward_email(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[str, str]] = []

    class FakeCloudflareModule:
        class ZoneProvisionOptions:
            def __init__(self, **kwargs: Any) -> None:
                self.records = kwargs["records"]
                self.forward_email = kwargs["forward_email"]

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
            seen.append((domain, options.forward_email))
            return {
                "activation": "skipped",
                "record_status": "ok",
                "email_status": "skipped",
                "ssl_status": "skipped",
                "security_status": "skipped",
                "error": "",
            }

    monkeypatch.setattr(cloudflare.deps, "cloudflare", lambda: FakeCloudflareModule)
    config = cloudflare.CloudflareConfig(
        config_path=Path("cf_config.csv"),
        account_selector="cf10",
        workers=1,
        rate_interval=0.0,
    )
    states = [
        ZoneState(domain="a.example.com", zone_id="zone-a", cf_account="cf10"),
        ZoneState(domain="b.example.com", zone_id="zone-b", cf_account="ndf00"),
    ]
    cloudflare.provision_with_updater(
        updater=object(),
        accounts={
            "cf10": {"name": "cf10", "email": "Owner@Example.com"},
            "ndf00": {
                "name": "ndf00",
                "email": "other@example.com",
                "forward_email": "Extra@Example.com",
            },
        },
        states=states,
        config=config,
        reverse_ip="198.51.100.30",
        logger=_logger("PROVISION"),
    )
    assert sorted(seen) == [
        ("a.example.com", "owner@example.com"),
        ("b.example.com", "extra@example.com"),
    ]


class FakeEmailUpdater:
    def __init__(self, status: str = "ok") -> None:
        self.status = status
        self.calls: list[tuple[str, str, str]] = []

    def configure_email_routing(
        self, zone_id: str, zone_name: str, forward_email: str
    ) -> tuple[str, str, list[str]]:
        self.calls.append((zone_id, zone_name, forward_email))
        return self.status, "message", []


def test_provision_with_updater_passes_email_prefixes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[str, str, str]] = []

    class FakeCloudflareModule:
        class ZoneProvisionOptions:
            def __init__(self, **kwargs: Any) -> None:
                self.records = kwargs["records"]
                self.forward_email = kwargs["forward_email"]
                self.email_prefixes = kwargs["email_prefixes"]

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
            seen.append(
                (domain, options.forward_email, options.email_prefixes)
            )
            return {
                "activation": "skipped",
                "record_status": "ok",
                "email_status": "ok",
                "email_mode": "prefix-only"
                if options.email_prefixes
                else "catch-all",
                "email_prefixes": options.email_prefixes,
                "ssl_status": "skipped",
                "security_status": "skipped",
                "error": "",
            }

    monkeypatch.setattr(cloudflare.deps, "cloudflare", lambda: FakeCloudflareModule)
    config = cloudflare.CloudflareConfig(
        config_path=Path("cf_config.csv"),
        account_selector="account1",
        forward_email="owner@example.com",
        default_email_prefixes="support,contact",
        workers=1,
    )
    states = [
        ZoneState(domain="default.example.com", zone_id="zone-1"),
        ZoneState(
            domain="override.example.com",
            zone_id="zone-2",
            email_prefixes="info",
            email_prefixes_explicit=True,
        ),
        ZoneState(
            domain="catchall.example.com",
            zone_id="zone-3",
            email_prefixes="",
            email_prefixes_explicit=True,
        ),
    ]
    cloudflare.provision_with_updater(
        updater=object(),
        states=states,
        config=config,
        reverse_ip="198.51.100.30",
        logger=_logger("PROVISION"),
    )
    assert seen == [
        ("default.example.com", "owner@example.com", "support,contact"),
        ("override.example.com", "owner@example.com", "info"),
        ("catchall.example.com", "owner@example.com", ""),
    ]
    assert states[0].provision["email_mode"] == "prefix-only"
    assert states[0].provision["email_prefixes"] == "support,contact"
    assert states[2].provision["email_mode"] == "catch-all"


def test_backfill_deferred_email_uses_prefix_whitelist() -> None:
    class PrefixEmailUpdater:
        def __init__(self) -> None:
            self.calls: list[tuple[str, str, str, str]] = []

        def configure_email_routing(
            self,
            zone_id: str,
            zone_name: str,
            forward_email: str,
            *,
            email_prefixes: str = "",
        ) -> tuple[str, str, list[str]]:
            self.calls.append(
                (zone_id, zone_name, forward_email, email_prefixes)
            )
            return "ok", "ok", []

    updater = PrefixEmailUpdater()
    state = ZoneState(
        domain="active.example.com",
        zone_id="id-active",
        activation="active",
        provision={"email_status": "deferred:requires-active-zone"},
        email_prefixes="support",
        email_prefixes_explicit=True,
    )
    config = cloudflare.CloudflareConfig(
        config_path=Path("cf_config.csv"),
        account_selector="account1",
        forward_email="owner@example.com",
        workers=1,
    )
    count = cloudflare.backfill_deferred_email(
        updater=updater,
        states=[state],
        config=config,
        logger=_logger("PROVISION"),
    )
    assert count == 1
    assert updater.calls == [
        ("id-active", "active.example.com", "owner@example.com", "support")
    ]
    assert state.provision["email_status"] == "ok"
    assert state.provision["email_mode"] == "prefix-only"
    assert state.provision["email_prefixes"] == "support"


def test_backfill_deferred_email_only_active_deferred() -> None:
    updater = FakeEmailUpdater()
    states = [
        ZoneState(
            domain="active.com",
            zone_id="id-active",
            activation="active",
            provision={"email_status": "deferred:requires-active-zone"},
        ),
        ZoneState(
            domain="pending.com",
            zone_id="id-pending",
            activation="pending:pending",
            provision={"email_status": "deferred:requires-active-zone"},
        ),
        ZoneState(
            domain="done.com",
            zone_id="id-done",
            activation="active",
            provision={"email_status": "ok"},
        ),
    ]
    config = cloudflare.CloudflareConfig(
        config_path=Path("cf_config.csv"),
        account_selector="account1",
        forward_email="owner@example.com",
        workers=1,
    )
    count = cloudflare.backfill_deferred_email(
        updater=updater,
        states=states,
        config=config,
        logger=_logger("PROVISION"),
    )
    assert count == 1
    assert updater.calls == [("id-active", "active.com", "owner@example.com")]
    assert states[0].provision["email_status"] == "ok"
    assert states[1].provision["email_status"] == "deferred:requires-active-zone"
    assert states[2].provision["email_status"] == "ok"


def test_backfill_deferred_email_uses_per_account_updaters() -> None:
    updater_a = FakeEmailUpdater()
    updater_b = FakeEmailUpdater()
    states = [
        ZoneState(
            domain="a.example.com",
            zone_id="id-a",
            cf_account="account1",
            activation="active",
            provision={"email_status": "deferred:requires-active-zone"},
        ),
        ZoneState(
            domain="b.example.com",
            zone_id="id-b",
            cf_account="account2",
            activation="active",
            provision={"email_status": "deferred:requires-active-zone"},
        ),
    ]
    config = cloudflare.CloudflareConfig(
        config_path=Path("cf_config.csv"),
        account_selector="account1",
        forward_email="owner@example.com",
        workers=1,
    )
    count = cloudflare.backfill_deferred_email(
        updater=object(),
        updaters={"account1": updater_a, "account2": updater_b},
        states=states,
        config=config,
        logger=_logger("PROVISION"),
    )
    assert count == 2
    assert updater_a.calls == [("id-a", "a.example.com", "owner@example.com")]
    assert updater_b.calls == [("id-b", "b.example.com", "owner@example.com")]


def test_backfill_deferred_email_uses_account_registered_email() -> None:
    updater = FakeEmailUpdater()
    states = [
        ZoneState(
            domain="a.example.com",
            zone_id="id-a",
            cf_account="cf10",
            activation="active",
            provision={"email_status": "deferred:requires-active-zone"},
        ),
        ZoneState(
            domain="b.example.com",
            zone_id="id-b",
            cf_account="ndf00",
            activation="active",
            provision={"email_status": "deferred:requires-active-zone"},
        ),
    ]
    config = cloudflare.CloudflareConfig(
        config_path=Path("cf_config.csv"),
        account_selector="cf10",
        workers=1,
    )
    count = cloudflare.backfill_deferred_email(
        updater=object(),
        updaters={"cf10": updater, "ndf00": updater},
        accounts={
            "cf10": {"name": "cf10", "email": "cf10@example.com"},
            "ndf00": {"name": "ndf00", "email": "ndf00@example.com"},
        },
        states=states,
        config=config,
        logger=_logger("PROVISION"),
    )
    assert count == 2
    assert updater.calls == [
        ("id-a", "a.example.com", "cf10@example.com"),
        ("id-b", "b.example.com", "ndf00@example.com"),
    ]


def test_cloudflare_create_zone_error_reconciles_existing_zone() -> None:
    class CreateErrorUpdater(FakeCloudflareUpdater):
        def create_zone(self, domain: str) -> dict[str, Any]:
            self.create_calls.append(domain)
            zone = {
                "id": f"id-{domain}",
                "name": domain,
                "status": "pending",
                "name_servers": ["ns1.example.net", "ns2.example.net"],
            }
            self.zones[domain] = zone
            raise RuntimeError("timeout after create")

    updater = CreateErrorUpdater()
    states = [ZoneState(domain="new.com", zone_action="would-create")]
    context = cloudflare.CloudflareContext(
        updater=updater, account={"name": "account1"}, states=states
    )
    cloudflare.apply(
        context,
        reverse_ip="198.51.100.30",
        config=_cf_config(),
        logger=_logger("CF"),
    )
    assert states[0].zone_action == "reused"
    assert states[0].zone_id == "id-new.com"
    assert states[0].errors == []


class FakeMovedUpdater:
    def __init__(self, zones: list[dict[str, Any]]) -> None:
        self.zones = {str(zone["id"]): dict(zone) for zone in zones}
        self.deleted: list[str] = []
        self.get_zone_calls: list[str] = []
        self.status_overrides: dict[str, str] = {}
        self.delete_errors: dict[str, Exception] = {}

    def get_all_zones(self) -> list[dict[str, Any]]:
        return [dict(zone) for zone in self.zones.values()]

    def get_zone(self, zone_id: str) -> dict[str, Any]:
        self.get_zone_calls.append(zone_id)
        zone = dict(self.zones[zone_id])
        override = self.status_overrides.get(zone_id)
        if override:
            zone["status"] = override
        return {"success": True, "result": zone}

    def delete_zone(self, zone_id: str) -> dict[str, Any]:
        error = self.delete_errors.get(zone_id)
        if error is not None:
            raise error
        self.deleted.append(zone_id)
        self.zones.pop(zone_id, None)
        return {"success": True, "result": {"id": zone_id}}


def _moved_config(workers: int = 2) -> cloudflare.CloudflareConfig:
    return cloudflare.CloudflareConfig(
        config_path=Path("cf_config.csv"),
        account_selector="account1",
        workers=workers,
        rate_interval=0.0,
        progress_interval=0.0,
    )


def test_remove_moved_zones_preview_is_read_only() -> None:
    updater = FakeMovedUpdater(
        [
            {"id": "id-moved", "name": "moved.example.com", "status": "moved"},
            {"id": "id-active", "name": "active.example.com", "status": "active"},
            {"id": "id-pending", "name": "pending.example.com", "status": "pending"},
        ]
    )
    states = cloudflare.remove_moved_zones(
        updater=updater,
        config=_moved_config(),
        dry_run=True,
        logger=_logger("CF-MOVED"),
    )
    assert [state.domain for state in states] == ["moved.example.com"]
    assert states[0].zone_action == "would-remove"
    assert updater.deleted == []
    assert updater.get_zone_calls == []


def test_remove_moved_zones_execute_rechecks_and_only_deletes_moved() -> None:
    updater = FakeMovedUpdater(
        [
            {"id": "id-a", "name": "a.example.com", "status": "moved"},
            {"id": "id-b", "name": "b.example.com", "status": "moved"},
            {"id": "id-active", "name": "active.example.com", "status": "active"},
        ]
    )
    updater.status_overrides["id-b"] = "active"

    states = cloudflare.remove_moved_zones(
        updater=updater,
        config=_moved_config(workers=1),
        dry_run=False,
        logger=_logger("CF-MOVED"),
    )
    by_domain = {state.domain: state for state in states}
    assert sorted(by_domain) == ["a.example.com", "b.example.com"]
    assert by_domain["a.example.com"].zone_action == "removed"
    assert by_domain["b.example.com"].zone_action == "skipped-not-moved"
    assert by_domain["b.example.com"].zone_status == "active"
    assert updater.deleted == ["id-a"]
    assert set(updater.get_zone_calls) == {"id-a", "id-b"}


def test_remove_moved_zones_records_delete_error_and_supports_limit() -> None:
    updater = FakeMovedUpdater(
        [
            {"id": "id-a", "name": "a.example.com", "status": "moved"},
            {"id": "id-b", "name": "b.example.com", "status": "moved"},
            {"id": "id-c", "name": "c.example.com", "status": "moved"},
        ]
    )
    updater.delete_errors["id-a"] = RuntimeError("HTTP 500: upstream error")
    states = cloudflare.remove_moved_zones(
        updater=updater,
        config=_moved_config(workers=1),
        dry_run=False,
        offset=0,
        limit=1,
        logger=_logger("CF-MOVED"),
    )
    assert [state.domain for state in states] == ["a.example.com"]
    assert states[0].zone_action == "error"
    assert "upstream error" in states[0].error_text()
    assert updater.deleted == []
