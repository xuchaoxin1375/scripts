

function Set-CFCredentials
{
    <# 
    .SYNOPSIS
    设置cloudflare API的授权信息(临时地)
    这对于有多个账号需要切换的场景比较有用
    如果要长期有效或者简便起见,可以考虑在环境变量中配置相应名字的环境变量
    例如:
    $env:CF_API_TOKEN = "your_api_token"
    或者传统的
    $env:CF_API_KEY = "your_api_key"
    
    .EXAMPLE 
    Set-CFCredentials -CfAccount account2
    .EXAMPLE
    Set-CFCredentials -CfAccount account2 -CfConfig $deploy_configs/cf_config.json
    .NOTES
    查看可以用的cfaccount名字,可以打开cf_config.json文件查看
    cat $cf_config
    .Notes
    部分情况下,此命令修改CF相关环境变量会失败,如果出现这种情况,请手动设置环境变量,或者新开一个powershell窗口再试
    #>
    [CmdletBinding(DefaultParameterSetName = 'FromFile')]
    param (
        [parameter(ParameterSetName = 'FromCliToken')]
        [string]$ApiToken,
        [parameter(ParameterSetName = 'FromCliKey')]
        [string]$ApiKey,
        [parameter(ParameterSetName = 'FromCliToken')]
        [parameter(ParameterSetName = 'FromCliKey')]
        [string]$ApiEmail,
        [parameter(ParameterSetName = 'FromFile')]
        $CfConfig = "$deploy_configs/cf_config.json",

        # [parameter(ParameterSetName = 'FromFile', Mandatory = $true)]
        [alias("Account")]
        $CfAccount
    )
    if($PSCmdlet.ParameterSetName -eq 'FromFile')
    {
        $config = Get-Content $CfConfig | ConvertFrom-Json
        $account = $config."accounts"."$CfAccount"
        $Apikey = $account.cf_api_key
        $ApiEmail = $account.cf_api_email
        $ApiToken = $account.cf_api_token
        
        # 检查 CfAccount 是否存在于配置文件中(账号代号可用性检查)
        $availableCfAccountCodes = Get-CFAccountsCodeDF
        if ($CfAccount -notin $availableCfAccountCodes)
        {
            Write-Error "请检查你的输入,没有对应的CfAccount: $CfAccount"
            Write-Host "可用的CfAccount代码有: $availableCfAccountCodes"
            return $false
        }
    }
    if ($ApiToken)
    {
        # 切换为 token 认证时清理可能残留的 key/email,避免认证参数取值歧义
        Remove-Item Env:CF_API_KEY -ErrorAction SilentlyContinue
        Remove-Item Env:CLOUDFLARE_API_KEY -ErrorAction SilentlyContinue
        Remove-Item Env:CF_API_EMAIL -ErrorAction SilentlyContinue
        Remove-Item Env:CLOUDFLARE_EMAIL -ErrorAction SilentlyContinue
        $env:CF_API_TOKEN = $ApiToken
        $env:CLOUDFLARE_API_TOKEN = $ApiToken
        $global:CLOUDFLARE_API_TOKEN = $ApiToken
        Write-Host "Cloudflare API Token 已配置($env:CF_API_TOKEN)"

        Write-Host "CLOUDFLARE_API_TOKEN = $ApiToken"

        # 测试配置信息是否能成功获取信息
        curl.exe "https://api.cloudflare.com/client/v4/user/tokens/verify" -H "Authorization: Bearer $ApiToken" 
    
    }
    elseif ($ApiKey -and $ApiEmail)
    {
        # 切换为 key/email 认证时清理可能残留的 token,避免认证参数取值歧义
        Remove-Item Env:CF_API_TOKEN -ErrorAction SilentlyContinue
        Remove-Item Env:CLOUDFLARE_API_TOKEN -ErrorAction SilentlyContinue
        $global:CLOUDFLARE_API_TOKEN = $null
        # 
        $env:CF_API_EMAIL = $ApiEmail
        $env:CLOUDFLARE_EMAIL = $ApiEmail
        $global:CLOUDFLARE_EMAIL = $ApiEmail
        
        $env:CF_API_KEY = $ApiKey
        $env:CLOUDFLARE_API_KEY = $ApiKey
        $global:CLOUDFLARE_API_KEY = $ApiKey
        

        Write-Output "Cloudflare API Key 和 Email 已配置:($env:CF_API_EMAIL)&($env:CF_API_KEY)"

        # 测试配置信息是否能成功获取信息(统一走 curl,不再依赖 flarectl)
        Write-Host "Testing curl command..."
        $userInfo = curl.exe https://api.cloudflare.com/client/v4/user -H "X-Auth-Email: $CLOUDFLARE_EMAIL" -H "X-Auth-Key: $CLOUDFLARE_API_KEY"
        $userID = ($userInfo | ConvertFrom-Json).result.id

        
        $env:ACCOUNT_ID = $userID
        $global:ACCOUNT_ID = $userID
        # 打印配置信息,也可以供bash复制粘贴使用
        Write-Host @"
        CLOUDFLARE_EMAIL = $ApiEmail
        CLOUDFLARE_API_KEY = $ApiKey
        ACCOUNT_ID = $userID
        
        CLOUDFLARE_API_TOKEN = $ApiToken      
"@
    }
    else
    {
        Write-Error "请提供 API Token 或 API Key + Email"
    }
    return $userInfo
}
function Get-CFZoneID
{
    <# 
    .SYNOPSIS
    查询指定域名在 Cloudflare 账号中的 Zone ID。
    .DESCRIPTION
    调用 cloudflare_dns_tool.py 的查找模式(-f/--json --quiet),从结果中提取 zone_id。
    认证优先取当前环境变量(由 Set-CFCredentials 设置),否则回退到配置文件。
    #>
    [CmdletBinding()]
    param (
        [alias("Zone")][string]$Domain, # 要查询的域名
        [string]$Email = $env:CF_API_EMAIL, # Cloudflare 账户 Email
        [string]$APIKey = $env:CF_API_KEY, # Cloudflare 全局 API Key
        $CfConfig = "$cf_config",
        $script = "$pys/cf_api/cloudflare_dns_tool.py"
    )
    Write-Verbose "Domain: $Domain"
    Write-Verbose "Email: $Email"
    Write-Verbose "APIKey: $APIKey"

    $authArgs = @()
    if ($env:CF_API_TOKEN) { $authArgs = @('-t', $env:CF_API_TOKEN) }
    elseif ($Email -and $APIKey) { $authArgs = @('-e', $Email, '-k', $APIKey) }
    else { $authArgs = @('--config', $CfConfig) }

    $raw = python $script -f $Domain --json --quiet @authArgs | Out-String
    $data = $null
    try { $data = $raw | ConvertFrom-Json } catch { Write-Warning "解析查询结果失败: $raw"; return $null }
    $results = @($data.results)
    $zoneID = ""
    if ($results.Count -gt 0) { $zoneID = $results[0].zone.zone_id }

    if ($zoneID)
    {
        Write-Output $zoneID
    }
    else
    {
        Write-Output "Error: Zone ID for '$Domain' not found!"
    }
}
function Get-CFZoneDnsInfo
{
    <# 
    .SYNOPSIS
    获取域名的DNS信息(调用 cloudflare_dns_tool.py --list-dns)。
    #>
    [CmdletBinding()]
    param(
        [parameter(ValueFromPipeline = $true)]
        $Domain,
        [switch]$Json
    )
    process
    {
        Write-Verbose "processing domain: $Domain"
        $authArgs = @()
        if ($env:CF_API_TOKEN) { $authArgs = @('-t', $env:CF_API_TOKEN) }
        elseif ($env:CF_API_EMAIL -and $env:CF_API_KEY) { $authArgs = @('-e', $env:CF_API_EMAIL, '-k', $env:CF_API_KEY) }
        $jsonArg = @()
        if ($Json) { $jsonArg = @('--json', '--quiet') }
        $item = python "$pys/cf_api/cloudflare_dns_tool.py" --list-dns $Domain @jsonArg @authArgs | Out-String
        return $item + "`n"
    }
}

function Add-CFZoneDNSRecords
{
    <# 
    .SYNOPSIS
    将域名加入当前 Cloudflare 账号，并按参数决定是否添加 DNS 记录。

    .DESCRIPTION
    本命令有三种工作模式：
    - 仅建 zone（默认）：把域名逐个加入 Cloudflare 账号，不添加 DNS 记录。
    - 建 zone 并添加记录：使用 -AddRecordAtOnce 与 -Value，在建 zone 后添加根域名、www 与通配符记录。
    - 仅添加记录：使用 -AddRecordOnly、-AddRecordAtOnce 与 -Value，向已有 zone 添加记录。

    认证信息由 Set-CFCredentials 写入当前会话的环境变量；没有环境变量时，脚本把 --config $cf_config 传给 Python 工具，请确保 $cf_config 指向实际配置文件。每个域名单独调用 cloudflare_dns_tool.py，默认串行执行。
    已存在的 zone 在“仅建 zone”模式下会报错，但不会中断后续域名；重复执行前先排除已存在域名。

    .PARAMETER Domains
    域名表，可以是文件路径或多行字符串。默认按 DF 表解析，第一列是域名，可包含申请人列；使用 -Common 时按原样传入。批量文件不要使用 -Common，当前实现不会按行拆分。

    .PARAMETER AddRecordAtOnce
    建 zone 后添加 DNS 记录，需要同时提供 -Value。该模式不复用已存在的 zone；已有 zone 请使用 -AddRecordOnly。

    .PARAMETER AddRecordOnly
    不建 zone，只向已有 zone 添加记录，需要同时使用 -AddRecordAtOnce 与 -Value。

    .PARAMETER Value
    -AddRecordAtOnce 使用的 IP 地址或记录内容。

    .PARAMETER Type
    记录类型，默认 A；也支持 MX。

    .PARAMETER RecordNames
    要添加的记录名，默认 www 与 *；根域名默认也会添加，除非使用 -No2LDDomain。

    .PARAMETER Force
    跳过确认提示。

    .EXAMPLE
    # 仅建 zone：只把域名加入 Cloudflare 账号，不添加 DNS 记录。
    Set-CFCredentials -CfConfig $cf_config -Account account1
    Add-CFZoneDNSRecords -Domains C:/path/domains.conf

    .EXAMPLE
    # 建 zone 并添加 DNS 记录。
    Set-CFCredentials -CfConfig $cf_config -Account account1
    Add-CFZoneDNSRecords -Domains C:/path/table.conf -AddRecordAtOnce -Value 192.0.2.10

    .EXAMPLE
    # 仅向已有 zone 添加 DNS 记录。
    Set-CFCredentials -CfConfig $cf_config -Account account1
    Add-CFZoneDNSRecords -Domains C:/path/table.conf -AddRecordOnly -AddRecordAtOnce -Value 192.0.2.10

    .NOTES
    本命令只处理 zone 与 DNS 记录，不修改注册商 nameservers，不在宝塔面板建站，不配置 SSL、邮箱转发、安全与加速，也不等待 zone 激活。新建 zone 通常为 pending，注册商 NS 生效后才会变为 active。
    Parallel 参数（-Parallel）保留以兼容旧调用，但实现为串行调用 Python 工具（工具自带限流与重试）。
    Cloudflare 推荐使用 API Token；若使用 API Key，需在 Cloudflare 控制台的 API Tokens 页面确认该认证方式是否启用：https://dash.cloudflare.com/profile/api-tokens
    批量建 zone、改注册商 NS 与等待激活的完整编排使用 Invoke-CFBatchActivate；本命令保持单步 zone/DNS 语义。
    完整批量部署流程见 wp/woocommerce/woo_df/pys/Readme@建站命令行说明.md；“在 Cloudflare 账号中添加域名并激活”专文见 wp/woocommerce/woo_df/pys/ReadMe@CF账号添加域名@获取NS与激活.md。
    #>
    [CmdletBinding(SupportsShouldProcess)]
    param (
        # 
        [alias('Table')]
        $Domains = "$Desktop\table.conf",
        # 默认使用私人模式DF,启用Common开关变成通用模式
        [switch]$Common,
        # 域名添加模式(todo提供内部判断,根据IP类型自动选择类型)
        $Type = 'A' ,
        [alias('IP', 'Content')]
        $Value
        ,
        # $DefaultDNSRecord = $true,
        $RecordNames = @("www", "*"),
        [switch]$No2LDDomain,
        # 考虑到安全性,分为两个步骤(添加域名,然后你更该域名供应商管理面板更新dns,最后回到cloudflare进行域名的dns记录(ip解析)添加)
        # 第一遍运行不带下面参数的命令;第二遍运行带$AddRecordAtOnce参数的命令

        # 添加完域名后,是否立即添加对应的DNS记录(默认不添加)
        [switch]$AddRecordAtOnce,
        # 仅添加域名的DNS记录,不检查域名是否被添加(如果域名尚未被添加到cloudflare,那么添加dns记录就会失败跳过)
        [switch]$AddRecordOnly,
        # 允许同名 A/AAAA 多值(同一主机名多个 IP);默认关闭,同名只保留一条
        [switch]$AllowMultiValue,
        # 强制执行,不进行确认
        [switch]$Parallel,
        [switch]$Force
    )
   
    if(Test-Path $Domains)
    {
        $Domains = Get-Content $Domains -Raw
    }
    if(!$Common)
    {
        Write-Host "Mode:DF"
        $res = Get-DomainUserDictFromTable -Table $Domains
        $Domains = $res | ForEach-Object { $_.Domain }
    }
    # 遍历检查解析出来的域名
    # $domains | ForEach-Object {
        
    #     Write-Host "Domains: $_"
    # }
    Write-Host "Domains: $Domains"

    $msg = $Domains | Format-DoubleColumn | Out-String
    Write-Host $msg
    # pause

    if ($Force -and -not $Confirm) #或 if ($Force -and !$Confirm)
    {
        # 将消息确认级别设置为关闭,即将询问偏好设置为低,让用户不需要再交互确认后续的动作,直接执行
        $ConfirmPreference = 'None'
    }
    if($PSCmdlet.ShouldProcess("Cloudflare DNS Records", "Add DNS records for domains"))
    {
        Write-Host "start add dns records..."
    }
    else
    {
        Write-Host "Skipped"
        return
    }
    # 统一走 cloudflare_dns_tool.py:逐个域名创建 zone(可选)并添加 DNS 记录。
    # Python 工具自带限流与重试,这里保持串行,避免外部再叠加并发。
    $authArgs = @()
    if ($env:CF_API_TOKEN) { $authArgs = @('-t', $env:CF_API_TOKEN) }
    elseif ($env:CF_API_EMAIL -and $env:CF_API_KEY) { $authArgs = @('-e', $env:CF_API_EMAIL, '-k', $env:CF_API_KEY) }
    else { $authArgs = @('--config', "$cf_config") }
    $multiArgs = @()
    if ($AllowMultiValue) { $multiArgs = @('--allow-multi-value') }

    foreach ($domainItem in $Domains)
    {
        $domain = "$domainItem".ToLower()
        Write-Host "正在处理域名:$domain"
        $addArgs = @()
        if (!$AddRecordOnly) { $addArgs += @('--add-domain', $domain) } else { $addArgs += @('-z', $domain) }

        if ($AddRecordAtOnce -or $AddRecordOnly)
        {
            $recordNamesForIt = @($RecordNames)
            if (!$No2LDDomain) { $recordNamesForIt += $domain }
            Write-Host "Record names to add: $recordNamesForIt"
            foreach ($item in $recordNamesForIt)
            {
                Write-Host "Adding DNS record: $domain|$item -> $Value ($Type)"
                if ($Type -eq 'MX')
                {
                    $addArgs += @('--add-record', "${item}:MX:$Value", '--no-proxied')
                }
                else
                {
                    $addArgs += @('--add-record', "${item}:${Type}:$Value")
                }
            }
        }

        python "$pys/cf_api/cloudflare_dns_tool.py" @addArgs @authArgs @multiArgs
    }
}

function Add-CFZoneConfig
{
    <#
    .SYNOPSIS
    利用 Cloudflare API 配置域名的 DNS、SSL 模式、基础安全、加速与邮箱转发。

    .DESCRIPTION
    调用 cloudflare_dns_tool.py 的 --provision --no-activation 模式，不等待 zone 激活。
    DNS、SSL 模式、基础安全与加速在 zone 未激活（pending）时即可写入；邮箱转发要求 zone 已激活，
    未激活时结果记为 deferred:requires-active-zone，待 zone 激活后重新运行本命令补配。
    #>
    [CmdletBinding()]
    param(
        $Account,
        $Ip = "",
        $CfConfig = "$cf_config",
        $script = "$pys/cf_api/cloudflare_dns_tool.py",
        $Table = "$desktop/table.conf"
    )
    Write-Host "正在配置cloudflare域名邮箱转发和安全选项开关..."
    Write-Output $PSBoundParameters
    Get-DomainUserDictFromTableLite -Table $Table
    Write-Verbose "调用python脚本cloudflare_dns_tool.py(provision模式)设置域名配置..."

    # 仅在提供值时附加可选参数,避免空账号/空IP传给 argparse
    $selectArgs = @()
    if ($Account) { $selectArgs = @('--select-account', $Account) }
    $ipArgs = @()
    if ($Ip) { $ipArgs = @('--server-ip', $Ip) }

    python $script --provision --provision-table $Table --config $CfConfig @selectArgs @ipArgs --no-activation
}
function Add-CFZoneCheckActivation
{
    <# 
    .SYNOPSIS
    检查表格中域名的 Cloudflare 激活状态
    .DESCRIPTION
    调用 cloudflare_dns_tool.py --list-zones 读取各 zone 状态并打印。
    认证优先取当前环境变量(由 Set-CFCredentials 设置),否则回退配置文件。
    #>
    [CmdletBinding()]
    param (
        $Account = "account2",
        $Table = "$desktop/table.conf",
        $ConfigPath = "$cf_config"
    )
    Write-Host "Account format is: account[x[-y]]"
    Set-CFCredentials -CfConfig $ConfigPath -CfAccount $Account

    $info = Get-CFZoneInfoFromTable -Table $Table
    foreach ($item in @($info))
    {
        Write-Host "$($item.Zone): $($item.status)"
    }
}
function Get-CFZoneInfoFromTable
{
    <#
    .SYNOPSIS
    查询 Cloudflare 账号中的域名信息。

    .DESCRIPTION
    从表格或 -Domains 读取待查询域名，调用 cloudflare_dns_tool.py --list-zones 并发读取凭据可访问账号的 zone，
    返回对象含 Zone / status / ID / 'Name Servers' 字段（兼容旧的 flarectl 输出形状）。
    运行期间在终端输出目标数量、认证来源、并发设置、各账号读取进度与结束汇总；结果对象只写入成功流，可直接管道处理。
    未出现在查询结果中的目标域名会以警告列出，便于区分“域名不在账号中”与“账号读取失败或域名拼写错误”。

    .PARAMETER Table
    域名表路径，默认桌面 table.conf。每行取第一列作为域名，空行与 # 开头的注释行会被忽略；传入非路径文本时按多行表格解析。

    .PARAMETER Domains
    直接指定待查询域名列表，给出时忽略 -Table。

    .PARAMETER Json
    以 JSON 字符串返回结果；没有匹配时返回 []。

    .PARAMETER Account
    指定配置文件中的一个 CF 账号代号（兼容 -CfAccount），给出时只查询该账号。优先级高于环境变量凭据；不指定时优先使用 Set-CFCredentials 写入的环境变量凭据（单账号），两者都没有才查询配置文件中的全部账号。

    .PARAMETER CfConfig
    与 -Account 配合使用的 CF 配置文件路径（JSON、CSV 或 Excel）。省略时优先使用已存在的 $cf_config，否则沿用 Python 工具的默认配置文件。

    .PARAMETER ThrottleLimit
    单账号内 zone 并发数，范围 0 到 20；0（默认）表示沿用 Python 工具的 --speed eco 档位。别名 Threads。

    .PARAMETER AccountWorkers
    账号级并发数，范围 0 到 20；0（默认）表示沿用 Python 工具的 --speed eco 档位。

    .PARAMETER Script
    cloudflare_dns_tool.py 路径。默认取 $pys/cf_api/cloudflare_dns_tool.py；$pys 未设置时回退仓库相对路径。

    .EXAMPLE
    Get-CFZoneInfoFromTable -Table /path/to/domains.conf | Format-Table Zone, status, ID, 'Name Servers'

    .EXAMPLE
    Get-CFZoneInfoFromTable -Account cf10 -Table /path/to/domains.conf

    .EXAMPLE
    Set-CFCredentials -CfAccount cf10
    Get-CFZoneInfoFromTable -Domains example.com, example.org

    .EXAMPLE
    Get-CFZoneInfoFromTable -Table /path/to/domains.conf -ThrottleLimit 4 -AccountWorkers 2 -Json
    #>
    [CmdletBinding()]
    param(
        [alias('Domain')]$Table = "$home/desktop/table.conf",
        [string[]]$Domains,
        [switch]$Json,
        [alias('CfAccount')][string]$Account,
        [string]$CfConfig = '',
        [alias('Threads')]
        [ValidateRange(0, 20)]
        [int]$ThrottleLimit = 0,
        [ValidateRange(0, 20)]
        [int]$AccountWorkers = 0,
        $script = "$pys/cf_api/cloudflare_dns_tool.py"
    )

    # 解析目标域名：支持文件路径、多行文本与 -Domains 列表，统一转为小写根域名并去重。
    $sourceLabel = ''
    $rawLines = @()
    if ($Domains)
    {
        $rawLines = @($Domains)
        $sourceLabel = '-Domains 参数'
    }
    elseif (Test-Path -LiteralPath $Table)
    {
        $Table = (Resolve-Path -LiteralPath $Table).Path
        $rawLines = @(Get-Content -LiteralPath $Table -Encoding UTF8)
        $sourceLabel = "表格 $Table"
    }
    else
    {
        if ("$Table" -match '[\\/]' -or "$Table" -match '\.(conf|csv|txt)$')
        {
            throw "域名表不存在: $Table；请检查路径，或用 -Domains 直接传入域名。"
        }
        $rawLines = @("$Table" -split "`r?`n")
        $sourceLabel = '多行表格文本'
    }

    $targetNames = [System.Collections.Generic.List[string]]::new()
    $targetSet = [System.Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
    foreach ($raw in $rawLines)
    {
        foreach ($line in ("$raw" -split "`r?`n"))
        {
            $text = "$line".Trim()
            if (!$text -or $text.StartsWith('#')) { continue }
            $token = ($text -split '[\s,;]+' | Where-Object { $_ } | Select-Object -First 1)
            if (!$token) { continue }
            if ($token -match '^[a-z][a-z0-9+.-]*://')
            {
                try { $token = ([Uri]$token).Host } catch { continue }
            }
            else
            {
                $token = ($token -split '/')[0]
            }
            $token = $token.Trim().TrimEnd('.').ToLowerInvariant()
            if ($token.StartsWith('www.')) { $token = $token.Substring(4) }
            if ($token.StartsWith('*.')) { $token = $token.Substring(2) }
            if ($token -notmatch '\.')
            {
                Write-Warning "忽略无法识别的域名行: $text"
                continue
            }
            if ($targetSet.Add($token)) { $targetNames.Add($token) }
        }
    }
    if ($targetNames.Count -eq 0)
    {
        throw "未从 $sourceLabel 解析到任何域名；请检查文件内容或用 -Domains 直接传入域名。"
    }

    if (!(Get-Command python -ErrorAction SilentlyContinue))
    {
        throw "找不到 python 命令；请先安装 Python 并确保 PATH 可用。"
    }
    if ([string]::IsNullOrWhiteSpace($script) -or !(Test-Path -LiteralPath $script))
    {
        $candidate = Join-Path $PSScriptRoot "../../wp/woocommerce/woo_df/pys/cf_api/cloudflare_dns_tool.py"
        if (Test-Path -LiteralPath $candidate)
        {
            $script = (Resolve-Path -LiteralPath $candidate).Path
        }
        else
        {
            throw "找不到 cloudflare_dns_tool.py: $script；请加载 PwshVar 设置 `$pys，或用 -Script 指定。"
        }
    }

    $authArgs = @()
    $scopeLabel = ''
    if ($Account)
    {
        if (!$CfConfig -and $cf_config -and (Test-Path -LiteralPath "$cf_config"))
        {
            $CfConfig = "$cf_config"
        }
        if ($CfConfig -and !(Test-Path -LiteralPath $CfConfig))
        {
            throw "CF 配置文件不存在: $CfConfig；请检查 -CfConfig，或省略该参数以使用 Python 工具的默认配置。"
        }
        if ($CfConfig) { $authArgs += @('--config', $CfConfig) }
        $authArgs += @('--select-account', $Account)
        $scopeLabel = if ($CfConfig) { "单账号 $Account（配置 $CfConfig）" } else { "单账号 $Account（Python 默认配置）" }
    }
    elseif ($env:CF_API_TOKEN)
    {
        $authArgs = @('-t', $env:CF_API_TOKEN)
        $scopeLabel = '单账号（环境变量 CF_API_TOKEN）'
    }
    elseif ($env:CF_API_EMAIL -and $env:CF_API_KEY)
    {
        $authArgs = @('-e', $env:CF_API_EMAIL, '-k', $env:CF_API_KEY)
        $scopeLabel = '单账号（环境变量 CF_API_EMAIL/CF_API_KEY）'
    }
    else
    {
        $scopeLabel = '全部账号（Python 默认配置）'
        if ($env:CF_API_EMAIL -or $env:CF_API_KEY)
        {
            Write-Warning "Cloudflare 环境变量凭据不完整（需要 CF_API_EMAIL 与 CF_API_KEY 同时存在）；本次将查询配置文件中的全部账号。"
        }
        Write-Host "[CF] 未指定 -Account 且无完整环境变量凭据：本次查询配置中的全部账号；账号多时较慢，可用 -Account <账号名> 或 Set-CFCredentials 限定单账号。"
    }

    $zoneWorkerLabel = if ($ThrottleLimit -gt 0) { "$ThrottleLimit（-ThrottleLimit）" } else { '默认档位' }
    $accountWorkerLabel = if ($AccountWorkers -gt 0) { "$AccountWorkers（-AccountWorkers）" } else { '默认档位' }

    $pythonArgs = @('-u', '-X', 'utf8', $script, '--list-zones', '--zone-status', 'all')
    if ($authArgs.Count -gt 0) { $pythonArgs += $authArgs }
    if ($ThrottleLimit -gt 0) { $pythonArgs += @('--workers', "$ThrottleLimit") }
    if ($AccountWorkers -gt 0) { $pythonArgs += @('--account-workers', "$AccountWorkers") }

    $startedAt = Get-Date
    Write-Host ("[CF] {0:HH:mm:ss} 开始查询 zone：目标 {1} 个；来源 {2}；范围 {3}。" -f $startedAt, $targetNames.Count, $sourceLabel, $scopeLabel)
    Write-Host ("[CF] zone 并发={0}；账号并发={1}。" -f $zoneWorkerLabel, $accountWorkerLabel)

    $tmp = [IO.Path]::GetTempFileName()
    $pythonArgs += @('--zones-output', $tmp)
    $previousPythonUtf8 = $env:PYTHONUTF8
    try { $previousOutputEncoding = [Console]::OutputEncoding } catch { $previousOutputEncoding = $null }
    try
    {
        $env:PYTHONUTF8 = '1'
        try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { Write-Debug "设置控制台输出编码失败: $($_.Exception.Message)" }
        & python @pythonArgs | ForEach-Object { Write-Host ("[{0:HH:mm:ss}] {1}" -f (Get-Date), $_) }
        $exitCode = $LASTEXITCODE
        if ($exitCode -ne 0)
        {
            throw "cloudflare_dns_tool.py --list-zones 退出码为 $exitCode，未能完整读取账号与 zone；请查看上方输出，修正后重试。"
        }
        if (!(Test-Path -LiteralPath $tmp))
        {
            throw "cloudflare_dns_tool.py 未生成 zone 结果文件: $tmp；请查看上方输出。"
        }
        $rows = @(Import-Csv -LiteralPath $tmp -Encoding UTF8)
    }
    finally
    {
        if ($null -eq $previousPythonUtf8)
        {
            Remove-Item Env:PYTHONUTF8 -ErrorAction SilentlyContinue
        }
        else
        {
            $env:PYTHONUTF8 = $previousPythonUtf8
        }
        if ($previousOutputEncoding) { try { [Console]::OutputEncoding = $previousOutputEncoding } catch { Write-Debug "恢复控制台输出编码失败: $($_.Exception.Message)" } }
        Remove-Item -Path $tmp -Force -ErrorAction SilentlyContinue
    }

    $matchedKeys = [System.Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
    $res = @(foreach ($row in $rows)
    {
        $rowName = "$($row.name)".Trim()
        if (!$targetSet.Contains($rowName)) { continue }
        [void]$matchedKeys.Add($rowName)
        [pscustomobject]@{
            Zone           = $row.name
            status         = $row.status
            ID             = $row.zone_id
            'Name Servers' = ($row.nameservers -replace ';', ',')
        }
    })

    $missing = @($targetNames | Where-Object { !$matchedKeys.Contains($_) })
    $elapsedSeconds = ((Get-Date) - $startedAt).TotalSeconds
    Write-Host ("[CF] {0:HH:mm:ss} 查询完成：目标 {1} 个，匹配 {2} 个，缺失 {3} 个，耗时 {4:N1} 秒。" -f (Get-Date), $targetNames.Count, $matchedKeys.Count, $missing.Count, $elapsedSeconds)
    if ($missing.Count -gt 0)
    {
        $preview = ($missing | Select-Object -First 20) -join ', '
        if ($missing.Count -gt 20) { $preview += " 等共 $($missing.Count) 个" }
        Write-Warning "以下目标域名未出现在查询结果中：$preview。请核对域名拼写，或确认它们属于当前认证可访问的账号。"
    }

    if ($Json)
    {
        if (@($res).Count -eq 0) { return '[]' }
        return (@($res) | ConvertTo-Json)
    }
    return $res
}
function Get-CFZoneNameServersTable
{
    <# 
    .SYNOPSIS
    读取域名信息并提取 name servers,保存到 3 列(domain,nameserver1,nameserver2)的 csv 文件中
    该格式可与配套的 spaceship_api 脚本配合使用,实现精准的域名服务器更改

    .PARAMETER Threads
    单账号内 zone 并发数，范围 0 到 20；0（默认）表示沿用 cloudflare_dns_tool.py 的 --speed eco 档位。

    .PARAMETER Account
    指定配置文件中的 CF 账号代号，只查询该账号；省略时沿用环境变量凭据，或查询配置文件中的全部账号。

    .PARAMETER CfConfig
    与 -Account 配合使用的 CF 配置文件路径；省略时沿用 Get-CFZoneInfoFromTable 的默认解析。
    #>
    [CmdletBinding()]
    param (
        $FromTable = "$Desktop\table.conf",
        $ToTable = "$Desktop\domains_nameservers.csv",
        # 0 表示沿用 cloudflare_dns_tool.py 的 --speed eco 档位并发。
        $Threads = 0,
        [string]$Account = '',
        [string]$CfConfig = ''
    )
    Write-Debug "CF account:[$env:CF_API_EMAIL]"
    $j = @(Get-CFZoneInfoFromTable -Table $FromTable -Threads $Threads -Account $Account -CfConfig $CfConfig)
    $core = foreach ($zoneInfo in $j)
    {
        $nameservers = "$($zoneInfo.'Name Servers')" -split ','
        [pscustomobject]@{
            domain      = $zoneInfo.Zone
            nameserver1 = "$($nameservers[0])".Trim()
            nameserver2 = "$($nameservers[1])".Trim()
        }
    }
    $core | Export-Csv -Path $ToTable -NoTypeInformation -Encoding utf8 -Force
    Write-Host "Name servers table has been saved to $ToTable"
    return $core
}

function Get-CFDNSDomains
{
    <# 
    .SYNOPSIS
    查询cloudflare中的域名信息,获取当前账号分配的DNS服务器的域名,用来替换域名供应商的域名服务器
    
    #>
    param (
        
    )
    
}

function Resolve-CFBatchSsConfig
{
    <# 
    .SYNOPSIS
    解析批量任务的 Spaceship 配置路径：CSV 优先，兼容 domain_accounts 备用路径。
    #>
    [CmdletBinding()]
    param(
        [string]$Explicit = "",
        [string]$SpaceshipConfig = "",
        [string]$DeployConfigs = ""
    )
    if (![string]::IsNullOrWhiteSpace($Explicit))
    {
        return $Explicit
    }

    $bases = @()
    if (![string]::IsNullOrWhiteSpace($DeployConfigs))
    {
        $bases += $DeployConfigs
    }
    if (![string]::IsNullOrWhiteSpace($SpaceshipConfig))
    {
        $bases += (Split-Path -Parent $SpaceshipConfig)
    }
    $bases += (Join-Path $PSScriptRoot "../../../configs/deploy_configs")

    $seen = @{}
    foreach ($base in $bases)
    {
        if ([string]::IsNullOrWhiteSpace($base))
        {
            continue
        }
        try
        {
            $fullBase = (Resolve-Path -LiteralPath $base -ErrorAction Stop).Path
        }
        catch
        {
            continue
        }
        if ($seen.ContainsKey($fullBase))
        {
            continue
        }
        $seen[$fullBase] = $true
        foreach ($relative in @("spaceship_config.csv", "domain_accounts/spaceship.csv", "spaceship_config.json"))
        {
            $candidate = Join-Path $fullBase $relative
            if (Test-Path -LiteralPath $candidate)
            {
                return $candidate
            }
        }
    }
    return ""
}

function Invoke-CFBatchActivate
{
    <# 
    .SYNOPSIS
    批量把域名加入指定 Cloudflare 账号，并按需更新 Spaceship NS、等待激活。

    .DESCRIPTION
    本命令是 cf_batch_activate.py 的 PowerShell 入口。默认真实写入：创建 zone、修改 NS。
    传入 -WhatIf 或 -Preview 只预览：读取 CF zone 与 Spaceship 当前 NS，生成计划 CSV，不修改任何账号。
    传入 -Wait 才轮询到 active 或超时。
    Spaceship 配置默认按 CSV 优先查找：spaceship_config.csv → domain_accounts/spaceship.csv → spaceship_config.json；显式 -SsConfig 优先。
    本命令只处理 zone、NS 与激活，不写 DNS 记录、不在宝塔建站、不配置 SSL/邮箱/安全。

    .PARAMETER Domains
    统一建站主表路径（CSV/TSV，默认英文表头并兼容中文别名，多余列忽略）；无表头 conf/txt 会直接报错拒绝。

    .PARAMETER TableConfig
    表头与域名商别名配置 JSON（columns/registrars）；显式指定时文件必须存在；省略时使用部署默认参数 paths.table_config，再回退 deploy_configs/site_table.json（存在才加载）。

    .PARAMETER CfAccount
    目标 CF 账号名、邮箱或序号（cf_config 中的 accounts 键）。

    .PARAMETER CfConfig
    CF 配置路径，支持 JSON/CSV/Excel。默认使用当前会话的 $cf_config。

    .PARAMETER SsConfig
    Spaceship 配置路径，支持 JSON/CSV/Excel。默认按 CSV 优先查找：
    $deploy_configs/spaceship_config.csv、$deploy_configs/domain_accounts/spaceship.csv、
    $deploy_configs/spaceship_config.json。使用 -SkipNs 时可不提供。

    .PARAMETER SsAccount
    Spaceship 账号名；默认使用配置中的 account。脚本会在当前账号未命中时回查所有账号。

    .PARAMETER Output
    结果 CSV 路径；默认由脚本按域名表目录与运行时间生成。

    .PARAMETER Apply
    兼容旧命令；默认真实写入，此开关不改变行为。

    .PARAMETER Preview
    只预览，不创建 zone、不改 NS；等价于 -WhatIf。

    .PARAMETER SkipNs
    只建 zone 并取 NS，不更新注册商。

    .PARAMETER Wait
    更新 NS 后轮询到 active 或超时；默认只查询一次状态。

    .PARAMETER TriggerCheck
    -Wait 时首次发现 pending 就触发一次激活检查。

    .PARAMETER ActivationTimeout
    等待激活的总预算（秒），默认 1800。

    .PARAMETER PollInterval
    轮询间隔（秒），默认 30。

    .PARAMETER Offset
    跳过前 N 个域名；默认 0。

    .PARAMETER Limit
    最多处理多少个域名；0 为不限。

    .PARAMETER Threads
    CF 建 zone / NS 更新并发数，默认 5。

    .PARAMETER CfInterval
    CF API 最小请求间隔（秒），默认 0.5。

    .PARAMETER Detailed
    输出每个域名的处理结果。

    .EXAMPLE
    # 只读预览：cf10、统一建站主表、默认 Spaceship 账号
    Invoke-CFBatchActivate -CfAccount cf10 -Domains C:/path/to/table.csv -SsAccount dezhe -WhatIf

    .EXAMPLE
    # 小批写入：先处理 5 个
    Invoke-CFBatchActivate -CfAccount cf10 -Domains C:/path/to/table.csv -SsAccount dezhe -Limit 5

    .EXAMPLE
    # 全量写入并等待激活
    Invoke-CFBatchActivate -CfAccount cf10 -Domains C:/path/to/table.csv -SsAccount dezhe -Wait -TriggerCheck

    .NOTES
    脚本入口：wp/woocommerce/woo_df/pys/cf_batch_activate.py
    文档：wp/woocommerce/woo_df/pys/ReadMe@CF账号添加域名@获取NS与激活.md
    返回 Python 进程的退出码：0=完成，1=存在失败项，2=激活等待超时。

    .LINK
    https://github.com/xuchaoxin1375/scripts
    #>
    [CmdletBinding(SupportsShouldProcess = $true)]
    param(
        [Parameter(Mandatory = $true)]
        [string]$Domains,
        [string]$TableConfig = "",
        [Parameter(Mandatory = $true)]
        [string]$CfAccount,
        [string]$CfConfig = $cf_config,
        [string]$SsConfig = "",
        [string]$SsAccount = "",
        [string]$Output = "",
        [Alias('DryRun')]
        [switch]$Preview,
        [switch]$Apply,
        [switch]$SkipNs,
        [switch]$Wait,
        [switch]$TriggerCheck,
        [double]$ActivationTimeout = 1800,
        [double]$PollInterval = 30,
        [int]$Offset = 0,
        [int]$Limit = 0,
        [int]$Threads = 5,
        [double]$CfInterval = 0.5,
        [switch]$Detailed
    )

    $env:PYTHONUTF8 = 1
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    $OutputEncoding = [System.Text.Encoding]::UTF8

    if (!(Test-Path -LiteralPath $Domains))
    {
        throw "域名表不存在: $Domains"
    }
    if ([string]::IsNullOrWhiteSpace($CfConfig) -or !(Test-Path -LiteralPath $CfConfig))
    {
        throw "CF 配置不存在: $CfConfig；请指定 -CfConfig（本机可用 cf_config.csv）"
    }
    if (!$SkipNs -and [string]::IsNullOrWhiteSpace($SsConfig))
    {
        $SsConfig = Resolve-CFBatchSsConfig -SpaceshipConfig $spaceship_config -DeployConfigs $deploy_configs
    }
    if (!$SkipNs -and ([string]::IsNullOrWhiteSpace($SsConfig) -or !(Test-Path -LiteralPath $SsConfig)))
    {
        throw "Spaceship 配置不存在: $SsConfig；默认未找到 spaceship_config.csv、domain_accounts/spaceship.csv 或 spaceship_config.json；请指定 -SsConfig 或加 -SkipNs"
    }
    if ($Offset -lt 0)
    {
        throw "-Offset 不能为负数"
    }
    if ($Limit -lt 0)
    {
        throw "-Limit 不能为负数"
    }
    if ($Threads -lt 1 -or $Threads -gt 20)
    {
        throw "-Threads 必须在 1 到 20 之间"
    }
    if ($CfInterval -lt 0)
    {
        throw "-CfInterval 不能为负数"
    }
    if (!(Get-Command python -ErrorAction SilentlyContinue))
    {
        throw "找不到 python 命令"
    }

    if ([string]::IsNullOrWhiteSpace($pys))
    {
        $candidate = Join-Path $PSScriptRoot "../../wp/woocommerce/woo_df/pys"
        if (Test-Path -LiteralPath $candidate)
        {
            $pys = (Resolve-Path -LiteralPath $candidate).Path
        }
        else
        {
            throw "找不到 pys 目录: $candidate；请先加载 PwshVar 或检查仓库结构"
        }
    }
    $script = Join-Path $pys "cf_batch_activate.py"
    if (!(Test-Path -LiteralPath $script))
    {
        throw "找不到批量脚本: $script"
    }

    $pythonArgs = @(
        "-u", "-X", "utf8", $script,
        "--cf-config", $CfConfig,
        "--cf-account", $CfAccount,
        "--domains", $Domains,
        "--activation-timeout", "$ActivationTimeout",
        "--poll-interval", "$PollInterval",
        "--offset", "$Offset",
        "--limit", "$Limit",
        "--threads", "$Threads",
        "--cf-interval", "$CfInterval"
    )
    if (![string]::IsNullOrWhiteSpace($SsConfig)) { $pythonArgs += @("--ss-config", $SsConfig) }
    if (![string]::IsNullOrWhiteSpace($TableConfig)) { $pythonArgs += @("--table-config", $TableConfig) }
    if (![string]::IsNullOrWhiteSpace($SsAccount)) { $pythonArgs += @("--ss-account", $SsAccount) }
    if (![string]::IsNullOrWhiteSpace($Output)) { $pythonArgs += @("--output", $Output) }
    $preview = $Preview -or $WhatIfPreference
    $modeLabel = if ($preview) { 'preview' } else { 'write' }
    Write-Host ("[批量] 模式={0}；Threads={1}；CfInterval={2}s；Offset={3}；Limit={4}；Wait={5}" -f $modeLabel, $Threads, $CfInterval, $Offset, $Limit, [bool]$Wait)
    if ($Wait)
    {
        Write-Host ("[批量] 激活超时={0}s；轮询间隔={1}s" -f $ActivationTimeout, $PollInterval)
    }
    if ($Apply -and $preview)
    {
        Write-Warning "-Apply 与 -WhatIf/-Preview 同时使用，按预览执行。"
    }
    if ($preview)
    {
        $pythonArgs += "--what-if"
    }
    else
    {
        $pythonArgs += "--apply"
    }
    if ($SkipNs) { $pythonArgs += "--skip-ns" }
    if ($Wait) { $pythonArgs += "--wait" }
    if ($TriggerCheck) { $pythonArgs += "--trigger-check" }
    if ($Detailed) { $pythonArgs += "--verbose" }

    Write-Verbose ("python " + ($pythonArgs -join " "))
    & python @pythonArgs | Out-Host
    $exitCode = $LASTEXITCODE
    if ($exitCode -eq 0)
    {
        Write-Verbose "批量任务完成。"
    }
    elseif ($exitCode -eq 2 -and $Wait)
    {
        Write-Warning "存在未激活域名，已到等待预算；可稍后重跑或查状态。"
    }
    else
    {
        Write-Warning "批量任务存在失败项或参数错误；查看结果 CSV 与上方输出。"
    }
    return $exitCode
}