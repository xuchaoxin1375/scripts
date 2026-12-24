[toc]





## 本地wordpress站点批量复制🎈

- 这包括网站根目录的复制,模板数据库的导入以及配置文件的修改,使用的服务器是nginx(1.25版本,其他版本类似,但是要改个别地方) (apache暂不支持)
- 本地建站逻辑已由 Python 入口 `wp_site_local.py`（包 `wp_site_deploy/local/`）实现；`Deploy-WpSitesLocal`、`Remove-WpSitesLocal`、`Get-WpSitePacks`、`Confirm-WpEnvironment` 为 PowerShell 薄包装，负责交互、参数补全和转发，不再维护独立业务逻辑。直接使用 Python 或 PowerShell 命令均可，完整参数与配置见 [本地建站阶段说明](pys/wp_site_deploy/local/README.md)。

### 模板中的nginx.htaccess检查

- 通常这个文件是模板中自带的,但是如果你的模板站能够打开首页但是进入不了shop,或菜单页面或者任何产品详情页面,则应该是伪静态的配置问题

- 对于采用nginx作为服务器的情况,目前我们的做法是在站点根目录中放置包含以下内容的`nginx.htaccess`的文件

  ```bash
  location / {
      try_files $uri $uri/ /index.php?$args;
  }
  ```

  

### 模板中的 robots.txt 检查

- 模板站根目录的 `robots.txt` 使用 [标准模板](sh/robots.txt)，仅含 ASCII 英文规则，不要预先写入 `Sitemap` 行或中文。
- 本地建站复制模板后，在目标站点目录存在 `wp-config.php` 时由 Python 建站阶段（或 `Update-WpSitesRobots` 的 Python 实现）按当前域名重写三条 Sitemap，并移除已有的 `Sitemap:` 行；服务端解压部署时会按最终域名执行同样的 Sitemap 重写。缺少 `wp-config.php` 时本地不会执行该步骤，需要先补齐站点结构。模板策略、修改环节与配置边界见 [robots.txt 模板与 Sitemap 更新](sh/Readme@deploy_wp_full.md)。
- 站点后续在服务端改用新域名重新部署时，自动更新范围、旧域名残留检查与清理步骤见 [域名更换部署与旧域名清理](sh/Readme@deploy_wp_full.md)。

### 配置环境

查看环境变量配置文档 [Readme@Env.md](Readme@Env.md) ,将尚未配置的命令行修改成用户自己的实际情况,然后分别执行,这样可以让命令的调用更加简单,少写许多参数

批量复制站点可直接用 Python（不依赖 PowerShell），也可使用保留原命令名的 PowerShell 薄包装获得补全与帮助体验：

```powershell
python $pys/wp_site_local.py build --table /path/to/table.csv
```

```powershell
Deploy-WpSitesLocal -Table /path/to/table.csv
```

默认模板目录、站点目录、nginx 与 MySQL 配置由命令行显式参数、环境变量、`deploy_configs/deploy_defaults.json` 的 `local` 节和内置默认值依次解析；MySQL 密码从环境变量 `MySqlKey_LOCAL` 读取。建站主表必须通过 `-Table` / `--table` 显式指定，旧无表头 `my_table.conf` 不再支持。

运行结束后会在站点目录（默认桌面 `my_wp_sites`）生成 `scripts_YYYYMMDD.txt` 配套命令文件（每条命令均为 Python 入口，可用 `--script-format none` 关闭），同时创建 `data_output` 下的域名目录。

常用 Python 阶段命令：

```powershell
python $pys/wp_site_local.py preflight --table /path/to/table.csv
python $pys/wp_site_local.py build --table /path/to/table.csv --dry-run
python $pys/wp_site_local.py build --table /path/to/table.csv --steps db,hosts
python $pys/wp_site_local.py clean --table /path/to/table.csv
python $pys/wp_site_local.py clean --table /path/to/table.csv --execute
python $pys/wp_site_local.py package --site-dir /path/to/site --mode zstd
```

PowerShell 常用命令保留原名称（`Deploy-WpSitesLocal`、`Remove-WpSitesLocal` 与 `Confirm-WpEnvironment` 已同步 `-TableConfig`，预检还支持 `-Table`）：

```powershell
Deploy-WpSitesLocal -Table /path/to/table.csv
Deploy-WpSitesLocal -Table /path/to/table.csv -TableConfig /path/to/site_table.json -WhatIf
Remove-WpSitesLocal -Table /path/to/table.csv -WhatIf
Confirm-WpEnvironment -Table /path/to/table.csv -TableConfig /path/to/site_table.json -NoMysqlCheck
Get-WpSitePacks -SiteDirecotry /path/to/site -Mode zstd
Confirm-WpEnvironment
```

完整参数、步骤控制、配置优先级与行为边界见 [本地建站阶段说明](pys/wp_site_deploy/local/README.md) 与 `help Deploy-WpSitesLocal`。

### FAQ

理论上使用本文提供的批量部署脚本,部署结束后,就可以直接访问站点(旨在尽可能绕开小皮实现批量本地建站)

- 如果不行,先尝试重启小皮中的`nginx`服务,如果有报错的根据提示解决报错(通常是某个站由于被移动或者删除而其配置找不到了,导致不能顺利重启服务),然后新开一个浏览器隐私模式,用http链接访问本地网站
- 如果还是不行,可以考虑重置小皮的nginx配置为默认配置,然后重试
- 最后如果还是不行,暂退一步,用小皮普通的建站方法,即根据网站根目录创建对应的网站,然后重试访问本地网站