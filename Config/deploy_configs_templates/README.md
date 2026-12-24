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
| `server_config.json` | 服务器与反代服务器配置 | `servers` 与 `vps.vps_set` 骨架，替换所有占位值 |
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

- 最少只需要 `sites_template.csv` 改名或另存为实际主表，并复制 `deploy_defaults.json` 与 `server_config.json`；需要自动修改 NS 时再配置 `domain_accounts/` 或 Cloudflare 账号配置。
- 表头别名只需在 `site_table.json` 中写入新增项，例如 `{"columns": {"反代ip": "reverse_server"}, "registrars": {"我的商": "spaceship"}}`；内置英文与中文别名继续生效，无需重复声明。
- 显式路径参数优先于本目录模板：`--table-config` / `-TableConfig` 高于 `deploy_defaults.json` 的 `paths.table_config`，再回退 `deploy_configs/site_table.json`，最后使用内置别名。
- 本目录中的文件只作为模板与骨架，不要直接填入真实凭据后提交；本机修改请放在本地 `deploy_configs/` 或自己的私密配置仓库。
