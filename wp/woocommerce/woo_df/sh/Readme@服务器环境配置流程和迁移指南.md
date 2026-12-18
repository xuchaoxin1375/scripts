[toc]

## abstract

运行在linux上的脚本以及相关配置

相关命令行以ubuntu/debian系为例.

## 配置ssh免密登录

建议先配置一下通过密钥登录ssh,方面后续命令行操作.

[ssh免密登录配置@上传公钥到ssh server](https://blog.csdn.net/xuchaoxin1375/article/details/120733071?sharetype=blogdetail&sharerId=120733071&sharerefer=PC&sharesource=xuchaoxin1375&spm=1011.2480.3001.8118)

windows上,虽然没有自带ssh-copy-id工具,可以通过powershell+ssh调用服务器上的shell工具的方式实现

> 请确保已经事先生成密钥:`ssh-keygen -t ed25519 -C "your-email"`
>
> ```powershell
> ssh-keygen -t ed25519 -C "$env:COMPUTERNAME" # 或者用计算机名代替邮箱
> ```

或者使用powershell实现:

打开powershell,输入下面的代码片段:

```bash
function Add-SSHkeyOnHost
{
    <# 
    .SYNOPSIS
    将当前用户SSH公钥添加到指定主机的authorized_keys文件中
    .DESCRIPTION
    使用此函数添加不会覆盖掉原文件,可以在不同设备上使用此函数向同一个服务器添加公钥
    .NOTES
    为了避免之前不规范添加文件末尾可能缺少换行符,可以使用 -PrefixNextLine 参数在公钥周围添加换行符,
    保证防止和之前的添加的公钥粘连
    .EXAMPLE
    PS> Add-SSHkeyOnHost -ComputerName 192.168.1.1 -UserName root
    #>
    [CmdletBinding()]
    param(
        $ComputerName,
        $UserName = 'root',
        $Type = 'ed25519',
        $Port = 22,
        [Alias('Winodws')][switch]$RemoteOSIsWindows,
        # 尽可能跳过ssh-keygen的生成确认环节.
        [switch]$Force,
        [switch]$PrefixNextLine
    )
    $authority = "$UserName@$ComputerName" 
    $keypath = "~/.ssh/id_$Type"
    $pubkey = Get-Content "${keypath}.pub"
    # START (密钥检查,如有需要生成密钥)
    if(Test-Path $keypath)
    {
        Write-Verbose "已存在${type}密钥"
    }
    else
    {
        if($Force)
        {

            ssh-keygen -t $Type -C "$env:COMPUTERNAME" -N '' -f "$HOME\.ssh\id_$Type" -q
        }
        else
        {
            
            ssh-keygen -t $Type -C "$env:COMPUTERNAME " # 或者用计算机名代替邮箱
        }
    }
    # END
    $pubkey = "$pubkey`n"
    if ($PrefixNextLine)
    {
        $pubkey = "`n$pubkey"
    }
    Write-Verbose "本次将添加公开密钥内容[$pubkey]到服务器[$ComputerName]($authority),by port=$port"
    if ($RemoteOSIsWindows)
    {
        Write-Warning "确保被链接服务器是windows系统(并且不是链接到wsl中且存在powershell),否则推送语句失效!"
        # $cmd="ssh $authority powershell -Command mkdir -p ~/.ssh ; Write-Output '${pubkey}' >> ~/.ssh/authorized_keys -v -p $port"
        # Write-Host "cmd=[$cmd]"
        ssh $authority -v -p $port "powershell.exe -noprofile -Nologo -NonInteractive -Command `" mkdir -p ~/.ssh ; echo '${pubkey}' >> ~/.ssh/authorized_keys`"" 
    }
    else
    {
        
        Write-Warning "确保被链接服务器是windows之外的系统(linux等系统),否则推送语句失效!"
        # && 针对于linux系统(windows不适用),这里使用';'代替'&&'
        ssh $authority -v -p $port "mkdir -p ~/.ssh && echo '${pubkey}' >> ~/.ssh/authorized_keys" 
    }
    # 初次运行需要输入服务器ssh对应user用户的密码
}
```

然后执行:

```powershell
# 根据自己的服务器情况替换两个尖括号为真实值(非默认端口情况在,通过 -Port 指定.)
Add-SSHkeyOnHost -ComputerName <server> -UserName <username>
# 例如:  
# Add-SSHkeyOnHost -ComputerName $env:DF_SERVER5 -UserName root -Port 22022
```

通常上述操作配合默认的ssh配置已经足够了,如果不行,可能是其他sshd配置的问题.

### 重启ssh服务(按需)

根据需要如果发生了sshd配置修改,则要重启服务生效.如果没有就不需要重启服务

```bash
sudo systemctl restart ssh #sshd 
```





## 服务器上需要事先安装的东西👺

包括压缩包解压工具等,如果有就跳过.



### linux基础软件包

假设服务器为ubuntu,一键安装命令行

```bash
sudo apt install dnsutils iputils-ping zstd unzip git rsync tree  lz4 # 常用命令
sudo apt install p7zip-full p7zip-rar  -y #获取7z命令(完整安装)
sudo apt install parallel #并行执行命令的工具
```

#### 终端编辑器推荐

服务器管理经常需要在服务器上修改配置文件,用户可以选择使用宝塔编辑文件,但是不够快捷键,并且对于服务器配置文件,宝塔会做额外校验,通过才能保存编辑,这初衷是好的,但并不总是我们想要的.

这里推荐一个简单易用,且符合直觉(尤其适合习惯windows的鼠标和快捷键组合的用户使用).安装和更新和使用都十分简单.

可以当做记事本使用,也可以当做高级编辑器使用.

[sinelaw/fresh: Terminal based IDE & text editor: easy, powerful and fast](https://github.com/sinelaw/fresh)

> 如果使用了本文配套的代码仓库,可以在bash中使用`install_fresh`快捷安装.

### 宝塔基础环境

通常是LNMP,外带一个fail2ban(不是必须的,但是网站数量较多时基本得配上增强防御力)

Nginx可以先不装,后续安装openresty,提供更强大的功能.

### wordpress插件包上传/更新

每台新服务器配置之初就建议把所有常用插件上传到常用目录(比如/www);

避免后续站点部署引用插件时找不到对应的插件而部署不完整!

对于配置了服务器信息并且部署了powershell(`pwsh`)的用户可以执行:

```pwsh
Update-WpAllPluginPackagesOnServers
```

更新全部包到所有服务器上;

> 额外注意,如果要迁移服务器,如果要从备份服务器中拉取包,则需要注意包中的插件和functions.php需要全部移除并安装最新的版本;
>
> 因为插件中的代码可能发生更新,但要注意特殊站点不能应用某些插件,要使用白名单的方式安装某些插件.

## 代码下载和管理

通过git下载代码,对于使用定时自动解压的用户,个别文件需要创建服务器专属的自定义版本,避免代码更新导致的覆盖和丢失.

### git 获取或更新脚本代码(初次拉取代码)🎈

这里使用浅克隆提高速度并节约资源

> 如果之前git clone过旧版本,或者想要重新clone,移除掉现有目录 `/repos/scripts`
>

一键部署(单行部署)

> 更多信息可以参考本仓库首页中的中文介绍.

```bash
# 仅clone代码(不做额外操作)

## github
bash <(curl -SfL https://raw.githubusercontent.com/xuchaoxin1375/scripts/refs/heads/main/wp/woocommerce/woo_df/sh/update_repos.sh) -U # -F -R

## gitee(国内服务器可以考虑用gitee代替github,但是可能要登录.)
bash <(curl -SfL https://raw.giteeusercontent.com/xuchaoxin1375/scripts/raw/main/wp/woocommerce/woo_df/sh/update_repos.sh) -U # -F -R
```

> 其中 `-F`会覆盖 `nginx`的主配置文件(nginx.conf),酌情使用,如果不想覆盖,可以移除 `-F`
>
> 对于隐藏在反向代理服务器的后端服务器,通常要使用额外的`-R`选项部署.

如果仅更新脚本仓库,则可以

```bash
git fetch origin
git reset --hard origin/main
git pull
```

### 脚本保护|自定义脚本(注意!)

`/update_repos.sh`会处理`/www/sh/`和`/www/server/nginx/conf`这些关键目录,如果你修改了代码仓库中的脚本,那么修改会丢失.

> 总之,修改过的脚本都要额外创建文件实现当前服务器或自己的专属版本,不曾使用或没修改过的文件就不用管理保持默认.

典型的例子是

- 部署脚本`deploy_wp_full.sh`和`deploy_wp_schd.sh`
- 备份脚本`backup_sites/get_site_pkgs.sh`

不建议服务器管理员直接使用或原地修改`/www/sh/`目录下的这两个文件.(如果没用到上述脚本,就不用管它们)

正确的做法是分被创建属于当前服务器的专属版本(不同人员管理的服务器网站目录结构可能不同,需要自定义)

例如当前服务器记为`s1`,则可以分别取名`deploy_wp_full_s1.sh`,`deploy_wp_schd_s1.sh`,也可以加入管理员的名字缩写,参考模板修改或重写是和当前服务器的版本.

这样即便代码更新覆盖也不会导致自定义修改的版本丢失.

最后要注意定时任务`crontab`中使用的脚本要是服务器专属的(另见crontab配置一节)

```ini
# 不同服务器管理员要维护自己的网站结构修改自己的定时部署/解压脚本,文件名可能形如deploy_wp_schd_s1.sh
*/30 * * * * bash /www/sh/deploy_wp_schd.sh
```

## 提高命令行的易用性(shell交互体验)

参考[linux@提高shell命令行环境易用性@终端美化@国内网络环境友好一条龙美化(ohmyzsh)_oh my zsh 卸载-CSDN博客](https://blog.csdn.net/xuchaoxin1375/article/details/120999508?sharetype=blogdetail&sharerId=120999508&sharerefer=PC&sharesource=xuchaoxin1375&spm=1011.2480.3001.8118)

简单介绍:

- 请事先安装zsh,git等基本软件。可用同目录的 `install_shell_deps.sh` 自动检查并安装缺失依赖（Linux 走发行版包管理器，macOS 走 Homebrew）：

  ```bash
  bash <(curl -sSfL https://github.com/xuchaoxin1375/scripts/raw/main/wp/woocommerce/woo_df/sh/install_shell_deps.sh) -y
  ```

- 执行如下命令行

  ```bash
  # 安装zsh(二选一)
  ## 方案1:对于apt包管理器
  apt install zsh 
  ## 方案2:上述代码应用成功执行的情况下(配置了bash函数),可以执行: 
  install_zsh_bymake # 安装较新版本的zsh(编译安装,中间可能会有一些警告warning等,请耐性等待几分钟.如果失败,自行使用合适的包管理器安装)
  
  # zsh配置
  # 可能需要2个阶段.
  # 第一阶段安装oh-my-zsh(如果此前没有安装过omz,安装完omz后输入exit),第二阶段安装相关zsh插件并修改配置文件
  bash <(curl -sSfL https://github.com/xuchaoxin1375/scripts/raw/main/wp/woocommerce/woo_df/sh/deploy_omz.sh) -s github  # 国内(服务器)用户这里的链接github也可以换成gitee,可能需要登录gitee账号.
  
  ```
  
  部署(zsh系列插件,包括补全提示和prompt主题);

  Ubuntu 22 自带 zsh 5.8.1 时，启动可能出现 `zsh-syntax-highlighting: unhandled ZLE widget 'menu-search'` / `'recent-paths'`。同一套配置在 zsh ≥ 5.9 的机器上没有这条。新版 `deploy_omz.sh` 会在 `~/.zshrc` 写入 `# >>> zac zsyh widgets` 占位；细节见 [Readme@deploy_omz.md](Readme@deploy_omz.md)。若系统包是 5.8，也可改用 `install_zsh_bymake` 装 5.9+。

### shell配置文件环境预定义

写入一些便于使用的shell配置,比如常用别名和函数,以及预定义变量,有助于提高命令行交互效率;

> 具体要写入的配置通过一个脚本管理:`/www/sh/shellrc_addition.sh`
>
> 通过这个关口统筹管理外部shell配置,包括:常用shell函数定义`shell_utils.sh`,专门定义变量的 `shell_vars.sh`,专门定义别名的 `shell_alias.sh`,当然将来可能还有更多东西;

> 在`shellrc_addition.sh`中通过`source`命令导入配置,并且要安排好顺序;

一定要注意,这些shell脚本的换行符(`LF`)不要选择 `CRLF`,这容易导致解析错误 `\r...`

## 其他工具配置

### wordpress相关工具

wp-cli命令行工具 [WP-CLI | WP-CLI | WP-CLI](https://wp-cli.org/zh-cn/#安装)

一键安装wp-cli命令行

```bash
curl -O https://raw.githubusercontent.com/wp-cli/builds/gh-pages/phar/wp-cli.phar
php wp-cli.phar --info
chmod +x wp-cli.phar
sudo mv wp-cli.phar /usr/local/bin/wp
wp --info

```

### python脚本用到的依赖安装(可选)

这部分不是必须的,但是如果要使用python脚本,则建议配置相关环境.

方案有两类

#### 直接使用pip安装依赖

> 推荐使用虚拟环境优化python及其依赖包的安装和管理

```bash
#安装pip
apt install pip
```

```bash
# 执行此代码之前确保专用代码仓库已经克隆到设备上.
pip install -r $woo_df/requirements_linux.txt # --break-system-packages --ignore-installed
```

ubuntu24+版本对于python pip安装依赖包更加严格,可能无法直接通过`pip`安装(或者需要启用允许破坏系统完整性的强制性选项`--break-system-packages`),这和老版本系统以及windows系统大不相同.

#### 基于虚拟环境的方案(miniforge/conda/uv)

可以使用`venv`模块或者`miniforge`来创建python环境.

> 这类方案在运行python脚本前就需要选择/切换python环境.

以miniforge方案为例:

> [conda-forge/miniforge: 一个 conda-forge  --- conda-forge/miniforge: A conda-forge distribution.](https://github.com/conda-forge/miniforge#unix-like-platforms-macos-linux--wsl)

```bash
# 下载合适的安装程序(下载完脚本后安装方式有两类)
curl -L -O "https://github.com/conda-forge/miniforge/releases/latest/download/Miniforge3-$(uname)-$(uname -m).sh"

## 以下方案二选一
# 方案1:交互式安装(安装过程中基本都是输入yes,如果默认回车可能是no,这会跳过某些步骤,新手不建议跳过,例如注册shell激活,如果不小心跳过某个步骤,可以参考交互提示中给出的命令行,根据自己使用的shell修改,再执行即可)
bash Miniforge3-$(uname)-$(uname -m).sh
# yes "yes" | bash Miniforge3-$(uname)-$(uname -m).sh

# 方案2:非交互式安装(在非交互式安装中，conda 初始化命令默认不会运行。)
bash Miniforge3-$(uname)-$(uname -m).sh -b
# 非交互式安装,需要指定conda路径执行conda init
# 对于多shell用户(bash,zsh),如果交互安装提示配置写入到zshrc,那么bash用户也需要手动指定conda路径执行init
~/miniforge3/bin/conda init

# 初始化环境准备使用
conda init

# 重新加载shell会话
exec bash

## 创建conda环境(可以指定python版本,例如3.13)
yes |conda create -n main python=3.13
# 激活环境
conda activate main

```

推荐使用uv优化python包的安装体验

```shell
# 在上述环境激活的情况下(国外服务器网络环境较好,无需要配置国内镜像加速)
yes y | conda install uv # 或者 pip install uv 
# 通过uv pip install <package_name> 安装python包,或者uv pip install -r requirements.txt从依赖文件中恢复环境
uv pip install pandas
# 使用uv恢复依赖环境速度即可,配合好的网络条件,相比于直接使用pip有极大优势
uv pip install -r  $woo_df/requirements_linux.txt


```

#### 检查PYTHONPATH环境变量

> 除了安装requirements配置中的依赖,还有本文配套的专用python包(未发布在pypi),供图片压缩脚本引用.
>
> 查看`PYTHONPATH`变量取值,是否包含了代码仓库中的python包目录:

```bash
echo $PYTHONPATH | tr ':' '\n'
# 参考取值
.../repos/scripts/wp/woocommerce/woo_df
.../repos/scripts/wp/woocommerce/woo_df/pys/bt_api
.../repos/scripts/wp/woocommerce/woo_df/pys/cf_api
.../repos/scripts/wp/woocommerce/woo_df/pys/spaceship_api
```

例如运行`python $pys/image_compressor.py -h`获取图片压缩脚本的使用帮助

```python
# ✔ (main) [Ubuntu 24.04][bash 5.2.21]root@s9 in ~/repos/scripts/wp/woocommerce/woo_df on git:main [10:46:15]
$ python $pys/image_compressor.py -h
usage: image_compressor.py [-h] [-i INPUT] [-I INPUT_DIRLIST_FILE] [-o OUTPUT] [-A] [-f {webp,jpg,png}] ...
图片压缩与转换工具(制定输入的方式有两个参数,-I优先级高,-i允许制定当文件或者目录)
...
```



### 批量添加站点基础准备

#### api key

- 面板设置中启用api(bt_key),设置合适的ip白名单,(填写服务器配置`server_config.json`的时候只要填写到端口为止,端口后的串不要写入)
- 及时申请好cloudflare账号,并且获取全局key

## 服务器相关组件安装和配置(宝塔)🎈



### fail2ban

这个是可选的组件;

- fail2ban自动防御(需要手动安装),并且补全符号链接

  ```bash
  ln -s /www/server/panel/pyenv/bin/fail2ban-regex /usr/bin/fail2ban-regex -v
  ln -s /www/server/panel/pyenv/bin/fail2ban-testcases /usr/bin/fail2ban-testcases -v
  ```



### mysql



#### 初次登录或修改mysql密码

对于宝塔用户,简单方案就是登录宝塔,数据库设置中获取密码或者修改密码

> 如果已经登录mysql(root),也可以通过sql语句修改mysql root的密码
>
> - 如果要改其他用户的密码,把sql语句中的root替换为其他用户即可.
> - 如果是非localhost,则修改对应的登录限制字段,例如`%`

mysql8+:

```sql
-- 登录mysql root用户,并且修改为新密码(网站链接数据库的凭据届时将使用此新密码,此mysql root用户"不"开放远程登录!)
-- 注意:mysql8+使用caching_sha2_password
ALTER USER 'root'@'localhost' IDENTIFIED WITH caching_sha2_password BY 'your_new_password';
```

mysql5+:

```sql
ALTER USER 'root'@'localhost' IDENTIFIED BY 'new_password';
```



#### mysql免密登录配置

通过配置`.my.cnf`文件,写入登录信息

> 宝塔用户如果发现mysql无法直接登录数据库(即便当前系统用户是root),
>
> 例如遇到报错:/run/mysqld/mysqld.sock时启用`socket`配置行.

```ini
[client]
user = your_username
password = your_password
host = localhost
port=3306
# 按需启用(宝塔用户通常设置此行):
socket=/tmp/mysql.sock

[mysqld]
#关闭二进制日志保护
skip-log-bin
```

也可以通过重定向写入文件,例如

```bash
#! /usr/bin/env bash
# shell片段一键配置免密登录(注意检查user和password修改为真实值)
echo "[client]
user = your_username
password = "your_password"
host = localhost
# 按需启用(宝塔用户通常设置此行):
socket=/tmp/mysql.sock
port=3306" >> ~/.my.cnf

[mysqld]
#关闭二进制日志保护
skip-log-bin
# end
```

验证:
直接在终端输入mysql,看是否可以登录到mysql shell.

如果 `.my.cnf` 配置正确但连接报 `ERROR 2002 ... socket`，先检查服务端 socket 是否存在及实例状态，见下文“mysqld socket 丢失与重复启动防护”小节。

#### 关闭二进制备份功能

**关闭二进制日志文件备份功能**,节约空间和资源消耗,防止网站数量增多而导致数据库资源耗尽

> 如果忘记关闭,使用命令删除
>

```bash
rm /www/server/data/mysql-bin.* -fv
```

编辑 MySQL 配置文件（如 `my.cnf` 或 `my.ini`），在 `[mysqld]` 段落下添加或修改：

```ini
skip-log-bin
```



#### mysql性能调整(方案选择)

调整 MySQL 内存参数时，应先按实际站点规模、数据库体积、PHP-FPM 并发上限和物理内存核算内存预算，再决定参数值。宝塔预设的“128G~256G”等高内存方案会同时放大 `innodb_buffer_pool_size`、`tmp_table_size`、`max_heap_table_size` 和连接缓冲区，直接套用可能导致内存占用失控，并在高峰期触发系统 OOM killer 终止 `mysqld`。

核算内存预算时重点关注以下参数：

- `innodb_buffer_pool_size`：InnoDB 缓冲池，属于有上限的主要内存占用，应在物理内存允许范围内覆盖热点数据。2026-12-18 核查的生产实例运行约 1,218 个 WordPress 站点数据库、约 92,920 张表、约 333 GiB InnoDB 数据与索引，物理内存 503 GiB，缓冲池设置为 `128G`，约占物理内存的四分之一，为 PHP-FPM、临时表、系统缓存和故障余量保留充足空间。
- `tmp_table_size` 与 `max_heap_table_size`：单个查询的内存临时表上限，需按并发查询数相乘估算最坏占用。该实例 PHP-FPM 的 `pm.max_children = 200`，两者设置为 `128M` 时，200 个并发查询同时生成最大内存临时表的理论上限约为 25.6 GiB；原来的 `8192M` 设置理论上限超过 1.6 TiB，存在明显超配风险。
- `join_buffer_size`、`sort_buffer_size`、`read_buffer_size`、`read_rnd_buffer_size`：按连接分配的缓冲区；一个复杂查询可能分配多次，数百个连接同时执行复杂查询时会按连接数累积。当前基线分别为 `1M`、`2M`、`1M`、`1M`，避免沿用宝塔方案中的 `8M` 级别参数随连接数放大。
- `max_connections`：应覆盖 PHP-FPM 总 `pm.max_children`、定时任务、备份和管理连接的峰值，并保留余量。该值不是越大越好，需要与每连接内存预算一起评估。该实例 PHP-FPM 最大子进程数为 200，`max_connections = 500` 可提供约 2.5 倍余量；如果后续提高 PHP-FPM 子进程上限，应同步调高该值并重新核算内存。
- `key_buffer_size`：仅用于 MyISAM 索引缓存。站点数据库几乎全部为 InnoDB 时，不应保留数 GiB 的空闲缓存；该实例 MyISAM 数据不足 1 MiB，设置为 `128M`。
- `table_definition_cache`、`table_open_cache`、`open_files_limit`：面向多站点、多数据表场景。表定义缓存应覆盖活跃站点的表定义，避免在大量表之间频繁淘汰；该实例约 9.3 万张表，设置为 `table_definition_cache = 16384`，`table_open_cache = 16384`，`open_files_limit = 65535`。`table_definition_cache` 不占用文件描述符，增加它的内存开销远小于扩大表打开缓存。
- `max_allowed_packet`：控制单个网络包上限，常规 WordPress 站点与数据库导出设置为 `256M` 即可；原 `100G` 超过 MySQL 5.7 的实际上限，会被钳制到 `1G`，属于无效配置。

2026-12-18 生产实例基线参数（已写入 `/etc/my.cnf` 并在运行实例生效；修改前应先备份原配置文件）：

| 参数 | 调整前 | 当前基线 | 说明 |
| --- | --- | --- | --- |
| `innodb_buffer_pool_size` | `64G` | `128G` | 503 GiB 内存下覆盖更多热点数据 |
| `innodb_buffer_pool_instances` | `8` | `8` | 与 `128G` 搭配时每个实例约 16 GiB |
| `tmp_table_size` | `8192M` | `128M` | 限制单查询内存临时表上限 |
| `max_heap_table_size` | `8192M` | `128M` | 与 `tmp_table_size` 保持一致 |
| `max_connections` | `4000` | `500` | 匹配 PHP-FPM 最大子进程数 200 并保留余量 |
| `join_buffer_size` | `8192K` | `1M` | 降低多连接场景的内存放大 |
| `sort_buffer_size` | `8192K` | `2M` | 降低多连接场景的内存放大 |
| `read_buffer_size` | `8192K` | `1M` | 降低多连接场景的内存放大 |
| `read_rnd_buffer_size` | `8192K` | `1M` | 降低多连接场景的内存放大 |
| `thread_cache_size` | `2048` | `256` | 缓存线程数不超过最大连接数 |
| `max_allowed_packet` | `100G`（实际被钳制为 `1G`） | `256M` | 满足常规站点与导出需求 |
| `key_buffer_size` | `4096M` | `128M` | MyISAM 数据极少 |
| `table_definition_cache` | `400` | `16384` | 覆盖活跃站点的表定义 |
| `table_open_cache` | `16384` | `16384` | 满足 PHP-FPM 并发请求打开常用表 |
| `pid-file`、`log-error` | 未显式固定 | 固定到数据目录下路径 | 防止主机名变化导致启动脚本识别不到运行实例 |

调整参数前先备份 `/etc/my.cnf`。支持动态调整的参数可通过 `SET GLOBAL` 立即生效，再同步写入配置文件；不能动态调整的参数需安排维护窗口重启。MySQL 5.7 支持在线调整 `innodb_buffer_pool_size`，调整后可通过 `SHOW GLOBAL STATUS LIKE 'Innodb_buffer_pool_resize_status'` 查看结果，错误日志会记录各缓冲池实例扩容完成。调整完成后应核对 `SHOW GLOBAL VARIABLES` 与配置文件一致，并持续观察 `mysqld` 的 RSS 与错误日志。

- 建议设置 MySQL 服务告警（例如 `mysqld` 进程终止、端口不可用或内存超阈值时通知管理员）。
- 设置数据库登录密码和私有管理员配置。


#### 保持充足的内存余量

如果内存占用超过了80%(尤其是多日稳定在80%以上,说明这个服务器站偏多了,考虑调低mysql的**性能方案**档位,或者迁移部分站到其他服务器),那么服务器将有较高的概率因为内存不足而杀掉重要服务,例如mysql,尤其是高峰期,内存占用会大幅增加.

此外交换内存(swap)可以考虑调高,当RAM和swap都达到上限,就会被oom杀死进程.

```bash
$ systemctl status mysql
× mysqld.service - LSB: start and stop MySQL
     Loaded: loaded (/etc/init.d/mysqld; generated)
     Active: failed (Result: oom-kill) since Sun 2026-05-31 21:51:50 CST; 10h ago
   Duration: 1d 13h 30min 39.896s
       Docs: man:systemd-sysv-generator(8)
    Process: 538556 ExecStart=/etc/init.d/mysqld start (code=exited, status=0/SUCCESS)
    Process: 848594 ExecStop=/etc/init.d/mysqld stop (code=exited, status=1/FAILURE)
        CPU: 2d 2h 17min 3.278s

May 30 08:20:51 s5 systemd[1]: Starting mysqld.service - LSB: start and stop MySQL...
May 30 08:21:04 s5 mysqld[538556]: Starting MySQL............. *
May 30 08:21:04 s5 systemd[1]: Started mysqld.service - LSB: start and stop MySQL.
May 31 21:51:44 s5 systemd[1]: mysqld.service: A process of this unit has been killed by the OOM killer.
May 31 21:51:49 s5 mysqld[538570]: /www/server/mysql/bin/mysqld_safe: line 199: 539161 Killed                  env MYSQLD_PARENT_PID=538570 nohup /www/server/mysql/bin/mysqld --defaults-file=/etc/my.cnf --basedir=/www/server/mysql -->
May 31 21:51:50 s5 mysqld[848594]: Shutting down MySQL..... * The server quit without updating PID file (/www/server/data/s5.pid).
May 31 21:51:50 s5 systemd[1]: mysqld.service: Control process exited, code=exited, status=1/FAILURE
May 31 21:51:50 s5 systemd[1]: mysqld.service: Failed with result 'oom-kill'.
May 31 21:51:50 s5 systemd[1]: mysqld.service: Consumed 2d 2h 17min 3.278s CPU time, 69.5G memory peak, 9.1G memory swap peak.
```

更多错误日志的排查需要查看 MySQL 错误日志（路径由 `log-error` 配置决定，宝塔环境通常位于 `/www/server/data/`）。

##### OOM 事件排查与 2026-12-17 复盘

2026-12-17 的生产实例发生过一次 `mysqld` 被 OOM killer 终止的事件：旧实例自 2026-05-28 运行，内核日志记录其 `anon-rss` 约 489 GiB；`nginx` 申请内存触发 OOM killer 后，系统选择终止 `mysqld`。同一时刻备份脚本相关进程内存很小，内存膨胀发生在 MySQL 服务端。旧实例配置存在明显内存放大项：`tmp_table_size`、`max_heap_table_size` 各为 `8G`，`max_connections` 为 `4000`，`join_buffer_size`、`sort_buffer_size`、`read_buffer_size`、`read_rnd_buffer_size` 各为 `8M`，`thread_cache_size` 为 `2048`。由于缺少事发前实例内存快照，无法把 489 GiB 占用唯一归因到某一项配置或 MySQL 5.7 长期运行积累，但已按上节基线收敛参数。

排查 OOM 时按以下证据定位：

- `systemctl status mysqld` 出现 `Active: failed (Result: oom-kill)`，或内核日志出现 `Out of memory: Killed process ... (mysqld)`；可用 `journalctl -k --since "2026-12-17 18:55" --until "2026-12-17 19:25" | grep -E "oom-kill|Killed process|anon-rss"` 查看被杀进程、内存占用和触发 OOM 的进程。
- 运行中查看 MySQL 内存占用：`ps -o pid,etime,rss,vsz,cmd -p $(pgrep -x mysqld)`；查看连接与缓冲池指标：`SHOW GLOBAL VARIABLES`、`SHOW GLOBAL STATUS WHERE Variable_name IN ('Threads_connected','Max_used_connections','Innodb_buffer_pool_pages_data','Innodb_buffer_pool_pages_total')`。
- 核对实际数据库规模与并发上限：`SELECT COUNT(*) FROM information_schema.schemata`、`SELECT COUNT(*) FROM information_schema.tables`、PHP-FPM 配置中的 `pm.max_children` 和 `SHOW GLOBAL STATUS LIKE 'Max_used_connections'`。不要只按宝塔预设档位或连接数猜测配置。
- 若实例运行期间 RSS 持续增长并接近物理内存上限，应先降低高风险参数并收敛连接上限；重启只能暂时释放内存，不能替代参数收敛与根因排查。计划内重启应安排在低峰维护窗口。

#### 数据库链接数问题

连接数排查:

如果网站数量不多的时候部署网站没有遇到打不开的问题,但是随着服务器上网站的数量增多,一些不完善的模板可能会暴露出潜在的问题,例如数据库查询连接数持续积累而不释放,出现连接数占用异常的情况,甚至导致mysql客户端都连不上,例如

```
ERROR 1040(HY000):Too many connections.
```

连接数配置和占用状态查询语句

```sql
SHOW VARIABLES LIKE 'max_connections';
SHOW STATUS LIKE 'Threads_connected';
SHOW STATUS LIKE 'Threads_running';
SHOW STATUS LIKE 'Max_used_connections';
```

`max_connections` 需按 PHP-FPM 总 `pm.max_children` 与连接占用现状配置。WordPress 默认使用非持久连接，单次请求通常占用一个数据库连接；所有 PHP-FPM 子进程同时处理请求时，连接数约等于活跃子进程数，再叠加定时任务、备份和管理连接。该实例 PHP-FPM 的 `pm.max_children = 200`，`max_connections = 500` 可提供约 2.5 倍余量；若 `Max_used_connections` 接近上限或出现 `Too many connections`，应先排查模板或插件是否占用连接不释放、是否存在慢查询，再评估同时提高 PHP-FPM 并发与连接上限，并重新核算内存预算。

#### mysqld socket 丢失与重复启动防护

现象：WordPress 与 `mysql -hlocalhost` 连接全部失败，报错类似 `ERROR 2002 (HY000): Can't connect to local MySQL server through socket '/tmp/mysql.sock' (2)`，但 `ss -ltnp | grep 3306` 显示 `mysqld` 仍监听 TCP 3306，且 `/tmp/mysql.sock` 不存在；此时使用 TCP 的 `mysql -h127.0.0.1` 可能仍可连接。PHP 与备份脚本通常采用 `localhost` 连接，连接失败会导致站点不可用和数据库备份失败。

原因通常是主机名变更后 pid 文件名不一致：init 脚本和 `mysqld_safe` 按当前主机名查找 `<current-hostname>.pid`，而旧实例的 pid 文件仍为 `<old-hostname>.pid`，启动脚本因此认为实例未运行，重复拉起第二个 `mysqld`；第二个实例在启动过程中删除 `/tmp/mysql.sock`，随后因 InnoDB 锁冲突退出，原实例继续运行但 socket 路径已不存在。

处置与防护：

- 在 `/etc/my.cnf` 的 `[mysqld]` 中固定 `pid-file` 与 `log-error` 为不随主机名变化的常量路径，例如 `pid-file = /www/server/data/mysqld.pid`、`log-error = /www/server/data/mysqld.err`；关键是配置文件、运行实例与启动脚本使用同一路径。
- 在 `/etc/init.d/mysqld` 的 `start` 分支入口增加检查：pid 文件存在、对应 pid 存活且 `/proc/<pid>/comm` 为 `mysqld` 时直接返回“MySQL is already running”，不再启动新的 `mysqld_safe`。该实例已加入此检查，并验证实例运行中执行 start 不会拉起重复进程。
- 已出现 socket 丢失时，先确认旧实例进程仍在运行（`ps -ef | grep mysqld`）。若 `systemctl stop mysqld` 因 pid 文件不一致无法停止，可在对应 pid 文件旁创建 `<pid-file>.shutdown` 后向 `mysqld` 发送 `SIGTERM`，等待进程退出且 `mysqld_safe` 不再拉起；随后执行 `systemctl start mysqld`，并检查 `/tmp/mysql.sock`、`mysql -hlocalhost -P3306 -u root -e 'SELECT 1'` 以及 PHP `mysqli` 或站点访问是否恢复。
- 重启后核对 `systemctl status mysqld`、MySQL 错误日志与 `ss -lxp | grep mysql`，确认只有一个实例监听目标 socket 和 3306 端口。

数据库备份脚本会优先解析站点 `wp-config.php` 的 `DB_NAME`，在出现连接失败时报 `DB_CONNECT_FAILED`，不会误报为 `DB_NOT_FOUND`；排查与续跑步骤见[站点备份脚本说明](backup_sites/README.get_site_pkgs.md)。

2026-12-17 全量备份中的大量 `DB_NOT_FOUND` 来自旧脚本未解析 `wp-config.php` 的 `DB_NAME`(旧站点的 `wordpress` 目录为符号链接，数据库按解析后的真实目录名命名)，并非 OOM 或数据库连接中断导致；完整证据与修复说明见[备份设计说明](backup_sites/DESIGN.backup_sites.md#2026-12-17-全量备份故障复盘)。

#### 防火墙配置

如果要远程登录mysql(私有管理员用户)首先要检查防火墙是否放行对应端口(通常是3306)

```bash
ufw allow 3306
```

检查:

```bash
ufw status |grep 3306
```

防火墙可以设置仅允许限定ip访问指定端口,以及tcp和udp流量控制,例如:

```bash
$ ufw status |grep 3306
3306/tcp                   ALLOW       120.xxx.xxx.xxx

```

如果希望任何ip可以登录,则使用`ufw allow `命令指定端口,这会添加更宽松的规则,效果如下

```bash
3306                       ALLOW       Anywhere
3306 (v6)                  ALLOW       Anywhere (v6)
```



#### 检查当前mysql用户

```bash
#查看当前数据库用户是什么
select user();
# 例如当前如果以root@localhost身份登录则为:
mysql> select user();
+----------------+
| user()         |
+----------------+
| root@localhost |
+----------------+
```

#### 限制任何ip登录的root方式



##### 检查root相关用户(可选)

```sql
-- 检查名为root的数据库用户,尝试列出root@%一级root@localhost等角色
SELECT Host, User FROM mysql.user WHERE User='root';
-- 通配检查root开头的用户
SELECT Host, User FROM mysql.user WHERE User like 'root%';
```

修改/删除root用户后,请重新运行上述命令检查是否正确修改.

##### 删除 root 的远程访问权限

通常，允许从任何 IP 登录的权限对应的是 `Host` 为 `%` 的记录。执行以下命令删除它：

```sql
DELETE FROM mysql.user WHERE User='root' AND Host='%';
-- 重新检查:
-- 检查名为root的数据库用户,尝试列出root@%一级root@localhost等角色
SELECT Host, User FROM mysql.user WHERE User='root';
-- 通配检查root开头的用户
SELECT Host, User FROM mysql.user WHERE User like 'root%';
```

*解释：`%` 在 MySQL 中是通配符，代表任何 IP 地址。删除这一行即禁止了 root 从远程登录。*

#### 私有管理员账号创建🎈

创建私有可远程登录的mysql 管理员账号,请在文本编辑器中修改默认值(使用ctrl+h批量替换`root_private`)

```sql
-- 创建一个新的私有root管理员级别的用户(开放远程登录),比如root_private

-- !注意下面两行共[两个地方]用户名都要修改,密码不要和上面的一样,建议更复杂!
CREATE USER 'root_private'@'%' IDENTIFIED BY 'your_root_private_password'; 
-- 下面的root_private 要修改得和上面的一致:
GRANT ALL PRIVILEGES ON *.* TO 'root_private'@'%' WITH GRANT OPTION;
# 刷新权限配置
FLUSH PRIVILEGES;
-- 通配检查root开头的用户
SELECT Host, User FROM mysql.user WHERE User like 'root%';
-- END
```

> 如果有不需要的用户或者创建的用户名想要更改,可以用移除用户的语句:`DROP USER 'root_private'@'%';`,然后重新创建.

#### 重载mysqld服务

首尾:建议重启`mysqld`服务,防止某些配置没有生效

```bash
systemctl restart mysqld
```

#### 检查当前用户和所有用户

检查所有已创建mysql用户:

```bash
mysql> select user,host from mysql.user;
+------------------+-----------+
| user             | host      |
+------------------+-----------+
...
| mysql.infoschema | localhost |
| mysql.session    | localhost |
| mysql.sys        | localhost |
| root             | localhost |
+------------------+-----------+
```



#### 检查mysql用户情况

```sql
# 查看全部mysql用户列表
select user,host from mysql.user;
# 查看当前用户
select user();
```

举例说明

```sql
mysql> select user,host from mysql.user;
+------------------+-----------+
| user             | host      |
+------------------+-----------+
| root_private     | %         |
| mysql.infoschema | localhost |
| mysql.session    | localhost |
| mysql.sys        | localhost |
| root             | localhost |
+------------------+-----------+
5 rows in set (0.00 sec)
```



#### 测试mysql在脚本中的连通性(可选)

`mysqlshow`命令可以在脚本中用来检查数据库的连通性.但是系统可能不自带.

> 可以用mysql命令实现类似的查询.

```bash
apt install mysql-client-core-8.0 
```

```bash
# 使用shell(例如bash)执行
# 假设配置了免密
mysql  -e "SELECT 1" # &>/dev/null
```



#### php

- 配置修改:设置脚本内存限制(1G)
- 性能调整:
  - 并发方案128+G,
  - 相关进程数参数:1000,100,100,300(简单写就是1111,111,111,333)

- 加速扩展插件:opcache



### 配置检查

正式部署网站之前,尤其是拉取代码或覆盖脚本后,一定要即使检查配置,包括nginx配置.



### 配置系统主机名和时间

修改主机名和北京时间(beijin_date)

```bash
# 务必自行修改NewHostName.
sudo hostnamectl set-hostname "NewHostName"

# 北京时间
sudo timedatectl set-timezone Asia/Shanghai
# 重载日志服务(否则许多日志还是使用旧主机名,例如:/var/log/auth.log)
systemctl restart rsyslog
```



### 配置shell脚本可执行权限(可选)

> 这部分已经在上面的代码克隆命令中执行过了,放在这里仅供参考

```bash
# 这里配置脚本文件(.sh)的可执行属性
chmod +x $sh/*
# 让指定目录下所有脚本文件(.sh)可执行
find $sh/ -type f \( -name "*.sh" -o -name "*.bash" \) -exec chmod +x {} \;

# 配置单个脚本可执行属性
#chmod +x $sh/deploy_wp_full.sh

```

### 创建文件上传专用权限用户

文件上传方案有不少,比如sftp,webdav,后者会更现代化一些,前者支持的软件会更广泛一些

对于sftp,可以创建一个专门用来上传文件到指定文件夹的用户 `uploader`

对于webdav可以使用 `openlist`来部署相关服务

现在介绍sftp的方案,运行脚本创建 `uploader`用户和 `/srv/uploads/uploader/files`目录,并授予 `uploader`读写此目录的权限

```bash
bash ~/sh/adduser_uploader.sh #将要输入密码(时uploader的密码)
```

### 查看代码部署脚本源码(可选)

文件位置:`$woo_df\sh\update_repos.sh`

查看完整代码:

```powershell
cat $sh\update_repos.sh
```

## ssh服务端口更改(可选但是推荐)

建议直接使用宝塔修改:安全->ssh->端口修改;

```bash
# 检查文件是否存在且Port行存在(默认检查Port 22片段)
grep -C 5 'Port 22' /etc/ssh/sshd_config 
```

若存在则更改端口:

```bash
#!/bin/bash
# zsh会报错.
OldPort=22
Port=2222 # 自行更改端口号
cfg=/etc/ssh/sshd_config
# 备份并原地修改（兼容行首空白/注释/多余空格）
sudo sed -i.bak -E "s|^[[:space:]]*#?[[:space:]]*Port[[:space:]]+$OldPort[[:space:]]*$|Port $Port|" "$cfg"
sudo grep -RInE '^[[:space:]]*#?[[:space:]]*(Port|ListenAddress)\b' "$cfg" /etc/ssh/sshd_config.d 2>/dev/null
# 语法检查 + 查看 sshd 实际生效配置（最可靠）
sudo sshd -t && sudo sshd -T | command grep -i '^port '

#(使用i命令原地修改文件并保存,注意-i选项和-n,p命令不要同时使用!);(-n和p命令配合可以打印被修改的行.)
# sed  -i -E "s/#?(Port $OldPort)/Port $Port/"  /etc/ssh/sshd_config 
# 更安全的方案生成.bak备份,同时兼容行开头的空白和注释)
# grep 做了 alias/函数包装可能会导致错误,这里使用command 开头来指明仅用原本的sed程序
command sed -i.bak -E "s/^[[:space:]]*#?Port $OldPort[[:space:]]*$/Port $Port/" /etc/ssh/sshd_config

# 检查修改:
command grep -C 5 'Port ' /etc/ssh/sshd_config 
```

模式设置(启用`ssh.service`)

```bash
# 1. 停止并禁用 ssh.socket
sudo systemctl stop ssh.socket
sudo systemctl disable ssh.socket

# 2. 启用并启动 ssh.service
sudo systemctl enable ssh.service
sudo systemctl start ssh.service
```



### 服务端防火墙配置

```bash
#ubuntu
sudo ufw allow 2222
# 可选的,关闭原来的端口,例如22(谨慎关闭)
# sudo ufw deny 22
```

状态检查:`ufw status`,配合grep可以过滤出你感兴趣的端口.

### 小结:

> 使用本文配套的仓库代码,可以使用如下命令快速配置

```bash
# 配置你的端口组合
old_port=22
new_port=2222 # 建议修改
# 执行
update_sshd_port -o $old_port -p $new_port
enable_ssh_server
sudo ufw allow $new_port
echo "重启ssh(sshd)服务..."
sudo systemctl restart ssh
# end
```



### ssh客户端默认配置更改

例如修改默认登录端口

```powershell
notepad ~\.ssh\config
```

### 重载sshd服务

```bash
sudo systemctl restart ssh # sshd
```



## 修改系统root密码

以ubuntu为例,当前可以登录root用户shell,则可以直接通过`passwd`设置新密码

> 例如宝塔用户

如果当前shell并非root,但是知道root旧密码,则也可以使用`passwd`修改密码

其他情况请另见它文.



## 定时任务|自动任务crontab🎈

使用 `crontab -e`选择编辑器编辑自动任务,选择默认的编辑器,或者临时修改编辑器

> ```bash
> EDITOR=nano crontab -e #EDITOR=nano 环境变量赋值语句,后面是启动crontab -e 两个分句写在一起表示此赋值仅是一次性生效(作用于后面的crontab -e)
> # 或者
> VISUAL=vim crontab -e
> ```
>
> 

如果不清楚crontab,可以参考[Linux crontab 命令 ](https://www.runoob.com/linux/linux-comm-crontab.html)

> 新服务器上不要直接用,尤其注意修改备份命令的参数
>
> 其他服务器管理员可能不需要全部的自动任务,按需选择使用
>
> 添加以下内容(可以自定义执行时间)

```bash
# 需要针对每个服务修改的部分

# 修改位置: -b参数为备份服务器(ip); -d参数指定要备份服务上的目录,主要是"username?"(xcx),"server?"为对应的目录(比如server1,server2,...)
30 22 * * * bash /www/sh/backup_sites/backup_site_pkgs.sh -s /srv/uploads/uploader/files -b <backupIp> -d /www/wwwroot/username?/server? #修改"username?","server?"值为具体情况(务必要配置好免密登录!配置完手动运行此行检查连通性)

# 不同服务器管理员要维护自己的网站结构修改自己的定时部署/解压脚本,文件名可能形如deploy_wp_schd_s1.sh
*/30 * * * * bash /www/sh/deploy_wp_schd.sh


# 通用部分(各个服务器共同的定时维护任务脚本)

# */30 * * * * pkill -9 nginx;nginx
0 0 */2 * * bash /www/sh/clean_logs.sh
0 3 * * * bash /www/sh/nginx_conf/update_cf_ip_configs.sh && nginx -t && nginx -s reload
50 23 * * 0 bash /www/sh/remove_deployed_sites.sh
*/2 * * * * bash /www/sh/run-all-wp-cron.sh

## python脚本(适合复杂逻辑维护任务)
0 0 * * * python3 /www/sh/nginx_conf/maintain_nginx_vhosts.py update -m old >> /var/log/maintain_nginx_vhosts.log 2>&1


```

注意脚本 `deploy_wp_schd.sh`这个脚本的可执行权限(每次更新代码,上面的代码会尝试自动修改这些文件的可执行权限)

利用系统的crontab定时执行wp-cron,这里的脚本利用了 `wp-cli`命令行工具来触发,而不需要通过http链接触发,执行后有日志文件(记得定期删除(todo))

```bash
# 生成密钥对(如果未设置过的话)
ssh-keygen -t ed25519 -C "your_email or comment"
# 设置免密登录(备份服务器)
ssh-copy-id -i ~/.ssh/id_ed25519.pub -p 22  "remote_user@server"
```



## nginx配置

相关文档: `$sh/nginx_conf/docs/`

### 总配置nginx.conf

下载的代码仓库中相关文件位置:`$sh/nginx_conf/nginx.conf`

> (`nginx_nginx.conf`或`nginx_openresty.conf`,根据服务器的nginx版本来选用,部署脚本会自动选择,并映射到服务器中文件位置:`/www/sh/nginx_conf/nginx.conf`,不需要过于关心)

如果将仓库中的 `nginx.conf`配置文件覆盖调用原配置文件(比如使用符号链接将文件从仓库位置指向到nginx配置文件路径)是一个有风险的行为

此外,在宝塔中,如果还用了免费防火墙(作者:民国三年一场雨)可能会和限流配置的片段产生冲突,目前看来这个防火墙功能很弱,效果不佳,不太有用,需要nginx限流配置或拦截非法请求的可以自己编写nginx配置,更加灵活

### 公共配置文件`com_...conf`系列

对于宝塔用户,可以在 `/www/server/nginx/conf`目录下创建一个 `com.conf`的配置文件

> 建议服务器管理员在创建站点的时候一并往站点的vhost目录(`/www/server/panel/vhost/nginx/`目录下的 `<domain.xxx>.conf`)下配置文件插入一行引用此 `com.conf`的指令

每次有需求修改完成后需要重载nginx配置才能逐渐生效 `nginx -t && nginx -s reload` (如果语法有误,会报错,如果通过检测,就会重载配置)

为网站插入公用nginx配置片段的批量处理脚本:`/www/sh/nginx_conf/update_nginx_vhosts_conf.sh`,通过`-h`选项获取使用帮助

### 批量更新vhost中的nginx配置

按需执行:

```bash
# 按需启用--insert-marker (指定标记参数)来确定插入位置 ,例如 --insert-marker '#ERROR-PAGE-START ' 
bash /www/sh/nginx_conf/update_nginx_vhosts_conf.sh -m old --force  
```



### nginx 日志文件过多问题🎈

如果服务器上运行很多网站(数百个),可能会遇到如下格式报错

```bash
nginx: [emerg] open() "/www/wwwlogs/xxx.com.error.log" failed (24: Too many open files)
```

方案不唯一,这里提供一个方案,如果不行请参考其他方法

修改系统级 limits.conf的方案

适用于非 systemd 或传统 init,systemd的系统经过试验应该也可以,如果不行请使用其他方案

1. 编辑 `/etc/security/limits.conf`：

   ```bash
   sudo vi /etc/security/limits.conf
   ```

   如果你习惯其他编辑器也可以,比如nano,vim,msedit或者vscode远程编辑

   如果用宝塔面板这类工具也可以在浏览器中编辑
2. 添加以下行（假设 Nginx 以 `www-data` 或 `nginx` 用户运行，根据实际情况调整）：

   ```conf
   * soft nofile 65536
   * hard nofile 65536
   root soft nofile 65536
   root hard nofile 65536
   nginx soft nofile 65536
   nginx hard nofile 65536
   ```

   > 同时确保 PAM 启用了 limits（大多数现代系统默认启用）。
   >

如果是第一次配置,可以直接执行下面是提供一键插入的命令行片段:

请在bash下执行:

> ```bash
> bash $sh/nginx_conf/append_ulimit_config.sh
> ```

或者直接复制粘贴以下内容到bash中执行:

```bash
#!/bin/bash
limits_conf="/etc/security/limits.conf"
if [[ -f $limits_conf ]];then
echo "
* soft nofile 65536
* hard nofile 65536
root soft nofile 65536
root hard nofile 65536
nginx soft nofile 65536
nginx hard nofile 65536
" >> /etc/security/limits.conf
# 查看文件的末尾行是否已经是所插入内容
tail $limits_conf
# 替换当前进程为新的bash进程
# 临时让当前会话生效,配置文件中的如果配置正确,则永久生效,需要新建立一个ssh链接检查ulimit -n 的数值
ulimit -n 65536
else
	echo "conf file [$limits_conf] does not exit!"
fi
```

关闭当前终端链接,然后新开终端链接刷新环境(否则上述修改可能无效!)

在新的终端会话中重载nginx配置

## 配置限流🎈

> 执行之前老用户注意备份自己自定义的脚本,详情参考"脚本保护"一节

详细介绍参考代码仓库中`nginx_conf`目录中的Readme文件

## 反爬

这里反爬也包括一部分的反骚扰(恶意请求,例如大量请求后马上断开状态码为499的骚扰请求).

基本效果是,请求产品页或shop页面,要求客户端执行一段javascript代码,使得一些简单的脚本工具(比如单纯的curl或python脚本)无法直接爬取或发送有效请求,会遇到403错误,需要借助浏览器才能访问.

高级爬虫(调用浏览器仍然可以访问,虽然无法彻底杜绝爬虫,单也增加了爬虫的成本)

目前的实现方案是基于openresty(nginx增强版),通过包含lua脚本的配置实现一些校验功能.

部署也很简单,基本实现脚本自动化:

- 将nginx版本切换到openresty,上述代码下载环节都执行完毕.
- 注意保护自定义脚本(备份或重命名),执行`/update_repos.sh -g -f`,这会检测你是否安装openresty,然后修改相关的配置文件,重启nginx即可

更多细节参考`/www/sh/nginx_conf/`中的其他文档文件(`.md`文件)

## 终端文本编辑器

- nano或msedit,后者虽然更加易用,但是目前稳定性不如前者,且需要手动安装
- vim或neovim,强大的编辑器,这里简单添加一些默认配置来提高使用体验

只要您的配置文件使用 **Vim Script (VimL)**，它在 Vim 和 Neovim 之间就是高度兼容的。只有涉及到各自独有的高级功能或编程语言（Lua）时，兼容性才会出现问题。

```bash
FILES
       ~/.config/nvim/init.lua  User-local nvim Lua configuration file.

       ~/.config/nvim           User-local nvim configuration directory.  See also XDG_CONFIG_HOME.

       $VIM/sysinit.vim         System-global nvim configuration file.

       $VIM                     System-global nvim runtime directory
```

配置项目存放在`vimrc.vim`中.

## 配置logchart

为了方便分析某个服务器上的流量以及限流策略效果(合理性和全面性),这里提供了一个日志分析页面(`log.php`),此页面带有日志可视化图表分析功能.和本文提供的nginx日志配置格式是配套的(这里假设用户已经克隆了[代码仓库](https://gitee.com/xuchaoxin1375/scripts)),否则可能无法分析.

对于宝塔用户,可以按如下步骤配置:

- 检查nginx配置文件(使用专属的日志格式),并确保对应的日志文件存在(spider.log),其他的可选(比如warn.log,all.log)

- 创建目录和文件符号链接

  ```bash
  logchart_root=/www/wwwroot/logchart/
  mkdir -p "$logchart_root"
  ln  /www/wwwlogs/{warn,spider,all}.log "$logchart_root" -fv
  ln  /repos/scripts/wp/logchart/* "$logchart_root" -fv
  ```

- cdn配置(cloudflare)

  - 可以登录网站用GUI配置,在指定域名下增加一个DNS记录绑定到指定ip(包含logchart站的ip)
  - 也可以用api或者flarectl配置

- 服务器上配置logchart网站配置

  - 设置对应的网站和域名
  - `.user.ini`里面如果有路径限制可能导致无法访问分析页面,可以酌情清空或删除(注意系统标志位可能导致无法直接`rm`删除)

## 网站迁移🎈

分为生产服务器之间的迁移和备份服务器之间的迁移

通常指的是前者,但是也可能是后者,先介绍前者;

### 迁移前移除无用包

考虑某些网站不再需要,则不应该迁移到新服务器上.

将要移除的包名(例如网站域名),整理成一个白名单文件,推荐以LF换行风格保存.

或者直接编辑脚本`clean_bad_pkgs.sh`中的数组.

### 按需暂时取消定期自动备份设置

假设从a迁移到b,那么势必要将a中的包传输到b,对于服务器b(尤其在b不是全新的情况下,需要注意):

生产服务器上默认定期备份,例如网站包存放目录设置为:`/srv/uploads/uploader/files`,定时任务会调用`rsync`定期将该目录完整镜像到专用备份服务器中.

> 迁移过程中,如果新服务器拉取的包还没解压完就先不设置**自动备份**,检查`crontab` 里头传输到备份服务器的行暂时注释或者移除掉.

### 备份/还原网站包组

获取最新版本备份:仓库中提供了配套脚本(目录`/www/sh/backup_sites/`下)

#### 备份包导出脚本	

> 通常对于网站迁移来说,最大的变数在于数据库软件之间版本的不同,因此尽量使用版本相近的数据库,不过简单的数据库(例如wordpress)一般不需要担心,经验表明mysql5.7和mysql8之间导出的wp数据库是良好兼容的.

这个脚本功能是重要的，即便是备份服务器拥有全部备份,仍然是不可靠的,备份服务器主要是为了防止原服务器出现故障而做的解决方案.

但是备份服务器本身也可能会宕机甚至被意外破坏而不再可用,最坏情况下是不可恢复(尽管这是小概率事件),这时候求就需要从原服务器上重新导出可用(可以恢复)的备份,然后迁移到新到备份服务器上存储,只有这样才能尽可能提高可用性.

> 此外,理想情况下应该是定期更新网站备份包,因为网站的插件和`functions.php`是可能变化的(不过我们可以通过批量更新插件的方式来兜底),最重要的还是某些产品需要下架,如果使用之前的备份包,这些需要下架的产品又会重新上架(细心一点的话就是每次被下架产品的站都标记处理来,然后针对这些站做备份包的更新,但我们可以采取折中的方案,并且也是最佳实践:在迁移前仅更新数据库包,这样下架的产品就可以同步,而插件和`functions.php`保存在网站根目录中,总是会过时的,在迁移解压后,统一将所有插件更新统一更新即可,特殊插件则要使用黑(白)名单方式跳过(针对性)安装.)

关于是否支持多线程:考虑到备份大压缩包基本上都是跑满带宽,设计并行备份意义不是很大.不过后来发现,`rsync`在更新压缩包而不是全新上传的情况(传输前压缩和增量检查),速度会明显变慢.出于现象,有几个方案优化:
- 关闭`-z`选项;
- 仍然使用rsync,但是增加并行设计,让几个压缩包同时传输
- 或者直接在rsync任务启动前,计算哪些包将要备份,事先在服务器`s`上将对应的包删除
- 使用其他传输工具.

导出脚本`get_site_pkgs.sh`,可以相对灵活地将服务器上指定或者全部的网站导出到合适的目录下

典型用法:

> 通过`-h`选项获取完整的使用帮助.

##### 根据网站(域名)白名单备份指定的网站

`bash $sh/backup_sites/get_site_pkgs.sh -W whitelist.txt `,使用`--force`强制备份(覆盖已有的包)

> 更多用法示例脚本的参考`-h`输出,末尾给出了几种典型情况的用例.

此外还提供了即时传输的选项(`-I`,还要指定其他关于远程服务器的(remote系列)参数),允许管理员备份一个站后立即上传到备份服务器,然后删除本地包释放空间.

#### 备份包传输脚本(从生产服务器将包备份到专用备份服务器)

使用传输脚本`backup_site_pkgs.sh`,调用`rsync`将文件备份(增量镜像的方式)到专门的**备份服务器**.

此脚本可以设置为定期运行,每批新站部署完自动按时传输到备份服务器保存副本.

#### 迁移任务说明

为了描述方便,我们用服务器字母代号`a,b,s`描述要执行任务:

#### 检查可能被遗漏的站点备份

> 服务器`a`的站迁移到服务器`b`:由于我们有一台备份服务器`s`,理想情况下,每天自动将服务器`a`上新增的网站压缩包完整的备份到`s`;
>
> 但是可能有例外出现,例如某次更新脚本(包含了错误的修改)导致备份功能故障,或者备份服务器`s`恰好在备份时故障,就可能有些站没有备份到服务器`s`,为了保证备份服务器拥有`a`所有站的完整备份,此外,为了节约服务器空间,每周末都会定时清理网站压缩包,如果刚好有错过了清理前的传输(备份到`s`)
>

我们需要计算一下哪些站需要备份(这种漏掉的站一般不多)

```bash
# 在备份服务器上统计特定目录下的备份包,得到已经备份到网站(域名)列表
# 列出指定服务器备份目录中的压缩包,并保存到文本文件中(domain.com.sql.zst和domain.com.zst)
find /www/wwwroot/xcx/s4-1 -name '*zst' -printf "%f\n" > result.txt
# 读取文本文件中的网站备份包名
mapfile -t dms < result.txt
# 将文本文件中的网站压缩包文件去除后缀,提取域名,然后排序去重复,
for d in "${dms[@]}"; do
    # echo "${d%.com*}.com"
    if [[ ${d} = *sql.zst ]];then
        echo "${d%.sql.zst}"
    # elif [[ ${d%.com*} ]];then
    #     echo "${d%.com*}"
    fi
done | sort > domains.txt
# 如果domains.txt中的文件数量不是偶数,说明至少有站点备份不完整(比如缺失了数据库包或者根目录包)
nl domains.txt
# wc -l < domains.txt

cat domains.txt | uniq > backuped.txt
# 列出整理好的域名列表(均已备份)
nl backuped.txt
```

下载或拷贝文件内容,粘贴到需要检查备份的服务器上(目标服务器,例如服务器`a`),保存对应的文本文件(`dms_backuped.txt`)

将目标服务器上的所有网站域名的列表(可以从登记的表格中拷贝,或者自己扫描处理来)并保存为文本文件(`dms_all.txt`)

```bash
#移除相关文件中多余的空格
sed 's/^[[:space:]]*//;s/[[:space:]]*$//' dms*.txt
# 使用grep计算差集
grep -Fxvf dms_backuped.txt dms_all.txt > need_backup.conf
# 计算待备份网站数量
wc -l need_backup.conf

#也可以计算交集(供参考)
# grep -Fxf dms_all.txt dms_backuped.txt|nl
```

备份网站(从服务器导出网站的包组)

```bash
bash ./backup_sites/get_site_pkgs.sh --whitelist-site need_backup.conf -j 4
```

备份完毕后,检查`crontab -l`中的备份传输的行,形如:

```bash
bash /www/sh/backup_sites/backup_site_pkgs.sh -s /srv/uploads/uploader/files -b ... -d /www/wwwroot/...
```

将包都备份到服务器`s`中.

#### 从备份服务器拉取包🎈

假设现在服务器`b`要拉取一部分服务器`s`的包进行还原部署.

##### 原始rsync用法

> 根据情况,拉取的源也可以是另一个普通服务器.

> ```bash
> rsync [选项] 源路径 目标路径
> ```
>
> 传输方向有2个:(根据需要可以对调两个路径)
>
> - 本地路径->远程路径
> - 远程路径->本地路径
>
> 关于**远程路径**:形如`remote_full_path="$user"@"$remote_host":"$remote_path"`

##### rsync拉取包的命令模板和函数rsync-copy

登录服务器`b`(见上述章节),执行如下格式的命令:

简单版本(速度偏慢,很可能无法充分利用带宽.)

```bash
#! /bin/bash
user="root" #默认root
# 远程主机(ip)
remote_host=""
# 本地路径(比如/srv/uploads/uploader/recovery),末尾的recovery表示恢复备份用的目录
local_path=""
# 远程路径(比如"/www/wwwroot/xcx/s4/yxj")
remote_path=""

#准备
authority="$user"@"$remote_host"
remote_full_path="$authority":"$remote_path"

mkdir -p "$local_path"

rsync -avP --size-only "$remote_full_path" "$local_path" 

```

或者可以直接使用`rsync`命令,后面3行参数按需使用或更改

```bash
rsync -a \
    --no-compress \
#    --whole-file \ # 仅适合全新传输,从中断任务中恢复不合适
    -e "ssh -T -c aes128-gcm@openssh.com -o Compression=no -p 22" \ # 这里的-p 22按需更改,如果使用了非默认端口的话
    source/ user@host:/target/ # user,host分被替换为远程服务器的用户名和主机(ip); source/和/target/两个路径占位符请替换为自己的路径.
```

如果某个文件夹是**全新传输**的,强烈建议使用`--whole-file`.

##### rsync_copy封装

为了方便使用,已经将上述命令行包装为**rsync_copy**,降低了rsync参数的记忆压力

> 在shell_utils.sh中定义好,已经配置好环境的设备上可以直接使用

> `rsync_copy -h`获取帮助

例如:

```bash
# 从备份服务器上拉取时的参考模板
rsync_copy -W -p 22 <remote_ip> /srv/uploads/uploader/recovery /www/wwwroot/adminer?/s?/username? 
# 其中-W 要小心使用,仅适合全新传输,如果是传输一般断开,则要移除-W选项
# -p 指定远程服务器端口,默认22,可以不指定.
```

>  远程路径的最后一段目录名称将在本地路径中自动创建
>
>  这个例子中,远程路径中的`username`文件夹会搬到本地recovery目录下,也就是会得到目录:`/srv/uploads/uploader/recovery/username`

```bash
# 全量拉取(不指定具体的人员名级别目录)
rsync_copy -p 22 <remote_ip> /srv/uploads/uploader/recovery /www/wwwroot/xcx/s?
```

例如`rsync_copy -W -p 22 <remote_ip> /srv/uploads/uploader/recovery /www/wwwroot/xcx/z9/`,将在本机得到`/srv/uploads/uploader/recovery/z9/...`

### 准备解压部署

#### 方案1

直接从备份目录中开始解压部署.(推荐)

> 为例降低磁盘存储压力,考虑使用部署完立即删除包解压的选项.
>
> 考虑到我们基于人员目录来区分站点归属,解压脚本支持仅解压指定人员的网站包.
>
> 包到拉取传输和解压部署可以同时进行,但是建议逐个用户进行解压,比如拉取完一个人员的所有包后,允许针对该人员的包进行解压.

```bash
# 仅解压指定人员
bash $sh/deploy_wp_full.sh --pack-root /srv/uploads/uploader/recovery --user-dir username --ssp '' --remove-after-deploy
```

```bash
# 也可以所有包拉取完毕后,统一解压部署
bash $sh/deploy_wp_full.sh --pack-root /srv/uploads/uploader/recovery  --ssp '' --remove-after-deploy
```



#### 方案2

**移动**从备份服务器拉取到的包到指定待解压目录下,然后就可以利用部署脚本进行部署(导入网站).

```bash
# 注意末尾的 / 确保只匹配目录
# 如果要指定人员目录,将*改为人员目录名
for dir_path in "$uploader_files"/*/; do
    # 移除末尾的 / 以便构造字符串
    dir_name=$(basename "$dir_path")
    user_pack_home="$uploader_files/$dir_name"
    
    # 构造新字符串
    from_backupsrv="$user_pack_home/from_backupsrv/deployed"
    [[ -d "$from_backupsrv" ]] && mv "$from_backupsrv"/* "$user_pack_home" -v
done
```

##### 仅拉取指定的网站的包

如果检查完所有网站后发现有些网站的没有顺利恢复,这可能是备份服务器中缺失相关的包组(sql或根目录包中的一个或全部),也可能是包损坏了.

这种情况下考虑在旧服务器中根据问题网站的名单列表导出这些站的包组.然后传输到备份服务器,最后在新服务器中从备份服务器拉取名单中指定的站.

相关脚本为`rsync_pull_pkgs.sh`(是对`rsync-copy`的封装.和备份服务器以及导入脚本的目录结构配套,支持按名单列表拉取,而非全部拉取).

> 如果远程文件路径不符合`/www/wwwroot/admin/server/username/deployed/...zst`,则无法使用这个脚本,可以自行构造`rsync`命令拉取,也可以参考前面的`rsync_copy`中的方法(但是要注意拉取两个包,一个根目录压缩包,一个sql压缩包).

```bash
bash $sh/backup_sites/rsync_pull_pkgs.sh -f <(echo 'domain.com') -r 192.... -u zlj -a xcx -s s3
```

> 修复最后的问题网站还有不要忘记更新(重新安装)插件和functions.php.
>
> 如果是刚导出来的,也建议检查插件目录和functions.php文件

### 插件更新

额外注意,如果要迁移服务器,如果要从备份服务器中拉取包,则需要注意原来的中的**插件和functions.php**通常会过时,需要**全部移除并安装最新的版本**;

> 代码仓库提供的`get_site_pkgs.sh`脚本允许管理仅导出备份最新的网站数据库,而绕过网站目录的备份.
>
> 重新备份网站根目录没有必要,通常只有插件会变动,只需要重新安装插件,这会更加轻量.

因为插件中的代码可能发生更新,但要注意特殊站点不能应用某些插件,要使用**白名单的方式安装某些插件**.

### 宝塔中大批量创建站点

> 这里指的是宝塔中网站列表中添加对应的网站,方便后期管理;而不是解压网站;这个环节会覆盖伪静态!

- 使用宝塔api可以批量创建站点,但是速度并没有想象中的快速;如果线程数开太多的话,还容易报错,线程数建议不超过10;

- 另一种方案是构造宝塔约定的建站字符串,例如仓库包含专门的powershell命令来生成

  ```powershell
  Get-BatchSiteBuilderLinesFromTable -Table C:\Users\Administrator\Desktop\table-s3.conf  -Structure "Domain,User"
  ```

  这会生成形如下面的建站规则,粘贴到宝塔的批量建站中.

  ```ini
      a.com,www.a.com,*.a.com      |/www/wwwroot/yxj/a.com/wordpress      |0|0|74
      b.com,www.b.com,*.b.com      |/www/wwwroot/yxj/b.com/wordpress      |0|0|74
      ...
      n.com,www.n.com,*.n.com      |/www/wwwroot/yxj/n.com/wordpress      |0|0|74
  ```


#### 批量设置伪静态

如果宝塔上的站点列表在网站压缩包解压部署之前就完成创建,那么解压脚本中会完成伪静态的设置操作,并且不会被宝塔的站点添加操作覆盖,不需要额外的操作.

但也可以选择后续统一设置伪静态,这种情况下需要选择合适的方法提高设置效率.

> 宝塔自带的网站管理可以批量设置伪静态,但是站点数量多的情况下,逐页批量设置还是不够快捷.

建议使用shell脚本快速设置,脚本位于:

> `bash $sh/backup_sites/deploy_wp_rewrite.sh`

或者手动执行,内容参考:

```bash
#!/bin/bash

res=(/www/server/panel/vhost/rewrite/*.conf)
# 覆盖所有网站的rewrite规则.
for r in "${res[@]}"; do
    cp /www/sh/nginx_conf/RewriteRules.LF.conf "$r" -fv
done

```



#### 宝塔站点重叠现象和清理方法

通过如下命令可以查看后缀带有`_80`的网站配置文件

> (这大概率是你通过宝塔(api)重复创建了同名网站,比如之前已经创建过domain.com这个站,然后又执行了一遍,就会得到`domain.com_80`),此外,还会体现在nginx目录中出现了`domain.com_80.conf`配置文件.
>
> 当然这种情况可能是两个站都指向同一个网站目录.我们可以在面板中查找`_80`过滤出这些网站,然后批量勾选,删除网站.(注意不要勾选站点目录!除非你确实发现不需要.)

> todo:改进宝塔api调用方式:在创建指定域名站点时,现检查有无同名站点存在.

```bash
 ls /www/server/panel/vhost/nginx/*_80.conf
```

#### 控制并发部署解压的线程数

建议解压线程不要超过10个,否则部分逻辑可能执行不完整或者出现意料之外的错误.





## 无缝迁移

### cdn端设置

这里不涉及负载均衡,仅讨论简单的将一批网站从服务器a迁移到服务器b尽可能减少中断时间的方案

这里以**cloudflare**为例.

假设服务器a由于某种原因需要重装,那么你可以将服务器a的站在服务器b上部署(解压和导入各方面都设置完毕,仅差一步cdn域名解析设置)

使用cloudflare api,将被迁移到网站的dns解析ip从服务器更改为服务器b的ip即可,断连时间片相对短暂.

> 仓库中已经配备了对应的脚本,可以灵活地实现需求.如果api发生变更,脚本可能会失效,此时需修改脚本适配api版本
>
> `$pys/cf_update_dns_ip.py`

或者直接将这批网站添加到另一个cloudflare账号(转移),这可能需要重新分配证书,可能导致一段时间的网站断连,步骤上也更多,所以迁移花费的时间会更长一些.

上述脚本的典型用法通过`-h`获取帮助

> 迁移时可以先设置白名单,先少量添加个域名试试效果;

下面这个命令尝试查找所有cf账号中,域名dns解析ip为`oldip`的记录修改为新的ip;

> 如果服务器ip有被设置为环境变量,则建议使用环境变量指定,更加优雅,例如:``$env:DF_SERVER3``

```powershell
 python $pys/cf_api/cf_update_dns_ip.py --new-ip oldip  --old-ip newip --config $deploy_configs/cf_config.json --whitelist $Desktop/domains_to_update.txt
```



#### cloudflare账号分散问题

针对无缝迁移需要额外考虑如下问题:

假设被迁移的某一批网站(域名)有一部分绑定到cf账号1(`cf1`),另一部分绑定cf账号2(`cf1`)

而网站从服务器`a`搬到`b`,意味着需要将cf1,cf2中的对应网站的DNS绑定的服务器`ip`地址做修改;

方便起见,我们将需要迁移到网站(列表)保存到一个**白名单文件**,每行一个域名或"url"(格式形如`domain.com`),例如保存为`white.txt`

> 指定白名单的情况下可以不用指定旧ip,仅指定新ip
>
> ```shell
>  python $pys/cf_api/cf_update_dns_ip.py --new-ip $env:DF_SERVER6 --config C:\repos\configs\deploy_configs\cf_config.json  --whitelist $desktop\domains_to_update.txt
> ```
>
> 

然后分别针对`cf1`,`cf2`(甚至更多账号也是类似的)

执行ip更改操作(命令工作目录cd到`white.txt`所在目录下)

脚本路径位于`$pys/cf_api/cf_update_dns_ip.py`

> 提供了`--config`,`--find-domain`用来批量查询多个账号中是否有哪个账号配置了指定的域名.

对于单个账号的情况:

```powershell
 python cf_update_dns_ip.py --new-ip "ip-b" --whitelist "white-list-file" --api-key "cf-api-key-x" --email "cf-x@account.com" 
```

将引号中的值替换为真实值;

对于不同账号,`--api-key "cf-api-key-x" --email "cf-x@account.com" `这里的两个值需要变换,其他参数保留不变即可.

对于多个账号的情况,建议使用配置文件提高效率:

```shell
 python cf_update_dns_ip.py --new-ip "ip-b" --whitelist "white-list-file" --config $deploy_configs/cf_config.json
```



#### cloudflare更改dns ip指向后的检查工作

迁移一大批站点的过程中,通常难免会遇到一些没有正确恢复的网站;

尤其是从一个大服务器a分批迁移到两个较小的服务器(b1,b2)上,更加容易出错.

经验表明,如果某个域名的dns解析指向ip没有更改到正确的新ip上,如果刚好指定到某个安装了宝塔的服务器(c),那么用户可能会看到404(nginx),且服务器(a,以及b1,b2中至少其一)上看不到相关网站的访问日志.(这类错误和cloudflare包装的页面(通常是520+的错误码)有所不同.

> 无论你使用的是openresty还是nginx,如果是通过宝塔安装的,那么宝塔有一个默认vhost(配置文件对应于`0.default.conf`);
>
> 里面定义了默认返回页面是`/www/server/nginx/html/index.html`,这里的`index.html`是一个硬编码的404页面,实际上用户的请求如果命中返回的是200,只是html原码里写着404(模仿nginx 404页面),这有误导性.可以通过`curl -I <url> `来查验.
>
> ```bash
> #( 06/02/26@ 8:38AM )( root@s3 ):/www/server/nginx/html
>    nl index.html
>      1  <html>
>      2  <head><title>404 Not Found</title></head>
>      3  <body>
>      4  <center><h1>404 Not Found</h1></center>
>      5  <hr><center>nginx</center>
>      6  </body>
>      7  </html>
> ```
>
> 

这种情况下建议:

- 检查ssl加密模式(通常设置为灵活.)
- 仔细对比同批迁移的站点中正常的网站域名的dns ip配置是否和这些有问题的域名dns ip一致.(如果ip指向错误的较多,建议使用上述脚本指定白名单的方式修改比较方便.)

> 如果其他页面404(nginx),但是可以看到robots.txt(内容不是你设置的),那么极有可能是ip指向和迁移到的新服务器ip不匹配.

> 注意,如果用户为例排查bug暂停了网站(例如宝塔中的网站暂停功能),在恢复正确ip解析后也可能遇到403错误,
>
> 这类错误,通常是ip指向正确,但是看日志的状态码可能是200这类成功状态码,但观察字节数可以发现异常.

注意修改完ip后,不一定可以立即生效,但是通常在几分钟内就可以生效.另外

- robots.txt这类特殊路径通常可以较早反映变化,这可能是cf缓存(但是观察日志可能不会立即看到相应的日志)
- 经验表明,刷新网站复查变换时,建议使用`ctrl+F5`,甚至更换浏览器或ip后重试,否则可能因为浏览器缓存问题而没有正确反映最新情况.

### 收尾

让符号链接方式安装的插件能够正常工作:

```bash
bash /www/sh/update_user_ini.sh
```

导入(迁移)任务结束后,检查网站包组的存放目录;

#### 批量移动包到指定目录

合并备份服务器中的备份包(合并前确保已经所有站都迁移完毕,否则后续还要重新挑选未迁移的站)

```bash
# 移动yxj的网站备份目录(从s4->s1)
merge_dir -u yxj ./s4 ./s1 deployed
```

> 函数`merge_dir`定义在`shell_utils.sh`中;也可以自己编写bash片段移动

#### vhost 配置更新

> 例如我要从df_server1移动一批站到df_server3,则执行后者(df_server3)的nginx vhost配置更新

```bash
 Update-NginxVhostOnHost -HostName $env:DF_SERVER3 -FromTable $desktop/table-s3.conf -Verbose
```

### 限流配置

服务器迁移后,限流等反爬配置通常会丢失,强烈建议根据`nginx_conf`目录下的文档[Readme@nginx_conf@Nginx配置总说明文档 .md](nginx_conf/docs/Readme@nginx_conf@Nginx配置总说明文档.md)中的配置文档中的流程逐步核对,恢复限流.

#### 站点检查

无论是采用什么方案,迁移部署完后都要检查是否可以正常打开,尤其是过渡并发部署导致的一些潜在问题.

检查前,可以将原服务器上相关网站根目录的父目录(甚至祖先目录)重命名,然后观察迁移后的站是否可以访问,防止访问到旧服务器上的网站版本.

可能出现的故障:

- 数据库链接失败(可能是因为`wp-config.php`修改代码在大量并发解压部署中不够稳健)
- 如果部分站点迁移后异常卡顿,可以考虑重启数据库服务

#### 清理备份包

通常如果迁移完毕的站都能够访问了,就可以移除掉这个目录,避免占用大量空间(备份服务器中的包组依然留着);

并且,更具需要(迁移变更后),对备份服务器中的被迁移的目录做修正,比如`a`服务器上的站迁移到`b`那么`a`备份目录应该合并到`b`中

考虑到备份目录中依然保留各个人员的目录,为了结构的一致性,可以使用如下脚本进行合并更正迁移后的备份目录

> 实际操作中,可能不是整个服务器迁移(比如可能仅迁移服务器`a`中的`user1`的网站到`b`,那么只需要更正一个目录即可,这种情况下也可以考虑手动移动,也简单)
>
> 如果是多个用户目录甚至整个服务器迁移,则优先考虑脚本的方式;

## 备份服务器之间的迁移

假设backsrv1要迁移到backsrv2,则可以按照如下流程:

将代码克隆到新的backsrv2服务器上(主要为了获取关键脚本`/www/sh/remote_rsync.sh`,此脚本主要是对`rsync`的一个简单包装,便于调用)

配置新备份服务器backsrv2向backsrv1的免密ssh key登录

> ssh-keygen -t ed25519 
>
> ssh-copy-id ....

准备目录和传输路径:

> 对于对硬盘服务器,尤其是宝塔用户,可能习惯使用`/www/wwwroot/`,如果`/www/wwwroot`是位于小硬盘上,可以通过符号链接到大硬盘上的某个目录:
>
> ```bash
> mv /www/wwwroot /www/wwwroot.bak
> ln -s -T /data /www/wwwroot -vf
> ```
>
> 

运行传输命令:(通过`bash /www/sh/remote_rsync.sh -h`获取使用帮助和选项说明.)

```bash
例如:
bash /www/sh/remote_rsync.sh -r <remote_ip> -p /www/wwwroot/xcx -l /data/xcx
```

### 生产服务器对接新备份服务器

更换新服务器(`backsrv2`),生产服务器由于需要每天推送新内容(主要通过rsync),也需要一起更新ssh凭据

- 逐个登录生产服务器,使用`ssh-copy-id`命令推送公钥到`backsrv2`;

  > `ssh-copy-id -i ~/.ssh/id_ed25519.pub remote_user@backsrv2`

- 逐个更改定时任务中的备份服务器`ip`;(例如crontab用户执行`crontab -e`)

注意,每个生产服务器更改完cron中的任务后,手动验证对应的备份命令行能否工作;

```bash
crontab -l |grep backup
# 或
crontab -l |grep backup|sed 's/.*bash/bash/'

```

## 手动添加少量网站

通常也可以按照平时批量添加的方式添加少量网站;

但是如果网站的包是从已有的站克隆(导出),则需要调整备份包的位置使其符合平时约定的规范

或者使用专门的解压命令行参数(旧网站的域名假设绑定为`old.com`,使用`-N`指定新站域名`new.com`)

```bash
bash   /deploy.sh --user-dir Bsite -K --ssp "" -n old.com -N new.com
```

