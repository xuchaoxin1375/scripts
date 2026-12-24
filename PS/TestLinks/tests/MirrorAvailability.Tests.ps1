<#
.SYNOPSIS
Verify Test-MirrorAvailability does not retry GET after an HTTP 429 HEAD response.
.EXAMPLE
pwsh -NoProfile -File ./PS/TestLinks/tests/MirrorAvailability.Tests.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File ./PS/TestLinks/tests/MirrorAvailability.Tests.ps1
#>
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path $PSScriptRoot '../TestLinks.psd1') -Force -DisableNameChecking

$script:headCalls = 0
$script:getCalls = 0
$script:headMode = '429'
$script:getMode = '200'

function global:Invoke-WebRequest
{
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][string]$Uri,
        [string]$Method = 'Get',
        [switch]$UseBasicParsing,
        [int]$TimeoutSec = 15
    )
    if ($Method -eq 'Head')
    {
        $script:headCalls++
        if ($script:headMode -eq '429')
        {
            throw (New-Object System.Exception('Response status code does not indicate success: 429 (Too Many Requests).'))
        }
        if ($script:headMode -eq 'generic-503')
        {
            throw (New-Object System.Exception('Response status code does not indicate success: 503 (Service Unavailable).'))
        }
    }
    $script:getCalls++
    if ($script:getMode -eq '200')
    {
        return [pscustomobject]@{ StatusCode = 200 }
    }
    throw (New-Object System.Exception("Response status code does not indicate success: $($script:getMode)."))
}

function Assert-True
{
    param([bool]$Condition, [string]$Message)
    if (-not $Condition) { throw "Assertion failed: $Message" }
}

try
{
    $script:headMode = '429'
    $script:getMode = '200'
    $script:headCalls = 0
    $script:getCalls = 0
    $available = Test-MirrorAvailability -Url 'https://mirror.invalid/' -TimeoutSec 1
    Assert-True (-not $available) '429 HEAD should be unavailable'
    Assert-True ($script:headCalls -eq 1) '429 HEAD should be called once'
    Assert-True ($script:getCalls -eq 0) '429 must not fall back to GET on the same mirror'

    $script:headMode = 'generic-503'
    $script:getMode = '200'
    $script:headCalls = 0
    $script:getCalls = 0
    $available = Test-MirrorAvailability -Url 'https://mirror.invalid/' -TimeoutSec 1
    Assert-True $available 'non-429 HEAD failure should still try GET'
    Assert-True ($script:headCalls -eq 1 -and $script:getCalls -eq 1) 'non-429 fallback count'

    $repo = Join-Path ([System.IO.Path]::GetTempPath()) ('testlinks-git-' + [Guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $repo -Force | Out-Null
    try
    {
        & git init -q $repo
        & git -C $repo config user.email 'test@example.com'
        & git -C $repo config user.name 'test'
        Set-Content -LiteralPath (Join-Path $repo 'a.txt') -Value 'one' -Encoding ASCII
        & git -C $repo add a.txt
        & git -C $repo commit -q -m initial
        Assert-True ($LASTEXITCODE -eq 0) 'local git fixture commit'
        $probe = Test-GitRemoteUrl -Url $repo -TimeoutSec 5 -Detailed
        Assert-True ($probe.Ok -and $probe.ExitCode -eq 0 -and [string]::IsNullOrEmpty([string]$probe.Error)) 'git ls-remote success with empty stderr'
    }
    finally
    {
        Remove-Item -LiteralPath $repo -Recurse -Force -ErrorAction SilentlyContinue
    }

    Write-Output 'MirrorAvailability tests passed.'
}
finally
{
    Remove-Item -Path 'Function:\global:Invoke-WebRequest' -ErrorAction SilentlyContinue
}
