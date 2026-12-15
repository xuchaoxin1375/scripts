# 在 Cloudflare 账号中添加域名并激活

本文说明把一批域名加入指定 Cloudflare（以下简称 CF）账号，并完成取回 CF 分配的 nameservers、在注册商侧修改 NS、等待与核对激活的完整流程。它不包含 DNS 解析记录、宝塔建站、SSL、邮箱转发、安全与加速配置；这些在激活后另行处理。

本文命令中的 `$pys` 指仓库的 `wp/woocommerce/woo_df/pys` 目录，可在 shell 中配置该变量以简化绝对路径。

## 一、任务与边界

### 1.1 任务目标

把域名表中尚未加入目标账号的根域名（如 `example.com`）创建为 CF zone，取回 CF 为该 zone 分配的两条 nameservers，在注册商侧把域名的 NS 改为这两条，并等待 CF 将 zone 状态判定为 `active`。

### 1.2 不在本任务内

- 不添加 A、AAAA、CNAME、MX、TXT 等 DNS 记录。
- 不在宝塔面板创建站点，不上传网站文件，不更新 nginx。
- 不设置 SSL 模式、邮箱转发、安全开关与加速选项。
- 不等待网站可访问；激活只表示 CF 已确认域名归它托管，不等于网站已经上线。

需要一次完成上述工作时，可以直接运行 Python 主实现 `python $pys/deploy_wpsitesonline.py --server server2 --cf-account account2 --table /path/to/table.conf`，或使用 PowerShell 包装 `Deploy-WpSitesOnline`（当前为转发到该 Python 入口的薄包装）；本文把其中的“域名入 CF 账号、取 NS、改 NS、等待激活”拆开说明。

### 1.3 适用与不适用

| 场景 | 是否适用 | 说明 |
|---|---|---|
| 新购域名，先加入 CF 账号并取 NS，稍后部署 | 适用 | 域名可以尚未在注册商改 NS |
| 按 CF 账号分批归档域名 | 适用 | 先用 `Set-CFCredentials -Account` 选定账号；Python 路线用 `--select-account` |
| 域名误删后重新加入 CF 并恢复激活 | 适用 | 若原 NS 未变，CF 可能很快判定 `active` |
| 域名已在其他 CF 账号中 | 不适用 | 同一域名只能存在于一个 CF 账号；需先在原账号删除或走转移流程 |
| 需要网站立即可访问 | 不适用 | 还需要 DNS 记录、宝塔建站、SSL 与证书生效 |
| 只给已有 zone 补 DNS 记录 | 不适用 | 使用 `Add-CFZoneDNSRecords -AddRecordOnly -AddRecordAtOnce` |

### 1.4 术语

| 术语 | 含义 |
|---|---|
| zone | CF 中的一个域名条目，例如 `example.com` |
| nameservers / NS | CF 分配给 zone 的两条域名服务器，形如 `xxx.ns.cloudflare.com` |
| `pending` | CF 尚未在注册商侧确认 NS，zone 未激活 |
| `active` | CF 已确认 NS，zone 可用于 DNS、SSL、邮箱等配置 |
| `moved` | zone 被移动到其他账号或服务商，或 NS 仍指向别处 |

## 二、前置条件

- 目标 CF 账号已写入配置文件，并包含可用的 API Token（`cf_api_token`）或 API Key + Email（`cf_api_key` 与 `cf_api_email`）。
- 域名已在注册商购买且状态正常（未过期、未暂停、未被 `clientHold`），并允许修改 NS。
- PowerShell 路线使用 `cf_config.json`（`accounts` 对象）；Python 路线使用 `--config`，支持 JSON、CSV 与 Excel 表格。只有 `cf_config.csv` 时，优先使用 Python 路线。
- 域名表可用：每行一个根域名，或沿用现有 `table.conf`（第一列域名）。建议直接写根域名（如 `example.com`），不要带 `https://` 或 `www.`；PowerShell 的 DF 表解析只对部分 URL 形式做归一化。
- 注册商为 Spaceship 并准备改 NS 时，已配置 `spaceship_config.csv`、`spaceship_config.json` 或 Excel；默认按 CSV 优先查找 `spaceship_config.csv` → `domain_accounts/spaceship.csv` → `spaceship_config.json`，也可以用 `--ss-config`/`-SsConfig` 显式指定。`update_nameservers.py` 依赖 `pandas`。JSON 与 CSV 的账号集合可能不同，选包含本批域名的那个配置，不要假设一个包含另一个。
- 使用 PowerShell 路线时，当前会话已加载 `$cf_config`、`$spaceship_config` 与 `$pys`，并已加载 `SpiderTeam.json` 的 `DFTableStructure` 与申请人映射；纯域名单列或 Python 路线不依赖申请人映射。
- 本机 `python` 命令可用；底层调用 `pys/cf_api/cloudflare_dns_tool.py` 与 `pys/spaceship_api/update_nameservers.py`。

## 三、总体流程

```mermaid
flowchart TD
    A[准备域名表、CF 账号与注册商账号] --> B[Set-CFCredentials 选定 CF 账号]
    B --> C{目标账号中是否已有该 zone}
    C -->|否| D[Add-CFZoneDNSRecords 建 zone]
    C -->|是| E[复用已有 zone]
    D --> F[Get-CFZoneNameServersTable 取 NS]
    E --> F
    F --> G{注册商 NS 是否已是目标 NS}
    G -->|否| H[Update-SSNameServers 改 NS]
    G -->|是| I[等待 CF 检查]
    H --> I
    I --> J{CF 状态是否为 active}
    J -->|否| K[核对 NS 等待或触发检查]
    K --> J
    J -->|是| L[激活完成进入 DNS 与 SSL 配置]
```

图中的两个关键判定是：目标账号是否已有 zone，决定是否需要创建；注册商 NS 是否已是 CF 分配的两条，决定是否需要修改。只有 NS 改到注册商并被 CF 确认后，zone 才会从 `pending` 变为 `active`。

## 四、操作步骤

### 4.1 选定 CF 账号

```powershell
Set-CFCredentials -CfConfig $cf_config -Account account1
```

`-Account` 取配置文件中 `accounts` 下的账号代号。函数把凭据写入当前会话的环境变量，并做一次 API 验证。当前会话没有 `$cf_config` 时，先执行 `Update-PwshVars -Core`，或把 `-CfConfig` 换成实际配置文件路径。

### 4.2 创建 zone

```powershell
Add-CFZoneDNSRecords -Domains /path/to/domains.conf
```

- 不加 `-AddRecordAtOnce`、不加 `-AddRecordOnly`，函数才会停在“只建 zone”。
- 每个域名调用一次 `cloudflare_dns_tool.py --add-domain <domain>`，不传 `--add-record`。
- 域名表可以是每行一个根域名，也可以是现有 `table.conf`；函数会去掉 `www.` 前缀并转为小写。
- 默认串行执行；`-Parallel` 仅为兼容旧调用保留，不会提高并发。
- 已存在的域名会报 `[ERR] 添加域名失败 ...`，但不会中断后续域名；重复执行前先排除已存在的 zone，或使用第六节的幂等模式。

### 4.3 取回 CF 分配的 NS

```powershell
Get-CFZoneNameServersTable -FromTable /path/to/domains.conf -ToTable /path/to/domains_nameservers.csv
```

输出三列 `domain,nameserver1,nameserver2`，每行是该 zone 专属的两条 NS。也可以先预览：

```powershell
# 未设置单账号凭据时：查询配置文件中的全部账号
Get-CFZoneInfoFromTable -Table /path/to/domains.conf |
    Format-Table Zone, status, 'Name Servers'

# 单账号：直接指定账号代号
Get-CFZoneInfoFromTable -Account cf10 -Table /path/to/domains.conf |
    Format-Table Zone, status, 'Name Servers'
```

注意：NS 是 **按 zone 分配** 的，不能把某个域名的 NS 套给另一个域名；新建 zone 后应以其实际返回值为准。

`Get-CFZoneInfoFromTable` 在终端输出开始计划（目标数量、来源、查询范围、zone 与账号并发）、各账号读取进度和结束汇总（匹配、缺失、耗时）；结果对象仍只写入成功流，可直接管道处理。默认沿用 Python 工具的 `--speed eco` 档位；需要显式控制时用 `-ThrottleLimit`（单账号内 zone 并发）与 `-AccountWorkers`（账号级并发），两者取值均为 0 到 20，0 表示沿用工具档位，显式控制时填 1 到 20。查询完成后，未出现在结果中的目标域名会以警告列出，便于区分“账号中确实没有该域名”与“凭据、网络或拼写问题”。

只查一个账号时，优先给 `Get-CFZoneInfoFromTable` 传 `-Account <账号代号>`（需要时用 `-CfConfig` 指定配置文件），或在当前会话先运行 `Set-CFCredentials -CfAccount <账号代号>`，让函数复用环境变量凭据。`Get-CFZoneNameServersTable` 同样支持 `-Account` 与 `-CfConfig`。两者都没有时，函数会查询配置文件中的全部账号，并在开始处提示耗时；账号较多时，单账号查询通常快一个数量级。

### 4.4 在注册商侧修改 NS

Spaceship 账号可以使用现成脚本。先预览，再执行：

```powershell
# 预览：只打印将要修改的域名与 NS，不提交 API
python $pys/spaceship_api/update_nameservers.py `
  -f /path/to/domains_nameservers.csv `
  -c $spaceship_config `
  --dry-run -v

# 执行：PS 包装器（没有 dry-run 参数）
Update-SSNameServers -Table /path/to/domains_nameservers.csv -Config $spaceship_config
```

多 Spaceship 账号时，脚本支持 `-a/--account <账号用户名>`；可先用 `--list-accounts` 查看配置中的账号。PS 包装器不暴露 `-a`，需要指定账号时直接调用 Python。

使用其他注册商时，在注册商面板把这批域名的 NS 改为 `domains_nameservers.csv` 中的两条，并移除旧的 NS。改完后用公共解析器核对：

```powershell
Resolve-DnsName -Name example.com -Type NS -Server 1.1.1.1
```

也可用 `nslookup -type=NS example.com 1.1.1.1`。若注册商已启用 DNSSEC，先按注册商流程关闭 DNSSEC 或移除旧 DS 记录，再修改 NS；否则可能出现解析验证失败。激活后如需要，再在 CF 启用 DNSSEC 并把新的 DS 记录写回注册商。

### 4.5 等待与核对激活

CF 会周期性检查注册商侧 NS。状态查询：

```powershell
Get-CFZoneInfoFromTable -Table /path/to/domains.conf |
    Format-Table Zone, status, ID, 'Name Servers'
```

也可以使用：

```powershell
Add-CFZoneCheckActivation -Account account1 -Table /path/to/domains.conf -ConfigPath $cf_config
```

`Add-CFZoneCheckActivation` 只读取并打印状态，不会主动触发检查；它内部会调用 `Set-CFCredentials`，会回显凭据。需要无回显时，直接用 `Get-CFZoneInfoFromTable` 或 Python `--list-zones`。

需要轮询到激活时，可以设一个截止时间循环查询：

```powershell
$Deadline = (Get-Date).AddMinutes(30)
do {
    $Zones = @(Get-CFZoneInfoFromTable -Table /path/to/domains.conf)
    if ($Zones.Count -eq 0) { throw 'No zones matched the domain table.' }
    $Zones | Format-Table Zone, status
    $Pending = @($Zones | Where-Object { $_.status -ne 'active' })
    if ($Pending.Count -eq 0) { break }
    Start-Sleep -Seconds 30
} while ((Get-Date) -lt $Deadline)
```

激活时间的经验边界：NS 已正确时，CF 可能在几分钟内判定 `active`；NS 刚改或解析尚未传播时，可能需要数十分钟到数小时。当前 Python 主实现用 `--max-retries`（默认 20）、`--retry-gap`（默认 30 秒）与 `--wait-basic`（默认 0）控制等待窗口；PowerShell 包装保留 `-MaxRetryTimes`、`-RetryGap`、`-WaitTimeBasic` 同名参数。该窗口不保证覆盖所有激活延迟。

CF 面板的 pending zone 通常提供 “Check nameservers now” 按钮；API 对应 `PUT /zones/{zone_id}/activation_check`。调用成功只表示进入优先检查队列，不代表立即 `active`。Python 主实现提供 `--trigger-check`，在等待期间对 pending zone 触发检查；PowerShell 包装未暴露该参数，需要直接调用 Python。`domain_fix` 的回访逻辑也会调用该端点，但它同时会做其他修复，不建议仅为催激活而运行。

状态不是 `active` 时，按以下顺序排查：

- **`pending`**：注册商是否真的保存了两条 NS；是否还保留旧 NS；NS 名称是否与 CF 返回值完全一致；等待解析传播后重试。
- **`moved`**：zone 是否被移动到其他账号或服务商；注册商 NS 是否仍指向旧服务商。
- **注册商侧限制**：域名是否过期、被暂停、处于 `clientHold`，或注册商不允许修改 NS。
- **DNSSEC**：注册商是否仍启用旧 DNSSEC/DS 配置；先处理再重试。
- **API 限流**：CF 返回 429 时降低查询频率，等待冷却后重试。

### 4.6 激活后

激活只完成“域名归 CF 托管”。要上线网站，还需要：

- 配置 DNS 记录（`Add-CFZoneDNSRecords -AddRecordOnly -AddRecordAtOnce`，或 `Add-CFZoneConfig`，后者内部调用 `--provision`）。
- 配置 SSL、邮箱转发、安全与加速（`Add-CFZoneConfig`）。
- 在宝塔创建站点、上传网站、更新 nginx（完整部署流程）。

## 五、模式对照

| 目标 | 命令组合 | 写入或网络行为 | 前置条件 | 结果 |
|---|---|---|---|---|
| 仅建 zone | `Add-CFZoneDNSRecords -Domains <表>` | 对每个域名执行 `POST /zones` | 域名不在目标账号 | 新建 zone，状态 `pending`；已存在域名报错并继续 |
| 建 zone 并取 NS | 上一行加 `Get-CFZoneNameServersTable` | 读取 zone 并写本地 CSV | zone 已存在 | 得到两条 NS |
| 建 zone 并改 NS | 上一行加 `Update-SSNameServers` | 调 Spaceship API 修改 NS | NS CSV 与 Spaceship 配置可用 | 注册商 NS 改为 CF 分配值 |
| 建 zone、改 NS 并等待激活 | 上一行加状态查询或轮询 | 只读 CF 状态 | NS 已改 | `active` 或超时 |
| 完整部署 | `python $pys/deploy_wpsitesonline.py --server server2 --cf-account account2 --table /path/to/table.conf` 或 `Deploy-WpSitesOnline` | 建 zone、DNS、NS、配置、宝塔建站、nginx | 完整配置 | 网站上线 |
| 幂等建 zone | Python `--provision --create-zone` 并关闭其他步骤 | 查已有 zone，缺的才创建 | CF 配置与域名表 | 已有 zone 复用，新 zone 创建，输出 CSV |

## 六、幂等建 zone（Python）

需要反复执行、自动跳过已存在 zone 并留下 CSV 结果时，使用 `cloudflare_dns_tool.py` 的 `--provision` 模式：

```powershell
python $pys/cf_api/cloudflare_dns_tool.py --provision `
  --provision-table /path/to/domains.conf `
  --select-account account1 `
  --config $cf_config `
  --create-zone `
  --no-dns --no-email --no-ssl --no-security --no-optimize --no-activation `
  --provision-output /path/to/cf_zones.csv
```

- 先查目标账号已有 zone，缺的才创建；已有 zone 直接复用。
- 上述开关关闭 DNS、邮箱、SSL、安全、加速与激活等待；除 zone 查询与创建外不修改账号。
- 本节只建 zone；若要同时等待激活，去掉 `--no-activation`，并确保已先改注册商 NS；否则会在每个域名上等到超时。
- `--provision` 目前不使用 `--dry-run` 阻止 `--create-zone`；不要把它当预览。
- `.conf` 或 `.txt` 表格按每行第一个 token 取域名；`.csv` 需要 `domain` 列。
- 省略 `--select-account` 时使用配置中的全部账号，未找到的 zone 会创建在第一个账号。

## 七、批量脚本（cf_batch_activate.py）

手动步骤适合少量域名或排查；批量和重复执行使用：

```powershell
python $pys/cf_batch_activate.py --help
```

典型调用：

```powershell
# 只预览：不创建 zone、不改 NS
python $pys/cf_batch_activate.py `
  --cf-config C:/repos/configs/deploy_configs/cf_config.csv `
  --cf-account cfz1 `
  --domains /path/to/batch.conf `
  --ss-account dezhe `
  --output /path/to/preview.csv `
  --what-if

# 实际写入并等待激活
python $pys/cf_batch_activate.py `
  --cf-config C:/repos/configs/deploy_configs/cf_config.csv `
  --cf-account cfz1 `
  --domains /path/to/batch.conf `
  --ss-account dezhe `
  --output /path/to/result.csv `
  --wait --trigger-check
```

- 默认真实写入；`--what-if`/`--dry-run` 只预览；`--apply` 仅为兼容旧命令保留，不改变行为。
- 启动时打印 `[并发]`：批量线程、CF 最小请求间隔、Spaceship 账号探测并发；`--cf-interval` 可调 CF 间隔（默认 0.5 秒），`--wait` 时还会打印激活轮询间隔与预算。
- 控制台每行带 `YYYY-MM-DD HH:MM:SS [LEVEL]` 前缀；默认逐域名输出 `[i/n] 域名` 的处理结果，包括 zone 创建/复用、NS 检查/更新/跳过、催激活、激活状态变化、每轮 `active/pending` 汇总与待激活域名列表。`--verbose` 输出更详细的调试信息。
- 催激活设计：`--trigger-check` 仅与 `--wait` 同用；对每个 pending 域名调用一次 Cloudflare `PUT /zones/{zone_id}/activation_check`，同一运行内每个域名最多触发一次，触发成功或失败都会逐域名提示；触发失败只记警告，不把该域名判为失败。
- Spaceship 配置默认按 CSV 优先查找：`spaceship_config.csv` → `domain_accounts/spaceship.csv` → `spaceship_config.json`；`--ss-config` 显式指定优先。
- `--skip-ns` 只建 zone 并取 NS，不碰注册商。
- `--wait` 才轮询激活；默认只查询一次状态并写入 CSV。
- 结果 CSV 字段：`account,domain,zone_id,zone_action,zone_status,nameserver1,nameserver2,ns_action,activation,error,timestamp`。
- 失败重跑是幂等的：已有 zone 复用、NS 一致跳过、已 `active` 的 zone 不再触发检查。
- 写入顺序是先建 zone、再改 NS；若域名不在 Spaceship 账号中，zone 会保留但 NS 不会改，CSV 记 `ns: 域名不在任何 Spaceship 账号中`，需要手动改 NS 或补上对应注册商账号后重跑。

### PowerShell 入口

[Cloudflare.psm1](../../../../PS/Cloudflare/Cloudflare.psm1) 提供薄包装 `Invoke-CFBatchActivate`，参数与 Python 脚本一一对应：

```powershell
# 只读预览：不创建 zone、不改 NS
Invoke-CFBatchActivate -CfAccount cf10 -Domains C:/Users/Administrator/Desktop/table.conf -SsAccount dezhe -WhatIf

# 小批写入：先处理 5 个
Invoke-CFBatchActivate -CfAccount cf10 -Domains C:/Users/Administrator/Desktop/table.conf -SsAccount dezhe -Limit 5

# 全量写入并等待激活
Invoke-CFBatchActivate -CfAccount cf10 -Domains C:/Users/Administrator/Desktop/table.conf -SsAccount dezhe -Wait -TriggerCheck
```

不加 `-Limit` 时处理表内全部域名；已有 zone 会复用，已 `active` 的不会重复触发激活检查。只跑前 N 条时加 `-Limit N`；要从第 N 条之后继续，加 `-Offset N`。

- 默认真实写入；`-WhatIf`/`-Preview` 只预览；`-Apply` 仅为兼容旧命令保留，不改变行为。
- 控制台先打印模式、`-Threads`、`-CfInterval`、`-Offset`、`-Limit`、`-Wait`，再输出 Python 的 `[并发]` 与分阶段进度；CF 间隔用 `-CfInterval` 调整。
- `-CfConfig` 默认取 `$cf_config`；`-SsConfig` 默认按 CSV 优先查找 `$deploy_configs/spaceship_config.csv` → `$deploy_configs/domain_accounts/spaceship.csv` → `$deploy_configs/spaceship_config.json`。本机 `cf_config.json` 不存在时显式传 `-CfConfig C:/repos/configs/deploy_configs/cf_config.csv`；`-SsConfig` 显式指定优先。
- 返回 Python 进程的退出码：0=完成，1=存在失败项，2=激活等待超时。

不修补 `Add-CFZoneDNSRecords`：它仍保持单步 zone/DNS 语义；完整部署改由 Python 入口先读取现有 zone、复用已存在项，不再依赖该函数。

效率说明：脚本在本次运行内缓存域名→Spaceship 账号归属，更新 NS 时直接向归属账号提交，避免第二次全账号扫描；CF 侧用共享限速器，`--cf-interval`/`-CfInterval` 可把默认 0.5 秒调到 0.2～0.3 秒（遇到 429 会自动重试并自适应放大间隔）。

## 八、与完整部署的关系

`Deploy-WpSitesOnline` 的 Python 实现会先读取目标账号的现有 zone：已存在的复用并补 DNS，缺失的才创建，因此与先按本文单独建 zone 的流程可以重复执行，不会再对已存在域名逐个报错。需要严格只建 zone、不动其它配置时，仍可使用第六节的 `--provision` 或第七节的 `cf_batch_activate.py`。

完整部署中的宝塔建站、nginx 更新与网站初始化不在本文范围。

## 九、失败与边界

- **域名已存在**：`Add-CFZoneDNSRecords` 的仅建 zone 模式会输出 `[ERR] 添加域名失败 <domain>: ...`，当前域名结束，后续域名继续；`cf_batch_activate.py` 会复用已存在 zone，不报错。重复跑前先用 `Get-CFZoneInfoFromTable` 排除已存在域名。
- **新 zone 为 `pending`**：不是失败；注册商 NS 尚未生效或 CF 尚未完成验证。
- **`-Common` 不适用于批量文件**：当前实现不会按行拆分多行域名文件；请使用默认的 DF 表解析。
- **申请人映射缺失**：表中有申请人列且名字不在 `SpiderTeam.json` 时，旧解析函数可能 `Pause` 并 `exit`；先用纯域名单列或补齐映射。
- **`DFTableStructure` 缺失**：`$SiteOwnersDict` 为空或没有 `DFTableStructure` 时，DF 解析可能生成空域名并静默不建 zone；先确认 `SpiderTeam.json` 含 `"DFTableStructure": "Domain,User"`，或改用 Python 路线。
- **凭据回显**：`Set-CFCredentials` 会在控制台输出 token/key；在录屏、日志或 agent 会话中执行时，改用 Python `--config` 路线，或先静默设置 `CF_API_*` 环境变量。
- **API Token 账号的提示**：当前 `Set-CFCredentials` 在 token 模式下设置完环境变量后，仍可能输出一条“请提供 API Token 或 API Key + Email”的非终止错误。token 环境变量已设置，通常可以继续；需要无噪音时改用 Python `--config` 路线。
- **`Add-CFZoneCheckActivation` 的默认账号**：`-Account` 默认是 `account2`，不是当前会话已选的账号；调用时会重新 `Set-CFCredentials` 并切换凭据。必须显式传入目标账号，否则会查到另一个账号，或查不到本批域名。
- **跨账号**：同一域名只能存在于一个 CF 账号；在另一个账号执行 `--add-domain` 会报已存在，工具不会自动迁移。
- **配置账号集合不一致**：`spaceship_config.json` 与 `spaceship_config.csv` 可能各自包含不同账号；先用 `spaceship_api.py --config <配置> get-domain --all-accounts --domain <域名>` 确认归属，再用包含该账号的配置重跑。
- **域名不在 Spaceship 账号中**：`cf_batch_activate.py` 会先创建 zone，随后 NS 阶段报 `ns: 域名不在任何 Spaceship 账号中`；需确认注册商并手动改 NS，或把对应账号加入 Spaceship 配置后重跑。
- **注册商 NS 未保存**：`Update-SSNameServers` 成功只代表 API 调用成功，仍需用 `Resolve-DnsName` 或注册商面板复核。
- **PS 包装器没有 dry-run**：`Update-SSNameServers` 直接提交；先直接用 Python 加 `--dry-run` 预览。
- **限流**：CF API 返回 429 时，底层工具按限流与重试策略处理；仍失败时缩小单批域名数量或降低轮询频率。

## 十、验收

- `Get-CFZoneInfoFromTable -Table <表>` 能列出本批域名；新建域名从 `pending` 变为 `active`。
- `Get-CFZoneNameServersTable -FromTable <表> -ToTable <csv>` 生成两条 NS，且与 CF 面板一致。
- 注册商侧用 `Resolve-DnsName -Name example.com -Type NS -Server 1.1.1.1` 查询，返回的 NS 与 CSV 一致。
- 不需要的副作用没有发生：没有写入 DNS 记录、没有建宝塔站点、没有配置 SSL/邮箱/安全（按本文范围执行时）。

实战观察：NS 已在注册商生效时，公共解析器可能立即返回 CF 分配的 NS，CF zone 也可能在数分钟内变为 `active`；刚跑完的 `pending` 不代表失败，应先等待并复核，不要重复创建 zone。

## 十一、相关文档

- [建站命令行说明](Readme@建站命令行说明.md)
- [Cloudflare DNS 工具说明](cf_api/ReadMe.md)
- [Spaceship NS 更新说明](spaceship_api/README@update_nameservers.md)
- [域名差集修复工具](domain_fix/README.md)
- [Cloudflare.psm1](../../../../PS/Cloudflare/Cloudflare.psm1)
- [WpOnline.psm1](../../../../PS/WpOnline/WpOnline.psm1)
- [Web.psm1](../../../../PS/Web/Web.psm1)
