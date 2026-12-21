from __future__ import annotations

import logging
from pathlib import Path

from wp_site_deploy.logging_utils import ProgressReporter, StageLogger, setup_logging


def _cleanup_loggers() -> None:
    for name in (
        "wp_site_deploy",
        "cloudflare_dns_tool",
        "spaceship_api",
        "btapi",
    ):
        logger = logging.getLogger(name)
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()
        logger.setLevel(logging.NOTSET)
        logger.propagate = True


def test_setup_logging_routes_library_logs(tmp_path: Path, capsys) -> None:
    log_file = tmp_path / "deploy.log"
    try:
        setup_logging(verbose=True, log_file=str(log_file))
        logging.getLogger("spaceship_api").warning("library-warning")
        logging.getLogger("wp_site_deploy").info("project-info")
        try:
            raise ValueError("boom")
        except ValueError:
            logging.getLogger("wp_site_deploy").exception("project-error")
        out = capsys.readouterr().out
        assert "library-warning" in out
        assert "project-info" in out
        assert "Traceback" in out
        assert "ValueError: boom" in out
        text = log_file.read_text(encoding="utf-8")
        assert "library-warning" in text
        assert "project-info" in text
        assert "WARNING" in text
        assert "ValueError: boom" in text
    finally:
        _cleanup_loggers()


def test_log_file_captures_debug_while_console_keeps_info(
    tmp_path: Path, capsys
) -> None:
    log_file = tmp_path / "deploy.log"
    try:
        setup_logging(log_file=str(log_file))
        logging.getLogger("wp_site_deploy").debug("project-debug")
        logging.getLogger("spaceship_api").debug("library-debug")
        logging.getLogger("spaceship_api").info("library-info")
        logging.getLogger("spaceship_api").warning("library-warning")
        logging.getLogger("wp_site_deploy").info("project-info")
        out = capsys.readouterr().out
        assert "project-debug" not in out
        assert "library-debug" not in out
        assert "library-info" not in out
        assert "library-warning" in out
        assert "project-info" in out
        text = log_file.read_text(encoding="utf-8")
        assert "project-debug" in text
        assert "library-debug" in text
        assert "library-info" in text
        assert "threadName" not in text
        assert "\tMainThread\t" in text
    finally:
        _cleanup_loggers()


def test_progress_reporter_can_disable_periodic_output(capsys) -> None:
    logger = logging.getLogger("wp_site_deploy.tests.progress")
    logger.handlers.clear()
    logger.propagate = True
    logger.setLevel(logging.INFO)
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)
    try:
        reporter = ProgressReporter(
            StageLogger(logger, "TEST"),
            3,
            label="测试",
            min_interval=0,
        )
        reporter.advance(ok=True)
        reporter.advance(ok=False)
        reporter.finish()
        out = capsys.readouterr().err
        assert "测试 1/3" not in out
        assert "测试 2/3" not in out
        assert "测试完成：2/3，成功=1，失败=1" in out
    finally:
        logger.removeHandler(handler)
        handler.close()
