# 注:镜像站测试函数(Test-Links*/Test-MirrorAvailability/Get-AvailableGithubMirrors)与数据源已独立为 TestLinks 模块,此处删除重复定义

function git_clone_shallow
{
    param (

        $gitUrl
    )
    Write-Output "clone with `n @--depth 1 `n --fileter=blob:none `n $gitUrl"
    git clone --depth 1 --filter=blob:none $gitUrl
}
function gitUpdateReposSimply
{
    param (
        $comment = "general update project $(Get-Date)",
        $remote_repo = 'origin',
        $branch = 'main'
    )
    git add .
    git commit -m $comment
    Write-SeparatorLine '---'
    Write-Output 'checking remote repository...'
    git remote -v
    # timer_tips 2
    Write-Output "🎈try to push to $remote_repo $branch..."
    git push $remote_repo $branch
    Write-SeparatorLine '😎'
    git status
    Write-SeparatorLine '>'
    Write-Output "@comment=`"$comment`""
    Write-Output "@branch=$branch"  
}

function Remove-GitImagesFromHistory
{
    <#
.SYNOPSIS
    从 Git 仓库历史中彻底移除图片文件（如 jpg、png、gif 等）。

.DESCRIPTION
    此函数会查找指定扩展名的图片文件，先从当前索引移除，再用 git-filter-repo 从历史中彻底删除，并可选择自动提交和强制推送。

.PARAMETER Extensions
    要移除的图片扩展名数组，默认支持常见图片格式。

.PARAMETER Commit
    是否自动提交移除操作，默认 $true。

.PARAMETER Push
    是否自动强制推送到远程仓库，默认 $false。

.EXAMPLE
    Remove-GitImagesFromHistory

.EXAMPLE
    Remove-GitImagesFromHistory -Extensions @('*.jpg','*.png') -Push $true

.NOTES
    需先安装 git-filter-repo。操作前请备份仓库！
#>
    [CmdletBinding()]
    param(
        [string[]]$Extensions = @('*.jpg', '*.jpeg', '*.png', '*.gif', '*.svg', '*.ico', '*.webp'),
        [switch]$NoCommit,
        [switch]$Push 
    )

    # 1. 查找所有图片文件
    $imgFiles = Get-ChildItem -Recurse -Include $Extensions -File | Select-Object -ExpandProperty FullName

    if (-not $imgFiles)
    {
        Write-Host "未找到图片文件。"
        return
    }

    # 2. 用 git rm --cached 移除索引中的图片文件
    # 注意重复执行会提示错误:
    foreach ($file in $imgFiles)
    {
        git rm --cached "$file"
    }

    # 3. 提交更改(默认提交)
    if (!$NoCommit)
    {
        git commit -m "Remove image files from repository"
    }

    # 4. 构建 git filter-repo 参数
    $filterArgs = @()
    foreach ($ext in $Extensions)
    {
        $filterArgs += "--path-glob"
        $filterArgs += $ext
    }
    $filterArgs += "--invert-paths"

    # 5. 执行 git filter-repo
    # 自动安装 git-filter-repo（如未安装）
    # Write-Host "正在尝试用 git-filter-repo 移除历史中的图片文件..."
    # if (-not (Get-Command 'git-filter-repo' -ErrorAction SilentlyContinue))
    # {
    #     Write-Host "未检测到 git-filter-repo，正在尝试自动安装..."
    #     pip install git-filter-repo
    # }
    # git filter-repo @filterArgs --force

    # 6. 强制推送到远程仓库
    if ($Push)
    {
        git push origin --force --all
        git push origin --force --tags
        Write-Host "已强制推送到远程仓库。"
    }
    else
    {
        Write-Host "本地历史已清理，如需同步请手动强制推送。"
    }
}

function Set-GitProxy
{
    <# 
    .synopsis
    打开或者关闭gitconfig的关于http,https的proxy的全局配置;操作完成后查看配置文件
    这里主要配置不需要认证信息的情况
    .DESCRIPTION
    # 设置 HTTP 代理
    git config --global http.proxy 'http://proxy-user:proxy-password@proxy-host:proxy-port'
    # 或者，如果你不需要认证信息
    git config --global http.proxy 'http://proxy-host:proxy-port'

    # 设置 HTTPS 代理
    git config --global https.proxy 'https://proxy-user:proxy-password@proxy-host:proxy-port'
    # 或者，如果你不需要认证信息
    git config --global https.proxy 'https://proxy-host:proxy-port'
    .example
     Set-GitProxy -status off
    .example
     Set-GitProxy -status on
    .example
    Set-GitProxy -status on -port 1099
    #>
    param(
        [ValidateSet('on', 'off')]    
        $status = 'on',
        $port = '10801',
        $serverhost = 'http://localhost'

    )
    $socket = "$serverhost`:$port"
    if ($status -eq 'on')
    {

        git config --global http.proxy $socket
        git config --global https.proxy $socket
    }
    elseif ($status -eq 'off')
    {   
        git config --global --unset http.proxy
        git config --global --unset https.proxy
    }
    
    Get-Content "$home/.gitconfig" | Select-String '[http|https].proxy'
    # write-host (git config --global http.proxy)

}
function Get-SpeedUpUrl
{
    <# 
    .SYNOPSIS
    链接修改(包括拼接或替换加速域名),主要以拼接的方式来加速(比较方便)
    
    .DESCRIPTION 
    比如,可以用于github资源下载加速,通过在源链接前面追加加速镜像链接来提高下载速度
    调用外部的加速镜像测试函数,获取可用网站列表(能够响应,不保证一定可用),支持用户自主选择加速的镜像
    可以选择多个镜像(逗号分隔),此时会返回对应数量的镜像加速后的链接

    .NOTES
    如果是其他替换域名的方式,可以修改实现代码,这里隐藏获取链接的方式
    .EXAMPLE
    获取加速修改后的链接(默认为追加头域名,可用镜像见 TestLinks 模块)
    PS C:\> Get-SpeedUpUrl -Url https://github.com/aria2/aria2/releases/download/release-1.37.0/aria2-1.37.0-win-64bit-build1.zip
    https://gh-proxy.org/https://github.com/aria2/aria2/releases/download/release-1.37.0/aria2-1.37.0-win-64bit-build1.zip
    另一种方式(-Option InsteadOf 把 github.com 整体替换为你自备的加速域名)
    PS C:\> Get-SpeedUpUrl -Url https://github.com/aria2/aria2/releases/download/release-1.37.0/aria2-1.37.0-win-64bit-build1.zip -Option InsteadOf -InsteadOf 'your-mirror.example.com'
    .EXAMPLE
    加速下载github release
    PS C:\Users\cxxu\Desktop> $link=Get-SpeedUpUrl https://github.com/aria2/aria2/releases/download/release-1.37.0/aria2-1.37.0-win-64bit-build1.zip

    PS C:\Users\cxxu\Desktop> Invoke-WebRequest -Url $link

    StatusCode        : 200
    StatusDescription : OK

    #>
    param (
        # 被加速的链接,比如github release 的链接,或githubusercontent的链接;至于能不能够加速需要看源是否支持,比较好的源都支持
        $Url,
        # 源可能会失效,默认的源可能会失效,可以找找新的源(可用列表见 TestLinks 模块,2026-11-22 本机实测)
        $Prefix = '', #https://gh-proxy.org/

        # 其他通过替换域名的方式加速(自备替换域名,默认空表示不替换)
        $OriginDomain = 'github.com',
        #替换成加速域名
        $InsteadOf = '',
        $LinkNumber = 1,
        [validateSet('Prefix', 'InsteadOf')]$Option = 'Prefix',
        [switch]$NotToClipboard,
        [switch]$Silent
       
    )

    switch ($Option)
    {
        'Prefix'
        { 
            $res = @()
            if ($Silent)
            {
                Write-Host 'Mode:Silent', "`$LinkNumber=$LinkNumber" Cyan
                # PassThru 首元素是空串(直连),取前 $LinkNumber 个真实镜像;不足则有多少用多少
                $Urls = @(Get-AvailableGithubMirrors -PassThru) | Where-Object { $_ } | Select-Object -First $LinkNumber
                $Urls | ForEach-Object { 
                    $prefix = $_; 
                    $speedUrl = "$prefix/$Url" 
                    Write-Verbose $SpeedUrl  
                    $res += $speedUrl
                }
            }
            else
            {
                # $prefix = Get-AvailableGithubMirrors
                $prefixes = @(Get-SelectedMirror ) 
                foreach ($prefix in $prefixes)
                {

                    $speedUrl = "$prefix/$Url" 
                    Write-Verbose $SpeedUrl  
                    $res += $speedUrl
                }
            }
        }
        'InsteadOf'
        {
            # 未指定替换域名则原样返回,不拼坏链接
            if ([string]::IsNullOrWhiteSpace($InsteadOf))
            {
                Write-Warning 'InsteadOf is empty, return the original Url. Pass -InsteadOf your own mirror host to replace.'
                $res = @($Url)
            }
            else
            {
                $res = @($Url -replace $OriginDomain, $InsteadOf)
            }
        }
        Default {}
    }
    # Write-Host $Url Cyan
    if (! $NotToClipboard)
    {
        $res | Set-Clipboard
    }
    return  $res
}
function Invoke-GithubResourcesSpeedup
{
    <# 
    .SYNOPSIS
    这是一个封装了Get-SpeedUpUrl的下载GitHub资源的函数。
    支持管道符输入(注意要是字符串才能传过管道符,可以用引号包裹)

    支持指定Aria2多线程下载(默认尝试调用,不可用的话则尝试用invoke-webrequest下载)
    .Notes
    aria2c 设置UA
    -U, --user-agent=<USER_AGENT>¶
    Set user agent for HTTP(S) downloads. Default: aria2/$VERSION, $VERSION is replaced by package version.
    .EXAMPLE
    PS> Invoke-GithubResourcesSpeedup -Url https://github.com/aria2/aria2/releases/download/release-1.37.0/aria2-1.37.0-win-64bit-build1.zip
    Download from: https://gh-proxy.org/https://github.com/aria2/aria2/releases/download/release-1.37.0/aria2-1.37.0-win-64bit-build1.zip
    .EXAMPLE
    PS> 'https://github.com/aria2/aria2/releases/download/release-1.37.0/aria2-1.37.0-win-64bit-build1.zip'|Invoke-GithubResourcesSpeedup

    #>
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true, Position = 0, ValueFromPipeline = $true, ValueFromPipelineByPropertyName = $true)]
        [string]$Url,

        [Parameter(Mandatory = $false)]
        [string]$Directory = "$env:USERPROFILE/Downloads",
        # $FileName = '', 
        [validateset('aria2c', 'webrequest')]
        $Downloader = 'webrequest', #aria2c和aria2的意思一样
        $Threads = 16
    
    )

    Begin
    {
        # 检查Get-SpeedUpUrl函数是否存在
        if (-not (Get-Command Get-SpeedUpUrl -ErrorAction SilentlyContinue))
        {
            throw 'Get-SpeedUpUrl function is not found. Please define it before using Invoke-GithubResourcesSpeedup.'
        }
        $UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/87.0.4280.66 Safari/537.36'
        
    }

    Process
    {
        # 调用Get-SpeedUpUrl函数获取加速后的Url
        # Write-Host "debug:[$Url]"
        $speedUpUrl = Get-SpeedUpUrl -Url $Url
        # 使用Invoke-WebRequest下载文件
        Write-Host 'Download from:' $speedUpUrl
        # 默认使用powershell自带命令下载(aria2c 线程数设置太多可能会下不动)
        if ($Downloader -eq 'WebRequest')
        {
            # Invoke-WebRequest -Uri $speedUpUrl -OutFile $Directory
            Invoke-WebRequest -Uri $speedUpUrl -OutFile $Directory -UserAgent $UA

        }
        elseif ($downloader -like 'aria2*')
        {
            # $Aria2Availability = Get-Command aria2* -ErrorAction SilentlyContinue | Where-Object { $_.CommandType -eq 'Application' } | Select-Object -First 1 | Select-Object -ExpandProperty Source | Split-Path -LeafBase #防止找到多个aria2c,这里使用select -First 1来指定其中的第一个
            $Aria2Availability = Get-Command aria2c -ErrorAction SilentlyContinue
            if ($Aria2Availability)
            {
                Write-Verbose "Aria2c is available!"
                # $downloader = $Aria2Availability
            }
            
            $expression = "aria2c  $SpeedUpUrl -d $Directory  -s $Threads -x 16 -k 1M --user-agent='$UA'"  
            # if ($VerbosePreference)
            # {
            #     $expression += ' --console-log-level=info ' #输出内容很长
            # }
            # 如果指定了文件名,则将文件下载为指定的文件名,否则默认名字
            # $expression = ($FileName) ? ($expression + " -o $FileName"): $expression
            #以Verbose的风格显示aria2c下载命令行
            Write-Verbose $expression -Verbose

            $expression | Invoke-Expression
        }
        # 检查下载结果
        Get-ChildItem "$Directory" | Sort-Object -Property LastWriteTime -Descending | Select-Object -First 1
    }
}

# 你现在可以这样使用这个函数：
# 'https://github.com/user/repo/file.zip' | Invoke-GithubResourcesSpeedup
# 或者
# Invoke-GithubResourcesSpeedup -Url 'https://github.com/user/repo/file.zip'
function Get-SpeedUpUri
{
    <#
    .SYNOPSIS
    单链接加速:Get-SpeedUpUrl 的轻量版,只套前缀,不探测不弹窗。
    .DESCRIPTION
    前缀来源:显式 -Prefix 优先;其次借 Deploy 模块的 Get-GithubMirrorPrefix
    (环境变量优先,会话缓存,其次静默测速;Deploy 没加载就跳过);
    拿不到前缀就原样返回,绝不拼出 "/https://..." 坏链接。
    要交互选镜/多镜像用 Get-SpeedUpUrl。
    .EXAMPLE
    Get-SpeedUpUri https://github.com/PowerShell/PowerShell/releases/download/v7.6.6/PowerShell-7.6.6-win-x64.zip
    https://gh-proxy.org/https://github.com/PowerShell/PowerShell/releases/download/v7.6.6/PowerShell-7.6.6-win-x64.zip
    #>
    [CmdletBinding()]
    param(
        [Parameter(Position = 0)]
        $Uri,
        $Prefix
    )
    if ([string]::IsNullOrWhiteSpace($Prefix))
    {
        # Deploy 模块在就借它的中央前缀,不在(独立 iex 等)就直连,不抛
        if (Get-Command Get-GithubMirrorPrefix -ErrorAction Ignore)
        {
            $Prefix = try { Get-GithubMirrorPrefix -ErrorAction Ignore } catch { '' }
        }
    }
    if ([string]::IsNullOrWhiteSpace($Prefix))
    {
        return $Uri
    }
    return "$(([string]$Prefix).TrimEnd('/'))/$Uri"
}
# function Get-SpeedUpGithubRaw

# {
#     <# 
#     .SYNOPSIS
#     借助FastGit等替换域名的加速的情形
#     优先使用Get-SpeedUpUrl ,该函数更加通用，除非故障
#     github似乎已经改版了raw.githubusercontent.com,可能会改为其他的
#     #>
#     param (
#         $Url,
#         $InsteadOfGithubRaw = 'raw.fgit.cf',
#         $OriginDomainGithubRaw = 'raw.githubusercontent.com'
#     )
#     $Url = $Url -replace $OriginDomainGithubRaw, $InsteadOfGithubRaw
#     return $Url
# }

function Update-CodeiumVScodeExtension
{
   
    <# 
    .SYNOPSIS
    加速下载并更新vscode中codeium插件
    当打开vscode时codeium自动更新下载了一些内容后下不动了,或者太慢了,就可以关闭vscode,然后执行本函数

    .DESCRIPTION
    如果你使用的是scoop install vscode (当前用户安装),那么可以考虑使用以下命令来重定向extension目录
    new-item -itemtype SymbolicLink -Path $home/.vscode/extensions -Target $home\scoop\persist\vscode\data\extensions
    或者指定参数$vscodeExtensions来指定目录extensions目录的位置,将codeium包下载到合适的位置
    #>
    param(
        [ValidateSet('aria2c', 'default')]$Downloader = 'aria2c',
        $Threads = 32,
        #通过scoop安装的vscode(为当前用户安装的extension路径) $home\scoop\persist\vscode\data\extensions;
        # 如果是全局安装,就把$home换为$Env:ProgramData (全局安装有权限写入问题,导致配置无法保存,因此通常不使用此方案安装!)
        $vscodeExtensions = '~\.vscode\extensions'
    )

    $codeiumExtensionPath = (Resolve-Path "$vscodeExtensions\codeium*")
    #ls $vscodeExtensions\codeium*
    $lastVersionItem = Resolve-Path $codeiumExtensionPath | Sort-Object -Property Name | Sort-Object -Descending | Select-Object -First 1

    $Name = $lastVersionItem | Select-Object -ExpandProperty Path
    $v = $Name | Set-Clipboard -PassThru #打印最新版本并且复制版本号到剪切板,形如 `codeium.codeium-1.8.40`
    $versionNumber = ("$v" -split '-')[1] #版本好字符串,形如1.8.40
    Write-Host $versionNumber -background Magenta

    # $release_page_Url = "https://github.com/Exafunction/codeium/releases/tag/language-server-v$versionNumber"
    $Url = "https://github.com/Exafunction/codeium/releases/download/language-server-v$versionNumber/language_server_windows_x64.exe.gz"

    $speedUrl = Get-SpeedUpUrl $Url
    Write-Host $speedUrl -BackgroundColor Blue
    #invoke-webrequest $speedUrl
    $desktop = "$env:userprofile\desktop"
    $fileName = 'language_server_windows_x64.exe.gz'
    $f = "$desktop\$fileName"
    if ( -not (Test-Path $f))
    { 
        switch ($Downloader)
        {
            'aria2c'
            { 

                # 使用-s 参数默认是5个线程,这里通过参数$threads来设置线程数,默认值设置为32
                aria2c $speedUrl -d $desktop -o $fileName -s $Threads; break
            }
            'default'
            {

                Invoke-WebRequest -Url $speedUrl -OutFile $f; break
            }
            Default
            {
                
            }
        }
    }

    #$serverDir="$desktop\codeium_lsw"
    $serverDir = Resolve-Path "$lastVersionItem\dist\*"
    $serverDir = Get-ChildItem "$lastVersionItem\dist\*" -Directory | Where-Object { $_.Name.Length -ge 10 }
    7z x $f -o"$serverDir"

    #清理文件
    Remove-Item $f -Verbose 
    Remove-Item "$serverDir/*.download"

    #是否重启vscode
    $continue = Confirm-UserContinue -Description 'Restart vscode'
    $process = Get-Process -Name code -ErrorAction SilentlyContinue
    Write-Host $process

    $process = Get-Process -Name code*
    $process | Format-Table
    if ($continue)
    {
        # Get-Process code | Stop-Process
        # $process | Restart-Process -Verbose #重启后导致大量进程被启动
        $process | Stop-Process -Force -Verbose
        & code #启动默认code界面
        
    }

    

}



function gitconfigEdit
{
    c $env:userProfile\.gitconfig
}
function git_initial_email_name
{
    git config --global user.email '838808930@qq.com'
    git config --global user.name 'cxxu'
}

function gitLogGraphSingleLine
{
    #is there a decorate Option seems does not matter.
    git log --all --decorate --oneline --graph
}

function gitLogGraphDetail
{
    git log --graph --all
}

function gitS
{
    git status
}

function gitNoRepeatValidate
{
    # for oldVersion git in windows
    param (
        $time = 100000
    )
    git config --global credential.helper "cache --timeout $time"
}

function checkGitReports
{
    param (
        
    )
    py $scripts\pythonScripts\checkGitReports.py
}


function gctm
{
    param([String]$CommentStr)
    git commit -m $CommentStr
}

function Get-GitMirrorConfigPaths
{
    # 单点配置:inc 是 git 读取的缓存,state 记录最近一次选择、探测结果与镜像冷却。
    $dir = if (-not [string]::IsNullOrWhiteSpace($env:PSGITMIRROR_CONFIG_DIR))
    {
        [string]$env:PSGITMIRROR_CONFIG_DIR
    }
    else
    {
        Join-Path $HOME '.config/git'
    }
    [pscustomobject]@{
        Directory = $dir
        Inc       = Join-Path $dir 'github-mirror.inc'
        State     = Join-Path $dir 'github-mirror.json'
    }
}

function Get-GitMirrorStateValue
{
    param($Object, [string]$Name)
    if ($null -eq $Object) { return $null }
    if ($Object -is [System.Collections.IDictionary])
    {
        if ($Object.Contains($Name)) { return $Object[$Name] }
        return $null
    }
    $property = $Object.PSObject.Properties[$Name]
    if ($null -ne $property) { return $property.Value }
    return $null
}

function Read-GitMirrorState
{
    <#
    .SYNOPSIS
    读取最近一次镜像选择结果;文件不存在或损坏时返回 $null。
    #>
    $paths = Get-GitMirrorConfigPaths
    if (-not (Test-Path -LiteralPath $paths.State)) { return $null }
    try { return Get-Content -LiteralPath $paths.State -Raw -Encoding UTF8 | ConvertFrom-Json }
    catch { return $null }
}

function Get-GitMirrorCooldownMap
{
    # 返回仍在冷却期内的镜像条目(prefix -> hashtable),过期条目在读取时自动忽略。
    param($State)
    $map = @{}
    $raw = Get-GitMirrorStateValue $State 'cooldowns'
    if ($null -eq $raw) { return $map }
    $pairs = @()
    if ($raw -is [System.Collections.IDictionary])
    {
        foreach ($key in @($raw.Keys))
        {
            $pairs += ,@($key, $raw[$key])
        }
    }
    else
    {
        foreach ($property in $raw.PSObject.Properties)
        {
            $pairs += ,@($property.Name, $property.Value)
        }
    }
    $now = Get-Date
    foreach ($pair in $pairs)
    {
        $prefix = ([string]$pair[0]).Trim().TrimEnd('/')
        $entry = $pair[1]
        if ([string]::IsNullOrWhiteSpace($prefix) -or $null -eq $entry) { continue }
        $untilText = [string](Get-GitMirrorStateValue $entry 'until')
        if ([string]::IsNullOrWhiteSpace($untilText)) { continue }
        try { $until = [datetime]::Parse($untilText, [System.Globalization.CultureInfo]::InvariantCulture) }
        catch { continue }
        if ($until -le $now) { continue }
        $map[$prefix] = @{
            prefix        = $prefix
            until         = $until.ToString('o')
            untilDateTime = $until
            failures      = [int](Get-GitMirrorStateValue $entry 'failures')
            reason        = [string](Get-GitMirrorStateValue $entry 'reason')
            status        = Get-GitMirrorStateValue $entry 'status'
            retryAfterSec = [int](Get-GitMirrorStateValue $entry 'retryAfterSec')
            lastError     = [string](Get-GitMirrorStateValue $entry 'lastError')
        }
    }
    return $map
}

function Write-GitMirrorState
{
    param(
        $Prefix,
        $Source,
        $Results,
        $RepoRoot,
        [bool]$Failed = $false,
        [hashtable]$Cooldowns = $null,
        $Candidates = $null
    )
    $paths = Get-GitMirrorConfigPaths
    if (-not (Test-Path -LiteralPath $paths.Directory)) { New-Item -ItemType Directory -Path $paths.Directory -Force | Out-Null }
    $cooldownObject = @{}
    if ($null -ne $Cooldowns)
    {
        foreach ($key in @($Cooldowns.Keys))
        {
            $entry = $Cooldowns[$key]
            if ($null -eq $entry) { continue }
            $cooldownObject[[string]$key] = @{
                until         = [string](Get-GitMirrorStateValue $entry 'until')
                failures      = [int](Get-GitMirrorStateValue $entry 'failures')
                reason        = [string](Get-GitMirrorStateValue $entry 'reason')
                status        = Get-GitMirrorStateValue $entry 'status'
                retryAfterSec = [int](Get-GitMirrorStateValue $entry 'retryAfterSec')
                lastError     = [string](Get-GitMirrorStateValue $entry 'lastError')
            }
        }
    }
    $state = [pscustomobject]@{
        prefix     = [string]$Prefix
        source     = [string]$Source
        checked    = (Get-Date).ToString('o')
        repoRoot   = [string]$RepoRoot
        inc        = [string]$paths.Inc
        failed     = [bool]$Failed
        candidates = @($Candidates | Where-Object { $null -ne $_ })
        results    = @($Results)
        cooldowns  = $cooldownObject
    }
    $json = $state | ConvertTo-Json -Depth 8
    $utf8NoBom = New-Object -TypeName System.Text.UTF8Encoding -ArgumentList $false
    $temp = $paths.State + '.tmp'
    [System.IO.File]::WriteAllText($temp, $json, $utf8NoBom)
    Move-Item -LiteralPath $temp -Destination $paths.State -Force
}

function Get-GitMirrorFailureInfo
{
    <#
    .SYNOPSIS
    分类 git/镜像错误文本,判断是否镜像故障、可回退与建议冷却原因。
    .DESCRIPTION
    区分限流(429 及 Retry-After)、镜像禁止访问(403)、鉴权失败、404、5xx、
    网络/TLS/超时、本地冲突与工作区错误;默认对未知非零错误允许一次回退但不直接冷却。
    #>
    [CmdletBinding()]
    param(
        [AllowEmptyString()][string]$Text = '',
        [int]$ExitCode = 0
    )
    $info = [ordered]@{
        IsFailure       = $true
        IsMirrorFailure = $false
        CanFailover     = $true
        IsAuthFailure   = $false
        IsConflict      = $false
        IsLocalFailure  = $false
        Reason          = 'unknown'
        StatusCode      = $null
        RetryAfterSec   = 0
        Summary         = ''
        ExitCode        = $ExitCode
    }
    $text = [string]$Text
    if ([string]::IsNullOrWhiteSpace($text) -and $ExitCode -eq 0)
    {
        $info.IsFailure = $false
        $info.Reason = 'success'
        return [pscustomobject]$info
    }
    $lines = @($text -split "`r?`n" | ForEach-Object { $_.Trim() } | Where-Object { $_ } | Select-Object -First 3)
    $summary = ($lines -join ' ')
    if ($summary.Length -gt 400) { $summary = $summary.Substring(0, 400) }
    $info.Summary = $summary

    if ($text -match '(?i)retry[-_\s]?after\s*[:=]?\s*(\d+)') { $info.RetryAfterSec = [int]$Matches[1] }
    elseif ($text -match '(?i)retry after\s+(\d+)') { $info.RetryAfterSec = [int]$Matches[1] }
    if ([int]$info.RetryAfterSec -gt 86400) { $info.RetryAfterSec = 86400 }

    if ($text -match '(?i)CONFLICT \(|Automatic merge failed|fix conflicts|Resolve all conflicts|You have not concluded your merge|could not apply|rebase in progress|already exists.*rebase|Your local changes to the following files would be overwritten|Please commit your changes or stash them|divergent branches')
    {
        $info.Reason = 'conflict'
        $info.IsConflict = $true
        $info.IsLocalFailure = $true
        $info.CanFailover = $false
        return [pscustomobject]$info
    }
    if ($text -match '(?i)index\.lock|Unable to create .*index\.lock|Permission denied|cannot lock ref|not a git repository|no such remote|non-fast-forward|pre-receive hook declined|update were rejected|refusing to merge unrelated histories|untracked working tree files would be overwritten')
    {
        $info.Reason = 'local'
        $info.IsLocalFailure = $true
        $info.CanFailover = $false
        return [pscustomobject]$info
    }
    if ($text -match '(?i)(^|[^\d])429([^\d]|$)|too many requests|rate[-_\s]?limit|secondary rate limit|abuse detection')
    {
        $info.Reason = 'rate-limit'
        $info.IsMirrorFailure = $true
        $info.StatusCode = 429
        $info.CanFailover = $true
        return [pscustomobject]$info
    }
    if ($text -match '(?i)(^|[^\d])403([^\d]|$)|access to proxy rules is forbidden|proxy rules is forbidden|forbidden on this hostname|hostname.*forbidden')
    {
        $info.Reason = 'forbidden'
        $info.IsMirrorFailure = $true
        $info.StatusCode = 403
        $info.CanFailover = $true
        return [pscustomobject]$info
    }
    if ($text -match '(?i)authentication failed|terminal prompts disabled|could not read Username|could not read Password|Invalid username or password|HTTP Basic: Access denied|401 Unauthorized|(^|[^\d])401([^\d]|$)|support for password authentication was removed')
    {
        $info.Reason = 'auth'
        $info.IsAuthFailure = $true
        $info.IsMirrorFailure = $false
        $info.CanFailover = $true
        return [pscustomobject]$info
    }
    if ($text -match '(?i)repository not found|returned error: 404|404 Not Found|(^|[^\d])404([^\d]|$)')
    {
        $info.Reason = 'not-found'
        $info.IsMirrorFailure = $false
        $info.CanFailover = $true
        return [pscustomobject]$info
    }
    if ($text -match '(?i)(^|[^\d])5\d\d([^\d]|$)|bad gateway|service unavailable|gateway timeout|internal server error|remote end hung up unexpectedly|early eof|RPC failed|curl 56|HTTP/2 stream')
    {
        $info.Reason = 'server-error'
        $info.IsMirrorFailure = $true
        $info.CanFailover = $true
        return [pscustomobject]$info
    }
    if ($text -match '(?i)could not resolve host|failed to connect|connection (reset|refused|timed out)|timed out|timeout|operation timed out|ssl|schannel|tls|gnutls|unable to access|empty reply|connection closed|proxy connect|recv failure|send failure|network is unreachable|no route to host|unexpected eof|failed to receive handshake')
    {
        $info.Reason = 'network'
        $info.IsMirrorFailure = $true
        $info.CanFailover = $true
        return [pscustomobject]$info
    }
    return [pscustomobject]$info
}

function Get-GitMirrorCooldownSetting
{
    param([string]$Name, [int]$DefaultValue)
    $raw = [Environment]::GetEnvironmentVariable($Name)
    if (-not [string]::IsNullOrWhiteSpace($raw))
    {
        $number = 0
        if ([int]::TryParse(([string]$raw).Trim(), [ref]$number) -and $number -gt 0)
        {
            return $number
        }
    }
    return $DefaultValue
}

function New-GitMirrorCooldownEntry
{
    param(
        [string]$Prefix,
        $Info,
        $ExistingEntry = $null,
        [int]$BaseCooldownSec = 0,
        [int]$MaxCooldownSec = 0
    )
    if ($null -eq $Info -or -not [bool](Get-GitMirrorStateValue $Info 'IsMirrorFailure')) { return $null }
    $previousFailures = 0
    if ($null -ne $ExistingEntry)
    {
        $previousFailures = [int](Get-GitMirrorStateValue $ExistingEntry 'failures')
    }
    if ($BaseCooldownSec -le 0)
    {
        $BaseCooldownSec = Get-GitMirrorCooldownSetting -Name 'PsGithubMirrorCooldownSec' -DefaultValue 0
    }
    if ($BaseCooldownSec -le 0)
    {
        $reason = [string](Get-GitMirrorStateValue $Info 'Reason')
        $BaseCooldownSec = switch ($reason)
        {
            'rate-limit' { 60 }
            'forbidden' { 300 }
            'server-error' { 30 }
            'network' { 30 }
            default { 60 }
        }
    }
    if ($MaxCooldownSec -le 0)
    {
        $MaxCooldownSec = Get-GitMirrorCooldownSetting -Name 'PsGithubMirrorMaxCooldownSec' -DefaultValue 1800
    }
    if ($MaxCooldownSec -lt $BaseCooldownSec) { $MaxCooldownSec = $BaseCooldownSec }
    $failures = $previousFailures + 1
    $delay = [double]$BaseCooldownSec * [Math]::Pow(2, [Math]::Min(10, $failures - 1))
    if ($delay -gt $MaxCooldownSec) { $delay = [double]$MaxCooldownSec }
    $retryAfter = [int](Get-GitMirrorStateValue $Info 'RetryAfterSec')
    if ($retryAfter -gt 86400) { $retryAfter = 86400 }
    if ($retryAfter -gt 0 -and $delay -lt $retryAfter) { $delay = [double]$retryAfter }
    if ($delay -gt $MaxCooldownSec) { $delay = [double]$MaxCooldownSec }
    $until = (Get-Date).AddSeconds([Math]::Ceiling($delay))
    return @{
        prefix        = $Prefix
        until         = $until.ToString('o')
        untilDateTime = $until
        failures      = $failures
        reason        = [string](Get-GitMirrorStateValue $Info 'Reason')
        status        = Get-GitMirrorStateValue $Info 'StatusCode'
        retryAfterSec = $retryAfter
        lastError     = [string](Get-GitMirrorStateValue $Info 'Summary')
    }
}

function Register-GitMirrorFailure
{
    <#
    .SYNOPSIS
    为镜像记录一次失败并写入指数退避冷却;429 立即切走，不在同一镜像重试或等待。
    .DESCRIPTION
    仅镜像相关故障(限流、403、5xx、网络/TLS/超时)写入冷却;鉴权、404 与本地错误只返回
    Recorded=$false,不会错误地拉黑镜像。429 的 Retry-After 只并入后续冷却跳过时长并受上限约束，
    当前操作不等待也不重试同一镜像。冷却时长 = min(max, base * 2^(failures-1))，
    可用环境变量 PsGithubMirrorCooldownSec / PsGithubMirrorMaxCooldownSec 覆盖。
    #>
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][string]$Prefix,
        [Parameter(Mandatory)]$Info,
        [int]$BaseCooldownSec = 0,
        [int]$MaxCooldownSec = 0
    )
    if ($Info -is [string])
    {
        $Info = Get-GitMirrorFailureInfo -Text ([string]$Info) -ExitCode 1
    }
    $normalizedPrefix = ([string]$Prefix).Trim().TrimEnd('/')
    if ([string]::IsNullOrWhiteSpace($normalizedPrefix)) { throw 'Register-GitMirrorFailure 需要非空的镜像前缀。' }
    if ($null -eq $Info -or -not [bool](Get-GitMirrorStateValue $Info 'IsMirrorFailure'))
    {
        return [pscustomobject]@{
            Recorded = $false
            Prefix = $normalizedPrefix
            Reason = if ($Info) { [string](Get-GitMirrorStateValue $Info 'Reason') } else { '' }
            Failures = 0
            CooldownSec = 0
            CooldownUntil = $null
            Info = $Info
        }
    }
    $paths = Get-GitMirrorConfigPaths
    if (-not (Test-Path -LiteralPath $paths.Directory)) { New-Item -ItemType Directory -Path $paths.Directory -Force | Out-Null }
    $state = Read-GitMirrorState
    $cooldowns = Get-GitMirrorCooldownMap -State $state
    $existing = if ($cooldowns.ContainsKey($normalizedPrefix)) { $cooldowns[$normalizedPrefix] } else { $null }
    $entry = New-GitMirrorCooldownEntry -Prefix $normalizedPrefix -Info $Info -ExistingEntry $existing -BaseCooldownSec $BaseCooldownSec -MaxCooldownSec $MaxCooldownSec
    $cooldowns[$normalizedPrefix] = $entry
    $prefix = if ($state) { [string](Get-GitMirrorStateValue $state 'prefix') } else { $normalizedPrefix }
    $source = if ($state) { [string](Get-GitMirrorStateValue $state 'source') } else { 'cooldown' }
    $repoRoot = if ($state) { [string](Get-GitMirrorStateValue $state 'repoRoot') } else { '' }
    $results = if ($state) { @(Get-GitMirrorStateValue $state 'results') } else { @() }
    $candidates = if ($state) { @(Get-GitMirrorStateValue $state 'candidates') } else { @() }
    Write-GitMirrorState -Prefix $prefix -Source $source -Results $results -RepoRoot $repoRoot -Failed $true -Cooldowns $cooldowns -Candidates $candidates
    $until = [datetime]::Parse([string]$entry.until, [System.Globalization.CultureInfo]::InvariantCulture)
    return [pscustomobject]@{
        Recorded = $true
        Prefix = $normalizedPrefix
        Reason = [string]$entry.reason
        StatusCode = $entry.status
        RetryAfterSec = [int]$entry.retryAfterSec
        Failures = [int]$entry.failures
        CooldownSec = [int][Math]::Max(0, [Math]::Ceiling(($until - (Get-Date)).TotalSeconds))
        CooldownUntil = $until
        Info = $Info
    }
}

function Clear-GitMirrorCooldown
{
    <#
    .SYNOPSIS
    清除指定镜像（或全部）的冷却状态,用于镜像恢复后提前解除退避。
    #>
    [CmdletBinding()]
    param(
        [string]$Prefix,
        [switch]$All
    )
    $state = Read-GitMirrorState
    if ($null -eq $state) { return [pscustomobject]@{ Changed = $false; Cleared = @() } }
    $cooldowns = Get-GitMirrorCooldownMap -State $state
    $normalizedPrefix = ([string]$Prefix).Trim().TrimEnd('/')
    $cleared = @()
    if ($All)
    {
        $cleared = @($cooldowns.Keys)
        $cooldowns = @{}
    }
    elseif ($normalizedPrefix -and $cooldowns.ContainsKey($normalizedPrefix))
    {
        $cooldowns.Remove($normalizedPrefix)
        $cleared = @($normalizedPrefix)
    }
    if ($cleared.Count -eq 0) { return [pscustomobject]@{ Changed = $false; Cleared = @() } }
    $prefix = [string](Get-GitMirrorStateValue $state 'prefix')
    $source = [string](Get-GitMirrorStateValue $state 'source')
    $repoRoot = [string](Get-GitMirrorStateValue $state 'repoRoot')
    $results = @(Get-GitMirrorStateValue $state 'results')
    $candidates = @(Get-GitMirrorStateValue $state 'candidates')
    $failed = [bool](Get-GitMirrorStateValue $state 'failed')
    if ($All -or ($normalizedPrefix -and $prefix.TrimEnd('/') -eq $normalizedPrefix)) { $failed = $false }
    Write-GitMirrorState -Prefix $prefix -Source $source -Results $results -RepoRoot $repoRoot -Failed $failed -Cooldowns $cooldowns -Candidates $candidates
    return [pscustomobject]@{ Changed = $true; Cleared = $cleared }
}

function Set-GitMirrorStateFailed
{
    param([bool]$Failed)
    $state = Read-GitMirrorState
    if ($null -eq $state) { return }
    $cooldowns = Get-GitMirrorCooldownMap -State $state
    Write-GitMirrorState `
        -Prefix ([string](Get-GitMirrorStateValue $state 'prefix')) `
        -Source ([string](Get-GitMirrorStateValue $state 'source')) `
        -Results @(Get-GitMirrorStateValue $state 'results') `
        -RepoRoot ([string](Get-GitMirrorStateValue $state 'repoRoot')) `
        -Failed $Failed `
        -Cooldowns $cooldowns `
        -Candidates @(Get-GitMirrorStateValue $state 'candidates')
}

function Get-GitMirrorCandidates
{
    <#
    .SYNOPSIS
    返回候选镜像前缀列表(已归一化去重),默认过滤仍在冷却期的镜像。
    .DESCRIPTION
    来源优先级:显式 -Prefixes > $env:PsGithubMirrorCandidates > TestLinks 内置列表。
    传 -Prefixes @() 表示明确不使用镜像(空列表)。-IncludeCooling 时包含冷却中的镜像;
    -MaxCandidates 限制过滤后的数量(0 表示全部)。
    #>
    [CmdletBinding()]
    param(
        [AllowEmptyCollection()][string[]]$Prefixes,
        [switch]$IncludeCooling,
        [int]$MaxCandidates = 0
    )
    $raw = @()
    if ($PSBoundParameters.ContainsKey('Prefixes'))
    {
        $raw = @($Prefixes)
    }
    elseif (-not [string]::IsNullOrWhiteSpace($env:PsGithubMirrorCandidates))
    {
        $raw = @([string]$env:PsGithubMirrorCandidates -split '[,;\s]+')
    }
    else
    {
        if (-not (Get-Command Get-GithubMirrorCandidates -ErrorAction Ignore))
        {
            $testLinksPath = Join-Path (Split-Path -Parent $PSScriptRoot) 'TestLinks/TestLinks.psd1'
            if (Test-Path -LiteralPath $testLinksPath)
            {
                Import-Module $testLinksPath -ErrorAction SilentlyContinue
            }
        }
        if (Get-Command Get-GithubMirrorCandidates -ErrorAction Ignore)
        {
            $raw = @(Get-GithubMirrorCandidates)
        }
        else
        {
            $raw = @(
                'https://gh-proxy.org',
                'https://ghfast.top',
                'https://ghfile.geekertao.top',
                'https://ghproxy.net',
                'https://v4.gh-proxy.org',
                'https://cors.isteed.cc'
            )
        }
    }
    $cooling = @{}
    if (-not $IncludeCooling)
    {
        $cooldowns = Get-GitMirrorCooldownMap -State (Read-GitMirrorState)
        foreach ($key in $cooldowns.Keys)
        {
            $cooling[([string]$key).TrimEnd('/').ToLowerInvariant()] = $true
        }
    }
    $result = New-Object System.Collections.ArrayList
    $seen = @{}
    foreach ($candidate in @($raw))
    {
        $prefix = ([string]$candidate).Trim().TrimEnd('/')
        if ([string]::IsNullOrWhiteSpace($prefix)) { continue }
        if ($prefix -match '^(off|none|false|0|no)$') { continue }
        $key = $prefix.ToLowerInvariant()
        if ($seen.ContainsKey($key)) { continue }
        $seen[$key] = $true
        if (-not $IncludeCooling -and $cooling.ContainsKey($key)) { continue }
        [void]$result.Add($prefix)
        if ($MaxCandidates -gt 0 -and $result.Count -ge $MaxCandidates) { break }
    }
    return @($result.ToArray())
}

function Get-DefaultGitRepoRoot
{
    if ([System.Environment]::OSVersion.Platform -eq [System.PlatformID]::Win32NT)
    {
        return 'C:\repos'
    }
    return (Join-Path $HOME 'repos')
}

function Update-GitMirrorConfig
{
    <#
    .SYNOPSIS
    选择镜像前缀并写入 includeIf 单点配置:fetch 走镜像,push 仍走原站。
    .DESCRIPTION
    前缀来源优先级:显式 -Prefix > $env:PsGithubMirror > 未过期且未失败的 state 缓存 >
    候选测速(排除冷却中的镜像) > 全部不可用/冷却时直连。
    候选来自 -Candidates > $env:PsGithubMirrorCandidates > TestLinks 内置列表;
    探测失败也会写入冷却退避。显式 -Prefix 不受冷却限制,传空字符串强制直连。
    写入 ~/.config/git/github-mirror.inc(insteadOf + pushInsteadOf),并在全局
    gitconfig 中确保 includeIf "gitdir/i:<RepoRoot>/" 指向它。前缀为空表示直连。
    .PARAMETER RepoRoot
    仓库根目录；默认 Windows 为 C:\repos，Linux/macOS 为 ~/repos。
    .PARAMETER Candidates
    本次探测的镜像候选;省略时读 $env:PsGithubMirrorCandidates 或 TestLinks 内置列表。
    .PARAMETER MaxCandidates
    最多探测的候选数量,默认 4;设为 0 表示全部。
    .PARAMETER IgnoreCooldown
    忽略已有冷却记录(用于手动复测被限流的镜像),仍会记录新的失败。
    .EXAMPLE
    Update-GitMirrorConfig -Force -Quiet
    .EXAMPLE
    Update-GitMirrorConfig -Prefix https://ghfast.top
    .EXAMPLE
    Update-GitMirrorConfig -Candidates 'https://gh-proxy.org','https://ghfast.top' -MaxCandidates 2
    #>
    [CmdletBinding()]
    param(
        [AllowEmptyString()][string]$Prefix,
        [string]$RepoRoot = '',
        [AllowEmptyCollection()][string[]]$Candidates = @(),
        [int]$MaxCandidates = 4,
        [int]$CacheMinutes = 10,
        [int]$ProbeTimeoutSec = 5,
        [switch]$IgnoreCooldown,
        [switch]$Force,
        [switch]$Quiet
    )
    $paths = Get-GitMirrorConfigPaths
    if ([string]::IsNullOrWhiteSpace($RepoRoot)) { $RepoRoot = Get-DefaultGitRepoRoot }
    if (-not (Test-Path -LiteralPath $paths.Directory)) { New-Item -ItemType Directory -Path $paths.Directory -Force | Out-Null }
    $state = Read-GitMirrorState
    $cooldowns = Get-GitMirrorCooldownMap -State $state
    $source = 'explicit'
    $probeResults = @()
    if ($state)
    {
        $probeResults = @(Get-GitMirrorStateValue $state 'results')
    }
    $candidateList = @()
    if ($state)
    {
        $candidateList = @(Get-GitMirrorStateValue $state 'candidates')
    }
    $resolved = $false
    if ($PSBoundParameters.ContainsKey('Prefix'))
    {
        $Prefix = ([string]$Prefix).Trim().TrimEnd('/')
        if ($Prefix -match '^(off|none|false|0|no)$') { $Prefix = '' }
        $source = 'explicit'
        $resolved = $true
    }
    elseif (-not [string]::IsNullOrWhiteSpace($env:PsGithubMirror))
    {
        $Prefix = ([string]$env:PsGithubMirror).Trim().TrimEnd('/')
        if ($Prefix -match '^(off|none|false|0|no)$') { $Prefix = '' }
        $source = 'env'
        if ($Prefix -and -not $IgnoreCooldown -and $cooldowns.ContainsKey($Prefix))
        {
            $Prefix = ''
            $source = 'env-cooldown'
        }
        $resolved = $true
    }
    else
    {
        $cacheFresh = $false
        if ($state -and (Get-GitMirrorStateValue $state 'checked') -and -not [bool](Get-GitMirrorStateValue $state 'failed'))
        {
            try
            {
                $checkedAt = [datetime](Get-GitMirrorStateValue $state 'checked')
                $cacheFresh = $checkedAt.AddMinutes($CacheMinutes) -gt (Get-Date)
            }
            catch { $cacheFresh = $false }
        }
        $cachedPrefix = if ($state) { ([string](Get-GitMirrorStateValue $state 'prefix')).TrimEnd('/') } else { '' }
        $cachedCooling = $cachedPrefix -and -not $IgnoreCooldown -and $cooldowns.ContainsKey($cachedPrefix)
        if (-not $Force -and $cacheFresh -and -not $cachedCooling)
        {
            $Prefix = $cachedPrefix
            $source = 'cache'
            $resolved = $true
        }
    }

    if (-not $resolved)
    {
        $rawCandidates = @()
        if ($PSBoundParameters.ContainsKey('Candidates'))
        {
            $rawCandidates = @($Candidates)
        }
        else
        {
            $rawCandidates = @(Get-GitMirrorCandidates -IncludeCooling:$IgnoreCooldown)
        }
        $candidateList = if ($rawCandidates.Count -gt 0)
        {
            @(Get-GitMirrorCandidates -Prefixes $rawCandidates -IncludeCooling)
        }
        else
        {
            @()
        }
        $available = if ($candidateList.Count -gt 0)
        {
            @(Get-GitMirrorCandidates -Prefixes $candidateList -IncludeCooling:$IgnoreCooldown)
        }
        else
        {
            @()
        }
        if ($MaxCandidates -gt 0 -and $available.Count -gt $MaxCandidates)
        {
            $available = @($available | Select-Object -First $MaxCandidates)
        }
        if ($available.Count -eq 0)
        {
            $Prefix = ''
            $source = if ($candidateList.Count -gt 0 -and -not $IgnoreCooldown) { 'cooldown' } else { 'direct' }
            $probeResults = @()
        }
        elseif (-not (Get-Command Get-FastestGithubMirror -ErrorAction Ignore))
        {
            Import-Module TestLinks -ErrorAction SilentlyContinue
        }
        if ($available.Count -gt 0 -and (Get-Command Get-FastestGithubMirror -ErrorAction Ignore))
        {
            $detail = Get-FastestGithubMirror -Mirrors $available -Force -TimeoutSec $ProbeTimeoutSec -CacheMinutes 0 -MaxCandidates $available.Count -Detailed
            $Prefix = ([string]$detail.Mirror).TrimEnd('/')
            $probeResults = @($detail.Results)
            $source = 'probe'
            foreach ($probeResult in $probeResults)
            {
                if ([bool](Get-GitMirrorStateValue $probeResult 'Ok')) { continue }
                $probeMirror = ([string](Get-GitMirrorStateValue $probeResult 'Mirror')).TrimEnd('/')
                if ([string]::IsNullOrWhiteSpace($probeMirror)) { continue }
                $probeError = [string](Get-GitMirrorStateValue $probeResult 'Error')
                if ([bool](Get-GitMirrorStateValue $probeResult 'TimedOut') -and [string]::IsNullOrWhiteSpace($probeError))
                {
                    $probeError = 'timeout'
                }
                if ([string]::IsNullOrWhiteSpace($probeError)) { $probeError = 'mirror probe failed' }
                $info = Get-GitMirrorFailureInfo -Text $probeError -ExitCode 1
                if (-not $info.IsMirrorFailure)
                {
                    $info = [pscustomobject]@{
                        IsFailure = $true
                        IsMirrorFailure = $true
                        CanFailover = $true
                        IsAuthFailure = $false
                        IsConflict = $false
                        IsLocalFailure = $false
                        Reason = 'network'
                        StatusCode = $null
                        RetryAfterSec = 0
                        Summary = $info.Summary
                        ExitCode = 1
                    }
                }
                $existing = if ($cooldowns.ContainsKey($probeMirror)) { $cooldowns[$probeMirror] } else { $null }
                $entry = New-GitMirrorCooldownEntry -Prefix $probeMirror -Info $info -ExistingEntry $existing
                if ($null -ne $entry) { $cooldowns[$probeMirror] = $entry }
            }
        }
        elseif ($available.Count -gt 0 -and (Get-Command Get-SelectedMirror -ErrorAction Ignore))
        {
            $Prefix = ([string](Get-SelectedMirror -Silent | Select-Object -First 1)).TrimEnd('/')
            $source = 'selected'
        }
        elseif ($available.Count -gt 0)
        {
            $Prefix = ''
            $source = 'direct'
        }
    }
    $Prefix = ([string]$Prefix).TrimEnd('/')
    if ($Prefix -match '^(off|none|false|0|no)$') { $Prefix = '' }
    $lines = @('# Generated by Update-GitMirrorConfig; do not edit by hand.')
    if ($Prefix)
    {
        $lines += "[url `"$Prefix/https://github.com/`"]"
        $lines += '    insteadOf = https://github.com/'
        # pushInsteadOf 的 base 不能与 insteadOf 的值相同:同值会被当成无改写而回退到 insteadOf,
        # push 就会走到镜像。用显式 :443 保留原站,同时避开 insteadOf 的前缀匹配。
        $lines += '[url "https://github.com:443/"]'
        $lines += '    pushInsteadOf = https://github.com/'
    }
    else
    {
        $lines += '# No mirror selected; fetch stays on the original URL.'
    }
    $utf8NoBom = New-Object -TypeName System.Text.UTF8Encoding -ArgumentList $false
    $tmp = $paths.Inc + '.tmp'
    [System.IO.File]::WriteAllText($tmp, (($lines -join "`n") + "`n"), $utf8NoBom)
    Move-Item -LiteralPath $tmp -Destination $paths.Inc -Force

    $root = ($RepoRoot.TrimEnd('\', '/')) -replace '\\', '/'
    $key = "includeIf.gitdir/i:$root/.path"
    $defaultInc = Join-Path $HOME '.config/git/github-mirror.inc'
    $includeTarget = if ($paths.Inc -eq $defaultInc) { '~/.config/git/github-mirror.inc' } else { $paths.Inc -replace '\\', '/' }
    $existing = @(& git config --global --get-all $key 2>$null)
    if ($existing -notcontains $includeTarget)
    {
        & git config --global --add $key $includeTarget
    }

    Write-GitMirrorState -Prefix $Prefix -Source $source -Results $probeResults -RepoRoot $RepoRoot -Failed $false -Cooldowns $cooldowns -Candidates $candidateList
    if (-not $Quiet)
    {
        $shown = if ($Prefix) { $Prefix } else { '(direct)' }
        Write-Host "Git mirror: $shown ($source)" -ForegroundColor Cyan
    }
    return [pscustomobject]@{
        Prefix    = $Prefix
        Source    = $source
        Inc       = $paths.Inc
        State     = $paths.State
        Cooldowns = $cooldowns
    }
}

function Get-GitMirrorStatus
{
    <#
    .SYNOPSIS
    只读查看当前 git 镜像前缀、缓存年龄、includeIf、最近探测结果与冷却中的镜像。
    #>
    [CmdletBinding()]
    param()
    $paths = Get-GitMirrorConfigPaths
    $state = Read-GitMirrorState
    $root = if ($state -and (Get-GitMirrorStateValue $state 'repoRoot')) { [string](Get-GitMirrorStateValue $state 'repoRoot') } else { Get-DefaultGitRepoRoot }
    $root = ($root.TrimEnd('\', '/')) -replace '\\', '/'
    $key = "includeIf.gitdir/i:$root/.path"
    $include = @(& git config --global --get-all $key 2>$null)
    $defaultInc = Join-Path $HOME '.config/git/github-mirror.inc'
    $includeTarget = if ($paths.Inc -eq $defaultInc) { '~/.config/git/github-mirror.inc' } else { $paths.Inc -replace '\\', '/' }
    $ageMinutes = $null
    if ($state -and (Get-GitMirrorStateValue $state 'checked'))
    {
        try { $ageMinutes = [math]::Round(((Get-Date) - [datetime](Get-GitMirrorStateValue $state 'checked')).TotalMinutes, 1) } catch { $ageMinutes = $null }
    }
    $now = Get-Date
    $cooldownItems = @()
    $cooldownMap = Get-GitMirrorCooldownMap -State $state
    foreach ($entry in ($cooldownMap.Values | Sort-Object { $_.prefix }))
    {
        $until = [datetime]::Parse([string]$entry.until, [System.Globalization.CultureInfo]::InvariantCulture)
        $cooldownItems += [pscustomobject]@{
            Prefix       = [string]$entry.prefix
            Until        = $until
            RemainingSec = [int][math]::Max(0, [math]::Ceiling(($until - $now).TotalSeconds))
            Failures     = [int]$entry.failures
            Reason       = [string]$entry.reason
            StatusCode   = $entry.status
            LastError    = [string]$entry.lastError
        }
    }
    [pscustomobject]@{
        Prefix      = if ($state) { [string](Get-GitMirrorStateValue $state 'prefix') } else { $null }
        Source      = if ($state) { [string](Get-GitMirrorStateValue $state 'source') } else { $null }
        AgeMinutes  = $ageMinutes
        Failed      = if ($state) { [bool](Get-GitMirrorStateValue $state 'failed') } else { $false }
        IncPath     = $paths.Inc
        IncExists   = Test-Path -LiteralPath $paths.Inc
        IncludeIf   = ($include -contains $includeTarget)
        RepoRoot    = $root
        Results     = if ($state) { @(Get-GitMirrorStateValue $state 'results') } else { @() }
        Candidates  = if ($state) { @(Get-GitMirrorStateValue $state 'candidates') } else { @() }
        Cooldowns   = @($cooldownItems)
    }
}

function Repair-GitMirrorRemoteUrls
{
    <#
    .SYNOPSIS
    把仓库 origin 及其 pushurl 中的旧镜像前缀移除,恢复为原站 URL;或用 -MirrorPrefix 更新为新镜像前缀。
    .DESCRIPTION
    读取原始 git config(不受 insteadOf 显示改写影响),旧 remote 形如 https://<镜像>/https://github.com/<owner>/<repo>.git[/]。
    默认移除嵌套镜像前缀,归一到 https://github.com/...;指定 -MirrorPrefix 时把已有镜像前缀替换为指定前缀(仅临时过渡,
    已是原站 URL 的不加前缀)。支持 -Root 指向父目录(扫描其一层子目录)或直接指向单个 git 仓库。
    除 origin fetch URL 外也清理或更新 origin.pushurl;保留非 GitHub 推送地址。
    .PARAMETER Root
    要处理的父目录或单个 git 仓库目录。默认 Windows 为 C:\repos，Linux/macOS 为 ~/repos。
    .PARAMETER MirrorPrefix
    可选；把已有镜像前缀替换为该 http(s)://host 前缀（用于旧式 remote 的临时迁移）。省略或空字符串时移除前缀。
    .EXAMPLE
    Repair-GitMirrorRemoteUrls -Root C:\repos -WhatIf
    .EXAMPLE
    Repair-GitMirrorRemoteUrls -Root C:\repos\blogs
    .EXAMPLE
    Repair-GitMirrorRemoteUrls -Root C:\repos -MirrorPrefix 'https://ghproxy.net' -WhatIf
    #>
    [CmdletBinding(SupportsShouldProcess = $true)]
    param(
        [Alias('RepoRoot', 'Path')]
        [string]$Root = '',
        [AllowEmptyString()][string]$MirrorPrefix = ''
    )
    $MirrorPrefix = ([string]$MirrorPrefix).Trim().TrimEnd('/')
    if ($MirrorPrefix -and $MirrorPrefix -notmatch '^(?i:https?://[^/\s]+)$')
    {
        throw "MirrorPrefix 必须是 http(s)://host 形式: $MirrorPrefix"
    }
    if ([string]::IsNullOrWhiteSpace($Root)) { $Root = Get-DefaultGitRepoRoot }
    $normalizeRemote = {
        param([string]$Url, [string]$NewPrefix)
        $text = ([string]$Url).Trim()
        if (-not $text) { return $text }
        $target = $null
        $current = $text
        while ($current -match '^(?i:https?://[^/]+)/(?<target>https?://github\.com/.+)$')
        {
            $target = $Matches['target'].TrimEnd('/')
            $current = $target
        }
        if ($null -eq $target) { return $text }
        if ([string]::IsNullOrWhiteSpace($NewPrefix)) { return $target }
        return ($NewPrefix.TrimEnd('/') + '/' + $target)
    }
    $rootPath = Resolve-Path -LiteralPath $Root -ErrorAction SilentlyContinue
    if (-not $rootPath) { return }
    $rootPath = $rootPath.Path
    $repos = if (Test-Path -LiteralPath (Join-Path $rootPath '.git'))
    {
        @(Get-Item -LiteralPath $rootPath)
    }
    else
    {
        @(Get-ChildItem -LiteralPath $rootPath -Directory -Force -ErrorAction SilentlyContinue |
            Where-Object { Test-Path -LiteralPath (Join-Path $_.FullName '.git') })
    }
    foreach ($repo in $repos)
    {
        $originValue = @(& git -C $repo.FullName config --get remote.origin.url 2>$null) | Select-Object -First 1
        $url = if ($null -ne $originValue) { ([string]$originValue).Trim() } else { '' }
        if ($url)
        {
            $newUrl = & $normalizeRemote $url $MirrorPrefix
            if ($newUrl -ne $url -and $PSCmdlet.ShouldProcess("$($repo.Name) origin", "set-url $newUrl"))
            {
                & git -C $repo.FullName remote set-url origin $newUrl
            }
        }
        $pushUrls = @(& git -C $repo.FullName config --get-all remote.origin.pushurl 2>$null)
        if ($pushUrls.Count -gt 0)
        {
            $newPushUrls = @()
            $changed = $false
            foreach ($pushUrl in $pushUrls)
            {
                $rawPush = ([string]$pushUrl).Trim()
                if (-not $rawPush) { continue }
                $fixedPush = & $normalizeRemote $rawPush $MirrorPrefix
                if ($fixedPush -ne $rawPush) { $changed = $true }
                $newPushUrls += $fixedPush
            }
            if ($changed -and $PSCmdlet.ShouldProcess("$($repo.Name) origin.pushurl", 'update mirror prefix'))
            {
                & git -C $repo.FullName config --unset-all remote.origin.pushurl 2>$null
                foreach ($pushUrl in ($newPushUrls | Select-Object -Unique))
                {
                    & git -C $repo.FullName config --add remote.origin.pushurl $pushUrl
                }
            }
        }
    }
}

function Invoke-GitMirrorProcess
{
    # 运行 git 并捕获 UTF-8 stdout/stderr,供镜像失败分类、回放与回退。
    param([string[]]$Arguments)
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $gitCommand = Get-Command git -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    $gitPath = if ($gitCommand) { $gitCommand.Source } else { 'git' }
    $psi.FileName = $gitPath
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.WorkingDirectory = (Get-Location).ProviderPath
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.StandardOutputEncoding = [System.Text.Encoding]::UTF8
    $psi.StandardErrorEncoding = [System.Text.Encoding]::UTF8
    if ($PSVersionTable.PSVersion.Major -ge 6)
    {
        foreach ($arg in $Arguments) { $psi.ArgumentList.Add([string]$arg) }
    }
    else
    {
        $quoted = foreach ($arg in $Arguments)
        {
            $text = [string]$arg
            if ($text.Length -eq 0) { '""'; continue }
            if ($text -notmatch '[\s"]') { $text; continue }
            $escaped = [regex]::Replace($text, '(\\*)"', '$1$1\"')
            $escaped = [regex]::Replace($escaped, '(\\+)$', '$1$1')
            '"' + $escaped + '"'
        }
        $psi.Arguments = $quoted -join ' '
    }
    $process = [System.Diagnostics.Process]::Start($psi)
    try
    {
        $errTask = $process.StandardError.ReadToEndAsync()
        $stdout = $process.StandardOutput.ReadToEnd()
        $process.WaitForExit()
        $stderr = $errTask.Result
        return [pscustomobject]@{
            Output = $stdout
            Error = $stderr
            ExitCode = $process.ExitCode
        }
    }
    finally
    {
        $process.Dispose()
    }
}

function Write-GitMirrorCapturedOutput
{
    param([string]$Output, [string]$ErrorText)
    if (-not [string]::IsNullOrEmpty($Output)) { Write-Output ($Output.TrimEnd("`r", "`n")) }
    if (-not [string]::IsNullOrEmpty($ErrorText)) { [Console]::Error.Write($ErrorText) }
}

function Get-GitCloneDestination
{
    param([string[]]$GitArgs)
    $list = @($GitArgs)
    $workDir = (Get-Location).ProviderPath
    $cloneIndex = -1
    for ($i = 0; $i -lt $list.Count; $i++)
    {
        $arg = [string]$list[$i]
        if ($arg -eq '-C' -and ($i + 1) -lt $list.Count)
        {
            $workDir = [string]$list[$i + 1]
            $i++
            continue
        }
        if ($arg -in @('-c', '--git-dir', '--work-tree', '--namespace', '--config-env'))
        {
            $i++
            continue
        }
        if ($arg -eq 'clone') { $cloneIndex = $i; break }
    }
    if ($cloneIndex -lt 0) { return $null }
    $valueOptions = @(
        '--depth', '--branch', '-b', '--config', '-c', '--origin', '-o', '--template',
        '--reference', '--reference-if-able', '--separate-git-dir', '--filter', '--jobs', '-j',
        '--server-option', '--upload-pack', '-u', '--shallow-since', '--shallow-exclude',
        '--recurse-submodules', '--bundle-uri', '--ref-format', '--revision'
    )
    $positional = @()
    for ($i = $cloneIndex + 1; $i -lt $list.Count; $i++)
    {
        $arg = [string]$list[$i]
        if ($arg -eq '--')
        {
            for ($j = $i + 1; $j -lt $list.Count; $j++) { $positional += [string]$list[$j] }
            break
        }
        if ($arg -match '^--[a-z0-9-]+=')
        {
            continue
        }
        if ($arg -in $valueOptions)
        {
            $i++
            continue
        }
        if ($arg.StartsWith('-')) { continue }
        $positional += $arg
    }
    if ($positional.Count -lt 1) { return $null }
    if ($positional.Count -ge 2)
    {
        $destination = $positional[1]
    }
    else
    {
        $source = $positional[0].TrimEnd('/')
        $leaf = ($source -split '[/\\]')[-1]
        $leaf = $leaf -replace '\.git$', ''
        if ([string]::IsNullOrWhiteSpace($leaf)) { return $null }
        $destination = $leaf
    }
    if (-not [System.IO.Path]::IsPathRooted($destination))
    {
        $destination = Join-Path $workDir $destination
    }
    try { return [System.IO.Path]::GetFullPath($destination) }
    catch { return $null }
}

function gitm
{
    <#
    .SYNOPSIS
    git 包装:fetch/pull/clone 前按 TTL 检查镜像缓存,失败时按退避状态自动切换候选或直连。
    .DESCRIPTION
    普通 git 命令读 includeIf 缓存;本函数在网络型子命令前补一次有界测速刷新。
    镜像失败(429/403/5xx/网络/超时)会记录冷却并按指数退避跳过,429 不等待 Retry-After,
    随后自动换下一候选或直连重试(默认最多 3 次尝试,可用 $env:PsGithubMirrorMaxAttempts 调整);
    冲突与本地错误不重试。clone 失败会清理本次新建的半成品目录;fetch/pull 不改写 remote URL。
    .EXAMPLE
    gitm fetch origin
    .EXAMPLE
    gitm pull --ff-only
    #>
    [CmdletBinding()]
    param(
        [Parameter(ValueFromRemainingArguments = $true)][string[]]$GitArgs
    )
    $sub = $null
    $i = 0
    $argCount = @($GitArgs).Count
    while ($i -lt $argCount)
    {
        $arg = [string]$GitArgs[$i]
        if ($arg -in @('-C', '-c', '--git-dir', '--work-tree', '--namespace', '--config-env')) { $i += 2; continue }
        if ($arg -match '^--(git-dir|work-tree|namespace|config-env)=')
        {
            $i += 1
            continue
        }
        if ($arg -eq '--')
        {
            if (($i + 1) -lt $argCount) { $sub = [string]$GitArgs[$i + 1] }
            break
        }
        if ($arg -notmatch '^-')
        {
            $sub = $arg
            break
        }
        $i++
    }
    if ($sub -notin @('fetch', 'pull', 'clone'))
    {
        & git @GitArgs
        return
    }

    $maxAttempts = Get-GitMirrorCooldownSetting -Name 'PsGithubMirrorMaxAttempts' -DefaultValue 3
    if ($maxAttempts -lt 1) { $maxAttempts = 1 }
    $paths = Get-GitMirrorConfigPaths
    $state = Read-GitMirrorState
    $stale = $true
    if ($state -and (Get-GitMirrorStateValue $state 'checked'))
    {
        try
        {
            $stale = ([datetime](Get-GitMirrorStateValue $state 'checked')).AddMinutes(10) -lt (Get-Date) -or [bool](Get-GitMirrorStateValue $state 'failed')
        }
        catch { $stale = $true }
    }
    if ($stale -or -not (Test-Path -LiteralPath $paths.Inc))
    {
        Update-GitMirrorConfig -Force -Quiet | Out-Null
    }

    $cloneDest = $null
    $cloneDestExisted = $false
    if ($sub -eq 'clone')
    {
        $cloneDest = Get-GitCloneDestination -GitArgs $GitArgs
        if ($cloneDest) { $cloneDestExisted = Test-Path -LiteralPath $cloneDest }
    }

    $attempt = 0
    while ($true)
    {
        $attempt++
        $state = Read-GitMirrorState
        $activePrefix = if ($state) { ([string](Get-GitMirrorStateValue $state 'prefix')).TrimEnd('/') } else { '' }
        $oldPrompt = $env:GIT_TERMINAL_PROMPT
        if ($activePrefix) { $env:GIT_TERMINAL_PROMPT = '0' }
        try
        {
            $result = Invoke-GitMirrorProcess -Arguments $GitArgs
        }
        finally
        {
            $env:GIT_TERMINAL_PROMPT = $oldPrompt
        }
        $code = [int]$result.ExitCode
        if ($code -eq 0)
        {
            if ($state -and [bool](Get-GitMirrorStateValue $state 'failed')) { Set-GitMirrorStateFailed -Failed $false }
            if ($activePrefix -and (Get-Command Clear-GitMirrorCooldown -ErrorAction Ignore)) { Clear-GitMirrorCooldown -Prefix $activePrefix | Out-Null }
            Write-GitMirrorCapturedOutput -Output ([string]$result.Output) -ErrorText ([string]$result.Error)
            $global:LASTEXITCODE = 0
            return
        }
        $errorText = (([string]$result.Output + "`n" + [string]$result.Error).Trim())
        $info = Get-GitMirrorFailureInfo -Text $errorText -ExitCode $code
        if ($sub -eq 'clone' -and $cloneDest -and -not $cloneDestExisted -and (Test-Path -LiteralPath $cloneDest))
        {
            Remove-Item -LiteralPath $cloneDest -Recurse -Force -ErrorAction SilentlyContinue
        }
        $canRetry = ($attempt -lt $maxAttempts) -and $activePrefix -and [bool]$info.CanFailover
        if ($sub -eq 'clone' -and (-not $cloneDest -or $cloneDestExisted)) { $canRetry = $false }
        if (-not $canRetry)
        {
            if (-not $info.IsConflict -and -not $info.IsLocalFailure) { Set-GitMirrorStateFailed -Failed $true }
            Write-GitMirrorCapturedOutput -Output ([string]$result.Output) -ErrorText ([string]$result.Error)
            $global:LASTEXITCODE = $code
            return
        }
        if ($info.IsMirrorFailure)
        {
            $record = Register-GitMirrorFailure -Prefix $activePrefix -Info $info
            $coolText = if ($record -and $record.CooldownSec -gt 0) { "，冷却 $($record.CooldownSec)s 至 $($record.CooldownUntil.ToString('HH:mm:ss'))" } else { '' }
            Write-Warning ("镜像 $activePrefix 请求失败（$($info.Reason)$coolText）：$($info.Summary)；切换备用线路重试。")
            Update-GitMirrorConfig -Force -Quiet | Out-Null
        }
        else
        {
            Write-Warning ("经镜像 $activePrefix 获取失败（$($info.Reason)）：$($info.Summary)；改为直连重试。")
            Update-GitMirrorConfig -Prefix '' -Quiet | Out-Null
        }
        $newState = Read-GitMirrorState
        $newPrefix = if ($newState) { ([string](Get-GitMirrorStateValue $newState 'prefix')).TrimEnd('/') } else { '' }
        if ($newPrefix -eq $activePrefix)
        {
            Set-GitMirrorStateFailed -Failed $true
            Write-GitMirrorCapturedOutput -Output ([string]$result.Output) -ErrorText ([string]$result.Error)
            $global:LASTEXITCODE = $code
            return
        }
    }
}
