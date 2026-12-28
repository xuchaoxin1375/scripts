from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

_PYS_DIR = Path(__file__).resolve().parents[2]
_DOMAIN_FIX_DIR = Path(__file__).resolve().parents[1]
for _path in (_DOMAIN_FIX_DIR, _PYS_DIR):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import domain_fix  # noqa: E402


class FakeZoneUpdater:
    def __init__(self) -> None:
        self.account_name = "account1"
        self.created: list[str] = []

    def create_zone(self, domain: str) -> dict[str, Any]:
        self.created.append(domain)
        return {
            "result": {
                "id": f"zone-{domain}",
                "name": domain,
                "status": "pending",
                "name_servers": [
                    "ns1.cloudflare.com",
                    "ns2.cloudflare.com",
                ],
            }
        }

    def get_zone(self, zone_id: str) -> dict[str, Any]:
        return {
            "result": {
                "id": zone_id,
                "name": "example.com",
                "status": "active",
            }
        }


def _make_options(**overrides: Any) -> Any:
    defaults: dict[str, Any] = {
        "account": {
            "name": "account1",
            "email": "account@example.com",
        },
        "output_dir": ".",
        "add_workers": 1,
        "request_interval": 0,
        "server_ip": "",
        "forward_email": "account@example.com",
        "ssl_mode": "",
        "do_dns": False,
        "do_activation": False,
        "do_email": True,
        "do_ssl": False,
        "do_security": False,
        "do_optimize": False,
        "set_nameservers": False,
        "activation_timeout": 1.0,
        "activation_interval": 1.0,
        "proxied_default": True,
        "ttl_default": 1,
        "allow_multi_value": False,
        "records_by_domain": {},
        "global_records": [],
        "zones_config": {},
        "detail": False,
    }
    defaults.update(overrides)
    return domain_fix.ProvisionOptions(**defaults)


def _fake_provision_zone(seen: list[tuple[str, Any]]):
    def fake(
        updater: Any,
        zone_id: str,
        zone_name: str,
        domain: str,
        options: Any,
    ) -> dict[str, str]:
        seen.append((domain, options))
        return {
            "activation": "skipped",
            "record_status": "skipped",
            "email_status": "ok",
            "email_mode": "prefix-only"
            if options.email_prefixes
            else "catch-all",
            "email_prefixes": options.email_prefixes,
            "ssl_status": "skipped",
            "security_status": "skipped",
            "error": "",
        }

    return fake


def test_domain_fix_forward_email_precedence_and_prefix_helpers() -> None:
    account = {
        "name": "account1",
        "email": "Owner@Example.com",
        "forward_email": "Extra@Example.com",
    }
    globals_ = {"default_forward_email": "fallback@example.com"}
    assert (
        domain_fix.resolve_default_forward_email(
            account, "CLI@Example.com", globals_
        )
        == "cli@example.com"
    )
    assert (
        domain_fix.resolve_default_forward_email(account, "", globals_)
        == "extra@example.com"
    )
    assert (
        domain_fix.resolve_default_forward_email(
            {"name": "account1", "email": "Owner@Example.com"},
            "",
            globals_,
        )
        == "owner@example.com"
    )
    assert (
        domain_fix.resolve_default_forward_email(
            {"name": "account1"}, "", globals_
        )
        == "fallback@example.com"
    )
    assert domain_fix.resolve_default_forward_email({}, "", {}) == ""

    assert domain_fix.normalize_email_prefixes_value("Support, contact") == (
        "support,contact"
    )
    assert domain_fix.normalize_email_prefixes_value("catch-all") == ""
    assert domain_fix.parse_row_email_prefixes("") == (False, "")
    assert domain_fix.parse_row_email_prefixes("all") == (True, "")
    assert domain_fix.parse_row_email_prefixes("Support") == (True, "support")
    with pytest.raises(ValueError):
        domain_fix.normalize_email_prefixes_value("bad@example.com")


def test_load_zones_config_parses_email_prefixes(tmp_path: Path) -> None:
    config = tmp_path / "zones.csv"
    config.write_text(
        "domain,forward,邮箱前缀\n"
        'explicit.example,Row@Example.org,"Support, Contact"\n'
        "catchall.example,,catch-all\n"
        "default.example,,\n",
        encoding="utf-8-sig",
    )
    zones = domain_fix.load_zones_config(str(config))
    explicit = zones["explicit.example"]
    assert explicit["forward"] == "Row@Example.org"
    assert explicit["email_prefixes"] == "support,contact"
    assert explicit["email_prefixes_explicit"] == "1"
    assert (
        domain_fix.resolve_domain_forward_email(
            explicit, "account@example.com"
        )
        == "row@example.org"
    )
    assert (
        domain_fix.resolve_domain_email_prefixes(explicit, "info")
        == "support,contact"
    )

    catchall = zones["catchall.example"]
    assert catchall["email_prefixes_explicit"] == "1"
    assert domain_fix.resolve_domain_email_prefixes(catchall, "info") == ""

    default = zones["default.example"]
    assert default["email_prefixes_explicit"] == ""
    assert domain_fix.resolve_domain_email_prefixes(default, "info") == "info"

    invalid = tmp_path / "invalid.csv"
    invalid.write_text(
        "domain,email_prefixes\nexample.com,user@example.com\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="example.com"):
        domain_fix.load_zones_config(str(invalid))


def test_load_cf_legacy_defaults_reads_email_prefixes(tmp_path: Path) -> None:
    config = tmp_path / "cf_config.json"
    config.write_text(
        json.dumps(
            {
                "default_forward_email": "fallback@example.com",
                "default_email_prefixes": "support,contact",
                "ssl_mode": "flexible",
            }
        ),
        encoding="utf-8",
    )
    globals_, _server_ip = domain_fix.load_cf_legacy_defaults(
        str(config), "account1"
    )
    assert globals_["default_forward_email"] == "fallback@example.com"
    assert globals_["default_email_prefixes"] == "support,contact"
    assert globals_["ssl_mode"] == "flexible"


def test_provision_one_uses_zone_override_and_default_email_prefixes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[str, Any]] = []
    monkeypatch.setattr(
        domain_fix.cf, "provision_zone", _fake_provision_zone(seen)
    )
    options = _make_options(
        output_dir=str(tmp_path),
        forward_email="account@example.com",
        default_email_prefixes="info",
        zones_config={
            "override.example": {
                "forward": "Row@Example.org",
                "email_prefixes": "support",
                "email_prefixes_explicit": "1",
            },
            "default.example": {
                "forward": "",
                "email_prefixes": "",
                "email_prefixes_explicit": "",
            },
        },
    )
    updater = FakeZoneUpdater()

    override_row = domain_fix.provision_one(
        updater, "override.example", options
    )
    assert seen[-1][0] == "override.example"
    assert seen[-1][1].forward_email == "row@example.org"
    assert seen[-1][1].email_prefixes == "support"
    assert override_row["email_status"] == "ok"
    assert override_row["email_mode"] == "prefix-only"
    assert override_row["email_prefixes"] == "support"

    default_row = domain_fix.provision_one(
        updater, "default.example", options
    )
    assert seen[-1][0] == "default.example"
    assert seen[-1][1].forward_email == "account@example.com"
    assert seen[-1][1].email_prefixes == "info"
    assert default_row["email_mode"] == "prefix-only"
    assert default_row["email_prefixes"] == "info"


def test_revisit_row_backfills_prefix_whitelist(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[str, Any]] = []
    monkeypatch.setattr(
        domain_fix.cf, "provision_zone", _fake_provision_zone(seen)
    )
    options = _make_options(
        output_dir=str(tmp_path),
        forward_email="account@example.com",
        default_email_prefixes="info",
        zones_config={
            "example.com": {
                "forward": "",
                "email_prefixes": "support",
                "email_prefixes_explicit": "1",
            }
        },
    )
    row: dict[str, Any] = {
        "domain": "example.com",
        "zone_id": "zone-1",
        "activation": "pending:pending",
        "email_status": "deferred:requires-active-zone",
        "error": "",
    }
    domain_fix._revisit_row(FakeZoneUpdater(), row, options)
    assert row["activation"] == "active"
    assert row["email_status"] == "ok"
    assert row["email_mode"] == "prefix-only"
    assert row["email_prefixes"] == "support"
    assert seen[-1][1].forward_email == "account@example.com"
    assert seen[-1][1].email_prefixes == "support"
