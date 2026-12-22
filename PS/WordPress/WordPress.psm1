
function Remove-WpSitesLocal
{
    <# 
    .SYNOPSIS
    批量删除本地Wordpress网站
    建议在建下一批网站之前执行这个清理操作!
    
    .DESCRIPTION
    读取 -Table 显式指定的统一中文建站主表中的网站域名,然后逐个执行以下操作
    - 删除网站根目录
    - 删除数据库
    - 删除nginx配置文件(调用Restart-Nginx也可以触发此动作)
    #>
    [CmdletBinding(SupportsShouldProcess = $true, ConfirmImpact = 'High')]
    param(
        $Table = "",
        $SitesDir = $my_wp_sites,
        $NginxVhostsDir = "$env:nginx_vhosts_dir",
        [switch]$Force
    )
    if ([string]::IsNullOrWhiteSpace($Table))
    {
        throw '请通过 -Table 显式指定建站主表路径。'
    }
    $domains = Get-DomainUserDictFromTableLite -Table $Table | Select-Object -ExpandProperty domain
    # Write-Host $domains
    $msg = $domains | Format-DoubleColumn | Out-String
    Write-Verbose $msg -Verbose
    if ($Force -and !$PSBoundParameters.ContainsKey('Confirm') )
    {
        $ConfirmPreference = "None"
    }
    Write-Warning "准备并行删除相关本地站点,配套配置和数据库(如果有已经下载到网站根目录的图片也会一并删除,如果要保留图片请移动图片目录到其他位置!!!)"

    Get-WpSitesLocalImagesCount
    
    Write-Warning "继续删除?" -WarningAction Inquire

    # 多线程删除网站根目录
    foreach ($domain in $domains)
    {
        $siteRoot = "$SitesDir/$domain"
        # 正式删除前,检查一下站点目录下是否存在大量图片或文件(可能是已经下载好图片了),提示用户是否进行备份后再删除(默认停止操作)
        # $imgDir = "$siteRoot/wp-content/uploads"
        # $imgCount = (Get-ChildItem $imgDir -Recurse -File | Measure-Object).Count
        # if ($imgCount -gt 1000)
        # {
        #     write-warning "站点目录下的uploads中存在大量($imgCount)个图片或文件,请确认是否进行备份后再删除" 
        #     if($PSCmdlet.ShouldProcess($imgDir, "删除网站目录及其相关配置"))
        #     {
        #         Write-Host "删除网站目录及其相关配置(start-threadjob)..." 
        #     }
        #     else
        #     {
        #         Write-Host "取消删除网站目录及其相关配置..."
        #         continue
        #     }
        # }else{
        #     Write-Host "网站图片目录不足1000张, 删除网站目录及其相关配置(start-job)..."
        # }

        Remove-Item -Path $siteRoot -Recurse -Force -ErrorAction SilentlyContinue
        Write-Host "Removed site root: $Path" 

    }

    # 尝试删除数据库及其相关配置
    Remove-MysqlIsolatedDB -SitesDir $SitesDir
    Approve-NginxValidVhostsConf -NginxVhostConfDir $NginxVhostsDir
    $domains | Remove-LineInFile -Path $hosts -Debug
    
}


function Get-WpSitePacks
{
    <# 
    .SYNOPSIS
    获取WordPress站点的打包文件以及对应的数据库sql文件
    .NOTES
    为了最方便地使用此脚本自动打包和导出WordPress站点，需要满足以下条件：
    1.站点根目录命名为域名,例如domain.com
    2.站点配套的数据库在创建取名的时候就要是和上述domain.com一致,
        以便于用脚本自动导出,速度很快,但要配置mysql.exe所在路径(mysql安装路径下的bin目录)到环境变量PATH中
    满足上述两点的情况下,脚本可以正确解析域名,然后根据域名自动导出对应的sql文件并压缩

    #>
    [cmdletbinding()]
    param(
        [parameter(Mandatory = $true, ValueFromPipeline = $true)]
        [Alias('Directory')]$SiteDirecotry,
        $Domain = "",
        $DatabaseName = "",
        $DatabaseKey = $env:MySqlKey_LOCAL,
        $OutputDir = "$home/Desktop",
        [ValidateSet('zip', '7z', 'tar', 'lz4', 'zstd')]
        [alias('Mode')]
        $ArchiveMode = 'zstd',
        $CompressionLevel = 3,
        $Threads = 16,
        #是否宽容处理导出的数据库大小(异常检查),默认情况下，数据库导出文件如果低于1MB,则会报错(数据库大概率异常,可能是系统数据库损坏或丢失)
        [Switch]$Permissive

    )

    if ($Domain)
    {
        $SiteParentdir = Split-Path $SiteDirecotry -Parent
        $SiteDirecotryOld = $SiteDirecotry
        $SiteDirecotry = Join-Path $SiteParentdir $Domain
        Write-Host $SiteDirecotryOld -ForegroundColor Cyan
        Write-Host $SiteDirecotry -ForegroundColor Cyan
        Move-Item $SiteDirecotryOld $SiteDirecotry -Force -Verbose
        Write-Debug "[+] SiteDirecotry: $SiteDirecotry"
    }
    # 尝试从站点根目录字符串解析站点域名
    # $Domain = $SiteDirecotry.Split("/")[-1]
    $Domain = Split-Path $SiteDirecotry -Leaf
    Write-Debug "[+] Domain: $Domain"
    # return 
    # 站点sql文件
    
    $SqlFile = "$OutputDir/${Domain}.sql"
    $SqlFileArchiveZip = "$SqlFile.zip"
    $SqlFileArchive7z = "$SqlFile.7z"
    $SqlFileArchiveTar = "$SqlFile.tar"
    $SqlFileArchiveLz4 = "$SqlFile.lz4"
    $SqlFileArchiveZstd = "$SqlFile.zst"
    # 站点根目录
    $SitePackArchiveZip = "$OutputDir/${Domain}.zip"
    $SitePackArchive7z = "$OutputDir/${Domain}.7z"
    $SitePackArchiveTar = "$OutputDir/${Domain}.tar"
    $SitePackArchiveLz4 = "$OutputDir/${Domain}.lz4"
    $SitePackArchiveZstd = "$OutputDir/${Domain}.zst"

    $SitePackArchive = ""
    $SqlFileArchive = ""
    Write-Debug "[+] Trying to export database file to $SqlFile"
    # 导出数据库文件并压缩
    if ($DatabaseName -eq "")
    {
        $DatabaseName = $Domain
        Write-Host "数据库名称未指定，使用默认值: $DatabaseName"
    }
    # 导出数据库sql文件🎈
    Export-MysqlFile -Server localhost -DatabaseName $DatabaseName -key $DatabaseKey -SqlFilePath $SqlFile -Verbose
    if(!$Permissive)
    {
        Write-Host "检查数据库大小是否异常"
        $SqlFileSize = Get-Item $SqlFile | Select-Object -ExpandProperty Length
        if ($SqlFileSize -lt 1MB)
        {
            Write-Host "数据库文件过小，请检查！确定没错,可以使用--permissive参数跳过此检查"
            return $False
        }
        
    }
    # Compress-Archive -Path $SqlFile -DestinationPath $SqlFileArchiveZip -Force
    # 打包站点目录


    if($ArchiveMode -eq '7z')
    {
        if(Test-CommandAvailability 7z)
        {
            $cmd1 = "7z a -t7z -mmt${Threads} $SqlFileArchive7z $SqlFile"
            $cmd2 = "7z a -t7z -mmt${Threads} $SitePackArchive7z $SiteDirecotry"
            $cmd1 | Invoke-Expression
            $cmd2 | Invoke-Expression
            
            $SitePackArchive = $SitePackArchive7z
            $SqlFileArchive = $SqlFileArchive7z
        }
    }
    elseif ($ArchiveMode -eq 'zip')
    {
        Write-Host "使用默认的zip打包方式"
        Compress-Archive -Path $SqlFile -DestinationPath $SqlFileArchiveZip -Force
        Compress-Archive -Path $SiteDirecotry -DestinationPath $SitePackArchiveZip -Force
        $SitePackArchive = $SitePackArchiveZip
        $SqlFileArchive = $SqlFileArchiveZip
    }
    elseif($ArchiveMode -eq 'tar')
    {
        if(Test-CommandAvailability 7z)
        {

            Write-Host "使用tar打包方式"
            7z a -ttar $SqlFileArchiveTar $SqlFile 
            7z a -ttar $SitePackArchiveTar $SiteDirecotry
            $SitePackArchive = $SitePackArchiveTar
            $SqlFileArchive = $SqlFileArchiveTar
        }
    }
    elseif($ArchiveMode -eq 'lz4')
    {
        Write-Host "使用lz4打包方式"
        Compress-Lz4Package -Path $SqlFile -OutputFile $SqlFileArchiveLz4 -Threads $Threads -NoTarExtension
        Compress-Lz4Package -Path $SiteDirecotry -OutputFile $SitePackArchiveLz4 -Threads $Threads -NoTarExtension
        $SitePackArchive = $SitePackArchiveLz4
        $SqlFileArchive = $SqlFileArchiveLz4
        Write-Debug $SitePackArchive -Debug
    }
    elseif($ArchiveMode -eq "zstd")
    {
        Write-Host "使用zstd打包方式"
        Compress-ZstdPackage -Path $SqlFile -OutputFile $SqlFileArchiveZstd -Threads $Threads -CompressionLevel $CompressionLevel -NoTarExtension
        Compress-ZstdPackage -Path $SiteDirecotry -OutputFile $SitePackArchiveZstd -Threads $Threads -CompressionLevel $CompressionLevel -NoTarExtension
        $SitePackArchive = $SitePackArchiveZstd
        $SqlFileArchive = $SqlFileArchiveZstd
        Write-Debug $SitePackArchive -Debug
    }
    else
    {
        Write-Error "不支持的打包方式: $ArchiveMode"
        return
    }
    # $SitePackArchive = Compress-Tar -Directory $SiteDirecotry 

    # 列出已经打包的文件
    Get-Item $SqlFileArchive  
    Get-Item $SitePackArchive
    # 移除数据库sql文件
    Remove-Item $SqlFile -Verbose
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
    检查部署本地wordpress所需要的环境
    .DESCRIPTION
    检查必要的环境变量是否配置,以及取值是否有效
    检查指定程序是否可以成功调用
    #>
    [cmdletbinding()]
    param (
        
    )
    Write-Verbose "检查wordpress本地建站部署所需的环境"
    #检查密钥类的环境变量是否配置
    if($env:MySqlKey_LOCAL)
    {
        Write-Host "MySqlKey_LOCAL: $env:MySqlKey_LOCAL"
    }
    else
    {
        Write-Host "请配置环境变量: MySqlKey_LOCAL" -ForegroundColor Red
    }
    $Dirs = @{
        pys                 = $env:PYS
        woo_df              = $env:WOO_DF
        locoy_spider_data   = $env:LOCOY_SPIDER_DATA
        phpstudy_extensions = $env:phpstudy_extensions
        nginx_conf_dir      = $env:nginx_conf_dir
    }
    
    # 检查上述变量(目录)是否存在,不存在则报错并退出
    foreach ($var in $Dirs.Keys)
    {
        Write-Debug "正在检测环境变量: $var"
        if (-not $Dirs[$var])
        {
            Write-Error "❌ 缺少必要环境变量:[ $var]"
            return $false
        }
        else 
        {
            if (-not (Test-Path $Dirs[$var]))
            {
                
                Write-Error "❌ 环境变量[ $var ]指定的目录不存在"
                return $false
            }
            else
            {
                Write-Verbose "环境变量[ $var ]指定的目录存在: $Dirs[$var]" -Verbose
            }
        }
    }
    # 检查多值环境变量
    $multiValueVars = @{
        # psmodulepath = $env:PsModulePath #能够运行此函数,此变量一定是配好了的,用不着此函数检查此环境变量
        pythonpath = $env:PYTHONPATH
    }
    Write-Debug "正在检测环境变量: $var`n============="
    foreach ($var in $multiValueVars.Keys)
    {
        Write-Debug "正在检测环境变量: $var`n***********"
        if (-not $multiValueVars[$var])
        {
            Write-Error "❌ 缺少必要环境变量:[ $var]"
            return $false
        }

    }
    
    # 检查基本命令行软件(mysql,nginx,php)是否存在且可以直接调用
    $cmds = @(
        'mysql',
        'nginx'
        # 'php'
    )
    $cmds | ForEach-Object {
        if(!(Test-CommandAvailability $_))
        {
            Write-Error "❌ 缺少[$_]命令行软件"
            return $false
        }
        else
        {
            Write-Host "✅ 检测到 $_ 命令行软件:$(Get-Command $_)"
        }

    }
    # 检查mysql及其密码是否搭配
    $res = mysql -uroot -p"$env:MySqlKey_LOCAL" -P 3306 -e "use mysql;show tables;"
    $res = ($res -join "`n")
    Write-Debug $res.ToString()
    if($LASTEXITCODE)
    {
        Write-Error "❌ MySql数据库密码错误"
        return $false
    }
    else
    {
        Write-Host "✅ MySql数据库密码正确"
    }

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
    批量部署本地Wordpress网站
    从已有的模板中拷贝网站根目录和数据到新的域名,包括数据库的导入和修改,并且配置对应站的nginx.htaccess文件和conf文件

    .PARAMETER Table
    建站主表路径，必须显式传入；仅支持统一中文表头 CSV/TSV，旧格式会被拒绝。
    网站标题空白时以域名作为标题；限制品类等级为 1 时移除 mallpay 与 xpaid_pay。

    .PARAMETER WpSitesTemplatesDir
    本地Wordpress网站[模板]目录,脚本将会从这个目录下面拷贝模板站目录到指定位置(MyWpSitesHomeDir),默认值为"$env:USERPROFILE/Desktop/wp_sites_templates"

    .PARAMETER MyWpSitesHomeDir
    本地各个Wordpress网站根目录聚集的目录,用来保存从WpSitesTemplatesDir拷贝的网站目录,这里保存的各个网站根目录,是之后装修的对象,默认值为"$env:USERPROFILE/Desktop/my_wp_sites"

    .PARAMETER DBKey
    mysql密码

    .PARAMETER NginxVhostsDir
    nginx配置文件目录

    .PARAMETER NginxVhostConfigTemplate
    nginx配置文件模板

    .PARAMETER SiteImageDirRelative
    网站图片目录相对路径

    .PARAMETER CsvDir
    csv数据输出目录,如果不存在,将会创建该目录

    .PARAMETER Confirm
    确认提示,默认值为$false

    #>
    [cmdletbinding(SupportsShouldProcess)]
    param (
        # 主要参数：必须显式指定的建站主表路径
        $Table = "",
        $WpSitesTemplatesDir = $wp_sites,
        $MyWpSitesHomeDir = "$Desktop/my_wp_sites",
        # 数据库文件(sql文件所在目录)
        $SqlFileDir = "$WpSitesTemplatesDir/base_sqls",
        # 可以配置环境变量来设置
        $CgiPort = "$env:CgiPort", 
        # 一般不需要更改的参数
        $TableStructure = "Domain,User,Template",
        $DBKey = $env:MySqlKey_LOCAL,
        $NginxVhostsDir = "$env:nginx_vhosts_dir", # 例如:C:\phpstudy_pro\Extensions\Nginx1.25.2\conf\vhosts
        $NginxConfDir = "$env:nginx_conf_dir",
        $NginxVhostConfigTemplate = "$scripts/Config/nginx_vhost_template.conf",
        $NginxConfigTemplate = "$scripts/Config/nginx_template.conf",
        $NginxHtaccessTemplate = "$scripts/Config/nginx.htaccess",
        # nginx.exe所在目录的完整路径(如果Path中的%nginx_home%没有被正确解析,可以指定完整路径)
        # $NginxHome="",
        $SiteImageDirRelative = "wp-content/uploads/$((Get-Date).Year)",
        $CsvDir = "$Desktop/data_output",
        # 部分行为强制(比如xp.cn_cgi已经存在时,是否强制重启,可以重置监听端口)
        [switch]$Force
    )
    if ([string]::IsNullOrWhiteSpace($Table))
    {
        throw '请通过 -Table 显式指定建站主表路径（统一中文表头 CSV/TSV）。'
    }
    if (-not (Test-Path -LiteralPath $Table))
    {
        throw "建站主表不存在：$Table"
    }
    Write-Debug $Table
    Write-Debug $WpSitesTemplatesDir
    Write-Debug $MyWpSitesHomeDir
    Write-Debug $DBKey
    # 表格解析与校验由 Python 适配层完成，不原地改写主表。
    # 检查关键目录
    if(!(Test-Path $WpSitesTemplatesDir))
    {
        Write-Error "Wordpress templates directory not found: $WpSitesTemplatesDir"
        return
    }

    if(!(Test-Path $NginxVhostsDir))
    {
        Write-Error "Nginx conf directory not found: $NginxVhostsDir"
        return 
    }
    New-Item -ItemType Directory -Path $MyWpSitesHomeDir -ErrorAction SilentlyContinue -Verbose
    # 覆盖小皮nginx配置文件(nginx.conf)
    if((Test-Path $NginxConfigTemplate) -and $NginxConfDir)
    {
        Copy-Item -Path $NginxConfigTemplate -Destination $NginxConfDir\nginx.conf -Verbose -Force
    }
    else
    {
        Write-Error "Nginx Path Environment Variable not found or invalid: [$NginxConfigTemplate] or [$NginxConfDir]"
        return $False
    }
    # 部署前检查或启动必要的服务(nginx,mysql,xp.cn_cgi)
    Start-XpNginx
    Start-Service MySQL* -Verbose -ErrorAction SilentlyContinue
    
    if($CgiPort)
    {
        # 确保xp.cn_cgi进程启动(如果已经存在nginx进程,则返回进程对象)
        $cgi = Start-XpCgi -CgiPort $CgiPort -Force:$Force 
        if(!$cgi)
        {
            Write-Error "xp.cn_cgi进程启动失败,请检查相关配置和日志"
            return $False
        }
        $cgiExist = Get-XpCgiPort -ByPort 900*
        $portExsit = $cgiExist.LocalPort
        if($portExsit -and ($portExsit -ne $CgiPort))
        {
            Write-Warning "指定的CgiPort端口[$CgiPort]和现有进程监听的端口[$portExsit]不一致,以指定值[$CgiPort]进行部署配置文件"
            Write-Host "如果和指定端口不一致,可以考虑追加-Force参数重新启动CGI服务,让其监听指定端口(如果端口未被占用的话)" 
        }
    }
    # 如果未指定CgiPort,则尝试自动获取CGI服务监听的端口(如果相关进程没有启动,则先启动进程)
    if(!$CgiPort)
    {
        Write-Warning "未指定CgiPort,也没有配置CgiPort环境变量,建议检查xp.ini中的端口指示(注意php版本对应,通常为9000系列端口),并配置环境变量"
        Get-Content $phpstudy_ini
        Write-Warning "现在尝试扫描现有xp_cgi进程监听的端口号..."
        $CgiPort = $Cgi | Get-XpCgiPort -ByPort 900* | Select-Object -ExpandProperty LocalPort
        Write-Host "CGI服务已启动,注意当前进程监听的端口: $CgiPort " -ForegroundColor Cyan
    }
 
    # 检查nginx/mysql服务是否正常运行
    $nginx_status = Get-Process nginx
    $mysqld_status = Get-Process mysqld
    if(!$nginx_status)
    {
        Write-Error "Nginx服务未正常启动" 
        return
    }
    if(!$mysqld_status)
    {
        Write-Error "Mysql服务未正常启动" 
        return
    }

    # $rows = Get-DomainUserDictFromTable -Table $table -Structure $TableStructure

    # 始终不提示确认，即使用户没指定 -Confirm:$false
    if (-not $PSBoundParameters.ContainsKey('Confirm'))
    {
        $ConfirmPreference = 'None'
    }

    # 解析批量表格中的各条待处理任务🎈
    $rows = Get-DomainUserDictFromTableLite -Table $Table
    # 利用write-output将结果输出到控制台,方便查看
    $rows | Format-Table | Out-Host
    Write-Warning "Please check the parameter table list above,especially the domain and template name!" -WarningAction Inquire
    # Pause
    $order = 1
    # 逐条数据解析出各个参数,并处理任务🎈
    foreach ($row in $rows)
    {
        $domain = $row.Domain
        $template = $row.Template
        $title = $row.Title
        $removeMall = $row.RemoveMall
        Write-Debug "Processing domain: [$domain], template: [$template],with title: [$title],mall remove: [$removeMall]"

        $destination = Join-Path $MyWpSitesHomeDir $domain
        # 这里要加一层域名验证
        if ($domain -and $domain -like "*.*" -and $domain.trim() -notlike "www\.*")
        {
            Write-Verbose "processing domain: [$domain]" -Verbose
        }
        else
        {
            Write-Error "Invalid domain name: [$domain]. Please check the table file: $Table" -WarningAction Stop
            Pause
            # exit #会导致shell窗口直接关闭,不推荐使用exit
            return $False
        }
        if ([string]::IsNullOrWhiteSpace($template))
        {
            Write-Error "Missing template for domain [$domain]. Please check the table file: $Table" -WarningAction Stop
            return $False
        }
        $path = Join-Path $WpSitesTemplatesDir $template
        if (-not (Test-Path -LiteralPath $path -PathType Container))
        {
            Write-Error "Template directory not found: [$path]. Please check the table file: $Table" -WarningAction Stop
            return $False
        }
        # 检查目标路径是否已经存在已经覆盖处理
        if(Test-Path $destination)
        {
            Write-Verbose "Removing $destination(Enter 'A' to Continue)" -Verbose 
            Remove-Item $destination -Force -Recurse -Confirm:$Confirm
        }
        # Pause
        # Copy-Item -Path $path/* -Destination $destination  -Force 
        # Copy-Item -Path $path -Destination $MyWpSitesHomeDir -Force -Recurse -WhatIf:$WhatIfPreference 
        # 使用robocopy多线程拷贝
        $robocopyLog = "$env:TEMP/$(Get-Date -Format 'yyyyMMdd')robocopy.log"
        # Write-Verbose "Use robocopy to copy files from $path to $destination "
        Copy-Robocopy -Source $path -Destination $destination -Force -Recurse -LogFile $robocopyLog -Threads 32
        # 根据需要移除mallpay(和其他可能的严格通道)🎈
        if($removeMall)
        {
            Remove-Item "$destination/wp-content/plugins/mallpay" -Force -Recurse -Verbose -ErrorAction SilentlyContinue #-WhatIf:$WhatIfPreference
            Remove-Item "$destination/wp-content/plugins/xpaid_pay" -Force -Recurse -Verbose -ErrorAction SilentlyContinue
        }
        $template_temp = "$MyWpSitesHomeDir/$template"
        if(Test-Path $template_temp)
        {

            Move-Item -Path $template_temp -Destination $destination -Force -Verbose -WhatIf:$WhatIfPreference
        }
        # 修改wp-config.php配置文件以及robots文件🎈
        $wp_config = "$destination/wp-config.php"
        Write-Debug $wp_config
        if (Test-Path $wp_config)
        {
            # 更新wp-config.php文件
            $s = Get-Content $wp_config -Raw
            Write-Debug "modify the wp-config.php file : the db name"
            $ns = $s -replace "(define\(\s*'DB_NAME')(.*)\)", "`$1,'$domain')" -replace "(define\(\s*'DB_PASSWORD')(.*)\)", "`$1,'$DBKey')"
            # Write-output $ns
            $ns > $wp_config

            # 更新robots.txt文件
            $robots = "$destination/robots.txt"
            Write-Verbose "Update the robots.txt file [$robots]"
            Update-WpSitesRobots -Path $robots -Domain $domain
            # 显式复制wordpress的nginx.htaccess文件(包含伪静态配置),
            # 理论上会自动把模板站中的对应文件一同复制,但是个别情况复制的文件内容为空,
            # 且考虑到统一覆盖的便利性,这里将nginx.htaccess文件(内容)放到一个固定的位置,然后统一读取和复制此文件到目标位置
            Copy-Item -Path $NginxHtaccessTemplate -Destination $destination/nginx.htaccess -Force -Verbose 
            # 配置本地网站对应的nginx.conf文件(比如使用小皮的nginx环境)
            $tpl = "$NginxVhostConfigTemplate"
            Write-Debug $tpl
            if (!(Test-Path $tpl))
            {
                Write-Error "nginx tpl.conf file not found in path: $NginxVhostConfigTemplate"
                # return 
            }
            else
            {
                # 配置本地站点根目录对应的nginx配置文件
                $tpl_content = Get-Content $tpl -Raw
                $tpl_content = $tpl_content -replace "domain.com", $domain #"`"$domain`"" 
                $tpl_content = $tpl_content -replace "CgiPort", $CgiPort
                $nginx_target = "$NginxVhostsDir/${domain}_80.conf"
                $tpl_content > $nginx_target #对于https协议,则为 _443.conf
                Write-Debug "nginx 配置内容将被写入到文件:[ $nginx_target]" -Debug
                Write-Debug $tpl_content 
            }
         
            Write-Warning "please restart nginx service to apply the new nginx.conf file!🎈"
            # 导出后续步骤要用到的命令行,创建对应的目录(如果没有的话)
            $CsvDirHome = "$CsvDir/$domain"
            $ImgDir = "$destination/$SiteImageDirRelative"
            New-Item -ItemType Directory -Path $CsvDirHome -ErrorAction SilentlyContinue -Verbose
            
            $script = @"
# =========[($order)    http://$domain/login  ]:[ cd  $destination  ]=>[图片目录: explorer $destination\wp-content\uploads\$((Get-Date).Year) ]==========


# 下载图片
python $pys\image_downloader.py --output-dir $ImgDir --dir-input $CsvDirHome  -w 5 # -U cffi

# 导入产品数据到数据库(线程数不必太高,通常效果不明显)
python $pys\woo_uploader_db.py --update-slugs  --csv-path $CsvDirHome --img-dir $ImgDir --db-name $domain --max-workers 2

# 打包网站
Get-WpSitePacks -SiteDirecotry $destination -Mode zstd


"@| Get-PathStyle -Style posix -KeepColon2Slash

            
            # 更新计数器$order
            $order++
            Write-Host $scripts
            $scripts_dir = "$MyWpSitesHomeDir"
            $script_path = "$scripts_dir/scripts_$(Get-Date -Format "yyyyMMdd").ps1"
            "" >> $script_path
            # 检查是否重复写入
            if (Get-Content $script_path | Select-String -Pattern $domain)
            {
                Write-Warning "This site [$domain] already exist in the script file,ignore it!"
            }
            else
            {

                $script >> $script_path
            }
            Write-Host "Script has been saved to: $script_path" -ForegroundColor Cyan
        }
        else
        {
            Write-Error "wp-config.php file not found in $destination"
            Pause
        }
        # 导入数据库并执行基础的修改
        $sqlFile = "$SqlFileDir/$template.sql"
        
        Import-MysqlFile -Server localhost -key $DBKey -SqlFilePath $sqlFile -DatabaseName $domain -Verbose:$verbosePreference
        Update-WpUrl -Server localhost -key $DBKey -NewDomain $domain -OldDomain $template -protocol http -Verbose:$VerbosePreference
        Update-WpTitle -Server localhost -key $DBKey -NewTitle $title -DatabaseName $domain -Verbose:$VerbosePreference
        
        # 修改(追加当前域名映射新行)到hosts文件(127.0.0.1  $domain)
        Add-NewDomainToHosts -Domain $domain


    }

    # 可以考虑定期清理hosts文件!
    Write-Debug "Modify hosts file [$hosts]"
    # 重启(重载)nginx服务器(如果重载不能生效,请使用-Force参数强制重启)
    
    Restart-Nginx -Force:$Force
    # 打开输出的脚本
    Start-Process $script_path
}