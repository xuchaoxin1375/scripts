#!/usr/bin/env python3
"""部署日志看门狗（跨平台，Python）。

用法：
    python wp_site_watch.py --log /path/to/deploy.log [--pid PID]
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Sequence
from pathlib import Path

_PYS_DIR = Path(__file__).resolve().parent
if str(_PYS_DIR) not in sys.path:
    sys.path.insert(0, str(_PYS_DIR))

from wp_site_deploy import watch


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wp_site_watch",
        description=(
            "跟随部署日志文件：检测日志长时间无增长（卡死）、短时间 5xx/错误激增、"
            "进程退出但未出现部署汇总行以及最大运行时长；只读日志，不修改部署状态。"
            "默认从启动时日志末尾开始跟踪。"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "退出码：0=检测到部署汇总结束标记；1=参数/日志文件错误；"
            "2=日志长时间无增长（可能卡死）；3=短时间错误/5xx 激增；"
            "4=超过最大监视时长；5=目标进程已退出但未检测到汇总标记；130=用户中断。\n\n"
            "示例：\n"
            "  # 启动部署后另开终端监视日志\n"
            "  python wp_site_watch.py --log /path/to/deploy_results/logs/deploy.log\n\n"
            "  # 同时监视部署进程 PID 与更敏感的错误阈值\n"
            "  python wp_site_watch.py --log /path/to/deploy.log --pid 12345 "
            "--error-threshold 8 --stall-seconds 120\n"
        ),
    )
    parser.add_argument("--log", required=True, help="部署日志文件路径（需已存在）。")
    parser.add_argument(
        "--pid",
        type=int,
        default=0,
        help="部署进程 PID；指定后进程退出且无汇总行时提前结束监视。",
    )
    parser.add_argument(
        "--poll-interval",
        type=float,
        default=watch.DEFAULT_POLL_INTERVAL,
        help="轮询间隔秒数，默认 %(default)s。",
    )
    parser.add_argument(
        "--stall-seconds",
        type=float,
        default=watch.DEFAULT_STALL_SECONDS,
        help="日志无增长超过该秒数判定卡住，默认 %(default)s。",
    )
    parser.add_argument(
        "--error-window",
        type=float,
        default=watch.DEFAULT_ERROR_WINDOW,
        help="错误计数时间窗口秒数，默认 %(default)s。",
    )
    parser.add_argument(
        "--error-threshold",
        type=int,
        default=watch.DEFAULT_ERROR_THRESHOLD,
        help="时间窗口内错误/5xx 行达到该数量即告警退出，默认 %(default)s。",
    )
    parser.add_argument(
        "--max-seconds",
        type=float,
        default=watch.DEFAULT_MAX_SECONDS,
        help="最长监视秒数，默认 %(default)s。",
    )
    parser.add_argument(
        "--error-pattern",
        default=watch.DEFAULT_ERROR_PATTERN,
        help="错误匹配正则，默认 %(default)s。",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return watch.watch_log(
            args.log,
            pid=args.pid or None,
            poll_interval=args.poll_interval,
            stall_seconds=args.stall_seconds,
            error_window=args.error_window,
            error_threshold=args.error_threshold,
            max_seconds=args.max_seconds,
            error_pattern=args.error_pattern,
        )
    except KeyboardInterrupt:
        print("已中断", file=sys.stderr)
        return 130
    except re.error as exc:
        print(f"错误：错误匹配正则不合法：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
