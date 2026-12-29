[toc]

## 范围与文档地图

本文是批量建站相关文档的总入口，梳理线上批量部署的流程环节、已接入的域名商、接入新 API 域名商的约定、无 API 时的用户配合流程，以及各环节独立执行与代码灵活性现状。**本地模板站制作、数据上传与解压部署不在线上批量部署主流程内**，分别见对应文档。

| 文档 | 内容 |
| --- | --- |
| [建站命令行说明](Readme@建站命令行说明.md) | 批量建站命令行入口、统一建站主表规范（默认英文表头）、配置与常见问题 |
| [统一建站表适配与工作流设计](Readme@统一建站表适配与工作流设计.md) | 统一建站主表规范、默认英文表头与中文兼容、多余列忽略、服务器值提取与反代语义、预检与模块边界 |
| [wp_site_deploy 部署说明](wp_site_deploy/README.md) | 主流程 Python 包、完整参数表、阶段行为与结果字段 |
| [服务器端宝塔建站设计（bt-server）](wp_site_deploy/DESIGN.bt-server.md) | 本地生成批次、上传服务器并通过 btpython 新建宝塔站点的设计、实现与验收边界 |
| [飞书表格待部署队列接入设计](wp_site_deploy/DESIGN.feishu-table-source.md) | 以飞书表格“部署状态=待部署”为队列，拉取快照、复用完整线上部署并回写最终状态的设计与实现边界 |
| [域名商适配器开发约定](wp_site_deploy/registrars/README.md) | 新增 API 域名商适配器的接口、配置与测试约定 |
| [CF 账号添加域名、获取 NS 与激活](ReadMe@CF账号添加域名@获取NS与激活.md) | Cloudflare zone 创建、NS 获取、注册商改 NS 与激活核对 |
| [Cloudflare 域名配置说明](ReadMe@Cloudflare域名配置@SSL@邮箱转发与投诉邮件.md) | DNS、SSL、基础安全、免费加速、免费套餐安全与爬虫防护建议、安全配置只读审计、邮箱转发与投诉邮件区别 |
| [Cloudflare DNS 工具说明](cf_api/ReadMe.md) | `cloudflare_dns_tool.py` 全部模式与限制 |
| [Spaceship API 总说明](spaceship_api/README.md) | Spaceship 域名、DNS、联系人、健康检查与导出工具 |
| [Spaceship NS 更新说明](spaceship_api/README@update_nameservers.md) | 旧独立脚本 `update_nameservers.py` 的用法与默认 NS 风险 |
| [域名差集修复工具](domain_fix/README.md) | Spaceship 正常域名与 Cloudflare zone 差集检测、补齐与回源修复 |
| [本地建站环境与流程说明](Readme@本地建站环境依赖和流程说明.md) | 本地模板站、图片下载、产品导入与打包 |
| [wp_site_local 本地建站阶段](wp_site_deploy/local/README.md) | 本地建站 Python 阶段（preflight/build/clean/package/robots/db-url/db-title）与 PowerShell 薄包装 |
| [服务器环境配置流程和迁移指南](../sh/Readme@服务器环境配置流程和迁移指南.md) | 目标服务器与反代服务器环境、nginx 与站点部署脚本 |
| [飞书在线表格自动化说明](ReadMe@飞书在线表格自动化@服务与API说明.md) | 飞书电子表格、多维表格、知识库与云空间的服务区分、鉴权、权限与 API 使用说明 |

## 飞书表格待部署队列来源

除手工准备 CSV/TSV 主表外，也可以把飞书在线表格作为待部署队列：组内成员在表格登记站点条目并维护独立的 `部署状态` 列，负责人按需运行 `wp_site_feishu.py` 拉取最新状态，筛选 `待部署` 的全部行生成统一建站快照，再复用完整线上部署流程创建空站与入口配置，并在结束后回写 `已部署`、`待人工` 或 `部署失败` 与结果摘要。站点数据上传与解压仍由服务器侧负责，不在本流程内。

- 只读预览：`python $pys/wp_site_feishu.py pull --url 'https://sample.feishu.cn/wiki/<node_token>?sheet=<sheet_id>' --dry-run`
- 生成快照：`python $pys/wp_site_feishu.py pull --url 'https://sample.feishu.cn/sheets/<spreadsheet_token>?sheet=<sheet_id>'`
- 回写结果：先预览 `writeback --manifest /path/to/round/manifest.json --result /path/to/result.csv`，确认后加 `--apply`
- 编排执行：`python $pys/wp_site_feishu.py run --url '...' -- --cf-account account2` 一次完成拉取、按服务器分组部署与自动回写；`--no-writeback` 可关闭自动回写

完整前置条件、状态与冲突规则、快照目录与稳定部署记录、参数与边界见 [wp_site_deploy 部署说明](wp_site_deploy/README.md) 的「飞书表格待部署队列来源」与 [设计文档](wp_site_deploy/DESIGN.feishu-table-source.md)。该能力需要飞书自建应用凭据与应用身份权限；自动回写还需要应用对目标表格/知识库节点具备编辑权限。

## 批量建站环节与独立执行

线上批量部署把一批域名从“待建站清单”推进到“Cloudflare 已激活、宝塔空站与反代就绪”。主流程由 `wp_site_deploy` 编排，各环节之间通过域名表、`domains_nameservers.csv` 与结果 CSV 衔接。

```mermaid
flowchart TB
    A["本地解析与预检"] --> B["读取现有 CF zone<br>校验凭据"]
    B --> C["后台更新 routes.map"]
    B --> D["创建或复用 zone<br>写 DNS 与 NS 表"]
    D --> P
    subgraph P["并行阶段"]
        direction LR
        N["API 域名商改 NS<br>无 API 记 manual"]
        V["CF provision<br>SSL / 安全 / 加速"]
        T["宝塔建站"]
        N ~~~ V ~~~ T
    end
    C --> R["等待 routes 后<br>维护目标机 nginx"]
    P --> R
    R --> W["等待 CF 激活<br>补配邮箱转发"]
    W --> F["输出结果 CSV<br>与汇总"]
```

图中 `routes.map` 上传在 CF 凭据校验通过后即后台启动，与 CF zone/DNS 及并行阶段重叠；`NS`、`CF provision` 与 `宝塔建站` 由独立线程池同时执行，任一阶段失败会记录到结果字段与汇总，但不会阻断其余已开始的阶段。流程在并行阶段和 routes 后台任务都结束后才维护目标机 nginx，随后等待 CF 激活并补配邮箱转发。

完整主流程适合“配置齐全、一次跑完整批”的场景；只需重跑某个环节时，使用独立阶段入口 `wp_site_stage.py`（Python，位于 `pys/wp_site_stage.py`）。它与完整部署复用同一套阶段实现与结果模型，但只要求该阶段真正需要的输入。

| 环节 | 作用 | 主要输入 | 主要输出 | 独立入口 |
| --- | --- | --- | --- | --- |
| 本地计划 | 解析配置与域名表（含逐行反代入口目标）、按独立反代目标生成本地 `routes.map`，不联网 | 域名表（可选 `CF账号`、`反代服务器` 列）、`server_config.json`、人员映射 | 控制台计划与拓扑摘要、本地分组 `routes.map` | `deploy_wpsitesonline.py --local-debug` |
| CF zone/DNS | 按行目标账号创建或复用 zone，幂等写入 `@`、`www` DNS 记录（默认不写泛解析 `*`，可用 `--include-wildcard` 显式开启）；主表 `CF账号` 非空按表列账号，空白行用 `--cf-account`；DNS 目标 IP 按主表 `反代服务器` 列与服务器配置逐行解析 | 域名表、CF 配置、逐行入口目标 IP（由主表与 `server_config.json` 解析） | `domains_nameservers.csv`、结果 CSV（含 `cf_account`） | `wp_site_stage.py cf-zone-dns` |
| CF moved zone 清理 | 删除指定 CF 账号中 `status=moved` 的旧 zone，释放 zone 名额；默认只预览，`--execute` 才删除 | CF 配置、`--cf-account`（必须显式指定单个账号）、可选 `--offset/--limit` | 结果 CSV（`zone_action=would-remove/removed/skipped-not-moved/error`） | `wp_site_stage.py cf-remove-moved` |
| DNSSEC 检查/关闭 | 检查域名 DNSSEC 状态；显式 `--disable` 时关闭已开启或状态未知的域名并回读确认（当前仅 OpenProvider） | 与 `ns` 相同的 NS 表、域名商配置 | 结果 CSV（`dnssec_action`、`dnssec_provider`、`dnssec_status`） | `wp_site_stage.py dnssec` |
| 域名商改 NS | 按 NS 表把域名 NS 改到 CF 分配值；OpenProvider 启用/未知 DNSSEC 时默认阻止；无 API 时生成手动待办 | `domains_nameservers.csv` 或结果 CSV、统一建站主表（可选，补充注册商提示与原因）、域名商配置（可选） | 结果 CSV（`registrar`、`ns_action`、`ns_provider`、`ns_manual_reason`、`dnssec_*`）、`<结果名>-manual-ns.csv` 手动待办 | `wp_site_stage.py ns` |
| CF provision | 对已有 zone 逐行补齐 DNS、SSL 模式、基础安全、加速与邮箱转发；主表 `CF账号` 非空按表列账号，空白行用 `--cf-account` | 域名表、CF 配置、逐行入口目标 IP | 结果 CSV 的 `provision_*` 字段与 `cf_account` | `wp_site_stage.py cf-provision` |
| 宝塔建站 | 在后端服务器创建空站点并写入 WordPress 伪静态 | 域名表、`server_config.json`、人员映射 | 结果 CSV（`bt_status`） | `wp_site_stage.py bt` |
| 服务器端宝塔建站 | 按主表服务器列分组，上传宝塔五列批次与脚本到各后端服务器，用 `btpython create_baota_sites.py --new-site` 新建站点；不走 HTTP API，不要求站点文件已部署 | 统一建站主表（支持多后端服务器）、`server_config.json`、人员映射、SSH/SCP | 各服务器远端稳定运行目录（批次、状态、日志、脚本）、本地合并结果 CSV（含 `server` 列） | `wp_site_stage.py bt-server`；支持 `--dry-run`、`--report`、`--only`、`--server` 筛选 |
| 反代路由 | 按独立反代目标分组生成并上传 `routes.map`，分别合并后 reload 各反代 nginx；基础方案行不参与，全表基础方案时跳过 | 域名表（含 `反代服务器` 列）、`server_config.json` | 各反代远端 `routes.map`、本地分组 map、结果 CSV | `wp_site_stage.py routes` |
| 目标机 nginx | 上传站点表并维护目标机 vhost | 域名表、`server_config.json` | 远端站点表与 nginx 配置 | `wp_site_stage.py nginx` |
| 激活等待 | 轮询 CF 账号中已有 zone 的激活状态，可按需触发检查；主表 `CF账号` 非空按表列账号，空白行用 `--cf-account` | 域名表、CF 配置 | 结果 CSV（`activation`、`cf_account`） | `wp_site_stage.py activation` |
| CF 只读状态检查 | 按建站表只读核对 CF zone 状态与分配 NS、公共 DNS NS、注册商当前 NS、DNS 记录、邮箱转发与功能开关；不修改任何远端配置 | 域名表、CF 凭据（配置或环境变量）、可选域名商配置 | 结果 CSV（`result`、`zone_status`、`cf_ns`、`public_ns*`、`registrar_ns*`、DNS/邮箱/功能字段）与汇总 | `wp_site_stage.py cf-status` |
| 部署记录与导入 | 按域名×阶段保存成功状态与参数指纹；完整部署与独立阶段二次执行时自动跳过参数一致的成功部分；支持导入历史结果 CSV | 域名表；导入时还需可解析 CF 配置、服务器配置、反代目标与 provision 参数；`--import-result`（可重复）、`--dry-run` | 桌面 `deploy_results/<主表名>.deploy-ledger.json`、终端汇总 | `wp_site_stage.py ledger` |
| 邮箱转发补配 | 激活后补配首次因 pending 延期的邮箱转发 | 完整流程内的 CF 上下文与状态 | `provision_email` 字段 | 完整部署自动执行；或对已激活 zone 运行 `cf-provision` |

### 并行与串行依赖

完整部署入口的调度关系以主流程图为准；各环节的依赖分为必须串行、可并行与建议顺序：

| 类型 | 关系 | 说明 |
| --- | --- | --- |
| 必须串行 | 本地解析/预检 → 远端写入 | 解析配置与域名表、按反代目标生成本地 `routes.map`，预检 SSH（后端与本批独立反代）、宝塔、API 域名商与 CF 凭据；CF 读取现有 zone 并校验凭据通过后才开始写 zone 和上传 routes。 |
| 必须串行 | CF zone/DNS → NS 表 → NS/DNSSEC 阶段 | `cf-zone-dns` 创建或复用 zone、写 DNS 并生成含每个 zone NS 的 `domains_nameservers.csv`；`ns` 与 `dnssec` 读取该表，已有完整 NS 表时可直接运行。 |
| 建议串行 | CF 账号名额不足（1118）→ 区分待激活名额与 moved 清理 → `cf-zone-dns` | 创建新 zone 返回 `429 code 1118` 有两类常见原因：待激活 zone 达到上限时需先让已有 zone 完成 NS 更新并激活，再分批重跑剩余域名（完整部署与 `cf-zone-dns` 会在该账号触发 1118 后停止继续请求，后续记为 `skipped-zone-limit`）；账号已有大量 `moved` zone 时先运行 `cf-remove-moved` 默认预览并核对结果 CSV，确认后加 `--execute` 删除仍为 `moved` 的旧 zone 释放名额，再重试创建。 |
| 必须串行 | 存在 zone → `cf-provision` / `activation` | `cf-provision` 与 `activation` 只处理 CF 账号中已有的 zone；`cf-provision` 对缺失 zone 的域名报错并提示先运行 `cf-zone-dns`，`activation` 将缺失 zone 记为 `activation=missing-zone` 并写入错误。 |
| 必须串行 | OpenProvider DNSSEC 关闭 → 等待 DS 缓存过期 → NS 更新 | 未关闭且未使用 `--allow-dnssec-risk` 时，`ns` 对 `enabled` / `unknown` 记 `ns_action=blocked` 并阻止改 NS；先用 `dnssec --disable` 关闭并回读，等待 DS 缓存过期（常见 24–48 小时）再改 NS。完整部署不会自动合并这两步。 |
| 必须串行 | NS 修改（API 或手动）→ 传播 → CF 激活 | 修改后用公共解析器核对 NS；再运行激活等待或完整流程。`--trigger-check` 只触发 CF 优先检查，不代表立即 `active`。 |
| 必须串行 | 首次 CF provision → CF 激活 → 邮箱转发补配 | 仅邮箱转发要求 zone 为 `active`；DNS、SSL 模式、基础安全与加速在首次 provision 中直接写入，不等激活。首次 provision 的邮箱通常记 `deferred:requires-active-zone`，激活后自动补配；目标邮箱未验证会停在 `pending_verification`，需人工验证后重跑。 |
| 必须串行 | 全部阶段 → 结果 CSV 与汇总 | 完整部署与独立阶段都在收口写结果 CSV 与汇总；失败或中断也保留已完成状态。 |
| 可并行 | 完整部署的 NS / CF provision / 宝塔建站 | CF zone/DNS 完成并写出 NS 表后，三者在同一并行阶段由独立线程池同时执行，互不依赖业务结果。 |
| 可并行 | 后台 `routes.map` 上传（逐台独立反代）与 CF zone/DNS、NS、provision、宝塔 | CF 凭据校验通过后即后台依次启动；基础方案行不生成路由，全表基础方案时无此任务；流程在并行阶段结束并等待 routes 完成后才维护目标机 nginx。 |
| 可并行 | 独立阶段的 `bt` / `routes` / `nginx` 与 `ns`、`cf-provision` | 操作对象分别为目标服务器、反代服务器、目标机 nginx、注册商与 Cloudflare，在各自输入就绪后可并行；`routes` 与 `nginx` 位于不同服务器。 |
| 可并行 | 各阶段内部按域名并发 | CF zone/DNS、NS、DNSSEC、CF provision、邮箱补配、宝塔与激活查询各自使用线程池，由并发参数控制；同一注册商账号的请求仍按账号串行限速，宝塔受调用间隔限制。 |
| 建议串行 | 只读检查/预览 → 写入；大批量先小批量试跑 | 先跑 `--local-debug`、`ns --dry-run` 与 `dnssec` 只读检查；大批量用 `--offset` / `--limit` 和小并发试跑；建站后可用 `cf-status` 只读核对实际 zone/NS/DNS/邮箱/功能状态。 |
| 建议串行 | 站点与反代准备 → NS 切换/激活 | 如希望切换期间不出现 404/502，先完成宝塔建站、`routes`、`nginx` 与首次 `cf-provision` 再改 NS；完整部署为速度将 NS 与 provision/宝塔并行，可能出现短暂未就绪窗口。 |
| 建议串行 | 宝塔低并发/分批；CF 429 时降并发 | 宝塔高并发可能导致失败率升高或出现带 `_80` 后缀的站点；Cloudflare API 返回 429 或大批量失败时，降低 `--cf-workers` 或分批处理。 |

独立阶段与手工流程的关键先后关系如下；`dnssec` 只读检查可在拿到 NS 表后先执行，只有 OpenProvider 状态为 `enabled` / `unknown` 且准备关闭时才需要执行 `--disable` 并等待 DS 过期：

```mermaid
flowchart LR
    A["cf-zone-dns<br>生成 NS 表"] --> B["dnssec 检查<br>必要时 --disable"]
    B --> C["若已关闭<br>等待 DS 过期"]
    C --> D["ns 或人工改 NS<br>核对已生效"]
    D --> E["activation<br>激活后补配邮箱"]
```

`cf-provision`（DNS、SSL、安全、加速）、`bt`、`routes` 与 `nginx` 不在这条串行链上，满足各自输入后可在 NS 切换前并行准备。

补充说明：

- **NS 阶段不依赖 CF 或服务器配置**：直接读取 NS 表即可；结果 CSV 可回灌为输入（兼容 `domain,nameserver1,nameserver2` 加额外列，并保留已有的 `registrar`、`user` 字段供手动原因判断与待办清单使用）。
- **DNSSEC 阶段与 NS 阶段分离**：`dnssec` 默认只读检查，`--disable` 才关闭 OpenProvider 状态为 `enabled` / `unknown` 的域名并回读确认，原本已关闭的域名不发出写请求；关闭后等待 DS 缓存过期（常见 24–48 小时）再改 NS。`ns` 阶段遇到 OpenProvider DNSSEC 为 `enabled` / `unknown` 时记为 `ns_action=blocked` 并阻止改 NS，显式 `--allow-dnssec-risk` 才放行；其他域名商保持原行为。
- **`dnssec` 默认只读，`ns --dry-run` 只读**：`dnssec` 不传 `--disable` 时只输出 `would-disable` / `unchanged` / `manual` / `error`；`ns --dry-run` 只读取当前 NS 与 DNSSEC 风险并写出 `unchanged` / `would-update` / `blocked` / `manual` / `error`，均不提交修改。
- **失败互不阻断**：单域名或单阶段失败写入结果 CSV 与汇总；退出码 `0` 表示无失败，`1` 表示存在失败或配置/预检错误，`3` 表示激活等待超时，`130` 表示用户中断。
- **部署记录与二次执行**：完整部署与 `ns`、`activation`、`cf-zone-dns`、`cf-provision`、`bt`、`routes`、`nginx` 默认读写部署记录，路径为桌面 `deploy_results/<主表名>.deploy-ledger.json`（`DEPLOY_RESULTS_DIR` 可覆盖），参数一致的成功阶段再次执行时跳过并在结果 CSV 的 `ledger_skipped` 列标记。可用 `--deploy-ledger`/`--ledger`/`-L PATH` 指定路径、`--no-deploy-ledger` 关闭、`--force-stages`/`-F` 强制重跑指定阶段（`cf`、`ns`、`provision`、`bt`、`activation`、`routes`、`nginx` 或 `all`）。`wp_site_stage.py ledger --table ...` 查看细分阶段进度（`zone`、`dns` DNS 记录、`ns`、`provision`、`ssl`、`security`、`email`、`bt`、`activation`），加 `--details` 逐域名列出缺失阶段与各阶段状态；`--import-result` 可从历史结果 CSV 导入成功状态（先加 `--dry-run` 预览）；详细指纹与边界见 [wp_site_deploy 部署说明](wp_site_deploy/README.md)。
- **分批表与未激活域名收口**：分批子表不带 `--deploy-ledger` 时会按批次表名另建记录，跨批次续跑与最终完整主表收口应显式共用主表记录文件；未激活域名与 `deferred` 邮箱的收口步骤见 [建站命令行说明](Readme@建站命令行说明.md) 的 **分批表与未激活域名收口**。
- **数据部署不在本流程内**：站点数据上传、解压、数据库导入由 SFTP 与服务器侧脚本另行处理；参考 [本地建站环境与流程说明](Readme@本地建站环境依赖和流程说明.md) 与 [服务器环境配置流程和迁移指南](../sh/Readme@服务器环境配置流程和迁移指南.md)。线上开通主流程只创建空站与入口配置，不写站点文件，也不修改 `robots.txt`；`robots.txt` 在本地建站生成，并在服务器解压部署时按最终域名重写 Sitemap，模板、修改环节与改名部署的旧域名清理见 [Readme@deploy_wp_full.md](../sh/Readme@deploy_wp_full.md)。

独立阶段命令示例（假设 `$pys` 指向仓库的 `wp/woocommerce/woo_df/pys` 目录）：

```shell
python $pys/wp_site_table.py validate --table /path/to/table.csv

python $pys/wp_site_stage.py dnssec --ns-table /path/to/domains_nameservers.csv

python $pys/wp_site_stage.py dnssec --ns-table /path/to/domains_nameservers.csv --disable

python $pys/wp_site_stage.py ns --ns-table /path/to/domains_nameservers.csv --table /path/to/table.csv --dry-run

python $pys/wp_site_stage.py cf-zone-dns --cf-account account2 --table /path/to/table.csv --ns-table /path/to/domains_nameservers.csv

python $pys/wp_site_stage.py cf-remove-moved --cf-account cf20 --result-csv /path/to/moved-preview.csv

python $pys/wp_site_stage.py cf-remove-moved --cf-account cf20 --execute

python $pys/wp_site_stage.py cf-provision --cf-account account2 --table /path/to/table.csv --ssl-mode flexible --forward-email inbox@example.com

python $pys/wp_site_stage.py bt --table /path/to/table.csv

python $pys/wp_site_stage.py activation --cf-config /path/to/cf_config.csv --cf-account account2 --table /path/to/table.csv --trigger-check
```

完整参数、默认值与互斥关系以各子命令 `--help` 与 [wp_site_deploy 部署说明](wp_site_deploy/README.md) 为准。旧的独立脚本仍保留，但能力与可靠性弱于新入口：

| 旧入口 | 适用范围 | 与新入口的差异 |
| --- | --- | --- |
| `cf_batch_activate.py` | CF zone/NS/激活的一体化批处理 | 包含建 zone、改 Spaceship NS、等待激活；不能只检查现有 zone 而不改其他环节 |
| `cloudflare_dns_tool.py --provision` | 单账号或表格驱动的 CF provision | 不接入 `wp_site_stage.py` 的并发/日志/结果模型与统一域名表校验 |
| `spaceship_api/update_nameservers.py` | Spaceship 独立改 NS | 仅 Spaceship、依赖 `pandas`，不跳过已一致的 NS，也不输出 `ns_action` 状态 |
| `bt_api/create_sites.py` | 宝塔批量建站 | 只解析旧 `table.conf`，无现有站点预查、调用间隔与伪静态跳过保护 |

## 已接入的域名商与平台

当前批量建站内置以下 API 域名商适配器：Spaceship、Hostinger、NameSilo、OpenProvider、Ultahost、Wix。Cloudflare 是 DNS/代理与域名配置平台，不等同于这里的注册商 NS 修改 API；Truehost 缺少可用凭据/经销商前提，西部数码需要经销商资质，本轮暂未接入；其他未接入域名商按无 API 流程人工处理，除非先按下一节约定新增适配器。

| 名称 | 接入角色与能力 | 配置与入口 | 边界与说明 |
| --- | --- | --- | --- |
| Spaceship | API 域名商：多账号批次列表索引、读取当前 NS、更新 NS 并回读 | `wp_site_deploy/registrars/providers/spaceship.py`；配置支持 CSV/JSON/XLSX；`--spaceship-config`、`--ss-account` 或 `--registrar-config spaceship=/path/to/config` | 批量建站只使用 NS 相关能力；首次查询按允许账号拉取一次域名列表并缓存（指定账号时只查该账号），默认每账号 1.0 秒节流、索引并发 3，可用 `SPACESHIP_REQUEST_INTERVAL` 调整；`spaceship_api.py` 另提供状态/停用原因、账号健康、DNS 记录、联系人、转移码等管理能力，但不自动完成域名购买或批量建站主流程 |
| Hostinger | API 域名商：读取当前 NS、更新并回读；最多 4 个 NS | `providers/hostinger.py`；默认发现 `domain_accounts/hostinger.csv` 或 `hostiginer.csv`（`account,password,api_token`），也支持 JSON 或显式 `--registrar-config hostinger=/path/to/config` | 单 API Token（Bearer）；更新接口 `PUT .../nameservers`；默认每 0.8 秒最多 1 次请求，认证/429 后在本次运行内熔断 |
| NameSilo | API 域名商：查询当前 NS、更新并回读；API 支持 2–13 个 NS | `providers/namesilo.py`；默认发现 `domain_accounts/namesilo.csv`（`account,password,api_key`），也支持 JSON 或显式 `--registrar-config namesilo=/path/to/config` | 单 API Key，统一走 `/apibatch`；默认每 IP 约 1 秒最多 1 次请求；错误信息不拼接带 key 的 URL |
| OpenProvider | API 域名商：按账号分页缓存域名列表、读取当前 NS、更新并回读；2–6 个 NS；支持 DNSSEC 状态读取与关闭（仅关闭，不重新开启） | `providers/openprovider.py`；默认发现 `domain_accounts/openprovider.csv`（`account,password,endpoint`），或改用 API Token；也支持 JSON 或显式 `--registrar-config openprovider=/path/to/config` | 支持用户名/密码登录换 Token（进程内缓存约 47 小时）或直接 Token；`endpoint` 仅允许生产/沙箱主机；使用 `ns_group` 的域名会清空分组，该路径未真实写入验证；DNSSEC 关闭前实时读取、原本已关闭时幂等跳过写请求，写入后回读确认，真实写请求体语义未实测 |
| Ultahost | API 域名商：查询域名归属、更新 NS（2–5 个）；不返回当前 NS、无法回读 | `providers/ultahost.py`；默认发现 `domain_accounts/ultahost.csv`（`account,password,api_key`），也支持 JSON 或显式 `--registrar-config ultahost=/path/to/config` | 单 API Key（`x-api-key`）；写入请求成功且响应 `domainid`/`ns1..ns5` 回显与目标一致时按成功处理，记 `ns_action=updated`（日志标明无回读）；请求异常、结果不明或回显不一致才记未确认；直连被 Cloudflare 挑战时可配置 `ULTAHOST_PROXY`、`deploy_defaults.json` 的 `registrars.ultahost.proxy` 或 `--ultahost-proxy` |
| Wix | API 域名商：通过 Premium Assets V2 自动发现账号域名、查询归属并更新 NS（恰好 2 个）；不返回当前 NS、无回读 | `providers/wix.py`；默认发现 `domain_accounts/wix.csv`（`account,password,api_key,account_id,domains`；`password`/`domains` 忽略），也支持 JSON 或显式 `--registrar-config wix=/path/to/config` | Account ID + API Key（`Authorization` 为 API Key，`wix-account-id` 为 Account ID）；首次查询分页拉取域名资产并缓存；写前按当前 NS 未知处理；`PATCH /domains/v1/registered-domains/{domain}` 成功且响应 `registeredDomain.nameServers` 回显与目标一致按成功处理并记 `updated`（当前 `GET` 回读仍 403，日志标明无回读）；请求异常、结果不明、回显缺失或不一致记 `unverified`；不自动重发 |
| Cloudflare | DNS 与代理平台：zone 创建/复用、DNS 记录、SSL 模式、基础安全、免费加速、Email Routing、激活状态与激活检查；主表可选 `CF账号` 列驱动逐行账号 | `wp_site_deploy/stages/cloudflare.py`、`cf_api/cloudflare_dns_tool.py`；`--cf-config`、`--cf-account`（空白行默认账号） | 负责把域名接入 CF 并等待 zone 激活；**不提供注册商侧 NS 修改**。Cloudflare Registrar 的注册/转移/NS 修改未接入 |
| 无 API 或未接入适配器的域名商 | 人工改 NS 流程：结果标记 `ns_action=manual` 并记录 `ns_manual_reason`，提供 NS 表、结果 CSV 与自动生成的 `<结果名>-manual-ns.csv` 待办清单 | `wp_site_stage.py ns`（无 API 域名商配置时全部记 `manual`）；`cf_batch_activate.py --skip-ns`；完整部署 `--skip-ns` | 包括西部数码（`西部数码`/`west.cn` → `westcn`）、Truehost、GoDaddy、Namecheap、阿里云、腾讯云等当前未实现适配器的域名商；这些名称默认可在主表解析并按 manual 待办处理，但不代表已接入 API，用户需按控制台流程修改 NS |

补充说明：

- **归属与错误**：所有内置适配器都区分“确认不属于本域名商”与“鉴权/网络/限流错误”；前者返回未命中并继续尝试其他适配器或转人工，后者记为 `ns_action=error` 并写入 `errors`，不会静默当成手动待办。
- **配置复用**：Hostinger、NameSilo、OpenProvider、Ultahost、Wix 的默认发现兼容 `domain_accounts` 下的同名 CSV（Hostinger 兼容 `hostiginer.csv`），可直接复用 `domain-dashboard` 使用的账号目录，无需复制凭据；也支持 JSON 配置与 `--registrar-account NAME=ACCOUNT` 指定单个账号。高频部署参数（默认表、CF 账号、并发等待、Cloudflare 默认值、域名商代理等）可收拢在统一部署默认参数 `deploy_defaults.json`，命令行显式参数覆盖默认值，详见 [wp_site_deploy 部署说明](wp_site_deploy/README.md)。
- **自动改 NS 的顺序与节流**：显式 `--registrar-config` 先按指定顺序；自动发现默认先 Spaceship、再按名称排序其余适配器。适配器按账号串行限速（Spaceship 1.0 秒/请求、Hostinger 0.8 秒、NameSilo 1.0 秒且同配置账号共享、OpenProvider 0.5 秒、Ultahost 1.0 秒、Wix 1.0 秒）；主表 `注册商` 提示对应适配器优先。Hostinger、NameSilo、OpenProvider、Ultahost、Wix 首次查询会按账号缓存域名列表或集合，Spaceship 首次查询用 3 个线程拉取允许账号的域名列表并建立本地索引，后续域名不再逐个对全部账号请求详情。
- **Wix 接入语义**：`domain-dashboard` 通过 Premium Assets V2 自动发现账号域名；本工作流以 `POST /premium-assets/v2/premium-assets/query` 分页读取账号域名资产并缓存归属，`account_id` 与 `api_key` 必填，`wix.csv` 的 `domains` 列可选且不参与同步。API 不返回当前委派 NS（`GET /domains/v1/registered-domains/{domain}` 当前仍 403），写前按当前 NS 未知处理；`PATCH /domains/v1/registered-domains/{domain}` 仅接受恰好 2 个不同 NS（`fieldMask: "nameServers"`），成功且响应 `registeredDomain.nameServers` 与目标一致时按成功处理并记 `updated`（类似 Ultahost 无回读语义，日志标明无回读）；响应缺失、不一致或请求结果未知记 `unverified`；`GET` 回读不调用，必要时可用注册局 RDAP 参考人工核对（可能有延迟，非注册商回读）。Wix 已通过真实域名经 API 验证 NS 写入生效。
- **读请求重试与写请求对账**：遵循参考项目 `domain-dashboard` 的原则——只对幂等读请求在连接错误/429 时做最多 2 次有界重试并遵守 `Retry-After`（等待超过 10 秒或重试耗尽即失败并熔断）；写请求不自动重发，超时/5xx/422 等结果不明时先回读核对，回读与目标一致才确认 `updated`，否则记 `unverified`；Ultahost 无回读接口，通常以更新请求是否成功返回并校验收货回显为准：请求成功且响应 `domainid`/`ns1..ns5` 与目标一致即记 `updated`，只有请求异常、结果不明或回显不一致才记 `unverified`。401/403/429 会触发账号级熔断，本次运行内不再请求该账号；其他账号与域名商继续执行。
- **配置缺失与输出细节**：自动发现到但缺少密钥/格式无效的域名商配置会输出警告并跳过，显式指定的配置仍严格报错；未配置对应 API 的域名转 `manual`。NS 阶段结果 CSV 新增 `registrar` 与 `ns_manual_reason`：`registrar-not-integrated`（注册商未接入，如西部数码）、`provider-not-configured`（已有适配器但未加载配置）、`account-not-covered`（已接入 API 但当前账号未找到域名）、`no-api-provider`（无可用 API 配置）、`unmatched-provider`（无注册商提示且未命中）、`read-only-provider`（适配器只读）；存在 manual 行时自动生成 `<结果名>-manual-ns.csv`，汇总按“手动原因 + 注册商”分组并打印待办文件与下一步 `activation --trigger-check`、`cf-provision` 命令。NS/DNSSEC 阶段启动日志会列出各域名商账号数、节流间隔与能力（如 `ultahost[账号=1/1，间隔=1.00s，无回读]`），结束汇总显示 `NS 处理来源`/`DNSSEC 处理来源` 分布；`--log-file` 保留第三方库 DEBUG，控制台默认隐藏库的 INFO 日志，`--verbose` 才显示。
- **CF zone 名额限制（1118）与 moved zone 清理**：Cloudflare 创建新 zone 返回 `429` / `code 1118`（`You have exceeded the limit for adding zones. Please activate some zones.`）有两类常见原因。待激活 zone 数量达到上限时（新账号常见），需先完成已有 zone 的 NS 更新并等待激活，再按每批不超过可用名额分批重跑剩余域名；完整部署与 `cf-zone-dns` 会在该账号首次遇到 1118 后停止继续创建，未尝试创建的域名记为 `zone_action=skipped-zone-limit`，已成功部分由部署记录跳过。若账号内积累了大量 `status=moved` 的旧 zone 占用名额，可用 `wp_site_stage.py cf-remove-moved --cf-account <账号>` 默认只读取并预览 `moved` zone、写结果 CSV，不发送删除请求；显式加 `--execute` 才逐个回读确认仍为 `moved` 后删除，回读状态已变化记 `skipped-not-moved` 并跳过，删除失败记 `error` 并继续其它项。只处理 `moved`，不会删除 `active`/`pending`；支持 `--offset/--limit` 先验证少量条目，`--workers` 与 `--cf-rate-interval` 控制并发和请求间隔。
- **后端工作模式与反代服务器列**：批量建站用“后端服务器 + 入口（反代）服务器”统一描述两种方案：**基础方案**的反代服务器就是后端自身，Cloudflare DNS 直接指向后端 `ip`，不生成、不上传 `routes.map`，不需要 `vps.vps_set` 与 `--skip-routes`；**增强反代**使用独立反代服务器，后端只与反代对接、Cloudflare 只看到反代，DNS 指向反代 IP，反代按 `routes.map` 转发到后端 `ip`，并在 `vps.vps_set` 配置 SSH 与 `nginx.prefix`。主表可选 `反代服务器` 列按行指定入口目标：留空沿用所属服务器的 `ip_reverse`（缺省回退 `ip`），填与所属 `服务器` 相同的名称/IP 即基础方案（覆盖默认 `ip_reverse`），填独立反代（`servers` 名称/IP 或 `vps.vps_set` 条目名/IP）即增强反代；同一张表可按行混用不同后端服务器、基础方案与不同独立反代。主表 `服务器` 列支持同表混排多台后端服务器：核心独立阶段（`bt`、`bt-server`、`nginx`、`routes`、`cf-zone-dns`、`cf-provision`）按服务器首次出现顺序分组执行，`--server` 可作为筛选器，`reverse_server` 留空时继承所属服务器的 `ip_reverse`，各阶段结果 CSV 末尾追加 `server` 列；完整部署仍要求单后端服务器。`routes.map` 按独立反代 IP 分组生成并逐台上传，单目标沿用 `--routes-map`，多目标在同目录派生 `<基名>.<反代IP>.conf`；切回基础方案或换反代后，旧反代远端 map 中的域名行需手动清理。详细规则、校验与示例见 [wp_site_deploy 部署说明](wp_site_deploy/README.md)、[同表多服务器设计](wp_site_deploy/DESIGN.multi-server-table.md) 与 [建站命令行说明](Readme@建站命令行说明.md)。
- **回读与未确认**：`updated` 在写入后回读确认 NS 与目标一致时记录；支持回读的适配器若回读失败或回读不一致记为 `unverified` 并写入 `errors`；Ultahost 无回读接口，请求成功且响应回显与目标一致按成功处理并记 `updated`，请求异常、结果不明或回显不一致才记 `unverified`，需要到控制台核对。
- **DNSSEC 检查与关闭（当前 OpenProvider）**：`wp_site_stage.py dnssec --ns-table /path/to/domains_nameservers.csv` 默认只读检查并输出结果；支持 `--disable` 时先实时读取 OpenProvider 状态，原本已关闭的域名直接记 `unchanged`（不发 PUT），仅对 `enabled` / `unknown` 提交 `{is_dnssec_enabled:false, dnssec_keys:[]}` 并回读确认，回读失败或仍非关闭记 `unverified` 并写入 `errors`。关闭后等待 DS 缓存过期（常见 24–48 小时）再跑 `ns`；`ns` 阶段对 OpenProvider `enabled` / `unknown` 记 `ns_action=blocked`，需先处理 DNSSEC 或显式使用 `--allow-dnssec-risk` 放行。未接入 DNSSEC API 的域名记为 `manual`；DNSSEC 关闭的真实写入与请求体语义需用测试域名验证。
- **Cloudflare 配置格式**：CSV/Excel 提供账号凭证与可选 `forward_email` 列，不包含 `ssl_mode`、`default_forward_email`、`default_email_prefixes`、`security_mode` 等顶层字段；邮箱转发默认使用各行所属 CF 账号的注册邮箱，配置主表 `邮箱前缀` 或默认 `default_email_prefixes` 后进入仅接受指定前缀的白名单模式（托管规则停用不删除，确认前缀规则生效后才禁用 catch-all），SSL/基础安全等完整 provision 建议使用 JSON 配置或显式命令行参数。
- **域名差集修复**：[domain_fix](domain_fix/README.md) 仍是 Spaceship 与 Cloudflare 的专用修复工具，不自动发现其他域名商。

## 新 API 域名商接入约定与设计

目标是让“新增一个支持 API 的域名商”只需新增一个适配器模块，不修改 NS 更新引擎、CLI 主流程或手动兜底逻辑。详细接口与模板见 [域名商适配器开发约定](wp_site_deploy/registrars/README.md)。

### 适配器职责

- **位置约定**：`wp_site_deploy/registrars/providers/<name>.py`；模块导出 `create_provider(config_path, account)`，可选导出 `PROVIDER_NAME` 与 `default_config_candidates()`，注册表会自动导入并注册；模板见 [providers/_template.py](wp_site_deploy/registrars/providers/_template.py)，可复用的配置读取、HTTP 传输与请求节流在 [providers/_common.py](wp_site_deploy/registrars/providers/_common.py)。
- **最小接口**：实现 `find_domain(domain)` 与 `update_nameservers(domain, nameservers, account=...)`；`find_domain` 返回归属账号与当前 NS，确认不归属本域名商时返回 `None`，无法判断/鉴权失败/网络错误时抛出异常；无法读取当前 NS 的域名商返回 `RegistrarDomain(..., nameservers_known=False)`。
- **能力与限制**：`capabilities` 声明 `nameservers.read`、`nameservers.update`、`domains.lookup` 等能力，`nameserver_limits` 声明支持的 NS 数量范围（默认 2–6）；只读或暂不支持写入的适配器不声明 `nameservers.update`，引擎会对其标记为 `manual` 而不是强行调用。
- **写后回读**：`update_nameservers` 可返回 `RegistrarUpdateResult(verified, nameservers, message)` 报告回读或受理结果；返回 `None` 时引擎会尝试回读（若声明了读取能力）。无回读接口的适配器仅在写入请求成功且响应一致时可按成功处理（如 Ultahost、Wix），请求异常、结果不明或回读/响应不一致不能伪报 `updated`。
- **配置约定**：配置格式由适配器自行解析（建议支持 JSON/CSV/XLSX 与多账号）；默认查找位置由 `default_config_candidates()` 声明，推荐复用 `deploy_configs/domain_accounts/<name>.csv` 或使用 `deploy_configs/registrars/<name>_config.*`；CLI 用 `--registrar-config NAME=PATH` 与 `--registrar-account NAME=ACCOUNT` 显式指定。
- **安全与并发**：适配器不得在日志或异常中输出密钥；网络客户端需支持多线程并发调用或自行加锁；按上游限制做请求节流与认证/限流熔断；更新操作应幂等，只由引擎在当前 NS 未知或与目标不一致时调用。
- **DNSSEC 可选能力**：支持 DNSSEC 的适配器声明 `dnssec.read` / `dnssec.disable` 并实现 `read_dnssec` 与 `disable_dnssec`；关闭前必须实时读取，已关闭幂等跳过写请求，写入后回读确认，无法确认时返回 `verified=False` 而不是伪报成功。当前仅 OpenProvider 实现，其他适配器不声明能力时 `dnssec` 阶段记 `manual`。

### 执行流程与结果语义

NS 阶段按下列判定顺序处理每个目标域名：

```mermaid
flowchart TD
    A["读取 NS 表<br>筛选目标域名"] --> B{"任一 API 域名商<br>命中归属？"}
    B -->|是| C{"当前 NS 已知且与目标一致？"}
    C -->|是| D["unchanged"]
    C -->|否| J{"声明 dnssec.read<br>且状态 enabled/unknown？"}
    J -->|"是且未放行"| K["blocked<br>阻止更新 NS"]
    J -->|"否，或已关闭/已放行"| E["写入并回读<br>updated/unverified"]
    B -->|否| F{"查询过程有错误？"}
    F -->|有| G["error 并写入 errors"]
    F -->|无| H["manual 手动待办"]
```

- **配置解析顺序**：显式 `--registrar-config NAME=PATH` 优先；未显式指定时按已注册适配器的 `default_config_candidates()` 查找默认配置，自动发现默认先 Spaceship 再按名称排序；`--spaceship-config`、`--ss-account` 仍兼容，等价于 Spaceship 的注册商配置与账号。
- **多域名商顺序**：按配置顺序依次尝试 `find_domain`；命中即停止。若某个域名商查询出错但另一个域名商命中该域名，按命中结果处理；全部未命中且存在查询错误时记 `error`，全部未命中且无错误时记 `manual`。
- **dry-run**：只做归属、当前 NS 与 DNSSEC 门禁查询；通过门禁的差异域名记 `would-update`，不调用 `update_nameservers`；DNSSEC 为 `enabled` / `unknown` 且未放行时仍记 `blocked` 并写入 `errors`。
- **只读能力**：命中域名需要修改但适配器未声明 `nameservers.update` 时记 `manual`，保留 `ns_provider` 便于定位。
- **DNSSEC 门禁**：命中 OpenProvider 且 NS 需要变更时，先读取 DNSSEC 状态；`enabled` / `unknown` 默认记 `blocked` 并阻止更新 NS，`--allow-dnssec-risk` 显式放行后才继续；`disabled` 或无需变更的 `unchanged` 不受影响。未声明 `dnssec.read` 的适配器保持原行为。
- **当前 NS 未知**：`nameservers_known=False` 时无法比较是否已一致，`dry-run` 记 `would-update`；实际执行按写后回读或适配器受理结果记 `updated` 或 `unverified`（如 Ultahost 请求成功且回显一致记 `updated`）。
- **测试约定**：适配器需要离线测试，使用假客户端覆盖命中/未命中/鉴权失败/更新失败与回读；引擎与注册表已有通用测试，可参考 [test_registrars.py](wp_site_deploy/tests/test_registrars.py) 与 [test_registrar_providers.py](wp_site_deploy/tests/test_registrar_providers.py)。

新增域名商的操作清单：

- 核对官方 API 文档中的认证方式、账号模型、域名归属查询、NS 读取与 NS 更新接口、NS 数量限制、限流与错误码；
- 在 `registrars/providers/<name>.py` 实现适配器与 `default_config_candidates()`，并导出 `create_provider`；
- 用离线假客户端补齐正常与异常路径测试，确认不会把鉴权/网络错误返回成 `None`，并覆盖写后回读/未确认语义；
- 用 `wp_site_stage.py ns --registrar-config <name>=/path/to/config --dry-run` 预览，再执行真实更新；
- 更新 [域名商适配器开发约定](wp_site_deploy/registrars/README.md) 与本文的已接入域名商列表。

## 无 API 域名商的人工配合流程

没有可用 API 的域名商不需要编写适配器，按手动待办处理。用户需要在每个批次中配合完成**改 NS 前的确认、控制台修改和激活复核**。

改 NS 前确认：

- 确认每个域名实际归属的注册商账号与登录方式（含二步验证设备）；
- 确认域名状态正常、可修改 NS，且没有转移锁定期或面板限制阻止修改；
- 如启用了 DNSSEC，先按注册商流程移除旧 DS 或关闭 DNSSEC，再改 NS；OpenProvider 可用 `wp_site_stage.py dnssec` 检查，并显式加 `--disable` 关闭；
- 明确 NS 是**按 zone 分配**的：每个域名必须使用自己那一行的两条 NS，不能把某个域名的 NS 或配置里的固定默认 NS 套给全部域名。

人工配合步骤：

1. 创建或复用 CF zone 并取得每个域名的两条 NS：

   ```shell
   python $pys/wp_site_stage.py cf-zone-dns --cf-account account2 --table /path/to/table.csv --ns-table /path/to/domains_nameservers.csv
   ```

   也可以先运行完整部署并加 `--skip-ns --no-wait`，或使用 `cf_batch_activate.py --skip-ns`。

2. 生成手动待办结果 CSV：无 API 域名商配置时运行 `ns` 阶段，全部域名会标记 `ns_action=manual`；混合批次中未被任何 API 域名商管理的域名也会标为 `manual`，并区分 `registrar-not-integrated` / `provider-not-configured` / `account-not-covered` / `no-api-provider` / `unmatched-provider` / `read-only-provider` 原因。

   ```shell
   python $pys/wp_site_stage.py ns --ns-table /path/to/domains_nameservers.csv --table /path/to/table.csv --result-csv /path/to/manual_tasks.csv
   ```

   同时自动生成 `manual_tasks-manual-ns.csv`（列含域名、两条 NS、注册商标识与展示名、人员、原因代码与说明、下一步），汇总会打印该文件路径与后续命令。若主表含 `西部数码`、`Truehost`、`GoDaddy`、`Namecheap`、`阿里云`、`腾讯云` 等未接入适配器的注册商，可直接解析并按 manual 处理；其他未接入名称可在 `site_table.json` 的 `registrars` 中映射为自定义标识。

3. 按自动生成的 `manual-ns.csv` 或结果 CSV 中 `ns_action=manual` 的行，登录各注册商控制台，把每个域名的 nameservers 改为该行对应的 `nameserver1`、`nameserver2`，移除旧 NS 后保存。结果 CSV 的 `ns_provider=manual` 与 `registrar`、`ns_manual_reason` 可辅助筛选；不要把手动原因当成 API 故障。

4. 修改后用公共解析器核对，等待 TTL 生效：

   ```powershell
   Resolve-DnsName -Name example.com -Type NS -Server 1.1.1.1
   ```

   ```shell
   nslookup -type=NS example.com 1.1.1.1
   ```

   若返回仍是旧 NS，检查是否保存成功、是否存在多组 NS 残留或 DNSSEC 配置阻止。

5. 核对一致后运行激活等待；需要更快检查时可加 `--trigger-check`（只是触发 CF 优先检查队列，不代表立即 `active`；单次运行内每个 pending 域名最多触发一次；等待超时汇总也会提示加该参数重试）：

   ```shell
   python $pys/wp_site_stage.py activation --cf-config /path/to/cf_config.csv --cf-account account2 --table /path/to/table.csv --trigger-check
   ```

6. 激活后如需补配邮箱转发或复核配置，对已激活 zone 运行 `cf-provision`，或重跑完整部署；完整部署对已存在 zone 与 DNS 采用幂等复用逻辑。手动待办汇总会直接打印带当前账号/主表路径的后续命令示例。

混合批次处理：

- 同一批表中同时存在已接入 API 域名商与无 API 域名商时，直接运行完整部署或 `wp_site_stage.py ns`：已接入域名按 API 结果记为 `updated`/`unchanged`/`unverified`，其余域名记为 `manual`，不会中断批次；结果 CSV 与自动生成的 `manual-ns.csv` 区分原因，汇总按注册商分组；
- 若整批没有任何可用 API 域名商配置，完整部署会在预检阶段报错并列出本表注册商，提示改用 `--skip-ns` 继续或运行 `ns --ns-table ... --table ...` 生成带原因的手动待办；独立 `ns` 阶段不会中断，会将全部域名标为 `manual`；
- 也可以拆成两个域名表分别处理，或整批使用 `--skip-ns` 后全部人工修改；
- 不要把 `manual` 当作失败；它表示需要用户手动完成，自动生成的 `manual-ns.csv` 即逐域名待办清单。使用 `--no-wait` 时仍有 manual/pending 也可能退出码为 0，请同时查看汇总与结果 CSV。

## 当前灵活性与实现情况

| 维度 | 原有设计与限制 | 本次梳理与改进 | 仍然存在的边界 |
| --- | --- | --- | --- |
| 阶段拆分 | `pipeline.py` 按完整流程编排，用 `--skip-*` 跳过阶段；部分阶段依赖前序上下文（如激活等待需要 CF 上下文） | 新增 `wp_site_stage.py`，提供 `cf-zone-dns`、`cf-remove-moved`、`ns`、`cf-provision`、`bt`、`routes`、`nginx`、`activation` 独立子命令，只要求本阶段输入 | 完整部署入口仍保留原编排；某些配置校验仍偏保守；旧独立脚本未合并 |
| 域名商接入 | NS 阶段硬编码 Spaceship，未配置 Spaceship 时需 `--skip-ns`；只读/多域名商场景没有统一入口 | 新增 `registrars` 适配层与内置适配器：Spaceship、Hostinger、NameSilo、OpenProvider、Ultahost、Wix；支持配置复用 `domain_accounts`、账号级限速/熔断、当前 NS 未知与写后回读/未确认语义；未接入域名商可解析为 manual 并区分子类原因 | Wix 仅支持恰好 2 个 NS，当前 NS 与 `GET` 回读仍 403、按写入响应回显确认；Truehost、西部数码暂缓接入；GoDaddy、Namecheap、阿里云等其他域名商需按约定新增适配器 |
| NS 阶段输入输出 | 只能消费 CF 内存状态；手动任务与自动更新混在一起 | `ns` 子命令支持 NS 表与结果 CSV 回灌、`--dry-run`、`--offset/--limit`；结果新增 `registrar`、`ns_provider`、`ns_manual_reason`；自动生成 `<结果名>-manual-ns.csv` 并在汇总输出原因分组与后续命令；区分 `updated`/`unchanged`/`would-update`/`blocked`/`unverified`/`manual`/`error` | 旧 `spaceship_api/update_nameservers.py` 未修改，仍不跳过一致 NS；Truehost、西部数码尚未接入适配器，仅按 manual 处理 |
| DNSSEC 处理 | 仅文档提示人工先关闭 DNSSEC，无 API 操作 | 新增 `dnssec` 独立阶段与 OpenProvider 读取/幂等关闭/回读；`ns` 阶段门禁阻止未知或启用状态，支持 `--allow-dnssec-risk` 显式放行；结果 CSV 新增 `dnssec_*` 字段 | 仅 OpenProvider 支持；不重新开启或编辑 DNSKEY；关闭后等待 DS 缓存过期需人工/另行安排；真实写入未实测 |
| 幂等与失败处理 | CF zone/DNS 与宝塔已做复用/预查；单域名失败不阻断批次 | 适配器查询错误不再被当成“未归属”从而误标手动；只读能力与错误分别处理 | 证书签发状态仍需人工等待；跨 CF 账号迁移未自动化 |
| 状态核对 | 只看部署结果或 zone `active` 容易把“NS 已生效”误当成“DNS/邮箱已配置”；各账号其它 zone 与清单外域名没有统一核对入口 | `cf-status` 只读核对 zone/NS/公共 NS/注册商 NS/DNS/邮箱模式与托管前缀规则/功能开关，并对同域转发循环告警；`active` 不等于已配置的边界写入文档；已知误报（MX 末尾点、分段 DKIM TXT、缺失 `speed_brain`）已修正 | `cf-status` 无检查深度分档，只遍历主表域名，不自动发现其它账号未入表的 active zone；不校验 `@`/`www` A/AAAA 期望 IP，邮箱配置核对不发收测试邮件，公共 DNS 只查 NS 不查 MX/SPF/DKIM；外部清单需先补进主表再核对 |
| 日志、并发、结果 | 完整部署支持分阶段线程池、日志文件与结果 CSV | 独立阶段复用同一日志、进度、结果 CSV 与退出码约定；NS 更新可单独 `--dry-run` 预览；部署记录可在完整部署与独立阶段间共享成功状态 | 阶段之间仍以 NS 表/结果 CSV 交接输入输出；部署记录只缓存本机成功状态与参数指纹，不替代远端状态核对；日志文件建议放 `deploy_results/logs/` 等专门目录 |
| 待部署表来源 | 需要从表格手工选中区域或复制子表作为主表 | 新增 `wp_site_feishu.py`：按 `部署状态=待部署` 拉取飞书子表生成快照、按服务器拆分并分组部署，部署结果可回写状态与摘要 | 需自建应用编辑权限与目标表格列；首版单轮由负责人单人触发，未实现领取状态/本机锁；站点数据仍由服务器侧部署 |
| 文档组织 | 文档分散在多份 README，域名商接入与阶段独立执行缺少统一入口 | 新增本总览与 [域名商适配器开发约定](wp_site_deploy/registrars/README.md)，并更新相关 README 的交叉链接 | 旧文档中的示例仍以完整部署为主，后续可按需补充独立阶段示例 |

后续可按收益排序考虑的改进：

- 按实际使用情况为更多域名商补充适配器，并继续验证 Wix 等真实账号的 NS 写入与多页资产发现；
- 将旧独立脚本的脚本级功能差异标注弃用条件或在确认后统一到新入口（需用户确认后再决定去留）；
- 为独立阶段提供从结果 CSV 恢复上下文的便捷参数，减少手工拼接多个阶段输出；
- 增加证书签发状态查询与长期延迟场景的辅助诊断（当前不在自动化范围内）。
