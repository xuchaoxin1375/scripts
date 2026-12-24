# 在 Cloudflare 账号中添加域名并激活

本文说明把一批域名加入指定 Cloudflare（以下简称 CF）账号，并完成取回 CF 分配的 nameservers、在注册商侧修改 NS、等待与核对激活的完整流程。本文不包含 DNS 解析记录、宝塔建站、SSL、邮箱转发、安全与加速配置的详细操作；这些内容见 [Cloudflare 域名配置说明](ReadMe@Cloudflare域名配置@SSL@邮箱转发与投诉邮件.md) 和 [wp_site_deploy 部署说明](wp_site_deploy/README.md)。流程总览、已接入域名商与各环节独立执行见 [批量建站总览](Readme@批量建站总览.md)。

本文命令中的 `$pys` 指仓库的 `wp/woocommerce/woo_df/pys` 目录，可在 shell 中配置该变量以简化绝对路径。

## 任务与边界

### 任务目标

把域名表中尚未加入目标账号的根域名（如 `example.com`）创建为 CF zone，取回 CF 为该 zone 分配的两条 nameservers，在注册商侧把域名的 NS 改为这两条，并等待 CF 将 zone 状态判定为 `active`。

### 不在本文范围内

- 不详细展开 DNS 记录、SSL 模式、基础安全、免费加速与网站域名邮箱转发的配置内容；需要一次完成全部工作时使用完整部署命令，或参考 [Cloudflare 域名配置说明](ReadMe@Cloudflare域名配置@SSL@邮箱转发与投诉邮件.md)。
- 不在宝塔面板创建站点，不上传网站文件，不更新 nginx。
- 不等待网站证书生效，也不验证网站可访问；zone `active` 只表示 CF 已确认域名归它托管，不等于 HTTPS 证书已签发或网站已经上线。

需要一次完成上述工作时，可以直接运行 Python 主实现：

```powershell
python $pys/wp_site_table.py validate --table /path/to/table.csv
python $pys/deploy_wpsitesonline.py --cf-account account2 `
  --table /path/to/table.csv
```

或使用 PowerShell 包装 `Deploy-WpSitesOnline`（当前为转发到该 Python 入口的薄包装）；本文把其中的“域名入 CF 账号、取 NS、改 NS、等待激活”拆开说明。

### 适用与不适用

| 场景 | 是否适用 | 说明 |
| --- | --- | --- |
| 新购域名，先加入 CF 账号并取 NS，稍后部署 | 适用 | 域名可以尚未在注册商改 NS |
| 按 CF 账号分批归档域名 | 适用 | 先用 `Set-CFCredentials -Account` 选定账号；Python 路线用 `--select-account` |
| 域名误删后重新加入 CF 并恢复激活 | 适用 | 若原 NS 未变，CF 可能很快判定 `active` |
| 域名已在其他 CF 账号中 | 不适用 | 同一域名只能存在于一个 CF 账号；需先在原账号删除或走转移流程 |
| 需要网站立即可访问 | 不适用 | 还需要 DNS 记录、宝塔建站、SSL 与证书生效 |
| 只给已有 zone 补 DNS 记录 | 不适用 | 使用 `Add-CFZoneDNSRecords -AddRecordOnly -AddRecordAtOnce` |

### 术语

| 术语 | 含义 |
| --- | --- |
| zone | CF 中的一个域名条目，例如 `example.com` |
| nameservers / NS | CF 分配给 zone 的两条域名服务器，形如 `xxx.ns.cloudflare.com` |
| `pending` | CF 尚未在注册商侧确认 NS，zone 未激活 |
| `active` | CF 已确认 NS，zone 可用于 DNS、SSL、邮箱等配置 |
| `moved` | zone 被移动到其他账号或服务商，或 NS 仍指向别处 |
| 激活检查 | 调用 `PUT /zones/{zone_id}/activation_check` 或面板按钮，让 CF 更快重新检查 NS；不代表立即变为 `active` |

## 前置条件

- 目标 CF 账号已写入配置文件，并包含可用的 API Token（`cf_api_token`）或 API Key + Email（`cf_api_key` 与 `cf_api_email`）。
- 域名已在注册商购买且状态正常（未过期、未暂停、未被 `clientHold`），并允许修改 NS；部分注册商可能有转移锁定期或面板限制，具体以注册商提示为准。
- PowerShell 路线使用旧版 `cf_config.json`（`accounts` 对象）；Python 路线使用 `--config`/`--cf-config` 提供账号，推荐 CSV/Excel（如 `cf_config.csv`），也支持旧版含 `accounts` 的 JSON。
- SSL、邮箱转发或基础安全使用的默认参数由独立的 JSON 文件（默认 `--cf-defaults` 或账号 CSV/Excel 同目录 `cf_config.json`）提供，也可用命令行参数指定；详见 [Cloudflare 域名配置说明](ReadMe@Cloudflare域名配置@SSL@邮箱转发与投诉邮件.md)。
- Python 批量建站入口使用统一建站主表（CSV/TSV，显式 `--table` 传入；默认英文表头并兼容中文别名，列顺序与多余列不影响读取）；旧无表头 `table.conf` / `.txt` 会被拒绝，旧英文表头 CSV 按统一表头映射读取并忽略未识别列。列规范、服务器值提取与注册商语义见 [统一建站表适配与工作流设计](Readme@统一建站表适配与工作流设计.md) 与 [建站命令行说明](Readme@建站命令行说明.md)。主表可选 `cf_account`/`CF账号` 列：非空行按表列账号名执行 `cf-zone-dns`、`cf-provision`、`activation` 与 `cf-status`，空白行使用 `--cf-account` 默认账号（`cf-status` 空白行还支持环境变量凭据）；`cf_batch_activate.py --domains` 与 `Invoke-CFBatchActivate -Domains` 复用同一解析入口，但旧脚本不支持按行 CF账号 分流，表内含非空 `cf_account`/`CF账号` 时会报错并提示改用 `wp_site_stage.py cf-zone-dns` 或完整部署；`cloudflare_dns_tool.py --provision` 的域名配置表是独立配置输入。PowerShell 的旧 CF 辅助命令按原有表格式解析，不在新统一主表工作流内。
- 注册商为 Spaceship 并准备自动改 NS 时，已配置 `spaceship_config.csv`、`spaceship_config.json` 或 Excel；默认按 CSV 优先查找 `spaceship_config.csv` → `domain_accounts/spaceship.csv` → `spaceship_config.json`，也可以用 `--ss-config`/`-SsConfig` 显式指定。`update_nameservers.py` 依赖 `pandas`。JSON 与 CSV 的账号集合可能不同，选包含本批域名的那个配置。
- 使用 PowerShell 路线时，当前会话已加载 `$cf_config`、`$spaceship_config` 与 `$pys`，并已加载 `SpiderTeam.json` 的 `DFTableStructure` 与申请人映射；纯域名单列或 Python 路线不依赖申请人映射。
- 本机 `python` 命令可用；底层调用 `pys/cf_api/cloudflare_dns_tool.py` 与 `pys/spaceship_api/update_nameservers.py`。

## 总流程

```mermaid
flowchart LR
    A["准备域名表与配置"] --> B["创建或复用 zone"]
    B --> C["取回 CF 分配的 NS"]
    C --> D["注册商改 NS（API 或手动）"]
    D --> E["等待并核对 active"]
```

流程中的两个关键判定是：目标账号是否已有 zone，决定是否需要创建；注册商 NS 是否已是 CF 分配的两条，决定是否需要修改。只有 NS 改到注册商并被 CF 确认后，zone 才会从 `pending` 变为 `active`。在 `wp_site_deploy` 完整部署中，创建或复用 zone 并写出 NS 表后，NS 更新、CF provision 与宝塔建站并行执行；NS 更新前还可能受 OpenProvider DNSSEC 门禁阻止。完整的并行与串行依赖见 [批量建站总览](Readme@批量建站总览.md) 的“并行与串行依赖”。

## 操作步骤

### 选定 CF 账号

```powershell
Set-CFCredentials -CfConfig $cf_config -Account account1
```

`-Account` 取配置文件中 `accounts` 下的账号代号或别名。函数把凭据写入当前会话的环境变量，并做一次 API 验证。当前会话没有 `$cf_config` 时，先执行 `Update-PwshVars -Core`，或把 `-CfConfig` 换成实际配置文件路径。

### 创建或复用 zone

只创建 zone 时使用：

```powershell
Add-CFZoneDNSRecords -Domains /path/to/domains.conf
```

说明：

- 不加 `-AddRecordAtOnce`、不加 `-AddRecordOnly`，函数才会停在“只建 zone”。
- 每个域名调用一次 `cloudflare_dns_tool.py --add-domain <domain>`，不传 `--add-record`。
- 域名表可以是每行一个根域名，也可以是现有 `table.conf`；函数会去掉 `www.` 前缀并转为小写。
- 默认串行执行；`-Parallel` 仅为兼容旧调用保留，不会提高并发。
- 已存在的域名会报 `[ERR] 添加域名失败 ...`，但不会中断后续域名；重复执行前先排除已存在的 zone，或使用 `cf_batch_activate.py` / 完整部署的幂等模式。

需要重复执行并自动跳过已存在 zone 时，优先使用 `cf_batch_activate.py` 或完整部署命令。

### 取回 CF 分配的 NS

```powershell
Get-CFZoneNameServersTable -FromTable /path/to/domains.conf `
  -ToTable /path/to/domains_nameservers.csv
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

注意：NS 是**按 zone 分配**的，不能把某个域名的 NS 套给另一个域名；新建 zone 后应以其实际返回值为准。

`Get-CFZoneInfoFromTable` 在终端输出开始计划（目标数量、来源、查询范围、zone 与账号并发）、各账号读取进度和结束汇总（匹配、缺失、耗时）；结果对象仍只写入成功流，可直接管道处理。默认沿用 Python 工具的 `--speed eco` 档位；需要显式控制时用 `-ThrottleLimit`（单账号内 zone 并发）与 `-AccountWorkers`（账号级并发），两者取值均为 0 到 20，0 表示沿用工具档位，显式控制时填 1 到 20。查询完成后，未出现在结果中的目标域名会以警告列出，便于区分“账号中确实没有该域名”与“凭据、网络或拼写问题”。

只查一个账号时，优先给 `Get-CFZoneInfoFromTable` 传 `-Account <账号代号>`（需要时用 `-CfConfig` 指定配置文件），或在当前会话先运行 `Set-CFCredentials -CfAccount <账号代号>`，让函数复用环境变量凭据。`Get-CFZoneNameServersTable` 同样支持 `-Account` 与 `-CfConfig`。两者都没有时，函数会查询配置文件中的全部账号，并在开始处提示耗时；账号较多时，单账号查询通常快一个数量级。

### 修改注册商 NS

#### Spaceship 账号（API）

批量建站流程推荐使用独立阶段入口，先预览再执行；它按 NS 表处理，跳过当前已一致的域名，并在结果 CSV 中记录 `registrar`、`ns_action`、`ns_provider` 与 `ns_manual_reason`：

```powershell
# 预览：只读取当前 NS，不提交修改
python $pys/wp_site_stage.py ns `
  --ns-table /path/to/domains_nameservers.csv `
  --spaceship-config /path/to/spaceship_config.csv `
  --dry-run

# 执行：通过 Spaceship 适配器更新，并输出结果 CSV
python $pys/wp_site_stage.py ns `
  --ns-table /path/to/domains_nameservers.csv `
  --spaceship-config /path/to/spaceship_config.csv
```

旧的独立脚本也仍可使用：

```powershell
# 预览：只打印将要修改的域名与 NS，不提交 API
python $pys/spaceship_api/update_nameservers.py `
  -f /path/to/domains_nameservers.csv `
  -c $spaceship_config `
  --dry-run -v

# 执行：PS 包装器（没有 dry-run 参数）
Update-SSNameServers -Table /path/to/domains_nameservers.csv -Config $spaceship_config
```

多 Spaceship 账号时，脚本支持 `-a/--account <账号用户名>`；可先用 `--list-accounts` 查看配置中的账号。`wp_site_stage.py ns` 可用 `--ss-account` 或 `--registrar-account spaceship=<账号>` 指定账号。PS 包装器不暴露 `-a`，需要指定账号时直接调用 Python。

`wp_site_stage.py ns` 当前内置 Spaceship、Hostinger、NameSilo、OpenProvider、Ultahost、Wix 适配器，默认自动发现 `deploy_configs/domain_accounts/<name>.csv`（Hostinger 兼容 `hostiginer.csv`），也支持 `--registrar-config NAME=PATH` 与 `--registrar-account NAME=ACCOUNT`；各域名商的配置列、NS 限制与回读/未确认语义见 [批量建站总览](Readme@批量建站总览.md) 与 [域名商适配器开发约定](wp_site_deploy/registrars/README.md)。

OpenProvider 域名改 NS 前还会检查 DNSSEC：启用或未知状态默认记 `ns_action=blocked` 并阻止改 NS；先用 `wp_site_stage.py dnssec --ns-table /path/to/domains_nameservers.csv` 检查，确认需要关闭后加 `--disable` 幂等关闭并回读，等待 DS 缓存过期（常见 24–48 小时）再重跑 `ns`；只有明确承担风险时才用 `--allow-dnssec-risk` 放行。

注意：新加入 CF 的 zone 应使用 `domains_nameservers.csv` 中每个域名实际对应的 NS，不要使用任何配置文件里的固定默认 `nameserver1/nameserver2` 套用到所有域名。

#### 其他注册商（浏览器控制台手动）

没有可用 API 或选择手动修改时，按以下步骤操作：

1. 登录对应域名注册商的账号，进入该域名的 DNS/Nameservers（域名服务器）管理页面。
2. 选择使用自定义 nameservers（名称服务器）。
3. 把两条 nameservers 分别替换为该域名在 `domains_nameservers.csv` 或结果 CSV 中对应的 `nameserver1`、`nameserver2`；两份值都必须是 CF 为该 zone 实际返回的完整主机名。
4. 如页面中原有额外 nameserver 条目，移除旧条目，只保留上述两条，然后保存。
5. 如注册商启用了 DNSSEC，先按注册商流程关闭 DNSSEC 或移除旧 DS 记录，再修改 NS；否则可能出现解析验证失败。OpenProvider 可用 `wp_site_stage.py dnssec --disable` 检查并关闭；关闭后等待 DS 缓存过期（常见 24–48 小时）再改 NS。激活后如需要，再在 CF 启用 DNSSEC 并把新的 DS 记录写回注册商。
6. 等待 NS 传播后，用公共解析器核对：

```powershell
Resolve-DnsName -Name example.com -Type NS -Server 1.1.1.1
```

也可用 `nslookup -type=NS example.com 1.1.1.1`。核对结果应与 CF 分配的两条 NS 完全一致。

#### 混合批次与手动待办

- 完整部署命令遇到未被任何 API 域名商适配器管理（或当前未配置 API 域名商）的域名时，会把该域名标记为 `ns_action=manual`，不中断其余域名，并在结尾按“手动原因 + 注册商”分组提示；结果 CSV 的 `registrar` 与 `ns_manual_reason` 区分阻碍类型：`registrar-not-integrated`（注册商未接入，如西部数码）、`provider-not-configured`（已有适配器但本次未加载可用配置）、`account-not-covered`（已接入 API 但当前配置账号未找到域名）、`no-api-provider`、`unmatched-provider`、`read-only-provider`。存在 `manual` 行时自动生成 `<结果名>-manual-ns.csv` 待办清单（含两条 NS、注册商、人员、原因与下一步），汇总会打印文件路径与后续 `activation --trigger-check`、`cf-provision` 命令。鉴权/网络/限流类查询错误会记为 `error`，不会误标为 `manual`；写入结果不明、无法确认成功或回读/回显不一致时记为 `unverified`，需要到注册商控制台核对；Ultahost 无回读接口、Wix 当前 NS 与 `GET` 回读仍 403（恰好 2 个 NS），二者请求成功且响应回显与目标一致时按成功处理并记 `updated`。OpenProvider 域名 DNSSEC 为 `enabled` / `unknown` 时记 `blocked`，需先运行 `dnssec --disable` 并等待 DS 过期，或显式 `--allow-dnssec-risk` 放行。
- 主表 `注册商` 可直接填写 `西部数码`/`west.cn`（规范为 `westcn`）、`Truehost`、`GoDaddy`、`Namecheap`、`阿里云`、`腾讯云` 等未接入适配器的注册商，程序会按 manual 处理；其他未接入名称可在 `site_table.json` 的 `registrars` 中映射为自定义标识。这些别名不代表本工作流已接入该注册商的 API 适配器，也不要因为 `manual` 就认为程序出错。
- 如果整批都没有可用 API 域名商配置，完整部署会在预检阶段报错并列出本表注册商，提示改用 `--skip-ns` 或先运行 `wp_site_stage.py ns` 生成带原因的待办；独立 `ns` 阶段不会中断，会将全部域名标为 `manual`。
- `cf_batch_activate.py` 遇到同样情况也会在结果 CSV 中记为 `ns_action=manual`。
- 也可以整体使用 `--skip-ns`（`deploy_wpsitesonline.py` 或 `cf_batch_activate.py`）跳过自动改 NS，只生成 zone 与 NS 表；只跑单个环节时可用 `wp_site_stage.py cf-zone-dns` 生成 NS 表，再用 `wp_site_stage.py ns --ns-table ... --table ...` 生成带原因的 `manual` 待办结果 CSV 与 `<结果名>-manual-ns.csv`。使用 `--no-wait` 时仍有 manual/pending 也可能退出码为 0，请同时核对汇总与结果 CSV。
- 手动修改并确认传播后，可用下面的命令检查并等待激活（不修改注册商 NS）；激活阶段与结果汇总在超时后会提示加 `--trigger-check` 重试，但催激活只是进入 Cloudflare 优先检查队列，不代表立即 `active`：

```powershell
# 仅查询 zone 状态
python $pys/cf_api/cloudflare_dns_tool.py --list-zones --zone-status all

# 独立激活阶段：只检查/等待现有 zone，不写 DNS、不建站
python $pys/wp_site_stage.py activation `
  --cf-config /path/to/cf_config.csv `
  --cf-account account1 `
  --table /path/to/table.csv `
  --trigger-check

# 或使用旧批处理脚本的 CSV 输入轮询激活状态（同时会处理 zone）
python $pys/cf_batch_activate.py `
  --cf-config /path/to/cf_config.csv `
  --cf-account account1 `
  --domains /path/to/table.csv `
  --skip-ns --wait --trigger-check
```

### 等待与核对激活

CF 会周期性检查注册商侧 NS。状态查询：

```powershell
Get-CFZoneInfoFromTable -Table /path/to/domains.conf |
    Format-Table Zone, status, ID, 'Name Servers'
```

也可以使用：

```powershell
Add-CFZoneCheckActivation -Account account1 -Table /path/to/domains.conf `
  -ConfigPath $cf_config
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

激活时间的经验边界：NS 已正确时，CF 可能在几分钟内判定 `active`；NS 刚改或解析尚未传播时，可能需要数十分钟到数小时。当前 Python 主实现用 `--max-retries`（默认 20）、`--retry-gap`（默认 30 秒）与 `--wait-basic`（默认 0）控制等待窗口；PowerShell 包装保留 `-MaxRetryTimes`、`-RetryGap`、`-WaitTimeBasic` 同名参数。该窗口不保证覆盖所有激活延迟。`cf_batch_activate.py` 的 `--wait` 总预算默认 1800 秒（`--activation-timeout`）。

CF 面板的 pending zone 通常提供 “Check nameservers now” 按钮；API 对应 `PUT /zones/{zone_id}/activation_check`。调用成功只表示进入优先检查队列，不代表立即 `active`。Python 主实现提供 `--trigger-check`，在等待期间对 pending zone 触发检查；PowerShell 包装未暴露该参数，需要直接调用 Python。`cf_batch_activate.py` 的 `--trigger-check` 与 `--wait` 同用。`domain_fix` 的回访逻辑也会调用该端点，但它同时会做其他修复，不建议仅为催激活而运行。

状态不是 `active` 时，按以下顺序排查：

- **`pending`**：注册商是否真的保存了两条 NS；是否还保留旧 NS；NS 名称是否与 CF 返回值完全一致；等待解析传播后重试。
- **`moved`**：zone 是否被移动到其他账号或服务商；注册商 NS 是否仍指向旧服务商。旧账号中残留的 `moved` zone 可能占用 zone 名额并导致新建 zone 返回 `429 code 1118`；确认不再需要后，可用 `wp_site_stage.py cf-remove-moved --cf-account <账号>` 预览，确认后加 `--execute` 删除仍为 `moved` 的旧记录（默认只预览，不触碰 `active`/`pending`）。
- **注册商侧限制**：域名是否过期、被暂停、处于 `clientHold`，或注册商不允许修改 NS。
- **DNSSEC**：注册商是否仍启用旧 DNSSEC/DS 配置；先处理再重试。
- **API 限流**：CF 返回 429 时降低查询频率，等待冷却后重试。
- **zone 已 `active` 但 HTTPS 仍不可用**：这是证书签发延迟，不是激活失败；见 [Cloudflare 域名配置说明](ReadMe@Cloudflare域名配置@SSL@邮箱转发与投诉邮件.md)。

### 激活后

激活只完成“域名归 CF 托管”，不阻塞 DNS、SSL、基础安全与加速配置；只有邮箱转发要求 zone 已激活。要上线网站，还需要：

- 配置 DNS 记录：完整部署会在 zone/DNS 阶段写入 `@`、`www`（默认不写泛解析 `*`，需要时显式加 `--include-wildcard`），目标 IP 按每行解析：主表 `反代服务器` 列显式值优先（基础方案指向后端 `ip`，增强反代指向独立反代 IP），该列留空或整列缺省时取 `server_config.json` 的 `ip_reverse`（或回退的 `ip`），默认开启橙云代理。两种后端工作模式与列规则见 [wp_site_deploy 部署说明](wp_site_deploy/README.md)。
- `cf_batch_activate.py` 只负责创建 zone、更新 NS 与等待激活，不会写 DNS 记录或执行 provision；激活后仍需运行 `wp_site_stage.py cf-zone-dns` 与 `cf-provision`（或完整部署）才能配置 DNS、代理、SSL、安全与邮箱转发。不要仅凭 zone 已 `active` 判断配置已完成。
- 配置 SSL、基础安全与免费加速：完整部署会自动执行 provision；也可以单独使用 `Add-CFZoneConfig` 或 `cloudflare_dns_tool.py --provision`。这些设置在 zone 未激活时即可写入，不要求先等待激活。
- 配置邮箱转发：要求 zone 为 `active` 且目标邮箱在当前 CF 账号已验证；未激活时结果记 `deferred:requires-active-zone`，待激活后补配。默认目标是域名所属 CF 账号的注册邮箱，可用 `--forward-email` 或账号配置 `forward_email` 列覆盖；未验证的额外目标记 `pending_verification` 且不修改 DNS/MX/路由。其它默认参数可由独立的 JSON（`--cf-defaults` 或账号 CSV/Excel 同目录 `cf_config.json`）提供，也可用 `--ssl-mode`、`--security` 等命令行参数指定；具体见 [Cloudflare 域名配置说明](ReadMe@Cloudflare域名配置@SSL@邮箱转发与投诉邮件.md)。
- 在宝塔创建站点、上传网站数据、更新 nginx（完整部署流程；站点数据上传与解压通常不在本流程内）。

## 模式对照

| 目标 | 命令组合 | 写入或网络行为 | 前置条件 | 结果 |
| --- | --- | --- | --- | --- |
| 仅建 zone | `Add-CFZoneDNSRecords -Domains <表>` | 对每个域名执行 `POST /zones` | 域名不在目标账号 | 新建 zone，状态 `pending`；已存在域名报错并继续 |
| 建 zone 并取 NS | 上一行加 `Get-CFZoneNameServersTable` | 读取 zone 并写本地 CSV | zone 已存在 | 得到两条 NS |
| 建 zone 并改 NS | 上一行加 `Update-SSNameServers`（旧入口，仅 Spaceship），或改用 `wp_site_stage.py ns --registrar-config ...` | 调 API 域名商修改 NS；旧入口仅支持 Spaceship | NS CSV 与对应域名商配置可用 | 注册商 NS 改为 CF 分配值 |
| 建 zone、改 NS 并等待激活 | 上一行加状态查询或轮询 | 只读 CF 状态 | NS 已改 | `active` 或超时 |
| 手动改 NS 批次 | `deploy_wpsitesonline.py --skip-ns` 或 `cf_batch_activate.py --skip-ns`，手动修改后用 `cf_batch_activate.py --skip-ns --wait` 检查 | 只读/写 CF，不自动调用 API 域名商改 NS | NS 表已生成，注册商控制台可操作 | 结果 CSV 记录 `manual` 待办，激活后为 `active` |
| 完整部署 | `python $pys/deploy_wpsitesonline.py --cf-account account2 --table /path/to/table.csv` 或 `Deploy-WpSitesOnline -FromTable /path/to/table.csv -CfAccount account2` | 建 zone、DNS、NS、配置、宝塔建站、nginx | 完整配置 | 网站上线 |
| 幂等建 zone | Python `--provision --create-zone` 并关闭其他步骤 | 查已有 zone，缺的才创建 | CF 配置与域名表 | 已有 zone 复用，新 zone 创建，输出 CSV |

## 幂等建 zone（Python）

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

说明：

- 先查目标账号已有 zone，缺的才创建；已有 zone 直接复用。
- 上述开关关闭 DNS、邮箱、SSL、安全、加速与激活等待；除 zone 查询与创建外不修改账号。
- 本节只建 zone；若要同时等待激活，去掉 `--no-activation`，并确保已先改注册商 NS；否则会在每个域名上等到超时。`--provision` 的默认顺序为 DNS → SSL 模式 → 基础安全/加速 → 激活等待（默认 300 秒）→ 邮箱转发；去掉 `--no-activation` 不会延迟 DNS、SSL、基础安全或加速写入，只会在配置写入后等待激活，再尝试邮箱转发。
- `--provision` 目前不使用 `--dry-run` 阻止 `--create-zone`；不要把它当预览。
- `.conf` 或 `.txt` 表格按每行第一个 token 取域名；`.csv` 需要 `domain` 列。
- 省略 `--select-account` 时使用配置中的全部账号，未找到的 zone 会创建在第一个账号。
- `--provision` 默认还会配置 DNS/邮箱/SSL/安全/加速；默认参数从独立的默认参数 JSON 读取（`--cf-defaults` 或账号 CSV/Excel 同目录 `cf_config.json`），也可用命令行参数显式指定，详见 [Cloudflare 域名配置说明](ReadMe@Cloudflare域名配置@SSL@邮箱转发与投诉邮件.md)。

## 批量脚本 cf_batch_activate.py

手动步骤适合少量域名或排查；批量和重复执行使用：

```powershell
python $pys/cf_batch_activate.py --help
```

典型调用：

```powershell
# 只预览：不创建 zone、不改 NS
python $pys/cf_batch_activate.py `
  --cf-config /path/to/cf_config.csv `
  --cf-account cfz1 `
  --domains /path/to/table.csv `
  --ss-account dezhe `
  --output /path/to/preview.csv `
  --what-if

# 实际写入并等待激活
python $pys/cf_batch_activate.py `
  --cf-config /path/to/cf_config.csv `
  --cf-account cfz1 `
  --domains /path/to/table.csv `
  --ss-account dezhe `
  --output /path/to/result.csv `
  --wait --trigger-check
```

- 默认真实写入；`--what-if`/`--dry-run` 只预览；`--apply` 仅为兼容旧命令保留，不改变行为。
- 启动时打印 `[并发]`：批量线程、CF 最小请求间隔、Spaceship 账号探测并发；`--cf-interval` 可调 CF 间隔（默认 0.5 秒），`--wait` 时还会打印激活轮询间隔与预算。
- 控制台每行带 `YYYY-MM-DD HH:MM:SS [LEVEL]` 前缀；默认逐域名输出 `[i/n] 域名` 的处理结果，包括 zone 创建/复用、NS 检查/更新/跳过、催激活、激活状态变化、每轮 `active/pending` 汇总与待激活域名列表。`--verbose` 输出更详细的调试信息。
- 催激活设计：`--trigger-check` 仅与 `--wait` 同用；对每个 pending 域名调用一次 Cloudflare `PUT /zones/{zone_id}/activation_check`，同一运行内每个域名最多触发一次，触发成功或失败都会逐域名提示；触发失败只记警告，不把该域名判为失败。
- Spaceship 配置默认按 CSV 优先查找：`spaceship_config.csv` → `domain_accounts/spaceship.csv` → `spaceship_config.json`；`--ss-config` 显式指定优先。
- `--skip-ns` 只建 zone 并取 NS，不碰注册商；可和 `--wait` 同用，用于手动改 NS 后检查激活。
- `--domains` 接受统一建站主表（CSV/TSV，默认英文表头并兼容中文别名，列顺序无关）；无表头 `.conf`/`.txt` 会在写入前直接报错，旧英文表头 CSV 按统一表头映射读取并忽略未识别列，主表的非法行与重复域名直接报错。
- `--wait` 才轮询激活；默认只查询一次状态并写入 CSV。
- 结果 CSV 字段：`account,domain,zone_id,zone_action,zone_status,nameserver1,nameserver2,ns_action,activation,error,timestamp`。
- 不在任何 Spaceship 账号中的域名记为 `ns_action=manual`，不写入 `error`，需要手动改 NS；其余域名继续处理。未启用 `--wait` 时退出码可能为 0，启用 `--wait` 且未激活会按超时返回 2，请同时核对结果 CSV 的 `ns_action` 列。
- 失败重跑是幂等的：已有 zone 复用、NS 一致跳过、已 `active` 的 zone 不再触发检查。
- 写入顺序是先建 zone、再改 NS；若域名不在 Spaceship 账号中，zone 会保留但 NS 不会自动改，CSV 记 `ns_action=manual`，需要手动改 NS 或补上对应注册商账号后重跑。

PowerShell 入口 `Invoke-CFBatchActivate` 位于 [Cloudflare.psm1](../../../../PS/Cloudflare/Cloudflare.psm1)，参数与 Python 脚本一一对应；两者都支持显式 `-TableConfig` / `--table-config` 或自动查找 `deploy_configs/site_table.json`（旧脚本不读取 `deploy_defaults.json`）：

```powershell
# 只读预览：不创建 zone、不改 NS
Invoke-CFBatchActivate -CfAccount cf10 -Domains /path/to/table.csv -SsAccount dezhe -WhatIf

# 使用自定义表头别名配置
Invoke-CFBatchActivate -CfAccount cf10 -Domains /path/to/table.csv -TableConfig /path/to/site_table.json -WhatIf

# 小批写入：先处理 5 个
Invoke-CFBatchActivate -CfAccount cf10 -Domains /path/to/table.csv -SsAccount dezhe -Limit 5

# 全量写入并等待激活
Invoke-CFBatchActivate -CfAccount cf10 -Domains /path/to/table.csv -SsAccount dezhe -Wait -TriggerCheck
```

不加 `-Limit` 时处理表内全部域名；已有 zone 会复用，已 `active` 的不会重复触发激活检查。只跑前 N 条时加 `-Limit N`；要从第 N 条之后继续，加 `-Offset N`。

- 默认真实写入；`-WhatIf`/`-Preview` 只预览；`-Apply` 仅为兼容旧命令保留，不改变行为。
- 控制台先打印模式、`-Threads`、`-CfInterval`、`-Offset`、`-Limit`、`-Wait`，再输出 Python 的 `[并发]` 与分阶段进度；CF 间隔用 `-CfInterval` 调整。
- `-CfConfig` 默认取 `$cf_config`；`-SsConfig` 默认按 CSV 优先查找 `$deploy_configs/spaceship_config.csv` → `$deploy_configs/domain_accounts/spaceship.csv` → `$deploy_configs/spaceship_config.json`。CF 账号配置请显式传 CSV（如 `-CfConfig /path/to/cf_config.csv`），旧版 JSON 仅当包含 `accounts` 时可用作账号配置；独立的 `cf_config.json` 只保存默认参数，不能作为账号配置；`-SsConfig` 显式指定优先。
- 返回 Python 进程的退出码：0=完成，1=存在失败项，2=激活等待超时。

不修补 `Add-CFZoneDNSRecords`：它仍保持单步 zone/DNS 语义；完整部署改由 Python 入口先读取现有 zone、复用已存在项，不再依赖该函数。

效率说明：脚本在本次运行内缓存域名→Spaceship 账号归属，更新 NS 时直接向归属账号提交，避免第二次全账号扫描；CF 侧用共享限速器，`--cf-interval`/`-CfInterval` 可把默认 0.5 秒调到 0.2～0.3 秒（遇到 429 会自动重试并自适应放大间隔）。

## 与完整部署的关系

`Deploy-WpSitesOnline` 的 Python 实现会先读取目标账号的现有 zone：已存在的复用并补 DNS，缺失的才创建，因此与先按本文单独建 zone 的流程可以重复执行，不会再对已存在域名逐个报错。完整部署还会在激活后自动补配一次因 pending 延期的邮箱转发；需要严格只建 zone、不动其它配置时，仍可使用本文的 `--provision` 组合或 `cf_batch_activate.py`。

完整部署中的宝塔建站、nginx 更新与网站初始化不在本文范围。

## 失败与边界

- **域名已存在**：`Add-CFZoneDNSRecords` 的仅建 zone 模式会输出 `[ERR] 添加域名失败 <domain>: ...`，当前域名结束，后续域名继续；`cf_batch_activate.py` 与完整部署会复用已存在 zone，不报错。重复跑前先用 `Get-CFZoneInfoFromTable` 排除已存在域名。
- **新 zone 为 `pending`**：不是失败；注册商 NS 尚未生效或 CF 尚未完成验证。
- **`-Common` 不适用于批量文件**：当前实现不会按行拆分多行域名文件；请使用默认的 DF 表解析。
- **申请人映射缺失**：表中有申请人列且名字不在 `SpiderTeam.json` 时，旧解析函数可能 `Pause` 并 `exit`；先用纯域名单列或补齐映射。
- **`DFTableStructure` 缺失**：`$SiteOwnersDict` 为空或没有 `DFTableStructure` 时，DF 解析可能生成空域名并静默不建 zone；先确认 `SpiderTeam.json` 含 `"DFTableStructure": "Domain,User"`，或改用 Python 路线。
- **凭据回显**：`Set-CFCredentials` 会在控制台输出 token/key；在录屏、日志或 agent 会话中执行时，改用 Python `--config` 路线，或先静默设置 `CF_API_*` 环境变量。
- **API Token 账号的提示**：当前 `Set-CFCredentials` 在 token 模式下设置完环境变量后，仍可能输出一条“请提供 API Token 或 API Key + Email”的非终止错误。token 环境变量已设置，通常可以继续；需要无噪音时改用 Python `--config` 路线。
- **`Add-CFZoneCheckActivation` 的默认账号**：`-Account` 默认是 `account2`，不是当前会话已选的账号；调用时会重新 `Set-CFCredentials` 并切换凭据。必须显式传入目标账号，否则会查到另一个账号，或查不到本批域名。
- **跨账号**：同一域名只能存在于一个 CF 账号；在另一个账号执行 `--add-domain` 会报已存在，工具不会自动迁移。更换账号需要先在旧账号删除或转移，操作步骤见 [Cloudflare 域名配置说明](ReadMe@Cloudflare域名配置@SSL@邮箱转发与投诉邮件.md)。
- **配置账号集合不一致**：`spaceship_config.json` 与 `spaceship_config.csv` 可能各自包含不同账号；先用 `spaceship_api.py --config <配置> get-domain --all-accounts --domain <域名>` 确认归属，再用包含该账号的配置重跑。
- **域名不在 Spaceship 账号中**：完整部署与 `cf_batch_activate.py` 会记为 `ns_action=manual`，需要到注册商控制台手动改 NS；在 `wp_site_deploy` 中查看结果 CSV 的 `ns_manual_reason` 与 `<结果名>-manual-ns.csv` 待办清单：若是「已接入 API 但当前配置账号未找到该域名」，而实际是 Spaceship/Ultahost 等已接入域名，先确认配置包含对应账号或补上账号后重跑；若注册商是西部数码等在 `registrar-not-integrated` 原因下，则直接按待办手动改 NS。
- **注册商 NS 未保存**：`Update-SSNameServers` 成功只代表 API 调用成功，仍需用 `Resolve-DnsName` 或注册商面板复核。
- **PS 包装器没有 dry-run**：`Update-SSNameServers` 直接提交；先直接用 Python 加 `--dry-run` 预览。
- **限流与 zone 名额不足（1118）**：CF API 返回 429 时，底层工具按限流与重试策略处理；若错误体为 `code 1118` / `You have exceeded the limit for adding zones. Please activate some zones.`，不是普通请求频率限流，而是账号 zone 名额受限，需区分两类原因：
  - **待激活 zone 占用名额**：新账号或大量新建 zone 尚未激活时，先完成已有 zone 的 NS 更新并等待激活，再分批重跑剩余域名（每批不超过账号当次可用名额，新账号常见为 50 个）；完整部署与 `cf-zone-dns` 在该账号首次收到 1118 后会把后续未尝试创建的域名记为 `zone_action=skipped-zone-limit` 并停止继续请求，已成功部分由部署记录跳过；
  - **moved zone 占用名额**：若账号存在大量 `moved` 旧 zone，先运行 `wp_site_stage.py cf-remove-moved --cf-account <账号>` 预览并核对清单，确认后加 `--execute` 删除仍为 `moved` 的旧记录再重试。该命令只处理 `moved`，不会删除 `active`/`pending`，不能解决待激活名额不足。
  其它普通 429 仍应缩小单批数量或降低频率；完整说明见 [建站命令行说明](Readme@建站命令行说明.md) 与 [wp_site_deploy 部署说明](wp_site_deploy/README.md)。
- **基础方案（反代与后端合为一体）**：主表 `反代服务器` 列留空并让服务器 `ip_reverse` 等于 `ip`（或留空），或显式填与 `服务器` 相同的名称/IP，Cloudflare DNS 直接指向后端服务器；不需要 `vps.vps_set`，全表基础方案时完整部署自动跳过 `routes.map`，无需再加 `--skip-routes`。若服务器默认 `ip_reverse` 指向独立反代，可在 `反代服务器` 列显式填后端服务器名或 IP 覆盖为基础方案。结果 CSV 中出现 `would-update`/`updated` 等 NS 状态正常。

## 验收

- `Get-CFZoneInfoFromTable -Table <表>` 能列出本批域名；新建域名从 `pending` 变为 `active`。
- `Get-CFZoneNameServersTable -FromTable <表> -ToTable <csv>` 生成两条 NS，且与 CF 面板一致。
- 手动改 NS 的域名在注册商侧用 `Resolve-DnsName -Name example.com -Type NS -Server 1.1.1.1` 查询，返回的 NS 与 CSV 一致。
- 不需要的副作用没有发生：没有写入 DNS 记录、没有建宝塔站点、没有配置 SSL/邮箱/安全（按本文范围执行时）。

实战观察：NS 已在注册商生效时，公共解析器可能立即返回 CF 分配的 NS，CF zone 也可能在数分钟内变为 `active`；刚跑完的 `pending` 不代表失败，应先等待并复核，不要重复创建 zone。

## 相关文档

- [建站命令行说明](Readme@建站命令行说明.md)
- [wp_site_deploy 部署说明](wp_site_deploy/README.md)
- [Cloudflare 域名配置、SSL、邮箱转发与投诉邮件](ReadMe@Cloudflare域名配置@SSL@邮箱转发与投诉邮件.md)
- [Cloudflare DNS 工具说明](cf_api/ReadMe.md)
- [Spaceship NS 更新说明](spaceship_api/README@update_nameservers.md)
- [域名差集修复工具](domain_fix/README.md)
- [Cloudflare.psm1](../../../../PS/Cloudflare/Cloudflare.psm1)
- [WpOnline.psm1](../../../../PS/WpOnline/WpOnline.psm1)
- [Web.psm1](../../../../PS/Web/Web.psm1)
