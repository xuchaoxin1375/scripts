"""独立阶段命令行入口（``wp_site_stage.py``）。

把主流程中的环节拆成可单独运行的子命令；各阶段只要求自身真正需要的输入，
避免为了只跑一个环节而被迫准备整条流水线的配置与服务器。

阶段列表见 ``build_parser()`` 的文档与 ``pys/Readme@批量建站总览.md``。
"""

from __future__ import annotations

import argparse
import ipaddress
import logging
import os
import sys
import tempfile
import threading
import time
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from . import config, defaults, report, tables
from . import ledger as ledger_module
from .email_prefixes import normalize_email_prefixes
from .errors import ConfigError, DeployError, PreflightError, StageError
from .exit_codes import EXIT_ACTIVATION_TIMEOUT, EXIT_FAILED, EXIT_INTERRUPTED
from .ledger_import import LedgerImportContext, import_result_files
from .logging_utils import StageLogger, setup_logging
from .models import DomainRow, ReverseTarget, ServerGroup, ServerInfo, ZoneState
from .paths import (
    default_ledger_path,
    default_ns_table_path,
    default_routes_map_path,
    default_stage_result_csv,
)
from .php_version import (
    DEFAULT_PHP_VERSION,
    format_php_version,
    normalize_php_version,
)
from .registrars import engine as registrar_engine
from .registrars.base import RegistrarConfigError, RegistrarProvider
from .registrars.options import specs_from_options
from .registrars.registry import build_providers, close_providers
from .remote import SshTarget
from .stages import activation, bt, bt_server, cf_status, cloudflare, nginx, routes


# ---------------------------------------------------------------- 通用参数
def _add_logging_options(parser: argparse.ArgumentParser) -> None:
    verbosity = parser.add_mutually_exclusive_group()
    verbosity.add_argument("--verbose", action="store_true", help="输出 DEBUG 详细日志。")
    verbosity.add_argument("--quiet", action="store_true", help="只输出警告与错误。")
    parser.add_argument(
        "--log-file",
        default="",
        help="同时写 UTF-8 DEBUG 日志文件；建议放入 deploy_results/logs/ 等专门目录。",
    )


def _add_output_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--result-csv", default="", help="结果 CSV 路径；默认按阶段名与输入表名生成。")
    parser.add_argument("--no-result-csv", action="store_true", help="不写结果 CSV。")


def _add_ledger_options(
    parser: argparse.ArgumentParser, *, force_stage: str | None = None
) -> None:
    parser.add_argument(
        "--deploy-ledger",
        "--ledger",
        "-L",
        dest="ledger",
        default="",
        metavar="PATH",
        help=(
            "部署记录 JSON 路径；默认桌面 deploy_results/<主表名>.deploy-ledger.json。"
            "参数一致的成功阶段会跳过并在结果 CSV 标记 ledger_skipped。"
        ),
    )
    parser.add_argument(
        "--no-deploy-ledger",
        action="store_true",
        help="禁用部署记录：不跳过已记录阶段，也不写回本次成功记录。",
    )
    if force_stage:
        parser.add_argument(
            "--force-stages",
            "-F",
            default="",
            metavar="STAGES",
            help=(
                f"强制重跑指定阶段，逗号分隔；当前命令可用 {force_stage} 或 all。"
                "被强制阶段忽略部署记录并重新执行。"
            ),
        )


def _add_table_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--table",
        required=True,
        help=(
            "统一建站主表路径（CSV/TSV，默认英文表头并兼容中文别名，列顺序与多余列不影响读取）；"
            "未指定时可使用部署默认参数的 table 字段；旧无表头建站表会被拒绝。"
        ),
    )
    parser.add_argument(
        "--table-config",
        default="",
        help=(
            "表头与域名商别名配置 JSON（columns/registrars）；未指定时读取部署默认参数 "
            "paths.table_config，再回退 deploy_configs/site_table.json（存在才加载）。"
        ),
    )
    parser.add_argument("--offset", type=int, default=0, help="跳过前 N 条记录；默认 0。")
    parser.add_argument("--limit", type=int, default=0, help="最多处理 N 条；0 为不限。")


def _add_cf_identity_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--cf-config",
        default="",
        help=(
            "Cloudflare 账号配置路径（CSV/Excel，或含 accounts 的旧版 JSON）；"
            "默认在 deploy_configs 中按 CSV、xlsx、xls、旧版 JSON 顺序查找。"
        ),
    )
    parser.add_argument(
        "--cf-account",
        default="account1",
        help=(
            "Cloudflare 账号名、邮箱或序号；默认 account1。"
            "主表 cf_account（CF账号）列非空的行按表列账号执行，本参数仅作为表列为空的行的默认账号。"
        ),
    )


def _add_registrar_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--spaceship-config",
        default="",
        help="Spaceship 配置路径（JSON/CSV/Excel）；默认按 CSV 优先规则自动发现。",
    )
    parser.add_argument("--ss-account", default="", help="Spaceship 账号名；默认使用配置中的默认账号。")
    parser.add_argument(
        "--registrar-config",
        action="append",
        default=[],
        metavar="NAME=PATH",
        help="API 域名商配置，可重复；如 --registrar-config hostinger=/path/to/hostiginer.csv；未指定时自动发现 domain_accounts 下同名配置。",
    )
    parser.add_argument(
        "--registrar-account",
        action="append",
        default=[],
        metavar="NAME=ACCOUNT",
        help="指定域名商单个账号，可重复；不指定时多账号配置依次尝试全部账号。",
    )
    parser.add_argument(
        "--registrar-proxy",
        action="append",
        default=[],
        metavar="NAME=URL",
        help=(
            "指定域名商使用的显式代理，可重复；如 --registrar-proxy "
            "ultahost=http://127.0.0.1:7897。优先级：命令行 > 环境变量 > "
            "deploy_defaults.json。"
        ),
    )
    parser.add_argument(
        "--ultahost-proxy",
        default="",
        metavar="URL",
        help="等价于 --registrar-proxy ultahost=URL，供 Ultahost 常用代理快速覆盖。",
    )


def _record_type(value: str) -> str:
    text = str(value).strip()
    if text.lower() == "auto":
        return "auto"
    upper = text.upper()
    if upper not in {"A", "AAAA"}:
        raise argparse.ArgumentTypeError("--record-type 只能是 auto、A 或 AAAA")
    return upper


def _scheme(value: str) -> str:
    text = str(value).strip().lower()
    if text in {"", "none"}:
        return ""
    if text not in {"auto", "http", "https"}:
        raise argparse.ArgumentTypeError("--scheme 只能是 auto、http、https、none 或空值")
    return text


def _php_version(value: str) -> str:
    try:
        return normalize_php_version(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"--php-version {exc}") from exc


# ---------------------------------------------------------------- 本地辅助
def _validate_common_numbers(args: argparse.Namespace) -> None:
    if getattr(args, "offset", 0) < 0:
        raise ConfigError("--offset 不能为负数。")
    if getattr(args, "limit", 0) < 0:
        raise ConfigError("--limit 不能为负数。")
    workers = getattr(args, "workers", None)
    if workers is not None and not 1 <= int(workers) <= 20:
        raise ConfigError("--workers 必须在 1 到 20 之间。")
    if getattr(args, "progress_interval", 0) < 0:
        raise ConfigError("--progress-interval 不能为负数。")


def _apply_slice(
    items: Sequence[Any],
    offset: int,
    limit: int,
    *,
    label: str,
    logger: StageLogger,
) -> list[Any]:
    if offset or limit:
        selected = list(items)[offset:]
        if limit:
            selected = selected[:limit]
        if not selected:
            raise ConfigError(
                f"--offset={offset}、--limit={limit} 未选中任何{label}。"
            )
        logger.info(
            "共 %d 条，offset=%d，limit=%d，本次处理=%d",
            len(items),
            offset,
            limit,
            len(selected),
        )
        return selected
    return list(items)


def _logger_for(logger: logging.Logger, stage: str) -> StageLogger:
    return StageLogger(logger, stage)


def _resolve_stage_ledger(
    args: argparse.Namespace,
    source_path: str | Path,
    logger: StageLogger,
    *,
    stage: str,
) -> ledger_module.DeployLedger | None:
    if bool(getattr(args, "no_deploy_ledger", False)):
        if str(getattr(args, "ledger", "") or "").strip():
            raise ConfigError(
                "--no-deploy-ledger 不能与 --deploy-ledger/--ledger 同时使用。"
            )
        force = ledger_module.parse_force_stages(
            getattr(args, "force_stages", "")
        )
        if force:
            raise ConfigError("--no-deploy-ledger 不能与 --force-stages 同时使用。")
        logger.info("部署记录：已禁用（--no-deploy-ledger）")
        return None
    force = ledger_module.parse_force_stages(getattr(args, "force_stages", ""))
    explicit = str(getattr(args, "ledger", "") or "").strip()
    path = (
        Path(explicit).expanduser()
        if explicit
        else default_ledger_path(Path(source_path))
    )
    booked = ledger_module.DeployLedger(
        path,
        enabled=True,
        force_stages=force,
        logger=logger,
    )
    logger.info("部署记录：%s", path)
    if force:
        logger.info("强制重跑阶段：%s", "、".join(sorted(force)))
    return booked


def _resolve_cf_account_maps(
    rows: Sequence[DomainRow],
    cf_config: cloudflare.CloudflareConfig,
) -> tuple[dict[str, str], dict[str, dict[str, Any]]]:
    accounts = cloudflare.load_accounts(cf_config.config_path)
    plan = cloudflare.plan_row_accounts(
        rows, accounts, cf_config.account_selector
    )
    names = {
        domain: cloudflare.account_display_name(account)
        for domain, account in plan.accounts_by_domain.items()
    }
    account_map = {
        cloudflare.account_display_name(account): account
        for account in accounts
    }
    return names, account_map


def _resolve_cf_account_names(
    rows: Sequence[DomainRow],
    cf_config: cloudflare.CloudflareConfig,
) -> dict[str, str]:
    names, _ = _resolve_cf_account_maps(rows, cf_config)
    return names


def _cf_params_for_row(
    args: argparse.Namespace,
    row: DomainRow,
    *,
    cf_account: str,
    backend_ip: str,
) -> dict[str, Any]:
    return ledger_module.cf_params(
        cf_account=cf_account,
        backend_ip=backend_ip,
        reverse_ip=row.reverse_ip or row.ip or backend_ip,
        record_type=str(getattr(args, "record_type", "auto") or "auto"),
        include_wildcard=bool(getattr(args, "include_wildcard", False)),
        proxied=bool(getattr(args, "proxied", True)),
        ttl=int(getattr(args, "ttl", 1) or 1),
    )


def _load_rows(
    args: argparse.Namespace,
    logger: StageLogger,
    *,
    label: str = "域名",
) -> list[DomainRow]:
    rows, warnings = tables.parse_domain_table(
        args.table,
        table_config=getattr(args, "table_config", "") or None,
    )
    for message in warnings:
        logger.warning(message)
    return _apply_slice(
        rows, args.offset, args.limit, label=label, logger=logger
    )


def _load_ns_states(
    args: argparse.Namespace,
    logger: StageLogger,
) -> list[ZoneState]:
    states, warnings = tables.read_nameservers_csv(args.ns_table)
    for message in warnings:
        logger.warning(message)
    return _apply_slice(
        states, args.offset, args.limit, label="NS 记录", logger=logger
    )


def _load_server_context(
    args: argparse.Namespace,
    rows: Sequence[DomainRow],
) -> tuple[Any, Any]:
    """单服务器兼容入口；独立阶段多服务器支持使用 _load_server_groups。"""
    raw = config.load_server_config(
        config.resolve_server_config_path(getattr(args, "server_config", "")),
        label="服务器配置文件",
    )
    server = config.resolve_site_server(
        rows, raw, getattr(args, "server", "")
    )
    vps = config.find_vps_for_ip(raw, server.reverse_ip)
    return server, vps


def _load_server_groups(
    args: argparse.Namespace,
    rows: Sequence[DomainRow],
) -> tuple[dict[str, Any], list[ServerGroup]]:
    raw = config.load_server_config(
        config.resolve_server_config_path(getattr(args, "server_config", "")),
        label="服务器配置文件",
    )
    groups = config.resolve_server_groups(
        rows, raw, getattr(args, "server", "")
    )
    return raw, groups


def _selected_server_rows(
    rows: Sequence[DomainRow],
    groups: Sequence[ServerGroup],
    args: argparse.Namespace,
) -> list[DomainRow]:
    """显式 --server 在多服务器表下作为筛选器，未指定时返回全部行。"""
    if str(getattr(args, "server", "") or "").strip():
        return list(groups[0].rows)
    return list(rows)


def _resolve_rows_and_reverse_plan(
    args: argparse.Namespace,
    rows: Sequence[DomainRow],
) -> tuple[list[DomainRow], list[ServerGroup], list[ReverseTarget]]:
    """解析服务器分组、逐行反代目标，并校验 --reverse-ip 与记录类型。"""
    raw = config.load_server_config(
        config.resolve_server_config_path(getattr(args, "server_config", "")),
        label="服务器配置文件",
    )
    groups = config.resolve_server_groups(
        rows, raw, getattr(args, "server", "")
    )
    selected_rows = _selected_server_rows(rows, groups, args)
    targets = config.resolve_reverse_targets_for_groups(
        selected_rows, groups, raw
    )
    explicit = str(getattr(args, "reverse_ip", "") or "").strip()
    if explicit:
        try:
            explicit_ip = str(ipaddress.ip_address(explicit.strip("[]")))
        except ValueError as exc:
            raise ConfigError(f"--reverse-ip 不是合法 IP：{explicit}") from exc
        target_ips = [target.ip for target in targets]
        if len(target_ips) > 1:
            raise ConfigError(
                f"--reverse-ip {explicit} 不能用于存在多个反代目标的批次"
                f"（当前目标：{'、'.join(target_ips)}）；请删除 --reverse-ip，"
                "由主表 reverse_server（反代服务器）列逐行决定"
            )
        if target_ips and explicit_ip != target_ips[0]:
            raise ConfigError(
                f"--reverse-ip {explicit} 与主表反代目标 {target_ips[0]} 不一致"
            )
    config.validate_reverse_record_types(
        targets, getattr(args, "record_type", "auto") or "auto"
    )
    return selected_rows, groups, targets


def _resolve_reverse_plan(
    args: argparse.Namespace,
    rows: Sequence[DomainRow],
) -> tuple[ServerInfo, list[ReverseTarget]]:
    """单服务器兼容入口；返回唯一服务器与反代目标。"""
    _selected_rows, groups, targets = _resolve_rows_and_reverse_plan(
        args, rows
    )
    if len(groups) != 1:
        raise ConfigError(
            "该入口只支持单服务器主表；多服务器请使用 _resolve_rows_and_reverse_plan。"
        )
    return groups[0].server, targets


def _resolve_reverse_ip(
    args: argparse.Namespace,
    rows: Sequence[DomainRow],
) -> str:
    _selected_rows, _groups, targets = _resolve_rows_and_reverse_plan(
        args, rows
    )
    ips = [target.ip for target in targets]
    if len(ips) != 1:
        raise ConfigError(
            "主表存在多个反代目标（"
            + "、".join(ips)
            + "）；请使用 reverse_server（反代服务器）列逐行指定并按目标拆表处理"
        )
    return ips[0]


def _load_team_mapping(args: argparse.Namespace) -> dict[str, str]:
    return config.load_team_mapping(
        config.resolve_team_json_path(getattr(args, "team_json", ""))
    )


def _finish_stage(
    *,
    stage: str,
    states: Sequence[ZoneState],
    args: argparse.Namespace,
    source: Path,
    logger: logging.Logger,
    started: float,
    activation_timeout: bool = False,
    stage_errors: dict[str, str] | None = None,
    ns_table: Path | None = None,
) -> int:
    errors = dict(stage_errors or {})
    result_csv: Path | None
    if args.no_result_csv:
        result_csv = None
    elif args.result_csv:
        result_csv = Path(args.result_csv).expanduser()
    else:
        result_csv = default_stage_result_csv(
            source,
            stage,
            getattr(args, "_defaults_results_dir", "") or None,
        )
    written: Path | None = None
    manual_ns_csv: Path | None = None
    report_log = StageLogger(logger, "REPORT")
    summary_log = StageLogger(logger, "SUMMARY")
    try:
        output = report.write_report(
            states=states,
            result_csv=result_csv,
            logger=report_log,
        )
        written = output.result_csv
        manual_ns_csv = output.manual_ns_csv
    except DeployError as exc:
        errors["REPORT"] = str(exc)
        report_log.error("写结果 CSV 失败：%s", exc)
    report.print_summary(
        states=states,
        stage_errors=errors,
        activation_timeout=activation_timeout,
        ns_table=ns_table,
        result_csv=written,
        manual_ns_csv=manual_ns_csv,
        logger=summary_log,
        elapsed=time.monotonic() - started,
        title=f"{stage} 阶段汇总",
        cf_account=str(getattr(args, "cf_account", "") or ""),
        cf_config=str(getattr(args, "cf_config", "") or ""),
        table_path=str(getattr(args, "table", "") or ""),
    )
    has_errors = any(state.errors for state in states) or bool(errors)
    if has_errors:
        return EXIT_FAILED
    if activation_timeout:
        return EXIT_ACTIVATION_TIMEOUT
    return 0


# ---------------------------------------------------------------- 阶段实现
def _build_stage_registrar_providers(
    args: argparse.Namespace,
    logger: StageLogger | None = None,
) -> list[RegistrarProvider]:
    configs, accounts, proxies = defaults.effective_registrar_options(args)
    if args.spaceship_config:
        configs["spaceship"] = config.resolve_spaceship_config_path(
            args.spaceship_config
        )
    if args.ss_account:
        accounts["spaceship"] = args.ss_account
    specs = specs_from_options(
        registrar_configs=configs,
        registrar_accounts=accounts,
    )
    warnings: list[str] = []
    try:
        providers = build_providers(
            specs,
            skip_invalid_defaults=True,
            warnings=warnings,
            proxies=proxies,
        )
    except RegistrarConfigError as exc:
        raise ConfigError(str(exc)) from exc
    if logger is not None:
        for message in warnings:
            logger.warning(message)
    return providers


def _apply_registrar_hints(
    args: argparse.Namespace,
    states: Sequence[ZoneState],
    logger: StageLogger,
) -> None:
    table_path = str(getattr(args, "table", "") or "").strip()
    if not table_path:
        return
    rows, warnings = tables.parse_domain_table(
        table_path,
        table_config=str(getattr(args, "table_config", "") or "") or None,
    )
    for message in warnings:
        logger.warning(message)
    rows_by_domain = {row.domain: row for row in rows}
    matched = 0
    for state in states:
        row = rows_by_domain.get(state.domain)
        if row is None:
            continue
        if row.registrar:
            state.registrar_hint = row.registrar
            matched += 1
        if row.registrar_account:
            state.registrar_account = row.registrar_account
        if row.user and not state.user:
            state.user = row.user
    logger.info(
        "已从主表补充注册商提示、账号参考与人员信息：%s（匹配 %d/%d）",
        table_path,
        matched,
        len(states),
    )


def _run_ns(args: argparse.Namespace, logger: logging.Logger) -> int:
    started = time.monotonic()
    _validate_common_numbers(args)
    stage_log = _logger_for(logger, "NS")
    states = _load_ns_states(args, stage_log)
    _apply_registrar_hints(args, states, stage_log)
    source = (
        Path(args.table)
        if str(getattr(args, "table", "") or "").strip()
        else Path(args.ns_table)
    )
    ledger = _resolve_stage_ledger(args, source, stage_log, stage="ns")
    dry_run = bool(getattr(args, "dry_run", False))
    try:
        if ledger is not None:
            for state in states:
                if not state.nameservers_ready:
                    continue
                params = ledger_module.ns_params(state.nameservers)
                evidence = ledger.get_success(state.domain, "ns", params)
                if evidence is not None and ledger_module.ns_evidence_ok(evidence):
                    ledger_module.hydrate_ns_state(state, evidence)
            skipped = sum(1 for state in states if state.is_ledger_skipped("ns"))
            if skipped:
                stage_log.info("部署记录跳过 NS 更新：%d 个域名", skipped)

        pending = [
            state
            for state in states
            if state.nameservers_ready and not state.is_ledger_skipped("ns")
        ]
        providers: list[RegistrarProvider] = []
        if pending:
            providers = _build_stage_registrar_providers(args, stage_log)
            if not providers:
                stage_log.warning(
                    "未发现可用的 API 域名商配置，全部域名将标记为 manual；"
                    "请按 NS 表到注册商控制台修改"
                )
        else:
            stage_log.info("部署记录覆盖全部待处理域名，跳过 NS 更新")

        def _on_ns_done(state: ZoneState, ok: bool) -> None:
            if ledger is None or dry_run or not state.nameservers_ready:
                return
            evidence = ledger_module.ns_evidence_from_state(state)
            if ledger_module.ns_evidence_ok(evidence):
                ledger.record_success(
                    state.domain,
                    "ns",
                    ledger_module.ns_params(state.nameservers),
                    evidence,
                )

        if ledger is not None and not dry_run:
            for state in pending:
                ledger.clear(state.domain, "ns")
        try:
            registrar_engine.update_nameservers(
                providers=providers,
                states=states,
                workers=args.workers,
                progress_interval=args.progress_interval,
                dry_run=dry_run,
                allow_dnssec_risk=bool(args.allow_dnssec_risk),
                logger=stage_log,
                on_done=_on_ns_done if ledger is not None and not dry_run else None,
            )
        finally:
            close_providers(providers)
        return _finish_stage(
            stage="ns",
            states=states,
            args=args,
            source=Path(args.ns_table),
            logger=logger,
            started=started,
        )
    finally:
        if ledger is not None:
            ledger.flush()


def _run_dnssec(args: argparse.Namespace, logger: logging.Logger) -> int:
    started = time.monotonic()
    _validate_common_numbers(args)
    stage_log = _logger_for(logger, "DNSSEC")
    states = _load_ns_states(args, stage_log)
    _apply_registrar_hints(args, states, stage_log)

    providers = _build_stage_registrar_providers(args, stage_log)
    if not providers:
        stage_log.warning(
            "未发现可用的 API 域名商配置，全部域名将标记为 manual；"
            "请到注册商控制台人工核对 DNSSEC"
        )
    try:
        registrar_engine.process_dnssec(
            providers=providers,
            states=states,
            workers=args.workers,
            progress_interval=args.progress_interval,
            disable=bool(args.disable),
            logger=stage_log,
        )
    finally:
        close_providers(providers)
    return _finish_stage(
        stage="dnssec",
        states=states,
        args=args,
        source=Path(args.ns_table),
        logger=logger,
        started=started,
    )


def _run_activation(args: argparse.Namespace, logger: logging.Logger) -> int:
    started = time.monotonic()
    _validate_common_numbers(args)
    if args.retry_gap <= 0:
        raise ConfigError("--retry-gap 必须大于 0。")
    if args.max_retries < 0:
        raise ConfigError("--max-retries 不能为负数。")
    if args.wait_basic < 0:
        raise ConfigError("--wait-basic 不能为负数。")
    if args.wait_log_interval < 0:
        raise ConfigError("--wait-log-interval 不能为负数。")
    if args.cf_rate_interval < 0:
        raise ConfigError("--cf-rate-interval 不能为负数。")

    stage_log = _logger_for(logger, "ACTIVATE")
    rows = _load_rows(args, stage_log)
    ledger = _resolve_stage_ledger(
        args, Path(args.table), stage_log, stage="activation"
    )
    try:
        cf_path = config.resolve_cf_config_path(args.cf_config or None)
        cf_config = cloudflare.CloudflareConfig(
            config_path=cf_path,
            account_selector=args.cf_account,
            workers=args.workers,
            rate_interval=args.cf_rate_interval,
            progress_interval=args.progress_interval,
            verbose=bool(args.verbose),
        )
        stop_event = threading.Event()
        try:
            context = cloudflare.prepare(
                rows,
                cf_config,
                stop_event,
                StageLogger(logger, "CF"),
            )
        except Exception as exc:
            raise StageError(f"Cloudflare 准备失败：{exc}") from exc
        states = context.states
        if ledger is not None:
            for state in states:
                if not state.zone_id:
                    continue
                params = ledger_module.activation_params(
                    cf_account=state.cf_account or args.cf_account,
                    zone_id=state.zone_id,
                )
                evidence = ledger.get_success(state.domain, "activation", params)
                if evidence is not None and ledger_module.activation_evidence_ok(
                    evidence
                ):
                    ledger_module.hydrate_activation_state(state, evidence)
            skipped = sum(
                1 for state in states if state.is_ledger_skipped("activation")
            )
            if skipped:
                stage_log.info("部署记录跳过激活等待：%d 个域名", skipped)

        missing = [state for state in states if not state.zone_id]
        for state in missing:
            state.activation = "missing-zone"
            state.add_error("activation: zone not found in Cloudflare account")
        if missing:
            missing_accounts = "、".join(
                sorted({state.cf_account for state in missing if state.cf_account})
            ) or (args.cf_account or "(未指定)")
            stage_log.warning(
                "%d 个域名在 CF 账号 %s 中不存在 zone，无法检查激活：%s",
                len(missing),
                missing_accounts,
                "、".join(state.domain for state in missing[:10]),
            )

        def _on_activation_done(state: ZoneState, ok: bool) -> None:
            if ledger is None or state.activation != "active" or not state.zone_id:
                return
            params = ledger_module.activation_params(
                cf_account=state.cf_account or args.cf_account,
                zone_id=state.zone_id,
            )
            evidence = ledger_module.activation_evidence_from_state(state)
            if ledger_module.activation_evidence_ok(evidence):
                ledger.record_success(
                    state.domain, "activation", params, evidence
                )

        activation_timeout = False
        if any(state.zone_id for state in states):
            if ledger is not None:
                for state in states:
                    if state.zone_id and not state.is_ledger_skipped("activation"):
                        ledger.clear(state.domain, "activation")
            ac = activation.ActivationConfig(
                retry_gap=args.retry_gap,
                max_retries=args.max_retries,
                wait_basic=args.wait_basic,
                wait_log_interval=args.wait_log_interval,
                trigger_check=bool(args.trigger_check),
                workers=args.workers,
            )
            try:
                ok = activation.wait_for_activation(
                    updater=context.updater,
                    states=states,
                    config=ac,
                    logger=stage_log,
                    stop_event=stop_event,
                    updaters=context.updaters,
                    on_done=_on_activation_done if ledger is not None else None,
                )
                activation_timeout = not ok
            except KeyboardInterrupt:
                stop_event.set()
                raise
            except Exception as exc:
                raise StageError(f"激活等待失败：{exc}") from exc
        return _finish_stage(
            stage="activation",
            states=states,
            args=args,
            source=Path(args.table),
            logger=logger,
            started=started,
            activation_timeout=activation_timeout,
        )
    finally:
        if ledger is not None:
            ledger.flush()


def _cf_config_from_args(
    args: argparse.Namespace,
) -> cloudflare.CloudflareConfig:
    cf_path = config.resolve_cf_config_path(args.cf_config or None)
    defaults_path = config.resolve_cf_defaults_path(
        getattr(args, "cf_defaults", "") or None,
        accounts_path=cf_path,
    )
    forward_email, forward_email_fallback = defaults.effective_forward_email(
        args
    )
    default_email_prefixes = defaults.effective_default_email_prefixes(args)
    return cloudflare.CloudflareConfig(
        config_path=cf_path,
        account_selector=args.cf_account,
        defaults_path=defaults_path,
        workers=args.workers,
        rate_interval=args.cf_rate_interval,
        record_type=getattr(args, "record_type", "auto"),
        proxied=bool(getattr(args, "proxied", True)),
        ttl=int(getattr(args, "ttl", 1)),
        include_wildcard=bool(getattr(args, "include_wildcard", False)),
        ssl_mode=getattr(args, "ssl_mode", ""),
        forward_email=forward_email,
        fallback_forward_email=forward_email_fallback,
        default_email_prefixes=default_email_prefixes,
        security=getattr(args, "security", None),
        optimize=getattr(args, "optimize", None),
        progress_interval=args.progress_interval,
        verbose=bool(args.verbose),
    )


def _run_cf_zone_dns(args: argparse.Namespace, logger: logging.Logger) -> int:
    started = time.monotonic()
    _validate_common_numbers(args)
    if args.cf_rate_interval < 0:
        raise ConfigError("--cf-rate-interval 不能为负数。")
    if args.ttl < 1:
        raise ConfigError("--ttl 必须大于等于 1。")
    stage_log = _logger_for(logger, "CF")
    rows = _load_rows(args, stage_log)
    rows, _groups, targets = _resolve_rows_and_reverse_plan(args, rows)
    stage_log.info("反代目标：%s", config.format_reverse_targets(targets))
    reverse_ips = {row.domain: row.reverse_ip for row in rows}
    cf_config = _cf_config_from_args(args)
    ledger = _resolve_stage_ledger(args, Path(args.table), stage_log, stage="cf")
    rows_by_domain = {row.domain: row for row in rows}
    try:
        cf_account_names: dict[str, str] = {}
        prefilled: dict[str, ZoneState] = {}
        if ledger is not None and ledger.has_any_entry(
            [row.domain for row in rows], "cf"
        ):
            cf_account_names = _resolve_cf_account_names(rows, cf_config)
            for row in rows:
                account = cf_account_names.get(row.domain) or args.cf_account
                params = _cf_params_for_row(
                    args,
                    row,
                    cf_account=account,
                    backend_ip=row.ip,
                )
                evidence = ledger.get_success(row.domain, "cf", params)
                if evidence is None or not ledger_module.cf_evidence_ok(
                    evidence, params
                ):
                    continue
                state = ZoneState(
                    domain=row.domain,
                    user=row.user,
                    server=row.resolved_server,
                    registrar_hint=row.registrar,
                    registrar_account=row.registrar_account,
                    email_prefixes=row.email_prefixes,
                    email_prefixes_explicit=row.email_prefixes_explicit,
                    cf_account=account,
                )
                if ledger_module.hydrate_cf_state(state, evidence):
                    prefilled[row.domain] = state
            skipped = len(prefilled)
            if skipped:
                stage_log.info("部署记录跳过 CF zone/DNS：%d 个域名", skipped)

        stop_event = threading.Event()
        try:
            if prefilled:
                context = cloudflare.prepare(
                    rows,
                    cf_config,
                    stop_event,
                    StageLogger(logger, "CF"),
                    prefilled=prefilled,
                )
            else:
                context = cloudflare.prepare(
                    rows, cf_config, stop_event, StageLogger(logger, "CF")
                )
        except Exception as exc:
            raise StageError(f"Cloudflare 准备失败：{exc}") from exc
        states = context.states
        for state in states:
            row = rows_by_domain.get(state.domain)
            if row is not None and not state.server:
                state.server = row.resolved_server

        def _on_cf_done(state: ZoneState, ok: bool) -> None:
            if ledger is None or not ok:
                return
            row = rows_by_domain.get(state.domain)
            if row is None:
                return
            account = (
                state.cf_account
                or cf_account_names.get(row.domain)
                or args.cf_account
            )
            params = _cf_params_for_row(
                args, row, cf_account=account, backend_ip=row.ip
            )
            evidence = ledger_module.cf_evidence_from_state(state)
            if ledger_module.cf_evidence_ok(evidence, params):
                ledger.record_success(state.domain, "cf", params, evidence)

        if ledger is not None:
            for state in states:
                if not state.is_ledger_skipped("cf"):
                    ledger.clear(state.domain, "cf")
        try:
            cloudflare.apply(
                context,
                reverse_ips=reverse_ips,
                config=cf_config,
                logger=stage_log,
                on_done=_on_cf_done if ledger is not None else None,
            )
        except Exception as exc:
            raise StageError(f"Cloudflare zone/DNS 阶段失败：{exc}") from exc

        ns_table = Path(args.ns_table).expanduser()
        ns_written: Path | None = None
        try:
            count, missing = tables.write_nameservers_csv(ns_table, states)
            ns_written = ns_table
            logger.info("NS 表已写入：%s（%d 行）", ns_table, count)
            if missing:
                logger.warning(
                    "%d 个域名缺少完整 NS，未写入 NS 表：%s",
                    len(missing),
                    "、".join(missing[:10]),
                )
        except OSError as exc:
            logger.error("写 NS 表失败：%s", exc)
            for state in states:
                if not state.errors:
                    state.add_error(f"ns_table: {exc}")
        return _finish_stage(
            stage="cf-zone-dns",
            states=states,
            args=args,
            source=Path(args.table),
            logger=logger,
            started=started,
            ns_table=ns_written,
        )
    finally:
        if ledger is not None:
            ledger.flush()


def _run_cf_provision(args: argparse.Namespace, logger: logging.Logger) -> int:
    started = time.monotonic()
    _validate_common_numbers(args)
    if args.cf_rate_interval < 0:
        raise ConfigError("--cf-rate-interval 不能为负数。")
    if args.ttl < 1:
        raise ConfigError("--ttl 必须大于等于 1。")
    stage_log = _logger_for(logger, "PROVISION")
    rows = _load_rows(args, stage_log)
    rows, _groups, targets = _resolve_rows_and_reverse_plan(args, rows)
    stage_log.info("反代目标：%s", config.format_reverse_targets(targets))
    reverse_ips = {row.domain: row.reverse_ip for row in rows}
    cf_config = _cf_config_from_args(args)
    settings = cloudflare.resolve_provision_settings(cf_config)
    ledger = _resolve_stage_ledger(
        args, Path(args.table), stage_log, stage="provision"
    )
    rows_by_domain = {row.domain: row for row in rows}
    missing_settings = cloudflare.missing_provision_settings(cf_config)
    if missing_settings:
        stage_log.warning(
            "以下 CF provision 配置为空，相关步骤将跳过：%s。"
            "可使用 --cf-defaults 指定默认参数 JSON，或在账号 CSV/Excel "
            "同目录放置 cf_config.json，也可传入对应命令行参数。",
            "、".join(missing_settings),
        )

    account_map: dict[str, dict[str, Any]] = {}

    def _provision_params_for(
        row: DomainRow, state: ZoneState
    ) -> dict[str, Any]:
        account_name = state.cf_account or row.cf_account or args.cf_account
        account = account_map.get(account_name)
        return ledger_module.provision_params(
            cf_account=account_name,
            zone_id=state.zone_id,
            reverse_ip=row.reverse_ip or row.ip,
            record_type=str(getattr(args, "record_type", "auto") or "auto"),
            include_wildcard=bool(getattr(args, "include_wildcard", False)),
            proxied=bool(getattr(args, "proxied", True)),
            ttl=int(getattr(args, "ttl", 1) or 1),
            ssl_mode=settings.ssl_mode,
            forward_email=settings.forward_email_for(account),
            email_prefixes=settings.email_prefixes_for(
                row.email_prefixes, explicit=row.email_prefixes_explicit
            ),
            security=settings.security,
            optimize=settings.optimize,
        )

    try:
        prefilled: dict[str, ZoneState] = {}
        if ledger is not None and ledger.has_any_entry(
            [row.domain for row in rows], "cf"
        ):
            account_names, account_map = _resolve_cf_account_maps(
                rows, cf_config
            )
            for row in rows:
                account = account_names.get(row.domain) or args.cf_account
                cf_params = _cf_params_for_row(
                    args, row, cf_account=account, backend_ip=row.ip
                )
                cf_evidence = ledger.get_success(row.domain, "cf", cf_params)
                if cf_evidence is None or not ledger_module.cf_evidence_ok(
                    cf_evidence, cf_params
                ):
                    continue
                state = ZoneState(
                    domain=row.domain,
                    user=row.user,
                    server=row.resolved_server,
                    registrar_hint=row.registrar,
                    registrar_account=row.registrar_account,
                    email_prefixes=row.email_prefixes,
                    email_prefixes_explicit=row.email_prefixes_explicit,
                    cf_account=account,
                )
                if not ledger_module.hydrate_cf_state(state, cf_evidence):
                    continue
                if state.zone_id:
                    prov_params = _provision_params_for(row, state)
                    prov_evidence = ledger.get_success(
                        row.domain, "provision", prov_params
                    )
                    if (
                        prov_evidence is not None
                        and ledger_module.provision_evidence_ok(
                            prov_evidence, prov_params
                        )
                    ):
                        provision_result = prov_evidence.get("provision") or {}
                        email_status = str(
                            provision_result.get("email_status") or ""
                        )
                        if email_status == "deferred:requires-active-zone":
                            act_params = ledger_module.activation_params(
                                cf_account=account,
                                zone_id=state.zone_id,
                            )
                            act_evidence = ledger.get_success(
                                row.domain, "activation", act_params
                            )
                            if (
                                act_evidence is not None
                                and ledger_module.activation_evidence_ok(
                                    act_evidence
                                )
                            ):
                                ledger_module.hydrate_provision_state(
                                    state, prov_evidence
                                )
                                ledger_module.hydrate_activation_state(
                                    state, act_evidence
                                )
                        else:
                            ledger_module.hydrate_provision_state(
                                state, prov_evidence
                            )
                prefilled[row.domain] = state

        stop_event = threading.Event()
        try:
            if prefilled:
                context = cloudflare.prepare(
                    rows,
                    cf_config,
                    stop_event,
                    StageLogger(logger, "CF"),
                    prefilled=prefilled,
                )
            else:
                context = cloudflare.prepare(
                    rows, cf_config, stop_event, StageLogger(logger, "CF")
                )
        except Exception as exc:
            raise StageError(f"Cloudflare 准备失败：{exc}") from exc
        context_accounts = dict(getattr(context, "accounts", {}) or {})
        account_map = dict(context_accounts)
        states = context.states
        for state in states:
            row = rows_by_domain.get(state.domain)
            if row is not None and not state.server:
                state.server = row.resolved_server
        if ledger is not None:
            for state in states:
                if not state.zone_id or state.is_ledger_skipped("provision"):
                    continue
                row = rows_by_domain.get(state.domain)
                if row is None:
                    continue
                params = _provision_params_for(row, state)
                evidence = ledger.get_success(state.domain, "provision", params)
                if evidence is not None and ledger_module.provision_evidence_ok(
                    evidence, params
                ):
                    provision_result = evidence.get("provision") or {}
                    email_status = str(
                        provision_result.get("email_status") or ""
                    )
                    if email_status == "deferred:requires-active-zone":
                        act_params = ledger_module.activation_params(
                            cf_account=state.cf_account
                            or row.cf_account
                            or args.cf_account,
                            zone_id=state.zone_id,
                        )
                        act_evidence = ledger.get_success(
                            state.domain, "activation", act_params
                        )
                        if (
                            act_evidence is not None
                            and ledger_module.activation_evidence_ok(
                                act_evidence
                            )
                        ):
                            ledger_module.hydrate_provision_state(
                                state, evidence
                            )
                            ledger_module.hydrate_activation_state(
                                state, act_evidence
                            )
                    else:
                        ledger_module.hydrate_provision_state(state, evidence)
            skipped = sum(
                1
                for state in states
                if state.zone_id and state.is_ledger_skipped("provision")
            )
            if skipped:
                stage_log.info("部署记录跳过 CF provision：%d 个域名", skipped)

        missing = [state for state in states if not state.zone_id]
        for state in missing:
            state.zone_action = "missing"
            state.add_error(
                "provision: zone not found in Cloudflare account；请先运行 cf-zone-dns 阶段"
            )
        if missing:
            missing_accounts = "、".join(
                sorted({state.cf_account for state in missing if state.cf_account})
            ) or (args.cf_account or "(未指定)")
            stage_log.warning(
                "%d 个域名在 CF 账号 %s 中不存在 zone，已跳过 provision：%s",
                len(missing),
                missing_accounts,
                "、".join(state.domain for state in missing[:10]),
            )

        pending = [
            state
            for state in states
            if state.zone_id and not state.is_ledger_skipped("provision")
        ]

        def _on_provision_done(state: ZoneState, ok: bool) -> None:
            if ledger is None or not state.zone_id:
                return
            row = rows_by_domain.get(state.domain)
            if row is None:
                return
            params = _provision_params_for(row, state)
            evidence = ledger_module.provision_evidence_from_state(state)
            if ledger_module.provision_evidence_ok(evidence, params):
                ledger.record_success(
                    state.domain, "provision", params, evidence
                )

        if ledger is not None and pending:
            for state in pending:
                ledger.clear(state.domain, "provision")
        if pending:
            try:
                cloudflare.provision_with_updater(
                    updater=context.updater,
                    states=states,
                    config=cf_config,
                    reverse_ips=reverse_ips,
                    logger=stage_log,
                    updaters=context.updaters,
                    accounts=context_accounts,
                    on_done=_on_provision_done if ledger is not None else None,
                )
            except Exception as exc:
                raise StageError(f"Cloudflare provision 阶段失败：{exc}") from exc
        else:
            stage_log.info("部署记录覆盖全部待处理域名，跳过 CF provision")

        deferred_active = [
            state
            for state in states
            if state.zone_id
            and state.activation == "active"
            and state.provision.get("email_status")
            == "deferred:requires-active-zone"
        ]
        if deferred_active:
            try:
                cloudflare.backfill_deferred_email(
                    updater=context.updater,
                    states=states,
                    config=cf_config,
                    logger=stage_log,
                    updaters=context.updaters,
                    accounts=context_accounts,
                    on_done=_on_provision_done if ledger is not None else None,
                )
            except Exception as exc:
                raise StageError(f"Cloudflare 邮箱补配阶段失败：{exc}") from exc
        return _finish_stage(
            stage="cf-provision",
            states=states,
            args=args,
            source=Path(args.table),
            logger=logger,
            started=started,
        )
    finally:
        if ledger is not None:
            ledger.flush()


def _run_cf_status(args: argparse.Namespace, logger: logging.Logger) -> int:
    started = time.monotonic()
    _validate_common_numbers(args)
    if args.cf_rate_interval < 0:
        raise ConfigError("--cf-rate-interval 不能为负数。")
    stage_log = _logger_for(logger, "CF-STATUS")
    rows = _load_rows(args, stage_log)
    plan = cf_status.resolve_status_account_plan(
        rows,
        cf_config=args.cf_config,
        cf_account=args.cf_account,
        fallback_other_accounts=bool(args.fallback_other_accounts),
    )
    default_name = (
        cf_status.account_name(plan.default_account)
        if plan.default_account is not None
        else "(未使用)"
    )
    account_counts: dict[str, int] = {}
    for row in rows:
        name = cf_status.account_name(plan.accounts_by_domain[row.domain])
        account_counts[name] = account_counts.get(name, 0) + 1
    fallback_names = (
        "、".join(
            cf_status.account_name(item) for item in plan.config_accounts
        )
        if args.fallback_other_accounts
        else "(未启用)"
    )
    cf_defaults_path = config.resolve_cf_defaults_path(
        getattr(args, "cf_defaults", "") or None,
        accounts_path=plan.config_path or None,
    )
    cf_globals = cloudflare.load_globals(
        Path(plan.config_path) if plan.config_path else None,
        cf_defaults_path,
    )
    raw_default_prefixes = (
        defaults.effective_default_email_prefixes(args)
        or str(cf_globals.get("default_email_prefixes") or "")
    )
    try:
        default_email_prefixes = normalize_email_prefixes(raw_default_prefixes)
    except ValueError as exc:
        raise ConfigError(f"Cloudflare 默认邮箱前缀配置无效：{exc}") from exc
    stage_log.info(
        "默认账号=%s，来源=%s；主查询账号=%s；回退候选=%s；配置=%s；"
        "zone 并发=%d，请求间隔=%.2fs，公共NS=%s，注册商NS=%s；默认邮箱前缀=%s",
        default_name,
        plan.source,
        "、".join(f"{name}={count}" for name, count in account_counts.items()),
        fallback_names,
        plan.config_path or "(无)",
        args.workers,
        args.cf_rate_interval,
        "跳过" if args.skip_public_ns else "DoH 查询",
        "跳过" if args.skip_registrar_ns else "按已配置适配器查询",
        default_email_prefixes or "catch-all",
    )
    cf_config = cloudflare.CloudflareConfig(
        config_path=(Path(plan.config_path) if plan.config_path else Path(".")),
        account_selector="",
        workers=args.workers,
        rate_interval=args.cf_rate_interval,
        progress_interval=args.progress_interval,
        verbose=bool(args.verbose),
    )
    stop_event = threading.Event()

    providers: list[RegistrarProvider] = []
    if not args.skip_registrar_ns:
        providers = _build_stage_registrar_providers(args, stage_log)
        if not providers:
            stage_log.warning(
                "未发现可用的 API 域名商配置，注册商侧 NS 将标记为 "
                "skipped:no-provider；可用 --registrar-config 或 --spaceship-config 配置"
            )
    status_config = cf_status.CfStatusConfig(
        workers=args.workers,
        rate_interval=args.cf_rate_interval,
        progress_interval=args.progress_interval,
        include_public_ns=not bool(args.skip_public_ns),
        include_registrar_ns=not bool(args.skip_registrar_ns),
        fallback_other_accounts=bool(args.fallback_other_accounts),
        default_email_prefixes=default_email_prefixes,
    )
    try:
        result = cf_status.run_status_check(
            rows=rows,
            plan=plan,
            cf_config=cf_config,
            providers=providers,
            status_config=status_config,
            logger=stage_log,
            stop_event=stop_event,
        )
    except KeyboardInterrupt:
        stop_event.set()
        raise
    except DeployError:
        raise
    except Exception as exc:
        raise StageError(f"CF 状态检查失败：{exc}") from exc
    finally:
        close_providers(providers)

    stage_errors = dict(result.stage_errors)
    result_csv: Path | None
    if args.no_result_csv:
        result_csv = None
    elif args.result_csv:
        result_csv = Path(args.result_csv).expanduser()
    else:
        result_csv = default_stage_result_csv(
            Path(args.table).expanduser(),
            "cf-status",
            getattr(args, "_defaults_results_dir", "") or None,
        )
    written_csv: Path | None = result_csv
    if result_csv is not None:
        try:
            cf_status.write_status_csv(result_csv, result.rows)
        except OSError as exc:
            stage_errors["REPORT"] = str(exc)
            stage_log.error("写结果 CSV 失败：%s", exc)
            written_csv = None
    if not args.summary_only:
        cf_status.print_domain_details(
            result.rows, StageLogger(logger, "RESULT")
        )
    cf_status.print_summary(
        rows=result.rows,
        stage_errors=stage_errors,
        result_csv=written_csv,
        logger=StageLogger(logger, "SUMMARY"),
        elapsed=time.monotonic() - started,
        status_config=status_config,
    )
    has_errors = any(row.errors for row in result.rows) or bool(stage_errors)
    return EXIT_FAILED if has_errors else 0


def _run_cf_remove_moved(args: argparse.Namespace, logger: logging.Logger) -> int:
    started = time.monotonic()
    _validate_common_numbers(args)
    if args.cf_rate_interval < 0:
        raise ConfigError("--cf-rate-interval 不能为负数。")
    stage_log = _logger_for(logger, "CF-MOVED")
    cf_path = config.resolve_cf_config_path(args.cf_config or None)
    cf_config = cloudflare.CloudflareConfig(
        config_path=cf_path,
        account_selector=args.cf_account,
        workers=args.workers,
        rate_interval=args.cf_rate_interval,
        progress_interval=args.progress_interval,
        verbose=bool(args.verbose),
    )
    stop_event = threading.Event()
    try:
        accounts = cloudflare.load_accounts(cf_config.config_path)
        account = cloudflare.pick_account(accounts, cf_config.account_selector)
        account_name = str(account.get("name") or account.get("email") or "unknown")
        updater = cloudflare.make_updater(account, cf_config, stop_event)
    except Exception as exc:
        raise StageError(f"Cloudflare 账号准备失败：{exc}") from exc
    stage_log.info(
        "账号=%s，配置=%s，zone 并发=%d，请求间隔=%.2fs，模式=%s",
        account_name,
        cf_config.config_path,
        cf_config.workers,
        cf_config.rate_interval,
        "执行删除" if args.execute else "预览（不删除）",
    )
    try:
        states = cloudflare.remove_moved_zones(
            updater=updater,
            config=cf_config,
            dry_run=not bool(args.execute),
            offset=args.offset,
            limit=args.limit,
            logger=stage_log,
        )
    except KeyboardInterrupt:
        stop_event.set()
        raise
    except DeployError:
        raise
    except Exception as exc:
        raise StageError(f"移除 moved zone 失败：{exc}") from exc
    return _finish_stage(
        stage="cf-remove-moved",
        states=states,
        args=args,
        source=cf_config.config_path,
        logger=logger,
        started=started,
    )


def _run_bt(args: argparse.Namespace, logger: logging.Logger) -> int:
    started = time.monotonic()
    _validate_common_numbers(args)
    if args.bt_interval < 0:
        raise ConfigError("--bt-interval 不能为负数。")
    stage_log = _logger_for(logger, "BT")
    all_rows = _load_rows(args, stage_log)
    _raw, groups = _load_server_groups(args, all_rows)
    rows = _selected_server_rows(all_rows, groups, args)
    team_mapping = _load_team_mapping(args)
    ledger = _resolve_stage_ledger(args, Path(args.table), stage_log, stage="bt")
    rows_by_domain = {row.domain: row for row in rows}
    states = [
        ZoneState(
            domain=row.domain,
            user=row.user,
            server=row.resolved_server,
            cf_account=row.cf_account,
        )
        for row in rows
    ]
    try:
        php_version = normalize_php_version(
            getattr(args, "php_version", DEFAULT_PHP_VERSION)
        )
    except ValueError as exc:
        raise ConfigError(f"--php-version：{exc}") from exc
    try:
        if ledger is not None:
            for state in states:
                row = rows_by_domain[state.domain]
                params = ledger_module.bt_params(
                    server_name=row.resolved_server,
                    server_ip=row.ip,
                    sites_home=args.sites_home,
                    user=row.user,
                    team_mapping=team_mapping,
                )
                evidence = ledger.get_success(state.domain, "bt", params)
                if evidence is not None and ledger_module.bt_evidence_ok(evidence):
                    ledger_module.hydrate_bt_state(state, evidence)
            skipped = sum(
                1 for state in states if state.is_ledger_skipped("bt")
            )
            if skipped:
                stage_log.info("部署记录跳过宝塔建站：%d 个域名", skipped)
        pending = [
            state for state in states if not state.is_ledger_skipped("bt")
        ]
        if not pending:
            stage_log.info("部署记录覆盖全部待处理域名，跳过宝塔建站")
            return _finish_stage(
                stage="bt",
                states=states,
                args=args,
                source=Path(args.table),
                logger=logger,
                started=started,
            )

        def _on_bt_done(state: ZoneState, ok: bool) -> None:
            if ledger is None or not ok:
                return
            evidence = ledger_module.bt_evidence_from_state(state)
            if not ledger_module.bt_evidence_ok(evidence):
                return
            row = rows_by_domain.get(state.domain)
            if row is None:
                return
            params = ledger_module.bt_params(
                server_name=row.resolved_server,
                server_ip=row.ip,
                sites_home=args.sites_home,
                user=row.user,
                team_mapping=team_mapping,
            )
            ledger.record_success(state.domain, "bt", params, evidence)

        multi_server = len(groups) > 1
        for group in groups:
            group_states = [
                state
                for state in pending
                if rows_by_domain[state.domain].resolved_server
                == group.server.name
            ]
            if not group_states:
                continue
            stage_log.info(
                "服务器=%s（%s），待处理=%d",
                group.server.name,
                group.server.ip,
                len(group_states),
            )
            bt_config = bt.BtConfig(
                server=group.server,
                sites_home=args.sites_home,
                workers=args.workers,
                interval=args.bt_interval,
                progress_interval=args.progress_interval,
                team_mapping=team_mapping,
                php_version=php_version,
            )
            try:
                client = bt.make_client(bt_config)
                check_connection = getattr(client, "check_connection", None)
                if callable(check_connection):
                    check_connection()
            except Exception as exc:
                message = f"宝塔预检失败（{group.server.name}）：{exc}"
                if not multi_server:
                    raise PreflightError(message) from exc
                stage_log.error("%s；跳过该服务器组并继续其他服务器", message)
                for state in group_states:
                    state.bt_status = "error"
                    state.add_error(f"bt preflight: {exc}")
                continue
            if ledger is not None:
                for state in group_states:
                    ledger.clear(state.domain, "bt")
            try:
                bt.create_sites(
                    client=client,
                    states=group_states,
                    config=bt_config,
                    logger=stage_log,
                    on_done=_on_bt_done if ledger is not None else None,
                )
            except Exception as exc:
                if not multi_server:
                    raise
                stage_log.error(
                    "服务器 %s 宝塔建站失败：%s；继续其他服务器",
                    group.server.name,
                    exc,
                )
                for state in group_states:
                    if state.bt_status not in {"created", "exists"}:
                        state.bt_status = "error"
                        state.add_error(f"bt: {exc}")
        return _finish_stage(
            stage="bt",
            states=states,
            args=args,
            source=Path(args.table),
            logger=logger,
            started=started,
        )
    finally:
        if ledger is not None:
            ledger.flush()


def _run_bt_server(args: argparse.Namespace, logger: logging.Logger) -> int:
    started = time.monotonic()
    _validate_common_numbers(args)
    if args.remote_timeout <= 0:
        raise ConfigError("--remote-timeout 必须大于 0。")
    stage_log = _logger_for(logger, "BT-SERVER")
    all_rows = _load_rows(args, stage_log)
    if getattr(args, "only", ""):
        all_rows = bt_server.filter_rows_by_only(all_rows, args.only)
    _raw, groups = _load_server_groups(args, all_rows)
    rows = _selected_server_rows(all_rows, groups, args)
    team_mapping = _load_team_mapping(args)
    try:
        php_preference = normalize_php_version(
            getattr(args, "php_version", DEFAULT_PHP_VERSION)
        )
    except ValueError as exc:
        raise ConfigError(f"--php-version：{exc}") from exc
    prepared, warnings = bt_server.build_prepared_sites(
        rows,
        sites_home=args.sites_home,
        team_mapping=team_mapping,
        php=php_preference,
    )
    for message in warnings:
        stage_log.warning("%s", message)
    active = [item for item in prepared if item.active]
    mode = "dry-run" if args.dry_run else "report" if args.report else "create"
    result_csv: Path | None
    if args.no_result_csv or args.dry_run:
        result_csv = None
    elif args.result_csv:
        result_csv = Path(args.result_csv).expanduser()
    else:
        result_csv = default_stage_result_csv(
            Path(args.table),
            "bt-server",
            getattr(args, "_defaults_results_dir", "") or None,
        )
    if not active:
        if result_csv is not None:
            written = bt_server.write_result_csv(result_csv, prepared)
            stage_log.info("结果 CSV：%s", written)
        bt_server.log_summary(prepared, stage_log, mode=mode)
        return 0
    bt_server.resolve_remote_run_dir(Path(args.table), args.remote_run_dir)
    require_root = not (args.dry_run or args.report)
    multi_server = len(groups) > 1
    codes: list[int] = []
    for group in groups:
        prepared_group = [
            item
            for item in prepared
            if item.row.resolved_server == group.server.name
        ]
        active_group = [item for item in prepared_group if item.active]
        if not active_group:
            continue
        target = SshTarget(
            host=group.server.ip,
            user=group.server.ssh_user,
            port=group.server.ssh_port,
        )
        try:
            installed_php = bt_server.preflight_remote(
                target, stage_log, require_root=require_root
            )
            chosen_php = bt_server.resolve_remote_php(
                installed_php, php_preference, stage_log
            )
        except PreflightError as exc:
            if not multi_server:
                raise
            stage_log.error(
                "服务器 %s 远端预检失败：%s；跳过该服务器组并继续其他服务器",
                group.server.name,
                exc,
            )
            for item in active_group:
                item.php = ""
                item.result.php = ""
                item.result.bt_status = "error"
                item.result.note = f"preflight_failed;{exc}"
            codes.append(1)
            continue
        for item in active_group:
            item.php = chosen_php
            item.result.php = chosen_php
        stage_log.info(
            "服务器=%s（%s），待处理=%d，跳过=%d，PHP=%s，模式=%s",
            group.server.name,
            group.server.ip,
            len(active_group),
            len(prepared_group) - len(active_group),
            format_php_version(chosen_php),
            mode,
        )
        try:
            code = bt_server.execute_stage(
                prepared=prepared_group,
                server=group.server,
                table_path=Path(args.table),
                php=chosen_php,
                sites_home=args.sites_home,
                remote_run_dir=args.remote_run_dir,
                remote_script=args.remote_script,
                dry_run=args.dry_run,
                report=args.report,
                result_csv=None,
                timeout=args.remote_timeout,
                logger=stage_log,
            )
        except ConfigError:
            raise
        except Exception as exc:  # 多服务器按组隔离失败
            if not multi_server:
                raise
            stage_log.error(
                "服务器 %s 建站执行失败：%s；继续其他服务器",
                group.server.name,
                exc,
            )
            for item in active_group:
                if item.result.bt_status == "pending":
                    item.result.bt_status = "error"
                    item.result.note = f"stage_failed;{exc}"
            codes.append(1)
            continue
        codes.append(code)
    if result_csv is not None:
        written = bt_server.write_result_csv(result_csv, prepared)
        stage_log.info("结果 CSV：%s", written)
    bt_server.log_summary(prepared, stage_log, mode=mode)
    if any(code == 130 for code in codes):
        code = 130
    elif any(code != 0 for code in codes):
        code = 1
    else:
        code = 0
    stage_log.info("耗时 %.1f 秒，退出码 %d", time.monotonic() - started, code)
    return code


def _run_routes(args: argparse.Namespace, logger: logging.Logger) -> int:
    started = time.monotonic()
    _validate_common_numbers(args)
    stage_log = _logger_for(logger, "ROUTES")
    rows = _load_rows(args, stage_log)
    rows, groups, targets = _resolve_rows_and_reverse_plan(args, rows)
    stage_log.info(
        "服务器=%s，反代目标：%s",
        "、".join(f"{group.server.name}({group.server.ip})" for group in groups),
        config.format_reverse_targets(targets),
    )
    routes_config = routes.RoutesConfig(
        map_path=Path(args.routes_map).expanduser(),
        scheme=args.scheme,
        reverse_mode=args.reverse_mode,
        admin_id=args.admin_id,
        reverse_nginx_conf_dir=args.reverse_nginx_conf_dir,
    )
    routes.validate_route_targets(targets=targets, config=routes_config)
    ledger = _resolve_stage_ledger(
        args, Path(args.table), stage_log, stage="routes"
    )
    states = [
        ZoneState(
            domain=row.domain,
            user=row.user,
            server=row.resolved_server,
            cf_account=row.cf_account,
        )
        for row in rows
    ]
    states_by_domain = {state.domain: state for state in states}
    try:
        local_maps = routes.write_local_maps(
            targets=targets,
            config=routes_config,
            logger=stage_log,
        )
        pending_maps: list[routes.LocalRouteMap] = []
        pending_params: dict[str, dict[str, Any]] = {}
        for local_map in local_maps:
            try:
                remote_map = routes.resolve_remote_map_path(
                    target=local_map.target, config=routes_config
                )
            except ConfigError:
                remote_map = ""
            params = (
                ledger_module.routes_params(
                    target_ip=local_map.target.ip,
                    lines=local_map.lines,
                    scheme=routes_config.scheme,
                    reverse_mode=routes_config.reverse_mode,
                    admin_id=routes_config.admin_id,
                    remote_map=remote_map,
                )
                if remote_map
                else None
            )
            key = f"routes:{local_map.target.ip}"
            if (
                ledger is not None
                and params is not None
                and ledger.batch_get_success(key, params) is not None
            ):
                for row in local_map.target.rows:
                    state = states_by_domain.get(row.domain)
                    if state is not None:
                        state.mark_ledger_skipped("routes")
                continue
            pending_maps.append(local_map)
            if params is not None:
                pending_params[key] = params
        skipped = len(local_maps) - len(pending_maps)
        if skipped:
            stage_log.info("部署记录跳过 routes 目标：%d 个", skipped)
        if pending_maps:
            if ledger is not None:
                for local_map in pending_maps:
                    ledger.batch_clear(f"routes:{local_map.target.ip}")

            def _on_route_done(local_map: routes.LocalRouteMap) -> None:
                if ledger is None:
                    return
                key = f"routes:{local_map.target.ip}"
                params = pending_params.get(key)
                if params is not None:
                    ledger.batch_record_success(
                        key,
                        params,
                        {
                            "target": routes.target_label(local_map.target),
                            "lines": len(local_map.lines),
                        },
                    )

            routes.push_maps(
                local_maps=pending_maps,
                config=routes_config,
                logger=stage_log,
                on_done=_on_route_done if ledger is not None else None,
            )
        elif local_maps:
            stage_log.info("部署记录跳过全部 routes.map 上传与 reload")
        else:
            stage_log.info("全部域名为基础方案，无需生成或上传 routes.map")
        return _finish_stage(
            stage="routes",
            states=states,
            args=args,
            source=Path(args.table),
            logger=logger,
            started=started,
        )
    finally:
        if ledger is not None:
            ledger.flush()


def _run_nginx(args: argparse.Namespace, logger: logging.Logger) -> int:
    started = time.monotonic()
    _validate_common_numbers(args)
    stage_log = _logger_for(logger, "NGINX")
    all_rows = _load_rows(args, stage_log)
    _raw, groups = _load_server_groups(args, all_rows)
    rows = _selected_server_rows(all_rows, groups, args)
    ledger = _resolve_stage_ledger(args, Path(args.table), stage_log, stage="nginx")
    states_by_domain = {
        row.domain: ZoneState(
            domain=row.domain,
            user=row.user,
            server=row.resolved_server,
            cf_account=row.cf_account,
        )
        for row in rows
    }
    states = list(states_by_domain.values())
    multi_server = len(groups) > 1
    try:
        for group in groups:
            group_rows = [
                row
                for row in rows
                if row.resolved_server == group.server.name
            ]
            if not group_rows:
                continue
            group_states = [states_by_domain[row.domain] for row in group_rows]
            nginx_key = f"nginx:{group.server.name}:{args.remote_site_table}"
            nginx_params = ledger_module.nginx_params(
                server_name=group.server.name,
                server_ip=group.server.ip,
                remote_site_table=args.remote_site_table,
                domains=[row.domain for row in group_rows],
            )
            if (
                ledger is not None
                and not bool(args.force_nginx)
                and ledger.batch_get_success(nginx_key, nginx_params) is not None
            ):
                for state in group_states:
                    state.mark_ledger_skipped("nginx")
                stage_log.info("部署记录跳过 nginx vhost 维护：%s", nginx_key)
                continue
            if ledger is not None:
                ledger.batch_clear(nginx_key)
            nginx_config = nginx.NginxConfig(
                server=group.server,
                remote_site_table=args.remote_site_table,
                force=bool(args.force_nginx),
            )
            try:
                with tempfile.TemporaryDirectory(prefix="wp_stage_nginx_") as temp_dir:
                    site_table = tables.write_legacy_site_table(
                        Path(temp_dir) / "site_table.conf", group_rows
                    )
                    nginx.update_nginx_vhosts(
                        local_table=site_table,
                        config=nginx_config,
                        logger=stage_log,
                    )
            except Exception as exc:  # 多服务器按组隔离失败
                if not multi_server:
                    raise
                stage_log.error(
                    "服务器 %s nginx vhost 维护失败：%s；继续其他服务器",
                    group.server.name,
                    exc,
                )
                for state in group_states:
                    state.add_error(f"nginx: {exc}")
                continue
            if ledger is not None:
                ledger.batch_record_success(
                    nginx_key,
                    nginx_params,
                    {"server": group.server.name, "domains": len(group_rows)},
                )
        return _finish_stage(
            stage="nginx",
            states=states,
            args=args,
            source=Path(args.table),
            logger=logger,
            started=started,
        )
    finally:
        if ledger is not None:
            ledger.flush()


def _build_ledger_import_context(
    args: argparse.Namespace,
    rows: Sequence[DomainRow],
    logger: StageLogger,
) -> LedgerImportContext:
    raw = config.load_server_config(
        config.resolve_server_config_path(args.server_config or ""),
        label="服务器配置文件",
    )
    server = config.resolve_site_server(rows, raw, args.server or "")
    config.resolve_reverse_targets(rows, server, raw)
    cf_path = config.resolve_cf_config_path(args.cf_config or None)
    cf_defaults = config.resolve_cf_defaults_path(
        args.cf_defaults or None, accounts_path=cf_path
    )
    forward_email, forward_email_fallback = defaults.effective_forward_email(
        args
    )
    cf_config = cloudflare.CloudflareConfig(
        config_path=cf_path,
        account_selector=args.cf_account,
        defaults_path=cf_defaults,
        record_type=args.record_type,
        proxied=args.proxied,
        ttl=args.ttl,
        include_wildcard=args.include_wildcard,
        ssl_mode=args.ssl_mode,
        forward_email=forward_email,
        fallback_forward_email=forward_email_fallback,
        default_email_prefixes=defaults.effective_default_email_prefixes(args),
        security=args.security,
        optimize=args.optimize,
    )
    settings = cloudflare.resolve_provision_settings(cf_config)
    cf_accounts, account_map = _resolve_cf_account_maps(rows, cf_config)
    account_forward_emails = {
        name: settings.forward_email_for(account)
        for name, account in account_map.items()
    }
    team_mapping = config.load_team_mapping(
        config.resolve_team_json_path(args.team_json or "")
    )
    logger.info(
        "导入上下文：服务器=%s，CF账号=%s，SSL=%s，安全=%s，优化=%s，邮箱转发=%s",
        server.name,
        "、".join(
            f"{name}={count}"
            for name, count in sorted(
                Counter(cf_accounts.values()).items()
            )
        ),
        settings.ssl_mode or "(空)",
        settings.security,
        settings.optimize,
        settings.forward_email or "按账号注册邮箱/账号配置",
    )
    return LedgerImportContext(
        rows_by_domain={row.domain: row for row in rows},
        cf_accounts=cf_accounts,
        backend_ip=server.ip,
        record_type=args.record_type,
        include_wildcard=args.include_wildcard,
        proxied=args.proxied,
        ttl=args.ttl,
        ssl_mode=settings.ssl_mode,
        forward_email=settings.forward_email_for(None),
        default_email_prefixes=settings.default_email_prefixes,
        account_forward_emails=account_forward_emails,
        security=settings.security,
        optimize=settings.optimize,
        server_name=server.name,
        server_ip=server.ip,
        sites_home=args.sites_home,
        team_mapping=team_mapping,
    )


def _log_ledger_progress(
    ledger: ledger_module.DeployLedger,
    rows: Sequence[Any],
    stage_log: StageLogger,
    *,
    details: bool = False,
) -> None:
    summary = ledger.progress_summary([row.domain for row in rows])
    stage_log.info(
        "主表域名=%d；已记录域名=%d（含表外）",
        len(rows),
        ledger.domain_count(),
    )
    stage_log.info("配置进度（按主表域名）：")
    for key, label in ledger_module.DETAIL_STAGE_LABELS:
        line = f"  {label}={summary['counts'][key]}"
        if key == "email":
            states = "、".join(
                f"{name}={count}"
                for name, count in sorted(summary["email_statuses"].items())
            )
            line += f"（{states}）"
        stage_log.info("%s", line)
    incomplete = [
        item for item in summary["domains"] if item["progress"]["missing"]
    ]
    if incomplete:
        stage_log.info(
            "存在缺失阶段的主表域名=%d；加 --details 查看逐域名缺失项",
            len(incomplete),
        )
    else:
        stage_log.info("全部主表域名的阶段均完整")
    if not details:
        return
    for item in summary["domains"]:
        progress = item["progress"]
        stage_log.info(
            "%s | missing=%s | dns=%s | email=%s | ns=%s | ssl=%s | "
            "security=%s | bt=%s | activation=%s",
            item["domain"],
            ",".join(progress["missing"]) or "-",
            progress["dns_source"] or "-",
            progress["email_status"] or "-",
            "ok" if progress["ns"] else "-",
            progress["ssl_status"] or "-",
            progress["security_status"] or "-",
            progress["bt_status"] or "-",
            progress["activation_status"] or "-",
        )


def _run_ledger(args: argparse.Namespace, logger: logging.Logger) -> int:
    _validate_common_numbers(args)
    stage_log = _logger_for(logger, "LEDGER")
    rows, warnings = tables.parse_domain_table(
        args.table, table_config=args.table_config or None
    )
    for message in warnings:
        stage_log.warning(message)
    table_path = Path(args.table).expanduser()
    ledger_path = (
        Path(args.ledger).expanduser()
        if str(args.ledger or "").strip()
        else default_ledger_path(table_path)
    )
    import_paths = list(args.import_result or [])
    dry_run = bool(getattr(args, "dry_run", False))
    details = bool(getattr(args, "details", False))
    if import_paths:
        context = _build_ledger_import_context(args, rows, stage_log)
        ledger = ledger_module.DeployLedger(
            ledger_path,
            enabled=True,
            logger=stage_log,
            dry_run=dry_run,
        )
        summary = import_result_files(
            import_paths,
            context=context,
            ledger=ledger,
            logger=stage_log,
        )
        if not dry_run:
            ledger.flush()
        stage_log.info(
            "部署记录：%s%s",
            ledger_path,
            "（预览，未写入）" if dry_run else "",
        )
        stage_log.info(
            "导入汇总：文件=%d，匹配行=%d，跳过行=%d；写入阶段次数=%s",
            summary.files,
            summary.matched_rows,
            summary.skipped_rows,
            "、".join(
                f"{stage}={count}"
                for stage, count in sorted(summary.stage_counts.items())
            )
            or "无",
        )
        _log_ledger_progress(ledger, rows, stage_log, details=details)
        return 0

    ledger = ledger_module.DeployLedger(
        ledger_path, enabled=True, logger=stage_log
    )
    stage_log.info("部署记录：%s", ledger_path)
    if not ledger_path.exists() and ledger.domain_count() == 0:
        stage_log.info("尚无部署记录（文件不存在）")
    _log_ledger_progress(ledger, rows, stage_log, details=details)
    batch_keys = ledger.batch_keys()
    if batch_keys:
        stage_log.info("批次记录：%s", "、".join(batch_keys))
    return 0


# ---------------------------------------------------------------- 参数解析
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wp_site_stage",
        description=(
            "批量建站独立阶段执行器：按需单独运行 DNSSEC 检查/关闭、NS 更新、"
            "CF 只读状态检查、CF zone/DNS、CF moved zone 清理、CF provision、"
            "宝塔建站、服务器端建站、routes.map、目标机 nginx 与激活等待。"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "退出码：0=阶段完成且无失败；1=存在失败/配置或预检错误；3=激活等待超时；130=用户中断。\n\n"
            "示例：\n"
            "  # 仅检查 NS 表中域名的 DNSSEC 状态（当前仅 OpenProvider 支持），不修改\n"
            "  python wp_site_stage.py dnssec --ns-table /path/to/domains_nameservers.csv\n\n"
            "  # 显式关闭 OpenProvider 已开启或状态未知的 DNSSEC 并回读确认\n"
            "  python wp_site_stage.py dnssec --ns-table /path/to/domains_nameservers.csv --disable\n\n"
            "  # 仅按 NS 表更新域名商 NS（无 API 时全部标记 manual，写结果 CSV 与 manual-ns 待办）\n"
            "  python wp_site_stage.py ns --ns-table /path/to/domains_nameservers.csv "
            "--table /path/to/table.csv\n\n"
            "  # 只预览 NS 更新，不提交修改\n"
            "  python wp_site_stage.py ns --ns-table /path/to/domains_nameservers.csv --dry-run\n\n"
            "  # 只读批量核对建站表：zone/NS/DNS/邮箱转发/功能开关，不修改任何配置\n"
            "  python wp_site_stage.py cf-status --cf-config /path/to/cf_config.csv "
            "--cf-account account2 --table /path/to/table.csv\n\n"
            "  # 使用环境变量账号凭据，主账号未命中时回退查询配置中的其他账号\n"
            "  python wp_site_stage.py cf-status --table /path/to/table.csv "
            "--fallback-other-accounts --cf-config /path/to/cf_config.csv\n\n"
            "  # 只创建 CF zone 并写入 DNS，输出 NS 表（服务器由主表推导）\n"
            "  python wp_site_stage.py cf-zone-dns --cf-account account2 "
            "--table /path/to/table.csv --ns-table /path/to/domains_nameservers.csv\n\n"
            "  # 只等激活（不写 DNS、不建站），必要时触发 CF 激活检查\n"
            "  python wp_site_stage.py activation --cf-config /path/to/cf_config.csv "
            "--cf-account account2 --table /path/to/table.csv --trigger-check\n\n"
            "  # 补配 provision 默认参数：账号 CSV 与默认参数 JSON 可分开指定\n"
            "  python wp_site_stage.py cf-provision --cf-config /path/to/cf_config.csv "
            "--cf-defaults /path/to/defaults.json --table /path/to/table.csv\n\n"
            "  # 只在宝塔建站（服务器由主表推导）\n"
            "  python wp_site_stage.py bt --table /path/to/table.csv\n\n"
            "  # 上传建站批次并在目标宝塔服务器本机新建网站（不走 HTTP API）\n"
            "  python wp_site_stage.py bt-server --table /path/to/table.csv "
            "--dry-run\n"
            "  python wp_site_stage.py bt-server --table /path/to/table.csv\n"
            "  python wp_site_stage.py bt-server --table /path/to/table.csv --report\n\n"
            "  # 查看部署记录，或从历史结果 CSV 预览导入成功状态\n"
            "  python wp_site_stage.py ledger --table /path/to/table.csv\n"
            "  python wp_site_stage.py ledger --table /path/to/table.csv "
            "--import-result /path/to/result.csv --dry-run\n"
        ),
    )
    sub = parser.add_subparsers(dest="stage", required=True, metavar="STAGE")

    # ns
    ns = sub.add_parser(
        "ns",
        help="按 NS 表更新 API 域名商 nameservers；无 API 域名商标记为 manual",
        description=(
            "读取 domain,nameserver1,nameserver2 表（也兼容带额外列的结果 CSV），"
            "通过已配置的 API 域名商适配器读取/更新 NS，并区分注册商未接入、"
            "适配器未配置、当前账号未覆盖与只读等原因。"
            "未配置任何 API 域名商时全部域名标记 manual；"
            "结果 CSV 记录 registrar、ns_manual_reason，"
            "存在 manual 行时自动生成同目录的 <结果名>-manual-ns.csv 待办清单，"
            "并在汇总中输出后续 activation --trigger-check 与 cf-provision 命令。"
        ),
    )
    ns.add_argument("--ns-table", default=str(default_ns_table_path()), help="NS 表路径；默认桌面 domains_nameservers.csv。")
    ns.add_argument("--table", default="", help="可选统一建站主表（默认英文表头，兼容中文别名），用于按域名补充注册商提示以优先调用对应适配器，并写入 manual 原因与待办清单。")
    ns.add_argument("--table-config", default="", help="表头与域名商别名配置 JSON（columns/registrars）；未指定时读取部署默认参数 paths.table_config，再回退 deploy_configs/site_table.json（存在才加载）；仅在传入 --table 时使用。")
    _add_registrar_options(ns)
    ns.add_argument("--workers", type=int, default=5, help="并发数（1-20），默认 5。")
    ns.add_argument("--dry-run", action="store_true", help="只读取当前 NS 并预览，不提交修改。")
    ns.add_argument(
        "--allow-dnssec-risk",
        action="store_true",
        help="显式放行 DNSSEC 状态为 enabled/unknown 的域名继续更新 NS（不推荐，可能导致解析中断）。",
    )
    ns.add_argument("--offset", type=int, default=0, help="跳过 NS 表前 N 条记录；默认 0。")
    ns.add_argument("--limit", type=int, default=0, help="最多处理 N 条 NS 记录；0 为不限。")
    _add_ledger_options(ns, force_stage="ns")
    _add_output_options(ns)
    _add_logging_options(ns)
    ns.add_argument("--progress-interval", type=float, default=2.0, help="进度输出最小间隔（秒），默认 2.0。")
    ns.set_defaults(handler=_run_ns)

    # dnssec
    dnssec = sub.add_parser(
        "dnssec",
        help="检查或关闭 API 域名商 DNSSEC（当前仅 OpenProvider）；默认只读",
        description=(
            "读取 NS 表，通过 API 域名商实时读取 DNSSEC 状态。默认只读检查并输出结果 CSV；"
            "传入 --disable 才对状态为 enabled/unknown 的 OpenProvider 域名提交关闭并回读确认，"
            "原本已关闭的域名不发出写请求。关闭后请等待 DS 缓存过期"
            "（常见 24–48 小时）再更新 NS。未接入 DNSSEC API 的域名记为 manual。"
        ),
    )
    dnssec.add_argument("--ns-table", default=str(default_ns_table_path()), help="NS 表路径；默认桌面 domains_nameservers.csv。")
    dnssec.add_argument("--table", default="", help="可选统一建站主表（默认英文表头，兼容中文别名），用于按域名补充注册商提示以优先调用对应适配器。")
    dnssec.add_argument("--table-config", default="", help="表头与域名商别名配置 JSON（columns/registrars）；未指定时读取部署默认参数 paths.table_config，再回退 deploy_configs/site_table.json（存在才加载）；仅在传入 --table 时使用。")
    _add_registrar_options(dnssec)
    dnssec.add_argument("--workers", type=int, default=5, help="并发数（1-20），默认 5。")
    dnssec.add_argument(
        "--disable",
        action="store_true",
        help="显式关闭 DNSSEC：仅对状态 enabled/unknown 的域名写入并回读；默认只检查不修改。",
    )
    dnssec.add_argument("--offset", type=int, default=0, help="跳过 NS 表前 N 条记录；默认 0。")
    dnssec.add_argument("--limit", type=int, default=0, help="最多处理 N 条 NS 记录；0 为不限。")
    _add_output_options(dnssec)
    _add_logging_options(dnssec)
    dnssec.add_argument("--progress-interval", type=float, default=2.0, help="进度输出最小间隔（秒），默认 2.0。")
    dnssec.set_defaults(handler=_run_dnssec)

    # activation
    act = sub.add_parser(
        "activation",
        help="只检查/等待 CF zone 激活（不创建 zone、不写 DNS、不建站）",
        description=(
            "读取 CF 账号中的现有 zone 并轮询激活状态；表中不存在 zone 的域名记为错误。"
            "支持主表 CF账号 列逐行指定账号（空白行使用 --cf-account 默认账号）。"
            "不修改 DNS、SSL、邮箱或宝塔；--trigger-check 会调用 CF activation_check。"
        ),
    )
    _add_cf_identity_options(act)
    _add_table_options(act)
    act.add_argument("--workers", type=int, default=5, help="激活查询并发（1-20），默认 5。")
    act.add_argument("--cf-rate-interval", type=float, default=0.5, help="CF API 最小请求间隔（秒），默认 0.5。")
    act.add_argument("--retry-gap", type=float, default=30.0, help="轮询间隔（秒），默认 30。")
    act.add_argument("--max-retries", type=int, default=20, help="最大重试轮数，默认 20。")
    act.add_argument("--wait-basic", type=float, default=0.0, help="首轮检查前基础等待秒数，默认 0。")
    act.add_argument("--wait-log-interval", type=float, default=10.0, help="等待心跳输出间隔（秒），默认 10。")
    act_trigger = act.add_mutually_exclusive_group()
    act_trigger.add_argument("--trigger-check", dest="trigger_check", action="store_true", default=False, help="等待期间对 pending zone 触发一次激活检查。")
    act_trigger.add_argument("--no-trigger-check", dest="trigger_check", action="store_false", help="等待期间不触发 activation_check。")
    _add_ledger_options(act, force_stage="activation")
    _add_output_options(act)
    _add_logging_options(act)
    act.add_argument("--progress-interval", type=float, default=2.0, help="进度输出最小间隔（秒），默认 2.0。")
    act.set_defaults(handler=_run_activation)

    # cf-zone-dns
    zone = sub.add_parser(
        "cf-zone-dns",
        help="只执行 CF zone 创建/复用与 @/www DNS 记录，输出 NS 表",
        description=(
            "读取 CF 账号现有 zone，创建缺失 zone，幂等补齐 @、www 的 DNS 记录"
            "（默认不写泛解析 *，可用 --include-wildcard 显式开启）并写 NS 表；"
            "支持主表 CF账号 列逐行指定账号（空白行使用 --cf-account 默认账号）；"
            "不执行 NS 更新、provision 或激活等待。"
        ),
    )
    _add_cf_identity_options(zone)
    _add_table_options(zone)
    zone.add_argument("--server", default="", help="服务器配置（servers.csv/server_config.json）中的服务器筛选（名称或 IP）；省略时按主表每行服务器列自动分组，显式提供时只处理该服务器的行。")
    zone.add_argument("--server-config", default="", help="服务器配置文件（servers.csv 或旧版 server_config.json）路径；默认自动发现（优先 servers.csv）。")
    zone.add_argument(
        "--reverse-ip",
        default="",
        help=(
            "显式核对全表统一的入口 IP；必须与按主表解析出的各域名目标一致，"
            "存在多个反代目标时不适用（请用 reverse_server（反代服务器）列逐行指定）。"
        ),
    )
    zone.add_argument("--ns-table", default=str(default_ns_table_path()), help="NS 输出表路径；默认桌面 domains_nameservers.csv。")
    zone.add_argument("--record-type", type=_record_type, default="auto", help="DNS 记录类型 auto/A/AAAA；默认 auto。")
    zone_proxied = zone.add_mutually_exclusive_group()
    zone_proxied.add_argument("--proxied", dest="proxied", action="store_true", default=True, help="开启 Cloudflare 代理（默认开启）。")
    zone_proxied.add_argument("--no-proxied", dest="proxied", action="store_false", help="不开启 Cloudflare 代理（默认开启）。")
    zone.add_argument("--ttl", type=int, default=1, help="DNS TTL；1 表示 Auto，默认 1。")
    zone_wildcard = zone.add_mutually_exclusive_group()
    zone_wildcard.add_argument(
        "--include-wildcard",
        dest="include_wildcard",
        action="store_true",
        default=False,
        help="同时写入泛解析 *.域名 的 A/AAAA 记录（默认只写 @ 与 www）。",
    )
    zone_wildcard.add_argument(
        "--no-include-wildcard",
        dest="include_wildcard",
        action="store_false",
        help="不写入泛解析 *.域名 记录（覆盖默认参数中的开启配置）。",
    )
    zone.add_argument("--workers", type=int, default=5, help="CF zone/DNS 并发（1-20），默认 5。")
    zone.add_argument("--cf-rate-interval", type=float, default=0.5, help="CF API 最小请求间隔（秒），默认 0.5。")
    _add_ledger_options(zone, force_stage="cf")
    _add_output_options(zone)
    _add_logging_options(zone)
    zone.add_argument("--progress-interval", type=float, default=2.0, help="进度输出最小间隔（秒），默认 2.0。")
    zone.set_defaults(handler=_run_cf_zone_dns)

    # cf-provision
    prov = sub.add_parser(
        "cf-provision",
        help="只对 CF 账号中已存在的 zone 执行 provision（DNS/SSL/邮箱/安全/加速）",
        description=(
            "不创建 zone；表中在 CF 账号里不存在的域名记为错误。支持主表 CF账号 列"
            "逐行指定账号（空白行使用 --cf-account 默认账号）。执行 DNS 幂等补齐、"
            "SSL 模式、基础安全、免费加速与邮箱转发配置（邮箱转发可能延期到激活后）。"
        ),
    )
    _add_cf_identity_options(prov)
    _add_table_options(prov)
    prov.add_argument("--server", default="", help="服务器配置（servers.csv/server_config.json）中的服务器筛选（名称或 IP）；省略时按主表每行服务器列自动分组，显式提供时只处理该服务器的行。")
    prov.add_argument("--server-config", default="", help="服务器配置文件（servers.csv 或旧版 server_config.json）路径；默认自动发现（优先 servers.csv）。")
    prov.add_argument(
        "--reverse-ip",
        default="",
        help=(
            "显式核对全表统一的入口 IP；必须与按主表解析出的各域名目标一致，"
            "存在多个反代目标时不适用（请用 reverse_server（反代服务器）列逐行指定）。"
        ),
    )
    prov.add_argument("--record-type", type=_record_type, default="auto", help="DNS 记录类型 auto/A/AAAA；默认 auto。")
    prov_proxied = prov.add_mutually_exclusive_group()
    prov_proxied.add_argument("--proxied", dest="proxied", action="store_true", default=True, help="开启 Cloudflare 代理（默认开启）。")
    prov_proxied.add_argument("--no-proxied", dest="proxied", action="store_false", help="不开启 Cloudflare 代理（默认开启）。")
    prov.add_argument("--ttl", type=int, default=1, help="DNS TTL；1 表示 Auto，默认 1。")
    prov_wildcard = prov.add_mutually_exclusive_group()
    prov_wildcard.add_argument(
        "--include-wildcard",
        dest="include_wildcard",
        action="store_true",
        default=False,
        help="同时写入泛解析 *.域名 的 A/AAAA 记录（默认只写 @ 与 www）。",
    )
    prov_wildcard.add_argument(
        "--no-include-wildcard",
        dest="include_wildcard",
        action="store_false",
        help="不写入泛解析 *.域名 记录（覆盖默认参数中的开启配置）。",
    )
    prov.add_argument(
        "--cf-defaults",
        default="",
        help=(
            "Cloudflare 默认参数 JSON 路径（顶层 ssl_mode、security_mode、"
            "default_forward_email；其中 default_forward_email 仅在账号无注册邮箱时兜底），"
            "与账号配置独立；省略时若账号配置为 CSV/Excel 则读取同目录 cf_config.json，"
            "旧版 JSON 账号配置则读取自身。"
        ),
    )
    prov.add_argument("--ssl-mode", choices=("flexible", "full", "strict", "off"), default="", help="CF SSL 模式；默认读取 --cf-defaults 或同目录 cf_config.json 顶层 ssl_mode。")
    prov.add_argument("--forward-email", default="", help="整批显式指定域名邮箱转发目标；省略时按行所属 CF 账号解析：账号配置 forward_email 列 > 账号注册邮箱 cf_api_email > 旧全局 default_forward_email 兜底。")
    security_group = prov.add_mutually_exclusive_group()
    security_group.add_argument("--security", dest="security", action="store_true", default=None, help="开启基础安全设置。")
    security_group.add_argument("--no-security", dest="security", action="store_false", help="关闭基础安全设置。")
    optimize_group = prov.add_mutually_exclusive_group()
    optimize_group.add_argument("--optimize", dest="optimize", action="store_true", default=None, help="开启免费加速（默认开启）。")
    optimize_group.add_argument("--no-optimize", dest="optimize", action="store_false", help="关闭免费加速。")
    prov.add_argument("--workers", type=int, default=5, help="provision 并发（1-20），默认 5。")
    prov.add_argument("--cf-rate-interval", type=float, default=0.5, help="CF API 最小请求间隔（秒），默认 0.5。")
    _add_ledger_options(prov, force_stage="provision")
    _add_output_options(prov)
    _add_logging_options(prov)
    prov.add_argument("--progress-interval", type=float, default=2.0, help="进度输出最小间隔（秒），默认 2.0。")
    prov.set_defaults(handler=_run_cf_provision)

    # cf-status
    status = sub.add_parser(
        "cf-status",
        help="按建站表只读批量核对 CF zone、NS、DNS、邮箱转发与功能开关",
        description=(
            "读取统一建站主表（默认英文表头，兼容中文别名），对每个域名只读查询：Cloudflare zone 状态与分配 NS、"
            "公共 DNS 实际 NS、注册商账号当前 NS、DNS 记录、邮箱转发模式（catch-all / prefix-only）与托管前缀规则、"
            "目标验证、SSL/基础安全/免费加速等功能开关；终端默认逐域名打印检查明细并输出汇总，"
            "同时写结果 CSV（可用 --summary-only 只显示汇总，或用 --no-result-csv 不写文件）。"
            "不创建 zone、不修改 DNS/设置/邮箱，也不触发激活检查。"
            "账号优先级：主表 CF账号 列非空时按账号名解析并优先于 --cf-account；"
            "表列为空的行走默认账号——显式 --cf-account 从配置选择，未指定且存在完整环境变量凭据"
            "（CF_API_TOKEN，或 CF_API_EMAIL+CF_API_KEY，兼容 CLOUDFLARE_* 前缀）时使用环境变量账号，"
            "否则使用配置中的 account1。--fallback-other-accounts 在主账号未找到域名时"
            "回退查询配置中的其他账号，并在实际账号与表列不一致时给出警告。"
            "结果 CSV 的 result 为 ok/warn/error；仅读取错误与阶段错误使退出码为 1，"
            "警告项不改变退出码。"
        ),
    )
    status.add_argument(
        "--cf-config",
        default="",
        help=(
            "Cloudflare 账号配置路径（CSV/Excel，或含 accounts 的旧版 JSON）；"
            "用于解析主表 CF账号 列、--cf-account 默认账号、"
            "环境变量凭据模式下的回退账号。"
        ),
    )
    status.add_argument(
        "--cf-account",
        default="",
        help=(
            "Cloudflare 账号名、邮箱或序号，仅作为主表 CF账号 列为空的行使用的默认账号；"
            "指定后从配置文件选择并优先于环境变量凭据；省略且有完整环境变量凭据时使用环境变量账号，"
            "否则使用配置中的 account1。表内 CF账号 非空的行始终按表列账号执行。"
        ),
    )
    status.add_argument(
        "--fallback-other-accounts",
        action="store_true",
        help="主账号未找到域名时，依次回退查询配置文件中的其他 CF 账号（需要配置文件且存在其他账号）。",
    )
    status.add_argument(
        "--cf-defaults",
        default="",
        help=(
            "Cloudflare 默认参数 JSON 路径；用于读取 default_email_prefixes 作为主表未显式配置邮箱前缀时的期望值。"
            "省略时若账号配置为 CSV/Excel 则读取同目录 cf_config.json，旧版 JSON 账号配置则读取自身。"
        ),
    )
    _add_table_options(status)
    _add_registrar_options(status)
    status.add_argument(
        "--skip-public-ns",
        action="store_true",
        help="跳过公共 DNS（DoH）NS 查询；public_ns_status 记 skipped:disabled。",
    )
    status.add_argument(
        "--skip-registrar-ns",
        action="store_true",
        help="跳过注册商 API 当前 NS 查询；registrar_ns_status 记 skipped:disabled。",
    )
    status.add_argument("--workers", type=int, default=5, help="单账号内域名检查并发（1-20），默认 5。")
    status.add_argument("--cf-rate-interval", type=float, default=0.5, help="CF API 最小请求间隔（秒），默认 0.5。")
    status.add_argument(
        "--summary-only",
        action="store_true",
        help="终端只输出最终汇总，不逐域名打印检查明细（结果 CSV 不受影响）。",
    )
    _add_output_options(status)
    _add_logging_options(status)
    status.add_argument("--progress-interval", type=float, default=2.0, help="进度输出最小间隔（秒），默认 2.0。")
    status.set_defaults(handler=_run_cf_status)

    # cf-remove-moved
    moved = sub.add_parser(
        "cf-remove-moved",
        help="预览或删除 CF 账号中状态为 moved 的 zone，释放 zone 名额",
        description=(
            "读取指定 Cloudflare 账号（必须显式指定单个 --cf-account）的 zone 列表，"
            "筛选 status=moved 的域名。默认只预览并写结果 CSV，不发送删除请求；"
            "传入 --execute 才实际调用删除接口。删除前逐个回读确认仍为 moved，"
            "状态已变化的 zone 会跳过；只处理 moved，不触碰 active/pending 等其它状态。"
        ),
    )
    moved.add_argument("--cf-config", default="", help="Cloudflare 账号配置路径（CSV/Excel，或含 accounts 的旧版 JSON）。")
    moved.add_argument(
        "--cf-account",
        required=True,
        help="Cloudflare 账号名、邮箱或序号；删除操作必须显式指定单个账号。",
    )
    moved.add_argument(
        "--execute",
        action="store_true",
        help="实际删除 moved zone；默认只预览并写结果 CSV，不发送删除请求。",
    )
    moved.add_argument("--offset", type=int, default=0, help="跳过前 N 个 moved zone（按域名排序）；默认 0。")
    moved.add_argument("--limit", type=int, default=0, help="最多处理 N 个 moved zone；0 为不限。")
    moved.add_argument("--workers", type=int, default=5, help="删除并发（1-20），默认 5。")
    moved.add_argument("--cf-rate-interval", type=float, default=0.5, help="CF API 最小请求间隔（秒），默认 0.5。")
    _add_output_options(moved)
    _add_logging_options(moved)
    moved.add_argument("--progress-interval", type=float, default=2.0, help="进度输出最小间隔（秒），默认 2.0。")
    moved.set_defaults(handler=_run_cf_remove_moved)

    # bt
    bt_parser = sub.add_parser(
        "bt",
        help="只在宝塔创建站点并写入 WordPress 伪静态",
        description="读取域名表与服务器配置（servers.csv/server_config.json），按主表服务器列分组，在各服务器宝塔面板批量创建空站点；已存在站点跳过，不写 CF/nginx。",
    )
    bt_parser.add_argument("--server", default="", help="服务器配置（servers.csv/server_config.json）中的服务器筛选（名称或 IP）；省略时按主表每行服务器列自动分组，显式提供时只处理该服务器的行。")
    bt_parser.add_argument("--server-config", default="", help="服务器配置文件（servers.csv 或旧版 server_config.json）路径；默认自动发现（优先 servers.csv）。")
    _add_table_options(bt_parser)
    bt_parser.add_argument("--team-json", default="", help="人员到目录名映射 JSON；默认自动发现。")
    bt_parser.add_argument("--sites-home", default="/www/wwwroot", help="宝塔站点总目录；默认 /www/wwwroot。")
    bt_parser.add_argument("--workers", type=int, default=5, help="宝塔建站并发（1-20），默认 5。")
    bt_parser.add_argument("--bt-interval", type=float, default=0.5, help="宝塔 API 最小调用间隔（秒），默认 0.5。")
    bt_parser.add_argument(
        "--php-version",
        type=_php_version,
        default=DEFAULT_PHP_VERSION,
        metavar="VERSION",
        help=(
            f"宝塔建站使用的 PHP 版本（如 8.5 或 85），默认 {format_php_version(DEFAULT_PHP_VERSION)}；"
            "可在 deploy_defaults.json 的 deploy.php_version 配置；"
            "服务器未安装该版本时自动回退到已安装的最高 PHP 版本。"
        ),
    )
    _add_ledger_options(bt_parser, force_stage="bt")
    _add_output_options(bt_parser)
    _add_logging_options(bt_parser)
    bt_parser.add_argument("--progress-interval", type=float, default=2.0, help="进度输出最小间隔（秒），默认 2.0。")
    bt_parser.set_defaults(handler=_run_bt)

    # bt-server
    bt_server_parser = sub.add_parser(
        "bt-server",
        help="上传建站批次并在目标宝塔服务器本机新建网站（btpython，不走 HTTP API）",
        description=(
            "读取统一建站主表，按主表服务器列分组，为每台服务器生成宝塔五列批量文件并上传，"
            "通过 /usr/bin/btpython 执行 create_baota_sites.py --new-site 新建站点；"
            "主域与 www 别名，不要求站点文件已部署，创建后写入 WordPress 伪静态并保留已有 "
            ".user.ini 条目，不创建 FTP/数据库，不修改 SSL/DNS。--dry-run 做远端只读预检，"
            "--report 做远端只读对账；默认上传当前仓库服务端脚本到稳定运行目录以支持续跑。"
        ),
    )
    bt_server_parser.add_argument("--server", default="", help="服务器配置（servers.csv/server_config.json）中的服务器筛选（名称或 IP）；省略时按主表每行服务器列自动分组，显式提供时只处理该服务器的行。")
    bt_server_parser.add_argument("--server-config", default="", help="服务器配置文件（servers.csv 或旧版 server_config.json）路径；默认自动发现（优先 servers.csv）。")
    _add_table_options(bt_server_parser)
    bt_server_parser.add_argument("--team-json", default="", help="人员到目录名映射 JSON；默认自动发现。")
    bt_server_parser.add_argument("--sites-home", default="/www/wwwroot", help="宝塔站点总目录；默认 /www/wwwroot。")
    bt_server_parser.add_argument(
        "--php-version",
        type=_php_version,
        default=DEFAULT_PHP_VERSION,
        metavar="VERSION",
        help=(
            f"期望的 PHP 版本（如 8.5 或 85），默认 {format_php_version(DEFAULT_PHP_VERSION)}；"
            "服务器未安装时回退到已安装的最高版本。"
        ),
    )
    bt_server_parser.add_argument(
        "--only",
        default="",
        help="只处理指定主域，逗号分隔；用于单站冒烟或定向补建。",
    )
    bt_server_mode = bt_server_parser.add_mutually_exclusive_group()
    bt_server_mode.add_argument(
        "--dry-run",
        action="store_true",
        help="本地校验并执行远端只读预检，不创建或修改站点与状态，不写本地结果 CSV。",
    )
    bt_server_mode.add_argument(
        "--report",
        action="store_true",
        help="只读对账远端面板站点、vhost、域名绑定、伪静态与状态标记，并写本地结果 CSV。",
    )
    bt_server_parser.add_argument(
        "--remote-run-dir",
        default="",
        help=(
            "远端批次运行目录；默认按主表路径派生稳定目录 /www/bt_server/<表名>-<短哈希>，"
            "重跑同一张表时复用状态与结果。"
        ),
    )
    bt_server_parser.add_argument(
        "--remote-script",
        default="",
        help="使用服务器上已安装且支持 --new-site 的服务端脚本路径；默认上传当前仓库脚本。",
    )
    bt_server_parser.add_argument(
        "--remote-timeout",
        type=float,
        default=3600.0,
        help="远端执行超时秒数，默认 3600；超时会终止本地 SSH 并返回失败。",
    )
    _add_output_options(bt_server_parser)
    _add_logging_options(bt_server_parser)
    bt_server_parser.set_defaults(handler=_run_bt_server)

    # routes
    routes_parser = sub.add_parser(
        "routes",
        help="只生成并推送反代 routes.map，reload 反代 nginx",
        description=(
            "根据域名表与 reverse_server（反代服务器）列解析各行的入口目标：基础方案（反代=后端自身）"
            "不生成路由；每个独立反代生成只含其域名的 routes.map 并上传合并、reload nginx。"
        ),
    )
    routes_parser.add_argument("--server", default="", help="服务器配置（servers.csv/server_config.json）中的服务器筛选（名称或 IP）；省略时按主表每行服务器列自动分组，显式提供时只处理该服务器的行。")
    routes_parser.add_argument("--server-config", default="", help="服务器配置文件（servers.csv 或旧版 server_config.json）路径；默认自动发现（优先 servers.csv）。")
    _add_table_options(routes_parser)
    routes_parser.add_argument(
        "--routes-map",
        default=str(default_routes_map_path()),
        help=(
            "本地 routes.map 路径；默认桌面 routes.map.conf。"
            "单反代目标沿用该路径；多个独立反代目标在同目录派生"
            "<基名>.<反代IP>.conf。"
        ),
    )
    routes_parser.add_argument("--scheme", type=_scheme, default="auto", help="routes.map 协议：auto/http/https/none；默认 auto。")
    routes_parser.add_argument("--reverse-mode", choices=("base", "tenants"), default="tenants", help="反代模式；默认 tenants。")
    routes_parser.add_argument(
        "--admin-id",
        default=os.environ.get("SERVER_ADMIN_ID", ""),
        help="tenants 模式管理员 ID；默认读 SERVER_ADMIN_ID。",
    )
    routes_parser.add_argument("--reverse-nginx-conf-dir", default="", help="反代 nginx 配置前缀；默认取 vps 配置。")
    _add_ledger_options(routes_parser, force_stage="routes")
    _add_output_options(routes_parser)
    _add_logging_options(routes_parser)
    routes_parser.add_argument("--progress-interval", type=float, default=2.0, help="进度输出最小间隔（秒），默认 2.0。")
    routes_parser.set_defaults(handler=_run_routes)

    # nginx
    nginx_parser = sub.add_parser(
        "nginx",
        help="只上传站点表并维护目标机 nginx vhost",
        description="按主表服务器列分组上传兼容站点表到各目标服务器，执行现有远端 vhost 维护脚本并 reload nginx。",
    )
    nginx_parser.add_argument("--server", default="", help="服务器配置（servers.csv/server_config.json）中的服务器筛选（名称或 IP）；省略时按主表每行服务器列自动分组，显式提供时只处理该服务器的行。")
    nginx_parser.add_argument("--server-config", default="", help="服务器配置文件（servers.csv 或旧版 server_config.json）路径；默认自动发现（优先 servers.csv）。")
    _add_table_options(nginx_parser)
    nginx_parser.add_argument("--remote-site-table", default="/www/site_table.conf", help="远端站点表路径；默认 /www/site_table.conf。")
    nginx_parser.add_argument("--force-nginx", action="store_true", help="reload 前先 pkill -9 nginx 再启动。")
    _add_ledger_options(nginx_parser, force_stage="nginx")
    _add_output_options(nginx_parser)
    _add_logging_options(nginx_parser)
    nginx_parser.add_argument("--progress-interval", type=float, default=2.0, help="进度输出最小间隔（秒），默认 2.0。")
    nginx_parser.set_defaults(handler=_run_nginx)

    # ledger
    ledger_parser = sub.add_parser(
        "ledger",
        help="查看部署记录进度，或从历史结果 CSV 导入成功记录",
        description=(
            "不带 --import-result 时只读显示部署记录各阶段覆盖数量及细分进度"
            "（zone、DNS 记录、NS、provision、SSL、安全/加速、邮箱、宝塔、激活）；"
            "带 --import-result 时读取历史结果 CSV，把当前主表域名中仍满足"
            "参数指纹的成功阶段写入部署记录。导入前基于当前服务器、CF 账号、"
            "反代目标和 provision 生效参数计算指纹；默认写回，--dry-run 仅预览。"
            "加 --details 可逐域名列出缺失阶段、DNS 来源与各阶段状态，便于审计和续接。"
        ),
    )
    ledger_parser.add_argument(
        "--table", required=True, help="统一建站主表路径（CSV/TSV，默认英文表头并兼容中文别名，显式必填）。"
    )
    ledger_parser.add_argument(
        "--table-config",
        default="",
        help=(
            "表头与域名商别名配置 JSON（columns/registrars）；未指定时读取部署默认参数 "
            "paths.table_config，再回退 deploy_configs/site_table.json（存在才加载）。"
        ),
    )
    ledger_parser.add_argument(
        "--deploy-ledger",
        "--ledger",
        "-L",
        dest="ledger",
        default="",
        metavar="PATH",
        help="部署记录 JSON 路径；默认桌面 deploy_results/<主表名>.deploy-ledger.json。",
    )
    ledger_parser.add_argument(
        "--import-result",
        action="append",
        default=[],
        metavar="CSV",
        help=(
            "历史结果 CSV 路径，可重复传入；按传入顺序导入，支持旧版 result.csv、"
            "final-*-summary.csv、zone-dns-result.csv、provision-*.csv 等含 domain 列的结果文件。"
        ),
    )
    ledger_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只预览导入结果与阶段计数，不写入部署记录。",
    )
    ledger_parser.add_argument(
        "--details",
        action="store_true",
        help="逐域名输出细分阶段缺失项、DNS 来源、邮箱与激活状态，便于审计和续接。",
    )
    _add_cf_identity_options(ledger_parser)
    ledger_parser.add_argument(
        "--cf-defaults",
        default="",
        help="Cloudflare 默认参数 JSON 路径；省略时若账号配置为 CSV/Excel 则读取同目录 cf_config.json。",
    )
    ledger_parser.add_argument("--server", default="", help="服务器配置（servers.csv/server_config.json）中的服务器名；可省略，由主表服务器列推导；ledger 导入仍要求单服务器主表。")
    ledger_parser.add_argument("--server-config", default="", help="服务器配置文件（servers.csv 或旧版 server_config.json）路径；默认自动发现（优先 servers.csv）。")
    ledger_parser.add_argument("--record-type", type=_record_type, default="auto", help="DNS 记录类型 auto/A/AAAA；默认 auto。")
    ledger_proxied = ledger_parser.add_mutually_exclusive_group()
    ledger_proxied.add_argument("--proxied", dest="proxied", action="store_true", default=True, help="DNS 记录开启 Cloudflare 代理。")
    ledger_proxied.add_argument("--no-proxied", dest="proxied", action="store_false", help="DNS 记录未开启 Cloudflare 代理。")
    ledger_parser.add_argument("--ttl", type=int, default=1, help="DNS TTL；默认 1。")
    ledger_wildcard = ledger_parser.add_mutually_exclusive_group()
    ledger_wildcard.add_argument("--include-wildcard", dest="include_wildcard", action="store_true", default=False, help="当前期望包含泛解析 * 记录。")
    ledger_wildcard.add_argument("--no-include-wildcard", dest="include_wildcard", action="store_false", help="当前期望不包含泛解析 * 记录。")
    ledger_parser.add_argument("--ssl-mode", choices=("flexible", "full", "strict", "off"), default="", help="CF SSL 模式；默认读取默认参数 JSON。")
    ledger_parser.add_argument("--forward-email", default="", help="域名邮箱转发目标；默认读取默认参数 JSON。")
    security_group = ledger_parser.add_mutually_exclusive_group()
    security_group.add_argument("--security", dest="security", action="store_true", default=None, help="开启基础安全设置。")
    security_group.add_argument("--no-security", dest="security", action="store_false", help="关闭基础安全设置。")
    optimize_group = ledger_parser.add_mutually_exclusive_group()
    optimize_group.add_argument("--optimize", dest="optimize", action="store_true", default=None, help="开启免费加速。")
    optimize_group.add_argument("--no-optimize", dest="optimize", action="store_false", help="关闭免费加速。")
    ledger_parser.add_argument("--team-json", default="", help="人员到目录名映射 JSON；默认自动发现。")
    ledger_parser.add_argument("--sites-home", default="/www/wwwroot", help="宝塔站点总目录；默认 /www/wwwroot。")
    _add_logging_options(ledger_parser)
    ledger_parser.set_defaults(handler=_run_ledger)

    defaults.add_defaults_arguments(parser)
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for subparser in action.choices.values():
                defaults.add_defaults_arguments(subparser)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    try:
        parser = build_parser()
        args, profile = defaults.parse_args_with_defaults(
            parser, argv, program="wp_site_stage"
        )
    except ConfigError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return EXIT_FAILED
    logger = setup_logging(
        verbose=bool(getattr(args, "verbose", False)),
        quiet=bool(getattr(args, "quiet", False)),
        log_file=str(getattr(args, "log_file", "") or ""),
    )
    if profile.loaded:
        logger.info("部署默认参数：%s", defaults.defaults_log_target(profile))
    defaults.log_profile_warnings(profile, logger)
    try:
        return int(args.handler(args, logger))
    except DeployError as exc:
        logger.error("%s", exc)
        return EXIT_FAILED
    except KeyboardInterrupt:
        logger.warning("用户中断")
        return EXIT_INTERRUPTED
    except Exception:
        logger.exception("阶段执行失败")
        return EXIT_FAILED


if __name__ == "__main__":
    raise SystemExit(main())
