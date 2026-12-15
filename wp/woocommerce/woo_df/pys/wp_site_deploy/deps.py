"""对现有 Python 工具库的懒加载与适配。

仓库里的 Cloudflare / Spaceship / 宝塔工具都是可直接导入的模块，但位于
不同目录且不是安装包。这里集中插入 ``sys.path``，避免每个阶段重复处理。

同时把 ``cloudflare_dns_tool`` 的 ``log_print`` 接到项目 logger：
该库默认直接 ``print``，在并发阶段会与时间戳日志交错；适配后统一走
``[CF]`` 前缀的 logging，同时保留文件日志能力。
"""

from __future__ import annotations

import functools
import logging
import sys
from pathlib import Path
from types import ModuleType

PYS_DIR = Path(__file__).resolve().parents[1]
_LIBRARY_DIRS = ("cf_api", "spaceship_api", "bt_api")

for _dirname in _LIBRARY_DIRS:
    _path = str(PYS_DIR / _dirname)
    if _path not in sys.path:
        sys.path.insert(0, _path)

_CF_ADAPTER_LOGGER = logging.getLogger("wp_site_deploy.cf")


def _patch_cloudflare_logging(module: ModuleType) -> None:
    """让 cloudflare_dns_tool 的 print 日志进入统一日志出口。"""

    def _log_print(*args: object, level: int = logging.INFO, **kwargs: object) -> None:
        sep = str(kwargs.get("sep", " "))
        message = sep.join(str(arg) for arg in args)
        _CF_ADAPTER_LOGGER.log(level, "[CF] %s", message)

    module.log_print = _log_print  # type: ignore[attr-defined]


@functools.lru_cache(maxsize=1)
def cloudflare() -> ModuleType:
    import cloudflare_dns_tool  # type: ignore[import-not-found]

    _patch_cloudflare_logging(cloudflare_dns_tool)
    return cloudflare_dns_tool


@functools.lru_cache(maxsize=1)
def spaceship() -> ModuleType:
    import spaceship_api  # type: ignore[import-not-found]

    return spaceship_api


@functools.lru_cache(maxsize=1)
def btapi() -> ModuleType:
    import btapi  # type: ignore[import-not-found]

    return btapi
