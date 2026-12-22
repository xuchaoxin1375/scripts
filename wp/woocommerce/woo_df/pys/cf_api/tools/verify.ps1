#Requires -Version 5.1
<#
.SYNOPSIS
  cf_api 引擎验证入口：CLI 单测、编译、lint 与静态类型检查。

.DESCRIPTION
  按步骤输出 PASS/FAIL/SKIP 与汇总 JSON，任一步 FAIL 即返回非零退出码。
  只覆盖留在本仓库的 CLI 引擎与引擎测试；WebUI 已拆分到 cf_dashboard，
  其验证入口见该仓库的 tools/verify.ps1。

.PARAMETER Level
  验收级别标签，仅写入汇总与输出，不改变步骤集合。默认 L2。

.EXAMPLE
  powershell -File tools/verify.ps1

.EXAMPLE
  powershell -File tools/verify.ps1 -Level L1
#>
[CmdletBinding()]
param(
  [string]$Level = 'L2'
)

$ErrorActionPreference = 'Continue'
$here = $PSScriptRoot
$root = Split-Path -Parent $here
$parent = Split-Path -Parent $root
$steps = New-Object System.Collections.ArrayList

function Add-Step {
  param([string]$Name, [string]$Status, [string]$Detail)
  [void]$steps.Add([pscustomobject]@{ name = $Name; status = $Status; detail = $Detail })
  Write-Output ("[{0}] {1} {2}" -f $Status, $Name, $Detail)
}

function Invoke-Step {
  param([string]$Name, [scriptblock]$Action)
  try {
    $out = & $Action 2>&1 | Out-String
    if ($LASTEXITCODE -eq 0) {
      Add-Step $Name 'PASS' 'exit=0'
    }
    else {
      Add-Step $Name 'FAIL' ("exit=" + $LASTEXITCODE + " " + ($out | Select-Object -Last 5))
    }
  }
  catch {
    Add-Step $Name 'FAIL' $_.Exception.Message
  }
}

Push-Location $parent
try {
  # 引擎单测（CLI 行为与邮箱转发）
  Invoke-Step 'engine-unittest' {
    & python -X utf8 -m unittest `
      cf_api.tests.test_cf_dns_reliability `
      cf_api.tests.test_email_routing_engine `
      cf_api.tests.test_email_routing_cli
  }

  # Python 语法编译
  Invoke-Step 'engine-compile' {
    & python -m py_compile cf_api/cloudflare_dns_tool.py cf_api/cloudflare_email_routing_tool.py
  }

  # Ruff（缺失则 SKIP 并给出安装指引）
  if (Get-Command ruff -ErrorAction SilentlyContinue) {
    Invoke-Step 'engine-ruff' {
      & ruff check --select F401,F811,E9 cf_api/cloudflare_dns_tool.py cf_api/cloudflare_email_routing_tool.py cf_api/tests
    }
  }
  else {
    Add-Step 'engine-ruff' 'SKIP' '未安装：pip install ruff'
  }

  # Pyright（缺失则 SKIP）
  if (Get-Command pyright -ErrorAction SilentlyContinue) {
    Invoke-Step 'engine-pyright' {
      & pyright cf_api/cloudflare_dns_tool.py cf_api/cloudflare_email_routing_tool.py
    }
  }
  else {
    Add-Step 'engine-pyright' 'SKIP' '未安装 pyright'
  }

  # 空白错误：只检查引擎跟踪路径，CRLF 差异按仓库治理豁免
  $isGitWorkTree = $false
  try {
    $isGitWorkTree = ((& git rev-parse --is-inside-work-tree 2>$null) -join '') -eq 'true'
  }
  catch {
    $isGitWorkTree = $false
  }
  if (-not $isGitWorkTree) {
    Add-Step 'whitespace-tracked' 'SKIP' '当前目录不是 Git 工作区'
  }
  else {
    Invoke-Step 'whitespace-tracked' {
      & git -c core.whitespace=cr-at-eol diff --check -- `
        cf_api/cloudflare_dns_tool.py cf_api/cloudflare_email_routing_tool.py cf_api/tests cf_api/examples cf_api/legacy
    }
  }
}
finally {
  Pop-Location
}

$failed = @($steps | Where-Object { $_.status -eq 'FAIL' }).Count
$summary = [pscustomobject]@{
  level  = $Level
  total  = $steps.Count
  failed = $failed
  steps  = $steps
  result = if ($failed -eq 0) { 'VERIFY PASS' } else { 'VERIFY FAIL' }
}
$tmp = Join-Path $env:TEMP 'cf_api_verify'
New-Item -ItemType Directory -Force -Path $tmp | Out-Null
$summary | ConvertTo-Json -Depth 5 | Out-File (Join-Path $tmp 'last.json') -Encoding utf8
Write-Output ($summary | ConvertTo-Json -Depth 5)
exit $failed
