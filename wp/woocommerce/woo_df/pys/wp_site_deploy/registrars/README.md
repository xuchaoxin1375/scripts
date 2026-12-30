[toc]

## 目的与边界

本目录是批量建站的 API 域名商适配层。目标是把“读取当前 NS、更新域名为指定 NS、回读确认、读取或关闭 DNSSEC”从主流程中抽离，使新增支持 API 的域名商时只需新增一个适配器模块，不改动 NS 更新引擎、CLI 与手动兜底逻辑。

适配器行为参考本机 `domain-dashboard` 中已实现或已调研的注册商 API 设计，但本目录是独立的 Python 实现，不依赖 `domain-dashboard` 仓库或 Node 运行时。没有 API 的域名商不需要适配器，直接走人工改 NS 流程，见 [批量建站总览](../../Readme@批量建站总览.md)。

## 内置适配器

当前内置适配器如下，新增适配器可从 [providers/_template.py](providers/_template.py) 复制模板开始：

| 域名商 | 模块 | 默认配置文件与列 | NS 能力与限制 | 写后回读 |
| --- | --- | --- | --- | --- |
| Spaceship | [providers/spaceship.py](providers/spaceship.py) | 兼容 `spaceship_config.csv` → `domain_accounts/spaceship.csv` → `spaceship_config.json`；也支持 XLSX；列 `account,api_key,api_secret` | 多账号批量列表索引、读取与更新；2–6 个；默认每账号 1.0 秒/请求（可用 `SPACESHIP_REQUEST_INTERVAL` 覆盖），索引并发 3 个账号；指定账号时只使用该账号 | 支持，写入后查询确认；响应异常或 422 时先回读对账 |
| Hostinger | [providers/hostinger.py](providers/hostinger.py) | `domain_accounts/hostinger.csv` 或 `hostiginer.csv`；也支持 `deploy_configs/hostiginer.csv`、JSON；列 `account,password,api_token` | 单 Token（Bearer）；列表索引、读取与更新；最多 4 个；默认 0.8 秒/请求 | 支持，写入后查询详情确认；响应异常时先回读对账 |
| NameSilo | [providers/namesilo.py](providers/namesilo.py) | `domain_accounts/namesilo.csv`；也支持 JSON；列 `account,password,api_key` | 单 API Key，统一走 `/apibatch`；列表索引、读取与更新；2–13 个；默认 1.0 秒/请求，同配置账号共享 | 支持，写入后调用 `getDomainInfo` 确认；响应异常时先回读对账 |
| OpenProvider | [providers/openprovider.py](providers/openprovider.py) | `domain_accounts/openprovider.csv`；也支持 JSON；列 `account,password,endpoint` 或 `api_token` | 用户名/密码或 Token；按账号缓存域名列表与 ID；读取与更新 NS；2–6 个；默认 0.5 秒/请求；支持 DNSSEC 状态读取与关闭（仅关闭，不重新开启；关闭前实时读取，原本已关闭时幂等跳过写请求） | 支持，写入后查询详情确认；写入响应异常时先回读对账；DNSSEC 关闭后回读确认，回读失败或仍开启记未确认；`ns_group` 清空与 NS 写入已用内部转移域名批量实测并回读确认，DNSSEC 关闭真实写入仍未实测 |
| Ultahost | [providers/ultahost.py](providers/ultahost.py) | `domain_accounts/ultahost.csv`；也支持 JSON；列 `account,password,api_key` | 单 API Key（`x-api-key`）；列表索引、域名归属查询与更新；2–5 个；默认 1.0 秒/请求 | 不支持（API 不返回当前 NS）；写入请求成功且响应回显与目标一致按成功处理（`updated` 并列明无回读）；请求异常、结果不明或回显不一致记未确认；不自动重发 |
| Wix | [providers/wix.py](providers/wix.py) | `domain_accounts/wix.csv`；也支持 JSON；列 `account,password,api_key,account_id,domains`（`password`/`domains` 忽略） | Account ID + API Key（`Authorization` 为 API Key、`wix-account-id` 为 Account ID）；通过 Premium Assets V2 分页索引、域名归属查询与更新；恰好 2 个；默认 1.0 秒/请求 | 不支持（API 不返回当前 NS，`GET registered-domains` 仍 403）；写入请求成功且响应 `registeredDomain.nameServers` 与目标一致按成功处理（`updated` 并列明无回读）；请求异常、结果不明、回显缺失或不一致记未确认；不自动重发 |

补充说明：

- Wix 的账号配置复用 `domain_accounts/wix.csv`（`account,password,api_key,account_id,domains`），`domains` 列可选且不参与同步；域名归属通过 `POST /premium-assets/v2/premium-assets/query` 自动发现，需要 `Manage Premium Subscriptions` 权限，NS 写入 `PATCH /domains/v1/registered-domains/{domain}` 需要 `Manage Domains` 权限，仅接受恰好 2 个不同 NS（`fieldMask: "nameServers"`）。当前 NS 与写后 `GET` 回读仍因 Wix 平台内部权限返回 403，因此写前按当前 NS 未知处理、不调用 `GET` 回读，写入以响应 `registeredDomain.nameServers` 回显与目标一致按成功处理；必要时可用注册局 RDAP 参考人工核对（可能有延迟，非注册商回读）。
- DNSSEC 当前只有 OpenProvider 提供 API 读取与关闭能力；其他内置适配器未声明 `dnssec.read` / `dnssec.disable`，`dnssec` 阶段会将其域名记为 `manual`，`ns` 阶段对它们保持原有行为。
- 凭据字段只读取需要的列：Hostinger、NameSilo、Ultahost、Wix 的 `password` 列忽略（OpenProvider 的 `password` 用于登录），Wix 的 `domains` 列同样忽略；配置中的密钥不会写入日志、错误信息或结果 CSV。
- 可选的 API 基址覆盖环境变量用于测试或特殊网络：`HOSTINGER_API_BASE`、`NAMESILO_API_BASE`、`OPENPROVIDER_API_BASE`、`ULTAHOST_API_BASE`、`WIX_API_BASE`；Ultahost 专用代理为 `ULTAHOST_PROXY`（未设置时沿用 `requests` 的系统代理环境变量）；Spaceship 节流间隔可用 `SPACESHIP_REQUEST_INTERVAL` 覆盖。
- 显式代理入口：`deploy_defaults.json` 的 `registrars.<name>.proxy`、`--registrar-proxy NAME=URL` 与 `--ultahost-proxy URL`；优先级为命令行 > `ULTAHOST_PROXY` > 部署默认参数 > 系统代理。Ultahost、Hostinger、NameSilo、OpenProvider、Wix 的工厂接受 `proxy` 关键字参数；Spaceship 暂不支持独立代理配置（配置后会直接报错，继续使用系统/环境代理）。
- 自动发现到但无法加载的配置（例如缺少 `api_key`/`api_token`）会在预检阶段输出警告并跳过该域名商，其他可用域名商继续工作；显式通过 `--registrar-config` 指定的配置仍然严格报错。未配置任何 API 域名商的域名按 `manual` 处理。
- OpenProvider 的 `endpoint` 仅允许 `api.openprovider.eu` 与 `api.sandbox.openprovider.nl`，并自动归一为 `https://<host>/v1`；Token 模式与用户名/密码模式二选一。
- OpenProvider 内部转移（`type=INTERNAL_TRANSFER`）会把域名重置为默认 NS 组（常见 `dns-openprovider`，即 `ns1/2/3.openprovider.*`）；域名状态仍可能是 `ACT`，但原自定义 NS 已被覆盖。恢复时需在转移后的账号写入该域名 CF zone 分配的 NS；适配器会同时发送 `ns_group: ""` 清空分组并回读确认，批量恢复前逐域名核对目标 NS，不使用统一默认 NS。

## 模块组成

| 路径 | 职责 |
| --- | --- |
| [base.py](base.py) | `RegistrarProvider` 契约、`RegistrarDomain`、`RegistrarUpdateResult`、`RegistrarDnssecSnapshot`、`RegistrarDnssecResult`、错误类型、NS 归一化与校验 |
| [engine.py](engine.py) | 与域名商无关的批量 NS 更新与 DNSSEC 检查/关闭：并发、归属探测、dry-run、NS 门禁、回读/未确认判定与汇总 |
| [registry.py](registry.py) | 自动发现 `providers/` 模块、注册工厂、解析显式配置与默认配置；默认先 Spaceship 再按名称排序 |
| [options.py](options.py) | 解析 `--registrar-config NAME=PATH`、`--registrar-account NAME=ACCOUNT`、`--registrar-proxy NAME=URL` 并合并为 `RegistrarSpec` |
| [providers/](providers/) | 各域名商实现；新增 `<name>.py` 会被自动导入注册 |
| [providers/_common.py](providers/_common.py) | 配置文件读取、账号归并、HTTP 传输、请求节流/熔断与错误消息脱敏，文件名以下划线开头不被注册 |

## 适配器接口

适配器继承 `RegistrarProvider`，实现两个核心方法：

```python
from collections.abc import Sequence
from wp_site_deploy.registrars.base import (
    RegistrarDomain,
    RegistrarProvider,
    RegistrarUpdateResult,
)


class ExampleProvider(RegistrarProvider):
    name = "example"
    capabilities = frozenset(
        {"nameservers.read", "nameservers.update", "domains.lookup"}
    )
    nameserver_limits = (2, 6)

    def find_domain(self, domain: str) -> RegistrarDomain | None:
        """确认域名归属并返回当前 NS；不属于本域名商返回 None。"""
        ...

    def update_nameservers(
        self,
        domain: str,
        nameservers: Sequence[str],
        *,
        account: str = "",
    ) -> RegistrarUpdateResult | None:
        """把域名 NS 更新为指定主机列表，可返回写后回读结果。"""
        ...
```

接口约定：

- **`name`**：小写稳定标识，只能使用小写字母、数字、`_`、`-`，以字母开头；与 `--registrar-config NAME=PATH` 的 `NAME` 一致。
- **`find_domain`**：
  - 确认域名不属于本域名商时返回 `None`，引擎会继续尝试下一个适配器或转为 `manual`；
  - 鉴权失败、限流、网络异常或结果无法判断时**必须抛出异常**，引擎会记 `ns_action=error` 并写入 `errors`，不能吞成 `None`；
  - 返回 `RegistrarDomain(domain, account, nameservers, raw, nameservers_known)`；无法读取当前 NS 时传 `nameservers_known=False`（如 Ultahost、Wix），此时 `nameservers` 可为空；
  - 域名查询可按账号做线程安全缓存；多账号配置会依次尝试，命中即返回，全部未命中且有账号错误时抛出错误。
- **`update_nameservers`**：只在当前 NS 未知、或当前 NS 与目标不一致且非 dry-run 时由引擎调用；实现应幂等、线程安全，不修改传入的 `ZoneState`；写请求不自动重发，明确拒绝或鉴权/限流错误抛出异常，结果不明时先回读对账。
  - 写入成功并完成回读确认时返回 `RegistrarUpdateResult(verified=True, nameservers=...)`；写请求响应异常（超时/5xx）或返回 422，但回读已确认与目标一致时同样可按 `verified=True` 处理并说明原因；
  - 无回读接口的适配器（如 Ultahost、Wix）在写入请求成功且响应回显与目标一致时，可按约定返回 `RegistrarUpdateResult(verified=True, message=...)` 并标明按成功处理；只有请求异常、结果不明或响应不一致时返回 `verified=False`；
  - 写入请求已受理或结果不明，但无法回读、回读失败或回读不一致时返回 `RegistrarUpdateResult(verified=False, message=...)`，引擎记 `unverified`；
  - 返回 `None` 时，若适配器声明了 `nameservers.read`，引擎会再次调用 `find_domain` 尝试回读；否则记 `unverified`。
- **`capabilities`**：声明 `nameservers.read`、`nameservers.update`、`domains.lookup` 等能力；只读 API 不声明 `nameservers.update`，引擎会把需要修改的域名记为 `manual`；不提供 NS 读取能力的适配器（如 Ultahost、Wix）不声明 `nameservers.read`。支持 DNSSEC 的适配器额外声明 `dnssec.read` / `dnssec.disable`。
- **DNSSEC 可选接口**：实现 `read_dnssec(domain, *, account="") -> RegistrarDnssecSnapshot` 与 `disable_dnssec(domain, *, account="") -> RegistrarDnssecResult`；`status` 取 `enabled` / `disabled` / `unknown`，字段缺失或冲突按保守规则归为 `enabled` 或 `unknown`。`disable_dnssec` 必须先实时读取状态：已关闭时返回 `verified=True, changed=False` 且不发出写请求；仅在 `enabled` / `unknown` 时写入并回读，只有回读明确 `disabled` 才返回 `verified=True, changed=True`；写请求被上游拒绝时抛异常，网络超时等结果不确定或回读失败/不一致时返回 `verified=False` 与安全提示，不自动重试。接口与日志不得输出 DNSKEY 公钥全文或凭据。
- **`nameserver_limits`**：目标 NS 数量范围，默认 `(2, 6)`；引擎在调用更新前校验，超出范围记为 `error`。适配器实现也应在更新入口再次校验数量与重复项（可使用 `validate_nameservers`）。
- **`close`**：可选，释放 HTTP 会话/子客户端；CLI 阶段结束会调用。
- **安全**：日志与异常信息不得包含 API Key、Secret、Token 等凭据；请求 URL 中带 key 的协议（如 NameSilo）不得把 URL 拼入错误消息。

### 节流、重试与熔断

[providers/_common.py](providers/_common.py) 提供 `RequestGuard`、`guarded_read`、`guarded_call`、`DomainCache`、`HttpTransport` 与 `lookup_cached`，供新适配器复用：

- **按账号节流**：`RequestGuard` 为每个账号串行化请求并控制最小间隔；Spaceship 默认 1.0 秒、Hostinger 0.8 秒、NameSilo 1.0 秒且同配置账号共享、OpenProvider 0.5 秒、Ultahost 1.0 秒、Wix 1.0 秒。不同账号可并行，但同一账号不会并发发出多个请求。
- **读请求重试**：`guarded_read` 只用于幂等读请求（列表、详情、状态读取）。连接错误或 429 最多重试 2 次，遵守响应中的 `Retry-After`/`reset`；等待超过 10 秒或重试耗尽时不再自动重试并触发账号熔断。401/403、明确的业务错误和 `retryable=False` 的连接错误不重试。
- **写请求不自动重发**：`guarded_call` 用于更新、创建与登录等写操作；遇到超时/5xx 结果不明时先回读（若适配器支持），回读一致才确认成功，否则返回 `verified=False` 记为 `unverified`；无回读接口的 Ultahost 与回读仍为 403 的 Wix 在请求成功且响应回显一致时按成功处理；429/401/403 记 `error` 并按账号熔断，不再继续请求该账号。Spaceship 底层 `APIClient` 的自动重试在适配器内关闭，统一由上述策略控制。
- **批量列表索引**：Spaceship 首次查询时按允许账号（默认全部，指定账号时仅该账号）并发 3 个线程拉取一次域名列表并缓存，后续域名在本地匹配；Hostinger、NameSilo、OpenProvider、Ultahost、Wix 同样按账号缓存域名集合或列表，命中归属后才请求详情，避免逐个域名对全部账号做详情探测。
- **熔断状态**：认证失败（`RegistrarAuthError`）或限流（`RegistrarRateLimitError`）会触发该账号在本次运行内熔断，后续调用立即抛出同类错误，不再请求上游；其他账号与域名商仍会继续尝试。
- **输出摘要**：适配器可通过 `describe()` 返回不含凭据的账号数、节流间隔等摘要，引擎启动日志与结果汇总会显示 `API 域名商=...` 与 `NS 处理来源=...`。
- 测试时可通过构造参数 `transport=...` 与 `request_interval=0.0` 注入假传输并禁用等待。

## 模块导出与配置发现

新增适配器放在 `providers/<name>.py`，按以下约定导出：

| 导出项 | 是否必需 | 说明 |
| --- | --- | --- |
| `create_provider(config_path, account)` | 必需 | 返回已初始化的 `RegistrarProvider`；配置错误抛 `RegistrarConfigError` |
| `PROVIDER_NAME` | 可选 | 缺省取模块文件名 |
| `default_config_candidates()` | 可选 | 返回默认配置候选路径列表；按顺序取第一个存在文件 |

默认配置发现复用 `deploy_configs_dir()`（由 `DESKTOP` 或 `DEPLOY_CONFIGS` 决定），按以下顺序查找：

- `domain_accounts/<name>.csv` 与 `domain_accounts/<name>.json`（与 `domain-dashboard` 共用账号目录；Hostinger 额外兼容 `hostiginer.csv`）；
- `deploy_configs/<name>_config.csv`、`deploy_configs/registrars/<name>_config.csv` 与对应 `.json`；
- Spaceship 为兼容历史用法保留 `spaceship_config.csv` → `domain_accounts/spaceship.csv` → `spaceship_config.json` 的查找顺序；
- 所有内置适配器也支持在 `deploy_configs/registrars/` 或 `domain_accounts/` 放置 JSON 配置；CSV 表头会归一化（忽略大小写、空格与符号，如 `api_key` 与 `apiKey` 等价）。

CLI 指定方式：

- `--registrar-config NAME=PATH`：显式指定某个适配器的配置文件，可重复；
- `--registrar-account NAME=ACCOUNT`：指定账号，可重复；不指定时多账号配置会依次尝试全部账号；
- `--spaceship-config PATH` 与 `--ss-account ACCOUNT`：Spaceship 兼容选项，等价于 `NAME=spaceship`；
- 未显式指定时，注册表按 `default_config_candidates()` 自动发现已存在的配置；显式配置先于自动发现、且决定该域名商最先尝试；自动发现顺序默认 Spaceship 优先，其余按名称排序；没有任何配置时，`ns` 阶段会把全部域名标记为 `manual`（无注册商提示时为 `no-api-provider`；若主表已标明已接入的注册商则为 `provider-not-configured`，标明未接入注册商则为 `registrar-not-integrated`），不会报错中断。

## 结果语义

`registrars.engine.update_nameservers` 维护以下 `ns_action` 取值，并写入 `ZoneState.ns_provider`：

| `ns_action` | 含义 | 是否写入 `errors` |
| --- | --- | --- |
| `updated` | 已通过 API 更新成功并确认（回读一致，或适配器确认请求成功且响应一致，如 Ultahost、Wix 无回读） | 否 |
| `unchanged` | 当前 NS 已明确且与目标一致，未调用更新 | 否 |
| `would-update` | `dry_run=True` 下预计会更新（当前 NS 未知时也按待更新预览），未提交修改 | 否 |
| `blocked` | 域名商声明支持 DNSSEC 读取且状态为 `enabled` 或 `unknown`，未显式使用 `--allow-dnssec-risk` 时阻止更新 NS；`dnssec_status` 记录观察到的状态 | 是 |
| `unverified` | 写入请求结果不明、无法确认成功，或回读/响应不一致，需要人工核对 | 是（提示信息，退出码非 0） |
| `manual` | 未被任何已配置 API 域名商管理，或适配器只读，需人工控制台修改；原因写入 `ns_manual_reason`，并自动生成 `<结果名>-manual-ns.csv` 待办清单 | 否 |
| `error` | 域名商查询/更新失败（鉴权、网络、限流、NS 数量限制、DNSSEC 状态读取失败等） | 是 |
| `skipped` | 目标 NS 不完整，未处理 | 否 |

多域名商查找顺序与错误判定：

- 按配置顺序遍历适配器，命中第一个归属的适配器即停止；
- 某适配器抛出查询错误时继续尝试其他适配器；若后续适配器命中该域名，按命中结果记录；
- 全部未命中且没有查询错误 → `manual`；全部未命中且存在查询错误 → `error`；
- `ns_provider` 记录命中的适配器与账号（如 `hostinger:acc1`），人工兜底固定为 `manual`；
- `ns_manual_reason` 区分 manual 原因：`registrar-not-integrated`（主表注册商不在已注册适配器中，如 `westcn` 西部数码）、`provider-not-configured`（已注册适配器但本次未加载可用配置）、`account-not-covered`（适配器已配置但当前账号未找到域名）、`no-api-provider`（未配置任何 API 域名商且无注册商提示）、`unmatched-provider`（无注册商提示且未命中任何已配置适配器）、`read-only-provider`（命中适配器但不声明 `nameservers.update`）；
- 本工作流未接入适配器的常见注册商可在统一主表 `注册商` 列直接填写（如 `西部数码`/`west.cn` → `westcn`、`Truehost`、`GoDaddy`、`Namecheap`、`阿里云`、`腾讯云`）；其他未接入名称可在 `site_table.json` 的 `registrars` 中映射为自定义标识，程序会按 manual 待办处理，不代表新增 API 适配器；
- 命中声明 `dnssec.read` 的适配器且 NS 需要变更时，先读取 DNSSEC 状态：`disabled` 才继续，`enabled` / `unknown` 默认记 `blocked`；仅 `--allow-dnssec-risk` 显式放行后才继续更新 NS，并在 `dnssec_status` 记录风险状态。NS 已一致（`unchanged`）时不触发 DNSSEC 检查。

## DNSSEC 检查与关闭

`wp_site_stage.py dnssec` 读取与 `ns` 相同的 NS 表，默认只读检查；`--disable` 才执行关闭。当前只有 OpenProvider 实现 DNSSEC API；未命中任何适配器或适配器未声明能力的域名记 `manual`。关闭采用幂等语义：先实时读取详情，原本已关闭的域名不发写请求；仅 `enabled` / `unknown` 才调用 `PUT /v1/domains/{id}` 提交 `{is_dnssec_enabled: false, dnssec_keys: []}`，随后 `GET` 回读详情，只有回读明确 `disabled` 才确认成功。关闭后需等待 DS 缓存过期（常见 24–48 小时）再更新 NS，不能用 `dnssec --disable` 后立即改 NS。DNSSEC 关闭、NS 门禁与独立阶段的完整先后关系见 [批量建站总览](../../Readme@批量建站总览.md) 的“并行与串行依赖”。

```mermaid
flowchart TB
    A["实时读取 DNSSEC 状态"] --> B{"状态"}
    B -->|disabled| C["unchanged<br>不发写请求"]
    B -->|enabled 或 unknown| D{"显式 --disable？"}
    D -->|否| E["would-disable<br>仅报告"]
    D -->|是| F["PUT 关闭并 GET 回读"]
    F -->|回读 disabled| G["disabled"]
    F -->|拒绝或读取失败| H["error"]
    F -->|回读失败或不一致| U["unverified"]
```

`registrars.engine.process_dnssec` 维护 `dnssec_action`、`dnssec_provider` 与 `dnssec_status`：

| `dnssec_action` | 含义 | 是否写入 `errors` |
| --- | --- | --- |
| `disabled` | `--disable` 模式下本次关闭并回读确认 | 否 |
| `unchanged` | 原本已关闭（只读检查或 `--disable` 下均不发写请求） | 否 |
| `would-disable` | 只读检查模式下状态为 `enabled` 或 `unknown`，预计需要关闭，未修改 | 否 |
| `unverified` | 关闭请求已提交，但无法回读或回读仍非 `disabled`，需要人工核对 | 是 |
| `manual` | 未被已配置 API 域名商管理，或适配器未提供 DNSSEC 能力 | 否 |
| `error` | 域名商查询、DNSSEC 状态读取或关闭被拒绝/失败 | 是 |
| `skipped` | 目标 NS 不完整，未处理 | 否 |

`dnssec_status` 记录该阶段观察到的当前状态（`enabled` / `disabled` / `unknown`），`dnssec_provider` 记录命中的适配器与账号（人工兜底为 `manual`）。

## 新增适配器检查清单

- 阅读官方 API 文档并确认认证方式、账号模型、域名归属查询、NS 读取与 NS 更新端点、NS 数量限制、限流与错误码；
- 实现 `providers/<name>.py`，必要时提供配置模板与 `default_config_candidates()`；
- 对错误分类做明确区分：确认不存在返回 `None`，鉴权/网络/未知错误抛异常；
- 实现写后回读并正确返回 `RegistrarUpdateResult`；无法回读时不要返回已验证；
- 如服务商支持 DNSSEC 读取或关闭，声明 `dnssec.read` / `dnssec.disable` 并实现可选接口：关闭前实时读取、已关闭幂等跳过、写入后回读确认，无法确认时返回 `verified=False`；
- 接入账号级限速与认证/限流熔断（可复用 `_common.py` 的 `RequestGuard`、`guarded_read`、`guarded_call`），读请求有界重试、写请求不自动重发，避免默认并发压垮上游；
- 接入账号级域名列表缓存/索引，避免每个域名都对全部账号发详情请求；多账号探测失败时保留错误信息，不把未知归属误判为 `manual`；
- 编写离线测试（假传输/假客户端覆盖命中、未命中、鉴权失败、更新失败、回读不一致、读请求重试、写请求结果不明回读对账、只读能力与 DNSSEC 幂等/回读）；
- 运行质量检查：

```shell
cd /path/to/woo_df/pys
python -X utf8 -m pytest wp_site_deploy/tests -q
ruff check wp_site_deploy
pyright wp_site_deploy
```

- 预览与实测：先用 `wp_site_stage.py ns --registrar-config <name>=/path/to/config --dry-run`，再执行真实更新；支持 DNSSEC 的适配器先用 `wp_site_stage.py dnssec --ns-table /path/to/domains_nameservers.csv` 只读检查，再考虑 `--disable`；
- 更新 [批量建站总览](../../Readme@批量建站总览.md) 的已接入域名商列表与本目录说明。
