from __future__ import annotations

import csv
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from wp_site_deploy import cli, ledger, paths, stage_cli, tables
from wp_site_deploy.errors import ConfigError
from wp_site_deploy.ledger_import import LedgerImportContext, import_result_files
from wp_site_deploy.logging_utils import StageLogger
from wp_site_deploy.models import DomainRow, ServerInfo, ZoneState
from wp_site_deploy.pipeline import Deployment
from wp_site_deploy.stages import activation, bt, cloudflare


def _logger(name: str = "wp_site_deploy.tests.ledger") -> logging.Logger:
    logger = logging.getLogger(name)
    logger.addHandler(logging.NullHandler())
    return logger


def _write_table(
    path: Path,
    rows: list[str],
    *,
    delimiter: str = ",",
    header: str = "域名,注册商,数据采集员,模板,网站标题,限制品类等级,服务器,CF账号",
) -> Path:
    path.write_text(header + "\n" + "\n".join(rows) + "\n", encoding="utf-8")
    return path


def _server_config(path: Path) -> Path:
    path.write_text(
        json.dumps(
            {
                "servers": {
                    "server2": {
                        "ip": "192.0.2.20",
                        "ip_reverse": "192.0.2.20",
                        "ssh": {"user": "root", "port": "22"},
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    return path


def _cf_evidence(domain: str = "a.example.com") -> dict[str, Any]:
    return {
        "zone_id": f"zone-{domain}",
        "zone_status": "active",
        "zone_action": "reused",
        "nameservers": ["aitana.ns.cloudflare.com", "jeremy.ns.cloudflare.com"],
        "dns_status": "@:added;www:added;*:added",
    }


def _provision_evidence(
    *, email: str = "ok", ssl: str = "flexible", security: str = "ok=6/6"
) -> dict[str, Any]:
    return {
        "provision": {
            "activation": "skipped",
            "record_status": "@:unchanged;www:unchanged",
            "email_status": email,
            "ssl_status": ssl,
            "security_status": security,
            "error": "",
        }
    }


def test_ledger_roundtrip_matching_force_batch_and_corrupt_backup(
    tmp_path: Path,
) -> None:
    path = tmp_path / "deploy-ledger.json"
    booked = ledger.DeployLedger(path, logger=_logger(), autosave_interval=0)
    params = ledger.cf_params(
        cf_account="cf10", backend_ip="192.0.2.20", reverse_ip="192.0.2.20"
    )
    evidence = _cf_evidence()
    booked.record_success("Example.COM", "cf", params, evidence)
    booked.batch_record_success(
        "nginx:server2:/www/site_table.conf", {"domains": ["a.example.com"]}, {"ok": True}
    )
    booked.flush()
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["version"] == ledger.LEDGER_VERSION
    assert "example.com" in data["entries"]

    reloaded = ledger.DeployLedger(path, logger=_logger())
    assert reloaded.get_success("example.com", "cf", params) == evidence
    assert reloaded.get_success(
        "example.com", "cf", {**params, "ttl": 2}
    ) is None
    assert reloaded.has_any_entry(["example.com"], "cf") is True

    forced = ledger.DeployLedger(path, logger=_logger(), force_stages={"cf"})
    assert forced.get_success("example.com", "cf", params) is None
    assert forced.has_any_entry(["example.com"], "cf") is False
    assert reloaded.batch_get_success(
        "nginx:server2:/www/site_table.conf", {"domains": ["a.example.com"]}
    ) == {"ok": True}
    forced_nginx = ledger.DeployLedger(
        path, logger=_logger(), force_stages={"nginx"}
    )
    assert (
        forced_nginx.batch_get_success(
            "nginx:server2:/www/site_table.conf",
            {"domains": ["a.example.com"]},
        )
        is None
    )

    reloaded.clear("example.com", "cf")
    assert reloaded.get_success("example.com", "cf", params) is None

    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{bad json", encoding="utf-8")
    recovered = ledger.DeployLedger(corrupt, logger=_logger())
    backups = list(tmp_path.glob("corrupt.json.corrupt-*"))
    assert len(backups) == 1
    assert booked.path == path
    assert recovered.get_success("example.com", "cf", params) is None


def test_ledger_param_and_evidence_validation() -> None:
    base = ledger.cf_params(
        cf_account="cf10",
        backend_ip="192.0.2.20",
        reverse_ip="192.0.2.20",
        include_wildcard=False,
    )
    assert base["record_names"] == ["@", "www"]
    assert ledger.cf_evidence_ok(_cf_evidence(), base) is True
    wildcard = ledger.cf_params(
        cf_account="cf10",
        backend_ip="192.0.2.20",
        reverse_ip="192.0.2.20",
        include_wildcard=True,
    )
    assert wildcard["record_names"] == ["@", "www", "*"]
    assert ledger.cf_evidence_ok(_cf_evidence(), wildcard) is True
    missing_wildcard = dict(
        _cf_evidence(), dns_status="@:added;www:added"
    )
    assert ledger.cf_evidence_ok(missing_wildcard, wildcard) is False
    failed_dns = dict(_cf_evidence(), dns_status="@:added;www:error")
    assert ledger.cf_evidence_ok(failed_dns, base) is False

    prov_params = ledger.provision_params(
        cf_account="cf10",
        zone_id="zone-a.example.com",
        reverse_ip="192.0.2.20",
        ssl_mode="flexible",
        forward_email="forward@example.com",
        security=True,
        optimize=True,
    )
    ok = _provision_evidence()
    assert ledger.provision_evidence_ok(ok, prov_params) is True
    deferred = _provision_evidence(email="deferred:requires-active-zone")
    assert ledger.provision_evidence_ok(deferred, prov_params) is True
    pending_email = _provision_evidence(email="pending_verification:wait")
    assert ledger.provision_evidence_ok(pending_email, prov_params) is False
    wrong_ssl = _provision_evidence(ssl="strict")
    assert ledger.provision_evidence_ok(wrong_ssl, prov_params) is False
    security_error = _provision_evidence(security="ok=5/6;errors=ssl:boom")
    assert ledger.provision_evidence_ok(security_error, prov_params) is False

    assert ledger.parse_force_stages("cf,prov,all") == set(ledger.ALL_STAGES)
    assert ledger.parse_force_stages("act") == {"activation"}
    with pytest.raises(ConfigError, match="未知的强制重跑阶段"):
        ledger.parse_force_stages("unknown")


def test_ledger_provision_prefix_whitelist_fingerprint_and_evidence() -> None:
    base_params = ledger.provision_params(
        cf_account="cf10",
        zone_id="zone-a.example.com",
        reverse_ip="192.0.2.20",
        ssl_mode="flexible",
        forward_email="forward@example.com",
        security=True,
        optimize=True,
    )
    assert "email_prefixes" not in base_params
    prefix_params = ledger.provision_params(
        cf_account="cf10",
        zone_id="zone-a.example.com",
        reverse_ip="192.0.2.20",
        ssl_mode="flexible",
        forward_email="forward@example.com",
        email_prefixes="Support, support, contact",
        security=True,
        optimize=True,
    )
    assert prefix_params["email_prefixes"] == "support,contact"
    assert base_params != prefix_params

    prefix_evidence = {
        "provision": {
            **_provision_evidence()["provision"],
            "email_mode": "prefix-only",
            "email_prefixes": "support,contact",
        }
    }
    assert ledger.provision_evidence_ok(prefix_evidence, prefix_params) is True
    wrong_prefixes = {
        "provision": {
            **prefix_evidence["provision"],
            "email_prefixes": "support",
        }
    }
    assert ledger.provision_evidence_ok(wrong_prefixes, prefix_params) is False
    catch_all_evidence = {
        "provision": {
            **prefix_evidence["provision"],
            "email_mode": "catch-all",
            "email_prefixes": "",
        }
    }
    assert ledger.provision_evidence_ok(catch_all_evidence, prefix_params) is False
    assert ledger.provision_evidence_ok(catch_all_evidence, base_params) is True
    assert ledger.provision_evidence_ok(prefix_evidence, base_params) is False
    old_evidence = _provision_evidence()
    assert ledger.provision_evidence_ok(old_evidence, base_params) is True


def test_import_result_files_maps_only_successful_stages(tmp_path: Path) -> None:
    rows = [
        DomainRow(
            domain="a.example.com",
            user="张三",
            registrar="spaceship",
            ip="192.0.2.20",
            reverse_ip="192.0.2.20",
        ),
        DomainRow(
            domain="b.example.com",
            user="李四",
            registrar="ultahost",
            ip="192.0.2.20",
            reverse_ip="192.0.2.20",
        ),
        DomainRow(
            domain="c.example.com",
            user="王五",
            registrar="ultahost",
            ip="192.0.2.20",
            reverse_ip="192.0.2.20",
        ),
    ]
    result = tmp_path / "result.csv"
    header = [
        "domain",
        "zone_id",
        "zone_action",
        "zone_status",
        "nameserver1",
        "nameserver2",
        "dns_status",
        "ns_action",
        "ns_provider",
        "provision_activation",
        "provision_dns",
        "provision_email",
        "provision_ssl",
        "provision_security",
        "provision_error",
        "bt_status",
        "activation",
        "errors",
    ]
    common = {
        "zone_action": "created",
        "nameserver1": "aitana.ns.cloudflare.com",
        "nameserver2": "jeremy.ns.cloudflare.com",
        "dns_status": "@:added;www:added;*:added",
        "provision_activation": "skipped",
        "provision_dns": "@:unchanged;www:unchanged",
        "provision_email": "ok",
        "provision_ssl": "flexible",
        "provision_security": "ok=6/6",
        "provision_error": "",
        "errors": "",
    }
    records = [
        {
            **common,
            "domain": "a.example.com",
            "zone_id": "zone-a",
            "zone_status": "active",
            "ns_action": "updated",
            "ns_provider": "spaceship:acc",
            "bt_status": "exists",
            "activation": "active",
        },
        {
            **common,
            "domain": "b.example.com",
            "zone_id": "zone-b",
            "zone_status": "pending",
            "ns_action": "manual",
            "ns_provider": "manual",
            "provision_email": "deferred:requires-active-zone",
            "bt_status": "exists",
            "activation": "skipped",
        },
        {
            **common,
            "domain": "c.example.com",
            "zone_id": "zone-c",
            "zone_status": "pending",
            "ns_action": "unverified",
            "provision_email": "error:boom",
            "bt_status": "error",
            "activation": "skipped",
        },
        {
            **common,
            "domain": "unknown.example.com",
            "zone_id": "zone-unknown",
            "zone_status": "active",
            "ns_action": "updated",
            "bt_status": "exists",
            "activation": "active",
        },
    ]
    with result.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=header)
        writer.writeheader()
        writer.writerows(records)

    context = LedgerImportContext(
        rows_by_domain={row.domain: row for row in rows},
        cf_accounts={
            "a.example.com": "cf10",
            "b.example.com": "cf10",
            "c.example.com": "cf10",
        },
        backend_ip="192.0.2.20",
        ssl_mode="flexible",
        forward_email="forward@example.com",
        security=True,
        optimize=True,
        server_name="server2",
        server_ip="192.0.2.20",
        sites_home="/www/wwwroot",
        team_mapping={},
    )
    path = tmp_path / "ledger.json"
    booked = ledger.DeployLedger(path, logger=_logger(), autosave_interval=0)
    summary = import_result_files(
        [result],
        context=context,
        ledger=booked,
        logger=StageLogger(_logger(), "LEDGER"),
    )
    booked.flush()
    assert summary.matched_rows == 3
    assert summary.skipped_rows == 1
    reloaded = ledger.DeployLedger(path, logger=_logger())
    a_stages = reloaded.stage_counts(["a.example.com"])
    assert a_stages == {
        "cf": 1,
        "ns": 1,
        "provision": 1,
        "bt": 1,
        "activation": 1,
    }
    b_stages = reloaded.stage_counts(["b.example.com"])
    assert b_stages == {
        "cf": 1,
        "ns": 0,
        "provision": 1,
        "bt": 1,
        "activation": 0,
    }
    c_stages = reloaded.stage_counts(["c.example.com"])
    assert c_stages == {
        "cf": 1,
        "ns": 0,
        "provision": 0,
        "bt": 0,
        "activation": 0,
    }
    assert reloaded.get_success("a.example.com", "activation", {
        "cf_account": "cf10",
        "zone_id": "zone-a",
    }) == {"activation": "active", "zone_status": "active"}
    assert reloaded.get_success("b.example.com", "ns", ledger.ns_params([
        "aitana.ns.cloudflare.com",
        "jeremy.ns.cloudflare.com",
    ])) is None
    assert reloaded.batch_keys() == []

    bad = tmp_path / "bad.csv"
    bad.write_text("域名,状态\na.example.com,active\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="缺少 domain 列"):
        import_result_files(
            [bad],
            context=context,
            ledger=booked,
            logger=StageLogger(_logger(), "LEDGER"),
        )


def test_import_result_files_accepts_gbk_csv_and_rejects_unknown_encoding(
    tmp_path: Path,
) -> None:
    rows = [
        DomainRow(
            domain="a.example.com",
            user="张三",
            registrar="spaceship",
            ip="192.0.2.20",
            reverse_ip="192.0.2.20",
        )
    ]
    context = LedgerImportContext(
        rows_by_domain={row.domain: row for row in rows},
        cf_accounts={"a.example.com": "cf10"},
        backend_ip="192.0.2.20",
    )
    ledger_path = tmp_path / "import-ledger.json"
    booked = ledger.DeployLedger(ledger_path, logger=_logger(), autosave_interval=0)

    gbk = tmp_path / "result_gbk.csv"
    gbk.write_bytes(
        "domain,user\na.example.com,张三\n".encode("gbk")
    )
    summary = import_result_files(
        [gbk],
        context=context,
        ledger=booked,
        logger=StageLogger(_logger(), "LEDGER"),
    )
    assert summary.files == 1
    assert summary.matched_rows == 1
    assert summary.skipped_rows == 0

    invalid = tmp_path / "result_invalid.csv"
    invalid.write_bytes(b"\xff\xff\xff")
    with pytest.raises(ConfigError, match="编码无法识别"):
        import_result_files(
            [invalid],
            context=context,
            ledger=booked,
            logger=StageLogger(_logger(), "LEDGER"),
        )


def test_stage_cli_ledger_status_import_and_short_options(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    table = _write_table(
        tmp_path / "sites.csv",
        [
            "a.example.com,飞船,张三,1.fr,,0,192.0.2.20,cf10",
        ],
    )
    result = tmp_path / "result.csv"
    result.write_text(
        "domain,zone_id,zone_action,zone_status,nameserver1,nameserver2,"
        "dns_status,ns_action,ns_provider,provision_activation,provision_dns,"
        "provision_email,provision_ssl,provision_security,provision_error,"
        "bt_status,activation,errors\n"
        "a.example.com,zone-a,reused,active,ns1.example.net,ns2.example.net,"
        "@:added;www:added,unchanged,spaceship,skipped,@:unchanged;www:unchanged,"
        "ok,flexible,ok=6/6,,exists,active,\n",
        encoding="utf-8",
    )
    context = LedgerImportContext(
        rows_by_domain={
            "a.example.com": DomainRow(
                domain="a.example.com",
                user="张三",
                registrar="spaceship",
                ip="192.0.2.20",
                reverse_ip="192.0.2.20",
            )
        },
        cf_accounts={"a.example.com": "cf10"},
        backend_ip="192.0.2.20",
        ssl_mode="flexible",
        forward_email="forward@example.com",
        security=True,
        optimize=True,
        server_name="server2",
        server_ip="192.0.2.20",
        sites_home="/www/wwwroot",
        team_mapping={},
    )
    monkeypatch.setattr(
        stage_cli,
        "_build_ledger_import_context",
        lambda args, rows, log: context,
    )
    default_path = tmp_path / "deploy_results" / "sites.deploy-ledger.json"
    assert paths.default_ledger_path(table) == default_path

    parser = stage_cli.build_parser()
    args = parser.parse_args(["ledger", "--table", str(table), "-L", str(tmp_path / "x.json")])
    assert args.ledger == str(tmp_path / "x.json")
    bt_args = parser.parse_args(
        ["bt", "--table", str(table), "-L", str(tmp_path / "x.json"), "-F", "bt"]
    )
    assert bt_args.force_stages == "bt"
    assert stage_cli.main(
        [
            "ledger",
            "--table",
            str(table),
            "--import-result",
            str(result),
            "--dry-run",
            "--quiet",
        ]
    ) == 0
    assert not default_path.exists()
    assert stage_cli.main(
        [
            "ledger",
            "--table",
            str(table),
            "--import-result",
            str(result),
            "--quiet",
        ]
    ) == 0
    assert default_path.exists()
    loaded = ledger.DeployLedger(default_path, logger=_logger())
    assert loaded.stage_counts(["a.example.com"]) == {
        "cf": 1,
        "ns": 1,
        "provision": 1,
        "bt": 1,
        "activation": 1,
    }

    server_config = _server_config(tmp_path / "server_config.json")
    full_parser = cli.build_parser()
    full_args = full_parser.parse_args(
        [
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--local-debug",
            "-L",
            str(default_path),
            "-F",
            "cf,prov",
        ]
    )
    options = cli.build_options(full_args)
    assert options.ledger_path == default_path
    assert options.force_stages == {"cf", "provision"}
    conflict = full_parser.parse_args(
        [
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--local-debug",
            "-L",
            str(default_path),
            "--no-deploy-ledger",
        ]
    )
    with pytest.raises(ConfigError, match="不能与"):
        cli.build_options(conflict)


def test_stage_zone_dns_uses_prefilled_ledger_without_zone_listing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    table = _write_table(
        tmp_path / "sites.csv",
        ["a.example.com,飞船,张三,1.fr,,0,192.0.2.20,cf10"],
    )
    server_config = _server_config(tmp_path / "server_config.json")
    ledger_path = tmp_path / "sites.deploy-ledger.json"
    params = ledger.cf_params(
        cf_account="cf10", backend_ip="192.0.2.20", reverse_ip="192.0.2.20"
    )
    booked = ledger.DeployLedger(ledger_path, logger=_logger(), autosave_interval=0)
    booked.record_success("a.example.com", "cf", params, _cf_evidence())
    booked.flush()

    args = stage_cli.build_parser().parse_args(
        [
            "cf-zone-dns",
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--ns-table",
            str(tmp_path / "ns.csv"),
            "--ledger",
            str(ledger_path),
            "--no-result-csv",
        ]
    )
    captured: dict[str, Any] = {}

    def fake_prepare(
        rows: Any,
        cfg: Any,
        stop: Any,
        log: Any,
        *,
        prefilled: Any = None,
    ) -> Any:
        captured["prefilled"] = sorted((prefilled or {}).keys())
        states = [prefilled[row.domain] for row in rows]
        return SimpleNamespace(states=states, updater=object(), updaters={})

    def fake_apply(
        context: Any,
        *,
        reverse_ips: Any,
        config: Any,
        logger: Any,
        on_done: Any = None,
    ) -> None:
        captured["apply_states_skipped"] = [
            state.is_ledger_skipped("cf") for state in context.states
        ]
        captured["on_done"] = on_done

    monkeypatch.setattr(
        stage_cli, "_cf_config_from_args", lambda args: object()
    )
    monkeypatch.setattr(
        stage_cli,
        "_resolve_cf_account_names",
        lambda rows, cfg: {"a.example.com": "cf10"},
    )
    monkeypatch.setattr(stage_cli.cloudflare, "prepare", fake_prepare)
    monkeypatch.setattr(stage_cli.cloudflare, "apply", fake_apply)
    monkeypatch.setattr(
        stage_cli.tables, "write_nameservers_csv", lambda path, states: (1, [])
    )
    exit_code = stage_cli._run_cf_zone_dns(args, _logger())
    assert exit_code == 0
    assert captured["prefilled"] == ["a.example.com"]
    assert captured["apply_states_skipped"] == [True]
    assert captured["on_done"] is not None


def test_stage_functions_skip_marked_states_and_call_callbacks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # cloudflare.apply：只处理未标记 cf 的域名
    skipped = ZoneState(
        domain="skipped.example.com",
        zone_id="zone-s",
        nameservers=("n1", "n2"),
        zone_action="reused",
    )
    ledger.hydrate_cf_state(skipped, _cf_evidence("skipped.example.com"))
    active = ZoneState(
        domain="active.example.com",
        zone_id="zone-a",
        nameservers=("n1", "n2"),
        zone_action="reused",
    )
    calls: list[tuple[str, bool]] = []

    class FakeCfUpdater:
        def ensure_dns_record(self, *args: Any, **kwargs: Any) -> tuple[str, str]:
            return "unchanged", ""

    context = cloudflare.CloudflareContext(
        updater=FakeCfUpdater(),
        account={"name": "cf10"},
        states=[skipped, active],
        updaters={"cf10": FakeCfUpdater()},
    )
    cfg = cloudflare.CloudflareConfig(config_path=tmp_path / "cf.csv", account_selector="cf10")
    cloudflare.apply(
        context,
        reverse_ips={
            "skipped.example.com": "192.0.2.20",
            "active.example.com": "192.0.2.20",
        },
        config=cfg,
        logger=StageLogger(_logger(), "CF"),
        on_done=lambda state, ok: calls.append((state.domain, ok)),
    )
    assert calls == [("active.example.com", True)]

    # bt：标记 bt 的域名不调用 add_site
    class FakeBtClient:
        def __init__(self) -> None:
            self.added: list[str] = []

        def get_sites(self, limit: int = 0) -> list[dict[str, str]]:
            return []

        def add_site(self, **kwargs: Any) -> dict[str, Any]:
            self.added.append(kwargs["webname"]["domain"])
            return {"status": True}

        def set_filebody(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            return {"status": True}

    bt_skipped = ZoneState(domain="old.example.com", user="张三")
    ledger.hydrate_bt_state(bt_skipped, {"bt_status": "exists"})
    bt_new = ZoneState(domain="new.example.com", user="张三")
    client = FakeBtClient()
    bt_config = bt.BtConfig(
        server=ServerInfo(name="server2", ip="192.0.2.20", reverse_ip="192.0.2.20")
    )
    bt_calls: list[str] = []
    bt.create_sites(
        client=client,
        states=[bt_skipped, bt_new],
        config=bt_config,
        logger=StageLogger(_logger(), "BT"),
        on_done=lambda state, ok: bt_calls.append(f"{state.domain}:{ok}"),
    )
    assert client.added == ["new.example.com"]
    assert bt_calls == ["new.example.com:True"]

    # activation：标记 activation 的域名不查询，正常域名查询后回调
    class FakeActUpdater:
        def __init__(self) -> None:
            self.called: list[str] = []

        def get_zone(self, zone_id: str) -> dict[str, Any]:
            self.called.append(zone_id)
            return {"success": True, "result": {"status": "active"}}

    act_skipped = ZoneState(domain="done.example.com", zone_id="zone-done")
    ledger.hydrate_activation_state(
        act_skipped, {"activation": "active", "zone_status": "active"}
    )
    act_pending = ZoneState(domain="pending.example.com", zone_id="zone-pending")
    updater = FakeActUpdater()
    act_calls: list[str] = []
    ok = activation.wait_for_activation(
        updater=updater,
        states=[act_skipped, act_pending],
        config=activation.ActivationConfig(retry_gap=0.01, max_retries=0),
        logger=StageLogger(_logger(), "ACTIVATE"),
        stop_event=__import__("threading").Event(),
        on_done=lambda state, ok: act_calls.append(state.domain),
    )
    assert ok is True
    assert updater.called == ["zone-pending"]
    assert act_calls == ["pending.example.com"]

    # 结果 CSV 记录 ledger_skipped
    result_csv = tmp_path / "result.csv"
    tables.write_result_csv(result_csv, [skipped])
    with result_csv.open(encoding="utf-8-sig", newline="") as handle:
        row = next(csv.DictReader(handle))
    assert row["ledger_skipped"] == "cf"


def test_stage_cf_provision_deferred_email_backfills_only_when_activation_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    table = _write_table(
        tmp_path / "sites.csv",
        ["a.example.com,飞船,张三,1.fr,,0,192.0.2.20,cf10"],
    )
    server_config = _server_config(tmp_path / "server_config.json")
    settings = cloudflare.ProvisionSettings(
        ssl_mode="flexible",
        forward_email="forward@example.com",
        security=True,
        optimize=True,
    )
    monkeypatch.setattr(
        stage_cli, "_cf_config_from_args", lambda args: object()
    )
    monkeypatch.setattr(
        stage_cli,
        "_resolve_cf_account_maps",
        lambda rows, cfg: (
            {"a.example.com": "cf10"},
            {"cf10": {"name": "cf10", "email": "forward@example.com"}},
        ),
    )
    monkeypatch.setattr(
        cloudflare, "resolve_provision_settings", lambda cfg: settings
    )
    monkeypatch.setattr(
        cloudflare, "missing_provision_settings", lambda cfg: []
    )
    calls = {"provision": 0, "backfill": 0}

    def fake_prepare(
        rows: Any,
        cfg: Any,
        stop: Any,
        log: Any,
        *,
        prefilled: Any = None,
    ) -> Any:
        return SimpleNamespace(
            states=[prefilled[row.domain] for row in rows],
            updater=object(),
            updaters={"cf10": object()},
        )

    def fake_provision(**kwargs: Any) -> None:
        calls["provision"] += 1

    def fake_backfill(**kwargs: Any) -> int:
        calls["backfill"] += 1
        states = kwargs["states"]
        on_done = kwargs.get("on_done")
        for state in states:
            if (
                state.activation == "active"
                and state.provision.get("email_status")
                == "deferred:requires-active-zone"
            ):
                state.provision["email_status"] = "ok"
                if on_done is not None:
                    on_done(state, True)
        return 0

    monkeypatch.setattr(stage_cli.cloudflare, "prepare", fake_prepare)
    monkeypatch.setattr(
        stage_cli.cloudflare, "provision_with_updater", fake_provision
    )
    monkeypatch.setattr(
        stage_cli.cloudflare, "backfill_deferred_email", fake_backfill
    )

    def _write_ledger(path: Path, *, activation_recorded: bool) -> None:
        booked = ledger.DeployLedger(path, logger=_logger(), autosave_interval=0)
        booked.record_success(
            "a.example.com",
            "cf",
            ledger.cf_params(
                cf_account="cf10",
                backend_ip="192.0.2.20",
                reverse_ip="192.0.2.20",
            ),
            {
                "zone_id": "zone-a",
                "zone_status": "pending",
                "zone_action": "created",
                "nameservers": ["n1.example.net", "n2.example.net"],
                "dns_status": "@:added;www:added",
            },
        )
        booked.record_success(
            "a.example.com",
            "provision",
            ledger.provision_params(
                cf_account="cf10",
                zone_id="zone-a",
                reverse_ip="192.0.2.20",
                ssl_mode="flexible",
                forward_email="forward@example.com",
                security=True,
                optimize=True,
            ),
            _provision_evidence(email="deferred:requires-active-zone"),
        )
        if activation_recorded:
            booked.record_success(
                "a.example.com",
                "activation",
                ledger.activation_params(
                    cf_account="cf10", zone_id="zone-a"
                ),
                {"activation": "active", "zone_status": "active"},
            )
        booked.flush()

    def _args(ledger_path: Path) -> Any:
        return stage_cli.build_parser().parse_args(
            [
                "cf-provision",
                "--table",
                str(table),
                "--server-config",
                str(server_config),
                "--ledger",
                str(ledger_path),
                "--no-result-csv",
            ]
        )

    ledger_no_activation = tmp_path / "no-activation.json"
    _write_ledger(ledger_no_activation, activation_recorded=False)
    assert stage_cli._run_cf_provision(
        _args(ledger_no_activation), _logger()
    ) == 0
    assert calls == {"provision": 1, "backfill": 0}

    calls.update({"provision": 0, "backfill": 0})
    ledger_active = tmp_path / "active.json"
    _write_ledger(ledger_active, activation_recorded=True)
    assert stage_cli._run_cf_provision(
        _args(ledger_active), _logger()
    ) == 0
    assert calls == {"provision": 0, "backfill": 1}
    reloaded = ledger.DeployLedger(ledger_active, logger=_logger())
    evidence = reloaded.get_success(
        "a.example.com",
        "provision",
        ledger.provision_params(
            cf_account="cf10",
            zone_id="zone-a",
            reverse_ip="192.0.2.20",
            ssl_mode="flexible",
            forward_email="forward@example.com",
            security=True,
            optimize=True,
        ),
    )
    assert evidence is not None
    assert evidence["provision"]["email_status"] == "ok"


def test_pipeline_full_skip_uses_ledger_without_remote_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    table = _write_table(
        tmp_path / "sites.csv",
        [
            "a.example.com,飞船,张三,1.fr,,0,192.0.2.20,cf10",
            "b.example.com,ultahost,李四,2.us,,0,192.0.2.20,cf10",
        ],
    )
    server_config = _server_config(tmp_path / "server_config.json")
    cf_config = tmp_path / "cf_config.csv"
    cf_config.write_text("account\ncf10\n", encoding="utf-8")
    defaults = tmp_path / "defaults.json"
    defaults.write_text(
        json.dumps(
            {
                "ssl_mode": "flexible",
                "security_mode": 1,
                "default_forward_email": "forward@example.com",
            }
        ),
        encoding="utf-8",
    )
    team_json = tmp_path / "team.json"
    team_json.write_text("{}", encoding="utf-8")
    ns_table = tmp_path / "ns.csv"
    routes_map = tmp_path / "routes.map.conf"
    ledger_path = tmp_path / "deploy-ledger.json"
    settings = cloudflare.ProvisionSettings(
        ssl_mode="flexible",
        forward_email="forward@example.com",
        security=True,
        optimize=True,
    )
    booked = ledger.DeployLedger(ledger_path, logger=_logger(), autosave_interval=0)
    nameservers = ["aitana.ns.cloudflare.com", "jeremy.ns.cloudflare.com"]
    rows = [
        ("a.example.com", "张三"),
        ("b.example.com", "李四"),
    ]
    for domain, user in rows:
        zone_id = f"zone-{domain}"
        booked.record_success(
            domain,
            "cf",
            ledger.cf_params(
                cf_account="cf10",
                backend_ip="192.0.2.20",
                reverse_ip="192.0.2.20",
            ),
            {
                "zone_id": zone_id,
                "zone_status": "active",
                "zone_action": "reused",
                "nameservers": nameservers,
                "dns_status": "@:added;www:added",
            },
        )
        booked.record_success(
            domain,
            "ns",
            ledger.ns_params(nameservers),
            {"ns_action": "updated", "ns_provider": "spaceship:acc"},
        )
        booked.record_success(
            domain,
            "provision",
            ledger.provision_params(
                cf_account="cf10",
                zone_id=zone_id,
                reverse_ip="192.0.2.20",
                ssl_mode="flexible",
                forward_email="forward@example.com",
                security=True,
                optimize=True,
            ),
            _provision_evidence(),
        )
        booked.record_success(
            domain,
            "bt",
            ledger.bt_params(
                server_name="server2",
                server_ip="192.0.2.20",
                sites_home="/www/wwwroot",
                user=user,
                team_mapping={},
            ),
            {"bt_status": "exists"},
        )
        booked.record_success(
            domain,
            "activation",
            ledger.activation_params(cf_account="cf10", zone_id=zone_id),
            {"activation": "active", "zone_status": "active"},
        )
    nginx_key = "nginx:server2:/www/site_table.conf"
    booked.batch_record_success(
        nginx_key,
        ledger.nginx_params(
            server_name="server2",
            server_ip="192.0.2.20",
            remote_site_table="/www/site_table.conf",
            domains=[domain for domain, _ in rows],
        ),
        {"server": "server2", "domains": 2},
    )
    booked.flush()

    calls: dict[str, Any] = {}

    def fake_load_accounts(path: Path) -> list[dict[str, Any]]:
        return [{"name": "cf10"}]

    def fake_prepare(
        rows: Any,
        config: Any,
        stop: Any,
        logger: Any,
        *,
        prefilled: Any = None,
    ) -> Any:
        calls["prefilled"] = sorted((prefilled or {}).keys())
        states = [prefilled[row.domain] for row in rows]
        return cloudflare.CloudflareContext(
            updater=object(),
            account={"name": "cf10"},
            states=states,
            updaters={"cf10": object()},
            accounts={"cf10": {"name": "cf10"}},
        )

    def fake_apply(context: Any, **kwargs: Any) -> None:
        calls["apply_skipped"] = [
            state.is_ledger_skipped("cf") for state in context.states
        ]

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("不应调用远端阶段")

    monkeypatch.setattr(cloudflare, "load_accounts", fake_load_accounts)
    monkeypatch.setattr(
        cloudflare, "resolve_provision_settings", lambda config: settings
    )
    monkeypatch.setattr(cloudflare, "prepare", fake_prepare)
    monkeypatch.setattr(cloudflare, "apply", fake_apply)
    monkeypatch.setattr(cloudflare, "provision_with_updater", forbidden)
    monkeypatch.setattr(bt, "make_client", forbidden)
    monkeypatch.setattr(
        "wp_site_deploy.stages.nginx.update_nginx_vhosts", forbidden
    )

    options = cli.build_options(
        cli.build_parser().parse_args(
            [
                "--table",
                str(table),
                "--server-config",
                str(server_config),
                "--cf-config",
                str(cf_config),
                "--cf-defaults",
                str(defaults),
                "--team-json",
                str(team_json),
                "--ns-table",
                str(ns_table),
                "--routes-map",
                str(routes_map),
                "--ledger",
                str(ledger_path),
                "--no-result-csv",
                "--progress-interval",
                "0",
            ]
        )
    )
    deployment = Deployment(options, _logger())
    assert deployment.run() == 0
    assert calls["prefilled"] == ["a.example.com", "b.example.com"]
    assert calls["apply_skipped"] == [True, True]
    reloaded = ledger.DeployLedger(ledger_path, logger=_logger())
    assert reloaded.stage_counts(["a.example.com", "b.example.com"])[
        "activation"
    ] == 2


def test_ledger_progress_summary_splits_dns_and_substages(
    tmp_path: Path,
) -> None:
    path = tmp_path / "deploy-ledger.json"
    booked = ledger.DeployLedger(path, logger=_logger(), autosave_interval=0)
    cf_params = ledger.cf_params(
        cf_account="cf10",
        backend_ip="192.0.2.20",
        reverse_ip="192.0.2.20",
        include_wildcard=True,
    )
    booked.record_success(
        "a.example.com", "cf", cf_params, _cf_evidence("a.example.com")
    )
    booked.record_success(
        "a.example.com",
        "ns",
        ledger.ns_params(["ns1.example.net", "ns2.example.net"]),
        {"ns_action": "unchanged", "ns_provider": "spaceship"},
    )
    booked.record_success(
        "a.example.com",
        "provision",
        ledger.provision_params(
            cf_account="cf10",
            zone_id="zone-a.example.com",
            reverse_ip="192.0.2.20",
            ssl_mode="flexible",
            forward_email="forward@example.com",
            security=True,
            optimize=True,
        ),
        _provision_evidence(),
    )
    booked.record_success(
        "a.example.com",
        "bt",
        ledger.bt_params(
            server_name="server2",
            server_ip="192.0.2.20",
            sites_home="/www/wwwroot",
            user="张三",
        ),
        {"bt_status": "exists"},
    )
    booked.record_success(
        "a.example.com",
        "activation",
        ledger.activation_params(cf_account="cf10", zone_id="zone-a.example.com"),
        {"activation": "active", "zone_status": "active"},
    )
    booked.record_success(
        "b.example.com",
        "cf",
        cf_params,
        {
            "zone_id": "zone-b.example.com",
            "zone_status": "active",
            "zone_action": "reused",
            "nameservers": ["ns1.example.net", "ns2.example.net"],
            "dns_status": "@:added",
        },
    )
    booked.flush()

    loaded = ledger.DeployLedger(path, logger=_logger())
    summary = loaded.progress_summary(["a.example.com", "b.example.com"])
    assert summary["counts"] == {
        "zone": 2,
        "dns": 1,
        "ns": 1,
        "provision": 1,
        "ssl": 1,
        "security": 1,
        "email": 1,
        "bt": 1,
        "activation": 1,
    }
    assert summary["email_statuses"] == {"ok": 1, "missing": 1}
    a_progress = summary["domains"][0]["progress"]
    assert a_progress["dns"] is True
    assert a_progress["dns_source"] == "cf"
    assert a_progress["missing"] == []
    b_progress = summary["domains"][1]["progress"]
    assert b_progress["dns"] is False
    assert set(b_progress["missing"]) == {
        "dns",
        "ns",
        "provision",
        "bt",
        "activation",
        "email",
    }


def test_stage_cli_ledger_details_lists_missing_stages(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    table = _write_table(
        tmp_path / "sites.csv",
        [
            "a.example.com,飞船,张三,1.fr,,0,192.0.2.20,cf10",
            "b.example.com,飞船,李四,1.fr,,0,192.0.2.20,cf10",
        ],
    )
    path = tmp_path / "deploy-ledger.json"
    booked = ledger.DeployLedger(path, logger=_logger(), autosave_interval=0)
    booked.record_success(
        "a.example.com",
        "cf",
        ledger.cf_params(
            cf_account="cf10",
            backend_ip="192.0.2.20",
            reverse_ip="192.0.2.20",
            include_wildcard=True,
        ),
        _cf_evidence("a.example.com"),
    )
    booked.record_success(
        "b.example.com",
        "cf",
        ledger.cf_params(
            cf_account="cf10",
            backend_ip="192.0.2.20",
            reverse_ip="192.0.2.20",
            include_wildcard=True,
        ),
        {
            "zone_id": "zone-b.example.com",
            "zone_status": "active",
            "zone_action": "reused",
            "nameservers": ["ns1.example.net", "ns2.example.net"],
            "dns_status": "@:added",
        },
    )
    booked.flush()

    monkeypatch.setenv("DEPLOY_CONFIGS", str(tmp_path / "deploy_configs"))
    code = stage_cli.main(
        [
            "ledger",
            "--table",
            str(table),
            "--ledger",
            str(path),
            "--details",
            "--no-defaults",
        ]
    )
    output = capsys.readouterr().out
    assert code == 0
    assert "配置进度（按主表域名）" in output
    assert "dns（DNS 记录 @/www）=1" in output
    assert "存在缺失阶段的主表域名=2" in output
    assert "a.example.com | missing=ns,provision,bt,activation,email" in output
    assert "b.example.com | missing=dns,ns,provision,bt,activation,email" in output
