"""新增 API 域名商适配器模板。

复制为 ``providers/<name>.py`` 后按官方 API 实现；文件名以下划线开头时注册表
自动发现会跳过，本文件不会被加载或注册。如服务商支持 DNSSEC，可在能力集合中
增加 ``dnssec.read`` / ``dnssec.disable`` 并实现 ``read_dnssec`` 与
``disable_dnssec``，语义见 ``base.py`` 与本目录 README。
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from ...paths import deploy_configs_dir
from ..base import (
    RegistrarConfigError,
    RegistrarDomain,
    RegistrarProvider,
    RegistrarUpdateResult,
)

PROVIDER_NAME = "example"
CAPABILITIES = frozenset(
    {"nameservers.read", "nameservers.update", "domains.lookup"}
)


class ExampleProvider(RegistrarProvider):
    name = PROVIDER_NAME
    capabilities = CAPABILITIES
    nameserver_limits = (2, 6)

    def __init__(self, config_path: Path, account: str = "") -> None:
        self.config_path = config_path
        self.account = account
        # TODO: 读取配置并初始化 HTTP 客户端/账号列表；不要在日志中输出凭据。

    def find_domain(self, domain: str) -> RegistrarDomain | None:
        # TODO: 确认域名归属与当前 NS。
        # - 确认不属于本域名商：返回 None；
        # - 鉴权/网络/结果未知：抛出异常，不要返回 None；
        # - 返回 RegistrarDomain(domain, account, normalize_nameservers(...))；
        # - 无法读取当前 NS 时传入 nameservers_known=False。
        raise NotImplementedError("按服务商 API 实现域名归属与 NS 查询")

    def update_nameservers(
        self,
        domain: str,
        nameservers: Sequence[str],
        *,
        account: str = "",
    ) -> RegistrarUpdateResult:
        # TODO: 调用服务商 API 把 nameservers 更新为目标主机列表；失败抛出异常。
        # 写后回读确认返回 RegistrarUpdateResult(verified=True, nameservers=...)；
        # 已受理但无法回读则返回 verified=False 并给出安全提示。
        raise NotImplementedError("按服务商 API 实现 NS 更新")


def default_config_candidates() -> list[Path]:
    """默认配置候选位置；显式 --registrar-config 优先于这里。"""
    base = deploy_configs_dir() / "registrars"
    return [
        base / f"{PROVIDER_NAME}_config{suffix}"
        for suffix in (".json", ".csv", ".xlsx")
    ]


def create_provider(config_path: Path | None, account: str) -> ExampleProvider:
    if config_path is None:
        raise RegistrarConfigError(f"{PROVIDER_NAME} 适配器缺少配置文件路径")
    return ExampleProvider(config_path, account)
