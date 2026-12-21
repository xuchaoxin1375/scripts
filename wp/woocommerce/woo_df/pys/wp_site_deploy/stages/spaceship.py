"""Spaceship 阶段（兼容入口）。

具体实现已收敛到 ``registrars.providers.spaceship`` 与 ``registrars.engine``：
- 适配器负责账号归属、读取与更新 NS；
- 引擎负责并发、dry-run、manual/error 判定与汇总。

保留本模块原有 ``SpaceshipConfig`` / ``load_client`` / ``update_nameservers``
签名，供旧调用方与测试继续使用。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..errors import ConfigError
from ..logging_utils import StageLogger
from ..models import ZoneState
from ..registrars.engine import update_nameservers as _update_nameservers
from ..registrars.providers.spaceship import (
    SpaceshipProvider,
    load_spaceship_client,
)


@dataclass
class SpaceshipConfig:
    config_path: Path
    account: str = ""
    workers: int = 5
    progress_interval: float = 2.0


def load_client(config: SpaceshipConfig) -> Any:
    try:
        return load_spaceship_client(config.config_path, config.account)
    except Exception as exc:
        raise ConfigError(str(exc)) from exc


def update_nameservers(
    *,
    client: Any,
    states: Sequence[ZoneState],
    config: SpaceshipConfig,
    logger: StageLogger,
) -> None:
    provider = SpaceshipProvider(
        client,
        account=config.account or str(getattr(client, "account", "") or ""),
        config_path=config.config_path,
        account_filter=config.account,
    )
    _update_nameservers(
        providers=[provider],
        states=states,
        workers=config.workers,
        progress_interval=config.progress_interval,
        logger=logger,
        label="Spaceship NS",
    )
