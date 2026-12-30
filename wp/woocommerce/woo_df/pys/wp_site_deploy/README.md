# wp_site_deploy — Deploy-WpSitesOnline 的 Python 主实现

本包把原先由 PowerShell 编排的批量建站上线流程收敛为 Python 主实现：读取域名表与配置，把域名加入指定 Cloudflare 账号，写 DNS 记录与 NS 结果表，通过 API 域名商适配器更新 nameservers（内置 Spaceship、Hostinger、NameSilo、OpenProvider、Ultahost、Wix），在宝塔创建空站并写入 WordPress 伪静态，维护反代 `routes.map` 与目标机 nginx，最后等待 Cloudflare 激活并输出结果 CSV。

流程总览、已接入域名商、无 API 人工流程与适配器接入约定见 [批量建站总览](../Readme@批量建站总览.md)；只需要重跑单个环节时使用 `wp_site_stage.py`，见下方“独立阶段执行”。

阶段顺序可概括为：

```mermaid
flowchart TB
    A["本地解析与预检"] --> B["读取现有 zone<br>校验凭据"]
    B --> C["后台上传更新<br>routes.map"]
    B --> D["创建或复用 zone<br>写 DNS 与 NS 表"]
    D --> P["并行执行<br>NS / provision<br>宝塔建站"]
    C --> E["等待 routes 后<br>维护目标机 nginx"]
    P --> E
    E --> W["等待 CF 激活<br>补配邮箱转发"]
    W --> F["结果 CSV 与汇总"]
```

图中并行阶段由独立线程池同时执行；任一阶段失败会记录到结果字段与汇总，但不会阻断其余已开始的阶段。`routes.map` 上传在 CF 凭据校验通过后后台启动，与 CF zone/DNS 和三个并行阶段重叠；并行阶段结束并等待 routes 后台上传完成后，才维护目标机 nginx、等待 CF 激活并补配邮箱转发。完整的并行与串行依赖分类见 [批量建站总览](../Readme@批量建站总览.md) 的“并行与串行依赖”。

当前仓库中的 PowerShell 命令 `Deploy-WpSitesOnline` 是调用本包的薄包装，保留原命令名与部分参数；完整能力以 Python CLI 为准。原独立 PowerShell 实现不在当前仓库版本中；是否长期保留包装入口或恢复新旧实现共存，需要在验收 Python 主实现后由用户明确确认。

## 范围与边界

本流程覆盖：

- 读取域名表、服务器配置、Cloudflare 配置、API 域名商配置（内置 Spaceship、Hostinger、NameSilo、OpenProvider、Ultahost、Wix）和人员映射；
- 在指定 Cloudflare 账号中创建或复用 zone，按每行解析出的入口目标写入 `@`、`www` 的 DNS 记录（默认不写泛解析 `*`；需要时显式加 `--include-wildcard`），并取回 CF 分配的 NS；
- 通过 API 域名商适配器更新域名 nameservers；未被任何已配置适配器管理的域名记为 `ns_action=manual` 并记录 `ns_manual_reason`，存在手动待办时自动生成 `<结果名>-manual-ns.csv`，也可通过 `--skip-ns` 跳过自动更新并配合手动修改 NS；
- 通过 API 域名商适配器检查 DNSSEC 状态（当前 OpenProvider）并在显式 `--disable` 时幂等关闭；NS 阶段对 OpenProvider 启用或未知 DNSSEC 默认阻止改 NS，`--allow-dnssec-risk` 可显式放行；
- 执行 Cloudflare provision：DNS 幂等补齐、SSL 模式、基础安全、免费加速，以及可行时的网站域名邮箱转发；
- 通过宝塔 API 创建空站点并写入 WordPress 伪静态；
- 按独立反代目标生成并合并 `routes.map`、上传站点表并维护目标机 nginx；
- 等待 Cloudflare zone 激活，写出结构化结果 CSV。

本流程不覆盖：

- 网站数据上传、解压、部署（通常由 SFTP 和服务器侧脚本另行处理）；
- Cloudflare 证书签发状态查询与等待，以及更换 Cloudflare 账号的自动化迁移；
- 未接入 API 适配器的域名商控制台中的 NS 修改（由用户手动操作）；
- DNSSEC 重新开启、DNSKEY 编辑、Cloudflare 侧 DNSSEC 配置，以及等待 DS 缓存过期的自动轮询；
- Cloudflare 投诉通知邮件的接收与归档（见 [Cloudflare 域名配置说明](../ReadMe@Cloudflare域名配置@SSL@邮箱转发与投诉邮件.md) 中的区别说明）。

实现边界：

- 本地编排、Cloudflare / API 域名商适配器 / 宝塔 API 调用、域名表解析与结果输出均为 Python，不依赖 PowerShell；新增 API 域名商按 [域名商适配器开发约定](registrars/README.md) 扩展。
- SSH 与 SCP 通过本机 `ssh`、`scp` 命令执行，需要 OpenSSH 客户端与公钥登录。
- 目标机 nginx 维护仍执行现有远端脚本（`update_nginx_vhosts_conf.sh`、`update_nginx_vhosts_log_format.sh`、`update_user_ini.sh`、`maintain_nginx_vhosts.py` 与 `nginx -t && nginx -s reload`），反代合并执行 `merge_routes_map.sh`；因此远端仍需具备仓库脚本、`python3`/`pandas` 与 nginx 环境，不是单文件自包含部署。

## 快速开始

`$pys` 指仓库的 `wp/woocommerce/woo_df/pys` 目录，可在 shell 中配置该变量以简化绝对路径。`deploy_wpsitesonline.py` 会把包目录加入 `sys.path`，因此使用 `python $pys/deploy_wpsitesonline.py` 可以从任意工作目录运行：

```powershell
python $pys/wp_site_table.py validate --table /path/to/table.csv
python $pys/wp_site_table.py --help
python $pys/deploy_wpsitesonline.py --help
python $pys/deploy_wpsitesonline.py --cf-account account2 `
  --table /path/to/table.csv

# 只解析本地配置并生成 routes.map，不联网、不写远端
python $pys/deploy_wpsitesonline.py --cf-account account2 `
  --table /path/to/table.csv --local-debug
```

统一建站主表路径通过 `--table` 显式传入，或在统一部署默认参数 `deploy_defaults.json` 的 `table` 字段配置；后端服务器由主表 `server`/`服务器` 列逐行映射到服务器配置（优先 `servers.csv`，兼容旧版 `server_config.json`），核心独立阶段支持同表多服务器自动分组，显式 `--server` 作为服务器筛选器；完整部署仍要求单服务器表，`--server` 必须与主表一致。可选的 `reverse_server`/`反代服务器` 列按行决定 Cloudflare 入口目标，两种后端工作模式见下文“后端工作模式：基础方案与增强反代”，多服务器分组见 [同表多服务器设计](DESIGN.multi-server-table.md)。

只重跑某个环节时，使用同一目录下的独立阶段入口：

```powershell
python $pys/wp_site_stage.py --help
python $pys/wp_site_stage.py dnssec --ns-table /path/to/domains_nameservers.csv
python $pys/wp_site_stage.py ns --ns-table /path/to/domains_nameservers.csv --dry-run
```

在 Bash 等环境中把续行符换成 `\`，其余参数相同。模块入口 `python -m wp_site_deploy` 要求当前目录是 `$pys` 或已将 `$pys` 加入 `PYTHONPATH`：

```powershell
Set-Location $pys
python -m wp_site_deploy --cf-account account2 `
  --table /path/to/table.csv
```

配置不在默认位置时，可直接显式传入路径：

```powershell
python $pys/deploy_wpsitesonline.py --cf-account account2 `
  --table /path/to/table.csv `
  --server-config /path/to/servers.csv `
  --cf-config /path/to/cf_config.csv `
  --spaceship-config /path/to/spaceship_config.csv `
  --team-json /path/to/SpiderTeam.json
```

直接调用 Python 时不读取 PowerShell 会话变量（如 `$cf_config`、`$spaceship_config`），也不使用 `PYS`、`PYTHON` 环境变量（这两个变量只供 PowerShell 包装定位包目录与解释器）；配置路径按下方“配置发现顺序”解析，或通过命令行参数显式传入。

## 飞书表格待部署队列来源

`wp_site_feishu.py` 把飞书在线表格作为待部署队列来源：读取目标子表最新状态，筛选部署状态等于待部署的全部行，生成本地统一建站主表快照并交给现有完整线上部署流程；部署结束后可按结果 CSV 回写最终状态、结果摘要与时间。完整设计、边界与未覆盖项见 [飞书表格待部署队列接入设计](DESIGN.feishu-table-source.md)，飞书服务区分与 API 说明见 [飞书在线表格自动化说明](../ReadMe@飞书在线表格自动化@服务与API说明.md)。

前置条件：

- 飞书自建应用凭据与默认目标表从本地未提交配置 `deploy_configs/feishu_config.csv` 读取（路径优先级：`--feishu-config` > `FEISHU_CONFIG_PATH` > 默认路径；`--no-feishu-config` 忽略配置文件）；环境变量 `FEISHU_APP_ID`、`FEISHU_APP_SECRET` 优先于配置文件中的凭据。模板见 [feishu_config.csv](../../../../../Config/deploy_configs_templates/feishu_config.csv)，不把真实凭据提交仓库或写入日志；
- 拉取需要应用身份的 `sheets:spreadsheet:readonly`（或等效只读 scope）；自动回写需要应用身份的 `sheets:spreadsheet` 等编辑类 scope，并需要应用对目标文档或知识库节点具备编辑权限；
- 目标子表需包含可识别的建站列（域名等，兼容中文别名与 `site_table.json` 别名配置）和独立的 `部署状态` 列；需要回写时还需 `部署结果`、`部署时间` 列。列名可用参数修改，传入空字符串可关闭对应回写列；
- 服务器配置按 `--server-config`、部署默认参数或自动发现规则加载（优先 `servers.csv`，兼容旧版 `server_config.json`）；`pull` 会校验逐行建站字段、服务器映射与反代目标，CF 账号、人员映射、模板目录等完整部署预检仍由完整部署入口在远端写入前执行。

子命令与写入行为：

| 模式 | 命令 | 读取/写入行为 | 结果与失败表现 |
| --- | --- | --- | --- |
| 配置检查 | `config` | 只读打印配置文件路径、凭据是否已配置（`app_secret` 不显示明文）与生效默认值；不访问飞书 API | 输出配置来源、默认目标表与列名；0=成功，1=配置文件无效 |
| 只读预览 | `pull --dry-run` | 只读取飞书表格并做本地校验，不写快照、不写飞书 | 输出待部署行数、服务器分组与样例域名；0=通过（含无待部署行），1=读取/校验/配置错误 |
| 生成快照 | `pull` | 只读飞书表格，将本轮快照与 manifest 写到仓库外 `deploy_results/feishu/` | 输出快照目录、manifest、每台服务器快照文件与稳定部署记录路径；不修改飞书表格 |
| 回写预览 | `writeback --manifest ... --result ...` | 重新读取当前表格与结果 CSV，只计算回写计划，不写单元格 | 列出计划变更、跳过与冲突；有冲突或错误返回 1 |
| 实际回写 | `writeback ... --apply` | 按配置列批量写入状态、结果摘要与时间，写后重读核对 | 生成 `writeback.json` 回写记录；状态冲突行跳过不覆盖，失败可重跑续写 |
| 编排执行 | `run --url ... -- [完整部署参数]` | 拉取快照 -> 按服务器分组依次调用完整线上部署 -> 默认自动回写 | 完整部署参数放在 `--` 后原样传递；`--no-writeback` 只部署不回写；部署退出码沿用 0/1/3/130，回写失败或冲突返回 1 |

关键行为与边界：

- 配置文件为单行 CSV：`app_id`、`app_secret`、`base_url`、`spreadsheet_url`、`spreadsheet_token`、`sheet_id`、`sheet_name`、`status_column`、`pending_value`、`result_column`、`time_column`、`notes`；`spreadsheet_url` 优先于 `spreadsheet_token`，`sheet_id` 优先于 `sheet_name`。命令行未传 `--url`/`--spreadsheet-token` 时使用配置中的默认目标；未显式传状态/结果/时间列时使用配置列名，配置留空回退内置默认，命令行显式空字符串仍可关闭对应回写列。
- 默认待部署筛选值为 `部署状态 = 待部署`（去除首尾空白后精确匹配）；无待部署行时正常退出且不创建轮次目录。
- 拉取前记录元数据 `revision`，读完再次核对；若拉取期间版本变化会中止并提示重跑，避免生成跨版本混合快照。
- 快照文件使用统一建站主表的规范英文列（仅包含源表中可识别的建站列）；默认目录为 `deploy_results/feishu/<spreadsheet_token>-<sheet_id>/<yyyyMMdd-HHmmss>/`，包含 `manifest.json` 与 `table.csv`（单服务器）或 `table-<server>.csv`（多服务器按服务器拆分，manifest 记录每行对应的源表行号与快照行号）。同一来源跨轮次共用 `deploy_results/feishu/<spreadsheet_token>-<sheet_id>.deploy-ledger.json` 部署记录，便于已完成阶段跳过。
- 结果状态分为 `已部署`、`待人工`、`部署失败` 三态终态：`已部署` 要求无错误、宝塔阶段为 `created` 或 `exists` 且 Cloudflare 处于活跃状态；需手动改 NS、DNSSEC 阻止、NS 写入未确认或激活未完成等无脚本错误的情况记为 `待人工`；存在错误或阶段失败记为 `部署失败`。需要重试的行由负责人在表格中把部署状态改回 `待部署` 后再拉取，脚本不自动重试失败行。
- 回写前重新读取当前子表，按域名定位当前行并检查部署状态；域名找不到、重复或状态已被人工修改时记为冲突并跳过，不覆盖人工修改；已回写相同终态的行幂等跳过，状态一致但摘要或时间为空时只补齐缺失列。
- 首版未实现本机锁文件或“部署中”领取状态，默认由负责人单人触发一轮；同一行在回写前被人工改动会作为冲突报告。`run` 被 Ctrl+C 中断时不自动回写，已完成阶段保留在部署记录中。
- 快照、manifest、结果 CSV 与回写记录可能包含真实域名与业务数据，必须保留在仓库外，不得提交到版本库。命令行示例与文档中只使用占位链接与合成域名。

常用示例（`$pys` 指 `wp/woocommerce/woo_df/pys`）：

```powershell
python $pys/wp_site_feishu.py config

python $pys/wp_site_feishu.py pull --dry-run

python $pys/wp_site_feishu.py pull --url 'https://sample.feishu.cn/wiki/<node_token>?sheet=<sheet_id>' --dry-run

python $pys/wp_site_feishu.py pull --url 'https://sample.feishu.cn/wiki/<node_token>?sheet=<sheet_id>'

python $pys/wp_site_feishu.py writeback --manifest /path/to/round/manifest.json --result /path/to/result.csv

python $pys/wp_site_feishu.py writeback --manifest /path/to/round/manifest.json --result /path/to/result.csv --apply

python $pys/wp_site_feishu.py run --url 'https://sample.feishu.cn/sheets/<spreadsheet_token>?sheet=<sheet_id>' -- --cf-account account2
```

## 前置条件与依赖

- Python 3.11 或更高版本（`spaceship_api` 使用 `datetime.UTC` 与 `typing.Self`）；
- 必需依赖 `requests`；Cloudflare 配置为 CSV/Excel 时需要 `pandas`，为 Excel 时还需要对应的 pandas 读取引擎（`.xlsx` 常用 `openpyxl`，`.xls` 常用 `xlrd`）；Spaceship 或内置域名商配置为 `.xlsx` 时需要 `openpyxl`（CSV/JSON 配置不需要额外依赖）；
- 本机 `ssh`、`scp` 命令可用，目标服务器与反代服务器已配置 SSH 公钥登录（SSH 使用 `BatchMode=yes`，密钥不可用时立即失败而不是停在密码提示）；
- 服务器配置（优先 `servers.csv`，兼容旧版 `server_config.json`）、Cloudflare 配置、API 域名商配置可用（完整部署的 NS 阶段至少提供一个可发现的 API 域名商配置或 `--registrar-config`；内置适配器会自动发现 `domain_accounts` 下的同名 CSV；`wp_site_stage.py ns` 在没有任何 API 域名商配置时可全部按 `manual` 处理）；人员映射文件可选，缺失时保留域名表中的原始人员名并输出警告；
- 宝塔面板 API 已开启，输出 IP 在 IP 白名单中，并且服务器配置中的 `bt_panel` 与 `bt_key` 可用；
- 使用 Cloudflare provision 配置 SSL、邮箱转发或基础安全时，需要默认参数 JSON 提供顶层默认字段（见下方说明）；默认参数 JSON 与账号 CSV/Excel 相互独立，也可直接通过命令行参数提供。

## 配置发现顺序

命令行显式路径优先；未指定时按下列位置解析。没有真实配置时会在开始写入前报错，不会带着空配置进入部署阶段。下列环境变量是 Python CLI 的解析入口；直接调用 Python 时不会读取 PowerShell 的 `$cf_config`、`$spaceship_config` 等会话变量。完整部署与既有阶段的 Cloudflare 账号从配置文件读取，不读取 `CF_API_EMAIL`、`CF_API_KEY` 等环境变量；只有独立阶段 `cf-status` 支持 `CF_API_TOKEN` / `CF_API_EMAIL`+`CF_API_KEY`（兼容 `CLOUDFLARE_*` 前缀）环境变量凭据，规则见下文 **CF 只读批量状态检查**。

| 配置 | 默认解析 |
| --- | --- |
| 部署默认参数 | 显式 `--defaults PATH` 优先；否则自动查找 `DEPLOY_CONFIGS/deploy_defaults.json`（默认 `DESKTOP/deploy_configs/deploy_defaults.json`）；`--no-defaults` 可关闭自动发现 |
| 飞书配置 | 显式 `--feishu-config PATH` 优先；否则 `FEISHU_CONFIG_PATH`；否则 `deploy_configs/feishu_config.csv`（存在才使用）；`--no-feishu-config` 可关闭自动发现；环境变量 `FEISHU_APP_ID`、`FEISHU_APP_SECRET` 优先于配置文件凭据 |
| 服务器配置 | `DESKTOP/deploy_configs/servers.csv`；不存在时回退同目录 `server_config.json`；`DEPLOY_CONFIGS` 可覆盖目录；显式 `--server-config` 可指定 `.csv` 或 `.json` |
| Cloudflare 账号配置 | 同目录下的 `cf_config.csv`、`cf_config.xlsx`、`cf_config.xls`、旧版 `cf_config.json`（含 `accounts` 时才可用作账号配置）；也可用 `--cf-config` 指定 |
| Cloudflare 默认参数配置 | 显式 `--cf-defaults` 优先；否则账号配置为 CSV/Excel 时查找同目录 `cf_config.json`，账号配置为旧版 JSON 时读取其自身顶层字段 |
| API 域名商配置 | 显式 `--registrar-config NAME=PATH` 优先；未指定时按已注册适配器的 `default_config_candidates()` 自动发现，默认先 Spaceship 再按名称排序。内置域名商优先复用 `deploy_configs/domain_accounts/<name>.csv`（Hostinger 兼容 `hostiginer.csv`），也支持 JSON 与 `registrars/<name>_config.*`；Spaceship 兼容 `SP_CONFIG_PATH` 与 CSV 优先顺序：`spaceship_config.csv` → `domain_accounts/spaceship.csv` → `spaceship_config.json` |
| 人员映射 | `WP_TEAM_JSON`；否则 `C:/sites/wp_sites/SpiderTeam.json`、`~/sites/wp_sites/SpiderTeam.json` |
| 域名表 | 通过 `--table` 指定统一建站主表路径，或使用部署默认参数的 `table` 字段；代码内置不设固定默认文件；默认英文表头并兼容中文别名，可选 `cf_account`/`CF账号`、`reverse_server`/`反代服务器`、`registrar_account`/`注册商账号参考` 与 `email_prefixes`/`邮箱前缀` 列逐行指定账号、入口目标和邮箱前缀白名单 |
| 部署记录 | 桌面 `deploy_results/<主表名>.deploy-ledger.json`；`DEPLOY_RESULTS_DIR` 可覆盖根目录，`--deploy-ledger`/`--ledger`/`-L` 可指定完整路径 |
| 建站表别名配置 | 可选；`--table-config` / `-TableConfig`（显式路径必须存在）优先；其次部署默认参数的 `paths.table_config`；否则查找 `deploy_configs/site_table.json`（存在才加载）；均未配置时使用内置英文/中文别名。`cf_batch_activate.py` 与旧 CF 包装只支持显式参数或默认 `deploy_configs/site_table.json`，不读取 `deploy_defaults.json` |
| NS 结果表 | 桌面 `domains_nameservers.csv`；写入时默认合并保留已有域名行，同域名用本次结果更新 |
| 本地 routes.map | 桌面 `routes.map.conf` |

**Cloudflare 账号配置与默认参数配置**：

- 账号配置推荐使用 CSV/Excel（`cf_config.csv`/`.xlsx`/`.xls`），只提供账号凭证；旧版包含 `accounts` 的 `cf_config.json` 仍兼容。
- 默认参数使用独立的 JSON 文件（`cf_config.json`），可包含顶层 `ssl_mode`、`security_mode`、`default_forward_email`、`default_email_prefixes`，不含账号密码；它和账号配置可分开保存，也可用 `--cf-config` 与 `--cf-defaults` 分别指定不同路径。其中 `default_forward_email` 仅作无注册邮箱账号的旧全局兜底；`default_email_prefixes` 作为未显式配置邮箱前缀行的默认前缀白名单；邮箱转发目标默认使用域名行所属 CF 账号的注册邮箱，也可在账号配置 CSV/Excel 用可选列 `forward_email` 按账号指定，或用 `--forward-email` 整批覆盖。
- 未显式指定 `--cf-defaults` 时：账号配置为 CSV/Excel 且同目录存在 `cf_config.json` 则自动读取它；账号配置本身是旧版 JSON 则读取该 JSON 自身顶层字段。命令行 `--ssl-mode`、`--forward-email`、`--security`/`--no-security`、`--optimize`/`--no-optimize` 始终优先。
- 只有账号 CSV/Excel、没有同目录 `cf_config.json` 且未传对应命令行参数时：`provision_ssl=skipped`，基础安全不开启，免费加速默认开启；邮箱转发使用账号注册邮箱或账号 `forward_email` 列，二者都没有时 `provision_email=no-forward-email`；启动时输出缺失项警告。
- 显式 `--cf-defaults` 文件不存在或不是合法 JSON 对象会直接报错。详细字段、默认值与行为见 [Cloudflare 域名配置说明](../ReadMe@Cloudflare域名配置@SSL@邮箱转发与投诉邮件.md)。

默认参数 JSON 示例（不包含账号）：

```json
{
  "ssl_mode": "flexible",
  "security_mode": 1,
  "default_forward_email": "inbox@example.com",
  "default_email_prefixes": ""
}
```

### 统一部署默认参数 deploy_defaults.json

`deploy_defaults.json` 用于收拢日常高频、非敏感的部署默认值，避免每次重复填写表路径、默认 CF 账号、重试参数与域名商代理；账号密钥仍保留在账号配置文件中，不写入该文件。模板见 [deploy_configs_templates/deploy_defaults.json](../../../../../Config/deploy_configs_templates/deploy_defaults.json)，真实文件只放在本机 `deploy_configs/`（已在 `.gitignore` 中忽略）。

加载与优先级（高到低）：

1. 命令行显式参数，例如 `--cf-account`、`--workers`、`--ssl-mode`、`--ultahost-proxy`，以及反向开关 `--no-proxied`、`--no-include-wildcard`、`--no-trigger-check`、`--no-security`、`--no-optimize`；
2. 环境变量，包括 `ULTAHOST_PROXY`、`SP_CONFIG_PATH`、`SERVER_ADMIN_ID`、`WP_TEAM_JSON`、`DEPLOY_CONFIGS`、`DEPLOY_RESULTS_DIR` 等既有入口；
3. 部署默认参数 JSON（`--defaults PATH`，或自动发现的 `deploy_configs/deploy_defaults.json`）；
4. 现有 `cf_config.json`、别名配置与内置默认值。

`deploy_wpsitesonline.py` 与 `wp_site_stage.py` 各子命令共享同一份部署默认参数；相对路径按部署默认参数文件所在目录解析。`--no-defaults` 可忽略自动发现的文件（命令行与环境变量仍生效）；`--defaults PATH` 必须指向存在的 JSON 文件，且不能与 `--no-defaults` 同时使用。`deploy_wpsitesonline.py` 额外支持 `--show-effective-config`，输出最终生效配置（JSON，代理凭据打码）后退出，不执行部署。

可选字段的值可以留空（`""` 或 `null`）：路径、数值、枚举与开关等留空时按“未配置”处理，不覆盖命令行参数、环境变量、自动发现或内置默认值，并在启动日志中输出警告；`--show-effective-config` 的 `defaults.warnings` 会列出这些空值。`deploy.cf_account` 留空表示不设置默认 Cloudflare 账号（完整部署与 CF 写阶段不再回退内置 `account1`），适合主表 `cf_account`（CF账号）列逐行填写账号的场景；若主表存在空账号行且未传 `--cf-account`，会在联网前报错并列出对应域名；`cf-status` 对空账号行保留环境变量凭据与 `account1` 兜底。`deploy.scheme`、`deploy.admin_id`、`deploy.reverse_nginx_conf_dir` 的空值按原有语义表示关闭或未设置，不产生警告。

支持的配置分组：

| 分组 | 字段 | 对应行为 |
| --- | --- | --- |
| 顶层 | `version`、`table` | `version` 当前为 `1`；`table` 为默认统一建站主表路径，省略或留空时仍需按命令行 `--table` 提供 |
| `paths` | `table_config`、`ns_table`、`routes_map`、`server_config`、`cf_config`、`cf_defaults`、`spaceship_config`、`team_json`、`ledger` | 各配置文件与部署记录路径；未配置或留空的项继续按原规则自动发现 |
| `deploy` | `cf_account`、`workers`、`cf_workers`、`ss_workers`、`bt_workers`、`activation_workers`、`bt_interval`、`cf_rate_interval`、`retry_gap`、`max_retries`、`wait_basic`、`progress_interval`、`wait_log_interval`、`trigger_check`、`php_version`、`sites_home`、`remote_site_table`、`scheme`、`reverse_mode`、`admin_id`、`reverse_nginx_conf_dir` | 账号默认值（`cf_account` 可留空依赖主表列）、并发与等待、宝塔 PHP 版本偏好（如 `"8.5"`）、建站目录与反代参数；除显式允许空值的字段外，留空按未配置回退并警告 |
| `cloudflare` | `ssl_mode`、`security_mode`、`default_forward_email`、`default_email_prefixes`、`optimize`、`proxied`、`record_type`、`ttl`、`include_wildcard` | provision 与 DNS 默认参数；`security_mode` 取 `0` 或 `1`；非空时覆盖 `cf_config.json` 中同名字段，留空按未配置回退；`default_forward_email` 仅作账号无注册邮箱时的旧全局兜底；`default_email_prefixes` 为未显式配置邮箱前缀行的默认白名单 |
| `registrars.<name>` | `config`、`account`、`proxy` | 指定域名商配置路径、账号与显式代理 URL；留空按未配置回退；当前支持显式代理的内置适配器为 Ultahost、Hostinger、NameSilo、OpenProvider、Wix；Spaceship 仍使用系统/环境代理 |
| `output` | `results_dir`、`log_dir` | 未显式指定 `--result-csv`/`--log-file` 时，结果 CSV 写入 `results_dir`；设置 `log_dir` 且未指定 `--log-file` 时按运行时间戳生成日志文件；留空按未配置回退 |

示例（路径与代理按本机修改）：

```json
{
  "version": 1,
  "table": "/path/to/table.csv",
  "deploy": {
    "cf_account": "cf10",
    "workers": 5,
    "max_retries": 20,
    "retry_gap": 30,
    "trigger_check": true,
    "php_version": "8.5"
  },
  "cloudflare": {
    "ssl_mode": "flexible",
    "security_mode": 1,
    "default_forward_email": "inbox@example.com",
    "default_email_prefixes": "",
    "record_type": "auto",
    "ttl": 1
  },
  "registrars": {
    "ultahost": {
      "config": "/path/to/deploy_configs/domain_accounts/ultahost.csv",
      "proxy": "http://127.0.0.1:<port>"
    }
  },
  "output": {
    "results_dir": "/path/to/deploy_results",
    "log_dir": "/path/to/deploy_results/logs"
  }
}
```

代理优先级为 `--registrar-proxy NAME=URL` / `--ultahost-proxy URL` > 环境变量（Ultahost 为 `ULTAHOST_PROXY`）> `registrars.<name>.proxy` > 系统代理。未在任何位置配置代理时，Ultahost 直连被 Cloudflare 挑战仍会报错并给出配置提示；不在仓库或文档中保存真实代理地址与凭据。

### 服务器配置 servers.csv（兼容 server_config.json）

批量建站优先读取本机 `deploy_configs/servers.csv`；找不到时回退同目录 `server_config.json`，显式 `--server-config` 可按扩展名指定任一格式。`servers.csv` 只保存服务器信息：主表 `服务器` 列映射 `type=server` 行的 `name` 作为后端服务器，可选 `反代服务器` 列决定每行 Cloudflare 入口目标，`type=vps` 行对应独立反代服务器配置。默认参数由 JSON 配置维护（`deploy_defaults.json` 与 `cf_config.json`；旧版 `server_config.json` 的 `default` 节继续兼容保留），不写入 `servers.csv`。

`servers.csv` 为全量宽表，一行一个服务器条目，表头必须包含 `type` 与 `name`，列顺序不影响解析；未填写或留空的单元格按未配置处理。`type` 支持 `server`、`vps`（兼容别名 `servers`、`vps_set`）；写入 `type=default` 行会在加载阶段报错并提示默认参数放到 JSON 配置。以下情况同样在加载阶段报错：表头出现未知列、重复列或空列名，缺少 `type`/`name`，未知 `type`，同一类型下重名，非法布尔值/端口，`type` 对应的行填写了不支持的列，或数据行字段数多于表头。

主要列（完整顺序见模板）：

- `comment`：备注；
- `ip`、`ip_reverse`：后端服务器 IP 与默认入口 IP（仅 `server` 行；`ip_reverse` 留空时回退 `ip`，显式填写主表 `反代服务器` 列时以表列为准）；
- `ips`：独立反代服务器 IP 列表（仅 `vps` 行，多个 IP 用分号 `;` 或逗号 `,` 分隔），供主表 `反代服务器` 列的 IP 或 `ip_reverse` 匹配；条目名也可直接填入 `反代服务器` 列，但要求该条目 `ips` 唯一（含多个 IP 时请填具体 IP）；
- `ssh_user`、`ssh_port`、`ssh_password`、`ssh_manage_mode`：SSH 登录参数，用户/端口默认 `root`/`22`；
- `bt_ssl`、`bt_panel`、`bt_key`、`bt_account`、`bt_password`：宝塔面板地址与 API 密钥等参数（`server` 与 `vps` 行可用）；
- `mysql_root_localhost`、`mysql_root_password`、`mysql_root_all`、`mysql_root_all_password`、`mysql_port`：MySQL 参数（仅 `server` 行；`mysql_port` 对应旧 `mysql.port`）；
- `openlist_enable`、`openlist_port`、`openlist_admin`、`openlist_password`、`openlist_config_file`：OpenList 参数（仅 `server` 行）；
- `cf_api_email`、`cf_api_key`、`cf_is_global_key`：服务器级 Cloudflare 账号（仅 `server` 行，对应旧 `cf_account`）；
- `nginx_prefix`：反代 nginx 配置前缀（仅 `vps` 行，对应旧 `nginx.prefix`）；仅在增强反代时需要，基础方案不要求在 `vps` 行配置条目。

布尔列使用 `true`/`false`；`ssh_port`、`mysql_port`、`openlist_port` 为 1-65535 的整数。各 `type` 只接受对应列，例如 `vps` 行填写 `ip` 或 `server` 行填写 `nginx_prefix` 会在加载阶段报错。`server` 行未填写的 SSH 用户/端口仍按 `root`/`22` 处理；`default` 默认参数不会合并到 `server` 行，请按实际需要直接填写在对应行或使用 JSON 默认配置。

旧版 `server_config.json` 继续兼容，字段语义不变：`servers.<name>.ip`/`ip_reverse`/`ssh.*`/`bt.*`（兼容顶层 `bt_panel`/`bt_key`）、`vps.vps_set.<name>.ips`/`ssh.*`/`nginx.prefix` 分别对应 CSV 的 `server`/`vps` 行；其顶层 `default` 节仅保留在 JSON 中。两者同时存在时 Python 批量建站优先读取 `servers.csv`，PowerShell 模块与其他旧脚本仍读取 `server_config.json`，同时使用时请保持两份配置一致。

模板文件位于 [deploy_configs_templates/servers.csv](../../../../../Config/deploy_configs_templates/servers.csv)（旧版 JSON 模板为 [deploy_configs_templates/server_config.json](../../../../../Config/deploy_configs_templates/server_config.json)）。模板只给出字段骨架与占位示例，使用前应替换占位内容并放到本机 `deploy_configs/`。

### 后端工作模式：基础方案与增强反代

批量建站把后端服务器与入口服务器统一抽象为两个角色：主表 `服务器` 列是承载宝塔与目标机 nginx 的**后端服务器**，`反代服务器` 列是 Cloudflare DNS 指向的**入口服务器**。两者相同时是基础方案，不同时是增强反代方案：

| 模式 | 入口服务器 | Cloudflare DNS | `routes.map` 与 `vps.vps_set` |
| --- | --- | --- | --- |
| **基础方案** | 反代服务器就是后端自身，后端直接暴露给 Cloudflare | 指向后端 `ip` | 不生成、不上传路由；不需要 `vps.vps_set` |
| **增强反代** | 独立反代服务器，后端只与反代对接，Cloudflare 只看到反代 | 指向反代 IP | 生成“域名 → 后端 `ip`”的路由并上传到对应反代；反代需在 `vps.vps_set` 提供 SSH 与 `nginx.prefix` |

每行入口目标按下列优先级解析：

- 显式 `反代服务器` 列优先：可填 `servers` 的服务器名/IP（取该服务器的 `ip`）或 `vps.vps_set` 条目名/其 `ips` 中的 IP；解析结果等于后端 `ip` 时即为基础方案，例如填与 `服务器` 相同的名称或 IP，可覆盖该服务器默认的独立 `ip_reverse`；
- 该列留空或整列缺省时沿用该行所属服务器的 `servers.<name>.ip_reverse`（缺省回退 `ip`），与旧表行为一致；
- 显式填写独立反代（解析出的 IP 不是该行后端 `ip`）时，必须能在 `vps.vps_set` 匹配到 SSH 与 nginx 配置，否则在解析/预检阶段报错；留空继承 `ip_reverse` 且指向独立反代但缺少配置时，在执行 routes 的写入前报错（可用 `--skip-routes` 跳过）；
- 同一张表允许按行混合不同后端服务器、基础方案与不同的独立反代：核心独立阶段（`bt`、`bt-server`、`nginx`、`routes`、`cf-zone-dns`、`cf-provision`）按服务器分组执行，`--server` 作为筛选器；完整部署仍要求 `服务器` 列全表指向同一台后端服务器。

```mermaid
flowchart TD
    A["建站表每行"] --> B["解析入口 IP<br>显式列优先于 ip_reverse 与 ip"]
    B --> C{"入口 IP 等于后端 IP？"}
    C -->|"是"| D["基础方案<br>CF 直连后端<br>不生成 routes.map"]
    C -->|"否"| E["增强反代<br>CF 指向反代 IP<br>routes.map 回源后端"]
```

行级解析对流程的影响：

- **Cloudflare DNS**：每个域名的 `@`、`www`（开启 `--include-wildcard` 时含 `*`）指向该行解析出的入口 IP，不再全表统一一个 IP；`--record-type auto` 按每个目标 IP 独立判定 `A`/`AAAA`（同一批可混用 IPv4 与 IPv6），显式指定 `--record-type A` 或 `AAAA` 与任一目标不兼容时在预检报错；
- **routes.map**：只有独立反代行生成路由，后端目标为服务器 `ip`；按反代 IP 分组，每组只包含属于该反代的域名。只有一个独立反代目标时沿用 `--routes-map` 路径；多个目标时在同目录派生 `<基名>.<反代IP>.conf`（IPv6 的 `:` 换成 `-`）。各反代分别进行 SSH 预检、上传、合并并 reload nginx；全表基础方案时自动跳过 routes 与相关 `admin_id`、nginx 前缀校验，不必再传 `--skip-routes`；
- **`--reverse-ip`**：`wp_site_stage.py cf-zone-dns` 与 `cf-provision` 的该参数仅用于全表入口目标一致时的显式核对；表中存在多个不同目标时会报错并提示改用 `反代服务器` 列；
- **模式切换残留**：把域名从增强反代切回基础方案或换到另一台反代后，旧反代服务器上原有的 `routes.map` 条目不会自动删除；此时 Cloudflare DNS 已指向新目标，不影响解析，需要清理时在旧反代远端的 routes.map 中删除对应域名行并执行 `nginx -t && nginx -s reload`。

### 团队人员映射

人员映射把域名表第二列的人员名转换为服务器上的目录名。JSON 文件示例：

```json
{
  "张三": "zs",
  "李四": "ls",
  "DFTableStructure": "Domain,User"
}
```

缺失人员映射文件时，流程保留域名表中的原始人员名并输出警告；`DFTableStructure` 等键会被忽略，不参与人员映射。

### 域名表格式与 IP 语义

`--table`（或部署默认参数 `table`）必须提供统一建站主表；主表默认使用英文表头并兼容中文别名与历史英文别名，无表头旧 `table.conf`、`table-old.conf` 或 `.txt` 会被拒绝。表格支持 UTF-8（可带 BOM）、UTF-16/UTF-32（带 BOM，兼容 Excel Unicode 文本）或 GB18030（兼容 GB2312/GBK）编码、Tab 或逗号分隔，自动识别分隔符与表头别名；按表头名映射，列顺序调整、额外列与空表头列不影响读取（额外列忽略并警告）。BOM 与内容不符或无法识别编码时直接报错；NS/历史结果 CSV、表头别名/部署默认参数/部署记录 JSON 及本地 wp-config、robots、配套脚本同样采用 BOM/UTF-8/GB18030 回退解码。规范说明与设计取舍见 [统一建站表适配与工作流设计](../Readme@统一建站表适配与工作流设计.md)，模板见 [deploy_configs_templates/sites_template.csv](../../../../../Config/deploy_configs_templates/sites_template.csv)：

```csv
domain,registrar,cf_account,user,template,title,remove_mall,server,reverse_server
https://www.example.com/path,spaceship,account1,张三,7.es,,0,A(192.0.2.20),server2
https://www.example.org,ultahost,account2,李四,2.us,Example Site,1,A192.0.2.20,198.51.100.30
```

列语义与校验规则：

- `domain`（兼容 `域名`）：必需；兼容 URL 或裸域名，去掉协议、路径、端口、末尾点、`www.` 与 `*.` 前缀并小写化，保留完整后缀（如 `example.co.uk`）；
- `registrar`（兼容 `注册商`）：可空；按别名映射为 API 域名商标识，如 `飞船` 映射为 `spaceship`，`ultahost` 映射为 `ultahost`；未识别别名在预检阶段报错；配置文件见 [deploy_configs_templates/site_table.json](../../../../../Config/deploy_configs_templates/site_table.json)；
- `registrar_account`（兼容 `注册商账号参考`、`注册商账号`、`账号参考`）：可选；适配器配置中的账号标签；匹配时优先在该账号定位域名归属，当前 NameSilo 会直接查询该账号而跳过完整域名列表拉取，未命中时回退完整查找；不匹配的适配器忽略该提示；`wp_site_table.py diff` 生成的分批表会保留该列；
- `email_prefixes`（兼容 `邮箱前缀`、`邮箱白名单前缀`、`邮件前缀`）：可选；逗号/分号/空白分隔的邮箱本地部分，例如 `support,contact`，非空表示只接受这些前缀并禁用 catch-all；显式 `catch-all`、`all` 或 `*` 表示该行切回 catch-all；空白且未显式配置时回退到 `deploy_defaults.json` 的 `cloudflare.default_email_prefixes` 或 `cf_config.json` 的 `default_email_prefixes`，都为空时为 catch-all；`wp_site_table.py diff` 生成的分批表会保留该列；
- `cf_account`（兼容 `CF账号`）：可选列，也可整列缺省；填 Cloudflare 配置中的账号名，非空时该行查询与写入使用此账号，优先于 `--cf-account`；空白或没有该列的行使用默认账号（部署/阶段为 `--cf-account`，默认 `account1`；`cf-status` 未指定时还可使用环境变量凭据）；只接受配置账号名，不接受邮箱/序号；未知账号名在阶段预检或联网前报错；可用 `wp_site_table.py validate --table ... --cf-config ...` 提前校验；
- `user`（兼容 `数据采集员`）：人员名，用于人员映射与宝塔站点目录；
- `template`、`title`、`remove_mall`（兼容 `模板`、`网站标题`、`限制品类等级`）：本地建站字段；线上部署不使用；网站标题空白时本地建站视图以域名替代；限制品类等级仅允许空白、`0`、`1`；
- `server`（兼容 `服务器`、`server_ip`、`backend_ip`、`ip`）：后端服务器地址或 `server_config.json` 中的服务器名；支持纯 IP 与带修饰噪音的写法（如 `A(192.0.2.20)`、`A192.0.2.20`、`1(192.0.2.20)`），解析时提取唯一 IP 并去掉噪音；独立阶段逐行解析所属服务器并分组，解析后的服务器 `ip` 用于宝塔、目标机 nginx 与该行在 `routes.map` 中的后端目标；完整部署仍要求同一表内指向同一后端服务器；
- `reverse_server`（兼容 `反代服务器`）：可选列，也可整列缺省；每行可留空（沿用所属服务器 `ip_reverse`，缺省回退 `ip`）或填写 `servers` 中的服务器名/IP、`vps.vps_set` 条目名或其 `ips` 中的 IP，同样支持带修饰噪音的 IP 值；填写与所属 `server` 相同的取值表示基础方案（覆盖服务器默认 `ip_reverse`），填写独立反代表示增强方案；同一张表可按行混用不同后端服务器、基础方案与不同反代；格式非法、多个不同 IP、无法匹配配置、显式独立反代未在 `vps.vps_set` 配置或 `vps.vps_set` 条目名含多个 IP 时在预检报错；
- 缺少 `domain` 列、重复语义列、空域名、非法域名、重复域名、非法注册商别名、非法限制品类等级、非法服务器地址、非法反代服务器地址或数据行存在非空额外字段时，均在联网写入前报错并给出行号或域名；未识别列与空表头列只产生警告；
- `cf_account` 非空值必须存在于账号配置（CSV/Excel 的 `account` 列或旧版 JSON 的 `accounts`）中，由 CF 阶段在联网写入/查询前校验；`wp_site_table.py validate --cf-config` 可在本地预检阶段提前校验；账号列仅支持账号名，空白表示使用默认账号；
- 需要目标服务器的独立阶段要求主表存在 `server` 列且每行值非空并可映射到 `server_config.json`；多服务器表按服务器首次出现顺序分组，显式 `--server` 作为筛选器只处理该服务器行，未传时处理全部分组；完整部署与 `ledger --import-result` 仍要求单服务器表，单服务器表显式 `--server` 不一致时在写入前中止；`reverse_server` 列可整列缺省，旧表行为不变；
- 目标机站点表上传前由已解析域名重新生成每行一个根域名的兼容文件，不直接上传原始主表；
- `wp_site_table.py validate` 会输出 `服务器`（多服务器时输出分组）与 `反代目标` 摘要（基础方案与各独立反代 IP/vps 条目及行数），并校验显式反代配置与 `vps.vps_set`；`export` 的 JSON 记录包含 `registrar_account`、`email_prefixes`、`email_prefixes_explicit` 与 `reverse_server`（表列规范化后的取值，不解析为 IP）。

只读预检与跨语言导出使用 `pys/wp_site_table.py`：

```powershell
python $pys/wp_site_table.py validate --table /path/to/table.csv `
  --server-config /path/to/servers.csv `
  --team-json /path/to/SpiderTeam.json `
  --templates-dir /path/to/wp_sites_templates `
  --cf-config /path/to/cf_config.csv
python $pys/wp_site_table.py export --table /path/to/table.csv `
  --format json --output /path/to/table.normalized.json
```

完整参数表、模板与模式说明见 [Readme@建站命令行说明.md](../Readme@建站命令行说明.md)。

## 常用参数

### 基础输入

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `--server` | 由主表 `server` 列推导 | 服务器配置中的服务器名称或 IP，例如 `server2`；核心独立阶段在多服务器表下作为筛选器（只处理该服务器行），未提供时处理全部分组；完整部署与 `ledger --import-result` 仍要求单服务器表且显式值必须与主表一致 |
| `--cf-account` | `account1`；`deploy_defaults.json` 的 `deploy.cf_account` 可覆盖为空 | 主表 `cf_account`/`CF账号` 列为空或没有该列时使用的默认 Cloudflare 账号（账号名/邮箱/序号）；表内 `cf_account` 非空的行按表列账号执行；默认参数明确留空时完整部署/CF 写阶段不再回退 `account1`，空账号行需显式传 `--cf-account`（`cf-status` 保留环境变量/account1 兜底） |
| `--table` | 必填，可在部署默认参数中配置 `table` | 统一建站主表路径（CSV/TSV，默认英文表头并兼容中文别名，列顺序与多余列不影响读取）；无表头旧表会被拒绝 |
| `--table-config` | 自动发现可选配置 | 表头与域名商别名配置 JSON（`columns` 映射表头到规范字段、`registrars` 映射注册商别名）；优先级：显式参数 > `deploy_defaults.json` 的 `paths.table_config` > `deploy_configs/site_table.json` > 内置别名；模板见 [Config/deploy_configs_templates/site_table.json](../../../../../Config/deploy_configs_templates/site_table.json) |
| `--ns-table` | 桌面 `domains_nameservers.csv` | Cloudflare 分配的 NS 结果表 |
| `--routes-map` | 桌面 `routes.map.conf` | 本地生成的 map 文件；单独立反代目标沿用该路径，多目标在同目录派生 `<基名>.<反代IP>.conf`，基础方案行不生成路由 |
| `--server-config` | 自动发现 | 服务器配置文件路径；未指定时优先 `deploy_configs/servers.csv`，不存在时回退 `server_config.json`；显式路径可按扩展名指定 `.csv` 或旧版 `.json` |
| `--cf-config` | 自动发现 | Cloudflare 账号配置路径（CSV/Excel，或含 `accounts` 的旧版 JSON） |
| `--cf-defaults` | 同目录 `cf_config.json` 或旧版 JSON 自身 | Cloudflare 默认参数 JSON 路径（顶层 `ssl_mode`、`security_mode`、`default_forward_email`、`default_email_prefixes`；其中 `default_forward_email` 仅在账号无注册邮箱且未配置 `forward_email` 列时兜底），与账号配置独立；显式指定优先 |
| `--spaceship-config` | 自动发现 | Spaceship 配置路径（兼容选项，等价于 `--registrar-config spaceship=PATH`） |
| `--ss-account` | 配置默认账号 | Spaceship 账号名（兼容选项，等价于 `--registrar-account spaceship=ACCOUNT`） |
| `--registrar-config` | 自动发现 | API 域名商配置，`NAME=PATH`，可重复；内置 `spaceship`、`hostinger`、`namesilo`、`openprovider`、`ultahost`、`wix`；示例 `--registrar-config hostinger=/path/to/hostiginer.csv`；适配器约定见 [域名商适配器开发约定](registrars/README.md) |
| `--registrar-account` | 尝试配置中全部账号 | 指定域名商单个账号，`NAME=ACCOUNT`，可重复；不指定时多账号配置会依次尝试 |
| `--registrar-proxy` | 无 | 指定域名商显式代理，`NAME=URL`，可重复；优先级高于环境变量与部署默认参数 |
| `--ultahost-proxy` | 无 | 等价于 `--registrar-proxy ultahost=URL`，便于覆盖 Ultahost 常用代理 |
| `--defaults` / `--no-defaults` | 自动发现 | 指定统一部署默认参数 JSON 或关闭自动发现；完整说明见“统一部署默认参数” |
| `--show-effective-config` | 关闭 | 输出最终生效配置 JSON（代理凭据打码）后退出，不执行部署 |
| `--allow-dnssec-risk` | 关闭 | 显式放行 DNSSEC 状态为 `enabled` / `unknown` 的域名继续更新 NS（当前仅 OpenProvider 门禁；不推荐，可能导致解析中断） |
| `--team-json` | 自动发现 | 人员到目录名的映射 JSON |
| `--offset` | `0` | 跳过解析后的前 N 个域名，用于分批执行 |
| `--limit` | `0` | 最多处理多少个域名；`0` 为不限 |

### 反代与 nginx

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `--sites-home` | `/www/wwwroot` | 宝塔站点总目录 |
| `--remote-site-table` | `/www/site_table.conf` | 上传到目标机的站点表路径 |
| `--scheme` | `auto` | `routes.map` 的 `proxy_pass` 协议：`auto`、`http`、`https`、`none` |
| `--reverse-mode` | `tenants` | 反代路径模式：`base` 或 `tenants` |
| `--admin-id` | `SERVER_ADMIN_ID` | `tenants` 模式的管理员 ID |
| `--reverse-nginx-conf-dir` | 从各反代 VPS 配置读取 | 反代服务器 nginx 配置前缀；显式指定时统一覆盖所有独立反代目标；基础方案无需配置 |
| `--force-nginx` | 关闭 | reload 前先重启 nginx；仅在常规 reload 无效时使用 |

### Cloudflare 与激活

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `--record-type` | `auto` | DNS 记录类型：`auto`、`A`、`AAAA`；`auto` 按每个域名的入口目标 IP 独立判定 |
| `--proxied` / `--no-proxied` | 开启 | 开启或关闭 Cloudflare 代理记录；可覆盖部署默认参数 |
| `--ttl` | `1` | DNS TTL，`1` 表示 Auto |
| `--include-wildcard` / `--no-include-wildcard` | 关闭 | 同时写入或不写入泛解析 `*.域名` 的 A/AAAA 记录；默认只写 `@` 与 `www` |
| `--ssl-mode` | 空 | Cloudflare SSL 模式；`flexible`、`full`、`strict`、`off`；默认读取 JSON 配置 `ssl_mode` |
| `--forward-email` | 空 | 整批显式指定网站域名邮箱转发目标；省略时按行所属 CF 账号解析：账号配置 `forward_email` 列 > 账号注册邮箱 `cf_api_email` > JSON `default_forward_email`（仅无注册邮箱账号兜底） |
| `--security` / `--no-security` | 未指定 | 开启或关闭基础安全设置；默认读取 JSON 配置 `security_mode` |
| `--optimize` / `--no-optimize` | 开启 | 开启或关闭免费加速设置；默认开启 |
| `--cf-rate-interval` | `0.5` | Cloudflare API 最小请求间隔（秒） |
| `--retry-gap` | `30` | 激活轮询间隔（秒） |
| `--max-retries` | `20` | 激活轮询最大轮数；首轮检查之外最多再等待 20 轮 |
| `--wait-basic` | `0` | 首轮检查前的基础等待（秒） |
| `--trigger-check` / `--no-trigger-check` | 关闭 | 等待期间对 pending zone 触发一次激活检查；反向开关可覆盖部署默认参数 |

### 并发

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `--workers` | `5` | 各阶段默认并发数，范围 1–20 |
| `--cf-workers` | 跟随 `--workers` | Cloudflare zone/DNS 并发 |
| `--ss-workers` | 跟随 `--workers` | NS 更新并发（Spaceship 等 API 域名商） |
| `--bt-workers` | 跟随 `--workers` | 宝塔建站并发 |
| `--bt-interval` | `0.5` | 宝塔 API 调用最小间隔（秒）；`0` 表示不额外等待 |
| `--php-version` | `8.5` | 宝塔建站使用的 PHP 版本（支持 `8.5` 或 `85`）；默认读取 `deploy_defaults.json` 的 `deploy.php_version`；服务器未安装该版本时自动回退到已安装的最高 PHP 版本 |
| `--activation-workers` | 跟随 `--workers` | 激活状态查询并发 |
| `--one-by-one` | 关闭 | 将各阶段内部并发数设为 1；NS、CF provision、宝塔建站三个并行阶段仍会同时启动 |

Cloudflare API 出现 429 或大批量失败时，优先降低 `--cf-workers` 或使用 `--offset`/`--limit` 分批处理。宝塔建站并发过高可能导致建站失败率增加或出现带 `_80` 后缀的站点，建议先小批量、低并发试跑。`--one-by-one` 只将各阶段内部并发数设为 1，不关闭 NS、CF provision、宝塔建站之间的阶段级并行。并发各阶段使用独立线程池，线程名分别为 `cf-zone`、`cf-provision`、`cf-email`、`cf-activation`、`ns-update`、`ss-index`、`bt-site` 与 `stage`，便于结合 `--log-file` 排查。

API 域名商阶段在 `--ss-workers` 域名并发之外，还会有适配器内部的账号级节流：Spaceship 默认 1.0 秒/账号（可用 `SPACESHIP_REQUEST_INTERVAL` 覆盖，索引并发 3 个账号）、Hostinger 0.8 秒、NameSilo 1.0 秒且同配置账号共享、OpenProvider 0.5 秒、Ultahost 1.0 秒、Wix 1.0 秒；同一账号不会并发发出多个请求。读请求仅对连接错误/429 做最多 2 次有界重试并遵守 `Retry-After`（等待超过 10 秒或耗尽即熔断），写请求不自动重发，结果不明时先回读对账；401/403/429 会在本次运行内熔断该账号。自动发现的无效配置（例如缺少密钥）会警告并跳过，显式 `--registrar-config` 仍严格报错。

### 跳过阶段

| 参数 | 说明 |
| --- | --- |
| `--skip-routes` | 强制跳过 routes.map 远端更新；默认按主表解析结果处理：基础方案自动跳过，独立反代逐台更新 |
| `--skip-cf` | 不创建 zone、不写 DNS；会自动连带跳过 NS、provision 与激活等待 |
| `--skip-ns` | 不更新 API 域名商 nameservers |
| `--skip-provision` | 不执行 CF 的 DNS 补齐、SSL、邮箱、安全、加速配置 |
| `--skip-bt` | 不在宝塔建站 |
| `--skip-nginx` | 不上传站点表、不维护目标机 nginx |
| `--skip-activation` | 不等待 Cloudflare 激活 |
| `--no-wait` | 同上，保留给“完成即返回”的用法 |
| `--no-preflight` | 跳过 SSH 连通性检查；仍检查本机 `ssh`/`scp` 是否存在 |

所有阶段都被跳过时会直接报错，避免一次“什么都没做”的运行被误认为成功。注意 `--skip-cf` 会自动打开 `--skip-ns`、`--skip-provision`、`--skip-activation`；只想跳过自动改 NS 时使用 `--skip-ns`，不要使用 `--skip-cf`。只需要执行单个环节时优先使用 `wp_site_stage.py`，不要靠组合多个 `--skip-*` 模拟。

### 部署记录

完整部署与 `ns`、`activation`、`cf-zone-dns`、`cf-provision`、`bt`、`routes`、`nginx` 默认读写部署记录：按域名与阶段保存成功状态和当前生效参数指纹，参数一致时再次执行自动跳过已成功部分。部署记录默认位于桌面 `deploy_results/<主表名>.deploy-ledger.json`（`DEPLOY_RESULTS_DIR` 可覆盖根目录），目录由工具按需创建，不保存账号密钥。

| 参数 | 说明 |
| --- | --- |
| `--deploy-ledger PATH` / `--ledger PATH` / `-L PATH` | 指定部署记录 JSON 路径；默认桌面 `deploy_results/<主表名>.deploy-ledger.json` |
| `--no-deploy-ledger` | 禁用部署记录读取与写入；不能与 `--deploy-ledger` 或 `--force-stages` 同时使用 |
| `--force-stages STAGES` / `-F STAGES` | 强制重跑指定阶段，逗号分隔；可用 `cf`、`ns`、`provision`、`bt`、`activation`、`routes`、`nginx` 或 `all`；被强制阶段忽略旧记录并重跑 |

### 输出与调试

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `--verbose` | 关闭 | 控制台输出详细 DEBUG 日志与库 INFO；DNS 记录逐条操作默认以 INFO 输出 |
| `--quiet` | 关闭 | 控制台只输出警告与错误；不影响日志文件级别 |
| `--log-file` | 空 | 同时写 UTF-8 日志文件：固定记录 DEBUG 级别、线程名与第三方库详细日志；建议放入 `deploy_results/logs/` 等专门目录，不与输入表混放 |
| `--progress-interval` | `2.0` | 批量进度输出最小间隔（秒）；`0` 表示关闭周期性进度 |
| `--wait-log-interval` | `10.0` | 激活等待心跳输出间隔（秒）；`0` 表示关闭中间心跳 |
| `--result-csv` | 域名表同目录、带时间戳 | 逐域名结构化结果 |
| `--no-result-csv` | 关闭 | 不写结果 CSV |
| `--local-debug` | 关闭 | 只做本地解析与各反代目标的 `routes.map` 生成，不联网、不写远端 |

`--local-debug` 适合在接入新机器或修改域名表后先确认：服务器与逐行反代目标解析、人员映射、反代路径、各反代 `routes.map` 内容与并发设置是否符合预期。`--progress-interval` 与 `--wait-log-interval` 只控制周期性进度输出，不影响每阶段完成汇总与最终结果汇总；`--log-file` 与 `--verbose`、`--quiet` 的控制台级别相互独立。DNS 写入（`cf-zone-dns`、`cf-provision` 与完整部署）默认逐条输出记录与操作结果，例如 `example.com DNS A @ -> 192.0.2.10 [added]（已新增记录）`；`--quiet` 可隐藏这类 INFO 行。

## 独立阶段执行

`wp_site_stage.py` 把主流程拆成可单独运行的子命令，各阶段只要求自身需要的输入；阶段之间通过 NS 表与结果 CSV 交接。完整说明与依赖关系见 [批量建站总览](../Readme@批量建站总览.md)。

| 子命令 | 作用 | 关键输入 | 主要写入 | 备注 |
| --- | --- | --- | --- | --- |
| `dnssec` | 读取 NS 表中域名的 DNSSEC 状态（当前仅 OpenProvider）；默认只读检查，`--disable` 才关闭 `enabled` / `unknown` 并回读 | `--ns-table`（NS 表或结果 CSV）、可选 `--table` 补充注册商提示、域名商配置（可选） | 结果 CSV（`dnssec_action`、`dnssec_provider`、`dnssec_status`） | 原本已关闭的域名不发写请求；未接入 DNSSEC API 的域名记 `manual`；支持 `--offset/--limit` |
| `ns` | 按 NS 表更新 API 域名商 NS，未命中适配器或未配置适配器时记 `manual` | `--ns-table`（NS 表或结果 CSV）、可选 `--table` 补充注册商提示、域名商配置（可选） | 结果 CSV | 支持 `--dry-run`、`--offset/--limit`、`--allow-dnssec-risk`；OpenProvider 启用/未知 DNSSEC 默认记 `blocked`；不需要 CF 或服务器配置 |
| `activation` | 只轮询 CF 账号中现有 zone 的激活状态 | `--cf-config`、`--cf-account`、`--table` | 结果 CSV | 支持主表 `CF账号` 列逐行指定账号；不创建 zone、不写 DNS；缺失 zone 记 `missing-zone` 错误；可用 `--trigger-check` |
| `cf-status` | 按建站表只读批量核对 CF zone 状态与分配 NS、公共 DNS NS、注册商当前 NS、DNS 记录、邮箱转发模式与托管前缀规则、功能开关 | `--table`、CF 凭据（配置文件或环境变量，见下文）、可选域名商配置 | 只读检查结果 CSV 与控制台汇总；不修改任何远端配置 | 支持主表 `CF账号` 列逐行指定账号；默认先查指定/环境变量/表列主账号，可用 `--fallback-other-accounts` 回退其他账号；支持跳过公共 DNS 或注册商 NS 查询；可用 `--cf-defaults` 指定默认邮箱前缀配置 |
| `cf-zone-dns` | 创建/复用 zone 并按每行入口目标补齐 `@`/`www` DNS，输出 NS 表 | `--table`、CF 配置、服务器与反代目标（由主表逐行解析，`--server` 可筛选单台服务器） | CF zone/DNS、NS 表、结果 CSV（追加 `server` 列） | 支持主表 `CF账号` 列逐行指定账号、多服务器表与 `反代服务器` 列逐行目标；与完整部署的 CF 阶段共用实现；默认不写泛解析 `*`，可用 `--include-wildcard` 显式开启；`--reverse-ip` 仅用于全表目标一致时核对 |
| `cf-remove-moved` | 预览或删除 CF 账号中 `status=moved` 的 zone，释放 zone 名额 | `--cf-account`（必须显式指定单个账号）、`--cf-config`、可选 `--offset/--limit` | 默认只读预览并写结果 CSV；加 `--execute` 才逐个回读确认 `moved` 后删除 | 不触碰 `active`/`pending` 等其它状态；删除前状态变化记 `skipped-not-moved`；仅处理 `moved` 占用名额，待激活 zone 达到上限时需先激活已有 zone 后分批重跑 |
| `cf-provision` | 只对已存在 zone 执行 DNS/SSL/邮箱/安全/加速 provision | `--table`、CF 配置、服务器与逐行入口目标（由主表逐行解析，`--server` 可筛选单台服务器） | CF 配置、结果 CSV（追加 `server` 列） | 支持主表 `CF账号`、`反代服务器` 与 `邮箱前缀` 列逐行指定账号、入口目标与邮箱前缀白名单，支持多服务器表；不创建 zone；缺失 zone 记错误；默认不写泛解析 `*`，可用 `--include-wildcard` 显式开启；`--reverse-ip` 仅用于全表目标一致时核对 |
| `bt` | 只在宝塔创建空站并写 WordPress 伪静态 | `--table`、人员映射、服务器（由主表逐行解析，`--server` 可筛选） | 宝塔站点、结果 CSV（追加 `server` 列） | 按服务器分组创建客户端、预检与 PHP 回退；多服务器远端预检失败按组隔离；预查现有站点；受 `--bt-interval` 与并发控制 |
| `bt-server` | 按服务器分组上传建站批次并在各目标宝塔服务器本机新建网站（`btpython`，不走 HTTP API） | `--table`、`server_config.json`、人员映射、SSH/SCP | 各服务器远端运行目录（批次、脚本、状态、日志）、本地合并结果 CSV（追加 `server` 列） | 支持多后端服务器分组；别名为主域与 `www.<主域>`；支持 `--dry-run`/`--report`/`--only`、`--server` 筛选、`--remote-run-dir`、`--remote-script`、`--remote-timeout`；不参与部署记录 |
| `routes` | 按独立反代目标生成并推送 `routes.map`，合并后 reload 各反代 nginx | `--table`、`--admin-id`（tenants 模式）、服务器与反代目标（由主表逐行解析） | 各反代配置、本地分组 map、结果 CSV（追加 `server` 列） | 支持多后端服务器，各行以自己的后端 `ip` 作为路由目标；基础方案行不参与；全表基础方案时跳过；多目标按 `<基名>.<反代IP>.conf` 生成本地文件 |
| `nginx` | 按服务器分组上传站点表并维护目标机 nginx vhost | `--table`、服务器（由主表逐行解析，`--server` 可筛选） | 各服务器远端站点表与 nginx、结果 CSV（追加 `server` 列） | 多服务器分组执行，单组失败隔离；ledger key 含服务器名 |
| `ledger` | 查看部署记录细分进度或从历史结果 CSV 导入成功记录 | `--table`；导入时需可解析 CF 配置、服务器配置、反代目标与 provision 生效参数；`--import-result`（可重复）、`--dry-run`、`--details`（逐域名缺失阶段） | 部署记录 JSON | 不带 `--import-result` 时只读；导入只写入参数一致的成功状态；失败状态不会写入或覆盖已有成功记录 |

所有子命令支持 `--result-csv` / `--no-result-csv`、`--verbose`/`--quiet`/`--log-file`、`--offset`/`--limit` 与 `--progress-interval`（按阶段适用）。`ns`、`activation`、`cf-zone-dns`、`cf-provision`、`bt`、`routes`、`nginx` 同时支持部署记录选项 `--deploy-ledger`/`--ledger`/`-L`、`--no-deploy-ledger`、`--force-stages`/`-F`；`dnssec`、`cf-status`、`cf-remove-moved` 不参与部署记录。默认结果 CSV 位于输入表同目录，命名为 `stage_<阶段>-<输入表名>-<时间戳>.csv`；通用阶段结果 CSV（`bt`、`routes`、`nginx`、`cf` 等共享结果模型，`cf-status` 独立字段除外，`bt-server` 字段见下节）字段末尾追加 `server`（规范服务器名，不适用服务器的阶段为空），多服务器表输出一份合并结果并保持主表行顺序；退出码约定与完整部署一致。`cf-zone-dns`、`cf-provision`、`activation`、`cf-status` 与完整部署均支持主表可选 `CF账号` 列：表列非空时按行使用对应配置账号，空白行使用 `--cf-account` 默认账号（`cf-status` 还支持环境变量凭据）；账号名在联网前统一校验，结果 CSV 的 `cf_account` 列记录实际使用的账号。`cf-zone-dns`、`cf-provision`、`routes` 与完整部署共用行级反代拓扑解析：`反代服务器` 列与 `server_config.json` 的 `vps.vps_set` 校验及错误提示与完整部署一致；`--reverse-ip` 只在全表入口目标一致时用于核对，多目标批次请使用 `反代服务器` 列。多服务器表在 `bt`、`bt-server`、`nginx` 中按服务器首次出现顺序执行，某台服务器远端预检失败只隔离该组并记 `error`，其余服务器继续，最终退出码为 1。

```powershell
# 仅检查 NS 表中域名的 DNSSEC 状态（当前仅 OpenProvider 支持），不修改
python $pys/wp_site_stage.py dnssec --ns-table /path/to/domains_nameservers.csv

# 显式关闭 OpenProvider 已开启或未知状态的 DNSSEC 并回读；等待 DS 缓存过期后再改 NS
python $pys/wp_site_stage.py dnssec --ns-table /path/to/domains_nameservers.csv --disable

# 仅预览 NS 更新（可选 --table 按主表注册商提示优先路由适配器；无 API 域名商配置时全部标 manual）
python $pys/wp_site_stage.py ns --ns-table /path/to/domains_nameservers.csv --table /path/to/table.csv --dry-run

# 只建 CF zone/DNS 并写 NS 表
python $pys/wp_site_stage.py cf-zone-dns --cf-account account2 `
  --table /path/to/table.csv --ns-table /path/to/domains_nameservers.csv

# 预览 CF 账号中的 moved zone（不删除）；确认后再加 --execute 实际删除
python $pys/wp_site_stage.py cf-remove-moved --cf-account cf20 `
  --result-csv /path/to/moved-preview.csv
python $pys/wp_site_stage.py cf-remove-moved --cf-account cf20 --execute

# 只对已激活 zone 补配 provision
python $pys/wp_site_stage.py cf-provision --cf-account account2 `
  --table /path/to/table.csv --ssl-mode flexible --forward-email inbox@example.com

# 只等待激活（不修改 DNS 或宝塔）
python $pys/wp_site_stage.py activation --cf-config /path/to/cf_config.csv `
  --cf-account account2 --table /path/to/table.csv --trigger-check

# 只读批量核对建站表：zone/NS/DNS/邮箱转发/功能开关，不修改任何配置
python $pys/wp_site_stage.py cf-status --cf-config /path/to/cf_config.csv `
  --cf-account account2 --table /path/to/table.csv

# 使用环境变量账号凭据；主账号未找到域名时回退查询配置中的其他账号
python $pys/wp_site_stage.py cf-status --table /path/to/table.csv `
  --fallback-other-accounts --cf-config /path/to/cf_config.csv
```

### 服务器端建站 bt-server

`bt-server` 是宝塔建站的服务器端并行路径：本地读取统一建站主表，按主表服务器列分组，为每组生成宝塔五列批量文件（`主域,www.<主域>|根目录|0|0|PHP版本`），上传到对应服务器后通过 `/usr/bin/btpython` 执行 `create_baota_sites.py --new-site` 新建站点；不经过宝塔 HTTP API。它不要求站点文件或 `wp-config.php` 已部署，创建后写入 WordPress 伪静态，并在站点目录已有 `.user.ini` 时快照并保留原条目（空站保持宝塔默认）；不创建 FTP/数据库，不修改 SSL/DNS。

- 主表按 `server` 列逐行解析并分组，组顺序按服务器首次出现顺序；显式 `--server` 只处理该服务器组。目录为 `<sites-home>/<映射后人员目录>/<主域>/wordpress`，`sites-home` 默认 `/www/wwwroot` 且由所有服务器统一使用。缺少人员列的行跳过并记 `bt_status=skipped`；人员映射缺失时按原值作目录名并输出警告。
- 每台服务器独立执行只读 SSH 预检与 PHP 版本选择：优先使用 `--php-version` 或 `deploy_defaults.json` 的 `deploy.php_version`，该服务器未安装时回退到其已安装的最高版本（跳过纯静态 `00`），没有可用版本时仅该服务器组预检失败；不同服务器实际可使用不同 PHP。
- 默认上传当前仓库的 `sh/backup_sites/create_baota_sites.py` 到远端稳定运行目录（按主表路径派生的 `/www/bt_server/<表名>-<短哈希>`，可用 `--remote-run-dir` 覆盖），重跑同一张表复用远端状态目录、日志与结果以支持续跑；多服务器表在每台服务器上独立复用该目录。`--remote-script <path>` 可改用服务器上已安装且支持 `--new-site` 的脚本。
- `--dry-run` 上传到远端临时目录执行只读预检，不写站点或状态，也不写本地结果 CSV；`--report` 同样使用临时目录只读对账远端面板站点、vhost、域名绑定、伪静态与状态标记，并把对账结果写到本地结果 CSV；默认创建模式写本地结果 CSV，失败时仍尽量取回远端结果。多服务器表某台服务器远端预检失败只把该组记为 `error`（`note` 以 `preflight_failed` 开头），其余服务器继续，最终退出码为 1。
- 本地结果 CSV 字段为 `source_domain,target_domain,user,layer,bt_status,site_id,php,path,note,log_file,server`；一次运行输出一份合并结果，`server` 为规范服务器名，`bt_status` 取值为 `created`（新建成功）、`exists`（已存在跳过或补齐，`note` 记 `skipped`/`repaired`）、`skipped`（缺少人员等跳过）与 `error`（冲突、预检失败或创建失败）。`--report` 将远端 `ok` 映射为 `exists`、`missing` 映射为 `skipped`、`incomplete`/`conflict` 映射为 `error`。
- 远端脚本继续使用单写者锁、写前预检、逐站进度/心跳、状态标记、`nginx -t` 后统一重载一次，不自动删除站点或文件；`--remote-timeout` 默认 `3600` 秒。目标机需具有 `/usr/bin/btpython`、宝塔面板目录与已安装 PHP；创建模式需要 root。

```powershell
# 只读预检：本地校验主表并执行远端建站环境预检
python $pys/wp_site_stage.py bt-server --table /path/to/table.csv --dry-run

# 上传批次并新建网站
python $pys/wp_site_stage.py bt-server --table /path/to/table.csv

# 只读对账远端站点并写本地结果 CSV
python $pys/wp_site_stage.py bt-server --table /path/to/table.csv --report

# 单站冒烟或指定远端运行目录
python $pys/wp_site_stage.py bt-server --table /path/to/table.csv --only example.com `
  --remote-run-dir /www/bt_server/example-batch
```

实现与验收边界见 [服务器端宝塔建站阶段（bt-server）设计](DESIGN.bt-server.md)。该阶段不与完整部署共用部署记录（ledger），也不等同于 `bt` API 阶段：`bt` 仍通过 HTTP API 创建站点，并额外绑定 `*.` 通配别名，适合常规线上小批量。

### CF 只读批量状态检查

`cf-status` 按统一建站主表逐域名核对，**不创建 zone、不修改 DNS/SSL/安全/加速/邮箱，也不触发激活检查**。它复用 `cloudflare_dns_tool.py` 的只读接口与已有域名商适配器，适合批量建站后核对实际状态，或排查“zone 已激活但配置未生效”。终端默认逐域名打印检查明细（NS、DNS 记录、邮箱转发、功能开关与警告/错误）并输出汇总，同时写结果 CSV；只需要汇总时加 `--summary-only`，不需要文件时加 `--no-result-csv`，`--quiet` 则只保留警告与错误。

```mermaid
flowchart LR
    A["统一建站主表<br/>默认英文表头，兼容中文别名"] --> B["解析主账号与<br/>可选回退账号"]
    B --> C["CF API 只读查询<br/>zone/NS/DNS/设置/邮箱"]
    B --> D["公共 DNS / 域名商 API<br/>查询实际与注册商 NS"]
    C --> E["逐域名结果 CSV<br/>与控制台汇总"]
    D --> E
```

**账号与凭据优先级**：

- 主表 `CF账号` 列非空的行按表列账号名查询（必须存在于配置，未知账号在联网前报错）；表列优先于 `--cf-account`；
- 表列为空或没有该列的行使用默认账号：显式 `--cf-account` 时从配置文件（显式 `--cf-config` 或默认发现）选择并忽略环境变量凭据；未指定 `--cf-account` 且存在完整环境变量凭据时使用环境变量账号 `CF_API_TOKEN`，或同时设置 `CF_API_EMAIL` 与 `CF_API_KEY`（兼容 `CLOUDFLARE_*` 前缀）；仅设置其中一个 key/email 时直接报错；未指定账号且无环境变量凭据时从配置选择默认账号 `account1`；
- 表列含账号名时必须有可用的 Cloudflare 配置文件用于解析账号名；环境变量凭据模式下，`--cf-config` 或默认配置同时作为表列账号名与回退账号的来源，不会替换空白行的环境变量默认账号；
- 指定 `--fallback-other-accounts` 后，主账号（或表列指定账号）未命中的域名会按配置顺序在其他 CF 账号中继续查找（跳过与行主账号凭据相同的账号，仅回退查询）；若实际命中的账号与表内 `CF账号` 不一致，结果 `warnings` 会记录差异；启用该选项需要可用的配置文件且至少存在两个账号。

**查询项与结果字段**：

- `cf_account`、`account`、`zone_status`、`cf_ns`、`zone_id`：`cf_account` 为主表指定账号（空白留空），`account` 为本次实际查询/命中账号（未找到时为该行主查询账号），并记录 zone 状态与 CF 分配的 NS；未找到时 `zone_status=missing`；
- `public_ns`、`public_ns_status`：通过 Cloudflare DoH 与 Google DoH（JSON 接口）查询的公共 DNS 实际 NS；状态为 `match` / `mismatch` / `no-public-ns` / `no-cf-ns` / `error` / `skipped:disabled`；`--skip-public-ns` 可跳过；
- `registrar_ns`、`registrar_ns_provider`、`registrar_ns_status`：通过已配置 API 域名商适配器读取的当前 NS，状态为 `match` / `mismatch` / `unknown` / `not-found` / `no-cf-ns` / `error` / `skipped:no-provider` / `skipped:disabled`；未配置适配器或域名商未接入 API 时不会修改任何内容；`--skip-registrar-ns` 可跳过；可用 `--registrar-config`、`--registrar-account` 或兼容的 `--spaceship-config` / `--ss-account` 指定配置；
- `dns_record_count`、`dns_proxy`、`dns_records`：DNS 记录数量、`@`/`www` 代理状态摘要与完整记录列表（`类型 名称 内容 proxied=yes/no ttl=...`，多条用 `; ` 分隔）；
- `email_routing_enabled`、`email_routing_status`、`email_mode`、`email_prefixes`、`email_catch_all_enabled`、`email_catch_all_targets`、`email_target_verified`、`email_required_dns`：邮箱路由启用状态、当前模式（`catch-all` / `prefix-only` / `custom` / `none` / `disabled` / `unknown`）、已启用的 `wp-site:prefix:` 托管前缀、catch-all 规则与目标、目标邮箱验证状态、所需 MX/SPF/DKIM 记录是否齐全；期望前缀取主表 `邮箱前缀`/`email_prefixes` 显式值，否则回退 `deploy_defaults.json` 的 `cloudflare.default_email_prefixes`、`--cf-defaults` 或同目录 `cf_config.json` 的 `default_email_prefixes`；前缀缺失/多余、catch-all 与期望冲突、存在启用中的非托管命名规则或托管规则异常时写入 `warnings`；目标验证覆盖 catch-all 与已启用命名规则的转发目标；启用中的 catch-all 或命名规则若把邮件转发到当前 zone 同域地址，会写入 `邮箱转发目标使用当前域名下的地址，会形成转发循环: ...` 警告；非 `active` zone 跳过邮箱检查并记 `skipped:zone-not-active`；未启用时不继续读取 catch-all 与所需记录；
- `ssl_mode`、`always_use_https`、`browser_check`、`speed_brain`、`0rtt`、`early_hints`、`security_level`、`development_mode`：zone 功能开关当前值；接口未返回的项留空，不按未开启告警（例如当前 API 不返回 `speed_brain`）；返回但未开启的项写入 `warnings`；
- `result` 为 `ok` / `warn` / `error`，`warnings` 列出缺失 zone、未激活、NS 不一致、功能开关未开启、邮箱未启用/未验证/所需记录缺失等发现项，`errors` 只记录读取失败或阶段错误；
- **检查深度与范围**：本阶段没有浅/深分档参数，固定执行本节列出的只读检查；`--skip-public-ns`、`--skip-registrar-ns` 只跳过对应查询，`--summary-only` 只影响输出。检查只遍历 `--table` 中的域名，不会扫描其它 CF 账号中未列入主表的 zone；外部清单中多出的域名要先补进主表后再核对，`zone_status=active` 只是 Cloudflare 侧激活状态缓存，不代表当前公共委派仍指向 Cloudflare（注册商内部转移或重置 NS 后可能仍显示 `active`），需结合 `public_ns`、`registrar_ns` 与 RDAP 判断；也不代表 DNS 记录和邮箱转发已配置；
- **当前未覆盖项**：`dns_records` 只列出记录，不校验 `@`/`www` A/AAAA 内容是否等于期望入口 IP；邮箱检查核对配置（模式、托管前缀规则、非托管冲突、同域循环、目标验证与所需 DNS），不发送或接收测试邮件；公共 DNS 只查询 NS，不查询公共 MX/SPF/DKIM；所需记录比对基于 CF zone 内的记录。

**退出码与边界**：

- 退出码 `0` 表示检查完成且没有读取/阶段错误，允许存在 `warn` 发现项；退出码 `1` 表示存在读取错误、配置错误或回退账号读取失败；请结合结果 CSV 的 `result`、`warnings` 与 `errors` 列判断，不要只看退出码；
- 公共 DNS 查询会访问 `cloudflare-dns.com` 与 `dns.google`，网络受限或需要代理时可设置系统/环境变量代理，或使用 `--skip-public-ns`；
- 读取 WAF/Bot 等非本阶段核心项不在 `cf-status` 范围内，安全与爬虫配置审计继续使用 `cloudflare_dns_tool.py --audit-security`；邮箱目标验证依赖账号级 Email Routing 地址读取权限，托管前缀规则核对需要 Zone 级 Email Routing Rules 读取权限，缺少权限时对应项记 `errors`；
- 支持 `--workers`（默认 5，范围 1–20）、`--cf-rate-interval`（默认 0.5 秒）、`--offset/--limit`、`--summary-only`、`--result-csv` / `--no-result-csv` 与 `--log-file`；逐域名读取包含多次 API 调用，大批量建议先用 `--limit` 小批量验证并关注 429 限流，批量很大时可用 `--summary-only` 减少终端滚动，以结果 CSV 查看完整明细。

旧的独立脚本仍保留：`cf_batch_activate.py`、`cloudflare_dns_tool.py --provision`、`spaceship_api/update_nameservers.py` 与 `bt_api/create_sites.py`。它们的参数与行为未在本包里改动；批量建站工作流优先使用 `wp_site_stage.py` 或完整部署入口。

## 阶段顺序与行为

各阶段按下列顺序执行；标为并行的阶段共享同一个进程，但使用独立线程池。

1. 读取服务器配置、域名表与人员映射，解析每行入口目标，并按独立反代目标生成本地 `routes.map`。
2. 预检 `ssh`/`scp`、SSH 连通性（后端与此批次涉及的每台独立反代）、宝塔与 API 域名商配置；SSH 与配置解析失败会在写入前中止。宝塔预检会构造 `BtApi` 客户端并调用 `check_connection()` 检查面板连通性，面板不可达或 IP 白名单错误会在写入前失败。
3. 读取 Cloudflare 账号下的现有 zone，同时验证凭据；此时不创建任何资源。
4. 凭据通过后，后台依次上传并合并各独立反代服务器的 `routes.map`；全表基础方案时跳过。
5. 并发创建缺失 zone、补齐 `@`/`www` 的 DNS 记录（默认不写泛解析 `*`；加 `--include-wildcard` 时同时写入 `*`），每个域名指向该行解析出的入口 IP（基础方案为后端 IP，增强反代为反代 IP）；记录默认开启代理。
6. 写 `domains_nameservers.csv` 结果表；默认合并保留已有域名行，同域名行用本次结果更新，分批执行不会丢失之前批次的 NS 记录（已有文件不可读时按新建覆盖写入）。
7. 并行执行 API 域名商 NS 更新、Cloudflare provision、宝塔建站；各阶段开始前先检查部署记录，参数一致的成功域名跳过。
8. 等待 routes 后台任务结束，上传由解析结果生成的兼容站点表并维护目标机 nginx（不直接上传 CSV 原文）；routes 按独立反代目标、nginx 按整批参数检查部署记录。
9. 轮询未激活 zone，按 `--retry-gap` 与 `--max-retries` 等待；默认约 10 分钟窗口（首轮检查 + 最多 20 轮，每轮间隔 30 秒）；部署记录已确认 active 的域名不再轮询。
10. 对激活后仍为 `deferred:requires-active-zone` 的域名自动补配一次邮箱转发（沿用该行或默认的邮箱前缀白名单模式），成功后更新部署记录中的 provision 状态。
11. 写结果 CSV，输出汇总与失败明细；结果 CSV 的 `ledger_skipped` 列记录由部署记录跳过而免于执行的阶段。

关键行为与限制：

- **Cloudflare provision 在激活等待之前执行**：DNS、SSL 模式、基础安全与免费加速在 provision 阶段直接写入，不要求 zone 已激活；Email Routing 要求 zone 为 `active`，新 zone 此时通常为 `pending`，因此邮箱转发在首次运行中通常先记为 `deferred:requires-active-zone`；激活等待结束后，流程会对此前延期且已激活的域名自动补配一次邮箱转发，无需手工重跑整条命令。目标邮箱在当前 CF 账号未验证时会停在 `pending_verification`，普通目标邮箱需人工点击验证邮件后重跑（目标是该账号注册邮箱时通常自动验证；验证状态不跨 CF 账号共享）；详见 [Cloudflare 域名配置说明](../ReadMe@Cloudflare域名配置@SSL@邮箱转发与投诉邮件.md)。
- **CSV/Excel 格式的 Cloudflare 配置没有全局默认字段**：`ssl_mode`、`security_mode` 未通过命令行参数提供时，SSL 设置跳过、基础安全不开启；免费加速默认开启。邮箱转发默认使用行所属 CF 账号的注册邮箱（`cf_api_email`），也可用账号配置 `forward_email` 列按账号覆盖，或用 `--forward-email` 整批覆盖；只有账号无注册邮箱且无 `forward_email`/旧全局兜底时才是 `no-forward-email`。使用 `--ssl-mode`、`--security`/`--no-security` 可以覆盖或补齐，启动时会提示仍然缺失的项。
- **邮箱转发目标解析优先级**：`--forward-email`（整批显式覆盖）> 账号配置 `forward_email` 列 > 账号注册邮箱 `cf_api_email` > 默认参数 JSON `default_forward_email`（仅账号无注册邮箱时兜底）。目标地址必须在当前 CF 账号已验证；额外指定的个人邮箱未在该账号验证时返回 `pending_verification`，不修改 DNS/MX/路由、不自动回退，验证后重跑才会成功。目标邮箱与当前 zone 同域时 `provision_email` 返回 `error:`（防转发循环），不修改 DNS/MX/路由或规则；专用中转域名架构见 [Cloudflare 域名邮箱说明](../ReadMe@Cloudflare域名邮箱@EmailRouting.md)。
- **邮箱前缀白名单（仅接受指定前缀）**：主表 `邮箱前缀` / `email_prefixes` 非空时进入 `prefix-only` 模式，只接收列出的前缀（如 `support,contact`）；行内未配置时回退 `deploy_defaults.json` 的 `cloudflare.default_email_prefixes` 或 `cf_config.json` 的 `default_email_prefixes`，都为空时为 `catch-all`；行内显式 `catch-all`/`all`/`*` 可覆盖默认白名单切回 catch-all。配置流程先在目标邮箱验证通过并补齐 MX/SPF/DKIM/启用路由后，创建/启用带 `wp-site:prefix:<前缀>` 名称标记的 literal forward 规则，回读确认全部生效后再停用不再属于名单的托管规则（停用不删除），最后才禁用 catch-all；任何前缀规则失败或存在启用中的非托管冲突规则时保持 catch-all 并报错。切回 catch-all 时先恢复 catch-all 再停用托管规则。邮箱所需 MX/SPF/DKIM 任一条写入失败会返回 `error:邮箱路由所需 DNS 记录写入失败...`，不继续启用或修改路由，也不写入成功部署记录，重跑幂等重试。托管规则不做自动删除；非托管规则不修改。`Ctrl+C` 会停止后续写入并写出已完成结果，已写入规则保留，重跑幂等继续，不提供单独暂停命令。详见 [Cloudflare 域名邮箱说明](../ReadMe@Cloudflare域名邮箱@EmailRouting.md)。
- **SSL 证书生效延迟**：`flexible` 模式可在 `pending` zone 上设置，但边缘证书签发需要等待，激活等待结束不代表 HTTPS 已经可访问；工具没有证书状态查询或自动换账号逻辑。
- **未命中适配器或未接入适配器的域名商**：NS 阶段按配置顺序尝试已注册的 API 域名商适配器（内置 Spaceship、Hostinger、NameSilo、OpenProvider、Ultahost、Wix），主表 `注册商` 列对应适配器优先；未被任何适配器管理的域名标记为 `ns_action=manual`、`ns_provider=manual`，不记为错误，并在结果 CSV 的 `ns_manual_reason` 区分具体阻碍：`registrar-not-integrated`（注册商未接入适配器，如西部数码）、`provider-not-configured`（已注册适配器但本次未加载可用配置）、`account-not-covered`（已接入 API 但当前配置账号未找到该域名）、`no-api-provider`（未配置任何 API 域名商）、`unmatched-provider`（无注册商提示且未命中任何适配器）、`read-only-provider`（适配器只读）。主表内置 `西部数码`/`west.cn`（规范为 `westcn`）、`Truehost`、`GoDaddy`、`Namecheap`、`阿里云`、`腾讯云` 等本工作流未接入适配器的常见注册商别名，未知名称可在 `site_table.json` 的 `registrars` 中映射为自定义标识；这些别名只用于主表解析与 manual 待办，不代表已接入 API。Wix 通过 Premium Assets V2 自动发现域名，NS 写入 `PATCH` 仅支持恰好 2 个不同 NS；当前 NS 读取与 `GET` 回读仍返回 403，PATCH 响应回显与目标一致时按成功处理（类似 Ultahost 无回读语义，日志标明无回读）。汇总按“手动原因 + 注册商”分组并输出待办文件与后续命令；结果 CSV 记录 `registrar`（主表规范化标识）与 `ns_manual_reason`，存在 `manual` 行时自动生成同目录的 `<结果名>-manual-ns.csv`（含 `domain`、`nameserver1`、`nameserver2`、`registrar`、`registrar_name`、`user`、`ns_manual_reason`、`ns_manual_reason_text`、`next_step`）。适配器查询错误（鉴权/网络/限流等）记为 `ns_action=error` 并写入 `errors`，不会静默当成手动待办。写入请求结果不明、无法确认成功或回读/回显不一致时记为 `ns_action=unverified` 并写入提示，需要到注册商控制台核对；Ultahost 无回读接口、Wix 当前 `GET` 回读仍 403，二者请求成功且响应回显与目标一致按成功处理并记 `updated`。`--skip-ns` 可整体跳过自动更新。新增 API 域名商按 [域名商适配器开发约定](registrars/README.md) 实现适配器，并通过 `--registrar-config NAME=PATH` 配置。
- **API 幂等与恢复**：NS 阶段当前 NS 与目标一致时记 `unchanged` 且不发写请求；写请求响应异常但回读已确认时按 `updated` 处理，回读不一致/不可用记 `unverified` 而不是重复写入；Cloudflare 创建 zone 或写 DNS 记录返回异常时会回查已存在资源，POST 不自动重发；DNSSEC 关闭先读后写，原本已关闭不发写请求；宝塔已有站点保留现有跳过策略，不覆盖伪静态。
- **Cloudflare zone 名额限制（1118）与 moved 清理**：创建新 zone 返回 `HTTP 429` / `code 1118`（`You have exceeded the limit for adding zones. Please activate some zones.`）有两类常见原因。其一是待激活 zone 占用名额：新账号或大量新建 zone 尚未激活时会限制继续添加，`moved` zone 通常为空，此时 `cf-remove-moved` 无效；需先完成已有 zone 的 NS 更新并等待激活，再按每批不超过当次可用名额分批重跑剩余域名。完整部署与 `cf-zone-dns` 会在某个 CF 账号首次收到 1118 后停止继续为该账号创建 zone，后续未尝试创建的域名记 `zone_action=skipped-zone-limit` 并写入错误，其它 CF 账号不受影响；已成功创建的域名和 DNS 由部署记录保留，修正后重跑即可续接。其二是账号中大量 `status=moved` 的 zone 占用名额：使用 `wp_site_stage.py cf-remove-moved --cf-account <账号>` 先预览当前账号的 moved zone 并写出结果 CSV，确认后加 `--execute` 才逐个回读确认仍为 `moved` 并调用删除接口；状态已变化的 zone 记 `skipped-not-moved` 不删除，删除失败的记 `error` 并继续其它项，删除成功后可回查账号剩余 moved 数量。支持 `--offset/--limit` 分批验证、`--workers` 与 `--cf-rate-interval` 控制请求节奏。`cf-remove-moved` 只处理当前指定账号中的 `moved` 记录，不会删除 `active` 或 `pending` zone。
- **DNSSEC 门禁与独立关闭**：完整部署与 `ns` 阶段在需要改 NS 且适配器声明 `dnssec.read`（当前 OpenProvider）时先实时读取 DNSSEC 状态；`enabled` / `unknown` 默认记 `ns_action=blocked` 并写入 `errors`，阻止该域名更新 NS；`disabled` 继续。需先用 `wp_site_stage.py dnssec --ns-table ... --disable` 关闭 DNSSEC 并等待 DS 缓存过期（常见 24–48 小时）后再改 NS，或用 `--allow-dnssec-risk` 显式放行（会在 `dnssec_status` 记录风险状态）。`dnssec` 阶段默认只读，`--disable` 才写；先实时读取状态，原本已关闭的域名幂等跳过写请求，仅 `enabled` / `unknown` 提交关闭并回读，回读失败或回读仍非关闭记 `unverified`。完整部署不会自动把关闭 DNSSEC 与切换 NS 合并执行，也不提供重新开启。
- **宝塔已存在站点与频率控制**：建站前通过 `get_sites` 预查现有站点，命中则记为 `exists`，跳过创建与伪静态写入；若 `add_site` 响应显示已存在，同样跳过伪静态写入，避免覆盖已有站点配置。创建站点优先使用偏好配置的 PHP 版本（默认 `deploy_defaults.json` 的 `deploy.php_version` 为 `8.5`，可用 `--php-version` 或 `wp_site_stage.py bt --php-version` 覆盖）；若通过宝塔 API 读取到服务器未安装该版本，则自动回退到已安装的最高 PHP 版本（跳过纯静态 `00`），读取失败时才回退配置版本，避免因面板缺少指定版本导致建站报“指定PHP版本不存在”。`add_site` 与伪静态写入受 `--bt-interval` 间隔控制，默认 0.5 秒；并发过高仍可能导致失败率增加或出现带 `_80` 后缀的站点，建议小批量、低并发试跑。缺人员列的行会跳过宝塔建站并输出警告，但不记为失败。
- **激活轮询失败与催激活**：单个 zone 查询异常记入 `activation` 字段并在超时后汇总；达到等待上限时退出码为 3，激活阶段超时日志与汇总都会提示重跑时加 `--trigger-check` 触发一次 Cloudflare `activation_check`（只是进入优先检查队列，不代表立即 `active`）。已有 zone 会复用且 DNS/NS/provision 重跑按幂等逻辑执行；请先确认注册商侧 NS 已修改并传播，再催激活。完整部署进入激活等待前会跳过 NS 状态为 `error` / `blocked` 且已有 zone 的域名（标记 `skipped:ns-*`），仅对可能已切换 NS 的域名轮询；修复 NS 后重跑即可。
- **NameSilo 5xx/超时熔断**：NameSilo 适配器在连续多次收到 5xx 或请求超时后熔断本次运行的 NameSilo 请求，后续域名不再逐次请求与重试，直接标记 `ns_action=error` 并提示恢复后重跑；部署记录会保留已成功阶段，NameSilo 恢复后重跑未完成域名即可。
- **NS 未确认但 zone 已激活**：NS 写入请求成功但回读超时/失败时先记 `ns_action=unverified`；若后续 Cloudflare zone 已进入 `active`，流程会清除该未确认提示、改为 `updated` 并补记 NS 部署记录。注意 Cloudflare zone 的 `active` 可能是激活后的缓存状态（例如注册商内部转移重置 NS 后仍可能显示 `active`），不能单独证明当前委派正确；若 `public_ns`/`registrar_ns` 与 CF 分配 NS 不一致，仍需按 NS 重置流程恢复并回读核对。
- **注册商内部转移会重置 NS**：OpenProvider 等注册商在内部转移/账号迁移后可能把 NS 重置为默认 NS 组（如 `dns-openprovider` → `ns1/2/3.openprovider.*`），域名状态仍为 `ACT`，Cloudflare zone 也可能继续显示 `active`，但公共解析已脱离 Cloudflare，表现为站点与 `/robots.txt` 无法解析或访问。恢复时从 CF zone 取得该域名分配的 NS 对，在转移后的注册商账号用 `wp_site_stage.py ns --ns-table <NS表> --table <主表>` 重写 NS 并回读，再用 RDAP 与公共 DNS（`1.1.1.1`、`8.8.8.8`）核对；不要只凭 CF zone `active` 判断恢复成功，也不要重建已有 DNS 记录的 zone。本地与代理 DNS 缓存可能仍保留旧 NS，需刷新缓存或等待 TTL 后再验收。
- **已有 active zone 不等于已完成配置**：`cf_batch_activate.py` 只创建 zone、更新 NS 并检查激活，不写 DNS/SSL/安全/邮箱；只对"缺失 zone"子集运行部署也不会触及表内其它已有 zone。补配既有域名时应对完整表运行 `wp_site_stage.py cf-zone-dns` 与 `cf-provision`（或幂等重跑完整部署），并按结果 CSV、DNS 记录与 zone 状态复核；不要仅凭 zone 为 `active` 判断已配置。

## 手动修改 NS（无可用 API 的域名商）

注册商不提供可用 API、尚未接入适配器、或需要在浏览器控制台修改 NS 时，可按以下方式配合完成；完整流程见 [批量建站总览](../Readme@批量建站总览.md)：

1. 先用 `wp_site_stage.py cf-zone-dns` 创建/复用 zone 并生成 NS 表，或在完整部署中加 `--skip-ns --no-wait`，或使用 `cf_batch_activate.py --skip-ns`。直接运行完整部署时，未被任何 API 域名商适配器管理的域名会被标记为 `ns_action=manual` 并在汇总中提示；`--skip-ns` 则跳过全部 API 域名商 NS 更新。
2. 运行 `wp_site_stage.py ns --ns-table /path/to/domains_nameservers.csv --table /path/to/table.csv` 生成结果 CSV；也可以直接使用完整部署结果 CSV 中 `ns_action=manual` 的行。存在 `manual` 行时会自动在同目录生成 `<结果名>-manual-ns.csv`，列包含 `domain`、`nameserver1`、`nameserver2`、`registrar`、`registrar_name`、`user`、`ns_manual_reason`、`ns_manual_reason_text` 与 `next_step`，可直接作为逐域名待办。未配置 API 域名商时全部记 `manual`。
3. 按 `manual-ns.csv` 或结果 CSV 中 `ns_action=manual` 的行，登录对应注册商控制台，把每个域名的 nameservers 改为该行实际分配的两条 NS，移除旧 NS；NS 是按 zone 分配的，不能使用统一默认 NS。`ns_manual_reason` 说明阻碍类型，例如 `registrar-not-integrated` 表示注册商未接入 API（如西部数码），`provider-not-configured` 表示已有适配器但未加载可用配置，`account-not-covered` 表示已接入 API 但当前配置账号未覆盖该域名。结果 CSV 的 `ns_provider=manual` 可辅助筛选待办。
4. 用 `Resolve-DnsName -Name example.com -Type NS -Server 1.1.1.1` 或 `nslookup -type=NS example.com 1.1.1.1` 核对解析结果；如注册商启用了 DNSSEC，先按注册商流程移除旧 DS 或关闭 DNSSEC 再修改 NS（OpenProvider 可用 `wp_site_stage.py dnssec` 检查并 `--disable` 关闭，关闭后等待 DS 缓存过期）。
5. 改完 NS 并确认传播后运行激活检查：`wp_site_stage.py activation --cf-config /path/to/cf_config.csv --cf-account account2 --table /path/to/table.csv --trigger-check`，或 `cf_batch_activate.py --skip-ns --wait --trigger-check`，或 `cloudflare_dns_tool.py --list-zones --zone-status all`。汇总中会直接打印带当前账号与主表路径的 `activation --trigger-check` 与 `cf-provision` 下一步命令；`--trigger-check` 只触发 CF 优先检查队列，不代表立即 `active`。
6. 激活后运行 `cf-provision` 补配此前延期的邮箱转发，或按原参数幂等重跑完整部署；如等待超时，先核对注册商侧 NS 与 DNSSEC，再用 `--trigger-check` 重试。
7. 同一批表中同时包含已接入 API 域名商与其他域名商域名时，未被任何适配器管理的域名自动记为 `manual`，其余流程继续执行；也可以拆分为两个域名表分别处理，或整批使用 `--skip-ns` 后手动处理全部域名。未知注册商名称可在 `site_table.json` 的 `registrars` 中映射为自定义标识（如 `"我的商": "westcn"`），程序会按 manual 待办处理。详细控制台操作与混合批次说明见 [Cloudflare 账号添加域名、获取 NS 与激活](../ReadMe@CF账号添加域名@获取NS与激活.md)。

## 日志与结果

控制台日志格式为：

```shell
[09:15:30] [MAIN] 服务器=server2，部署 IP=192.0.2.20，默认反代 IP=198.51.100.30
[09:15:30] [MAIN] 反代目标：基础方案(反代=后端 192.0.2.20)=5行；反代 vps1(198.51.100.30)=7行
[09:15:30] [CF] 现有 zone=10，待创建=2，目标域名=12
[09:15:31] [BT] 宝塔建站 5/12（42%）成功=5 失败=0 速率=1.2/s 预计剩余=6s
```

长任务按 `--progress-interval` 节流输出完成数、失败数、速率与预计剩余时间；激活等待按 `--wait-log-interval` 输出心跳；并发阶段用 `[CF]`、`[NS]`、`[BT]`、`[ACTIVATE]` 等前缀区分来源，并在每个并行阶段结束时输出耗时。NS/DNSSEC 阶段启动日志会显示各域名商账号数与节流间隔，结束汇总会显示 `NS 处理来源`/`DNSSEC 处理来源` 分布；DNS 写入默认逐条输出每条记录及其操作结果（类型、名称、内容、状态与说明）；默认控制台只显示第三方库 WARNING 及以上，`--verbose` 才显示库 INFO。`--log-file` 写出的文件固定记录 DEBUG 级别、完整时间戳、级别与阶段线程名（如 `cf-zone`、`ns-update`、`bt-site`）并保留第三方库日志，控制台级别仍由 `--verbose`、默认 `INFO`、`--quiet` 控制。`--quiet` 适合在后台批处理时减少终端输出，同时通过日志文件和结果 CSV 保留完整明细。

结果 CSV 默认写在域名表同目录，字段包括域名、人员、注册商、CF账号、zone 动作与状态、NS、DNS、NS 动作、手动原因、provision 各子项、宝塔、激活与错误列表：

- `registrar`：主表 `注册商` 列规范化后的标识，如 `spaceship`、`ultahost`、`westcn`；未填写为空
- `cf_account`：该行实际使用的 Cloudflare 账号名（来自主表 `CF账号` 列或默认账号解析结果）
- `zone_action`：`created` / `reused` / `error` / `skipped-zone-limit`（同一 CF 账号达到添加 zone 数量上限 1118 后，未继续尝试创建的域名），以及 `cf-remove-moved` 阶段的 `would-remove` / `removed` / `skipped-not-moved` / `error`
- `zone_status`：CF 当前状态，常见为 `pending` / `active` / `moved`；`cf-remove-moved` 删除前会更新为回读到的状态
- `nameserver1`、`nameserver2`：CF 分配的 NS
- `dns_status`：CF 阶段 `@`、`www` 记录结果（开启 `--include-wildcard` 时还包含 `*`）
- `ns_action`：`updated`（已回读确认，或如 Ultahost、Wix 请求成功且响应回显一致）/ `unchanged` / `would-update`（仅 `--dry-run`）/ `blocked`（DNSSEC 为 `enabled` 或 `unknown` 且未放行）/ `unverified`（写入结果不明、无法确认成功或回读/回显不一致）/ `manual` / `error` / `skipped`
- `ns_provider`：命中的 API 域名商与账号（如 `spaceship:account1`），人工兜底为 `manual`，未处理为空
- `ns_manual_reason`：仅 `manual` 时记录原因代码：`registrar-not-integrated`（注册商未接入 API 适配器）、`provider-not-configured`（该注册商有适配器但本次未加载可用配置）、`account-not-covered`（当前配置账号未覆盖该域名）、`no-api-provider`（未配置可用 API 域名商）、`unmatched-provider`（无注册商提示且未命中任何已配置适配器）、`read-only-provider`（适配器只读）
- `dnssec_action`：`disabled`（本次关闭并回读确认）/ `unchanged`（原本已关闭或幂等跳过）/ `would-disable`（只读检查发现 `enabled` 或 `unknown`）/ `unverified`（关闭已提交但回读未确认）/ `manual` / `error` / `skipped`
- `dnssec_provider`：DNSSEC 阶段或 NS 门禁命中的 API 域名商与账号，人工兜底为 `manual`，未处理为空
- `dnssec_status`：观察到的 DNSSEC 状态：`enabled` / `disabled` / `unknown`
- `provision_activation`：完整部署中固定为 `skipped`，以 `activation` 列为准
- `provision_dns`、`provision_email`、`provision_email_mode`、`provision_email_prefixes`、`provision_ssl`、`provision_security`、`provision_error`：provision 各子项结果；`provision_email_mode` 为 `catch-all` 或 `prefix-only`（旧记录可能为空）
- `bt_status`：`created` / `exists` / `error` / `skipped`
- `activation`：激活等待结果，例如 `active` 或 `pending:pending`
- `errors`：域名级错误汇总（分号分隔）

存在 `ns_action=manual` 时，同目录还会生成 `<结果名>-manual-ns.csv` 手动待办文件；终端汇总按“手动原因 + 注册商”分组，列出待办文件路径与后续 `activation --trigger-check`、`cf-provision` 命令。未启用结果 CSV（`--no-result-csv`）时不生成待办文件。`ledger_skipped` 列记录本次由部署记录跳过的阶段（分号分隔，如 `cf;ns;provision;bt;activation;nginx`），其余字段保留记录中的状态证据。

失败汇总在控制台只预览前若干条，完整信息以 CSV 为准。

长时间批量部署可另开终端用 `pys/wp_site_watch.py` 跟随日志文件；它只读日志、从启动时末尾开始跟踪，发现日志长时间无增长、窗口内错误/5xx 激增、指定进程退出但无汇总行或超过最大监视时长时提前退出并给出原因：

```shell
python wp_site_watch.py --log /path/to/deploy_results/logs/deploy.log --pid 12345
```

退出码 `0` 表示检测到部署汇总结束标记；`1` 为参数或日志文件错误；`2` 为日志长时间无增长；`3` 为短时间错误/5xx 激增；`4` 为超过最大监视时长；`5` 为目标进程退出但未检测到汇总标记。

## 部署记录与二次执行

部署记录是本地成功状态缓存，不替代结果 CSV，也不替代对远端状态的核对。完整部署与独立阶段共用同一个记录文件，因此可以用独立阶段补跑一部分后再用完整部署收口；所有成功状态按阶段增量原子写回，中断时已完成的域名仍会保留记录。

```mermaid
flowchart TB
    T["主表 + 当前生效参数"] --> F["按域名×阶段计算参数指纹"]
    L["deploy_results/主表名.deploy-ledger.json"] -.-> C{"记录成功且指纹一致?"}
    F --> C
    C -->|"是"| S["跳过该阶段<br>结果 CSV 标记 ledger_skipped"]
    C -->|"否 / 无记录"| R["正常执行阶段"]
    R -->|"成功"| W["原子写回部署记录"]
    R -->|"失败 / 中断"| N["不记为成功"]
```

各阶段的跳过条件和参数指纹：

- `cf`（zone 与 DNS）：需要记录中的 `zone_id`、两条 nameserver 与有效 `dns_status`，且 CF账号、后端 IP、入口 IP、期望记录名（`@`/`www`，开启 `--include-wildcard` 时为 `@`/`www`/`*`）、记录类型、代理开关与 TTL 全部一致；旧记录包含额外 `*` 时仍覆盖当前期望记录即可复用。
- `ns`：需要目标 NS 对一致，且记录状态为 `updated` 或 `unchanged`；`manual`、`unverified`、`blocked`、`error` 不记为成功，不跳过。
- `provision`：需要 zone_id、入口 IP、DNS 记录参数与生效的 `ssl_mode`、按账号解析出的 `forward_email`、邮箱前缀白名单（仅非空时写入参数指纹）、`security`、`optimize` 一致，且结果无 error、SSL/安全/DNS 状态有效；邮箱转发为 `deferred:requires-active-zone` 时记录核心 provision 已成功，激活后补配为 `ok` 时更新记录；`pending_verification` 不记为成功；前缀模式要求证据中的 `email_mode=prefix-only` 且 `email_prefixes` 与参数一致，旧 catch-all 记录缺少这两个字段时仍兼容。完整部署在激活后自动补配；独立 `cf-provision` 阶段遇到激活记录为 `active` 且邮箱为 deferred 的域名时只补配邮箱，若尚无激活记录则照常执行 provision 由 CF 当前状态判断。
- `bt`：需要服务器名称/IP、`sites_home` 与人员映射后的用户目录一致，结果为 `created` 或 `exists` 且伪静态写入成功。
- `activation`：需要 CF账号与 zone_id 一致，结果为 `active`。
- `routes`：按独立反代目标记录指纹，包含目标 IP、远端 map 路径、scheme/reverse-mode/admin-id 与 map 行内容；基础方案行不参与。
- `nginx`：按整批记录指纹，包含服务器名称/IP、远端站点表路径与排序后的域名列表；`--force-nginx` 总是重跑且不跳过。

**细分配置进度（审计与续接）**：`wp_site_stage.py ledger` 在阶段记录基础上派生更细的进度，不改变记录文件结构：`zone`（CF zone/分配 NS）、`dns`（DNS 记录 `@`/`www` 配置，取 `cf` 阶段 `dns_status` 或 `provision` 阶段 `record_status` 中覆盖所需记录的一项）、`ns`（自动 NS 成功）、`provision`、`ssl`、`security`（基础安全/加速）、`email`（仅 `ok` 记为完成，`deferred:requires-active-zone` 等单独统计）、`bt`、`activation`。默认输出各细项覆盖数量与邮箱状态分布；加 `--details` 会逐域名列出 `missing=` 缺失阶段以及 `dns` 来源、`email`、`ns`、`ssl`、`security`、`bt`、`activation` 状态，可直接用于审计和续接。只统计主表中的域名；主表没有 ledger 记录的域名会全部记为缺失。

记录行为与边界：

- 参数变化、无记录、强制重跑或记录格式异常时不跳过；真正执行前会清除该阶段旧记录，失败或中断不会留下成功记录。记录文件损坏时先备份为 `<文件名>.corrupt-<时间戳>` 再忽略旧内容。
- `--force-stages` 可用短选项 `-F`，阶段名可写 `cf`、`ns`、`provision`、`bt`、`activation`、`routes`、`nginx` 或 `all`；记录路径可用 `--deploy-ledger` / `--ledger` / `-L`。
- **分批表共享记录**：记录默认按输入表名生成；`wp_site_table.py diff` 生成的批次子表若未显式传 `--deploy-ledger /path/to/deploy_results/<主表名>.deploy-ledger.json`，会使用 `<批次表名>.deploy-ledger.json` 而无法命中主表进度，跨批次续跑和最终完整主表收口应指向同一份记录。
- **未激活域名与邮箱补配收口**：激活等待超时的域名不写 `activation` 记录，`provision` 保留 `deferred:requires-active-zone`；若 zone 之后已变为 `active`，带共享记录用同一张批次表重跑完整部署即可跳过已成功阶段，只检查剩余未激活域名并补记 `activation`、自动补配邮箱和更新 `provision` 记录；仍在等待时可加 `--trigger-check`。
- `ledger` 子命令不带 `--import-result` 时只读显示细分阶段覆盖数量（含 `dns`/`ssl`/`security`/`email` 等）与邮箱状态分布，加 `--details` 输出逐域名缺失阶段；带一个或多个 `--import-result` 时按当前主表、CF账号、服务器、反代目标与 provision 生效参数计算指纹并导入历史结果 CSV 中的成功状态，`--dry-run` 只预览。导入只接受含 `domain` 列的结果文件，空值、`manual`、`unverified`、`blocked`、`error`、`pending_verification` 等状态不会导入；已有记录会被同阶段的新成功结果覆盖。
- 部署记录只是“本机记录过的成功”，不会发现远端被手工改动、zone 被删除或域名转到其它账号等外部变化；需要重新核对时删除对应记录、使用 `--force-stages`，或运行 `cf-status` 只读检查。
- `--log-file` 未指定时不写日志文件；建议与其他运行记录一起放入专门的目录（例如 `deploy_results/logs/`），避免与源码、输入表和配置混放。

```powershell
# 查看当前部署记录进度（细分阶段覆盖）
python $pys/wp_site_stage.py ledger --table /path/to/table.csv

# 逐域名列出缺失阶段与 DNS/邮箱/激活状态（审计与续接）
python $pys/wp_site_stage.py ledger --table /path/to/table.csv --details

# 预览并导入历史结果（导入前只读预览）
python $pys/wp_site_stage.py ledger --table /path/to/table.csv `
  --import-result /path/to/result.csv --dry-run
python $pys/wp_site_stage.py ledger --table /path/to/table.csv `
  --import-result /path/to/result-1.csv --import-result /path/to/result-2.csv

# 强制重跑 provision 与 nginx；其他已记录阶段仍按记录跳过
python $pys/deploy_wpsitesonline.py --table /path/to/table.csv --cf-account account2 `
  --force-stages provision,nginx

# 禁用部署记录（回到每次实际检查/写入的行为）
python $pys/deploy_wpsitesonline.py --table /path/to/table.csv --cf-account account2 `
  --no-deploy-ledger
```

## 退出码

| 退出码 | 含义 |
| --- | --- |
| `0` | 所有阶段完成，且没有记录的失败项 |
| `1` | 存在失败项，或配置/预检/阶段执行失败 |
| `2` | 命令行参数错误（argparse 约定） |
| `3` | 部署完成，但激活等待达到上限 |
| `130` | 用户中断 |

PowerShell 包装对退出码 `3` 输出警告并返回 `$false`；对其它非零退出码输出错误并返回 `$false`。需要精确退出码时直接调用 Python 入口。

## PowerShell 包装

`PS/WpOnline/WpOnline.psm1` 中的 `Deploy-WpSitesOnline` 保留原参数名，并改为只透传调用方显式指定的参数；未指定的参数由统一部署默认参数与 Python 内置默认值解析，不再用旧 PowerShell 会话变量或旧默认值覆盖配置文件：

```powershell
Deploy-WpSitesOnline -FromTable /path/to/table.csv -CfAccount account2
Deploy-WpSitesOnline -Defaults /path/to/deploy_defaults.json
Deploy-WpSitesOnline -FromTable /path/to/table.csv -UltahostProxy http://127.0.0.1:<port>
Deploy-WpSitesOnline -ShowEffectiveConfig
```

- `-FromTable` 可省略，此时必须存在部署默认参数 JSON 且其中的 `table` 已配置；`-HostName` 仍可由主表服务器列推导。
- 常用透传参数包括 `-Defaults`、`-NoDefaults`、`-UltahostProxy`、`-RegistrarProxy`、`-ResultCsv`、`-LogFile`、`-ForceStages`、`-TriggerCheck`、`-NoWait`、`-ShowEffectiveConfig`；其余原有参数仅在显式调用时传给 Python。
- 包装通过环境变量 `PYS`（PowerShell 中为 `$env:PYS`）定位本包目录，未设置时按模块位置回退到仓库路径；Python 解释器默认使用 `python`，可用 `PYTHON` 环境变量覆盖。这里的 `PYS` 与命令行示例中用于简化路径的 shell 变量 `$pys` 不是同一个机制。
- 不暴露 `--skip-*`、`--workers`、`--ssl-mode` 等全部 Python 选项；需要完整能力时直接调用 Python 入口。

## 目录结构

`wp_site_deploy/` 不再列出完整文件树，按职责分组如下（可按需运行 `fd` 或 `ls` 查看实时列表）：

| 路径 | 职责 |
| --- | --- |
| `deploy_wpsitesonline.py` | 跨平台完整流程入口，可从任意工作目录运行 |
| `wp_site_stage.py`、`wp_site_deploy/stage_cli.py` | 独立阶段入口与各阶段子命令实现 |
| `wp_site_table.py`、`wp_site_deploy/site_table.py`、`table_diff.py` | 统一建站主表预检、规范化导出、剩余差异与分批表生成、表头别名、多余列忽略与服务器 IP 提取 |
| `wp_site_watch.py`、`wp_site_deploy/watch.py` | 部署日志看门狗：检测卡死、5xx/错误激增、进程提前退出与部署汇总标记 |
| `wp_site_feishu.py`、`wp_site_deploy/feishu/` | 飞书表格待部署队列：拉取筛选生成快照、manifest 与回写最终状态；设计见 [飞书表格待部署队列接入设计](DESIGN.feishu-table-source.md) |
| `wp_site_local.py`、`wp_site_deploy/local/` | 本地批量建站阶段（preflight/build/clean/package/robots/db-url/db-title），说明见 [本地建站阶段](local/README.md) |
| `wp_site_deploy/__main__.py`、`cli.py`、`options.py` | `python -m wp_site_deploy` 入口、参数解析与选项模型 |
| `wp_site_deploy/pipeline.py`、`stage_cli.py`、`paths.py`、`config.py`、`defaults.py` | 阶段编排、独立阶段入口、默认路径发现、配置解析、统一部署默认参数加载与优先级合并 |
| `wp_site_deploy/ledger.py`、`ledger_import.py` | 部署记录读写/参数指纹/跳过规则、历史结果 CSV 导入与进度汇总 |
| `wp_site_deploy/tables.py`、`models.py`、`report.py` | 域名表/NS 表解析、运行时状态模型、结果 CSV 与汇总 |
| `wp_site_deploy/remote.py`、`logging_utils.py`、`deps.py` | SSH/SCP 封装、日志与进度、复用现有工具库 |
| `wp_site_deploy/stages/cloudflare.py`、`spaceship.py`、`bt.py`、`bt_server.py`、`nginx.py`、`routes.py`、`activation.py`、`cf_status.py` | 各阶段实现（`spaceship.py` 现为兼容包装；`cf_status.py` 为只读批量状态检查；`bt_server.py` 为服务器端新建网站） |
| `wp_site_deploy/registrars/` | API 域名商适配层：契约、引擎、注册表与 `providers/` 下各内置适配器；约定见 [开发约定](registrars/README.md) |
| `wp_site_deploy/tests/` | 离线测试集，不访问真实 API |

各阶段只依赖 `models`、`errors`、`logging_utils` 与对应工具库；需要调整某一阶段时不必改动 CLI 或主流程。

## 验证

```bash
cd wp/woocommerce/woo_df/pys
python -X utf8 -m pytest wp_site_deploy/tests -q
ruff check wp_site_deploy wp_site_stage.py deploy_wpsitesonline.py wp_site_table.py cf_batch_activate.py
pyright wp_site_deploy wp_site_stage.py deploy_wpsitesonline.py wp_site_table.py
python deploy_wpsitesonline.py --help
python wp_site_stage.py --help
python wp_site_table.py --help
python wp_site_local.py --help
python wp_site_feishu.py --help
python wp_site_table.py validate --table /path/to/table.csv
python deploy_wpsitesonline.py --cf-account account2 \
  --table /path/to/table.csv --local-debug
```

现有离线测试覆盖统一建站主表解析（默认英文表头、列顺序与多余列忽略、中文别名兼容、带修饰噪音的服务器值 IP 提取、TSV/CSV、编码、表头与注册商/CF账号/反代服务器别名、字段校验、服务器分组与 `--server` 筛选、CF账号预检与导出）、行级反代目标解析（留空继承所属服务器 `ip_reverse`、显式与所属后端同值的基础方案、独立反代与 `vps.vps_set` 校验、多服务器表按行混合与分组）、按独立反代分组的 `routes.map` 生成与路径派生（多服务器行使用各自后端 IP）、按行 Cloudflare DNS 目标与混合 A/AAAA 记录类型、`bt`/`bt-server`/`nginx` 多服务器分组执行与远端预检失败隔离、结果 CSV `server` 列、NS 表读取、远端站点表生成、配置解析、CLI 参数、NS/结果 CSV，以及 Cloudflare、Spaceship、宝塔与激活阶段的基础流程，包括 provision 配置优先级、激活后邮箱补配、Cloudflare `moved` zone 预览/回读确认后删除与异常记录、`cf-status` 只读批量检查（账号与环境变量优先级、主表 CF账号 列逐行路由、跨账号回退与账号不一致警告、公共 NS DoH 解析与回退、注册商 NS 状态、DNS/设置/邮箱转发/功能开关字段、警告与读取错误退出码）、主表 CF账号 驱动的 zone/DNS、provision、激活与邮箱补配多账号路由、宝塔预查与已有站点跳过伪静态、域名商适配器注册/默认发现/错误分类/无效默认配置跳过、Hostinger/NameSilo/OpenProvider/Ultahost/Wix 适配器、批量列表索引与账号限定、回读与未确认语义、读请求有界重试与写请求不自动重发、写后回读对账、请求节流熔断、OpenProvider DNSSEC 状态解析/幂等关闭/回读与 NS 门禁、部署记录参数指纹/原子写回/损坏备份/强制阶段、历史结果导入与完整流程跳过，以及独立阶段入口；测试不访问真实 API。真实 Cloudflare、各域名商 API（包括 OpenProvider DNSSEC 关闭真实写入）与宝塔接口的完整端到端行为仍需在测试环境验证；接入真实账号时建议先执行 `ns --dry-run --table /path/to/table.csv` 与 `--limit` 小批量验证，删除 moved zone 前先运行 `cf-remove-moved` 预览核对清单；`cf-status` 建议先用 `--limit` 小批量核对结果列与权限。

## 相关文档

- [建站命令行说明](../Readme@建站命令行说明.md)
- [批量建站总览：流程、域名商接入与阶段独立执行](../Readme@批量建站总览.md)
- [服务器端宝塔建站阶段（bt-server）设计](DESIGN.bt-server.md)
- [同表多服务器阶段设计](DESIGN.multi-server-table.md)
- [飞书表格待部署队列接入设计](DESIGN.feishu-table-source.md)
- [飞书在线表格自动化说明](../ReadMe@飞书在线表格自动化@服务与API说明.md)
- [本地建站阶段 wp_site_local](local/README.md)
- [域名商适配器开发约定](registrars/README.md)
- [Cloudflare 账号添加域名、获取 NS 与激活](../ReadMe@CF账号添加域名@获取NS与激活.md)
- [Cloudflare 域名配置、SSL、邮箱转发与投诉邮件](../ReadMe@Cloudflare域名配置@SSL@邮箱转发与投诉邮件.md)
- [Cloudflare DNS 工具](../cf_api/cloudflare_dns_tool.py)
- [Cloudflare DNS 工具说明](../cf_api/ReadMe.md)
- [Spaceship API](../spaceship_api/spaceship_api.py)
- [宝塔 API](../bt_api/btapi.py)
