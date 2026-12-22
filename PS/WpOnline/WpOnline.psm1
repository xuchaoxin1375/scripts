<#
WpOnline 模块:WordPress 线上运维(建站上线/插件/订单/远程更新)。
从 WordPress.psm1 迁入: WordPress 只留本地建站与总入口 Deploy-Wp,线上运维归此模块;
调用方命令名不变(自动发现同名模块)。
#>

function Deploy-WpSitesOnline
{
    <#
    .SYNOPSIS
    部署空网站到宝塔面板服务器线上环境（Python 主实现的 PowerShell 包装）。
    .DESCRIPTION
    实际部署逻辑由 Python 包 wp_site_deploy 执行；本函数把显式指定的参数映射为
    deploy_wpsitesonline.py 的命令行参数。未显式指定的参数由统一部署默认参数
    （deploy_configs/deploy_defaults.json，可用 -Defaults 指定）与 Python 内置默认值
    解析，命令行显式参数优先。需要执行其他 Python 独立阶段命令时，请直接运行
    wp_site_stage.py。

    退出码：0=完成；1=存在失败项；3=激活等待超时；130=用户中断。
    .PARAMETER HostName
    可选；服务器名称，例如 server1、server2（对应 server_config.json 的 servers）。
    省略时由主表服务器列推导，显式提供时必须与主表一致。
    .PARAMETER CfAccount
    Cloudflare 账号名称或序号；未指定时读取部署默认参数中的 deploy.cf_account，
    再回退 account1。
    .PARAMETER SitesHome
    宝塔站点总目录；未指定时读取部署默认参数，再回退 /www/wwwroot。
    .PARAMETER FromTable
    本批次建站主表路径；支持统一中文表头 CSV/TSV。可省略，此时必须存在
    部署默认参数 JSON 且其中的 table 字段配置了默认主表。
    .PARAMETER TableConfig
    可选建站表别名配置 JSON；默认查找 deploy_configs/site_table.json。
    .PARAMETER RemoteSiteTable
    上传到目标服务器的站点表路径，默认 /www/site_table.conf。
    .PARAMETER ToTable
    Cloudflare 返回的 NS 结果 CSV；默认桌面 domains_nameservers.csv。
    .PARAMETER Scheme
    routes.map 的 proxy_pass 协议：http、https、auto 或空字符串。
    .PARAMETER ReverseMode
    反代模式：base 或 tenants，默认 tenants。
    .PARAMETER AdminId
    tenants 模式的管理员 ID；默认读取环境变量 SERVER_ADMIN_ID。
    .PARAMETER RoutesMap
    本地 routes.map 路径；默认桌面 routes.map.conf。
    .PARAMETER ReverseNginxConfDir
    反代服务器 nginx 配置前缀；缺省时从 server_config.json 的 vps.nginx.prefix 读取。
    .PARAMETER SpaceshipConfig
    Spaceship 配置文件路径；缺省时按 Python 默认查找规则解析。
    .PARAMETER CfConfig
    Cloudflare 配置文件路径；缺省时按 Python 默认查找规则解析。
    .PARAMETER ServerConfig
    服务器配置文件路径；缺省时按 Python 默认查找规则解析。
    .PARAMETER WaitTimeBasic
    首轮激活检查前的基础等待秒数，默认 0。
    .PARAMETER MaxRetryTimes
    激活轮询最大轮数，默认 20。
    .PARAMETER RetryGap
    激活轮询间隔秒数，默认 30。
    .PARAMETER Onebyone
    各阶段串行执行（等价于 Python 的 --one-by-one）。
    .PARAMETER LocalDebug
    只做本地解析与 routes.map 生成，不联网、不写入远端。
    .PARAMETER Defaults
    统一部署默认参数 JSON 路径；省略时自动查找
    deploy_configs/deploy_defaults.json。显式路径必须存在。
    .PARAMETER NoDefaults
    忽略自动发现的部署默认参数 JSON；命令行显式参数与环境变量仍生效。
    .PARAMETER UltahostProxy
    Ultahost 显式代理 URL；优先级高于环境变量 ULTAHOST_PROXY 与部署默认参数。
    .PARAMETER RegistrarProxy
    域名商显式代理，格式 NAME=URL，可传入多个值；优先级高于环境变量与部署默认参数。
    .PARAMETER ResultCsv
    结果 CSV 路径；未指定时读取部署默认参数的 output.results_dir 或 Python 默认值。
    .PARAMETER LogFile
    日志文件路径；未指定时读取部署默认参数的 output.log_dir 或保持不写日志文件。
    .PARAMETER ForceStages
    强制重跑指定阶段，逗号分隔；可用 cf、ns、provision、bt、activation、routes、nginx 或 all。
    .PARAMETER TriggerCheck
    等待激活时对 pending zone 触发一次 Cloudflare activation_check。
    .PARAMETER NoWait
    不等待 Cloudflare 激活，创建或更新完成后立即结束。
    .PARAMETER ShowEffectiveConfig
    输出最终生效的部署配置 JSON（代理凭据打码）后退出，不执行部署。
    .NOTES
    使用前请配置目标服务器与反代服务器的 SSH 免密登录。Python 解释器默认使用
    python，可用环境变量 PYTHON 覆盖；包目录默认取环境变量 PYS，未设置时按
    模块位置回退到仓库的 wp/woocommerce/woo_df/pys。
    .EXAMPLE
    Deploy-WpSitesOnline -FromTable /path/to/table.csv -CfAccount account2
    .EXAMPLE
    Deploy-WpSitesOnline -FromTable /path/to/table.csv -CfAccount account2 -LocalDebug
    .EXAMPLE
    Deploy-WpSitesOnline -FromTable /path/to/table.csv -HostName server2 -CfAccount account2
    .EXAMPLE
    Deploy-WpSitesOnline -Defaults /path/to/deploy_defaults.json
    .EXAMPLE
    Deploy-WpSitesOnline -FromTable /path/to/table.csv -UltahostProxy http://127.0.0.1:7897
    #>
    [CmdletBinding()]
    param(
        # 解析当前批次域名要部署到的服务器（server_config.json 中的服务器名称）
        [alias('Host', 'Server', 'Ip')]
        $HostName = "",
        # 当前批次域名要绑定到哪个 Cloudflare 账号
        [alias('Account')]
        $CfAccount = "account1",
        # 要部署的网站在宝塔中的总目录
        [alias('wwwroot')]
        $SitesHome = "/www/wwwroot",
        # 本批次要部署的建站主表（可省略，此时读取部署默认参数的 table）
        [alias('Table')]$FromTable,
        # 可选建站表别名配置 JSON
        $TableConfig = "",
        # 网站域名表在服务器上的路径
        $RemoteSiteTable = '/www/site_table.conf',
        # CF 分配的 NS 结果 CSV
        [alias('DomainTable')]$ToTable,
        # proxy_pass 的风格，是否带上协议名
        [ValidateSet('http', 'https', 'auto', '')]
        $Scheme = 'auto',
        # 反代模式，决定反代服务器上 routes.map 的路径构造
        [ValidateSet('base', 'tenants')]
        $ReverseMode = 'tenants',
        # 服务器管理员 ID（需与反代服务器上的配置一致）
        $AdminId = $env:SERVER_ADMIN_ID,
        # 适用于反代的 hostmap
        [alias('HostMap')]$RoutesMap,
        # 例如 /etc/nginx；缺失时尝试从配置文件获取
        $ReverseNginxConfDir = "",
        # 记录 Spaceship 账号信息的配置文件路径
        $SpaceshipConfig = "$spaceship_config",
        # 记录 CF 账号和密钥信息的配置文件路径
        $CfConfig = "$cf_config",
        # 记录服务器账号信息的配置文件路径
        $ServerConfig = "$server_config",
        # 首轮激活检查前的基础等待秒数
        $WaitTimeBasic = 0,
        # 激活轮询最大轮数
        $MaxRetryTimes = 20,
        # 激活轮询间隔秒数
        $RetryGap = 30,
        [switch]$Onebyone,
        # 本地调试：跳过所有联网操作，只跑本地逻辑并列出计划
        [switch]$LocalDebug,
        # 统一部署默认参数 JSON 路径
        $Defaults = "",
        # 忽略自动发现的部署默认参数 JSON
        [switch]$NoDefaults,
        # Ultahost 显式代理 URL
        $UltahostProxy = "",
        # 域名商显式代理，格式 NAME=URL，可传入多个值
        [string[]]$RegistrarProxy = @(),
        # 结果 CSV 路径
        $ResultCsv = "",
        # 日志文件路径
        $LogFile = "",
        # 强制重跑阶段列表，逗号分隔
        $ForceStages = "",
        # 等待激活时触发一次 activation_check
        [switch]$TriggerCheck,
        # 不等待 Cloudflare 激活
        [switch]$NoWait,
        # 输出最终生效配置后退出
        [switch]$ShowEffectiveConfig
    )

    # 统一编码，避免中文路径与日志在管道或重定向中乱码。
    $env:PYTHONUTF8 = 1
    $OutputEncoding = [System.Text.Encoding]::UTF8
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8

    # 原有默认路径依赖 $Desktop；未加载 init 时退回系统桌面目录。
    $desktopDir = if ($Desktop)
    {
        $Desktop
    }
    else
    {
        [Environment]::GetFolderPath('Desktop')
    }
    if ($NoDefaults -and $Defaults)
    {
        throw '-Defaults 不能与 -NoDefaults 同时使用。'
    }
    $configsDir = if ($env:DEPLOY_CONFIGS)
    {
        $env:DEPLOY_CONFIGS
    }
    else
    {
        Join-Path $desktopDir 'deploy_configs'
    }
    $profileCandidate = if ($Defaults)
    {
        $Defaults
    }
    else
    {
        Join-Path $configsDir 'deploy_defaults.json'
    }
    $profileAvailable = (-not $NoDefaults) -and
        (-not ([string]::IsNullOrWhiteSpace($profileCandidate))) -and
        (Test-Path -LiteralPath $profileCandidate)
    if ([string]::IsNullOrWhiteSpace($FromTable) -and -not $profileAvailable)
    {
        throw '请通过 -FromTable 指定建站主表路径，或在部署默认参数 JSON 的 table 字段配置默认主表。'
    }

    $pysDir = if ($env:PYS)
    {
        $env:PYS
    }
    else
    {
        Join-Path $PSScriptRoot '../../wp/woocommerce/woo_df/pys'
    }
    if (-not (Test-Path -LiteralPath $pysDir))
    {
        throw "找不到 Python 包目录：$pysDir；请设置环境变量 PYS。"
    }
    $cli = Join-Path $pysDir 'deploy_wpsitesonline.py'
    if (-not (Test-Path -LiteralPath $cli))
    {
        throw "找不到 Python 入口：$cli"
    }
    $pythonExe = if ($env:PYTHON)
    {
        $env:PYTHON
    }
    else
    {
        'python'
    }
    $python = Get-Command $pythonExe -ErrorAction SilentlyContinue
    if (-not $python)
    {
        throw "找不到 Python 解释器：$pythonExe；请安装 Python 或设置环境变量 PYTHON。"
    }

    # 只透传调用方显式指定的参数，未指定项交给统一部署默认参数与 Python 默认值解析。
    # 数字参数按不变文化格式化，避免区域设置使用逗号小数点时 Python 解析失败。
    $invariant = [System.Globalization.CultureInfo]::InvariantCulture
    $arguments = @($cli)
    if ($Defaults)
    {
        $arguments += @('--defaults', $Defaults)
    }
    if ($NoDefaults)
    {
        $arguments += '--no-defaults'
    }
    if ($PSBoundParameters.ContainsKey('FromTable') -and $FromTable)
    {
        $arguments += @('--table', $FromTable)
    }
    if ($PSBoundParameters.ContainsKey('HostName') -and $HostName)
    {
        $arguments += @('--server', $HostName)
    }
    if ($PSBoundParameters.ContainsKey('CfAccount') -and $CfAccount)
    {
        $arguments += @('--cf-account', $CfAccount)
    }
    if ($PSBoundParameters.ContainsKey('SitesHome') -and $SitesHome)
    {
        $arguments += @('--sites-home', $SitesHome)
    }
    if ($PSBoundParameters.ContainsKey('TableConfig') -and $TableConfig)
    {
        $arguments += @('--table-config', $TableConfig)
    }
    if ($PSBoundParameters.ContainsKey('RemoteSiteTable') -and $RemoteSiteTable)
    {
        $arguments += @('--remote-site-table', $RemoteSiteTable)
    }
    if ($PSBoundParameters.ContainsKey('ToTable') -and $ToTable)
    {
        $arguments += @('--ns-table', $ToTable)
    }
    if ($PSBoundParameters.ContainsKey('Scheme'))
    {
        $schemeValue = if ($Scheme) { $Scheme } else { 'none' }
        $arguments += @('--scheme', $schemeValue)
    }
    if ($PSBoundParameters.ContainsKey('ReverseMode') -and $ReverseMode)
    {
        $arguments += @('--reverse-mode', $ReverseMode)
    }
    if ($PSBoundParameters.ContainsKey('AdminId') -and $AdminId)
    {
        $arguments += @('--admin-id', $AdminId)
    }
    if ($PSBoundParameters.ContainsKey('RoutesMap') -and $RoutesMap)
    {
        $arguments += @('--routes-map', $RoutesMap)
    }
    if ($PSBoundParameters.ContainsKey('ReverseNginxConfDir') -and $ReverseNginxConfDir)
    {
        $arguments += @('--reverse-nginx-conf-dir', $ReverseNginxConfDir)
    }
    if ($PSBoundParameters.ContainsKey('SpaceshipConfig') -and $SpaceshipConfig)
    {
        $arguments += @('--spaceship-config', $SpaceshipConfig)
    }
    if ($PSBoundParameters.ContainsKey('CfConfig') -and $CfConfig)
    {
        $arguments += @('--cf-config', $CfConfig)
    }
    if ($PSBoundParameters.ContainsKey('ServerConfig') -and $ServerConfig)
    {
        $arguments += @('--server-config', $ServerConfig)
    }
    if ($PSBoundParameters.ContainsKey('WaitTimeBasic'))
    {
        $arguments += @('--wait-basic', ([double]$WaitTimeBasic).ToString($invariant))
    }
    if ($PSBoundParameters.ContainsKey('MaxRetryTimes'))
    {
        $arguments += @('--max-retries', $MaxRetryTimes)
    }
    if ($PSBoundParameters.ContainsKey('RetryGap'))
    {
        $arguments += @('--retry-gap', ([double]$RetryGap).ToString($invariant))
    }
    if ($Onebyone)
    {
        $arguments += '--one-by-one'
    }
    if ($LocalDebug)
    {
        $arguments += '--local-debug'
    }
    if ($PSBoundParameters.ContainsKey('UltahostProxy') -and $UltahostProxy)
    {
        $arguments += @('--ultahost-proxy', $UltahostProxy)
    }
    if ($RegistrarProxy)
    {
        foreach ($item in $RegistrarProxy)
        {
            if (-not ([string]::IsNullOrWhiteSpace($item)))
            {
                $arguments += @('--registrar-proxy', $item)
            }
        }
    }
    if ($PSBoundParameters.ContainsKey('ResultCsv') -and $ResultCsv)
    {
        $arguments += @('--result-csv', $ResultCsv)
    }
    if ($PSBoundParameters.ContainsKey('LogFile') -and $LogFile)
    {
        $arguments += @('--log-file', $LogFile)
    }
    if ($PSBoundParameters.ContainsKey('ForceStages') -and $ForceStages)
    {
        $arguments += @('--force-stages', $ForceStages)
    }
    if ($TriggerCheck)
    {
        $arguments += '--trigger-check'
    }
    if ($NoWait)
    {
        $arguments += '--no-wait'
    }
    if ($ShowEffectiveConfig)
    {
        $arguments += '--show-effective-config'
    }
    if ($PSBoundParameters.ContainsKey('Verbose') -or $VerbosePreference -eq 'Continue')
    {
        $arguments += '--verbose'
    }

    Write-Verbose "调用 Python 部署入口：$pythonExe $($arguments -join ' ')"
    & $python.Source @arguments | Out-Host
    $exitCode = $LASTEXITCODE

    if ($LocalDebug -and $exitCode -eq 0)
    {
        return 'LocalDebugDone'
    }
    if ($ShowEffectiveConfig -and $exitCode -eq 0)
    {
        return $true
    }
    if ($exitCode -eq 3)
    {
        Write-Warning "部署完成，但仍有域名未在等待窗口内激活（退出码 3）。"
        return $false
    }
    if ($exitCode -ne 0)
    {
        Write-Error "部署失败（退出码 $exitCode）。" -ErrorAction Continue
        return $false
    }
    return $true
}
function Update-NginxVhostOnHost
{
    <# 
.SYNOPSIS
更新nginx配置(插入公共配置)
上传最近批次的网站域名表
调用相应脚本,维护指定服务器上的[建站日期表]
重启指定主机的Nginx服务配置

默认仅重载nginx配置
强制可以杀死nginx进程再启动nginx

.NOTES
强烈建议配置ssh免密登录


#>
    [CmdletBinding()]
    param(
        [parameter(ValueFromPipeline = $true, Mandatory = $true)]
        [alias('Host', 'Server', 'Ip')]
        $HostName ,
        $User = '',
        [alias('Table')]$FromTable = "$Desktop/table.conf",
        # 网站域名表在服务器上的路径
        $RemoteSiteTable = '/www/site_table.conf',
        [switch]$Force,
        [int]$Port = 0,
        $ServerConfig = $server_config

    )
    $conn = Get-WpServerConnectionInfo -Server $HostName -User $User -Port $Port -ServerConfig $ServerConfig
    $sshPortArgs = $conn.SshPortArgs
    # 更新各个网站vhost的配置(宝塔nginx vhost配置文件路径)
    # 注意linux上的bash脚本片段的换行符风格为LF,windows平台编写的bash命令行片段这里需要额外处理.
    $LF = "`n"
    $cmds = @"
#START
bash /update_nginx_vhosts_conf.sh -d /www/server/panel/vhost/nginx --days 1 -M 1 
bash /www/sh/nginx_conf/update_nginx_vhosts_log_format.sh -d /www/server/panel/vhost/nginx 
bash /www/sh/update_user_ini.sh
python3 /www/sh/nginx_conf/maintain_nginx_vhosts.py maintain -d -k first
#END(basic parts)
"@+ $LF
    $pushSiteTable = {
        # 使用 $using: 修饰符访问父作用域的变量
        param(
            [string]$HostName,
            [string]$User,
            [int]$Port,
            [string]$Path,
            [string]$Destination
        )
        [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
        Write-Host "[START TIME:$(Get-DateTime)]Pushing site table to server..."
        Push-ByScp -Server $HostName -User $User -Port $Port -Path $Path -Destination $Destination -Verbose
        Write-Host "[END TIME::$(Get-DateTime)]Pushing site table to server done."
    }
    $PushSiteTableJob = Start-ThreadJob -ScriptBlock $pushSiteTable -ArgumentList $conn.Host, $conn.User, $conn.Port, $FromTable, $RemoteSiteTable -Name "PushSiteTableJob"
    # 这里使用后台作业意义不是很大,但是后续可能变更到其他命令中故而保留此写法(需要等待上传完毕再执行shell调用.)
    Receive-Job -Job $PushSiteTableJob -Wait -Verbose
    # return "debug"
    # 维护服务器上的建站日期表(可以丢到后台运行)
    # $maintain = "python3 /www/sh/nginx_conf/maintain_nginx_vhosts.py maintain -d -k first"
    # Write-Verbose "维护域名列表[  $maintain ]"
    # ssh root@$HostName $maintain
    if ($Force)
    {
        # ssh $User@$HostName " pkill -9 nginx ; nginx "
        $cmds += "pkill -9 nginx  " + $LF
    }
    $cmds += "nginx -t && nginx -s reload " + $LF
    # 方案1
    # ssh $User@$HostName ($cmds -replace "`r", "")
    # 方案2
    $cmdsLF = $cmds | Convert-CRLF -To LF 
    # 添加结尾标记,防止pwsh管道符传递命令行片段末尾追加的\r\n(CRLF)造成干扰
    $cmdsLF = $cmdsLF + "#END(all)"
    Write-Host "执行命令行: [$cmdsLF]"
    $cmdsLF | ssh @sshPortArgs $conn.Target "bash"
    # $cmdsLF | ssh @sshPortArgs $conn.Target "cat -A"

}
function Get-CFAccountsCodeDF
{
    <# 
    .SYNOPSIS
        获取已配置的可用的cf账号代号(名字)列表
        注意代号是cf账号(邮箱)的简写,例如account1,a1,甚至直接使用数字编号1,1-1,2-1等
    .DESCRIPTION
        读取DF约定格式的cf_config.json配置文件中的特定属性并获取cf账号列表
        返回powershell数组
    .NOTES
        如果json文件结构有变,可能要更新此代码以正确读取账号列表
    .EXAMPLE
        #⚡️[Administrator@CXXUDESK][~\Desktop][18:22:38] PS >
        Get-CFAccountsCodeDF

        account1
        account2
        account2-1
        account3
        account4
    #>
    param (
        $CfConfig = "$cf_config"
    )
    $config = Get-Content $CfConfig | ConvertFrom-Json
    return $config.accounts.psobject.properties.name
    
}
function Get-ServerList
{
    <# 
    .SYNOPSIS
        读取服务器配置(json文件)
    .DESCRIPTION
        读取服务器配置(json文件),返回服务器列表
        返回的数据是powershell的PSObject对象(数组),可以方便地遍历服务器

    .NOTES
        如果json文件结构有变,可能要更新此代码以正确读取服务器配置列表
    #>
    param(
        [alias('Config', "ServerConfig")]$Path = "$server_config",
        # 跳过前若干个服务器(比如特殊用途的服务器),设为0表示返回全部服务器
        $Skip = 1,
        # 仅列出VPS服务器
        [switch]$VpsOnly
    )
    $config = Get-Content $Path | ConvertFrom-Json
    if($VpsOnly)
    {
        $vpsSet = $config.vps.vps_set.PSObject.Properties.Value
        return $vpsSet
    }
    else
    {

        # Write-Output $config
        $servers = $config.servers.PSObject.Properties.Value
        # Write-Output $servers
        if($Skip -eq 1)
        {
            Write-Warning "Skipping the first $Skip server."
        }
    }
    return $servers[$Skip..($servers.Length - 1)]
    
}

function Get-WpServerConnectionInfo
{
    <#
    .SYNOPSIS
    解析单个服务器目标的 SSH 用户、端口与连接参数。
    .DESCRIPTION
    目标可以是服务器配置条目对象、IP、主机名、服务器配置键名或 user@host。
    用户优先级为显式 -User、目标中的用户名、服务器配置的 ssh.user、root；
    端口优先级为显式 -Port、匹配配置的 ssh.port；未取到端口时返回 0，
    调用方不传 -p/-P，沿用 OpenSSH 客户端配置。
    #>
    [CmdletBinding()]
    param(
        $Server,
        [string]$User = '',
        [int]$Port = 0,
        [string]$ServerConfig = ''
    )

    $hostName = ''
    $targetUser = ''
    $entry = $null

    if ($null -ne $Server -and $Server -isnot [string] -and $Server.PSObject.Properties['ip'])
    {
        $entry = $Server
        $hostName = "$($entry.ip)"
    }
    else
    {
        $text = "$Server".Trim()
        if ($text -match '^([^@]+)@(.+)$')
        {
            $targetUser = $Matches[1]
            $hostName = $Matches[2]
        }
        else
        {
            $hostName = $text
        }
    }

    if (-not $entry -and $hostName -and $ServerConfig -and (Test-Path -LiteralPath $ServerConfig))
    {
        $config = ConvertFrom-Json -InputObject ([IO.File]::ReadAllText($ServerConfig, [System.Text.Encoding]::UTF8))
        if ($config -and $config.servers)
        {
            foreach ($property in $config.servers.PSObject.Properties)
            {
                $candidate = $property.Value
                if ($property.Name -eq $hostName)
                {
                    $entry = $candidate
                    $hostName = "$($entry.ip)"
                    break
                }
                if ($candidate.ip -eq $hostName)
                {
                    $entry = $candidate
                    break
                }
            }
        }
    }

    $sshUser = 'root'
    if ($User)
    {
        $sshUser = $User
    }
    elseif ($targetUser)
    {
        $sshUser = $targetUser
    }
    elseif ($entry -and $entry.ssh -and $entry.ssh.user)
    {
        $sshUser = "$($entry.ssh.user)"
    }

    $sshPort = 0
    if ($Port -gt 0)
    {
        $sshPort = $Port
    }
    elseif ($entry -and $entry.ssh -and $entry.ssh.port)
    {
        $sshPort = [int]$entry.ssh.port
    }

    $sshPortArgs = @()
    $scpPortArgs = @()
    $sshPortOption = ''
    if ($sshPort -gt 0)
    {
        $sshPortArgs = @('-p', "$sshPort")
        $scpPortArgs = @('-P', "$sshPort")
        $sshPortOption = " -p $sshPort"
    }

    [pscustomobject]@{
        Host          = $hostName
        User          = $sshUser
        Port          = $sshPort
        Target        = "$sshUser@$hostName"
        SshPortArgs   = $sshPortArgs
        ScpPortArgs   = $scpPortArgs
        SshPortOption = $sshPortOption
    }
}

function Update-WpAllPluginPackagesOnServers
{
    <# 
    更新所有服务器上的所有wp插件包(仅上传并解压到公共目录(/www/下),并不执行额外执行覆盖到网站插件目录的操作)
    如果网站是用符号链接引入插件的,则相应的网站插件相当于被自动更新(替换)
    #>
    param()
    Write-Host "Only update plugins packages..."
    Get-ChildItem $wp_plugins -Directory -Exclude archived | ForEach-Object {
        Write-Host "Processing [$_]"
        Update-WpPluginsDFOnServers -PluginPath $_ -JustUpload
    }

}

function Update-WpFunctionsphpOnServer
{
    <# 
    .SYNOPSIS
    更新指定服务器上的Wordpress函数文件
    .PARAMETER Path
    本地的functions.php文件路径,默认值为"$wp_plugins/functions.php"
    .PARAMETER Port
    SSH/SCP 端口；省略或为 0 时从 server_config.json 匹配目标读取 ssh.port，未匹配则沿用 OpenSSH 配置。
    .PARAMETER ServerConfig
    服务器配置文件路径，用于解析目标的 ssh.user 与 ssh.port。
    #>
    [cmdletbinding()]
    param (
        $Server,
        $Path = "$wp_plugins/functions.php",
        $BashScript = '/www/sh/wp-functions-update/update_wp_functions.sh',
        # 注意,Target目录在远程服务器上应该存在,否则scp上传会失败(scp不会创建缺失的中间路径目录),-r选在跟也不会帮助你创建缺失起始目录
        $RemoteDirectory = "/www",
        $RemoteName = "",
        # 需要检索functions.php替换路径的项目目录,尤其是多磁盘的情况
        $WorkingDirectory = "/www/wwwroot,/wwwdata/wwwroot",
        $ServerConfig = $server_config,
        [ValidateSet('copy', 'symlink')]
        $InstallMode = 'copy',
        # 仅更新文件不立即部署(可以供定时任务搭配使用)
        [switch]$NoDeploy,
        [int]$Port = 0

    )
    if($RemoteName -eq "")
    {
        $RemoteName = Get-Item $Path | Select-Object -ExpandProperty Name
    }
    # 管道流向外部程序的数据设置为UTF-8
    $OutputEncoding = [System.Text.Encoding]::UTF8
    # 设置控制台输出编码为 UTF-8
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    $conn = Get-WpServerConnectionInfo -Server $Server -Port $Port -ServerConfig $ServerConfig
    $sshPortArgs = $conn.SshPortArgs
    $scpPortArgs = $conn.ScpPortArgs

    Write-Host "Updating $RemoteName to $($conn.Host) ..."
    $RemoteDirectory = $RemoteDirectory
    Write-Host "Uploading $RemoteName to $($conn.Host) ..."
    $remoteFunctionsFile = "$RemoteDirectory/$RemoteName"
    scp -r @scpPortArgs $Path "$($conn.Target):$remoteFunctionsFile"

    # 调用服务器上的部署执行脚本
    if ($NoDeploy)
    {
        Write-Host "Skipping deploying..."
        return
    }
    else
    {
        ssh -Tn @sshPortArgs $conn.Target "bash $BashScript --src $remoteFunctionsFile --workdir $WorkingDirectory --install-mode $InstallMode"
    }
        
        

    # Write-Output "检查更新状态:服务器上的版本(日期)是否正确更新(正确部署依赖于部署脚本):"

    # ssh -Tn root@$Server "echo -n `"[`$(hostname)]:`" ; stat -c %y $RemoteDirectory/$RemoteName"
    # Write-Output "检查服务器上的部署脚本是否存在."
    # ssh -Tn root@$Server "if [ -f $BashScript ]; then echo '[$(hostname)]:存在'; else echo '[$(hostname)]:不存在'; fi"
  
    Write-Output "检查更新状态:服务器上的版本(日期)是否正确更新(正确部署依赖于部署脚本):"
    ssh -Tn @sshPortArgs $conn.Target "echo -n `"[`$(hostname)]:`"  ;printf '%s' `"[`$(stat -c %y $remoteFunctionsFile)]`"; if [ -f $BashScript ]; then echo '$BashScript 存在'; else echo '[ERROR]:$BashScript 不存在'; fi"

}
function Update-WpFunctionsphpOnServers
{
    <# 
    .SYNOPSIS
    批量更新服务器上的Wordpress函数文件
    .PARAMETER Path
    函数文件路径,默认值为"$wp_plugins/functions.php"
    .PARAMETER Target
    上传文件到目标目录,默认值为"/www/"
    .PARAMETER ServerConfig
    服务器配置文件路径,默认值为"$server_config"；用于读取每台服务器的 ssh.user 与 ssh.port
    #>
    param (
        # 要推送上去的脚本文件(functions文件)
        $Path = "$wp_plugins/functions.php",
        $BashScript = '/www/sh/wp-functions-update/update_wp_functions.sh',
        # 注意,Target目录在远程服务器上应该存在,否则scp上传会失败(scp不会创建缺失的中间路径目录),-r选在跟也不会帮助你创建缺失起始目录
        $RemoteDirectory = "/www",
        $RemoteName = "",
        $WorkingDirectory = "/www/wwwroot,/wwwdata/wwwroot",
        $ServerConfig = $server_config,
        [ValidateSet('copy', 'symlink')]
        $InstallMode = 'copy',
        # 仅更新文件不立即部署(可以供定时任务搭配使用)
        [switch]
        $NoDeploy,
        $Threads = 10
    )
    $servers = Get-ServerList -Path $ServerConfig
    $connections = @()
    foreach ($server in $servers)
    {
        $connections += Get-WpServerConnectionInfo -Server $server -ServerConfig $ServerConfig
    }
    if($RemoteName -eq "")
    {
        $RemoteName = Get-Item $Path | Select-Object -ExpandProperty Name
    }
    # 管道流向外部程序的数据设置为UTF-8
    $OutputEncoding = [System.Text.Encoding]::UTF8
    # 设置控制台输出编码为 UTF-8
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8

    $connections | ForEach-Object -Parallel {
        $conn = $_
        $scpPortArgs = $conn.ScpPortArgs
        $sshPortArgs = $conn.SshPortArgs
        $RemoteDirectory = $using:RemoteDirectory
        $WorkingDirectory = $using:WorkingDirectory
        $RemoteName = $using:RemoteName
        $NoDeploy = $using:NoDeploy
        $BashScript = $using:BashScript
        $InstallMode = $using:InstallMode
        
        $remoteFunctionsFile = "$RemoteDirectory/$RemoteName"
        
        # Push-ByScp -Server $_ -SourcePath $Path -TargetPath $Target  -Verbose
        
        Write-Host "Updating $RemoteName to $($conn.Host):$remoteFunctionsFile ..." 
        scp -r @scpPortArgs $using:Path "$($conn.Target):$remoteFunctionsFile" # -v 详细输出

        if ($NoDeploy)
        {
            Write-Host "Skipping deploying on $($conn.Host) ..."
            return
        }
        else
        {

            ssh -Tn @sshPortArgs $conn.Target "bash $BashScript --src $remoteFunctionsFile --workdir $WorkingDirectory --install-mode $InstallMode"
        }
        
        
    } -ThrottleLimit $Threads

    Write-Output "检查更新状态:服务器上的版本(日期)是否正确更新(正确部署依赖于部署脚本):"
    $connections | ForEach-Object -Parallel { 
        $conn = $_
        $sshPortArgs = $conn.SshPortArgs
        $RemoteDirectory = $using:RemoteDirectory
        $RemoteName = $using:RemoteName
        $NoDeploy = $using:NoDeploy
        $BashScript = $using:BashScript
        $remoteFunctionsFile = "$RemoteDirectory/$RemoteName"
        
        # ssh -Tn root@$_ "echo -n `"[`$(hostname)]:`" ; stat -c %y $RemoteDirectory/$RemoteName"
        ssh -Tn @sshPortArgs $conn.Target "echo -n `"[`$(hostname)]:`" ; printf '%s' `"[`$(stat -c %y $remoteFunctionsFile)]`"; if [ -f $BashScript ]; then echo '$BashScript 存在'; else echo '[ERROR]:$BashScript 不存在'; fi"

    } -ThrottleLimit $Threads
    
}
function update-WpSqlOnServers
{
    <# 
    .SYNOPSIS
    批量更新服务器上的Wordpress数据库
    .PARAMETER Path
    数据库文件路径
    .PARAMETER Target
    上传文件到目标目录,默认值为"/www/"
    .PARAMETER ServerConfig
    服务器配置文件路径,默认值为"$server_config"；用于读取每台服务器的 ssh.user 与 ssh.port
    #>
    [cmdletbinding()]
    param (
        $Path = "$Desktop/wp_batch.sql",
        $BashScript = '/www/sh/mysql/mysql_db_batch_runner.sh',
        # 注意,Target目录在远程服务器上应该存在,否则scp上传会失败(scp不会创建缺失的 intermediate paths),-r选在跟也不会帮助你创建缺失起始目录
        $RemoteDirectory = "/www",
        $ServerConfig = $server_config,
        $Threads = 10,
        $ThreadsOnSqlUpdate = 10
    
    )
    $servers = Get-ServerList -Path $ServerConfig
    $connections = @()
    foreach ($server in $servers)
    {
        $connections += Get-WpServerConnectionInfo -Server $server -ServerConfig $ServerConfig
    }
    $filename = Split-Path $Path -Leaf
    # 管道流向外部程序的数据设置为UTF-8
    $OutputEncoding = [System.Text.Encoding]::UTF8
    # 设置控制台输出编码为 UTF-8
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    $connections | ForEach-Object -Parallel {
        $conn = $_
        $scpPortArgs = $conn.ScpPortArgs
        $sshPortArgs = $conn.SshPortArgs
        Write-Host "Running sql to $($conn.Host)"
        # Push-ByScp -Server $_ -SourcePath $Path -TargetPath $Target  -Verbose
        $RemoteDirectory = $using:RemoteDirectory
        # scp 推送文件到服务器
        scp -r @scpPortArgs $using:Path "$($conn.Target):$RemoteDirectory"
        $remoteSqlFile = "$RemoteDirectory/$using:filename"
        # ssh远程调用
        ssh -Tn @sshPortArgs $conn.Target "bash $using:BashScript -f $remoteSqlFile -j $using:ThreadsOnSqlUpdate  "
    } -ThrottleLimit $Threads
}

function Get-WpOrdersByEmailOnServers
{
    <# 
    根据订单邮箱到服务器中查询相关订单
    .PARAMETER Input
    输入被查询的邮箱列表,可以指定文件或直接输入邮箱字符串(多行字符串)
    代码会判断输入是否为文件路径,如果是文件路径则读取文件内容,否则直接将收入保存到文件中,然后统一按照解析文件的路径处理.
    注意,此操作会将emails.txt上传到相关服务器中.
    #>
    param (
        [Alias('Email', 'Path')]$Inputs = "$desktop/emails.txt",
        $ServerConfig = $server_config,
        # 指定服务器IP,多个用逗号隔开
        $ServerIPNameWhiteList = @(),
        [switch]$OnlyGetResult,
        $WorkingDirectory = '/www/',
        $scriptPath = "/www/sh/check_order_email.sh",
        $foundResultFileName = "found_orders.csv",
        $log = "$desktop/orders.log"
        
    )
    $servers = Get-ServerList -Path $ServerConfig
    $jobs = @()
    if(-not $OnlyGetResult)
    {
        $Path = "$desktop/emails.txt"
        if(Test-Path $Inputs)
        {
            Write-Verbose "Input source is a file,nothing more to do."
        }
        else
        {
            Write-Warning "Input source is not a file,write-output to file:[$Path]"
            $Inputs | Set-Content $Path 
        }
        foreach ($server in $servers)
        {
            $ip = $server.ip
            if ( $ServerIPNameWhiteList -and $ip -notin $ServerIPNameWhiteList)
            {
                Write-Warning "Skip server:[$ip],which is not in the white list:[$ServerIPNameWhiteList]"
                continue
            }
            Write-Host "Getting orders from $($ip)"
            $fileName = Split-Path $Path -Leaf
            $fileOnServer = "$WorkingDirectory/$fileName"
            # Get-WpOrdersByEmail -Email $Path -Server $server
            $mysql = $server.mysql

            $user = $mysql.root_localhost
            $password = $mysql.root_password
            # $port = $mysql.port
            $conn = Get-WpServerConnectionInfo -Server $server -ServerConfig $ServerConfig
        
            Write-Host "Check orders on $ip with mysql user:$user,mysql password:$password"
            Write-Host "Email file: $fileOnServer on server"

            # scp -r $Path root@"$ip":$WorkingDirectory
            $jobs += Start-ThreadJob -ScriptBlock {
                param($WorkingDirectory, $Path, $conn, $fileOnServer, $scriptPath, $user, $password, $log, $foundResultFileName)
                # 强制让当前 PowerShell 线程以 UTF-8 处理输入输出,否则容易出现乱码(尤其是非英文字符)
                [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
                $scpPortArgs = $conn.ScpPortArgs
                $sshPortArgs = $conn.SshPortArgs
                Write-Output "START TIME: [$(Get-DateTime)] on $($conn.Host)"
                Write-Host "start push file to server $($conn.Host)..." 
                scp -r @scpPortArgs $Path "$($conn.Target):$WorkingDirectory"
                Write-Host "start query orders on server $($conn.Host)..." 
                # 使用ssh 的-n选项让后台作业能够顺利退出(否则可能需要手动输入输入回车回到前台.)
                # 相关选项:-n关闭 STDIN,-T禁止分配伪终端（TTY）
                ssh -n -T @sshPortArgs $conn.Target "cat -n $fileOnServer && bash $scriptPath -f $fileOnServer -o /www/$foundResultFileName -u $user -p '$password'" 
                Write-Host "END TIME: $(Get-DateTime) on $($conn.Host)"
            } -ArgumentList $WorkingDirectory, $Path, $conn, $fileOnServer, $scriptPath, $user, $password, $log, $foundResultFileName

        }
        Write-Host "Waiting for jobs to complete..."
        Start-Sleep 2
        $jobs | Get-Job
        Write-Host "checking logs..." 
        # Get-Content $log -wait &
        $jobs | Receive-Job -Wait | Tee-Object $log
        # while ($jobs.Status -contains 'Running')
        # {
        #     $jobs | Receive-Job | Tee-Object $log -Append
        #     Start-Sleep -Milliseconds 500
        # }
        # foreach ($job in $jobs)
        # {
        #     $job | Wait-Job | Receive-Job -Wait -Verbose
        # }
        # $jobs | Remove-Job 
    }
    Write-Host "--------[Getting results...]---------"
    foreach ($server in $servers)
    {
        # if ( $ServerIPNameWhiteList -and $ip -notin $ServerIPNameWhiteList)
        # {
        #     Write-Warning "Skip server:[$ip],which is not in the white list:[$ServerIPNameWhiteList]"
        #     continue
        # }
        $conn = Get-WpServerConnectionInfo -Server $server -ServerConfig $ServerConfig
        $jobs += Start-ThreadJob -ScriptBlock {
            param($conn, $WorkingDirectory, $foundResultFileName)
            $sshPortArgs = $conn.SshPortArgs
            ssh @sshPortArgs $conn.Target "cat $WorkingDirectory/$foundResultFileName"
        } -ArgumentList $conn, $WorkingDirectory, $foundResultFileName
    }
    # $localRes = "$desktop/found_orders_all_servers@$(Get-DateTimeNumber).csv"
    $localRes = "$desktop/found_orders_all_servers.csv"
    $uniqueRes = "$desktop/found_orders_unique_all_servers.csv"
    $jobs | Receive-Job -Wait | Tee-Object -FilePath $localRes
    # 创建临时文件
    $tmp = New-TemporaryFile
    # 将csv中重复的行删除
    Get-Content $localRes | Sort-Object -Unique -Descending | Set-Content -Path $tmp -Encoding utf8
    Move-Item -Path $tmp -Destination $localRes -Force -Verbose
    # 清理临时文件
    if(Test-Path $tmp)
    {
        Remove-Item $tmp -Force -ErrorAction SilentlyContinue
    }

    Write-Verbose "执行以下命令去除email重复的行" -Verbose
    Import-Csv $localRes | Sort-Object -Property email -Unique | Export-Csv -Path $uniqueRes -NoTypeInformation -Encoding utf8
    Write-Host "open result file ..."
    Start-Process $uniqueRes
}
function Update-Servers
{
    <# 
    .SYNOPSIS
    批量运行:在服务器上执行某个命令行,例如运行服务器上的某个脚本(bash 命令行)
    默认执行代码更新操作;
    
    采用线程池的方式对所有服务器执行相同的命令行
    .NOTES
    使用ssh -n -T 连接目标并执行命令行；每台服务器的 ssh.user 与 ssh.port 从 server_config.json 读取。
    .PARAMETER ServerConfig
    服务器配置文件路径
    .PARAMETER Cmd
    要执行的命令行
    .PARAMETER Threads
    线程数
    .PARAMETER WorkingDirectory
    工作目录
    .EXAMPLE
    # 重载nginx配置
    Update-Servers -Cmd 'nginx -t && nginx -s reload ' -Verbose

    #>
    [CmdletBinding()]
    param (
        $ServerConfig = $server_config,
        $WorkingDirectory = '/www/',
        [Alias('Script')]
        $Cmd = "bash /update_repos.sh -c",
        $Threads = 5
    )
    $servers = Get-ServerList -Path $ServerConfig
    $jobs = @()
    $OutputEncoding = [System.Text.Encoding]::UTF8
    # 设置控制台输出编码为 UTF-8
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    foreach ($server in $servers)
    {
        $conn = Get-WpServerConnectionInfo -Server $server -ServerConfig $ServerConfig
        $jobs += Start-ThreadJob -ScriptBlock {
            param($Target, $WorkingDirectory, $Command, $SshPortArgs)
            $sshPortArgs = $SshPortArgs
            ssh -nT @sshPortArgs $Target "cd $WorkingDirectory &&  $Command"
        } -ArgumentList $conn.Target, $WorkingDirectory, $Cmd, $conn.SshPortArgs -ThrottleLimit $Threads
    }
    Start-Sleep 1
    # $jobs | Get-Job
    $jobs | Receive-Job -Wait
    
}
function Push-ServerItem
{
    <# 
    .SYNOPSIS
    上传同一文件/目录到多个服务器的相同目录下.
    .DESCRIPTION
    读取 server_config.json 中每台服务器的 ssh.user 与 ssh.port 作为 scp 的连接参数。
    #>
    [CmdletBinding()]
    param (
        $Path,
        $Destination = '/www',
        $ServerConfig = $server_config,
        $Threads = 5
    )
    $servers = Get-ServerList -Path $ServerConfig
    $connections = @()
    foreach ($server in $servers)
    {
        $connections += Get-WpServerConnectionInfo -Server $server -ServerConfig $ServerConfig
    }
    $connections | ForEach-Object -Parallel { 
        $conn = $_
        $scpPortArgs = $conn.ScpPortArgs
        $cmd = "scp -r $($scpPortArgs -join ' ') $using:Path $($conn.Target):$using:Destination"
        Write-Host "Executing: $cmd" 
        scp -r @scpPortArgs $using:Path "$($conn.Target):$($using:Destination)"
        Write-Host "Finished: on server $($conn.Host)"
    } -ThrottleLimit $Threads
    
}
function Update-WpPluginsDFOnServer
{
    <# 
.SYNOPSIS
    建议配置免密登录，避免每次都输入密码(ssh 密钥注册)
    
.DESCRIPTION
    这里直接上传插件文件夹(你需要手动解压,插件可能是zip或者tar.gz)
    也可以添加逻辑来支持上传压缩文件(todo)
    或者指定目录后,添加一个压缩成zip/7z的命令,然后推送到服务器上,最后调用解压和目录复制逻辑
.PARAMETER Port
    SSH 端口；省略或为 0 时从 server_config.json 匹配目标读取 ssh.port，未匹配则不显式传递端口，沿用 OpenSSH 配置。
.PARAMETER ServerConfig
    服务器配置文件路径，用于解析目标的 ssh.user 与 ssh.port。
.NOTES
注意黑名单或白名单文本的换行符(LF),对于(CRLF)需要小心,可能会有意外的效果,这取决于服务器端的脚本实现(update_wp_plugin.sh)
.EXAMPLE
Update-WpPluginsDF -PluginPath C:\share\df\wp_sites\wp_plugins_functions\price_pay\mallpay 
#>
    [cmdletbinding()]
    param(

        # 服务器IP地址
        [Alias('hst', 'Ip')]$server ,               
        # 服务器用户名；省略时读取 server_config.json 的 ssh.user，未匹配则为 root
        $Username = ""        ,      
        # 服务器密码（不推荐明文存储,配置ssh密钥登录更安全）
        # $password = ""              
        
        # 本地插件目录路径🎈
        [parameter(ParameterSetName = 'Path')]
        [Alias('Path')]
        $PluginPath ,  
        # 仅上传插件文件夹到服务器指定目录并解压,不执行其他操作(例如安装等)
        [parameter(ParameterSetName = 'Path')]
        [switch]$JustUpload, 
        # 插件名称(服务器上插件路径的最后一级目录名)
        [parameter(ParameterSetName = 'RemoveByName')]
        [Alias('Name')]
        $PluginName,
        
        $RemoteDirectory = "/www"       , # 服务器目标目录
        # 工作目录,可以指定多个(通过逗号分隔,最终用引号包裹),尤其对于多个硬盘的服务器比较有用
        $WorkingDirectory = "/www/wwwroot,/wwwdata/wwwroot",
        $BashScript = "/www/sh/wp-plugin-update/update_wp_plugin.sh",
        $WhiteList = "",
        $BlackList = "",
        [ValidateSet('symlink', 'copy')]
        $InstallMode = "symlink",
        # 列表模式(默认自动,仅更新已安装过的插件,manual:指定网站名单,full:所有网站都安装(更新)插件)
        [validateSet('auto', 'manual', 'full')]
        $ListMode = "auto",
        # 移除插件而非安装(更新)插件
        [parameter(ParameterSetName = 'RemoveByName')]
        [switch]$RemovePlugin,
        [switch]$Dry,
        # SSH 端口；0 表示从 server_config.json 匹配目标读取，未匹配则沿用 OpenSSH 配置
        [int]$Port = 0,
        $ServerConfig = $server_config
    )
    $OutputEncoding = [System.Text.Encoding]::UTF8
    # 设置控制台输出编码为 UTF-8
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    $conn = Get-WpServerConnectionInfo -Server $server -User $Username -Port $Port -ServerConfig $ServerConfig
    $server = $conn.Host
    $username = $conn.User
    $sshPortArgs = $conn.SshPortArgs
    $scpPortArgs = $conn.ScpPortArgs
    $sshPortOption = $conn.SshPortOption
    # 计算要操作的网站名单(白名单/黑名单)
    function Get-DomainListParam
    {
        <# 
        .SYNOPSIS
        内部专用函数.
        黑白名单文件参数构造,包含目标网站名单上传操作
        #>
        [CmdletBinding()]
        param(
            $DomainList,
            [ValidateSet('WhiteList', 'BlackList')]$ListType
        )
        Write-Verbose "Using $ListType ...(only update plugins of sites(domain) in $ListType)"
        Write-Verbose "Uploading [$DomainList] file to server[$server]..." -Verbose
        # 上传网站名单文件(为例兼容性,这里使用scp命令而不用包装命令push-byscp)
        scp -r @scpPortArgs $DomainList $username@${server}:"$remoteDirectory" 
        $domainListName = Split-Path -Leaf $DomainList
        $DomainListPathRemote = "$remoteDirectory/$domainListName"
        if($ListType -eq "BlackList")
        {
            $domainListParam = " --blacklist $DomainListPathRemote "
        }
        else
        {
            $domainListParam = " --whitelist $DomainListPathRemote "
        }
        return $domainListParam
    }
    
    if($WhiteList -and $BlackList)
    {
        Write-Error "WhiteList and BlackList can not be used together!"
        return $False
    }
    elseif($WhiteList)
    {
        Write-Verbose "获取白名单参数,并上传白名单文件..."
        $domainListParam = Get-DomainListParam $WhiteList -ListType "WhiteList"
    }
    elseif($BlackList)
    {
        Write-Verbose "获取黑名单参数,并上传黑名单文件..."
        $domainListParam = Get-DomainListParam $BlackList -ListType "BlackList"
    }
    
    # 构造bash脚本命令行(插件安装/更新)
    $basicCmd = " ssh -Tn$sshPortOption $username@$server bash $bashScript --workdir $workingDirectory --list-mode $ListMode "
    $dryRunParam = if($Dry) { "--dry-run" }else { "" }
    # 计算插件参数
    if($PSCmdlet.ParameterSetName -eq 'Path')
    {
        $plugin_dir_name = (Split-Path $PluginPath -LeafBase) # 计算插件名称,将作为插件压缩包的名称(如果已经是压缩包,则需要压缩包名称和被压缩目录名一致)
        # 计算插件目录压缩成zip后的文件路径
        $zipFile = "$wp_plugins/$plugin_dir_name.zip"
        $remoteZipFile = "$remoteDirectory/$plugin_dir_name.zip"
        $remotePluginDir = "$remoteDirectory/$plugin_dir_name"  # 服务器目标插件目录🎈

        # 将插件文件夹统一处理为zip包(如果输入路径已经是压缩包文件,则跳过压缩处理)
        if(Test-Path $PluginPath -PathType Container)
        {
            Write-Verbose "Remove existing zip file if exists: [$zipFile]..." 
            Remove-Item $zipFile -ErrorAction SilentlyContinue -Verbose
            Compress-Archive -Path $PluginPath -DestinationPath $zipFile
            # Write-Warning "Plugin name: [$plugin_dir_name],please ensure it is correct then continue. " -WarningAction Inquire 
        }
        else
        {
            $zipFile = $PluginPath
            Write-Verbose "Plugin path is already a file, using it directly: [$zipFile]..."
        }

        # 上传插件压缩包到服务器
        Write-Verbose "Uploading file [$zipFile] to server[$server]..." -Verbose
        scp -r @scpPortArgs $zipFile $username@${server}:"$remoteDirectory" 
        
        Write-Verbose "expanding zip file to [$remotePluginDir]..."
        # 覆盖式解压(-o选项),-d 指定解压目录(extract directory)
        ssh -Tn @sshPortArgs $username@$server "unzip -o $remoteZipFile -d $remoteDirectory"
        if($JustUpload)
        {
            return $True
        }
        
        Write-Verbose "Executing updating script...(this need several seconds, please wait...)" -Verbose
        # 构造替换脚本
        $cmd = " $basicCmd --source $remotePluginDir $domainListParam $dryRunParam --install-mode $InstallMode ;" 
    }
    elseif($PSCmdlet.ParameterSetName -eq 'RemoveByName' -and $RemovePlugin)
    {
        # bash update_wp_plugin.sh --remove mallpay --whitelist whitelist.conf
        $cmd = " $basicCmd --remove $PluginName $domainListParam  $dryRunParam " 
    }
    
    Write-Verbose "Executing command: $cmd" -Verbose
    Start-Sleep 2
    if(!$JustUpload)
    {
        $cmd | Invoke-Expression
        ssh -Tn @sshPortArgs $username@$server "bash /www/sh/update_user_ini.sh "
    }
    Write-Verbose "Done." -Verbose
    
}
function Update-WpPluginsDFOnServers
{
    <# 
    .SYNOPSIS
    批量更新服务器上的Wordpress插件目录
    读取配置文件中的服务器列表,然后逐个服务器执行相同的处理
    .NOTES
    每台服务器的 SSH 端口与用户从 server_config.json 的 ssh.port 与 ssh.user 读取后传入单机命令。
    .EXAMPLE
    安装插件
    Update-WpPluginsDFOnServers -PluginPath "$wp_plugins/mallpay"  -WhiteList "whitelist.conf" 
    .EXAMPLE
    删除插件
    Update-WpPluginsDFOnServers -PluginName "wp-linkpayment-v2" -RemovePlugin 
    #>
    param(
        # 本地插件目录路径🎈
        [parameter(ParameterSetName = 'Path')]
        [Alias('Path')]
        $PluginPath ,
        [parameter(ParameterSetName = 'Path')]
        [switch]$JustUpload,
        $WorkingDirectory = "/www/wwwroot,/wwwdata/wwwroot",
        $RemoteDirectory = "/www",# 上传到服务器的指定目录下
        # 插件名称(服务器上插件路径的最后一级目录名)
        [parameter(ParameterSetName = 'Name')]
        $PluginName,
        # 插件安装模式
        [ValidateSet('symlink', 'copy')]
        $InstallMode = "symlink",
        # 获取网站列表的方式(默认自动,仅更新已安装过的插件,manual:指定网站名单,full:所有网站都安装(更新)插件)
        [validateSet('auto', 'manual', 'full')]
        $ListMode = "auto",
        # ListMode = "manual"情况下,指定名单文件才有效
        $WhiteList = "",
        $BlackList = "",
        # 删除插件
        [parameter(ParameterSetName = 'Name')]
        [switch]$RemovePlugin,
        [switch]$Dry,
        $ServerConfig = $server_config,
        $Threads = 10
    )
    $OutputEncoding = [System.Text.Encoding]::UTF8
    # 设置控制台输出编码为 UTF-8
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    Write-Warning "[Threads]: $Threads(线程池worker数,每批次最多操作数量有限,如果有更多服务器,将在下一批次中处理,或者调高线程数)"
    if ($BlackList -or $WhiteList)
    {
        Write-Host "Using ListMode: manual (BlackList or WhiteList used. ListMode auto set to manual.) $ListMode -> manual"

        $ListMode = "manual"
    }
    if($WhiteList -and $BlackList)
    {
        Write-Error "WhiteList and BlackList can not be used together!"
    }
    elseif($WhiteList)
    {
        Write-Verbose "Using WhiteList...(only update plugins of sites(domain) in WhiteList)"
        # 白名单文件可能有多个(用户可以指定多个名单文件,数组),将他们合并到一个文件中方便处理
        if (@($WhiteList).Count -gt 1)
        {
            Write-Verbose "There are more than one WhiteList, merging them..."
            $mergeFile = "$desktop/WhiteList-$(Get-DateTimeNumber -Format "yyyyMMddHH" ).txt"
            Get-Content $WhiteList -Raw | Out-File $mergeFile -Verbose
            # 更新白名单文件
            $WhiteList = $mergeFile
        }
    }
    elseif($BlackList)
    {
        # 和白名单类似的处理手法
        Write-Verbose "Using BlackList...(skip updating plugins of sites(domain) in BlackList)"
        if (@($BlackList).Count -gt 1)
        {
            Write-Verbose "There are more than one BlackList, merging them..."
            $mergeFile = "$desktop/BlackList-$(Get-DateTimeNumber -Format "yyyyMMddHH" ).txt"
            Get-Content $BlackList -Raw | Out-File $mergeFile -Verbose
            # 更新黑名单文件
            $BlackList = "$mergeFile"
        }
 
    }

    $servers = Get-ServerList -Path $ServerConfig
    # Write-Host "servers:$servers"
    # return $servers
    $currentSet = $PSCmdlet.ParameterSetName
    if($currentSet -eq 'Path')
    {
        $plugin_dir_name = (Split-Path $PluginPath -LeafBase) # 计算插件名称,将作为插件压缩包的名称(如果已经是压缩包,则需要压缩包名称和被压缩目录名一致)
        # 计算插件目录压缩成zip后的文件路径
        $zipFile = "$wp_plugins/$plugin_dir_name.zip"
        
        # 将插件文件夹统一处理为zip包(如果输入路径已经是压缩包文件,则跳过压缩处理)
        if(Test-Path $PluginPath -PathType Container)
        {
            Write-Verbose "Remove existing zip file if exists: [$zipFile]..." 
            Remove-Item $zipFile -ErrorAction SilentlyContinue -Verbose
            Compress-Archive -Path $PluginPath -DestinationPath $zipFile
            # Write-Warning "Plugin name: [$plugin_dir_name],please ensure it is correct then continue. " -WarningAction Inquire 
            $PluginPath = $zipFile
        }
    }
    # $servers.ip | ForEach-Object -Parallel { #不支持ArgumentList
    $connections = @()
    foreach ($server in $servers)
    {
        $connections += Get-WpServerConnectionInfo -Server $server -ServerConfig $ServerConfig
    }
    $jobs = @()
    foreach ($conn in $connections)
    {
        $jobs += Start-ThreadJob {
            param(
                $conn,
                $ServerConfig,
                $currentSet,
                $WorkingDirectory,
                $RemoteDirectory,
                $PluginPath,
                $WhiteList,
                $BlackList,
                $InstallMode,
                $ListMode,
                $RemovePlugin,
                $PluginName,
                $JustUpload,
                $Dry
            )
            $server = $conn.Host
            $serverPort = $conn.Port
            $serverUser = $conn.User
            if($currentSet -eq 'Path')
            {
            
                Write-Host "Updating plugins to $server"
                # params=@ {
                #     Server=$server
                #     WorkingDirectory=$WorkingDirectory
                #     PluginPath=$PluginPath
                #     InstallMode=$InstallMode
                #     JustUpload=$JustUpload
                # }
                Update-WpPluginsDFOnServer -server $server -Port $serverPort -Username $serverUser -ServerConfig $ServerConfig -WorkingDirectory $workingDirectory -RemoteDirectory $RemoteDirectory -ListMode $ListMode -PluginPath $PluginPath -InstallMode $InstallMode -JustUpload:$JustUpload -WhiteList $WhiteList -BlackList $BlackList -Dry:$Dry
            }
            elseif($currentSet -eq 'Name' -and $RemovePlugin)
            {
                Write-Host "remove plugins[$PluginName] in $server"
                Update-WpPluginsDFOnServer -server $server -Port $serverPort -Username $serverUser -ServerConfig $ServerConfig -WorkingDirectory $workingDirectory -RemoteDirectory $RemoteDirectory -ListMode $ListMode -PluginName $PluginName -RemovePlugin -WhiteList $WhiteList -BlackList $BlackList -Dry:$Dry
            } 
        } -ArgumentList $conn, $ServerConfig, $currentSet, $WorkingDirectory, $RemoteDirectory, $PluginPath, $WhiteList, $BlackList, $InstallMode, $ListMode, $RemovePlugin, $PluginName, $JustUpload , $Dry -ThrottleLimit $Threads
    } 
    # Start-Sleep 1
    $jobs | Receive-Job -Wait
    if($PluginPath)
    {

        # 计算插件名:
        $PluginName = Split-Path -Leaf $PluginPath # 例如wp-card.zip
        Write-Output "检查更新状态:服务器上的版本(日期)都正确更新:"
        $connections | ForEach-Object -Parallel { 
            $conn = $_
            $sshPortArgs = $conn.SshPortArgs
            ssh -Tn @sshPortArgs $conn.Target "echo -n `"[`$(hostname)]:`" ; stat -c %y $using:RemoteDirectory/$using:PluginName"
        } -ThrottleLimit $Threads
    }
    
}
function Update-WpSitesRobots
{
    <#
    .SYNOPSIS
    更新 WordPress 站点 robots.txt 中的 Sitemap 指令。
    .DESCRIPTION
    按最终域名重写 robots.txt 的三条 Sitemap 指令：移除已有的 Sitemap 行（大小写不敏感），再追加 sitemap_index.xml、sitemap_more.xml、sitemap_new.xml 三条记录，其余规则原样保留。写入采用 UTF-8 无 BOM 与 LF 换行，重复执行结果一致；文件不存在时优先从模板初始化。
    .PARAMETER Path
    robots.txt 文件路径，所在目录必须存在。
    .PARAMETER Domain
    站点域名，可带 http(s)://、路径或 www. 前缀，函数会规范化为裸域名。
    .PARAMETER TemplatePath
    robots.txt 不存在时使用的模板路径；缺省尝试使用仓库中的 wp/woocommerce/woo_df/sh/robots.txt，模板不存在时生成仅含 Sitemap 行的文件。
    .EXAMPLE
    Update-WpSitesRobots -Path /path/to/site/robots.txt -Domain example.com
    #>
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)]
        [string]$Path,
        [Parameter(Mandatory = $true)]
        [string]$Domain,
        [string]$TemplatePath = ''
    )

    if ([string]::IsNullOrWhiteSpace($Path))
    {
        throw 'robots.txt 路径不能为空。'
    }
    if ([string]::IsNullOrWhiteSpace($Domain))
    {
        throw '域名不能为空。'
    }

    $normalizedDomain = $Domain.Trim().ToLowerInvariant()
    $normalizedDomain = $normalizedDomain -replace '^https?://', ''
    $normalizedDomain = ($normalizedDomain -split '[/?#]', 2)[0]
    $normalizedDomain = $normalizedDomain -replace '^www\.', ''
    $normalizedDomain = $normalizedDomain.TrimEnd('.')
    if ([string]::IsNullOrWhiteSpace($normalizedDomain) -or $normalizedDomain -notmatch '^[a-z0-9.-]+$' -or $normalizedDomain -notmatch '\.' -or $normalizedDomain -match '\.\.')
    {
        throw "无效域名: [$Domain]。请提供形如 example.com 的域名。"
    }

    $fullPath = [System.IO.Path]::GetFullPath($Path)
    $parentDir = [System.IO.Path]::GetDirectoryName($fullPath)
    if ([string]::IsNullOrWhiteSpace($parentDir) -or -not (Test-Path -LiteralPath $parentDir -PathType Container))
    {
        throw "robots.txt 所在目录不存在: [$parentDir]。"
    }

    $templateFile = $TemplatePath
    if ([string]::IsNullOrWhiteSpace($templateFile))
    {
        $templateFile = Join-Path $PSScriptRoot '../../wp/woocommerce/woo_df/sh/robots.txt'
    }

    $content = ''
    if (Test-Path -LiteralPath $fullPath -PathType Leaf)
    {
        $content = [System.IO.File]::ReadAllText($fullPath, [System.Text.Encoding]::UTF8)
    }
    elseif (-not [string]::IsNullOrWhiteSpace($templateFile) -and (Test-Path -LiteralPath $templateFile -PathType Leaf))
    {
        $tmplFullPath = [System.IO.Path]::GetFullPath($templateFile)
        $content = [System.IO.File]::ReadAllText($tmplFullPath, [System.Text.Encoding]::UTF8)
    }

    $rawLines = $content -replace "`r`n", "`n" -replace "`r", "`n"
    $lines = New-Object System.Collections.Generic.List[string]
    if (-not [string]::IsNullOrEmpty($rawLines))
    {
        foreach ($line in ($rawLines -split "`n"))
        {
            if ($line -match '^\s*Sitemap\s*:')
            {
                continue
            }
            $lines.Add($line)
        }
    }
    while ($lines.Count -gt 0 -and [string]::IsNullOrWhiteSpace($lines[$lines.Count - 1]))
    {
        $lines.RemoveAt($lines.Count - 1)
    }

    $siteUrl = "https://www.$normalizedDomain"
    $outputLines = New-Object System.Collections.Generic.List[string]
    foreach ($line in $lines)
    {
        $outputLines.Add($line)
    }
    if ($outputLines.Count -gt 0)
    {
        $outputLines.Add('')
    }
    $outputLines.Add("Sitemap: $siteUrl/sitemap_index.xml")
    $outputLines.Add("Sitemap: $siteUrl/sitemap_more.xml")
    $outputLines.Add("Sitemap: $siteUrl/sitemap_new.xml")
    $newContent = ($outputLines -join "`n") + "`n"

    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    $tmpFile = Join-Path $parentDir ('.robots.txt.tmp.' + [Guid]::NewGuid().ToString('N'))
    try
    {
        [System.IO.File]::WriteAllText($tmpFile, $newContent, $utf8NoBom)
        Move-Item -LiteralPath $tmpFile -Destination $fullPath -Force -ErrorAction Stop
    }
    finally
    {
        if (Test-Path -LiteralPath $tmpFile)
        {
            Remove-Item -LiteralPath $tmpFile -Force -ErrorAction SilentlyContinue
        }
    }
    Write-Verbose "已更新 robots.txt: $fullPath -> $siteUrl"
}
function Update-WpTitle
{
    <# 
    .SYNOPSIS
    更新Wordpress网站的标题
     #>
    [cmdletbinding()]
    param(

        [parameter(Mandatory = $true)]
        $DatabaseName ,
        [parameter(Mandatory = $true)]
        [alias('Title')]
        $NewTitle,
        # 以下参数继承自 Import-MysqlFile 
        $Server = "localhost",
        # $SqlFilePath,
        $MySqlUser = "root",
        [Alias('MySqlKey')]$key = $env:MySqlKey_LOCAL
    )
    $key = Get-MysqlKeyInline $key
    #  mysql -h localhost -u root  -p15a58524d3bd2e49 -e  "use 1.de;  UPDATE wp_options SET option_value = `'1.de.titlex`' WHERE option_name = `'blogname`';"
    $cmd = " mysql -h $Server -u $MySqlUser $key -e " + " `"use $DatabaseName; UPDATE wp_options SET option_value = '$NewTitle' WHERE option_name = 'blogname';`"" 
    Write-Warning $cmd
    $cmd | Invoke-Expression

}
function Update-WpUrl
{

    <# 
    .SYNOPSIS
    更新 WordPress 数据库中的站点地址
    .DESCRIPTION
    一般用于网站迁移,需要修改数据库中的站点地址,一般需要修改wp_options表中的'home'和'siteurl'选项

    
    #>
    [cmdletbinding(SupportsShouldProcess)]
    param(
        [parameter(Mandatory = $true)]
        $OldDomain,
        [parameter(Mandatory = $true)]
        $NewDomain,
        $DatabaseName = $NewDomain,
        # 以下参数继承自 Import-MysqlFile 
        $Server = "localhost",
        # $SqlFilePath,
        $MySqlUser = "root",
        [Alias('MySqlKey')]$key = $env:DF_MySqlKey,
        [Alias('WWW')][switch]$Start3w,
        $protocol = "https"
        
    )
    if ($Start3w)
    {
        # 将domain.com,http(s)://domain.com,http(s)://www.domain.com统一规范化为$protocol://www.domain.com
        $NewUrl3w = $NewDomain.Trim() -replace '^(https?://)?(www\.)?', "${protocol}://www."
        Write-Verbose "Change:[$NewDomain] to:[$NewUrl3w]" -Verbose
        $new = $NewUrl3w
    }
    else
    {
        # 将domain.com,http(s)://domain.com,http(s)://www.domain.com统一规范化为$protocol://newdomain.com
        $new = $NewDomain.Trim() -replace '^(https?://)?(www\.)?', "${protocol}://"
    }
    $Olds = 'http', 'https' | ForEach-Object { $_ + '://' + ($OldDomain.Trim()) }
    Write-Verbose "Updating WordPress database:[$DatabaseName] from [$OldDomain] to [$NewDomain]" -Verbose
    $sql = ""
    foreach ($old in $Olds)
    {
        
    
        $url_var_sql = @"
-- 定义旧域名和新域名变量

--
/* 
修改下面的变量,注意带上[http(s)://+域名或ip],其他做法容易翻车
 */
SET
    @old_domain = CONVERT(
        '$Old' USING utf8mb4
    ) COLLATE utf8mb4_unicode_520_ci;

SET
    @new_domain = CONVERT(
        '$New' USING utf8mb4
    ) COLLATE utf8mb4_unicode_520_ci;

"@ 
        $replace_sql = @'
-- 更新 wp_options 表中的 'home' 和 'siteurl' 选项

UPDATE wp_options
SET
    option_value =
REPLACE (
        option_value,
        @old_domain,
        @new_domain
    )
WHERE
    option_name IN ('home', 'siteurl');

'@
        $sql += ($url_var_sql + $replace_sql)
    }
    #     $common = @'
    # -- 更新 wp_options 表中的 'home' 和 'siteurl' 选项

    # UPDATE wp_options
    # SET
    #     option_value =
    # REPLACE (
    #         option_value,
    #         @old_domain,
    #         @new_domain
    #     )
    # WHERE
    #     option_name IN ('home', 'siteurl');

    # -- 更新 wp_posts 表中的 'post_content' 和 'guid' 字段
    # UPDATE wp_posts
    # SET
    #     post_content =
    # REPLACE (
    #         post_content,
    #         @old_domain,
    #         @new_domain
    #     ),
    #     guid =
    # REPLACE (
    #         guid,
    #         @old_domain,
    #         @new_domain
    #     );

    # -- 更新 wp_comments 表中的 'comment_content' 和 'comment_author_url' 字段
    # UPDATE wp_comments
    # SET
    #     comment_content =
    # REPLACE (
    #         comment_content,
    #         @old_domain,
    #         @new_domain
    #     ),
    #     comment_author_url =
    # REPLACE (
    #         comment_author_url,
    #         @old_domain,
    #         @new_domain
    #     );

    # ALTER TABLE `wp_terms`
    # CHANGE `name` `name` VARCHAR(8000) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_520_ci NULL DEFAULT NULL;

    # ALTER TABLE `wp_terms`
    # CHANGE `slug` `slug` VARCHAR(8000) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_520_ci NOT NULL DEFAULT '';
    # '@
    $sqlPath = "$env:TEMP/update-wp-url.sql"
    $sql | Out-File $sqlPath
    Write-Verbose $sql 
    
    Import-MysqlFile -Server $Server -SqlFilePath $sqlPath -MySqlUser $MySqlUser -key $key -DatabaseName $DatabaseName 

}


function Deploy-WpServerDF
{
    <# 
    .SYNOPSIS
    利用screen部署WordPress到DF1服务器,将任务推到后台运行,运行中途允许你使用screen -r $user命令查看运行状态
    所有任务结束后会自动退出screen(自动移除)

    服务器上应该预先执行:
    ln -s /repos/scripts/wp/woocommerce/woo_df/sh/deploy_wp_full.sh /deploy.sh
    这样可以用/deploy.sh来方便指定部署脚本所在位置

    连接目标时从 server_config.json 读取 ssh.user 与 ssh.port；省略 -ServerUser 时使用配置用户。
    #>
    param (
        # [ValidateSet('zsh', 'zw', 'xcx')]
        $Server,
        $User,
        $Directory = "/srv/uploads/uploader/files",
        $DBUser = "root",
        $ServerUser = '',
        $DBKey = $env:MySqlKey_LOCAL,
        [int]$Port = 0,
        $ServerConfig = $server_config

    )
    $conn = Get-WpServerConnectionInfo -Server $Server -User $ServerUser -Port $Port -ServerConfig $ServerConfig
    $sshPortArgs = $conn.SshPortArgs
    ssh @sshPortArgs $conn.Target "screen -dmS $user bash -c ' chmod +x /deploy.sh;/deploy.sh --pack-root $Directory --user-dir $user --db-user $DBUser --db-pass $DBKey  ;screen -XS $user quit ;exec bash'"
    # 检查此时的screen任务
    $tips = "ssh$($conn.SshPortOption) $($conn.Target) 'screen -ls $user'"
    $tips | Invoke-Expression
    Write-Verbose "running command:  $tips to check screen tasks." -Verbose
    
}

function Backup-WpBaseSql
{
    <# 
    .SYNOPSIS
    更新本地wordpress模板站的mysql数据库文件
    .DESCRIPTION
    $Range = @(1, 2, 4, 6, 7),
    $Country = @('us', 'fr', 'de', 'es', 'it')
    .EXAMPLE
    PS> update-WpBaseSql -Range 1,2,4,6,7 -Country us,fr,de,es,it
    #>
    param(
        $Range = @(1, 2, 4, 6, 7),
        $Country = @('us', 'uk', 'fr', 'de', 'es', 'it')
    )
    foreach($c in $Country)
    {
        $Range | ForEach-Object { Export-MysqlFile -DatabaseName "$_.${c}" -key $env:MySqlKey_LOCAL -SqlFilePath C:\sites\wp_sites\base_sqls\$_.${c}.sql }
    }
    
}

function ConvertTo-LinuxTextFile
{
    <#
    .SYNOPSIS
    把文本文件规范化为 Linux 约定：UTF-8 无 BOM、LF 换行、结尾有换行符。

    .DESCRIPTION
    读取时按 BOM 识别 UTF-8 与 UTF-16，没有 BOM 时按 UTF-8 严格解码；写入固定为 UTF-8 无 BOM。
    CRLF 与单独的 CR 都转换为 LF；非空文件缺少结尾换行时补一个，空文件保持为空。
    供 Push-FileToServers 的 -Linuxify 使用，也可单独调用处理待上传的文本文件。

    .PARAMETER Path
    源文件路径，支持相对路径，按当前 PowerShell 位置解析。

    .PARAMETER Destination
    规范化结果的输出路径，支持相对路径；允许与 -Path 相同，此时为原地规范化。

    .EXAMPLE
    ConvertTo-LinuxTextFile -Path ./update-cron.cron -Destination ./out/update-cron

    把本地模板规范化到另一个文件，原文件保持不变。

    .EXAMPLE
    ConvertTo-LinuxTextFile -Path ./update_wp_functions.sh -Destination ./update_wp_functions.sh

    原地规范化；覆盖原文件前应先提交到版本库或另行备份。

    .EXAMPLE
    $tmp = Join-Path $env:TEMP 'probe.txt'
    ConvertTo-LinuxTextFile -Path ./crlf.txt -Destination $tmp
    [System.IO.File]::ReadAllBytes($tmp)[-1]

    检查结果末字节，应为 10（LF）。

    .INPUTS
    None.

    .OUTPUTS
    None. 本命令不向成功流输出对象，结果只体现在目标文件上。

    .NOTES
    GBK/ANSI 编码的文件无法按 UTF-8 解码，命令会报错并提示转换方式。
    不要对二进制文件使用本命令；内容包含 NUL 字节时会直接报错。
    文件已符合规范时不会改变字节内容，可重复执行。

    .LINK
    Push-FileToServers
    #>
    [CmdletBinding()]
    param(
        [Parameter(Mandatory, Position = 0)]
        [string]$Path,
        [Parameter(Mandatory, Position = 1)]
        [string]$Destination
    )

    $sourcePath = (Resolve-Path -LiteralPath $Path -ErrorAction Stop).ProviderPath
    $targetPath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Destination)

    $targetDirectory = Split-Path -Parent $targetPath
    if ($targetDirectory -and -not (Test-Path -LiteralPath $targetDirectory))
    {
        throw "目标目录不存在: $targetDirectory；请先创建该目录，或改用已存在的路径。"
    }

    $bytes = [System.IO.File]::ReadAllBytes($sourcePath)
    $offset = 0
    if ($bytes.Length -ge 3 -and $bytes[0] -eq 0xEF -and $bytes[1] -eq 0xBB -and $bytes[2] -eq 0xBF)
    {
        $offset = 3
        $encoding = New-Object System.Text.UTF8Encoding($false, $true)
    }
    elseif ($bytes.Length -ge 2 -and $bytes[0] -eq 0xFF -and $bytes[1] -eq 0xFE)
    {
        $offset = 2
        $encoding = New-Object System.Text.UnicodeEncoding($false, $false, $true)
    }
    elseif ($bytes.Length -ge 2 -and $bytes[0] -eq 0xFE -and $bytes[1] -eq 0xFF)
    {
        $offset = 2
        $encoding = New-Object System.Text.UnicodeEncoding($true, $false, $true)
    }
    else
    {
        $encoding = New-Object System.Text.UTF8Encoding($false, $true)
    }

    try
    {
        $text = $encoding.GetString($bytes, $offset, $bytes.Length - $offset)
    }
    catch
    {
        throw "无法解码 $sourcePath：内容不是有效的 UTF-8 或 UTF-16 文本。若文件是 GBK/ANSI 编码，请先另存为 UTF-8，或执行 iconv -f GBK -t UTF-8 后再试。"
    }

    if ($text.IndexOf([char]0) -ge 0)
    {
        throw "无法处理 $sourcePath：内容包含 NUL 字节，看起来是二进制文件。"
    }

    $text = $text -replace "`r`n", "`n" -replace "`r", "`n"
    if ($text.Length -gt 0 -and -not $text.EndsWith("`n"))
    {
        $text += "`n"
    }

    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($targetPath, $text, $utf8NoBom)
}

function Push-FileToServers
{
    <#
    .SYNOPSIS
    把同一个本地文件批量推送到多台服务器的同一路径，可选按 Linux 文本规范处理。

    .DESCRIPTION
    前置条件：已为目标机配置 root 免密登录；目标目录存在，或加 -CreateDirectory。
    执行者：当前会话通过 scp 上传、ssh 落地，按 -ThrottleLimit 并发处理多台机器。
    善后：无需额外操作；重复执行时，内容与权限已一致的机器直接跳过。

    每台目标机固定两次连接：一次 scp 上传到 /tmp，一次 ssh 完成比对、备份、原子替换与写后校验。
    远端命令在同一个会话内先比对 SHA-256 与权限，一致则直接跳过并清理临时文件，避免重复写入。
    命令以 LF 下发、只用单引号与 POSIX 语法，目标机登录 shell 为 bash、zsh 或 sh 都能执行。
    执行过程中直接向控制台输出进度：先打印目标数量与并发度，每台开始时输出一行，完成时输出状态、权限与耗时，最后输出汇总行。
    每行都以本地时间 `yyyy-MM-dd HH:mm:ss` 开头，便于事后与目标机日志对齐。
    进度写主机流而不是成功流，结果对象照常返回，可继续用管道处理。

    并发按 -ThrottleLimit 从队列取目标机启动作业：优先用 ThreadJob（PowerShell 7 自带，5.1 需另装 ThreadJob 模块），
    缺装时退回 Start-Job 进程级作业，两条路径都可在 5.1 与 7 上并发；-ThrottleLimit 1 时不建作业，直接顺序调用。

    .PARAMETER Path
    本地文件路径。

    .PARAMETER RemotePath
    目标机上的完整路径，例如 /etc/cron.d/update-cron。

    .PARAMETER Server
    目标机列表，元素可以是 IP、主机名、服务器配置键名或 user@host。省略时读取 Get-ServerList 的全部服务器条目。
    与 server_config.json 匹配的目标使用配置中的 ssh.user 与 ssh.port；目标自带用户名时以目标用户名为准。

    .PARAMETER ServerConfig
    服务器配置文件路径，用于读取目标对应的 ssh.user 与 ssh.port；显式 -Server 同样会与配置匹配。

    .PARAMETER Skip
    读取服务器清单时跳过的开头条目数，默认 1，与 Update-Servers 的默认行为一致；显式传入 -Server 时本参数无效。

    .PARAMETER ThrottleLimit
    同时处理的目标机数量，默认 10，取值范围 1 到 64；设为 1 时按顺序执行。

    .PARAMETER Linuxify
    按 Linux 文本文件处理：去掉 UTF-8 BOM、把 CRLF 转成 LF、补齐结尾换行。二进制文件不要加此开关。

    .PARAMETER Mode
    目标文件权限，默认 0644；可执行脚本用 0755。

    .PARAMETER Owner
    目标文件属主，默认 root。

    .PARAMETER Group
    目标文件属组，默认 root。

    .PARAMETER Backup
    覆盖前把旧文件复制到 -BackupDirectory，文件名带时间戳。

    .PARAMETER BackupDirectory
    备份目录，默认 /var/backups。

    .PARAMETER CreateDirectory
    目标目录不存在时先创建。

    .EXAMPLE
    Push-FileToServers -Path ./work/update-cron.cron -RemotePath /etc/cron.d/update-cron -Linuxify

    推送定时任务文件：去掉 BOM 与 CR，落地为 644 root root，默认 10 台并发。

    .EXAMPLE
    Push-FileToServers -Path ./update_wp_functions.sh -RemotePath /www/sh/wp-functions-update/update_wp_functions.sh -Linuxify -Mode 0755 -Backup

    推送脚本并保留可执行位，同时备份旧版本。

    .EXAMPLE
    Push-FileToServers -Path ./hosts.txt -RemotePath /www/hosts.txt -Server 192.0.2.10,192.0.2.11 -ThrottleLimit 1 -WhatIf

    只查看将要执行的操作，不连接目标机；-ThrottleLimit 1 表示顺序执行。

    .NOTES
    结果按服务器清单顺序输出，便于逐台核对；并发完成顺序不影响结果顺序。
    首次连接目标机前需先手工 ssh 一次，接受 host key 并确认免密登录可用；本命令使用 BatchMode=yes，不会弹出密码提示。
    本命令只负责文件落地，不检查目标机是否存在重复的定时任务等业务冲突。
    远端命令未执行到清理语句时（例如解析失败或连接中断），已上传的临时文件会留在 /tmp，可用 rm -f /tmp/push-file-* 清理。
    #>
    [CmdletBinding(SupportsShouldProcess, ConfirmImpact = 'Medium')]
    param(
        [Parameter(Mandatory, Position = 0)]
        [string]$Path,

        [Parameter(Mandatory, Position = 1)]
        [ValidatePattern('^/[A-Za-z0-9_./-]+$')]
        [string]$RemotePath,

        [string[]]$Server,

        $ServerConfig = $server_config,

        [int]$Skip = 1,

        [ValidateRange(1, 64)]
        [int]$ThrottleLimit = 10,

        [switch]$Linuxify,

        [ValidatePattern('^[0-7]{3,4}$')]
        [string]$Mode = '0644',

        [ValidatePattern('^[A-Za-z0-9_][A-Za-z0-9_.-]*$')]
        [string]$Owner = 'root',

        [ValidatePattern('^[A-Za-z0-9_][A-Za-z0-9_.-]*$')]
        [string]$Group = 'root',

        [switch]$Backup,

        [ValidatePattern('^/[A-Za-z0-9_./-]+$')]
        [string]$BackupDirectory = '/var/backups',

        [switch]$CreateDirectory
    )

    $source = (Resolve-Path -LiteralPath $Path -ErrorAction Stop).ProviderPath

    # /etc/cron.d 中带点号的文件会被 run-parts 跳过，落地前先拦下这类目标
    $leaf = Split-Path -Leaf $RemotePath
    $parent = $RemotePath.Substring(0, $RemotePath.LastIndexOf('/'))
    if ($parent -eq '/etc/cron.d' -and $leaf.Contains('.'))
    {
        throw "目标文件 $leaf 含点号，/etc/cron.d 中这类文件会被 run-parts 跳过；请改用不含点号的名称，例如 $($leaf.Split('.')[0])。"
    }

    $serverInputs = @()
    if ($Server)
    {
        $serverInputs = @($Server)
    }
    else
    {
        $serverInputs = @(Get-ServerList -Path $ServerConfig -Skip $Skip | Where-Object { $_.ip })
    }
    if ($serverInputs.Count -eq 0)
    {
        throw "没有可用的目标机；请用 -Server 指定，或检查 Get-ServerList 的配置。"
    }
    $connections = @()
    foreach ($serverItem in $serverInputs)
    {
        $connections += Get-WpServerConnectionInfo -Server $serverItem -ServerConfig $ServerConfig
    }

    $tempFile = Join-Path ([System.IO.Path]::GetTempPath()) ("push-file-" + [guid]::NewGuid().ToString('N'))
    try
    {
        if ($Linuxify)
        {
            ConvertTo-LinuxTextFile -Path $source -Destination $tempFile
        }
        else
        {
            [System.IO.File]::Copy($source, $tempFile, $true)
        }
        $localHash = (Get-FileHash -LiteralPath $tempFile -Algorithm SHA256).Hash.ToLower()
        # stat -c %a 不输出前导零，0644 与 644 表示同一权限，比较前统一为无前导零形式
        $statMode = $Mode.TrimStart('0')
        if ($statMode -eq '')
        {
            $statMode = '0'
        }
        $expectedMode = "$statMode $Owner $Group"

        $context = [pscustomobject]@{
            RemotePath   = $RemotePath
            LocalHash    = $localHash
            ExpectedMode = $expectedMode
            Total        = $connections.Count
        }

        # 远端脚本：比对、备份、原子替换、写后回显，全部在一次 ssh 会话内完成。
        # 脚本内只用单引号，且所有路径都由参数校验保证不含空白与通配符，因此变量保持不加引号的用法：
        # 双引号会随 Windows 命令行解析变形，单引号不会；换行符由下方统一规范为 LF。
        $scriptTemplate = @'
target='__TARGET__'
tmp='__TMP__'
if [ -f $target ]; then
  h=$(sha256sum $target | cut -d' ' -f1)
  m=$(stat -c %a $target)
  u=$(stat -c %U $target)
  g=$(stat -c %G $target)
  if [ x$h = x__HASH__ ] && [ x$m = x__SMODE__ ] && [ x$u = x__OWNER__ ] && [ x$g = x__GROUP__ ]; then
    rm -f $tmp
    echo SKIPPED $h $m $u $g
    exit 0
  fi
fi
__MKDIR____BACKUP__install -m __PMODE__ -o __OWNER__ -g __GROUP__ $tmp $target.tmp && mv -f $target.tmp $target || { rm -f $tmp; exit 1; }
rm -f $tmp
echo UPDATED $(sha256sum $target | cut -d' ' -f1) $(stat -c %a $target) $(stat -c %U $target) $(stat -c %G $target)
'@

        $mkdirStep = ''
        if ($CreateDirectory)
        {
            $mkdirStep = "mkdir -p '$parent'`n"
        }
        $backupStep = ''
        if ($Backup)
        {
            $backupPath = "bk='$BackupDirectory/$leaf.'" + '$(date +%Y%m%d-%H%M%S)'
            $backupStep = @(
                "mkdir -p '$BackupDirectory'"
                $backupPath
                'if [ -f $target ]; then cp -p $target $bk; fi'
            ) -join "`n"
            $backupStep += "`n"
        }

        # 单台目标机的全部动作集中在这一个脚本块里，顺序执行与并行走同一份逻辑
        $work = {
            param($Item, $Context)

            # Windows PowerShell 5.1 在 ErrorActionPreference=Stop 时会把原生命令的 stderr 变成终止错误，
            # 这里降为 Continue，失败统一由退出码判断，避免单台失败中断整批
            $ErrorActionPreference = 'Continue'

            $result = [pscustomobject]@{
                Index   = $Item.Index
                Server  = $Item.Target
                Remote  = $Context.RemotePath
                Status  = 'Pending'
                Mode    = ''
                Message = ''
            }

            # 单台失败只记录状态并跳出，不影响其余目标机
            $scpPortArgs = @($Item.ScpPortArgs)
            $sshPortArgs = @($Item.SshPortArgs)
            do
            {
                $uploadOutput = & scp -q @scpPortArgs -o BatchMode=yes -o ConnectTimeout=10 $Item.LocalFile "$($Item.Target):$($Item.RemoteTemp)" 2>&1
                if ($LASTEXITCODE -ne 0)
                {
                    $result.Status = 'Failed'
                    $result.Message = "上传失败: " + (($uploadOutput | Out-String).Trim())
                    break
                }

                $output = & ssh -nT @sshPortArgs -o BatchMode=yes -o ConnectTimeout=10 $Item.Target $Item.RemoteCmd 2>&1
                if ($LASTEXITCODE -ne 0)
                {
                    $result.Status = 'Failed'
                    $result.Message = "写入失败: " + (($output | Out-String).Trim())
                    break
                }

                $line = @($output | ForEach-Object { "$_".Trim() } | Where-Object { $_ -match '^(SKIPPED|UPDATED) ' } | Select-Object -Last 1)
                if ($line.Count -eq 0)
                {
                    $result.Status = 'Failed'
                    $result.Message = "未取得目标文件状态: " + (($output | Out-String).Trim())
                    break
                }

                $parts = $line[0] -split '\s+'
                $result.Mode = ($parts[2..4] -join ' ')
                if ($parts[0] -eq 'SKIPPED')
                {
                    $result.Status = 'Skipped'
                    $result.Message = '内容与权限已一致'
                }
                elseif ($parts[1] -eq $Context.LocalHash -and $result.Mode -eq $Context.ExpectedMode)
                {
                    $result.Status = 'Updated'
                    $result.Message = '已写入并校验通过'
                }
                else
                {
                    $result.Status = 'Failed'
                    $result.Message = "写后校验不通过：hash=$($parts[1]) 权限=$($result.Mode)，期望 $($Context.ExpectedMode)"
                }
            }
            while ($false)

            return $result
        }

        $results = @()
        $queue = @()
        $createdJobs = @()
        $index = 0
        foreach ($item in $connections)
        {
            $target = $item.Target

            if (-not $PSCmdlet.ShouldProcess("$target`:$RemotePath", '推送文件'))
            {
                $results += [pscustomobject]@{
                    Index   = $index
                    Server  = $target
                    Remote  = $RemotePath
                    Status  = 'WhatIf'
                    Mode    = ''
                    Message = '未连接目标机'
                }
                $index++
                continue
            }

            $remoteTemp = "/tmp/push-file-" + [guid]::NewGuid().ToString('N').Substring(0, 12)
            $remoteCmd = $scriptTemplate
            $remoteCmd = $remoteCmd.Replace('__TARGET__', $RemotePath)
            $remoteCmd = $remoteCmd.Replace('__TMP__', $remoteTemp)
            $remoteCmd = $remoteCmd.Replace('__HASH__', $localHash)
            $remoteCmd = $remoteCmd.Replace('__SMODE__', $statMode)
            $remoteCmd = $remoteCmd.Replace('__PMODE__', $Mode)
            $remoteCmd = $remoteCmd.Replace('__OWNER__', $Owner)
            $remoteCmd = $remoteCmd.Replace('__GROUP__', $Group)
            $remoteCmd = $remoteCmd.Replace('__MKDIR__', $mkdirStep)
            $remoteCmd = $remoteCmd.Replace('__BACKUP__', $backupStep)
            # 远端 shell 不把 CR 当空白：CRLF 会让 then、fi、} 等标记失效，脚本必须以 LF 下发
            $remoteCmd = ($remoteCmd -replace "`r`n", "`n") -replace "`r", ''

            Write-Verbose "排队推送 $target`:$RemotePath"
            $queue += [pscustomobject]@{
                Index       = $index
                Target      = $target
                SshPortArgs = $item.SshPortArgs
                ScpPortArgs = $item.ScpPortArgs
                LocalFile   = $tempFile
                RemoteTemp  = $remoteTemp
                RemoteCmd   = $remoteCmd
            }
            $index++
        }

        # 进度行统一由调用方输出：作业方式的 runspace 里 Write-Host 不会实时冒泡到控制台
        $announceStart = {
            param($Item, $Total)
            Write-Host ("[{0}] [{1}/{2}] {3} 开始" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), ($Item.Index + 1), $Total, $Item.Target)
        }
        $announceDone = {
            param($Result, $Total, $Seconds)
            $detail = $Result.Mode
            if ($Result.Status -eq 'Failed')
            {
                $detail = ($Result.Message -split "`n")[0]
            }
            if ($detail.Length -gt 120)
            {
                $detail = $detail.Substring(0, 120) + '…'
            }
            $color = switch ($Result.Status)
            {
                'Updated' { 'Green' }
                'Skipped' { 'DarkGray' }
                default { 'Red' }
            }
            Write-Host ("[{0}] [{1}/{2}] {3} {4} {5}（{6:N1} 秒）" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), ($Result.Index + 1), $Total, $Result.Server, $Result.Status, $detail, $Seconds) -ForegroundColor $color
        }

        if ($queue.Count -gt 0)
        {
            $total = $queue.Count
            $throttle = [Math]::Max(1, [Math]::Min($ThrottleLimit, $total))
            $modeText = if ($throttle -gt 1) { "并发 $throttle" } else { '顺序执行' }
            Write-Host ("[{0}] 推送 {1} 台 → {2}（{3}）" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $total, $RemotePath, $modeText)
            $batchClock = [System.Diagnostics.Stopwatch]::StartNew()

            if ($throttle -le 1)
            {
                foreach ($item in $queue)
                {
                    & $announceStart $item $total
                    $clock = [System.Diagnostics.Stopwatch]::StartNew()
                    $result = & $work $item $context
                    $clock.Stop()
                    & $announceDone $result $total $clock.Elapsed.TotalSeconds
                    $results += $result
                }
            }
            else
            {
                # ThreadJob 5.1 需另行安装，缺装时退回进程级后台作业，功能一致但每台多一次进程启动
                $threadJob = Get-Command -Name Start-ThreadJob -ErrorAction SilentlyContinue
                if (-not $threadJob)
                {
                    Write-Verbose "未检测到 ThreadJob 模块，改用后台作业（独立进程）执行；安装 ThreadJob 可减少启动开销。"
                }

                $workText = $work.ToString()
                $running = @()
                $entries = @{}
                $next = 0
                while ($next -lt $total -or $running.Count -gt 0)
                {
                    while ($next -lt $total -and $running.Count -lt $throttle)
                    {
                        $item = $queue[$next]
                        $next++
                        & $announceStart $item $total
                        $scriptBlock = [scriptblock]::Create($workText)
                        if ($threadJob)
                        {
                            $job = Start-ThreadJob -ScriptBlock $scriptBlock -ArgumentList $item, $context
                        }
                        else
                        {
                            $job = Start-Job -ScriptBlock $scriptBlock -ArgumentList $item, $context
                        }
                        $createdJobs += $job
                        $entries[$job.Id] = [pscustomobject]@{
                            Item  = $item
                            Clock = [System.Diagnostics.Stopwatch]::StartNew()
                        }
                        $running += $job
                    }

                    $completed = @($running | Wait-Job -Any)
                    foreach ($job in $completed)
                    {
                        if ($job.State -eq 'Running' -or $job.State -eq 'NotStarted')
                        {
                            continue
                        }

                        $entry = $entries[$job.Id]
                        $received = @(Receive-Job -Job $job)
                        $entry.Clock.Stop()
                        $result = $received | Select-Object -First 1
                        if (-not $result -or -not $result.PSObject.Properties['Status'])
                        {
                            $reason = $job.ChildJobs[0].JobStateInfo.Reason
                            $message = if ($reason) { $reason.Message } else { ($received | Out-String).Trim() }
                            $result = [pscustomobject]@{
                                Index   = $entry.Item.Index
                                Server  = $entry.Item.Target
                                Remote  = $RemotePath
                                Status  = 'Failed'
                                Mode    = ''
                                Message = "作业异常: $message"
                            }
                        }

                        & $announceDone $result $total $entry.Clock.Elapsed.TotalSeconds
                        $results += $result
                        $entries.Remove($job.Id)
                        Remove-Job -Job $job -Force -ErrorAction SilentlyContinue
                        $running = @($running | Where-Object { $_.Id -ne $job.Id })
                    }
                }
            }
        }

        $results = @($results | Sort-Object -Property Index)

        $failed = @($results | Where-Object { $_.Status -eq 'Failed' })
        if ($batchClock)
        {
            $batchClock.Stop()
            $updated = @($results | Where-Object { $_.Status -eq 'Updated' }).Count
            $skipped = @($results | Where-Object { $_.Status -eq 'Skipped' }).Count
            Write-Host ("[{0}] 完成：共 {1} 台，更新 {2}，跳过 {3}，失败 {4}，用时 {5:N1} 秒" -f `
                    (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $results.Count, $updated, $skipped, $failed.Count, $batchClock.Elapsed.TotalSeconds)
        }
        foreach ($item in $failed)
        {
            Write-Warning "$($item.Server) 失败：$($item.Message)"
        }
        if ($failed.Count -gt 0)
        {
            Write-Warning "共 $($results.Count) 台，失败 $($failed.Count) 台；失败机器可用 -WhatIf 复核后再重试。"
        }
        return $results
    }
    finally
    {
        # 中断或异常退出时停掉本轮创建的后台作业，不碰调用方自己的作业
        if ($createdJobs)
        {
            $createdJobs | Remove-Job -Force -ErrorAction SilentlyContinue
        }
        if (Test-Path -LiteralPath $tempFile)
        {
            Remove-Item -LiteralPath $tempFile -Force -ErrorAction SilentlyContinue -WhatIf:$false
        }
    }
}
function Deploy-CronFile
{
    <#
    .SYNOPSIS
    批量部署一份受管 cron 文件：预检、按时区选模板、落地、校验与汇总。

    .DESCRIPTION
    前置条件：目标机已配置 root 免密登录，已安装并运行 cron，模板引用的脚本已部署到目标机。
    执行者：当前会话按 -ThrottleLimit 并发 SSH 预检，落地阶段调用 Push-FileToServers 完成上传与安装；单台失败不中断整批。
    善后：无需额外操作；重复执行时内容与权限一致的机器直接跳过。

    与仓库 update-cron/deploy.sh 行为对齐：预检 root 权限、目标目录、依赖文件与 cron 服务，
    支持按目标机系统时区在 cron.cst 与 cron.utc 之间选择，写入前备份，写后由 Push-FileToServers 校验哈希与权限。
    只读阶段（预检或 -Check）与推送阶段都按 -ThrottleLimit 并发。写入一台目标机需要三次连接（预检、上传、安装），
    预检发现内容与权限一致时不写入，只花一次预检连接；用 -TemplateDirectory 自动选模板时再加一次时区探测；
    加 -SkipPrecheck 跳过预检，直接上传安装，每台两次连接。
    进度行带本地时间，结果按清单顺序返回，Status 取 Deployed、Skipped、Checked、Removed、Failed、WhatIf。

    .PARAMETER Template
    模板文件，与 -TemplateDirectory 二选一，-Remove 时不需要。

    .PARAMETER TemplateDirectory
    存放 cron.cst 与 cron.utc 的目录，按目标机系统时区选择模板；无法识别的时区判为失败。

    .PARAMETER RemotePath
    受管文件路径，默认 /etc/cron.d/update-cron，文件名不能含点号。

    .PARAMETER BackupDirectory
    备份目录，默认 /var/backups/<受管文件名>。

    .PARAMETER Require
    下发前要求目标机存在的文件；多个用逗号分隔（PowerShell 不允许重复写同一参数），路径不能含空白。不能与 -SkipPrecheck 同用。

    .PARAMETER SkipPrecheck
    跳过下发前的远端预检，直接上传安装；依赖文件、cron 服务与目标目录由调用方自行保证。
    推送阶段仍比对哈希与权限，内容一致时不写入、不产生备份；不能与 -Require 同用。

    .PARAMETER Check
    只校验受管文件的内容与权限，不写入。

    .PARAMETER Remove
    备份后删除受管文件，不需要模板。

    .PARAMETER FailOnError
    处理完成后若存在失败机器则抛出异常，供脚本或 CI 判定。

    .PARAMETER ThrottleLimit
    预检、校验与推送的并发度，默认 10，取值 1 到 64。设为 1 时全程顺序执行。

    .EXAMPLE
    Deploy-CronFile -Template ./work/update-cron.cron -Require /www/functions4.php,/www/functions24.php

    按清单预检并部署，已是最新的目标机跳过；多个依赖文件用逗号分隔。

    .EXAMPLE
    Deploy-CronFile -TemplateDirectory ./work/templates -WhatIf

    只打印将执行的动作，不连接目标机。

    .EXAMPLE
    Deploy-CronFile -Check -Template ./work/update-cron.cron -FailOnError

    校验全部目标机，存在不一致时抛异常。

    .EXAMPLE
    Deploy-CronFile -Template ./work/update-cron.cron -SkipPrecheck

    依赖文件已在目标机就绪时跳过预检，直接上传安装；内容一致的机器仍显示 Skipped，不写入也不备份。

    .NOTES
    -Server 省略时读取 Get-ServerList 的全部服务器条目并跳过开头 1 条；各目标的 ssh.user 与 ssh.port 从 server_config.json 读取，显式 -Server 匹配配置时同样生效。
    与 deploy.sh 的差别：不解析 hosts.txt，-WhatIf 不读取远端状态；其余预检与写入语义一致。
    #>
    [CmdletBinding(SupportsShouldProcess, ConfirmImpact = 'Medium')]
    param(
        [string]$Template,

        [string]$TemplateDirectory,

        [ValidatePattern('^/[A-Za-z0-9_./-]+$')]
        [string]$RemotePath = '/etc/cron.d/update-cron',

        [ValidatePattern('^/[A-Za-z0-9_./-]+$')]
        [string]$BackupDirectory,

        [string[]]$Require,

        [switch]$SkipPrecheck,

        [string[]]$Server,

        $ServerConfig = $server_config,

        [int]$Skip = 1,

        [ValidateRange(1, 64)]
        [int]$ThrottleLimit = 10,

        [ValidatePattern('^[0-7]{3,4}$')]
        [string]$Mode = '0644',

        [ValidatePattern('^[A-Za-z0-9_][A-Za-z0-9_.-]*$')]
        [string]$Owner = 'root',

        [ValidatePattern('^[A-Za-z0-9_][A-Za-z0-9_.-]*$')]
        [string]$Group = 'root',

        [switch]$Check,

        [switch]$Remove,

        [switch]$FailOnError
    )

    # Windows PowerShell 5.1 在 ErrorActionPreference=Stop 时会把原生命令的 stderr 变成终止错误，
    # 这里降为 Continue，失败统一由退出码判断，避免单台失败中断整批
    $ErrorActionPreference = 'Continue'

    if ($Check -and $Remove)
    {
        throw '-Check 与 -Remove 不能同时使用。'
    }
    if ($Template -and $TemplateDirectory)
    {
        throw '-Template 与 -TemplateDirectory 只能给一个。'
    }
    if (-not $Remove -and -not $Template -and -not $TemplateDirectory)
    {
        throw '需要 -Template 或 -TemplateDirectory；只删除时用 -Remove。'
    }

    $leaf = Split-Path -Leaf $RemotePath
    $parent = $RemotePath.Substring(0, $RemotePath.LastIndexOf('/'))
    if ($parent -eq '/etc/cron.d' -and $leaf.Contains('.'))
    {
        throw "目标文件 $leaf 含点号，/etc/cron.d 中这类文件会被 run-parts 跳过；请改用不含点号的名称。"
    }
    if (-not $BackupDirectory)
    {
        $BackupDirectory = "/var/backups/$leaf"
    }

    $requireList = @()
    foreach ($item in @($Require))
    {
        if (-not $item)
        {
            continue
        }
        if ($item -notmatch '^/[^\s]+$')
        {
            throw "依赖路径必须是不含空白的绝对路径: $item"
        }
        $requireList += $item
    }
    if ($SkipPrecheck -and -not $Check -and -not $Remove -and @($requireList).Count -gt 0)
    {
        throw '-SkipPrecheck 不执行预检，不能与 -Require 同用；依赖文件请在下发前自行确认。'
    }

    $templateMap = @{}
    if ($Template)
    {
        $templateMap['forced'] = (Resolve-Path -LiteralPath $Template -ErrorAction Stop).ProviderPath
    }
    elseif ($TemplateDirectory)
    {
        $dir = (Resolve-Path -LiteralPath $TemplateDirectory -ErrorAction Stop).ProviderPath
        $cst = Join-Path $dir 'cron.cst'
        $utc = Join-Path $dir 'cron.utc'
        foreach ($p in @($cst, $utc))
        {
            if (-not (Test-Path -LiteralPath $p))
            {
                throw "模板目录缺少 $(Split-Path -Leaf $p): $dir"
            }
        }
        $templateMap['cst'] = $cst
        $templateMap['utc'] = $utc
    }

    $serverInputs = @()
    if ($Server)
    {
        $serverInputs = @($Server)
    }
    else
    {
        $serverInputs = @(Get-ServerList -Path $ServerConfig -Skip $Skip | Where-Object { $_.ip })
    }
    if ($serverInputs.Count -eq 0)
    {
        throw '没有可用的目标机；请用 -Server 指定，或检查 Get-ServerList 的配置。'
    }
    $connections = @()
    foreach ($serverItem in $serverInputs)
    {
        $connections += Get-WpServerConnectionInfo -Server $serverItem -ServerConfig $ServerConfig
    }

    $statMode = $Mode.TrimStart('0')
    if ($statMode -eq '')
    {
        $statMode = '0'
    }
    $expectedMode = "$statMode $Owner $Group"

    # 把模板转成 LF 并算哈希；同一模板只处理一次
    $prepare = {
        param($TemplatePath)
        $temp = Join-Path ([System.IO.Path]::GetTempPath()) ("cron-deploy-" + [guid]::NewGuid().ToString('N') + '.cron')
        ConvertTo-LinuxTextFile -Path $TemplatePath -Destination $temp
        $hash = (Get-FileHash -LiteralPath $temp -Algorithm SHA256).Hash.ToLower()
        [pscustomobject]@{
            Path = $TemplatePath
            Temp = $temp
            Hash = $hash
        }
    }

    # 远端按行读取的名单走 base64，避免空参数与引号问题；空名单用 '-' 占位
    $encodeLines = {
        param($Lines)
        $list = @($Lines | Where-Object { $_ })
        if ($list.Count -eq 0)
        {
            return '-'
        }
        $text = ($list -join "`n") + "`n"
        return [Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($text))
    }

    $runRemote = {
        param($Target, $ScriptText, $SshPortArgs)
        # 5.1 在 Stop 下会把 ssh 的 stderr 变成终止错误，这里固定为 Continue，失败看退出码
        $ErrorActionPreference = 'Continue'
        $sshPortArgs = @($SshPortArgs)
        $text = ($ScriptText -replace "`r`n", "`n") -replace "`r", ''
        $output = & ssh -nT @sshPortArgs -o BatchMode=yes -o ConnectTimeout=10 $Target $text 2>&1
        [pscustomobject]@{
            Code   = $LASTEXITCODE
            Output = @($output | ForEach-Object { "$_" })
        }
    }

    $timezoneScript = @'
set -u
tz=
if command -v timedatectl >/dev/null 2>&1; then
  tz=$(timedatectl show -p Timezone --value 2>/dev/null || true)
fi
if [ -z $tz ] && [ -r /etc/timezone ]; then
  tz=$(cat /etc/timezone 2>/dev/null || true)
fi
if [ -z $tz ] && [ -L /etc/localtime ]; then
  tz=$(readlink -f /etc/localtime 2>/dev/null | sed 's#.*/zoneinfo/##')
fi
echo TZ=$tz
'@

    # 只在远端用单引号与 POSIX 语法：Windows PowerShell 5.1 传参时会吃掉双引号
    $precheckScript = @'
set -eu
target=__TARGET__
requires_b64=__REQUIRES__
target_dir=__PARENT__

[ $(id -u) -eq 0 ] || { echo 需要 root 权限 >&2; exit 1; }
[ -d $target_dir ] || { echo 目标目录不存在: $target_dir >&2; exit 1; }
for c in install mktemp sha256sum stat base64; do
  command -v $c >/dev/null 2>&1 || { echo 缺少命令: $c >&2; exit 1; }
done

if [ $requires_b64 != - ]; then
  rl=$(mktemp)
  printf '%s' $requires_b64 | base64 -d > $rl
  while IFS= read -r f; do
    if [ -z $f ]; then continue; fi
    [ -f $f ] || { rm -f $rl; echo 缺少文件: $f >&2; exit 1; }
  done < $rl
  rm -f $rl
fi

cron_ok=0
if command -v systemctl >/dev/null 2>&1; then
  if systemctl is-active --quiet cron 2>/dev/null || systemctl is-active --quiet crond 2>/dev/null || systemctl is-active --quiet cronie 2>/dev/null; then
    cron_ok=1
  fi
fi
if [ $cron_ok -eq 0 ] && (pgrep -x cron >/dev/null 2>&1 || pgrep -x crond >/dev/null 2>&1 || pgrep -x cronie >/dev/null 2>&1); then
  cron_ok=1
fi
if [ $cron_ok -eq 0 ]; then
  echo cron 服务未运行，请先启动 cron、crond 或 cronie >&2
  exit 1
fi

if [ -f $target ]; then
  hash=$(sha256sum $target | awk '{print $1}')
  mode=$(stat -c '%a %U %G' $target)
  echo STATE=PRESENT HASH=$hash MODE=$mode
else
  echo STATE=MISSING
fi
'@

    $statusScript = @'
if [ -f __TARGET__ ]; then
  sha256sum __TARGET__
  stat -c '%a %U %G' __TARGET__
else
  echo MISSING
fi
'@

    $removeScript = @'
set -eu
target=__TARGET__
backup_dir=__BACKUP__
name=__LEAF__

[ $(id -u) -eq 0 ] || { echo 需要 root 权限 >&2; exit 1; }

if [ -f $target ]; then
  mkdir -p $backup_dir
  cp -p $target $backup_dir/$name.removed.$(date +%Y%m%d-%H%M%S)
  rm -f $target
  echo REMOVED
else
  echo MISSING
fi
'@

    $records = @()
    $prepared = @{}
    $pushGroups = @{}
    $temps = @()
    $total = $connections.Count
    $index = 0
    $clock = [System.Diagnostics.Stopwatch]::StartNew()

    # 只读远端脚本的并发执行器：每台一个作业，作业内按顺序执行该台的脚本（时区探测在前）
    # 作业方式与 Push-FileToServers 一致：优先 ThreadJob，缺装时退回进程级后台作业
    $probeWork = {
        param($Item)
        $ErrorActionPreference = 'Continue'
        $all = @()
        $code = 0
        $sshPortArgs = @($Item.SshPortArgs)
        foreach ($s in $Item.Scripts)
        {
            # 远端登录 shell 不把 CR 当空白，脚本必须以 LF 下发
            $text = ($s -replace "`r`n", "`n") -replace "`r", ''
            $out = & ssh -nT @sshPortArgs -o BatchMode=yes -o ConnectTimeout=10 $Item.Target $text 2>&1
            $code = $LASTEXITCODE
            $all += @($out | ForEach-Object { "$_" })
            if ($code -ne 0)
            {
                break
            }
        }
        [pscustomobject]@{
            Index  = $Item.Index
            Code   = $code
            Output = $all
        }
    }

    $runRemoteMany = {
        param($Items)
        $results = @()
        $count = @($Items).Count
        $throttle = [Math]::Max(1, [Math]::Min($ThrottleLimit, $count))
        $createdJobs = @()
        try
        {
            if ($throttle -le 1)
            {
                foreach ($item in $Items)
                {
                    $results += & $probeWork $item
                }
                return @($results)
            }

            $threadJob = Get-Command -Name Start-ThreadJob -ErrorAction SilentlyContinue
            if (-not $threadJob)
            {
                Write-Verbose '未检测到 ThreadJob 模块，改用后台作业（独立进程）执行只读阶段；安装 ThreadJob 可减少启动开销。'
            }
            $workText = $probeWork.ToString()
            $running = @()
            $entries = @{}
            $next = 0
            while ($next -lt $count -or $running.Count -gt 0)
            {
                while ($next -lt $count -and $running.Count -lt $throttle)
                {
                    $item = @($Items)[$next]
                    $next++
                    $scriptBlock = [scriptblock]::Create($workText)
                    if ($threadJob)
                    {
                        $job = Start-ThreadJob -ScriptBlock $scriptBlock -ArgumentList $item
                    }
                    else
                    {
                        $job = Start-Job -ScriptBlock $scriptBlock -ArgumentList $item
                    }
                    $createdJobs += $job
                    $entries[$job.Id] = $item
                    $running += $job
                }

                $completed = @($running | Wait-Job -Any)
                foreach ($job in $completed)
                {
                    if ($job.State -eq 'Running' -or $job.State -eq 'NotStarted')
                    {
                        continue
                    }

                    $item = $entries[$job.Id]
                    $received = @(Receive-Job -Job $job -ErrorAction SilentlyContinue)
                    $payload = $received | Where-Object { $_ -is [pscustomobject] -and $_.PSObject.Properties['Code'] } | Select-Object -Last 1
                    if ($payload)
                    {
                        $results += [pscustomobject]@{
                            Index  = $item.Index
                            Code   = $payload.Code
                            Output = @($payload.Output)
                        }
                    }
                    else
                    {
                        $reason = $job.ChildJobs[0].JobStateInfo.Reason
                        $message = if ($reason) { $reason.Message } else { ($received | Out-String).Trim() }
                        $results += [pscustomobject]@{
                            Index  = $item.Index
                            Code   = 255
                            Output = @("作业异常: $message")
                        }
                    }
                    $entries.Remove($job.Id)
                    Remove-Job -Job $job -Force -ErrorAction SilentlyContinue
                    $running = @($running | Where-Object { $_.Id -ne $job.Id })
                }
            }
            return @($results | Sort-Object -Property Index)
        }
        finally
        {
            foreach ($job in $createdJobs)
            {
                Remove-Job -Job $job -Force -ErrorAction SilentlyContinue
            }
        }
    }

    try
    {
        # 第一阶段：本地准备，逐台登记记录并生成该台要执行的远端脚本（此阶段不连接）
        $plan = @()
        foreach ($item in $connections)
        {
            $target = $item.Target
            $index++

            $record = [pscustomobject]@{
                Index    = $index
                Server   = $target
                Status   = 'Pending'
                Mode     = ''
                Timezone = ''
                Template = ''
                Message  = ''
            }
            $records += $record

            if (-not $PSCmdlet.ShouldProcess("$target`:$RemotePath", '部署 cron 文件'))
            {
                $record.Status = 'WhatIf'
                $record.Message = '未连接目标机'
                Write-Host ("[{0}] [{1}/{2}] {3} WhatIf 未连接目标机" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $index, $total, $target) -ForegroundColor DarkGray
                continue
            }

            if ($Remove)
            {
                # 删除是破坏性操作，保持逐台执行
                $scriptText = $removeScript.Replace('__TARGET__', $RemotePath).Replace('__BACKUP__', $BackupDirectory).Replace('__LEAF__', $leaf)
                $remote = & $runRemote $target $scriptText $item.SshPortArgs
                if ($remote.Code -ne 0)
                {
                    $record.Status = 'Failed'
                    $record.Message = (@($remote.Output) -join ' ').Trim()
                }
                elseif (@($remote.Output | Where-Object { $_ -eq 'REMOVED' }).Count -gt 0)
                {
                    $record.Status = 'Removed'
                    $record.Message = '已备份并删除'
                }
                else
                {
                    $record.Status = 'Skipped'
                    $record.Message = '目标文件不存在'
                }
                Write-Host ("[{0}] [{1}/{2}] {3} {4} {5}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $index, $total, $target, $record.Status, $record.Message)
                continue
            }

            # 只读阶段：需要时先探测时区，再做状态校验或预检；-SkipPrecheck 时只剩时区探测
            $scripts = @()
            if (-not $Template)
            {
                $scripts += $timezoneScript
            }
            $kind = 'push'
            if ($Check)
            {
                $kind = 'check'
                $scripts += $statusScript.Replace('__TARGET__', $RemotePath)
            }
            elseif (-not $SkipPrecheck)
            {
                $kind = 'precheck'
                $scriptText = $precheckScript.Replace('__TARGET__', $RemotePath)
                $scriptText = $scriptText.Replace('__PARENT__', $parent)
                $scriptText = $scriptText.Replace('__REQUIRES__', (& $encodeLines $requireList))
                $scripts += $scriptText
            }

            $plan += [pscustomobject]@{
                Index       = $index
                Target      = $target
                SshPortArgs = $item.SshPortArgs
                Record      = $record
                Kind        = $kind
                Scripts     = $scripts
            }
        }

        # 第二阶段：并发执行只读脚本（每台一个作业，作业内按顺序执行该台的时区探测与状态/预检）
        $remoteByIndex = @{}
        $probes = @($plan | Where-Object { $_.Scripts.Count -gt 0 })
        if ($probes.Count -gt 0)
        {
            $probeLabel = if ($Check) { '校验' } elseif ($SkipPrecheck) { '时区探测' } else { '预检' }
            $probeThrottle = [Math]::Max(1, [Math]::Min($ThrottleLimit, $probes.Count))
            $probeMode = if ($probeThrottle -gt 1) { "并发 $probeThrottle" } else { '顺序执行' }
            Write-Host ("[{0}] {1} {2} 台（{3}）" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $probeLabel, $probes.Count, $probeMode)
            foreach ($probe in (& $runRemoteMany $probes))
            {
                $remoteByIndex[$probe.Index] = $probe
            }
        }

        # 第三阶段：按清单顺序应用结果，选模板并登记待推送目标
        foreach ($step in $plan)
        {
            $record = $step.Record
            $target = $step.Target
            $remote = $remoteByIndex[$step.Index]
            $remoteOutput = @()
            $remoteCode = 0
            if ($remote)
            {
                $remoteOutput = @($remote.Output)
                $remoteCode = $remote.Code
            }
            # 时区探测行不参与状态解析与错误信息
            $cleanOutput = @($remoteOutput | Where-Object { $_.Trim() -and $_ -notmatch '^TZ=' })

            $key = 'forced'
            if (-not $Template)
            {
                $tzLine = @($remoteOutput | Where-Object { $_ -match '^TZ=' } | Select-Object -Last 1)
                if ($remoteCode -ne 0 -or $tzLine.Count -eq 0)
                {
                    $record.Status = 'Failed'
                    $record.Message = '无法获取系统时区'
                    continue
                }
                $tz = "$($tzLine[0])".Substring(3).Trim()
                $record.Timezone = $tz
                $key = ''
                if ($tz -match '^(Asia/Shanghai|Asia/Chongqing|Asia/Harbin|PRC)$')
                {
                    $key = 'cst'
                }
                elseif ($tz -match '^(UTC|Etc/UTC|Etc/GMT|Etc/GMT\+0|Etc/GMT-0|GMT|UCT|Zulu)$')
                {
                    $key = 'utc'
                }
                if (-not $key)
                {
                    $record.Status = 'Failed'
                    $record.Message = "不支持的时区 $tz，请用 -Template 指定模板"
                    continue
                }
            }

            $templatePath = $templateMap[$key]
            if (-not $prepared.ContainsKey($templatePath))
            {
                $prepared[$templatePath] = & $prepare $templatePath
                $temps += $prepared[$templatePath].Temp
            }
            $tpl = $prepared[$templatePath]
            $record.Template = Split-Path -Leaf $templatePath

            if ($step.Kind -eq 'check')
            {
                if ($remoteCode -ne 0)
                {
                    $record.Status = 'Failed'
                    $record.Message = ($cleanOutput -join ' ').Trim()
                }
                elseif ($cleanOutput.Count -eq 1 -and $cleanOutput[0].Trim() -eq 'MISSING')
                {
                    $record.Status = 'Failed'
                    $record.Message = '目标文件不存在'
                }
                elseif ($cleanOutput.Count -ge 2)
                {
                    $remoteHash = ($cleanOutput[0].Trim() -split '\s+')[0]
                    $remoteMode = $cleanOutput[$cleanOutput.Count - 1].Trim()
                    $record.Mode = $remoteMode
                    if ($remoteHash -ne $tpl.Hash)
                    {
                        $record.Status = 'Failed'
                        $record.Message = '内容与模板不一致'
                    }
                    elseif ($remoteMode -ne $expectedMode)
                    {
                        $record.Status = 'Failed'
                        $record.Message = "权限或属主不符合要求: $remoteMode"
                    }
                    else
                    {
                        $record.Status = 'Checked'
                        $record.Message = '内容与权限一致'
                    }
                }
                else
                {
                    $record.Status = 'Failed'
                    $record.Message = '未取得目标文件状态: ' + ($cleanOutput -join ' ').Trim()
                }
                Write-Host ("[{0}] [{1}/{2}] {3} {4} {5}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $step.Index, $total, $target, $record.Status, $record.Message)
                continue
            }

            if ($step.Kind -eq 'precheck')
            {
                if ($remoteCode -ne 0)
                {
                    $record.Status = 'Failed'
                    $record.Message = ($cleanOutput -join ' ').Trim()
                    continue
                }

                $stateLine = @($cleanOutput | Where-Object { $_ -match '^STATE=' } | Select-Object -Last 1)
                if ($stateLine.Count -eq 0)
                {
                    $record.Status = 'Failed'
                    $record.Message = '未取得目标文件状态: ' + ($cleanOutput -join ' ').Trim()
                    continue
                }

                $stateText = "$($stateLine[0])"
                if ($stateText -match '^STATE=PRESENT HASH=(\S+) MODE=(.+)$')
                {
                    $remoteHash = $Matches[1]
                    $remoteMode = $Matches[2].Trim()
                    $record.Mode = $remoteMode
                    if ($remoteHash -eq $tpl.Hash -and $remoteMode -eq $expectedMode)
                    {
                        $record.Status = 'Skipped'
                        $record.Message = '内容与权限已一致'
                        Write-Host ("[{0}] [{1}/{2}] {3} Skipped 内容与权限已一致" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $step.Index, $total, $target) -ForegroundColor DarkGray
                        continue
                    }
                }
            }

            $record.Message = '待推送'
            if (-not $pushGroups.ContainsKey($templatePath))
            {
                $pushGroups[$templatePath] = @()
            }
            $pushGroups[$templatePath] += $target
        }

        foreach ($templatePath in @($pushGroups.Keys))
        {
            $targets = @($pushGroups[$templatePath])
            $tpl = $prepared[$templatePath]
            $pushed = @(Push-FileToServers -Path $tpl.Temp -RemotePath $RemotePath -Server $targets -ServerConfig $ServerConfig -Linuxify -Mode $Mode -Owner $Owner -Group $Group -Backup -BackupDirectory $BackupDirectory -ThrottleLimit $ThrottleLimit)
            foreach ($pushResult in $pushed)
            {
                $record = $records | Where-Object { $_.Server -eq $pushResult.Server } | Select-Object -First 1
                if (-not $record)
                {
                    continue
                }
                switch ($pushResult.Status)
                {
                    'Updated' {
                        $record.Status = 'Deployed'
                        $record.Message = '已写入并校验通过'
                    }
                    'Skipped' {
                        $record.Status = 'Skipped'
                        $record.Message = '内容与权限已一致'
                    }
                    default {
                        $record.Status = 'Failed'
                        $record.Message = $pushResult.Message
                    }
                }
                $record.Mode = $pushResult.Mode
            }
        }
    }
    finally
    {
        foreach ($tempFile in $temps)
        {
            if ($tempFile -and (Test-Path -LiteralPath $tempFile))
            {
                Remove-Item -LiteralPath $tempFile -Force -ErrorAction SilentlyContinue
            }
        }
        $clock.Stop()
    }

    $deployed = @($records | Where-Object { $_.Status -eq 'Deployed' }).Count
    $skipped = @($records | Where-Object { $_.Status -eq 'Skipped' }).Count
    $failed = @($records | Where-Object { $_.Status -eq 'Failed' })

    Write-Host ("[{0}] 完成：共 {1} 台，部署 {2}，跳过 {3}，失败 {4}，用时 {5:N1} 秒" -f `
            (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $records.Count, $deployed, $skipped, $failed.Count, $clock.Elapsed.TotalSeconds)
    foreach ($item in $failed)
    {
        Write-Warning "$($item.Server) 失败：$($item.Message)"
    }
    if ($failed.Count -gt 0 -and $FailOnError)
    {
        throw "共 $($records.Count) 台，失败 $($failed.Count) 台。"
    }
    return $records
}
