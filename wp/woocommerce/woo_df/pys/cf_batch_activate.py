#!/usr/bin/env python3
"""批量把域名加入指定 Cloudflare 账号，并按需更新 Spaceship NS、等待激活。

默认真实写入：创建 zone、修改 NS。传入 --what-if 或 --dry-run 只预览，不修改任何账号；
--apply 仅保留用于兼容旧命令。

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
for _path in (ROOT / "cf_api", ROOT / "spaceship_api"):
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


def log(message: str) -> None:
    print(message, flush=True)


def looks_like_domain(value: str) -> bool:
    value = value.strip().lower().rstrip(".")
    if not value or value == "domain" or "." not in value:
        return False
    if any(ch.isspace() for ch in value):
        return False
    return bool(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+", value))


def load_domains(path: str, limit: int = 0, offset: int = 0) -> list[str]:
    table = load_provision_table(path)
    domains: list[str] = []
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
    log(f"[zone] 待创建 {total} 个，开始创建...")

    def process(row: Row) -> None:
        try:
            response = updater.create_zone(row.domain)
            zone = (response or {}).get("result") or {}
            row.zone_id = str(zone.get("id") or "")
            row.zone_status = str(zone.get("status") or "pending")
            row.zone_action = "created"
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
                    return
            row.zone_action = "error"
            row.add_error(f"zone: {exc}")

    if threads <= 1:
        for index, row in enumerate(missing, 1):
            process(row)
            if index % 10 == 0 or index == total:
                log(f"[zone] {index}/{total}")
        return
    with ThreadPoolExecutor(max_workers=threads) as pool:
        futures = [pool.submit(process, row) for row in missing]
        for index, future in enumerate(as_completed(futures), 1):
            future.result()
            if index % 10 == 0 or index == total:
                log(f"[zone] {index}/{total}")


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
            continue
        row.zone_id = str(zone.get("id") or row.zone_id)
        row.zone_status = str(zone.get("status") or row.zone_status)
        nameserver1, nameserver2 = zone_nameservers(zone)
        if nameserver1 and nameserver2:
            row.nameserver1, row.nameserver2 = nameserver1, nameserver2
        elif row.zone_action in ("created", "reused"):
            row.add_error("zone: 未返回两条 name_servers")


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
        target = [row.nameserver1, row.nameserver2]
        try:
            current, owner_account = fetch_current_nameservers(
                client, row.domain, owner_cache
            )
            hosts = current.get("hosts") if isinstance(current, dict) else current
            if nameservers_equal(hosts or [], target):
                row.ns_action = "unchanged"
                return
            if not apply:
                row.ns_action = "would-update"
                return
            client.update_nameservers(
                row.domain,
                "custom",
                target,
                account=owner_account or None,
            )
            row.ns_action = "updated"
        except Exception as exc:  # noqa: BLE001 - 单个域名失败不阻断批次
            row.ns_action = "error"
            row.add_error(f"ns: {exc}")

    if threads <= 1:
        for index, row in enumerate(targets, 1):
            process(row)
            if index % 10 == 0 or index == total:
                log(f"[ns] {index}/{total}")
        return
    with ThreadPoolExecutor(max_workers=threads) as pool:
        futures = [pool.submit(process, row) for row in targets]
        for index, future in enumerate(as_completed(futures), 1):
            future.result()
            if index % 10 == 0 or index == total:
                log(f"[ns] {index}/{total}")


def refresh_activation(updater: Any, rows: Sequence[Row]) -> None:
    try:
        zones = updater.get_all_zones()
    except Exception as exc:  # noqa: BLE001 - 状态读取失败也要留下 CSV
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
    log("[激活] 开始轮询...")
    while True:
        refresh_activation(updater, rows)
        pending = [row for row in rows if row.zone_id and row.activation != "active"]
        active_count = sum(
            1 for row in rows if row.zone_id and row.activation == "active"
        )
        log(
            f"[激活] {datetime.now():%H:%M:%S} "
            f"active={active_count} pending={len(pending)}"
        )
        if not pending:
            return
        if trigger_check:
            newly_triggered = 0
            for row in pending:
                if row.domain in triggered:
                    continue
                triggered.add(row.domain)
                newly_triggered += 1
                try:
                    updater.trigger_activation_check(row.zone_id)
                except Exception as exc:  # noqa: BLE001 - 触发失败只提示，不判定域名失败
                    print(f"[WARN] {row.domain} 触发激活检查失败: {exc}", flush=True)
            if newly_triggered:
                log(f"[激活] 已触发 {newly_triggered} 个域名的激活检查")
        if time.monotonic() >= deadline:
            log("[激活] 等待超时，保留当前状态")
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
    print(
        "汇总: "
        f"zone={dict(zone_counter)} "
        f"ns={dict(ns_counter)} "
        f"activation={dict(activation_counter)}"
    )
    if errors:
        print(f"失败域名: {len(errors)}")
        for row in errors[:10]:
            print(f"  {row.domain}: {'; '.join(row.errors)}")
        if len(errors) > 10:
            print(f"  ... 其余 {len(errors) - 10} 个见 CSV")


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

    rows = [Row(domain=domain) for domain in domains]
    log("[zone] 读取现有 zone...")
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
        else:
            row.zone_action = "would-create"
            row.zone_status = "missing"

    reused = sum(1 for row in rows if row.zone_action == "reused")
    missing = sum(1 for row in rows if row.zone_action == "would-create")
    log(f"CF 账号 {options.resolved_cf_account}: 已有 {reused}，待创建 {missing}")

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
        help="域名表路径：conf/txt 取每行首列；csv 需 domain 列",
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
        help="等待时首次发现 pending 就触发一次激活检查；仅与 --wait 同用",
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
    parser.add_argument("--verbose", action="store_true", help="输出每个域名的处理结果")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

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
        print("[WARN] --what-if 与 --apply 同时使用，按预览执行")
    args.apply = not args.what_if
    if args.wait and not args.apply:
        print("[WARN] --wait 仅在真实写入时生效；预览不等待激活")
    if args.trigger_check and not (args.wait and args.apply):
        print("[WARN] --trigger-check 仅在真实写入并 --wait 时生效")

    try:
        rows, exit_code = run_batch(args)
    except KeyboardInterrupt:
        print("\n[INTERRUPTED] 已中止；已完成的写入仍保留。")
        return 130
    except Exception as exc:  # noqa: BLE001 - CLI 顶层统一报错
        print(f"[ERROR] {exc}")
        return 1

    output = args.output or default_output_path(args.domains)
    account_label = getattr(args, "resolved_cf_account", args.cf_account)
    try:
        write_result_csv(output, rows, account_label)
    except Exception as exc:  # noqa: BLE001
        print(f"[ERROR] 写入结果 CSV 失败: {exc}")
        return 1

    if args.verbose:
        for row in rows:
            print(
                f"  {row.domain}: zone={row.zone_action}/{row.zone_status or '-'}, "
                f"ns={row.ns_action}, activation={row.activation}"
            )
    summarize(rows)
    print(f"结果 CSV: {output}")
    if exit_code == 0:
        print("结论: 本批计划动作已完成。")
    elif exit_code == 1:
        print("结论: 存在失败项，见 CSV 与上方汇总；修复后重跑。")
    else:
        print("结论: 存在未激活域名，已到等待预算；稍后可重跑或查状态。")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
