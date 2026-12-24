<#
.SYNOPSIS
Verify RepoSync mirror candidates, cooldown filtering, direct bypass URL and network helper paths.
.EXAMPLE
pwsh -NoProfile -File ./PS/RepoSync/tests/RepoSyncMirror.Tests.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File ./PS/RepoSync/tests/RepoSyncMirror.Tests.ps1
#>
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path $PSScriptRoot '../../TestLinks/TestLinks.psd1') -Force -DisableNameChecking
Import-Module (Join-Path $PSScriptRoot '../../Git/Git.psd1') -Force -DisableNameChecking
Import-Module (Join-Path $PSScriptRoot '../RepoSync.psd1') -Force -DisableNameChecking

$tmp = Join-Path ([System.IO.Path]::GetTempPath()) ('reposync-mirror-' + [Guid]::NewGuid().ToString('N'))
$mirrorDir = Join-Path $tmp 'mirror-config'
New-Item -ItemType Directory -Path $mirrorDir -Force | Out-Null
$oldMirrorDir = $env:PSGITMIRROR_CONFIG_DIR
$oldPrompt = $env:GIT_TERMINAL_PROMPT

function Assert-True
{
    param([bool]$Condition, [string]$Message)
    if (-not $Condition) { throw "Assertion failed: $Message" }
}

try
{
    $env:PSGITMIRROR_CONFIG_DIR = $mirrorDir
    $env:GIT_TERMINAL_PROMPT = '0'
    $module = Get-Module RepoSync
    $direct = 'https://github.com/example/demo.git'

    $sources = @(& $module {
        param($Url)
        Get-RepoSyncMirrorSources -DirectUrl $Url -MirrorPrefixes @('https://gh-proxy.org', 'https://ghfast.top') -RepoSourceName 'github'
    } $direct)
    Assert-True ($sources.Count -eq 3) 'github sources include mirrors and direct'
    Assert-True ($sources[0].Url -eq 'https://gh-proxy.org/https://github.com/example/demo.git') 'mirror URL format'
    Assert-True ($sources[0].IsMirror) 'mirror flag'
    Assert-True ($sources[2].Url -eq 'https://github.com:443/example/demo.git' -and -not $sources[2].IsMirror) 'direct bypass URL'

    $info429 = Get-GitMirrorFailureInfo -Text '429 Too Many Requests' -ExitCode 1
    Register-GitMirrorFailure -Prefix 'https://gh-proxy.org' -Info $info429 | Out-Null
    $filtered = @(& $module {
        param($Url)
        Get-RepoSyncMirrorSources -DirectUrl $Url -MirrorPrefixes @('https://gh-proxy.org', 'https://ghfast.top') -RepoSourceName 'github'
    } $direct)
    Assert-True ($filtered.Count -eq 2 -and $filtered[0].Prefix -eq 'https://ghfast.top') 'cooldown filtering in RepoSync'

    $gitee = @(& $module {
        param($Url)
        Get-RepoSyncMirrorSources -DirectUrl $Url -MirrorPrefixes @('https://gh-proxy.org') -RepoSourceName 'gitee'
    } 'https://gitee.com/example/demo.git')
    Assert-True ($gitee.Count -eq 1 -and $gitee[0].Url -eq 'https://gitee.com/example/demo.git' -and -not $gitee[0].IsMirror) 'gitee source stays direct'

    # Local bare repository exercise for clone/fetch/pull helper paths (no network).
    $bare = Join-Path $tmp 'bare.git'
    $seed = Join-Path $tmp 'seed'
    $clonePath = Join-Path $tmp 'clone'
    & git init --bare -q $bare
    Assert-True ($LASTEXITCODE -eq 0) 'bare init'
    & git clone -q $bare $seed
    & git -C $seed config user.email 'test@example.com'
    & git -C $seed config user.name 'test'
    Set-Content -Path (Join-Path $seed 'a.txt') -Value 'one'
    & git -C $seed add a.txt
    & git -C $seed commit -q -m initial
    & git -C $seed push -q origin HEAD:main
    Assert-True ($LASTEXITCODE -eq 0) 'seed push'

    $cloneResult = & $module {
        param($Bare, $Destination)
        Invoke-RepoSyncGitNetwork -Mode clone -DirectUrl $Bare -RepoSourceName 'github' -WorkingDirectory (Split-Path -Parent $Destination) -ClonePath $Destination -BaseArguments @()
    } $bare $clonePath
    Assert-True ($cloneResult.ExitCode -eq 0 -and (Test-Path -LiteralPath (Join-Path $clonePath 'a.txt'))) 'clone helper'
    $fetchResult = & $module {
        param($Bare, $RepoPath)
        Invoke-RepoSyncGitNetwork -Mode fetch -DirectUrl $Bare -RepoSourceName 'github' -Branch 'main' -WorkingDirectory $RepoPath -BaseArguments @()
    } $bare $clonePath
    Assert-True ($fetchResult.ExitCode -eq 0) 'fetch helper'
    $pullResult = & $module {
        param($Bare, $RepoPath)
        Invoke-RepoSyncGitNetwork -Mode pull -DirectUrl $Bare -RepoSourceName 'github' -Branch 'main' -WorkingDirectory $RepoPath -BaseArguments @()
    } $bare $clonePath
    Assert-True ($pullResult.ExitCode -eq 0) 'pull helper'

    Write-Output 'RepoSyncMirror tests passed.'
}
finally
{
    if ($null -eq $oldMirrorDir) { Remove-Item Env:PSGITMIRROR_CONFIG_DIR -ErrorAction SilentlyContinue }
    else { $env:PSGITMIRROR_CONFIG_DIR = $oldMirrorDir }
    if ($null -eq $oldPrompt) { Remove-Item Env:GIT_TERMINAL_PROMPT -ErrorAction SilentlyContinue }
    else { $env:GIT_TERMINAL_PROMPT = $oldPrompt }
    Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
}
