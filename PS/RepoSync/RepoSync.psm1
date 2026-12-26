<#
RepoSync 模块:多仓库同步/开发环境同步(推送/更新/脚手架)。
从 Basic.psm1 迁入: Basic 只留通用小工具与查询,仓库同步类归此模块;
调用方命令名不变(自动发现同名模块);B 档 5.1 可用。
#>

function Install-SubModules
{
    foreach ($s in @('backup', 'deploy', 'wifi'))
    {
        $expression = "$PSScriptRoot\$s.ps1"
        . $expression
        Write-Host "$expression"
    }
}


function update_functions
{

    <# 
    .SYNOPSIS
    # 刷新Basic的函数集
    #>

    
    # 使用import-module命令导入模块来刷新,由于上下文的问题,必须要在shell中直接调用,函数调用不能达到效果
    # Import-Module Basic -Force
    #事实上,.psm1中有的东西错误会被跳过执行,并且不会报错;而.ps1中的东西如果有错,直接无法运行,例如将函数function关键字写错了,后者报错,前者不报错;而在使用import-Module显式导入 .psm1的模块时,如果模块中有错误代码,就会报错
    
    #>
    
    #psm1模块无法像.ps1一样直接在powershell中运行(虽然可以创建一个硬链接别名后缀该为.ps1),但是仍然有上下文问题
    # . $scripts\PS\Basic\update_functions.ps1

    #不知为何,刷新后提示符样式变为PS,这里考虑用posh手动美化样式
    Write-Host '👺run' -NoNewline
    Write-Host ' Import-Module Basic -Force '-NoNewline -BackgroundColor Green
    Write-Host "manully please!`n"
}





function vscodeExtListExport
{
    param(
        $fileName = "vscode_list_extt$(Get-Date)"
    )
    code --list-extensions >> $fileName
}

function Push-ReposesConfiged
{
    <# 
    .SYNOPSIS
    将常用仓库,比如笔记和脚本配置上传到云端

    .DESCRIPTION
    仓库依赖于powershell环境变量,可以在这里做一次导入判断处理
    本函数一般不会直接调用,而是配合其他函数调用
    #>
    [CmdletBinding()]
    param(
        $repoDirs = ""

        # $repoDirs = $CommonRepos,
        # $CxxuRepos = $CxxuRepos,
        # $CxxuComputers = $CxxuComputers
    )
    #记录当前路径
    Push-Location
    # 将相关配置变量导入到当前shell中
    Update-PwshEnvIfNotYet -Mode Vars
    # 执行仓库目录处理
    if(!$repoDirs)
    {
        $repoDirs = $CommonRepos + $CxxuRepos
        # Write-Verbose $repoDirs
        Write-Verbose $repoDirs.GetEnumerator() -Verbose
    }

    #如果是主PC,则执行云端同步操作(push)
    Write-Host 'try to push the reposes...' -BackgroundColor Yellow
    # 获取repos目录下所有子目录路径
    # $repoDirs = Get-ChildItem -Path $repos -Directory
    # if(Test-CxxuComputer)
    # {
    #     $repoDirs += $CxxuRepos
    # }

    # $repoDirs #指定配置需要同步的仓库目录
  
    # git 不支持多线程并行,所以只能够串行(用不上-parallel参数)
    foreach ($repoDir in $repoDirs)
    {
        # 切换到当前仓库目录
        $p = "$repos/$repoDir"
        Set-Location -Path $p
        Write-Host $P -ForegroundColor Magenta
        # 执行任务
        if (Test-Path -Path '.git')
        {
            # 每次对单个仓库执行更新操作
            gitUpdateReposSimply
        }
        Write-SeparatorLine

        # Get-Location
        # Get-ChildItem | Select-Object -First 3

        # 可选：恢复至原始工作目录，如果你希望脚本执行完毕后回到原始目录
        # Pop-Location
    }

    # 恢复当前路径
    Pop-Location
    # Set-Location $home/desktop
    Write-Verbose "current location is:$(Get-Location)"
    # 如果不需要Pop-Location，这里可以添加注释掉的部分，以便始终回到脚本初始目录
    #Push-Location $initialLocation

}
function Push-ReposesConfigedFromMainPC
{   
    Update-PwshEnvIfNotYet -Mode Vars

    # 检查环境,如果没有则导入环境变量,则导入,否则无法准确判断当前主机是否为主PC
    if (!(Test-MainPC))
    {
        # 如果不是MainPC,则不需要执行同步操作,防止辅PC的版本污染
        Write-Host 'This is not MainPC, do nothing...' -BackgroundColor Yellow
        return $False
    }

    Push-ReposesConfiged
}

function Test-GitRebaseInProgress
{
    <#
    .SYNOPSIS
    判断指定仓库是否停留在未完成的 rebase 中(含冲突暂停)。

    .DESCRIPTION
    读取仓库的 git 目录并检查 rebase-merge、rebase-apply 标记目录。处于 rebase 中时,
    git 会拒绝新的拉取,换远端或镜像重试也不会推进;应先解决冲突并执行 git rebase --continue,
    或执行 git rebase --abort 放弃本次更新。
    #>
    param(
        [string]$RepoPath = '.'
    )

    $gitDir = [string](& git -C $RepoPath rev-parse --git-dir 2>$null)
    if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($gitDir))
    {
        return $false
    }
    if (-not [IO.Path]::IsPathRooted($gitDir))
    {
        $gitDir = Join-Path -Path $RepoPath -ChildPath $gitDir
    }
    return ((Test-Path -LiteralPath (Join-Path $gitDir 'rebase-merge')) -or
        (Test-Path -LiteralPath (Join-Path $gitDir 'rebase-apply')))
}

function Invoke-GitCaptureUtf8
{
    <#
    .SYNOPSIS
    以 UTF-8 捕获 git 的标准输出(内部函数)。

    .DESCRIPTION
    git 在 Windows 上固定输出 UTF-8,而 PowerShell 用 [Console]::OutputEncoding 解码
    原生命令输出(中文 Windows 默认 936),含中文的路径会变成乱码。本函数用
    ProcessStartInfo.StandardOutputEncoding 固定按 UTF-8 读取,不依赖控制台代码页。
    #>
    param(
        [Parameter(Mandatory)][string[]]$Arguments,
        [string]$WorkingDirectory = (Get-Location).ProviderPath
    )

    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $gitPath = (Get-Command git -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1).Source
    if ([string]::IsNullOrWhiteSpace($gitPath)) { $gitPath = 'git' }
    $psi.FileName = $gitPath
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.StandardOutputEncoding = [System.Text.Encoding]::UTF8
    $psi.StandardErrorEncoding = [System.Text.Encoding]::UTF8
    $psi.WorkingDirectory = $WorkingDirectory
    if ($PSVersionTable.PSVersion.Major -ge 6)
    {
        foreach ($arg in $Arguments) { $psi.ArgumentList.Add($arg) }
    }
    else
    {
        # 5.1 没有 ArgumentList,按 Windows 命令行规则还原参数边界
        $quoted = foreach ($arg in $Arguments)
        {
            if ($arg.Length -eq 0) { '""'; continue }
            if ($arg -notmatch '[\s"]') { $arg; continue }
            $escaped = [regex]::Replace($arg, '(\\*)"', '$1$1\"')
            $escaped = [regex]::Replace($escaped, '(\\+)$', '$1$1')
            '"' + $escaped + '"'
        }
        $psi.Arguments = $quoted -join ' '
    }

    $process = [System.Diagnostics.Process]::Start($psi)
    try
    {
        # stderr 异步读完,避免输出填满管道导致死锁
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

function Get-RepoSyncShortSha
{
    <#
    .SYNOPSIS
    返回提交的短哈希(内部函数)。
    #>
    param(
        [Parameter(Mandatory)][string]$RepoPath,
        [AllowEmptyString()][string]$Commit = ''
    )
    if ([string]::IsNullOrWhiteSpace($Commit)) { return '' }
    $result = Invoke-GitCaptureUtf8 -Arguments @('rev-parse', '--short', $Commit) -WorkingDirectory $RepoPath
    if ($result.ExitCode -eq 0)
    {
        $text = ([string]$result.Output).Trim()
        if ($text) { return $text }
    }
    if ($Commit.Length -gt 7) { return $Commit.Substring(0, 7) }
    return $Commit
}

function Get-RepoSyncGitCommitCount
{
    <#
    .SYNOPSIS
    统计指定提交区间内的提交数,失败时返回 0(内部函数)。
    #>
    param(
        [Parameter(Mandatory)][string]$RepoPath,
        [Parameter(Mandatory)][string]$Range
    )
    $result = Invoke-GitCaptureUtf8 -Arguments @('rev-list', '--count', $Range) -WorkingDirectory $RepoPath
    if ($result.ExitCode -eq 0 -and ([string]$result.Output).Trim() -match '^\d+$')
    {
        return [int]$Matches[0]
    }
    return 0
}

function Get-RepoSyncMirrorSources
{
    <#
    .SYNOPSIS
    生成一次仓库网络操作的候选源:可用镜像依次排列,最后追加直连(内部函数)。
    .DESCRIPTION
    镜像列表会过滤仍在冷却期的前缀;GitHub 直连地址使用 https://github.com:443/
    绕过 includeIf 的嗅探改写,避免与候选路由叠加。clone/fetch/pull 均显式传源 URL。
    #>
    param(
        [Parameter(Mandatory)][string]$DirectUrl,
        [string[]]$MirrorPrefixes = @(),
        [string]$RepoSourceName = 'github'
    )
    $sources = New-Object System.Collections.ArrayList
    if ($RepoSourceName -eq 'github' -and @($MirrorPrefixes).Count -gt 0 -and (Get-Command Get-GitMirrorCandidates -ErrorAction Ignore))
    {
        $available = @(Get-GitMirrorCandidates -Prefixes $MirrorPrefixes)
        foreach ($prefix in $available)
        {
            [void]$sources.Add([pscustomobject]@{
                Prefix   = [string]$prefix
                Url      = "$prefix/$DirectUrl"
                IsMirror = $true
                Label    = [string]$prefix
            })
        }
    }
    $directFetchUrl = $DirectUrl
    if ($DirectUrl -match '^https://github\.com/')
    {
        $directFetchUrl = $DirectUrl -replace '^https://github\.com/', 'https://github.com:443/'
    }
    [void]$sources.Add([pscustomobject]@{
        Prefix   = ''
        Url      = $directFetchUrl
        IsMirror = $false
        Label    = 'direct'
    })
    return @($sources.ToArray())
}

function Invoke-RepoSyncGitNetwork
{
    <#
    .SYNOPSIS
    执行 clone/fetch/pull 并按镜像候选与冷却状态回退(内部函数)。
    .DESCRIPTION
    每个镜像候选失败时分类:429/403/5xx/网络故障记录冷却并试下一候选;鉴权/404/
    未知错误跳过剩余镜像改为直连;冲突与本地错误立即返回。clone 失败清理本次半成品目录。
    返回最终 ExitCode/Source/Output/Error/Info,退出码 0 即成功。
    #>
    param(
        [Parameter(Mandatory)][ValidateSet('clone', 'fetch', 'pull')][string]$Mode,
        [Parameter(Mandatory)][string]$DirectUrl,
        [string[]]$MirrorPrefixes = @(),
        [string]$RepoSourceName = 'github',
        [string]$Branch = '',
        [string]$WorkingDirectory = '',
        [string]$ClonePath = '',
        [string[]]$BaseArguments = @()
    )
    $sources = @(Get-RepoSyncMirrorSources -DirectUrl $DirectUrl -MirrorPrefixes $MirrorPrefixes -RepoSourceName $RepoSourceName)
    $cloneExisted = $false
    if ($Mode -eq 'clone' -and $ClonePath)
    {
        $cloneExisted = Test-Path -LiteralPath $ClonePath
    }
    $lastResult = $null
    $lastInfo = $null
    $lastSource = $null
    $forceDirect = $false
    foreach ($source in $sources)
    {
        if ($forceDirect -and $source.IsMirror) { continue }
        if ($Mode -eq 'clone')
        {
            $arguments = @($BaseArguments) + @('clone', '--depth=1', $source.Url, $ClonePath)
        }
        elseif ($Mode -eq 'fetch')
        {
            $arguments = @($BaseArguments) + @('fetch', $source.Url, "refs/heads/${Branch}:refs/remotes/origin/${Branch}")
        }
        else
        {
            $arguments = @($BaseArguments) + @('pull', $source.Url, $Branch)
        }
        $oldPrompt = $env:GIT_TERMINAL_PROMPT
        if ($source.IsMirror -or $RepoSourceName -eq 'gitee')
        {
            $env:GIT_TERMINAL_PROMPT = '0'
        }
        try
        {
            $proc = Invoke-GitCaptureUtf8 -Arguments $arguments -WorkingDirectory $WorkingDirectory
        }
        finally
        {
            $env:GIT_TERMINAL_PROMPT = $oldPrompt
        }
        $lastResult = $proc
        $lastSource = $source
        if ($proc.ExitCode -eq 0)
        {
            if ($source.IsMirror -and (Get-Command Clear-GitMirrorCooldown -ErrorAction Ignore))
            {
                try { Clear-GitMirrorCooldown -Prefix $source.Prefix | Out-Null } catch { }
            }
            return [pscustomobject]@{
                ExitCode = 0
                Source   = $source
                Output   = [string]$proc.Output
                Error    = [string]$proc.Error
                Info     = $null
            }
        }
        $errorText = (([string]$proc.Output + "`n" + [string]$proc.Error).Trim())
        if (Get-Command Get-GitMirrorFailureInfo -ErrorAction Ignore)
        {
            $info = Get-GitMirrorFailureInfo -Text $errorText -ExitCode ([int]$proc.ExitCode)
        }
        else
        {
            $info = [pscustomobject]@{
                IsFailure       = $true
                IsMirrorFailure = $false
                CanFailover     = $true
                IsAuthFailure   = $false
                IsConflict      = $false
                IsLocalFailure  = $false
                Reason          = 'unknown'
                StatusCode      = $null
                RetryAfterSec   = 0
                Summary         = $errorText
                ExitCode        = [int]$proc.ExitCode
            }
        }
        $lastInfo = $info
        if ($Mode -eq 'clone' -and -not $cloneExisted -and (Test-Path -LiteralPath $ClonePath))
        {
            Remove-Item -LiteralPath $ClonePath -Recurse -Force -ErrorAction SilentlyContinue
        }
        if (-not $source.IsMirror -or -not $info.CanFailover)
        {
            return [pscustomobject]@{
                ExitCode = [int]$proc.ExitCode
                Source   = $source
                Output   = [string]$proc.Output
                Error    = [string]$proc.Error
                Info     = $info
            }
        }
        if ($info.IsMirrorFailure)
        {
            if (Get-Command Register-GitMirrorFailure -ErrorAction Ignore)
            {
                $record = Register-GitMirrorFailure -Prefix $source.Prefix -Info $info
                $coolText = if ($record -and $record.CooldownSec -gt 0) { "，冷却 $($record.CooldownSec)s" } else { '' }
                Write-Warning ("经镜像 $($source.Prefix) 失败（$($info.Reason)$coolText）：$($info.Summary)；尝试下一线路。")
            }
            else
            {
                Write-Warning ("经镜像 $($source.Prefix) 失败（$($info.Reason)）：$($info.Summary)；尝试下一线路。")
            }
            continue
        }
        Write-Warning ("经镜像 $($source.Prefix) 获取失败（$($info.Reason)）：$($info.Summary)；改为直连重试。")
        $forceDirect = $true
    }
    $exitCode = if ($lastResult) { [int]$lastResult.ExitCode } else { 1 }
    return [pscustomobject]@{
        ExitCode = $exitCode
        Source   = $lastSource
        Output   = if ($lastResult) { [string]$lastResult.Output } else { '' }
        Error    = if ($lastResult) { [string]$lastResult.Error } else { '' }
        Info     = $lastInfo
    }
}

function Update-ReposesConfiged
{
    <#
    .SYNOPSIS
    批量更新常用仓库:按名单选择源域名,$CommonRepos 走 GitHub 加速镜像,其余仓库走 gitee。

    .DESCRIPTION
    依次处理 $CommonRepos 中的仓库;当前主机在 CxxuComputers 名单内时追加 $CxxuRepos。
    目录不存在时执行浅克隆(--depth=1);已存在的 git 仓库先校正 origin 地址,再拉取当前分支。
    镜像与代理只作用于 git 的网络访问,不修改工作区内容;需要丢弃本地改动并对齐远端时使用 -Force。

    拉取前检查已跟踪文件的未提交改动。存在此类改动时 pull --rebase 必然失败,命令改为先 fetch
    核对远端:远端无新提交则报告已是最新并保留改动;远端有新提交则跳过该仓库,提示先提交或
    git stash。需要丢弃这些改动时使用 -Force。拉取失败按原因(本地 rebase 未完成、gitee 凭据、
    网络或镜像)分别给出处理建议。

    拉取期间关闭 git 的自动 gc/repack(gc.auto=0、maintenance.auto=false):repack 需要删除被替换
    的旧 pack,Windows 上该文件被其他进程占用时会停在 "Unlink of file ... failed" 的交互询问,
    阻塞批量流程。需要压缩仓库时,在没有其他 git 操作的情况下于仓库目录手动执行 git gc。

    源域名优先级(加速前缀仅对 github 源生效):
    - -RepoSource github|gitee :本次强制所有仓库使用该源。
    - auto(默认):$CommonRepos 内的仓库走 github,其余仓库走 gitee。
    - $PrivateRepos 名单内的仓库按 gitee 处理,即使在 $CommonRepos 中也不走镜像。
    已存在的仓库若 origin 指向本账号同名仓库,会改写为当前规则对应的主机;SSH 与自定义远端不改写。
    gitee 源关闭交互式凭据询问,凭据未配置时快速失败,不阻塞批量更新。

    加速前缀(仅 github 源使用):
    - -NoMirror 或 -GithubMirror '' :直连 https://github.com。
    - -GithubMirror <前缀> :使用指定加速前缀。
    - 未指定时读 $env:PsGithubMirror。
    - -GithubMirrorCandidates <前缀数组> / $env:PsGithubMirrorCandidates :候选列表依次回退。
    - 以上都没有时使用默认候选(gh-proxy.org 起始),镜像失败才切下一候选或直连。
    加速镜像只能代理公开仓库,私有仓库经镜像会得到 401;镜像失败按 429/403/5xx/网络错误
    记录冷却退避并自动改用下一候选或直连重试,冲突与本地错误不重试。
    remote.origin.url 与推送地址保持原站(https://github.com/...),不再写入镜像前缀;
    镜像选择通过显式拉取地址或 Git 模块 includeIf 单点配置完成。
    私有仓库名单优先级:
    - -PrivateRepos <名称> :本次指定名单(别名 -DirectRepos)。
    - $env:PsPrivateRepos :以逗号、分号或空白分隔的仓库名。
    - $PrivateRepos :环境变量导入的全局名单,默认在 GlobalConfig.conf 中定义。

    代理优先级:
    - -NoProxy :本次不传入代理参数,也不读取代理环境变量。
    - -Proxy <地址> :使用指定代理。
    - 未指定时依次读 $env:HTTPS_PROXY、$env:HTTP_PROXY、$env:ALL_PROXY(兼容小写形式),取第一个非空值。
    - 都没有时不传代理参数。
    未显式指定代理时,git 自身的代理配置(如 http.proxy)仍会生效。

    .PARAMETER RepoDirs
    要更新的仓库目录名(相对 $repos),可传多个。省略时处理 $CommonRepos,当前主机属于
    CxxuComputers 时追加 $CxxuRepos;显式传入时只处理这些目录,不再追加。

    .PARAMETER RepoSource
    仓库源域名:auto(默认)、github 或 gitee。auto 时 $CommonRepos 内的仓库走 github,
    其余仓库走 gitee;显式传入 github/gitee 时本次所有仓库都使用该源。
    加速前缀只对 github 生效,且只用于公开仓库。

    .PARAMETER GithubMirror
    GitHub 加速前缀,例如 https://gh-proxy.org。默认读 $env:PsGithubMirror,未设置或为空时
    使用默认候选;传空字符串表示直连。仅对按名单走 github 的仓库生效。remote origin 保持
    原站地址,不再写入镜像前缀;镜像仅用于网络操作并随失败冷却自动切换。

    .PARAMETER GithubMirrorCandidates
    GitHub 加速候选前缀列表,按顺序尝试并在失败时冷却切换;省略时读
    $env:PsGithubMirrorCandidates,再回退内置候选列表。与 -GithubMirror 互斥优先级:
    显式 -GithubMirror > $env:PsGithubMirror > -GithubMirrorCandidates > 环境候选 > 默认候选。

    .PARAMETER NoMirror
    强制直连 GitHub,忽略 -GithubMirror 与 $env:PsGithubMirror。

    .PARAMETER PrivateRepos
    私有仓库目录名,按 gitee 源处理且不经过加速镜像,即使出现在 $CommonRepos 中。
    省略时读 $env:PsPrivateRepos,再读 $PrivateRepos;显式传入时只使用本次传入的名单。

    .PARAMETER Proxy
    代理地址,例如 http://127.0.0.1:7897。未指定时按环境变量顺序自动识别。

    .PARAMETER NoProxy
    本次不传入代理参数,忽略 -Proxy 与代理环境变量。

    .PARAMETER CxxuRepos
    额外仓库目录名列表,仅在当前主机属于 CxxuComputers 时追加。默认读 $CxxuRepos。

    .PARAMETER CxxuComputers
    主机名名单。显式传入时用它替代 $CxxuComputers 判断当前主机,可传 $env:ComputerName
    临时放开 $CxxuRepos 的更新;仅在未显式指定 -RepoDirs 时生效。

    .PARAMETER Force
    拉取前执行 git fetch,再执行 git reset --hard origin/<当前分支>。会丢弃该仓库已跟踪
    文件的本地未提交改动;未跟踪文件不受影响。reset 前核对本次 fetch 写入的 FETCH_HEAD
    与 origin/<当前分支> 一致;成功时报告 HEAD 是否变化、更新或丢弃的提交数与本次实际线路。

    .EXAMPLE
    Update-ReposesConfiged
    按默认镜像和自动识别的代理更新全部配置仓库。

    .EXAMPLE
    Update-ReposesConfiged -NoMirror
    GitHub 源的仓库直连,用于镜像不可用或需要核对原始远端。

    .EXAMPLE
    Update-ReposesConfiged -RepoSource github
    本次强制所有仓库走 GitHub(经默认镜像),用于确认某个仓库只在 GitHub 托管。

    .EXAMPLE
    Update-ReposesConfiged -GithubMirror 'https://ghfast.top' -Proxy 'http://127.0.0.1:7897'
    使用指定加速镜像,并通过本地代理访问。

    .EXAMPLE
    Update-ReposesConfiged -GithubMirrorCandidates 'https://gh-proxy.org','https://ghfast.top'
    按候选顺序回退:镜像限流或失败会写入冷却并切换下一候选或直连。

    .EXAMPLE
    Update-ReposesConfiged -RepoDirs 'scripts' -Force
    只更新 scripts 仓库,并丢弃该仓库已跟踪文件的本地未提交改动。

    .NOTES
    需要 git 已安装并在 PATH 中。单个仓库失败不会中断其余仓库,结束时汇总失败项并给出处理建议;
    scripts 仓库含 dll 变更时自动同步活件并提示重新打开终端。
    #>
    [CmdletBinding()]
    param(
        [Alias('RepoNames')]
        [string[]]$RepoDirs = @(),
        [ValidateSet('auto', 'github', 'gitee')]
        [string]$RepoSource = 'auto',
        [Alias('Mirror')]
        [string]$GithubMirror,
        [Alias('MirrorCandidates')]
        [string[]]$GithubMirrorCandidates = @(),
        [switch]$NoMirror,
        [Alias('DirectRepos')]
        [string[]]$PrivateRepos = @(),
        [string]$Proxy,
        [switch]$NoProxy,
        [string[]]$CxxuRepos = @(),
        [string[]]$CxxuComputers = @(),
        [switch]$Force
    )

    $succeeded = 0
    $failures = @()
    $skipped = @()

    #记录当前路径
    Push-Location
    try
    {
        # 导入环境变量(当前没有导入过),以便本函数确定默认值,即哪些仓库需要同步
        Update-PwshEnvIfNotYet -Mode Vars

        # init 可能把 scoop 版 git 加入 PATH,因此导入环境后再检查
        if (-not (Get-Command git -ErrorAction SilentlyContinue))
        {
            Write-Warning '未找到 git,无法更新仓库。请先安装 Git for Windows,并确认 git 在 PATH 中。'
            return
        }

        if ([string]::IsNullOrWhiteSpace($repos))
        {
            Write-Warning '未读取到仓库根目录 $repos。请先执行 init 导入环境变量,然后重试。'
            return
        }
        if (-not (Test-Path -LiteralPath $repos))
        {
            New-Item -ItemType Directory -Path $repos -Force | Out-Null
        }

        # 镜像冷却/分类/候选辅助来自 Git 模块;缺失时按目录加载,保证单模块导入也可用。
        if (-not (Get-Command Get-GitMirrorFailureInfo -ErrorAction Ignore))
        {
            $gitManifest = Join-Path (Split-Path -Parent $PSScriptRoot) 'Git/Git.psd1'
            if (Test-Path -LiteralPath $gitManifest)
            {
                Import-Module $gitManifest -ErrorAction SilentlyContinue
            }
        }

        # 解析加速候选:显式参数 > 环境固定镜像 > 显式/环境候选 > 内置候选列表;是否使用由源域名决定
        $mirrorPrefixes = @()
        $mirrorSource = 'default'
        if (-not $NoMirror)
        {
            if ($PSBoundParameters.ContainsKey('GithubMirror'))
            {
                $mirrorSource = 'param'
                $value = ([string]$GithubMirror).Trim().TrimEnd('/')
                if ($value -and $value -notmatch '^(off|none|false|0|no)$') { $mirrorPrefixes = @($value) }
            }
            elseif (-not [string]::IsNullOrWhiteSpace($env:PsGithubMirror))
            {
                $mirrorSource = 'env'
                $value = ([string]$env:PsGithubMirror).Trim().TrimEnd('/')
                if ($value -and $value -notmatch '^(off|none|false|0|no)$') { $mirrorPrefixes = @($value) }
            }
            elseif ($PSBoundParameters.ContainsKey('GithubMirrorCandidates'))
            {
                $mirrorSource = 'param-candidates'
                $mirrorPrefixes = @($GithubMirrorCandidates)
            }
            elseif (-not [string]::IsNullOrWhiteSpace($env:PsGithubMirrorCandidates))
            {
                $mirrorSource = 'env-candidates'
                $mirrorPrefixes = @([string]$env:PsGithubMirrorCandidates -split '[,;\s]+')
            }
            elseif (Get-Command Get-GitMirrorCandidates -ErrorAction Ignore)
            {
                $mirrorSource = 'default'
                $mirrorPrefixes = @(Get-GitMirrorCandidates -IncludeCooling)
            }
            else
            {
                $mirrorSource = 'default'
                $mirrorPrefixes = @(
                    'https://gh-proxy.org',
                    'https://ghfast.top',
                    'https://ghfile.geekertao.top',
                    'https://ghproxy.net',
                    'https://v4.gh-proxy.org',
                    'https://cors.isteed.cc'
                )
            }
        }
        $mirrorPrefixes = @($mirrorPrefixes |
            Where-Object { -not [string]::IsNullOrWhiteSpace($_) } |
            ForEach-Object { ([string]$_).Trim().TrimEnd('/') } |
            Where-Object { $_ -and $_ -notmatch '^(off|none|false|0|no)$' } |
            Select-Object -Unique)

        # 解析 GitHub 优先名单:auto 模式下 $CommonRepos 内的仓库走 github,其余走 gitee
        # 注意:Get-Variable -ValueOnly 会把数组作为单个对象输出,须先存入变量再 @() 展开
        $githubVar = Get-Variable -Name CommonRepos -Scope Global -ValueOnly -ErrorAction SilentlyContinue
        if ($null -eq $githubVar)
        {
            $githubVar = $CommonRepos
        }
        $githubNames = @($githubVar |
            Where-Object { -not [string]::IsNullOrWhiteSpace($_) } |
            ForEach-Object { ([string]$_).Trim() } |
            Select-Object -Unique)

        # 解析私有仓库名单:按 gitee 处理,且不经过加速镜像
        $privateNames = @()
        if ($PSBoundParameters.ContainsKey('PrivateRepos'))
        {
            $privateNames = @($PrivateRepos)
        }
        elseif (-not [string]::IsNullOrWhiteSpace($env:PsPrivateRepos))
        {
            $privateNames = @(([string]$env:PsPrivateRepos) -split '[,;\s]+')
        }
        else
        {
            $privateVar = Get-Variable -Name PrivateRepos -Scope Global -ValueOnly -ErrorAction SilentlyContinue
            if ($null -ne $privateVar)
            {
                $privateNames = @($privateVar)
            }
        }
        $privateNames = @($privateNames |
            Where-Object { -not [string]::IsNullOrWhiteSpace($_) } |
            ForEach-Object { ([string]$_).Trim() } |
            Select-Object -Unique)

        # 解析代理:显式参数优先,-NoProxy 优先级最高,否则读环境变量
        $proxyUrl = ''
        if (-not $NoProxy)
        {
            if ($PSBoundParameters.ContainsKey('Proxy'))
            {
                $proxyUrl = [string]$Proxy
            }
            else
            {
                $proxyUrl = @(
                    $env:HTTPS_PROXY, $env:https_proxy,
                    $env:HTTP_PROXY, $env:http_proxy,
                    $env:ALL_PROXY, $env:all_proxy
                ) | Where-Object { -not [string]::IsNullOrWhiteSpace($_) } |
                    Select-Object -First 1
            }
            if ([string]::IsNullOrWhiteSpace($proxyUrl))
            {
                $proxyUrl = ''
            }
            else
            {
                $proxyUrl = ([string]$proxyUrl).Trim()
            }
        }
        $gitNetworkArgs = @()
        if ($proxyUrl)
        {
            $gitNetworkArgs = @('-c', "http.proxy=$proxyUrl", '-c', "https.proxy=$proxyUrl")
        }
        # 拉取时不触发自动 gc/repack:repack 要删除被替换的旧 pack,Windows 上该文件被其他进程
        # (并发 git、编辑器集成、杀毒扫描)占用时,git 会停在 "Unlink of file ... failed" 的交互询问,
        # 阻塞批量流程;维护压缩留给空闲时手动 git gc
        $gitUpdateArgs = @($gitNetworkArgs) + @('-c', 'gc.auto=0', '-c', 'maintenance.auto=false')

        # 解析仓库列表:显式 -RepoDirs 覆盖默认集合
        if ($PSBoundParameters.ContainsKey('RepoDirs'))
        {
            $targetNames = @($RepoDirs)
        }
        else
        {
            $targetNames = @($CommonRepos)
            $cxxuList = if ($CxxuRepos.Count -gt 0)
            {
                @($CxxuRepos)
            }
            else
            {
                $cxxuVar = Get-Variable -Name CxxuRepos -Scope Global -ValueOnly -ErrorAction SilentlyContinue
                if ($null -ne $cxxuVar) { @($cxxuVar) } else { @() }
            }
            $isCxxuComputer = if ($PSBoundParameters.ContainsKey('CxxuComputers'))
            {
                Test-CxxuComputer -CxxuComputers $CxxuComputers
            }
            else
            {
                Test-CxxuComputer
            }
            if ($isCxxuComputer)
            {
                $targetNames += $cxxuList
            }
        }
        $targetNames = @($targetNames | Where-Object { -not [string]::IsNullOrWhiteSpace($_) } | Select-Object -Unique)
        if ($targetNames.Count -eq 0)
        {
            Write-Warning '没有需要更新的仓库:请检查 $CommonRepos 或 -RepoDirs。'
            return
        }

        $mirrorDisplay = if ($mirrorPrefixes.Count -gt 0) { ($mirrorPrefixes -join ' → ') + '（回退直连）' } else { '直连' }
        $proxyDisplay = if ($proxyUrl) { $proxyUrl } else { '未指定' }
        $privateDisplay = if ($privateNames.Count -gt 0) { $privateNames -join '、' } else { '无' }
        $githubDisplay = if ($githubNames.Count -gt 0) { $githubNames -join '、' } else { '无' }
        $sourceDisplay = if ($RepoSource -eq 'auto') { 'auto(CommonRepos→github,其余→gitee)' } else { $RepoSource }
        Write-Verbose "仓库源:$sourceDisplay;GitHub 名单:$githubDisplay;加速镜像($mirrorSource):$mirrorDisplay;私有仓库:$privateDisplay;代理:$proxyDisplay"

        foreach ($repoName in $targetNames)
        {
            $repoPath = Join-Path -Path $repos -ChildPath $repoName
            $isPrivate = $privateNames -contains $repoName

            # 源域名:显式 -RepoSource 优先;auto 时 $PrivateRepos 与 $CommonRepos 之外的仓库走 gitee,
            # $CommonRepos 内的仓库走 github。origin 主机不参与判断,已存在仓库按本规则统一迁移
            # 注意变量名不能与参数 $RepoSource 只差大小写:PowerShell 变量名不区分大小写
            if ($RepoSource -ne 'auto')
            {
                $repoSourceName = $RepoSource
            }
            elseif ($isPrivate)
            {
                $repoSourceName = 'gitee'
            }
            elseif ($githubNames -contains $repoName)
            {
                $repoSourceName = 'github'
            }
            else
            {
                $repoSourceName = 'gitee'
            }

            $directUrl = "https://$repoSourceName.com/xuchaoxin1375/$repoName.git"
            # 私有仓库无法经公开镜像拉取,镜像只用于公开的 github 仓库
            $repoMirrorPrefixes = if ($repoSourceName -eq 'github' -and -not $isPrivate) { @($mirrorPrefixes) } else { @() }

            Write-Host "==> $repoName" -ForegroundColor Cyan

            if (-not (Test-Path -LiteralPath $repoPath))
            {
                Write-Host "克隆:$repoName"
                $cloneResult = Invoke-RepoSyncGitNetwork -Mode clone -DirectUrl $directUrl -MirrorPrefixes $repoMirrorPrefixes -RepoSourceName $repoSourceName -WorkingDirectory $repos -ClonePath $repoPath -BaseArguments $gitNetworkArgs
                if ($cloneResult.ExitCode -eq 0)
                {
                    # remote 统一保存原站地址,镜像只在本次传输使用;推送地址保持直连 GitHub
                    & git -C $repoPath remote set-url origin $directUrl
                    if ($repoSourceName -eq 'github' -and $cloneResult.Source -and $cloneResult.Source.IsMirror)
                    {
                        & git -C $repoPath remote set-url --push origin $directUrl
                    }
                    $succeeded++
                    Write-Host "[$repoName] 克隆完成。" -ForegroundColor Green
                }
                else
                {
                    $cloneReason = if ($cloneResult.Info -and $cloneResult.Info.IsConflict) { 'conflict' }
                        elseif ($cloneResult.Info -and $cloneResult.Info.IsAuthFailure) { 'auth' }
                        elseif ($repoSourceName -eq 'gitee') { 'auth' }
                        else { 'network' }
                    $failures += [pscustomobject]@{ Name = $repoName; Reason = $cloneReason }
                    Write-Warning "[$repoName] 克隆失败(退出码 $($cloneResult.ExitCode))。"
                }
                continue
            }

            if (-not (Test-Path -LiteralPath (Join-Path $repoPath '.git')))
            {
                $skipped += [pscustomobject]@{ Name = $repoName; Reason = 'not-git' }
                Write-Warning "[$repoName] 目录已存在但不是 git 仓库,已跳过。如需纳入更新,请手动移走该目录后重试。"
                continue
            }

            Push-Location -LiteralPath $repoPath
            try
            {
                # 校正 origin:仅改写指向本账号同名仓库的 http(s) 地址,SSH 与自定义远端不动。
                # 使用原始 git config 值,避免 git remote get-url 的 insteadOf 改写造成误判；
                # 旧 remote 若嵌入了镜像前缀,归一到 canonical 原站 URL。
                $originUrl = ([string](& git config --get remote.origin.url 2>$null)).Trim()
                $originMatches = $originUrl -match '^https?://' -and
                    $originUrl -match ('xuchaoxin1375/' + [regex]::Escape($repoName) + '(?:\.git)?/?$')
                if ($originMatches)
                {
                    if ($originUrl -ne $directUrl)
                    {
                        & git remote set-url origin $directUrl
                        Write-Verbose "已规范化 origin:$originUrl -> $directUrl"
                    }
                    # github 源:推送地址统一为直连 GitHub(保留 gitee 等其他推送地址);
                    # 若旧配置把镜像写进了 pushurl,也一并清理。gitee 源不动 pushurl。
                    if ($repoSourceName -eq 'github')
                    {
                        $pushUrls = @(& git config --get-all remote.origin.pushurl 2>$null | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })
                        if ($pushUrls.Count -gt 0)
                        {
                            $keepPushUrls = @()
                            $hasGithubPushUrl = $false
                            foreach ($pushUrl in $pushUrls)
                            {
                                $text = ([string]$pushUrl).Trim()
                                if ($text -match '^(?i:https?://github\.com(?::\d+)?/)' -or $text -match '^(?i:https?://[^/]+/https?://github\.com/)')
                                {
                                    $hasGithubPushUrl = $true
                                }
                                elseif ($text -and ($keepPushUrls -notcontains $text))
                                {
                                    $keepPushUrls += $text
                                }
                            }
                            if ($hasGithubPushUrl)
                            {
                                $desiredPushUrls = @($directUrl) + @($keepPushUrls | Where-Object { $_ -ne $directUrl })
                                if (($pushUrls -join "`n") -ne ($desiredPushUrls -join "`n"))
                                {
                                    & git config --unset-all remote.origin.pushurl 2>$null
                                    foreach ($pushUrl in $desiredPushUrls)
                                    {
                                        & git config --add remote.origin.pushurl $pushUrl
                                    }
                                }
                            }
                        }
                    }
                }

                # 使用仓库当前分支,无法判断时回退 main(兼容旧仓库)
                $branch = [string](& git rev-parse --abbrev-ref HEAD 2>$null)
                if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($branch) -or $branch -eq 'HEAD')
                {
                    $branch = 'main'
                }
                $branch = $branch.Trim()

                $exitCode = 0
                $failureReason = ''
                $successText = ''
                if ($Force)
                {
                    Write-Host "强制对齐:origin/$branch"
                    $oldHeadResult = Invoke-GitCaptureUtf8 -Arguments @('rev-parse', '--verify', 'HEAD') -WorkingDirectory $repoPath
                    $oldHead = if ($oldHeadResult.ExitCode -eq 0) { ([string]$oldHeadResult.Output).Trim() } else { '' }
                    $fetchResult = Invoke-RepoSyncGitNetwork -Mode fetch -DirectUrl $directUrl -MirrorPrefixes $repoMirrorPrefixes -RepoSourceName $repoSourceName -Branch $branch -WorkingDirectory $repoPath -BaseArguments $gitUpdateArgs
                    $exitCode = $fetchResult.ExitCode
                    if ($exitCode -ne 0)
                    {
                        $failureReason = if ($fetchResult.Info -and $fetchResult.Info.IsConflict) { 'conflict' }
                            elseif ($repoSourceName -eq 'gitee') { 'auth' }
                            else { 'network' }
                    }
                    if ($exitCode -eq 0)
                    {
                        # fetch 成功不等于 origin/<分支> 已刷新:核对 FETCH_HEAD 与远端跟踪引用一致后再 reset,
                        # 避免远端跟踪引用陈旧时仍报告已对齐远端
                        $fetchTipResult = Invoke-GitCaptureUtf8 -Arguments (@($gitNetworkArgs) + @('rev-parse', '--verify', 'FETCH_HEAD')) -WorkingDirectory $repoPath
                        $remoteTipResult = Invoke-GitCaptureUtf8 -Arguments (@($gitNetworkArgs) + @('rev-parse', '--verify', "refs/remotes/origin/$branch")) -WorkingDirectory $repoPath
                        $fetchTip = if ($fetchTipResult.ExitCode -eq 0) { ([string]$fetchTipResult.Output).Trim() } else { '' }
                        $remoteTip = if ($remoteTipResult.ExitCode -eq 0) { ([string]$remoteTipResult.Output).Trim() } else { '' }
                        if (-not $fetchTip -or $fetchTip -ne $remoteTip)
                        {
                            $exitCode = 1
                            $failureReason = 'other'
                            Write-Warning "[$repoName] 已执行 fetch,但无法确认 origin/$branch 已刷新为本次获取的提交,已取消强制对齐。"
                        }
                        else
                        {
                            $resetResult = Invoke-GitCaptureUtf8 -Arguments (@($gitNetworkArgs) + @('reset', '--hard', '--quiet', "origin/$branch")) -WorkingDirectory $repoPath
                            $exitCode = $resetResult.ExitCode
                            if ($exitCode -ne 0)
                            {
                                # fetch 已成功,失败来自本地工作区(文件被占用或权限不足),与网络无关
                                $failureReason = 'other'
                                $resetError = (([string]$resetResult.Output + "`n" + [string]$resetResult.Error).Trim())
                                if ($resetError) { Write-Warning "[$repoName] reset --hard 失败：$resetError" }
                            }
                            else
                            {
                                $fetchRoute = if ($fetchResult.Source -and $fetchResult.Source.IsMirror)
                                {
                                    "经镜像 $($fetchResult.Source.Prefix)"
                                }
                                else
                                {
                                    '经直连'
                                }
                                $oldShort = Get-RepoSyncShortSha -RepoPath $repoPath -Commit $oldHead
                                $newShort = Get-RepoSyncShortSha -RepoPath $repoPath -Commit $remoteTip
                                if (-not $oldHead)
                                {
                                    $successText = "已强制对齐远端：$newShort（$fetchRoute）"
                                }
                                elseif ($oldHead -eq $remoteTip)
                                {
                                    $successText = "已强制对齐远端：已是远端最新（$oldShort，$fetchRoute，无新提交）"
                                }
                                else
                                {
                                    $newCount = Get-RepoSyncGitCommitCount -RepoPath $repoPath -Range "$oldHead..$remoteTip"
                                    $discardCount = Get-RepoSyncGitCommitCount -RepoPath $repoPath -Range "$remoteTip..$oldHead"
                                    $discardText = if ($discardCount -gt 0) { "，丢弃 $discardCount 个本地提交" } else { '' }
                                    $successText = "已强制对齐远端：$oldShort → $newShort（$fetchRoute，更新 $newCount 个提交$discardText）"
                                }
                            }
                        }
                    }
                }
                else
                {
                    # pull --rebase 遇到已跟踪文件的未提交改动必然失败(退出码 128),与网络无关:
                    # 先检测并单独处理,避免误报为镜像故障或私有仓库问题,也不做无用的直连重试。
                    # 状态输出含中文路径,必须按 UTF-8 读取;直接 & git 会按控制台代码页
                    # (中文 Windows 默认 936)解码而显示乱码。
                    $statusResult = Invoke-GitCaptureUtf8 -Arguments @('-c', 'core.quotepath=false', 'status', '--porcelain', '--untracked-files=no')
                    $dirtyLines = @($statusResult.Output -split "`r?`n" |
                        Where-Object { -not [string]::IsNullOrWhiteSpace($_) })
                    if ($dirtyLines.Count -gt 0)
                    {
                        $dirtyNames = @($dirtyLines | ForEach-Object { ($_ -replace '^.{2}\s+', '').Trim('"') })
                        $dirtySample = ($dirtyNames | Select-Object -First 3) -join '、'
                        if ($dirtyNames.Count -gt 3)
                        {
                            $dirtySample += ' 等'
                        }
                        Write-Host ("本地有 $($dirtyNames.Count) 个已跟踪文件未提交:$dirtySample。" +
                            'pull --rebase 会被拒绝,改为先核对远端是否有新提交。') -ForegroundColor Yellow

                        # 改动不参与拉取,只 fetch 判断是否落后;有落后才算真正漏掉一次更新
                        $fetchResult = Invoke-RepoSyncGitNetwork -Mode fetch -DirectUrl $directUrl -MirrorPrefixes $repoMirrorPrefixes -RepoSourceName $repoSourceName -Branch $branch -WorkingDirectory $repoPath -BaseArguments $gitUpdateArgs
                        $exitCode = $fetchResult.ExitCode
                        $fetchRef = "origin/$branch"
                        if ($exitCode -ne 0)
                        {
                            $fetchReason = if ($fetchResult.Info -and $fetchResult.Info.IsConflict) { 'conflict' }
                                elseif ($fetchResult.Info -and $fetchResult.Info.IsAuthFailure) { 'auth' }
                                else { 'network' }
                            $failures += [pscustomobject]@{ Name = $repoName; Reason = $fetchReason }
                            Write-Warning "[$repoName] 获取远端更新失败(退出码 $exitCode)。"
                            continue
                        }

                        $behind = 0
                        $behindText = [string](& git rev-list --count "HEAD..$fetchRef" 2>$null)
                        if ($LASTEXITCODE -eq 0 -and $behindText -match '^\s*(\d+)\s*$')
                        {
                            $behind = [int]$Matches[1]
                        }
                        if ($behind -eq 0)
                        {
                            $succeeded++
                            Write-Host "[$repoName] 已是远端最新,本地未提交改动保持不动。" -ForegroundColor Green
                        }
                        else
                        {
                            $skipped += [pscustomobject]@{ Name = $repoName; Reason = 'dirty' }
                            Write-Warning "[$repoName] 远端有新提交 $behind 个,本地未提交改动阻止拉取,已跳过。"
                        }
                        continue
                    }

                    Write-Host "拉取:origin/$branch"
                    $beforePullHeadResult = Invoke-GitCaptureUtf8 -Arguments @('rev-parse', '--verify', 'HEAD') -WorkingDirectory $repoPath
                    $beforePullHead = if ($beforePullHeadResult.ExitCode -eq 0) { ([string]$beforePullHeadResult.Output).Trim() } else { '' }
                    $pullResult = Invoke-RepoSyncGitNetwork -Mode pull -DirectUrl $directUrl -MirrorPrefixes $repoMirrorPrefixes -RepoSourceName $repoSourceName -Branch $branch -WorkingDirectory $repoPath -BaseArguments $gitUpdateArgs
                    $exitCode = $pullResult.ExitCode
                    if ($exitCode -ne 0 -and $pullResult.Info -and $pullResult.Info.IsConflict)
                    {
                        $failureReason = 'conflict'
                    }
                    if ($exitCode -eq 0)
                    {
                        $afterPullHeadResult = Invoke-GitCaptureUtf8 -Arguments @('rev-parse', '--verify', 'HEAD') -WorkingDirectory $repoPath
                        $afterPullHead = if ($afterPullHeadResult.ExitCode -eq 0) { ([string]$afterPullHeadResult.Output).Trim() } else { '' }
                        $pullRoute = if ($pullResult.Source -and $pullResult.Source.IsMirror)
                        {
                            "经镜像 $($pullResult.Source.Prefix)"
                        }
                        else
                        {
                            '经直连'
                        }
                        if ($beforePullHead -and $afterPullHead -and $beforePullHead -eq $afterPullHead)
                        {
                            $pullShort = Get-RepoSyncShortSha -RepoPath $repoPath -Commit $afterPullHead
                            $successText = "已是远端最新（$pullShort，$pullRoute，无新提交）"
                        }
                        elseif ($beforePullHead -and $afterPullHead)
                        {
                            $beforeShort = Get-RepoSyncShortSha -RepoPath $repoPath -Commit $beforePullHead
                            $afterShort = Get-RepoSyncShortSha -RepoPath $repoPath -Commit $afterPullHead
                            $pulledCount = Get-RepoSyncGitCommitCount -RepoPath $repoPath -Range "$beforePullHead..$afterPullHead"
                            $successText = "拉取完成：$beforeShort → $afterShort（$pullRoute，更新 $pulledCount 个提交）"
                        }
                        else
                        {
                            $successText = '拉取完成'
                        }
                    }
                }

                if ($exitCode -eq 0)
                {
                    $succeeded++
                    if (-not $successText)
                    {
                        $successText = if ($Force) { '已强制对齐远端' } else { '拉取完成' }
                    }
                    Write-Host "[$repoName] $successText。" -ForegroundColor Green
                }
                else
                {
                    # 失败原因只决定汇总里的处理建议,不改变失败判定
                    if (-not $failureReason)
                    {
                        $failureReason = if (Test-GitRebaseInProgress -RepoPath $repoPath) { 'conflict' }
                            elseif ($repoSourceName -eq 'gitee') { 'auth' }
                            else { 'network' }
                    }
                    $failures += [pscustomobject]@{ Name = $repoName; Reason = $failureReason }
                    Write-Warning "[$repoName] 更新失败(退出码 $exitCode)。"
                }
            }
            finally
            {
                Pop-Location
            }
        }

        Write-Host ''
        $summaryColor = if ($failures.Count -eq 0) { 'Green' } else { 'Yellow' }
        Write-Host ("更新完成:成功 $succeeded 个,失败 $($failures.Count) 个,跳过 $($skipped.Count) 个。") -ForegroundColor $summaryColor

        # 按本次实际遇到的失败原因逐类给出处理建议,不把无关提示堆在同一行
        if ($failures.Count -gt 0)
        {
            $reasonHints = @(
                @{ Key = 'conflict'; Hint = '本地 rebase 未完成:在仓库目录解决冲突后执行 git rebase --continue,或执行 git rebase --abort 放弃本次更新,然后重跑。' },
                @{ Key = 'auth'; Hint = '凭据或权限不足:先确认 gitee 凭据可用、仓库名正确;私有仓库需加入 $PrivateRepos 或 -PrivateRepos(不走加速镜像)。' },
                @{ Key = 'network'; Hint = '网络或镜像不可用:已按冷却跳过限流/失效镜像并回退直连;可用 Get-GitMirrorStatus 查看冷却,或改用 -GithubMirrorCandidates / -NoMirror / -Proxy <代理地址>;仓库实际不在 GitHub 时用 -RepoSource github|gitee 覆盖本次源。' },
                @{ Key = 'other'; Hint = '查看上方 git 输出定位原因;需要直连时加 -NoMirror。' }
            )
            foreach ($reason in $reasonHints)
            {
                $failedNames = @($failures | Where-Object { $_.Reason -eq $reason.Key } | ForEach-Object { $_.Name })
                if ($failedNames.Count -gt 0)
                {
                    Write-Warning ("[$($failedNames -join '、')] " + $reason.Hint)
                }
            }
        }
        $dirtyNames = @($skipped | Where-Object { $_.Reason -eq 'dirty' } | ForEach-Object { $_.Name })
        if ($dirtyNames.Count -gt 0)
        {
            Write-Warning ("[$($dirtyNames -join '、')] 本地有未提交改动,已跳过拉取:提交或 git stash 后重跑;确认可以丢弃本地改动时加 -Force。")
        }

        # scripts 仓库若含 dll 变更:同步活件(并排版本只新增目录,不受锁限制,任何会话都可执行)并提示重开;
        # 跨模块调用加守卫(无 Sync 命令则跳过,不硬依赖 TerminalTools)
        $scriptsDir = Join-Path $repos 'scripts'
        if (($targetNames -contains 'scripts') -and (Test-Path -LiteralPath (Join-Path $scriptsDir '.git')) -and (Get-Command Sync-CxxuPredictor -ErrorAction SilentlyContinue))
        {
            $repoDll = Join-Path $scriptsDir (Join-Path 'PS' (Join-Path 'CxxuPredictor' 'CxxuPredictor.dll'))
            $repoPs51Dll = Join-Path $scriptsDir (Join-Path 'PS' (Join-Path 'CxxuPredictor' (Join-Path 'ps51' 'CxxuPredictor.dll')))
            $binDir = Join-Path (Join-Path $HOME '.cxxu') 'bin'
            $ps51Dir = Join-Path $binDir 'ps51'
            $liveDll = $null
            $ptrF = Join-Path $binDir 'current.txt'
            if (Test-Path -LiteralPath $ptrF)
            {
                $hd = Get-Content -LiteralPath $ptrF -ErrorAction SilentlyContinue | Select-Object -First 1
                if ($hd) { $cd = Join-Path (Join-Path $binDir "$hd".Trim()) 'CxxuPredictor.dll'; if (Test-Path -LiteralPath $cd) { $liveDll = $cd } }
            }
            $livePs51Dll = $null
            $ps51PtrF = Join-Path $ps51Dir 'current.txt'
            if (Test-Path -LiteralPath $ps51PtrF)
            {
                $hd = Get-Content -LiteralPath $ps51PtrF -ErrorAction SilentlyContinue | Select-Object -First 1
                if ($hd) { $cd = Join-Path (Join-Path $ps51Dir "$hd".Trim()) 'CxxuPredictor.dll'; if (Test-Path -LiteralPath $cd) { $livePs51Dll = $cd } }
            }
            $needsNet9Sync = $true
            if ((Test-Path -LiteralPath $repoDll) -and $liveDll)
            {
                $needsNet9Sync = (Get-FileHash -LiteralPath $repoDll -Algorithm SHA256).Hash -ne (Get-FileHash -LiteralPath $liveDll -Algorithm SHA256).Hash
            }
            $needsPs51Sync = $false
            if ((($PSEdition -eq 'Desktop') -or ($IsWindows -eq $true)) -and (Test-Path -LiteralPath $repoPs51Dll))
            {
                if (-not $livePs51Dll) { $needsPs51Sync = $true }
                else { $needsPs51Sync = (Get-FileHash -LiteralPath $repoPs51Dll -Algorithm SHA256).Hash -ne (Get-FileHash -LiteralPath $livePs51Dll -Algorithm SHA256).Hash }
            }
            $needsSync = $needsNet9Sync -or $needsPs51Sync
            # 自编译活件保持不动：标记为 local 且活件哈希与标记一致时，更新也不碰指针（否则会把可用活件换回仓库源）
            $keepLocal = $false
            if ($liveDll)
            {
                $mk = Get-Content -LiteralPath (Join-Path $binDir 'local-build.txt') -ErrorAction SilentlyContinue | Select-Object -First 1
                if ($mk -match 'src=local' -and $mk -match 'hash=([0-9A-Fa-f]{8})')
                {
                    $liveHash8 = try { (Get-FileHash -LiteralPath $liveDll -Algorithm SHA256).Hash.Substring(0, 8) } catch { '' }
                    if ($liveHash8 -eq $Matches[1]) { $keepLocal = $true }
                }
            }
            if ($keepLocal)
            {
                if ($needsPs51Sync)
                {
                    Sync-CxxuPredictor -Ps51Only
                    Write-Host 'net9 活件是本地自编译版本，保持不动；5.1 Tab 活件已按仓库源同步。'
                }
                else
                {
                    Write-Host '活件是本地自编译版本，保持不动（想跟进仓库源：重编后执行 Sync-CxxuPredictor -DllPath 再同步）。'
                }
            }
            elseif ($needsSync)
            {
                Sync-CxxuPredictor
                Write-Host 'scripts 仓库含 dll 变更：活件已同步，当前会话内存中仍是旧代码，请重新打开终端再执行 init（纯文本变更执行 ipmox 即可）。'
            }
        }
    }
    finally
    {
        # 恢复当前路径
        Pop-Location
    }

    Write-Verbose "current location is:$(Get-Location)"

    #启动新的powershell窗口,使得新的配置生效
    # Start-Process pwsh
}

function pipUpdateIntegration
{
    param (
        
    )
    python -m pip install --upgrade pip
}


# testing...

function status { git status }
