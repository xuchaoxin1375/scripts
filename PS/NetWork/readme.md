# NetWork 模块

本模块提供网络发现与共享设置、连通性测试、网卡与 IP 地址查询、公网出口 IP 查询以及图片上传等命令。其中 `Get-PublicIPInfo` 用于查询当前公网出口 IP 及其归属地、运营商、ASN 等信息，采用多数据源并发竞速策略，面向国内网络环境优先使用国内可访问的数据源。

## 公网出口 IP 查询：`Get-PublicIPInfo`

`Get-PublicIPInfo` 回答三个问题：当前公网出口 IP 是什么、该 IP 的归属地、运营商与 ASN 是什么、指定 IP 的归属地是什么。命令只进行只读 HTTP 请求，不修改系统配置，也不写入任何文件。

### 工作模式

| 模式 | 触发方式 | 数据源 | 结果 |
| --- | --- | --- | --- |
| 当前出口（默认） | `Get-PublicIPInfo`，可配合 `-AddressFamily`、`-GraceMs` | 出口 IP 与归属地数据源（并发） | 一个或多个 `Cxxu.PublicIPInfo` 对象 |
| 指定 IP | `Get-PublicIPInfo -IP <地址>` 或 `Get-PublicIPInfo <地址>` | 归属地数据源（并发） | 一个 `Cxxu.PublicIPInfo` 对象，`Source` 为“指定 IP” |
| JSON 输出 | 上述任一模式加 `-Json` | 同原模式 | JSON 字符串；查询多个地址族时为 JSON 数组 |

### 参数

| 参数 | 默认值 | 说明与互斥关系 |
| --- | --- | --- |
| `-IP` | 无 | 指定要查询归属地的 IPv4 或 IPv6 地址，可按位置省略参数名传入。指定本参数时不访问出口 IP 数据源，且 `-AddressFamily` 不生效（两个参数分属不同参数集，不能同时使用）。地址格式不合法时立即报错，不发起网络请求。 |
| `-AddressFamily` | `Auto` | 要查询的出口地址族，可选 `Auto`、`IPv4` 或 `IPv6`。`Auto` 接受最先返回的有效出口地址，双栈网络下可能是 IPv6 或 IPv4；指定 `IPv4` 或 `IPv6` 时，返回地址族不符的数据源会被跳过。可传入多个值（如 `-AddressFamily IPv4,IPv6`），命令依次查询并分别返回结果；某个地址族没有可用出口时给出警告并继续处理其他地址族。仅在当前出口模式下有效。 |
| `-TimeoutSec` | `3` | 并发查询的整体超时时间，单位秒，取值范围 1 到 60。所有请求同时发出并共享该截止时间，因此最坏耗时不超过该值。 |
| `-GraceMs` | `200` | 部分结果返回后继续等待完整结果的额外宽限时间，单位毫秒，取值范围 0 到 5000。设为 `0` 时最先返回的有效结果立即胜出，延迟最低；调大可在完整数据源较慢时提高取得 ASN、时区与经纬度的概率。 |
| `-Json` | 关闭 | 输出 JSON 字符串而不是对象，便于脚本或其他程序消费。 |

### 并发竞速与故障转移

所有候选数据源在命令启动时**同时发起请求**，不按顺序逐个等待；请求失败、响应解析失败或返回的地址族与 `-AddressFamily` 不符时忽略该数据源，其余数据源不受影响。

当前出口模式的数据源如下，每个数据源一次响应同时给出出口 IP 与归属地信息：

| 数据源（`Source`） | 地址 | 结果类型 | 说明 |
| --- | --- | --- | --- |
| `ipip.net` | `https://myip.ipip.net/json` | 部分（中文） | 国内线路响应最快，返回 IP、国家/省/市/区与运营商 |
| `cip.cc` | `https://cip.cc` | 部分（中文） | 返回 IP、中文归属地与运营商 |
| `ip-api.com` | `http://ip-api.com/json/?lang=zh-CN&fields=...` | 完整（中文） | 返回 IP、中文归属地、运营商、组织、ASN、时区与经纬度；免费端点仅支持 HTTP |
| `ipwho.is` | `https://ipwho.is/?lang=zh-CN` | 完整（中文） | 返回 IP、中文归属地、运营商、ASN、时区与经纬度 |
| `ip.sb` | `https://api.ip.sb/geoip` | 完整（英文） | 返回 IP、归属地、运营商、ASN、时区与经纬度 |
| `ipinfo.io` | `https://ipinfo.io/json` | 完整（英文） | 返回 IP、归属地、组织（含 ASN）、时区与经纬度，运营商字段为空 |

指定 IP 模式的数据源为 `ip-api.com`、`ipwho.is`、`ip.sb`、`ipinfo.io`、`cip.cc`，地址中的 `{ip}` 替换为目标地址。

结果选择规则：

- **完整结果**（含归属地、运营商或组织、ASN、时区与经纬度）一旦返回立即胜出，其余未完成的请求被取消。
- **部分结果**（`ipip.net`、`cip.cc` 只含中文归属地与运营商）先返回时先暂存，并在 `-GraceMs` 时间内继续等待完整结果：宽限期内收到完整结果则采用完整结果，否则立即返回已暂存的部分结果；此时 `ASN`、`Organization`、`Timezone`、`Latitude`、`Longitude` 为空。
- 整体耗时不超过 `-TimeoutSec`，不会因个别数据源无响应而拖长等待。
- 使用 `-Verbose` 可查看被跳过、失败或超时的数据源记录。

### 输出字段

`Get-PublicIPInfo` 向成功流输出 `PSTypeName` 为 `Cxxu.PublicIPInfo` 的对象，属性如下：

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
| `GeoSource` | 提供结果的数据源名 | 与 `Source` 相同 |
| `ElapsedMs` | 本次查询耗时 | 单位毫秒，从发起请求到取得结果 |
| `QueriedAt` | 查询时间 | 格式 `yyyy-MM-dd HH:mm:ss` |

### 失败表现与排障

- 所有数据源均失败或在 `-TimeoutSec` 内未返回时，命令抛出终止错误并列出各数据源的失败原因；请检查网络连接、DNS 与代理设置后重试，或使用 `-IP <地址>` 直接查询指定 IP 的归属地。
- 同时查询多个地址族时，若某个地址族失败而其他地址族成功，命令给出警告并返回成功的结果，不中断整个查询。
- 返回对象缺少 `ASN`、`Timezone` 等字段并不表示失败，而是最先返回的部分结果（`ipip.net`、`cip.cc`）在 `-GraceMs` 内未等到完整结果；可增大 `-GraceMs`（如 `-GraceMs 800`）重试，或用 `-Verbose` 确认完整数据源是否超时或被跳过。
- 添加 `-Verbose` 可查看被跳过、失败或超时的数据源记录，包括失败原因、地址族不符与响应解析失败。
- 不同数据源或不同时间查到的 IP 不一致时，常见原因包括代理客户端按域名分流、IPv4 与 IPv6 出口不同、代理节点存在多个出口或负载均衡；可使用 `-AddressFamily IPv4,IPv6` 对比双栈出口，或分别通过代理与直连方式运行命令进行核对。

### 示例

```powershell
# 查询当前公网出口 IP 及归属地、运营商、ASN 等信息（默认自动接受 IPv4 或 IPv6）
Get-PublicIPInfo

# 明确查询 IPv4 或 IPv6 出口
Get-PublicIPInfo -AddressFamily IPv4
Get-PublicIPInfo -AddressFamily IPv6

# 同时查询 IPv4 与 IPv6 出口，分别返回两个结果对象
Get-PublicIPInfo -AddressFamily IPv4, IPv6

# 以最低延迟返回最先到达的有效结果（可能缺少 ASN、时区与经纬度）
Get-PublicIPInfo -GraceMs 0

# 延长等待完整结果的时间，尽量取得 ASN、时区与经纬度
Get-PublicIPInfo -GraceMs 800

# 查询指定 IP 的归属地信息，不访问出口 IP 数据源
Get-PublicIPInfo 8.8.8.8

# 以 JSON 字符串输出指定 IPv6 地址的归属地信息
Get-PublicIPInfo -IP 2400:3200::1 -Json

# 查看各数据源被跳过、失败或超时的记录
Get-PublicIPInfo -Verbose
```

### 使用注意

- 延迟调节：默认 `-GraceMs 200` 在部分结果先返回时最多多等 200 毫秒以换取完整字段；对延迟极敏感时用 `-GraceMs 0`，对字段完整性要求高时用 `-GraceMs 800` 或更大值。
- 隐私：数据源能够看到请求来源 IP 与请求头；命令不会向第三方接口发送本机内网地址、账号或密钥等敏感信息。
- 免费额度：在线接口存在频率限制（如 `ip-api.com` 免费端点 45 次/分钟、IPIP 免费接口每天 50 次），请勿在循环中高频调用。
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
