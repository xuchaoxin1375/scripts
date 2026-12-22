from __future__ import annotations

import sys
from pathlib import Path

import pytest

PYS_DIR = Path(__file__).resolve().parents[2]
if str(PYS_DIR) not in sys.path:
    sys.path.insert(0, str(PYS_DIR))


@pytest.fixture(autouse=True)
def _isolate_deploy_results(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """避免测试读写真实桌面的部署记录、结果目录与配置目录。"""
    monkeypatch.setenv("DEPLOY_RESULTS_DIR", str(tmp_path / "deploy_results"))
    monkeypatch.setenv("DEPLOY_CONFIGS", str(tmp_path / "deploy_configs_isolated"))
