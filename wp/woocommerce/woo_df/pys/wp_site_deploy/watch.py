"""部署日志看门狗：发现卡死、5xx 激增与任务结束。

用于长时间批量部署时跟随日志文件，只读不修改部署状态；从启动时日志末尾开始
跟踪新增内容，检测到日志长时间无增长、短时间错误激增、进程结束但没有汇总行
或超过最大运行时间时提前退出并给出原因。
"""

from __future__ import annotations

import ctypes
import os
import re
import time
from collections.abc import Callable
from pathlib import Path

SUMMARY_MARKER = "[SUMMARY] ================================"
DEFAULT_ERROR_PATTERN = r"HTTP 5\d\d|Bad gateway|\bERROR\b"
DEFAULT_POLL_INTERVAL = 15.0
DEFAULT_STALL_SECONDS = 150.0
DEFAULT_ERROR_WINDOW = 60.0
DEFAULT_ERROR_THRESHOLD = 12
DEFAULT_MAX_SECONDS = 1800.0

EXIT_OK = 0
EXIT_STALLED = 2
EXIT_ERROR_SURGE = 3
EXIT_TIMEOUT = 4
EXIT_PROCESS_GONE = 5


def process_alive(pid: int) -> bool:
    """跨平台判断进程是否仍存活。"""
    if pid <= 0:
        return False
    if os.name == "nt":
        process_query_limited_information = 0x1000
        handle = ctypes.windll.kernel32.OpenProcess(
            process_query_limited_information, False, int(pid)
        )
        if not handle:
            return False
        try:
            return True
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def watch_log(
    log_path: str | Path,
    *,
    pid: int | None = None,
    poll_interval: float = DEFAULT_POLL_INTERVAL,
    stall_seconds: float = DEFAULT_STALL_SECONDS,
    error_window: float = DEFAULT_ERROR_WINDOW,
    error_threshold: int = DEFAULT_ERROR_THRESHOLD,
    max_seconds: float = DEFAULT_MAX_SECONDS,
    error_pattern: str = DEFAULT_ERROR_PATTERN,
    emit: Callable[[str], None] = print,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """跟随日志直至结束或异常，返回约定的退出码。"""
    path = Path(log_path).expanduser()
    if not path.exists() or not path.is_file():
        emit(f"日志文件不存在：{path}")
        return 1
    if poll_interval <= 0 or stall_seconds <= 0 or max_seconds <= 0:
        emit("poll_interval、stall_seconds、max_seconds 必须大于 0")
        return 1
    if error_window <= 0 or error_threshold <= 0:
        emit("error_window、error_threshold 必须大于 0")
        return 1
    compiled = re.compile(error_pattern)

    start = clock()
    initial_size = path.stat().st_size
    last_size = initial_size
    last_growth = start
    seen_summary = False
    error_times: list[float] = []
    emit(
        f"开始监视 {path.name}（起始偏移 {initial_size} 字节，"
        f"卡死阈值 {stall_seconds:.0f}s，错误阈值 {error_threshold}/{error_window:.0f}s）"
    )
    while True:
        sleep(poll_interval)
        now = clock()
        try:
            size = path.stat().st_size
        except OSError:
            size = last_size
        if size > last_size:
            with path.open("r", encoding="utf-8", errors="replace") as handle:
                handle.seek(last_size)
                chunk = handle.read()
                last_size = handle.tell()
            last_growth = now
            for line in chunk.splitlines():
                if SUMMARY_MARKER in line:
                    seen_summary = True
                if compiled.search(line):
                    error_times.append(now)
            if seen_summary:
                emit("检测到部署汇总结束标记，监视结束")
                return EXIT_OK
        error_times = [stamp for stamp in error_times if now - stamp <= error_window]
        if len(error_times) >= error_threshold:
            emit(
                f"告警：{error_window:.0f}s 内检测到 {len(error_times)} 条错误/5xx 日志，"
                "请检查日志与域名商服务状态"
            )
            return EXIT_ERROR_SURGE
        if now - last_growth > stall_seconds:
            emit(
                f"告警：日志已 {now - last_growth:.0f}s 无增长（当前 {size} 字节），"
                "任务可能卡住"
            )
            return EXIT_STALLED
        if pid is not None and not process_alive(pid):
            # 进程刚退出时可能还有末尾日志未读取，再读一次解除竞态。
            try:
                if path.stat().st_size > last_size:
                    continue
            except OSError:
                pass
            emit("告警：目标进程已退出但未检测到部署汇总结束标记")
            return EXIT_PROCESS_GONE
        if now - start > max_seconds:
            emit(f"监视超过最大时长 {max_seconds:.0f}s，退出监视")
            return EXIT_TIMEOUT
        if pid is None and not path.exists():
            emit("告警：日志文件已消失")
            return EXIT_STALLED
