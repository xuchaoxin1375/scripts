#!/usr/bin/env python3
"""统一建站表预检与导出（跨平台，Python）。

用法：
    python wp_site_table.py validate --table /path/to/table.csv
    python wp_site_table.py export --table /path/to/table.csv \
        --format json --output /path/to/table.normalized.json

完整主表规范见 ``wp_site_deploy/site_table.py`` 与
``../Readme@统一建站表适配与工作流设计.md``；默认英文表头，兼容中文别名。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

_PYS_DIR = Path(__file__).resolve().parent
if str(_PYS_DIR) not in sys.path:
    sys.path.insert(0, str(_PYS_DIR))

from wp_site_deploy import config, defaults, site_table, tables
from wp_site_deploy.errors import ConfigError, DeployError
from wp_site_deploy.exit_codes import EXIT_FAILED, EXIT_INTERRUPTED, EXIT_OK
from wp_site_deploy.models import DomainRow


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wp_site_table",
        description=(
            "统一建站表工具：读取统一主表（默认英文表头，兼容中文别名），"
            "完成表头映射、分隔符/编码识别、多余列忽略、逐行校验与规范化 JSON 导出；"
            "不修改主表，不访问任何网络或部署接口。"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "退出码：0=通过；1=校验失败或参数/配置错误；130=用户中断。\n\n"
            "示例：\n"
            "  # 只读预检，自动发现默认 server_config.json 与人员映射\n"
            "  python wp_site_table.py validate --table /path/to/table.csv\n\n"
            "  # 指定服务器配置、人员映射与本地模板目录，检查对应字段\n"
            "  python wp_site_table.py validate --table /path/to/table.csv "
            "--server-config /path/to/server_config.json "
            "--team-json /path/to/SpiderTeam.json "
            "--templates-dir /path/to/wp_sites_templates\n\n"
            "  # 导出规范化 JSON 供 PowerShell 本地建站或其他工具消费\n"
            "  python wp_site_table.py export --table /path/to/table.csv "
            "--format json --output /path/to/table.normalized.json\n"
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    validate = sub.add_parser(
        "validate",
        help="只读校验主表并输出解析摘要",
        description=(
            "解析主表并校验表头、域名、注册商别名、插件标记、服务器列与可选的反代服务器列；"
            "指定或默认发现 server_config.json 时校验服务器映射与逐行反代目标"
            "（基础方案/独立反代及 vps.vps_set 匹配），指定 "
            "--templates-dir 时检查模板目录。"
        ),
    )
    validate.add_argument(
        "--table",
        required=True,
        help="统一建站主表路径（CSV/TSV，默认英文表头并兼容中文别名；多余列忽略）。",
    )
    validate.add_argument(
        "--table-config",
        default="",
        help=(
            "表头与域名商别名配置 JSON（columns/registrars）；未指定时读取部署默认参数 "
            "paths.table_config，再回退 deploy_configs/site_table.json（存在才加载）。"
        ),
    )
    validate.add_argument(
        "--server-config",
        default="",
        help="server_config.json 路径；未指定时尝试自动发现，找不到仅警告并跳过服务器映射。",
    )
    validate.add_argument(
        "--team-json",
        default="",
        help="人员映射 JSON；未指定时尝试自动发现，仅检查未映射人员并输出警告。",
    )
    validate.add_argument(
        "--templates-dir",
        default="",
        help="本地模板目录；指定时检查每行模板非空且目录存在。",
    )
    validate.add_argument(
        "--cf-config",
        default="",
        help=(
            "Cloudflare 账号配置路径（CSV/Excel，或含 accounts 的旧版 JSON）；"
            "用于校验主表 CF账号 列中的非空账号名是否存在于配置。"
            "未指定且表中存在 CF账号 时尝试自动发现默认配置，找不到仅警告并跳过校验。"
        ),
    )
    validate.set_defaults(handler=_cmd_validate)

    export = sub.add_parser(
        "export",
        help="导出规范化 JSON 记录",
        description="解析主表并导出规范化字段，供 PowerShell 本地建站等调用方读取；不修改主表。",
    )
    export.add_argument(
        "--table",
        required=True,
        help="统一建站主表路径（CSV/TSV，默认英文表头并兼容中文别名；多余列忽略）。",
    )
    export.add_argument(
        "--table-config",
        default="",
        help=(
            "表头与域名商别名配置 JSON（columns/registrars）；未指定时读取部署默认参数 "
            "paths.table_config，再回退 deploy_configs/site_table.json（存在才加载）。"
        ),
    )
    export.add_argument(
        "--format",
        choices=("json",),
        default="json",
        help="输出格式；当前支持 json，默认 json。",
    )
    export.add_argument(
        "--output",
        required=True,
        help="导出文件路径；UTF-8 无 BOM。",
    )
    export.set_defaults(handler=_cmd_export)
    defaults.add_defaults_arguments(parser)
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for subparser in action.choices.values():
                defaults.add_defaults_arguments(subparser)
    return parser


def _print_warnings(warnings: Sequence[str]) -> None:
    for message in warnings:
        print(f"警告：{message}", file=sys.stderr)


def _check_templates(
    rows: list[DomainRow],
    templates_dir: str,
) -> list[str]:
    template_root = Path(templates_dir).expanduser()
    if not template_root.exists() or not template_root.is_dir():
        raise ConfigError(f"本地模板目录不存在：{template_root}")
    errors: list[str] = []
    for row in rows:
        domain = row.domain
        template = str(row.template or "").strip()
        if not template:
            errors.append(f"{domain} 缺少模板名")
            continue
        if not (template_root / template).is_dir():
            errors.append(f"{domain} 的模板目录不存在：{template_root / template}")
    return errors


def _cmd_validate(args: argparse.Namespace) -> int:
    rows, warnings = tables.parse_domain_table(
        args.table,
        table_config=args.table_config or None,
    )
    warning_messages = list(warnings)

    server = None
    reverse_targets = None
    try:
        server_config_path = config.resolve_server_config_path(
            args.server_config or None
        )
    except ConfigError:
        if args.server_config:
            raise
        warning_messages.append("未找到 server_config.json，跳过服务器映射校验")
        server_config_path = None
    if server_config_path is not None:
        raw = config.load_json(server_config_path, label="服务器配置文件")
        server = config.resolve_site_server(rows, raw, "")
        reverse_targets = config.resolve_reverse_targets(rows, server, raw)
        config.validate_reverse_record_types(reverse_targets, "auto")

    cf_account_summary: str | None = None
    if any(row.cf_account for row in rows) or args.cf_config:
        try:
            cf_config_path = config.resolve_cf_config_path(args.cf_config or None)
        except ConfigError:
            if args.cf_config:
                raise
            warning_messages.append("未找到 cf_config，跳过 CF账号 校验")
            cf_config_path = None
        if cf_config_path is not None:
            from wp_site_deploy.stages import cloudflare as cf_stage

            cf_accounts = cf_stage.load_accounts(cf_config_path)
            cf_stage.validate_row_cf_accounts(rows, cf_accounts)
            counts = Counter(row.cf_account or "(空白)" for row in rows)
            cf_account_summary = "，".join(
                f"{key}={value}" for key, value in sorted(counts.items())
            )

    team_path = config.resolve_team_json_path(args.team_json or None)
    if team_path is not None:
        mapping = config.load_team_mapping(team_path)
        missing_users = sorted(
            {row.user for row in rows if row.user and row.user not in mapping}
        )
        if missing_users:
            warning_messages.append(
                f"以下数据采集员未出现在人员映射中，宝塔阶段将直接使用原值作目录名："
                f"{'、'.join(missing_users)}"
            )

    if args.templates_dir:
        template_errors = _check_templates(rows, args.templates_dir)
        if template_errors:
            detail = "\n".join(f"- {item}" for item in template_errors[:20])
            more = (
                f"\n- 其余 {len(template_errors) - 20} 项略"
                if len(template_errors) > 20
                else ""
            )
            raise ConfigError(f"本地建站模板校验失败：\n{detail}{more}")

    _print_warnings(warning_messages)
    print(f"建站表：{Path(args.table).expanduser()}")
    print("格式：统一建站主表（默认英文表头，兼容中文别名）")
    print(f"解析行数：{len(rows)}")
    if server is not None:
        print(
            f"服务器：{server.name}（ip={server.ip}，ip_reverse={server.reverse_ip}）"
        )
    if reverse_targets is not None:
        print(f"反代目标：{config.format_reverse_targets(reverse_targets)}")
    registrar_counts = Counter(row.registrar or "(空)" for row in rows)
    print(
        "注册商："
        + (
            "，".join(
                f"{key}={value}" for key, value in sorted(registrar_counts.items())
            )
        )
    )
    if cf_account_summary is not None:
        print(f"CF账号：{cf_account_summary}")
    if any(not row.user for row in rows):
        print(f"缺少数据采集员的行：{sum(1 for row in rows if not row.user)}")
    print("校验通过")
    return EXIT_OK


def _write_json_atomic(path: Path, content: str) -> None:
    if path.parent and str(path.parent) not in ("", "."):
        path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temp_path.write_text(content, encoding="utf-8", newline="\n")
        os.replace(temp_path, path)
    finally:
        if temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass


def _cmd_export(args: argparse.Namespace) -> int:
    rows, warnings = tables.parse_domain_table(
        args.table,
        table_config=args.table_config or None,
    )
    _print_warnings(warnings)
    records = site_table.export_rows(rows)
    output = Path(args.output).expanduser()
    try:
        _write_json_atomic(
            output, json.dumps(records, ensure_ascii=False, indent=2) + "\n"
        )
    except OSError as exc:
        raise ConfigError(f"写入导出文件失败：{output}（{exc}）") from exc
    return EXIT_OK


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    try:
        remaining, explicit_defaults, no_defaults = defaults.extract_defaults_arguments(
            argv
        )
        profile = defaults.load_deploy_defaults(
            explicit_defaults, disabled=no_defaults
        )
        defaults.apply_parser_defaults(parser, profile)
        args = parser.parse_args(remaining)
        _print_warnings(profile.warnings)
        return int(args.handler(args))
    except DeployError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return EXIT_FAILED
    except KeyboardInterrupt:
        print("已中断", file=sys.stderr)
        return EXIT_INTERRUPTED


if __name__ == "__main__":
    raise SystemExit(main())
