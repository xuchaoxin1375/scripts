[toc]

## 目的与边界

本目录是批量建站的 API 域名商适配层。目标是把“读取当前 NS、更新域名为指定 NS”从主流程中抽离，使新增支持 API 的域名商时只需新增一个适配器模块，不改动 NS 更新引擎、CLI 与手动兜底逻辑。

当前内置适配器只有 Spaceship（[providers/spaceship.py](providers/spaceship.py)）；新增适配器可从 [providers/_template.py](providers/_template.py) 复制模板开始。没有 API 的域名商不需要适配器，直接走人工改 NS 流程，见 [批量建站总览](../../Readme@批量建站总览@域名商与阶段独立执行.md)。

## 模块组成

| 路径 | 职责 |
| --- | --- |
| [base.py](base.py) | `RegistrarProvider` 契约、`RegistrarDomain` 数据结构、错误类型与 NS 归一化 |
| [engine.py](engine.py) | 与域名商无关的批量 NS 更新：并发、归属探测、dry-run、`manual`/`error` 判定与汇总 |
| [registry.py](registry.py) | 自动发现 `providers/` 模块、注册工厂、解析显式配置与默认配置 |
| [options.py](options.py) | 解析 `--registrar-config NAME=PATH`、`--registrar-account NAME=ACCOUNT` 并合并为 `RegistrarSpec` |
| [providers/](providers/) | 各域名商实现；新增 `<name>.py` 会被自动导入注册 |

## 适配器接口

适配器继承 `RegistrarProvider`，实现两个核心方法：

```python
from collections.abc import Sequence
from wp_site_deploy.registrars.base import (
    RegistrarDomain,
    RegistrarProvider,
)


class ExampleProvider(RegistrarProvider):
    name = "example"
    capabilities = frozenset(
        {"nameservers.read", "nameservers.update", "domains.lookup"}
    )

    def find_domain(self, domain: str) -> RegistrarDomain | None:
        """确认域名归属并返回当前 NS；不属于本域名商返回 None。"""
        ...

    def update_nameservers(
        self,
        domain: str,
        nameservers: Sequence[str],
        *,
        account: str = "",
    ) -> None:
        """把域名 NS 更新为指定主机列表。"""
        ...
```

接口约定：

- **`name`**：小写稳定标识，只能使用小写字母、数字、`_`、`-`，以字母开头；与 `--registrar-config NAME=PATH` 的 `NAME` 一致。
- **`find_domain`**：
  - 确认域名不属于本域名商时返回 `None`，引擎会继续尝试下一个适配器或转为 `manual`；
  - 鉴权失败、限流、网络异常或结果无法判断时**必须抛出异常**，引擎会记 `ns_action=error` 并写入 `errors`，不能吞成 `None`；
  - 返回 `RegistrarDomain(domain, account, nameservers, raw)`，NS 统一交给 `normalize_nameservers` 处理。
- **`update_nameservers`**：只在当前 NS 与目标不一致且非 dry-run 时由引擎调用；实现应幂等、线程安全，不修改传入的 `ZoneState`；失败直接抛异常。
- **`capabilities`**：至少声明读取与写入能力；只读 API 不声明 `nameservers.update`，引擎会把需要修改的域名记为 `manual`。
- **`close`**：可选，释放 HTTP 会话/子客户端；CLI 阶段结束会调用。
- **安全**：日志与异常信息不得包含 API Key、Secret、Token 等凭据。

## 模块导出与配置发现

新增适配器放在 `providers/<name>.py`，按以下约定导出：

| 导出项 | 是否必需 | 说明 |
| --- | --- | --- |
| `create_provider(config_path, account)` | 必需 | 返回已初始化的 `RegistrarProvider`；配置错误抛 `RegistrarConfigError` |
| `PROVIDER_NAME` | 可选 | 缺省取模块文件名 |
| `default_config_candidates()` | 可选 | 返回默认配置候选路径列表；按顺序取第一个存在文件 |

默认配置推荐放在 `deploy_configs/registrars/<name>_config.*`；配置文件格式由适配器自行定义，但应提供模板文件且不得提交真实凭据。Spaceship 为兼容历史用法保留 `spaceship_config.csv` → `domain_accounts/spaceship.csv` → `spaceship_config.json` 的查找顺序。

CLI 指定方式：

- `--registrar-config NAME=PATH`：显式指定某个适配器的配置文件，可重复；
- `--registrar-account NAME=ACCOUNT`：指定账号，可重复；
- `--spaceship-config PATH` 与 `--ss-account ACCOUNT`：Spaceship 兼容选项，等价于 `NAME=spaceship`；
- 未显式指定时，注册表按 `default_config_candidates()` 自动发现已存在的配置；没有任何配置时，`ns` 阶段会把全部域名标记为 `manual`，不会报错中断。

## 结果语义

`registrars.engine.update_nameservers` 维护以下 `ns_action` 取值，并写入 `ZoneState.ns_provider`：

| `ns_action` | 含义 | 是否写入 `errors` |
| --- | --- | --- |
| `updated` | 已通过 API 更新成功 | 否 |
| `unchanged` | 当前 NS 集合与目标一致，未调用更新 | 否 |
| `would-update` | `dry_run=True` 下预计会更新，未提交修改 | 否 |
| `manual` | 未被任何已配置 API 域名商管理，或适配器只读，需人工控制台修改 | 否 |
| `error` | 域名商查询/更新失败（鉴权、网络、限流等） | 是 |
| `skipped` | 目标 NS 不完整，未处理 | 否 |

多域名商查找顺序与错误判定：

- 按配置顺序遍历适配器，命中第一个归属的适配器即停止；
- 某适配器抛出查询错误时继续尝试其他适配器；若后续适配器命中该域名，按命中结果记录；
- 全部未命中且没有查询错误 → `manual`；全部未命中且存在查询错误 → `error`；
- `ns_provider` 记录命中的适配器与账号（如 `spaceship:account1`），人工兜底固定为 `manual`。

## 新增适配器检查清单

- 阅读官方 API 文档并确认认证方式、账号模型、域名归属查询、NS 读取与 NS 更新端点、限流与错误码；
- 实现 `providers/<name>.py`，必要时提供配置模板与 `default_config_candidates()`；
- 对错误分类做明确区分：确认不存在返回 `None`，鉴权/网络/未知错误抛异常；
- 编写离线测试（假客户端覆盖命中、未命中、鉴权失败、更新失败与只读能力）；
- 运行质量检查：

```shell
cd /path/to/woo_df/pys
python -X utf8 -m pytest wp_site_deploy/tests -q
ruff check wp_site_deploy
pyright wp_site_deploy
```

- 预览与实测：先用 `wp_site_stage.py ns --registrar-config <name>=/path/to/config --dry-run`，再执行真实更新；
- 更新 [批量建站总览](../../Readme@批量建站总览@域名商与阶段独立执行.md) 的已接入域名商列表与本目录说明。
