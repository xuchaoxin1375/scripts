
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

function ConvertFrom-PublicIpIpipJson
{
    <#
    .SYNOPSIS
        解析 myip.ipip.net/json 的 JSON 响应（当前 IP、归属地数组与运营商）。
    #>
    param([string]$Content)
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
    if ($null -eq $data -or $null -eq $data.data -or [string]::IsNullOrWhiteSpace($data.data.ip))
    {
        return $null
    }
    $items = @($data.data.location)
    $country = $null
    $province = $null
    $city = $null
    $district = $null
    $isp = $null
    if ($items.Count -ge 1) { $country = [string]$items[0] }
    if ($items.Count -ge 2) { $province = [string]$items[1] }
    if ($items.Count -ge 3) { $city = [string]$items[2] }
    if ($items.Count -ge 4) { $district = [string]$items[3] }
    if ($items.Count -ge 5) { $isp = [string]$items[4] }
    $pieces = @()
    foreach ($part in @($country, $province, $city, $district))
    {
        if (-not [string]::IsNullOrWhiteSpace($part)) { $pieces += $part }
    }
    return @{
        IP       = [string]$data.data.ip
        Country  = $country
        Province = $province
        City     = $city
        Location = ($pieces -join ' ')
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
        把各数据源的 JSON 响应归一化为统一字段的哈希表（含 IP 字段），失败时返回 $null。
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
            $geo.IP = $data.ip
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
            $geo.IP = $data.ip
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
            $geo.IP = $data.query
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
            $geo.IP = $data.ip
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

function ConvertFrom-PublicIpCombined
{
    <#
    .SYNOPSIS
        把单个数据源的响应解析为 IP 与归一化归属地字段，供并发竞速统一处理。
    #>
    param(
        [string]$Kind,
        [string]$Content
    )
    if ([string]::IsNullOrWhiteSpace($Content)) { return $null }
    if ($Kind -eq 'cip')
    {
        $map = ConvertFrom-PublicIpCipText -Content $Content
        if ($null -eq $map) { return $null }
        $geo = @{}
        if ($map['地址']) { $geo.Location = $map['地址'] }
        if ($map['运营商']) { $geo.ISP = $map['运营商'] }
        return @{ IP = $map['IP']; Geo = $geo }
    }
    if ($Kind -eq 'ipip')
    {
        $parsed = ConvertFrom-PublicIpIpipJson -Content $Content
        if ($null -eq $parsed) { return $null }
        $geo = @{}
        if ($parsed.Country) { $geo.Country = $parsed.Country }
        if ($parsed.Province) { $geo.Province = $parsed.Province }
        if ($parsed.City) { $geo.City = $parsed.City }
        if ($parsed.Location) { $geo.Location = $parsed.Location }
        if ($parsed.ISP) { $geo.ISP = $parsed.ISP }
        return @{ IP = $parsed.IP; Geo = $geo }
    }
    $geo = ConvertFrom-PublicIpGeoJson -Kind $Kind -Content $Content
    if ($null -eq $geo) { return $null }
    $ip = $geo.IP
    $geo.Remove('IP')
    return @{ IP = $ip; Geo = $geo }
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

function Hide-PublicIpProxyCredential
{
    <#
    .SYNOPSIS
        隐藏代理地址中的用户名与口令，避免出现在输出与提示中。
    #>
    param([string]$Value)
    if ([string]::IsNullOrWhiteSpace($Value)) { return $Value }
    $masked = $Value -replace '(?i)^([a-z][a-z0-9+.-]*://).*@', '$1***@'
    if ($masked -notmatch '://' -and $masked -match '@')
    {
        $masked = $masked -replace '^.*@', '***@'
    }
    return $masked
}

function Get-PublicIpEnvProxy
{
    <#
    .SYNOPSIS
        读取 HTTP_PROXY、HTTPS_PROXY、ALL_PROXY、NO_PROXY 环境变量（兼容大小写），返回原始值与脱敏摘要。
    #>
    param()
    $values = @{}
    foreach ($name in @('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY'))
    {
        $value = [Environment]::GetEnvironmentVariable($name)
        if ([string]::IsNullOrWhiteSpace($value))
        {
            $value = [Environment]::GetEnvironmentVariable($name.ToLowerInvariant())
        }
        if (-not [string]::IsNullOrWhiteSpace($value))
        {
            $values[$name] = $value.Trim()
        }
    }
    $parts = @()
    foreach ($name in @('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY'))
    {
        if ($values.ContainsKey($name))
        {
            $display = $values[$name]
            if ($name -ne 'NO_PROXY')
            {
                $display = Hide-PublicIpProxyCredential -Value $display
            }
            $parts += ('{0}={1}' -f $name, $display)
        }
    }
    $summary = $null
    if ($parts.Count -gt 0) { $summary = ($parts -join '；') }
    $hasProxyVar = $values.ContainsKey('HTTP_PROXY') -or $values.ContainsKey('HTTPS_PROXY') -or $values.ContainsKey('ALL_PROXY')
    return [PSCustomObject]@{
        Values      = $values
        Summary     = $summary
        HasAny      = ($values.Count -gt 0)
        HasProxyVar = $hasProxyVar
    }
}

function Test-PublicIpNoProxy
{
    <#
    .SYNOPSIS
        判断目标主机是否命中 NO_PROXY 列表（支持 *、域名后缀、host:port）。
    #>
    param(
        [string]$HostName,
        [int]$Port,
        [string]$NoProxy
    )
    if ([string]::IsNullOrWhiteSpace($NoProxy)) { return $false }
    foreach ($raw in ($NoProxy -split ','))
    {
        $token = $raw.Trim()
        if (-not $token) { continue }
        if ($token -eq '*') { return $true }
        if ($token -match '^[a-z][a-z0-9+.-]*://(.+)$') { $token = $Matches[1] }
        $tokenHost = $token
        $tokenPort = 0
        if ($token -match '^\[([^\]]+)\](?::(\d+))?$')
        {
            $tokenHost = $Matches[1]
            if ($Matches[2]) { $tokenPort = [int]$Matches[2] }
        }
        elseif ($token -match '^([^:]+):(\d+)$')
        {
            $tokenHost = $Matches[1]
            $tokenPort = [int]$Matches[2]
        }
        if ($tokenPort -gt 0 -and $tokenPort -ne $Port) { continue }
        $tokenHost = $tokenHost.TrimStart('*').TrimStart('.')
        if (-not $tokenHost) { continue }
        if ($HostName -ieq $tokenHost) { return $true }
        if ($HostName.EndsWith('.' + $tokenHost, [System.StringComparison]::OrdinalIgnoreCase)) { return $true }
    }
    return $false
}

function Get-PublicIpWebProxy
{
    <#
    .SYNOPSIS
        由代理地址字符串创建 WebProxy 对象，支持地址中携带用户名与口令。
    #>
    param([string]$ProxyUrl)
    $normalized = $ProxyUrl.Trim()
    if ($normalized -notmatch '^[a-z][a-z0-9+.-]*://')
    {
        $normalized = 'http://' + $normalized
    }
    $uri = $null
    if (-not [System.Uri]::TryCreate($normalized, [System.UriKind]::Absolute, [ref]$uri))
    {
        throw ('代理地址“{0}”不是合法的 URL。请使用形如 http://127.0.0.1:7890 的地址。' -f $ProxyUrl)
    }
    $webProxy = New-Object System.Net.WebProxy -ArgumentList $uri
    if (-not [string]::IsNullOrEmpty($uri.UserInfo))
    {
        $credParts = $uri.UserInfo -split ':', 2
        $user = [System.Uri]::UnescapeDataString($credParts[0])
        $pass = ''
        if ($credParts.Count -gt 1) { $pass = [System.Uri]::UnescapeDataString($credParts[1]) }
        $webProxy.Credentials = New-Object System.Net.NetworkCredential -ArgumentList $user, $pass
    }
    return $webProxy
}

function Resolve-PublicIpProxy
{
    <#
    .SYNOPSIS
        按代理模式与目标 URL 解析该请求应使用的代理（含 NO_PROXY 匹配）。
    #>
    param(
        [string]$Url,
        [string]$ProxyMode,
        [string]$CustomProxy,
        [object]$EnvProxy
    )
    if ($ProxyMode -eq 'Direct')
    {
        return [PSCustomObject]@{ Key = 'direct'; UseProxy = $false; Proxy = $null; Description = '直连' }
    }
    if ($ProxyMode -eq 'Default')
    {
        return [PSCustomObject]@{ Key = 'default'; UseProxy = $null; Proxy = $null; Description = '系统默认' }
    }
    if ($ProxyMode -eq 'Custom')
    {
        $webProxy = Get-PublicIpWebProxy -ProxyUrl $CustomProxy
        $desc = Hide-PublicIpProxyCredential -Value $CustomProxy.Trim()
        return [PSCustomObject]@{ Key = ('proxy:' + $CustomProxy.Trim()); UseProxy = $true; Proxy = $webProxy; Description = $desc }
    }
    # Env 模式：按 URL 协议选择 HTTPS_PROXY / HTTP_PROXY，再回退 ALL_PROXY，并先检查 NO_PROXY
    $uri = [System.Uri]$Url
    $noProxy = ''
    if ($EnvProxy.Values.ContainsKey('NO_PROXY')) { $noProxy = $EnvProxy.Values['NO_PROXY'] }
    if (Test-PublicIpNoProxy -HostName $uri.Host -Port $uri.Port -NoProxy $noProxy)
    {
        return [PSCustomObject]@{ Key = 'direct'; UseProxy = $false; Proxy = $null; Description = '直连（命中 NO_PROXY）' }
    }
    $candidate = $null
    if ($uri.Scheme -eq 'https')
    {
        if ($EnvProxy.Values.ContainsKey('HTTPS_PROXY')) { $candidate = $EnvProxy.Values['HTTPS_PROXY'] }
    }
    else
    {
        if ($EnvProxy.Values.ContainsKey('HTTP_PROXY')) { $candidate = $EnvProxy.Values['HTTP_PROXY'] }
    }
    if (-not $candidate -and $EnvProxy.Values.ContainsKey('ALL_PROXY')) { $candidate = $EnvProxy.Values['ALL_PROXY'] }
    if (-not $candidate)
    {
        return [PSCustomObject]@{ Key = 'direct'; UseProxy = $false; Proxy = $null; Description = '直连（无匹配的代理变量）' }
    }
    $webProxy = Get-PublicIpWebProxy -ProxyUrl $candidate
    $desc = Hide-PublicIpProxyCredential -Value $candidate
    return [PSCustomObject]@{ Key = ('proxy:' + $candidate); UseProxy = $true; Proxy = $webProxy; Description = $desc }
}

function Get-PublicIpHttpClient
{
    <#
    .SYNOPSIS
        按代理描述创建 HttpClient 并设置超时与请求头。
    #>
    param(
        [object]$ProxyDescriptor,
        [int]$TimeoutSec
    )
    if ($null -eq $ProxyDescriptor.UseProxy)
    {
        $client = New-Object System.Net.Http.HttpClient
    }
    else
    {
        $handler = New-Object System.Net.Http.HttpClientHandler
        $handler.UseProxy = [bool]$ProxyDescriptor.UseProxy
        if ($ProxyDescriptor.UseProxy)
        {
            $handler.Proxy = $ProxyDescriptor.Proxy
        }
        $client = [System.Net.Http.HttpClient]::new($handler)
    }
    $client.Timeout = [TimeSpan]::FromSeconds($TimeoutSec)
    $null = $client.DefaultRequestHeaders.TryAddWithoutValidation('User-Agent', 'curl/8.4.0')
    $null = $client.DefaultRequestHeaders.TryAddWithoutValidation('Accept', '*/*')
    return $client
}

function ConvertFrom-PublicIpAttempt
{
    <#
    .SYNOPSIS
        把单个数据源的一次响应或错误信息归一化为统一的结果对象。
    #>
    param(
        [hashtable]$Provider,
        [string]$Content = '',
        [string]$ErrorMessage = '',
        [string]$AddressFamily = '',
        [string]$ProxyDescription = '',
        [int]$ElapsedMs = 0
    )
    $base = @{
        Success       = $false
        IP            = $null
        AddressFamily = $null
        Source        = $Provider.Name
        Geo           = @{}
        Error         = $null
        ElapsedMs     = $ElapsedMs
        Proxy         = $ProxyDescription
    }
    if (-not [string]::IsNullOrWhiteSpace($ErrorMessage))
    {
        $base.Error = $ErrorMessage
        return [PSCustomObject]$base
    }
    $parsed = ConvertFrom-PublicIpCombined -Kind $Provider.Kind -Content $Content
    if ($null -eq $parsed -or [string]::IsNullOrWhiteSpace($parsed.IP))
    {
        $base.Error = '响应中未解析出有效 IP 与归属地数据'
        return [PSCustomObject]$base
    }
    $addr = $null
    if (-not [System.Net.IPAddress]::TryParse($parsed.IP.Trim(), [ref]$addr))
    {
        $base.Error = ('返回内容不是合法 IP（{0}）' -f $parsed.IP)
        return [PSCustomObject]$base
    }
    $actualFamily = 'IPv4'
    if ($addr.AddressFamily -eq [System.Net.Sockets.AddressFamily]::InterNetworkV6)
    {
        $actualFamily = 'IPv6'
    }
    if ($AddressFamily -and $actualFamily -ne $AddressFamily)
    {
        $base.Error = ('返回 {0} 地址 {1}，与请求的 {2} 不符' -f $actualFamily, $addr.ToString(), $AddressFamily)
        return [PSCustomObject]$base
    }
    $geo = $parsed.Geo
    if ($geo.Count -gt 0) { Complete-PublicIpGeo -Geo $geo }
    $base.Success = $true
    $base.IP = $addr.ToString()
    $base.AddressFamily = $actualFamily
    $base.Geo = $geo
    return [PSCustomObject]$base
}

function Test-PublicIpGeoComplete
{
    <#
    .SYNOPSIS
        判断归属地结果是否包含完整字段（归属地、运营商或组织、ASN、时区与经纬度）。
    #>
    param([hashtable]$Geo)
    if ($null -eq $Geo) { return $false }
    return [bool]($Geo.Location -and ($Geo.ISP -or $Geo.Organization) -and $Geo.ASN -and $Geo.Timezone -and $null -ne $Geo.Latitude)
}

function Find-PublicIpFast
{
    <#
    .SYNOPSIS
        并发请求候选数据源，按策略选择最快且满足字段要求的结果；可收集全部数据源的结果用于诊断。
    #>
    param(
        [hashtable[]]$Providers,
        [string]$AddressFamily = '',
        [string]$Strategy = 'Balanced',
        [int]$TimeoutSec = 3,
        [int]$GraceMs = 200,
        [string]$ProxyMode = 'Default',
        [string]$CustomProxy = '',
        [object]$EnvProxy,
        [switch]$CollectAll
    )
    # Windows PowerShell 5.1 默认不加载 System.Net.Http 程序集
    if (-not ('System.Net.Http.HttpClient' -as [type]))
    {
        Add-Type -AssemblyName System.Net.Http
    }

    $failures = @()
    $entries = New-Object System.Collections.ArrayList
    $pending = New-Object 'System.Collections.Generic.List[System.Threading.Tasks.Task]'
    $clients = @{}
    $clientList = New-Object System.Collections.ArrayList
    $attempts = New-Object System.Collections.ArrayList
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    try
    {
        foreach ($provider in $Providers)
        {
            try
            {
                $descriptor = Resolve-PublicIpProxy -Url $provider.Url -ProxyMode $ProxyMode -CustomProxy $CustomProxy -EnvProxy $EnvProxy
                $client = $clients[$descriptor.Key]
                if ($null -eq $client)
                {
                    $client = Get-PublicIpHttpClient -ProxyDescriptor $descriptor -TimeoutSec $TimeoutSec
                    $clients[$descriptor.Key] = $client
                    [void]$clientList.Add($client)
                }
                $task = $client.GetStringAsync($provider.Url)
                $pending.Add($task)
                [void]$entries.Add([PSCustomObject]@{
                        Provider         = $provider
                        Task             = $task
                        ProxyDescription = $descriptor.Description
                    })
            }
            catch
            {
                $message = $_.Exception.Message
                $failures += ('{0}: {1}' -f $provider.Name, $message)
                if ($CollectAll)
                {
                    [void]$attempts.Add((ConvertFrom-PublicIpAttempt -Provider $provider -ErrorMessage $message -AddressFamily $AddressFamily))
                }
            }
        }

        $deadline = [DateTime]::UtcNow.AddSeconds($TimeoutSec)
        $partial = $null
        $partialAt = [DateTime]::MinValue

        while ($pending.Count -gt 0)
        {
            $remainingMs = [int](($deadline - [DateTime]::UtcNow).TotalMilliseconds)
            if ($remainingMs -le 0) { break }
            $waitMs = $remainingMs
            if (-not $CollectAll -and $null -ne $partial -and $Strategy -eq 'Balanced')
            {
                $graceRemaining = [int](($partialAt.AddMilliseconds($GraceMs) - [DateTime]::UtcNow).TotalMilliseconds)
                if ($graceRemaining -le 0) { break }
                if ($graceRemaining -lt $waitMs) { $waitMs = $graceRemaining }
            }
            $whenAny = [System.Threading.Tasks.Task]::WhenAny([System.Threading.Tasks.Task[]]$pending.ToArray())
            if (-not $whenAny.Wait($waitMs)) { break }
            $done = $whenAny.GetAwaiter().GetResult()
            $entry = $null
            foreach ($item in $entries)
            {
                if ([object]::ReferenceEquals($item.Task, $done))
                {
                    $entry = $item
                    break
                }
            }
            if ($null -eq $entry) { continue }
            [void]$entries.Remove($entry)
            [void]$pending.Remove($done)
            $provider = $entry.Provider
            $content = ''
            $errorMessage = ''
            if ($done.Status -ne 'RanToCompletion')
            {
                $errorMessage = '请求超时或被取消'
                if ($done.Exception -and $done.Exception.InnerException)
                {
                    $errorMessage = $done.Exception.InnerException.Message
                }
            }
            else
            {
                $content = $done.GetAwaiter().GetResult()
            }
            $attempt = ConvertFrom-PublicIpAttempt -Provider $provider -Content $content -ErrorMessage $errorMessage `
                -AddressFamily $AddressFamily -ProxyDescription $entry.ProxyDescription -ElapsedMs ([int]$sw.ElapsedMilliseconds)
            if (-not $attempt.Success)
            {
                $failures += ('{0}: {1}' -f $provider.Name, $attempt.Error)
                if ($CollectAll)
                {
                    [void]$attempts.Add($attempt)
                }
                continue
            }
            if ($CollectAll)
            {
                [void]$attempts.Add($attempt)
                continue
            }
            if (Test-PublicIpGeoComplete -Geo $attempt.Geo)
            {
                return [PSCustomObject]@{
                    Success       = $true
                    IP            = $attempt.IP
                    AddressFamily = $attempt.AddressFamily
                    Source        = $attempt.Source
                    Geo           = $attempt.Geo
                    Proxy         = $attempt.Proxy
                    ElapsedMs     = $attempt.ElapsedMs
                    Failures      = $failures
                }
            }
            if ($Strategy -eq 'Fast')
            {
                return [PSCustomObject]@{
                    Success       = $true
                    IP            = $attempt.IP
                    AddressFamily = $attempt.AddressFamily
                    Source        = $attempt.Source
                    Geo           = $attempt.Geo
                    Proxy         = $attempt.Proxy
                    ElapsedMs     = $attempt.ElapsedMs
                    Failures      = $failures
                }
            }
            if ($null -eq $partial)
            {
                $partial = $attempt
                $partialAt = [DateTime]::UtcNow
            }
        }

        if ($CollectAll)
        {
            foreach ($item in $entries)
            {
                $message = ('在 {0} 秒内未完成' -f $TimeoutSec)
                $failures += ('{0}: {1}' -f $item.Provider.Name, $message)
                [void]$attempts.Add((ConvertFrom-PublicIpAttempt -Provider $item.Provider -ErrorMessage $message `
                            -AddressFamily $AddressFamily -ProxyDescription $item.ProxyDescription -ElapsedMs ([int]$sw.ElapsedMilliseconds)))
            }
            return [PSCustomObject]@{
                All       = @($attempts)
                Failures  = $failures
                ElapsedMs = [int]$sw.ElapsedMilliseconds
            }
        }

        if ($null -ne $partial)
        {
            return [PSCustomObject]@{
                Success       = $true
                IP            = $partial.IP
                AddressFamily = $partial.AddressFamily
                Source        = $partial.Source
                Geo           = $partial.Geo
                Proxy         = $partial.Proxy
                ElapsedMs     = [int]$sw.ElapsedMilliseconds
                Failures      = $failures
            }
        }
        foreach ($item in $entries)
        {
            $failures += ('{0}: 在 {1} 秒内未完成' -f $item.Provider.Name, $TimeoutSec)
        }
        return [PSCustomObject]@{
            Success       = $false
            IP            = $null
            AddressFamily = $AddressFamily
            Source        = $null
            Geo           = @{}
            Proxy         = $null
            ElapsedMs     = [int]$sw.ElapsedMilliseconds
            Failures      = $failures
        }
    }
    finally
    {
        foreach ($client in $clientList)
        {
            try { $client.CancelPendingRequests() } catch { Write-Verbose ('取消未完成请求失败：' + $_.Exception.Message) }
            try { $client.Dispose() } catch { Write-Verbose ('释放 HTTP 客户端失败：' + $_.Exception.Message) }
        }
    }
}

function Get-PublicIpProxyHint
{
    <#
    .SYNOPSIS
        生成代理环境变量与当前代理模式的提示文本。
    #>
    param(
        [string]$ProxyMode,
        [object]$EnvProxy,
        [string]$ProxyDescription
    )
    $summary = $EnvProxy.Summary
    if ($ProxyMode -eq 'Auto')
    {
        if ($EnvProxy.HasProxyVar)
        {
            return ('检测到代理环境变量（{0}），已按环境变量代理发起请求（https 用 HTTPS_PROXY、http 用 HTTP_PROXY，并遵循 NO_PROXY）；本次结果使用：{1}。如需强制直连请加 -NoProxy，如需改用指定代理请加 -Proxy。' -f $summary, $ProxyDescription)
        }
        return $null
    }
    if ($ProxyMode -eq 'Default')
    {
        if ($summary)
        {
            return ('检测到代理环境变量（{0}），当前按系统默认发起请求、未启用这些变量；如结果与其他工具不一致，可加 -UseEnvProxy 按环境变量代理请求，或加 -NoProxy 强制直连对比。' -f $summary)
        }
        return $null
    }
    if ($ProxyMode -eq 'Env')
    {
        if ($summary)
        {
            return ('已按环境变量代理发起请求（{0}）；匹配 NO_PROXY 的主机会直连，本次结果使用：{1}。' -f $summary, $ProxyDescription)
        }
        return '未检测到 HTTP_PROXY、HTTPS_PROXY 或 ALL_PROXY 环境变量，本次请求均按直连处理。'
    }
    if ($ProxyMode -eq 'Direct')
    {
        if ($summary)
        {
            return ('检测到代理环境变量（{0}），已被 -NoProxy 忽略，本次请求强制直连。' -f $summary)
        }
        return $null
    }
    if ($summary)
    {
        return ('检测到代理环境变量（{0}），已被 -Proxy 覆盖，本次请求使用指定代理 {1}。' -f $summary, $ProxyDescription)
    }
    return ('本次请求使用 -Proxy 指定的代理 {0}。' -f $ProxyDescription)
}

function Get-PublicIPInfo
{
    <#
    .SYNOPSIS
        查询当前公网出口 IP 及其归属地、运营商、ASN、时区与经纬度，支持多数据源并发竞速、策略选择、代理控制与来源诊断。

    .DESCRIPTION
        本命令有两种工作模式：
        - 当前出口模式（默认）：向候选数据源并发发起一次请求，每个数据源同时返回出口 IP 与归属地信息，按 -Strategy 选择最快且满足字段要求的结果。
        - 指定 IP 模式（-IP）：跳过出口 IP 获取，向归属地数据源并发查询指定 IPv4 或 IPv6 地址。

        当前出口模式的数据源：ip-api.com（中文，完整，HTTP）、ipwho.is（中文，完整）、api.ip.sb（完整）、ipinfo.io（完整）、myip.ipip.net/json（中文，部分，国内线路响应快）、cip.cc（中文，部分）。完整结果包含归属地、运营商或组织、ASN、时区与经纬度；部分结果只包含中文归属地与运营商。
        指定 IP 模式的数据源：ip-api.com、ipwho.is、api.ip.sb、ipinfo.io、cip.cc，地址中的 {ip} 替换为目标地址。
        数据源可用 -Source 指定子集；默认全部并发请求。

        策略（-Strategy）：
        - Fast：最先返回的有效结果立即胜出，延迟最低，可能是部分结果。
        - Balanced（默认）：完整结果先到立即胜出；部分结果先到则暂存并继续等待 -GraceMs 毫秒（默认 200），宽限期内收到完整结果则采用完整结果，否则返回部分结果。
        - Full：只接受完整结果，最长等待到 -TimeoutSec 截止；若截止时仍无完整结果，则返回已暂存的部分结果。
        请求失败、响应解析失败或返回的地址族与 -AddressFamily 不符时自动忽略该数据源，其余数据源不受影响；整体耗时不超过 -TimeoutSec。

        代理控制：
        - 默认（Auto）：检测到 HTTP_PROXY、HTTPS_PROXY 或 ALL_PROXY 环境变量时，按环境变量代理请求（https 用 HTTPS_PROXY、http 用 HTTP_PROXY，缺失时回退 ALL_PROXY，并遵循 NO_PROXY 直连规则），与 curl 行为一致；未检测到时按系统默认方式请求。检测到的环境变量与本次使用的代理会在结果的 ProxyEnv、Proxy、ProxyHint 字段中给出提示。
        - -UseEnvProxy：强制按环境变量代理请求；未设置代理环境变量时全部按直连处理。
        - -NoProxy：忽略全部代理，强制直连。
        - -Proxy <地址>：使用指定代理（如 http://127.0.0.1:7890，可含用户名与口令，输出中会自动隐藏口令）。
        三个代理参数互斥，一次只能指定其中一种；ProxyMode 字段记录本次使用的模式（Auto、Env、Direct、Custom）。

        诊断（-ShowAll）：等待全部候选数据源返回（不超过 -TimeoutSec），逐个输出每个数据源的结果或失败原因，便于对比不同来源、不同代理路径下的出口 IP 与字段差异。

        输出对象（PSTypeName 为 Cxxu.PublicIPInfo）属性：IP、AddressFamily、Source、Location、Country、Province、City、ISP、ASN、Organization、Timezone、Latitude、Longitude、GeoSource、ElapsedMs、QueriedAt、ProxyMode、Proxy、ProxyEnv、ProxyHint。返回部分结果时未取得的字段为 $null。
        -ShowAll 输出对象（PSTypeName 为 Cxxu.PublicIpSourceResult）属性：Source、Success、IP、AddressFamily、Location、Country、Province、City、ISP、ASN、Organization、Timezone、Latitude、Longitude、Proxy、ElapsedMs、Error、ProxyMode、ProxyEnv、ProxyHint。

        前置条件：需要可用的网络连接；Windows PowerShell 5.1 会自动加载 System.Net.Http 程序集并启用 TLS 1.2。本命令只进行只读 HTTP 请求，不修改系统配置，也不写入任何文件。
        失败表现：全部数据源均失败时抛出终止错误并列出各数据源的失败原因；同时查询多个地址族时，某个地址族失败会给出警告并继续返回其他地址族的结果；-ShowAll 模式下不抛错，逐项输出失败原因。

    .PARAMETER IP
        指定要查询归属地的 IPv4 或 IPv6 地址，例如 8.8.8.8 或 2400:3200::1。指定本参数时不访问出口 IP 数据源，也不使用 -AddressFamily。该参数可按位置省略参数名传入。

    .PARAMETER AddressFamily
        要查询的出口地址族，可选 Auto、IPv4 或 IPv6，默认 Auto（接受最先返回的有效结果）。可传入多个值（如 -AddressFamily IPv4,IPv6），命令依次查询并分别返回结果；某个地址族没有可用出口时给出警告并继续处理其他地址族。仅在当前出口模式下有效。

    .PARAMETER Source
        只使用指定的数据源，可选 ipip.net、cip.cc、ip-api.com、ipwho.is、ip.sb、ipinfo.io，可传入多个值。不指定时使用全部适用数据源。ipip.net 仅支持当前出口模式，不能与 -IP 同时使用。

    .PARAMETER Strategy
        结果选择策略，可选 Fast、Balanced、Full，默认 Balanced。Fast 立即返回最先到达的有效结果；Balanced 优先完整结果并最多等待 -GraceMs；Full 只接受完整结果，最长等待到 -TimeoutSec，截止时无完整结果才回退到部分结果。

    .PARAMETER TimeoutSec
        并发查询的整体超时时间（秒），取值范围 1 到 60，默认 3。所有请求同时发出并共享该截止时间，因此最坏耗时不超过该值。

    .PARAMETER GraceMs
        Balanced 策略下部分结果返回后继续等待完整结果的额外宽限时间（毫秒），取值范围 0 到 5000，默认 200。Fast 与 Full 策略不使用本参数。

    .PARAMETER Proxy
        指定代理地址，例如 http://127.0.0.1:7890；可包含用户名与口令（http://user:pass@127.0.0.1:7890），输出中会自动隐藏口令。与 -UseEnvProxy、-NoProxy 互斥。

    .PARAMETER UseEnvProxy
        强制按 HTTP_PROXY、HTTPS_PROXY、ALL_PROXY 环境变量代理请求，并遵循 NO_PROXY 直连规则；未设置代理环境变量时全部按直连处理。与 -Proxy、-NoProxy 互斥。

    .PARAMETER NoProxy
        忽略系统代理与环境变量代理，强制直连。与 -Proxy、-UseEnvProxy 互斥。

    .PARAMETER ShowAll
        不提前结束竞速，等待全部候选数据源返回（不超过 -TimeoutSec），逐个输出每个数据源的结果对象（含失败原因与各自使用的代理），用于诊断来源差异与代理分流影响。

    .PARAMETER Json
        输出 JSON 字符串而不是对象，便于脚本或其他程序消费。查询多个地址族或 -ShowAll 时输出 JSON 数组。

    .EXAMPLE
        Get-PublicIPInfo
        查询当前公网出口 IP 及归属地、运营商、ASN 等信息；若设置了 HTTP_PROXY、HTTPS_PROXY 等环境变量，会自动按环境变量代理请求，并在结果的 ProxyEnv 与 ProxyHint 字段中给出提示。

    .EXAMPLE
        Get-PublicIPInfo -Strategy Fast
        以最低延迟返回最先到达的有效结果；若该结果来自 ipip.net 或 cip.cc，则 ASN、时区与经纬度为空。

    .EXAMPLE
        Get-PublicIPInfo -Strategy Full -TimeoutSec 5
        只接受完整结果，最长等待 5 秒；适合必须取得 ASN、时区与经纬度的场景。

    .EXAMPLE
        Get-PublicIPInfo -Source ipip.net
        仅使用国内线路最快的 ipip.net 数据源，返回中文归属地与运营商。

    .EXAMPLE
        Get-PublicIPInfo -ShowAll
        对比全部数据源返回的出口 IP、字段完整度、耗时与失败原因，可用于排查代理分流导致的出口差异。

    .EXAMPLE
        Get-PublicIPInfo -UseEnvProxy
        按 HTTP_PROXY、HTTPS_PROXY、ALL_PROXY 环境变量代理请求，并遵循 NO_PROXY。

    .EXAMPLE
        Get-PublicIPInfo -NoProxy
        忽略系统代理与环境变量代理，强制直连。

    .EXAMPLE
        Get-PublicIPInfo -Proxy http://127.0.0.1:7890 -Source ip-api.com
        通过指定代理仅查询 ip-api.com，用于核对特定来源经代理后的出口与归属地。

    .EXAMPLE
        Get-PublicIPInfo -AddressFamily IPv4, IPv6
        同时查询 IPv4 与 IPv6 出口，分别返回两个结果对象，可用于对比双栈出口是否一致。

    .EXAMPLE
        Get-PublicIPInfo 8.8.8.8
        查询指定 IP 的归属地与运营商信息，不访问出口 IP 数据源。

    .EXAMPLE
        Get-PublicIPInfo -IP 2400:3200::1 -Json
        以 JSON 字符串输出指定 IPv6 地址的归属地信息。

    .EXAMPLE
        Get-PublicIPInfo -Verbose
        查看各数据源被跳过、失败或超时的记录。
    #>
    [CmdletBinding(DefaultParameterSetName = 'Current')]
    param(
        [Parameter(ParameterSetName = 'Target', Mandatory = $true, Position = 0)]
        [string]$IP,

        [Parameter(ParameterSetName = 'Current')]
        [ValidateSet('Auto', 'IPv4', 'IPv6')]
        [string[]]$AddressFamily = @('Auto'),

        [ValidateSet('ipip.net', 'cip.cc', 'ip-api.com', 'ipwho.is', 'ip.sb', 'ipinfo.io')]
        [string[]]$Source,

        [ValidateSet('Fast', 'Balanced', 'Full')]
        [string]$Strategy = 'Balanced',

        [ValidateRange(1, 60)]
        [int]$TimeoutSec = 3,

        [ValidateRange(0, 5000)]
        [int]$GraceMs = 200,

        [string]$Proxy,

        [switch]$UseEnvProxy,

        [switch]$NoProxy,

        [switch]$ShowAll,

        [switch]$Json
    )

    $proxyFlagCount = 0
    if ($PSBoundParameters.ContainsKey('Proxy')) { $proxyFlagCount++ }
    if ($UseEnvProxy) { $proxyFlagCount++ }
    if ($NoProxy) { $proxyFlagCount++ }
    if ($proxyFlagCount -gt 1)
    {
        throw '参数 -Proxy、-UseEnvProxy 与 -NoProxy 互斥，一次只能指定其中一种代理方式。'
    }
    $proxyMode = 'Auto'
    $customProxy = ''
    if ($PSBoundParameters.ContainsKey('Proxy'))
    {
        $proxyMode = 'Custom'
        if ([string]::IsNullOrWhiteSpace($Proxy))
        {
            throw '参数 -Proxy 不能为空。请传入形如 http://127.0.0.1:7890 的代理地址。'
        }
        $customProxy = $Proxy.Trim()
        # 提前校验代理地址格式，避免无效地址拖到并发请求阶段才暴露
        Get-PublicIpWebProxy -ProxyUrl $customProxy | Out-Null
    }
    elseif ($NoProxy)
    {
        $proxyMode = 'Direct'
    }
    elseif ($UseEnvProxy)
    {
        $proxyMode = 'Env'
    }
    $envProxy = Get-PublicIpEnvProxy
    # Auto 模式下：检测到代理环境变量则按环境变量代理请求（与 curl 行为一致），否则按系统默认方式请求
    $effectiveProxyMode = $proxyMode
    if ($proxyMode -eq 'Auto')
    {
        if ($envProxy.HasProxyVar) { $effectiveProxyMode = 'Env' } else { $effectiveProxyMode = 'Default' }
    }

    # Windows PowerShell 5.1 默认未启用 TLS 1.2，不启用时 HTTPS 数据源会直接握手失败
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

    $ipApiFields = 'status,message,query,country,countryCode,regionName,city,isp,org,as,lat,lon,timezone'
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
        if ($Source -contains 'ipip.net')
        {
            throw '数据源 ipip.net 仅支持查询当前出口 IP，不支持 -IP 指定地址查询。请改用 ip-api.com、ipwho.is、ip.sb、ipinfo.io 或 cip.cc。'
        }
        $allProviders = @(
            @{ Name = 'ip-api.com'; Kind = 'ip-api'; Url = ('http://ip-api.com/json/{0}?lang=zh-CN&fields={1}' -f $targetIp, $ipApiFields) }
            @{ Name = 'ipwho.is'; Kind = 'ipwho.is'; Url = ('https://ipwho.is/{0}?lang=zh-CN' -f $targetIp) }
            @{ Name = 'ip.sb'; Kind = 'ip.sb'; Url = ('https://api.ip.sb/geoip/{0}' -f $targetIp) }
            @{ Name = 'ipinfo.io'; Kind = 'ipinfo.io'; Url = ('https://ipinfo.io/{0}/json' -f $targetIp) }
            @{ Name = 'cip.cc'; Kind = 'cip'; Url = ('https://cip.cc/{0}' -f $targetIp) }
        )
        $providers = @($allProviders | Where-Object { (-not $Source) -or ($Source -contains $_.Name) })
        $found = Find-PublicIpFast -Providers $providers -Strategy $Strategy -TimeoutSec $TimeoutSec -GraceMs $GraceMs `
            -ProxyMode $effectiveProxyMode -CustomProxy $customProxy -EnvProxy $envProxy -CollectAll:$ShowAll
        if ($ShowAll)
        {
            foreach ($attempt in $found.All)
            {
                $hint = Get-PublicIpProxyHint -ProxyMode $proxyMode -EnvProxy $envProxy -ProxyDescription $attempt.Proxy
                [void]$results.Add([PSCustomObject]@{
                        PSTypeName    = 'Cxxu.PublicIpSourceResult'
                        Source        = $attempt.Source
                        Success       = $attempt.Success
                        IP            = $attempt.IP
                        AddressFamily = $attempt.AddressFamily
                        Location      = $attempt.Geo.Location
                        Country       = $attempt.Geo.Country
                        Province      = $attempt.Geo.Province
                        City          = $attempt.Geo.City
                        ISP           = $attempt.Geo.ISP
                        ASN           = $attempt.Geo.ASN
                        Organization  = $attempt.Geo.Organization
                        Timezone      = $attempt.Geo.Timezone
                        Latitude      = $attempt.Geo.Latitude
                        Longitude     = $attempt.Geo.Longitude
                        Proxy         = $attempt.Proxy
                        ElapsedMs     = $attempt.ElapsedMs
                        Error         = $attempt.Error
                        ProxyMode     = $proxyMode
                        ProxyEnv      = $envProxy.Summary
                        ProxyHint     = $hint
                    })
            }
            $okCount = @($found.All | Where-Object { $_.Success }).Count
            if ($okCount -eq 0)
            {
                Write-Warning ('所有数据源均失败或在 {0} 秒内未返回。请检查网络连接、DNS 与代理设置，或通过 -NoProxy / -UseEnvProxy / -Proxy 切换代理方式后重试。' -f $TimeoutSec)
            }
        }
        else
        {
            if ($found.Failures.Count -gt 0)
            {
                Write-Verbose ('数据源跳过与失败记录：' + ($found.Failures -join '；'))
            }
            $proxyHint = Get-PublicIpProxyHint -ProxyMode $proxyMode -EnvProxy $envProxy -ProxyDescription $found.Proxy
            if (-not $found.Success)
            {
                Write-Warning ('未能查询到 {0} 的归属地信息：所有数据源均失败或在 {1} 秒内未返回。请检查网络连接或代理设置后重试；可通过 -Verbose 查看各数据源的失败原因。' -f $targetIp, $TimeoutSec)
            }
            [void]$results.Add([PSCustomObject]@{
                    PSTypeName    = 'Cxxu.PublicIPInfo'
                    IP            = $targetIp
                    AddressFamily = $family
                    Source        = '指定 IP'
                    Location      = $found.Geo.Location
                    Country       = $found.Geo.Country
                    Province      = $found.Geo.Province
                    City          = $found.Geo.City
                    ISP           = $found.Geo.ISP
                    ASN           = $found.Geo.ASN
                    Organization  = $found.Geo.Organization
                    Timezone      = $found.Geo.Timezone
                    Latitude      = $found.Geo.Latitude
                    Longitude     = $found.Geo.Longitude
                    GeoSource     = $found.Source
                    ElapsedMs     = $found.ElapsedMs
                    QueriedAt     = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')
                    ProxyMode     = $proxyMode
                    Proxy         = $found.Proxy
                    ProxyEnv      = $envProxy.Summary
                    ProxyHint     = $proxyHint
                })
        }
    }
    else
    {
        $errors = @()
        foreach ($family in $AddressFamily)
        {
            $allProviders = @(
                @{ Name = 'ip-api.com'; Kind = 'ip-api'; Url = ('http://ip-api.com/json/?lang=zh-CN&fields=' + $ipApiFields) }
                @{ Name = 'ipwho.is'; Kind = 'ipwho.is'; Url = 'https://ipwho.is/?lang=zh-CN' }
                @{ Name = 'ip.sb'; Kind = 'ip.sb'; Url = 'https://api.ip.sb/geoip' }
                @{ Name = 'ipinfo.io'; Kind = 'ipinfo.io'; Url = 'https://ipinfo.io/json' }
                @{ Name = 'ipip.net'; Kind = 'ipip'; Url = 'https://myip.ipip.net/json' }
                @{ Name = 'cip.cc'; Kind = 'cip'; Url = 'https://cip.cc' }
            )
            $providers = @($allProviders | Where-Object { (-not $Source) -or ($Source -contains $_.Name) })
            $filterFamily = $family
            if ($family -eq 'Auto') { $filterFamily = '' }
            $found = Find-PublicIpFast -Providers $providers -AddressFamily $filterFamily -Strategy $Strategy -TimeoutSec $TimeoutSec `
                -GraceMs $GraceMs -ProxyMode $effectiveProxyMode -CustomProxy $customProxy -EnvProxy $envProxy -CollectAll:$ShowAll
            if ($ShowAll)
            {
                foreach ($attempt in $found.All)
                {
                    $hint = Get-PublicIpProxyHint -ProxyMode $proxyMode -EnvProxy $envProxy -ProxyDescription $attempt.Proxy
                    [void]$results.Add([PSCustomObject]@{
                            PSTypeName    = 'Cxxu.PublicIpSourceResult'
                            Source        = $attempt.Source
                            Success       = $attempt.Success
                            IP            = $attempt.IP
                            AddressFamily = $attempt.AddressFamily
                            Location      = $attempt.Geo.Location
                            Country       = $attempt.Geo.Country
                            Province      = $attempt.Geo.Province
                            City          = $attempt.Geo.City
                            ISP           = $attempt.Geo.ISP
                            ASN           = $attempt.Geo.ASN
                            Organization  = $attempt.Geo.Organization
                            Timezone      = $attempt.Geo.Timezone
                            Latitude      = $attempt.Geo.Latitude
                            Longitude     = $attempt.Geo.Longitude
                            Proxy         = $attempt.Proxy
                            ElapsedMs     = $attempt.ElapsedMs
                            Error         = $attempt.Error
                            ProxyMode     = $proxyMode
                            ProxyEnv      = $envProxy.Summary
                            ProxyHint     = $hint
                        })
                }
                continue
            }
            if ($found.Failures.Count -gt 0)
            {
                Write-Verbose ('{0} 数据源跳过与失败记录：{1}' -f $family, ($found.Failures -join '；'))
            }
            if (-not $found.Success)
            {
                $errors += ('{0}: {1}' -f $family, ($found.Failures -join '；'))
                continue
            }
            $proxyHint = Get-PublicIpProxyHint -ProxyMode $proxyMode -EnvProxy $envProxy -ProxyDescription $found.Proxy
            [void]$results.Add([PSCustomObject]@{
                    PSTypeName    = 'Cxxu.PublicIPInfo'
                    IP            = $found.IP
                    AddressFamily = $found.AddressFamily
                    Source        = $found.Source
                    Location      = $found.Geo.Location
                    Country       = $found.Geo.Country
                    Province      = $found.Geo.Province
                    City          = $found.Geo.City
                    ISP           = $found.Geo.ISP
                    ASN           = $found.Geo.ASN
                    Organization  = $found.Geo.Organization
                    Timezone      = $found.Geo.Timezone
                    Latitude      = $found.Geo.Latitude
                    Longitude     = $found.Geo.Longitude
                    GeoSource     = $found.Source
                    ElapsedMs     = $found.ElapsedMs
                    QueriedAt     = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')
                    ProxyMode     = $proxyMode
                    Proxy         = $found.Proxy
                    ProxyEnv      = $envProxy.Summary
                    ProxyHint     = $proxyHint
                })
        }
        if ($ShowAll)
        {
            $okCount = @($results | Where-Object { $_.Success }).Count
            if ($okCount -eq 0)
            {
                Write-Warning ('所有数据源均失败或在 {0} 秒内未返回。请检查网络连接、DNS 与代理设置，或通过 -NoProxy / -UseEnvProxy / -Proxy 切换代理方式后重试。' -f $TimeoutSec)
            }
        }
        elseif ($results.Count -eq 0)
        {
            throw ('无法获取公网出口 IP（{0}）。请检查网络连接、DNS 与代理设置后重试；也可使用 -IP <地址> 直接查询指定 IP 的归属地。详情：{1}' -f ($AddressFamily -join ', '), ($errors -join ' | '))
        }
        elseif ($errors.Count -gt 0)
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
