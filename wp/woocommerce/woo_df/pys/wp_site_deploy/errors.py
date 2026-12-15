"""部署流程使用的异常类型。

约定：
- ``ConfigError``：配置/表格/参数不可用，属于调用前即可发现的问题。
- ``PreflightError``：预检（SSH、宝塔、外部命令）失败，尚未写入远端。
- ``StageError``：某个部署阶段执行失败，但通常允许其他阶段继续。
"""

from __future__ import annotations


class DeployError(RuntimeError):
    """部署流程的可预期错误基类。"""


class ConfigError(DeployError):
    """配置、域名表或命令行参数不合法。"""


class PreflightError(DeployError):
    """预检失败；此时不应继续写入 Cloudflare、宝塔或远端配置。"""


class StageError(DeployError):
    """单个部署阶段失败。"""
