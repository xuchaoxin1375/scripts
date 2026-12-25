"""从历史结果 CSV 导入部署记录，并汇总部署记录进度。

导入只写入与当前主表和当前生效参数指纹一致的阶段记录；空值、
manual/unverified/error 等非成功状态不会被当作成功导入。
"""

from __future__ import annotations

import csv
import io
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import ledger as ledger_module
from . import tables
from .errors import ConfigError
from .ledger import DeployLedger
from .logging_utils import StageLogger
from .models import DomainRow
from .text_codec import TextDecodeError, decode_text_bytes, encoding_warning


@dataclass(frozen=True)
class LedgerImportContext:
    rows_by_domain: Mapping[str, DomainRow]
    cf_accounts: Mapping[str, str]
    backend_ip: str
    record_type: str = "auto"
    include_wildcard: bool = False
    proxied: bool = True
    ttl: int = 1
    ssl_mode: str = ""
    forward_email: str = ""
    default_email_prefixes: str = ""
    account_forward_emails: Mapping[str, str] = field(default_factory=dict)
    security: bool = False
    optimize: bool = True
    server_name: str = ""
    server_ip: str = ""
    sites_home: str = "/www/wwwroot"
    team_mapping: Mapping[str, str] = field(default_factory=dict)


@dataclass
class ImportSummary:
    files: int = 0
    matched_rows: int = 0
    skipped_rows: int = 0
    stage_counts: Counter[str] = field(default_factory=Counter)


def _cell(row: Mapping[str, Any], name: str) -> str:
    value = row.get(name)
    return str(value).strip() if value is not None else ""


def _domain_from_row(row: Mapping[str, Any]) -> str:
    raw = _cell(row, "domain")
    if not raw:
        return ""
    return tables.normalize_domain_full(raw) or raw.strip().lower()


def _clean_dns_metadata(evidence: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "zone_id": str(evidence.get("zone_id") or ""),
        "zone_status": str(evidence.get("zone_status") or ""),
        "zone_action": str(evidence.get("zone_action") or "") or "reused",
        "nameservers": list(evidence.get("nameservers") or []),
        "dns_status": str(evidence.get("dns_status") or ""),
    }


def _import_row(
    *,
    row: Mapping[str, Any],
    table_row: DomainRow,
    context: LedgerImportContext,
    ledger: DeployLedger,
) -> list[str]:
    """导入单行；返回实际写入的阶段名列表。"""
    domain = table_row.domain
    cf_account = context.cf_accounts.get(domain)
    if not cf_account:
        return []
    recorded: list[str] = []

    zone_id = _cell(row, "zone_id")
    zone_status = _cell(row, "zone_status").lower()
    zone_action = _cell(row, "zone_action").lower()
    ns1 = _cell(row, "nameserver1").lower().rstrip(".")
    ns2 = _cell(row, "nameserver2").lower().rstrip(".")
    nameservers = [ns1, ns2] if ns1 and ns2 else []

    cf_params = ledger_module.cf_params(
        cf_account=cf_account,
        backend_ip=context.backend_ip,
        reverse_ip=table_row.reverse_ip or table_row.ip,
        record_type=context.record_type,
        include_wildcard=context.include_wildcard,
        proxied=context.proxied,
        ttl=context.ttl,
    )
    if zone_id and len(nameservers) == 2:
        cf_evidence = {
            "zone_id": zone_id,
            "zone_status": zone_status,
            "zone_action": zone_action or "reused",
            "nameservers": nameservers,
            "dns_status": _cell(row, "dns_status"),
        }
        if ledger_module.cf_evidence_ok(cf_evidence, cf_params):
            ledger.record_success(
                domain, "cf", cf_params, _clean_dns_metadata(cf_evidence)
            )
            recorded.append("cf")

    if nameservers:
        ns_action_raw = _cell(row, "ns_action").lower()
        if ns_action_raw in {"updated", "unchanged"}:
            ns_action = ns_action_raw
        elif zone_status == "active":
            ns_action = "unchanged"
        else:
            ns_action = ""
        if ns_action:
            ns_evidence = {
                "ns_action": ns_action,
                "ns_provider": _cell(row, "ns_provider"),
            }
            if ledger_module.ns_evidence_ok(ns_evidence):
                ledger.record_success(
                    domain,
                    "ns",
                    ledger_module.ns_params(nameservers),
                    ns_evidence,
                )
                recorded.append("ns")

    if zone_id and (
        _cell(row, "activation").lower() == "active"
        or zone_status == "active"
    ):
        activation_params = ledger_module.activation_params(
            cf_account=cf_account, zone_id=zone_id
        )
        activation_evidence = {
            "activation": "active",
            "zone_status": "active",
        }
        if ledger_module.activation_evidence_ok(activation_evidence):
            ledger.record_success(
                domain, "activation", activation_params, activation_evidence
            )
            recorded.append("activation")

    provision_evidence = {
        "provision": {
            "activation": _cell(row, "provision_activation") or "skipped",
            "record_status": _cell(row, "provision_dns"),
            "email_status": _cell(row, "provision_email"),
            "email_mode": _cell(row, "provision_email_mode"),
            "email_prefixes": _cell(row, "provision_email_prefixes"),
            "ssl_status": _cell(row, "provision_ssl"),
            "security_status": _cell(row, "provision_security"),
            "error": _cell(row, "provision_error"),
        }
    }
    row_prefixes = (
        table_row.email_prefixes
        if table_row.email_prefixes_explicit
        else table_row.email_prefixes or context.default_email_prefixes
    )
    provision_params = ledger_module.provision_params(
        cf_account=cf_account,
        zone_id=zone_id,
        reverse_ip=table_row.reverse_ip or table_row.ip,
        record_type=context.record_type,
        include_wildcard=context.include_wildcard,
        proxied=context.proxied,
        ttl=context.ttl,
        ssl_mode=context.ssl_mode,
        forward_email=context.account_forward_emails.get(
            cf_account, context.forward_email
        ),
        email_prefixes=row_prefixes,
        security=context.security,
        optimize=context.optimize,
    )
    if zone_id and ledger_module.provision_evidence_ok(
        provision_evidence, provision_params
    ):
        ledger.record_success(
            domain, "provision", provision_params, provision_evidence
        )
        recorded.append("provision")

    bt_status = _cell(row, "bt_status").lower()
    errors = _cell(row, "errors").lower()
    if bt_status in {"created", "exists"} and not any(
        marker in errors for marker in ("bt:", "bt rewrite")
    ):
        bt_evidence = {"bt_status": bt_status}
        if ledger_module.bt_evidence_ok(bt_evidence):
            bt_params = ledger_module.bt_params(
                server_name=context.server_name,
                server_ip=context.server_ip,
                sites_home=context.sites_home,
                user=table_row.user,
                team_mapping=context.team_mapping,
            )
            ledger.record_success(domain, "bt", bt_params, bt_evidence)
            recorded.append("bt")

    return recorded


def import_result_files(
    paths: Sequence[str | Path],
    *,
    context: LedgerImportContext,
    ledger: DeployLedger,
    logger: StageLogger,
) -> ImportSummary:
    """依次导入历史结果 CSV；返回导入汇总。"""
    summary = ImportSummary()
    if not paths:
        return summary
    total_skipped = 0
    for raw_path in paths:
        path = Path(str(raw_path)).expanduser()
        if not path.exists() or not path.is_file():
            raise ConfigError(f"历史结果文件不存在：{path}")
        try:
            decoded = decode_text_bytes(path.read_bytes())
        except OSError as exc:
            raise ConfigError(f"读取历史结果文件失败：{path}（{exc}）") from exc
        except TextDecodeError as exc:
            raise ConfigError(f"历史结果文件编码无法识别：{path}；{exc}") from exc
        warning = encoding_warning(
            path, decoded, hint="建议在 Excel 中另存为 CSV UTF-8"
        )
        if warning:
            logger.warning(warning)
        try:
            reader = csv.DictReader(io.StringIO(decoded.text))
            fieldnames = reader.fieldnames or []
            if "domain" not in fieldnames:
                raise ConfigError(
                    f"历史结果文件缺少 domain 列：{path}"
                )
            rows = list(reader)
        except csv.Error as exc:
            raise ConfigError(f"解析历史结果文件失败：{path}（{exc}）") from exc

        matched = 0
        skipped = 0
        file_counts: Counter[str] = Counter()
        for row in rows:
            domain = _domain_from_row(row)
            table_row = context.rows_by_domain.get(domain)
            if table_row is None:
                skipped += 1
                continue
            matched += 1
            recorded = _import_row(
                row=row,
                table_row=table_row,
                context=context,
                ledger=ledger,
            )
            for stage in recorded:
                file_counts[stage] += 1
                summary.stage_counts[stage] += 1
        total_skipped += skipped
        summary.files += 1
        summary.matched_rows += matched
        logger.info(
            "导入历史结果：%s（匹配=%d，跳过=%d，%s）",
            path,
            matched,
            skipped,
            "、".join(f"{stage}={count}" for stage, count in sorted(file_counts.items()))
            or "无可导入成功状态",
        )
    summary.skipped_rows = total_skipped
    return summary
