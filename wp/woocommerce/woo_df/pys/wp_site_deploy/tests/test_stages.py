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
    assert [call[1] for call in updater.dns_calls] == [
        "@",
        "www",
        "*",
        "@",
        "www",
        "*",
    ]
    assert all(call[2] == "A" for call in updater.dns_calls)
    assert all(call[3] == "198.51.100.30" for call in updater.dns_calls)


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
    assert states[2].ns_action == "error"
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

    def add_site(self, webname: dict[str, Any], path: str, **_: Any) -> dict[str, Any]:
        domain = str(webname.get("domain"))
        self.sites.append((domain, path))
        if domain == "exists.com":
            return {"status": False, "msg": "站点已存在"}
        if domain == "bad.com":
            raise RuntimeError("boom")
        return {"status": True}

    def set_filebody(self, path: str, content: str) -> dict[str, Any]:
        self.rewrites.append((path, content))
        return {"status": True}


def test_bt_create_sites_maps_users_and_keeps_rewrite_for_existing() -> None:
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
            team_mapping={"张三": "zs"},
        ),
        logger=_logger("BT"),
    )

    assert states[0].bt_status == "created"
    assert states[1].bt_status == "exists"
    assert states[2].bt_status == "error"
    assert states[3].bt_status == "skipped"
    assert ("example.com", "/www/wwwroot/zs/example.com/wordpress") in client.sites
    rewrite_domains = {Path(path).stem for path, _ in client.rewrites}
    assert rewrite_domains == {"example.com", "exists.com"}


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
