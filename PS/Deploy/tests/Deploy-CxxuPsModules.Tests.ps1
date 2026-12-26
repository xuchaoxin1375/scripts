<#
.SYNOPSIS
离线回归测试 Deploy-CxxuPsModules.ps1 的代理参数、旧镜像 remote 修复、更新/安全更新与 -Force 备份重装。

.DESCRIPTION
只加载部署脚本中的函数定义，不执行脚本尾部的真实部署；所有仓库与离线包都建在临时目录，
不访问网络，不修改用户环境变量与 profile。

.EXAMPLE
pwsh -NoProfile -File ./PS/Deploy/tests/Deploy-CxxuPsModules.Tests.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File ./PS/Deploy/tests/Deploy-CxxuPsModules.Tests.ps1
#>
$ErrorActionPreference = 'Stop'

$scriptPath = Join-Path $PSScriptRoot '..\Deploy-CxxuPsModules.ps1'
$astItems = $null
$parseErrors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($scriptPath, [ref]$astItems, [ref]$parseErrors)
if ($parseErrors.Count -gt 0)
{
    throw "部署脚本解析失败：$($parseErrors[0].Message)"
}
foreach ($fn in $ast.FindAll({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] }, $true))
{
    Invoke-Expression $fn.Extent.Text
}

function Assert-True
{
    param([bool]$Condition, [string]$Message)
    if (-not $Condition)
    {
        throw "Assertion failed: $Message"
    }
}

function Invoke-Git
{
    param(
        [string]$RepoPath = '',
        [string[]]$GitArgs = @()
    )
    $allArgs = @()
    if ($RepoPath)
    {
        $allArgs += @('-C', $RepoPath)
    }
    $allArgs += $GitArgs
    $previous = $ErrorActionPreference
    try
    {
        $ErrorActionPreference = 'Continue'
        $out = & git @allArgs 2>&1 | Out-String
        if ($LASTEXITCODE -ne 0)
        {
            throw "git $($allArgs -join ' ') failed ($LASTEXITCODE): $out"
        }
        return $out.Trim()
    }
    finally
    {
        $ErrorActionPreference = $previous
    }
}

function Get-GitConfigAll
{
    param(
        [string]$RepoPath,
        [string]$Key
    )
    $previous = $ErrorActionPreference
    try
    {
        $ErrorActionPreference = 'Continue'
        $out = @(& git -C $RepoPath config --local --get-all $Key 2>$null)
        if ($LASTEXITCODE -ne 0)
        {
            return @()
        }
        return @($out | ForEach-Object { ([string]$_).Trim() } | Where-Object { $_ })
    }
    finally
    {
        $ErrorActionPreference = $previous
    }
}

$proxyNames = @('HTTPS_PROXY', 'https_proxy', 'HTTP_PROXY', 'http_proxy', 'ALL_PROXY', 'all_proxy')
$savedEnv = @{}
foreach ($name in $proxyNames + @('GIT_CONFIG_GLOBAL', 'GIT_TERMINAL_PROMPT'))
{
    $savedEnv[$name] = [Environment]::GetEnvironmentVariable($name)
}
$root = Join-Path ([System.IO.Path]::GetTempPath()) ('deploy-tests-' + [Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $root -Force | Out-Null
$globalCfg = Join-Path $root 'global.gitconfig'
[IO.File]::WriteAllText($globalCfg, '')

try
{
    # 代理解析、脱敏与 git 参数
    foreach ($name in $proxyNames)
    {
        [Environment]::SetEnvironmentVariable($name, $null)
    }
    Assert-True ((Get-CxxuDeployProxyUrl) -eq '') '未设置代理时返回空字符串'
    [Environment]::SetEnvironmentVariable('HTTPS_PROXY', ' http://127.0.0.1:7890 ')
    Assert-True ((Get-CxxuDeployProxyUrl) -eq 'http://127.0.0.1:7890') '代理环境变量去除首尾空白'
    Assert-True ((Get-CxxuDeployProxyUrl -Proxy 'http://127.0.0.1:7891') -eq 'http://127.0.0.1:7891') '显式代理优先于环境变量'
    Assert-True ((Get-CxxuDeployProxyUrl -Proxy 'http://127.0.0.1:7891' -NoProxy) -eq '') '-NoProxy 忽略显式代理与环境变量'
    $masked = Format-CxxuProxyDisplay -ProxyUrl 'http://user:demo-cred@127.0.0.1:7890'
    Assert-True ($masked -notmatch 'demo-cred' -and $masked -match '\*\*\*@127\.0\.0\.1:7890') '代理地址显示隐藏凭据'
    Assert-True ((Format-CxxuProxyDisplay -ProxyUrl '') -eq '未使用') '空代理显示未使用'
    $proxyArgs = @(Get-CxxuGitProxyArguments -ProxyUrl 'http://127.0.0.1:7890')
    Assert-True ($proxyArgs.Count -eq 4 -and $proxyArgs[0] -eq '-c' -and $proxyArgs[1] -eq 'http.proxy=http://127.0.0.1:7890' -and $proxyArgs[3] -eq 'https.proxy=http://127.0.0.1:7890') '代理参数传入 git -c'
    $noProxyArgs = @(Get-CxxuGitProxyArguments -ProxyUrl '' -NoProxy)
    Assert-True ($noProxyArgs.Count -eq 8 -and $noProxyArgs[0] -eq '-c' -and $noProxyArgs[1] -eq 'http.proxy=' -and $noProxyArgs[5] -eq 'http.https://github.com.proxy=') '-NoProxy 清空 git 代理配置'
    foreach ($name in $proxyNames)
    {
        [Environment]::SetEnvironmentVariable($name, $null)
    }

    # URL 归一与仓库平台识别
    Assert-True ((ConvertTo-CxxuMirrorFreeUrl -Url 'https://old-mirror.invalid/https://github.com/example/demo.git/') -eq 'https://github.com/example/demo.git') '移除嵌套 GitHub 镜像前缀'
    Assert-True ((ConvertTo-CxxuMirrorFreeUrl -Url 'https://old-mirror.invalid/https://github.com/example/demo.git/') -eq 'https://github.com/example/demo.git') '移除尾部斜杠前仍归一镜像地址'
    Assert-True ((ConvertTo-CxxuMirrorFreeUrl -Url 'https://gitee.com/example/demo.git') -eq 'https://gitee.com/example/demo.git') '非镜像 URL 原样返回'
    Assert-True ((Get-CxxuScriptsUrlPlatform -Url 'https://github.com/xuchaoxin1375/scripts') -eq 'github') '识别 scripts GitHub 地址'
    Assert-True ((Get-CxxuScriptsUrlPlatform -Url 'https://gitee.com/xuchaoxin1375/scripts.git/') -eq 'gitee') '识别 scripts gitee 地址'
    Assert-True ((Get-CxxuScriptsUrlPlatform -Url 'https://example.com/xuchaoxin1375/scripts.git') -eq '') '不误认其他站点'

    # 准备 git 测试环境
    [Environment]::SetEnvironmentVariable('GIT_CONFIG_GLOBAL', $globalCfg)
    [Environment]::SetEnvironmentVariable('GIT_TERMINAL_PROMPT', '0')

    # 批量 remote 修复（部署脚本内置 -RepairRemotes 的核心逻辑）
    $repairRoot = Join-Path $root 'repair-root'
    $repoA = Join-Path $repairRoot 'repo-a'
    $repoB = Join-Path $repairRoot 'repo-b'
    New-Item -ItemType Directory -Path $repoA, $repoB -Force | Out-Null
    Invoke-Git -RepoPath $repoA -GitArgs @('init', '-q')
    Invoke-Git -RepoPath $repoB -GitArgs @('init', '-q')
    $mirrorUrlA = 'https://old-mirror.invalid/https://github.com/example/repo-a.git/'
    Invoke-Git -RepoPath $repoA -GitArgs @('remote', 'add', 'origin', $mirrorUrlA)
    Invoke-Git -RepoPath $repoA -GitArgs @('config', '--add', 'remote.origin.pushurl', $mirrorUrlA)
    Invoke-Git -RepoPath $repoA -GitArgs @('config', '--add', 'remote.origin.pushurl', 'https://gitee.com/example/repo-a.git')
    $customB = 'git@example.com:example/repo-b.git'
    Invoke-Git -RepoPath $repoB -GitArgs @('remote', 'add', 'origin', $customB)

    $dryChanges = @(Invoke-CxxuRepairRemotes -Root $repairRoot -DryRun)
    Assert-True ($dryChanges.Count -eq 2) 'dry-run 报告 origin 与 pushurl 两处待修复'
    Assert-True ((@(Get-GitConfigAll $repoA 'remote.origin.url')[0]) -eq $mirrorUrlA) 'dry-run 不写入 origin'
    $actualChanges = @(Invoke-CxxuRepairRemotes -Root $repairRoot)
    Assert-True ($actualChanges.Count -eq 2) '实际修复两条配置'
    Assert-True ((@(Get-GitConfigAll $repoA 'remote.origin.url')[0]) -eq 'https://github.com/example/repo-a.git') 'origin 归一为原站地址'
    $pushA = @(Get-GitConfigAll $repoA 'remote.origin.pushurl')
    Assert-True ($pushA.Count -eq 2 -and $pushA[0] -eq 'https://github.com/example/repo-a.git' -and $pushA[1] -eq 'https://gitee.com/example/repo-a.git') 'pushurl 去镜像并保留 gitee'
    Assert-True ((@(Get-GitConfigAll $repoB 'remote.origin.url')[0]) -eq $customB) '自定义 SSH origin 保持不变'
    $repeatChanges = @(Invoke-CxxuRepairRemotes -Root $repairRoot)
    Assert-True ($repeatChanges.Count -eq 0) '重复修复无变化'
    Invoke-Git -RepoPath $repoA -GitArgs @('remote', 'set-url', 'origin', $mirrorUrlA)
    $singleDry = @(Invoke-CxxuRepairRemotes -Root $repoA -DryRun)
    Assert-True ($singleDry.Count -eq 1 -and $singleDry[0].Key -eq 'remote.origin.url') '扫描单个仓库目录'
    $null = Invoke-CxxuRepairRemotes -Root $repoA

    # 部署脚本自身的 scripts remote 归一
    $scriptsRepo = Join-Path $root 'scripts-repo'
    New-Item -ItemType Directory -Path $scriptsRepo -Force | Out-Null
    Invoke-Git -RepoPath $scriptsRepo -GitArgs @('init', '-q')
    Invoke-Git -RepoPath $scriptsRepo -GitArgs @('remote', 'add', 'origin', 'https://old-mirror.invalid/https://github.com/xuchaoxin1375/scripts.git/')
    Invoke-Git -RepoPath $scriptsRepo -GitArgs @('config', '--add', 'remote.origin.pushurl', 'https://old-mirror.invalid/https://github.com/xuchaoxin1375/scripts.git/')
    Invoke-Git -RepoPath $scriptsRepo -GitArgs @('config', '--add', 'remote.origin.pushurl', 'https://gitee.com/xuchaoxin1375/scripts.git')
    $remoteInfo = Repair-CxxuScriptsRemote -RepoPath $scriptsRepo
    Assert-True ($remoteInfo.Platform -eq 'github' -and $remoteInfo.Origin -eq 'https://github.com/xuchaoxin1375/scripts.git') 'scripts origin 归一为 GitHub 原站'
    $scriptsPush = @(Get-GitConfigAll $scriptsRepo 'remote.origin.pushurl')
    Assert-True ($scriptsPush.Count -eq 2 -and $scriptsPush[0] -eq 'https://github.com/xuchaoxin1375/scripts.git' -and $scriptsPush[1] -eq 'https://gitee.com/xuchaoxin1375/scripts.git') 'scripts pushurl 归一并保留 gitee'

    # 已有仓库更新：自定义 origin 保留，默认更新、安全更新与未提交改动
    $updateRoot = Join-Path $root 'update-root'
    $bare = Join-Path $updateRoot 'remote.git'
    $seed = Join-Path $updateRoot 'seed'
    $work = Join-Path $updateRoot 'scripts'
    New-Item -ItemType Directory -Path $updateRoot -Force | Out-Null
    Invoke-Git -GitArgs @('init', '--bare', '-q', $bare)
    New-Item -ItemType Directory -Path $seed -Force | Out-Null
    Invoke-Git -RepoPath $seed -GitArgs @('init', '-q')
    Invoke-Git -RepoPath $seed -GitArgs @('config', 'user.email', 'test@example.com')
    Invoke-Git -RepoPath $seed -GitArgs @('config', 'user.name', 'test')
    Invoke-Git -RepoPath $seed -GitArgs @('config', 'core.autocrlf', 'false')
    $markerRel = 'PS/RepoSync/RepoSync.psm1'
    $seedMarker = Join-Path $seed $markerRel
    New-Item -ItemType Directory -Path (Split-Path -Parent $seedMarker) -Force | Out-Null
    [IO.File]::WriteAllText($seedMarker, "# v1`n")
    Invoke-Git -RepoPath $seed -GitArgs @('add', $markerRel)
    Invoke-Git -RepoPath $seed -GitArgs @('commit', '-q', '-m', 'v1')
    Invoke-Git -RepoPath $seed -GitArgs @('push', '-q', $bare, 'HEAD:main')
    Invoke-Git -RepoPath $bare -GitArgs @('symbolic-ref', 'HEAD', 'refs/heads/main')
    Invoke-Git -GitArgs @('-c', 'core.autocrlf=false', 'clone', '-q', $bare, $work)
    Invoke-Git -RepoPath $work -GitArgs @('config', 'user.email', 'test@example.com')
    Invoke-Git -RepoPath $work -GitArgs @('config', 'user.name', 'test')
    Invoke-Git -RepoPath $work -GitArgs @('config', 'core.autocrlf', 'false')
    $workMarker = Join-Path $work $markerRel
    $originBefore = @(Get-GitConfigAll $work 'remote.origin.url')[0]

    [IO.File]::WriteAllText($seedMarker, "# v2`n")
    Invoke-Git -RepoPath $seed -GitArgs @('add', $markerRel)
    Invoke-Git -RepoPath $seed -GitArgs @('commit', '-q', '-m', 'v2')
    Invoke-Git -RepoPath $seed -GitArgs @('push', '-q', $bare, 'HEAD:main')
    $updated = Update-CxxuPsModulesRepo -RepoPath $work -RepoSource github -GithubMirror 'https://mirror.invalid'
    Assert-True ($updated.Success -and $updated.Updated -and $updated.Behind -eq 1) '默认更新快进到远端新提交'
    Assert-True (([IO.File]::ReadAllText($workMarker)).Trim() -eq '# v2') '工作区内容已对齐远端'
    Assert-True ((@(Get-GitConfigAll $work 'remote.origin.url')[0]) -eq $originBefore) '更新后保留自定义 origin'

    $upToDate = Update-CxxuPsModulesRepo -RepoPath $work -RepoSource github -GithubMirror 'https://mirror.invalid' -SafeUpdate
    Assert-True ($upToDate.Success -and -not $upToDate.Updated -and $upToDate.Behind -eq 0) '已是远端最新时不重置'

    [IO.File]::WriteAllText($seedMarker, "# v3`n")
    Invoke-Git -RepoPath $seed -GitArgs @('add', $markerRel)
    Invoke-Git -RepoPath $seed -GitArgs @('commit', '-q', '-m', 'v3')
    Invoke-Git -RepoPath $seed -GitArgs @('push', '-q', $bare, 'HEAD:main')
    [IO.File]::WriteAllText($workMarker, "# local edit`n")
    $blocked = Update-CxxuPsModulesRepo -RepoPath $work -RepoSource github -GithubMirror 'https://mirror.invalid' -SafeUpdate
    Assert-True (-not $blocked.Success -and $blocked.Behind -eq 1) '安全更新在本地有改动且落后时跳过'
    Assert-True (([IO.File]::ReadAllText($workMarker)).Trim() -eq '# local edit') '安全更新保留未提交改动'
    Invoke-Git -RepoPath $work -GitArgs @('checkout', '--', $markerRel)
    $safeUpdated = Update-CxxuPsModulesRepo -RepoPath $work -RepoSource github -GithubMirror 'https://mirror.invalid' -SafeUpdate
    Assert-True ($safeUpdated.Success -and $safeUpdated.Updated -and $safeUpdated.Behind -eq 1) '安全更新在干净工作区快进'
    Assert-True (([IO.File]::ReadAllText($workMarker)).Trim() -eq '# v3') '安全更新后内容为远端 v3'

    # -Force：旧目录备份后按本地离线包重装（完全离线）
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $pkgSource = Join-Path $root 'pkg-source'
    $pkgRoot = Join-Path $pkgSource 'scripts-main'
    New-Item -ItemType Directory -Path (Join-Path $pkgRoot 'PS/Deploy'), (Join-Path $pkgRoot 'PS/Init') -Force | Out-Null
    [IO.File]::WriteAllText((Join-Path $pkgRoot 'PS/Deploy/Deploy.psd1'), "@{ ModuleVersion = '0.0.1' }`n")
    [IO.File]::WriteAllText((Join-Path $pkgRoot 'PS/Init/Init.psd1'), "@{ ModuleVersion = '0.0.1' }`n")
    [IO.File]::WriteAllText((Join-Path $pkgRoot '.gitattributes'), "* text=auto`n")
    $zipPath = Join-Path $root 'scripts-main.zip'
    [System.IO.Compression.ZipFile]::CreateFromDirectory($pkgSource, $zipPath)
    $oldRepo = Join-Path $root 'existing-repo'
    New-Item -ItemType Directory -Path $oldRepo -Force | Out-Null
    [IO.File]::WriteAllText((Join-Path $oldRepo 'old-marker.txt'), "old`n")
    $deployResult = Deploy-CxxuPsModules -RepoPath $oldRepo -NewPsPath (Join-Path $oldRepo 'PS') -Sandbox -KeepSandbox -Force -Mode Default -PackagePath $zipPath -GithubMirror '' -Confirm:$false
    Assert-True ($deployResult.DeployManifest -and $deployResult.InitManifest -and $deployResult.GitAttributes) '离线包重装产出必需文件'
    $backups = @(Get-ChildItem -LiteralPath $root -Directory -Filter 'existing-repo.bak.*')
    Assert-True ($backups.Count -eq 1) '-Force 将旧目录备份为 .bak.<时间戳>'
    Assert-True (Test-Path -LiteralPath (Join-Path $backups[0].FullName 'old-marker.txt')) '备份目录保留旧内容'
    Assert-True (Test-Path -LiteralPath (Join-Path $oldRepo 'PS/Deploy/Deploy.psd1')) '新目录为重新部署内容'
    $forceSafeRejected = $false
    try
    {
        $null = Deploy-CxxuPsModules -RepoPath $oldRepo -NewPsPath (Join-Path $oldRepo 'PS') -Sandbox -Confirm:$false -Force -SafeUpdate
    }
    catch
    {
        $forceSafeRejected = $true
    }
    Assert-True $forceSafeRejected '-Force 与 -SafeUpdate 互斥'

    Write-Host 'DEPLOY SCRIPT TESTS PASSED' -ForegroundColor Green
}
finally
{
    foreach ($name in $savedEnv.Keys)
    {
        [Environment]::SetEnvironmentVariable($name, $savedEnv[$name])
    }
    Remove-Item -LiteralPath $root -Recurse -Force -ErrorAction SilentlyContinue
}
