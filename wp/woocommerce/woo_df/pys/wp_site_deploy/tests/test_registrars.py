from __future__ import annotations

import logging
from collections.abc import Sequence
from pathlib import Path
from typing import Any, ClassVar

import pytest

from wp_site_deploy.errors import ConfigError
from wp_site_deploy.logging_utils import StageLogger
from wp_site_deploy.models import ZoneState
from wp_site_deploy.registrars import engine, registry
from wp_site_deploy.registrars.base import (
    RegistrarConfigError,
    RegistrarDomain,
    RegistrarError,
    RegistrarProvider,
    normalize_nameservers,
)
from wp_site_deploy.registrars.options import (
    parse_registrar_account_args,
    parse_registrar_config_args,
    specs_from_options,
)
from wp_site_deploy.registrars.registry import RegistrarSpec

_DOMAIN = "example.com"


def _logger(stage: str = "NS") -> StageLogger:
    logger = logging.getLogger("wp_site_deploy.tests.registrars")
    logger.addHandler(logging.NullHandler())
    return StageLogger(logger, stage)


class FakeProvider(RegistrarProvider):
    name = "fake"
    capabilities = frozenset(
        {"nameservers.read", "nameservers.update", "domains.lookup"}
    )

    def __init__(
        self,
        *,
        domains: dict[str, tuple[str, ...]] | None = None,
        account: str = "account1",
        fail_lookup: bool = False,
        fail_update: bool = False,
    ) -> None:
        self.domains = dict(domains or {})
        self._account = account
        self.fail_lookup = fail_lookup
        self.fail_update = fail_update
        self.updates: list[tuple[str, tuple[str, ...], str]] = []
        self.closed = False

    def find_domain(self, domain: str) -> RegistrarDomain | None:
        if self.fail_lookup:
            raise RegistrarError("lookup boom")
        hosts = self.domains.get(domain)
        if hosts is None:
            return None
        return RegistrarDomain(
            domain=domain,
            account=self._account,
            nameservers=hosts,
        )

    def update_nameservers(
        self,
        domain: str,
        nameservers: Sequence[str],
        *,
        account: str = "",
    ) -> None:
        if self.fail_update:
            raise RegistrarError("update boom")
        self.updates.append((domain, tuple(nameservers), account))
        self.domains[domain] = tuple(nameservers)

    def close(self) -> None:
        self.closed = True


def _provider(
    name: str,
    *,
    capabilities: frozenset[str] | None = None,
    **kwargs: Any,
) -> FakeProvider:
    attrs: dict[str, Any] = {"name": name}
    if capabilities is not None:
        attrs["capabilities"] = capabilities
    cls = type(f"FakeProvider_{name}", (FakeProvider,), attrs)
    return cls(**kwargs)


def _states() -> list[ZoneState]:
    return [
        ZoneState(
            domain="unchanged.com",
            nameservers=("ns1.example.net", "ns2.example.net"),
        ),
        ZoneState(
            domain="changed.com",
            nameservers=("ns1.example.net", "ns2.example.net"),
        ),
        ZoneState(
            domain="missing.com",
            nameservers=("ns1.example.net", "ns2.example.net"),
        ),
        ZoneState(domain="no-ns.com"),
    ]


def test_normalize_nameservers_handles_dict_list_and_duplicates() -> None:
    assert normalize_nameservers(
        {"hosts": ["NS1.Example.NET.", "ns1.example.net", "ns2.example.net"]}
    ) == ("ns1.example.net", "ns2.example.net")
    assert normalize_nameservers("ns1.example.net;ns2.example.net") == (
        "ns1.example.net",
        "ns2.example.net",
    )
    assert normalize_nameservers(None) == ()


def test_engine_updates_unchanged_manual_and_skips_missing_ns() -> None:
    provider = _provider(
        "spaceship",
        domains={
            "unchanged.com": ("ns1.example.net", "ns2.example.net"),
            "changed.com": ("old1.example.net", "old2.example.net"),
        },
        account="acc9",
    )
    states = _states()
    summary = engine.update_nameservers(
        providers=[provider],
        states=states,
        workers=2,
        progress_interval=0,
        logger=_logger(),
    )

    assert states[0].ns_action == "unchanged"
    assert states[0].ns_provider == "spaceship:acc9"
    assert states[1].ns_action == "updated"
    assert states[2].ns_action == "manual"
    assert states[2].ns_provider == "manual"
    assert states[2].ns_manual_reason == "unmatched-provider"
    assert states[2].errors == []
    assert states[3].ns_action == "skipped"
    assert provider.updates == [
        ("changed.com", ("ns1.example.net", "ns2.example.net"), "acc9")
    ]
    assert summary.updated == 1
    assert summary.unchanged == 1
    assert summary.manual == 1
    assert summary.failed == 0


def test_engine_dry_run_does_not_call_update() -> None:
    provider = _provider(
        "spaceship",
        domains={"changed.com": ("old1.example.net", "old2.example.net")},
    )
    state = ZoneState(
        domain="changed.com",
        nameservers=("ns1.example.net", "ns2.example.net"),
    )
    summary = engine.update_nameservers(
        providers=[provider],
        states=[state],
        dry_run=True,
        progress_interval=0,
        logger=_logger(),
    )
    assert state.ns_action == "would-update"
    assert provider.updates == []
    assert summary.dry_run is True


def test_engine_passes_registrar_account_hint_to_provider() -> None:
    class HintProvider(FakeProvider):
        def __init__(self, **kwargs: Any) -> None:
            super().__init__(**kwargs)
            self.hints: list[tuple[str, str]] = []

        def find_domain_with_account_hint(
            self, domain: str, account_hint: str
        ) -> RegistrarDomain | None:
            self.hints.append((domain, account_hint))
            return super().find_domain(domain)

    provider = HintProvider(
        domains={"hint.com": ("old1.example.net", "old2.example.net")},
        account="acc-hint",
    )
    state = ZoneState(
        domain="hint.com",
        nameservers=("ns1.example.net", "ns2.example.net"),
        registrar_hint="spaceship",
        registrar_account="acc-hint",
    )
    summary = engine.update_nameservers(
        providers=[provider],
        states=[state],
        workers=1,
        progress_interval=0,
        logger=_logger(),
    )
    assert summary.updated == 1
    assert provider.hints == [("hint.com", "acc-hint")]
    assert state.ns_provider == "fake:acc-hint"


def test_engine_manual_when_no_providers_configured() -> None:
    state = ZoneState(
        domain=_DOMAIN,
        nameservers=("ns1.example.net", "ns2.example.net"),
    )
    summary = engine.update_nameservers(
        providers=[],
        states=[state],
        progress_interval=0,
        logger=_logger(),
    )
    assert state.ns_action == "manual"
    assert state.ns_provider == "manual"
    assert state.ns_manual_reason == "no-api-provider"
    assert state.errors == []
    assert summary.manual == 1


def test_engine_manual_reasons_distinguish_registrar_and_account() -> None:
    provider = _provider("spaceship", domains={})
    states = [
        ZoneState(
            domain="west.example",
            nameservers=("ns1.example.net", "ns2.example.net"),
            registrar_hint="westcn",
        ),
        ZoneState(
            domain="ultra.example",
            nameservers=("ns1.example.net", "ns2.example.net"),
            registrar_hint="ultahost",
        ),
        ZoneState(
            domain="spaceship-missing.example",
            nameservers=("ns1.example.net", "ns2.example.net"),
            registrar_hint="spaceship",
        ),
        ZoneState(
            domain="unknown.example",
            nameservers=("ns1.example.net", "ns2.example.net"),
        ),
    ]
    summary = engine.update_nameservers(
        providers=[provider],
        states=states,
        progress_interval=0,
        logger=_logger(),
    )
    reasons = {state.domain: state.ns_manual_reason for state in states}
    assert reasons == {
        "west.example": "registrar-not-integrated",
        "ultra.example": "provider-not-configured",
        "spaceship-missing.example": "account-not-covered",
        "unknown.example": "unmatched-provider",
    }
    assert all(state.ns_action == "manual" for state in states)
    assert summary.manual == 4

    no_provider_state = ZoneState(
        domain="ultra2.example",
        nameservers=("ns1.example.net", "ns2.example.net"),
        registrar_hint="ultahost",
    )
    engine.update_nameservers(
        providers=[],
        states=[no_provider_state],
        progress_interval=0,
        logger=_logger(),
    )
    assert no_provider_state.ns_manual_reason == "provider-not-configured"


def test_engine_registrar_hint_tries_preferred_first_and_falls_back() -> None:
    class TrackingProvider(FakeProvider):
        def __init__(self, **kwargs: Any) -> None:
            super().__init__(**kwargs)
            self.lookups: list[str] = []

        def find_domain(self, domain: str) -> RegistrarDomain | None:
            self.lookups.append(domain)
            return super().find_domain(domain)

    SpaceshipTracking = type(
        "SpaceshipTracking", (TrackingProvider,), {"name": "spaceship"}
    )
    UltahostTracking = type(
        "UltahostTracking", (TrackingProvider,), {"name": "ultahost"}
    )
    spaceship = SpaceshipTracking(
        domains={
            "hint.com": ("old1.example.net", "old2.example.net"),
            "fallback.com": ("old1.example.net", "old2.example.net"),
        },
        account="sp-acc",
    )
    ultahost = UltahostTracking(
        domains={"fallback.com": ("old1.example.net", "old2.example.net")},
        account="ul-acc",
        fail_lookup=True,
    )
    states = [
        ZoneState(
            domain="hint.com",
            nameservers=("ns1.example.net", "ns2.example.net"),
            registrar_hint="spaceship",
        ),
        ZoneState(
            domain="fallback.com",
            nameservers=("ns1.example.net", "ns2.example.net"),
            registrar_hint="ultahost",
        ),
    ]
    summary = engine.update_nameservers(
        providers=[ultahost, spaceship],
        states=states,
        workers=1,
        progress_interval=0,
        logger=_logger(),
    )
    assert summary.updated == 2
    assert states[0].ns_provider == "spaceship:sp-acc"
    assert states[1].ns_provider == "spaceship:sp-acc"
    assert "hint.com" in spaceship.lookups
    assert spaceship.lookups.index("hint.com") == 0
    # 提示的适配器报错时仍会继续尝试其他适配器。
    assert "fallback.com" in ultahost.lookups
    assert "fallback.com" in spaceship.lookups


def test_engine_error_does_not_fall_back_to_manual_and_other_provider_can_handle() -> None:
    broken = _provider("broken", fail_lookup=True)
    owner = _provider(
        "owner",
        domains={"changed.com": ("old1.example.net", "old2.example.net")},
        account="acc2",
    )
    state = ZoneState(
        domain="changed.com",
        nameservers=("ns1.example.net", "ns2.example.net"),
    )
    engine.update_nameservers(
        providers=[broken, owner],
        states=[state],
        progress_interval=0,
        logger=_logger(),
    )
    assert state.ns_action == "updated"
    assert state.ns_provider == "owner:acc2"

    only_broken = ZoneState(
        domain="missing.com",
        nameservers=("ns1.example.net", "ns2.example.net"),
    )
    engine.update_nameservers(
        providers=[broken],
        states=[only_broken],
        progress_interval=0,
        logger=_logger(),
    )
    assert only_broken.ns_action == "error"
    assert only_broken.errors
    assert "lookup boom" in only_broken.errors[0]


def test_engine_update_failure_marks_error_and_read_only_provider_marks_manual() -> None:
    failing = _provider(
        "failing",
        domains={"changed.com": ("old1.example.net", "old2.example.net")},
        fail_update=True,
    )
    state = ZoneState(
        domain="changed.com",
        nameservers=("ns1.example.net", "ns2.example.net"),
    )
    engine.update_nameservers(
        providers=[failing],
        states=[state],
        progress_interval=0,
        logger=_logger(),
    )
    assert state.ns_action == "error"
    assert state.errors and "update boom" in state.errors[0]

    read_only = _provider(
        "readonly",
        domains={"changed.com": ("old1.example.net", "old2.example.net")},
        capabilities=frozenset({"nameservers.read", "domains.lookup"}),
    )
    state2 = ZoneState(
        domain="changed.com",
        nameservers=("ns1.example.net", "ns2.example.net"),
    )
    engine.update_nameservers(
        providers=[read_only],
        states=[state2],
        progress_interval=0,
        logger=_logger(),
    )
    assert state2.ns_action == "manual"
    assert state2.ns_provider == "readonly:account1"
    assert state2.ns_manual_reason == "read-only-provider"
    assert read_only.updates == []


def test_options_helpers_parse_pairs_and_specs(tmp_path: Path) -> None:
    config_path = tmp_path / "dummy_config.json"
    config_path.write_text("{}", encoding="utf-8")
    configs = parse_registrar_config_args([f"dummy={config_path}"])
    assert configs == {"dummy": config_path}
    accounts = parse_registrar_account_args(["dummy=acct1", "spaceship="])
    assert accounts == {"dummy": "acct1", "spaceship": ""}
    specs = specs_from_options(
        registrar_configs=configs,
        registrar_accounts=accounts,
        spaceship_config=config_path,
        spaceship_account="acct2",
    )
    by_name = {spec.name: spec for spec in specs}
    assert by_name["dummy"].account == "acct1"
    assert by_name["dummy"].config_path == config_path
    assert by_name["spaceship"].account == "acct2"
    with pytest.raises(ConfigError):
        parse_registrar_config_args(["badformat"])
    with pytest.raises(ConfigError):
        parse_registrar_account_args(["BAD NAME=x"])


def test_registry_build_providers_explicit_and_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = tmp_path / "dummy.json"
    config_path.write_text("{}", encoding="utf-8")
    created: list[tuple[Path | None, str]] = []

    def factory(path: Path | None, account: str) -> RegistrarProvider:
        created.append((path, account))
        return _provider("custom_dummy")

    registry.register_provider("custom_dummy", factory, replace=True)
    providers = registry.build_providers(
        [RegistrarSpec("custom_dummy", config_path, "acc1")],
        discover_defaults=False,
    )
    assert [provider.name for provider in providers] == ["custom_dummy"]
    assert created == [(config_path, "acc1")]
    registry.close_providers(providers)
    first = providers[0]
    assert isinstance(first, FakeProvider) and first.closed is True

    with pytest.raises(RegistrarConfigError):
        registry.build_providers(
            [RegistrarSpec("no_such_provider", config_path)],
            discover_defaults=False,
        )


def test_registry_discovers_default_provider_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DEPLOY_CONFIGS", str(tmp_path))
    monkeypatch.delenv("SP_CONFIG_PATH", raising=False)
    config_path = tmp_path / "custom_default.json"
    config_path.write_text("{}", encoding="utf-8")

    def factory(path: Path | None, account: str) -> RegistrarProvider:
        assert path == config_path
        return _provider("custom_default")

    registry.register_provider(
        "custom_default",
        factory,
        default_config_candidates=lambda: [config_path],
        replace=True,
    )
    providers = registry.build_providers([], discover_defaults=True)
    assert "custom_default" in [provider.name for provider in providers]
    assert "spaceship" not in [provider.name for provider in providers]
    registry.close_providers(providers)


def test_spaceship_provider_finds_other_account_and_preserves_auth_errors() -> None:
    from wp_site_deploy.registrars.providers.spaceship import SpaceshipProvider

    class FakeClient:
        account = "acc1"
        accounts: ClassVar[dict[str, dict[str, str]]] = {"acc1": {}, "acc2": {}}

        def __init__(self) -> None:
            self.updates: list[tuple[str, list[str], str | None]] = []
            self.other_error: Exception | None = None

        def get_nameservers(self, domain: str) -> Any:
            if domain == "current.com":
                return {"hosts": ["old1.example.net", "old2.example.net"]}
            return None

        def for_account(self, name: str) -> Any:
            outer = self

            class Child:
                def get_nameservers(self, domain: str) -> Any:
                    if outer.other_error is not None:
                        raise outer.other_error
                    if name == "acc2" and domain == "other.com":
                        return {"hosts": ["old3.example.net", "old4.example.net"]}
                    return None

            return Child()

        def update_nameservers(
            self,
            domain: str,
            provider: str,
            hosts: list[str],
            account: str | None = None,
        ) -> Any:
            self.updates.append((domain, hosts, account))
            return {"ok": True}

    class AuthError(Exception):
        pass

    AuthError.__name__ = "SpaceshipAuthError"

    client = FakeClient()
    provider = SpaceshipProvider(client)
    found = provider.find_domain("other.com")
    assert found is not None
    assert found.account == "acc2"
    assert found.nameservers == ("old3.example.net", "old4.example.net")
    assert provider.find_domain("unknown.com") is None
    provider.update_nameservers("other.com", ["ns1.example.net", "ns2.example.net"], account="acc2")
    assert client.updates == [
        ("other.com", ["ns1.example.net", "ns2.example.net"], "acc2")
    ]

    client2 = FakeClient()
    client2.other_error = AuthError("bad credentials")
    provider2 = SpaceshipProvider(client2)
    with pytest.raises(RegistrarError):
        provider2.find_domain("unknown.com")


def test_registry_skips_invalid_default_config_with_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DEPLOY_CONFIGS", str(tmp_path))
    monkeypatch.delenv("SP_CONFIG_PATH", raising=False)
    accounts_dir = tmp_path / "domain_accounts"
    accounts_dir.mkdir(parents=True)
    (accounts_dir / "ultahost.csv").write_text(
        "account,password,api_key\nacc1,pwd,\n", encoding="utf-8"
    )
    (accounts_dir / "namesilo.csv").write_text(
        "account,password,api_key\nacc1,pwd,valid-key\n", encoding="utf-8"
    )
    warnings: list[str] = []
    providers = registry.build_providers(
        [],
        discover_defaults=True,
        skip_invalid_defaults=True,
        warnings=warnings,
    )
    try:
        names = [provider.name for provider in providers]
        assert "namesilo" in names
        assert "ultahost" not in names
        assert any("ultahost" in message and "api_key" in message for message in warnings)
    finally:
        registry.close_providers(providers)
