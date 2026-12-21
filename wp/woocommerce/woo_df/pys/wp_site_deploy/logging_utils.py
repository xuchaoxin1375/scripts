"""控制台/文件日志与并发进度输出。

日志目标：
- 终端默认输出可读的 ``[HH:MM:SS] [阶段] 消息``；
- 长任务按时间节流输出完成数、失败数、速率与预计剩余时间；
- ``--log-file`` 时同时写 UTF-8 文件，包含线程名，便于排查并发问题。

这里不使用第三方进度条库，避免给部署机增加额外依赖。
"""

from __future__ import annotations

import logging
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import TracebackType

LOG_FORMAT_FILE = "%(asctime)s\t%(levelname)s\t%(threadName)s\t%(message)s"
LIBRARY_LOGGERS = ("cloudflare_dns_tool", "spaceship_api", "btapi")


class _LibraryConsoleFilter(logging.Filter):
    """未开启 --verbose 时，控制台只显示第三方库的 WARNING+；文件日志保留 DEBUG。"""

    def __init__(self, allow_info: bool) -> None:
        super().__init__()
        self.allow_info = allow_info

    def filter(self, record: logging.LogRecord) -> bool:
        if self.allow_info:
            return True
        if record.name in LIBRARY_LOGGERS or any(
            record.name.startswith(f"{name}.") for name in LIBRARY_LOGGERS
        ):
            return record.levelno >= logging.WARNING
        return True


class _ConsoleFormatter(logging.Formatter):
    """终端日志只保留时间与必要级别，避免每条 INFO 都带 LEVEL 噪声。"""

    def format(self, record: logging.LogRecord) -> str:
        timestamp = time.strftime("%H:%M:%S", time.localtime(record.created))
        level = ""
        if record.levelno >= logging.WARNING:
            level = f"{record.levelname}: "
        message = f"[{timestamp}] {level}{record.getMessage()}"
        if record.exc_info:
            message = f"{message}\n{self.formatException(record.exc_info)}"
        if record.stack_info:
            message = f"{message}\n{self.formatStack(record.stack_info)}"
        return message


def _close_old_handlers(loggers: list[logging.Logger]) -> None:
    """移除并关闭旧 handler，避免重复初始化时泄漏文件句柄。"""
    seen: set[int] = set()
    for item in loggers:
        for handler in list(item.handlers):
            item.removeHandler(handler)
            if id(handler) not in seen:
                seen.add(id(handler))
                handler.close()


def setup_logging(
    *,
    verbose: bool = False,
    quiet: bool = False,
    log_file: str = "",
) -> logging.Logger:
    """初始化项目 logger，并把第三方库日志收敛到同一出口。

    - 控制台级别：``quiet`` > ``WARNING``，默认 ``INFO``，``verbose`` > ``DEBUG``；
    - ``log_file`` 始终写入 ``DEBUG`` 详细日志（含第三方库），文件与控制台级别独立；
    - 重复初始化会关闭旧 handler，避免测试或多轮调用残留句柄。
    """
    logger = logging.getLogger("wp_site_deploy")
    library_loggers = [logging.getLogger(name) for name in LIBRARY_LOGGERS]
    _close_old_handlers([logger, *library_loggers])
    logger.propagate = False
    logger.setLevel(logging.DEBUG if (verbose or log_file) else logging.INFO)

    console = logging.StreamHandler(sys.stdout)
    if quiet:
        console.setLevel(logging.WARNING)
    elif verbose:
        console.setLevel(logging.DEBUG)
    else:
        console.setLevel(logging.INFO)
    console.setFormatter(_ConsoleFormatter())
    console.addFilter(_LibraryConsoleFilter(allow_info=verbose))
    logger.addHandler(console)

    file_handler: logging.FileHandler | None = None
    if log_file:
        path = Path(log_file).expanduser()
        if path.parent and str(path.parent) not in ("", "."):
            path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(path, encoding="utf-8")
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(
            logging.Formatter(LOG_FORMAT_FILE, datefmt="%Y-%m-%d %H:%M:%S")
        )
        logger.addHandler(file_handler)

    # 现有 Python 工具都使用标准 logging；它们不是 wp_site_deploy 的子 logger，
    # 因此直接复用当前 console/file handler，避免库日志落到 root 或丢失。
    library_handlers: list[logging.Handler] = [console]
    if file_handler is not None:
        library_handlers.append(file_handler)
    library_level = logging.DEBUG if (verbose or log_file) else logging.WARNING
    for library_logger in library_loggers:
        library_logger.propagate = False
        library_logger.setLevel(library_level)
        for handler in library_handlers:
            library_logger.addHandler(handler)

    return logger


class StageLogger:
    """给日志消息加固定阶段前缀，便于并发阶段交错输出时辨认来源。"""

    def __init__(self, logger: logging.Logger, stage: str):
        self._logger = logger
        self.stage = stage

    def _log(self, level: int, message: str, *args: object) -> None:
        if args:
            message = message % args
        self._logger.log(level, "[%s] %s", self.stage, message)

    def debug(self, message: str, *args: object) -> None:
        self._log(logging.DEBUG, message, *args)

    def info(self, message: str, *args: object) -> None:
        self._log(logging.INFO, message, *args)

    def warning(self, message: str, *args: object) -> None:
        self._log(logging.WARNING, message, *args)

    def error(self, message: str, *args: object) -> None:
        self._log(logging.ERROR, message, *args)

    def exception(self, message: str, *args: object) -> None:
        message = message % args if args else message
        self._logger.exception("[%s] %s", self.stage, message)


class ProgressReporter:
    """线程安全的批量进度统计与节流输出。

    ``min_interval <= 0`` 表示关闭周期性进度输出，但 ``finish()`` 仍输出完成汇总。
    """

    def __init__(
        self,
        logger: StageLogger,
        total: int,
        *,
        label: str = "完成",
        min_interval: float = 2.0,
    ):
        self._logger = logger
        self._total = max(0, int(total))
        self._label = label
        self._min_interval = max(0.0, float(min_interval))
        self._lock = threading.Lock()
        self._done = 0
        self._ok = 0
        self._failed = 0
        self._started = time.monotonic()
        self._last_emit = self._started
        self._finished = False

    @property
    def done(self) -> int:
        with self._lock:
            return self._done

    def _snapshot_locked(self, now: float) -> tuple[int, int, int, int, float]:
        return (
            self._done,
            self._ok,
            self._failed,
            self._total,
            max(0.001, now - self._started),
        )

    def _emit_progress(self, snapshot: tuple[int, int, int, int, float]) -> None:
        done, ok, failed, total, elapsed = snapshot
        if total <= 0:
            return
        rate = done / elapsed
        remaining = max(0, total - done)
        eta = remaining / rate if rate > 0 else 0.0
        percent = done / total * 100
        self._logger.info(
            "%s %d/%d（%.0f%%）成功=%d 失败=%d 速率=%.1f/s 预计剩余=%.0fs",
            self._label,
            done,
            total,
            percent,
            ok,
            failed,
            rate,
            eta,
        )

    def advance(self, *, ok: bool = True) -> None:
        """记录一个条目完成；锁外输出进度，避免日志 I/O 阻塞工作线程。"""
        snapshot: tuple[int, int, int, int, float] | None = None
        with self._lock:
            self._done += 1
            if ok:
                self._ok += 1
            else:
                self._failed += 1
            if self._min_interval > 0 and self._done < self._total:
                now = time.monotonic()
                if now - self._last_emit >= self._min_interval:
                    self._last_emit = now
                    snapshot = self._snapshot_locked(now)
        if snapshot is not None:
            self._emit_progress(snapshot)

    def finish(self) -> None:
        snapshot: tuple[int, int, int, int, float] | None = None
        with self._lock:
            if self._finished:
                return
            self._finished = True
            snapshot = self._snapshot_locked(time.monotonic())
            done, ok, failed, total, elapsed = snapshot
        rate = done / elapsed
        self._logger.info(
            "%s完成：%d/%d，成功=%d，失败=%d，总耗时=%.1fs，平均=%.1f/s",
            self._label,
            done,
            total,
            ok,
            failed,
            elapsed,
            rate,
        )


@contextmanager
def stage_timer(logger: StageLogger, title: str) -> Iterator[None]:
    """记录阶段开始/结束与耗时；异常交给调用方处理。"""
    started = time.monotonic()
    logger.info("%s 开始", title)
    try:
        yield
    finally:
        logger.info("%s 结束，耗时 %.1f 秒", title, time.monotonic() - started)


def sleep_with_progress(
    seconds: float,
    logger: StageLogger,
    *,
    reason: str = "等待",
    step: float = 10.0,
) -> None:
    """可中断的长等待；按 ``step`` 输出剩余时间，``step <= 0`` 关闭中间心跳。"""
    remaining = max(0.0, float(seconds))
    if remaining <= 0:
        return
    logger.info("%s：%.0f 秒", reason, remaining)
    step = float(step)
    if step <= 0:
        time.sleep(remaining)
        return
    while remaining > 0:
        chunk = min(step, remaining)
        time.sleep(chunk)
        remaining -= chunk
        if remaining > 0:
            logger.info("%s：剩余 %.0f 秒", reason, remaining)


class LogCaptureError(Exception):
    """保留给调用方捕获日志初始化错误；当前实现直接抛原始异常。"""


def log_exception(
    logger: logging.Logger,
    message: str,
    exc: BaseException,
    exc_info: tuple[type[BaseException], BaseException, TracebackType] | None = None,
) -> None:
    """在 CLI 顶层统一记录异常，避免遗漏 traceback。"""
    logger.error(message, exc_info=exc_info or (type(exc), exc, exc.__traceback__))
