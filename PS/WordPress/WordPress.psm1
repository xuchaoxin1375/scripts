
. (Join-Path $PSScriptRoot '../Shared/WpPythonCli.ps1')

function Remove-WpSitesLocal
{
    <#
    .SYNOPSIS
    批量删除本地 WordPress 站点（Python 阶段实现的 PowerShell 薄包装）。
    .DESCRIPTION
    实际清理由 Python 入口 wp_site_local.py clean 执行：删除站点目录、同名数据库、
    清理指向不存在目录的 nginx vhost 与 hosts 记录。默认按 ShouldProcess 确认后
    传入 --execute；-WhatIf 只预览清理计划。
    .PARAMETER Table
    建站主表路径，必须显式传入；支持统一建站主表 CSV/TSV（默认英文表头并兼容中文别名）。
    .PARAMETER TableConfig
    表头与域名商别名配置 JSON（columns/registrars）；显式指定时文件必须存在；省略时使用部署默认参数 paths.table_config，再回退 deploy_configs/site_table.json（存在才加载）。
    .PARAMETER SitesDir
    本地站点总目录；省略时使用 Python 配置或环境变量 MY_WP_SITES_DIR。
    .PARAMETER NginxVhostsDir
    nginx vhosts 目录；省略时使用 Python 配置或环境变量 nginx_vhosts_dir。
    .PARAMETER Force
    跳过交互确认（等价于不再按 High 影响级别询问）。
    .PARAMETER ResultCsv
    可选结果 CSV 输出路径。
    .PARAMETER LogFile
    可选日志文件路径。
    #>
    [CmdletBinding(SupportsShouldProcess = $true, ConfirmImpact = 'High')]
    param(
        $Table = "",
        $TableConfig = "",
        $SitesDir = "",
        $NginxVhostsDir = "",
        [switch]$Force,
        $ResultCsv = "",
        $LogFile = ""
    )
    if ([string]::IsNullOrWhiteSpace($Table))
    {
        throw '请通过 -Table 显式指定建站主表路径。'
    }
    $execute = -not $WhatIfPreference
    if ($execute)
    {
        if ($Force -and -not $PSBoundParameters.ContainsKey('Confirm'))
        {
            $ConfirmPreference = 'None'
        }
        if (-not $PSCmdlet.ShouldProcess($Table, '清理本地站点目录、同名数据库、nginx vhost 与 hosts 记录'))
        {
            return
        }
    }
    $arguments = @('clean', '--table', [string]$Table)
    if ($PSBoundParameters.ContainsKey('TableConfig') -and $TableConfig)
    {
        $arguments += @('--table-config', [string]$TableConfig)
    }
    if ($PSBoundParameters.ContainsKey('SitesDir') -and $SitesDir)
    {
        $arguments += @('--sites-dir', [string]$SitesDir)
    }
    if ($PSBoundParameters.ContainsKey('NginxVhostsDir') -and $NginxVhostsDir)
    {
        $arguments += @('--nginx-vhosts-dir', [string]$NginxVhostsDir)
    }
    if ($execute)
    {
        $arguments += '--execute'
    }
    if ($PSBoundParameters.ContainsKey('ResultCsv') -and $ResultCsv)
    {
        $arguments += @('--result-csv', [string]$ResultCsv)
    }
    if ($PSBoundParameters.ContainsKey('LogFile') -and $LogFile)
    {
        $arguments += @('--log-file', [string]$LogFile)
    }
    if ($VerbosePreference -eq 'Continue')
    {
        $arguments += '--verbose'
    }
    $code = Invoke-WpPythonCli -Script 'wp_site_local.py' -Arguments $arguments
    if ($code -ne 0)
    {
        Write-Error "本地清理失败（退出码 $code）。" -ErrorAction Continue
        return $false
    }
    return $true
}

function Get-WpSitePacks
{
    <#
    .SYNOPSIS
    导出 WordPress 站点数据库并打包站点目录（Python 阶段实现的 PowerShell 薄包装）。
    .DESCRIPTION
    实际打包由 Python 入口 wp_site_local.py package 执行：导出数据库（默认要求
    导出文件不小于 1MB，可用 -Permissive 跳过）、按模式压缩站点目录与 SQL 文件。
    支持管道传入多个站点目录。
    .PARAMETER SiteDirecotry
    站点根目录；目录名默认作为域名与数据库名。
    .PARAMETER Domain
    可选：打包前将站点目录重命名为该域名（仅单站点使用）。
    .PARAMETER DatabaseName
    数据库名；省略时使用域名。
    .PARAMETER DatabaseKey
    MySQL 密码；省略时使用环境变量 MySqlKey_LOCAL / DF_MysqlKey。
    .PARAMETER OutputDir
    输出目录；省略时使用 Python 配置或桌面。
    .PARAMETER ArchiveMode
    压缩模式：zip、7z、tar、lz4、zstd；省略时使用配置或 zstd。
    .PARAMETER CompressionLevel
    zstd 压缩级别 1-22；省略时使用配置或 3。
    .PARAMETER Threads
    压缩线程数；省略时使用配置或 16。
    .PARAMETER Permissive
    跳过导出 SQL 小于 1MB 的异常检查。
    .PARAMETER ResultCsv
    可选结果 CSV 输出路径（包装内部默认使用临时结果文件）。
    .PARAMETER LogFile
    可选日志文件路径。
    #>
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true, ValueFromPipeline = $true)]
        [Alias('Directory')]
        $SiteDirecotry,
        $Domain = "",
        $DatabaseName = "",
        $DatabaseKey = "",
        $OutputDir = "",
        [ValidateSet('zip', '7z', 'tar', 'lz4', 'zstd')]
        [Alias('Mode')]
        $ArchiveMode = "",
        $CompressionLevel = $null,
        $Threads = $null,
        [Switch]$Permissive,
        $ResultCsv = "",
        $LogFile = ""
    )
    process
    {
        $envOverrides = @{}
        $tempResult = $false
        $resultPath = $ResultCsv
        if ([string]::IsNullOrWhiteSpace($resultPath))
        {
            $resultPath = Join-Path ([System.IO.Path]::GetTempPath()) ('wp-site-pack-' + [Guid]::NewGuid().ToString('N') + '.csv')
            $tempResult = $true
        }
        try
        {
            $arguments = @('package', '--site-dir', [string]$SiteDirecotry)
            if ($PSBoundParameters.ContainsKey('Domain') -and $Domain)
            {
                $arguments += @('--domain', [string]$Domain)
            }
            if ($PSBoundParameters.ContainsKey('DatabaseName') -and $DatabaseName)
            {
                $arguments += @('--database-name', [string]$DatabaseName)
            }
            if ($PSBoundParameters.ContainsKey('DatabaseKey'))
            {
                $envOverrides['MySqlKey_LOCAL'] = [string]$DatabaseKey
            }
            if ($PSBoundParameters.ContainsKey('OutputDir') -and $OutputDir)
            {
                $arguments += @('--output-dir', [string]$OutputDir)
            }
            if ($PSBoundParameters.ContainsKey('ArchiveMode') -and $ArchiveMode)
            {
                $arguments += @('--mode', [string]$ArchiveMode)
            }
            if ($PSBoundParameters.ContainsKey('CompressionLevel') -and $null -ne $CompressionLevel)
            {
                $arguments += @('--compression-level', [string]$CompressionLevel)
            }
            if ($PSBoundParameters.ContainsKey('Threads') -and $null -ne $Threads)
            {
                $arguments += @('--threads', [string]$Threads)
            }
            if ($Permissive)
            {
                $arguments += '--permissive'
            }
            if ($PSBoundParameters.ContainsKey('ResultCsv') -and $ResultCsv)
            {
                $arguments += @('--result-csv', [string]$ResultCsv)
            }
            if ($PSBoundParameters.ContainsKey('LogFile') -and $LogFile)
            {
                $arguments += @('--log-file', [string]$LogFile)
            }
            if ($VerbosePreference -eq 'Continue')
            {
                $arguments += '--verbose'
            }
            $code = Invoke-WpPythonCli -Script 'wp_site_local.py' -Arguments $arguments -Environment $envOverrides
            if ($code -ne 0)
            {
                Write-Error "站点打包失败（退出码 $code）：$SiteDirecotry" -ErrorAction Continue
                return $false
            }
            if (Test-Path -LiteralPath $resultPath)
            {
                foreach ($row in @(Import-Csv -LiteralPath $resultPath -Encoding UTF8))
                {
                    foreach ($file in @($row.sql_archive, $row.site_archive))
                    {
                        if ($file -and (Test-Path -LiteralPath $file))
                        {
                            Get-Item -LiteralPath $file
                        }
                    }
                }
            }
        }
        finally
        {
            if ($tempResult -and (Test-Path -LiteralPath $resultPath))
            {
                Remove-Item -LiteralPath $resultPath -Force -ErrorAction SilentlyContinue
            }
        }
    }
}

function Get-MoreSites
{
    <# 
    .SYNOPSIS
    根据指定url(域名列表)生成友站外链的html代码片段和sitemap.xml 片段,并输出对应的文件

    #>
    [CmdletBinding()]
    param (
        [string]$InputFile = "urls.txt",
        [string]$HtmlOutputFile = "$desktop/more.html",
        # 考虑到分割,所以这里仅指定SitemapBaseName,index++作为后缀
        [string]$SitemapBaseName = "$desktop/sitemap_more",
        [int]$MaxUrlsPerSitemap = 50000
        # [string]$SitemapIndexFile = "sitemap_index.xml",
        # [string]$BaseUrlForSitemaps = "https://yourdomain.com" 
    )

    if (-not (Test-Path $InputFile))
    {
        Write-Error "❌ 输入文件 '$InputFile' 不存在。"
        return
    }

    # 初始化内容
    $htmlContent = @()
    $sitemaps = @()
    $urlCount = 0
    $fileIndex = 1
    $currentXml = @()
    $domainSitemaps = @{}
    $simpleLinks = @()

    # XML 初始化
    $currentXml += '<?xml version="1.0" encoding="UTF-8"?>'
    $currentXml += '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'

    # 处理每个 URL
    Get-Content $InputFile | ForEach-Object {
        $url = $_.Trim()
        if ($url -match '^https?://([^/]+)')
        {
            $domain = $matches[1]
            $baseDomain = ($domain -split '\.')[-2..-1] -join '.'  # 提取主域

            # 构建 sitemap 链接
            $sitemapLink = "https://www.$baseDomain/sitemap_index.xml" 

            # 记录每个域名的sitemap
            if (-not $domainSitemaps.ContainsKey($baseDomain))
            {
                $domainSitemaps[$baseDomain] = $sitemapLink
            }

            # 简单链接列表
            $simpleLinks += "    <li><a href=`"$url`" target=`"_blank`" rel=`"noopener`">$url</a></li>"

            # XML 输出
            $currentXml += "    <url>"
            $currentXml += "        <loc>$sitemapLink</loc>"
            $currentXml += "        <changefreq>daily</changefreq>"
            $currentXml += "        <priority>1.0</priority>"
            $currentXml += "        <lastmod>$(Get-Date -Format yyyy-MM-dd)</lastmod>"
            $currentXml += "    </url>"

            $urlCount++
            if ($urlCount -ge $MaxUrlsPerSitemap)
            {
                $currentXml += '</urlset>'
                $xmlFileName = "$SitemapBaseName`_$fileIndex.xml"
                $currentXml | Out-File -FilePath $xmlFileName -Encoding utf8
                Write-Host "✅ 已生成 sitemap: $xmlFileName"
                $sitemaps += $xmlFileName

                # 重置
                $urlCount = 0
                $fileIndex++
                $currentXml = @()
                $currentXml += '<?xml version="1.0" encoding="UTF-8"?>'
                $currentXml += '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            }
        }
    }

    # 写入最后一个未满的 sitemap 文件
    if ($urlCount -gt 0)
    {
        $currentXml += '</urlset>'
        $xmlFileName = "$SitemapBaseName`_$fileIndex.xml"
        $currentXml | Out-File -FilePath $xmlFileName -Encoding utf8
        Write-Host "✅ 已生成 sitemap: $xmlFileName"
        $sitemaps += $xmlFileName
    }

    # 生成HTML内容 - 简单链接列表
    # $htmlContent += '<h2>网站列表</h2>'
    $htmlContent += '<ul>'
    $htmlContent += $simpleLinks
    $htmlContent += '</ul>'
    $htmlContent += "`n`n"
    # 生成HTML内容 - JSON-LD结构化数据
    # $htmlContent += '<h2>sitemap JSON-LD</h2>'
    $htmlContent += '<script type="application/ld+json">'
    $htmlContent += @"
{
  "@context": "https://schema.org",
  "@type": "WebSite",
  "url": "/",
  "potentialAction": {
    "@type": "SiteMap",
    "target": [
"@

    $first = $true
    foreach ($sitemap in $domainSitemaps.Values)
    {
        if (-not $first)
        {
            $htmlContent += ","
        }
        $htmlContent += "      `"$sitemap`""
        $first = $false
    }

    $htmlContent += @"
    ]
  }
}
"@
    $htmlContent += '</script>'

    # 生成HTML内容 - 站点地图链接部分
    $htmlContent += '<h2>XML maps</h2>'
    $htmlContent += '<div class="footer-sitemaps">'
    # $htmlContent += '  <h3>maps</h3>'
    $htmlContent += '  <ul>'
    
    foreach ($domain in $domainSitemaps.Keys)
    {
        $sitemapUrl = $domainSitemaps[$domain]
        $displayName = ($domain -split '\.')[0] -replace '-|_', ' '  # 美化显示名称
        $displayName = (Get-Culture).TextInfo.ToTitleCase($displayName.ToLower())
        $htmlContent += "    <li><a href=`"$sitemapUrl`">$displayName XML maps</a></li>"
    }
    
    $htmlContent += '  </ul>'
    $htmlContent += '</div>'

    # 写入 HTML 文件
    $htmlContent | Out-File -FilePath $HtmlOutputFile -Encoding utf8
    Write-Host "✅ 已生成 HTML 链接文件: $HtmlOutputFile"
}
function Confirm-WpEnvironment
{
    <#
    .SYNOPSIS
    检查本地 WordPress 建站所需环境（Python preflight 的 PowerShell 薄包装）。
    .DESCRIPTION
    调用 wp_site_local.py preflight 检查目录、模板与 SQL、nginx 模板与二进制、
    MySQL 连接；可用 -NoMysqlCheck 跳过 MySQL 连接检查。
    .PARAMETER Table
    可选建站主表路径；指定后由 Python preflight 同时预检主表字段与模板目录。
    .PARAMETER TableConfig
    表头与域名商别名配置 JSON（columns/registrars）；显式指定时文件必须存在；省略时使用部署默认参数 paths.table_config，再回退 deploy_configs/site_table.json（存在才加载）。
    .PARAMETER NoMysqlCheck
    跳过 MySQL 连接检查，仅检查目录、模板、二进制与主表。
    .PARAMETER LogFile
    可选日志文件路径。
    #>
    [CmdletBinding()]
    param(
        [string]$Table = "",
        [string]$TableConfig = "",
        [switch]$NoMysqlCheck,
        $LogFile = ""
    )
    $arguments = @('preflight')
    if ($PSBoundParameters.ContainsKey('Table') -and -not [string]::IsNullOrWhiteSpace($Table))
    {
        $arguments += @('--table', [string]$Table)
    }
    if ($PSBoundParameters.ContainsKey('TableConfig') -and -not [string]::IsNullOrWhiteSpace($TableConfig))
    {
        $arguments += @('--table-config', [string]$TableConfig)
    }
    if ($NoMysqlCheck)
    {
        $arguments += '--no-mysql-check'
    }
    if ($PSBoundParameters.ContainsKey('LogFile') -and $LogFile)
    {
        $arguments += @('--log-file', [string]$LogFile)
    }
    if ($VerbosePreference -eq 'Continue')
    {
        $arguments += '--verbose'
    }
    $code = Invoke-WpPythonCli -Script 'wp_site_local.py' -Arguments $arguments
    return ($code -eq 0)
}

function Get-XpCgiPort
{
    <# 
    .SYNOPSIS
    查询xp.cn_cgi监听的端口信息
    如果指定端口,则优先使用指定的端口查询相关进程(通常为9000以上的端口)

    .DESCRIPTION
    获取xp.cn_cgi进程端口,并返回包含端口属性的对象

    #>
    [cmdletbinding()]
    param (
        [alias('xpCgiProcess')]
        [parameter(ValueFromPipeline = $true, ValueFromPipelineByPropertyName = $true)]
        $Process,
        # 指定端口的优先级更高,如果希望以进程监听端口优先,则显示指定此参数为$null
        $ByPort = '900*'
    )
    # $p = Get-NetTCPConnection | Where-Object { $_ -like '*900*' };
    if($ByPort)
    {
        Write-Warning "ByPort is fast,but may not accurate!"
        $ports_info = Get-NetTCPConnection | Where-Object { $_.LocalPort -like $ByPort } # | Select-Object -First 1
        Write-Host "$($ports_info|Out-String)"
        Write-Host "反向校验相关进程尝试找出是否名为xp.cn_cgi"
        # $ports_info | ForEach-Object {
        foreach ($port_info in $ports_info)
        {
            $p = (Get-Process -Id $port_info.OwningProcess)
            if( $p.ProcessName -eq 'xp.cn_cgi' )
            {
                Write-Verbose "找到满足条件的进程:name=$($p.ProcessName),id=$($p.Id),port=$($port_info.LocalPort)"
                return $port_info
            }
            else
            {
                Write-Verbose "进程:name=$($p.ProcessName),id=$($p.Id),port=$($port_info.LocalPort) 不满足条件"
            }
        }

    }
    else
    {

        if($Process)
        {
            Write-Verbose "通过管道传入xp.cn_cgi进程对象" -Verbose
            $xpCgiProcess = $Process
        }
        else
        {
            Write-Verbose "检查xp.cn_cgi进程是否已经存在..."
            $xpCgiProcess = Get-Process *xp.cn_cgi* -ErrorAction SilentlyContinue
        }
        # $xpCgiProcess = Get-Process *xp.cn_cgi* -ErrorAction SilentlyContinue
        if($xpCgiProcess)
        {
            Write-Verbose "xp.cn_cgi进程已经存在!" -Verbose
            Write-Verbose "$($xpCgiProcess | Out-String)" -Verbose
            # 考虑到有的情况下会运行多个xp.cn_cgi进程,这里需要遍历进程
            $xpCgiProcess = @($xpCgiProcess)
            if($xpCgiProcess.Count -gt 1)
            {
                Write-Warning "检测到多个xp.cn_cgi进程,将找出第一个可用进程信息..." 
            }
            $i = 0
            $info = $null
            foreach ($Process in $xpCgiProcess)
            {
                Write-Verbose "进程[$i]信息: ID=$($Process.Id), Name=$($Process.ProcessName)" -Verbose
                $item = Get-NetTCPConnection | Where-Object { $_.OwningProcess -eq $Process.Id } | Select-Object LocalAddress, LocalPort, State, OwningProcess
                
                # if($i -eq 0) #部分进程无法查询到监听端口,第一个进程不够可靠,可能是空的
                if($item)
                {
                    $info = $item
                    Write-Host "查询到第一个监听端口的xp_cn.cgi进程信息:"
                    Write-Host $info
                    # 查询到第一个后跳出循环(节约时间)
                    break
                }
                
                $i += 1
            }
            # $info = Get-NetTCPConnection | Where-Object { $_.OwningProcess -eq $xpCgiProcess.Id } | Select-Object LocalAddress, LocalPort, State, OwningProcess #| Out-String
            # Write-Host "现有进程信息:`n $info"
        }
        else
        {
            Write-Error "xp.cn_cgi进程尚不存在"
        }
        if($info)
        {
            
            return $info
        }
        else
        {
            return $False
        }
    }

}

function Stop-phpCgi
{
    <# 
    .SYNOPSIS
    主要针对小皮工具箱中xp.cn_cgi进程重启切换端口监听端口时使用
    停止php_cgi进程,释放php_cgi占用的端口(通常为9000+端口)
    .DESCRIPTION
    如果仅仅强制重启xp.cn_cgi进程(切换监听端口),可能会因为先前的php_cgi进程监听别的端口而导致一些更改不会生效
    这里实现php_cgi进程清理,清理相关端口占用和干扰

    .NOTES
    # 查看php-cgi进程(注意和xp.cn_cgi进程不同)
     ps php-cgi

    NPM(K)    PM(M)      WS(M)     CPU(s)      Id  SI ProcessName
    ------    -----      -----     ------      --  -- -----------
        19    37.87     122.96       4.78   30636   1 php-cgi
        14     6.66      19.93       0.02   39592   1 php-cgi
    #>
    [cmdletbinding()]
    param()
    $phpCgiProcess = Get-Process php-cgi -ErrorAction SilentlyContinue
    if($phpCgiProcess)
    {
        Write-Verbose "正在停止php_cgi进程..."
        $res = $phpCgiProcess | Stop-Process -Force -Verbose -PassThru
        Write-Verbose "php_cgi进程已全部停止"
        return $res
    }
    else
    {
        Write-Verbose "php_cgi进程不存在"
    }
    Write-Warning "php-cgi进程清理后,相关服务会在需要的时候尝试重新请求创建php-cgi进程(比如刷新网页后触发),这个过程可能需要一些时间(通常很快),请重试并等待..."
    Write-Host "900*系列端口占用信息:"
    $status = netstat -ano | findstr :900*
    Write-Host $status
}
function Start-XpCgi
{
    <# 
    .SYNOPSIS
    启动xp.cn_cgi进程

    .DESCRIPTION
    启动xp.cn_cgi进程,并检查进程是否启动成功
    此过程会打印进程监听的端口信息和进程信息(如果启动成功,则返回进程对象)

    .PARAMETER XpCgiPath
    xp.cn_cgi进程路径,默认值为"$env:PHPSTUDY_HOME/COM/xp.cn_cgi.exe"

    .PARAMETER PhpPath
    php-cgi.exe路径,默认值为"$env:php_home\php-cgi.exe"
    .PARAMETER CgiPort
    xp.cn_cgi进程端口,默认值为9002,虽然可以指定端口并更改监听端口为指定端口
    但是这不总是推荐值,建议参考小皮配置文件xp.ini中的配置

    .PARAMETER CgiArgs
    xp.cn_cgi进程参数,默认值为"1+16"
    .NOTES
    系统可能有多个xp.cn_cgi进程,get-process 可能会查到多个进程(数组),使用返回结果时需要注意数据类型
    .EXAMPLE
    Start-XpCgi

    .EXAMPLE
    Start-XpCgi -XpCgiPath "D:\PHPSTUDY_HOME\COM\xp.cn_cgi.exe" 

    #>
    [CmdletBinding(SupportsShouldProcess = $true)]
    param (
        $XpCgiPath = "$env:PHPSTUDY_HOME/COM/xp.cn_cgi.exe",
        $phpCgiPath = "$env:php_home\php-cgi.exe",
        $CgiPort = 9002,
        $CgiArgs = "1+16",
        # 如果已经存在xp.cn_cgi进程,是否关闭后重新启动(发生更改的情况下通常要一并重启nginx使得更改生效)
        [switch]$Force
    )
    Write-Host "检查xp.cn_cgi进程是否已经存在..."
    $xpCgiProcess = Get-Process *xp.cn_cgi* -ErrorAction SilentlyContinue
    if($xpCgiProcess)
    {
        Write-Host "xp.cn_cgi进程已经存在"
        # $info = Get-NetTCPConnection | Where-Object { $_.OwningProcess -eq $xpCgiProcess.Id } | Select-Object LocalAddress, LocalPort, State, OwningProcess | Out-String
        $info = Get-XpCgiPort -ByPort 900*
        Write-Host "现有进程信息:`n $info"
        if($Force)
        {
            Write-Host "准备关闭已有的xp.cn_cgi进程..."
            $xpCgiProcess | Stop-Process -Force -Verbose
            Write-Host "准备重新启动xp.cn_cgi进程..."
            Write-Warning "注意: 重新启动xp.cn_cgi进程后,请根据情况(是否修改了nginx配置)考虑是否重启nginx,以便让vhost连接到新的CGI进程端口上!"
        }
        else
        {
            # 直接返回现有进程信息(可能是进程对象或进程数组)
            return $xpCgiProcess
        }
    }
    else
    {
        Write-Host "xp.cn_cgi进程尚不存在,准备启动..."
    }
    # 创建并启动xp.cn_cgi进程
    $cmd = "$XpCgiPath  $phpCgiPath $CgiPort $CgiArgs"
    Write-Host "启动xp.cn_cgi进程: $cmd"
    # $cmd | Invoke-Expression
    # 使用start-process启动进程(隐藏窗口)
    Start-Process -FilePath $XpCgiPath -ArgumentList "$phpCgiPath $CgiPort $CgiArgs" -NoNewWindow -Verbose
    Write-Host "CGI进程检查..."
    $info = Get-XpCgiPort -ByPort '900*'
    Write-Host "现有进程端口监听信息:`n $info"

    Write-Warning "清理php-cgi进程占用的端口..."
    Stop-phpCgi -Verbose

    return Get-Process *xp.cn_cgi*
}
function Deploy-WpSitesLocal
{
    <#
    .SYNOPSIS
    批量部署本地 WordPress 网站（Python 阶段实现的 PowerShell 薄包装）。
    .DESCRIPTION
    实际建站逻辑由 Python 入口 wp_site_local.py build 执行：复制模板、移除受限
    插件、修改 wp-config.php、重写 robots.txt Sitemap、写入 nginx.htaccess 与
    vhost、生成配套命令文件、导入模板 SQL 并更新站点地址/标题、写入 hosts。
    未显式指定的参数由 Python 配置、环境变量（PYS、MySqlKey_LOCAL、
    nginx_vhosts_dir、nginx_conf_dir、NGINX_HOME、CgiPort 等）与部署默认参数
    deploy_defaults.json 的 local 节解析；本包装只透传显式参数。
    .PARAMETER Table
    建站主表路径，必须显式传入；支持统一建站主表 CSV/TSV（默认英文表头并兼容中文别名）。网站标题空白时以
    域名作为标题；限制品类等级为 1 时移除 mallpay 与 xpaid_pay。
    .PARAMETER TableConfig
    表头与域名商别名配置 JSON（columns/registrars）；显式指定时文件必须存在；省略时使用部署默认参数 paths.table_config，再回退 deploy_configs/site_table.json（存在才加载）。
    .PARAMETER WpSitesTemplatesDir
    本地 WordPress 模板总目录；省略时使用配置/环境变量/默认 C:/sites/wp_sites。
    .PARAMETER MyWpSitesHomeDir
    本地站点根目录聚集目录；省略时使用配置/环境变量/默认桌面 my_wp_sites。
    .PARAMETER SqlFileDir
    模板 SQL 目录；省略时默认 <templates-dir>/base_sqls。
    .PARAMETER CgiPort
    php-cgi 监听端口；省略时读取 CgiPort 环境变量/配置。
    .PARAMETER DBKey
    MySQL 密码；省略时使用 MySqlKey_LOCAL/DF_MysqlKey 环境变量。
    .PARAMETER NginxVhostsDir
    nginx vhosts 目录；省略时读取 nginx_vhosts_dir/NGINX_HOME/配置。
    .PARAMETER NginxConfDir
    nginx 配置目录（用于写入 nginx.conf）；省略时读取 nginx_conf_dir/配置。
    .PARAMETER NginxVhostConfigTemplate
    可选 vhost 模板路径；省略时使用仓库 Config/nginx_vhost_template.conf 或配置。
    .PARAMETER NginxConfigTemplate
    可选 nginx 主配置模板路径；省略时使用仓库 Config/nginx_template.conf 或配置。
    .PARAMETER NginxHtaccessTemplate
    可选 nginx.htaccess 模板路径；省略时使用仓库 Config/nginx.htaccess 或配置。
    .PARAMETER SiteImageDirRelative
    站点图片目录相对路径；省略时默认 wp-content/uploads/<当年>。
    .PARAMETER CsvDir
    CSV 输出分配目录；省略时默认桌面 data_output。
    .PARAMETER Steps
    只执行指定步骤，逗号分隔；可选 copy、plugins、config、robots、web、scripts、db、hosts、reload。
    .PARAMETER SkipSteps
    跳过指定步骤，逗号分隔。
    .PARAMETER ScriptFormat
    配套命令文件格式：txt 或 none；默认 txt。
    .PARAMETER Force
    建站结束后强制重启 nginx（默认 reload）。
    .PARAMETER ResultCsv
    可选结果 CSV 输出路径。
    .PARAMETER LogFile
    可选日志文件路径。
    #>
    [cmdletbinding(SupportsShouldProcess = $true)]
    param (
        $Table = "",
        $TableConfig = "",
        $WpSitesTemplatesDir = "",
        $MyWpSitesHomeDir = "",
        $SqlFileDir = "",
        $CgiPort = $null,
        $TableStructure = "",
        $DBKey = "",
        $NginxVhostsDir = "",
        $NginxConfDir = "",
        $NginxVhostConfigTemplate = "",
        $NginxConfigTemplate = "",
        $NginxHtaccessTemplate = "",
        $SiteImageDirRelative = "",
        $CsvDir = "",
        [switch]$Force,
        $Steps = "",
        $SkipSteps = "",
        $ScriptFormat = "",
        $ResultCsv = "",
        $LogFile = ""
    )
    if ([string]::IsNullOrWhiteSpace($Table))
    {
        throw '请通过 -Table 显式指定建站主表路径（统一建站主表 CSV/TSV，默认英文表头并兼容中文别名）。'
    }
    $arguments = @('build', '--table', [string]$Table)
    $envOverrides = @{}
    $mapping = @{
        TableConfig            = '--table-config'
        WpSitesTemplatesDir    = '--templates-dir'
        MyWpSitesHomeDir       = '--sites-dir'
        SqlFileDir             = '--sql-dir'
        NginxVhostsDir         = '--nginx-vhosts-dir'
        NginxConfDir           = '--nginx-conf-dir'
        NginxVhostConfigTemplate = '--nginx-vhost-template'
        NginxConfigTemplate    = '--nginx-config-template'
        NginxHtaccessTemplate  = '--nginx-htaccess-template'
        SiteImageDirRelative   = '--site-image-relative'
        CsvDir                 = '--csv-dir'
        Steps                  = '--steps'
        SkipSteps              = '--skip-steps'
        ScriptFormat           = '--script-format'
        ResultCsv              = '--result-csv'
        LogFile                = '--log-file'
    }
    foreach ($name in $mapping.Keys)
    {
        if ($PSBoundParameters.ContainsKey($name))
        {
            $value = Get-Variable -Name $name -ValueOnly
            if ($null -ne $value -and ([string]$value) -ne '')
            {
                $arguments += @($mapping[$name], [string]$value)
            }
        }
    }
    if ($PSBoundParameters.ContainsKey('CgiPort') -and $null -ne $CgiPort -and ([string]$CgiPort) -ne '')
    {
        $arguments += @('--cgi-port', ([string]$CgiPort))
    }
    if ($PSBoundParameters.ContainsKey('DBKey'))
    {
        $envOverrides['MySqlKey_LOCAL'] = [string]$DBKey
    }
    if ($WhatIfPreference)
    {
        $arguments += '--dry-run'
    }
    if ($Force)
    {
        $arguments += '--force'
    }
    if ($VerbosePreference -eq 'Continue')
    {
        $arguments += '--verbose'
    }
    $code = Invoke-WpPythonCli -Script 'wp_site_local.py' -Arguments $arguments -Environment $envOverrides
    if ($code -eq 0)
    {
        return $true
    }
    Write-Error "本地建站失败（退出码 $code）。" -ErrorAction Continue
    return $false
}
