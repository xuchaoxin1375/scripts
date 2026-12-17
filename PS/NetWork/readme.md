# NetWork 模块

本模块提供网络发现与共享设置、连通性测试、网卡与 IP 地址查询、公网出口 IP 查询以及图片上传等命令。其中 `Get-PublicIPInfo` 用于查询当前公网出口 IP 及其归属地、运营商、ASN 等信息，采用多数据源并发竞速策略，支持策略选择、数据源筛选、代理环境变量识别与代理控制，以及逐来源诊断。

## 公网出口 IP 查询：`Get-PublicIPInfo`

`Get-PublicIPInfo` 回答三个问题：当前公网出口 IP 是什么、该 IP 的归属地、运营商与 ASN 是什么、指定 IP 的归属地是什么。命令只进行只读 HTTP 请求，不修改系统配置，也不写入任何文件。

### 工作模式

| 模式 | 触发方式 | 数据源 | 结果 |
| --- | --- | --- | --- |
| 当前出口（默认） | `Get-PublicIPInfo`，可配合 `-AddressFamily`、`-Source`、`-Strategy` 等 | 出口 IP 与归属地数据源（并发） | 一个或多个 `Cxxu.PublicIPInfo` 对象 |
| 指定 IP | `Get-PublicIPInfo -IP <地址>` 或 `Get-PublicIPInfo <地址>` | 归属地数据源（并发） | 一个 `Cxxu.PublicIPInfo` 对象，`Source` 为“指定 IP” |
| 逐来源诊断 | 任一模式加 `-ShowAll` | 所选数据源（全部等待到超时或返回） | 每个数据源一个 `Cxxu.PublicIpSourceResult` 对象，含失败原因与各自代理 |
| JSON 输出 | 任一模式加 `-Json` | 同原模式 | JSON 字符串；多个结果时为 JSON 数组 |

### 参数

| 参数 | 默认值 | 说明与互斥关系 |
| --- | --- | --- |
| `-IP` | 无 | 指定要查询归属地的 IPv4 或 IPv6 地址，可按位置省略参数名传入。指定本参数时不访问出口 IP 数据源，且 `-AddressFamily` 不生效（两个参数分属不同参数集，不能同时使用）。地址格式不合法时立即报错，不发起网络请求。 |
| `-AddressFamily` | `Auto` | 要查询的出口地址族，可选 `Auto`、`IPv4` 或 `IPv6`。`Auto` 接受最先返回的有效出口地址，双栈网络下可能是 IPv6 或 IPv4；指定 `IPv4` 或 `IPv6` 时，返回地址族不符的数据源会被跳过。可传入多个值（如 `-AddressFamily IPv4,IPv6`），命令依次查询并分别返回结果；某个地址族没有可用出口时给出警告并继续处理其他地址族。仅在当前出口模式下有效。 |
| `-Source` | 全部适用数据源 | 只使用指定的数据源，可选 `ipip.net`、`cip.cc`、`ip-api.com`、`ipwho.is`、`ip.sb`、`ipinfo.io`，可传入多个值。`ipip.net` 仅支持当前出口模式，与 `-IP` 同时使用会直接报错。 |
| `-Strategy` | `Balanced` | 结果选择策略，可选 `Fast`、`Balanced`、`Full`。各策略的行为见下文“策略与数据源”。 |
| `-TimeoutSec` | `3` | 并发查询的整体超时时间，单位秒，取值范围 1 到 60。所有请求同时发出并共享该截止时间，因此最坏耗时不超过该值；`-ShowAll` 下也作为等待全部数据源的上限。 |
| `-GraceMs` | `200` | `Balanced` 策略下部分结果返回后继续等待完整结果的额外宽限时间，单位毫秒，取值范围 0 到 5000。`Fast` 与 `Full` 策略不使用本参数。 |
| `-Proxy` | 无 | 指定代理地址，例如 `http://127.0.0.1:7890`；可包含用户名与口令（如 `http://user:pass@127.0.0.1:7890`），输出中会自动隐藏口令。与 `-UseEnvProxy`、`-NoProxy` 互斥。 |
| `-UseEnvProxy` | 关闭 | 强制按 `HTTP_PROXY`、`HTTPS_PROXY`、`ALL_PROXY` 环境变量代理请求，并遵循 `NO_PROXY` 直连规则；未设置代理环境变量时全部按直连处理。与 `-Proxy`、`-NoProxy` 互斥。 |
| `-NoProxy` | 关闭 | 忽略系统代理与环境变量代理，强制直连。与 `-Proxy`、`-UseEnvProxy` 互斥。 |
| `-ShowAll` | 关闭 | 不提前结束竞速，等待全部候选数据源返回（不超过 `-TimeoutSec`），逐个输出每个数据源的结果、失败原因与各自使用的代理。 |
| `-Json` | 关闭 | 输出 JSON 字符串而不是对象，便于脚本或其他程序消费。 |

### 策略与数据源

`-Strategy` 控制结果选择方式：

| 策略 | 行为 | 适用场景 |
| --- | --- | --- |
| `Fast` | 最先返回的有效结果立即胜出，不等完整字段 | 对延迟最敏感，只需要 IP、归属地与运营商 |
| `Balanced`（默认） | 完整结果先到立即胜出；部分结果先到则暂存并继续等待 `-GraceMs` 毫秒，宽限期内收到完整结果则采用完整结果，否则返回部分结果 | 兼顾速度与字段完整度 |
| `Full` | 只接受完整结果，最长等待到 `-TimeoutSec` 截止；截止时仍无完整结果则返回已暂存的部分结果 | 必须取得 ASN、时区与经纬度，可接受更长等待 |

完整结果指包含归属地、运营商或组织、ASN、时区与经纬度的结果；部分结果只包含中文归属地与运营商，返回部分结果时其余字段为 `$null`。

所有候选数据源在命令启动时**同时发起请求**，不按顺序逐个等待；请求失败、响应解析失败或返回的地址族与 `-AddressFamily` 不符时忽略该数据源，其余数据源不受影响。当前出口模式的数据源如下，每个数据源一次响应同时给出出口 IP 与归属地信息：

| 数据源（`Source`） | 地址 | 结果类型 | 说明 |
| --- | --- | --- | --- |
| `ipip.net` | `https://myip.ipip.net/json` | 部分（中文） | 国内线路响应快，返回 IP、国家/省/市/区与运营商 |
| `cip.cc` | `https://cip.cc` | 部分（中文） | 返回 IP、中文归属地与运营商 |
| `ip-api.com` | `http://ip-api.com/json/?lang=zh-CN&fields=...` | 完整（中文） | 返回 IP、中文归属地、运营商、组织、ASN、时区与经纬度；免费端点仅支持 HTTP |
| `ipwho.is` | `https://ipwho.is/?lang=zh-CN` | 完整（中文） | 返回 IP、中文归属地、运营商、ASN、时区与经纬度 |
| `ip.sb` | `https://api.ip.sb/geoip` | 完整（英文） | 返回 IP、归属地、运营商、ASN、时区与经纬度 |
| `ipinfo.io` | `https://ipinfo.io/json` | 完整（英文） | 返回 IP、归属地、组织（含 ASN）、时区与经纬度，运营商字段为空 |

指定 IP 模式的数据源为 `ip-api.com`、`ipwho.is`、`ip.sb`、`ipinfo.io`、`cip.cc`，地址中的 `{ip}` 替换为目标地址。

不同数据源在不同网络环境下返回的出口 IP 可能不同：双栈网络中部分数据源经 IPv6 连接、部分经 IPv4 连接；代理分流规则也可能让国内数据源直连、国外数据源走代理。需要核对来源差异时使用 `-ShowAll`，或通过 `-Source` 指定单个数据源配合代理参数分别验证。

### 代理环境变量与代理控制

命令按以下规则决定请求是否走代理，并在输出对象的 `ProxyMode`、`Proxy`、`ProxyEnv`、`ProxyHint` 字段中给出说明：

| 模式（`ProxyMode`） | 触发方式 | 请求路径 |
| --- | --- | --- |
| `Auto`（默认） | 不传代理参数 | 检测到 `HTTP_PROXY`、`HTTPS_PROXY` 或 `ALL_PROXY` 时，按环境变量代理请求（与 `curl` 行为一致）；未检测到时按系统默认方式请求 |
| `Env` | `-UseEnvProxy` | 强制按环境变量代理请求；未设置代理环境变量时全部直连 |
| `Direct` | `-NoProxy` | 忽略系统代理与环境变量代理，强制直连 |
| `Custom` | `-Proxy <地址>` | 全部请求经指定代理发出 |

环境变量解析规则（`Auto` 与 `Env` 模式）：

- 同时兼容大写与小写变量名（如 `HTTPS_PROXY` 与 `https_proxy`），优先使用大写。
- 访问 `https://` 地址时使用 `HTTPS_PROXY`，访问 `http://` 地址时使用 `HTTP_PROXY`，对应变量缺失时回退到 `ALL_PROXY`。
- `NO_PROXY` 按逗号分隔匹配，支持 `*`、精确主机名、域名后缀（如 `.example.com` 或 `example.com` 匹配其子域）以及 `host:port`；命中的主机直连，并在 `Proxy` 字段标注“直连（命中 NO_PROXY）”。
- 代理地址未写协议时按 `http://` 处理；地址中携带的用户名与口令会用于代理认证，并在 `ProxyEnv`、`Proxy`、`ProxyHint` 中统一替换为 `***@`，不会明文输出。

`ProxyEnv` 字段列出检测到的环境变量摘要（无则为空），`Proxy` 字段记录本次取得结果的数据源实际使用的代理或直连方式，`ProxyHint` 给出面向当前模式的提示与可执行建议（如改用 `-NoProxy` 或 `-Proxy`）。通过代理访问时，部分数据源可能超时或被代理规则分流，导致不同数据源看到的出口 IP 不一致；此时可用 `-ShowAll` 查看每个数据源各自的代理与结果，或用 `-NoProxy` 与默认模式对比。

### 诊断模式：`-ShowAll`

`-ShowAll` 不提前结束竞速，等待所选数据源全部返回或到达 `-TimeoutSec`，每个数据源输出一个 `Cxxu.PublicIpSourceResult` 对象，字段如下：

| 字段 | 含义 |
| --- | --- |
| `Source` | 数据源名 |
| `Success` | 该数据源是否返回有效结果 |
| `IP`、`AddressFamily` | 该数据源返回的出口 IP 或目标 IP 及其地址族 |
| `Location`、`Country`、`Province`、`City` | 归属地信息 |
| `ISP`、`ASN`、`Organization`、`Timezone`、`Latitude`、`Longitude` | 运营商、ASN、组织、时区与经纬度（部分数据源可能为空） |
| `Proxy` | 该数据源本次使用的代理或直连方式 |
| `ElapsedMs` | 该数据源从发起到返回的耗时（毫秒） |
| `Error` | 失败原因；成功时为空 |
| `ProxyMode`、`ProxyEnv`、`ProxyHint` | 与普通模式相同的代理提示字段 |

`-ShowAll` 模式下所有数据源都失败时只给出警告，不抛出终止错误，便于逐项查看失败原因。

### 输出字段

`Get-PublicIPInfo` 普通模式向成功流输出 `PSTypeName` 为 `Cxxu.PublicIPInfo` 的对象，属性如下：

| 字段 | 含义 | 说明 |
| --- | --- | --- |
| `IP` | 公网出口 IP 或指定 IP | 规范化的 IPv4 或 IPv6 地址文本 |
| `AddressFamily` | 地址族 | `IPv4` 或 `IPv6`（`-AddressFamily Auto` 时为实际返回的地址族） |
| `Source` | 提供结果的数据源名 | 指定 IP 模式下为“指定 IP” |
| `Location` | 中文或英文归属地 | 形如“中国 福建 莆田”；部分结果同样包含本字段 |
| `Country`、`Province`、`City` | 国家、省份、城市 | 由数据源提供，或由中文归属地拆分 |
| `ISP` | 运营商 | 如“电信”“谷歌公司DNS服务器”；`ipinfo.io` 不提供本字段 |
| `ASN` | 自治系统号 | 形如 `AS4134`；部分结果为空 |
| `Organization` | 网络组织名称 | 如 `CHINANET FUJIAN PROVINCE NETWORK`；部分结果为空 |
| `Timezone` | 时区 | 如 `Asia/Shanghai`；部分结果为空 |
| `Latitude`、`Longitude` | 纬度、经度 | 来自归属地数据源，仅表示城市级大致位置；部分结果为空 |
| `GeoSource` | 提供归属地信息的数据源名 | 与 `Source` 相同 |
| `ElapsedMs` | 本次查询耗时 | 单位毫秒，从发起请求到取得结果 |
| `QueriedAt` | 查询时间 | 格式 `yyyy-MM-dd HH:mm:ss` |
| `ProxyMode` | 代理模式 | `Auto`、`Env`、`Direct` 或 `Custom` |
| `Proxy` | 本次结果实际使用的代理 | 如 `http://127.0.0.1:7890`、“直连”、“直连（命中 NO_PROXY）”、“系统默认” |
| `ProxyEnv` | 检测到的代理环境变量摘要 | 口令已隐藏；未检测到时为空 |
| `ProxyHint` | 代理提示 | 说明环境变量是否生效以及如何切换代理方式；无相关提示时为空 |

### 失败表现与排障

- 所有数据源均失败或在 `-TimeoutSec` 内未返回时，命令抛出终止错误并列出各数据源的失败原因；请检查网络连接、DNS 与代理设置后重试，或使用 `-IP <地址>` 直接查询指定 IP 的归属地。
- 代理地址不可用或代理拒绝连接时，失败原因中会出现连接被拒绝或超时信息；可先用 `-NoProxy` 确认直连是否正常，再用 `-Proxy` 指定可用代理。
- 同时查询多个地址族时，若某个地址族失败而其他地址族成功，命令给出警告并返回成功的结果，不中断整个查询。
- 返回对象缺少 `ASN`、`Timezone` 等字段并不表示失败，而是当前策略下最先返回的是部分结果（`ipip.net`、`cip.cc`）；可改用 `-Strategy Full`、增大 `-GraceMs`，或用 `-Verbose` 确认完整数据源是否超时或被跳过。
- 添加 `-Verbose` 可查看被跳过、失败或超时的数据源记录，包括失败原因、地址族不符与响应解析失败。
- 不同数据源或不同时间查到的 IP 不一致时，常见原因包括代理客户端按域名分流、IPv4 与 IPv6 出口不同、代理节点存在多个出口或负载均衡；可使用 `-ShowAll` 查看各来源的实际结果与代理，用 `-AddressFamily IPv4,IPv6` 对比双栈出口，或用 `-NoProxy` 与默认模式对比直连与代理路径。

### 示例

```powershell
# 查询当前公网出口 IP 及归属地、运营商、ASN 等信息
# 默认 Auto：检测到 HTTP_PROXY/HTTPS_PROXY/ALL_PROXY 时按环境变量代理请求，并在 ProxyEnv/ProxyHint 中提示
Get-PublicIPInfo

# 以最低延迟返回最先到达的有效结果（可能缺少 ASN、时区与经纬度）
Get-PublicIPInfo -Strategy Fast

# 只接受完整结果，最长等待 5 秒；截止时无完整结果才回退到部分结果
Get-PublicIPInfo -Strategy Full -TimeoutSec 5

# 仅使用国内线路最快的 ipip.net 数据源
Get-PublicIPInfo -Source ipip.net

# 仅使用 ip-api.com 获取完整中文结果
Get-PublicIPInfo -Source ip-api.com -Strategy Full

# 对比全部数据源的出口 IP、字段完整度、耗时、代理与失败原因
Get-PublicIPInfo -ShowAll

# 强制直连，忽略系统代理与环境变量代理
Get-PublicIPInfo -NoProxy

# 强制按环境变量代理请求（未设置代理环境变量时全部直连）
Get-PublicIPInfo -UseEnvProxy

# 通过指定代理仅查询 ip-api.com
Get-PublicIPInfo -Proxy http://127.0.0.1:7890 -Source ip-api.com

# 明确查询 IPv4 或 IPv6 出口
Get-PublicIPInfo -AddressFamily IPv4
Get-PublicIPInfo -AddressFamily IPv6

# 同时查询 IPv4 与 IPv6 出口，分别返回两个结果对象
Get-PublicIPInfo -AddressFamily IPv4, IPv6

# 查询指定 IP 的归属地信息，不访问出口 IP 数据源
Get-PublicIPInfo 8.8.8.8

# 以 JSON 字符串输出指定 IPv6 地址的归属地信息
Get-PublicIPInfo -IP 2400:3200::1 -Json

# 查看各数据源被跳过、失败或超时的记录
Get-PublicIPInfo -Verbose
```

### 使用注意

- 延迟调节：默认 `-Strategy Balanced` 在部分结果先返回时最多多等 `-GraceMs`（默认 200 毫秒）以换取完整字段；对延迟极敏感时用 `-Strategy Fast`，对字段完整性要求高时用 `-Strategy Full` 或更大的 `-TimeoutSec`。
- 代理选择：默认 `Auto` 模式会让本命令与 `curl` 一样优先使用 `HTTP_PROXY`、`HTTPS_PROXY`、`ALL_PROXY` 环境变量；若希望忽略这些变量，请显式加 `-NoProxy`。
- 隐私：数据源与代理能够看到请求来源 IP 与请求头；命令不会向第三方接口发送本机内网地址、账号或密钥等敏感信息，输出中的代理口令会被隐藏。
- 免费额度：在线接口存在频率限制（如 `ip-api.com` 免费端点 45 次/分钟、IPIP 免费接口每天 50 次），请勿在循环中高频调用；`-ShowAll` 会同时请求全部所选数据源。
- 精度预期：归属地通常只到城市级，移动网络、代理、VPN、CDN 与企业出口都会造成偏移，不可用于精确定位。
- 地址族：默认 `Auto` 返回最先到达的出口地址；需要固定核对 IPv4 或 IPv6 出口时显式指定 `-AddressFamily`。

## 模块内其他命令

| 命令 | 用途 |
| --- | --- |
| `Set-NetworkDiscovery` | 开启或关闭网络发现防火墙规则 |
| `Set-NetworkFileAndPrinterSharing` | 开启或关闭文件和打印机共享防火墙规则 |
| `Get-SmbSessionMainInfo` | 列出 SMB 会话的客户端计算机名与用户名 |
| `Get-IPAddressMainInfo` | 按网卡分组列出本机 IP 地址 |
| `Get-IPAddressOfPhysicalAdapter` | 列出物理网卡的 IPv4 或 IPv6 地址 |
| `Get-NetAdapterMainInfo` | 列出网卡名称、描述、MAC 地址与状态 |
| `NetWorkAccessbility`、`curlBD`、`pingBD`、`pingGG` | 连通性测试快捷命令 |
| `pushToAndroid`、`upload_pubKey`、`uploadPicMarkdown`、`https3w_start`、`Set-HostsFile`、`code_proxy` | 个人日常快捷操作 |
