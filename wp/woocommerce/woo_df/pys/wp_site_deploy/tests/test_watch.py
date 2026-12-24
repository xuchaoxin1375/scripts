from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

import wp_site_watch
from wp_site_deploy import watch


def _append_later(path: Path, text: str, delay: float = 0.05) -> threading.Thread:
    def run() -> None:
        time.sleep(delay)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(text)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


def test_watch_detects_summary(tmp_path: Path) -> None:
    log = tmp_path / "deploy.log"
    log.write_text("start\n", encoding="utf-8")
    messages: list[str] = []
    thread = _append_later(
        log,
        "2026-01-01 INFO [SUMMARY] ================================\n",
    )
    code = watch.watch_log(
        log,
        poll_interval=0.02,
        stall_seconds=2,
        max_seconds=5,
        emit=messages.append,
    )
    thread.join()
    assert code == watch.EXIT_OK
    assert any("汇总结束标记" in item for item in messages)


def test_watch_detects_error_surge(tmp_path: Path) -> None:
    log = tmp_path / "deploy.log"
    log.write_text("start\n", encoding="utf-8")
    messages: list[str] = []
    lines = "".join(
        f"WARNING NameSilo API 服务暂时不可用（HTTP 502） {index}\n"
        for index in range(3)
    )
    thread = _append_later(log, lines)
    code = watch.watch_log(
        log,
        poll_interval=0.02,
        stall_seconds=2,
        error_window=1.0,
        error_threshold=3,
        max_seconds=5,
        emit=messages.append,
    )
    thread.join()
    assert code == watch.EXIT_ERROR_SURGE
    assert any("502" in item or "错误/5xx" in item for item in messages)


def test_watch_detects_stalled_log(tmp_path: Path) -> None:
    log = tmp_path / "deploy.log"
    log.write_text("start\n", encoding="utf-8")
    messages: list[str] = []
    code = watch.watch_log(
        log,
        poll_interval=0.02,
        stall_seconds=0.06,
        max_seconds=5,
        emit=messages.append,
    )
    assert code == watch.EXIT_STALLED
    assert any("无增长" in item for item in messages)


def test_watch_cli_rejects_missing_log(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = wp_site_watch.main(["--log", str(tmp_path / "missing.log")])
    captured = capsys.readouterr()
    assert code == 1
    assert "日志文件不存在" in captured.out
