from __future__ import annotations

import csv
import logging
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from wp_site_deploy import report, stage_cli
from wp_site_deploy.errors import ConfigError
from wp_site_deploy.logging_utils import StageLogger, setup_logging
from wp_site_deploy.models import DomainRow, ZoneState
from wp_site_deploy.registrars.base import (
    RegistrarDnssecResult,
    RegistrarDnssecSnapshot,
    RegistrarDomain,
    RegistrarProvider,
)
from wp_site_deploy.stages import cloudflare


def _write_ns_table(path: Path) -> None:
    path.write_text(
        "domain,nameserver1,nameserver2\n"
        "example.com,ns1.example.net,ns2.example.net\n"
        "example.org,ns1.example.net,ns2.example.net\n",
        encoding="utf-8",
    )


class FakeProvider(RegistrarProvider):
    name = "fake"
    capabilities = frozenset(
        {"nameservers.read", "nameservers.update", "domains.lookup"}
    )

    def __init__(self, domains: dict[str, tuple[str, ...]]) -> None:
        self.domains = domains
        self.updates: list[tuple[str, tuple[str, ...], str]] = []

    def find_domain(self, domain: str) -> RegistrarDomain | None:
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
        self.updates.append((domain, tuple(nameservers), account))
        self.domains[domain] = tuple(nameservers)


class DnssecFakeProvider(FakeProvider):
    name = "dnssec-fake"
    capabilities = frozenset(
        {
            "nameservers.read",
            "nameservers.update",
            "domains.lookup",
            "dnssec.read",
            "dnssec.disable",
        }
    )

    def __init__(
        self,
        domains: dict[str, tuple[str, ...]],
        statuses: dict[str, str],
    ) -> None:
        super().__init__(domains)
        self.statuses = dict(statuses)
        self.disable_calls: list[str] = []

    def read_dnssec(
        self, domain: str, *, account: str = ""
    ) -> RegistrarDnssecSnapshot:
        return RegistrarDnssecSnapshot(status=self.statuses[domain])

    def disable_dnssec(
        self, domain: str, *, account: str = ""
    ) -> RegistrarDnssecResult:
        self.disable_calls.append(domain)
        status = self.statuses[domain]
        if status == "disabled":
            return RegistrarDnssecResult(
                verified=True,
                changed=False,
                before="disabled",
                readback="disabled",
            )
        self.statuses[domain] = "disabled"
        return RegistrarDnssecResult(
            verified=True,
            changed=True,
            before=status,
            readback="disabled",
        )


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def test_ns_stage_manual_only_without_provider(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("DEPLOY_CONFIGS", str(tmp_path / "empty_configs"))
    monkeypatch.delenv("SP_CONFIG_PATH", raising=False)
    monkeypatch.setattr(stage_cli, "build_providers", lambda *a, **k: [])
    ns_table = tmp_path / "ns.csv"
    _write_ns_table(ns_table)
    result = tmp_path / "ns_result.csv"

    code = stage_cli.main(
        [
            "ns",
            "--ns-table",
            str(ns_table),
            "--result-csv",
            str(result),
            "--progress-interval",
            "0",
        ]
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "manual" in out
    assert "手动 NS 待办清单" in out
    assert "activation" in out and "--trigger-check" in out
    rows = _read_csv(result)
    assert [row["domain"] for row in rows] == ["example.com", "example.org"]
    assert all(row["ns_action"] == "manual" for row in rows)
    assert all(row["ns_provider"] == "manual" for row in rows)
    assert all(row["ns_manual_reason"] == "no-api-provider" for row in rows)
    todo = result.with_name("ns_result-manual-ns.csv")
    assert todo.exists()
    todo_rows = _read_csv(todo)
    assert [row["domain"] for row in todo_rows] == ["example.com", "example.org"]
    assert all("未配置可用的 API 域名商" in row["ns_manual_reason_text"] for row in todo_rows)


def test_ns_stage_reports_manual_reasons_and_generates_todo(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("DEPLOY_CONFIGS", str(tmp_path / "empty_configs"))
    monkeypatch.delenv("SP_CONFIG_PATH", raising=False)

    class SpaceshipFake(FakeProvider):
        name = "spaceship"

    provider = SpaceshipFake({})
    monkeypatch.setattr(stage_cli, "build_providers", lambda *a, **k: [provider])
    table = tmp_path / "table.tsv"
    table.write_text(
        "域名\t注册商\t数据采集员\t模板\t网站标题\t限制品类等级\t服务器\n"
        "example.com\t西部数码\t张三\t1.fr\t\t0\t192.0.2.20\n"
        "example.org\tultahost\t李四\t2.uk\t\t0\t192.0.2.20\n"
        "example.net\t飞船\t王五\t3.us\t\t0\t192.0.2.20\n",
        encoding="utf-8",
    )
    ns_table = tmp_path / "ns.csv"
    ns_table.write_text(
        "domain,nameserver1,nameserver2\n"
        "example.com,ns1.example.net,ns2.example.net\n"
        "example.org,ns1.example.net,ns2.example.net\n"
        "example.net,ns1.example.net,ns2.example.net\n",
        encoding="utf-8",
    )
    result = tmp_path / "mixed-result.csv"
    code = stage_cli.main(
        [
            "ns",
            "--ns-table",
            str(ns_table),
            "--table",
            str(table),
            "--result-csv",
            str(result),
            "--progress-interval",
            "0",
        ]
    )
    out = capsys.readouterr().out
    assert code == 0
    rows = {row["domain"]: row for row in _read_csv(result)}
    assert rows["example.com"]["registrar"] == "westcn"
    assert rows["example.com"]["ns_manual_reason"] == "registrar-not-integrated"
    assert rows["example.org"]["registrar"] == "ultahost"
    assert rows["example.org"]["ns_manual_reason"] == "provider-not-configured"
    assert rows["example.net"]["registrar"] == "spaceship"
    assert rows["example.net"]["ns_manual_reason"] == "account-not-covered"
    assert all(row["ns_action"] == "manual" for row in rows.values())

    todo = result.with_name("mixed-result-manual-ns.csv")
    assert todo.exists()
    todo_rows = {row["domain"]: row for row in _read_csv(todo)}
    assert todo_rows["example.com"]["registrar_name"] == "西部数码"
    assert todo_rows["example.com"]["user"] == "张三"
    assert todo_rows["example.org"]["registrar_name"] == "Ultahost"
    assert todo_rows["example.net"]["registrar_name"] == "Spaceship"
    assert "注册商未接入 API 适配器" in todo_rows["example.com"]["ns_manual_reason_text"]
    assert all("--trigger-check" in row["next_step"] for row in todo_rows.values())

    assert "注册商=西部数码；数量=1" in out
    assert "手动 NS 待办清单" in out
    assert "wp_site_stage.py activation" in out
    assert "wp_site_stage.py cf-provision" in out
    assert "--trigger-check" in out


def test_ns_stage_updates_via_provider_and_supports_dry_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = FakeProvider(
        {
            "example.com": ("ns1.example.net", "ns2.example.net"),
            "example.org": ("old1.example.net", "old2.example.net"),
        }
    )
    monkeypatch.setattr(stage_cli, "build_providers", lambda *a, **k: [provider])
    ns_table = tmp_path / "ns.csv"
    _write_ns_table(ns_table)

    dry_result = tmp_path / "dry.csv"
    code = stage_cli.main(
        [
            "ns",
            "--ns-table",
            str(ns_table),
            "--dry-run",
            "--result-csv",
            str(dry_result),
            "--progress-interval",
            "0",
        ]
    )
    assert code == 0
    dry_rows = {row["domain"]: row for row in _read_csv(dry_result)}
    assert dry_rows["example.com"]["ns_action"] == "unchanged"
    assert dry_rows["example.org"]["ns_action"] == "would-update"
    assert provider.updates == []

    applied_result = tmp_path / "applied.csv"
    code = stage_cli.main(
        [
            "ns",
            "--ns-table",
            str(ns_table),
            "--result-csv",
            str(applied_result),
            "--offset",
            "1",
            "--progress-interval",
            "0",
        ]
    )
    assert code == 0
    rows = _read_csv(applied_result)
    assert [row["domain"] for row in rows] == ["example.org"]
    assert rows[0]["ns_action"] == "updated"
    assert rows[0]["ns_provider"] == "fake:acct"
    assert provider.updates == [
        ("example.org", ("ns1.example.net", "ns2.example.net"), "acct")
    ]


def test_dnssec_stage_check_and_disable_modes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = DnssecFakeProvider(
        {
            "example.com": ("ns1.example.net", "ns2.example.net"),
            "example.org": ("ns1.example.net", "ns2.example.net"),
        },
        {"example.com": "disabled", "example.org": "enabled"},
    )
    monkeypatch.setattr(stage_cli, "build_providers", lambda *a, **k: [provider])
    ns_table = tmp_path / "ns.csv"
    _write_ns_table(ns_table)

    check_result = tmp_path / "dnssec_check.csv"
    code = stage_cli.main(
        [
            "dnssec",
            "--ns-table",
            str(ns_table),
            "--result-csv",
            str(check_result),
            "--progress-interval",
            "0",
        ]
    )
    assert code == 0
    check_rows = {row["domain"]: row for row in _read_csv(check_result)}
    assert check_rows["example.com"]["dnssec_action"] == "unchanged"
    assert check_rows["example.com"]["dnssec_status"] == "disabled"
    assert check_rows["example.com"]["dnssec_provider"] == "dnssec-fake:acct"
    assert check_rows["example.org"]["dnssec_action"] == "would-disable"
    assert check_rows["example.org"]["dnssec_status"] == "enabled"
    assert provider.disable_calls == []

    disable_result = tmp_path / "dnssec_disable.csv"
    code = stage_cli.main(
        [
            "dnssec",
            "--ns-table",
            str(ns_table),
            "--disable",
            "--result-csv",
            str(disable_result),
            "--progress-interval",
            "0",
        ]
    )
    assert code == 0
    disable_rows = {row["domain"]: row for row in _read_csv(disable_result)}
    assert disable_rows["example.com"]["dnssec_action"] == "unchanged"
    assert disable_rows["example.org"]["dnssec_action"] == "disabled"
    assert disable_rows["example.org"]["dnssec_status"] == "disabled"
    assert provider.disable_calls == ["example.com", "example.org"]


def test_ns_stage_blocks_dnssec_risk_unless_allowed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ns_table = tmp_path / "ns.csv"
    _write_ns_table(ns_table)

    blocked_provider = DnssecFakeProvider(
        {
            "example.com": ("ns1.example.net", "ns2.example.net"),
            "example.org": ("old1.example.net", "old2.example.net"),
        },
        {"example.com": "disabled", "example.org": "enabled"},
    )
    monkeypatch.setattr(
        stage_cli, "build_providers", lambda *a, **k: [blocked_provider]
    )
    blocked_result = tmp_path / "blocked.csv"
    code = stage_cli.main(
        [
            "ns",
            "--ns-table",
            str(ns_table),
            "--result-csv",
            str(blocked_result),
            "--progress-interval",
            "0",
        ]
    )
    assert code == 1
    blocked_rows = {row["domain"]: row for row in _read_csv(blocked_result)}
    assert blocked_rows["example.com"]["ns_action"] == "unchanged"
    assert blocked_rows["example.org"]["ns_action"] == "blocked"
    assert blocked_rows["example.org"]["dnssec_status"] == "enabled"
    assert "已阻止更新 NS" in blocked_rows["example.org"]["errors"]
    assert blocked_provider.updates == []

    allowed_provider = DnssecFakeProvider(
        {
            "example.com": ("ns1.example.net", "ns2.example.net"),
            "example.org": ("old1.example.net", "old2.example.net"),
        },
        {"example.com": "disabled", "example.org": "enabled"},
    )
    monkeypatch.setattr(
        stage_cli, "build_providers", lambda *a, **k: [allowed_provider]
    )
    allowed_result = tmp_path / "allowed.csv"
    code = stage_cli.main(
        [
            "ns",
            "--ns-table",
            str(ns_table),
            "--allow-dnssec-risk",
            "--result-csv",
            str(allowed_result),
            "--progress-interval",
            "0",
        ]
    )
    assert code == 0
    allowed_rows = {row["domain"]: row for row in _read_csv(allowed_result)}
    assert allowed_rows["example.org"]["ns_action"] == "updated"
    assert allowed_rows["example.org"]["dnssec_status"] == "enabled"
    assert allowed_provider.updates == [
        ("example.org", ("ns1.example.net", "ns2.example.net"), "acct")
    ]


def test_ns_stage_rejects_missing_ns_table(tmp_path: Path) -> None:
    code = stage_cli.main(
        ["ns", "--ns-table", str(tmp_path / "missing.csv"), "--no-result-csv"]
    )
    assert code == 1


def test_activation_stage_uses_existing_zones_without_server_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    table = tmp_path / "sites.csv"
    table.write_text(
        "域名,数据采集员\n"
        "example.com,张三\n"
        "missing.com,李四\n",
        encoding="utf-8",
    )
    cf_config = tmp_path / "cf_config.json"
    cf_config.write_text("{}", encoding="utf-8")

    states = [
        ZoneState(
            domain="example.com",
            zone_id="zone-1",
            zone_action="reused",
            zone_status="pending",
        ),
        ZoneState(
            domain="missing.com",
            zone_action="would-create",
        ),
    ]

    class FakeUpdater:
        pass

    captured: dict[str, Any] = {}

    def fake_prepare(rows: list[DomainRow], config: Any, stop_event: Any, logger: Any) -> Any:
        captured["rows"] = [row.domain for row in rows]
        return cloudflare.CloudflareContext(
            updater=FakeUpdater(), account={"name": "account1"}, states=states
        )

    def fake_wait_for_activation(
        *,
        updater: Any,
        states: list[ZoneState],
        config: Any,
        logger: Any,
        stop_event: Any,
        updaters: Any = None,
        on_done: Any = None,
    ) -> bool:
        captured["updaters"] = updaters
        states[0].activation = "active"
        captured["wait_called"] = True
        return True

    monkeypatch.setattr(cloudflare, "prepare", fake_prepare)
    monkeypatch.setattr(
        "wp_site_deploy.stages.activation.wait_for_activation",
        fake_wait_for_activation,
    )
    result = tmp_path / "activation.csv"
    code = stage_cli.main(
        [
            "activation",
            "--cf-config",
            str(cf_config),
            "--table",
            str(table),
            "--result-csv",
            str(result),
            "--progress-interval",
            "0",
        ]
    )
    assert code == 1
    assert captured["rows"] == ["example.com", "missing.com"]
    assert captured["wait_called"] is True
    rows = {row["domain"]: row for row in _read_csv(result)}
    assert rows["example.com"]["activation"] == "active"
    assert rows["missing.com"]["activation"] == "missing-zone"
    assert "zone not found" in rows["missing.com"]["errors"]


def test_summary_manual_groups_and_activation_timeout_hint(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    manual = ZoneState(
        domain="west.example",
        registrar_hint="westcn",
        nameservers=("ns1.example.net", "ns2.example.net"),
    )
    manual.ns_action = "manual"
    manual.ns_manual_reason = "registrar-not-integrated"
    pending = ZoneState(domain="pending.example", zone_id="zone-1")
    pending.activation = "pending:pending"
    logger = setup_logging()
    result_csv = tmp_path / "result.csv"
    todo_csv = tmp_path / "result-manual-ns.csv"
    report.print_summary(
        states=[manual, pending],
        stage_errors={},
        activation_timeout=True,
        ns_table=None,
        result_csv=result_csv,
        manual_ns_csv=todo_csv,
        logger=StageLogger(logger, "SUMMARY"),
        elapsed=1.0,
        cf_account="cf10",
        cf_config="cf_config.csv",
        table_path="table.csv",
    )
    out = capsys.readouterr().out
    assert "注册商=西部数码；数量=1" in out
    assert f"手动 NS 待办清单：{todo_csv}" in out
    assert (
        "python wp_site_stage.py activation --cf-config cf_config.csv "
        "--cf-account cf10 --table table.csv --trigger-check"
    ) in out
    assert "python wp_site_stage.py cf-provision" in out
    assert "存在未激活域名" in out
    assert out.count("--trigger-check") >= 2


def test_stage_helpers_validate_workers_and_slice() -> None:
    parser = stage_cli.build_parser()
    args = parser.parse_args(["ns", "--workers", "0"])
    with pytest.raises(ConfigError):
        stage_cli._validate_common_numbers(args)

    logger = logging.getLogger("wp_site_deploy.tests.stage_cli")
    logger.addHandler(logging.NullHandler())
    stage_logger = StageLogger(logger, "TEST")
    with pytest.raises(ConfigError):
        stage_cli._apply_slice(
            ["a"], 5, 1, label="记录", logger=stage_logger
        )


def test_stage_table_parsers_require_table_and_accept_server_from_table(
    tmp_path: Path,
) -> None:
    parser = stage_cli.build_parser()
    table = tmp_path / "table.csv"
    table.write_text(
        "域名\t注册商\t数据采集员\t模板\t网站标题\t限制品类等级\t服务器\n"
        "example.com\t飞船\t张三\t1.fr\t\t0\t192.0.2.20\n",
        encoding="utf-8",
    )
    server_config = tmp_path / "server_config.json"
    server_config.write_text(
        '{"servers":{"server2":{"ip":"192.0.2.20","ip_reverse":"198.51.100.30"}}}',
        encoding="utf-8",
    )
    with pytest.raises(SystemExit) as exc:
        parser.parse_args(["bt"])
    assert exc.value.code == 2

    args = parser.parse_args(
        [
            "bt",
            "--table",
            str(table),
            "--server-config",
            str(server_config),
        ]
    )
    assert args.server == ""
    rows, _ = stage_cli.tables.parse_domain_table(table)
    server, _ = stage_cli._load_server_context(args, rows)
    assert server.name == "server2"

    zone_args = parser.parse_args(
        [
            "cf-zone-dns",
            "--table",
            str(table),
            "--server-config",
            str(server_config),
        ]
    )
    assert stage_cli._resolve_reverse_ip(zone_args, rows) == "198.51.100.30"
    assert zone_args.include_wildcard is False

    wildcard_args = parser.parse_args(
        [
            "cf-zone-dns",
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--include-wildcard",
        ]
    )
    assert wildcard_args.include_wildcard is True
    prov_args = parser.parse_args(
        [
            "cf-provision",
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--include-wildcard",
        ]
    )
    assert prov_args.include_wildcard is True


def test_ns_stage_optional_table_supplies_registrar_hints(tmp_path: Path) -> None:
    table = tmp_path / "table.csv"
    table.write_text(
        "域名\t注册商\t数据采集员\t模板\t网站标题\t限制品类等级\t服务器\n"
        "example.com\t飞船\t张三\t1.fr\t\t0\t192.0.2.20\n",
        encoding="utf-8",
    )
    args = stage_cli.build_parser().parse_args(
        ["ns", "--ns-table", str(tmp_path / "ns.csv"), "--table", str(table)]
    )
    states = [
        ZoneState(domain="example.com"),
        ZoneState(domain="missing.com"),
    ]
    logger = logging.getLogger("wp_site_deploy.tests.stage_cli")
    logger.addHandler(logging.NullHandler())
    stage_cli._apply_registrar_hints(args, states, StageLogger(logger, "NS"))
    assert states[0].registrar_hint == "spaceship"
    assert states[0].user == "张三"
    assert states[1].registrar_hint == ""
    assert states[1].user == ""


class StageFakeMovedUpdater:
    def __init__(self) -> None:
        self.zones = [
            {"id": "id-a", "name": "a.example.com", "status": "moved"},
            {"id": "id-b", "name": "b.example.com", "status": "moved"},
            {"id": "id-active", "name": "active.example.com", "status": "active"},
        ]
        self.deleted: list[str] = []

    def get_all_zones(self) -> list[dict[str, Any]]:
        return [dict(zone) for zone in self.zones]

    def get_zone(self, zone_id: str) -> dict[str, Any]:
        for zone in self.zones:
            if zone["id"] == zone_id:
                return {"success": True, "result": dict(zone)}
        return {"success": True, "result": {}}

    def delete_zone(self, zone_id: str) -> dict[str, Any]:
        self.deleted.append(zone_id)
        self.zones = [zone for zone in self.zones if zone["id"] != zone_id]
        return {"success": True, "result": {"id": zone_id}}


def test_cf_remove_moved_stage_preview_then_execute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parser = stage_cli.build_parser()
    with pytest.raises(SystemExit) as exc:
        parser.parse_args(["cf-remove-moved"])
    assert exc.value.code == 2

    cf_config = tmp_path / "cf_config.csv"
    cf_config.write_text(
        "account,cf_api_email,password,cf_api_key\\n"
        "cf20,owner@example.com,,token\\n",
        encoding="utf-8",
    )
    updater = StageFakeMovedUpdater()
    monkeypatch.setattr(cloudflare, "load_accounts", lambda path: [{"name": "cf20"}])
    monkeypatch.setattr(
        cloudflare, "pick_account", lambda accounts, selector: accounts[0]
    )
    monkeypatch.setattr(
        cloudflare, "make_updater", lambda account, config, stop_event: updater
    )

    preview_csv = tmp_path / "preview.csv"
    preview_code = stage_cli.main(
        [
            "cf-remove-moved",
            "--cf-config",
            str(cf_config),
            "--cf-account",
            "cf20",
            "--result-csv",
            str(preview_csv),
            "--progress-interval",
            "0",
        ]
    )
    assert preview_code == 0
    assert updater.deleted == []
    preview_rows = _read_csv(preview_csv)
    assert [row["domain"] for row in preview_rows] == [
        "a.example.com",
        "b.example.com",
    ]
    assert all(row["zone_action"] == "would-remove" for row in preview_rows)

    execute_csv = tmp_path / "execute.csv"
    execute_code = stage_cli.main(
        [
            "cf-remove-moved",
            "--cf-config",
            str(cf_config),
            "--cf-account",
            "cf20",
            "--execute",
            "--limit",
            "1",
            "--result-csv",
            str(execute_csv),
            "--progress-interval",
            "0",
        ]
    )
    assert execute_code == 0
    assert updater.deleted == ["id-a"]
    execute_rows = _read_csv(execute_csv)
    assert [row["domain"] for row in execute_rows] == ["a.example.com"]
    assert execute_rows[0]["zone_action"] == "removed"
