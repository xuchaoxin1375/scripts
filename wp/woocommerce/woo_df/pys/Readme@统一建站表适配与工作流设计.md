[toc]

## 背景与目标

过去批量建站存在多套表格读取方式：Python 的 `wp_site_deploy` 只接受旧 `table.conf` 列位置或固定英文表头 CSV；PowerShell 本地建站使用 `Get-DomainUserDictFromTableLite` 按空白和固定列位置解析。实际使用的中文表头表格从 Excel 复制而来，通常是 Tab 分隔的 TSV，表头还可能包含单元格内换行，语义相同的列在不同版本中列名也会变化。按旧逻辑直接读取会发生列错位：注册商被当成人员、数据采集员被当成模板，标题和插件标记丢失。现在统一为中文表头主表，旧格式解析分支已移除，不再兼容旧格式。

本设计要解决的是**一份人工维护的中文表驱动全链路批量建站**：

- 人工主表使用稳定列语义的中文表头，允许从 Excel 复制为 TSV，也允许 Excel 或 VSCode 插件保存为逗号 CSV；
- 表格解析、表头别名、字段校验与服务器解析集中在一个统一适配层，Python 线上部署、独立阶段入口和 PowerShell 本地建站共用同一套结果；
- 各消费入口显式接收 `--table`，不再依赖桌面固定文件名，避免实际批次（如数百行）与样例文件（如数行）混用；
- 预检在任何联网或远端写入前完成，并且不修改人工主表。

**非目标**：

- 不实现同批多服务器混合部署；同一张表内服务器 IP 必须一致，多服务器场景按服务器拆表执行；
- 不在线上空站阶段写入网站标题或删除站点插件；网站标题和插件移除属于本地建站阶段；
- 不新增域名商 API 适配器，不改变 DNSSEC 与 NS 更新语义；
- 不直接读取 `.xlsx` 工作簿；用户通过 Excel 复制 TSV 或另存 CSV UTF-8 作为输入；
- 不改变 Cloudflare、宝塔、反代与结果 CSV 的既有阶段职责。

## 统一主表规范

### 列语义与映射

主表允许的规范列如下；除 `域名` 外，其余列在结构解析阶段可缺省，但对应阶段执行前会检查自己需要的字段。

| 规范列名 | 内部字段 | 用途 | 规则 |
| --- | --- | --- | --- |
| `域名` | `domain` | 全链路 | 必需；兼容 URL 与裸域名，归一化为完整主机名并保留 `co.uk` 等多级后缀；重复域名报错 |
| `注册商` | `registrar` | NS 阶段提示 | 可空；按别名映射为适配器标识，如 `飞船` 与 `spaceship` 映射为 `spaceship`；空值表示无提示，走自动识别 |
| `CF账号` | `cf_account` | CF 查询与写入账号 | 可空，也可整列缺省；填 `cf_config` 中的账号名，非空时优先于 `--cf-account`，空值使用默认账号（部署/阶段为 `--cf-account`，默认 `account1`；`cf-status` 在未指定时还可使用环境变量凭据）；未知账号名在预检或联网写入前报错 |
| `数据采集员` | `user` | 线上宝塔目录、结果记录 | 人员名；通过人员映射 JSON 转换为站点目录名；空值与未映射人员保持既有警告语义 |
| `模板` | `template` | 本地建站 | 本地模板目录名；线上部署不使用；本地建站要求非空且模板存在 |
| `网站标题` | `title` | 本地建站 | 空值在本地建站视图中归一化为域名；非空时使用填写值 |
| `限制品类等级` | `remove_mall` | 本地建站 | 允许空白、`0`、`1`；`1` 表示移除 `mallpay` 与 `xpaid_pay`，`0` 与空白表示不移除；其他值报错 |
| `服务器` | `server_ip` / `ip` | 线上目标服务器；使用独立反代时也是 `routes.map` 后端目标 | 值为 IP 或 `server_config.json` 中的服务器名称；映射为服务器名，并把解析后的服务器 IP 作为 `routes.map` 后端目标（直接后端批次配合 `--skip-routes` 不执行 routes）；线上批次要求所有行指向同一服务器 |

表头别名采用内置映射加可选 JSON 配置覆盖的方式：

- 归一化表头时去除 BOM、首尾空白，合并连续的空白与换行；例如带换行的 `mallpay/xpaid品类限制移除插件2` 与 `限制品类等级` 都映射到 `remove_mall`；
- 内置常见中文表头别名，并保留少量英文表头别名（如 `domain`、`user`、`template`）方便配置；旧英文表头 CSV 文件本身不再作为受支持格式；
- 可选配置默认查找 `deploy_configs/site_table.json`，或通过 `--table-config /path/to/site_table.json` 指定，结构为 `columns` 与 `registrars` 两个映射表；内置别名始终存在，配置文件用于补充或覆盖；模板见 `deploy_configs_templates/site_table.json`；
- 域名商别名默认内置 `飞船 -> spaceship`、`spaceship -> spaceship`、`ultahost -> ultahost` 等，未知别名在预检时报错并列出可用别名；
- 未知列、空列名、重复列名直接报错，不静默忽略，避免列继续错位。

### 编码、分隔符与解析

- 文本优先按 UTF-8 解码，兼容带 BOM 文件；严格 UTF-8 解码失败时回退 `GB18030` 并输出警告；
- 不按扩展名判断格式，因为 `.csv` 文件也可能是 TSV；根据首个有效记录尝试 Tab 与逗号两种分隔符，选择能解析出多列且能映射到已知列的一种；两种都不可行时报错，要求另存为标准 CSV 或 TSV；
- 使用标准 CSV 引号规则解析，支持表头与数据单元格中的换行、双引号转义和空行跳过；
- 数据行字段数多于表头列数时报错并给出行号；字段数少于表头列数时缺少的尾部字段按空值处理；
- 新工作流入口只接受统一中文主表；检测到旧的无表头 `table.conf`、旧 `table-old.conf`、固定英文表头 CSV 或旧 `--provision` CSV 时直接报错，并提示改用中文主表。旧格式解析函数已移除，仓库不再保留旧格式兼容分支。

### 预检与校验边界

- 结构校验：必需列、未知列、重复列名、空域名、非法域名、重复域名、非法 `remove_mall` 值、非法服务器地址；
- 运行上下文校验由统一预检与各阶段预检完成：服务器地址可映射到 `server_config.json` 中的服务器且全表一致、本地模板存在、人员映射未命中警告、要求数据库写入的标题内容检查；
- `CF账号` 列的结构解析只做去空白；账号名是否存在由 CF 阶段预检校验（`wp_site_table.py validate --cf-config` 可选预检，各 CF 阶段在联网写入/查询前统一校验）；`CF账号` 只接受配置中的账号名，不接受邮箱或序号，空白行按默认账号处理；
- 线上完整部署或需要目标服务器的阶段必须能解析出唯一服务器；同一张表出现多个服务器地址时直接报错并提示拆表，不做隐式分组；
- 显式 `--server` 与主表解析出的服务器不一致时，在预检和任何写入前报错；
- 注册商别名在预检阶段解析；独立 `ns` 与 `dnssec` 阶段读取 NS 表时没有主表提示，继续按现有配置顺序自动识别，不因缺少主表而失败。

## 工作机制

核心数据流如下：主表首先经过只读适配层，任何解析错误都在联网前返回给用户；通过校验后得到统一内部模型，再分别交付 Python 线上部署与 PowerShell 本地建站两个消费者。线上与本地共享同一份解析结果，而不是各自维护一套列位置识别逻辑。

```mermaid
flowchart LR
    A["中文主表<br/>CSV / TSV"] --> B["统一适配层<br/>别名 · 校验 · 服务器解析"]
    B --> C["统一行模型"]
    C --> D["线上部署<br/>表驱动 server 与 registrar 提示"]
    C --> E["本地建站<br/>JSON 工作副本"]
```

**线上部署**：

- `wp_site_deploy` 完整流程与 `wp_site_stage.py` 的表格类阶段统一调用适配层；`--table` 成为必填参数；
- 表格解析出的服务器 IP 或名称通过 `server_config.json` 映射为服务器名；`--server` 可省略并由主表推导，显式提供时必须与主表一致；
- 表格的 `ip` 继续作为 `routes.map` 后端目标（使用独立反代时）；Cloudflare DNS 仍使用解析后服务器的 `ip_reverse`（缺省回退 `ip`）；`ip_reverse` 也可以等于目标服务器 `ip`，表示目标服务器直接作为后端/回源服务器，此时不需要 `vps.vps_set` 条目，完整部署用 `--skip-routes` 跳过反代路由；
- `registrar` 提示传入 NS 阶段的域名状态；引擎在尝试域名商时先尝试提示对应的已配置适配器，未命中或查询报错时继续按现有配置顺序尝试其他适配器，最终命中结果以实际归属为准，不因表内标签过时阻断批次；独立阶段没有提示时保持原有顺序。

**本地建站**：

- PowerShell 不重复实现中文表头解析。`Get-DomainUserDictFromTableLite` 改为调用 Python 适配层的只读导出子命令，读取统一 JSON 工作副本，再把字段映射回现有调用方使用的大小写不敏感键；
- `Deploy-WpSitesLocal` 不再原地改写输入表，删除对源文件的规范化写回；从适配层读取行后使用 `domain`、`template`、`title`（空白已替换为域名）、`remove_mall` 与 `user`；
- `remove_mall` 为真时沿用现有逻辑删除 `wp-content/plugins/mallpay` 与 `xpaid_pay`；
- `Remove-WpSitesLocal`、`Get-DomainRoutesMaps` 等通过 `Get-DomainUserDictFromTableLite` 读取域的辅助命令自动获得统一解析能力。

## 入口与模块改动范围

新增 `pys/wp_site_table.py` 作为适配层命令行入口，只负责只读预检与导出：

- `validate --table /path/to/table.csv [--server-config /path/to/server_config.json] [--team-json /path/to/SpiderTeam.json] [--templates-dir /path/to/wp_sites_templates] [--cf-config /path/to/cf_config.json] [--table-config /path/to/site_table.json]`：输出解析后的行数、服务器映射、各注册商计数、CF账号计数与警告/逐行错误；表内含 CF账号 且未传 `--cf-config` 时尝试自动发现默认配置，找不到仅警告并跳过账号校验；无错误退出码 `0`，有错误退出码 `1`；
- `export --table /path/to/table.csv --format json --output /path/to/table.normalized.json`：输出统一模型 JSON（含 `cf_account` 字段），供 PowerShell 本地建站和后续阶段消费；输出路径由调用方决定，不覆盖主表；
- 模块归属放在 `wp_site_deploy` 包内；`parse_domain_table(...)` 作为唯一解析入口，只接受中文主表，旧格式直接报错；旧格式解析函数已移除。

主要触及位置：

- [wp_site_deploy/models.py](wp_site_deploy/models.py)：`DomainRow` 增加 `registrar`、`cf_account`、`title`、`remove_mall`；`ZoneState` 增加注册商提示、`cf_account`（实际/目标 CF 账号）、NS 手动原因字段；结果 CSV 增加 `registrar`、`cf_account` 与 `ns_manual_reason`，存在 manual 行时自动生成 `<结果名>-manual-ns.csv` 待办；主表内置 `西部数码`/`Wix`/`Truehost` 等未接入注册商别名（仅用于 manual 待办，不代表接入 API），未知名称仍可在 `site_table.json` 的 `registrars` 中映射；
- `wp_site_deploy/site_table.py`、`tables.py`：编码与分隔符识别、表头别名、别名配置、逐行校验；旧格式只做检测并直接拒绝，不再保留解析分支；
- `wp_site_deploy/paths.py`、`cli.py`、`stage_cli.py`、`options.py`：`--table` 改为必填；`--server` 可省略并由主表推导；表格类阶段统一解析与一致性检查；
- `wp_site_deploy/config.py`：根据服务器 IP 或服务器名在 `server_config.json` 中解析唯一服务器，并校验显式 `--server` 一致性；
- `wp_site_deploy/pipeline.py`、`wp_site_deploy/registrars/engine.py`：把 `registrar` 提示传入 NS 阶段，按提示优先、失败回退的顺序调用适配器；
- `cf_batch_activate.py` 的 `--domains` 复用统一解析入口，仅接受统一中文主表，不再兼容旧 `.conf`/`.txt`、旧英文 CSV 或旧 `--provision` CSV；`cloudflare_dns_tool.py --provision` 的域名配置表是独立配置输入，不属于统一建站主表；
- `PS/Web/Web.psm1` 的 `Get-DomainUserDictFromTableLite`、[PS/WordPress/WordPress.psm1](../../../../PS/WordPress/WordPress.psm1) 的 `Deploy-WpSitesLocal` 与相关帮助文档：改为使用适配层导出的 JSON，删除原地写回主表逻辑；
- PowerShell 包装 `Deploy-WpSitesOnline`：`-FromTable` 显式传入，`-HostName` 可省略或作为一致性校验；文档与示例同步更新；
- 配置模板新增 `deploy_configs_templates/site_table.json` 作为可选别名配置骨架；用户真实别名配置留在本地 `deploy_configs/`，不提交仓库；
- 文档更新：[批量建站总览](Readme@批量建站总览.md)、[wp_site_deploy 部署说明](wp_site_deploy/README.md)、[建站命令行说明](Readme@建站命令行说明.md) 与 [本地建站环境依赖和流程说明](Readme@本地建站环境依赖和流程说明.md) 写明中文主表规范、显式路径、服务器与注册商语义。

## 关键决策与替代方案

| 决策 | 选择 | 替代方案与取舍 |
| --- | --- | --- |
| 解析实现位置 | Python 统一适配层，一份实现服务 Python 与 PowerShell | PowerShell 重写一套解析会随表头别名、分隔符处理漂移；只在转换脚本生成派生文件则与“主表直接驱动”目标不符，JSON 仅作为跨语言内部边界 |
| 主表格式 | 中文表头，兼容 Tab/逗号，表头别名可配置 | 固定英文表头最省解析逻辑，但牺牲现有录入习惯；严格精确表头无法容忍已观察到的列名变化 |
| 默认路径 | 所有消费者显式传入表格路径 | 保留桌面默认路径省一次参数，但容易把样例表或旧批次当实际批次执行 |
| 服务器列 | 作为批次目标服务器并映射 `server_config` | 仅当反代后端 IP 会让目标服务器仍需手填，且与表格语义不一致；同批多服务器分组执行改动面更大，先明确禁止混合 |
| 注册商列 | 可配置别名，NS 阶段优先尝试并允许回退 | 作为严格限定会在表内标签过时时误报失败；完全不用则失去减少无效查询的机会 |
| CF账号列 | 可选账号名；非空行按表列账号查询/写入，空白行用 `--cf-account`/默认/环境变量规则；未知账号在联网前报错 | 只靠命令行单账号无法在同一张表跟踪多账号；若接受邮箱/序号/自由文本会引入歧义与拼写风险，因此仅接受配置账号名并保持整列可缺省兼容旧表 |
| 标题空白 | 本地建站使用域名作为标题 | 保留模板原标题不改变模板内容，但与确认的“空白时用域名作标题”不一致；强制报错增加录入负担 |
| 插件标记 | `1` 移除，`0` 与空白不移除 | 保留三态需要模板侧默认策略，当前无对应配置来源；线上阶段删除插件无意义，因为线上先建空站 |

## 失败处理、回滚与数据安全

- **写入边界**：表格解析与预检在任何 Cloudflare、域名商、SSH、宝塔或本地站点文件写入前完成；失败时不产生外部修改；
- **不修改主表**：本地建站删除对输入文件的原地规范化写回；导出的 JSON 写到临时目录或调用方指定路径；主表只被人和编辑器修改；
- **主表错误可定位**：解析错误包含表头列名、行号和原因；多条错误合并输出并截断后续明细，退出码非零；
- **服务器冲突**：表内多服务器、服务器无法映射、显式 `--server` 不一致均在写入前中止；所有阶段共享同一解析结果，避免部分阶段跑在错误服务器上；
- **回滚**：本设计不迁移或删除用户数据，也不改写现有结果 CSV 与远端配置；代码回滚后旧读取逻辑仍可运行；别名配置缺失时回退内置映射，删除可选配置文件不会影响已有主表读取；
- **兼容边界**：不兼容旧无表头表、旧英文 CSV 与旧 provision CSV；检测到旧格式时直接报错并提示转换，旧格式解析函数与兼容分支已移除。

## 验证计划

- Python 离线单元测试覆盖：带引号换行/CRLF/BOM 的中文 TSV、中文逗号 CSV、自动分隔符识别、表头别名与换行归一化、可配置注册商别名、空白标题归一化为域名、插件标记三态、非法列/重复域名/非法服务器/多服务器表、`--server` 冲突、旧无表头表/旧英文 CSV/旧 provision CSV 被拒绝；
- 域名商引擎测试覆盖：注册商提示命中优先、提示未命中回退其他适配器、提示对应适配器报错后继续尝试、无提示保持原顺序；
- CLI 测试覆盖：完整部署与各阶段 `--table` 必填、`--server` 可由主表推导、`--local-debug` 只读计划、预检命令退出码与错误输出；
- PowerShell 适配验证：用合成中文表运行 `wp_site_table.py export`，确认 `Get-DomainUserDictFromTableLite` 字段映射、`Deploy-WpSitesLocal` 读取工作副本且不修改输入文件；
- 全量离线测试与 `ruff`、`pyright` 检查；真实账号的 Cloudflare、域名商与宝塔写入不在本轮自动化验证范围，先用实际主表运行只读 `validate` 与 `--local-debug` 核对服务器、注册商和行数；
- 验收前使用合成数据覆盖成功与失败路径，不在仓库提交任何真实域名、服务器 IP、人员映射或账号配置。
