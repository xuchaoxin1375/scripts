# NetWork 模块

本模块提供网络发现与共享设置、连通性测试、网卡与 IP 地址查询、公网出口 IP 查询以及图片上传等命令。其中 `Get-PublicIPInfo` 用于查询当前公网出口 IP 及其归属地、运营商、ASN 等信息，内置多数据源故障转移，面向国内网络环境优先使用国内可访问的服务。

## 公网出口 IP 查询：`Get-PublicIPInfo`

`Get-PublicIPInfo` 回答三个问题：当前公网出口 IP 是什么、该 IP 的归属地、运营商与 ASN 是什么、指定 IP 的归属地是什么。命令只进行只读 HTTP 请求，不修改系统配置，也不写入任何文件。

### 工作模式

| 模式 | 触发方式 | 是否访问回显服务 | 结果 |
| --- | --- | --- | --- |
| 当前出口（默认） | `Get-PublicIPInfo`，可配合 `-AddressFamily` | 是 | 一个或多个 `Cxxu.PublicIPInfo` 对象 |
| 指定 IP | `Get-PublicIPInfo -IP <地址>` 或 `Get-PublicIPInfo <地址>` | 否 | 一个 `Cxxu.PublicIPInfo` 对象，`Source` 为“指定 IP” |
| JSON 输出 | 上述任一模式加 `-Json` | 同原模式 | JSON 字符串；查询多个地址族时为 JSON 数组 |

### 参数

| 参数 | 默认值 | 说明与互斥关系 |
| --- | --- | --- |
| `-IP` | 无 | 指定要查询归属地的 IPv4 或 IPv6 地址，可按位置省略参数名传入。指定本参数时不访问回显服务，且 `-AddressFamily` 不生效（两个参数分属不同参数集，不能同时使用）。地址格式不合法时立即报错，不发起网络请求。 |
| `-AddressFamily` | `IPv4` | 要查询的出口地址族，可选 `IPv4` 或 `IPv6`。可传入多个值（如 `-AddressFamily IPv4,IPv6`），命令依次查询并分别返回结果；某个地址族没有可用出口时给出警告并继续处理其他地址族。仅在当前出口模式下有效。 |
| `-TimeoutSec` | `5` | 单个 HTTP 请求的超时时间，单位秒，取值范围 1 到 60。故障转移时每个候选服务单独计时，最坏情况下会依次尝试全部候选服务。 |
| `-Json` | 关闭 | 输出 JSON 字符串而不是对象，便于脚本或其他程序消费。 |

### 数据源与故障转移

回显服务用于获取当前公网出口 IP，按以下顺序依次尝试，任一服务请求失败、响应无法解析或返回的地址族与 `-AddressFamily` 不符时自动切换到下一个，成功即停止：

| 顺序 | 服务名（`Source`） | 地址 | 说明 |
| --- | --- | --- | --- |
| 1 | `ipip.net` | `https://myip.ipip.net` | 国内线路友好，响应自带中文归属地与运营商，可直接作为归属地结果 |
| 2 | `cip.cc` | `https://cip.cc` | 国内线路友好，响应自带中文归属地与运营商，可直接作为归属地结果 |
| 3 | `ip.sb` | `https://api.ip.sb/ip` | 纯 IP 回显，按连接的实际地址族返回 |
| 4 | `ipify` | `https://api.ipify.org`（IPv4）、`https://api6.ipify.org`（IPv6） | 纯 IP 回显，地址族由域名固定 |
| 5 | `icanhazip` | `https://ipv4.icanhazip.com`（IPv4）、`https://ipv6.icanhazip.com`（IPv6） | 纯 IP 回显，地址族由域名固定 |
| 6 | `ifconfig.me` | `https://ifconfig.me/ip` | 纯 IP 回显 |
| 7 | `checkip.amazonaws.com` | `https://checkip.amazonaws.com` | 纯 IP 回显 |
| 8 | `ipinfo.io` | `https://ipinfo.io/ip` | 纯 IP 回显 |

归属地服务用于补全归属地、运营商、ASN、时区与经纬度，按以下顺序尝试，前一个服务失败时自动切换，多个服务的结果按字段合并，先取得的非空值优先，归属地、运营商、ASN、时区与纬度齐全后提前结束：

| 顺序 | 服务名 | 地址 | 说明 |
| --- | --- | --- | --- |
| 1 | `cip.cc` | `https://cip.cc/{ip}` | 中文归属地与运营商；回显阶段已取得中文归属地与运营商时跳过本次请求 |
| 2 | `ipwho.is` | `https://ipwho.is/{ip}?lang=zh-CN` | 中文归属地、运营商、ASN、时区、经纬度 |
| 3 | `ip.sb` | `https://api.ip.sb/geoip/{ip}` | 归属地、运营商、ASN、时区、经纬度 |
| 4 | `ip-api.com` | `http://ip-api.com/json/{ip}?lang=zh-CN&fields=...` | 中文归属地、运营商、ASN、时区、经纬度；免费端点仅支持 HTTP |
| 5 | `ipinfo.io` | `https://ipinfo.io/{ip}/json` | 归属地、组织（含 ASN）、时区、经纬度 |

在 Windows PowerShell 5.1 中，命令会在本次进程内启用 TLS 1.2，以保证 HTTPS 服务可以正常握手。

### 输出字段

`Get-PublicIPInfo` 向成功流输出 `PSTypeName` 为 `Cxxu.PublicIPInfo` 的对象，属性如下：

| 字段 | 含义 | 说明 |
| --- | --- | --- |
| `IP` | 公网出口 IP 或指定 IP | 规范化的 IPv4 或 IPv6 地址文本 |
| `AddressFamily` | 地址族 | `IPv4` 或 `IPv6` |
| `Source` | 提供出口 IP 的回显服务名 | 指定 IP 模式下为“指定 IP” |
| `Location` | 中文或英文归属地 | 形如“中国 福建 莆田”；先取得的非空值优先 |
| `Country`、`Province`、`City` | 国家、省份、城市 | 由中文归属地拆分或由服务直接提供 |
| `ISP` | 运营商 | 如“电信”“谷歌公司DNS服务器” |
| `ASN` | 自治系统号 | 形如 `AS4134` |
| `Organization` | 网络组织名称 | 如 `CHINANET FUJIAN PROVINCE NETWORK` |
| `Timezone` | 时区 | 如 `Asia/Shanghai` |
| `Latitude`、`Longitude` | 纬度、经度 | 来自归属地服务，仅表示城市级大致位置 |
| `GeoSource` | 实际参与归属地查询的服务名 | 逗号分隔，包含提供初始归属地的回显服务 |
| `ElapsedMs` | 本次查询耗时 | 单位毫秒，包含回显与归属地请求 |
| `QueriedAt` | 查询时间 | 格式 `yyyy-MM-dd HH:mm:ss` |

### 失败表现与排障

- 所有回显服务均失败时，命令抛出终止错误并列出每个服务的失败原因；请检查网络连接、DNS 与代理设置后重试，或使用 `-IP <地址>` 直接查询指定 IP 的归属地。
- 同时查询多个地址族时，若某个地址族失败而其他地址族成功，命令给出警告并返回成功的结果，不中断整个查询。
- 已取得出口 IP 但所有归属地服务均失败时，命令给出警告，并仍返回只包含 IP、地址族与来源的对象；可稍后使用 `-IP <地址>` 单独复查归属地。
- 添加 `-Verbose` 可查看回显服务与归属地服务的降级记录，包括失败原因、地址族不符与响应解析失败。
- 不同服务或不同时间查到的 IP 不一致时，常见原因包括代理客户端按域名分流、IPv4 与 IPv6 出口不同、代理节点存在多个出口或负载均衡；可使用 `-AddressFamily IPv4,IPv6` 对比双栈出口，或分别通过代理与直连方式运行命令进行核对。

### 示例

```powershell
# 查询当前 IPv4 公网出口 IP 及归属地、运营商、ASN 等信息
Get-PublicIPInfo

# 查询当前 IPv6 公网出口 IP
Get-PublicIPInfo -AddressFamily IPv6

# 同时查询 IPv4 与 IPv6 出口，分别返回两个结果对象
Get-PublicIPInfo -AddressFamily IPv4, IPv6

# 查询指定 IP 的归属地信息，不访问回显服务
Get-PublicIPInfo 8.8.8.8

# 以 JSON 字符串输出指定 IPv6 地址的归属地信息
Get-PublicIPInfo -IP 2400:3200::1 -Json

# 查看各服务的降级记录（哪些服务失败或被跳过）
Get-PublicIPInfo -Verbose
```

### 使用注意

- 隐私：回显服务与归属地服务能够看到请求来源 IP 与请求头；命令不会向第三方接口发送本机内网地址、账号或密钥等敏感信息。
- 免费额度：在线接口存在频率限制（如 `ip-api.com` 免费端点 45 次/分钟、IPIP 免费接口每天 50 次），请勿在循环中高频调用。
- 精度预期：归属地通常只到城市级，移动网络、代理、VPN、CDN 与企业出口都会造成偏移，不可用于精确定位。
- 地址族：默认只查询 IPv4 出口；需要 IPv6 时显式指定 `-AddressFamily IPv6`，或同时查询两个地址族以确认双栈出口是否一致。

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
