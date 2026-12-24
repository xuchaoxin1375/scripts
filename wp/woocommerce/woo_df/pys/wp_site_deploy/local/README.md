# wp_site_local — 本地批量建站阶段（Python 主实现）

本地批量 WordPress 建站的 Python 阶段入口：不依赖 PowerShell，直接调用本机
`mysql` / `mysqldump` / `nginx` / `zstd` 等程序完成模板复制、配置、数据库、
nginx/hosts、配套命令生成、清理与打包。PowerShell 的
`Deploy-WpSitesLocal`、`Remove-WpSitesLocal`、`Get-WpSitePacks`、
`Confirm-WpEnvironment` 等命令已改为薄包装，业务逻辑只维护本目录一份。

## 范围与边界

- 只处理本地建站链路：模板复制、插件移除、`wp-config.php`、robots、nginx、
  hosts、MySQL、清理与打包。
- 服务端数据部署仍由 `sh/deploy_wp_full.sh` 等服务端 bash 脚本执行；线上批量
  开通仍由 `deploy_wpsitesonline.py` / `wp_site_stage.py` 负责。
- Windows 小皮/phpstudy 环境为首期验收环境；代码按跨平台结构编写，Linux 本地
  建站不作为首期范围。
- MySQL 密码不进入命令行参数、默认参数或仓库：读取环境变量
  `MySqlKey_LOCAL`（兼容 `DF_MysqlKey`）。

## 调用结构

```mermaid
flowchart LR
    PS["PowerShell 薄包装<br/>Deploy-WpSitesLocal / Remove-WpSitesLocal<br/>Get-WpSitePacks / Confirm-WpEnvironment<br/>Update-WpSitesRobots / Update-WpUrl / Update-WpTitle"] --> CLI["wp_site_local.py<br/>preflight / build / clean / package<br/>robots / db-url / db-title"]
    CLI --> LOCAL["wp_site_deploy/local/<br/>config · runtime · mysql · build · package · robots"]
    LOCAL --> DB["mysql / mysqldump"]
    LOCAL --> NG["nginx / xp.cn_cgi"]
    LOCAL --> FS["模板、站点目录、nginx vhost、hosts"]
    LOCAL --> PACK["zip / tar / 7z / lz4 / zstd"]
    LOCAL -.-> SH["远端部署仍由 sh/deploy_wp_full.sh 等执行"]
```

## 快速开始

以下命令在任意目录执行，`$pys` 指仓库的 `wp/woocommerce/woo_df/pys` 目录：

```shell
python $pys/wp_site_local.py preflight --table /path/to/table.csv
python $pys/wp_site_local.py build --table /path/to/table.csv
python $pys/wp_site_local.py build --table /path/to/table.csv --dry-run
python $pys/wp_site_local.py clean --table /path/to/table.csv
python $pys/wp_site_local.py clean --table /path/to/table.csv --execute
python $pys/wp_site_local.py package --site-dir /path/to/site --mode zstd
```

PowerShell 包装入口保持原命令名，可继续使用补全和帮助（本地建站与清理命令支持 `-TableConfig` 透传，预检命令支持 `-Table` 与 `-TableConfig`）：

```powershell
Deploy-WpSitesLocal -Table /path/to/table.csv
Deploy-WpSitesLocal -Table /path/to/table.csv -TableConfig /path/to/site_table.json -WhatIf
Remove-WpSitesLocal -Table /path/to/table.csv -TableConfig /path/to/site_table.json -WhatIf
Get-WpSitePacks -SiteDirecotry /path/to/site -Mode zstd
Confirm-WpEnvironment -Table /path/to/table.csv -TableConfig /path/to/site_table.json -NoMysqlCheck
Confirm-WpEnvironment
```

## 子命令

| 子命令 | 作用 | 写入行为 |
| --- | --- | --- |
| `preflight` | 检查目录、模板与 SQL、nginx 模板/二进制、MySQL 连接 | 只读 |
| `build` | 按主表批量本地建站 | 默认写入；`--dry-run` 仅输出计划 |
| `clean` | 删除站点目录、同名数据库、无效 vhost 与 hosts 映射 | 默认预览；`--execute` 才写入 |
| `package` | 导出数据库并压缩站点目录与 SQL 文件 | 默认写入；`--dry-run` 仅输出计划 |
| `robots` | 重写单个 `robots.txt` 的三条 Sitemap | 写入目标文件 |
| `db-url` | 更新 `wp_options` 的 `home`/`siteurl` | 写入数据库 |
| `db-title` | 更新 `wp_options` 的 `blogname` | 写入数据库 |

`build` 的步骤可用 `--steps` / `--skip-steps` 控制（逗号分隔）：
`copy`、`plugins`、`config`、`robots`、`web`、`scripts`、`db`、`hosts`、`reload`。
默认按上述顺序执行全部步骤；`reload` 在批次末尾执行一次。只选择 `db` 等步骤时
不会启动 nginx 或复制模板。

`build` 的 `--script-format` 支持 `txt`（默认，在站点目录生成
`scripts_YYYYMMDD.txt` 配套命令）和 `none`（不生成）。

## 配置与优先级

优先级从高到低：命令行显式参数 > 环境变量 > `deploy_defaults.json` 的 `local`
节 > 内置默认值。常用环境变量：

| 环境变量 | 对应配置 | 说明 |
| --- | --- | --- |
| `WP_TEMPLATES_DIR` / `WP_SITES_DIR` | `templates_dir` | 模板站总目录；默认 `C:/sites/wp_sites` |
| `MY_WP_SITES_DIR` | `sites_dir` | 本地站点总目录；默认桌面 `my_wp_sites` |
| `WP_BASE_SQLS_DIR` | `sql_dir` | 模板 SQL 目录；默认 `<templates_dir>/base_sqls` |
| `DATA_OUTPUT_DIR` | `csv_dir` | CSV 分配目录；默认桌面 `data_output` |
| `WP_PACK_OUTPUT_DIR` | `output_dir` | 打包输出目录；默认桌面 |
| `NGINX_HOME` / `nginx_home` | `nginx_home` | nginx 安装目录 |
| `nginx_conf_dir` / `nginx_vhosts_dir` / `nginx_conf` | 对应字段 | nginx 配置目录、vhosts 目录与主配置 |
| `CgiPort` | `cgi_port` | php-cgi 监听端口 |
| `PHPSTUDY_HOME` / `php_home` | `xp_cgi_path` / `php_cgi_path` | 小皮 CGI 与 php-cgi 路径 |
| `MySqlKey_LOCAL`（兼容 `DF_MysqlKey`） | 不写入配置 | MySQL 密码 |
| `WP_HOSTS_FILE` | `hosts_file` | 自定义 hosts 文件（测试或隔离环境） |
| `WP_ARCHIVE_MODE` / `WP_ARCHIVE_THREADS` / `WP_ARCHIVE_LEVEL` | 打包默认值 | `package` 默认模式、线程数与压缩级别 |

主表沿用统一建站主表解析（`wp_site_table.py` / `site_table.py`，默认英文表头并兼容中文别名），本地建站
使用 `domain`、`template`、`title`、`remove_mall` 等字段，忽略线上专用列。

## 各步骤行为

- `copy`：目标目录存在时删除重建，再复制模板目录内容到 `<sites_dir>/<domain>`。
- `plugins`：`限制品类等级` 为 1 时删除 `wp-content/plugins/mallpay` 与 `xpaid_pay`。
- `config`：更新 `wp-config.php` 的 `DB_NAME` 与 `DB_PASSWORD` 定义；保留 BOM 与其余内容。
- `robots`：移除已有 `Sitemap:` 行，按当前域名追加三条 Sitemap，其余规则与空行保留；
  输出 UTF-8 无 BOM、LF，重复执行结果一致。
- `web`：复制仓库/配置的 `nginx.htaccess` 到站点目录；按 vhost 模板替换
  `domain.com` 与 `CgiPort`，写入 `<vhosts_dir>/<domain>_80.conf`。
- `scripts`：创建 `<csv_dir>/<domain>`，生成或追加配套命令文件；命令全部使用
  Python 入口，不再依赖 PowerShell 命令。
- `db`：确保数据库存在，导入 `<sql_dir>/<template>.sql`，重写 `home`/`siteurl`
  为 `http://<domain>`，更新 `blogname` 为网站标题。
- `hosts`：在 hosts 文件写入（或确认）`127.0.0.1 <domain>`。
- `reload`：重载 nginx；`--force` 时停止并重启 nginx。

模板缺少 `wp-config.php` 时，`config`/`robots`/`web`/`scripts` 会跳过并记入错误，
`db` 与 `hosts` 仍会继续执行，与原有行为边界一致。

## 清理性能与工具取舍

`clean --execute` 当前按主表逐个域名串行执行：先用 `shutil.rmtree` 删除站点目录，确认目录不存在后再启动一次 `mysql` 执行 `DROP DATABASE IF EXISTS`。hosts 和 nginx vhost 在全部站点处理完后统一扫描、一次写回，不按域名重复读写。单个站点删除失败（例如文件被 PHP/nginx 占用）会记录错误并保留对应数据库，不会静默吞掉失败。

在本机临时目录用约 3 万个 256 字节小文件（模拟大量上传图片）对比删除方式的耗时，结果如下：

| 方式 | 耗时 | 说明 |
| --- | --- | --- |
| Python `shutil.rmtree` | 约 1.9 s | 文件与站点根目录一并删除 |
| `cmd /c rd /s /q` | 约 2.4 s | 文件与站点根目录一并删除 |
| `robocopy` 空目录 `/MIR` | 约 6.9 s | 文件删除后仍保留站点根目录，需再删除根目录 |
| `robocopy` 空目录 `/MIR` 加 `/MT:16` | 约 7.0 s | `/MT` 主要作用于复制阶段，对删除基本无收益 |
| `robocopy` 空目录 `/PURGE` | 约 7.1 s | 与 `/MIR` 耗时相近 |

以上为单机实测的数量级，实际耗时受磁盘性能、杀毒软件实时扫描和文件占用影响，相对趋势可用于选型。结论与边界：

- 常规清理使用 `shutil.rmtree`：在本机对比中最快，直接调用系统删除接口，出错会抛出异常并写入清理结果。PowerShell 的 `Remove-Item -Recurse` 通过文件系统提供程序逐项遍历，且常用 `-ErrorAction SilentlyContinue` 会静默忽略删除错误，因此不作为主删除路径。
- **不把 Robocopy 作为默认加速手段**：本机实测中它反而慢数倍，并且会留下目标根目录。只有遇到超过 260 个字符的超长路径或普通删除失败时，才适合作为回退方案。接入时必须以独立空目录为源、精确校验目标站点目录并加 `/XJ` 避免跟随目录联接或符号链接；当前实现尚未接入该回退。
- Robocopy 使用空目录镜像删除时，退出码 `0` 至 `7` 都属于成功区间，删除额外文件通常返回 `2`，不能按普通命令的非零退出码直接判失败。

### Robocopy 日志对耗时的影响

在相同约 3 万文件负载上测试 `/LOG:<日志文件>`：不启用日志约 6.7–7.6 s；启用 `/LOG:` 约 3.0–3.4 s，加 `/MT:16` 仍在约 3.4 s 量级，日志文件约 4 MB。顺序写入日志不是删除瓶颈；本机测试中启用日志反而更快，推测与 Robocopy 未启用日志时的输出处理路径有关，未进一步验证内部原因。实际使用注意：

- 自动化脚本直接用 `/LOG:/path/to/logs/robocopy.log` 保存日志即可；不需要回显到控制台时不要加 `/TEE`，减少交互式控制台输出开销。
- `/LOG:` 默认覆盖同名日志，追加使用 `/LOG+:`；长期运行应控制日志目录大小或按批次归档。
- 删除日志随文件数增长，数万文件为 MB 级，建议放在仓库外的日志目录（例如 `deploy_results/logs/`）。

### 数据量与后续优化

数据库特别大时，清理时间主要消耗在 MySQL 服务端执行 `DROP DATABASE`（逐表删除与数据文件清理），客户端使用 PowerShell 还是 Python 差别很小。当前 `clean` 每个数据库启动一次 `mysql` 客户端；站点数量多时，可考虑把多个 `DROP DATABASE` 合并到一次 `mysql` 会话中，并为多站点目录删除增加有上限的并发。磁盘读写、杀毒软件实时扫描以及 PHP/nginx 进程占用通常比更换删除命令影响更大，优化前应先在真实站点上测量基线。上述数据库合并与多站点并发尚未实现。

## 预检与失败处理

`preflight` 检查模板目录、每个域名的模板目录与 SQL、nginx 配置目录/vhosts 目录/
模板、nginx/mysql/mysqldump 可执行文件、php-cgi 路径（配置了 `CgiPort` 时）、
MySQL 连接；不会启动服务或写入文件。`build` 开始前会校验模板与 SQL 等输入，
单个域名步骤失败会记录到行结果并继续处理其他域名；结果 CSV 可用 `--result-csv`
输出，日志可用 `--log-file` 指向 `deploy_results/logs/` 等专门目录。

## 相关文档

- [本地建站环境依赖和流程说明](../../Readme@本地建站环境依赖和流程说明.md)
- [Deploy-WpSitesLocal 说明](../../../ReadMe@Deploy-WpSitesLocal.md)
- [统一建站表适配与工作流设计](../../Readme@统一建站表适配与工作流设计.md)
- [robots.txt 模板与 Sitemap 更新](../../../sh/Readme@deploy_wp_full.md)
