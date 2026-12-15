"""Deploy-WpSitesOnline 的 Python 主实现。

PowerShell 入口 ``Deploy-WpSitesOnline`` 仍保留，但只作为本包的薄包装；
完整流程、配置解析、并发调度与日志都在 Python 侧完成。
"""

from __future__ import annotations

__all__ = ["main"]


def main(argv: list[str] | None = None) -> int:
    """包级入口，便于测试与 ``python -m wp_site_deploy`` 调用。"""
    from .cli import main as _main

    return _main(argv)
