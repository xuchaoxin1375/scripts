<#
.SYNOPSIS
共享的 Python CLI 调用辅助函数，供 WordPress / WpOnline 等模块的薄包装使用。

.DESCRIPTION
只负责定位仓库 Python 入口、统一 UTF-8、临时环境变量注入、转发参数与退出码；
不包含业务逻辑。模块通过点源加载本文件，无需额外模块依赖。
#>

$script:WpPythonCliSharedDir = $PSScriptRoot

function Invoke-WpPythonCli
{
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)]
        [string]$Script,
        [string[]]$Arguments = @(),
        [string]$Python = '',
        [hashtable]$Environment = @{}
    )

    $env:PYTHONUTF8 = '1'
    $OutputEncoding = [System.Text.Encoding]::UTF8
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8

    $pysDir = if ($env:PYS)
    {
        $env:PYS
    }
    else
    {
        Join-Path $script:WpPythonCliSharedDir '../../wp/woocommerce/woo_df/pys'
    }
    if (-not (Test-Path -LiteralPath $pysDir))
    {
        throw "找不到 Python 包目录：$pysDir；请设置环境变量 PYS。"
    }
    $scriptPath = if ([System.IO.Path]::IsPathRooted($Script))
    {
        $Script
    }
    else
    {
        Join-Path $pysDir $Script
    }
    if (-not (Test-Path -LiteralPath $scriptPath))
    {
        throw "找不到 Python 入口：$scriptPath"
    }

    $pythonExe = if ($Python)
    {
        $Python
    }
    elseif ($env:PYTHON)
    {
        $env:PYTHON
    }
    else
    {
        'python'
    }
    $pythonCommand = Get-Command $pythonExe -CommandType Application -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if (-not $pythonCommand)
    {
        throw "找不到 Python 解释器：$pythonExe；请安装 Python 或设置环境变量 PYTHON。"
    }

    $processArgs = @('-X', 'utf8', $scriptPath)
    foreach ($item in @($Arguments))
    {
        if ($null -ne $item)
        {
            $processArgs += [string]$item
        }
    }

    $saved = @{}
    foreach ($name in @($Environment.Keys))
    {
        $key = [string]$name
        $saved[$key] = [Environment]::GetEnvironmentVariable($key, 'Process')
        [Environment]::SetEnvironmentVariable($key, [string]$Environment[$name], 'Process')
    }

    try
    {
        Write-Verbose ("调用 Python：{0} {1}" -f $pythonCommand.Source, ($processArgs -join ' '))
        & $pythonCommand.Source @processArgs | Out-Host
        $exitCode = $LASTEXITCODE
        if ($null -eq $exitCode)
        {
            $exitCode = 0
        }
        return [int]$exitCode
    }
    finally
    {
        foreach ($key in @($saved.Keys))
        {
            [Environment]::SetEnvironmentVariable($key, $saved[$key], 'Process')
        }
    }
}
