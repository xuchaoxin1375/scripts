[toc]

> **文档定位**：本文是批量建站的命令行操作说明与常见问题参考；流程总览、已接入域名商、新 API 域名商接入约定、无 API 人工配合与各环节独立执行见 [批量建站总览](Readme@批量建站总览.md)。首次接触批量建站时先读总览，再按需回到本文查命令。

## 概述

在当前的批量建站方案下，建站人员需要做的工作已大幅减少，早期需要人工点击的操作基本实现了脚本化和自动化，包括：

- 收集并统一采集人员提交的域名到在线表格（Google 表格、金山表格等，腾讯表格起步较晚且功能不完整）；
- 域名提交购买（这一步通常手动，或由购买人员定期查看在线表格，购买后把状态改为待部署）；
- 在宝塔面板中添加对应网站（通过 API 批量添加，并一并写入 WordPress 伪静态）；
- 在 Cloudflare（简称 CF）中添加域名、配置 DNS、SSL、安全与加速选项，必要时配置网站域名邮箱转发；
- 通过 API（优先，内置 Spaceship、Hostinger、NameSilo、OpenProvider、Ultahost、Wix）或在注册商控制台手动修改域名的 DNS 服务器（nameservers，简称 NS）为 Cloudflare 分配的 NS；
- 等待 Cloudflare 检查并激活域名后，网站即可通过 HTTPS 访问。

当前推荐使用 Python 主实现 `deploy_wpsitesonline.py` 与 `wp_site_deploy` 包：不依赖 PowerShell，支持并发、阶段跳过、日志文件与结果 CSV。PowerShell 命令 `Deploy-WpSitesOnline` 当前是转发到同一个 Python 入口的薄包装，保留原命令名与部分参数；完整能力请直接使用 Python 入口。

只需要重跑单个环节时使用 `wp_site_stage.py`（如 `wp_site_stage.py dnssec`、`ns`、`activation`、`cf-status`、`cf-zone-dns`、`cf-remove-moved`、`cf-provision`、`bt`、`bt-server`、`routes`、`nginx`、`ledger`）。完整部署与独立阶段默认读写桌面 `deploy_results/<主表名>.deploy-ledger.json` 部署记录，参数一致的成功阶段再次执行时跳过；可用 `--no-deploy-ledger` 关闭或 `-F/--force-stages` 强制重跑，详见下文“部署记录与二次执行”。

本流程不包含：网站数据上传、解压与部署（通常通过 SFTP 传输到服务器合适位置，再由服务器侧脚本定时或手动解压部署），以及 Cloudflare 证书签发状态查询和跨账号迁移自动化。

## 建站主流程

1. 准备域名表、服务器配置、Cloudflare 配置、API 域名商配置（内置 Spaceship、Hostinger、NameSilo、OpenProvider、Ultahost、Wix；自动发现 `domain_accounts` 配置）和人员映射；部署命令会先读取配置与域名表，按 `server`（服务器）与可选 `reverse_server`（反代服务器）列解析每行入口目标，并按独立反代目标生成本地 `routes.map`。
2. 在 Cloudflare 账号中创建或复用 zone，写入 `@`、`www` 的 DNS 记录（默认不写泛解析 `*`；需要时显式加 `--include-wildcard`），并写回 `domains_nameservers.csv`；写回时默认合并保留已有域名行，同域名行用本次结果更新，分批执行不会丢失之前批次的 NS 记录。主表 `cf_account`（CF账号）列非空的行使用该账号，空白行使用 `--cf-account` 默认账号；DNS 记录默认开启橙云代理，每个域名的目标 IP 按行解析：`reverse_server`（反代服务器）列留空时取服务器配置（`servers.csv`，兼容旧版 `server_config.json`）的 `ip_reverse`（缺失时取 `ip`），显式填值时以表列为准（基础方案指向后端 IP，增强反代指向反代 IP）。
3. 并行执行 API 域名商 NS 更新（内置 Spaceship、Hostinger、NameSilo、OpenProvider、Ultahost、Wix 适配器；未命中或只读适配器的域名记 `manual` 并记录 `ns_manual_reason`，写入结果不明或确认不一致的记 `unverified`；Ultahost 无回读接口、Wix 当前 NS 与 `GET` 回读仍 403，二者请求成功且响应回显与目标一致时按成功处理并记 `updated`；OpenProvider 的 DNSSEC 为启用/未知时默认记 `blocked` 并阻止改 NS，需先关闭 DNSSEC 或显式 `--allow-dnssec-risk`）、Cloudflare provision（DNS 幂等补齐、SSL 模式、基础安全、免费加速，以及可行时的邮箱转发）和宝塔建站。
4. 等待后台各独立反代 `routes.map` 上传合并完成，上传站点表并维护目标机 nginx；`routes.map` 在 CF 凭据校验通过后即后台启动，与上一步并行；基础方案行不生成路由，全表基础方案时自动跳过 routes。
5. 轮询未激活 zone，等待 Cloudflare 判为 `active`；对激活后才满足条件的邮箱转发自动补配一次。
6. 输出结果 CSV 与控制台汇总。之后由用户通过 SFTP 等方式上传站点数据并部署（本流程不处理）。

主流程与并行阶段可用下图概括：

```mermaid
flowchart TB
    A["准备配置与域名表<br>生成 routes.map"] --> B["读取 CF 现有 zone<br>校验凭据"]
    B --> C["后台上传合并<br>routes.map"]
    B --> D["创建或复用 zone<br>写 DNS 与 NS 表"]
    D --> P
    subgraph P["并行阶段"]
        direction LR
        N["更新 NS<br>API 或 manual"]
        V["CF provision<br>SSL / 安全 / 加速 / 邮箱"]
        T["宝塔建站<br>预查并写伪静态"]
        N ~~~ V ~~~ T
    end
    C --> R["等待 routes 后<br>维护目标机 nginx"]
    P --> R
    R --> W["轮询 CF 激活"]
    W --> F["自动补配邮箱转发"]
    F --> G["输出结果 CSV<br>与汇总"]
```

图中的并行阶段由线程池同时执行；`routes.map` 后台上传在 CF 凭据校验通过后即启动，与 CF zone/DNS 及并行阶段重叠，并在目标机 nginx 前汇合。邮箱转发要求 zone 为 `active`，因此在首次 provision 中通常先记为延期 `deferred:requires-active-zone`，再由激活后的补配步骤处理；目标邮箱在当前 CF 账号未验证时记为 `pending_verification`，普通邮箱需要人工点击验证邮件后重跑（若目标是该 CF 账号注册邮箱通常自动验证）。

部分步骤不严格分先后：Cloudflare 的 DNS、SSL、基础安全与加速配置可在 zone 为 `pending` 时写入；API 域名商 NS 更新、Cloudflare provision 与宝塔建站在同一阶段并行执行。以下环节存在明确的前置条件或等待关系：

- **DNSSEC 与 NS**：OpenProvider 域名在 NS 需要变更时先检查 DNSSEC，状态为 `enabled` / `unknown` 且未显式使用 `--allow-dnssec-risk` 时会记 `ns_action=blocked` 并阻止改 NS；先用 `wp_site_stage.py dnssec --disable` 关闭并等待 DS 缓存过期（常见 24–48 小时）后再改 NS。完整部署不会自动关闭 DNSSEC。
- **Cloudflare 邮箱转发**要求 zone 已激活（`active`）且目标邮箱在当前 CF 账号已验证；目标地址验证按账号独立，不跨账号共享。zone 尚未激活时会在首次 provision 中记为 `deferred:requires-active-zone`，由激活后的补配步骤继续；目标邮箱未验证时记为 `pending_verification`，普通邮箱需要人工点击验证邮件后重跑，账号注册邮箱通常自动验证。
- **Cloudflare 边缘证书**在 SSL 模式设为 `flexible` 后仍需等待 Cloudflare 签发，常见为几分钟到数小时，少数情况更久；等待期间 HTTPS 访问可能失败，工具会等待 zone 激活，但不会等待证书签发完成。

完整的并行与串行依赖分类、独立阶段顺序见 [批量建站总览](Readme@批量建站总览.md)。

## 快速开始

`$pys` 指仓库的 `wp/woocommerce/woo_df/pys` 目录，可在 shell 中配置该变量以简化绝对路径。`deploy_wpsitesonline.py` 可从任意工作目录执行：

```powershell
python $pys/wp_site_table.py validate --table /path/to/table.csv
python $pys/deploy_wpsitesonline.py --cf-account account2 `
  --table /path/to/table.csv
```

统一建站主表路径通过 `--table` 显式传入，或在部署默认参数 `deploy_configs/deploy_defaults.json` 的 `table` 字段配置；后端服务器由主表 `server`/`服务器` 列逐行映射到服务器配置（优先 `servers.csv`，兼容旧版 `server_config.json`），可选的 `reverse_server`/`反代服务器` 列按行指定 Cloudflare 入口目标。核心独立阶段支持同表多服务器自动分组，显式 `--server` 作为服务器筛选器；完整部署仍要求单服务器表，`--server` 必须与主表一致。首次使用或修改主表后，建议先预检，再做只解析本地配置的调试运行：

```powershell
python $pys/deploy_wpsitesonline.py --cf-account account2 `
  --table /path/to/table.csv --local-debug

# 使用统一部署默认参数（命令行显式参数优先）
python $pys/deploy_wpsitesonline.py --defaults /path/to/deploy_defaults.json --local-debug
python $pys/deploy_wpsitesonline.py --show-effective-config
```

PowerShell 包装入口只透传显式参数，未指定项由部署默认参数与环境变量解析：

```powershell
Deploy-WpSitesOnline -FromTable /path/to/table.csv -CfAccount account2
Deploy-WpSitesOnline -Defaults /path/to/deploy_defaults.json -LocalDebug
Deploy-WpSitesOnline -ShowEffectiveConfig
```

直接调用 Python 时不读取 PowerShell 会话变量 `$cf_config`、`$spaceship_config` 等；配置路径通过命令行参数、`deploy_defaults.json` 的 `paths`/`registrars`，或 `DESKTOP`、`DEPLOY_CONFIGS`、`SP_CONFIG_PATH`、`WP_TEAM_JSON` 环境变量指定。详细参数、默认值与优先级见 [wp_site_deploy/README.md](wp_site_deploy/README.md) 的“统一部署默认参数 deploy_defaults.json”。

### 依赖与代码准备

代码从仓库获取：

```powershell
git clone --recursive --depth 1 --shallow-submodules https://gitee.com/xuchaoxin1375/scripts.git C:/repos/scripts
setx PsModulePath C:/repos/scripts/PS
```

直接调用 Python 需要准备以下环境：

- Python 3.11 或更高版本；
- 必需依赖 `requests`；Cloudflare 配置使用 CSV 时需要 `pandas`，使用 Excel 时还需要对应的 pandas 读取引擎（如 `openpyxl`）；Spaceship 配置为 `.xlsx` 时需要 `openpyxl`；
- 本机 `ssh`、`scp` 命令可用，已为部署服务器与反代服务器配置 SSH 公钥登录；
- 宝塔面板 API 已开启，当前出口 IP 在面板 IP 白名单中。

详情参考 [Readme@Env.md](../Readme@Env.md)。

## 飞书表格待部署队列来源

除了手工准备主表，也可以用飞书在线表格作为待部署队列（入口 `wp_site_feishu.py`）。前置条件：自建应用凭据与默认目标表从本地未提交的 `deploy_configs/feishu_config.csv` 读取（模板见 [feishu_config.csv](../../../../Config/deploy_configs_templates/feishu_config.csv)，复制到本机后填入真实值；也可用 `--feishu-config` 或 `FEISHU_CONFIG_PATH` 指定路径，`--no-feishu-config` 忽略配置；环境变量 `FEISHU_APP_ID`、`FEISHU_APP_SECRET` 优先于配置文件凭据）；应用身份开通 `sheets:spreadsheet:readonly` 读取，自动回写还需 `sheets:spreadsheet` 等编辑类 scope 以及目标文档/知识库节点的编辑权限；目标子表准备独立的 `部署状态` 列（待部署/已部署/待人工/部署失败）及可选的 `部署结果`、`部署时间` 列，建站列沿用统一主表字段与别名规则。

```powershell
# 查看生效配置（app_secret 脱敏显示，不访问飞书 API）
python $pys/wp_site_feishu.py config

# 使用配置中的默认目标表与列名做只读预览（不写快照）
python $pys/wp_site_feishu.py pull --dry-run

# 只读预览待部署行、服务器分组与预检结果（显式指定链接）
python $pys/wp_site_feishu.py pull --url 'https://sample.feishu.cn/wiki/<node_token>?sheet=<sheet_id>' --dry-run

# 拉取最新状态并生成快照与 manifest（默认 deploy_results/feishu/ 下）
python $pys/wp_site_feishu.py pull --url 'https://sample.feishu.cn/sheets/<spreadsheet_token>?sheet=<sheet_id>'

# 部署后按结果 CSV 回写：默认预览，确认后加 --apply
python $pys/wp_site_feishu.py writeback --manifest /path/to/round/manifest.json --result /path/to/result.csv
python $pys/wp_site_feishu.py writeback --manifest /path/to/round/manifest.json --result /path/to/result.csv --apply

# 一次完成拉取、按服务器分组调用完整线上部署与自动回写；-- 之后是完整部署参数
python $pys/wp_site_feishu.py run --url 'https://sample.feishu.cn/sheets/<spreadsheet_token>?sheet=<sheet_id>' -- --cf-account account2
```

- 配置文件为单行 CSV：`app_id`、`app_secret`、`base_url`、`spreadsheet_url`、`spreadsheet_token`、`sheet_id`、`sheet_name`、`status_column`、`pending_value`、`result_column`、`time_column`、`notes`；`spreadsheet_url` 优先于 `spreadsheet_token`，`sheet_id` 优先于 `sheet_name`；命令行未传目标链接与列名时使用配置默认值，命令行显式参数（含空字符串关闭回写列）仍优先。
- `pull` 只按 `部署状态` 去除首尾空白后精确等于 `待部署` 筛选全部行；表头、逐行建站字段、服务器与反代目标在拉取阶段校验，CF 账号/人员映射/模板等完整部署预检仍由完整部署入口执行；无待部署行时正常退出且不生成快照。
- 默认快照目录为 `deploy_results/feishu/<spreadsheet_token>-<sheet_id>/<时间戳>/`，含 `manifest.json` 与 `table.csv`（单服务器）或按服务器拆分的 `table-<server>.csv`；同来源共用稳定部署记录 `deploy_results/feishu/<spreadsheet_token>-<sheet_id>.deploy-ledger.json`。拉取期间 `revision` 变化会中止，要求重跑。
- 结果回写前会重新读取当前表格按域名定位行并核对部署状态；找不到、重复或状态已被人工修改的行记为冲突并跳过，不覆盖人工修改；`writeback` 默认只预览，`--apply` 才写入并生成 `writeback.json` 回写记录。需要重试的行请人工把 `部署状态` 改回 `待部署`。
- 首版未实现本机锁或“部署中”领取状态，默认由负责人单人触发一轮；`run` 中断（退出码 130）时不自动回写，已完成阶段保留在部署记录。快照与结果可能含真实数据，必须保留在仓库外。

完整模式、参数、状态分类与验收边界见 [wp_site_deploy 部署说明](wp_site_deploy/README.md) 的“飞书表格待部署队列来源”和 [飞书表格待部署队列接入设计](wp_site_deploy/DESIGN.feishu-table-source.md)。

## 配置文件与域名表

### 统一建站主表（默认英文表头）

建站主表通过 `--table` 显式传入，或在统一部署默认参数 `deploy_configs/deploy_defaults.json` 的 `table` 字段配置默认主表；代码不再内置桌面固定文件名。主表默认使用英文表头以降低 Excel/CSV 读写中文表头时的乱码风险，同时兼容中文表头与历史英文表头别名；无表头的旧 `table.conf`（如桌面 `table-old.conf`）会被拒绝。表格支持 UTF-8（可带 BOM）、UTF-16/UTF-32（带 BOM，兼容 Excel Unicode 文本）或 GB18030（兼容 GB2312/GBK）编码、Tab 或逗号分隔，自动识别分隔符、表头别名与换行；按表头名映射，列顺序调整、额外列与空表头列不影响读取（额外列忽略并警告）；NS/结果 CSV 与部署 JSON 配置、账号 CSV 也按同一编码策略回退。规范与字段说明见 [统一建站表适配与工作流设计](Readme@统一建站表适配与工作流设计.md)。

示例：

```csv
domain,registrar,cf_account,user,template,title,remove_mall,server,reverse_server
https://www.example.com/path,spaceship,account1,张三,7.es,,0,A(192.0.2.20),server2
https://www.example.org,ultahost,account2,李四,2.us,Example Site,1,A192.0.2.20,198.51.100.30
```

可选列 `email_prefixes`（兼容 `邮箱前缀`）可加在表头任意位置，用于限定仅接受的前缀（如 `support,contact`）；显式写 `catch-all`、`all` 或 `*` 表示该行切回 catch-all。

| 默认英文列名 | 兼容中文别名 | 是否必需 | 说明 |
| --- | --- | --- | --- |
| `domain` | `域名`、`站点域名`、`主域名` | 必需 | 域名或 URL，自动归一化为完整主机名并保留多级后缀 |
| `registrar` | `注册商`、`域名商` | 可选 | 按别名映射为域名商标识，如 `飞船` 映射为 `spaceship`；空白表示无提示；未知别名报错 |
| `registrar_account` | `注册商账号参考`、`注册商账号`、`账号参考` | 可选 | 注册商配置中的账号标签；匹配时优先在该账号定位域名归属（当前 NameSilo 直接查询该账号，不先拉取全部账号域名列表，未命中再回退完整查找），未匹配的适配器忽略该提示 |
| `email_prefixes` | `邮箱前缀`、`邮箱白名单前缀`、`邮件前缀` | 可选 | 逗号/分号/空白分隔的邮箱本地部分（如 `support,contact`），只允许本地部分，非空表示仅接受这些前缀并禁用 catch-all；显式 `catch-all`/`all`/`*` 切回 catch-all；空白且未显式配置时回退默认邮箱前缀配置，默认也为空时为 catch-all |
| `cf_account` | `CF账号`、`Cloudflare账号` | 可选 | `cf_config` 中的账号名，非空时该行 CF 查询与写入优先使用此账号；空白或没有该列时使用默认账号（`--cf-account`，默认 `account1`；`cf-status` 空白行还支持环境变量凭据）；只接受账号名，不接受邮箱/序号；未知账号名在预检或联网前报错 |
| `user` | `数据采集员`、`采集员`、`人员` | 线上建站需要 | 人员名，用于人员映射和宝塔站点目录 |
| `template` | `模板`、`模板名` | 本地建站需要 | 模板代号；线上部署不使用 |
| `title` | `网站标题`、`站点标题` | 可选 | 本地建站使用；空白时以域名作为标题 |
| `remove_mall` | `限制品类等级` | 可选 | 仅允许空白、`0`、`1`；`1` 表示本地建站移除 `mallpay` 与 `xpaid_pay` |
| `server` | `服务器`、`服务器IP`、`backend_ip`、`ip` | 线上部署需要 | 后端服务器 IP、带修饰噪音的 IP 值或服务器配置中的服务器名；独立阶段可按行指向不同服务器并自动分组，完整部署仍要求全表同一台服务器 |
| `reverse_server` | `反代服务器`、`反向代理服务器` | 可选 | 每行 Cloudflare 入口目标：留空沿用服务器 `ip_reverse`（缺省回退 `ip`）；可填 `servers` 的服务器名/IP 或 `vps.vps_set` 条目名/IP；填与 `server` 相同的取值表示基础方案，填独立反代表示增强方案；同一张表可按行混用 |

校验与行为：

- 表头匹配先统一全角/半角字符，去掉 BOM、空白、下划线与连字符并忽略大小写；`Domain`、`CF-Account`、`Server IP` 等写法均可识别。内置英文与中文别名始终生效；`site_table.json` 可用 `columns` 映射自定义表头到规范字段、用 `registrars` 映射注册商别名，只需写补充或覆盖项。加载优先级：`--table-config` > `deploy_defaults.json` 的 `paths.table_config` > `deploy_configs/site_table.json` > 内置别名；顶层只允许 `columns`、`registrars`，键归一化后重复或字段非法会直接报错。配置模板见 [site_table.json](../../../../Config/deploy_configs_templates/site_table.json)，完整说明见 [统一建站表适配与工作流设计](Readme@统一建站表适配与工作流设计.md)，集中模板目录见 `deploy_configs/templates/`。
- 列顺序不限，多余列与空表头列会被忽略并在警告中列出列名；同一逻辑列出现重复表头（如 `domain` 与 `域名`、`server` 与 `backend_ip` 并存）时报错。
- `domain` 兼容 URL 或裸域名，去掉协议、路径、端口、末尾点、`www.` 与 `*.` 前缀并小写化，保留完整后缀，不截断多级公共后缀。
- `server` 与 `reverse_server` 支持纯 IPv4/IPv6、`[IPv6]`，以及带修饰噪音的写法（如 `A(192.0.2.20)`、`A192.0.2.20`、`1(192.0.2.20)`、全角括号形式），解析时提取唯一 IP 并去掉噪音；同一 IP 的不同写法归一化后视为一致。值中出现多个不同 IP、非法 IP 形态（如 `999.1.1.1`、`1.2.3.4.5`）时报错；值中没有 IP 时按服务器名称处理，与服务器配置的 `type=server` 行（或旧版 JSON 的 `servers`）匹配。
- 缺少 `domain` 列、重复语义列、空域名、非法域名、重复域名、非法注册商别名、非法限制品类等级、非法服务器地址、非法反代服务器地址或数据行存在非空的额外字段时，命令在联网写入前报错并给出行号或域名。
- `cf_account` 非空值必须是账号配置（CSV/Excel 的 `account` 列或旧版 JSON 的 `accounts`）中的账号名，未知账号在 `cf-zone-dns`、`cf-provision`、`activation`、完整部署与 `cf-status` 联网前报错；可用 `python $pys/wp_site_table.py validate --table /path/to/table.csv --cf-config /path/to/cf_config.csv` 提前校验。
- 核心独立阶段（`bt`、`bt-server`、`nginx`、`routes`、`cf-zone-dns`、`cf-provision`）逐行解析 `server` 并映射服务器配置中的服务器，按主表首次出现顺序分组执行；显式 `--server` 仅筛选该服务器的行，未传时处理全部分组。完整部署与 `ledger --import-result` 仍要求单服务器表；单服务器表显式 `--server` 不匹配时仍在写入前报错。`reverse_server` 列允许整列缺省或按行留空，旧表行为不变；多服务器表的远端预检失败按服务器组隔离，结果 CSV 追加 `server` 列标明归属。
- `reverse_server` 列的非空值必须能匹配服务器配置的 `type=server` 名称/IP 或 `type=vps` 条目名/其 `ips` 中的 IP（旧版 JSON 为 `servers` 与 `vps.vps_set`）；`type=vps` 条目名含多个 IP 时须改填具体 IP；显式填写独立反代但未在 `type=vps` 配置时在解析/预检报错。
- 上传到目标机的 `/www/site_table.conf` 由已解析的域名行重新生成（每行一个根域名），不会把原始主表原样上传，因此远端 `maintain_nginx_vhosts.py` 无需改动。
- `cf_batch_activate.py --domains` 复用统一解析入口：默认英文表头、中文别名、额外列忽略与旧英文表头映射均与主流程一致；无表头 `.conf`/`.txt` 会直接报错。`cloudflare_dns_tool.py --provision` 的域名配置表是独立配置输入，不属于统一建站主表。
- 模板示例见 [deploy_configs_templates/sites_template.csv](../../../../Config/deploy_configs_templates/sites_template.csv)（英文表头，UTF-8 BOM，便于 Excel 直接打开）；完整配置模板清单见 [Config/deploy_configs_templates/README.md](../../../../Config/deploy_configs_templates/README.md)。

**表头别名配置示例**（写入 `deploy_configs/site_table.json` 或通过 `--table-config` / `-TableConfig` 指定；只保留需要的项）：

```json
{
  "columns": {
    "反代ip": "reverse_server",
    "站点地址": "domain"
  },
  "registrars": {
    "我的商": "spaceship"
  }
}
```

**后端工作模式与 IP 语义**：

批量建站用“后端服务器 + 入口（反代）服务器”统一描述两种常用模式。主表 `server`（服务器）列是后端（宝塔、目标机 nginx、`routes.map` 后端目标）；`reverse_server`（反代服务器）列是 Cloudflare DNS 指向的入口：

| 模式 | 入口服务器 | Cloudflare DNS | 路由与配置 |
| --- | --- | --- | --- |
| **基础方案** | 反代服务器就是后端自身，后端直接暴露给 Cloudflare | 指向后端 `ip` | 不生成、不上传 `routes.map`；不需要 `vps.vps_set` 与 `--skip-routes` |
| **增强反代** | 独立反代服务器，后端只与反代对接，Cloudflare 只看到反代 | 指向反代 IP | `routes.map` 把域名转发到后端 `ip` 并上传到对应反代；反代须在 `vps.vps_set` 配置 SSH 与 `nginx.prefix` |

- **解析优先级**：显式 `reverse_server`（反代服务器）列 > `servers.<name>.ip_reverse` > `servers.<name>.ip`。列留空沿用服务器默认入口；显式填与 `server`（服务器）相同的名称/IP 即切到基础方案（覆盖服务器默认的独立 `ip_reverse`）；填独立反代即增强方案。
- **按行混合**：同一张表可按行使用不同后端服务器、基础方案和不同独立反代；独立阶段按后端服务器分组执行，`reverse_server` 留空时继承该行所属服务器的 `ip_reverse`，`routes.map` 的后端目标使用每行自己的 `ip`。完整部署仍要求 `server` 列全表唯一。留空继承 `ip_reverse` 且指向独立反代但缺少 `vps.vps_set` 配置时，在 routes 写入前报错，可用 `--skip-routes` 跳过；显式填写的独立反代缺少配置则在解析/预检直接报错。
- **Cloudflare DNS**：每个域名的 `@`、`www`（开启 `--include-wildcard` 时含 `*`）指向该行解析出的入口 IP；`--record-type auto` 按每个目标独立判定 `A`/`AAAA`，同表可混用 IPv4/IPv6；显式 `A` 或 `AAAA` 与任一目标冲突时在预检报错。`wp_site_stage.py cf-zone-dns` / `cf-provision` 的 `--reverse-ip` 仅用于全表目标一致时的显式核对，多目标批次不适用。
- **routes.map**：仅独立反代行生成路由，后端目标为后端服务器 `ip`；按反代 IP 分组，每组只含该反代的域名。单个独立反代目标沿用 `--routes-map` 路径；多个目标在同目录派生 `<基名>.<反代IP>.conf`（IPv6 的 `:` 换成 `-`），并分别进行 SSH 预检、上传、合并与 reload。全表基础方案时自动跳过 routes（保留 `--skip-routes` 作为强制跳过开关）。切回基础方案或换反代后，旧反代远端 map 中的域名行不会自动删除，需要时手动清理并 reload nginx。
- **预检与导出**：`python $pys/wp_site_table.py validate --table /path/to/table.csv` 输出 `服务器` 与 `反代目标` 摘要（基础方案与各独立反代及行数）并校验显式反代与 `vps.vps_set`；`python $pys/wp_site_table.py export --table /path/to/table.csv --format json --output /path/to/table.normalized.json` 导出的记录包含 `reverse_server`（表列规范化值，不解析为 IP）。

### 服务器配置、CF 与域名商配置

为了支持多服务器、多 Cloudflare 账号，需要在配置文件中填写必要信息（账号名、密钥、API Key 等），务必存放在本地且不要提交到仓库。服务器配置优先读取 `deploy_configs/servers.csv`，不存在时回退旧版 `server_config.json`；默认查找位置、环境变量覆盖规则和字段示例见 [wp_site_deploy/README.md](wp_site_deploy/README.md)，模板见 [deploy_configs_templates/servers.csv](../../../../Config/deploy_configs_templates/servers.csv)。

API 域名商配置默认复用 `deploy_configs/domain_accounts/<name>.csv` 的同名账号文件（`hostiginer.csv`、`namesilo.csv`、`openprovider.csv`、`ultahost.csv`、`spaceship.csv`），各文件的列名与 NS 限制见 [批量建站总览](Readme@批量建站总览.md) 与 [域名商适配器开发约定](wp_site_deploy/registrars/README.md)；也可用 `--registrar-config NAME=PATH` 显式指定配置文件。自动发现但缺少密钥或格式无效的配置会警告并跳过，显式指定的配置仍直接报错。

常用参数可写入统一部署默认参数 `deploy_configs/deploy_defaults.json`（模板见 [deploy_configs_templates/deploy_defaults.json](../../../../Config/deploy_configs_templates/deploy_defaults.json)）：默认表路径、CF 账号、并发/等待、宝塔 PHP 版本偏好（`deploy.php_version`，当前默认 `8.5`）、Cloudflare provision 默认值、域名商配置路径与代理、结果/日志目录。优先级为命令行显式参数 > 环境变量 > 部署默认参数 > `cf_config.json`/内置默认值。可选字段可留空（`""` 或 `null`），留空按未配置回退并输出启动警告；`deploy.cf_account` 留空表示不设默认账号，主表 `CF账号` 列逐行填写即可，若存在空账号行且未传 `--cf-account` 会在联网前报错并列出对应域名（`cf-status` 保留环境变量凭据与 `account1` 兜底）。例如 Ultahost 代理可写在 `registrars.ultahost.proxy`，命令行用 `--ultahost-proxy URL` 或 `--registrar-proxy ultahost=URL` 覆盖，环境变量 `ULTAHOST_PROXY` 仍兼容；完整部署与 `wp_site_stage.py` 各阶段共享同一份配置。`--no-defaults` 可忽略自动发现的默认参数；`deploy_wpsitesonline.py --show-effective-config` 可查看最终生效配置（代理凭据打码，`defaults.warnings` 列出空值警告）。不要在仓库或文档中保存真实代理地址与凭据。

Cloudflare 配置拆成两个相互独立的来源，可分别指定、自由组合：

- **账号配置**（`--cf-config`）：推荐 `cf_config.csv`/`.xlsx`/`.xls`，提供账号凭证与可选列 `forward_email`（按账号手动指定邮箱转发目标）；默认按 `cf_config.csv`、`cf_config.xlsx`、`cf_config.xls`、旧版 `cf_config.json` 顺序查找。旧版包含 `accounts` 的 `cf_config.json` 仍可用。
- **默认参数配置**（`--cf-defaults`）：JSON 文件（通常为 `cf_config.json`），只放顶层 `ssl_mode`、`default_forward_email`、`default_email_prefixes`、`security_mode`，不放账号密码；未显式指定时，若账号配置为 CSV/Excel 则自动读取同目录 `cf_config.json`（存在才使用），若账号配置是旧版 JSON 则读取其自身顶层字段。其中 `default_forward_email` 仅作旧全局兜底：只有账号未配置 `forward_email` 且没有注册邮箱（`cf_api_email`）时才使用；`default_email_prefixes` 为可选默认邮箱前缀白名单，行内未配置 `邮箱前缀` 时生效，默认也为空时为 catch-all。
- 命令行 `--ssl-mode`、`--forward-email`、`--security`/`--no-security`、`--optimize`/`--no-optimize` 始终优先；`--forward-email` 是整批显式覆盖。邮箱转发目标解析优先级为：命令行 `--forward-email` > 账号配置 `forward_email` 列 > 账号注册邮箱 `cf_api_email` > 默认参数 JSON `default_forward_email`（仅无注册邮箱账号兜底）；邮箱前缀优先级为：行内 `邮箱前缀` 显式值（含显式 `catch-all`/`all`/`*`）> `deploy_defaults.json` 的 `cloudflare.default_email_prefixes` > `cf_config.json` 的 `default_email_prefixes` > 空（catch-all）。
- 只有账号 CSV/Excel、没有默认参数 JSON 且未传 `--ssl-mode`/`--security` 等参数时：SSL 设置被跳过、基础安全不开启、免费加速默认开启；邮箱转发默认使用所属 CF 账号的注册邮箱或账号 `forward_email` 列，二者都没有时为空并跳过；启动时输出缺失项警告。显式 `--cf-defaults` 文件缺失或非法 JSON 会直接报错。

默认参数 JSON 示例（不含账号）：

```json
{
  "ssl_mode": "flexible",
  "security_mode": 1,
  "default_forward_email": "inbox@example.com",
  "default_email_prefixes": ""
}
```

账号 CSV 模板见 [deploy_configs_templates/cf_config_accounts.csv](../../../../Config/deploy_configs_templates/cf_config_accounts.csv)，默认参数模板见 [deploy_configs_templates/cf_config.json](../../../../Config/deploy_configs_templates/cf_config.json)。

人员映射文件 `SpiderTeam.json` 把人员名映射为目录名，文件缺失时会保留原始人员名并输出警告：

```json
{
  "张三": "zs",
  "李四": "ls",
  "DFTableStructure": "Domain,User"
}
```

## 部署记录与二次执行

完整部署与 `ns`、`activation`、`cf-zone-dns`、`cf-provision`、`bt`、`routes`、`nginx` 默认读写部署记录；部署记录只保存成功终态和当前生效参数指纹，不含账号密钥，不替代结果 CSV 或远端状态核对。参数一致时再次执行会跳过对应阶段，结果 CSV 的 `ledger_skipped` 列记录被跳过的阶段。

| 参数 | 说明 |
| --- | --- |
| `--deploy-ledger PATH` / `--ledger PATH` / `-L PATH` | 指定部署记录 JSON 路径；默认桌面 `deploy_results/<主表名>.deploy-ledger.json`（`DEPLOY_RESULTS_DIR` 可覆盖根目录） |
| `--no-deploy-ledger` | 禁用部署记录读取与写入；不能与 `--deploy-ledger` 或 `--force-stages` 同用 |
| `--force-stages STAGES` / `-F STAGES` | 强制重跑指定阶段，逗号分隔；可用 `cf`、`ns`、`provision`、`bt`、`activation`、`routes`、`nginx` 或 `all` |

部署记录的命令示例：

```powershell
# 查看各阶段已记录覆盖数量与细分进度（DNS/邮箱/激活等）
python $pys/wp_site_stage.py ledger --table /path/to/table.csv

# 逐域名列出缺失阶段与各阶段状态
python $pys/wp_site_stage.py ledger --table /path/to/table.csv --details

# 预览并导入历史结果 CSV（可重复 --import-result；--dry-run 不写文件）
python $pys/wp_site_stage.py ledger --table /path/to/table.csv `
  --cf-config /path/to/cf_config.csv `
  --import-result /path/to/result.csv --dry-run
python $pys/wp_site_stage.py ledger --table /path/to/table.csv `
  --cf-config /path/to/cf_config.csv `
  --import-result /path/to/result-1.csv --import-result /path/to/result-2.csv

# 强制重跑 provision 与 nginx
python $pys/deploy_wpsitesonline.py --table /path/to/table.csv --cf-account account2 `
  --force-stages provision,nginx

# 禁用部署记录
python $pys/deploy_wpsitesonline.py --table /path/to/table.csv --cf-account account2 `
  --no-deploy-ledger
```

导入只接受含 `domain` 列的历史结果 CSV，按当前主表、CF账号、服务器、反代目标与 provision 生效参数计算指纹，只写入成功状态；空值、`manual`、`unverified`、`blocked`、`error`、`pending_verification` 不会导入。各阶段指纹、跳过条件、损坏记录备份与边界见 [wp_site_deploy 部署说明](wp_site_deploy/README.md) 的 **部署记录与二次执行**。

### 分批表与未激活域名收口

分批表默认按其文件名生成 `deploy_results/<批次表名>.deploy-ledger.json`；要沿用主表已有进度，批次表与最后的完整主表都应显式传入同一个 `--deploy-ledger /path/to/deploy_results/<主表名>.deploy-ledger.json`，否则已完成阶段不会跳过。

激活等待超时（退出码 `3`）后只剩部分域名未激活时，不需要重建 zone 或重新修改 NS。用同一张批次表并带共享部署记录重跑完整部署：已成功的 `cf`、`ns`、`provision`、`bt` 以及已激活域名的 `activation` 会跳过，只轮询剩余未激活域名；激活后流程自动补记 `activation`，并补配此前 `deferred:requires-active-zone` 的邮箱转发、更新 `provision` 记录。

重跑前 zone 已被 Cloudflare 转为 `active` 时无需加 `--trigger-check`；仍在等待时可加它触发检查，但只进入优先检查队列，不代表立即激活。完成后以结果 CSV 的 `activation`、`provision_email` 与 `ledger_skipped` 为准，不要把 `deferred` 或退出码 `3` 当作写入失败。

### 更新主表后补跑新增网站

主表新增网站行或个别域名上次未配置完成后，不需要另拆子表，直接重跑完整部署即可。部署记录按“域名×阶段”判断跳过：无记录或参数指纹不一致的域名正常执行，已成功且参数一致的阶段自动跳过。

如果已部署记录保存在旧表（如 `table.conf`），而最新主表是另一份（如 `table.csv`），可先用 `wp_site_table.py diff` 对比两份表并生成剩余表与分批表。该命令在计算差异前先校验主表表头，缺少域名列会立即报错并列出当前表头；服务器与反代服务器空值只在显式传入 `--fill-server` / `--fill-reverse-ip` 时填充，否则保留并提示。批次按 `CF账号` 分组，并优先输出可自动改 NS 的批次，最后输出未接入 API 适配器或通过 `--manual-account REGISTRAR:ACCOUNT` 指定的手动批次：

```powershell
python $pys/wp_site_table.py diff --table /path/to/table.csv `
  --deployed /path/to/table.conf --output-dir /path/to/deploy_results/waves `
  --cf-account account2 --fill-server 192.0.2.20 --fill-reverse-ip 192.0.2.20 `
  --batch-size 50 --manual-account ultahost:special@example.com
```

输出文件默认命名为 `<主表名>-remaining.conf` 与 `<主表名>-<CF账号>-<auto|manual>-<序号>.conf`，不修改输入表；目标文件已存在时默认报错且不写入任何文件，确认覆盖需加 `--force`。

1. 先预检主表，确认新增行能正常解析：

   ```powershell
   python $pys/wp_site_table.py validate --table /path/to/table.csv
   ```

   表头使用非规范列名时，在 `deploy_configs/site_table.json` 的 `columns` 中补充别名（例如把 `反代ip` 映射到 `reverse_server`），或在表中改用默认英文列名；未识别的额外列会被忽略并给出警告，不影响读取。

2. 查看部署记录进度：

   ```powershell
   python $pys/wp_site_stage.py ledger --table /path/to/table.csv
   python $pys/wp_site_stage.py ledger --table /path/to/table.csv --details
   ```

   默认输出主表域名数、已记录域名数与细分阶段覆盖数量（`zone`、`dns` DNS 记录配置、`ns`、`provision`、`ssl`、`security`、`email`、`bt`、`activation`）以及邮箱状态分布；加 `--details` 逐域名列出 `missing=` 缺失阶段、DNS 来源、邮箱/NS/SSL/安全/宝塔/激活状态，便于审计和续接。

3. 本地调试新增行的服务器、反代目标与人员映射（不联网）：

   ```powershell
   python $pys/deploy_wpsitesonline.py --table /path/to/table.csv --local-debug
   ```

   未显式传 `--cf-config` 时，`--local-debug` 不自动发现 CF 账号配置，其“部署记录本地预判跳过”只包含宝塔、nginx 等不依赖 CF 的预判项；完整的跳过情况以正式运行的预判日志与结果 CSV 为准。

4. 运行完整部署；已在 `deploy_configs/deploy_defaults.json` 配置 `table` 与 `cf_account` 时可省略对应参数：

   ```powershell
   python $pys/deploy_wpsitesonline.py
   ```

预期行为与边界：

- **按域名的阶段**（`cf` 含 zone 与 DNS 记录配置，`ns`，`provision` 含 DNS/SSL/安全/邮箱，`bt`，`activation`）：只对当前表中无记录或指纹不一致的域名执行；已有成功记录的域名跳过，并在结果 CSV 的 `ledger_skipped` 列标记。主表新增或删减其它行不会改变这些域名的记录命中；只有该行对应的 CF账号、服务器、入口目标、DNS/provision 参数或人员映射变化时才会重跑。`manual`、`unverified`、`blocked`、`pending_verification`、`error` 等非成功状态不会写入部署记录，下次运行会重新处理。
- **批次阶段**：`nginx` 按整批域名列表记录，主表域名增删后会整批重跑一次（幂等）；远端站点表由当前主表解析结果重新生成，维护脚本只处理表内域名的 nginx 配置，不会自动删除表外旧站点。`routes` 按独立反代目标分组记录，仅当该组 map 行内容或反代参数变化时重跑对应反代；全表基础方案自动跳过。
- **删减主表行之后**：部署记录中不在当前主表的旧域名记录不会自动清理，不影响当前表运行；同一域名日后加回且参数一致时仍可能命中旧记录，需要重做时用 `-F/--force-stages` 强制重跑或手动删除对应记录。
- **中断与失败**：命令中断、激活等待超时或部分域名失败后，直接重跑同一条命令即可；成功并已写入记录的部分会跳过，失败或未确认部分会重新执行。
- **远端状态核对**：部署记录是本机成功缓存，不感知远端被手工改动、zone 被删除或域名转到其它账号；需要重新核对时使用 `wp_site_stage.py cf-status` 只读检查，或配合 `-F/--force-stages` 重跑对应阶段。

## Cloudflare 域名添加、NS 修改与激活

如果要把一批域名加入指定 Cloudflare 账号，并取回 CF 分配的 NS、在注册商侧改 NS、等待与核对激活，完整流程与边界见 [ReadMe@CF账号添加域名@获取NS与激活.md](ReadMe@CF账号添加域名@获取NS与激活.md)。独立批量脚本 `cf_batch_activate.py` 与 PowerShell 入口 `Invoke-CFBatchActivate` 只处理 zone、NS 与激活，默认真实写入，`--what-if`/`-WhatIf` 只预览；用法见该文档。

### 自动改 NS（API 域名商）

当前内置的 API 域名商适配器有 Spaceship、Hostinger、NameSilo、OpenProvider、Ultahost、Wix；默认自动发现 `domain_accounts` 下对应配置，也可通过 `--registrar-config NAME=PATH` 配置指定文件、`--registrar-account NAME=ACCOUNT` 指定单个账号。NS 阶段按配置顺序查找归属（主表 `注册商` 提示对应适配器优先，`注册商账号参考` 命中适配器账号时优先在该账号查找，NameSilo 会直接查询该账号而跳过完整域名列表拉取），比较当前 NS 与目标 NS，不一致或当前 NS 未知才提交更新，并在写入后尽量回读确认；Ultahost 无回读接口、Wix 当前 NS 与 `GET` 回读仍 403（仅支持恰好 2 个 NS），二者写入请求成功且响应回显与目标一致按成功处理（`updated`）；读请求对临时错误/429 有界重试，写请求不自动重发，结果不明或确认不一致时记 `unverified`。NameSilo API 连续出现多次 5xx/超时会熔断本次运行的 NameSilo 请求，后续域名快速失败并提示恢复后重跑，避免逐域重复超时拖住整批；完整部署的激活等待会跳过 NS 状态为 `error` / `blocked` 的域名，修复 NS 后重跑即可。独立执行时建议传入主表以复用注册商提示，先 dry-run 再执行：

```powershell
python $pys/wp_site_stage.py ns --ns-table /path/to/domains_nameservers.csv --table /path/to/table.csv --dry-run
python $pys/wp_site_stage.py ns --ns-table /path/to/domains_nameservers.csv --table /path/to/table.csv
```

旧的独立脚本 `update_nameservers.py` 仍可配合 NS 表使用，但只支持 Spaceship 且不跳过已一致的 NS。NS 是按 zone 分配的，不能使用 JSON 配置里的统一默认 NS 套用到不同域名。各内置适配器的配置列、NS 限制、写后回读与未确认语义见 [批量建站总览](Readme@批量建站总览.md)，适配器接入约定见 [域名商适配器开发约定](wp_site_deploy/registrars/README.md)。

### DNSSEC 检查与关闭（API 域名商）

当前只有 OpenProvider 支持通过 API 读取与关闭 DNSSEC；其他域名商在 `dnssec` 阶段记为 `manual`，需要到注册商控制台确认。`dnssec` 阶段与 `ns` 阶段使用同一份 NS 表和域名商配置，默认只读检查，传入 `--disable` 才写入：

```powershell
# 只读检查 NS 表中域名的 DNSSEC 状态，不修改
python $pys/wp_site_stage.py dnssec --ns-table /path/to/domains_nameservers.csv

# 显式关闭已开启或状态未知的 OpenProvider DNSSEC 并回读确认
python $pys/wp_site_stage.py dnssec --ns-table /path/to/domains_nameservers.csv --disable
```

- **幂等与回读**：`--disable` 会先实时读取每个域名的状态；原本已关闭的域名记 `unchanged` 且不发写请求，仅 `enabled` / `unknown` 提交关闭并回读确认，成功记 `disabled`，回读失败或回读仍非关闭记 `unverified` 并写入 `errors`，上游拒绝或读取失败记 `error`。结果 CSV 记录 `dnssec_action`、`dnssec_provider` 与 `dnssec_status`。
- **等待 DS 缓存**：关闭 DNSSEC 后不要立刻改 NS，等待 DS 缓存过期（常见 24–48 小时）后再运行 `ns` 阶段；回读只证明 OpenProvider 侧记录已关闭，不代表注册局 DS 立即消失。
- **NS 阶段门禁**：`ns` 阶段与完整部署在改 NS 前检查声明 `dnssec.read` 的适配器（当前 OpenProvider）；状态为 `enabled` / `unknown` 时记 `ns_action=blocked`、写入 `errors` 并阻止更新该域名，状态为 `disabled` 或 NS 已一致时正常处理。确认风险仍要继续改 NS 时可显式加 `--allow-dnssec-risk` 放行，并在 `dnssec_status` 记录状态；不推荐在 DS 缓存可能未过期时使用。

### Cloudflare zone 名额限制（1118）与 moved zone 清理

Cloudflare 创建新 zone 返回 `HTTP 429`、`code 1118`（`You have exceeded the limit for adding zones. Please activate some zones.`）时，有两类常见原因，处理方式不同：

- **待激活 zone 占用名额**：新账号或大量新建 zone 尚未激活时，可添加的 zone 数量会受限；需要先完成 NS 更新并等待一部分 zone 变为 `active` 后，才能继续创建。此时 `moved` zone 清单通常为空或很少，运行 `cf-remove-moved` 无效。应把新增域名分批处理（每批不超过账号当次可用名额，新账号常见为 50 个），先用子表完成该批的 NS 更新、建站与激活，再处理下一批；部署记录会跳过已成功创建 zone 的域名。完整部署与 `cf-zone-dns` 在某个 CF 账号首次收到 1118 后，会把该账号后续尚未尝试创建的域名记为 `zone_action=skipped-zone-limit` 并停止继续请求，其它账号不受影响。
- **`moved` zone 占用名额**：账号中大量 `status=moved` 的旧 zone 可能占用名额。使用独立阶段清理前先预览，确认后再实际删除：

```powershell
# 只读预览：列出 account 中的 moved zone 并写结果 CSV，不发送删除请求
python $pys/wp_site_stage.py cf-remove-moved --cf-account cf20 `
  --result-csv /path/to/moved-preview.csv

# 确认清单后实际删除；可先用 --limit 1 验证单个条目
python $pys/wp_site_stage.py cf-remove-moved --cf-account cf20 `
  --execute --limit 1 --result-csv /path/to/moved-execute.csv

# 删除全部 moved zone
python $pys/wp_site_stage.py cf-remove-moved --cf-account cf20 --execute
```

- 删除动作必须显式指定单个 `--cf-account`；默认只读预览，`--execute` 才发送删除请求；支持 `--offset`/`--limit`、`--workers`、`--cf-rate-interval` 与 `--log-file`。
- 实际删除前逐个回读 zone 详情确认仍为 `moved`；状态已变化记 `skipped-not-moved` 不删除，删除失败记 `error` 并继续其它项；删除完成后会回查剩余 `moved` 数量。
- 只处理 `moved` zone，不会删除 `active` 或 `pending`；结果 CSV 的 `zone_action` 取值为 `would-remove` / `removed` / `skipped-not-moved` / `error`。
- 清理完成后重新运行 `cf-zone-dns` 或完整部署；账户中 `moved` zone 是否占用名额以 Cloudflare 实际返回为准，遇到 `moved` 删除错误（例如个别孤立 moved zone 被上游拒绝）请查看结果 CSV 的 `errors`。

分批创建待激活 zone 的操作建议：

1. 从主表筛出尚未创建 zone 的域名生成子表（保持相同表头和 `CF账号` 等列），每批数量不超过账号当前可用名额；沿用原部署记录文件并保留相同账号参数运行完整部署。
2. 等待该批 NS 更新与 zone 激活完成（激活等待超时后可直接重跑同一命令，已成功的阶段由部署记录跳过）。
3. 前一批激活释放名额后，再生成下一批子表继续；全部完成后对完整主表重跑一次，让 `nginx` 等整批记录按最终域名列表收口。

### 手动改 NS（无可用 API 的注册商）

对于拿不到可用 API、尚未接入适配器、需要登录注册商账号控制台修改 NS 的域名：

- 直接运行完整部署时，未被任何 API 域名商适配器管理的域名会被标记为 `ns_action=manual`，不会中断批次，其余域名继续处理；汇总会按“手动原因 + 注册商”分组，并提示这些域名需要手动修改。结果 CSV 的 `registrar`、`ns_provider=manual`、`ns_manual_reason` 可辅助筛选与判断阻碍：`registrar-not-integrated`（注册商未接入，如西部数码）、`provider-not-configured`（已有适配器但未加载可用配置）、`account-not-covered`（已接入 API 但当前账号未找到域名）、`no-api-provider`、`unmatched-provider`、`read-only-provider`。写入请求结果不明或确认不一致的域名记为 `ns_action=unverified`，需要到控制台核对；Ultahost 请求成功且回显一致按成功处理并记 `updated`；Wix 请求成功且 PATCH 响应 `registeredDomain.nameServers` 回显一致同样按成功处理并记 `updated`。
- 存在 `manual` 行时会自动在结果 CSV 同目录生成 `<结果名>-manual-ns.csv`（逐域名包含 `nameserver1`、`nameserver2`、`registrar`、`registrar_name`、`user`、原因代码/说明与下一步），汇总会打印该路径以及后续 `activation --trigger-check` 与 `cf-provision` 命令；`--no-result-csv` 时不生成待办文件。
- 主表可直接填写 `西部数码`/`west.cn`（规范为 `westcn`）、`Truehost`、`GoDaddy`、`Namecheap`、`阿里云`、`腾讯云` 等未接入适配器的注册商并按 manual 处理；其他未接入名称可在 `site_table.json` 的 `registrars` 中映射为自定义标识。这些别名不代表本工作流已接入该注册商的 API 适配器。
- 也可以使用 `--skip-ns` 跳过全部自动 NS 更新，或使用 `cf_batch_activate.py --skip-ns` 只创建 zone 并取回 NS。只跑单个环节时，先用 `wp_site_stage.py cf-zone-dns` 生成 NS 表，再用无 API 配置的 `wp_site_stage.py ns --ns-table ... --table ...` 生成带原因的 `manual` 结果 CSV 与待办文件，修改完成后用 `wp_site_stage.py activation` 检查或等待激活。
- 手动操作依据自动生成的 `manual-ns.csv`、`domains_nameservers.csv`（`domain,nameserver1,nameserver2`）或结果 CSV 中 `ns_action=manual` 的行；登录注册商控制台，把每个域名的 nameservers 改为该 zone 实际分配的两条 NS，移除旧 NS 后保存。
- 修改后用 `Resolve-DnsName -Name example.com -Type NS -Server 1.1.1.1` 或 `nslookup -type=NS example.com 1.1.1.1` 核对；如注册商启用了 DNSSEC，先按注册商流程移除旧 DS 或关闭 DNSSEC 再修改 NS（OpenProvider 可用 `wp_site_stage.py dnssec --disable` 检查并关闭，等待 DS 缓存过期后再改 NS）。
- 手动修改并确认传播后，可用 `wp_site_stage.py activation --cf-config /path/to/cf_config.csv --cf-account account2 --table /path/to/table.csv --trigger-check`、`cf_batch_activate.py --skip-ns --wait --trigger-check` 或 `cloudflare_dns_tool.py --list-zones --zone-status all` 检查激活状态；激活后再运行 `cf-provision` 补配邮箱转发或幂等重跑完整部署。`--trigger-check` 只是触发 CF 优先检查队列，不代表立即 `active`。

完整人工配合流程、风险提示与混合批次处理见 [批量建站总览](Readme@批量建站总览.md) 与 [ReadMe@CF账号添加域名@获取NS与激活.md](ReadMe@CF账号添加域名@获取NS与激活.md)。

## Cloudflare 域名配置与邮件

Cloudflare provision 阶段实际配置以下内容，详细说明、前置条件与状态字段见 [ReadMe@Cloudflare域名配置@SSL@邮箱转发与投诉邮件.md](ReadMe@Cloudflare域名配置@SSL@邮箱转发与投诉邮件.md)：

- DNS 记录：`@`、`www` 指向按行解析出的入口目标 IP（`反代服务器` 列留空时取服务器 `ip_reverse`，缺省回退 `ip`；基础方案即后端 IP），默认开启橙云代理，TTL 默认 Auto；默认不写泛解析 `*`，需要时用 `--include-wildcard` 显式开启；
- SSL 模式：`ssl_mode`，模板默认 `flexible`；由 Cloudflare 颁发边缘证书，源站不需要自建证书；证书生效需要等待；
- 基础安全：`always_use_https`、`browser_check`（需要 `security_mode` 或 `--security` 开启）；
- 免费加速：`speed_brain`、`0rtt`、`early_hints`（默认开启，可用 `--no-optimize` 关闭）；
- 网站域名邮箱转发：通过 Cloudflare Email Routing 接收发往网站域名的邮件并转发到按行解析出的目标邮箱，默认为该行所属 CF 账号的注册邮箱（`cf_api_email`）。未配置邮箱前缀时使用 catch-all 接收所有前缀；主表 `邮箱前缀`/`email_prefixes` 或默认 `default_email_prefixes` 配置非空前缀时进入白名单模式：为每个前缀创建/启用托管命名规则（名称带 `wp-site:prefix:` 标记），回读确认生效后停用旧托管规则并禁用 catch-all，其他未列出地址会被拒绝；规则创建失败或存在非托管冲突时保持 catch-all 并报错，切回 catch-all 时先恢复 catch-all 再停用托管规则（停用不删除）。需要 zone `active` 且目标邮箱在当前 CF 账号中完成验证；目标邮箱验证状态按 CF 账号独立，不跨账号共享。普通目标邮箱需要人工点击验证邮件，注册邮箱通常会自动验证，实际以目标地址 API 状态为准。手动指定目标时优先级为 `--forward-email`（整批覆盖）> 账号配置 `forward_email` 列 > 账号注册邮箱 > 旧全局 `default_forward_email`（仅无注册邮箱账号兜底）；显式指定的额外邮箱若未在当前 CF 账号验证，会返回 `pending_verification`，不修改 DNS/MX/路由而视为无效/待验证，验证后重跑才会配置成功。结果 CSV 的 `provision_email_mode`/`provision_email_prefixes` 记录当前模式与前缀列表。详见 [Cloudflare 域名邮箱说明](ReadMe@Cloudflare域名邮箱@EmailRouting.md)。

**网站域名邮箱转发与 Cloudflare 投诉通知的区别**：

- 网站域名邮箱转发处理的是发往网站域名地址的邮件，由域名 MX 与 Cloudflare Email Routing 规则转发到目标邮箱。
- Cloudflare 投诉/滥用通知由 Cloudflare 发送到 Cloudflare 账号本身的注册邮箱，不经过网站域名的 Email Routing；即使关闭网站域名邮箱转发，投诉通知仍会发到该账号邮箱。
- 投诉邮件处理脚本 [get_cf_complaint_emails_summary.py](get_cf_complaint_emails_summary.py) 只解析从该账号邮箱导出的本地 `.eml` 文件，不自动登录邮箱收取。

### 部署日志看门狗

长时间批量部署可用 `wp_site_watch.py` 跟随日志文件，只读不修改部署状态；检测到部署汇总结束标记退出 `0`，日志长时间无增长（卡死）退出 `2`，窗口内错误/5xx 激增退出 `3`，超过最大监视时长退出 `4`，指定 `--pid` 且进程退出但没有汇总行退出 `5`。它从启动时的日志末尾开始跟踪，适合在启动部署后另开终端查看：

```powershell
python $pys/wp_site_watch.py --log /path/to/deploy_results/logs/deploy.log --pid 12345
```

### 建站后只读批量状态核对

`wp_site_stage.py cf-status` 按统一建站主表逐域名只读核对实际状态，不创建或修改任何 Cloudflare 配置，也不触发激活检查：

```powershell
# 显式指定 CF 配置与账号，核对主表域名
python $pys/wp_site_stage.py cf-status --cf-config /path/to/cf_config.csv `
  --cf-account account2 --table /path/to/table.csv

# 使用环境变量中的 CF 账号凭据（如 Set-CFCredentials 设置的 CF_API_TOKEN），
# 主账号未找到域名时回退查询配置中的其他账号
python $pys/wp_site_stage.py cf-status --table /path/to/table.csv `
  --fallback-other-accounts --cf-config /path/to/cf_config.csv
```

- 终端默认逐域名打印检查明细（NS、DNS 记录、邮箱转发、功能开关与警告/错误）并输出汇总，同时写结果 CSV；只需要汇总时加 `--summary-only`，不需要报告文件时加 `--no-result-csv`，`--quiet` 只保留警告与错误。
- 每个域名输出一行结果 CSV，包含 `cf_account` 与 `account`、`zone_status`、`cf_ns`、`public_ns`/`public_ns_status`、`registrar_ns`/`registrar_ns_status`、`dns_records`、`email_routing_*`、`email_mode`、`email_prefixes`、`ssl_mode`、`always_use_https`、`browser_check`、`speed_brain`、`0rtt`、`early_hints`、`security_level`、`warnings`、`errors` 与 `result` 等字段。
- 账号优先级：主表 `CF账号` 列非空的行按表列账号名查询并优先于 `--cf-account`；空白行或没有该列时，显式 `--cf-account` 从配置选择，未指定账号且存在完整环境变量凭据时使用环境变量账号，否则使用配置中的 `account1`。`--fallback-other-accounts` 仅对主账号未命中的域名回退查询其他账号，实际账号与表列不一致时记入 `warnings`。
- 公共 DNS NS 通过 DoH 查询，可用 `--skip-public-ns` 跳过；注册商当前 NS 复用已配置 API 域名商适配器，可用 `--skip-registrar-ns` 跳过；未配置适配器或域名商未接入 API 时对应状态为 `skipped:no-provider` / `not-found`。
- 检查深度固定，没有浅/深档位参数；上述跳过参数只缩小查询范围，`--summary-only` 只影响输出。脚本只检查主表内的域名，不会发现其它 CF 账号中未列入主表的 active zone；`zones_all` 类外部清单需先与主表对齐并补进表再核对，且 `zone_status=active` 不代表 DNS 记录和邮箱转发已配置。
- 当前边界：DNS 记录只列出不校验 `@`/`www` A/AAAA 是否指向期望入口 IP；邮箱核对模式、已启用 `wp-site:prefix:` 托管前缀规则与期望前缀（主表 `邮箱前缀` 优先，缺失时回退 `deploy_defaults.json` / `--cf-defaults` / 同目录 `cf_config.json` 的 `default_email_prefixes`）、非托管冲突、同域转发循环和目标验证，不发送或接收测试邮件；公共 DNS 只核对 NS，不核对公共 MX/SPF/DKIM；接口未返回的开关项（如 `speed_brain`）留空，不按未开启告警。
- 退出码 `0` 表示检查完成且无读取/阶段错误，允许 `result=warn` 发现项（缺失 zone、未激活、NS 不一致、功能未开启、邮箱未启用等）；存在读取错误或阶段错误时退出码为 `1`。请同时查看结果 CSV 的 `result`、`warnings` 与 `errors`。
- 完整字段、权限与边界说明见 [wp_site_deploy 部署说明](wp_site_deploy/README.md) 的 **CF 只读批量状态检查**；安全与爬虫配置审计继续使用 `cloudflare_dns_tool.py --audit-security`。

### SSL 生效延迟与更换 Cloudflare 账号

- `flexible` 模式下，Cloudflare 为域名签发边缘证书需要时间，常见为几分钟到数小时，少数情况更久；等待期间 HTTPS 访问可能出现证书错误，这属于等待期现象。
- 激活等待只判断 zone 是否 `active`，不代表证书已经可用；如果长时间仍不可用，可考虑更换 Cloudflare 账号。更换账号没有自动化命令，步骤包括：在旧账号删除或转移 zone（会移除旧账号内 DNS/设置）、在新账号重新加入并指定新的 `--cf-account`、取得新 zone 分配的新 NS、回到注册商重新改 NS、等待激活并复核 HTTPS 与邮箱。详细说明见 [ReadMe@Cloudflare域名配置@SSL@邮箱转发与投诉邮件.md](ReadMe@Cloudflare域名配置@SSL@邮箱转发与投诉邮件.md)。

## 宝塔建站、并发与站点数据

- 宝塔阶段通过 API 创建 PHP 站点（目录形如 `/www/wwwroot/<人员目录>/<域名>/wordpress`，域名列表包含 `www.<域名>` 与 `*.<域名>`）并写入 WordPress 伪静态。PHP 版本优先使用偏好配置值（`deploy_defaults.json` 的 `deploy.php_version`，当前默认 `8.5`，可用 `--php-version` 覆盖，支持 `8.5` 或 `85`）；若服务器未安装该版本，会自动回退到面板中已安装的最高 PHP 版本（跳过纯静态 `00`），读取版本列表失败时才回退配置值。
- 建站前会调用 `get_sites` 预查现有站点；已存在的域名记为 `exists`，跳过创建与伪静态写入，避免重复创建和覆盖已有站点的伪静态配置。
- `add_site` 与伪静态写入受 `--bt-interval` 控制（默认 0.5 秒）；并发由 `--bt-workers` 控制（默认跟随 `--workers` 为 5）。一次性大批量高并发可能导致宝塔创建失败率升高、卡住或出现带 `_80` 后缀的站点，建议小批量试跑并适当降低并发与加大间隔；可用 `--offset`/`--limit` 对同一份清单分批处理，例如先 `--limit 5`，确认后再 `--offset 5 --limit 5`。
- 预检会调用宝塔 `check_connection()` 检查面板连通性；面板不可达或 IP 白名单错误会在写入阶段前失败。
- `cf_batch_activate.py` 只创建 zone、更新 NS 并检查激活，不写 DNS/SSL/安全/邮箱；已有 `active` zone 不代表已完成配置。修复或补配存量域名时，应对完整表运行 `wp_site_stage.py cf-zone-dns` / `cf-provision`（或幂等重跑完整部署），不要只对“缺失 zone”子集运行后即认定全部域名已配置。
- 缺少人员列或人员未映射的行会跳过宝塔建站并输出警告；缺少人员列不记为失败项，请关注日志与结果 CSV 的 `bt_status=skipped`。
- 站点数据是否上传并解压/部署不在本流程范围内；本流程只创建空站点、维护路由与 nginx，默认显示宝塔“站点创建成功”提示页不代表站点数据已上传。

### 服务器端新建网站（bt-server）

当站点数量较大、希望绕过宝塔 HTTP API 的逐站请求与调用间隔时，可以使用 `wp_site_stage.py bt-server`：本地读取统一建站主表，按主表服务器列分组，为每组生成宝塔五列批次文件并上传到对应服务器，在服务器本机通过 `/usr/bin/btpython` 执行 `create_baota_sites.py --new-site` 新建站点。它不要求站点文件或 `wp-config.php` 已部署，创建后写入 WordPress 伪静态，并保留已有 `.user.ini` 条目；不创建 FTP/数据库，不修改 SSL/DNS，也不自动删除站点或文件。

```powershell
# 只读预检：本地校验并执行远端建站环境预检，不写站点、状态或本地结果 CSV
python $pys/wp_site_stage.py bt-server --table /path/to/table.csv --dry-run

# 上传批次并新建网站；重跑同一张表复用远端稳定运行目录中的状态以续跑
python $pys/wp_site_stage.py bt-server --table /path/to/table.csv

# 只读对账远端面板站点、vhost、域名绑定、伪静态与状态标记
python $pys/wp_site_stage.py bt-server --table /path/to/table.csv --report
```

- 主表按 `server` 列逐行解析并分组，组顺序按服务器首次出现顺序；显式 `--server` 只处理该服务器的行（未传时处理全部组）。别名固定为 `主域` 与 `www.<主域>`（不含 API 路径的 `*.<主域>` 通配别名）；缺少人员列的行跳过并记 `bt_status=skipped`。
- 每台服务器独立执行远端预检与 PHP 版本选择：优先使用 `--php-version` 或 `deploy_defaults.json` 的 `deploy.php_version`，该服务器未安装时回退到其已安装的最高版本；不同服务器可使用不同实际 PHP。`--sites-home` 仍统一使用全局配置，默认 `/www/wwwroot`。
- 默认上传当前仓库服务端脚本到远端运行目录（默认 `/www/bt_server/<表名>-<短哈希>`，可用 `--remote-run-dir` 覆盖；可用 `--remote-script` 指定服务器上已安装且支持 `--new-site` 的脚本），远端需要 `/usr/bin/btpython`、面板目录、已安装 PHP 与创建模式的 root 权限；`--offset`/`--limit`、`--only` 可用于分批与单站冒烟。多服务器表的某台服务器远端预检失败只将该组记为 `error`，其余服务器继续执行，最终退出码为 1。
- 本地结果 CSV 字段为 `source_domain,target_domain,user,layer,bt_status,site_id,php,path,note,log_file,server`；一次运行输出一份合并结果，`server` 为规范服务器名，`bt_status` 为 `created`、`exists`、`skipped` 或 `error`。`--remote-timeout` 默认 3600 秒。完整设计见 [服务器端宝塔建站阶段（bt-server）设计](wp_site_deploy/DESIGN.bt-server.md) 与 [同表多服务器设计](wp_site_deploy/DESIGN.multi-server-table.md)。
- 与 API 阶段 `bt` 的差异：`bt` 仍通过宝塔 HTTP API 建站（带预查、`--bt-interval` 与 `--bt-workers` 保护）并绑定 `www` 与 `*.` 别名；`bt-server` 不走 API、不参与部署记录 ledger；两者可并行存在，按场景选用。

## 流程与操作建议

- **统一使用建站主表并先预检**：`--table` 显式传入主表，先用 `wp_site_table.py validate` 与 `--local-debug` 校验表头、注册商别名、服务器与逐行反代目标映射及行数；默认英文表头以降低 Excel 乱码风险，同时兼容中文别名；无表头旧表与无法识别的列会被拒绝或警告。
- **明确后端工作模式与入口列语义**：`服务器` 列是后端服务器，`反代服务器` 列是 Cloudflare 入口，可留空沿用所属服务器 `ip_reverse`、填与 `服务器` 相同的值切到基础方案，或填独立反代（`servers` 名称/IP、`vps.vps_set` 条目名/IP）切到增强反代；同一张表可按行混合不同后端服务器、基础方案与不同独立反代，核心独立阶段自动按后端服务器分组执行，完整部署仍要求单后端服务器。基础方案不需要 `vps.vps_set`，全表基础方案自动跳过 routes，无需 `--skip-routes`；增强反代由反代按 `routes.map` 转发到各行的后端 `ip`。完整说明见 [wp_site_deploy/README.md](wp_site_deploy/README.md) 的 **后端工作模式：基础方案与增强反代** 与 [同表多服务器设计](wp_site_deploy/DESIGN.multi-server-table.md)。
- **优先准备 JSON 格式的 Cloudflare 配置**：在账号凭证之外同时配置 `ssl_mode`、`security_mode`，可以避免使用 CSV 时忘记传命令行参数导致 SSL/基础安全被跳过；邮箱转发默认使用各账号注册邮箱，无需再配置全局 `default_forward_email`，只有账号没有注册邮箱时才用它兜底。`default_email_prefixes` 是可选默认前缀白名单，设置后会对所有未显式配置 `邮箱前缀` 的行生效，切换前先确认影响范围；行内显式写 `catch-all` 可覆盖默认值切回 catch-all。
- **提前验证邮箱转发目标**：Cloudflare Email Routing 的目标邮箱验证按 CF 账号独立，且不跨账号共享；默认使用账号注册邮箱通常自动验证，若通过 `--forward-email` 或账号 `forward_email` 列指定额外个人邮箱，必须先在该 CF 账号完成验证，否则该域名的邮箱转发会停在 `pending_verification` 且不会修改 DNS/MX/路由。
- **宝塔建站分批执行**：虽然已增加现有站点预查与调用间隔，仍建议小批量、低并发执行；使用 `--offset`/`--limit` 分批，并避免一次性创建过多站点导致面板卡住或失败率升高。
- **控制日志与进度输出**：写入 DNS 时默认逐条输出每条记录与操作结果（如 `example.com DNS A @ -> 192.0.2.10 [added]（已新增记录）`），`--quiet` 可隐藏这类 INFO 行；控制台级别由 `--verbose`、默认 `INFO`、`--quiet` 控制；`--progress-interval` 控制批量进度间隔，`--wait-log-interval` 控制激活等待心跳间隔，设为 `0` 可关闭对应周期性输出；`--log-file` 始终记录 DEBUG 级别与线程名，适合后台运行或排查并发问题，建议与其他运行记录一起放入 `deploy_results/logs/` 等专门目录，避免与输入表和源码混放。
- **手动改 NS 时形成闭环**：以自动生成的 `<结果名>-manual-ns.csv` 或结果 CSV 中 `ns_action=manual` 的行作为待办，在注册商控制台保存后用公共解析器核对，再运行 `activation --trigger-check` 与 `cf-provision`；不要把 `manual` 当作失败，也不要重复创建 zone。使用 `--no-wait` 时仍有 manual/pending 也可能退出码为 0，请同时核对汇总和结果 CSV。
- **区分两套邮件链路**：网站域名邮箱转发交给 Cloudflare Email Routing；Cloudflare 投诉通知由 CF 账号注册邮箱接收，需要在邮箱侧单独监控或归档。
- **证书延迟以等待为主**：`flexible` 模式下边缘证书签发需要时间，激活完成不等于 HTTPS 立即可用；更换 CF 账号会伴随 zone 重建、NS 重新修改与再次等待，应在确认极端延迟后再手动执行。

## 常见问题与已知限制

- **HTTPS 证书错误或等待很久**：确认 SSL 模式为 `flexible` 且 `provision_ssl` 已设置；证书签发需要等待，不要反复重建 zone；极端情况更换账号需按上述流程手动操作。
- **网站访问出现 404/520 等错误**：可能是 Cloudflare 配置未完整写入，可重新运行部署命令（已有 zone 会复用，按幂等补齐）或使用 `cloudflare_dns_tool.py --provision` 指定 `--ssl-mode`、`--forward-email`、`--security` 等参数补配。
- **SSL/基础安全没有生效**：检查是否只用了账号 CSV/Excel 而没有同目录 `cf_config.json`、`--cf-defaults` 或对应命令行参数；补充默认参数 JSON 或传入 `--ssl-mode`、`--security`。
- **邮箱转发未配置、显示 deferred 或 pending_verification**：确认 zone 已激活、目标邮箱在当前 CF 账号已验证（验证状态不跨账号共享；默认目标为该账号注册邮箱时通常自动验证；用 `--forward-email` 或账号 `forward_email` 指定的额外目标需先在该账号验证，否则视为无效并停在 `pending_verification`，不会修改 DNS/MX/路由）；完整部署会在激活后自动补配一次 `deferred` 项，普通目标邮箱验证完成后重跑即可。
- **服务器列解析失败或与 `--server` 冲突**：确认服务器配置（`servers.csv` 或旧版 `server_config.json`）中存在该 IP 或服务器名，且每行 `server`/`服务器` 值合法；`A(192.0.2.20)`、`A192.0.2.20`、`1(192.0.2.20)` 等带修饰写法会提取 IP，但出现多个不同 IP 或非法 IP 会在预检报错。核心独立阶段对多服务器表按服务器分组，`--server` 作为筛选器；完整部署与 `ledger --import-result` 仍要求单服务器表，单服务器表显式 `--server` 不匹配时在写入前报错。
- **反代服务器列报错**：显式填写的独立反代必须能在 `vps.vps_set` 按 IP 或条目名匹配到 SSH 与 nginx 配置；填 `vps.vps_set` 条目名时其 `ips` 必须唯一，含多个 IP 时改为填写具体 IP。若只是想直连后端，在 `reverse_server`/`反代服务器` 列填与 `server`/`服务器` 相同的服务器名/IP（或整列留空并将该服务器 `ip_reverse` 设为自身或留空）。基础方案全表时自动跳过 routes，不必再传 `--skip-routes`。
- **切换模式后旧反代仍残留域名映射**：从增强反代切回基础方案或换到另一台反代后，旧反代远端 `routes.map` 中的对应域名行不会自动删除；Cloudflare DNS 已指向新目标，解析不受影响，如需清理请在旧反代 map 文件中删除对应行并执行 `nginx -t && nginx -s reload`。
- **重跑时某些阶段被跳过**：这是部署记录生效。先用 `wp_site_stage.py ledger --table /path/to/table.csv` 查看各阶段记录；修改了服务器、入口 IP、CF账号、DNS/provision 参数或独立反代该组的 routes 内容后，对应域名的阶段会因指纹变化自动重跑；主表新增或删减其它域名行时，已有域名的按域名阶段仍跳过，`nginx` 按整批域名列表重跑、`routes` 按对应反代分组重跑，详见 **更新主表后补跑新增网站**。需要强制核对或重做时可加 `-F/--force-stages`（如 `-F cf,provision` 或 `-F all`），或用 `--no-deploy-ledger` 禁用记录。部署记录只是本机缓存，远端被手工改动或 zone 被删除时不会自动感知。
- **`--reverse-ip` 在独立阶段报多目标不适用**：`cf-zone-dns` / `cf-provision` 的 `--reverse-ip` 只在全表入口目标一致时用于核对；表中存在多个反代目标时删除该参数，由 `反代服务器` 列逐行决定。
- **未接入适配器的域名显示 `ns_action=manual`**：这是预期的手动待办，先看结果 CSV 的 `ns_manual_reason`、自动生成的 `<结果名>-manual-ns.csv` 与汇总中的下一步命令，按待办到注册商控制台修改 NS，再用 `wp_site_stage.py activation --trigger-check` 复核；如不希望自动调用任何 API 域名商，可使用 `--skip-ns`。`registrar-not-integrated` 表示注册商未接入（如西部数码），`provider-not-configured` 表示已有适配器但未加载到配置，`account-not-covered` 表示已接入 API 但当前配置账号未覆盖该域名；如果本应自动处理的域名显示 `manual`，按原因检查配置与账号归属；鉴权/网络/限流类查询错误会显示 `error` 而不是 `manual`。`ns_action=unverified` 表示写入结果不明或确认不一致，请到注册商控制台核对，不要当作已确认成功；Ultahost 无回读接口，但请求成功且响应回显与目标一致时按成功处理并记 `updated`。
- **OpenProvider 域名显示 `ns_action=blocked`**：说明 NS 需要变更但 DNSSEC 状态为 `enabled` 或 `unknown`，或 DNSSEC 状态读取失败（后者记 `error`）。先运行 `wp_site_stage.py dnssec --ns-table /path/to/domains_nameservers.csv` 检查，确认后加 `--disable` 关闭并回读，等待 DS 缓存过期（常见 24–48 小时）再重跑 `ns`；仅在明确承担解析中断风险时才使用 `--allow-dnssec-risk`。`dnssec_action=unverified` 表示关闭已提交但未回读确认，需到 OpenProvider 控制台核对。
- **宝塔站点失败或出现 `_80` 后缀站点**：降低 `--bt-workers`、增大 `--bt-interval`，并用 `--offset`/`--limit` 分批；已存在站点会跳过，不会覆盖其伪静态。若报“指定PHP版本不存在”，检查 `deploy_defaults.json` 的 `deploy.php_version` 或 `--php-version`；服务器未安装指定版本时会自动回退到已安装的最高 PHP 版本。
- **无表头旧表被拒绝**：日志提示“不支持的旧格式建站表”时，请改用统一建站主表（参考 [sites_template.csv](../../../../Config/deploy_configs_templates/sites_template.csv)）；旧 `table-old.conf` 或无表头 `.txt` 仍需转换为带表头 CSV/TSV，旧英文表头 CSV 可按统一表头映射读取（未识别列忽略并警告）。
- **PowerShell 包装参数有限**：`Deploy-WpSitesOnline` 只透传显式参数并读取统一部署默认参数，不暴露 `--skip-*`、`--workers`、`--ssl-mode` 等全部 Python 选项；已提供 `-Defaults`/`-NoDefaults`、`-UltahostProxy`、`-RegistrarProxy`、`-ResultCsv`、`-LogFile`、`-ForceStages`、`-TriggerCheck`、`-NoWait`、`-ShowEffectiveConfig`。需要其他选项时直接调用 `python $pys/deploy_wpsitesonline.py`。
- **Cloudflare 激活等待超时**：默认窗口约 10 分钟（首轮检查 + 最多 20 轮、每轮间隔 30 秒），超时退出码为 3；可稍后重跑并加 `--trigger-check` 触发 CF 激活检查（只是进入优先检查队列，不代表立即 `active`），或调整 `--retry-gap`、`--max-retries`。重跑前先确认注册商侧 NS 已保存并传播。超时后若 zone 已自行变为 `active`，用原批次表带共享部署记录直接重跑即可补记激活并自动补配邮箱，不必重跑前置阶段；分批表需显式用 `--deploy-ledger` 指向主表记录，详见 **分批表与未激活域名收口**。
- **Cloudflare 添加 zone 报 `code 1118`（`You have exceeded the limit for adding zones. Please activate some zones.`）**：先区分原因。若账号中有大量 `moved` 旧 zone，运行 `wp_site_stage.py cf-remove-moved --cf-account <账号>` 预览并核对结果 CSV，确认后加 `--execute` 删除仍为 `moved` 的旧 zone 后重跑；该动作只处理 `moved`，不会动 `active`/`pending`。若账号原本没有 zone（或 moved 很少），通常是待激活 zone 达到数量上限：先把已有 zone 改 NS 并激活，再按每批不超过可用名额分批重跑剩余域名；达到上限后本次未创建成功的域名记为 `zone_action=skipped-zone-limit`，修正后重跑即可，已成功部分由部署记录跳过。个别 `moved` zone 删除被上游拒绝时记录在结果 CSV 的 `errors`，不代表其它 zone 也失败。

更多细节见：

- [批量建站总览：流程、域名商接入与阶段独立执行](Readme@批量建站总览.md)
- [域名商适配器开发约定](wp_site_deploy/registrars/README.md)
- [wp_site_deploy 部署说明](wp_site_deploy/README.md)
- [Cloudflare 账号添加域名、获取 NS 与激活](ReadMe@CF账号添加域名@获取NS与激活.md)
- [Cloudflare 域名配置、SSL、邮箱转发与投诉邮件](ReadMe@Cloudflare域名配置@SSL@邮箱转发与投诉邮件.md)
- [Cloudflare DNS 工具说明](cf_api/ReadMe.md)
- [Spaceship NS 更新说明](spaceship_api/README@update_nameservers.md)
- [域名差集修复工具](domain_fix/README.md)
