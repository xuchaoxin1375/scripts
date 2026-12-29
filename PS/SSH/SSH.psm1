
function Enable-SSHPubkeyAuthentication
{

    <# 
    .SYNOPSIS
    在SSH server端运行本代码
    启用公钥认证和AuthorizedKeysFile指定,从而允许授权公钥文件指定的公钥拥有者登录到ssh Server
    
    本函数需要配合其他代码才能达到预期的免密登录效果(需要客户端的公钥文件,无法整合到此脚本中)

    .DESCRIPTION
    这是一个简易版的配置sshd_config文件的脚本,如果达不到预期效果,请查阅其他文档资料
    本函数在修改原sshd_config文件前执行了备份,因此您可以找回默认值
    .NOTES
    ssh server除了运行本代码,还需要创建或修改 authorized_keys 文件(通常在ssh server端的某个用户家目录下.ssh中)
    #>
    
    $sch = 'C:\ProgramData\ssh' #sshd_config文件所在目录
    $sshd_config = "$sch\sshd_config" #原配置文件
    Get-Content $sshd_config #看一眼源文件内容
    Copy-Item $sshd_config $sch\sshd_config.bak #备份配置文件,以防万一
    
    $config = @'
    PubkeyAuthentication  yes
    AuthorizedKeysFile 	.ssh/authorized_keys
    Subsystem	 sftp 	sftp-server.exe
'@ #向sshd_config文件写入新的内容(覆盖性)
    $config > $sshd_config
    #重新检查新内容(特别是行内配置项目的空格)
    Get-Content $sshd_config 
    #重启ssh服务以生效配置
    Restart-Service sshd
}

#调用本函数
# Enable-PubkeyAuthentication

#在Client 端运行,会输出一段脚本,再复制到server端运行所得到的脚本
function Get-SSHPubKeysAdderScripts
{
    param(
        [switch]$PassThru
    )
    if (!$pubkeys)
    {
        Write-Error 'Please run pre-executing above commands first!'
        Write-Error '请先执行预执行命令,然后重试'
        return
    }
    $pubkey_content = Get-Content $pubkey #该值同上述指定


    $script = '$pubkey=' + "'$pubkey_content'" + @'

Enable-SSHPubkeyAuthentication

$authorized_keys='~/.ssh/authorized_keys'
if(Test-Path $authorized_keys){

type $authorized_keys #查看修改前的授权公钥文件
}else{
    new-item -Path $authorized_keys -ItemType File -force
    Write-Verbose "No $authorized_keys exist, create it!"
}
$pubkey >> $authorized_keys
type $authorized_keys #查看修改后的授权公钥文件
#重启ssh服务以生效配置
Restart-Service sshd
'@ 
    Write-Host $script -ForegroundColor Cyan
    if ($PassThru)
    {

        return $script
    }
}
#调用并执行上述逻辑
# Get-SSPubKeysAdderScripts

function Get-SSHPubKeysPushScripts
{
    #适用于仅对一台主机进行免密登录的情况;否则其他方法更合适
    if (!$pubkeys)
    {
        Write-Error 'Please run pre-executing above commands first!'
        Write-Error '请先执行预执行命令,然后重试'
        return
    }

    $s = "$env:userprofile/desktop/script.txt"

    @'
    #填写server:
    #局域网内启用网络发现的话可以直接用server计算机名(server上执行hostname获取),比较方便,但是更通用的是使用server的ip地址(执行ipconfig,可能有好几个地址,找出ip地址,通常是192开头的)
    #如果是云服务器,一般具有公网ip,可以直接用ip地址即可

    $user='    ' #ssh client要以 ssh server 上的哪一个用户身份登录(例如server上有个UserDemo用户)
    $server='    '  #例如192.168.1.111或者'redmibookpc'
    $user=$user.trim()
    $server=$server.trim()
    scp $pubkey $user@${Server}:$authorized_keys

    #查看执行的scp命令行内容
    "scp $pubkey $user@${Server}:$authorized_keys"

    #重启ssh服务以生效配置
    Restart-Service sshd
'@ > $s
    notepad $s
}
# Get-SSPubKeysPushScripts

function Set-SSHServerInit
{
    <# 
    .SYNOPSIS
    初始化ssh server 端的sshd服务
    包括初次启动服务，以及开机自启动设置,防火墙设置以及验证
    .DESCRIPTION
    使用-Confirm选项来缓解风险
    #>
    # Start the sshd service
    [CmdletBinding(SupportsShouldProcess = $true)]
    param(
        $ruleName = 'OpenSSH-Server-In-TCP',
        $ruleDisplayName = 'OpenSSH Server (sshd)'
    )

    if (Get-Service sshd -ErrorAction SilentlyContinue)
    {

        Start-Service sshd -Confirm:$false
        
        # OPTIONAL but recommended:
        Set-Service -Name sshd -StartupType 'Automatic' -Confirm:$false
    }
    else
    {

        Write-Warning 'sshd service does not exist! Install OpenSSH before using this function!'

        Write-Host 'for example,use scoop install openssh,follow the script:'
        Write-Host @'
scoop install openssh # -g 可以选择全局安装,需要管理员权限
$p=scoop which sshd ;$dir=Split-Path $p;cd $dir; & .\install-sshd.ps1

'@
     
        if (Get-Command scoop -ErrorAction SilentlyContinue)
        {
            #检查是否通过scoop安装了openssh，如果没有就安装
            $res = Get-Command sshd -ErrorAction SilentlyContinue
            if ($res)
            {
                $p = $res | Select-Object -ExpandProperty Source
                if ($p -like '*scoop*')
                {

                    Write-Verbose 'sshd is installed by scoop' -Verbose
                }

            }
            else
            {

                scoop install openssh # -g 可以选择全局安装,需要管理员权限
            }
            $p = scoop which sshd ; $dir = Split-Path $p; Set-Location $dir; & .\install-sshd.ps1
        }
        # return 
    }

    # Confirm the Firewall rule is configured. It should be created automatically by setup. Run the following to verify
  

    $rule = Get-NetFirewallRule -Name $ruleName -ErrorAction SilentlyContinue 
    $res = $rule | Select-Object Name, Enabled

    if (!$res)
    {
        Write-Output "Firewall Rule $ruleName does not exist, creating it..."
        
    }
    else
    {
        Write-Output "Firewall rule $ruleName has been created.Try reset it..."
        $continue = $PSCmdlet.ShouldProcess($ruleName, 'Reset Firewall Rule')
        if ($continue)
        {
            Remove-NetFirewallRule -Name $ruleName -Verbose
            # Set-SSHServerInit
        }
        else
        {
            return
        }
    }
    New-NetFirewallRule -Name $ruleName -DisplayName $ruleDisplayName -Enabled True -Direction Inbound -Protocol TCP -Action Allow -LocalPort 22 -Verbose
}
function Set-SSHClientInit
{ 
    <# 
    .SYNOPSIS
    利用global变量,将Get-SSHPubKeysAdderScripts中想要定义的变量能够在函数内传达到函数外
    这样就整合并代替了以下命令
    Get-SSHPreRunPubkeyVarsScript|iex ;Get-SSHPubKeysAdderScripts -PassThru|scb
    
    #>
    param (
        
    )
    $authorized_keys = '~/.ssh/authorized_keys'
    $pubkeys = "$home\.ssh\id_*pub"
    #查看公钥文件
    $pubkeys = Get-ChildItem $pubkeys

    if ($pubkeys.count -lt 1)
    {
        Write-Warning 'No ssh key pairs found, please Continuewith the guide New-SSHKeyPairs !'
        New-SSHKeyPairs
        $pubkeys = Get-ChildItem $pubkeys
    }
    # $pubkeys
    #兼容多个的情况,默认选择其中的第一个
    $pubkey = $pubkeys[0]

    Set-Variable -Name authorized_keys -Value $authorized_keys -Scope Global
    Set-Variable -Name pubkey -Value $pubkey -Scope Global

    Get-SSHPubKeysAdderScripts -PassThru | Set-Clipboard #将脚本内容输出到剪切板中
    Write-Warning "if the clipboard content is not complete,please re-run the command!"
    
}
function Get-SSHPreRunPubkeyVarsScript
{
    <# 
    .SYNOPSIS
    生成一段预执行脚本,创建相关文件(公钥等)的路径变量,便于后续引用
    .DESCRIPTION
    用法说明:首先执行以下命令行
    Get-SSHPreRunPubkeyVarsScript|iex 

    #client 再执行以下两个函数中的一个即可,以获得一段创建**授权公钥文件**(authorized_keys)的脚本
    Get-SSHPubKeysAdderScripts #方案1
    # Get-SSHPubKeysPushScripts #方案2
    .EXAMPLE
    PS> Get-SSHPreRunScript|iex #将脚本输出并调用执行
    #>
    $script = @'
    #ssh Client端执行:详情查看帮助
    #使用说明和流程简述(受限于变量作用域限制难以直接整合,手动执行):
    # Get-SSHPreRunPubkeyVarsScript|iex ;Get-SSHPubKeysAdderScripts -PassThru|scb

    $authorized_keys = '~/.ssh/authorized_keys'
    $authorized_keys = "$env:userprofile/.ssh/authorized_keys"
    $pubkeys = "$home\.ssh\id_*pub"
    #查看公钥文件
    $pubkeys = Get-ChildItem $pubkeys
    $pubkeys
    #兼容多个的情况,默认选择其中的第一个
    $pubkey = $pubkeys[0]

    write-host $pubkey
    
'@
    
    Write-Host $pubkey
    # $script | Invoke-Expression -Verbose #外部脚本无法访问
    return $script

}
# Get-SSHPreRunScript|iex #将脚本输出并调用执行

function New-SSHKeyPairs
{
    param (
        # dsa |ecdsa | ecdsa-sk | ed25519 | ed25519-sk | rsa
        [ValidateSet('dsa', 'ecdsa', 'ecdsa-sk', 'ed25519', 'ed25519-sk', 'rsa')]$TypeOfKey = 'ed25519'
    )
    ssh-keygen -t $TypeOfKey -C '838808930@qq.com'
    
}
function Deploy-SSHVersionWin32Zip
{
    <# 
    .SYNOPSIS
    为win10以上的设备部署OpenSSH(win32版本)
    虽然win32版本的openssh支持win7,但是由于win7上的powershell版本太低,所以无法执行本脚本(无法直接解压压缩包)
    因此本脚本仅支持安装了powershell 5以上的设备(仅在powershell7(支持win8.1以上)上通过测试,poweshell5尚未实际测试)
    除此之外,其他语句我在win7自带的powershell v2 上测试通过

    .DESCRIPTION   
    如果是win7使用不了问题不大,按照官方文档指南一步步执行也不难,代码片段都写好了的,只需要跳转一下路径即可
    或者使用 msi方式安装(后续可能会出GUI的安装包)
    #>
    param (
        [Alias('OpenSSHReleaseFilePath')]$file = '',
        $DefaultPath = '~/downloads/Openssh*.zip'
    )
    Write-Host 'Run this command in an elevated Powershell console!(otherwise the script will be failed to run ) !' -ForegroundColor Magenta
    $OpenSSH_home = 'C:\program files\OpenSSH'
    # 使用管理员权限powershell窗口执行以下命令#In an elevated Powershell console, run the following
    # $file = '~/downloads/Openssh*.zip' #这个目录改为您自己下载的ssh包所在路径
    if (! $file)
    {
        $file = $DefaultPath
        #统一文件名
        $file = Get-ChildItem $file; 
        $file = $file[0];
        # $OpensshZip = "$($file.Directory)/OpenSSH.zip"
        # Move-Item $file $opensshZip
    }
    else
    { 
        Write-Host 'You pass the Path of the OpenSSh Release File!'  
    }
    # 解压:
    #win7(难以在不安装其他命令的情况下直接用命令行解压zip)
    # 7z x $file -o$OpenSSH_home #如果安装了7zip

    #win10之后的系统(至少要powershell 5才支持Expand-Archive命令)
    Expand-Archive -Path $file -DestinationPath $OpenSSH_home -Verbose
    #检查是否解压成功及其解压结果
    Get-ChildItem $OpenSSH_home

    #$install_script = "$OpenSSH_Home/install-sshd.ps1"
    $install_script_dir = (Get-ChildItem "$OpenSSH_Home/Openssh-win*/")[0]
    $install_script = "$install_script_dir/install-sshd.ps1"
    powershell.exe -ExecutionPolicy Bypass -File $install_script
    #Open the firewall for sshd.exe to allow inbound SSH connections

    # New-NetFirewallRule -Name sshd -DisplayName 'OpenSSH Server (sshd)' -Enabled True -Direction Inbound -Protocol TCP -Action Allow -LocalPort 22

    #Note: New-NetFirewallRule is for Windows 2012 and above servers only. If you're on a client desktop machine (like Windows 10) or Windows 2008 R2 and below, try:
    #为了兼容性,这里用老式命令(后续的命令在win7的powershell(v2)也能够顺利执行)
    netsh advfirewall firewall add rule name=sshd dir=in action=allow protocol=TCP localport=22

    #Start sshd (this will automatically generate host keys under %programdata%\ssh if they don't already exist)

    net start sshd
    #To setup this service to auto-start:
    Set-Service sshd -StartupType Automatic

    #To config default shell (use powershell as default):
    New-ItemProperty -Path 'HKLM:\SOFTWARE\OpenSSH' -Name DefaultShell -Value 'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe' -PropertyType String -Force
    New-ItemProperty -Path 'HKLM:\SOFTWARE\OpenSSH' -Name DefaultShellCommandOption -Value '/c' -PropertyType String -Force

}

function Set-SSHDefaultShell
{
    param(
        #shell建议选择pwsh或powershell,默认为pwsh;
        [validateset('pwsh', 'pwsh_scoop', 'powershell', 'cmd')]$Shell = 'pwsh',
        $ShellFullPath #优先级高
    )
    if ($ShellFullPath)
    {
        $value = $ShellFullPath
    }
    elseif ($shell -eq 'pwsh')
    {

        #powershell 7+的安装方式有多重
        $value = 'C:\Program Files\powershell\7\pwsh.exe' 
        # $value ='C:\ProgramData\scoop\apps\powershell\current\pwsh.exe'
    }
    elseif ($shell -eq 'pwsh_scoop')
    {

        #powershell 7+的安装方式有多重
        # $value = 'C:\Program Files\powershell\7\pwsh.exe' 
        $value = 'C:\ProgramData\scoop\apps\powershell\current\pwsh.exe'
    }
    elseif ($Shell -eq 'powershell')
    {
        # $value = 'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe'
        $value = 'powershell.exe' 
    }
    elseif ($Shell -eq 'cmd')
    {
        #默认行为,可以直接不修改,但是考虑到可能从其他shell更改回cmd,这里要保留
        # $value = 'cmd.exe'
        $value = 'C:\Windows\System32\cmd.exe'
    }
    if (Get-Command $value )
    {
        New-ItemProperty -Path 'HKLM:\SOFTWARE\OpenSSH' -Name DefaultShell -Value $value -PropertyType String -Force
    }else{
        Write-Host "Can't find $value,try another shell"
    }
        
}

function Invoke-RemoteSSH0
{
    <# 
    .SYNOPSIS
    对sshpass的一个简单包装,读取指定位置的密码文件,并执行ssh登录
    .NOTES
    优先尝试密钥免密登录,如果失败则回退到sshpass密码登录
    对于没有条件配置密钥验证的客户端设备,使用sshpass进行密码输入实现验证自动化
    #>
    [CmdletBinding()]
    param (
        # 服务器编号(可用范围取决于服务器数量)
        [parameter(Mandatory = $true)]
        $ServerID,
        $Path = "$server_config"
    )

    $servers = Get-ServerList -Skip 0
    $server = $servers[$ServerID] # 列表中的编号纠正
    $ip = $server.ip
    $user = $server.ssh.user
    $port = $server.ssh.port
    $password = $server.ssh.password
    $authority = "$user@$ip"

    # ===== 第一步：尝试密钥免密登录 =====
    # 使用 BatchMode=yes 进行探测：
    #   - 禁止任何交互式提示（密码、passphrase等）
    #   - 如果密钥认证可用，ssh 会成功连接并执行 exit，返回码为 0
    #   - 如果密钥认证不可用，ssh 会立即失败，返回码非 0
    Write-Verbose "尝试密钥免密登录 ${authority}:$port ..."
    ssh -o BatchMode=yes `
        -o StrictHostKeyChecking=no `
        -o ConnectTimeout=5 `
        -p $port `
        $authority "exit" 2>$null

    if ($LASTEXITCODE -eq 0)
    {
        # 密钥认证可用，直接使用 ssh 连接（不经过 sshpass）
        Write-Verbose "密钥认证可用,直接SSH连接"
        ssh -o StrictHostKeyChecking=no -p $port $authority
    }
    else
    {
        # 密钥认证不可用，回退到 sshpass 密码登录
        Write-Verbose "密钥认证不可用,回退到sshpass密码登录"

        if (-not (Test-CommandAvailability 'sshpass'))
        {
            Write-Error "sshpass 未安装且密钥认证不可用,无法连接"
            return
        }

        if ([string]::IsNullOrWhiteSpace($password))
        {
            Write-Error "密码为空且密钥认证不可用,无法连接"
            return
        }

        # 使用 PreferredAuthentications 强制密码认证，避免认证方式冲突
        # 使用 PubkeyAuthentication=no 明确禁用密钥认证，防止 sshpass 与密钥认证争抢
        sshpass -v -p "'$password'" ssh `
            -o StrictHostKeyChecking=no `
            -o PubkeyAuthentication=no `
            -o PreferredAuthentications=password, keyboard-interactive `
            -p $port `
            $authority
    }
}

function Invoke-RemoteSSH
{
    <# 
    .SYNOPSIS
    对sshpass的一个简单包装,读取指定位置的密码文件,并执行ssh登录
    .NOTES
    优先尝试密钥免密登录,如果失败则回退到sshpass密码登录
    对于没有条件配置密钥验证的客户端设备,使用sshpass进行密码输入实现验证自动化
    .PARAMETER Mode
    指定登录模式:
      Auto        - (默认) 先尝试密钥,失败回退sshpass
      Key         - 仅使用密钥免密登录
      Password    - 仅使用sshpass密码登录
      Interactive - 仅使用ssh原生交互式密码输入(手动输入密码)
    .PARAMETER PassDelivery
    密码传递方式:
      Env    - (默认) 环境变量传递,规避shell转义
      File   - 临时文件传递,最安全
      Direct - 命令行参数传递,密码含特殊字符时可能失败
    .EXAMPLE
    Invoke-RemoteSSH -ServerID 0 -Debug
    自动模式连接,并显示调试信息(完整命令行、密码分析等)
    .EXAMPLE
    Invoke-RemoteSSH -ServerID 2 -Mode Password -PassDelivery File -Debug
    强制sshpass密码登录,用临时文件传密码,同时查看调试信息
    #>
    [CmdletBinding()]
    [Diagnostics.CodeAnalysis.SuppressMessageAttribute(
        'PSAvoidUsingPlainTextForPassword', 'PassDelivery',
        Justification = 'This parameter is an enumeration value of the password delivery method, not the password itself')]
    param (
        [parameter(Mandatory = $true)]
        $ServerID,
        $Port = '',
        [ValidateSet('Auto', 'Key', 'Password', 'Interactive')]
        [string]$Mode = 'Auto',

        [ValidateSet('Direct', 'Env', 'File')]
        [string]$PassDelivery = 'Env',

        $Path = "$server_config"
    )

    $servers = Get-ServerList -Skip 0
    $server = $servers[$ServerID]
    $ip = $server.ip
    $user = $server.ssh.user
    $port = if($Port) { $Port }else { $server.ssh.port }
    $password = $server.ssh.password
    $authority = "$user@$ip"

    # ===== 辅助函数：输出调试信息 =====
    function Write-DebugCommand
    {
        param([string]$Label, [string[]]$CommandArgs, [string]$Note = '')

        Write-Debug ''
        Write-Debug "===== $Label ====="
        Write-Debug "目标: $authority : $port"
        Write-Debug "命令: $($CommandArgs -join ' ')"

        if ($Note)
        {
            Write-Debug "备注: $Note"
        }

        if (-not [string]::IsNullOrWhiteSpace($password))
        {
            $masked = if ($password.Length -le 2) { '***' }
            else { "$($password[0])$('*' * ($password.Length - 2))$($password[-1])" }
            Write-Debug "密码(脱敏): $masked  长度: $($password.Length)"

            $specialChars = [regex]::Matches($password, '[^a-zA-Z0-9]') |
            ForEach-Object { $_.Value } | Sort-Object -Unique
            if ($specialChars.Count -gt 0)
            {
                Write-Debug "密码含特殊字符: $($specialChars -join ' ')"
                Write-Debug "提示: 若Direct方式失败,请尝试 -PassDelivery Env 或 File"
            }
        }
        Write-Debug "===== END ====="
    }

    # ===== 密钥登录探测 =====
    function Test-KeyAuth
    {
        Write-Verbose "探测密钥免密登录 ${authority}:$port ..."
        $probeArgs = @(
            '-o', 'BatchMode=yes',
            '-o', 'StrictHostKeyChecking=no',
            '-o', 'ConnectTimeout=5',
            '-p', $port,
            $authority,
            'exit'
        )
        Write-DebugCommand '密钥探测' (@('ssh') + $probeArgs)
        ssh @probeArgs 2>$null
        return ($LASTEXITCODE -eq 0)
    }

    # ===== 密钥登录 =====
    function Connect-ByKey
    {
        $sshArgs = @(
            '-o', 'StrictHostKeyChecking=no',
            '-p', $port,
            $authority
        )
        Write-DebugCommand '密钥登录' (@('ssh') + $sshArgs)
        ssh @sshArgs
    }

    # ===== sshpass密码登录 =====
    function Connect-BySshpass
    {
        if (-not (Test-CommandAvailability 'sshpass'))
        {
            Write-Error "sshpass 未安装,无法使用密码登录"
            return
        }
        if ([string]::IsNullOrWhiteSpace($password))
        {
            Write-Error "密码为空,无法使用sshpass登录"
            return
        }

        $sshOpts = @(
            '-o', 'StrictHostKeyChecking=no',
            '-o', 'PubkeyAuthentication=no',
            '-o', 'PreferredAuthentications=password,keyboard-interactive',
            '-o', 'NumberOfPasswordPrompts=1',
            '-p', $port,
            $authority
        )

        $tempFile = $null

        try
        {
            switch ($PassDelivery)
            {
                'Direct'
                {
                    $sshpassArgs = @('-v', '-p', $password) + @('ssh') + $sshOpts
                    Write-DebugCommand 'sshpass密码登录(Direct)' (@('sshpass') + $sshpassArgs) `
                        '密码通过命令行参数传递,特殊字符可能被shell转义导致失败'
                    sshpass @sshpassArgs
                }
                'Env'
                {
                    $env:SSHPASS = $password
                    $sshpassArgs = @('-v', '-e') + @('ssh') + $sshOpts
                    Write-DebugCommand 'sshpass密码登录(Env)' (@('sshpass') + $sshpassArgs) `
                        '密码通过环境变量SSHPASS传递,规避shell转义问题'
                    sshpass @sshpassArgs
                }
                'File'
                {
                    $tempFile = [System.IO.Path]::GetTempFileName()
                    [System.IO.File]::WriteAllText($tempFile, $password)
                    if ($IsLinux -or $IsMacOS) { chmod 600 $tempFile }
                    $sshpassArgs = @('-v', '-f', $tempFile) + @('ssh') + $sshOpts
                    Write-DebugCommand 'sshpass密码登录(File)' (@('sshpass') + $sshpassArgs) `
                        "密码通过临时文件传递: $tempFile"
                    sshpass @sshpassArgs
                }
            }
        }
        finally
        {
            if ($env:SSHPASS) { Remove-Item Env:SSHPASS -ErrorAction SilentlyContinue }
            if ($tempFile -and (Test-Path $tempFile))
            {
                Remove-Item $tempFile -Force -ErrorAction SilentlyContinue
            }
        }
    }

    # ===== 交互式密码登录 =====
    function Connect-ByInteractive
    {
        $sshArgs = @(
            '-o', 'StrictHostKeyChecking=no',
            '-o', 'PubkeyAuthentication=no',
            '-o', 'PreferredAuthentications=password,keyboard-interactive',
            '-p', $port,
            $authority
        )
        Write-DebugCommand '交互式密码登录' (@('ssh') + $sshArgs) `
            '将由ssh直接提示输入密码,不经过sshpass'
        ssh @sshArgs
    }

    # ===== 主逻辑 =====
    Write-Debug "Mode=$Mode  PassDelivery=$PassDelivery"

    switch ($Mode)
    {
        'Key'
        {
            Write-Verbose "模式: 仅密钥登录"
            Connect-ByKey
        }
        'Password'
        {
            Write-Verbose "模式: 仅sshpass密码登录 (方式: $PassDelivery)"
            Connect-BySshpass
        }
        'Interactive'
        {
            Write-Verbose "模式: 交互式手动输入密码"
            Connect-ByInteractive
        }
        default
        {
            Write-Verbose "模式: 自动(先密钥后密码)"
            if (Test-KeyAuth)
            {
                Write-Verbose "密钥认证可用,直接SSH连接"
                Connect-ByKey
            }
            else
            {
                Write-Verbose "密钥认证不可用,回退到sshpass密码登录"
                Connect-BySshpass
            }
        }
    }
}


function Get-SSHPublicKeyLine
{
    param(
        [ValidateSet('dsa', 'ecdsa', 'ecdsa-sk', 'ed25519', 'ed25519-sk', 'rsa')]
        [string]$KeyType = 'ed25519',
        [switch]$Force,
        [string]$SshDirectory = ''
    )
    if ([string]::IsNullOrWhiteSpace($SshDirectory))
    {
        $SshDirectory = Join-Path $HOME '.ssh'
    }
    if (-not (Get-Command ssh-keygen -ErrorAction SilentlyContinue))
    {
        throw '未找到 ssh-keygen 命令，请先安装 OpenSSH 客户端（Windows 可使用 scoop install openssh）。'
    }
    $keyPath = Join-Path $SshDirectory ("id_{0}" -f $KeyType)
    $pubPath = "$keyPath.pub"
    if (-not (Test-Path -LiteralPath $keyPath))
    {
        if (-not (Test-Path -LiteralPath $SshDirectory))
        {
            New-Item -ItemType Directory -Path $SshDirectory -Force | Out-Null
        }
        $comment = [Environment]::MachineName
        if ([string]::IsNullOrWhiteSpace($comment))
        {
            $comment = [Environment]::UserName
        }
        if ($Force)
        {
            # Windows PowerShell 5.1 会丢弃空字符串实参，需以 "" 形式传给 ssh-keygen。
            if ($PSVersionTable.PSVersion.Major -lt 7)
            {
                & ssh-keygen -t $KeyType -C $comment -N '""' -f $keyPath -q
            }
            else
            {
                & ssh-keygen -t $KeyType -C $comment -N '' -f $keyPath -q
            }
            if ($LASTEXITCODE -ne 0)
            {
                throw "生成本地 SSH 密钥失败（ssh-keygen 退出码 $LASTEXITCODE，目标路径 $keyPath）。"
            }
        }
        else
        {
            & ssh-keygen -t $KeyType -C $comment
            if ($LASTEXITCODE -ne 0)
            {
                throw "ssh-keygen 未成功完成（退出码 $LASTEXITCODE）；请重新执行并完成交互提示，或使用 -Force 非交互生成。"
            }
        }
        if (-not (Test-Path -LiteralPath $keyPath) -or -not (Test-Path -LiteralPath $pubPath))
        {
            throw "未在预期路径找到密钥文件（$keyPath 与 $pubPath）。请确认密钥生成在默认路径，或使用 -Force 由函数生成。"
        }
        Write-Verbose "已生成本地 $KeyType 密钥：$keyPath"
    }
    elseif (-not (Test-Path -LiteralPath $pubPath))
    {
        throw "私钥已存在但公钥文件缺失：$pubPath。可执行 ssh-keygen -y -f `"$keyPath`" 重新导出公钥，或删除私钥后重新生成。"
    }
    else
    {
        Write-Verbose "已存在本地 $KeyType 密钥：$keyPath"
    }
    $lines = @(Get-Content -LiteralPath $pubPath -Encoding UTF8 -ErrorAction Stop | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })
    if ($lines.Count -lt 1)
    {
        throw "公钥文件为空：$pubPath。"
    }
    $keyLine = ([string]$lines[0]).Trim()
    if ($keyLine -match '[\x00-\x1F\x7F]' -or $keyLine -notmatch '^(ssh-|ecdsa-|sk-)')
    {
        throw "公钥文件内容格式无效：$pubPath。"
    }
    return $keyLine
}

function Get-SSHConfiguredPort
{
    param([Parameter(Mandatory = $true)][string]$Authority)
    $queryArgs = @('-G', $Authority)
    $output = @(& ssh @queryArgs 2>$null)
    foreach ($line in $output)
    {
        if ("$line" -match '^port\s+(\d+)\s*$')
        {
            return [int]$Matches[1]
        }
    }
    return 22
}

function Get-SSHRemoteOperatingSystem
{
    param(
        [Parameter(Mandatory = $true)][string]$Authority,
        [Parameter(Mandatory = $true)][int]$Port
    )
    $bannerArgs = @(
        '-v',
        '-o', 'BatchMode=yes',
        '-o', 'PreferredAuthentications=none',
        '-o', 'PubkeyAuthentication=no',
        '-o', 'KbdInteractiveAuthentication=no',
        '-o', 'ConnectTimeout=10',
        '-p', "$Port",
        $Authority,
        'exit'
    )
    $bannerOutput = @(& ssh @bannerArgs 2>&1)
    $bannerText = (($bannerOutput | ForEach-Object { "$_" }) -join "`n")
    if ($bannerText -match 'remote software version\s+(\S+)')
    {
        $software = $Matches[1]
        if ($software -match 'OpenSSH_for_Windows|Win32-OpenSSH')
        {
            return [pscustomobject]@{ OS = 'Windows'; Evidence = "server banner => $software" }
        }
        if ($software -match '^OpenSSH_')
        {
            return [pscustomobject]@{ OS = 'Unix'; Evidence = "server banner => $software" }
        }
    }
    if ($bannerText -match '(?i)Connection refused|Connection timed out|Operation timed out|Could not resolve hostname|No route to host|Network is unreachable')
    {
        throw "SSH 连接失败（目标 $Authority，端口 $Port，无法建立连接）。请先确认网络、端口、用户名与主机密钥；未对远端文件做任何修改。"
    }
    Write-Verbose '服务器标识未识别目标系统，改用只读登录探测（可能需要输入远端密码）。'
    $commonArgs = @('-o', 'ConnectTimeout=10', '-p', "$Port")
    $output = @(& ssh @commonArgs $Authority 'echo CXXU_PROBE $HOME %OS% $PSHOME')
    $exitCode = $LASTEXITCODE
    if ($exitCode -eq 255)
    {
        throw "SSH 连接或认证失败（目标 $Authority，端口 $Port，ssh 退出码 255）。请先确认网络、端口、用户名与主机密钥；未对远端文件做任何修改。"
    }
    if ($exitCode -ne 0)
    {
        return [pscustomobject]@{ OS = $null; Evidence = '' }
    }
    $text = (($output | ForEach-Object { "$_" }) -join ' ').Trim()
    $marker = 'CXXU_PROBE'
    $markerIndex = $text.IndexOf($marker)
    if ($markerIndex -lt 0)
    {
        return [pscustomobject]@{ OS = $null; Evidence = '' }
    }
    $payload = $text.Substring($markerIndex + $marker.Length).Trim()
    $detectedOS = $null
    if ($payload -match 'Windows_NT' -or $payload -match '\$HOME' -or $payload -match '\$PSHOME')
    {
        $detectedOS = 'Windows'
    }
    elseif ($payload -match '%OS%')
    {
        $osIndex = $payload.IndexOf('%OS%')
        $suffix = $payload.Substring($osIndex + 4).Trim()
        if ($suffix -match '^[A-Za-z]:[\\/]')
        {
            $detectedOS = 'Windows'
        }
        else
        {
            $detectedOS = 'Unix'
        }
    }
    if ($null -eq $detectedOS)
    {
        return [pscustomobject]@{ OS = $null; Evidence = '' }
    }
    $evidenceText = $payload
    if ($evidenceText.Length -gt 160)
    {
        $evidenceText = $evidenceText.Substring(0, 160) + '...'
    }
    return [pscustomobject]@{ OS = $detectedOS; Evidence = "probe => $evidenceText" }
}

function Get-SSHUnixKeyInstallScript
{
    param([Parameter(Mandatory = $true)][string]$PublicKeyLine)
    $escapedKey = $PublicKeyLine.Replace("'", "'\''")
    $script = @'
set -eu
umask 077
key='__CXXU_SSH_PUBKEY__'
ssh_dir="$HOME/.ssh"
auth="$ssh_dir/authorized_keys"
created_dir=0
if [ ! -d "$ssh_dir" ]; then
    mkdir -p "$ssh_dir" || { printf '%s\n' 'ERROR:MKDIR_FAILED' >&2; exit 1; }
    created_dir=1
fi
chmod 700 "$ssh_dir" || { printf '%s\n' 'ERROR:CHMOD_DIR_FAILED' >&2; exit 1; }
if [ -f "$auth" ] && grep -qxF "$key" "$auth"; then
    chmod 600 "$auth" || { printf '%s\n' 'ERROR:CHMOD_FILE_FAILED' >&2; exit 1; }
    printf '%s\n' 'OK:ALREADY_PRESENT:Unix'
    exit 0
fi
backup=''
if [ -f "$auth" ]; then
    backup="$ssh_dir/.authorized_keys.bak.$$"
    cp -p "$auth" "$backup" || { rm -f "$backup" 2>/dev/null || true; printf '%s\n' 'ERROR:BACKUP_FAILED' >&2; exit 1; }
fi
rollback() {
    if [ -n "$backup" ]; then
        if cp -p "$backup" "$auth" 2>/dev/null; then
            rm -f "$backup" 2>/dev/null || true
        fi
    else
        rm -f "$auth" 2>/dev/null || true
        if [ "$created_dir" -eq 1 ]; then
            rmdir "$ssh_dir" 2>/dev/null || true
        fi
    fi
}
if [ -f "$auth" ] && [ -s "$auth" ]; then
    last_byte_newline=$(tail -c 1 "$auth" | wc -l | tr -d ' ')
    if [ "$last_byte_newline" -eq 0 ]; then
        printf '\n' >> "$auth" || { rollback; printf '%s\n' 'ERROR:APPEND_FAILED' >&2; exit 1; }
    fi
fi
printf '%s\n' "$key" >> "$auth" || { rollback; printf '%s\n' 'ERROR:APPEND_FAILED' >&2; exit 1; }
chmod 600 "$auth" || { rollback; printf '%s\n' 'ERROR:CHMOD_FILE_FAILED' >&2; exit 1; }
if ! grep -qxF "$key" "$auth"; then
    rollback
    printf '%s\n' 'ERROR:VERIFY_FAILED' >&2
    exit 1
fi
if [ -n "$backup" ]; then
    rm -f "$backup" 2>/dev/null || true
fi
printf '%s\n' 'OK:ADDED:Unix'
'@
    return $script.Replace('__CXXU_SSH_PUBKEY__', $escapedKey)
}

function Get-SSHWindowsKeyInstallScript
{
    param([Parameter(Mandatory = $true)][string]$PublicKeyLine)
    $keyB64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($PublicKeyLine))
    $script = @'
$ProgressPreference = 'SilentlyContinue'
$ErrorActionPreference = 'Stop'
 function Set-CxxuAdminAcl {
    param([string]$Path)
    $ownerSid = ''
    try { $ownerSid = (Get-Acl -LiteralPath $Path).GetOwner([Security.Principal.SecurityIdentifier]).Value } catch { $ownerSid = '' }
    if ($ownerSid -ne 'S-1-5-18' -and $ownerSid -ne 'S-1-5-32-544') {
        & takeown.exe /F $Path /A | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "TAKEOWN_FAILED:$LASTEXITCODE" }
    }
    & icacls.exe $Path /inheritance:r /grant '*S-1-5-18:(F)' '*S-1-5-32-544:(F)' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "ICACLS_FAILED:$LASTEXITCODE" }
}
 function Decode-KeyFileBytes {
    param([byte[]]$Bytes)
    if ($null -eq $Bytes -or $Bytes.Length -eq 0) {
        return [pscustomobject]@{ Text = ''; NeedsRewrite = $false }
    }
    $utf8Text = [Text.Encoding]::UTF8.GetString($Bytes)
    $hasUtf16Bom = ($Bytes.Length -ge 2 -and $Bytes[0] -eq 0xFF -and $Bytes[1] -eq 0xFE)
    if ($hasUtf16Bom -or $utf8Text.IndexOf([char]0) -ge 0) {
        $decodedText = [Text.Encoding]::Unicode.GetString($Bytes).TrimStart([char]0xFEFF)
        return [pscustomobject]@{ Text = $decodedText; NeedsRewrite = $true }
    }
    if ($utf8Text.Length -gt 0 -and $utf8Text[0] -eq [char]0xFEFF) {
        return [pscustomobject]@{ Text = $utf8Text.Substring(1); NeedsRewrite = $true }
    }
    return [pscustomobject]@{ Text = $utf8Text; NeedsRewrite = $false }
}
 function Test-CxxuPatternList {
    param([string[]]$Candidates, [string]$PatternList)
    $foundPositive = $false
    foreach ($rawPattern in ($PatternList -split ',')) {
        $pattern = $rawPattern.Trim()
        if ($pattern.Length -eq 0) { continue }
        $negate = $false
        if ($pattern.StartsWith('!')) { $negate = $true; $pattern = $pattern.Substring(1) }
        $hit = $false
        foreach ($candidate in $Candidates) {
            if ($candidate -and ($candidate -like $pattern)) { $hit = $true; break }
        }
        if ($negate) {
            if ($hit) { return $false }
        } elseif ($hit) {
            $foundPositive = $true
        }
    }
    return $foundPositive
}
 function Split-CxxuConfigTokens {
    param([string]$Text)
    $tokens = @()
    $current = New-Object System.Text.StringBuilder
    $quote = [char]0
    $index = 0
    while ($index -lt $Text.Length) {
        $ch = $Text[$index]
        if ($quote -ne [char]0) {
            if ($ch -eq $quote) { $quote = [char]0 }
            else { [void]$current.Append($ch) }
        } elseif ($ch -eq '"' -or $ch -eq "'") {
            $quote = $ch
        } elseif ([char]::IsWhiteSpace($ch)) {
            if ($current.Length -gt 0) {
                $tokens += $current.ToString()
                [void]$current.Clear()
            }
        } else {
            [void]$current.Append($ch)
        }
        $index++
    }
    if ($current.Length -gt 0) { $tokens += $current.ToString() }
    return $tokens
}
 function Read-CxxuConfigLines {
    param([string]$Path, [System.Collections.ArrayList]$Lines, [int]$Depth, [System.Collections.ArrayList]$Visited)
    if ($Depth -gt 8 -or -not (Test-Path -LiteralPath $Path)) { return }
    $resolvedPath = [IO.Path]::GetFullPath($Path)
    if ($Visited -contains $resolvedPath) { return }
    [void]$Visited.Add($resolvedPath)
    foreach ($rawLine in [IO.File]::ReadAllLines($resolvedPath, [Text.Encoding]::UTF8)) {
        $trimmedLine = ([string]$rawLine).Trim()
        if ($trimmedLine.Length -eq 0 -or $trimmedLine.StartsWith('#')) {
            [void]$Lines.Add($rawLine)
            continue
        }
        $cleanLine = [regex]::Replace($trimmedLine, '\s+#.*$', '').Trim()
        if ($cleanLine -match '^Include\s+(.+)$') {
            $includeTokens = @(Split-CxxuConfigTokens -Text $matches[1])
            foreach ($pattern in $includeTokens) {
                $includePattern = [string]$pattern
                if (-not [IO.Path]::IsPathRooted($includePattern)) {
                    $includePattern = Join-Path (Split-Path -Parent $resolvedPath) $includePattern
                }
                foreach ($includeFile in @(Get-ChildItem -Path $includePattern -File -ErrorAction SilentlyContinue | Sort-Object Name)) {
                    Read-CxxuConfigLines -Path $includeFile.FullName -Lines $Lines -Depth ($Depth + 1) -Visited $Visited
                }
            }
            continue
        }
        [void]$Lines.Add($rawLine)
    }
}
$key = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('__CXXU_KEY_B64__')).Trim()
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$isAdmin = $false
try {
    foreach ($group in $identity.Groups) {
        if ($null -ne $group -and $group.Value -eq 'S-1-5-32-544') { $isAdmin = $true; break }
    }
} catch { $isAdmin = $false }
$userName = [Environment]::UserName
$userProfile = $env:USERPROFILE
if ([string]::IsNullOrWhiteSpace($userProfile)) { $userProfile = [Environment]::GetFolderPath('UserProfile') }
$programData = $env:ProgramData
if ([string]::IsNullOrWhiteSpace($programData)) { $programData = [Environment]::GetFolderPath('CommonApplicationData') }
$groupNames = New-Object System.Collections.ArrayList
if ($isAdmin) {
    [void]$groupNames.Add('Administrators')
    [void]$groupNames.Add('BUILTIN\Administrators')
}
try {
    foreach ($group in $identity.Groups) {
        try {
            $accountName = $group.Translate([Security.Principal.NTAccount]).Value
            [void]$groupNames.Add($accountName)
            $shortName = $accountName.Split('\')[-1]
            if ($shortName -and $groupNames -notcontains $shortName) { [void]$groupNames.Add($shortName) }
        } catch { }
    }
} catch { }
$configPath = Join-Path (Join-Path $programData 'ssh') 'sshd_config'
$configLines = New-Object System.Collections.ArrayList
$visitedConfigPaths = New-Object System.Collections.ArrayList
if (Test-Path -LiteralPath $configPath) {
    Read-CxxuConfigLines -Path $configPath -Lines $configLines -Depth 0 -Visited $visitedConfigPaths
}
$globalAuthorizedKeysFile = $null
$matchAuthorizedKeysFile = $null
$matchFound = $false
$inMatch = $false
$activeMatch = $true
foreach ($rawLine in $configLines) {
    $line = ([string]$rawLine).Trim()
    if ($line.Length -eq 0 -or $line.StartsWith('#')) { continue }
    $line = [regex]::Replace($line, '\s+#.*$', '').Trim()
    if ($line.Length -eq 0) { continue }
    if ($line -match '^Match\s+(.+)$') {
        $inMatch = $true
        $activeMatch = $true
        $tokens = @(Split-CxxuConfigTokens -Text $matches[1])
        $tokenIndex = 0
        while ($tokenIndex -lt $tokens.Count) {
            $criterion = [string]$tokens[$tokenIndex]
            if ($criterion -ieq 'All') { $tokenIndex++; continue }
            if ($tokenIndex + 1 -ge $tokens.Count) { $activeMatch = $false; break }
            $criterionValue = [string]$tokens[$tokenIndex + 1]
            if ($criterion -ieq 'Group') {
                if (-not (Test-CxxuPatternList -Candidates ([string[]]$groupNames.ToArray()) -PatternList $criterionValue)) {
                    $activeMatch = $false
                    break
                }
            } elseif ($criterion -ieq 'User') {
                $userCandidates = @($userName, "$env:USERDOMAIN\$userName")
                if (-not (Test-CxxuPatternList -Candidates $userCandidates -PatternList $criterionValue)) {
                    $activeMatch = $false
                    break
                }
            } else {
                $activeMatch = $false
                break
            }
            $tokenIndex += 2
        }
        continue
    }
    if ($line -match '^AuthorizedKeysFile(?:\s*=\s*|\s+)(.+)$') {
        $valueTokens = @(Split-CxxuConfigTokens -Text $matches[1])
        if ($valueTokens.Count -eq 0) { continue }
        if (-not $inMatch) {
            if ($null -eq $globalAuthorizedKeysFile) { $globalAuthorizedKeysFile = [string[]]$valueTokens }
        } elseif ($activeMatch -and -not $matchFound) {
            $matchAuthorizedKeysFile = [string[]]$valueTokens
            $matchFound = $true
        }
    }
}
$effectiveValue = $globalAuthorizedKeysFile
if ($matchFound -and $null -ne $matchAuthorizedKeysFile -and $matchAuthorizedKeysFile.Count -gt 0) { $effectiveValue = $matchAuthorizedKeysFile }
if ($null -eq $effectiveValue -or $effectiveValue.Count -eq 0) { $effectiveValue = @('.ssh/authorized_keys') }
$rawAuthPath = [string]$effectiveValue[0]
if ($rawAuthPath -ieq 'none') {
    [Console]::Error.WriteLine('ERROR:AUTHORIZED_KEYS_DISABLED')
    exit 1
}
$tokenSentinel = [string][char]1
$expandedPath = $rawAuthPath.Replace('%%', $tokenSentinel)
$expandedPath = [regex]::Replace($expandedPath, '(?i)%h', $userProfile.Replace('$', '$$'))
$expandedPath = [regex]::Replace($expandedPath, '(?i)%u', $userName.Replace('$', '$$'))
$expandedPath = [regex]::Replace($expandedPath, '(?i)__PROGRAMDATA__', $programData.Replace('$', '$$'))
$expandedPath = $expandedPath.Replace($tokenSentinel, '%').Replace('/', '\')
if (-not [IO.Path]::IsPathRooted($expandedPath)) { $expandedPath = Join-Path $userProfile $expandedPath }
$authFile = [IO.Path]::GetFullPath($expandedPath)
$sshDir = Split-Path -Parent $authFile
$adminAuthFile = [IO.Path]::GetFullPath((Join-Path (Join-Path $programData 'ssh') 'administrators_authorized_keys'))
$userAuthFile = [IO.Path]::GetFullPath((Join-Path (Join-Path $userProfile '.ssh') 'authorized_keys'))
if ($authFile -ieq $adminAuthFile) {
    $scope = 'Admin'
} elseif ($authFile -ieq $userAuthFile) {
    $scope = 'User'
} else {
    $scope = 'Custom'
}
$needsAdminAcl = ($scope -eq 'Admin')
$createdDir = $false
$createdParents = @()
$probeDir = $sshDir
while ($probeDir -and -not (Test-Path -LiteralPath $probeDir)) {
    $createdParents = @($probeDir) + $createdParents
    $probeDir = Split-Path -Parent $probeDir
}
if (-not (Test-Path -LiteralPath $sshDir)) {
    New-Item -ItemType Directory -Path $sshDir -Force | Out-Null
    $createdDir = $true
}
$utf8 = New-Object System.Text.UTF8Encoding -ArgumentList $false
$existed = Test-Path -LiteralPath $authFile
$originalBytes = $null
$originalAcl = $null
$existingText = ''
$alreadyPresent = $false
$needsRewrite = $false
if ($existed) {
    $originalBytes = [IO.File]::ReadAllBytes($authFile)
    if ($needsAdminAcl) {
        try { $originalAcl = Get-Acl -LiteralPath $authFile } catch { $originalAcl = $null }
    }
    $decoded = Decode-KeyFileBytes -Bytes $originalBytes
    $existingText = $decoded.Text
    $needsRewrite = [bool]$decoded.NeedsRewrite
    $lines = $existingText -split "`r?`n"
    if ($lines -ccontains $key) { $alreadyPresent = $true }
}
if ($alreadyPresent -and -not $needsRewrite) {
    if ($needsAdminAcl) {
        try { Set-CxxuAdminAcl -Path $authFile } catch {
            if ($null -ne $originalAcl) { try { Set-Acl -LiteralPath $authFile -AclObject $originalAcl } catch { } }
            [Console]::Error.WriteLine('ERROR:ACL_FAILED')
            exit 1
        }
    }
    Write-Output ("OK:ALREADY_PRESENT:{0}" -f $scope)
    Write-Output ("PATH:{0}" -f [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($authFile)))
    exit 0
}
$nl = "`n"
if ($existingText.Contains("`r`n")) { $nl = "`r`n" }
$hasTrailingNewline = $false
if ($existingText.Length -gt 0 -and ($existingText.EndsWith("`n") -or $existingText.EndsWith("`r"))) { $hasTrailingNewline = $true }
$newText = $existingText
if ($newText.Length -gt 0 -and -not $hasTrailingNewline) { $newText += $nl }
if (-not $alreadyPresent) { $newText += $key + $nl }
$modified = $false
try {
    $modified = $true
    [IO.File]::WriteAllBytes($authFile, $utf8.GetBytes($newText))
    if ($needsAdminAcl) { Set-CxxuAdminAcl -Path $authFile }
    $verifyText = [Text.Encoding]::UTF8.GetString([IO.File]::ReadAllBytes($authFile))
    $foundCount = 0
    foreach ($line in ($verifyText -split "`r?`n")) { if ($line -ceq $key) { $foundCount++ } }
    if ($foundCount -lt 1) { throw 'VERIFY_FAILED' }
    if ($alreadyPresent) {
        Write-Output ("OK:ALREADY_PRESENT:{0}" -f $scope)
    } else {
        Write-Output ("OK:ADDED:{0}" -f $scope)
    }
    Write-Output ("PATH:{0}" -f [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($authFile)))
    exit 0
} catch {
    try {
        if ($existed) {
            if ($modified) {
                [IO.File]::WriteAllBytes($authFile, $originalBytes)
                if ($needsAdminAcl -and $null -ne $originalAcl) { Set-Acl -LiteralPath $authFile -AclObject $originalAcl }
            }
        } else {
            if (Test-Path -LiteralPath $authFile) { Remove-Item -LiteralPath $authFile -Force }
            if ($createdDir) {
                foreach ($createdDirPath in @($createdParents | Sort-Object { $_.Length } -Descending)) {
                    if (Test-Path -LiteralPath $createdDirPath) {
                        $left = @(Get-ChildItem -LiteralPath $createdDirPath -Force)
                        if ($left.Count -eq 0) { Remove-Item -LiteralPath $createdDirPath -Force }
                    }
                }
            }
        }
    } catch { }
    [Console]::Error.WriteLine('ERROR:WRITE_FAILED')
    exit 1
}
'@
    return $script.Replace('__CXXU_KEY_B64__', $keyB64)
}

function Get-SSHWindowsKeyInstallCommand
{
    param([Parameter(Mandatory = $true)][string]$PublicKeyLine)
    $script = Get-SSHWindowsKeyInstallScript -PublicKeyLine $PublicKeyLine
    $scriptBytes = [Text.Encoding]::UTF8.GetBytes($script)
    $memory = New-Object System.IO.MemoryStream
    $gzip = New-Object System.IO.Compression.GZipStream -ArgumentList $memory, ([System.IO.Compression.CompressionMode]::Compress)
    $gzip.Write($scriptBytes, 0, $scriptBytes.Length)
    $gzip.Close()
    $payload = [Convert]::ToBase64String($memory.ToArray())
    $memory.Dispose()
    $bootstrapTemplate = @'
$ProgressPreference = 'SilentlyContinue'
$ErrorActionPreference = 'Stop'
$raw = [Convert]::FromBase64String('__CXXU_WIN_PAYLOAD__')
$inputStream = New-Object System.IO.MemoryStream
$inputStream.Write($raw, 0, $raw.Length)
$inputStream.Position = 0
$gzip = New-Object System.IO.Compression.GZipStream -ArgumentList $inputStream, ([System.IO.Compression.CompressionMode]::Decompress)
$reader = New-Object System.IO.StreamReader -ArgumentList $gzip, ([Text.Encoding]::UTF8)
$scriptText = $reader.ReadToEnd()
$reader.Dispose()
$gzip.Dispose()
$inputStream.Dispose()
$scriptBlock = [ScriptBlock]::Create($scriptText)
& $scriptBlock
'@
    $bootstrap = $bootstrapTemplate.Replace('__CXXU_WIN_PAYLOAD__', $payload)
    $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($bootstrap))
    return "powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand $encoded"
}

function Add-SSHkeyOnHost
{
    <#
    .SYNOPSIS
    将当前用户的 SSH 公钥追加到指定主机的 authorized_keys 文件中。

    .DESCRIPTION
    函数先确认本地存在指定类型的 SSH 密钥；密钥不存在时按 -Force 决定非交互生成或进入 ssh-keygen 交互流程。随后通过只读探测确认目标主机是 Unix/Linux 还是 Windows，再以幂等方式把公钥追加到远端授权文件，并在远端完成写入后回读校验。
    目标为 Unix/Linux 时写入 ~/.ssh/authorized_keys，并将 ~/.ssh 权限设为 700、authorized_keys 权限设为 600；目标为 Windows 时读取 %ProgramData%\ssh\sshd_config 及其 Include 子配置中的 AuthorizedKeysFile 与各 Match 块（支持 Group、User 与 All 条件，可带引号），展开 %% 、%h、%u、__PROGRAMDATA__ 与相对用户目录路径后写入实际授权文件，多个 AuthorizedKeysFile 取第一项；未配置 AuthorizedKeysFile 时按 OpenSSH 默认使用 .ssh/authorized_keys，配置为 none 时报错。授权文件为 administrators_authorized_keys 时规范化所有者并设置仅 SYSTEM 与 Administrators 可访问的 ACL。
    写入前会检查公钥是否已存在；已存在时不重复追加。写入前会备份原文件，追加、设置权限或回读校验任一步失败时恢复原备份（新建文件则删除），不保留本次新增的公钥行。
    探测结果与显式 -RemoteOSIsWindows 参数不一致时，以探测结果为准并给出警告。只读探测无法确认系统且已显式指定该参数时，先按显式参数执行；若该分支写入失败，远端已恢复后自动尝试另一分支一次。
    目标系统优先通过未认证的服务器版本标识判断；标识无法识别时才执行一次需要登录的只读探测。首次配置且远端尚未信任本地密钥时，通常只有写入连接会提示一次远端用户密码；若执行了登录探测，最多再提示一次密码。
    写入完成后会以 BatchMode 尝试一次公钥登录校验，结果字段为 KeyAuthVerified；校验失败时给出警告，提示检查 AuthorizedKeysFile、Match Group administrators、ACL 或本地私钥 ssh-agent 托管状态。

    .PARAMETER ComputerName
    目标主机名或 IP 地址。必填，不能包含空白字符或以 - 开头。

    .PARAMETER UserName
    远端 SSH 用户名，默认 root。

    .PARAMETER Type
    本地密钥类型，可用值为 dsa、ecdsa、ecdsa-sk、ed25519、ed25519-sk、rsa，默认 ed25519；对应本地文件为 ~/.ssh/id_<Type> 与 ~/.ssh/id_<Type>.pub。

    .PARAMETER Port
    远端 SSH 端口。未指定时通过 ssh -G 读取 SSH 配置（含 ~/.ssh/config）中的生效端口，没有匹配配置时为 22。

    .PARAMETER RemoteOSIsWindows
    目标系统提示开关，别名 Windows（保留历史拼写 Winodws）。用于探测无法确认时的回退选择；若探测结果与开关预期不一致，函数自动按探测结果执行并警告。

    .PARAMETER Force
    本地密钥不存在时，使用 ssh-keygen 非交互生成无口令密钥并跳过生成确认；未指定时进入 ssh-keygen 交互流程。

    .PARAMETER PrefixNextLine
    保留兼容参数。当前实现会自动检查并在缺少换行时先补换行，不再需要此开关；指定与否行为一致。

    .NOTES
    前置条件：本地已安装 OpenSSH 客户端（ssh 与 ssh-keygen 命令可用），远端运行 OpenSSH 服务端且允许公钥认证。Windows 目标按 %ProgramData%\ssh\sshd_config 及其 Include 子配置定位授权文件；若 Match 使用 Address、LocalPort 等本函数未求值的条件，或默认 shell 被改为 WSL，函数可能写入非 sshd 实际读取的文件，需按远端配置手动核对。
    返回值：成功时输出对象，包含 ComputerName、UserName、Port、OS、Scope（Unix、WindowsUser、WindowsAdministrator 或 WindowsCustom）、AuthorizedKeysPath（远端实际路径）、KeyType、Status（Added 或 AlreadyPresent）与 KeyAuthVerified（公钥登录校验是否通过）。
    失败表现：参数无效、缺少本地命令、SSH 连接或认证失败、无法探测系统、远端写入或校验失败时抛出错误；远端写入或校验失败时已由远端脚本恢复原文件。SSH 连接在写入完成后中断时无法确认远端最终状态，可重新执行（幂等）核对。

    .EXAMPLE
    PS> Add-SSHkeyOnHost -ComputerName 192.0.2.1 -UserName root
    自动探测目标系统并将默认 ed25519 公钥追加到远端授权文件。

    .EXAMPLE
    PS> Add-SSHkeyOnHost -ComputerName 192.0.2.10 -UserName Administrator -RemoteOSIsWindows -Port 22022
    使用 22022 端口写入目标主机的授权文件，并在探测无法确认时按 Windows 处理。

    .EXAMPLE
    PS> Add-SSHkeyOnHost -ComputerName server.example.com -UserName deploy -Force
    本地缺少密钥时非交互生成 ed25519 无口令密钥后再推送。

    .EXAMPLE
    PS> Add-SSHkeyOnHost -ComputerName 192.0.2.1 -UserName root -WhatIf
    仅显示将执行的操作，不生成密钥、不连接远端也不写入文件。
    #>
    [CmdletBinding(SupportsShouldProcess = $true)]
    param(
        [Parameter(Mandatory = $true, Position = 0)]
        [ValidateNotNullOrEmpty()]
        [string]$ComputerName,
        [ValidateNotNullOrEmpty()]
        [string]$UserName = 'root',
        [ValidateSet('dsa', 'ecdsa', 'ecdsa-sk', 'ed25519', 'ed25519-sk', 'rsa')]
        [string]$Type = 'ed25519',
        [ValidateRange(1, 65535)]
        [Nullable[int]]$Port = $null,
        [Alias('Winodws', 'Windows')]
        [switch]$RemoteOSIsWindows,
        [switch]$Force,
        [switch]$PrefixNextLine
    )
    if ($ComputerName -match '\s' -or $ComputerName.StartsWith('-'))
    {
        throw "ComputerName 无效：$ComputerName。请传入不含空白且不以 - 开头的主机名或 IP 地址。"
    }
    if ($UserName -match '\s' -or $UserName.StartsWith('-'))
    {
        throw "UserName 无效：$UserName。请传入不含空白且不以 - 开头的 SSH 用户名。"
    }
    if (-not (Get-Command ssh -ErrorAction SilentlyContinue))
    {
        throw '未找到 ssh 命令，请先安装 OpenSSH 客户端（Windows 可使用 scoop install openssh）。'
    }
    if (-not (Get-Command ssh-keygen -ErrorAction SilentlyContinue))
    {
        throw '未找到 ssh-keygen 命令，请先安装 OpenSSH 客户端（Windows 可使用 scoop install openssh）。'
    }
    $authority = "$UserName@$ComputerName"
    if ($PSBoundParameters.ContainsKey('Port'))
    {
        $portText = "$Port"
    }
    else
    {
        $portText = '按 SSH 配置决定'
    }
    if (-not $PSCmdlet.ShouldProcess($authority, "将 SSH 公钥（$Type）追加到远端 authorized_keys，端口 $portText"))
    {
        return
    }
    if ($PSBoundParameters.ContainsKey('Port'))
    {
        $effectivePort = [int]$Port
    }
    else
    {
        $effectivePort = Get-SSHConfiguredPort -Authority $authority
    }
    Write-Verbose "目标 $authority，端口 $effectivePort"
    $keyLine = Get-SSHPublicKeyLine -KeyType $Type -Force:$Force
    $hasOsHint = $PSBoundParameters.ContainsKey('RemoteOSIsWindows')
    $hintWindows = [bool]$RemoteOSIsWindows
    $detected = Get-SSHRemoteOperatingSystem -Authority $authority -Port $effectivePort
    $targetOS = $detected.OS
    $osSource = 'Probe'
    if (-not $targetOS)
    {
        if ($hasOsHint)
        {
            $osSource = 'ExplicitFallback'
            if ($hintWindows)
            {
                $targetOS = 'Windows'
            }
            else
            {
                $targetOS = 'Unix'
            }
            Write-Warning "无法通过只读探测确认目标系统，沿用显式参数 -RemoteOSIsWindows 的选择（$targetOS）。"
        }
        else
        {
            throw '无法通过只读探测确认目标系统。请确认 SSH 登录后的默认 shell 可用，或显式指定 -RemoteOSIsWindows 后重试；未对远端文件做任何修改。'
        }
    }
    elseif ($hasOsHint)
    {
        $detectedWindows = ($targetOS -eq 'Windows')
        if ($detectedWindows -ne $hintWindows)
        {
            if ($hintWindows)
            {
                $hintLabel = 'Windows'
            }
            else
            {
                $hintLabel = '非 Windows（Unix/Linux）'
            }
            if ($detectedWindows)
            {
                $detectedLabel = 'Windows'
            }
            else
            {
                $detectedLabel = 'Unix/Linux'
            }
            Write-Warning "显式参数预期目标为 $hintLabel，但探测结果（$($detected.Evidence)）为 $detectedLabel；已自动改用探测结果对应的分支。"
        }
    }
    Write-Verbose "目标系统判定：$targetOS（依据：$($detected.Evidence)，来源：$osSource）"
    $candidates = @($targetOS)
    if ($osSource -eq 'ExplicitFallback')
    {
        if ($targetOS -eq 'Windows')
        {
            $candidates += 'Unix'
        }
        else
        {
            $candidates += 'Windows'
        }
    }
    for ($index = 0; $index -lt $candidates.Count; $index++)
    {
        $candidate = $candidates[$index]
        if ($candidate -eq 'Windows')
        {
            $remoteCommand = Get-SSHWindowsKeyInstallCommand -PublicKeyLine $keyLine
        }
        else
        {
            $remoteCommand = Get-SSHUnixKeyInstallScript -PublicKeyLine $keyLine
        }
        Write-Verbose "正在连接 $authority（端口 $effectivePort）写入远端授权文件（$candidate 分支，尚未免密时可能提示一次密码）..."
        $writeArgs = @('-o', 'ConnectTimeout=10', '-p', "$effectivePort", $authority, $remoteCommand)
        $output = @(& ssh @writeArgs)
        $exitCode = $LASTEXITCODE
        $markers = @($output | ForEach-Object { "$_".Trim() } | Where-Object { $_ -match '^OK:(ADDED|ALREADY_PRESENT):(Unix|User|Admin|Custom)$' })
        if ($exitCode -eq 0 -and $markers.Count -gt 0)
        {
            $markerParts = $markers[$markers.Count - 1] -split ':'
            if ($markerParts[1] -eq 'ADDED')
            {
                $status = 'Added'
            }
            else
            {
                $status = 'AlreadyPresent'
            }
            $resolvedPath = $null
            $pathLines = @($output | ForEach-Object { "$_".Trim() } | Where-Object { $_ -match '^PATH:[A-Za-z0-9+/=]+$' })
            if ($pathLines.Count -gt 0)
            {
                try
                {
                    $encodedPath = $pathLines[$pathLines.Count - 1].Substring(5)
                    $resolvedPath = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($encodedPath))
                }
                catch
                {
                    $resolvedPath = $null
                }
            }
            if ($markerParts[2] -eq 'Unix')
            {
                $scope = 'Unix'
                $defaultPath = '~/.ssh/authorized_keys'
            }
            elseif ($markerParts[2] -eq 'Admin')
            {
                $scope = 'WindowsAdministrator'
                $defaultPath = '%ProgramData%\ssh\administrators_authorized_keys'
            }
            elseif ($markerParts[2] -eq 'User')
            {
                $scope = 'WindowsUser'
                $defaultPath = '%USERPROFILE%\.ssh\authorized_keys'
            }
            else
            {
                $scope = 'WindowsCustom'
                $defaultPath = ''
            }
            if ($resolvedPath)
            {
                $authorizedKeysPath = $resolvedPath
            }
            else
            {
                $authorizedKeysPath = $defaultPath
            }
            if ($osSource -eq 'ExplicitFallback' -and $index -gt 0)
            {
                Write-Warning "已按探测回退重试结果改用 $candidate 分支完成写入。"
            }
            $verifyArgs = @(
                '-o', 'BatchMode=yes',
                '-o', 'PreferredAuthentications=publickey',
                '-o', 'ConnectTimeout=10',
                '-p', "$effectivePort",
                $authority,
                'exit'
            )
            $null = & ssh @verifyArgs 2>$null
            $verifyExitCode = $LASTEXITCODE
            if ($verifyExitCode -eq 0)
            {
                $keyAuthVerified = $true
            }
            else
            {
                $keyAuthVerified = $false
                Write-Warning "公钥已写入远端（$scope），但密钥登录校验未通过（ssh 退出码 $verifyExitCode）。请检查远端 sshd 的 AuthorizedKeysFile 与 Match Group administrators 配置、授权文件 ACL，或确认本地私钥由 ssh-agent 托管。"
            }
            return [pscustomobject]@{
                ComputerName = $ComputerName
                UserName = $UserName
                Port = $effectivePort
                OS = $candidate
                Scope = $scope
                AuthorizedKeysPath = $authorizedKeysPath
                KeyType = $Type
                Status = $status
                KeyAuthVerified = $keyAuthVerified
            }
        }
        if ($exitCode -eq 255)
        {
            throw "SSH 连接或认证失败（目标 $authority，端口 $effectivePort，ssh 退出码 255）。远端写入未确认完成，请检查远端 authorized_keys 后重试（重复执行是幂等的）。"
        }
        $hasNext = ($index -lt ($candidates.Count - 1))
        if ($hasNext)
        {
            Write-Warning "按显式参数尝试 $candidate 分支写入失败（ssh 退出码 $exitCode），远端已回滚；自动回退重试另一分支（$($candidates[$index + 1])）。"
            continue
        }
        throw "远端写入或校验失败（$candidate 分支，ssh 退出码 $exitCode）。远端脚本会在失败时恢复原文件并清理临时文件；请根据上方 ssh 输出排查权限、目录或配置问题。"
    }
}

