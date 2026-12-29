<#
.SYNOPSIS
Verify Add-SSHkeyOnHost key preparation, remote install scripts and OS fallback behavior.
.EXAMPLE
pwsh -NoProfile -File ./PS/SSH/tests/AddSSHkeyOnHost.Tests.ps1
#>
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path $PSScriptRoot '../SSH.psd1') -Force
$module = Get-Module SSH

function Assert-True
{
    param([bool]$Condition, [string]$Message)
    if (-not $Condition)
    {
        throw "Assertion failed: $Message"
    }
}

function Invoke-ChildPowerShell
{
    param(
        [string]$ScriptText = '',
        [string]$EncodedCommand = '',
        [hashtable]$EnvironmentOverrides = @{}
    )
    $tempScriptFile = ''
    try
    {
        if ($EncodedCommand)
        {
            $arguments = "-NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand $EncodedCommand"
        }
        else
        {
            $tempScriptFile = Join-Path ([IO.Path]::GetTempPath()) ('cxxu-remote-script-' + [Guid]::NewGuid().ToString('N') + '.ps1')
            [IO.File]::WriteAllText($tempScriptFile, $ScriptText, (New-Object System.Text.UTF8Encoding($true)))
            $arguments = '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + $tempScriptFile + '"'
        }
        $psi = New-Object System.Diagnostics.ProcessStartInfo
        $psi.FileName = 'powershell.exe'
        $psi.Arguments = $arguments
        $psi.UseShellExecute = $false
        $psi.RedirectStandardOutput = $true
        $psi.RedirectStandardError = $true
        $psi.CreateNoWindow = $true
        foreach ($name in $EnvironmentOverrides.Keys)
        {
            $psi.EnvironmentVariables[$name] = [string]$EnvironmentOverrides[$name]
        }
        $process = [System.Diagnostics.Process]::Start($psi)
        $stdout = $process.StandardOutput.ReadToEnd()
        $stderr = $process.StandardError.ReadToEnd()
        $process.WaitForExit()
        return [pscustomobject]@{
            ExitCode = $process.ExitCode
            StdOut = $stdout.Trim()
            StdErr = $stderr.Trim()
        }
    }
    finally
    {
        if ($tempScriptFile -and (Test-Path -LiteralPath $tempScriptFile))
        {
            Remove-Item -LiteralPath $tempScriptFile -Force -ErrorAction SilentlyContinue
        }
    }
}

function Invoke-UnixShellScript
{
    param([string]$ScriptText, [string]$HomeDirectory)
    $shell = Get-Command bash -ErrorAction SilentlyContinue
    if (-not $shell)
    {
        $shell = Get-Command sh -ErrorAction SilentlyContinue
    }
    if (-not $shell)
    {
        return $null
    }
    $scriptFile = Join-Path $HomeDirectory 'install.sh'
    $text = $ScriptText.Replace("`r`n", "`n")
    [IO.File]::WriteAllText($scriptFile, $text, (New-Object System.Text.UTF8Encoding($false)))
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $shell.Source
    $psi.Arguments = '"' + $scriptFile + '"'
    $psi.UseShellExecute = $false
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.CreateNoWindow = $true
    $psi.EnvironmentVariables['HOME'] = ($HomeDirectory -replace '\\', '/')
    $process = [System.Diagnostics.Process]::Start($psi)
    $stdout = $process.StandardOutput.ReadToEnd()
    $stderr = $process.StandardError.ReadToEnd()
    $process.WaitForExit()
    return [pscustomobject]@{
        ExitCode = $process.ExitCode
        StdOut = $stdout.Trim()
        StdErr = $stderr.Trim()
    }
}

function Get-WinScriptResultInfo
{
    param([string]$StdOut)
    $lines = @($StdOut -split "`r?`n")
    $markerLine = @($lines | Where-Object { $_ -match '^OK:(ADDED|ALREADY_PRESENT):(Admin|User|Custom)$' } | Select-Object -Last 1)
    $pathLine = @($lines | Where-Object { $_ -match '^PATH:[A-Za-z0-9+/=]+$' } | Select-Object -Last 1)
    $marker = ''
    if ($markerLine.Count -gt 0) { $marker = $markerLine[0] }
    $path = ''
    if ($pathLine.Count -gt 0)
    {
        $path = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($pathLine[0].Substring(5)))
    }
    return [pscustomobject]@{ Marker = $marker; Path = $path }
}

function New-WinEnvConfig
{
    param([string]$EnvRoot, [string]$ConfigText)
    $pd = Join-Path $EnvRoot 'ProgramData'
    $up = Join-Path $EnvRoot 'UserProfile'
    $sshDir = Join-Path $pd 'ssh'
    New-Item -ItemType Directory -Path $sshDir -Force | Out-Null
    New-Item -ItemType Directory -Path $up -Force | Out-Null
    [IO.File]::WriteAllText((Join-Path $sshDir 'sshd_config'), $ConfigText, (New-Object System.Text.UTF8Encoding($false)))
    return [pscustomobject]@{ ProgramData = $pd; UserProfile = $up; Env = @{ ProgramData = $pd; USERPROFILE = $up } }
}

$tempRoot = Join-Path ([IO.Path]::GetTempPath()) ('ssh-key-on-host-' + [Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $tempRoot -Force | Out-Null

try
{
    # Local key preparation must read the key after generation and reuse existing keys.
    $keyDir = Join-Path $tempRoot 'key-home/.ssh'
    $keyLine = & $module { param($d) Get-SSHPublicKeyLine -KeyType ed25519 -Force -SshDirectory $d } $keyDir
    Assert-True ($null -ne $keyLine -and $keyLine -match '^ssh-ed25519 [A-Za-z0-9+/=]+') 'newly generated public key must be returned'
    Assert-True (Test-Path -LiteralPath (Join-Path $keyDir 'id_ed25519')) 'private key must exist after -Force generation'
    Assert-True (Test-Path -LiteralPath (Join-Path $keyDir 'id_ed25519.pub')) 'public key must exist after -Force generation'
    $keyLineAgain = & $module { param($d) Get-SSHPublicKeyLine -KeyType ed25519 -Force -SshDirectory $d } $keyDir
    Assert-True ($keyLine -ceq $keyLineAgain) 'existing key must be reused without regeneration'

    $brokenDir = Join-Path $tempRoot 'broken-home/.ssh'
    New-Item -ItemType Directory -Path $brokenDir -Force | Out-Null
    [IO.File]::WriteAllText((Join-Path $brokenDir 'id_ed25519'), 'broken', (New-Object System.Text.UTF8Encoding($false)))
    $missingPubThrew = $false
    try
    {
        $null = & $module { param($d) Get-SSHPublicKeyLine -KeyType ed25519 -SshDirectory $d } $brokenDir
    }
    catch
    {
        $missingPubThrew = $true
    }
    Assert-True $missingPubThrew 'private key without public key file must throw'

    # Windows installer: config-driven path selection, write, idempotence, newline separation, UTF-16 repair and failure paths.
    $winScript = & $module { param($k) Get-SSHWindowsKeyInstallScript -PublicKeyLine $k } $keyLine
    $userConfig = @"
PubkeyAuthentication yes
AuthorizedKeysFile      .ssh/authorized_keys
# Match Group administrators
#        AuthorizedKeysFile __PROGRAMDATA__/ssh/administrators_authorized_keys
"@
    $adminMatchConfig = @"
AuthorizedKeysFile .ssh/authorized_keys
Match Group "administrators"
       AuthorizedKeysFile __PROGRAMDATA__/ssh/administrators_authorized_keys
"@
    $existingLine = 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExistingKeyOnly existing'

    $win1 = New-WinEnvConfig -EnvRoot (Join-Path $tempRoot 'win1') -ConfigText $userConfig
    $res1 = Invoke-ChildPowerShell -ScriptText $winScript -EnvironmentOverrides $win1.Env
    $info1 = Get-WinScriptResultInfo $res1.StdOut
    $expectedAuth1 = [IO.Path]::GetFullPath((Join-Path $win1.UserProfile '.ssh\authorized_keys'))
    Assert-True ($res1.ExitCode -eq 0) "Windows installer initial write failed: $($res1.ExitCode) $($res1.StdErr)"
    Assert-True ($info1.Marker -eq 'OK:ADDED:User') "commented administrator match must use user path: $($res1.StdOut)"
    Assert-True ($info1.Path -ieq $expectedAuth1) "reported path mismatch: $($info1.Path)"
    Assert-True (Test-Path -LiteralPath $expectedAuth1) 'user authorized_keys must exist after write'
    Assert-True (-not (Test-Path -LiteralPath (Join-Path $win1.ProgramData 'ssh\administrators_authorized_keys'))) 'commented match must not write administrators_authorized_keys'
    $bytes1 = [IO.File]::ReadAllBytes($expectedAuth1)
    Assert-True (-not ($bytes1.Length -ge 3 -and $bytes1[0] -eq 0xEF -and $bytes1[1] -eq 0xBB -and $bytes1[2] -eq 0xBF)) 'Windows installer must write UTF-8 without BOM'
    $text1 = [IO.File]::ReadAllText($expectedAuth1, [Text.Encoding]::UTF8)
    Assert-True (@($text1 -split "`r?`n" | Where-Object { $_ -ceq $keyLine }).Count -eq 1) 'Windows installer must append the key exactly once'

    $res1b = Invoke-ChildPowerShell -ScriptText $winScript -EnvironmentOverrides $win1.Env
    $info1b = Get-WinScriptResultInfo $res1b.StdOut
    Assert-True ($res1b.ExitCode -eq 0) "Windows installer second run failed: $($res1b.ExitCode) $($res1b.StdErr)"
    Assert-True ($info1b.Marker -eq 'OK:ALREADY_PRESENT:User') "second run must report AlreadyPresent: $($res1b.StdOut)"
    Assert-True ($info1b.Path -ieq $expectedAuth1) 'second run must report the same resolved path'
    $text1b = [IO.File]::ReadAllText($expectedAuth1, [Text.Encoding]::UTF8)
    Assert-True (@($text1b -split "`r?`n" | Where-Object { $_ -ceq $keyLine }).Count -eq 1) 'second run must not duplicate the key'

    $win2 = New-WinEnvConfig -EnvRoot (Join-Path $tempRoot 'win2') -ConfigText $userConfig
    $auth2 = [IO.Path]::GetFullPath((Join-Path $win2.UserProfile '.ssh\authorized_keys'))
    New-Item -ItemType Directory -Path (Split-Path -Parent $auth2) -Force | Out-Null
    [IO.File]::WriteAllBytes($auth2, (New-Object System.Text.UTF8Encoding($false)).GetBytes($existingLine))
    $res2 = Invoke-ChildPowerShell -ScriptText $winScript -EnvironmentOverrides $win2.Env
    $info2 = Get-WinScriptResultInfo $res2.StdOut
    Assert-True ($res2.ExitCode -eq 0) "Windows installer append failed: $($res2.ExitCode) $($res2.StdErr)"
    Assert-True ($info2.Marker -eq 'OK:ADDED:User') "unexpected append marker: $($res2.StdOut)"
    $text2 = [IO.File]::ReadAllText($auth2, [Text.Encoding]::UTF8)
    $lines2 = @($text2 -split "`r?`n" | Where-Object { $_ -ne '' })
    Assert-True ($lines2.Count -eq 2 -and $lines2[0] -ceq $existingLine -and $lines2[1] -ceq $keyLine) 'existing content must be preserved and separated from the appended key'

    $win3 = New-WinEnvConfig -EnvRoot (Join-Path $tempRoot 'win3') -ConfigText $userConfig
    $auth3 = [IO.Path]::GetFullPath((Join-Path $win3.UserProfile '.ssh\authorized_keys'))
    New-Item -ItemType Directory -Path (Split-Path -Parent $auth3) -Force | Out-Null
    $utf16 = New-Object System.Text.UnicodeEncoding($false, $true)
    [IO.File]::WriteAllText($auth3, "$existingLine`r`n$keyLine`r`n", $utf16)
    $res3 = Invoke-ChildPowerShell -ScriptText $winScript -EnvironmentOverrides $win3.Env
    $info3 = Get-WinScriptResultInfo $res3.StdOut
    Assert-True ($res3.ExitCode -eq 0) "Windows installer UTF-16 repair failed: $($res3.ExitCode) $($res3.StdErr)"
    Assert-True ($info3.Marker -eq 'OK:ALREADY_PRESENT:User') "UTF-16 repair marker mismatch: $($res3.StdOut)"
    $bytes3 = [IO.File]::ReadAllBytes($auth3)
    Assert-True (-not ($bytes3.Length -ge 2 -and $bytes3[0] -eq 0xFF -and $bytes3[1] -eq 0xFE)) 'UTF-16 file must be rewritten as UTF-8'
    Assert-True (-not ($bytes3.Length -ge 3 -and $bytes3[0] -eq 0xEF -and $bytes3[1] -eq 0xBB -and $bytes3[2] -eq 0xBF)) 'rewritten file must not have UTF-8 BOM'
    $text3 = [IO.File]::ReadAllText($auth3, [Text.Encoding]::UTF8)
    Assert-True (-not $text3.Contains("`0")) 'rewritten file must not contain NUL characters'
    Assert-True (@($text3 -split "`r?`n" | Where-Object { $_ -ceq $existingLine }).Count -eq 1) 'UTF-16 repair must preserve existing key'
    Assert-True (@($text3 -split "`r?`n" | Where-Object { $_ -ceq $keyLine }).Count -eq 1) 'UTF-16 repair must preserve generated key'

    # AuthorizedKeysFile none must fail fast without creating a file.
    $win4 = New-WinEnvConfig -EnvRoot (Join-Path $tempRoot 'win4') -ConfigText "AuthorizedKeysFile none`n"
    $res4 = Invoke-ChildPowerShell -ScriptText $winScript -EnvironmentOverrides $win4.Env
    Assert-True ($res4.ExitCode -ne 0) 'AuthorizedKeysFile none must fail'
    Assert-True ($res4.StdErr -match 'AUTHORIZED_KEYS_DISABLED') "AuthorizedKeysFile none must report disabled marker: $($res4.StdErr)"
    Assert-True (-not (Test-Path -LiteralPath (Join-Path $win4.UserProfile '.ssh\authorized_keys'))) 'disabled config must not create authorized_keys'

    # Active Match Group administrators selects administrators_authorized_keys for administrators.
    $win5 = New-WinEnvConfig -EnvRoot (Join-Path $tempRoot 'win5') -ConfigText $adminMatchConfig
    $res5 = Invoke-ChildPowerShell -ScriptText $winScript -EnvironmentOverrides $win5.Env
    $info5 = Get-WinScriptResultInfo $res5.StdOut
    $testIdentity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $testIsAdmin = $false
    foreach ($testGroup in $testIdentity.Groups)
    {
        if ($testGroup.Value -eq 'S-1-5-32-544') { $testIsAdmin = $true; break }
    }
    Assert-True ($res5.ExitCode -eq 0) "Windows installer admin match failed: $($res5.ExitCode) $($res5.StdErr)"
    if ($testIsAdmin)
    {
        $expectedAuth5 = [IO.Path]::GetFullPath((Join-Path $win5.ProgramData 'ssh\administrators_authorized_keys'))
        Assert-True ($info5.Marker -eq 'OK:ADDED:Admin') "active admin match must select Admin scope: $($res5.StdOut)"
    }
    else
    {
        $expectedAuth5 = [IO.Path]::GetFullPath((Join-Path $win5.UserProfile '.ssh\authorized_keys'))
        Assert-True ($info5.Marker -eq 'OK:ADDED:User') "non-administrator with admin match must select User scope: $($res5.StdOut)"
    }
    Assert-True ($info5.Path -ieq $expectedAuth5) "admin match resolved path mismatch: $($info5.Path)"
    Assert-True (Test-Path -LiteralPath $expectedAuth5) 'admin match authorized_keys must exist'

    # Custom AuthorizedKeysFile with %h token resolves to a custom path.
    $win6 = New-WinEnvConfig -EnvRoot (Join-Path $tempRoot 'win6') -ConfigText "AuthorizedKeysFile %h/custom/authorized_keys`n"
    $res6 = Invoke-ChildPowerShell -ScriptText $winScript -EnvironmentOverrides $win6.Env
    $info6 = Get-WinScriptResultInfo $res6.StdOut
    $expectedAuth6 = [IO.Path]::GetFullPath((Join-Path $win6.UserProfile 'custom\authorized_keys'))
    Assert-True ($res6.ExitCode -eq 0) "Windows installer custom path failed: $($res6.ExitCode) $($res6.StdErr)"
    Assert-True ($info6.Marker -eq 'OK:ADDED:Custom') "custom path must report Custom scope: $($res6.StdOut)"
    Assert-True ($info6.Path -ieq $expectedAuth6) "custom path mismatch: $($info6.Path)"
    Assert-True (Test-Path -LiteralPath $expectedAuth6) 'custom authorized_keys must exist'

    # Include files and quoted paths with spaces plus %% literal token must be resolved.
    $win8 = New-WinEnvConfig -EnvRoot (Join-Path $tempRoot 'win8') -ConfigText "Include sshd_config.d/*.conf`n"
    $includeDir = Join-Path $win8.ProgramData 'ssh\sshd_config.d'
    New-Item -ItemType Directory -Path $includeDir -Force | Out-Null
    [IO.File]::WriteAllText((Join-Path $includeDir '10-keys.conf'), 'AuthorizedKeysFile "%h/custom 100%% dir/authorized keys"', (New-Object System.Text.UTF8Encoding($false)))
    $res8 = Invoke-ChildPowerShell -ScriptText $winScript -EnvironmentOverrides $win8.Env
    $info8 = Get-WinScriptResultInfo $res8.StdOut
    $expectedAuth8 = [IO.Path]::GetFullPath((Join-Path $win8.UserProfile 'custom 100% dir\authorized keys'))
    Assert-True ($res8.ExitCode -eq 0) "Windows installer Include/custom path failed: $($res8.ExitCode) $($res8.StdErr)"
    Assert-True ($info8.Marker -eq 'OK:ADDED:Custom') "Include config must report Custom scope: $($res8.StdOut)"
    Assert-True ($info8.Path -ieq $expectedAuth8) "Include config path mismatch: $($info8.Path)"
    Assert-True (Test-Path -LiteralPath $expectedAuth8) 'Include config authorized_keys must exist'

    # Compressed EncodedCommand wrapper must stay below the Windows command-line limit and execute the script.
    $win9 = New-WinEnvConfig -EnvRoot (Join-Path $tempRoot 'win9') -ConfigText $userConfig
    $winCommand = & $module { param($k) Get-SSHWindowsKeyInstallCommand -PublicKeyLine $k } $keyLine
    Assert-True ($winCommand.Length -lt 30000) "compressed Windows command is too long: $($winCommand.Length)"
    Assert-True ($winCommand -match '^powershell\.exe .*-EncodedCommand [A-Za-z0-9+/=]+$') 'Windows command must use EncodedCommand bootstrap'
    $encodedPart = ($winCommand -split ' -EncodedCommand ', 2)[1]
    $res9 = Invoke-ChildPowerShell -EncodedCommand $encodedPart -EnvironmentOverrides $win9.Env
    $info9 = Get-WinScriptResultInfo $res9.StdOut
    $expectedAuth9 = [IO.Path]::GetFullPath((Join-Path $win9.UserProfile '.ssh\authorized_keys'))
    Assert-True ($res9.ExitCode -eq 0) "compressed Windows command failed: $($res9.ExitCode) $($res9.StdErr)"
    Assert-True ($info9.Marker -eq 'OK:ADDED:User') "compressed Windows command marker mismatch: $($res9.StdOut)"
    Assert-True ($info9.Path -ieq $expectedAuth9) 'compressed Windows command path mismatch'
    Assert-True (Test-Path -LiteralPath $expectedAuth9) 'compressed Windows command must create authorized_keys'

    # Read-only authorized_keys must fail without changing content.
    $win7 = New-WinEnvConfig -EnvRoot (Join-Path $tempRoot 'win7') -ConfigText $userConfig
    $auth7 = [IO.Path]::GetFullPath((Join-Path $win7.UserProfile '.ssh\authorized_keys'))
    New-Item -ItemType Directory -Path (Split-Path -Parent $auth7) -Force | Out-Null
    [IO.File]::WriteAllBytes($auth7, (New-Object System.Text.UTF8Encoding($false)).GetBytes($existingLine + "`n"))
    Set-ItemProperty -LiteralPath $auth7 -Name IsReadOnly -Value $true
    try
    {
        $res7 = Invoke-ChildPowerShell -ScriptText $winScript -EnvironmentOverrides $win7.Env
        Assert-True ($res7.ExitCode -ne 0) 'read-only authorized_keys must fail'
        $text7 = [IO.File]::ReadAllText($auth7, [Text.Encoding]::UTF8)
        Assert-True ($text7 -ceq ($existingLine + "`n")) 'failed write must leave original file content unchanged'
    }
    finally
    {
        Set-ItemProperty -LiteralPath $auth7 -Name IsReadOnly -Value $false -ErrorAction SilentlyContinue
    }

    # Unix installer: write, idempotence, newline separation, quote escaping and cleanup.
    $unixScript = & $module { param($k) Get-SSHUnixKeyInstallScript -PublicKeyLine $k } $keyLine
    $unixHome1 = Join-Path $tempRoot 'unix1'
    New-Item -ItemType Directory -Path $unixHome1 -Force | Out-Null
    $ures1 = Invoke-UnixShellScript -ScriptText $unixScript -HomeDirectory $unixHome1
    if ($null -eq $ures1)
    {
        Write-Output 'SKIP: Unix shell tests (bash or sh not found)'
    }
    else
    {
        Assert-True ($ures1.ExitCode -eq 0) "Unix installer initial write failed: $($ures1.ExitCode) $($ures1.StdErr)"
        Assert-True ($ures1.StdOut -eq 'OK:ADDED:Unix') "unexpected Unix marker: $($ures1.StdOut)"
        $uauth1 = Join-Path $unixHome1 '.ssh/authorized_keys'
        Assert-True (Test-Path -LiteralPath $uauth1) 'Unix authorized_keys must exist after write'
        $utext1 = [IO.File]::ReadAllText($uauth1, [Text.Encoding]::UTF8)
        Assert-True (@($utext1 -split "`r?`n" | Where-Object { $_ -ceq $keyLine }).Count -eq 1) 'Unix installer must append the key exactly once'
        $ures1b = Invoke-UnixShellScript -ScriptText $unixScript -HomeDirectory $unixHome1
        Assert-True ($ures1b.ExitCode -eq 0) "Unix installer second run failed: $($ures1b.ExitCode) $($ures1b.StdErr)"
        Assert-True ($ures1b.StdOut -eq 'OK:ALREADY_PRESENT:Unix') "second Unix run must report AlreadyPresent: $($ures1b.StdOut)"
        $utext1b = [IO.File]::ReadAllText($uauth1, [Text.Encoding]::UTF8)
        Assert-True (@($utext1b -split "`r?`n" | Where-Object { $_ -ceq $keyLine }).Count -eq 1) 'second Unix run must not duplicate the key'
        $left = @(Get-ChildItem -LiteralPath (Join-Path $unixHome1 '.ssh') -Force | Where-Object { $_.Name -like '.authorized_keys.bak.*' })
        Assert-True ($left.Count -eq 0) 'Unix installer must clean up backup files'

        $unixHome2 = Join-Path $tempRoot 'unix2'
        New-Item -ItemType Directory -Path (Join-Path $unixHome2 '.ssh') -Force | Out-Null
        $uauth2 = Join-Path $unixHome2 '.ssh/authorized_keys'
        [IO.File]::WriteAllBytes($uauth2, (New-Object System.Text.UTF8Encoding($false)).GetBytes($existingLine))
        $ures2 = Invoke-UnixShellScript -ScriptText $unixScript -HomeDirectory $unixHome2
        Assert-True ($ures2.ExitCode -eq 0) "Unix installer append failed: $($ures2.ExitCode) $($ures2.StdErr)"
        $utext2 = [IO.File]::ReadAllText($uauth2, [Text.Encoding]::UTF8)
        $ulines2 = @($utext2 -split "`r?`n" | Where-Object { $_ -ne '' })
        Assert-True ($ulines2.Count -eq 2 -and $ulines2[0] -ceq $existingLine -and $ulines2[1] -ceq $keyLine) 'Unix installer must separate existing content and appended key'

        $quotedKey = $keyLine + " o'brien"
        $unixScriptQuoted = & $module { param($k) Get-SSHUnixKeyInstallScript -PublicKeyLine $k } $quotedKey
        $unixHome3 = Join-Path $tempRoot 'unix3'
        New-Item -ItemType Directory -Path $unixHome3 -Force | Out-Null
        $ures3 = Invoke-UnixShellScript -ScriptText $unixScriptQuoted -HomeDirectory $unixHome3
        Assert-True ($ures3.ExitCode -eq 0) "Unix installer quote escaping failed: $($ures3.ExitCode) $($ures3.StdErr)"
        $utext3 = [IO.File]::ReadAllText((Join-Path $unixHome3 '.ssh/authorized_keys'), [Text.Encoding]::UTF8)
        Assert-True (@($utext3 -split "`r?`n" | Where-Object { $_ -ceq $quotedKey }).Count -eq 1) 'Unix installer must preserve single quotes in key comment'
    }

    # Flow tests with a mocked ssh command: banner detection, fallback probe, port resolution, verification and errors.
    function global:ssh
    {
        param([Parameter(ValueFromRemainingArguments = $true)][object[]]$SshArguments)
        $global:sshCalls.Add(@($SshArguments)) | Out-Null
        $joined = [string]::Join(' ', [string[]]$SshArguments)
        if ([string]$SshArguments[0] -eq '-v')
        {
            $global:LASTEXITCODE = 255
            if ($null -ne $global:sshBannerOutput)
            {
                foreach ($line in @($global:sshBannerOutput))
                {
                    Write-Output $line
                }
            }
            return
        }
        $last = [string]$SshArguments[$SshArguments.Count - 1]
        if ($last -eq 'exit' -and $joined.Contains('PreferredAuthentications=publickey'))
        {
            if ($null -ne $global:sshVerifyExitCode)
            {
                $global:LASTEXITCODE = [int]$global:sshVerifyExitCode
            }
            else
            {
                $global:LASTEXITCODE = 0
            }
            return
        }
        $response = & $global:sshMockHandler $last $SshArguments
        $global:LASTEXITCODE = [int]$response.ExitCode
        if ($null -ne $response.Output)
        {
            foreach ($line in @($response.Output))
            {
                Write-Output $line
            }
        }
    }
    $global:sshCalls = New-Object System.Collections.ArrayList
    $global:sshVerifyExitCode = $null
    $global:sshBannerOutput = $null
    try
    {
        $mockKey = 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIMockKeyForFlowTests mock'
        $bannerUnix = @('debug1: Remote protocol version 2.0, remote software version OpenSSH_9.6p1 Ubuntu-3ubuntu13')
        $bannerWindows = @('debug1: Remote protocol version 2.0, remote software version OpenSSH_for_Windows_9.5')
        $bannerUnknown = @('debug1: Remote protocol version 2.0, remote software version CustomSSH_1.0')
        $flowScript = {
            param([string]$ComputerName, [string]$UserName, [bool]$IsWindows, [bool]$UseHint, [string]$PortValue = '22022')
            function Get-SSHPublicKeyLine
            {
                param($KeyType, [switch]$Force)
                return 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIMockKeyForFlowTests mock'
            }
            $warnings = @()
            $params = @{
                ComputerName = $ComputerName
                UserName = $UserName
                WarningVariable = 'warnings'
                WarningAction = 'SilentlyContinue'
            }
            if ($UseHint) { $params['RemoteOSIsWindows'] = $IsWindows }
            if ($PortValue) { $params['Port'] = [int]$PortValue }
            $result = Add-SSHkeyOnHost @params
            return [pscustomobject]@{ Result = $result; Warnings = @($warnings) }
        }

        # Hint Windows but banner detects Unix: auto-switch with warning and use Unix write; one write connection only.
        $global:sshCalls.Clear()
        $global:sshVerifyExitCode = $null
        $global:sshBannerOutput = $bannerUnix
        $global:sshMockHandler = {
            param($last, $all)
            return @{ Output = @('OK:ADDED:Unix'); ExitCode = 0 }
        }
        $flow1 = & $module $flowScript 'host.example' 'root' $true $true
        Assert-True ($null -ne $flow1.Result -and $flow1.Result.OS -eq 'Unix' -and $flow1.Result.Scope -eq 'Unix' -and $flow1.Result.Status -eq 'Added') 'mismatched hint must auto-switch to detected Unix branch'
        Assert-True ($flow1.Warnings.Count -ge 1 -and (($flow1.Warnings -join ' ') -match '已自动改用探测结果对应的分支')) 'mismatched hint must warn about auto-switch'
        Assert-True ($global:sshCalls.Count -eq 3) 'Unix flow must use banner query, write and verification'
        Assert-True ($global:sshCalls[0][0] -eq '-v') 'default detection must use the unauthenticated banner query first'
        Assert-True (([string]$global:sshCalls[1][-1]).Contains('authorized_keys') -and -not ([string]$global:sshCalls[1][-1]).Contains('-EncodedCommand')) 'detected Unix must run Unix write script'
        Assert-True ($global:sshCalls[2][-1] -eq 'exit') 'successful write must trigger a BatchMode key auth verification'

        # No hint on Unix host: banner then write, no warning.
        $global:sshCalls.Clear()
        $global:sshBannerOutput = $bannerUnix
        $global:sshMockHandler = {
            param($last, $all)
            return @{ Output = @('OK:ADDED:Unix'); ExitCode = 0 }
        }
        $flow2 = & $module $flowScript 'host.example' 'root' $false $false
        Assert-True ($null -ne $flow2.Result -and $flow2.Result.OS -eq 'Unix' -and $flow2.Result.Status -eq 'Added') 'Unix host must be detected and written'
        Assert-True ($flow2.Warnings.Count -eq 0) 'matching auto-detection must not warn'
        Assert-True ($global:sshCalls.Count -eq 3) 'Unix auto-detection must use banner query, write and verification'
        Assert-True ($global:sshCalls[0][0] -eq '-v') 'Unix auto-detection must use the banner query'

        # Windows banner: write uses PowerShell command with no extra login probe.
        $global:sshCalls.Clear()
        $global:sshBannerOutput = $bannerWindows
        $global:sshMockHandler = {
            param($last, $all)
            $pathB64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes('C:\Users\demo\.ssh\authorized_keys'))
            return @{ Output = @('OK:ADDED:User', ('PATH:' + $pathB64)); ExitCode = 0 }
        }
        $flowWin = & $module $flowScript 'host.example' 'root' $false $false
        Assert-True ($null -ne $flowWin.Result -and $flowWin.Result.OS -eq 'Windows' -and $flowWin.Result.Scope -eq 'WindowsUser') 'Windows banner must detect Windows'
        Assert-True ($flowWin.Result.AuthorizedKeysPath -eq 'C:\Users\demo\.ssh\authorized_keys') 'Windows flow must decode PATH line into AuthorizedKeysPath'
        Assert-True ($global:sshCalls.Count -eq 3) 'Windows banner flow must use banner query, write and verification'
        Assert-True (([string]$global:sshCalls[1][-1]).Contains('-EncodedCommand')) 'detected Windows must run the PowerShell write command'

        # Unknown banner falls back to the portable login probe; cmd.exe and PowerShell outputs must both be recognized.
        $global:sshCalls.Clear()
        $global:sshBannerOutput = $bannerUnknown
        $global:sshMockHandler = {
            param($last, $all)
            if ($last -eq 'echo CXXU_PROBE $HOME %OS% $PSHOME') { return @{ Output = @('CXXU_PROBE $HOME Windows_NT $PSHOME'); ExitCode = 0 } }
            return @{ Output = @('OK:ADDED:Admin'); ExitCode = 0 }
        }
        $flowWinCmd = & $module $flowScript 'host.example' 'Administrator' $false $false
        Assert-True ($null -ne $flowWinCmd.Result -and $flowWinCmd.Result.OS -eq 'Windows' -and $flowWinCmd.Result.Scope -eq 'WindowsAdministrator') 'cmd.exe probe output must detect Windows'
        Assert-True ($global:sshCalls.Count -eq 4) 'fallback probe flow must use banner query, login probe, write and verification'
        Assert-True ($global:sshCalls[1][-1] -eq 'echo CXXU_PROBE $HOME %OS% $PSHOME') 'unknown banner must fall back to the portable login probe'
        Assert-True (([string]$global:sshCalls[2][-1]).Contains('-EncodedCommand')) 'detected Windows must run the PowerShell write command'

        $global:sshCalls.Clear()
        $global:sshBannerOutput = $bannerUnknown
        $global:sshMockHandler = {
            param($last, $all)
            if ($last -eq 'echo CXXU_PROBE $HOME %OS% $PSHOME') { return @{ Output = @('CXXU_PROBE', 'C:\Users\demo', '%OS%', 'C:\Windows\System32\WindowsPowerShell\v1.0'); ExitCode = 0 } }
            return @{ Output = @('OK:ADDED:Admin'); ExitCode = 0 }
        }
        $flowWinPs = & $module $flowScript 'host.example' 'Administrator' $false $false
        Assert-True ($null -ne $flowWinPs.Result -and $flowWinPs.Result.OS -eq 'Windows' -and $flowWinPs.Result.Scope -eq 'WindowsAdministrator') 'PowerShell probe output must detect Windows'

        # Omitted Port must resolve the effective port from ssh config via ssh -G.
        $global:sshCalls.Clear()
        $global:sshBannerOutput = $bannerWindows
        $global:sshMockHandler = {
            param($last, $all)
            if ($all[0] -eq '-G') { return @{ Output = @('host host.example', 'port 22022'); ExitCode = 0 } }
            return @{ Output = @('OK:ADDED:User'); ExitCode = 0 }
        }
        $flowConfigPort = & $module $flowScript 'host.example' 'root' $false $false ''
        Assert-True ($null -ne $flowConfigPort.Result -and $flowConfigPort.Result.Port -eq 22022) 'omitted Port must resolve to ssh config port'
        Assert-True ($global:sshCalls.Count -eq 4) 'omitted Port must query ssh -G, query banner, write once and verify'
        Assert-True ($global:sshCalls[0][0] -eq '-G') 'omitted Port must resolve using ssh -G'
        Assert-True (([string]::Join(' ', [string[]]$global:sshCalls[1])).Contains('-p 22022')) 'banner query must use the resolved ssh config port'
        Assert-True (([string]::Join(' ', [string[]]$global:sshCalls[2])).Contains('-p 22022')) 'write must use the resolved ssh config port'

        # Detection fails but explicit hint is given: try hinted branch, then fallback once to the other branch.
        $global:sshCalls.Clear()
        $global:sshBannerOutput = $bannerUnknown
        $global:sshMockHandler = {
            param($last, $all)
            if ($last -eq 'echo CXXU_PROBE $HOME %OS% $PSHOME') { return @{ Output = @(); ExitCode = 1 } }
            if (([string]$last).Contains('-EncodedCommand')) { return @{ Output = @(); ExitCode = 1 } }
            return @{ Output = @('OK:ADDED:Unix'); ExitCode = 0 }
        }
        $flow3 = & $module $flowScript 'host.example' 'root' $true $true
        Assert-True ($null -ne $flow3.Result -and $flow3.Result.OS -eq 'Unix' -and $flow3.Result.Status -eq 'Added') 'explicit fallback must retry the other branch once'
        Assert-True ($flow3.Warnings.Count -ge 2 -and (($flow3.Warnings -join ' ') -match '回退重试') -and (($flow3.Warnings -join ' ') -match '无法通过只读探测确认')) 'explicit fallback must warn about detection failure and retry'
        Assert-True ($global:sshCalls.Count -eq 5) 'explicit fallback must use banner, login probe, failed hinted write, alternate write and verification'

        # Connection error during hinted write (exit 255) must not trigger the alternate branch retry.
        $global:sshCalls.Clear()
        $global:sshBannerOutput = $bannerUnknown
        $global:sshMockHandler = {
            param($last, $all)
            if ($last -eq 'echo CXXU_PROBE $HOME %OS% $PSHOME') { return @{ Output = @(); ExitCode = 1 } }
            return @{ Output = @(); ExitCode = 255 }
        }
        $threwWrite255 = $false
        try
        {
            $null = & $module $flowScript 'host.example' 'root' $true $true
        }
        catch
        {
            $threwWrite255 = $true
            Assert-True ($_.Exception.Message -match 'SSH 连接或认证失败') 'write exit 255 must report connection/auth failure'
        }
        Assert-True $threwWrite255 'write exit 255 must throw'
        Assert-True ($global:sshCalls.Count -eq 3) 'write exit 255 must not retry the alternate branch or verify'

        # Failed key auth verification after a successful write must warn and set KeyAuthVerified to false.
        $global:sshCalls.Clear()
        $global:sshBannerOutput = $bannerUnix
        $global:sshVerifyExitCode = 255
        $global:sshMockHandler = {
            param($last, $all)
            return @{ Output = @('OK:ADDED:Unix'); ExitCode = 0 }
        }
        $flowVerifyFailed = & $module $flowScript 'host.example' 'root' $false $false
        Assert-True ($null -ne $flowVerifyFailed.Result -and $flowVerifyFailed.Result.KeyAuthVerified -eq $false) 'failed key auth verification must be reported on the result object'
        Assert-True ($flowVerifyFailed.Warnings.Count -ge 1 -and (($flowVerifyFailed.Warnings -join ' ') -match '密钥登录校验未通过')) 'failed key auth verification must warn with actionable guidance'
        $global:sshVerifyExitCode = $null

        # -WhatIf must not probe or write.
        $global:sshCalls.Clear()
        $global:sshMockHandler = {
            param($last, $all)
            throw 'ssh must not be invoked under -WhatIf'
        }
        $whatIfResult = Add-SSHkeyOnHost -ComputerName 'host.example' -UserName 'root' -WhatIf
        Assert-True ($null -eq $whatIfResult) 'WhatIf must not return a result object'
        Assert-True ($global:sshCalls.Count -eq 0) 'WhatIf must not call ssh'

        # Detection fails and no hint: throw before any write.
        $global:sshCalls.Clear()
        $global:sshBannerOutput = $bannerUnknown
        $global:sshMockHandler = {
            param($last, $all)
            return @{ Output = @(); ExitCode = 1 }
        }
        $threwNoHint = $false
        try
        {
            $null = & $module $flowScript 'host.example' 'root' $false $false
        }
        catch
        {
            $threwNoHint = $true
            Assert-True ($_.Exception.Message -match '无法通过只读探测确认目标系统') 'unconfirmed detection error must explain the failure'
        }
        Assert-True $threwNoHint 'unconfirmed detection without hint must throw'
        Assert-True ($global:sshCalls.Count -eq 2) 'unconfirmed detection without hint must not attempt a write'

        # SSH connection/auth error (exit 255) on the login probe must stop immediately.
        $global:sshCalls.Clear()
        $global:sshBannerOutput = $bannerUnknown
        $global:sshMockHandler = {
            param($last, $all)
            return @{ Output = @(); ExitCode = 255 }
        }
        $threwConnection = $false
        try
        {
            $null = & $module $flowScript 'host.example' 'root' $false $false
        }
        catch
        {
            $threwConnection = $true
            Assert-True ($_.Exception.Message -match 'SSH 连接或认证失败') 'exit 255 must report connection/auth failure'
        }
        Assert-True $threwConnection 'exit 255 on login probe must throw'
        Assert-True ($global:sshCalls.Count -eq 2) 'exit 255 on login probe must not run another write'

        # Banner query connection error must stop before any password prompt.
        $global:sshCalls.Clear()
        $global:sshBannerOutput = @('ssh: connect to host host.example port 22: Connection refused')
        $threwBannerConnection = $false
        try
        {
            $null = & $module $flowScript 'host.example' 'root' $false $false
        }
        catch
        {
            $threwBannerConnection = $true
            Assert-True ($_.Exception.Message -match 'SSH 连接失败') 'banner connection error must report connection failure'
        }
        Assert-True $threwBannerConnection 'banner connection error must throw'
        Assert-True ($global:sshCalls.Count -eq 1) 'banner connection error must not run login probe or write'

        # Parameter validation and alias metadata.
        $aliasNames = @((Get-Command Add-SSHkeyOnHost).Parameters['RemoteOSIsWindows'].Aliases)
        Assert-True ($aliasNames -contains 'Windows' -and $aliasNames -contains 'Winodws') 'RemoteOSIsWindows aliases must include Windows and Winodws'
        $threwBadName = $false
        try
        {
            $null = Add-SSHkeyOnHost -ComputerName 'bad host' -UserName 'root' -WhatIf
        }
        catch
        {
            $threwBadName = $true
        }
        Assert-True $threwBadName 'ComputerName with whitespace must be rejected'
    }
    finally
    {
        if (Test-Path Function:\ssh)
        {
            Remove-Item Function:\ssh -Force
        }
        Remove-Variable sshMockHandler, sshCalls, sshBannerOutput, sshVerifyExitCode -Scope Global -ErrorAction SilentlyContinue
    }

    Write-Output 'PASS: Add-SSHkeyOnHost key prep, Windows/Unix installers, idempotence, rollback-ready failure handling, OS detection and fallback retry'
}
finally
{
    if (Test-Path -LiteralPath $tempRoot)
    {
        Remove-Item -LiteralPath $tempRoot -Recurse -Force -ErrorAction SilentlyContinue
    }
}
