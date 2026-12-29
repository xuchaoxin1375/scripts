# 批量建站配置模板

本目录是随仓库分发的批量建站配置模板，所有凭据与个人路径均为占位内容。首次使用时将所需文件复制到本机 `deploy_configs/`（默认 `%USERPROFILE%/Desktop/deploy_configs`，可用 `DEPLOY_CONFIGS` 覆盖），再按本机环境替换占位内容；真实配置不要提交到仓库。

## 模板清单

| 文件 | 用途 | 必填与说明 |
| --- | --- | --- |
| `sites_template.csv` | 统一建站主表 | 英文表头 UTF-8 BOM 示例；也可从 Excel 保存为 CSV UTF-8 或 GB2312/GBK/GB18030，或带 BOM 的 UTF-16/UTF-32 Unicode 文本 |
| `deploy_defaults.json` | 统一部署默认参数 | 默认表路径、CF 账号、并发、代理、结果/日志目录与本地建站参数；相对路径按本文件所在目录解析；可选字段留空按未配置回退并警告，`deploy.cf_account` 可留空以仅使用主表 `CF账号` 列 |
| `site_table.json` | 表头与域名商别名配置 | `columns` 把自定义表头映射到 9 个规范字段；`registrars` 把注册商别名映射到适配器标识；可选，只需保留要补充或覆盖的项 |
| `cf_config.csv` | Cloudflare 账号配置 | 兼容 `.xlsx`/`.xls` 与旧版 `cf_config.json`；此目录中的模板文件名为 `cf_config_accounts.csv`，复制时改名为 `cf_config.csv` |
| `cf_config_accounts.csv` | Cloudflare 账号 CSV 示例 | 由模板复制为本地 `cf_config.csv` 后填写账号与 API 凭据 |
| `cf_config.json` | Cloudflare 默认参数 | `ssl_mode`、`security_mode`、`default_forward_email`，不放账号密钥 |
| `feishu_config.csv` | 飞书自建应用与默认目标表配置 | 单行 CSV：`app_id`、`app_secret`、`base_url`、`spreadsheet_url`、`spreadsheet_token`、`sheet_id`、`sheet_name`、`status_column`、`pending_value`、`result_column`、`time_column`、`notes`；复制为本地 `deploy_configs/feishu_config.csv` 后填写真实值；`spreadsheet_url` 优先于 `spreadsheet_token`，`sheet_id` 优先于 `sheet_name`；凭据不要提交仓库 |
| `servers.csv` | 服务器与反代服务器配置（推荐） | 全量宽表，`type` 列区分 `server`/`vps`（不含默认参数），复制为本地 `deploy_configs/servers.csv` 后替换全部示例值；默认参数放在 `deploy_defaults.json`、`cf_config.json` 等 JSON 配置中 |
| `server_config.json` | 旧版服务器配置 JSON（兼容） | `servers` 与 `vps.vps_set` 骨架；Python 批量建站优先读取 `servers.csv`，仅在缺少 CSV 或显式指定 `.json` 时回退本文件，PowerShell 模块仍读取本文件 |
| `SpiderTeam.json` | 人员到目录名映射 | 键为人员名，值为站点目录名；保留 `DFTableStructure` 字段 |
| `spaceship_config.json` | Spaceship 旧版多账号配置 | 新配置优先使用 `domain_accounts/spaceship.csv` |
| `google_account.json` | Google 账号占位配置 | 供其他 Google 相关脚本使用，与批量建站主流程独立 |
| `proxy.ini` | 代理端口示例 | 与部署默认参数中的代理配置独立 |
| `domain_accounts/hostinger.csv` | Hostinger 账号配置 | 列 `account,password,api_token` |
| `domain_accounts/namesilo.csv` | NameSilo 账号配置 | 列 `account,password,api_key` |
| `domain_accounts/openprovider.csv` | OpenProvider 账号配置 | 列 `account,password,endpoint,api_token`；用户名密码与 Token 二选一 |
| `domain_accounts/ultahost.csv` | Ultahost 账号配置 | 列 `account,password,api_key` |
| `domain_accounts/wix.csv` | Wix 账号配置 | 列 `account,password,api_key,account_id,domains`；`password` 与 `domains` 可选/忽略，`domains` 不参与同步 |
| `domain_accounts/spaceship.csv` | Spaceship 账号配置 | 列 `account,api_key,api_secret` |

## 使用方式

- 最少只需要 `sites_template.csv` 改名或另存为实际主表，并复制 `deploy_defaults.json` 与 `servers.csv`；需要自动修改 NS 时再配置 `domain_accounts/` 或 Cloudflare 账号配置。
- 使用 `wp_site_feishu.py` 时把 `feishu_config.csv` 复制到本地 `deploy_configs/feishu_config.csv` 并填写应用凭据和默认目标表；环境变量 `FEISHU_APP_ID`、`FEISHU_APP_SECRET` 优先于配置文件中的凭据，`--no-feishu-config` 可忽略配置文件。
- `servers.csv` 一行一个服务器条目：`type=server` 为后端服务器，`type=vps` 为独立反代服务器（不接受 `default` 行）；默认参数与全局 Cloudflare 参数放在 `deploy_defaults.json`、`cf_config.json` 或旧版 `server_config.json` 的 `default` 节；`ips` 列有多个 IP 时用分号 `;` 或逗号 `,` 分隔；完整列说明与兼容规则见 [wp_site_deploy/README.md](../../wp/woocommerce/woo_df/pys/wp_site_deploy/README.md) 的“服务器配置”章节。
- 旧的 `server_config.json` 仅作兼容回退：Python 批量建站自动发现时优先使用 `deploy_configs/servers.csv`，找不到时才读取 `deploy_configs/server_config.json`；显式 `--server-config` 可按扩展名指定 `.csv` 或 `.json`。同时使用 PowerShell 模块时请保持两份配置一致。
- 表头别名只需在 `site_table.json` 中写入新增项，例如 `{"columns": {"反代ip": "reverse_server"}, "registrars": {"我的商": "spaceship"}}`；内置英文与中文别名继续生效，无需重复声明。
- 显式路径参数优先于本目录模板：`--table-config` / `-TableConfig` 高于 `deploy_defaults.json` 的 `paths.table_config`，再回退 `deploy_configs/site_table.json`，最后使用内置别名。
- 本目录中的文件只作为模板与骨架，不要直接填入真实凭据后提交；本机修改请放在本地 `deploy_configs/` 或自己的私密配置仓库。
