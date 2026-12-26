"""部署记录（deploy-ledger）：按域名与阶段保存成功状态和参数指纹。

记录文件默认位于桌面 ``deploy_results/<主表名>.deploy-ledger.json``，
只保存成功终态和可比较的参数快照，不保存任何账号密钥或令牌。
二次执行时只有当前参数快照与记录完全一致才跳过该域名对应阶段；
参数变化、无记录、失败或人工状态不会跳过。
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from .email_prefixes import normalize_email_prefixes
from .errors import ConfigError
from .models import ZoneState
from .text_codec import TextDecodeError, decode_text_bytes

LEDGER_VERSION = 1
PER_DOMAIN_STAGES = ("cf", "ns", "provision", "bt", "activation")
BATCH_STAGES = ("routes", "nginx")
ALL_STAGES = PER_DOMAIN_STAGES + BATCH_STAGES
DNS_OK_STATUSES = {"added", "updated", "unchanged"}
DETAIL_STAGE_LABELS: tuple[tuple[str, str], ...] = (
    ("zone", "zone（CF zone/分配 NS）"),
    ("dns", "dns（DNS 记录 @/www）"),
    ("ns", "ns（注册商 NS 更新）"),
    ("provision", "provision（CF provision）"),
    ("ssl", "ssl（SSL 模式）"),
    ("security", "security（基础安全/加速）"),
    ("email", "email（邮箱转发）"),
    ("bt", "bt（宝塔站点）"),
    ("activation", "activation（CF 激活）"),
)

STAGE_ALIASES: dict[str, str] = {
    "cf": "cf",
    "dns": "cf",
    "zone": "cf",
    "cf-zone-dns": "cf",
    "ns": "ns",
    "provision": "provision",
    "prov": "provision",
    "cf-provision": "provision",
    "bt": "bt",
    "activation": "activation",
    "act": "activation",
    "routes": "routes",
    "nginx": "nginx",
}


def parse_force_stages(raw: str | None) -> set[str]:
    """解析 ``--force-stages``：逗号或空白分隔，支持 ``all`` 与阶段别名。"""
    text = str(raw or "").strip()
    if not text:
        return set()
    items = [
        item.strip().lower()
        for item in text.replace(",", " ").split()
        if item.strip()
    ]
    result: set[str] = set()
    unknown: list[str] = []
    for item in items:
        if item == "all":
            result.update(ALL_STAGES)
            continue
        stage = STAGE_ALIASES.get(item)
        if stage is None:
            unknown.append(item)
            continue
        result.add(stage)
    if unknown:
        names = "、".join(ALL_STAGES)
        raise ConfigError(
            f"未知的强制重跑阶段：{'、'.join(unknown)}；"
            f"可用阶段：{names} 或 all"
        )
    return result


def record_names(include_wildcard: bool) -> list[str]:
    """返回当前配置期望写入的 DNS 记录名列表。"""
    return ["@", "www", "*"] if include_wildcard else ["@", "www"]


def canonicalize(value: Any) -> Any:
    """转换为可稳定比较、可 JSON 序列化的结构。"""
    if isinstance(value, Mapping):
        return {str(key): canonicalize(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [canonicalize(item) for item in value]
    if isinstance(value, (str, bool, int, float)) or value is None:
        return value
    return str(value)


def resolve_record_type(ip: str, requested: str) -> str:
    """按目标 IP 与显式类型推导实际 DNS 记录类型（A/AAAA）。"""
    from .stages.cloudflare import resolve_record_type as _resolve

    return _resolve(ip, requested)


def cf_params(
    *,
    cf_account: str,
    backend_ip: str,
    reverse_ip: str,
    record_type: str = "auto",
    include_wildcard: bool = False,
    proxied: bool = True,
    ttl: int = 1,
) -> dict[str, Any]:
    """CF zone + DNS 阶段的参数指纹。"""
    return canonicalize(
        {
            "cf_account": str(cf_account or ""),
            "backend_ip": str(backend_ip or ""),
            "reverse_ip": str(reverse_ip or ""),
            "record_names": record_names(include_wildcard),
            "record_type": resolve_record_type(reverse_ip, record_type),
            "proxied": bool(proxied),
            "ttl": int(ttl),
        }
    )


def provision_params(
    *,
    cf_account: str,
    zone_id: str,
    reverse_ip: str,
    record_type: str = "auto",
    include_wildcard: bool = False,
    proxied: bool = True,
    ttl: int = 1,
    ssl_mode: str = "",
    forward_email: str = "",
    email_prefixes: str = "",
    security: bool = False,
    optimize: bool = True,
) -> dict[str, Any]:
    """CF provision 阶段的参数指纹。

    仅在显式配置了邮箱前缀白名单时写入 ``email_prefixes``，保持旧 catch-all
    部署记录的参数指纹兼容。
    """
    data: dict[str, Any] = {
        "cf_account": str(cf_account or ""),
        "zone_id": str(zone_id or ""),
        "reverse_ip": str(reverse_ip or ""),
        "record_names": record_names(include_wildcard),
        "record_type": resolve_record_type(reverse_ip, record_type),
        "proxied": bool(proxied),
        "ttl": int(ttl),
        "ssl_mode": str(ssl_mode or ""),
        "forward_email": str(forward_email or ""),
        "security": bool(security),
        "optimize": bool(optimize),
    }
    normalized_prefixes = normalize_email_prefixes(email_prefixes)
    if normalized_prefixes:
        data["email_prefixes"] = normalized_prefixes
    return canonicalize(data)


def ns_params(nameservers: Sequence[str]) -> dict[str, Any]:
    """NS 阶段的参数指纹：目标 NS 集合。"""
    values = [
        str(item).strip().lower().rstrip(".")
        for item in nameservers
        if str(item).strip()
    ]
    return canonicalize({"nameservers": sorted(values)})


def bt_params(
    *,
    server_name: str,
    server_ip: str,
    sites_home: str,
    user: str,
    team_mapping: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """宝塔建站阶段的参数指纹。"""
    mapping = dict(team_mapping or {})
    mapped_user = str(mapping.get(user, user) or "")
    return canonicalize(
        {
            "server": str(server_name or ""),
            "server_ip": str(server_ip or ""),
            "sites_home": str(sites_home or "").rstrip("/") or "/www/wwwroot",
            "user_dir": mapped_user,
        }
    )


def activation_params(*, cf_account: str, zone_id: str) -> dict[str, Any]:
    """激活等待阶段的参数指纹。"""
    return canonicalize(
        {"cf_account": str(cf_account or ""), "zone_id": str(zone_id or "")}
    )


def routes_params(
    *,
    target_ip: str,
    lines: Sequence[str],
    scheme: str,
    reverse_mode: str,
    admin_id: str,
    remote_map: str,
) -> dict[str, Any]:
    """单个独立反代目标 routes.map 的参数指纹。"""
    return canonicalize(
        {
            "target_ip": str(target_ip or ""),
            "remote_map": str(remote_map or ""),
            "scheme": str(scheme or ""),
            "reverse_mode": str(reverse_mode or ""),
            "admin_id": str(admin_id or ""),
            "lines": list(lines),
        }
    )


def nginx_params(
    *,
    server_name: str,
    server_ip: str,
    remote_site_table: str,
    domains: Sequence[str],
) -> dict[str, Any]:
    """nginx vhost 批次级参数指纹。"""
    return canonicalize(
        {
            "server": str(server_name or ""),
            "server_ip": str(server_ip or ""),
            "remote_site_table": str(remote_site_table or ""),
            "domains": sorted(str(domain).strip().lower() for domain in domains),
        }
    )


def dns_status_ok(dns_status: str, required: Sequence[str]) -> bool:
    """检查 DNS 状态串是否覆盖全部期望记录且无错误。"""
    statuses: dict[str, str] = {}
    for part in str(dns_status or "").split(";"):
        if ":" not in part:
            continue
        name, status = part.split(":", 1)
        statuses[name.strip()] = status.strip().lower()
    return bool(required) and all(
        statuses.get(name) in DNS_OK_STATUSES for name in required
    )


def cf_evidence_from_state(state: ZoneState) -> dict[str, Any]:
    return canonicalize(
        {
            "zone_id": state.zone_id,
            "zone_status": state.zone_status,
            "zone_action": state.zone_action,
            "nameservers": list(state.nameservers),
            "dns_status": state.dns_status,
        }
    )


def cf_evidence_ok(evidence: Mapping[str, Any], params: Mapping[str, Any]) -> bool:
    values = canonicalize(evidence)
    zone_id = str(values.get("zone_id") or "").strip()
    nameservers = values.get("nameservers")
    if not zone_id or not isinstance(nameservers, list) or len(nameservers) < 2:
        return False
    if not all(str(item or "").strip() for item in nameservers[:2]):
        return False
    if str(values.get("zone_action") or "") == "error":
        return False
    names = params.get("record_names")
    if not isinstance(names, list):
        return False
    return dns_status_ok(str(values.get("dns_status") or ""), names)


def ns_evidence_from_state(state: ZoneState) -> dict[str, Any]:
    return canonicalize(
        {"ns_action": state.ns_action, "ns_provider": state.ns_provider}
    )


def ns_evidence_ok(evidence: Mapping[str, Any]) -> bool:
    values = canonicalize(evidence)
    return str(values.get("ns_action") or "") in {"updated", "unchanged"}


def provision_evidence_from_state(state: ZoneState) -> dict[str, Any]:
    return canonicalize(
        {"provision": {str(key): str(value) for key, value in state.provision.items()}}
    )


def provision_evidence_ok(
    evidence: Mapping[str, Any], params: Mapping[str, Any]
) -> bool:
    values = canonicalize(evidence)
    provision = values.get("provision")
    if not isinstance(provision, dict) or not provision:
        return False
    if str(provision.get("error") or "").strip():
        return False
    for key in (
        "activation",
        "record_status",
        "email_status",
        "ssl_status",
        "security_status",
    ):
        if str(provision.get(key) or "").startswith("error:"):
            return False
    names = params.get("record_names")
    if not isinstance(names, list):
        return False
    if not dns_status_ok(str(provision.get("record_status") or ""), names):
        return False
    security_status = str(provision.get("security_status") or "")
    if "errors=" in security_status:
        return False
    if bool(params.get("security")) and not security_status.startswith("ok="):
        return False
    ssl_mode = str(params.get("ssl_mode") or "")
    ssl_status = str(provision.get("ssl_status") or "")
    if ssl_mode and ssl_status != ssl_mode:
        return False
    email_status = str(provision.get("email_status") or "")
    if email_status.startswith(("error:", "pending_verification")):
        return False
    if (
        str(params.get("forward_email") or "").strip()
        and email_status not in {"ok", "deferred:requires-active-zone"}
    ):
        return False
    expected_prefixes = normalize_email_prefixes(
        params.get("email_prefixes") or ""
    )
    evidence_mode = str(provision.get("email_mode") or "")
    if expected_prefixes:
        if evidence_mode != "prefix-only":
            return False
        evidence_prefixes = normalize_email_prefixes(
            provision.get("email_prefixes") or ""
        )
        if evidence_prefixes != expected_prefixes:
            return False
    elif evidence_mode == "prefix-only":
        return False
    return True


def bt_evidence_from_state(state: ZoneState) -> dict[str, Any]:
    return canonicalize({"bt_status": state.bt_status})


def bt_evidence_ok(evidence: Mapping[str, Any]) -> bool:
    values = canonicalize(evidence)
    return str(values.get("bt_status") or "") in {"created", "exists"}


def activation_evidence_from_state(state: ZoneState) -> dict[str, Any]:
    return canonicalize(
        {
            "activation": "active",
            "zone_status": state.zone_status or "active",
        }
    )


def activation_evidence_ok(evidence: Mapping[str, Any]) -> bool:
    values = canonicalize(evidence)
    return str(values.get("activation") or "") == "active"


def hydrate_cf_state(state: ZoneState, evidence: Mapping[str, Any]) -> bool:
    """把部署记录中的 CF 结果写回运行时状态并标记跳过。"""
    values = canonicalize(evidence)
    zone_id = str(values.get("zone_id") or "").strip()
    nameservers = values.get("nameservers")
    if not zone_id or not isinstance(nameservers, list) or len(nameservers) < 2:
        return False
    ns_pair = (str(nameservers[0] or "").strip(), str(nameservers[1] or "").strip())
    if not ns_pair[0] or not ns_pair[1]:
        return False
    state.zone_id = zone_id
    state.zone_status = str(values.get("zone_status") or "")
    state.nameservers = ns_pair
    state.zone_action = "reused"
    state.dns_status = str(values.get("dns_status") or "skipped")
    state.mark_ledger_skipped("cf")
    return True


def hydrate_ns_state(state: ZoneState, evidence: Mapping[str, Any]) -> bool:
    values = canonicalize(evidence)
    action = str(values.get("ns_action") or "")
    if action not in {"updated", "unchanged"}:
        return False
    state.ns_action = action
    state.ns_provider = str(values.get("ns_provider") or "")
    state.mark_ledger_skipped("ns")
    return True


def hydrate_provision_state(state: ZoneState, evidence: Mapping[str, Any]) -> bool:
    values = canonicalize(evidence)
    provision = values.get("provision")
    if not isinstance(provision, dict) or not provision:
        return False
    state.provision = {str(key): str(value) for key, value in provision.items()}
    state.mark_ledger_skipped("provision")
    return True


def hydrate_bt_state(state: ZoneState, evidence: Mapping[str, Any]) -> bool:
    values = canonicalize(evidence)
    if str(values.get("bt_status") or "") not in {"created", "exists"}:
        return False
    state.bt_status = "exists"
    state.mark_ledger_skipped("bt")
    return True


def hydrate_activation_state(state: ZoneState, evidence: Mapping[str, Any]) -> bool:
    values = canonicalize(evidence)
    if str(values.get("activation") or "") != "active":
        return False
    state.activation = "active"
    if not state.zone_status or state.zone_status == "pending":
        state.zone_status = "active"
    state.mark_ledger_skipped("activation")
    return True


def _entry_mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _record_names(params: Mapping[str, Any]) -> list[str]:
    names = params.get("record_names")
    if isinstance(names, list) and names:
        return [str(item) for item in names if str(item).strip()]
    return ["@", "www"]


def domain_progress(stages: Mapping[str, Any] | None) -> dict[str, Any]:
    """把单域名阶段记录拆成更细的配置进度，供审计与续接展示。

    细分项均从已有 ledger 证据派生，不改变记录文件结构：
    zone（CF zone）、dns（DNS 记录配置）、ns（自动 NS 成功）、provision、
    ssl、security、email、bt、activation。``dns`` 取 CF 阶段
    ``dns_status`` 或 provision 阶段 ``record_status`` 的并集，二者任一
    覆盖所需记录即视为已执行；邮箱只有 ``ok`` 记为完成，``deferred``
    等状态保留在 ``email_status`` 中。
    """
    entries = _entry_mapping(stages)
    cf_entry = _entry_mapping(entries.get("cf"))
    cf_evidence = _entry_mapping(cf_entry.get("evidence"))
    cf_params = _entry_mapping(cf_entry.get("params"))
    prov_entry = _entry_mapping(entries.get("provision"))
    prov_evidence = _entry_mapping(prov_entry.get("evidence"))
    prov_values = _entry_mapping(prov_evidence.get("provision"))
    prov_params = _entry_mapping(prov_entry.get("params"))

    zone = bool(str(cf_evidence.get("zone_id") or "").strip())
    dns_from_cf = zone and dns_status_ok(
        str(cf_evidence.get("dns_status") or ""), _record_names(cf_params)
    )
    dns_from_provision = bool(prov_values) and dns_status_ok(
        str(prov_values.get("record_status") or ""), _record_names(prov_params)
    )
    dns = bool(dns_from_cf or dns_from_provision)
    dns_source = "cf" if dns_from_cf else ("provision" if dns_from_provision else "")

    ns_entry = _entry_mapping(entries.get("ns"))
    ns_evidence = _entry_mapping(ns_entry.get("evidence"))
    ns_ok = ns_evidence_ok(ns_evidence)

    provision = bool(prov_values)
    ssl_status = str(prov_values.get("ssl_status") or "")
    ssl_expected = bool(str(prov_params.get("ssl_mode") or "").strip())
    ssl_ok = bool(ssl_status and not ssl_status.startswith("error:"))
    security_status = str(prov_values.get("security_status") or "")
    if "security" in prov_params or "optimize" in prov_params:
        security_expected = bool(prov_params.get("security")) or bool(
            prov_params.get("optimize")
        )
    else:
        security_expected = bool(security_status)
    security_ok = bool(
        security_status.startswith("ok=") and "errors=" not in security_status
    )
    email_status = str(prov_values.get("email_status") or "")
    email_ok = email_status == "ok"

    bt_entry = _entry_mapping(entries.get("bt"))
    bt_evidence = _entry_mapping(bt_entry.get("evidence"))
    bt_status = str(bt_evidence.get("bt_status") or "")
    bt_ok = bt_status in {"created", "exists"}

    activation_entry = _entry_mapping(entries.get("activation"))
    activation_evidence = _entry_mapping(activation_entry.get("evidence"))
    activation_status = str(activation_evidence.get("activation") or "")
    activation_ok = activation_status == "active"

    missing: list[str] = []
    checks = (
        ("zone", zone),
        ("dns", dns),
        ("ns", ns_ok),
        ("provision", provision),
        ("bt", bt_ok),
        ("activation", activation_ok),
    )
    for name, ok in checks:
        if not ok:
            missing.append(name)
    if ssl_expected and not ssl_ok:
        missing.append("ssl")
    if security_expected and not security_ok:
        missing.append("security")
    if not email_ok:
        missing.append("email")

    return {
        "zone": zone,
        "dns": dns,
        "dns_source": dns_source,
        "ns": ns_ok,
        "provision": provision,
        "ssl": ssl_ok,
        "ssl_status": ssl_status,
        "ssl_expected": ssl_expected,
        "security": security_ok,
        "security_status": security_status,
        "security_expected": security_expected,
        "email": email_ok,
        "email_status": email_status,
        "bt": bt_ok,
        "bt_status": bt_status,
        "activation": activation_ok,
        "activation_status": activation_status,
        "missing": missing,
    }


def _now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class DeployLedger:
    """部署记录的加载、查询、原子写回与跳过判定。"""

    def __init__(
        self,
        path: str | Path,
        *,
        enabled: bool = True,
        force_stages: Collection[str] = (),
        logger: Any = None,
        autosave_interval: float = 1.0,
        dry_run: bool = False,
    ) -> None:
        self.path = Path(path).expanduser()
        self.enabled = bool(enabled)
        self.dry_run = bool(dry_run)
        self.force_stages = set(force_stages or ())
        unknown = self.force_stages - set(ALL_STAGES)
        if unknown:
            raise ConfigError(
                f"未知的强制重跑阶段：{'、'.join(sorted(unknown))}；"
                f"可用阶段：{'、'.join(ALL_STAGES)} 或 all"
            )
        self.logger = logger
        self.autosave_interval = max(0.0, float(autosave_interval))
        self._lock = threading.RLock()
        self._data: dict[str, Any] = self._empty_data()
        self._dirty = False
        self._last_save = 0.0
        self._last_save_error = ""
        if self.enabled:
            self._load()

    @staticmethod
    def _empty_data() -> dict[str, Any]:
        return {
            "version": LEDGER_VERSION,
            "updated_at": "",
            "entries": {},
            "batches": {},
        }

    def _info(self, message: str, *args: Any) -> None:
        if self.logger is not None:
            self.logger.info(message, *args)

    def _warning(self, message: str, *args: Any) -> None:
        if self.logger is not None:
            self.logger.warning(message, *args)

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(decode_text_bytes(self.path.read_bytes()).text)
        except (OSError, TextDecodeError, json.JSONDecodeError) as exc:
            self._quarantine(f"读取部署记录失败：{exc}")
            return
        if not isinstance(raw, dict):
            self._quarantine("部署记录顶层不是 JSON 对象")
            return
        version = raw.get("version")
        if version not in (None, LEDGER_VERSION):
            self._quarantine(f"部署记录版本不受支持：{version!r}")
            return
        entries_raw = raw.get("entries", {})
        batches_raw = raw.get("batches", {})
        if not isinstance(entries_raw, dict) or not isinstance(batches_raw, dict):
            self._quarantine("部署记录 entries/batches 格式异常")
            return

        entries: dict[str, dict[str, dict[str, Any]]] = {}
        for domain_key, stages in entries_raw.items():
            if not isinstance(stages, dict):
                continue
            domain = str(domain_key).strip().lower()
            if not domain:
                continue
            for stage_key, record in stages.items():
                stage = STAGE_ALIASES.get(str(stage_key).strip().lower())
                if stage not in PER_DOMAIN_STAGES or not isinstance(record, dict):
                    continue
                params = record.get("params")
                evidence = record.get("evidence", {})
                if not isinstance(params, dict) or not isinstance(evidence, dict):
                    continue
                entries.setdefault(domain, {})[stage] = {
                    "params": canonicalize(params),
                    "recorded_at": str(record.get("recorded_at") or ""),
                    "evidence": canonicalize(evidence),
                }

        batches: dict[str, dict[str, Any]] = {}
        for key, record in batches_raw.items():
            if not isinstance(record, dict):
                continue
            params = record.get("params")
            evidence = record.get("evidence", {})
            if not isinstance(params, dict) or not isinstance(evidence, dict):
                continue
            batches[str(key)] = {
                "params": canonicalize(params),
                "recorded_at": str(record.get("recorded_at") or ""),
                "evidence": canonicalize(evidence),
            }

        self._data = {
            "version": LEDGER_VERSION,
            "updated_at": str(raw.get("updated_at") or ""),
            "entries": entries,
            "batches": batches,
        }

    def _quarantine(self, reason: str) -> None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = self.path.with_name(f"{self.path.name}.corrupt-{stamp}")
        try:
            os.replace(self.path, backup)
            self._warning(
                "%s；已备份为 %s 并忽略旧记录", reason, backup
            )
        except OSError as exc:
            self._warning(
                "%s；备份损坏记录失败（%s），本次忽略旧记录", reason, exc
            )
        self._data = self._empty_data()

    # ------------------------------------------------------------------ 查询
    def get_success(
        self, domain: str, stage: str, params: Mapping[str, Any]
    ) -> dict[str, Any] | None:
        if not self.enabled or stage in self.force_stages:
            return None
        key = str(domain or "").strip().lower()
        expected = canonicalize(params)
        with self._lock:
            record = self._data["entries"].get(key, {}).get(stage)
            if not isinstance(record, dict):
                return None
            if record.get("params") != expected:
                return None
            evidence = record.get("evidence")
            return canonicalize(evidence) if isinstance(evidence, dict) else None

    def has_any_entry(self, domains: Sequence[str], stage: str) -> bool:
        """判断指定域名集合中是否至少有一个该阶段的记录（不校验参数）。"""
        if not self.enabled or stage in self.force_stages:
            return False
        keys = {str(item or "").strip().lower() for item in domains}
        keys.discard("")
        if not keys:
            return False
        with self._lock:
            entries = self._data["entries"]
            return any(
                stage in entries.get(domain, {})
                for domain in keys
            )

    def batch_get_success(
        self, key: str, params: Mapping[str, Any]
    ) -> dict[str, Any] | None:
        if not self.enabled:
            return None
        stage = str(key).split(":", 1)[0]
        if stage in self.force_stages:
            return None
        expected = canonicalize(params)
        with self._lock:
            record = self._data["batches"].get(str(key))
            if not isinstance(record, dict):
                return None
            if record.get("params") != expected:
                return None
            evidence = record.get("evidence")
            return canonicalize(evidence) if isinstance(evidence, dict) else None

    # ------------------------------------------------------------------ 写入
    def record_success(
        self,
        domain: str,
        stage: str,
        params: Mapping[str, Any],
        evidence: Mapping[str, Any] | None = None,
    ) -> None:
        if not self.enabled or stage not in PER_DOMAIN_STAGES:
            return
        key = str(domain or "").strip().lower()
        if not key:
            return
        with self._lock:
            self._data["entries"].setdefault(key, {})[stage] = {
                "params": canonicalize(params),
                "recorded_at": _now_text(),
                "evidence": canonicalize(evidence or {}),
            }
            self._dirty = True
            self._maybe_save()

    def clear(self, domain: str, stage: str) -> None:
        if not self.enabled or stage not in PER_DOMAIN_STAGES:
            return
        key = str(domain or "").strip().lower()
        with self._lock:
            stages = self._data["entries"].get(key)
            if not isinstance(stages, dict) or stage not in stages:
                return
            del stages[stage]
            if not stages:
                self._data["entries"].pop(key, None)
            self._dirty = True
            self._maybe_save()

    def batch_record_success(
        self,
        key: str,
        params: Mapping[str, Any],
        evidence: Mapping[str, Any] | None = None,
    ) -> None:
        if not self.enabled or not str(key or "").strip():
            return
        with self._lock:
            self._data["batches"][str(key)] = {
                "params": canonicalize(params),
                "recorded_at": _now_text(),
                "evidence": canonicalize(evidence or {}),
            }
            self._dirty = True
            self._maybe_save()

    def batch_clear(self, key: str) -> None:
        if not self.enabled:
            return
        with self._lock:
            if str(key) not in self._data["batches"]:
                return
            del self._data["batches"][str(key)]
            self._dirty = True
            self._maybe_save()

    # ------------------------------------------------------------------ 持久化
    def _maybe_save(self) -> None:
        if self.dry_run or not self._dirty:
            return
        now = time.monotonic()
        if now - self._last_save < self.autosave_interval:
            return
        self._save()

    def flush(self) -> None:
        if not self.enabled or self.dry_run or not self._dirty:
            return
        self._save()

    def _save(self) -> None:
        with self._lock:
            if not self._dirty or self.dry_run:
                return
            parent = self.path.parent
            try:
                parent.mkdir(parents=True, exist_ok=True)
                payload = {
                    "version": LEDGER_VERSION,
                    "updated_at": _now_text(),
                    "entries": self._data["entries"],
                    "batches": self._data["batches"],
                }
                text = json.dumps(
                    payload, ensure_ascii=False, indent=2, sort_keys=True
                ) + "\n"
                fd, temp_name = tempfile.mkstemp(
                    prefix=f".{self.path.name}.",
                    suffix=".tmp",
                    dir=str(parent),
                )
                try:
                    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                        handle.write(text)
                        handle.flush()
                        os.fsync(handle.fileno())
                    os.replace(temp_name, self.path)
                except OSError:
                    try:
                        os.unlink(temp_name)
                    except OSError:
                        pass
                    raise
            except OSError as exc:
                message = f"{self.path}（{exc}）"
                if message != self._last_save_error:
                    self._last_save_error = message
                    self._warning("写入部署记录失败：%s", message)
                return
            self._dirty = False
            self._last_save = time.monotonic()
            self._last_save_error = ""

    # ------------------------------------------------------------------ 汇总
    def stage_counts(self, domains: Sequence[str] | None = None) -> dict[str, int]:
        """统计各阶段已记录的域名的数量（不校验参数指纹）。"""
        wanted = (
            {str(item).strip().lower() for item in domains}
            if domains is not None
            else None
        )
        counts = {stage: 0 for stage in PER_DOMAIN_STAGES}
        with self._lock:
            for domain, stages in self._data["entries"].items():
                if wanted is not None and domain not in wanted:
                    continue
                for stage in stages:
                    if stage in counts:
                        counts[stage] += 1
        return counts

    def progress_summary(self, domains: Sequence[str] | None = None) -> dict[str, Any]:
        """返回细分阶段覆盖与逐域名缺失项，用于部署记录的审计和续接。

        ``domains`` 指定要检查的域名集合（保持传入顺序）；为 None 时统计
        记录内的全部域名。表内没有记录的域名会全部记为缺失，便于发现漏配。
        """
        if domains is None:
            with self._lock:
                names = sorted(self._data["entries"].keys())
        else:
            names = [str(item).strip().lower() for item in domains]
        counts = {key: 0 for key, _label in DETAIL_STAGE_LABELS}
        email_statuses: Counter[str] = Counter()
        rows: list[dict[str, Any]] = []
        with self._lock:
            for domain in names:
                progress = domain_progress(self._data["entries"].get(domain, {}))
                for key in counts:
                    if progress.get(key):
                        counts[key] += 1
                email_status = progress.get("email_status") or "missing"
                email_statuses[email_status] += 1
                rows.append({"domain": domain, "progress": progress})
        return {
            "total": len(names),
            "counts": counts,
            "email_statuses": dict(email_statuses),
            "domains": rows,
        }

    def batch_keys(self) -> list[str]:
        with self._lock:
            return sorted(self._data["batches"].keys())

    def domain_count(self) -> int:
        with self._lock:
            return len(self._data["entries"])
