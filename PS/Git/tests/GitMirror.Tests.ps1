<#
.SYNOPSIS
Verify Git mirror failure classification, cooldown backoff, candidate filtering and remote repair.
.EXAMPLE
pwsh -NoProfile -File ./PS/Git/tests/GitMirror.Tests.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File ./PS/Git/tests/GitMirror.Tests.ps1
#>
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path $PSScriptRoot '../../TestLinks/TestLinks.psd1') -Force -DisableNameChecking
Import-Module (Join-Path $PSScriptRoot '../Git.psd1') -Force -DisableNameChecking

$tmp = Join-Path ([System.IO.Path]::GetTempPath()) ('gitmirror-' + [Guid]::NewGuid().ToString('N'))
$mirrorDir = Join-Path $tmp 'mirror-config'
$globalCfg = Join-Path $tmp 'gitconfig'
New-Item -ItemType Directory -Path $mirrorDir -Force | Out-Null
$oldEnv = @{
    PSGITMIRROR_CONFIG_DIR     = $env:PSGITMIRROR_CONFIG_DIR
    PsGithubMirror             = $env:PsGithubMirror
    PsGithubMirrorCandidates   = $env:PsGithubMirrorCandidates
    PsGithubMirrorCooldownSec  = $env:PsGithubMirrorCooldownSec
    PsGithubMirrorMaxCooldownSec = $env:PsGithubMirrorMaxCooldownSec
    GIT_CONFIG_GLOBAL          = $env:GIT_CONFIG_GLOBAL
}

function Assert-True
{
    param([bool]$Condition, [string]$Message)
    if (-not $Condition) { throw "Assertion failed: $Message" }
}

try
{
    $env:PSGITMIRROR_CONFIG_DIR = $mirrorDir
    $env:PsGithubMirror = ''
    $env:PsGithubMirrorCandidates = ''
    $env:PsGithubMirrorCooldownSec = '60'
    $env:PsGithubMirrorMaxCooldownSec = '600'
    $env:GIT_CONFIG_GLOBAL = $globalCfg

    $info429 = Get-GitMirrorFailureInfo -Text 'remote: 429 Too Many Requests: GitHub request failed with status 429.' -ExitCode 128
    Assert-True ($info429.IsMirrorFailure -and $info429.Reason -eq 'rate-limit' -and $info429.StatusCode -eq 429 -and $info429.CanFailover) '429 classification'
    $infoRetry = Get-GitMirrorFailureInfo -Text "HTTP 429`nRetry-After: 120" -ExitCode 1
    Assert-True ($infoRetry.Reason -eq 'rate-limit' -and $infoRetry.RetryAfterSec -eq 120) 'Retry-After parsing'
    $infoRetryLong = Get-GitMirrorFailureInfo -Text "HTTP 429`nRetry-After: 99999" -ExitCode 1
    $clamped = & (Get-Module Git) {
        param($Info)
        New-GitMirrorCooldownEntry -Prefix 'https://retry.example' -Info $Info -BaseCooldownSec 60 -MaxCooldownSec 600
    } $infoRetryLong
    $clampedDelay = ([datetime]::Parse([string]$clamped.until, [System.Globalization.CultureInfo]::InvariantCulture) - (Get-Date)).TotalSeconds
    Assert-True ($clampedDelay -le 601) 'Retry-After cooldown respects MaxCooldownSec'
    $info403 = Get-GitMirrorFailureInfo -Text 'remote: Access to proxy rules is forbidden on this hostname: gh-proxy.com' -ExitCode 128
    Assert-True ($info403.IsMirrorFailure -and $info403.Reason -eq 'forbidden' -and $info403.StatusCode -eq 403) '403 classification'
    $infoAuth = Get-GitMirrorFailureInfo -Text 'fatal: Authentication failed for https://github.com/example/repo.git' -ExitCode 128
    Assert-True ($infoAuth.Reason -eq 'auth' -and -not $infoAuth.IsMirrorFailure -and $infoAuth.CanFailover) 'auth classification'
    $infoConflict = Get-GitMirrorFailureInfo -Text "CONFLICT (content): Merge conflict in a.txt`nAutomatic merge failed; fix conflicts" -ExitCode 1
    Assert-True ($infoConflict.Reason -eq 'conflict' -and -not $infoConflict.CanFailover) 'conflict classification'
    $infoTimeout = Get-GitMirrorFailureInfo -Text 'timeout after 5s' -ExitCode 1
    Assert-True ($infoTimeout.Reason -eq 'network' -and $infoTimeout.IsMirrorFailure) 'timeout classification'

    $prefix = 'https://gh-proxy.org'
    $record1 = Register-GitMirrorFailure -Prefix $prefix -Info $info429
    Assert-True ($record1.Recorded -and $record1.Failures -eq 1 -and $record1.CooldownSec -gt 50) 'first failure cooldown'
    $available = @(Get-GitMirrorCandidates -Prefixes @($prefix, 'https://ghfast.top', 'https://ghproxy.net'))
    Assert-True ($available.Count -eq 2 -and $available[0] -eq 'https://ghfast.top') 'cooldown candidate filtering'
    $all = @(Get-GitMirrorCandidates -Prefixes @($prefix, 'https://ghfast.top') -IncludeCooling)
    Assert-True ($all.Count -eq 2 -and $all[0] -eq $prefix) 'IncludeCooling'

    $record2 = Register-GitMirrorFailure -Prefix $prefix -Info $info429
    Assert-True ($record2.Recorded -and $record2.Failures -eq 2 -and $record2.CooldownSec -gt $record1.CooldownSec) 'exponential backoff'

    $status = Get-GitMirrorStatus
    Assert-True ($status.Cooldowns.Count -eq 1 -and $status.Cooldowns[0].Prefix -eq $prefix -and $status.Cooldowns[0].Failures -eq 2) 'status cooldown'
    $authRecord = Register-GitMirrorFailure -Prefix 'https://ghfast.top' -Info $infoAuth
    Assert-True (-not $authRecord.Recorded) 'non-mirror/auth failure must not cool mirror'

    $cleared = Clear-GitMirrorCooldown -Prefix $prefix
    Assert-True ($cleared.Changed -and @($cleared.Cleared).Count -eq 1) 'clear cooldown'
    $available = @(Get-GitMirrorCandidates -Prefixes @($prefix, 'https://ghfast.top'))
    Assert-True ($available.Count -eq 2 -and $available[0] -eq $prefix) 'candidate restored after clear'

    $repoRoot = Join-Path $tmp 'repos-root'
    New-Item -ItemType Directory -Path $repoRoot -Force | Out-Null
    Update-GitMirrorConfig -Prefix $prefix -RepoRoot $repoRoot -Quiet | Out-Null
    $incText = Get-Content -LiteralPath (Join-Path $mirrorDir 'github-mirror.inc') -Raw
    Assert-True ($incText -match [regex]::Escape("$prefix/https://github.com/") -and $incText -match 'pushInsteadOf') 'inc mirror rules written'
    $status = Get-GitMirrorStatus
    Assert-True ($status.Prefix -eq $prefix -and $status.Source -eq 'explicit' -and $status.IncludeIf) 'explicit state and includeIf'

    $cached = Update-GitMirrorConfig -RepoRoot $repoRoot -Quiet
    Assert-True ($cached.Prefix -eq $prefix -and $cached.Source -eq 'cache') 'fresh cache reuse'

    Update-GitMirrorConfig -Prefix '' -RepoRoot $repoRoot -Quiet | Out-Null
    $incText = Get-Content -LiteralPath (Join-Path $mirrorDir 'github-mirror.inc') -Raw
    Assert-True ($incText -match 'No mirror selected') 'direct inc written'

    Update-GitMirrorConfig -Prefix $prefix -RepoRoot $repoRoot -Quiet | Out-Null
    Register-GitMirrorFailure -Prefix $prefix -Info $info429 | Out-Null
    $fallback = Update-GitMirrorConfig -Candidates @($prefix) -Force -RepoRoot $repoRoot -Quiet
    Assert-True ($fallback.Prefix -eq '' -and $fallback.Source -eq 'cooldown') 'all candidates cooling falls back direct'

    $probeFallback = Update-GitMirrorConfig -Candidates @('http://127.0.0.1:1') -Force -ProbeTimeoutSec 1 -RepoRoot $repoRoot -Quiet
    Assert-True ($probeFallback.Prefix -eq '' -and $probeFallback.Source -eq 'probe') 'probe failure falls back direct'
    $probeStatus = Get-GitMirrorStatus
    $probeCooldown = @($probeStatus.Cooldowns | Where-Object { $_.Prefix -eq 'http://127.0.0.1:1' })
    Assert-True ($probeCooldown.Count -eq 1 -and $probeCooldown[0].Reason -eq 'network') 'probe failure records cooldown'

    $repoUrl = 'https://gh-proxy.org/https://github.com/example/demo.git/'
    $workRepo = Join-Path $tmp 'demo-repo'
    New-Item -ItemType Directory -Path $workRepo -Force | Out-Null
    & git -C $workRepo init -q
    Assert-True ($LASTEXITCODE -eq 0) 'temp git init'
    & git -C $workRepo remote add origin $repoUrl
    & git -C $workRepo config --add remote.origin.pushurl $repoUrl
    & git -C $workRepo config --add remote.origin.pushurl 'https://gitee.com/example/demo.git'
    Repair-GitMirrorRemoteUrls -Root $tmp
    $fixedOrigin = [string](& git -C $workRepo config --get remote.origin.url)
    Assert-True ($fixedOrigin -ceq 'https://github.com/example/demo.git') 'repair origin URL'
    $fixedPush = @(& git -C $workRepo config --get-all remote.origin.pushurl)
    Assert-True ($fixedPush -contains 'https://github.com/example/demo.git' -and $fixedPush -contains 'https://gitee.com/example/demo.git') 'repair push URLs'
    Assert-True (-not (($fixedPush -join ' ') -match 'gh-proxy')) 'mirror removed from push URLs'

    & git -C $workRepo remote set-url origin $repoUrl
    Repair-GitMirrorRemoteUrls -Root $workRepo
    $fixedSingle = [string](& git -C $workRepo config --get remote.origin.url)
    Assert-True ($fixedSingle -ceq 'https://github.com/example/demo.git') 'repair single repo root with trailing slash'

    & git -C $workRepo remote set-url origin $repoUrl
    & git -C $workRepo config --unset-all remote.origin.pushurl 2>$null
    & git -C $workRepo config --add remote.origin.pushurl $repoUrl
    & git -C $workRepo config --add remote.origin.pushurl 'https://gitee.com/example/demo.git'
    Repair-GitMirrorRemoteUrls -Root $workRepo -MirrorPrefix 'https://ghproxy.net/'
    $updatedOrigin = [string](& git -C $workRepo config --get remote.origin.url)
    Assert-True ($updatedOrigin -ceq 'https://ghproxy.net/https://github.com/example/demo.git') 'update mirror prefix on origin'
    $updatedPush = @(& git -C $workRepo config --get-all remote.origin.pushurl)
    Assert-True ($updatedPush -contains 'https://ghproxy.net/https://github.com/example/demo.git' -and $updatedPush -contains 'https://gitee.com/example/demo.git') 'update mirror prefix on pushurls'
    Repair-GitMirrorRemoteUrls -Root $workRepo
    $restoredOrigin = [string](& git -C $workRepo config --get remote.origin.url)
    Assert-True ($restoredOrigin -ceq 'https://github.com/example/demo.git') 'remove updated mirror prefix'
    $rejected = $false
    try { Repair-GitMirrorRemoteUrls -Root $workRepo -MirrorPrefix 'ftp://ghproxy.net' } catch { $rejected = $true }
    Assert-True $rejected 'reject non-http mirror prefix'

    Write-Output 'GitMirror tests passed.'
}
finally
{
    foreach ($name in $oldEnv.Keys)
    {
        if ($null -eq $oldEnv[$name]) { Remove-Item -Path "env:$name" -ErrorAction SilentlyContinue }
        else { Set-Item -Path "env:$name" -Value $oldEnv[$name] }
    }
    Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
}
