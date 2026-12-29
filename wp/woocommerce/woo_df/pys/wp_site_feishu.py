#!/usr/bin/env python3
"""飞书在线表格待部署队列入口（跨平台，Python）。

子命令：
    python wp_site_feishu.py pull --url <飞书链接> [--dry-run]
    python wp_site_feishu.py writeback --manifest /path/to/manifest.json --result /path/to/result.csv [--apply]
    python wp_site_feishu.py run --url <飞书链接> [--no-writeback] -- [完整部署参数...]

凭据通过环境变量 ``FEISHU_APP_ID`` / ``FEISHU_APP_SECRET`` 提供；
快照与 manifest 默认写入桌面 deploy_results/feishu/ 下。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

_PYS_DIR = Path(__file__).resolve().parent
if str(_PYS_DIR) not in sys.path:
    sys.path.insert(0, str(_PYS_DIR))

from wp_site_deploy import defaults
from wp_site_deploy.errors import ConfigError, DeployError
from wp_site_deploy.exit_codes import (
    EXIT_ACTIVATION_TIMEOUT,
    EXIT_FAILED,
    EXIT_INTERRUPTED,
    EXIT_OK,
)
from wp_site_deploy.feishu import source, writeback
from wp_site_deploy.feishu.client import FeishuClient


def build_client() -> FeishuClient:
    """创建飞书客户端；测试可通过替换该函数注入假客户端。"""
    return FeishuClient()


def run_full_deploy(
    table_path: Path,
    ledger_path: Path,
    result_csv: Path,
    extra_args: Sequence[str],
) -> int:
    """按服务器分组调用现有完整线上部署入口。"""
    script = _PYS_DIR / "deploy_wpsitesonline.py"
    cmd = [
        sys.executable,
        str(script),
        *extra_args,
        "--table",
        str(table_path),
        "--deploy-ledger",
        str(ledger_path),
        "--result-csv",
        str(result_csv),
    ]
    completed = subprocess.run(cmd, check=False)
    return int(completed.returncode)


def _print_warnings(warnings: Sequence[str]) -> None:
    for message in warnings:
        print(f"警告：{message}", file=sys.stderr)


def _close_client(client: Any) -> None:
    close = getattr(client, "close", None)
    if callable(close):
        close()


def _safe_file_part(value: str) -> str:
    text = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value or "").strip())
    return text.strip("._") or "group"


def _pull_kwargs(args: argparse.Namespace) -> dict[str, Any]:
    return {
        "url": args.url or "",
        "spreadsheet_token": args.spreadsheet_token or "",
        "sheet_id": args.sheet_id or "",
        "sheet_name": args.sheet_name or "",
        "status_column": args.status_column,
        "pending_value": args.pending_value,
        "result_column": args.result_column,
        "time_column": args.time_column,
        "table_config": args.table_config or None,
        "server_config": args.server_config or None,
        "output_dir": args.output_dir or None,
    }


def _print_pull_summary(outcome: source.PullOutcome) -> None:
    _print_warnings(outcome.warnings)
    revision_text = str(outcome.revision) if outcome.revision is not None else "未知"
    print(f"目标子表：{outcome.sheet_title or '(无标题)'}；revision：{revision_text}")
    if outcome.pending_count == 0:
        print("本轮无待部署行")
        return
    groups = "，".join(
        f"{item['server']}={item['rows']}" for item in outcome.server_groups
    )
    print(f"待部署行：{outcome.pending_count}；服务器分组：{groups}")
    if outcome.dry_run:
        print(f"预览模式：未写入快照与 manifest；计划输出目录：{outcome.round_dir}")
        if outcome.domains:
            shown = "、".join(outcome.domains[:10])
            more = f" 等 {len(outcome.domains)} 个" if len(outcome.domains) > 10 else ""
            print(f"待部署域名：{shown}{more}")
        return
    print(f"快照目录：{outcome.round_dir}")
    print(f"manifest：{outcome.manifest_path}")
    for snapshot in outcome.snapshots:
        print(
            f"快照：{snapshot['file']}"
            f"（服务器 {snapshot['server']}，{snapshot['rows']} 行）"
        )
    if outcome.manifest is not None:
        print(f"稳定部署记录：{outcome.manifest.get('ledger_path', '')}")


def _cmd_pull(args: argparse.Namespace) -> int:
    client = build_client()
    try:
        outcome = source.pull_sheet(
            client, dry_run=bool(args.dry_run), **_pull_kwargs(args)
        )
    finally:
        _close_client(client)
    _print_pull_summary(outcome)
    return EXIT_OK


def _print_writeback_summary(outcome: writeback.WritebackOutcome) -> None:
    for item in outcome.conflicts:
        print(
            f"冲突：{item.get('domain')}（{item.get('reason')}）"
            f"{item.get('detail') or ''}",
            file=sys.stderr,
        )
    for message in outcome.errors:
        print(f"错误：{message}", file=sys.stderr)
    mode = "写入" if not outcome.preview else "预览"
    print(
        f"回写{mode}：计划 {len(outcome.planned)} 行；"
        f"已应用 {len(outcome.applied)} 行；"
        f"跳过 {len(outcome.skipped)} 行；"
        f"冲突 {len(outcome.conflicts)} 行"
    )
    if outcome.missing_result_domains:
        print(f"缺少部署结果未回写：{len(outcome.missing_result_domains)} 行")
    for entry in outcome.planned[:20]:
        changes = "，".join(
            f"{key}={value}" for key, value in (entry.get("changes") or {}).items()
        )
        print(
            f"  {entry.get('domain')} -> {entry.get('target_status')}"
            f"（行 {entry.get('row_number')}；{changes}）"
        )
    if len(outcome.planned) > 20:
        print(f"  ... 其余 {len(outcome.planned) - 20} 行见回写记录")
    if outcome.journal_path is not None:
        print(f"回写记录：{outcome.journal_path}")


def _cmd_writeback(args: argparse.Namespace) -> int:
    client = build_client()
    try:
        outcome = writeback.run_writeback(
            client,
            manifest_path=args.manifest,
            result_paths=list(args.result or []) or None,
            apply=bool(args.apply),
        )
    finally:
        _close_client(client)
    _print_writeback_summary(outcome)
    return EXIT_OK if outcome.ok else EXIT_FAILED


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temp_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        os.replace(temp_path, path)
    finally:
        if temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass


def _combine_deploy_exit(codes: Sequence[int]) -> int:
    if not codes:
        return EXIT_OK
    if any(code == EXIT_INTERRUPTED for code in codes):
        return EXIT_INTERRUPTED
    if any(code not in {0, EXIT_ACTIVATION_TIMEOUT} for code in codes):
        return EXIT_FAILED
    if any(code == EXIT_ACTIVATION_TIMEOUT for code in codes):
        return EXIT_ACTIVATION_TIMEOUT
    return EXIT_OK


def _cmd_run(args: argparse.Namespace) -> int:
    client = build_client()
    try:
        outcome = source.pull_sheet(
            client,
            dry_run=bool(args.dry_run),
            **_pull_kwargs(args),
        )
    finally:
        _close_client(client)
    _print_pull_summary(outcome)
    if args.dry_run or outcome.pending_count == 0 or outcome.manifest is None:
        return EXIT_OK
    assert outcome.round_dir is not None
    assert outcome.manifest_path is not None
    manifest = outcome.manifest
    round_dir = outcome.round_dir
    manifest_path = outcome.manifest_path
    ledger_raw = str(manifest.get("ledger_path") or "").strip()
    if not ledger_raw:
        raise ConfigError("manifest 缺少 ledger_path")
    ledger_path = Path(ledger_raw)
    extra_args = [str(item) for item in list(getattr(args, "deploy_args", []) or [])]
    snapshots = list(manifest.get("snapshots") or [])
    single_group = len(snapshots) == 1
    result_paths: list[Path] = []
    exit_codes: list[int] = []

    for snapshot in snapshots:
        server = str(snapshot.get("server") or "")
        file_name = str(snapshot.get("file") or "")
        table_path = round_dir / file_name
        result_name = (
            "result.csv"
            if single_group
            else f"result-{_safe_file_part(server)}.csv"
        )
        result_csv = round_dir / result_name
        print(f"开始部署服务器分组 {server}：{snapshot.get('rows', 0)} 行")
        try:
            code = run_full_deploy(table_path, ledger_path, result_csv, extra_args)
        except OSError as exc:
            raise ConfigError(f"启动完整部署流程失败：{exc}") from exc
        exit_codes.append(code)
        if result_csv.exists():
            result_paths.append(result_csv)
        print(f"服务器分组 {server} 结束：退出码 {code}；结果 CSV：{result_csv}")
        if code == EXIT_INTERRUPTED:
            break

    manifest["results"] = [str(path) for path in result_paths]
    try:
        _write_json_atomic(manifest_path, manifest)
    except OSError as exc:
        print(f"警告：更新 manifest 结果路径失败：{exc}", file=sys.stderr)

    deploy_exit = _combine_deploy_exit(exit_codes)
    if deploy_exit == EXIT_INTERRUPTED:
        print("部署被中断：不自动回写，已完成阶段保留在部署记录中", file=sys.stderr)
        return EXIT_INTERRUPTED
    if args.no_writeback:
        return deploy_exit
    if not result_paths:
        print(
            "警告：没有生成部署结果 CSV，无法回写；未确认行保持待部署",
            file=sys.stderr,
        )
        return EXIT_FAILED if deploy_exit == EXIT_OK else deploy_exit
    client = build_client()
    try:
        wb_outcome = writeback.run_writeback(
            client,
            manifest_path=manifest_path,
            result_paths=result_paths,
            apply=True,
        )
    finally:
        _close_client(client)
    _print_writeback_summary(wb_outcome)
    if not wb_outcome.ok:
        return EXIT_FAILED
    return deploy_exit


def _add_pull_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--url",
        default="",
        help="飞书表格链接：/sheets/<spreadsheet_token>?sheet=<sheetId> 或 /wiki/<node_token>?sheet=<sheetId>。",
    )
    parser.add_argument(
        "--spreadsheet-token",
        default="",
        help="直接指定电子表格 token；与 --url 互斥。",
    )
    parser.add_argument(
        "--sheet-id",
        default="",
        help="目标子表 sheetId；优先级高于链接中的 ?sheet=。",
    )
    parser.add_argument(
        "--sheet-name",
        default="",
        help="按子表名称选择；与 --sheet-id 互斥。",
    )
    parser.add_argument(
        "--status-column",
        default=source.DEFAULT_STATUS_COLUMN,
        help=f"部署状态列名，默认 {source.DEFAULT_STATUS_COLUMN}。",
    )
    parser.add_argument(
        "--pending-value",
        default=source.DEFAULT_PENDING_VALUE,
        help=f"待部署筛选值，默认 {source.DEFAULT_PENDING_VALUE}。",
    )
    parser.add_argument(
        "--result-column",
        default=source.DEFAULT_RESULT_COLUMN,
        help=(
            f"回写结果摘要列名，默认 {source.DEFAULT_RESULT_COLUMN}；"
            "传入空字符串表示关闭该列回写。"
        ),
    )
    parser.add_argument(
        "--time-column",
        default=source.DEFAULT_TIME_COLUMN,
        help=(
            f"回写时间列名，默认 {source.DEFAULT_TIME_COLUMN}；"
            "传入空字符串表示关闭该列回写。"
        ),
    )
    parser.add_argument(
        "--output-dir",
        default="",
        help="本轮快照与 manifest 输出目录；默认在 deploy_results/feishu/ 下按来源与时间生成。",
    )
    parser.add_argument(
        "--server-config",
        default="",
        help="服务器配置文件路径（servers.csv 或旧版 server_config.json）；未指定时读取部署默认参数或自动查找（优先 servers.csv）。",
    )
    parser.add_argument(
        "--table-config",
        default="",
        help="表头别名配置 JSON；未指定时按部署默认参数或自动查找。",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wp_site_feishu",
        description=(
            "飞书在线表格待部署队列工具：拉取指定子表最新状态，筛选部署状态=待部署的行"
            "生成本地建站快照，校验后交给现有完整线上部署流程，并可回写最终状态与摘要。"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "退出码：0=成功或无待部署行；1=读取/校验/权限/回写失败或存在冲突；"
            "3=部署激活等待超时；130=用户中断。\n\n"
            "凭据：从环境变量 FEISHU_APP_ID、FEISHU_APP_SECRET 读取，不写入代码或日志。\n\n"
            "示例：\n"
            "  # 只读预览：拉取表格并校验待部署行与服务器分组，不写快照\n"
            "  python wp_site_feishu.py pull --url https://sample.feishu.cn/wiki/<node_token>?sheet=<sheet_id> --dry-run\n\n"
            "  # 拉取并生成快照与 manifest（不修改飞书表格）\n"
            "  python wp_site_feishu.py pull --url https://sample.feishu.cn/sheets/<spreadsheet_token>?sheet=<sheet_id>\n\n"
            "  # 预览回写计划（默认不修改飞书）\n"
            "  python wp_site_feishu.py writeback --manifest /path/to/round/manifest.json --result /path/to/result.csv\n\n"
            "  # 按结果实际回写状态与摘要\n"
            "  python wp_site_feishu.py writeback --manifest /path/to/round/manifest.json --result /path/to/result.csv --apply\n\n"
            "  # 拉取、按服务器分组调用完整线上部署并自动回写\n"
            "  python wp_site_feishu.py run --url https://sample.feishu.cn/sheets/<spreadsheet_token>?sheet=<sheet_id> -- --cf-account account2\n"
        ),
    )
    defaults.add_defaults_arguments(parser)
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    pull = sub.add_parser(
        "pull",
        help="拉取飞书表格最新状态并生成待部署快照",
        description=(
            "读取飞书表格当前子表，按部署状态筛选待部署行，校验表结构与服务器分组，"
            "生成规范建站主表快照与 manifest；不修改飞书表格，默认不访问部署接口。"
        ),
    )
    _add_pull_arguments(pull)
    pull.add_argument(
        "--dry-run",
        action="store_true",
        help="只读拉取并打印待部署行数、分组与校验结果，不写快照与 manifest。",
    )
    pull.set_defaults(handler=_cmd_pull)

    wb = sub.add_parser(
        "writeback",
        help="按 manifest 与部署结果回写飞书状态",
        description=(
            "读取 manifest 与部署结果 CSV，回写前重读当前表格并按域名定位行、校验部署状态；"
            "默认只预览计划，不修改飞书表格。"
        ),
    )
    wb.add_argument("--manifest", required=True, help="本轮 manifest.json 路径。")
    wb.add_argument(
        "--result",
        action="append",
        default=[],
        metavar="CSV",
        help="完整部署结果 CSV，可重复；省略时使用 manifest 的 results 字段。",
    )
    apply_group = wb.add_mutually_exclusive_group()
    apply_group.add_argument(
        "--apply",
        action="store_true",
        help="实际写入飞书单元格；不传时只预览，不修改表格。",
    )
    apply_group.add_argument(
        "--dry-run",
        dest="apply",
        action="store_false",
        help="只预览回写计划（默认行为）。",
    )
    wb.set_defaults(handler=_cmd_writeback, apply=False)

    run = sub.add_parser(
        "run",
        help="拉取快照、调用完整线上部署并回写结果",
        description=(
            "一次完成 pull -> 按服务器分组调用现有完整线上部署流程 -> 回写最终状态。"
            "完整部署参数放在 -- 之后原样传递；--dry-run 只做拉取预览，"
            "不创建快照、不部署、不回写。"
        ),
    )
    _add_pull_arguments(run)
    run.add_argument(
        "--dry-run",
        action="store_true",
        help="只预览拉取结果，不写快照、不部署、不回写。",
    )
    run.add_argument(
        "--no-writeback",
        action="store_true",
        help="部署完成后不回写飞书，仅保留本地结果。",
    )
    run.set_defaults(handler=_cmd_run)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    items = list(sys.argv[1:] if argv is None else argv)
    deploy_args: list[str] = []
    if items and items[0] == "run" and "--" in items:
        separator = items.index("--")
        deploy_args = items[separator + 1 :]
        items = items[:separator]
    parser = build_parser()
    try:
        remaining, explicit_defaults, no_defaults = defaults.extract_defaults_arguments(
            items
        )
        profile = defaults.load_deploy_defaults(
            explicit_defaults, disabled=no_defaults
        )
        defaults.apply_parser_defaults(parser, profile)
        args = parser.parse_args(remaining)
        _print_warnings(profile.warnings)
        if args.command == "run":
            args.deploy_args = deploy_args
        return int(args.handler(args))
    except DeployError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return EXIT_FAILED
    except KeyboardInterrupt:
        print("已中断", file=sys.stderr)
        return EXIT_INTERRUPTED


if __name__ == "__main__":
    raise SystemExit(main())
