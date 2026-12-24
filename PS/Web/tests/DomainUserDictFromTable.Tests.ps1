<#
.SYNOPSIS
Verify Get-DomainUserDictFromTable decodes legacy/unified tables robustly and maps headers/users.
.EXAMPLE
pwsh -NoProfile -File ./PS/Web/tests/DomainUserDictFromTable.Tests.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File ./PS/Web/tests/DomainUserDictFromTable.Tests.ps1
#>
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path $PSScriptRoot '../../Text/Text.psd1') -Force -DisableNameChecking
Import-Module (Join-Path $PSScriptRoot '../Web.psd1') -Force -DisableNameChecking

$tempRoot = Join-Path ([System.IO.Path]::GetTempPath()) ('web-table-' + [Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $tempRoot -Force | Out-Null
$dict = @{ '张三' = 'zs'; '李四' = 'ls'; '王五' = 'ww' }
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$utf8Bom = New-Object System.Text.UTF8Encoding($true)
$gb18030 = [System.Text.Encoding]::GetEncoding(54936)
$utf16Le = New-Object System.Text.UnicodeEncoding($false, $true)
$utf16Be = New-Object System.Text.UnicodeEncoding($true, $true)
$utf32Le = New-Object System.Text.UTF32Encoding($false, $true)
$utf32Be = New-Object System.Text.UTF32Encoding($true, $true)

function Assert-True
{
    param([bool]$Condition, [string]$Message)
    if (-not $Condition)
    {
        throw "Assertion failed: $Message"
    }
}

function Write-Fixture
{
    param([string]$Name, [byte[]]$Bytes)
    $path = Join-Path $tempRoot $Name
    [System.IO.File]::WriteAllBytes($path, $Bytes)
    return $path
}

function Get-BomBytes
{
    param([System.Text.Encoding]$Encoding, [string]$Text)
    return [byte[]]($Encoding.GetPreamble() + $Encoding.GetBytes($Text))
}

function Get-Row
{
    param([string]$Path, [hashtable]$Owners = $dict, [switch]$KeepWWW)
    $rows = @(Get-DomainUserDictFromTable -Table $Path -Structure 'Domain,User' -SiteOwnersDict $Owners -KeepWWW:$KeepWWW -ErrorAction Stop)
    Assert-True ($rows.Count -gt 0) "expected at least one row from $Path"
    return $rows[0]
}

try
{
    $legacyText = "example.com`t张三`nsecond.example`t李四`n"

    $row = Get-Row (Write-Fixture 'legacy-utf8.conf' ($utf8NoBom.GetBytes($legacyText)))
    Assert-True ($row.Domain -eq 'example.com' -and $row.User -eq 'zs') 'UTF-8 no BOM legacy table mismatch'

    $row = Get-Row (Write-Fixture 'legacy-utf8-bom.conf' (Get-BomBytes $utf8Bom $legacyText))
    Assert-True ($row.Domain -eq 'example.com' -and $row.User -eq 'zs') 'UTF-8 BOM legacy table mismatch'

    $row = Get-Row (Write-Fixture 'legacy-gb18030.conf' ($gb18030.GetBytes($legacyText)))
    Assert-True ($row.Domain -eq 'example.com' -and $row.User -eq 'zs') 'GB18030 legacy table mismatch'

    $row = Get-Row (Write-Fixture 'legacy-utf16le.conf' (Get-BomBytes $utf16Le $legacyText))
    Assert-True ($row.Domain -eq 'example.com' -and $row.User -eq 'zs') 'UTF-16 LE legacy table mismatch'

    $row = Get-Row (Write-Fixture 'legacy-utf16be.conf' (Get-BomBytes $utf16Be $legacyText))
    Assert-True ($row.Domain -eq 'example.com' -and $row.User -eq 'zs') 'UTF-16 BE legacy table mismatch'

    $row = Get-Row (Write-Fixture 'legacy-utf32le.conf' (Get-BomBytes $utf32Le $legacyText))
    Assert-True ($row.Domain -eq 'example.com' -and $row.User -eq 'zs') 'UTF-32 LE legacy table mismatch'

    $row = Get-Row (Write-Fixture 'legacy-utf32be.conf' (Get-BomBytes $utf32Be $legacyText))
    Assert-True ($row.Domain -eq 'example.com' -and $row.User -eq 'zs') 'UTF-32 BE legacy table mismatch'

    $row = Get-Row (Write-Fixture 'legacy-spaces.conf' ($utf8NoBom.GetBytes("www.example.com    张三`nexample.org 李四`n")))
    Assert-True ($row.Domain -eq 'example.com' -and $row.User -eq 'zs') 'whitespace legacy table mismatch'
    $wwwPath = Write-Fixture 'legacy-spaces-www.conf' ($utf8NoBom.GetBytes("www.example.com    张三`n"))
    $row = Get-Row $wwwPath -KeepWWW
    Assert-True ($row.Domain -eq 'www.example.com' -and $row.User -eq 'zs') 'KeepWWW mismatch'

    $row = Get-Row (Write-Fixture 'legacy-gluing.conf' ($utf8NoBom.GetBytes("example.com张三`n")))
    Assert-True ($row.Domain -eq 'example.com' -and $row.User -eq 'zs') 'CJK adjacency split mismatch'

    $row = Get-Row (Write-Fixture 'legacy-header-csv.conf' ($utf8NoBom.GetBytes("Domain,User`r`nexample.com,张三`r`n")))
    Assert-True ($row.Domain -eq 'example.com' -and $row.User -eq 'zs') 'header CSV legacy table mismatch'

    $unifiedTsv = "域名`t注册商`tCF账号`t数据采集员`t模板`t网站标题`t限制品类等级`t服务器`t反代ip`n" +
        "example.com`tspaceship`tndf00`t张三`t7.fr`t示例标题`t0`t192.0.2.20`t192.0.2.20`n" +
        "second.example`t飞船`tcf10`t李四`t4.us`t`t1`t192.0.2.20`t192.0.2.20`n"
    $row = Get-Row (Write-Fixture 'unified.tsv' ($utf8NoBom.GetBytes($unifiedTsv)))
    Assert-True ($row.Domain -eq 'example.com' -and $row.User -eq 'zs') 'unified TSV header mapping mismatch'
    $row = Get-Row (Write-Fixture 'unified-gbk.tsv' ($gb18030.GetBytes($unifiedTsv)))
    Assert-True ($row.Domain -eq 'example.com' -and $row.User -eq 'zs') 'unified GBK TSV header mapping mismatch'

    $unifiedCsv = "domain,registrar,user,title,server`r`nexample.com,spaceship,张三,`"hello, world`",192.0.2.20`r`n"
    $row = Get-Row (Write-Fixture 'unified.csv' ($utf8NoBom.GetBytes($unifiedCsv)))
    Assert-True ($row.Domain -eq 'example.com' -and $row.User -eq 'zs') 'unified CSV header mapping mismatch'

    $empty = Write-Fixture 'empty.conf' ([byte[]]@())
    $rows = @(Get-DomainUserDictFromTable -Table $empty -Structure 'Domain,User' -SiteOwnersDict $dict -ErrorAction Stop)
    Assert-True ($rows.Count -eq 0) 'empty file should return no rows'

    $badUser = Write-Fixture 'legacy-bad-user.conf' ($utf8NoBom.GetBytes("example.com`t不存在`n"))
    $caught = $null
    try
    {
        $null = Get-DomainUserDictFromTable -Table $badUser -Structure 'Domain,User' -SiteOwnersDict $dict -ErrorAction Stop
    }
    catch
    {
        $caught = $_.Exception.Message
    }
    Assert-True ($null -ne $caught) 'missing user mapping must throw'
    Assert-True ($caught -match 'Translate user name \[不存在\]' -and $caught -match 'utf-8') 'missing user error should include decoded name and encoding'

    $badBom = Write-Fixture 'bad-bom.conf' ([byte[]]@(0xEF, 0xBB, 0xBF, 0xFF, 0xFE))
    $caught = $null
    try
    {
        $null = Get-DomainUserDictFromTable -Table $badBom -Structure 'Domain,User' -SiteOwnersDict $dict -ErrorAction Stop
    }
    catch
    {
        $caught = $_.Exception.Message
    }
    Assert-True ($null -ne $caught -and $caught -match 'UTF-8 BOM') 'invalid UTF-8 BOM must throw clear error'

    $caught = $null
    try
    {
        $null = Get-DomainUserDictFromTable -Table (Join-Path $tempRoot 'missing.conf') -TableMode FromFile -SiteOwnersDict $dict -ErrorAction Stop
    }
    catch
    {
        $caught = $_.Exception.Message
    }
    Assert-True ($null -ne $caught -and $caught -match '表文件不存在') 'explicit FromFile missing path must throw'

    Write-Output 'DomainUserDictFromTable tests passed.'
}
finally
{
    Remove-Item -LiteralPath $tempRoot -Recurse -Force -ErrorAction SilentlyContinue
}
