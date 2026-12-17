
function Set-NetworkDiscovery
{
    <#
    .SYNOPSIS
        设置网络网络发现
    .EXAMPLE
        PS> Set-NetworkDiscovery -state on
    .EXAMPLE
        PS> Set-NetworkDiscovery -state off
    #>
    
    param(
        [ValidateSet('on', 'off')]
        [string]
        $status = 'on'
    )
    if ($status -eq 'on') { $switch = 'yes' } else { $switch = 'no' }
    # Write-Host $switch

    #对于英文系统
    netsh advfirewall firewall set rule group="Network Discovery" new enable=$switch 
    #对于中文系统
    netsh advfirewall firewall set rule group="网络发现" new enable=$switch 

}

function Set-NetworkFileAndPrinterSharing
{
    <#
    .SYNOPSIS
        设置文件和打印机共享
    .EXAMPLE
        PS> Set-NetworkFileAndPrinterSharing -state on
    .EXAMPLE
        PS> Set-NetworkFileAndPrinterSharing -state off
    #>
    
    param(
        [ValidateSet('on', 'off')]
        [string]
        $status = 'on'
    )
    if ($status -eq 'on') { $switch = 'yes' } else { $switch = 'no' }
    # Write-Host $switch
    netsh advfirewall firewall set rule group="File and Printer Sharing" new enable=$switch
    netsh advfirewall firewall set rule group="文件和打印机共享" new enable=$switch

}

function Get-SmbSessionMainInfo
{
    param (
        
    )
 

    Get-SmbSession | Select-Object ClientComputerName, ClientUserName
    
}

function pushToAndroid
{
    param (
        $path,
        $DestinationPath_opt = "$downloadM"
    )
    adb push $path $DestinationPath_opt
}

function upload_pubKey
{
    param(
        $source = "$env:sshPub"
        , 
        $user_host = "cxxu@$AlicloudServerIp"
        ,
        $target = '~/.ssh/authorized_keys'
    )
    scp $source "$user_host`:$target"
}


function https3w_start
{
    param(
        $domain
    )
    Start-Process $domain
}


function Set-HostsFile
{
    Write-Host 'entering administrator mode...'
    Write-Host 'try to open hosts file(by vscode...)'
    # Get-AdministratorPrivilege
    sudo c $hosts
}

function NetWorkAccessbility
{
    curl_b -v $baidu
}
function curlBD
{
    curl_b $baidu
}
function pingBD
{
    param (

        $site = $baidu
    )
    ping $site
}
function pingGG
{
    param (
        $domain = $google
    )
    Write-Host $domain
    ping $domain
}

function uploadPicMarkdown
{
    param (
        $path = ' '
    )
    if ($path -eq ' ')
    {
        Write-Host 'try to upload pictures from clipboard(the default behaviour)'
    }
    $resLink = picgo upload $path | Select-Object -Last 1 
    # Set-Clipboard $resLink
    $markdownPicLink = "![🥰$(Get-Date)]($resLink)"
    Write-Host $markdownPicLink
    Set-Clipboard $markdownPicLink
    Write-Host "🎶🎶🎶`n$resLink"
}

function Get-IPAddressMainInfo
{
    <# 
    .SYNOPSIS
    按网卡分组列出计算机上的IP地址,一般一个网卡上有一个ipv4地址和一个ipv6地址,但可能更多
    .EXAMPLE
    PS [C:\Users\cxxu\Desktop]> Get-NetIPAddress |group -Property InterfaceAlias|sort Name

    Count Name                      Group
    ----- ----                      -----
        2 Bluetooth Network Connec… {fe80::6692:33af:a97a:fe2%7, 169.254.134.242}
        2 Ethernet                  {fe80::88bf:2fcf:a049:335c%22, 169.254.21.122}
        2 Local Area Connection* 1  {fe80::5006:155d:e384:f3e2%6, 169.254.136.6}
        2 Local Area Connection* 2  {fe80::4569:8dca:ec45:64c0%17, 192.168.137.1}
        2 Loopback Pseudo-Interfac… {::1, 127.0.0.1}
        2 Tailscale                 {fe80::2f4c:2c3e:13e9:1c81%5, 169.254.83.107}
        2 vEthernet (Default Switc… {fe80::2783:ed62:4b9a:c308%24, 172.27.176.1}
        2 VMware Network Adapter V… {fe80::c538:5a79:d7bf:35de%4, 192.168.174.1}
        2 VMware Network Adapter V… {fe80::6a9a:3215:bace:cd81%20, 192.168.37.1}
        4 Wi-Fi                     {fe80::602a:eb89:bc9c:22bf%3, 240e:379:3fa1:100:a548:a4e1:78ca:27d0, 240e:379:3fa1:100:38d1:ed54:77d5:9710, 192.168.1.178}
    #>
    Get-NetIPAddress | Group-Object -Property InterfaceAlias | Sort-Object Name
}

function Get-IPAddressOfPhysicalAdapter
{
    <#
    .SYNOPSIS
    列出计算机上的物理网络适配器的IP地址(包括传统的Ethernet和Wi-Fi网络适配器)
    .DESCRIPTION
    中英文系统下两类适配器的名字有所不同,ethernet对应以太网,而wi-fi对应WLAN
    通常一台笔记本至少有一个网络适配器,如果是轻薄本可能只有一个无线网络适配器,如果有2个适配器,那么他们也可以同时联网
    但是一般只有其中的一个可以进行网络传输,另一个几乎闲着(例如windows,优先使用跃点数少的那一条网卡线路,而不是连接速率最快的那一条)
    调节跃点数可能可以均衡连个网卡;
    .EXAMPLE
    PS [C:\Users\cxxu\Desktop]> Get-IPAddressOfPhysicalAdapter -AddressFamily IPv4

    InterfaceAlias IPAddress
    -------------- ---------
    Ethernet       169.254.21.122
    Wi-Fi          192.168.1.178

    .EXAMPLE
    PS [C:\Users\cxxu\Desktop]> Get-IPAddressOfPhysicalAdapter -AddressFamily IPv6

    InterfaceAlias IPAddress
    -------------- ---------
    Ethernet       fe80::88bf:2fcf:a049:335c%22
    Wi-Fi          fe80::602a:eb89:bc9c:22bf%3
    Wi-Fi          240e:379:3fa1:100:a548:a4e1:78ca:27d0
    Wi-Fi          240e:379:3fa1:100:38d1:ed54:77d5:9710
    #>
    param(
        [validateset('IPv4', 'IPv6')]$AddressFamily = 'IPv4'
    )
    foreach ($name in @('ethernet', 'wi-fi', 'WLAN', '以太网'))
    {
        Get-NetIPAddress -InterfaceAlias $name -AddressFamily $AddressFamily `
            -ErrorAction SilentlyContinue | Select-Object InterfaceAlias, IPAddress
    }
}
function Get-NetAdapterMainInfo
{
    <# 
    .SYNOPSIS
    获取当前计算机上的网卡的主要信息
    .DESCRIPTION
    您或许想要排序,这没问题,只需要后面用管道符号|引入Sort 命令即可

    .EXAMPLE
    
    PS C:\repos\scripts> Get-NetAdapterMainInfo|Sort-Object status -Descending

    Name                          InterfaceDescription                       MacAddress        Status
    ----                          --------------------                       ----------        ------
    Local Area Connection* 2      Microsoft Wi-Fi Direct Virtual Adapter #2  32-F6-EF-07-2E-61 Up
    Tailscale                     Tailscale Tunnel                                             Up
    VMware Network Adapter VMnet1 VMware Virtual Ethernet Adapter for VMnet1 00-50-56-C0-00-01 Up
    VMware Network Adapter VMnet8 VMware Virtual Ethernet Adapter for VMnet8 00-50-56-C0-00-08 Up
    Wi-Fi                         Intel(R) Wi-Fi 6E AX211 160MHz             30-F6-EF-07-2E-61 Up
    Bluetooth Network Connection  Bluetooth Device (Personal Area Network)   30-F6-EF-07-2E-65 Disconnected
    Ethernet                      Realtek PCIe GbE Family Controller         D4-93-90-34-16-69 Disconnected
    #>
    Get-NetAdapter | Select-Object Name, InterfaceDescription, MacAddress, Status | Sort-Object name
}

function code_proxy
{
    $dirName = '.'
    code $dirName --proxy-pac-url=http://127.0.0.1:1083/proxy.pac
}
# function cdb{
#     cd -
# }



# function predict {
#     Set-PSReadLineOption -PredictionSource History # 设置预测文本来源为历史记A
# }

#region 公网出口 IP 查询（Get-PublicIPInfo）

function Invoke-PublicIpRequest
{
    <#
    .SYNOPSIS
        向指定地址发起一次只读 HTTP 请求，返回是否成功、响应文本与耗时。
    #>
    param(
        [Parameter(Mandatory = $true)]
        [string]$Uri,
        [int]$TimeoutSec = 5
    )
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    # 关闭进度条，避免连续故障转移时在控制台反复绘制“正在读取 Web 响应流”
    $previousProgress = $ProgressPreference
    $ProgressPreference = 'SilentlyContinue'
    $response = $null
    $errorMessage = $null
    try
    {
        $response = Invoke-WebRequest -Uri $Uri -TimeoutSec $TimeoutSec -UseBasicParsing -Verbose:$false `
            -Headers @{ 'User-Agent' = 'curl/8.4.0'; 'Accept' = '*/*' } -ErrorAction Stop
    }
    catch
    {
        $errorMessage = $_.Exception.Message
    }
    finally
    {
        $ProgressPreference = $previousProgress
        $sw.Stop()
    }
    if ($null -ne $response)
    {
        return [PSCustomObject]@{
            Success   = $true
            Content   = [string]$response.Content
            ElapsedMs = [int]$sw.ElapsedMilliseconds
            Error     = $null
        }
    }
    return [PSCustomObject]@{
        Success   = $false
        Content   = $null
        ElapsedMs = [int]$sw.ElapsedMilliseconds
        Error     = $errorMessage
    }
}

function ConvertTo-PublicIpAddress
{
    <#
    .SYNOPSIS
        把响应文本解析为 IPAddress 对象，解析失败时返回 $null。
    #>
    param([string]$Text)
    if ([string]::IsNullOrWhiteSpace($Text)) { return $null }
    $candidate = ($Text.Trim() -split '\s+')[0]
    $parsed = $null
    if ([System.Net.IPAddress]::TryParse($candidate, [ref]$parsed))
    {
        return $parsed
    }
    return $null
}

function Split-PublicIpLocation
{
    <#
    .SYNOPSIS
        把“中国 福建 莆田”形式的中文归属地拆分为国家、省份、城市三个字段。
    #>
    param([string]$Location)
    $result = @{ Country = $null; Province = $null; City = $null }
    if ([string]::IsNullOrWhiteSpace($Location)) { return $result }
    $parts = @($Location.Trim() -split '\s+' | Where-Object { $_ })
    if ($parts.Count -ge 1) { $result.Country = $parts[0] }
    if ($parts.Count -ge 2) { $result.Province = $parts[1] }
    if ($parts.Count -ge 3) { $result.City = $parts[2] }
    return $result
}

function ConvertFrom-PublicIpIpipText
{
    <#
    .SYNOPSIS
        解析 myip.ipip.net 的文本响应（当前 IP、归属地、运营商）。
    #>
    param([string]$Content)
    if ([string]::IsNullOrWhiteSpace($Content)) { return $null }
    if ($Content -notmatch 'IP[：:]\s*(?<ip>[0-9A-Fa-f:.]+)\s+来自于[：:]\s*(?<rest>.+?)\s*$')
    {
        return $null
    }
    $rest = $Matches['rest'].Trim()
    $parts = @($rest -split '\s{2,}')
    $location = $parts[0].Trim()
    $isp = $null
    if ($parts.Count -ge 2) { $isp = $parts[1].Trim() }
    return @{
        IP       = $Matches['ip']
        Location = $location
        ISP      = $isp
    }
}

function ConvertFrom-PublicIpCipText
{
    <#
    .SYNOPSIS
        解析 cip.cc 的键值文本响应，返回“IP/地址/运营商”等字段的哈希表。
    #>
    param([string]$Content)
    if ([string]::IsNullOrWhiteSpace($Content)) { return $null }
    $map = @{}
    foreach ($line in ($Content -split "`r?`n"))
    {
        if ($line -match '^\s*(?<key>IP|地址|运营商|数据二|数据三)\s*[:：]\s*(?<value>.+?)\s*$')
        {
            $map[$Matches['key']] = $Matches['value']
        }
    }
    if ($map.Count -eq 0) { return $null }
    return $map
}

function ConvertFrom-PublicIpGeoJson
{
    <#
    .SYNOPSIS
        把各归属地服务的 JSON 响应归一化为统一字段的哈希表，失败时返回 $null。
    #>
    param(
        [string]$Kind,
        [string]$Content
    )
    if ([string]::IsNullOrWhiteSpace($Content)) { return $null }
    $data = $null
    try
    {
        $data = $Content | ConvertFrom-Json -ErrorAction Stop
    }
    catch
    {
        return $null
    }
    if ($null -eq $data) { return $null }

    $geo = @{}
    switch ($Kind)
    {
        'ip.sb'
        {
            if (-not $data.ip) { return $null }
            $geo.Country = $data.country
            $geo.CountryCode = $data.country_code
            $geo.Province = $data.region
            $geo.City = $data.city
            $geo.ISP = $data.isp
            $geo.Organization = $data.asn_organization
            if ($data.asn) { $geo.ASN = 'AS' + $data.asn }
            $geo.Timezone = $data.timezone
            $geo.Latitude = $data.latitude
            $geo.Longitude = $data.longitude
        }
        'ipwho.is'
        {
            if (-not $data.success) { return $null }
            $geo.Country = $data.country
            $geo.CountryCode = $data.country_code
            $geo.Province = $data.region
            $geo.City = $data.city
            $geo.ISP = $data.connection.isp
            $geo.Organization = $data.connection.org
            if ($data.connection.asn) { $geo.ASN = 'AS' + $data.connection.asn }
            $geo.Timezone = $data.timezone.id
            $geo.Latitude = $data.latitude
            $geo.Longitude = $data.longitude
        }
        'ip-api'
        {
            if ($data.status -ne 'success') { return $null }
            $geo.Country = $data.country
            $geo.CountryCode = $data.countryCode
            $geo.Province = $data.regionName
            $geo.City = $data.city
            $geo.ISP = $data.isp
            $geo.Organization = $data.org
            if ($data.as -match '^(AS\d+)\s*(.*)$')
            {
                $geo.ASN = $Matches[1]
                if (-not $geo.Organization -and $Matches[2]) { $geo.Organization = $Matches[2] }
            }
            $geo.Timezone = $data.timezone
            $geo.Latitude = $data.lat
            $geo.Longitude = $data.lon
        }
        'ipinfo.io'
        {
            if (-not $data.ip) { return $null }
            $geo.Country = $data.country
            $geo.Province = $data.region
            $geo.City = $data.city
            $geo.Organization = $data.org
            if ($data.org -match '^(AS\d+)\s*(.*)$')
            {
                $geo.ASN = $Matches[1]
                if ($Matches[2]) { $geo.Organization = $Matches[2] }
            }
            $geo.Timezone = $data.timezone
            if ($data.loc -match '^(-?[\d.]+),(-?[\d.]+)$')
            {
                $geo.Latitude = [double]$Matches[1]
                $geo.Longitude = [double]$Matches[2]
            }
        }
    }
    if ($geo.Count -eq 0) { return $null }
    return $geo
}

function Merge-PublicIpGeo
{
    <#
    .SYNOPSIS
        按“先取得的非空值优先”规则，把来源哈希表合并进目标哈希表。
    #>
    param(
        [hashtable]$Target,
        [hashtable]$Source
    )
    if ($null -eq $Source) { return }
    foreach ($key in $Source.Keys)
    {
        $value = $Source[$key]
        if ($null -eq $value) { continue }
        if ($value -is [string] -and [string]::IsNullOrWhiteSpace($value)) { continue }
        if ($null -eq $Target[$key] -or [string]::IsNullOrWhiteSpace([string]$Target[$key]))
        {
            $Target[$key] = $value
        }
    }
}

function Complete-PublicIpGeo
{
    <#
    .SYNOPSIS
        根据已取得的字段补齐派生字段：中文归属地拆分为国家/省份/城市，或由三者拼出归属地。
    #>
    param([hashtable]$Geo)
    if ($Geo.Location -and (-not $Geo.Country -or -not $Geo.Province -or -not $Geo.City))
    {
        $parts = Split-PublicIpLocation -Location $Geo.Location
        Merge-PublicIpGeo -Target $Geo -Source $parts
    }
    if (-not $Geo.Location)
    {
        $pieces = @()
        foreach ($key in @('Country', 'Province', 'City'))
        {
            if ($Geo[$key]) { $pieces += $Geo[$key] }
        }
        if ($pieces.Count -gt 0) { $Geo.Location = ($pieces -join ' ') }
    }
}

function Find-PublicIpEcho
{
    <#
    .SYNOPSIS
        按国内优先顺序尝试公网 IP 回显服务，返回第一个地址族匹配的可用结果。
    #>
    param(
        [string]$AddressFamily,
        [int]$TimeoutSec = 5
    )
    $providers = @(
        @{ Name = 'ipip.net'; Url = 'https://myip.ipip.net'; Kind = 'ipip' }
        @{ Name = 'cip.cc'; Url = 'https://cip.cc'; Kind = 'cip' }
        @{ Name = 'ip.sb'; Url = 'https://api.ip.sb/ip'; Kind = 'plain' }
    )
    if ($AddressFamily -eq 'IPv6')
    {
        $providers += @{ Name = 'ipify'; Url = 'https://api6.ipify.org'; Kind = 'plain' }
        $providers += @{ Name = 'icanhazip'; Url = 'https://ipv6.icanhazip.com'; Kind = 'plain' }
    }
    else
    {
        $providers += @{ Name = 'ipify'; Url = 'https://api.ipify.org'; Kind = 'plain' }
        $providers += @{ Name = 'icanhazip'; Url = 'https://ipv4.icanhazip.com'; Kind = 'plain' }
    }
    $providers += @{ Name = 'ifconfig.me'; Url = 'https://ifconfig.me/ip'; Kind = 'plain' }
    $providers += @{ Name = 'checkip.amazonaws.com'; Url = 'https://checkip.amazonaws.com'; Kind = 'plain' }
    $providers += @{ Name = 'ipinfo.io'; Url = 'https://ipinfo.io/ip'; Kind = 'plain' }

    $failures = @()
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    foreach ($provider in $providers)
    {
        $resp = Invoke-PublicIpRequest -Uri $provider.Url -TimeoutSec $TimeoutSec
        if (-not $resp.Success)
        {
            $failures += ('{0}: {1}' -f $provider.Name, $resp.Error)
            continue
        }
        $ipText = $null
        $geo = @{}
        switch ($provider.Kind)
        {
            'ipip'
            {
                $parsed = ConvertFrom-PublicIpIpipText -Content $resp.Content
                if ($null -ne $parsed)
                {
                    $ipText = $parsed.IP
                    if ($parsed.Location) { $geo.Location = $parsed.Location }
                    if ($parsed.ISP) { $geo.ISP = $parsed.ISP }
                }
            }
            'cip'
            {
                $map = ConvertFrom-PublicIpCipText -Content $resp.Content
                if ($null -ne $map)
                {
                    $ipText = $map['IP']
                    if ($map['地址']) { $geo.Location = $map['地址'] }
                    if ($map['运营商']) { $geo.ISP = $map['运营商'] }
                }
            }
            default
            {
                $addr = ConvertTo-PublicIpAddress -Text $resp.Content
                if ($null -ne $addr) { $ipText = $addr.ToString() }
            }
        }
        if ([string]::IsNullOrWhiteSpace($ipText))
        {
            $failures += ('{0}: 响应中未解析出 IP 地址' -f $provider.Name)
            continue
        }
        $addr = $null
        if (-not [System.Net.IPAddress]::TryParse($ipText.Trim(), [ref]$addr))
        {
            $failures += ('{0}: 返回内容不是合法 IP（{1}）' -f $provider.Name, $ipText)
            continue
        }
        $actualFamily = 'IPv4'
        if ($addr.AddressFamily -eq [System.Net.Sockets.AddressFamily]::InterNetworkV6)
        {
            $actualFamily = 'IPv6'
        }
        if ($actualFamily -ne $AddressFamily)
        {
            $failures += ('{0}: 返回 {1} 地址 {2}，与请求的 {3} 不符' -f $provider.Name, $actualFamily, $addr.ToString(), $AddressFamily)
            continue
        }
        $sw.Stop()
        if ($geo.Count -gt 0) { Complete-PublicIpGeo -Geo $geo }
        return [PSCustomObject]@{
            Success       = $true
            IP            = $addr.ToString()
            AddressFamily = $actualFamily
            Source        = $provider.Name
            Geo           = $geo
            ElapsedMs     = [int]$sw.ElapsedMilliseconds
            Failures      = $failures
        }
    }
    $sw.Stop()
    return [PSCustomObject]@{
        Success       = $false
        IP            = $null
        AddressFamily = $AddressFamily
        Source        = $null
        Geo           = @{}
        ElapsedMs     = [int]$sw.ElapsedMilliseconds
        Failures      = $failures
    }
}

function Get-PublicIpGeoDetail
{
    <#
    .SYNOPSIS
        按 cip.cc、ipwho.is、ip.sb、ip-api.com、ipinfo.io 的顺序查询归属地，失败自动切换并合并字段。
    #>
    param(
        [string]$IP,
        [hashtable]$Seed,
        [int]$TimeoutSec = 5
    )
    $geo = @{}
    if ($null -ne $Seed) { Merge-PublicIpGeo -Target $geo -Source $Seed }
    $sources = @()
    $failures = @()
    $providers = @(
        @{ Name = 'cip.cc'; Kind = 'cip'; Url = 'https://cip.cc/{ip}' }
        @{ Name = 'ipwho.is'; Kind = 'ipwho.is'; Url = 'https://ipwho.is/{ip}?lang=zh-CN' }
        @{ Name = 'ip.sb'; Kind = 'ip.sb'; Url = 'https://api.ip.sb/geoip/{ip}' }
        @{ Name = 'ip-api.com'; Kind = 'ip-api'; Url = 'http://ip-api.com/json/{ip}?lang=zh-CN&fields=status,message,country,countryCode,regionName,city,isp,org,as,lat,lon,timezone,query' }
        @{ Name = 'ipinfo.io'; Kind = 'ipinfo.io'; Url = 'https://ipinfo.io/{ip}/json' }
    )
    foreach ($provider in $providers)
    {
        # 回显阶段已从 cip.cc 或 myip.ipip.net 取得中文归属地与运营商时，不再重复请求 cip.cc
        if ($provider.Kind -eq 'cip' -and $geo.Location -and $geo.ISP) { continue }
        $url = $provider.Url.Replace('{ip}', $IP)
        $resp = Invoke-PublicIpRequest -Uri $url -TimeoutSec $TimeoutSec
        if (-not $resp.Success)
        {
            $failures += ('{0}: {1}' -f $provider.Name, $resp.Error)
            continue
        }
        $detail = $null
        if ($provider.Kind -eq 'cip')
        {
            $map = ConvertFrom-PublicIpCipText -Content $resp.Content
            if ($null -ne $map)
            {
                $detail = @{}
                if ($map['地址']) { $detail.Location = $map['地址'] }
                if ($map['运营商']) { $detail.ISP = $map['运营商'] }
            }
        }
        else
        {
            $detail = ConvertFrom-PublicIpGeoJson -Kind $provider.Kind -Content $resp.Content
        }
        if ($null -eq $detail -or $detail.Count -eq 0)
        {
            $failures += ('{0}: 响应解析失败或未返回有效数据' -f $provider.Name)
            continue
        }
        Merge-PublicIpGeo -Target $geo -Source $detail
        Complete-PublicIpGeo -Geo $geo
        if ($sources -notcontains $provider.Name) { $sources += $provider.Name }
        # 核心字段齐全后提前结束，减少请求次数与免费接口额度消耗
        if ($geo.Location -and $geo.ISP -and $geo.ASN -and $geo.Timezone -and $null -ne $geo.Latitude)
        {
            break
        }
    }
    return [PSCustomObject]@{
        Geo      = $geo
        Sources  = $sources
        Failures = $failures
    }
}

function Get-PublicIPInfo
{
    <#
    .SYNOPSIS
        查询当前公网出口 IP 及其归属地、运营商、ASN、时区与经纬度，内置多数据源故障转移。

    .DESCRIPTION
        本命令有两种工作模式：
        - 当前出口模式（默认）：按国内优先顺序依次请求公网 IP 回显服务，返回第一个可用且地址族匹配的结果，再查询该 IP 的归属地信息。
        - 指定 IP 模式（-IP）：跳过回显步骤，直接查询指定 IPv4 或 IPv6 地址的归属地信息。

        回显服务顺序：myip.ipip.net、cip.cc、api.ip.sb、ipify、icanhazip、ifconfig.me、checkip.amazonaws.com、ipinfo.io。任一服务请求失败、响应无法解析或返回的地址族与 -AddressFamily 不符时，自动切换到下一个服务，直到成功或全部失败；其中 myip.ipip.net 与 cip.cc 的响应自带中文归属地与运营商，可直接作为归属地结果使用。
        归属地服务顺序：cip.cc、ipwho.is、api.ip.sb、ip-api.com、ipinfo.io。前一个服务失败时自动切换，多个服务的结果按字段合并（先取得的非空值优先），归属地、运营商、ASN、时区与纬度齐全后提前结束。
        故障转移记录可通过 -Verbose 查看。

        输出对象（PSTypeName 为 Cxxu.PublicIPInfo）的属性：IP、AddressFamily、Source（提供出口 IP 的回显服务名，指定 IP 模式为“指定 IP”）、Location（中文归属地）、Country、Province、City、ISP、ASN、Organization、Timezone、Latitude、Longitude、GeoSource（实际参与归属地查询的服务名）、ElapsedMs、QueriedAt。

        前置条件：需要可用的网络连接；Windows PowerShell 5.1 会自动启用 TLS 1.2。本命令只进行只读 HTTP 请求，不修改系统配置，也不写入任何文件。
        失败表现：所有回显服务均失败时抛出终止错误并列出各服务的失败原因；已取得 IP 但归属地服务全部失败时输出警告，并仍返回包含 IP 与来源的对象。

    .PARAMETER IP
        指定要查询归属地的 IPv4 或 IPv6 地址，例如 8.8.8.8 或 2400:3200::1。指定本参数时不访问回显服务，也不使用 -AddressFamily。该参数可按位置省略参数名传入。

    .PARAMETER AddressFamily
        要查询的出口地址族，可选 IPv4 或 IPv6，默认 IPv4。可传入多个值（如 -AddressFamily IPv4,IPv6），命令会依次查询并分别返回结果；某个地址族没有可用出口时给出警告并继续处理其他地址族。仅在当前出口模式下有效。

    .PARAMETER TimeoutSec
        单个 HTTP 请求的超时时间（秒），取值范围 1 到 60，默认 5。故障转移时每个服务单独计时，最坏情况下会依次尝试全部候选服务。

    .PARAMETER Json
        输出 JSON 字符串而不是对象，便于脚本或其他程序消费。查询多个地址族时输出 JSON 数组。

    .EXAMPLE
        Get-PublicIPInfo
        查询当前 IPv4 公网出口 IP 及归属地、运营商、ASN 等信息，默认输出对象。

    .EXAMPLE
        Get-PublicIPInfo -AddressFamily IPv6
        查询当前 IPv6 公网出口 IP 及归属地信息；无 IPv6 出口时给出警告。

    .EXAMPLE
        Get-PublicIPInfo -AddressFamily IPv4, IPv6
        同时查询 IPv4 与 IPv6 出口，分别返回两个结果对象，可用于对比双栈出口是否一致。

    .EXAMPLE
        Get-PublicIPInfo 8.8.8.8
        查询指定 IP 的归属地与运营商信息，不访问回显服务。

    .EXAMPLE
        Get-PublicIPInfo -IP 2400:3200::1 -Json
        以 JSON 字符串输出指定 IPv6 地址的归属地信息。

    .EXAMPLE
        Get-PublicIPInfo -Verbose
        查看各回显服务与归属地服务的降级记录（哪些服务失败或被跳过）。
    #>
    [CmdletBinding(DefaultParameterSetName = 'Current')]
    param(
        [Parameter(ParameterSetName = 'Target', Mandatory = $true, Position = 0)]
        [string]$IP,

        [Parameter(ParameterSetName = 'Current')]
        [ValidateSet('IPv4', 'IPv6')]
        [string[]]$AddressFamily = @('IPv4'),

        [ValidateRange(1, 60)]
        [int]$TimeoutSec = 5,

        [switch]$Json
    )

    # Windows PowerShell 5.1 默认未启用 TLS 1.2，不启用时 HTTPS 服务会直接握手失败
    if ($PSVersionTable.PSEdition -ne 'Core')
    {
        try
        {
            $protocol = [System.Net.ServicePointManager]::SecurityProtocol
            if (($protocol -band [System.Net.SecurityProtocolType]::Tls12) -eq 0)
            {
                [System.Net.ServicePointManager]::SecurityProtocol = $protocol -bor [System.Net.SecurityProtocolType]::Tls12
            }
        }
        catch
        {
            Write-Verbose ('启用 TLS 1.2 失败：' + $_.Exception.Message)
        }
    }

    $results = New-Object System.Collections.ArrayList

    if ($PSCmdlet.ParameterSetName -eq 'Target')
    {
        $parsed = $null
        if (-not [System.Net.IPAddress]::TryParse($IP.Trim(), [ref]$parsed))
        {
            throw ('参数 -IP 的值“{0}”不是合法的 IPv4 或 IPv6 地址。请传入形如 8.8.8.8 或 2400:3200::1 的地址。' -f $IP)
        }
        $family = 'IPv4'
        if ($parsed.AddressFamily -eq [System.Net.Sockets.AddressFamily]::InterNetworkV6)
        {
            $family = 'IPv6'
        }
        $targetIp = $parsed.ToString()
        $sw = [System.Diagnostics.Stopwatch]::StartNew()
        $geoResult = Get-PublicIpGeoDetail -IP $targetIp -Seed @{} -TimeoutSec $TimeoutSec
        $sw.Stop()
        if ($geoResult.Failures.Count -gt 0)
        {
            Write-Verbose ('归属地服务降级记录：' + ($geoResult.Failures -join '；'))
        }
        if ($geoResult.Geo.Count -eq 0)
        {
            Write-Warning ('未能查询到 {0} 的归属地信息：所有归属地服务均失败。请检查网络连接或代理设置后重试；可通过 -Verbose 查看各服务的失败原因。' -f $targetIp)
        }
        [void]$results.Add([PSCustomObject]@{
                PSTypeName    = 'Cxxu.PublicIPInfo'
                IP            = $targetIp
                AddressFamily = $family
                Source        = '指定 IP'
                Location      = $geoResult.Geo.Location
                Country       = $geoResult.Geo.Country
                Province      = $geoResult.Geo.Province
                City          = $geoResult.Geo.City
                ISP           = $geoResult.Geo.ISP
                ASN           = $geoResult.Geo.ASN
                Organization  = $geoResult.Geo.Organization
                Timezone      = $geoResult.Geo.Timezone
                Latitude      = $geoResult.Geo.Latitude
                Longitude     = $geoResult.Geo.Longitude
                GeoSource     = ($geoResult.Sources -join ', ')
                ElapsedMs     = [int]$sw.ElapsedMilliseconds
                QueriedAt     = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')
            })
    }
    else
    {
        $errors = @()
        foreach ($family in $AddressFamily)
        {
            $sw = [System.Diagnostics.Stopwatch]::StartNew()
            $echo = Find-PublicIpEcho -AddressFamily $family -TimeoutSec $TimeoutSec
            if (-not $echo.Success)
            {
                $errors += ('{0}: 已尝试 {1} 个回显服务均失败（{2}）' -f $family, $echo.Failures.Count, ($echo.Failures -join '；'))
                continue
            }
            $geoResult = Get-PublicIpGeoDetail -IP $echo.IP -Seed $echo.Geo -TimeoutSec $TimeoutSec
            $sw.Stop()
            if ($echo.Failures.Count -gt 0)
            {
                Write-Verbose ('回显服务降级记录：' + ($echo.Failures -join '；'))
            }
            if ($geoResult.Failures.Count -gt 0)
            {
                Write-Verbose ('归属地服务降级记录：' + ($geoResult.Failures -join '；'))
            }
            $geoSource = @()
            if ($echo.Geo.Count -gt 0) { $geoSource += $echo.Source }
            foreach ($name in $geoResult.Sources)
            {
                if ($geoSource -notcontains $name) { $geoSource += $name }
            }
            if ($geoResult.Geo.Count -eq 0)
            {
                Write-Warning ('已获取 {0} 出口 IP {1}，但所有归属地服务均失败。请稍后重试，或使用 -IP {1} 单独复查归属地；可通过 -Verbose 查看各服务的失败原因。' -f $family, $echo.IP)
            }
            [void]$results.Add([PSCustomObject]@{
                    PSTypeName    = 'Cxxu.PublicIPInfo'
                    IP            = $echo.IP
                    AddressFamily = $echo.AddressFamily
                    Source        = $echo.Source
                    Location      = $geoResult.Geo.Location
                    Country       = $geoResult.Geo.Country
                    Province      = $geoResult.Geo.Province
                    City          = $geoResult.Geo.City
                    ISP           = $geoResult.Geo.ISP
                    ASN           = $geoResult.Geo.ASN
                    Organization  = $geoResult.Geo.Organization
                    Timezone      = $geoResult.Geo.Timezone
                    Latitude      = $geoResult.Geo.Latitude
                    Longitude     = $geoResult.Geo.Longitude
                    GeoSource     = ($geoSource -join ', ')
                    ElapsedMs     = [int]$sw.ElapsedMilliseconds
                    QueriedAt     = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')
                })
        }
        if ($results.Count -eq 0)
        {
            throw ('无法获取公网出口 IP（{0}）。请检查网络连接、DNS 与代理设置后重试；也可使用 -IP <地址> 直接查询指定 IP 的归属地。详情：{1}' -f ($AddressFamily -join ', '), ($errors -join ' | '))
        }
        if ($errors.Count -gt 0)
        {
            Write-Warning ('部分地址族查询失败：{0}' -f ($errors -join ' | '))
        }
    }

    $list = @($results)
    if ($Json)
    {
        if ($list.Count -eq 1)
        {
            return ($list[0] | ConvertTo-Json -Depth 4)
        }
        return ($list | ConvertTo-Json -Depth 4)
    }
    return $list
}

#endregion
