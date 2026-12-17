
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

function Find-PublicIpFast
{
    <#
    .SYNOPSIS
        并发请求全部候选数据源，按响应完成顺序挑选最快且字段完整的有效结果。
    .DESCRIPTION
        所有请求同时发出，不做串行等待。先返回的完整结果（含归属地、运营商或组织、ASN、时区与经纬度）立即胜出；
        先返回的部分结果（ipip.net、cip.cc 只含中文归属地与运营商）先暂存，并在 GraceMs 内继续等待完整结果，超过宽限时间则返回该部分结果。
        单个请求的传输超时与整体截止时间均由 TimeoutSec 约束。
    #>
    param(
        [hashtable[]]$Providers,
        [string]$AddressFamily = '',
        [int]$TimeoutSec = 3,
        [int]$GraceMs = 200
    )
    # Windows PowerShell 5.1 默认不加载 System.Net.Http 程序集
    if (-not ('System.Net.Http.HttpClient' -as [type]))
    {
        Add-Type -AssemblyName System.Net.Http
    }

    $failures = @()
    $entries = New-Object System.Collections.ArrayList
    $pending = New-Object 'System.Collections.Generic.List[System.Threading.Tasks.Task]'
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    $client = New-Object System.Net.Http.HttpClient
    try
    {
        $client.Timeout = [TimeSpan]::FromSeconds($TimeoutSec)
        $null = $client.DefaultRequestHeaders.TryAddWithoutValidation('User-Agent', 'curl/8.4.0')
        $null = $client.DefaultRequestHeaders.TryAddWithoutValidation('Accept', '*/*')
        foreach ($provider in $Providers)
        {
            try
            {
                $task = $client.GetStringAsync($provider.Url)
                $pending.Add($task)
                [void]$entries.Add([PSCustomObject]@{ Provider = $provider; Task = $task })
            }
            catch
            {
                $failures += ('{0}: {1}' -f $provider.Name, $_.Exception.Message)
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
            if ($null -ne $partial)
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
            if ($done.Status -ne 'RanToCompletion')
            {
                $reason = '请求超时或被取消'
                if ($done.Exception -and $done.Exception.InnerException)
                {
                    $reason = $done.Exception.InnerException.Message
                }
                $failures += ('{0}: {1}' -f $provider.Name, $reason)
                continue
            }
            $content = $done.GetAwaiter().GetResult()
            $parsed = ConvertFrom-PublicIpCombined -Kind $provider.Kind -Content $content
            if ($null -eq $parsed -or [string]::IsNullOrWhiteSpace($parsed.IP))
            {
                $failures += ('{0}: 响应中未解析出有效 IP 与归属地数据' -f $provider.Name)
                continue
            }
            $addr = $null
            if (-not [System.Net.IPAddress]::TryParse($parsed.IP.Trim(), [ref]$addr))
            {
                $failures += ('{0}: 返回内容不是合法 IP（{1}）' -f $provider.Name, $parsed.IP)
                continue
            }
            $actualFamily = 'IPv4'
            if ($addr.AddressFamily -eq [System.Net.Sockets.AddressFamily]::InterNetworkV6)
            {
                $actualFamily = 'IPv6'
            }
            if ($AddressFamily -and $actualFamily -ne $AddressFamily)
            {
                $failures += ('{0}: 返回 {1} 地址 {2}，与请求的 {3} 不符' -f $provider.Name, $actualFamily, $addr.ToString(), $AddressFamily)
                continue
            }
            $geo = $parsed.Geo
            if ($geo.Count -gt 0) { Complete-PublicIpGeo -Geo $geo }
            $isComplete = [bool]($geo.Location -and ($geo.ISP -or $geo.Organization) -and $geo.ASN -and $geo.Timezone -and $null -ne $geo.Latitude)
            $result = [PSCustomObject]@{
                Success       = $true
                IP            = $addr.ToString()
                AddressFamily = $actualFamily
                Source        = $provider.Name
                Geo           = $geo
                ElapsedMs     = [int]$sw.ElapsedMilliseconds
                Failures      = $failures
            }
            if ($isComplete)
            {
                return $result
            }
            if ($null -eq $partial)
            {
                $partial = $result
                $partialAt = [DateTime]::UtcNow
            }
        }
        if ($null -ne $partial)
        {
            $partial.ElapsedMs = [int]$sw.ElapsedMilliseconds
            $partial.Failures = $failures
            return $partial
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
            ElapsedMs     = [int]$sw.ElapsedMilliseconds
            Failures      = $failures
        }
    }
    finally
    {
        try { $client.CancelPendingRequests() } catch { Write-Verbose ('取消未完成请求失败：' + $_.Exception.Message) }
        try { $client.Dispose() } catch { Write-Verbose ('释放 HTTP 客户端失败：' + $_.Exception.Message) }
    }
}

function Get-PublicIPInfo
{
    <#
    .SYNOPSIS
        查询当前公网出口 IP 及其归属地、运营商、ASN、时区与经纬度，内置多数据源并发竞速与故障转移。

    .DESCRIPTION
        本命令有两种工作模式：
        - 当前出口模式（默认）：向全部候选数据源并发发起一次请求，每个数据源同时返回出口 IP 与归属地信息；取最快返回且字段完整的有效结果，其余请求立即放弃。
        - 指定 IP 模式（-IP）：跳过出口 IP 获取，向多个归属地数据源并发查询指定 IPv4 或 IPv6 地址，同样取最快返回且字段完整的结果。

        当前出口模式的数据源（全部并发）：ip-api.com（中文，HTTP）、ipwho.is（中文）、api.ip.sb、ipinfo.io、myip.ipip.net/json（中文，国内线路最快）、cip.cc（中文）。前四个为完整数据源，一次响应即包含归属地、运营商或组织、ASN、时区与经纬度；后两个为快速部分数据源，只包含中文归属地与运营商。
        指定 IP 模式的数据源（全部并发）：ip-api.com、ipwho.is、api.ip.sb、ipinfo.io、cip.cc，地址中的 {ip} 替换为目标地址。
        选择规则：任一完整结果返回即立即结束；若部分结果先返回，则暂存并继续等待 -GraceMs 毫秒（默认 200 毫秒），宽限期内收到完整结果则采用完整结果，否则立即返回已取得的部分结果。请求失败、响应解析失败或返回的地址族与 -AddressFamily 不符时自动忽略该数据源，其余数据源不受影响；整体耗时不超过 -TimeoutSec。
        地址族：默认 Auto，接受最先返回的有效出口地址（双栈网络下可能是 IPv6 或 IPv4）；需要明确核对某一地址族时传入 IPv4 或 IPv6，返回地址族不符的数据源会被跳过。
        各数据源的跳过、失败与超时记录可通过 -Verbose 查看。

        输出对象（PSTypeName 为 Cxxu.PublicIPInfo）的属性：IP、AddressFamily、Source（提供结果的数据源名，指定 IP 模式为“指定 IP”）、Location（中文归属地）、Country、Province、City、ISP、ASN、Organization、Timezone、Latitude、Longitude、GeoSource（提供归属地信息的数据源名）、ElapsedMs、QueriedAt。返回部分结果时，未取得的字段为 $null。

        前置条件：需要可用的网络连接；Windows PowerShell 5.1 会自动加载 System.Net.Http 程序集并启用 TLS 1.2。本命令只进行只读 HTTP 请求，不修改系统配置，也不写入任何文件。
        失败表现：全部数据源均失败时抛出终止错误并列出各数据源的失败原因；同时查询多个地址族时，某个地址族失败会给出警告并继续返回其他地址族的结果。

    .PARAMETER IP
        指定要查询归属地的 IPv4 或 IPv6 地址，例如 8.8.8.8 或 2400:3200::1。指定本参数时不访问出口 IP 回显，也不使用 -AddressFamily。该参数可按位置省略参数名传入。

    .PARAMETER AddressFamily
        要查询的出口地址族，可选 Auto、IPv4 或 IPv6，默认 Auto（接受最先返回的有效结果）。可传入多个值（如 -AddressFamily IPv4,IPv6），命令依次查询并分别返回结果；某个地址族没有可用出口时给出警告并继续处理其他地址族。仅在当前出口模式下有效。

    .PARAMETER TimeoutSec
        并发查询的整体超时时间（秒），取值范围 1 到 60，默认 3。所有请求同时发出并共享该截止时间，因此最坏耗时不超过该值。

    .PARAMETER GraceMs
        部分结果返回后继续等待完整结果的额外宽限时间（毫秒），取值范围 0 到 5000，默认 200。设为 0 时最先返回的有效结果立即胜出（最快，但可能是只有归属地与运营商的部分结果）；调大可在完整数据源较慢时提高拿到 ASN、时区与经纬度的概率。

    .PARAMETER Json
        输出 JSON 字符串而不是对象，便于脚本或其他程序消费。查询多个地址族时输出 JSON 数组。

    .EXAMPLE
        Get-PublicIPInfo
        查询当前公网出口 IP 及归属地、运营商、ASN 等信息，默认自动接受 IPv4 或 IPv6 出口，输出对象。

    .EXAMPLE
        Get-PublicIPInfo -AddressFamily IPv6
        查询当前 IPv6 公网出口 IP 及归属地信息；无 IPv6 出口时给出警告。

    .EXAMPLE
        Get-PublicIPInfo -AddressFamily IPv4, IPv6
        同时查询 IPv4 与 IPv6 出口，分别返回两个结果对象，可用于对比双栈出口是否一致。

    .EXAMPLE
        Get-PublicIPInfo -GraceMs 0
        以最低延迟返回最先到达的有效结果；若该结果来自 ipip.net 或 cip.cc，则 ASN、时区与经纬度为空。

    .EXAMPLE
        Get-PublicIPInfo -GraceMs 800
        延长完整结果的等待时间，在完整数据源较慢时仍尽量取得 ASN、时区与经纬度。

    .EXAMPLE
        Get-PublicIPInfo 8.8.8.8
        查询指定 IP 的归属地与运营商信息，不访问出口 IP 回显。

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

        [ValidateRange(1, 60)]
        [int]$TimeoutSec = 3,

        [ValidateRange(0, 5000)]
        [int]$GraceMs = 200,

        [switch]$Json
    )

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
        $providers = @(
            @{ Name = 'ip-api.com'; Kind = 'ip-api'; Url = ('http://ip-api.com/json/{0}?lang=zh-CN&fields={1}' -f $targetIp, $ipApiFields) }
            @{ Name = 'ipwho.is'; Kind = 'ipwho.is'; Url = ('https://ipwho.is/{0}?lang=zh-CN' -f $targetIp) }
            @{ Name = 'ip.sb'; Kind = 'ip.sb'; Url = ('https://api.ip.sb/geoip/{0}' -f $targetIp) }
            @{ Name = 'ipinfo.io'; Kind = 'ipinfo.io'; Url = ('https://ipinfo.io/{0}/json' -f $targetIp) }
            @{ Name = 'cip.cc'; Kind = 'cip'; Url = ('https://cip.cc/{0}' -f $targetIp) }
        )
        $found = Find-PublicIpFast -Providers $providers -TimeoutSec $TimeoutSec -GraceMs $GraceMs
        if ($found.Failures.Count -gt 0)
        {
            Write-Verbose ('数据源跳过与失败记录：' + ($found.Failures -join '；'))
        }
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
            })
    }
    else
    {
        $errors = @()
        foreach ($family in $AddressFamily)
        {
            $providers = @(
                @{ Name = 'ip-api.com'; Kind = 'ip-api'; Url = ('http://ip-api.com/json/?lang=zh-CN&fields=' + $ipApiFields) }
                @{ Name = 'ipwho.is'; Kind = 'ipwho.is'; Url = 'https://ipwho.is/?lang=zh-CN' }
                @{ Name = 'ip.sb'; Kind = 'ip.sb'; Url = 'https://api.ip.sb/geoip' }
                @{ Name = 'ipinfo.io'; Kind = 'ipinfo.io'; Url = 'https://ipinfo.io/json' }
                @{ Name = 'ipip.net'; Kind = 'ipip'; Url = 'https://myip.ipip.net/json' }
                @{ Name = 'cip.cc'; Kind = 'cip'; Url = 'https://cip.cc' }
            )
            $filterFamily = $family
            if ($family -eq 'Auto') { $filterFamily = '' }
            $found = Find-PublicIpFast -Providers $providers -AddressFamily $filterFamily -TimeoutSec $TimeoutSec -GraceMs $GraceMs
            if ($found.Failures.Count -gt 0)
            {
                Write-Verbose ('{0} 数据源跳过与失败记录：{1}' -f $family, ($found.Failures -join '；'))
            }
            if (-not $found.Success)
            {
                $errors += ('{0}: {1}' -f $family, ($found.Failures -join '；'))
                continue
            }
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
