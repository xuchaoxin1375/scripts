from __future__ import annotations

import logging
from pathlib import Path

from wp_site_deploy.logging_utils import setup_logging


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
