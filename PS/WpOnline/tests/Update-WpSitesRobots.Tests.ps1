<#
.SYNOPSIS
Verify Update-WpSitesRobots rewrites sitemap directives idempotently.
.EXAMPLE
pwsh -NoProfile -File ./PS/WpOnline/tests/Update-WpSitesRobots.Tests.ps1
#>
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path $PSScriptRoot '../WpOnline.psd1') -Force

$tempRoot = Join-Path ([System.IO.Path]::GetTempPath()) ('wp-online-robots-' + [Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $tempRoot -Force | Out-Null

function Assert-True
{
    param([bool]$Condition, [string]$Message)
    if (-not $Condition)
    {
        throw "Assertion failed: $Message"
    }
}

try
{
    # Rewrites an existing file with CRLF and old sitemap rows, preserving rules.
    $robots = Join-Path $tempRoot 'robots-existing.txt'
    $existing = "User-agent: *`r`nDisallow: /wp-admin/`r`nSitemap: https://www.old.example/sitemap.xml`r`nsitemap: http://old.example/other.xml`r`nAllow: /wp-content/uploads/`r`n"
    [System.IO.File]::WriteAllText($robots, $existing, (New-Object System.Text.UTF8Encoding($true)))
    $result = Update-WpSitesRobots -Path $robots -Domain 'https://WWW.Example.COM/path?x=1'
    Assert-True ($null -eq $result) 'function should not emit pipeline objects'
    $text = [System.IO.File]::ReadAllText($robots, [System.Text.Encoding]::UTF8)
    $bytes = [System.IO.File]::ReadAllBytes($robots)
    Assert-True ($bytes[0] -ne 0xEF) 'output must not contain UTF-8 BOM'
    Assert-True (-not $text.Contains("`r")) 'output must use LF line endings'
    Assert-True ($text.Contains("User-agent: *`nDisallow: /wp-admin/`nAllow: /wp-content/uploads/")) 'existing rules must be preserved'
    Assert-True (-not $text.Contains('old.example')) 'old sitemap rows must be removed'
    $sitemapLines = @($text -split "`n" | Where-Object { $_ -match '^Sitemap:' })
    Assert-True ($sitemapLines.Count -eq 3) 'must contain exactly three sitemap rows'
    Assert-True ($sitemapLines[0] -ceq 'Sitemap: https://www.example.com/sitemap_index.xml') 'first sitemap mismatch'
    Assert-True ($sitemapLines[1] -ceq 'Sitemap: https://www.example.com/sitemap_more.xml') 'second sitemap mismatch'
    Assert-True ($sitemapLines[2] -ceq 'Sitemap: https://www.example.com/sitemap_new.xml') 'third sitemap mismatch'
    Assert-True ($text.EndsWith("`n")) 'output must end with newline'

    $first = [System.IO.File]::ReadAllText($robots, [System.Text.Encoding]::UTF8)
    $null = Update-WpSitesRobots -Path $robots -Domain 'example.com'
    $second = [System.IO.File]::ReadAllText($robots, [System.Text.Encoding]::UTF8)
    Assert-True ($first -ceq $second) 'second run must be idempotent'
    $leaked = @(Get-ChildItem -LiteralPath $tempRoot -Filter '.robots.txt.tmp.*' -Force)
    Assert-True ($leaked.Count -eq 0) 'temporary file must be cleaned up'

    # Initializes a missing file from the supplied template.
    $template = Join-Path $tempRoot 'robots-template.txt'
    [System.IO.File]::WriteAllText($template, "User-agent: *`nDisallow: /`n", (New-Object System.Text.UTF8Encoding($false)))
    $fresh = Join-Path $tempRoot 'robots-fresh.txt'
    $null = Update-WpSitesRobots -Path $fresh -Domain 'www.fresh.example' -TemplatePath $template
    $freshText = [System.IO.File]::ReadAllText($fresh, [System.Text.Encoding]::UTF8)
    Assert-True ($freshText.StartsWith("User-agent: *`nDisallow: /`n`nSitemap:")) 'template rules must be copied first'
    Assert-True ($freshText.Contains('https://www.fresh.example/sitemap_index.xml')) 'fresh sitemap must use normalized domain'

    # Creates a sitemap-only file when both the target and template are missing.
    $bare = Join-Path $tempRoot 'robots-bare.txt'
    $null = Update-WpSitesRobots -Path $bare -Domain 'bare.example' -TemplatePath (Join-Path $tempRoot 'missing-template.txt')
    $bareLines = @([System.IO.File]::ReadAllLines($bare, [System.Text.Encoding]::UTF8))
    Assert-True ($bareLines.Count -eq 3) 'bare file must contain only three sitemap rows'
    Assert-True ($bareLines[0] -ceq 'Sitemap: https://www.bare.example/sitemap_index.xml') 'bare first sitemap mismatch'

    # Rejects invalid domain and missing parent directory.
    $threw = $false
    try
    {
        $null = Update-WpSitesRobots -Path $robots -Domain ' '
    }
    catch
    {
        $threw = $true
    }
    Assert-True $threw 'blank domain must throw'

    $threw = $false
    try
    {
        $null = Update-WpSitesRobots -Path (Join-Path $tempRoot 'missing-dir/robots.txt') -Domain 'example.com'
    }
    catch
    {
        $threw = $true
    }
    Assert-True $threw 'missing parent directory must throw'

    Write-Output 'PASS: Update-WpSitesRobots rewrite, template fallback, normalization, idempotence and validation'
}
finally
{
    if (Test-Path -LiteralPath $tempRoot)
    {
        Remove-Item -LiteralPath $tempRoot -Recurse -Force -ErrorAction SilentlyContinue
    }
}
