#!/usr/bin/env python3
"""批量把域名加入指定 Cloudflare 账号，并按需更新 Spaceship NS、等待激活。

默认真实写入：创建 zone、修改 NS。传入 --what-if 或 --dry-run 只预览，不修改任何账号；
--apply 仅保留用于兼容旧命令。

注意：本脚本不写 DNS 记录，也不执行 SSL、基础安全、免费加速或邮箱转发配置；zone 激活后
仍需运行 ``wp_site_stage.py cf-zone-dns`` 与 ``cf-provision``（或幂等重跑完整部署），
不要仅凭 zone 状态为 active 判断站点已完成配置。

典型用法：
    python cf_batch_activate.py \
        --cf-config C:/repos/configs/deploy_configs/cf_config.csv \
        --cf-account cfz1 \
        --domains C:/path/to/batch.conf \
        --ss-config C:/repos/configs/deploy_configs/spaceship_config.csv \
        --ss-account dezhe \
        --output C:/path/to/result.csv

Spaceship 配置默认按 CSV 优先查找：spaceship_config.csv → domain_accounts/spaceship.csv →
spaceship_config.json；也可用 --ss-config 显式指定。加 --wait 才轮询到 active；默认只查询
一次状态并写入 CSV。
"""

from __future__ import annotations

import argparse
import csv
import logging
import os
import re
import sys
import time
from collections import Counter
from collections.abc import Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
for _path in (ROOT, ROOT / "cf_api", ROOT / "spaceship_api"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from cloudflare_dns_tool import (
    ApiRateLimiter,
    CloudflareDNSUpdater,
    get_cf_accounts,
    load_provision_table,
)

from spaceship_api import (
    DEPLOY_CONFIGS as SS_DEPLOY_CONFIGS,
)
from spaceship_api import (
    APIClient,
    get_auth,
    load_config,
)
from wp_site_deploy.errors import ConfigError as DomainTableError
from wp_site_deploy.tables import parse_domain_table

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(line_buffering=True)

CSV_FIELDNAMES = [
    "account",
    "domain",
    "zone_id",
    "zone_action",
    "zone_status",
    "nameserver1",
    "nameserver2",
    "ns_action",
    "activation",
    "error",
    "timestamp",
]

CF_RATE_INTERVAL = 0.5
LOGGER = logging.getLogger("cf_batch_activate")
LOG_FORMAT = "%(asctime)s [%(levelname)s] %(message)s"
LOG_DATEFMT = "%Y-%m-%d %H:%M:%S"


class _StdoutHandler(logging.StreamHandler):
    """每次 emit 时取当前 sys.stdout，便于测试重定向捕获输出。"""

    def emit(self, record: logging.LogRecord) -> None:
        self.stream = sys.stdout
        super().emit(record)


def configure_logging(verbose: bool = False) -> None:
    """配置带时间戳与级别的控制台日志。"""
    LOGGER.handlers.clear()
    LOGGER.propagate = False
    LOGGER.setLevel(logging.DEBUG if verbose else logging.INFO)
    handler = _StdoutHandler()
    handler.setFormatter(logging.Formatter(LOG_FORMAT, datefmt=LOG_DATEFMT))
    LOGGER.addHandler(handler)


def log(message: str, *, level: int = logging.INFO) -> None:
    if not LOGGER.handlers:
        configure_logging()
    LOGGER.log(level, message)


@dataclass
class Row:
    domain: str
    zone_id: str = ""
    zone_action: str = ""
    zone_status: str = ""
    nameserver1: str = ""
    nameserver2: str = ""
    ns_action: str = "skipped"
    activation: str = "skipped"
    errors: list[str] = field(default_factory=list)
    position: int = 0
    total: int = 0

    def add_error(self, message: str) -> None:
        if message and message not in self.errors:
            self.errors.append(message)

    def as_csv(self, account: str, timestamp: str) -> dict[str, str]:
        return {
            "account": account,
            "domain": self.domain,
            "zone_id": self.zone_id,
            "zone_action": self.zone_action,
            "zone_status": self.zone_status,
            "nameserver1": self.nameserver1,
            "nameserver2": self.nameserver2,
            "ns_action": self.ns_action,
            "activation": self.activation,
            "error": "; ".join(self.errors),
            "timestamp": timestamp,
        }


def utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def row_label(row: Row) -> str:
    if row.position and row.total:
        return f"[{row.position}/{row.total}] {row.domain}"
    return row.domain


def looks_like_domain(value: str) -> bool:
    value = value.strip().lower().rstrip(".")
    if not value or value == "domain" or "." not in value:
        return False
    if any(ch.isspace() for ch in value):
        return False
    return bool(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+", value))


_LEGACY_PROVISION_CSV_COLUMNS = {
    "domain",
    "ip",
    "forward",
    "security",
    "ssl",
    "note",
}


def _is_legacy_provision_csv(path: str) -> bool:
    """旧 --provision CSV 格式（domain,ip,forward,security,ssl,Note）继续兼容。"""
    try:
        with open(path, "r", encoding="utf-8-sig", newline="") as handle:
            for row in csv.reader(handle):
                if not any(str(cell).strip() for cell in row):
                    continue
                header = {str(cell).strip().lower() for cell in row}
                return bool(
                    header & {"ip", "forward", "security", "ssl", "note"}
                ) and header <= _LEGACY_PROVISION_CSV_COLUMNS
    except (OSError, csv.Error):
        return False
    return False


def load_domains(path: str, limit: int = 0, offset: int = 0) -> list[str]:
    source = Path(path)
    if (
        source.suffix.lower() == ".csv"
        and source.exists()
        and not _is_legacy_provision_csv(path)
    ):
        try:
            rows, _ = parse_domain_table(source, require_unified=True)
        except DomainTableError as exc:
            raise ValueError(str(exc)) from exc
        domains = [row.domain for row in rows]
    else:
        table = load_provision_table(path)
        domains = []
        for raw in table:
            domain = str(raw).strip().lower().rstrip(".")
            if not looks_like_domain(domain):
                continue
            if domain not in domains:
                domains.append(domain)
    if offset and offset > 0:
        domains = domains[offset:]
    if limit and limit > 0:
        domains = domains[:limit]
    if not domains:
        raise ValueError(f"域名表为空或没有可用根域名: {path}")
    return domains


def normalize_nameservers(hosts: Iterable[Any]) -> tuple[str, ...]:
    result: list[str] = []
    for host in hosts or []:
        value = str(host).strip().lower().rstrip(".")
        if value and value not in result:
            result.append(value)
    return tuple(result)


def nameservers_equal(current: Iterable[Any], target: Iterable[Any]) -> bool:
    return set(normalize_nameservers(current)) == set(normalize_nameservers(target))


def pick_cf_account(accounts: Sequence[dict], selector: str) -> dict:
    selector = str(selector or "").strip()
    matches = [
        account
        for account in accounts
        if selector == str(account.get("name") or "")
        or selector == str(account.get("email") or "")
    ]
    if len(matches) == 1:
        return matches[0]
    if selector.isdigit():
        index = int(selector)
        if 1 <= index <= len(accounts):
            return accounts[index - 1]
    names = ", ".join(str(account.get("name") or "") for account in accounts)
    raise ValueError(f"未找到 CF 账号 {selector!r}；可用账号: {names}")


def make_cf_updater(
    cf_config: str,
    cf_account: str,
    threads: int,
    cf_interval: float = CF_RATE_INTERVAL,
) -> CloudflareDNSUpdater:
    accounts = get_cf_accounts(cf_config)
    if not accounts:
        raise ValueError(f"CF 配置中没有可用账号: {cf_config}")
    account = pick_cf_account(accounts, cf_account)
    return CloudflareDNSUpdater(
        auth_method=account["auth_method"],
        api_token=account.get("token"),
        api_email=account.get("email"),
        api_key=account.get("key"),
        max_workers=max(1, threads),
        account_name=str(account.get("name") or "unknown"),
        rate_limiter=ApiRateLimiter(min_interval=max(0.0, cf_interval)),
    )


def ss_config_bases() -> list[Path]:
    bases: list[Path] = []
    env_deploy = os.environ.get("DEPLOY_CONFIGS")
    if env_deploy:
        bases.append(Path(env_deploy))
    bases.append(Path(__file__).resolve().parents[5] / "configs" / "deploy_configs")
    bases.append(Path(SS_DEPLOY_CONFIGS))
    result: list[Path] = []
    for base in bases:
        base = base.expanduser()
        if base not in result:
            result.append(base)
    return result


def resolve_ss_config(explicit: str = "") -> str:
    """按 CSV 优先查找 Spaceship 账号配置；兼容 domain_accounts 备用路径。"""
    if explicit:
        return explicit
    env_file = os.environ.get("SP_CONFIG_PATH")
    if env_file:
        return env_file
    for base in ss_config_bases():
        for relative in (
            "spaceship_config.csv",
            os.path.join("domain_accounts", "spaceship.csv"),
            "spaceship_config.json",
        ):
            candidate = base / relative
            if candidate.exists():
                return str(candidate)
    return ""


def make_ss_client(ss_config: str, ss_account: str) -> APIClient:
    config = load_config(ss_config)
    accounts = [item for item in (config.get("accounts") or []) if isinstance(item, dict)]
    names = [str(item.get("account") or "") for item in accounts]
    if ss_account and ss_account not in names:
        raise ValueError(f"未找到 Spaceship 账号 {ss_account!r}；可用账号: {', '.join(names)}")
    if not ss_account and not config.get("account"):
        raise ValueError("请指定 --ss-account，或在 Spaceship 配置中设置默认 account")
    auth = get_auth(
        ss_config,
        argparse.Namespace(account=ss_account or "", list_accounts=False),
    )
    return APIClient(auth=auth)


def zone_nameservers(zone: dict) -> tuple[str, str]:
    hosts = normalize_nameservers(zone.get("name_servers") or [])
    if len(hosts) < 2:
        return ("", "")
    return (hosts[0], hosts[1])


def is_zone_exists_error(exc: Exception) -> bool:
    text = str(exc).lower()
    return any(
        marker in text
        for marker in (
            "already exists",
            "already exist",
            "zone already",
            "code: 1061",
            "code 1061",
            " 1061",
        )
    )


def create_missing_zones(updater: Any, rows: Sequence[Row], threads: int) -> None:
    missing = [row for row in rows if row.zone_action == "would-create"]
    total = len(missing)
    if not missing:
        return
    log(f"[zone] 待创建 {total} 个，开始并发创建（线程={max(1, threads)}）...")

    def process(row: Row) -> None:
        try:
            response = updater.create_zone(row.domain)
            zone = (response or {}).get("result") or {}
            row.zone_id = str(zone.get("id") or "")
            row.zone_status = str(zone.get("status") or "pending")
            row.zone_action = "created"
            log(
                f"[zone] {row_label(row)} 创建成功（status={row.zone_status}，"
                f"zone_id={row.zone_id}）"
            )
        except Exception as exc:  # noqa: BLE001 - 单个域名失败不阻断批次
            if is_zone_exists_error(exc):
                try:
                    zone = updater.get_zone_by_name(row.domain)
                except Exception:  # noqa: BLE001
                    zone = None
                if zone:
                    row.zone_id = str(zone.get("id") or "")
                    row.zone_status = str(zone.get("status") or "")
                    row.zone_action = "reused"
                    log(
                        f"[zone] {row_label(row)} 已存在，复用"
                        f"（status={row.zone_status or '-'}，zone_id={row.zone_id or '-'}）"
                    )
                    return
            row.zone_action = "error"
            row.add_error(f"zone: {exc}")
            log(f"[zone] {row_label(row)} 创建失败：{exc}", level=logging.ERROR)

    if threads <= 1:
        for row in missing:
            process(row)
        return
    with ThreadPoolExecutor(max_workers=threads) as pool:
        futures = [pool.submit(process, row) for row in missing]
        for future in as_completed(futures):
            future.result()


def refresh_zone_rows(updater: Any, rows: Sequence[Row]) -> None:
    """用一次 zone 列表刷新 id、状态与 NS；避免逐域名请求。"""
    log("[zone] 刷新 zone 状态与 NS...")
    zones = updater.get_all_zones()
    by_name = {
        str(zone.get("name") or "").lower(): zone
        for zone in zones
        if zone.get("name")
    }
    for row in rows:
        zone = by_name.get(row.domain)
        if zone is None and row.zone_id:
            try:
                zone = (updater.get_zone(row.zone_id) or {}).get("result") or {}
            except Exception:  # noqa: BLE001
                zone = None
        if not zone:
            if row.zone_action in ("created", "reused"):
                row.add_error("zone: 刷新后未找到该 zone")
                log(
                    f"[zone] {row_label(row)} 刷新后未找到该 zone",
                    level=logging.WARNING,
                )
            continue
        row.zone_id = str(zone.get("id") or row.zone_id)
        row.zone_status = str(zone.get("status") or row.zone_status)
        nameserver1, nameserver2 = zone_nameservers(zone)
        if nameserver1 and nameserver2:
            row.nameserver1, row.nameserver2 = nameserver1, nameserver2
        elif row.zone_action in ("created", "reused"):
            row.add_error("zone: 未返回两条 name_servers")
            log(
                f"[zone] {row_label(row)} 未返回两条 name_servers",
                level=logging.WARNING,
            )


def fetch_current_nameservers(
    client: Any,
    domain: str,
    owner_cache: dict[str, str] | None = None,
) -> tuple[Any, str]:
    """读取域名当前 NS，并返回归属账号；缓存归属避免重复全账号扫描。"""
    owner_cache = owner_cache if owner_cache is not None else {}
    cached = owner_cache.get(domain, "")
    if cached:
        return client.for_account(cached).get_nameservers(domain), cached

    current = client.get_nameservers(domain)
    if current is not None:
        owner = str(getattr(client, "account", "") or "")
        if owner:
            owner_cache[domain] = owner
        return current, owner

    owner_info = client.get_domain_from_all_accounts(domain)
    if not owner_info:
        raise ValueError("域名不在任何 Spaceship 账号中")
    owner = str(owner_info.get("account") or "")
    if owner:
        owner_cache[domain] = owner
    info = owner_info.get("domain_info") or {}
    return info.get("nameservers"), owner


def update_nameservers_for_rows(
    client: Any,
    rows: Sequence[Row],
    *,
    apply: bool,
    threads: int,
) -> None:
    targets = [
        row
        for row in rows
        if row.nameserver1 and row.nameserver2 and row.zone_action != "error"
    ]
    total = len(targets)
    if not targets:
        return
    log(f"[ns] 待检查/更新 {total} 个域名的 NS...")

    owner_cache: dict[str, str] = {}

    def process(row: Row) -> None:
        label = row_label(row)
        target = [row.nameserver1, row.nameserver2]
        target_text = ", ".join(target)
        try:
            current, owner_account = fetch_current_nameservers(
                client, row.domain, owner_cache
            )
            hosts = current.get("hosts") if isinstance(current, dict) else current
            old_hosts = normalize_nameservers(hosts or [])
            if nameservers_equal(old_hosts, target):
                row.ns_action = "unchanged"
                log(
                    f"[ns] {label} 当前 NS 已一致，跳过"
                    f"（账号={owner_account or '-'}，NS={target_text}）"
                )
                return
            old_text = ", ".join(old_hosts) or "(无)"
            if not apply:
                row.ns_action = "would-update"
                log(
                    f"[ns] {label} 计划更新 NS（账号={owner_account or '-'}）："
                    f"{old_text} -> {target_text}"
                )
                return
            log(
                f"[ns] {label} 更新 NS（账号={owner_account or '-'}）："
                f"{old_text} -> {target_text}"
            )
            client.update_nameservers(
                row.domain,
                "custom",
                target,
                account=owner_account or None,
            )
            row.ns_action = "updated"
            log(f"[ns] {label} NS 已更新")
        except Exception as exc:  # noqa: BLE001 - 单个域名失败不阻断批次
            if "不在任何 Spaceship 账号" in str(exc):
                row.ns_action = "manual"
                log(
                    f"[ns] {label} 不在任何 Spaceship 账号中，已标记为手动改 NS；"
                    f"请按结果 CSV 中的 NS 到注册商控制台修改"
                )
                return
            row.ns_action = "error"
            row.add_error(f"ns: {exc}")
            log(f"[ns] {label} NS 更新失败：{exc}", level=logging.ERROR)

    if threads <= 1:
        for row in targets:
            process(row)
        return
    with ThreadPoolExecutor(max_workers=threads) as pool:
        futures = [pool.submit(process, row) for row in targets]
        for future in as_completed(futures):
            future.result()


def refresh_activation(updater: Any, rows: Sequence[Row]) -> None:
    try:
        zones = updater.get_all_zones()
    except Exception as exc:  # noqa: BLE001 - 状态读取失败也要留下 CSV
        log(f"[激活] 状态查询失败：{exc}", level=logging.WARNING)
        for row in rows:
            if row.zone_id:
                row.activation = f"error:{exc}"
                row.add_error(f"activation: {exc}")
        return
    by_name = {
        str(zone.get("name") or "").lower(): zone
        for zone in zones
        if zone.get("name")
    }
    for row in rows:
        if not row.zone_id:
            continue
        zone = by_name.get(row.domain)
        if not zone:
            row.activation = "error:zone 不在账号中"
            row.add_error("activation: 刷新后未找到该 zone")
            log(
                f"[激活] {row_label(row)} 刷新后未找到 zone",
                level=logging.WARNING,
            )
            continue
        status = str(zone.get("status") or "")
        if status:
            row.zone_status = status
        row.activation = "active" if status == "active" else f"pending:{status or 'unknown'}"


def wait_for_activation(
    updater: Any,
    rows: Sequence[Row],
    *,
    timeout: float,
    poll_interval: float,
    trigger_check: bool,
) -> None:
    deadline = time.monotonic() + max(0.0, timeout)
    triggered: set[str] = set()
    zone_rows = [row for row in rows if row.zone_id]
    previous: dict[str, str] = {row.domain: row.activation for row in rows}
    log(
        f"[激活] 开始轮询：目标 {len(zone_rows)} 个，总预算 {timeout:.0f}s，"
        f"轮询间隔 {poll_interval:.0f}s，催激活={'开启' if trigger_check else '关闭'}"
    )
    round_no = 0
    while True:
        round_no += 1
        refresh_activation(updater, rows)
        pending = [row for row in rows if row.zone_id and row.activation != "active"]
        active_count = sum(
            1 for row in rows if row.zone_id and row.activation == "active"
        )
        for row in rows:
            if not row.zone_id:
                continue
            before = previous.get(row.domain, "")
            if row.activation == "active" and before != "active":
                log(f"[激活] {row_label(row)} 已激活（status=active）")
            elif row.activation.startswith("error:") and before != row.activation:
                log(
                    f"[激活] {row_label(row)} 状态异常：{row.activation}",
                    level=logging.WARNING,
                )
            previous[row.domain] = row.activation
        log(
            f"[激活] 第 {round_no} 轮：active={active_count}/{len(zone_rows)} "
            f"pending={len(pending)}"
        )
        if not pending:
            log(f"[激活] 全部 {len(zone_rows)} 个域名已激活")
            return
        preview = "、".join(row.domain for row in pending[:10])
        suffix = f" 等 {len(pending)} 个" if len(pending) > 10 else ""
        log(f"[激活] 待激活 {len(pending)} 个：{preview}{suffix}")
        if trigger_check:
            newly = [row for row in pending if row.domain not in triggered]
            if newly:
                log(
                    f"[激活] 对 {len(newly)} 个 pending 域名触发激活检查"
                    "（每个域名本次运行只触发一次）"
                )
            for row in newly:
                triggered.add(row.domain)
                try:
                    updater.trigger_activation_check(row.zone_id)
                    log(
                        f"[激活] {row_label(row)} 已触发激活检查"
                        f"（zone_id={row.zone_id}）"
                    )
                except Exception as exc:  # noqa: BLE001 - 触发失败只提示，不判定域名失败
                    log(
                        f"[激活] {row_label(row)} 触发激活检查失败：{exc}",
                        level=logging.WARNING,
                    )
        if time.monotonic() >= deadline:
            log(
                f"[激活] 等待超时，保留当前状态"
                f"（active={active_count}/{len(zone_rows)} pending={len(pending)}）",
                level=logging.WARNING,
            )
            refresh_activation(updater, rows)
            return
        time.sleep(max(1.0, poll_interval))


def write_result_csv(path: str, rows: Sequence[Row], account: str) -> None:
    output = Path(path)
    if output.parent and str(output.parent) not in ("", "."):
        output.parent.mkdir(parents=True, exist_ok=True)
    timestamp = utc_now_iso()
    with output.open("w", newline="", encoding="utf-8-sig") as file_obj:
        writer = csv.DictWriter(file_obj, fieldnames=CSV_FIELDNAMES)
        writer.writeheader()
        for row in rows:
            writer.writerow(row.as_csv(account, timestamp))


def default_output_path(domains_path: str) -> str:
    source = Path(domains_path).resolve()
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", source.stem).strip("-") or "domains"
    run_id = datetime.now().strftime("%Y%m%d%H%M")
    return str(source.parent / f"cf_batch_activate-{stem}-{run_id}.csv")


def summarize(rows: Sequence[Row]) -> None:
    zone_counter = Counter(row.zone_action for row in rows)
    ns_counter = Counter(row.ns_action for row in rows)
    activation_counter = Counter(
        row.activation if not row.activation.startswith("pending:") else "pending"
        for row in rows
    )
    errors = [row for row in rows if row.errors]
    log(
        "汇总: "
        f"zone={dict(zone_counter)} "
        f"ns={dict(ns_counter)} "
        f"activation={dict(activation_counter)}"
    )
    if errors:
        log(f"失败域名: {len(errors)}", level=logging.WARNING)
        for row in errors[:10]:
            log(
                f"  {row_label(row)}: {'; '.join(row.errors)}",
                level=logging.WARNING,
            )
        if len(errors) > 10:
            log(
                f"  ... 其余 {len(errors) - 10} 个见 CSV",
                level=logging.WARNING,
            )


def run_batch(
    options: argparse.Namespace,
    *,
    updater: Any = None,
    ss_client: Any = None,
) -> tuple[list[Row], int]:
    domains = load_domains(
        options.domains, limit=options.limit, offset=options.offset
    )
    log(
        f"域名: {len(domains)} 个；模式: "
        f"{'write' if options.apply else 'preview'}"
    )
    log(
        f"[并发] 批量线程={options.threads}；"
        f"CF 最小请求间隔={options.cf_interval}s；"
        "Spaceship 账号探测=最多 16 路"
    )
    if options.wait:
        log(f"[并发] 激活轮询间隔={options.poll_interval}s")

    if updater is None:
        updater = make_cf_updater(
            options.cf_config,
            options.cf_account,
            options.threads,
            options.cf_interval,
        )
    options.resolved_cf_account = getattr(updater, "account_name", options.cf_account)

    total_domains = len(domains)
    rows = [
        Row(domain=domain, position=index, total=total_domains)
        for index, domain in enumerate(domains, 1)
    ]
    log(f"[zone] 读取现有 zone（CF 账号={options.resolved_cf_account}）...")
    existing = updater.get_all_zones()
    by_name = {
        str(zone.get("name") or "").lower(): zone
        for zone in existing
        if zone.get("name")
    }
    for row in rows:
        zone = by_name.get(row.domain)
        if zone:
            row.zone_id = str(zone.get("id") or "")
            row.zone_status = str(zone.get("status") or "")
            row.zone_action = "reused"
            row.nameserver1, row.nameserver2 = zone_nameservers(zone)
            log(
                f"[zone] {row_label(row)} 已存在，复用"
                f"（status={row.zone_status or '-'}）"
            )
        else:
            row.zone_action = "would-create"
            row.zone_status = "missing"
            if not options.apply:
                log(f"[zone] {row_label(row)} 不存在，待创建（预览）")

    reused = sum(1 for row in rows if row.zone_action == "reused")
    missing = sum(1 for row in rows if row.zone_action == "would-create")
    log(
        f"[zone] CF 账号 {options.resolved_cf_account}: "
        f"已有 {reused}，待创建 {missing}，目标总数 {len(rows)}"
    )

    if options.apply:
        create_missing_zones(updater, rows, options.threads)
        refresh_zone_rows(updater, rows)
    else:
        # dry-run 只读取已有 zone 的 NS；待创建项没有 NS。
        for row in rows:
            if row.zone_action == "would-create":
                row.nameserver1 = row.nameserver2 = ""

    if not options.skip_ns and any(row.nameserver1 and row.nameserver2 for row in rows):
        if ss_client is None:
            ss_config = resolve_ss_config(options.ss_config)
            if not ss_config:
                raise ValueError(
                    "更新 NS 需要 --ss-config；默认未找到 spaceship_config.csv、"
                    "domain_accounts/spaceship.csv 或 spaceship_config.json；"
                    "只建 zone 请加 --skip-ns"
                )
            log(f"[ns] Spaceship 配置: {ss_config}")
            ss_client = make_ss_client(ss_config, options.ss_account)
        update_nameservers_for_rows(
            ss_client,
            rows,
            apply=options.apply,
            threads=options.threads,
        )

    if options.apply:
        if options.wait:
            wait_for_activation(
                updater,
                rows,
                timeout=options.activation_timeout,
                poll_interval=options.poll_interval,
                trigger_check=options.trigger_check,
            )
        else:
            log("[激活] 查询一次状态...")
            refresh_activation(updater, rows)

    has_errors = any(row.errors for row in rows)
    waiting_failed = (
        options.wait
        and options.apply
        and any(row.zone_id and row.activation != "active" for row in rows)
    )
    exit_code = 1 if has_errors else (2 if waiting_failed else 0)
    return rows, exit_code


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="批量把域名加入指定 Cloudflare 账号，并按需更新 Spaceship NS、等待激活。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "本脚本只创建 zone、更新 NS 并检查激活，不写 DNS/SSL/安全/邮箱；"
            "后续请运行 wp_site_stage.py cf-zone-dns 与 cf-provision。\n"
            "默认真实写入；加 --what-if 或 --dry-run 只预览。\n"
            "退出码：0=完成；1=存在失败项；2=激活等待超时。\n\n"
            "示例：\n"
            "  # 只预览：不创建 zone、不改 NS\n"
            "  python cf_batch_activate.py --cf-config cf_config.csv --cf-account cfz1 "
            "--domains table.conf --ss-account dezhe --what-if\n\n"
            "  # 创建 zone、改 NS，并轮询激活\n"
            "  python cf_batch_activate.py --cf-config cf_config.csv --cf-account cfz1 "
            "--domains table.conf --ss-account dezhe --wait --trigger-check\n"
        ),
    )
    parser.add_argument("--cf-config", required=True, help="CF 配置路径（JSON/CSV/Excel）")
    parser.add_argument("--cf-account", required=True, help="目标 CF 账号名、邮箱或序号")
    parser.add_argument(
        "--domains",
        required=True,
        help=(
            "域名表路径：conf/txt 取每行首列；csv 使用结构化表头"
            "（domain,user,template,backend_ip,notes），也兼容旧 --provision CSV"
        ),
    )
    parser.add_argument(
        "--ss-config",
        default="",
        help=(
            "Spaceship 配置路径（JSON/CSV/Excel）；默认 CSV 优先："
            "spaceship_config.csv → domain_accounts/spaceship.csv → spaceship_config.json"
        ),
    )
    parser.add_argument("--ss-account", default="", help="Spaceship 账号名；默认用配置中的 account")
    parser.add_argument("--output", default="", help="结果 CSV 路径；默认与域名表同目录并带运行时间")
    parser.add_argument(
        "--what-if",
        "--dry-run",
        dest="what_if",
        action="store_true",
        help="只预览：读取 CF/Spaceship 并输出计划，不创建 zone、不改 NS",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="兼容旧命令；默认真实写入，此开关不改变行为",
    )
    parser.add_argument("--skip-ns", action="store_true", help="只建 zone 并取 NS，不更新注册商")
    parser.add_argument("--wait", action="store_true", help="更新 NS 后轮询到 active 或超时；默认只查一次")
    parser.add_argument(
        "--trigger-check",
        action="store_true",
        help="等待时对每个 pending 域名触发一次激活检查（PUT activation_check）；仅与 --wait 同用",
    )
    parser.add_argument(
        "--activation-timeout",
        type=float,
        default=1800.0,
        help="等待激活的总预算（秒），默认 1800",
    )
    parser.add_argument("--poll-interval", type=float, default=30.0, help="轮询间隔（秒），默认 30")
    parser.add_argument("--offset", type=int, default=0, help="跳过前 N 个域名；默认 0")
    parser.add_argument("--limit", type=int, default=0, help="最多处理多少个域名；0 为不限")
    parser.add_argument("--threads", type=int, default=5, help="CF 建 zone / NS 更新并发数，默认 5")
    parser.add_argument(
        "--cf-interval",
        type=float,
        default=CF_RATE_INTERVAL,
        help="CF API 最小请求间隔（秒），默认 0.5",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="输出更详细的调试信息（默认已逐域名输出 [i/n] 处理结果）",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    configure_logging(verbose=args.verbose)

    if args.limit < 0:
        parser.error("--limit 不能为负数")
    if args.offset < 0:
        parser.error("--offset 不能为负数")
    if args.threads < 1 or args.threads > 20:
        parser.error("--threads 必须在 1 到 20 之间")
    if args.cf_interval < 0:
        parser.error("--cf-interval 不能为负数")
    if args.activation_timeout < 0:
        parser.error("--activation-timeout 不能为负数")
    if args.poll_interval <= 0:
        parser.error("--poll-interval 必须大于 0")
    if args.what_if and args.apply:
        log("--what-if 与 --apply 同时使用，按预览执行", level=logging.WARNING)
    args.apply = not args.what_if
    if args.wait and not args.apply:
        log("--wait 仅在真实写入时生效；预览不等待激活", level=logging.WARNING)
    if args.trigger_check and not (args.wait and args.apply):
        log("--trigger-check 仅在真实写入并 --wait 时生效", level=logging.WARNING)

    try:
        rows, exit_code = run_batch(args)
    except KeyboardInterrupt:
        log("已中止；已完成的写入仍保留。", level=logging.WARNING)
        return 130
    except Exception as exc:  # noqa: BLE001 - CLI 顶层统一报错
        log(f"部署失败：{exc}", level=logging.ERROR)
        return 1

    output = args.output or default_output_path(args.domains)
    account_label = getattr(args, "resolved_cf_account", args.cf_account)
    try:
        write_result_csv(output, rows, account_label)
    except Exception as exc:  # noqa: BLE001
        log(f"写入结果 CSV 失败：{exc}", level=logging.ERROR)
        return 1

    if args.verbose:
        for row in rows:
            log(
                f"  {row_label(row)}: zone={row.zone_action}/{row.zone_status or '-'}, "
                f"ns={row.ns_action}, activation={row.activation}",
                level=logging.DEBUG,
            )
    summarize(rows)
    log(f"结果 CSV: {output}")
    log(
        "提示: 本脚本只创建 zone、更新 NS 并检查激活，不写 DNS/SSL/安全/邮箱；"
        "请继续运行 wp_site_stage.py cf-zone-dns 与 cf-provision（或重跑完整部署）"
    )
    if exit_code == 0:
        log("结论: 本批计划动作已完成。")
    elif exit_code == 1:
        log("结论: 存在失败项，见 CSV 与上方汇总；修复后重跑。", level=logging.WARNING)
    else:
        log(
            "结论: 存在未激活域名，已到等待预算；稍后可重跑或查状态。",
            level=logging.WARNING,
        )
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
