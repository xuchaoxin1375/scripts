<# 
.SYNOPSIS
部署CxxuPsModules

.DESCRIPTION

这里会尝试通过在线仓库导入 Deploy-GitForWindows 模块,会引入一些外部命令;
如果本地调整此脚本时,注意在线仓库中的版本可能不是最新的.
也可以考虑用本地导入的方式暂时代替默认的导入在线版本.
.NOTES
本文件保留 UTF-8 BOM:Windows PowerShell 5.1 会把无 BOM 的含中文脚本按 ANSI 代码页解码而解析报错,
所以不要为了在线执行而删 BOM。在线执行时 irm 会把该 BOM 解码成 U+FEFF 留在字符串开头,
使首行 <# 块注释失效(表现为 "参数列表中缺少参量"),须先裁掉再 iex:
PS> iex ((irm '<此文件的在线地址>').TrimStart([char]0xFEFF))
或者先落盘再执行(保留完整中文与参数;必须用 -OutFile,用 ">" 在 5.1 会写出 UTF-16 双 BOM 而解析失败):
PS> irm '<此文件的在线地址>' -OutFile ~/dcp.ps1; ~/dcp.ps1 -Light
本地开发测试(未推送到远程时,用本地最新代码测试部署效果):
在仓库目录中直接运行此脚本并加 -Dev 即可,不拉取远程代码
PS> C:/repos/scripts/PS/Deploy/Deploy-CxxuPsModules.ps1 -Dev -Light -Verbose

默认行为:目标目录已存在时尝试更新:git 部署默认 fetch + reset --hard 对齐远端,
需要保留本地改动时加 -SafeUpdate;离线包部署先备份旧目录再重新下载最新包。
目录不存在时可用 git 时优先镜像克隆,克隆失败自动回退离线包。默认不安装 PowerShell 7,
需要时显式加 -InstallPwsh7。脚本启动时会先放行当前进程的执行策略,必要时把用户级
执行策略从 Restricted/AllSigned 调为 RemoteSigned。
本地调试(不碰真实环境,产物落用户下载目录,失败或加 -KeepSandbox 时保留):
PS> C:/repos/scripts/PS/Deploy/Deploy-CxxuPsModules.ps1 -Sandbox -Mode FromPackage -KeepSandbox
PS> C:/repos/scripts/PS/Deploy/Deploy-CxxuPsModules.ps1 -Sandbox -Mode Default -PackagePath ./scripts-main.zip
需要经代理加速 GitHub 时传 -Proxy http://127.0.0.1:7897(或设置 HTTPS_PROXY/HTTP_PROXY,-NoProxy 忽略代理):
代理生效时优先经代理直连 GitHub 原站,镜像作为备用;代理只作用于本次执行,不写入 remote URL。
批量修复旧仓库的嵌套镜像 remote(不部署、不 fetch、不改工作区)可传 -RepairRemotes,
先加 -RepairDryRun 预览;扫描目录用 -RepairRoot 指定,默认取 RepoPath 的上级目录。
#>
[CmdletBinding()]
param(
    # 仓库源(默认 github+加速;gitee 对远程脚本执行误报拦截,已弃用,仅保留兼容)
    [validateSet('gitee', 'github')]
    $RepoSource = 'github',
    # 下载加速镜像:默认 gh-proxy,$env:PsGithubMirror 可覆盖;git clone 与 raw/包下载都用它
    [Alias('Mirror')]
    $GithubMirror = $(if ($env:PsGithubMirror) { ([string]$env:PsGithubMirror).TrimEnd('/') } else { 'https://gh-proxy.org' }),
    # 本次拉取/下载使用的 HTTP(S) 代理(如 http://127.0.0.1:7897);未指定时读取 HTTPS_PROXY/HTTP_PROXY/ALL_PROXY
    [string]$Proxy = '',
    # 本次忽略 -Proxy 与代理环境变量(Git 显式清空代理配置;PowerShell Web 下载仍可能使用系统代理)
    [switch]$NoProxy,
    # 适用于开发(维护调整)的测试模式(用本地最新代码,不拉远程;仓库根自动从脚本位置推导)
    [switch]$Dev,
    $DevRoot = '',
    [switch]$Force,
    # 已有 git 部署时保留本地改动：不 reset --hard，只快进；有未提交改动且落后时跳过
    [switch]$SafeUpdate,
    # 只批量修复旧镜像 remote：扫描 -RepairRoot 下仓库的 origin/pushurl，不部署、不 fetch、不改工作区
    [switch]$RepairRemotes,
    # -RepairRemotes 的扫描目录；默认取 -RepoPath 的上级目录，未指定 -RepoPath 时为 <系统盘>/repos
    [string]$RepairRoot = '',
    # 仅预览 -RepairRemotes 将修改的 remote，不写入
    [switch]$RepairDryRun,
    # 仓库解压或克隆的目标目录(默认 $env:SystemDrive\repos\scripts)
    $RepoPath = '',
    # 写入 PSModulePath 的模块根目录(默认 <RepoPath>\PS)
    $NewPsPath = '',
    # 轻量部署(仅 Windows PowerShell 5.1):免 git(走离线包下载),落 PSModulePath + 写 5.1 专属 profile,
    # 新开 powershell.exe 即用(B 档交互可用,见 Feature-Guide §13)。默认就不装 pwsh,本开关保留兼容。
    [switch]$Light,
    # 可选:部署完成后安装 PowerShell 7 portable(默认不装,避免只想要 5.1 的机器被强制拉 100MB+)
    [switch]$InstallPwsh7,
    # 部署模式:Default 自动(本地包→git 克隆→离线包);FromPackage 强制离线包;FromRemoteGit 强制克隆
    [ValidateSet('Default', 'FromPackage', 'FromRemoteGit')]
    $Mode = 'Default',
    # 本地包路径(可选):Default 模式下优先使用,便于用当前仓库打的 zip 离线测试
    $PackagePath = '',
    # 本地调试:用户下载目录下的独立目录部署,不改环境变量、不装 git/pwsh、不写 profile;默认成功后清理
    [switch]$Sandbox,
    # 本地调试:保留沙箱目录(失败时也会保留),便于检查解压/克隆结果
    [switch]$KeepSandbox
)
function Get-CxxuDeployProxyUrl
{
    param(
        [string]$Proxy = '',
        [switch]$NoProxy
    )
    if ($NoProxy) { return '' }
    if (-not [string]::IsNullOrWhiteSpace($Proxy)) { return $Proxy.Trim() }
    foreach ($name in @('HTTPS_PROXY', 'https_proxy', 'HTTP_PROXY', 'http_proxy', 'ALL_PROXY', 'all_proxy'))
    {
        $value = [Environment]::GetEnvironmentVariable($name)
        if (-not [string]::IsNullOrWhiteSpace($value)) { return ([string]$value).Trim() }
    }
    return ''
}

function Format-CxxuProxyDisplay
{
    param([string]$ProxyUrl = '')
    if ([string]::IsNullOrWhiteSpace($ProxyUrl)) { return '未使用' }
    try
    {
        $uri = [System.Uri]$ProxyUrl
        if ($uri.UserInfo)
        {
            return ($ProxyUrl -replace [regex]::Escape($uri.UserInfo + '@'), '***@')
        }
    }
    catch
    {
        return $ProxyUrl
    }
    return $ProxyUrl
}

function Get-CxxuGitProxyArguments
{
    param(
        [string]$ProxyUrl = '',
        [switch]$NoProxy
    )
    if ($NoProxy)
    {
        # 显式清空通用与按主机配置的代理，避免进程继承的代理环境变量或旧 git proxy 配置继续生效
        return @(
            '-c', 'http.proxy=',
            '-c', 'https.proxy=',
            '-c', 'http.https://github.com.proxy=',
            '-c', 'http.https://gitee.com.proxy='
        )
    }
    if ([string]::IsNullOrWhiteSpace($ProxyUrl)) { return @() }
    return @('-c', "http.proxy=$ProxyUrl", '-c', "https.proxy=$ProxyUrl")
}

function ConvertTo-CxxuMirrorFreeUrl
{
    param([string]$Url = '')
    $text = ([string]$Url).Trim()
    if ([string]::IsNullOrWhiteSpace($text)) { return '' }
    $current = $text
    while ($current -match '^(?i)https?://[^/\s]+/(?<target>https?://github\.com/.+)$')
    {
        $current = $Matches['target'].TrimEnd('/')
    }
    return $current
}

function Get-CxxuScriptsUrlPlatform
{
    param([string]$Url = '')
    if ($Url -match '^(?i)https?://gitee\.com/xuchaoxin1375/scripts(?:\.git)?/?$') { return 'gitee' }
    if ($Url -match '^(?i)https?://github\.com/xuchaoxin1375/scripts(?:\.git)?/?$') { return 'github' }
    return ''
}

function Repair-CxxuScriptsRemote
{
    param([string]$RepoPath)
    $canonical = @{
        github = 'https://github.com/xuchaoxin1375/scripts.git'
        gitee  = 'https://gitee.com/xuchaoxin1375/scripts.git'
    }
    $originRaw = [string](& git -C $RepoPath config --get remote.origin.url 2>$null)
    $origin = $originRaw.Trim()
    if ($origin)
    {
        $rewritten = ConvertTo-CxxuMirrorFreeUrl -Url $origin
        $platform = Get-CxxuScriptsUrlPlatform -Url $rewritten
        if ($platform)
        {
            $desired = $canonical[$platform]
            if ($origin -ne $desired)
            {
                & git -C $RepoPath remote set-url origin $desired
                if ($LASTEXITCODE -eq 0)
                {
                    Write-Host "已归一 origin：$origin -> $desired" -ForegroundColor Yellow
                }
            }
        }
    }
    $pushUrls = @(& git -C $RepoPath config --get-all remote.origin.pushurl 2>$null |
        Where-Object { -not [string]::IsNullOrWhiteSpace($_) } |
        ForEach-Object { ([string]$_).Trim() })
    if ($pushUrls.Count -gt 0)
    {
        $normalizedPush = @()
        foreach ($pushUrl in $pushUrls)
        {
            $rewritten = ConvertTo-CxxuMirrorFreeUrl -Url $pushUrl
            $pushPlatform = Get-CxxuScriptsUrlPlatform -Url $rewritten
            if ($pushPlatform) { $rewritten = $canonical[$pushPlatform] }
            if ($rewritten -and ($normalizedPush -notcontains $rewritten)) { $normalizedPush += $rewritten }
        }
        if (($pushUrls -join "`n") -ne ($normalizedPush -join "`n"))
        {
            & git -C $RepoPath config --unset-all remote.origin.pushurl 2>$null
            foreach ($pushUrl in $normalizedPush)
            {
                & git -C $RepoPath config --add remote.origin.pushurl $pushUrl
            }
            Write-Host "已归一 pushurl：$($pushUrls -join ', ') -> $($normalizedPush -join ', ')" -ForegroundColor Yellow
        }
    }
    $currentOrigin = ([string](& git -C $RepoPath config --get remote.origin.url 2>$null)).Trim()
    $currentPlatform = ''
    if ($currentOrigin)
    {
        $currentPlatform = Get-CxxuScriptsUrlPlatform -Url (ConvertTo-CxxuMirrorFreeUrl -Url $currentOrigin)
    }
    return [pscustomobject]@{
        Origin   = $currentOrigin
        Platform = $currentPlatform
    }
}
function Invoke-CxxuGitRemoteRepair
{
    param(
        [Parameter(Mandatory)]
        [string]$RepoPath,
        [switch]$DryRun
    )
    $changes = @()
    $origin = [string](& git -C $RepoPath config --local --get remote.origin.url 2>$null | Select-Object -First 1)
    $origin = $origin.Trim()
    if ($origin)
    {
        $newOrigin = ConvertTo-CxxuMirrorFreeUrl -Url $origin
        if ($newOrigin -and $newOrigin -ne $origin)
        {
            $changes += [pscustomobject]@{
                Repo = $RepoPath
                Key  = 'remote.origin.url'
                Old  = $origin
                New  = $newOrigin
            }
            if (-not $DryRun)
            {
                & git -C $RepoPath config --local remote.origin.url $newOrigin 2>$null | Out-Null
                if ($LASTEXITCODE -ne 0)
                {
                    Write-Warning "修改 origin 失败：$RepoPath"
                }
            }
        }
    }
    $pushUrls = @(& git -C $RepoPath config --local --get-all remote.origin.pushurl 2>$null |
        Where-Object { -not [string]::IsNullOrWhiteSpace($_) } |
        ForEach-Object { ([string]$_).Trim() })
    if ($pushUrls.Count -gt 0)
    {
        $newPushUrls = @()
        foreach ($pushUrl in $pushUrls)
        {
            $rewritten = ConvertTo-CxxuMirrorFreeUrl -Url $pushUrl
            if ($rewritten -and ($newPushUrls -notcontains $rewritten))
            {
                $newPushUrls += $rewritten
            }
        }
        $pushChanged = ($newPushUrls.Count -ne $pushUrls.Count) -or (($pushUrls -join "`n") -ne ($newPushUrls -join "`n"))
        if ($pushChanged)
        {
            if ($newPushUrls.Count -eq $pushUrls.Count)
            {
                for ($i = 0; $i -lt $pushUrls.Count; $i++)
                {
                    if ($pushUrls[$i] -ne $newPushUrls[$i])
                    {
                        $changes += [pscustomobject]@{
                            Repo = $RepoPath
                            Key  = 'remote.origin.pushurl'
                            Old  = $pushUrls[$i]
                            New  = $newPushUrls[$i]
                        }
                    }
                }
            }
            else
            {
                $changes += [pscustomobject]@{
                    Repo = $RepoPath
                    Key  = 'remote.origin.pushurl'
                    Old  = ($pushUrls -join ', ')
                    New  = ($newPushUrls -join ', ')
                }
            }
            if (-not $DryRun)
            {
                & git -C $RepoPath config --local --unset-all remote.origin.pushurl 2>$null | Out-Null
                if ($LASTEXITCODE -ne 0)
                {
                    Write-Warning "清除旧 pushurl 失败：$RepoPath"
                }
                else
                {
                    foreach ($pushUrl in $newPushUrls)
                    {
                        & git -C $RepoPath config --local --add remote.origin.pushurl $pushUrl 2>$null | Out-Null
                        if ($LASTEXITCODE -ne 0)
                        {
                            Write-Warning "写入 pushurl 失败：$RepoPath"
                        }
                    }
                }
            }
        }
    }
    return $changes
}
function Invoke-CxxuRepairRemotes
{
    param(
        [Parameter(Mandatory)]
        [string]$Root,
        [switch]$DryRun
    )
    if (-not (Test-Path -LiteralPath $Root -PathType Container))
    {
        throw "扫描目录不存在或不是目录：$Root"
    }
    if (-not (Get-Command git -ErrorAction SilentlyContinue))
    {
        throw '未找到 git 命令，无法修复 remote。'
    }
    if (Test-Path -LiteralPath (Join-Path $Root '.git'))
    {
        $repos = @($Root)
    }
    else
    {
        $repos = @(Get-ChildItem -LiteralPath $Root -Directory -Force -ErrorAction Stop |
            Sort-Object -Property Name |
            Where-Object { Test-Path -LiteralPath (Join-Path $_.FullName '.git') } |
            ForEach-Object { $_.FullName })
    }
    $allChanges = @()
    foreach ($repo in $repos)
    {
        $changes = @(Invoke-CxxuGitRemoteRepair -RepoPath $repo -DryRun:$DryRun)
        foreach ($change in $changes)
        {
            $repoName = Split-Path -Leaf $change.Repo
            if ($DryRun)
            {
                Write-Host "[dry-run] $repoName $($change.Key): $($change.Old) -> $($change.New)"
            }
            else
            {
                Write-Host "$repoName $($change.Key): $($change.Old) -> $($change.New)" -ForegroundColor Yellow
            }
            $allChanges += $change
        }
    }
    if ($allChanges.Count -eq 0)
    {
        Write-Host '未发现需要修复的旧镜像 remote。' -ForegroundColor Green
    }
    elseif ($DryRun)
    {
        Write-Host "预览：将修改 $($allChanges.Count) 条配置（未写入）。无 fetch、不改工作区、不推送。" -ForegroundColor Cyan
    }
    else
    {
        Write-Host "已修改 $($allChanges.Count) 条配置。无 fetch、不改工作区、不推送。" -ForegroundColor Green
    }
    return $allChanges
}
if ($Force -and $SafeUpdate)
{
    throw '-Force（备份后重装）与 -SafeUpdate（保留本地改动的更新）不能同时使用。'
}
if ($RepairDryRun -or -not [string]::IsNullOrWhiteSpace($RepairRoot))
{
    if (-not $RepairRemotes)
    {
        throw '-RepairRoot / -RepairDryRun 只能与 -RepairRemotes 一起使用。'
    }
}
if ($RepairRemotes)
{
    $repairConflicts = @()
    foreach ($name in @('RepoSource', 'GithubMirror', 'Proxy', 'NoProxy', 'Dev', 'DevRoot', 'Force', 'SafeUpdate', 'Light', 'InstallPwsh7', 'Mode', 'PackagePath', 'NewPsPath', 'Sandbox', 'KeepSandbox'))
    {
        if ($PSBoundParameters.ContainsKey($name)) { $repairConflicts += "-$name" }
    }
    if ($repairConflicts.Count -gt 0)
    {
        throw "-RepairRemotes 与部署参数互斥：$($repairConflicts -join ', ')。只保留 -RepairRemotes、-RepairRoot、-RepairDryRun（-RepoPath 可用于推导默认扫描目录）。"
    }
    $repairRootResolved = $RepairRoot
    if ([string]::IsNullOrWhiteSpace($repairRootResolved))
    {
        if (-not [string]::IsNullOrWhiteSpace($RepoPath))
        {
            $repairRootResolved = Split-Path -Parent $RepoPath
        }
        if ([string]::IsNullOrWhiteSpace($repairRootResolved))
        {
            $repairRootResolved = Join-Path $env:SystemDrive 'repos'
        }
    }
    $null = Invoke-CxxuRepairRemotes -Root $repairRootResolved -DryRun:$RepairDryRun
    return
}
# 预先放行脚本执行:本脚本会落盘并执行 dgw/dp7 等下载脚本,执行策略过严会直接中断
try
{
    if ((Get-ExecutionPolicy -Scope Process) -notin @('Bypass', 'Unrestricted'))
    {
        Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force -ErrorAction Stop
    }
}
catch
{
    Write-Warning "设置执行策略(Process)失败:$($_.Exception.Message)"
}
try
{
    if (-not $Sandbox)
    {
        $userPolicy = Get-ExecutionPolicy -Scope CurrentUser
        if ($userPolicy -in @('Restricted', 'AllSigned'))
        {
            Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned -Force -ErrorAction Stop
            Write-Host '已将当前用户的执行策略调整为 RemoteSigned。' -ForegroundColor Yellow
        }
    }
}
catch
{
    Write-Verbose "设置执行策略(CurrentUser)失败:$($_.Exception.Message)"
}
# 本地调试:使用独立沙箱目录(优先用户下载目录),跑完不碰真实环境
$sandboxRoot = $null
if ($Sandbox)
{
    if ($InstallPwsh7)
    {
        Write-Warning '沙箱模式不安装 PowerShell 7,已忽略 -InstallPwsh7。'
        $InstallPwsh7 = $false
    }
    if (-not [string]::IsNullOrWhiteSpace($RepoPath) -or -not [string]::IsNullOrWhiteSpace($NewPsPath))
    {
        Write-Warning '沙箱模式使用独立的沙箱目录,已忽略 -RepoPath/-NewPsPath。'
    }
    # 沙箱根目录:优先用户下载目录(便于查看/保留),取不到再回退系统临时目录
    $sandboxBase = $null
    try
    {
        # 从资源管理器登记项取实际下载目录,兼容 OneDrive/自定义重定向
        $downloadsReg = Get-ItemProperty -LiteralPath 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders' -Name '{374DE290-123F-4565-9164-39C4925E467B}' -ErrorAction Stop
        $sandboxBase = [Environment]::ExpandEnvironmentVariables([string]$downloadsReg.'{374DE290-123F-4565-9164-39C4925E467B}')
    }
    catch
    {
        $sandboxBase = $null
    }
    if ([string]::IsNullOrWhiteSpace($sandboxBase) -or -not (Test-Path -LiteralPath $sandboxBase -PathType Container))
    {
        $sandboxBase = Join-Path $home 'Downloads'
    }
    if (-not (Test-Path -LiteralPath $sandboxBase -PathType Container))
    {
        # 下载目录不可用时退回系统临时目录,保证沙箱模式始终可跑
        $sandboxBase = [IO.Path]::GetTempPath()
    }
    $sandboxRoot = Join-Path $sandboxBase ("CxxuPsModules-Sandbox-" + (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + [guid]::NewGuid().ToString('N').Substring(0, 6))
    Write-Host "[Sandbox] target: $sandboxRoot" -ForegroundColor Cyan
}
$mirrorDisplay = if ([string]::IsNullOrWhiteSpace($GithubMirror)) { '未使用(直连)' } else { $GithubMirror }
$proxyUrl = Get-CxxuDeployProxyUrl -Proxy $Proxy -NoProxy:$NoProxy
$proxyDisplay = Format-CxxuProxyDisplay -ProxyUrl $proxyUrl
Write-Host "[Deploy-CxxuPsModules] 开始部署:仓库来源 ${RepoSource},下载镜像 ${mirrorDisplay},代理 ${proxyDisplay}" -ForegroundColor Cyan
# 导入 Deploy-GitForWindows 命令(适合独立部署用户使用),分开放置确保灵活性
# Light 模式免 git,跳过导入(其尾部会直接执行安装,不跳过就装上了)
if ($Light -or $Sandbox)
{
    Write-Host '[Deploy-CxxuPsModules] 轻量/沙箱模式:跳过 Deploy-GitForWindows。'
}
elseif ($Dev)
{
    # 开发模式:用本地最新代码,不拉远程(仓库根从脚本位置自动推导:PS/Deploy 上两级)
    if ([string]::IsNullOrWhiteSpace($DevRoot))
    {
        $DevRoot = Split-Path (Split-Path $PSScriptRoot -Parent) -Parent
    }
    $devDgw = Join-Path $DevRoot 'PS/Deploy/Deploy-GitForWindows.ps1'
    if (Test-Path -LiteralPath $devDgw)
    {
        Write-Host "[Deploy-CxxuPsModules] 开发模式:使用本地脚本 [$devDgw] ..." -ForegroundColor Yellow
        . $devDgw -RepoSource $RepoSource -Dev -DevRoot $DevRoot -GithubMirror $GithubMirror
    }
    else
    {
        Write-Warning "已要求开发模式,但本地文件 [$devDgw] 不存在,回退到远程版本。"
        $Dev = $false
    }
}
if (!$Light -and !$Dev -and !$Sandbox -and (Get-Command git -ErrorAction SilentlyContinue))
{
    Write-Host '[Deploy-CxxuPsModules] 已检测到 Git,跳过 Deploy-GitForWindows。' -ForegroundColor Yellow
}
elseif (!$Light -and !$Dev -and !$Sandbox)
{
    # 正式版(github 走加速前缀,gitee 直连;raw 一律用 raw.githubusercontent 形式)
    # 有代理时优先直连原站(经代理),镜像作为备用;无代理时保持镜像优先、直连回退
    $mirrorPrefix = if ($RepoSource -eq 'github') { ([string]$GithubMirror).TrimEnd('/') } else { '' }
    if ($RepoSource -eq 'github')
    {
        $dgwRaw = 'https://raw.githubusercontent.com/xuchaoxin1375/scripts/refs/heads/main/PS/Deploy/Deploy-GitForWindows.ps1'
        $dgwUrls = @()
        if ($proxyUrl)
        {
            $dgwUrls += $dgwRaw
            if ($mirrorPrefix) { $dgwUrls += "$mirrorPrefix/$dgwRaw" }
        }
        else
        {
            if ($mirrorPrefix) { $dgwUrls += "$mirrorPrefix/$dgwRaw" }
            $dgwUrls += $dgwRaw
        }
    }
    else
    {
        $dgwRaw = 'https://gitee.com/xuchaoxin1375/scripts/raw/main/PS/Deploy/Deploy-GitForWindows.ps1'
        $dgwUrls = @($dgwRaw)
    }
    $dgwUrls = @($dgwUrls | Select-Object -Unique)
    Write-Host "拉取Deploy-GitForWindows 命令(按顺序尝试):$($dgwUrls -join ' , ')..."
    # 用 -OutFile 直存原始字节:5.1 的 ">" 会把内容写成 UTF-16,叠加内容自带的 BOM 变成双 BOM,脚本随即解析失败
    $dgwDownloaded = $false
    $dgwErrors = @()
    foreach ($dgwUrl in $dgwUrls)
    {
        try
        {
            if ($proxyUrl)
            {
                Invoke-RestMethod $dgwUrl -OutFile (Join-Path $HOME 'dgw.ps1') -TimeoutSec 60 -Proxy $proxyUrl -ErrorAction Stop
            }
            else
            {
                Invoke-RestMethod $dgwUrl -OutFile (Join-Path $HOME 'dgw.ps1') -TimeoutSec 60 -ErrorAction Stop
            }
            $dgwDownloaded = $true
            break
        }
        catch
        {
            $dgwErrors += "$dgwUrl : $($_.Exception.Message)"
            Write-Warning "下载 Deploy-GitForWindows 失败($dgwUrl)：$($_.Exception.Message)"
        }
    }
    if (-not $dgwDownloaded)
    {
        throw "下载 Deploy-GitForWindows 失败：$($dgwErrors -join '；')"
    }
    # 兼容旧版 dgw(尚未声明 -GithubMirror):有参数才透传,没有就只传 RepoSource
    $dgwCmd = Get-Command ~/dgw.ps1 -ErrorAction SilentlyContinue
    if ($dgwCmd -and $dgwCmd.Parameters.ContainsKey('GithubMirror'))
    {
        ~/dgw.ps1 -RepoSource $RepoSource -GithubMirror $GithubMirror -Verbose
    }
    else
    {
        ~/dgw.ps1 -RepoSource $RepoSource -Verbose
    }
}

function Get-CxxuPsModulesDllFingerprint
{
    <#
    .SYNOPSIS
    计算仓库内 CxxuPredictor 两套 dll 的指纹，用于判断更新是否涉及活件同步。
    #>
    param(
        [Parameter(Mandatory)]
        [string]$RepoPath
    )
    $paths = @(
        (Join-Path $RepoPath 'PS/CxxuPredictor/CxxuPredictor.dll'),
        (Join-Path $RepoPath 'PS/CxxuPredictor/ps51/CxxuPredictor.dll')
    )
    $hashes = @($paths | ForEach-Object {
        if (Test-Path -LiteralPath $_)
        {
            (Get-FileHash -LiteralPath $_ -Algorithm SHA256).Hash
        }
        else
        {
            ''
        }
    })
    return ($hashes -join '|')
}

function Update-CxxuPsModulesRepo
{
    <#
    .SYNOPSIS
    更新已存在的 CxxuPsModules git 仓库。

    .DESCRIPTION
    默认 fetch 后执行 reset --hard 对齐远端，本地未提交改动和本地提交都会被丢弃。
    加 -SafeUpdate 改为只做快进：本地有已跟踪文件的未提交改动时先核对远端，
    有落后就跳过并保留改动；工作区干净时才快进，无法快进时报告原因。

    .PARAMETER RepoPath
    已存在的仓库目录。

    .PARAMETER RepoSource
    仓库源，用于 origin 拉取失败后构造直连地址。

    .PARAMETER GithubMirror
    GitHub 加速前缀；仅 RepoSource 为 github 时参与备用地址。

    .PARAMETER Proxy
    本次 Git 网络操作使用的 HTTP(S) 代理；未指定时读取 HTTPS_PROXY/HTTP_PROXY/ALL_PROXY。

    .PARAMETER NoProxy
    本次忽略 -Proxy 与代理环境变量；Git 操作显式清空代理配置，PowerShell Web 下载仍可能使用系统代理。

    .PARAMETER SafeUpdate
    安全更新：不执行 reset --hard，不丢弃本地改动与本地提交。
    #>
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)]
        [string]$RepoPath,
        [ValidateSet('gitee', 'github')]
        [string]$RepoSource = 'github',
        [string]$GithubMirror = '',
        [string]$Proxy = '',
        [switch]$NoProxy,
        [switch]$SafeUpdate
    )

    $result = [pscustomobject]@{
        Success = $false
        Updated = $false
        Branch  = ''
        Behind  = 0
    }

    if (-not (Get-Command git -ErrorAction SilentlyContinue))
    {
        Write-Warning '未找到 git，无法更新已有仓库；可加 -Force 备份旧目录后重新部署。'
        return $result
    }
    $gitDir = Join-Path $RepoPath '.git'
    if (-not (Test-Path -LiteralPath $gitDir))
    {
        Write-Warning "目录 [$RepoPath] 不是 git 仓库，无法原地更新。"
        return $result
    }
    if ((Test-Path -LiteralPath (Join-Path $gitDir 'rebase-merge')) -or
        (Test-Path -LiteralPath (Join-Path $gitDir 'rebase-apply')) -or
        (Test-Path -LiteralPath (Join-Path $gitDir 'MERGE_HEAD')))
    {
        Write-Warning '仓库处于未完成的 rebase/merge 状态；请先处理完冲突再更新。'
        return $result
    }

    $branch = [string](& git -C $RepoPath rev-parse --abbrev-ref HEAD 2>$null)
    if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($branch) -or $branch -eq 'HEAD')
    {
        $branch = 'main'
    }
    $branch = $branch.Trim()

    $dirtyLines = @(& git -C $RepoPath status --porcelain --untracked-files=no 2>$null |
        Where-Object { -not [string]::IsNullOrWhiteSpace($_) })
    $dirtyCount = $dirtyLines.Count

    $proxyUrl = Get-CxxuDeployProxyUrl -Proxy $Proxy -NoProxy:$NoProxy
    $gitProxyArgs = @(Get-CxxuGitProxyArguments -ProxyUrl $proxyUrl -NoProxy:$NoProxy)
    $proxyHint = if ($proxyUrl) { "，代理：$(Format-CxxuProxyDisplay -ProxyUrl $proxyUrl)" } elseif ($NoProxy) { '，已禁用代理参数' } else { '' }

    Write-Host "检测到已有 git 部署，尝试更新：$RepoPath（分支 $branch）" -ForegroundColor Cyan
    if ($SafeUpdate)
    {
        if ($dirtyCount -gt 0)
        {
            Write-Host "本地有 $dirtyCount 个已跟踪文件未提交；-SafeUpdate 不会重置，只核对远端。" -ForegroundColor Yellow
        }
    }
    elseif ($dirtyCount -gt 0)
    {
        Write-Warning "本地有 $dirtyCount 个已跟踪文件未提交；若远端有新提交，默认更新会 reset --hard 丢弃这些改动；需要保留时改用 -SafeUpdate。"
    }

    # 旧版部署/更新可能把镜像前缀写进 origin/pushurl；先归一到原站地址，避免过期镜像继续拦截拉取动作
    $remoteInfo = Repair-CxxuScriptsRemote -RepoPath $RepoPath
    $storedOrigin = [string]$remoteInfo.Origin
    $originPlatform = [string]$remoteInfo.Platform
    if ([string]::IsNullOrWhiteSpace($storedOrigin))
    {
        $desiredOrigin = if ($RepoSource -eq 'gitee') { 'https://gitee.com/xuchaoxin1375/scripts.git' } else { 'https://github.com/xuchaoxin1375/scripts.git' }
        & git -C $RepoPath remote add origin $desiredOrigin 2>$null
        if ($LASTEXITCODE -eq 0)
        {
            $storedOrigin = $desiredOrigin
            $originPlatform = $RepoSource
            Write-Host "已补充标准 origin：$desiredOrigin" -ForegroundColor Yellow
        }
    }
    $effectiveSource = if ($originPlatform) { $originPlatform } else { $RepoSource }
    $canonicalGithub = 'https://github.com/xuchaoxin1375/scripts.git'
    $canonicalGitee = 'https://gitee.com/xuchaoxin1375/scripts.git'
    $directStoredUrl = if ($effectiveSource -eq 'gitee') { $canonicalGitee } else { $canonicalGithub }
    # GitHub 直连显式使用 443 端口形式，绕过全局 includeIf/insteadOf 对 https://github.com/ 的镜像改写
    $directFetchUrl = if ($effectiveSource -eq 'github') { 'https://github.com:443/xuchaoxin1375/scripts.git' } else { $canonicalGitee }
    $mirror = if ($effectiveSource -eq 'github') { ([string]$GithubMirror).TrimEnd('/') } else { '' }

    $fetchSources = @()
    if (-not $originPlatform -and $storedOrigin)
    {
        $fetchSources += @{ Url = $storedOrigin; Label = '自定义 origin' }
    }
    $mirrorSource = $null
    if ($mirror)
    {
        $mirrorSource = @{ Url = "$mirror/$directStoredUrl"; Label = "镜像 $mirror" }
    }
    $directSource = @{
        Url   = $directFetchUrl
        Label = if ($effectiveSource -eq 'gitee') { '直连 gitee' } else { '直连 GitHub' }
    }
    # 显式代理或代理环境变量生效时，优先直连原站（经代理），避免过期镜像先失败；无代理时保持镜像优先
    if ($proxyUrl)
    {
        $fetchSources += $directSource
        if ($mirrorSource) { $fetchSources += $mirrorSource }
    }
    else
    {
        if ($mirrorSource) { $fetchSources += $mirrorSource }
        $fetchSources += $directSource
    }
    $uniqueSources = @()
    $seenSource = @{}
    foreach ($source in $fetchSources)
    {
        if ($null -eq $source -or [string]::IsNullOrWhiteSpace([string]$source.Url)) { continue }
        $key = ([string]$source.Url).ToLowerInvariant()
        if ($seenSource.ContainsKey($key)) { continue }
        $seenSource[$key] = $true
        $uniqueSources += $source
    }

    $fetchRef = ''
    $fetchOk = $false
    $fetchSourceLabel = ''
    foreach ($source in $uniqueSources)
    {
        $fetchArgs = @($gitProxyArgs) + @('-C', $RepoPath, 'fetch', '--quiet', [string]$source.Url, $branch)
        & git @fetchArgs 2>$null
        $fetchExit = $LASTEXITCODE
        if ($fetchExit -eq 0)
        {
            # 统一用 FETCH_HEAD，避免依赖自定义/缺失的 remote-tracking refspec；同时核对本次 fetch 确实产出提交
            $fetchTip = [string](& git -C $RepoPath rev-parse --verify FETCH_HEAD 2>$null)
            if ($LASTEXITCODE -eq 0 -and -not [string]::IsNullOrWhiteSpace($fetchTip))
            {
                $fetchRef = 'FETCH_HEAD'
                $fetchOk = $true
                $fetchSourceLabel = [string]$source.Label
                break
            }
        }
        Write-Verbose "获取失败（$($source.Label)）：$($source.Url)"
    }
    if (-not $fetchOk)
    {
        Write-Warning "获取远端更新失败（已尝试 $($uniqueSources.Count) 条线路$proxyHint）；请检查网络、镜像、代理或凭据后重试。需要重装时加 -Force。"
        return $result
    }
    Write-Verbose "获取线路：$fetchSourceLabel$proxyHint"

    $behind = 0
    $behindText = [string](& git -C $RepoPath rev-list --count "HEAD..$fetchRef" 2>$null)
    if ($LASTEXITCODE -eq 0 -and $behindText -match '^\s*(\d+)\s*$')
    {
        $behind = [int]$Matches[1]
    }
    $ahead = 0
    $aheadText = [string](& git -C $RepoPath rev-list --count "$fetchRef..HEAD" 2>$null)
    if ($LASTEXITCODE -eq 0 -and $aheadText -match '^\s*(\d+)\s*$')
    {
        $ahead = [int]$Matches[1]
    }
    $result.Branch = $branch
    $result.Behind = $behind

    if ($behind -eq 0)
    {
        Write-Host "仓库已是远端最新（获取线路：$fetchSourceLabel）。" -ForegroundColor Green
        $result.Success = $true
        return $result
    }

    if (-not $SafeUpdate -and $ahead -gt 0)
    {
        Write-Warning "本地领先远端 $ahead 个提交，reset --hard 会一并丢弃；需要保留时改用 -SafeUpdate。"
    }

    if ($SafeUpdate -and $dirtyCount -gt 0)
    {
        Write-Warning "远端有 $behind 个新提交，但本地有未提交改动；已跳过更新（未重置）。提交或 git stash 后重试。"
        return $result
    }

    if ($SafeUpdate)
    {
        & git -C $RepoPath merge --ff-only $fetchRef 2>&1 | ForEach-Object { Write-Host $_ }
        if ($LASTEXITCODE -ne 0)
        {
            Write-Warning '快进失败（可能有本地提交或冲突）；请手动处理，或确认丢弃本地改动后加 -Force 重装。'
            return $result
        }
        Write-Host "仓库已安全更新（$behind 个新提交，获取线路：$fetchSourceLabel）。" -ForegroundColor Green
        $result.Success = $true
        $result.Updated = $true
        return $result
    }

    & git -C $RepoPath reset --hard $fetchRef 2>&1 | ForEach-Object { Write-Host $_ }
    if ($LASTEXITCODE -ne 0)
    {
        Write-Warning '对齐远端失败（文件可能被占用或权限不足）。'
        return $result
    }
    Write-Host "仓库已强制对齐远端（$behind 个新提交，获取线路：$fetchSourceLabel）。" -ForegroundColor Green
    $result.Success = $true
    $result.Updated = $true
    return $result
}

function Deploy-CxxuPsModules
{
    <# 
    .SYNOPSIS
    一键部署CxxuPsModules，将此模块集推荐的自动加载工作添加到powershell的配置文件$profile中
    .DESCRIPTION
    部署方案有多种,可以自动操作,如果失败,可以尝试分步骤操作
    此脚本部署的模块为windows适配,调用了.Net API,其他平台部署可能会出错或不适用
    目标目录已存在时默认尝试更新:git 部署先 fetch 再 reset --hard 对齐远端(会丢弃
    本地未提交改动与本地提交);需要保留本地改动时加 -SafeUpdate,它只快进并在有冲突
    风险时跳过。离线包部署会先备份旧目录,再重新下载最新包。重装仍使用 -Force。
    默认不安装 PowerShell 7;需要时加 -InstallPwsh7。可用 git 时优先用镜像克隆,
    克隆失败(例如直连 github 被重置)会自动回退到离线包下载。未安装 Git 时会提示选择:
    安装 Git 后克隆,或直接下载仓库压缩包;克隆过程会显示实时进度。
    .PARAMETER Mode
    选择部署模式:Default 优先使用 -PackagePath 指定的本地包,没有则尝试镜像克隆,克隆失败再下载离线包;
    FromPackage 重新下载离线包后安装(不使用 -PackagePath);FromRemoteGit 只从远程仓库克隆(要求已安装 git)。
    .PARAMETER GithubMirror
    下载加速镜像,默认 https://gh-proxy.org;用于 git clone、raw 脚本与离线包下载。
    .PARAMETER Proxy
    本次 git clone/fetch 与 raw/离线包下载使用的 HTTP(S) 代理;未指定时读取
    HTTPS_PROXY/HTTP_PROXY/ALL_PROXY(兼容小写)。代理生效时优先经代理直连 GitHub 原站,
    镜像作为备用;代理仅作用于本次执行,不写入 remote URL 或全局 git 配置。
    .PARAMETER NoProxy
    本次忽略 -Proxy 与代理环境变量;Git 操作显式清空代理配置,PowerShell Web 下载仍可能使用系统代理。
    .PARAMETER SafeUpdate
    已有 git 部署时只做安全更新:不执行 reset --hard,保留本地未提交改动与本地提交;
    有未提交改动且远端有更新时跳过。与 -Force(备份后重装)互斥。
    .PARAMETER InstallPwsh7
    部署完成后安装 PowerShell 7 portable;默认关闭,只想要 Windows PowerShell 5.1 的机器不必下载。
    .PARAMETER Sandbox
    本地调试模式:在用户下载目录下建独立沙箱目录部署(下载目录不可用时回退系统临时目录),
    不改环境变量、不装 git/pwsh、不写 profile;成功后默认清理。
    .PARAMETER KeepSandbox
    本地调试时保留沙箱目录,便于检查解压/克隆结果;失败时无论是否指定都会保留。
    .PARAMETER PackagePath
    本地 zip 包路径;默认模式下优先使用,配合 -Sandbox 可在不通网时快速回归。
    .EXAMPLE
    直接调用,不是用参数:首次部署安装;已有部署则尝试更新
    deploy-CxxuPsModules
    .EXAMPLE
    已有 git 部署,保留本地未提交改动与本地提交
    deploy-CxxuPsModules -SafeUpdate
    .EXAMPLE
    轻量部署(仅 Windows PowerShell 5.1,免 git):无 git 时不提示安装,直走离线包下载;
    改写 5.1 专属 profile,新开 powershell.exe 跑 init 即用
    deploy-CxxuPsModules -Light -Verbose
    .EXAMPLE
    需要完整功能时显式安装 PowerShell 7
    deploy-CxxuPsModules -InstallPwsh7 -Verbose
    .EXAMPLE
    本地调试:在用户下载目录下建沙箱部署,不改真实环境;用本地 zip 包可完全离线回归
    deploy-CxxuPsModules -Sandbox -Mode Default -PackagePath ./scripts-main.zip -KeepSandbox
    .EXAMPLE
    使用在线方案,从默认的gitee/github(要求预先安装Git软件)
    PS C:\Users\cxxu > deploy-CxxuPsModules -Mode FromRemoteGit -RepoPath C:/TestPsM -Verbose
    Mode:Clone From Remote repository:[gitee]
    VERBOSE: https://gitee.com/xuchaoxin1375/scripts.git
    VERBOSE: C:/TestPsM
    Cloning into 'C:/TestPsM'...
    remote: Enumerating objects: 430, done.
    remote: Counting objects: 100% (238/238), done.
    remote: Compressing objects: 100% (206/206), done.
    remote: Total 430 (delta 72), reused 82 (delta 1), pack-reused 192
    Receiving objects: 100% (430/430), 1004.73 KiB | 659.00 KiB/s, done.
    Resolving deltas: 100% (80/80), done.

    Name         Value
    ----         -----
    PsModulePath C:\TestPsM\PS
                C:\Users\cxxu\Desktop\TestPsy\PS
                C:\Users\cxxu\scoop\modules
                
    .EXAMPLE
    从远程的Github仓库下载zip包,并解压到指定目录(如果本地已经有包,则优先使用本地的包)
    
    PS C:\Users\cxxu\scoop\apps\powershell\current> deploy-CxxuPsModules -Mode FromPackage -RepoPath C:/TestDirPs -PackagePath $home/desktop  -Verbose
    VERBOSE: Downloading https://codeload.github.com/xuchaoxin1375/scripts/zip/refs/heads/main to C:\Users\cxxu/Downloads/CxxuPsModules/scripts-2024-09-19--09-05-42.zip
    VERBOSE: Requested HTTP/1.1 GET with 0-byte payload
    VERBOSE: Received HTTP/1.1 response of content type application/zip of unknown size
    VERBOSE: File Name: scripts-2024-09-19--09-05-42.zip
    Mode:Expanding local pacakge:[C:\Users\cxxu/Downloads/CxxuPsModules/scripts-2024-09-19--09-05-42.zip]
    C:\TestDirPs\scripts-main C:/TestDirPs/scripts
    VERBOSE: Performing the operation "Remove Directory" on target "C:\TestDirPs\scripts-main".

    Name         Value
    ----         -----
    PsModulePath C:/TestDirPs\PS
                C:\Users\cxxu\scoop\modules

    #>
    [CmdletBinding(SupportsShouldProcess = $true, ConfirmImpact = 'High')]
    param(
        # 模块集所在仓库的存放目录(这个目录不一定是git clone下来的仓库目录,也可以是从本地包解压到对应位置的目录)
        $RepoPath = "$env:systemdrive\repos\scripts",
        # 添加到环境变量中的路径
        $NewPsPath = "$RepoPath\PS",
        
        [ValidateSet('gitee', 'github')]
        $RepoSource = 'github',
        # 如果使用从包安装的方案,需要指定包的位置,这里的路径是包文件路径,而不是包文件所在目录
        #和从远程仓库克隆有多个来源可选一样,下载离线包也有多种选择,同样是github可以直接下载,但是速度慢或者下不动,
        # 而gitee等仓库平台需要登录,条件允许的话,登录下载快,成功率高
        $PackagePath = "$home/Downloads/CxxuPsModules/scripts*.zip",
        
        # default 自动切换策略(优先尝试从本地包安装,如果失败,则尝试从远程仓库克隆)
        [ValidateSet('Default', 'FromPackage', 'FromRemoteGit')]
        $Mode = 'Default', 
        [switch]$Force,
        # 已有 git 部署时保留本地改动：不 reset --hard，只快进；有未提交改动且落后时跳过
        [switch]$SafeUpdate,
        # 下载加速镜像:显式指定时不测速、不弹窗;为空则回退脚本级参数/环境变量
        [Alias('Mirror')]
        $GithubMirror = '',
        # 本次拉取/下载使用的 HTTP(S) 代理;为空时读取代理环境变量
        [string]$Proxy = '',
        # 本次忽略代理参数与环境变量(Git 清空代理配置;Web 下载可能仍用系统代理)
        [switch]$NoProxy,
        # 轻量部署(仅 Windows PowerShell 5.1):无 git 时不提示安装,直走离线包;改写 5.1 profile
        [switch]$Light,
        # 可选:安装 PowerShell 7 portable(默认不装)
        [switch]$InstallPwsh7,
        # 本地调试:临时目录部署,结尾只校验并清理/保留,不写环境变量与 profile
        [switch]$Sandbox,
        [switch]$KeepSandbox
    )
    if ($Force -and $SafeUpdate)
    {
        throw '-Force（备份后重装）与 -SafeUpdate（保留本地改动的更新）不能同时使用。'
    }
    # 显式传入 -PackagePath 时，非 git 自动更新优先使用该包；否则重新下载最新包
    $hasExplicitPackage = $PSBoundParameters.ContainsKey('PackagePath')
    # 函数参数为空时继承脚本级默认值(直接调用函数也能拿到同一镜像)
    if ([string]::IsNullOrWhiteSpace($GithubMirror))
    {
        $GithubMirror = $script:GithubMirror
    }
    $GithubMirror = ([string]$GithubMirror).TrimEnd('/')
    $proxyUrl = Get-CxxuDeployProxyUrl -Proxy $Proxy -NoProxy:$NoProxy
    $proxyDisplay = Format-CxxuProxyDisplay -ProxyUrl $proxyUrl
    $gitProxyArgs = @(Get-CxxuGitProxyArguments -ProxyUrl $proxyUrl -NoProxy:$NoProxy)
    if ($Sandbox)
    {
        # 沙箱不安装任何持久组件
        $InstallPwsh7 = $false
    }
    # 沙箱把离线包也放在沙箱目录,不混入常规包目录或用户指定的包目录
    $packageDirectory = if ($Sandbox) { Join-Path $RepoPath 'packages' } else { "$home/Downloads/CxxuPsModules" }

    # 打印此函数的所有参数极其取值,方便用户排查问题
    $params = [pscustomobject]@{
        RepoPath     = $RepoPath
        NewPsPath    = $NewPsPath
        Source       = $RepoSource
        PackagePath  = $PackagePath
        Mode         = $Mode
        Force        = $Force
        SafeUpdate   = $SafeUpdate
        GithubMirror = $GithubMirror
        Proxy        = $proxyDisplay
    }
    Write-Verbose "check deploy params (by user):"
    $PSBoundParameters | Format-Table
    Write-Verbose "check deploy params (full:user and default):"
    $params | Format-Table

    $isContinue = $PSCmdlet.ShouldProcess("$env:UserName@$env:COMPUTERNAME", 'Deploy or update CxxuPsModules')
    if ($isContinue)
    {
        # 用户选择继续执行
        Write-Host '正在部署或更新 CxxuPsModules...'
    }
    else
    {
        #用户取消继续执行
        # 向用户展示调用语法
        Get-Command Deploy-CxxuPsModules -Syntax
        # 退出执行
        return 
    }

    # if ($host.Version.Major -lt 7)
    # {
    #     Write-Warning 'Please use powershell7 use full feature of the CxxuPsModules!' 
    # }
    
    # 路径准备：目录已存在时默认尝试更新；-Force 仍为备份后重装
    $repoReady = $false
    $updatedExisting = $false
    $updateApplied = $false
    $freshPackageOnUpdate = $false
    $dllBefore = Get-CxxuPsModulesDllFingerprint -RepoPath $RepoPath
    if (Test-Path -LiteralPath $RepoPath)
    {
        if ($Force)
        {
            # Rename-Item 的 -NewName 只能是叶子名,不能带路径分隔符
            $backupName = "$([IO.Path]::GetFileName($RepoPath)).bak.$((Get-Date).ToString('yyyy-MM-dd--HH-mm-ss'))"
            Write-Host "目标目录已存在,按 -Force 将其改名为 [$backupName],然后重新部署。" -ForegroundColor Yellow
            Rename-Item -Path $RepoPath -NewName $backupName
            New-Item -ItemType Directory -Path $RepoPath | Out-Null
        }
        elseif ($script:Dev)
        {
            # -Dev 明确要求不拉远端，已有目录保持原样，只继续后续环境配置
            Write-Host '开发模式：已有目标目录，跳过自动更新，直接使用当前目录内容。' -ForegroundColor Yellow
            $repoReady = $true
        }
        elseif (Test-Path -LiteralPath (Join-Path $RepoPath '.git'))
        {
            $update = Update-CxxuPsModulesRepo -RepoPath $RepoPath -RepoSource $RepoSource -GithubMirror $GithubMirror -Proxy $Proxy -NoProxy:$NoProxy -SafeUpdate:$SafeUpdate
            if (-not $update.Success)
            {
                return $false
            }
            $repoReady = $true
            $updatedExisting = $true
            $updateApplied = [bool]$update.Updated
        }
        else
        {
            if ($SafeUpdate)
            {
                Write-Warning '检测到离线包部署（没有 .git）；-SafeUpdate 只适用于 git 部署，已取消。请确认后加 -Force 备份重装。'
                return $false
            }
            $backupName = "$([IO.Path]::GetFileName($RepoPath)).bak.$((Get-Date).ToString('yyyy-MM-dd--HH-mm-ss'))"
            Write-Host "检测到离线包部署（没有 .git）；默认更新会将其改名为 [$backupName]，然后重新下载最新离线包。" -ForegroundColor Yellow
            Rename-Item -Path $RepoPath -NewName $backupName
            New-Item -ItemType Directory -Path $RepoPath | Out-Null
            $updatedExisting = $true
            $updateApplied = $true
            $freshPackageOnUpdate = $true
        }
    }

    # 定义代码下载安装模式片段
    # 模式1:从远程Git仓库克隆(镜像优先,失败再直连,最后交给调用方回退离线包)
    $RemoteGitCloneScript = { 
        Write-Host "部署方式:从远程仓库克隆(来源:$RepoSource)" -ForegroundColor cyan
        $GitCmdAvailability = Get-Command git -ErrorAction SilentlyContinue
        if (!$GitCmdAvailability)
        {
            throw 'Git 不可用。请先安装 Git,或改用离线包(-Mode FromPackage 或 -PackagePath)。'
        }
        $canonicalUrl = "https://${RepoSource}.com/xuchaoxin1375/scripts.git"
        $directCloneUrl = if ($RepoSource -eq 'github') { 'https://github.com:443/xuchaoxin1375/scripts.git' } else { $canonicalUrl }
        $mirrorCloneUrl = ''
        if ($RepoSource -eq 'github' -and -not [string]::IsNullOrWhiteSpace($GithubMirror))
        {
            $mirrorCloneUrl = "$GithubMirror/$canonicalUrl"
        }
        $cloneUrls = @()
        # 代理生效时优先经代理直连原站,镜像作备用;无代理时保持镜像优先、直连回退
        if ($proxyUrl)
        {
            $cloneUrls += $directCloneUrl
            if ($mirrorCloneUrl) { $cloneUrls += $mirrorCloneUrl }
        }
        else
        {
            if ($mirrorCloneUrl) { $cloneUrls += $mirrorCloneUrl }
            $cloneUrls += $directCloneUrl
        }
        $cloneUrls = @($cloneUrls | Select-Object -Unique)
        Write-Verbose "RepoPath: $RepoPath"

        foreach ($url in $cloneUrls)
        {
            # git 支持指定一个不存在的目录作为克隆目的地址;失败残留的目录先清掉再试下一个源
            if (Test-Path -LiteralPath $RepoPath)
            {
                if (Test-Path -LiteralPath (Join-Path $RepoPath 'PS'))
                {
                    return $true
                }
                Remove-Item -LiteralPath $RepoPath -Recurse -Force -ErrorAction SilentlyContinue
            }
            Write-Host "正在从 [$url] 克隆仓库(首次克隆需要下载整个仓库,请稍候)..." -ForegroundColor cyan
            # --progress:git 在输出被重定向时默认不打印进度,需要显式打开;逐行转成字符串再转发,
            # 既保留实时进度,又避免 5.1 把 git 的 stderr 当成红色错误刷屏
            $progressState = @{}
            $cloneArgs = @($gitProxyArgs) + @('clone', '--progress', '--recursive', '--depth', '1', '--shallow-submodules', $url, $RepoPath)
            & git @cloneArgs 2>&1 | ForEach-Object {
                # 进度行用 \r 原地刷新,重定向后可能挤在同一条记录里,只取最后一段
                $parts = @("$_" -split "`r" | Where-Object { $_.Trim() })
                if ($parts.Count -gt 0)
                {
                    $line = $parts[-1].TrimEnd()
                    # 百分比进度每 10% 才输出一行,避免刷屏;其余信息(分支、错误等)原样输出
                    if ($line -match '^(?<stage>.+?):\s+(?<pct>\d+)%')
                    {
                        $stage = $Matches['stage']
                        $percent = [int]$Matches['pct']
                        $lastPercent = if ($progressState.ContainsKey($stage)) { $progressState[$stage] } else { -1 }
                        if ($percent -eq 100 -or $percent -ge $lastPercent + 10)
                        {
                            Write-Host "  $line"
                            $progressState[$stage] = $percent
                        }
                    }
                    else
                    {
                        Write-Host "  $line"
                    }
                }
            }
            $gitExitCode = $LASTEXITCODE
            if ($gitExitCode -eq 0 -and (Test-Path -LiteralPath (Join-Path $RepoPath 'PS')))
            {
                # 镜像/直连绕过地址只用于本次 clone;remote.origin.url 始终保存标准原站地址,避免今后的拉取被过期镜像绑定
                & git -C $RepoPath remote set-url origin $canonicalUrl
                if ($LASTEXITCODE -eq 0)
                {
                    Write-Host "已设置标准 origin：$canonicalUrl" -ForegroundColor Yellow
                }
                else
                {
                    Write-Warning "克隆成功但设置标准 origin 失败(退出码 $LASTEXITCODE)；当前 origin 为 [$url]。"
                }
                return $true
            }
            Write-Warning "从 [$url] 克隆失败(退出码 $gitExitCode),尝试下一个下载源..."
        }
        return $false
    }
    $LocalScript = {
        Write-Host "部署方式:解压本地离线包 [$PackagePath]" -ForegroundColor Green
        # $RepoPathParentDir = Split-Path $RepoPath -Parent
        # 指定要解压到的目录,如果不存在Expand-archive会自动创建相应的目录
        # 获取本地已下载的可用的最新版本
        #利用Desceding将最新的排在前面
        $packagePattern = $PackagePath
        $files = Get-ChildItem $packagePattern -ErrorAction SilentlyContinue | Sort-Object -Property LastWriteTime -Descending 
        $PackagePath = @($files)[0]
        if (-not $PackagePath)
        {
            throw "No package matched [$packagePattern]."
        }
        # 解压到合适的目录下
        Expand-Archive -Path $PackagePath -DestinationPath $RepoPath -Force
        
        $rawPath = Get-ChildItem "$RepoPath/scripts*" -Directory | Select-Object -First 1
        if (-not $rawPath)
        {
            throw "Package [$PackagePath] does not contain a scripts-* directory."
        }
        $newPath = "$RepoPath/scripts"

        Write-Host '解压完成,正在整理目录结构...' -ForegroundColor cyan

        # 用 -Force 连隐藏文件(.gitattributes/.gitignore)一起搬,避免解压后的仓库缺文件
        Get-ChildItem -LiteralPath $rawPath -Force | Move-Item -Destination $RepoPath -Force
        #移除空目录(如果上述步骤顺利的话)
        Remove-Item $rawPath -Recurse -Force -Confirm:$false #如果非空,会警报用户
        # Rename-Item $rawPath $newPath -Verbose
        if (-not (Test-Path -LiteralPath (Join-Path $RepoPath 'PS')))
        {
            throw "Package [$PackagePath] was expanded but [$RepoPath/PS] is still missing."
        }
        return $true
    }
    # 重新准备空目录:上一次克隆/解压失败可能留下半成品,直接覆盖会撞目录
    $ResetRepoPath = {
        if (Test-Path -LiteralPath $RepoPath)
        {
            Remove-Item -LiteralPath $RepoPath -Recurse -Force -ErrorAction SilentlyContinue
        }
        New-Item -ItemType Directory -Path $RepoPath -Force | Out-Null
    }
    if ($freshPackageOnUpdate)
    {
        # 非 git 自动更新默认重新下载最新包；显式 -PackagePath 或 -Mode 时尊重用户选择
        if (-not $hasExplicitPackage -and -not $PSBoundParameters.ContainsKey('Mode'))
        {
            $Mode = 'FromPackage'
        }
        Write-Host "离线包更新方式:$Mode" -ForegroundColor Cyan
    }
    if (-not $repoReady -and $Mode -eq 'Default')
    {
        # 本地包优先(有则省一次网络);损坏/解压失败时继续走 git 或重新下载
        if ((Test-Path $PackagePath))
        {
            Write-Verbose "已找到本地离线包,优先使用本地包..."
            try
            {
                & $LocalScript | Out-Null
            }
            catch
            {
                Write-Warning "本地离线包部署失败($($_.Exception.Message)),改为克隆或重新下载。"
                & $ResetRepoPath
            }
        }

        if (-not (Test-Path -LiteralPath (Join-Path $RepoPath 'PS')))
        {
            $GitAvailability = Get-Command git -ErrorAction SilentlyContinue
            if (!$GitAvailability)
            {
                if ($Light -or $Sandbox)
                {
                    Write-Host '未检测到 Git;当前为轻量/沙箱模式,跳过安装,直接下载离线包。' -ForegroundColor cyan
                }
                else
                {
                    # 让用户在“安装 git”和“直接下压缩包”之间明确选择,并说明各自的后果
                    Write-Host '未检测到 Git,请选择继续方式:' -ForegroundColor Yellow
                    Write-Host '  1) 安装 Git,然后用克隆方式部署(默认;安装包较大,通常需要 1 分钟左右)'
                    Write-Host '  2) 不安装 Git,直接下载仓库压缩包(约 4 MB,解压后部署;下载会走镜像加速)'
                    $GitChoice = Read-Host '请输入 1 或 2,直接回车使用 1'
                    $InstallGit = [string]::IsNullOrWhiteSpace($GitChoice) -or $GitChoice -match '^\s*(1|y|yes)\s*$'
                    if ($InstallGit)
                    {
                        # 正常模式下 dgw 是以脚本方式执行的,其内部函数不会留在当前作用域;
                        # 有函数就直调,没有就重新执行已下载的 dgw.ps1(同样先检查 git)
                        if (Get-Command Deploy-GitForwindows -ErrorAction SilentlyContinue)
                        {
                            Deploy-GitForwindows -mirror $GithubMirror -Verbose
                        }
                        elseif (Test-Path -LiteralPath ~/dgw.ps1)
                        {
                            $dgwCmd = Get-Command ~/dgw.ps1 -ErrorAction SilentlyContinue
                            if ($dgwCmd -and $dgwCmd.Parameters.ContainsKey('GithubMirror'))
                            {
                                & ~/dgw.ps1 -RepoSource $RepoSource -GithubMirror $GithubMirror -Verbose
                            }
                            else
                            {
                                & ~/dgw.ps1 -RepoSource $RepoSource -Verbose
                            }
                        }
                        else
                        {
                            Write-Warning '未找到 Deploy-GitForWindows 脚本,跳过 Git 安装。'
                        }
                    }
                    else
                    {
                        Write-Host '已选择不安装 Git,改为下载仓库压缩包。' -ForegroundColor Cyan
                    }
                }
                #重新计算Git是否可用
                $GitAvailability = Get-Command git -ErrorAction SilentlyContinue
                if (!$GitAvailability -and !$Light -and !$Sandbox)
                {
                    Write-Host 'Git 目前仍不可用,改为下载仓库压缩包。' -ForegroundColor Cyan
                }
            }
            # 根据用户是否有git，调用不同的方案
            if ($GitAvailability)
            {
                #装有Git的用户使用此方案;克隆失败(如直连 github 被重置)自动回退离线包
                $cloned = & $RemoteGitCloneScript
                if (-not $cloned)
                {
                    Write-Warning 'Git 克隆在所有源上都失败,回退到离线包。'
                    & $ResetRepoPath
                    $PackagePath = Get-CxxuPsModulePackage -Silent:$true -Directory $packageDirectory -Proxy $Proxy -NoProxy:$NoProxy
                    & $LocalScript | Out-Null
                }
            }
            else
            {


                #没有Git且不想安装git的用户使用此方案(前面检测过了没有本地包,git又不可用,所以从云端仓库clone代码)
                # Light 模式 -Silent:不弹窗选源,直走 codeload + 中央镜像
                & $ResetRepoPath
                $PackagePath = Get-CxxuPsModulePackage -Silent:($Light -or $Sandbox) -Directory $packageDirectory -Proxy $Proxy -NoProxy:$NoProxy
                & $LocalScript | Out-Null
            } 
        }
    }
    elseif (-not $repoReady -and $Mode -eq 'FromPackage')
    {
        # 自动调用默认的下载行为
        # 您也可以手动调用Get-CxxuPsModulePackage下载包到指定位置,然后通过外部传递包的目录
        & $ResetRepoPath
        $PackagePath = Get-CxxuPsModulePackage -Silent:($Light -or $Sandbox) -Directory $packageDirectory -Proxy $Proxy -NoProxy:$NoProxy
        & $LocalScript | Out-Null
    }
    elseif (-not $repoReady -and $Mode -eq 'FromRemoteGit')
    {
        $cloned = & $RemoteGitCloneScript
        if (-not $cloned)
        {
            & $ResetRepoPath
            throw 'Git clone failed from all sources. Check network or use -Mode FromPackage.'
        }
    }

    if (-not (Test-Path -LiteralPath (Join-Path $RepoPath 'PS')))
    {
        throw "目标目录 [$RepoPath] 缺少 PS 子目录,部署/更新未完成。"
    }

    # 更新后只提示活件同步,不自动改 ~/.cxxu/bin(避免覆盖本地自编译版本)
    $dllChanged = $false
    if ($updatedExisting)
    {
        $dllAfter = Get-CxxuPsModulesDllFingerprint -RepoPath $RepoPath
        $dllChanged = $dllBefore -ne $dllAfter
    }
    $completionVerb = if ($updatedExisting)
    {
        if ($updateApplied) { '更新完成' } else { '已是最新' }
    }
    else
    {
        '部署完成'
    }
    $liveVersionHint = if ($updatedExisting -and $dllChanged)
    {
        '检测到 CxxuPredictor 仓库 dll 有变化：重新打开终端后运行 Deploy-CompletionStack（或 Update-ReposesConfiged）同步活件；纯文本变更重开终端即可。'
    }
    else
    {
        ''
    }
 
    if ($Sandbox)
    {
        $hasDeploy = Test-Path -LiteralPath (Join-Path $NewPsPath 'Deploy/Deploy.psd1')
        $hasInit = Test-Path -LiteralPath (Join-Path $NewPsPath 'Init/Init.psd1')
        $hasGitAttr = Test-Path -LiteralPath (Join-Path $RepoPath '.gitattributes')
        $result = [pscustomobject]@{
            RepoPath      = $RepoPath
            NewPsPath     = $NewPsPath
            Mode          = $Mode
            DeployManifest = $hasDeploy
            InitManifest  = $hasInit
            GitAttributes = $hasGitAttr
            Kept          = $false
        }
        $ok = $hasDeploy -and $hasInit -and $hasGitAttr
        $result.Kept = $KeepSandbox -or (-not $ok)
        Write-Host '--- 沙箱校验结果 ---' -ForegroundColor Cyan
        $result | Format-List | Out-Host
        if (-not $ok)
        {
            Write-Warning '沙箱校验发现文件缺失,已保留目录以便检查。'
        }
        elseif ($KeepSandbox)
        {
            Write-Host "沙箱目录已保留:$RepoPath(下次需要保留时加 -KeepSandbox)" -ForegroundColor Yellow
        }
        else
        {
            Remove-Item -LiteralPath $RepoPath -Recurse -Force -ErrorAction SilentlyContinue
            Write-Host '已删除沙箱目录(需要检查时请加 -KeepSandbox)。' -ForegroundColor Cyan
        }
        return $result
    }

    # $RepoPath = 'C:\repos\scripts\PS' #这里修改为您下载的模块所在目录,这里的取值作为示范
    # 临时生效以便调用模块中的函数(前置追加,不要覆盖原有取值)
    $env:PSModulePath = "$NewPsPath;$env:PSModulePath"
    if ($host.Version.Major -ge 7)
    {

        Add-EnvVar -EnvVar PsModulePath -NewValue $newPsPath | Out-Null #这里$RepoPath上面定义的(默认是User作用于,并且基于User的原有取值插入新值)
        # 添加本模块集所在目录的环境变量,便于后续引用(虽然不是必须的)
        Set-EnvVar -EnvVar CxxuPsModulePath $NewPsPath | Out-Null
        Write-Host "已写入用户级 PSModulePath 与 CxxuPsModulePath:$newPsPath(新开的终端生效)" -ForegroundColor Green
    }
    else
    {
        # 在powershel了低版本上，无法使用Add-EnvVar,使用setx 来设置相应的环境变量,PsModulePath的用户级别变量默认情况下通常是空的
        # 而系统级别的PsModulePath则是有预设值的(和windows powershell共用)
        # 追加而非覆盖:用户级已有取值要保留(旧代码直接覆盖会丢用户原有模块路径)
        $curUserPsmp = [Environment]::GetEnvironmentVariable('PSModulePath', 'User')
        if ($curUserPsmp -like "*$newPsPath*")
        {
            Write-Verbose 'PSModulePath 已包含目标路径,跳过 setx。'
        }
        else
        {
            $psmpValue = if ([string]::IsNullOrWhiteSpace($curUserPsmp)) { $newPsPath } else { "$newPsPath;$curUserPsmp" }
            # setx 会打印系统本地化的“成功: 指定的值已得到保存”,容易被误认为部署结果,这里收走并由脚本自己报告
            $setxOutput = @(setx PSModulePath $psmpValue 2>&1)
            if ($LASTEXITCODE -eq 0)
            {
                Write-Host "已写入用户级 PSModulePath:$newPsPath(新开的终端生效)" -ForegroundColor Green
            }
            else
            {
                Write-Warning "写入用户级 PSModulePath 失败:$($setxOutput -join ' ')"
            }
        }
    }

    # 你也可以替换`off`为`LTS`不完全禁用更新但是降低更新频率(仅更新LTS长期支持版powershell)
    [System.Environment]::SetEnvironmentVariable('powershell_updatecheck', 'LTS', 'user')

    #添加基础环境自动执行任务到$profile中
    # Add-CxxuPsModuleToProfile
    $PwshAvailability = Get-Command pwsh -ErrorAction SilentlyContinue

    # 默认不装 PowerShell 7:只有显式 -InstallPwsh7 才下载便携版
    if (-not $PwshAvailability -and $InstallPwsh7)
    {
        $continue = $PSCmdlet.ShouldProcess("Install-Pwsh7Portable", 'Install pwsh7 portable')
        if ($continue)
        {
            try
            {
                # Invoke-RestMethod "https://$RepoSource.com/xuchaoxin1375/scripts/raw/main/PS/Deploy/Deploy-Pwsh7Portable.ps1" | Invoke-Expression
                if ($RepoSource -eq 'github')
                {
                    $dp7Raw = 'https://raw.githubusercontent.com/xuchaoxin1375/scripts/refs/heads/main/PS/Deploy/Deploy-Pwsh7Portable.ps1'
                    $dp7Urls = @()
                    if ($proxyUrl)
                    {
                        $dp7Urls += $dp7Raw
                        if ($GithubMirror) { $dp7Urls += "$GithubMirror/$dp7Raw" }
                    }
                    else
                    {
                        if ($GithubMirror) { $dp7Urls += "$GithubMirror/$dp7Raw" }
                        $dp7Urls += $dp7Raw
                    }
                }
                else
                {
                    $dp7Raw = 'https://gitee.com/xuchaoxin1375/scripts/raw/main/PS/Deploy/Deploy-Pwsh7Portable.ps1'
                    $dp7Urls = @($dp7Raw)
                }
                $dp7Urls = @($dp7Urls | Select-Object -Unique)
                Write-Verbose "Downloading Deploy-Pwsh7Portable.ps1 from: $($dp7Urls -join ' , ')"
                # 同上:统一 -OutFile,避免 5.1 的 ">" 写出双 BOM
                $dp7Downloaded = $false
                $dp7Errors = @()
                foreach ($dp7Url in $dp7Urls)
                {
                    try
                    {
                        if ($proxyUrl)
                        {
                            Invoke-RestMethod $dp7Url -OutFile (Join-Path $HOME 'dp7.ps1') -TimeoutSec 60 -Proxy $proxyUrl -ErrorAction Stop
                        }
                        else
                        {
                            Invoke-RestMethod $dp7Url -OutFile (Join-Path $HOME 'dp7.ps1') -TimeoutSec 60 -ErrorAction Stop
                        }
                        $dp7Downloaded = $true
                        break
                    }
                    catch
                    {
                        $dp7Errors += "$dp7Url : $($_.Exception.Message)"
                        Write-Warning "下载 Deploy-Pwsh7Portable 失败($dp7Url)：$($_.Exception.Message)"
                    }
                }
                if (-not $dp7Downloaded)
                {
                    throw "下载 Deploy-Pwsh7Portable 失败：$($dp7Errors -join '；')"
                }
                $dp7Cmd = Get-Command ~/dp7.ps1 -ErrorAction SilentlyContinue
                if ($dp7Cmd -and $dp7Cmd.Parameters.ContainsKey('GithubMirror'))
                {
                    ~/dp7.ps1 -RepoSource $RepoSource -GithubMirror $GithubMirror -Verbose
                }
                else
                {
                    ~/dp7.ps1 -RepoSource $RepoSource -Verbose
                }
            }
            catch
            {
                Write-Warning "安装 PowerShell 7 失败($($_.Exception.Message)),继续完成 CxxuPsModules 的部署。"
            }
            $PwshAvailability = Get-Command pwsh -ErrorAction SilentlyContinue
        }
    }
    elseif (-not $PwshAvailability)
    {
        Write-Host '按默认设置跳过 PowerShell 7 安装;需要完整功能时加 -InstallPwsh7。' -ForegroundColor Yellow
    }

    if ($Light -or (-not $PwshAvailability -and $host.Version.Major -lt 7))
    {
        # 轻量模式或 5.1 未装 pwsh:写 5.1 专属 profile(幂等),新开 powershell.exe 即用
        if ($Light)
        {
            Write-Host '轻量模式:跳过 PowerShell 7 安装。' -ForegroundColor cyan
        }
        try
        {
            if (-not (Get-Command Install-Ps51Profile -ErrorAction SilentlyContinue))
            {
                $initManifest = Join-Path (Join-Path $NewPsPath 'Init') 'Init.psd1'
                if (Test-Path -LiteralPath $initManifest)
                {
                    Import-Module $initManifest -Force -ErrorAction Stop
                }
            }
            Install-Ps51Profile -ErrorAction Stop
            Write-Host "$completionVerb。请重新打开 powershell.exe(Windows PowerShell 5.1),再执行 init。" -ForegroundColor Green
            if ($liveVersionHint) { Write-Host $liveVersionHint -ForegroundColor Yellow }
            Write-Host "提示：5.1 自带 PSReadLine 2.0.0；需要历史预测或 ListView 时，重开 5.1 后运行 Install-Ps51PSReadLine（或 Deploy-CompletionStack -IncludePSReadLine51）。" -ForegroundColor Yellow
        }
        catch
        {
            Write-Warning "Install-Ps51Profile 执行失败($($_.Exception.Message))。重新打开 powershell.exe 后,请在已设置 PSModulePath 的会话中手动执行 Install-Ps51Profile。"
        }
        return
    }

    if ($PwshAvailability)
    {
        Write-Host "$completionVerb。请重新打开终端,再执行 init。" -ForegroundColor Green
        if ($liveVersionHint) { Write-Host $liveVersionHint -ForegroundColor Yellow }
    }
}
function Get-CxxuPsModulePackage
{
    <# 
    .SYNOPSIS
    Github目前允许用户没有登录的情况下开源仓库包
    当主要方案无法成功下载部分代码时,尝试用github等其他的线路来下载
    #>
    [CmdletBinding()]
    param(
        $Directory = "$home/Downloads/CxxuPsModules",
        $url = 'https://codeload.github.com/xuchaoxin1375/scripts/zip/refs/heads/main',
        $outputFile = "scripts-$( Get-Date -Format 'yyyy-MM-dd--HH-mm-ss').zip",
        # 下载加速镜像:为空则继承脚本级 $GithubMirror
        [string]$Mirror = '',
        # 本次下载使用的 HTTP(S) 代理;未指定时读取代理环境变量
        [string]$Proxy = '',
        # 本次忽略代理参数与环境变量(Git 清空代理配置;Web 下载可能仍用系统代理)
        [switch]$NoProxy,
        # 静默:不弹窗选源,按镜像→直连→gitcode 顺序自动重试(给 -Light 轻量部署用)
        [switch]$Silent
    )
    if ([string]::IsNullOrWhiteSpace($Mirror))
    {
        $Mirror = $GithubMirror
    }
    $Mirror = ([string]$Mirror).TrimEnd('/')
    $proxyUrl = Get-CxxuDeployProxyUrl -Proxy $Proxy -NoProxy:$NoProxy
    $codeload = 'https://codeload.github.com/xuchaoxin1375/scripts/zip/refs/heads/main'
    $candidates = @()
    # 代理生效时优先直连 codeload(经代理),镜像作备用;无代理时保持镜像优先
    if ($proxyUrl)
    {
        $candidates += $codeload
        if ($Mirror) { $candidates += "$Mirror/$codeload" }
    }
    else
    {
        if ($Mirror) { $candidates += "$Mirror/$codeload" }
        $candidates += $codeload
    }
    $candidates += 'https://gitcode.net/xuchaoxin1375/scripts/-/archive/SourceCodePackage/scripts-SourceCodePackage.zip'
    $candidates = @($candidates | Select-Object -Unique)

    if ($Silent)
    {
        Write-Host "静默模式:按以下顺序自动尝试下载离线包: $($candidates -join ' , ')" -ForegroundColor cyan
        $order = $candidates
    }
    else
    {
        Write-Host '下载仓库压缩包需要选择线路(编号越小越优先,镜像线路通常更快):' -ForegroundColor Yellow
        for ($i = 0; $i -lt $candidates.Count; $i++)
        {
            Write-Host "  ${i}: $($candidates[$i])"
        }
        $UrlCode = Read-Host "请输入线路编号 [0..$($candidates.Count-1)],直接回车使用 0"
        if ([string]::IsNullOrWhiteSpace($UrlCode)) { $UrlCode = 0 }
        $UrlCode = $UrlCode -as [int]
        if ($null -eq $UrlCode -or $UrlCode -lt 0 -or $UrlCode -ge $candidates.Count) { $UrlCode = 0 }
        # 选中的优先,失败后自动尝试其余源
        $order = @($candidates[$UrlCode]) + @($candidates | Where-Object { $_ -ne $candidates[$UrlCode] })
    }

    if (!(Test-Path $Directory))
    {
        # Out-Null:目录对象别漏进成功流,否则 return 的包路径会被污染成数组
        New-Item -ItemType Directory -Path $Directory | Out-Null
    }
    $PackagePath = "$Directory/$outputFile"
    foreach ($dlUrl in $order)
    {
        Write-Host "正在下载 [$dlUrl] 到 [$PackagePath]..." -ForegroundColor cyan
        try
        {
            # 5.1 用 -UseBasicParsing 避开 IE 解析器;包不大,超时给足
            if ($proxyUrl)
            {
                Invoke-WebRequest -Uri $dlUrl -OutFile $PackagePath -UseBasicParsing -TimeoutSec 300 -Proxy $proxyUrl -ErrorAction Stop
            }
            else
            {
                Invoke-WebRequest -Uri $dlUrl -OutFile $PackagePath -UseBasicParsing -TimeoutSec 300 -ErrorAction Stop
            }
            if ((Test-Path -LiteralPath $PackagePath) -and (Get-Item -LiteralPath $PackagePath).Length -gt 0)
            {
                # 只认 zip 签名(PK),避免把镜像返回的 HTML 错误页当成包
                $head = New-Object byte[] 2
                $fs = [IO.File]::OpenRead($PackagePath)
                try { $n = $fs.Read($head, 0, 2) } finally { $fs.Close() }
                if ($n -eq 2 -and $head[0] -eq 0x50 -and $head[1] -eq 0x4B)
                {
                    return $PackagePath
                }
                throw '下载到的文件不是 zip 压缩包(可能是镜像的错误页)。'
            }
            throw '下载到的文件为空。'
        }
        catch
        {
            Write-Warning "该线路下载失败($($_.Exception.Message)):$dlUrl"
            Remove-Item -LiteralPath $PackagePath -Force -ErrorAction SilentlyContinue
        }
    }
    throw '所有线路都下载失败。请手动下载仓库压缩包,再用 -PackagePath 指定该文件。'
}





 

#交互脚本
# $continue = Read-Host 'Install the CxxuPSModules in Default Parameters?
# [Input y to continue,n to exit and use your customized parameters to install it](y/n)'
# if ($continue)
# {
#     Deploy-CxxuPsModules -Verbose
# }
function Remove-CxxuPsModulesEnvVars
{
    <# 
    .SYNOPSIS
    供调试时使用
    移除CxxuPsModules的环境变量设置,包括PsModulePath,CxxuPsModulePath,Path中相关的设置,便于恢复相关的环境变量到初始状态

    #>
    param (
        
    )

    Remove-EnvVar -EnvVar CxxuPsModulePath
    Remove-EnvVarValue -EnvVar Path -ValueToRemove 'C:\PortableGit\bin' 
    Remove-EnvVarValue -EnvVar Path -ValueToRemove "$env:systemDrive\powershell\7"
    
}
# 调用函数执行安装(配置默认行为)
if ($Sandbox)
{
    $sandboxArgs = @{
        RepoPath     = $sandboxRoot
        NewPsPath    = Join-Path $sandboxRoot 'PS'
        PackagePath  = if ([string]::IsNullOrWhiteSpace($PackagePath)) { Join-Path $sandboxRoot 'packages/scripts*.zip' } else { $PackagePath }
        RepoSource   = $RepoSource
        GithubMirror = $GithubMirror
        Proxy        = $Proxy
        NoProxy      = $NoProxy
        Sandbox      = $true
        KeepSandbox  = $KeepSandbox
        Force        = $Force
        SafeUpdate   = $SafeUpdate
        Confirm      = $false
    }
    # 只有显式传入 -Mode 才覆盖函数默认值，便于函数区分“默认更新”和用户指定模式
    if ($PSBoundParameters.ContainsKey('Mode'))
    {
        $sandboxArgs.Mode = $Mode
    }
    try
    {
        $null = Deploy-CxxuPsModules @sandboxArgs
    }
    catch
    {
        if (-not (Test-Path -LiteralPath $sandboxRoot))
        {
            New-Item -ItemType Directory -Path $sandboxRoot -Force | Out-Null
        }
        Write-Warning "沙箱部署失败,目录已保留在 [$sandboxRoot] 以便检查。"
        throw
    }
}
else
{
    $deployArgs = @{
        RepoSource   = $RepoSource
        GithubMirror = $GithubMirror
        Proxy        = $Proxy
        NoProxy      = $NoProxy
        Force        = $Force
        SafeUpdate   = $SafeUpdate
        Light        = $Light
        InstallPwsh7 = $InstallPwsh7
    }
    # 注意：Mode 不能无条件传入，否则函数内的 $PSBoundParameters 无法区分
    # 用户显式 -Mode Default 与未指定 Mode（非 git 自动更新需要后者来下载最新包）
    if ($PSBoundParameters.ContainsKey('Mode'))
    {
        $deployArgs.Mode = $Mode
    }
    if (-not [string]::IsNullOrWhiteSpace($PackagePath))
    {
        $deployArgs.PackagePath = $PackagePath
    }
    if (-not [string]::IsNullOrWhiteSpace($RepoPath))
    {
        $deployArgs.RepoPath = $RepoPath
    }
    if (-not [string]::IsNullOrWhiteSpace($NewPsPath))
    {
        $deployArgs.NewPsPath = $NewPsPath
    }
    Deploy-CxxuPsModules @deployArgs
}