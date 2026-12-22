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
import tempfile
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from . import config, report, tables
from .errors import ConfigError, DeployError, PreflightError, StageError
from .exit_codes import EXIT_ACTIVATION_TIMEOUT, EXIT_FAILED, EXIT_INTERRUPTED
from .logging_utils import StageLogger, setup_logging
from .models import DomainRow, ReverseTarget, ServerInfo, ZoneState
from .paths import (
    default_ns_table_path,
    default_routes_map_path,
    run_stamp,
)
from .registrars import engine as registrar_engine
from .registrars.base import RegistrarConfigError, RegistrarProvider
from .registrars.options import (
    parse_registrar_account_args,
    parse_registrar_config_args,
    specs_from_options,
)
from .registrars.registry import build_providers, close_providers
from .stages import activation, bt, cf_status, cloudflare, nginx, routes


# ---------------------------------------------------------------- 通用参数
def _add_logging_options(parser: argparse.ArgumentParser) -> None:
    verbosity = parser.add_mutually_exclusive_group()
    verbosity.add_argument("--verbose", action="store_true", help="输出 DEBUG 详细日志。")
    verbosity.add_argument("--quiet", action="store_true", help="只输出警告与错误。")
    parser.add_argument("--log-file", default="", help="同时写 UTF-8 DEBUG 日志文件。")


def _add_output_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--result-csv", default="", help="结果 CSV 路径；默认按阶段名与输入表名生成。")
    parser.add_argument("--no-result-csv", action="store_true", help="不写结果 CSV。")


def _add_table_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--table",
        required=True,
        help=(
            "统一中文建站主表路径（CSV/TSV，显式必填）；"
            "旧格式建站表会被拒绝。"
        ),
    )
    parser.add_argument(
        "--table-config",
        default="",
        help="可选建站表别名配置 JSON；默认查找 deploy_configs/site_table.json。",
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
            "主表 CF账号 列非空的行按表列账号执行，本参数仅作为表列为空的行的默认账号。"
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
    raw = config.load_json(
        config.resolve_server_config_path(getattr(args, "server_config", "")),
        label="服务器配置文件",
    )
    server = config.resolve_site_server(
        rows, raw, getattr(args, "server", "")
    )
    vps = config.find_vps_for_ip(raw, server.reverse_ip)
    return server, vps


def _resolve_reverse_plan(
    args: argparse.Namespace,
    rows: Sequence[DomainRow],
) -> tuple[ServerInfo, list[ReverseTarget]]:
    """解析后端服务器与逐行反代目标，并校验 --reverse-ip 与记录类型。"""
    raw = config.load_json(
        config.resolve_server_config_path(getattr(args, "server_config", "")),
        label="服务器配置文件",
    )
    server = config.resolve_site_server(rows, raw, getattr(args, "server", ""))
    targets = config.resolve_reverse_targets(rows, server, raw)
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
                "由主表「反代服务器」列逐行决定"
            )
        if target_ips and explicit_ip != target_ips[0]:
            raise ConfigError(
                f"--reverse-ip {explicit} 与主表反代目标 {target_ips[0]} 不一致"
            )
    config.validate_reverse_record_types(
        targets, getattr(args, "record_type", "auto") or "auto"
    )
    return server, targets


def _resolve_reverse_ip(
    args: argparse.Namespace,
    rows: Sequence[DomainRow],
) -> str:
    _server, targets = _resolve_reverse_plan(args, rows)
    ips = [target.ip for target in targets]
    if len(ips) != 1:
        raise ConfigError(
            "主表存在多个反代目标（"
            + "、".join(ips)
            + "）；请使用「反代服务器」列逐行指定并按目标拆表处理"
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
        source = Path(source).expanduser()
        result_csv = source.with_name(
            f"stage_{stage}-{source.stem}-{run_stamp()}.csv"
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
    configs = parse_registrar_config_args(args.registrar_config)
    accounts = parse_registrar_account_args(args.registrar_account)
    if args.spaceship_config:
        configs.setdefault(
            "spaceship",
            config.resolve_spaceship_config_path(args.spaceship_config),
        )
    if args.ss_account:
        accounts.setdefault("spaceship", args.ss_account)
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
        if row.user and not state.user:
            state.user = row.user
    logger.info(
        "已从主表补充注册商提示与人员信息：%s（匹配 %d/%d）",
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

    providers = _build_stage_registrar_providers(args, stage_log)
    if not providers:
        stage_log.warning(
            "未发现可用的 API 域名商配置，全部域名将标记为 manual；"
            "请按 NS 表到注册商控制台修改"
        )
    try:
        registrar_engine.update_nameservers(
            providers=providers,
            states=states,
            workers=args.workers,
            progress_interval=args.progress_interval,
            dry_run=bool(args.dry_run),
            allow_dnssec_risk=bool(args.allow_dnssec_risk),
            logger=stage_log,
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
    missing = [state for state in states if not state.zone_id]
    for state in missing:
        state.activation = "missing-zone"
        state.add_error("activation: zone not found in Cloudflare account")
    if missing:
        stage_log.warning(
            "%d 个域名在 CF 账号 %s 中不存在 zone，无法检查激活：%s",
            len(missing),
            args.cf_account,
            "、".join(state.domain for state in missing[:10]),
        )

    activation_timeout = False
    if any(state.zone_id for state in states):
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


def _cf_config_from_args(
    args: argparse.Namespace,
) -> cloudflare.CloudflareConfig:
    cf_path = config.resolve_cf_config_path(args.cf_config or None)
    defaults_path = config.resolve_cf_defaults_path(
        getattr(args, "cf_defaults", "") or None,
        accounts_path=cf_path,
    )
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
        forward_email=getattr(args, "forward_email", ""),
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
    _server, targets = _resolve_reverse_plan(args, rows)
    stage_log.info("反代目标：%s", config.format_reverse_targets(targets))
    reverse_ips = {row.domain: row.reverse_ip for row in rows}
    cf_config = _cf_config_from_args(args)
    stop_event = threading.Event()
    try:
        context = cloudflare.prepare(
            rows, cf_config, stop_event, StageLogger(logger, "CF")
        )
    except Exception as exc:
        raise StageError(f"Cloudflare 准备失败：{exc}") from exc
    states = context.states
    try:
        cloudflare.apply(
            context,
            reverse_ips=reverse_ips,
            config=cf_config,
            logger=stage_log,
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


def _run_cf_provision(args: argparse.Namespace, logger: logging.Logger) -> int:
    started = time.monotonic()
    _validate_common_numbers(args)
    if args.cf_rate_interval < 0:
        raise ConfigError("--cf-rate-interval 不能为负数。")
    if args.ttl < 1:
        raise ConfigError("--ttl 必须大于等于 1。")
    stage_log = _logger_for(logger, "PROVISION")
    rows = _load_rows(args, stage_log)
    _server, targets = _resolve_reverse_plan(args, rows)
    stage_log.info("反代目标：%s", config.format_reverse_targets(targets))
    reverse_ips = {row.domain: row.reverse_ip for row in rows}
    cf_config = _cf_config_from_args(args)
    missing_settings = cloudflare.missing_provision_settings(cf_config)
    if missing_settings:
        stage_log.warning(
            "以下 CF provision 配置为空，相关步骤将跳过：%s。"
            "可使用 --cf-defaults 指定默认参数 JSON，或在账号 CSV/Excel "
            "同目录放置 cf_config.json，也可传入对应命令行参数。",
            "、".join(missing_settings),
        )
    stop_event = threading.Event()
    try:
        context = cloudflare.prepare(
            rows, cf_config, stop_event, StageLogger(logger, "CF")
        )
    except Exception as exc:
        raise StageError(f"Cloudflare 准备失败：{exc}") from exc
    states = context.states
    missing = [state for state in states if not state.zone_id]
    for state in missing:
        state.zone_action = "missing"
        state.add_error(
            "provision: zone not found in Cloudflare account；请先运行 cf-zone-dns 阶段"
        )
    if missing:
        stage_log.warning(
            "%d 个域名在 CF 账号 %s 中不存在 zone，已跳过 provision：%s",
            len(missing),
            args.cf_account,
            "、".join(state.domain for state in missing[:10]),
        )
    try:
        cloudflare.provision_with_updater(
            updater=context.updater,
            states=states,
            config=cf_config,
            reverse_ips=reverse_ips,
            logger=stage_log,
            updaters=context.updaters,
        )
    except Exception as exc:
        raise StageError(f"Cloudflare provision 阶段失败：{exc}") from exc
    return _finish_stage(
        stage="cf-provision",
        states=states,
        args=args,
        source=Path(args.table),
        logger=logger,
        started=started,
    )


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
    stage_log.info(
        "默认账号=%s，来源=%s；主查询账号=%s；回退候选=%s；配置=%s；"
        "zone 并发=%d，请求间隔=%.2fs，公共NS=%s，注册商NS=%s",
        default_name,
        plan.source,
        "、".join(f"{name}={count}" for name, count in account_counts.items()),
        fallback_names,
        plan.config_path or "(无)",
        args.workers,
        args.cf_rate_interval,
        "跳过" if args.skip_public_ns else "DoH 查询",
        "跳过" if args.skip_registrar_ns else "按已配置适配器查询",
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
        table_path = Path(args.table).expanduser()
        result_csv = table_path.with_name(
            f"stage_cf-status-{table_path.stem}-{run_stamp()}.csv"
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
    rows = _load_rows(args, stage_log)
    server, _ = _load_server_context(args, rows)
    team_mapping = _load_team_mapping(args)
    states = [
        ZoneState(domain=row.domain, user=row.user, cf_account=row.cf_account)
        for row in rows
    ]
    bt_config = bt.BtConfig(
        server=server,
        sites_home=args.sites_home,
        workers=args.workers,
        interval=args.bt_interval,
        progress_interval=args.progress_interval,
        team_mapping=team_mapping,
    )
    try:
        client = bt.make_client(bt_config)
        check_connection = getattr(client, "check_connection", None)
        if callable(check_connection):
            check_connection()
    except Exception as exc:
        raise PreflightError(
            f"宝塔预检失败（{server.name}）：{exc}"
        ) from exc
    bt.create_sites(client=client, states=states, config=bt_config, logger=stage_log)
    return _finish_stage(
        stage="bt",
        states=states,
        args=args,
        source=Path(args.table),
        logger=logger,
        started=started,
    )


def _run_routes(args: argparse.Namespace, logger: logging.Logger) -> int:
    started = time.monotonic()
    _validate_common_numbers(args)
    stage_log = _logger_for(logger, "ROUTES")
    rows = _load_rows(args, stage_log)
    server, targets = _resolve_reverse_plan(args, rows)
    stage_log.info(
        "服务器=%s，反代目标：%s",
        server.name,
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
    local_maps = routes.write_local_maps(
        targets=targets,
        config=routes_config,
        logger=stage_log,
    )
    if local_maps:
        routes.push_maps(
            local_maps=local_maps,
            config=routes_config,
            logger=stage_log,
        )
    else:
        stage_log.info("全部域名为基础方案，无需生成或上传 routes.map")
    states = [
        ZoneState(domain=row.domain, user=row.user, cf_account=row.cf_account)
        for row in rows
    ]
    return _finish_stage(
        stage="routes",
        states=states,
        args=args,
        source=Path(args.table),
        logger=logger,
        started=started,
    )


def _run_nginx(args: argparse.Namespace, logger: logging.Logger) -> int:
    started = time.monotonic()
    _validate_common_numbers(args)
    stage_log = _logger_for(logger, "NGINX")
    rows = _load_rows(args, stage_log)
    server, _ = _load_server_context(args, rows)
    nginx_config = nginx.NginxConfig(
        server=server,
        remote_site_table=args.remote_site_table,
        force=bool(args.force_nginx),
    )
    with tempfile.TemporaryDirectory(prefix="wp_stage_nginx_") as temp_dir:
        site_table = tables.write_legacy_site_table(
            Path(temp_dir) / "site_table.conf", rows
        )
        nginx.update_nginx_vhosts(
            local_table=site_table,
            config=nginx_config,
            logger=stage_log,
        )
    states = [
        ZoneState(domain=row.domain, user=row.user, cf_account=row.cf_account)
        for row in rows
    ]
    return _finish_stage(
        stage="nginx",
        states=states,
        args=args,
        source=Path(args.table),
        logger=logger,
        started=started,
    )


# ---------------------------------------------------------------- 参数解析
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wp_site_stage",
        description=(
            "批量建站独立阶段执行器：按需单独运行 DNSSEC 检查/关闭、NS 更新、"
            "CF 只读状态检查、CF zone/DNS、CF moved zone 清理、CF provision、"
            "宝塔建站、routes.map、目标机 nginx 与激活等待。"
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
            "  python wp_site_stage.py bt --table /path/to/table.csv\n"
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
    ns.add_argument("--table", default="", help="可选统一中文主表，用于按域名补充注册商提示以优先调用对应适配器，并写入 manual 原因与待办清单。")
    ns.add_argument("--table-config", default="", help="可选建站表别名配置 JSON；仅在传入 --table 时使用。")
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
    dnssec.add_argument("--table", default="", help="可选统一中文主表，用于按域名补充注册商提示以优先调用对应适配器。")
    dnssec.add_argument("--table-config", default="", help="可选建站表别名配置 JSON；仅在传入 --table 时使用。")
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
    act.add_argument("--trigger-check", action="store_true", help="等待期间对 pending zone 触发一次激活检查。")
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
    zone.add_argument("--server", default="", help="server_config.json 中的服务器名；可省略，由主表服务器列推导，显式提供时必须与主表一致。")
    zone.add_argument("--server-config", default="", help="server_config.json 路径；默认自动发现。")
    zone.add_argument(
        "--reverse-ip",
        default="",
        help=(
            "显式核对全表统一的入口 IP；必须与按主表解析出的各域名目标一致，"
            "存在多个反代目标时不适用（请用「反代服务器」列逐行指定）。"
        ),
    )
    zone.add_argument("--ns-table", default=str(default_ns_table_path()), help="NS 输出表路径；默认桌面 domains_nameservers.csv。")
    zone.add_argument("--record-type", type=_record_type, default="auto", help="DNS 记录类型 auto/A/AAAA；默认 auto。")
    zone.add_argument("--no-proxied", dest="proxied", action="store_false", default=True, help="不开启 Cloudflare 代理（默认开启）。")
    zone.add_argument("--ttl", type=int, default=1, help="DNS TTL；1 表示 Auto，默认 1。")
    zone.add_argument(
        "--include-wildcard",
        action="store_true",
        default=False,
        help="同时写入泛解析 *.域名 的 A/AAAA 记录（默认只写 @ 与 www）。",
    )
    zone.add_argument("--workers", type=int, default=5, help="CF zone/DNS 并发（1-20），默认 5。")
    zone.add_argument("--cf-rate-interval", type=float, default=0.5, help="CF API 最小请求间隔（秒），默认 0.5。")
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
    prov.add_argument("--server", default="", help="server_config.json 中的服务器名；可省略，由主表服务器列推导，显式提供时必须与主表一致。")
    prov.add_argument("--server-config", default="", help="server_config.json 路径；默认自动发现。")
    prov.add_argument(
        "--reverse-ip",
        default="",
        help=(
            "显式核对全表统一的入口 IP；必须与按主表解析出的各域名目标一致，"
            "存在多个反代目标时不适用（请用「反代服务器」列逐行指定）。"
        ),
    )
    prov.add_argument("--record-type", type=_record_type, default="auto", help="DNS 记录类型 auto/A/AAAA；默认 auto。")
    prov.add_argument("--no-proxied", dest="proxied", action="store_false", default=True, help="不开启 Cloudflare 代理（默认开启）。")
    prov.add_argument("--ttl", type=int, default=1, help="DNS TTL；1 表示 Auto，默认 1。")
    prov.add_argument(
        "--include-wildcard",
        action="store_true",
        default=False,
        help="同时写入泛解析 *.域名 的 A/AAAA 记录（默认只写 @ 与 www）。",
    )
    prov.add_argument(
        "--cf-defaults",
        default="",
        help=(
            "Cloudflare 默认参数 JSON 路径（顶层 ssl_mode、security_mode、"
            "default_forward_email），与账号配置独立；省略时若账号配置为 "
            "CSV/Excel 则读取同目录 cf_config.json，旧版 JSON 账号配置则读取自身。"
        ),
    )
    prov.add_argument("--ssl-mode", choices=("flexible", "full", "strict", "off"), default="", help="CF SSL 模式；默认读取 --cf-defaults 或同目录 cf_config.json 顶层 ssl_mode。")
    prov.add_argument("--forward-email", default="", help="域名邮箱转发目标；默认读取 --cf-defaults 或同目录 cf_config.json 顶层 default_forward_email。")
    security_group = prov.add_mutually_exclusive_group()
    security_group.add_argument("--security", dest="security", action="store_true", default=None, help="开启基础安全设置。")
    security_group.add_argument("--no-security", dest="security", action="store_false", help="关闭基础安全设置。")
    optimize_group = prov.add_mutually_exclusive_group()
    optimize_group.add_argument("--optimize", dest="optimize", action="store_true", default=None, help="开启免费加速（默认开启）。")
    optimize_group.add_argument("--no-optimize", dest="optimize", action="store_false", help="关闭免费加速。")
    prov.add_argument("--workers", type=int, default=5, help="provision 并发（1-20），默认 5。")
    prov.add_argument("--cf-rate-interval", type=float, default=0.5, help="CF API 最小请求间隔（秒），默认 0.5。")
    _add_output_options(prov)
    _add_logging_options(prov)
    prov.add_argument("--progress-interval", type=float, default=2.0, help="进度输出最小间隔（秒），默认 2.0。")
    prov.set_defaults(handler=_run_cf_provision)

    # cf-status
    status = sub.add_parser(
        "cf-status",
        help="按建站表只读批量核对 CF zone、NS、DNS、邮箱转发与功能开关",
        description=(
            "读取统一中文建站主表，对每个域名只读查询：Cloudflare zone 状态与分配 NS、"
            "公共 DNS 实际 NS、注册商账号当前 NS、DNS 记录、邮箱转发与目标验证、"
            "SSL/基础安全/免费加速等功能开关；终端默认逐域名打印检查明细并输出汇总，"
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
        description="读取域名表与 server_config.json，在指定服务器宝塔面板批量创建空站点；已存在站点跳过，不写 CF/nginx。",
    )
    bt_parser.add_argument("--server", default="", help="server_config.json 中的服务器名；可省略，由主表服务器列推导。")
    bt_parser.add_argument("--server-config", default="", help="server_config.json 路径；默认自动发现。")
    _add_table_options(bt_parser)
    bt_parser.add_argument("--team-json", default="", help="人员到目录名映射 JSON；默认自动发现。")
    bt_parser.add_argument("--sites-home", default="/www/wwwroot", help="宝塔站点总目录；默认 /www/wwwroot。")
    bt_parser.add_argument("--workers", type=int, default=5, help="宝塔建站并发（1-20），默认 5。")
    bt_parser.add_argument("--bt-interval", type=float, default=0.5, help="宝塔 API 最小调用间隔（秒），默认 0.5。")
    _add_output_options(bt_parser)
    _add_logging_options(bt_parser)
    bt_parser.add_argument("--progress-interval", type=float, default=2.0, help="进度输出最小间隔（秒），默认 2.0。")
    bt_parser.set_defaults(handler=_run_bt)

    # routes
    routes_parser = sub.add_parser(
        "routes",
        help="只生成并推送反代 routes.map，reload 反代 nginx",
        description=(
            "根据域名表与「反代服务器」列解析各行的入口目标：基础方案（反代=后端自身）"
            "不生成路由；每个独立反代生成只含其域名的 routes.map 并上传合并、reload nginx。"
        ),
    )
    routes_parser.add_argument("--server", default="", help="server_config.json 中的服务器名；可省略，由主表服务器列推导。")
    routes_parser.add_argument("--server-config", default="", help="server_config.json 路径；默认自动发现。")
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
    _add_output_options(routes_parser)
    _add_logging_options(routes_parser)
    routes_parser.add_argument("--progress-interval", type=float, default=2.0, help="进度输出最小间隔（秒），默认 2.0。")
    routes_parser.set_defaults(handler=_run_routes)

    # nginx
    nginx_parser = sub.add_parser(
        "nginx",
        help="只上传站点表并维护目标机 nginx vhost",
        description="上传兼容站点表到目标服务器，执行现有远端 vhost 维护脚本并 reload nginx。",
    )
    nginx_parser.add_argument("--server", default="", help="server_config.json 中的服务器名；可省略，由主表服务器列推导。")
    nginx_parser.add_argument("--server-config", default="", help="server_config.json 路径；默认自动发现。")
    _add_table_options(nginx_parser)
    nginx_parser.add_argument("--remote-site-table", default="/www/site_table.conf", help="远端站点表路径；默认 /www/site_table.conf。")
    nginx_parser.add_argument("--force-nginx", action="store_true", help="reload 前先 pkill -9 nginx 再启动。")
    _add_output_options(nginx_parser)
    _add_logging_options(nginx_parser)
    nginx_parser.add_argument("--progress-interval", type=float, default=2.0, help="进度输出最小间隔（秒），默认 2.0。")
    nginx_parser.set_defaults(handler=_run_nginx)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    logger = setup_logging(
        verbose=bool(getattr(args, "verbose", False)),
        quiet=bool(getattr(args, "quiet", False)),
        log_file=str(getattr(args, "log_file", "") or ""),
    )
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
