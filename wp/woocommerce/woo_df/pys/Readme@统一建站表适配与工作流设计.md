[toc]

## 背景与目标

过去批量建站存在多套表格读取方式：Python 的 `wp_site_deploy` 只接受旧 `table.conf` 列位置或固定英文表头 CSV；PowerShell 本地建站使用 `Get-DomainUserDictFromTableLite` 按空白和固定列位置解析。实际使用的主表从 Excel 复制或另存而来，通常是 Tab 分隔的 TSV 或逗号 CSV，表头可能包含单元格内换行、大小写差异和额外备注列。按旧逻辑直接读取会发生列错位：注册商被当成人员、数据采集员被当成模板，标题和插件标记丢失。

为降低 Excel 读写中文表头时的潜在乱码与跨工具识别问题，统一主表改为**默认使用英文表头**，同时保留中文表头兼容，并容忍多余列与列顺序变化：

- 主表默认使用稳定英文列名 `domain`、`registrar`、`registrar_account`、`email_prefixes`、`cf_account`、`user`、`template`、`title`、`remove_mall`、`server` 与 `reverse_server`，允许从 Excel 复制为 TSV，也允许 Excel 或 VSCode 插件保存为逗号 CSV；`registrar_account`（`注册商账号参考`）为可选列，用于在匹配的适配器中优先定位注册商账号；`email_prefixes`（`邮箱前缀`）为可选列，用于配置站点域名邮箱前缀白名单；
- 继续兼容已有中文表头、常见别名与历史英文表头，已有中文主表无需一次性迁移；表格解析、表头匹配、字段校验与服务器地址解析集中在一个统一适配层，Python 线上部署、独立阶段入口和 PowerShell 本地建站共用同一套结果；
- 按表头名映射逻辑列，列顺序调整、插入额外列或空表头列不影响读取，未识别列忽略并给出警告；
- `server` 与 `reverse_server` 支持从 `A(192.0.2.20)`、`A192.0.2.20`、`1(192.0.2.20)` 等带修饰噪音的值中提取唯一 IP；
- 各消费入口显式接收 `--table`，不再依赖桌面固定文件名，避免实际批次（如数百行）与样例文件（如数行）混用；
- 预检在任何联网或远端写入前完成，并且不修改人工主表。

**非目标**：

- 不实现完整部署流水线 `wp_site_deploy.py` 的自动分服务器调度，也不支持同一域名部署到多台服务器；同一张表可按行填写不同后端服务器，由核心独立阶段按服务器分组执行（`bt`、`bt-server`、`nginx`、`routes`、`cf-zone-dns`、`cf-provision`），`reverse_server` 列允许按行不同（基础方案或不同独立反代）；
- 不在线上空站阶段写入网站标题或删除站点插件；网站标题和插件移除属于本地建站阶段；
- 不新增域名商 API 适配器，不改变 DNSSEC 与 NS 更新语义；
- 不直接读取 `.xlsx` 工作簿；用户通过 Excel 复制 TSV 或另存 CSV UTF-8 作为输入；
- 不改变 Cloudflare、宝塔、反代与结果 CSV 的阶段职责分工；仅将入口目标改为按行解析并按反代分组执行 routes。

## 统一主表规范

### 默认列名与兼容别名

主表允许的规范列如下；除 `domain` 外，其余列在结构解析阶段可缺省，但对应阶段执行前会检查自己需要的字段。默认模板见 [sites_template.csv](../../../../Config/deploy_configs_templates/sites_template.csv)，使用英文表头并以 UTF-8 BOM 保存，便于 Excel 直接打开。

| 默认英文列名 | 兼容中文表头（示例） | 内部字段 | 用途与规则 |
| --- | --- | --- | --- |
| `domain` | `域名`、`站点域名`、`主域名` | `domain` | 必需；兼容 URL 与裸域名，归一化为完整主机名并保留 `co.uk` 等多级后缀；重复域名报错 |
| `registrar` | `注册商`、`域名商` | `registrar` | 可空；按别名映射为适配器标识，如 `飞船` 与 `spaceship` 映射为 `spaceship`；空值表示无提示，走自动识别 |
| `registrar_account` | `注册商账号参考`、`注册商账号`、`账号参考` | `registrar_account` | 可空；适配器配置中的账号标签，用于优先定位域名归属账号；当前 NameSilo 会按该账号直接查询域名信息，不先拉取全部账号的域名列表，未命中时回退完整查找；其它适配器暂忽略该提示 |
| `email_prefixes` | `邮箱前缀`、`邮箱白名单前缀`、`邮件前缀` | `email_prefixes` | 可空；逗号/分号/空白分隔的邮箱本地部分（如 `support,contact`），只允许小写字母开头及字母、数字、`.`、`_`、`+`、`-`，最长 64 字符、最多 200 个；非空表示该域名仅接收这些前缀并禁用 catch-all；显式写 `catch-all`、`all` 或 `*` 表示该行明确切回 catch-all；空白且未显式配置时回退到默认邮箱前缀配置或 catch-all |
| `cf_account` | `CF账号`、`Cloudflare账号`、`CF账户` | `cf_account` | 可空，也可整列缺省；填 `cf_config` 中的账号名，非空时优先于 `--cf-account`，空值使用默认账号（部署/阶段为 `--cf-account`，默认 `account1`；`cf-status` 在未指定时还可使用环境变量凭据）；未知账号名在预检或联网写入前报错 |
| `user` | `数据采集员`、`采集员`、`人员`、`用户名` | `user` | 人员名；通过人员映射 JSON 转换为站点目录名；空值与未映射人员保持既有警告语义 |
| `template` | `模板`、`模板名`、`模板代号` | `template` | 本地模板目录名；线上部署不使用；本地建站要求非空且模板存在 |
| `title` | `网站标题`、`站点标题`、`标题`、`site_title` | `title` | 本地建站使用；空值在本地建站视图中归一化为域名；非空时使用填写值 |
| `remove_mall` | `限制品类等级`、`mallpay/xpaid品类限制移除插件2`、`插件移除` | `remove_mall` | 本地建站使用；允许空白、`0`、`1`；`1` 表示移除 `mallpay` 与 `xpaid_pay`，`0` 与空白表示不移除；其他值报错 |
| `server` | `服务器`、`服务器IP`、`服务器地址`、`server_ip`、`backend_ip`、`ip` | `server` / `ip` | 线上后端服务器（宝塔、目标机 nginx）；增强反代时也是 `routes.map` 后端目标；值为 IP、带修饰噪音的 IP 值或 `server_config.json` 中的服务器名称；每行映射为该行所属服务器并写入对应 IP；独立阶段支持同一张表混排多台服务器并按服务器分组执行，完整部署仍要求单服务器 |
| `reverse_server` | `反代服务器`、`反向代理服务器`、`反代`、`reverse_server`、`reverse-proxy` | `reverse_server` | 可选；每行 Cloudflare 入口目标；可空（留空沿用服务器 `ip_reverse`，缺省回退 `ip`）；可填 `servers` 名称/IP 或 `vps.vps_set` 条目名/其 `ips` 中的 IP；解析结果等于后端 IP 时为基础方案，不同时为增强反代（显式指定独立反代须在 `vps.vps_set` 匹配到配置）；允许按行混用基础方案与不同独立反代 |

表头匹配采用归一化后的名称映射，而不是固定列位置：

- 归一化表头时统一全角与半角字符（Unicode NFKC），去除 BOM、首尾空白、全部空白、下划线与连字符，并忽略大小写；因此 `Domain`、`domain`、`CF-Account`、`cf_account`、`Server IP`、`reverse-server` 等写法都能映射；
- 保留中文表头别名，例如带换行的 `mallpay/xpaid品类限制移除插件2` 与 `限制品类等级` 都映射到 `remove_mall`；
- 可选配置文件用于补充或覆盖表头别名、域名商别名，内置别名始终存在；配置格式、加载优先级与校验见下文“表头与域名商别名配置”；
- 域名商别名默认内置 `飞船 -> spaceship`、`spaceship -> spaceship`、`ultahost -> ultahost`、`wix -> wix` 等，未知别名在预检时报错并列出可用别名；
- 列顺序无关；未识别列与空表头列会被忽略并输出警告（列出被忽略的列名），不阻断读取；
- 同一逻辑列出现多个表头（例如 `domain` 与 `域名`、`server` 与 `backend_ip` 并存）属于语义歧义，直接报错；缺少 `domain` 列报错。

### 表头与域名商别名配置

`site_table.json` 用于在内置别名之外补充或覆盖表头与域名商别名，顶层只允许 `columns` 与 `registrars` 两个可选对象：

| 字段 | 结构 | 规则 |
| --- | --- | --- |
| `columns` | `{"表头文本": "规范字段"}` | 键按与表头相同的归一化规则匹配（NFKC、去 BOM/空白/下划线/连字符、小写）；值必须是 `domain`、`registrar`、`registrar_account`、`email_prefixes`、`cf_account`、`user`、`template`、`title`、`remove_mall`、`server`、`reverse_server` 之一；可覆盖内置别名 |
| `registrars` | `{"注册商别名": "适配器标识"}` | 别名去空白并小写后匹配；值必须匹配 `^[a-z][a-z0-9_-]*$`；可覆盖内置别名，内置常用注册商继续生效 |

配置示例（只写需要补充或覆盖的项，未列出的内置别名继续生效；文件使用 UTF-8，可带 BOM）：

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

- **校验规则**：顶层出现未知字段、`columns` 或 `registrars` 不是对象、空键、`columns` 值不是规范字段、`columns` 键归一化后重复、`registrars` 值不符合标识格式、`registrars` 别名归一化后重复时直接报 `ConfigError`，不静默跳过；
- **加载优先级**（高到低）：命令行 `--table-config PATH` 或 PowerShell `-TableConfig PATH`（显式路径必须存在）；`deploy_defaults.json` 的 `paths.table_config`（相对该 JSON 所在目录解析，完整部署、`wp_site_stage.py`、`wp_site_local.py`、`wp_site_table.py` 支持）；自动查找 `deploy_configs/site_table.json`（存在才加载）；内置英文与中文别名；
- **旧独立脚本边界**：`cf_batch_activate.py` 与 `Invoke-CFBatchActivate` 支持 `--table-config` / `-TableConfig` 与自动查找 `deploy_configs/site_table.json`，不读取 `deploy_defaults.json`；
- **PowerShell 包装同步**：`Get-DomainUserDictFromTableLite`、`Get-DomainRoutesMaps`、`Deploy-WpSitesLocal`、`Remove-WpSitesLocal`、`Confirm-WpEnvironment`、`Deploy-WpSitesOnline` 与 `Invoke-CFBatchActivate` 均透传 `-TableConfig`；其中 `Get-DomainUserDictFromTableLite` 还会把解析警告输出为 PowerShell 警告，结果记录包含 `cfAccount` 与 `reverseServer`；
- **模板与集中管理**：随仓库分发的通用配置模板位于 [Config/deploy_configs_templates](../../../../Config/deploy_configs_templates/README.md)（含 `site_table.json`、`sites_template.csv`、`deploy_defaults.json`、账号配置占位模板等）；本机可复制为 `deploy_configs/site_table.json`，或把多种模板集中在 `deploy_configs/templates/` 后按需复制到上级 `deploy_configs/`。真实凭据与个人配置不提交仓库。

### 编码、分隔符与解析

- 表格文本按 BOM（UTF-8/UTF-16/UTF-32）优先，其次严格 UTF-8，失败时回退 `GB18030`（`GB2312` 与 `GBK` 的超集，可直接读取中文区表格程序保存的 `GB2312`/`GBK` 文件）；非 UTF-8 回退、带 UTF-16/UTF-32 BOM 的 Unicode 文本（Excel “Unicode 文本”常见）均给出警告；BOM 与内容不符或全部编码均无法解码时报错，不用 `errors="replace"` 静默吞字符；推荐在 Excel 中另存为 CSV UTF-8，默认英文表头可进一步避免表头在转换过程中变成乱码后无法匹配；同一解码规则也用于 NS/结果 CSV、表头别名/部署默认参数/部署记录等 JSON 配置与本地 wp-config、robots、脚本配套文件；
- 不按扩展名判断格式，因为 `.csv` 文件也可能是 TSV；根据首个有效记录尝试 Tab 与逗号两种分隔符，选择能解析出多列且能映射到已知列的一种；两种都不可行时按旧无表头格式拒绝；
- 使用标准 CSV 引号规则解析，支持表头与数据单元格中的换行、双引号转义和空行跳过；
- 数据行字段数多于表头列数时：超出部分全为空值则忽略，存在非空值时报错并给出行号，提示检查分隔符或引号；字段数少于表头列数时缺少的尾部字段按空值处理；
- 只拒绝无表头的旧格式（如 `table.conf`、`table-old.conf`、`.txt` 首行不是表头）；旧英文表头 CSV 只要包含可识别列（至少包含 `domain`）就按统一主表映射读取，未识别列忽略并警告；不再保留按固定列位置解析的旧分支。

### 服务器与反代服务器值解析

`server` 与 `reverse_server` 使用同一套解析规则，先提取规范地址，再交给 `server_config.json` 映射或校验：

| 原始值示例 | 规范化结果 | 说明 |
| --- | --- | --- |
| `192.0.2.20` | `192.0.2.20`（IP） | 纯 IPv4 直接使用 |
| `2001:db8::1` 或 `[2001:db8::1]` | `2001:db8::1`（IP） | 纯 IPv6 或方括号形式 |
| `A(192.0.2.20)` | `192.0.2.20`（IP） | 提取括号内 IP，去掉 `A` 噪音 |
| `A192.0.2.20` | `192.0.2.20`（IP） | 直接提取连续 IP |
| `1(192.0.2.20)` | `192.0.2.20`（IP） | 提取编号括号中的 IP |
| `Ａ（192.0.2.20）` | `192.0.2.20`（IP） | 全角字符先归一化为半角 |
| `server2` | `server2`（名称） | 无 IP 时按服务器名称处理，与 `server_config.json` 的 `servers` 匹配 |

解析规则：

- 先对值做全角转半角与去空白；纯 IP 或 `[IPv6]` 直接归一化为标准 IP 文本；
- 值中带有修饰噪音时，提取其中唯一的合法 IPv4/IPv6 地址并返回规范 IP；同一地址重复出现不算冲突；
- 值中出现多个不同 IP 时报错，要求每行只保留一个服务器地址；出现非法 IPv4 形态（如 `999.1.1.1`、`1.2.3.4.5`）时报错，不把它当作服务器名称；
- 没有 IP 时按服务器名称规则 `[A-Za-z0-9][A-Za-z0-9_.-]*` 校验并小写化，再由 `server_config.json` 映射到服务器 IP；
- 同一张表的不同行可以指向不同后端服务器，由需要目标服务器的独立阶段按 `server_config.json` 逐行分组执行；同一 IP 的不同修饰写法（如 `A(192.0.2.20)` 与 `192.0.2.20`）归一化后相同，可以混用；完整部署入口遇到多服务器表仍明确报错并提示拆表或使用独立阶段。

### 兼容性矩阵

| 输入形态 | 处理行为 |
| --- | --- |
| 默认英文表头，任意列顺序 | 正常解析，无警告 |
| 英文表头大小写、空格、下划线或连字符变体 | 归一化后按别名匹配，例如 `CF-Account`、`Server IP` |
| 中文表头及历史别名（如 `域名`、`数据采集员`、`限制品类等级`） | 按内置中文别名映射，兼容现有中文主表 |
| GB2312/GBK/GB18030 保存的 CSV/TSV，或带 UTF-16/UTF-32 BOM 的 Excel Unicode 文本 | 自动按对应编码解码并警告一次，再按解码后的表头匹配；BOM 与内容不符时报错 |
| 新旧表头混合（如 `域名` + `server`） | 映射到同一逻辑列集合，正常解析 |
| 额外列、备注列、空表头列 | 忽略并在警告中列出列名，不影响读取与运行 |
| 重复语义列（如 `domain` 与 `域名`、`server` 与 `backend_ip` 并存） | 直接报错，避免取值来源不明确 |
| 旧英文表头 CSV（如 `domain,user,template,backend_ip,notes`） | 按统一别名映射读取，`notes` 等未识别列忽略并警告 |
| 旧 `--provision` CSV（如 `domain,ip,forward,security,ssl,Note`） | 含 `domain` 时可按统一主表读取，但 provision 专用列按额外列忽略；不要用它替代建站主表，缺失字段由对应阶段预检或运行提示 |
| 无表头 `table.conf`、`table-old.conf` 或 `.txt` | 直接拒绝并提示改用统一主表模板 |
| 带修饰噪音的服务器值（`A(203.0.113.10)`、`A203.0.113.10`、`1(203.0.113.10)` 等） | 提取唯一 IP，`ip` 字段写入规范化 IP，批内相同地址的不同写法视为一致 |

### 预检与校验边界

- 结构校验：必需列、重复语义列、空域名、非法域名、重复域名、非法 `remove_mall` 值、非法服务器地址、非法反代服务器地址与多 IP 歧义；未识别列与空表头列只产生警告；表格解析不再因 `server` 列出现多个不同值直接报错；
- 运行上下文校验由统一预检与各阶段预检完成：服务器地址逐行映射到 `server_config.json` 中的服务器，需要目标服务器的独立阶段按服务器分组并保持首次出现顺序；`reverse_server` 列按行解析入口目标（留空继承该行所属服务器的 `ip_reverse`，显式值匹配 `servers` 或 `vps.vps_set`，显式独立反代必须匹配到 `vps.vps_set` 配置，`vps.vps_set` 条目名含多个 IP 时报错要求填具体 IP），并校验所有入口目标 IP 与 DNS 记录类型兼容；本地模板存在、人员映射未命中警告、要求数据库写入的标题内容检查；
- `cf_account` 列的结构解析只做去空白；账号名是否存在由 CF 阶段预检校验（`wp_site_table.py validate --cf-config` 可选预检，各 CF 阶段在联网写入/查询前统一校验）；`cf_account` 只接受配置中的账号名，不接受邮箱或序号，空白行按默认账号处理；
- 核心独立阶段（`bt`、`bt-server`、`nginx`、`routes`、`cf-zone-dns`、`cf-provision`）支持同一张表混排多台后端服务器，按服务器分组执行；显式 `--server` 在多服务器表下作为服务器筛选器，仅处理该服务器行，未指定时处理全部分组；单服务器表显式传入不匹配值仍报错；完整部署流水线遇到多服务器表仍要求单服务器并明确报错，不做静默分组；
- 远端预检失败（SSH、宝塔连接、PHP 不可用）按服务器组隔离，只把失败组记为 `error`，其他服务器继续执行；本地表格/参数/配置错误仍在所有写入前中止；
- 注册商别名在预检阶段解析；独立 `ns` 与 `dnssec` 阶段读取 NS 表时没有主表提示，继续按现有配置顺序自动识别，不因缺少主表而失败。

## 工作机制

核心数据流如下：主表首先经过只读适配层，任何解析错误都在联网前返回给用户；通过校验后得到统一内部模型，再分别交付 Python 线上部署与 PowerShell 本地建站两个消费者。线上与本地共享同一份解析结果，而不是各自维护一套列位置识别逻辑。

```mermaid
flowchart LR
    A["统一建站主表<br/>默认英文表头<br/>兼容中文与额外列"] --> B["统一适配层<br/>表头别名 · 列映射 · 校验<br/>服务器 IP 提取"]
    B --> C["统一行模型"]
    C --> D["线上部署<br/>表驱动 server 与 registrar 提示"]
    C --> E["本地建站<br/>JSON 工作副本"]
```

**线上部署**：

- `wp_site_deploy` 完整流程与 `wp_site_stage.py` 的表格类阶段统一调用适配层；`--table` 成为必填参数；
- 表格解析出的服务器 IP 或名称通过 `server_config.json` 逐行映射为该行所属服务器；独立阶段支持多服务器表按服务器分组，`--server` 省略时处理全部分组、显式提供时筛选该服务器的行；完整部署与 `ledger --import-result` 仍要求单服务器表，单服务器表显式 `--server` 不匹配时报错；
- 每行入口目标按显式 `reverse_server` 列 > 所属服务器的 `servers.<name>.ip_reverse` > `servers.<name>.ip` 解析：入口 IP 等于该行后端 IP 时为基础方案（反代与后端合为一体，Cloudflare DNS 直接指向后端 IP，不生成、不上传 `routes.map`，也不需要 `vps.vps_set` 与 `--skip-routes`）；入口 IP 为独立反代时为增强方案（Cloudflare DNS 指向反代 IP，`routes.map` 以该行自己的后端 `ip` 为目标并按反代 IP 分组上传到 `vps.vps_set` 对应的反代服务器）；同一张表可按行混用两种模式、不同后端服务器与不同反代；
- Cloudflare DNS 按行写入各自入口目标 IP，`auto` 记录类型按每个目标 IP 判定；routes 单目标沿用 `--routes-map`，多目标在同目录派生 `<基名>.<反代IP>.conf`；基础方案自动跳过 routes，`--skip-routes` 保留为强制跳过开关；
- `registrar` 提示传入 NS 阶段的域名状态；引擎在尝试域名商时先尝试提示对应的已配置适配器，未命中或查询报错时继续按现有配置顺序尝试其他适配器，最终命中结果以实际归属为准，不因表内标签过时阻断批次；独立阶段没有提示时保持原有顺序。

**本地建站**：

- 本地建站主实现 `wp_site_local.py`（`wp_site_deploy/local/`）直接调用统一适配层，不原地改写输入表；使用 `domain`、`template`、`title`（空白已替换为域名）、`remove_mall` 与 `user`；
- `Deploy-WpSitesLocal` 等 PowerShell 命令已改为薄包装，不再重复实现表头解析或本地建站逻辑；仍保留的 PowerShell 辅助命令（如 `Get-DomainUserDictFromTableLite`、`Get-DomainRoutesMaps`）通过 Python 适配层导出 JSON 读取统一解析结果；
- `remove_mall` 为真时删除 `wp-content/plugins/mallpay` 与 `xpaid_pay`；
- `Remove-WpSitesLocal`、`Get-DomainRoutesMaps` 等通过 `Get-DomainUserDictFromTableLite` 读取域的辅助命令自动获得统一解析能力。

## 入口与模块改动范围

新增 `pys/wp_site_table.py` 作为适配层命令行入口，负责只读预检、导出、剩余差异与分批表生成：

- `validate --table /path/to/table.csv [--server-config /path/to/server_config.json] [--team-json /path/to/SpiderTeam.json] [--templates-dir /path/to/wp_sites_templates] [--cf-config /path/to/cf_config.csv] [--table-config /path/to/site_table.json]`：输出解析后的行数、服务器映射、反代目标摘要（基础方案与各独立反代及行数）、各注册商计数、CF账号计数与警告/逐行错误；校验显式反代配置与 `vps.vps_set` 匹配；表内含 `cf_account` 且未传 `--cf-config` 时尝试自动发现默认配置，找不到仅警告并跳过账号校验；无错误退出码 `0`，有错误退出码 `1`；
- `export --table /path/to/table.csv --format json --output /path/to/table.normalized.json`：输出统一模型 JSON（含 `registrar_account`、`email_prefixes`、`cf_account` 与 `reverse_server` 字段），供 PowerShell 本地建站和后续阶段消费；输出路径由调用方决定，不覆盖主表；
- `diff --table /path/to/table.csv --deployed /path/to/table.conf --output-dir /path/to/waves [--cf-account account2] [--fill-server IP] [--fill-reverse-ip IP] [--batch-size 50] [--manual-account REGISTRAR:ACCOUNT] [--force]`：先校验主表表头（缺少域名列立即报错并列出当前表头），按域名集合对比已部署表，写出剩余表与按 CF账号、可自动改 NS/需手动改 NS 分组的批次表，并保留 `注册商账号参考` 与 `邮箱前缀` 列供后续适配器定位账号及配置邮箱前缀；服务器与反代服务器空值只有显式 `--fill-server`/`--fill-reverse-ip` 才填充，否则保留并提示；输出文件已存在时默认报错且不写任何文件，`--force` 才覆盖；实现位于 [table_diff.py](wp_site_deploy/table_diff.py)；
- 模块归属放在 `wp_site_deploy` 包内；`parse_domain_table(...)` 作为唯一解析入口，默认英文表头并兼容中文别名；无表头旧格式直接报错，旧英文表头经统一映射读取。

主要触及位置：

- [wp_site_deploy/models.py](wp_site_deploy/models.py)：`DomainRow` 增加 `registrar`、`registrar_account`、`email_prefixes`、`email_prefixes_explicit`、`cf_account`、`title`、`remove_mall`、`reverse_server`、`reverse_ip` 与解析后的 `resolved_server`；新增 `ServerGroup` 表示按服务器聚合的行组，新增 `ReverseTarget` 表示按入口 IP 聚合的行组（含 `is_direct` 与可选 `VpsInfo`）；`ZoneState` 增加 `server`、注册商提示、`registrar_account`、邮箱前缀字段、`cf_account`（实际/目标 CF 账号）、NS 手动原因字段；结果 CSV 增加 `registrar`、`cf_account`、`ns_manual_reason` 与追加的 `server`，存在 manual 行时自动生成 `<结果名>-manual-ns.csv` 待办；主表内置 `西部数码`/`Truehost` 等未接入适配器的注册商别名（仅用于 manual 待办，不代表接入 API），未知名称仍可在 `site_table.json` 的 `registrars` 中映射；
- [wp_site_deploy/site_table.py](wp_site_deploy/site_table.py)、[wp_site_deploy/tables.py](wp_site_deploy/tables.py)：编码与分隔符识别、表头归一化与别名配置、多余列忽略与警告、逐行校验、服务器与反代服务器值 IP 提取；无表头旧格式只做检测并直接拒绝，不保留按位置解析的旧分支；
- [wp_site_deploy/paths.py](wp_site_deploy/paths.py)、[wp_site_deploy/cli.py](wp_site_deploy/cli.py)、[wp_site_deploy/stage_cli.py](wp_site_deploy/stage_cli.py)、[wp_site_deploy/options.py](wp_site_deploy/options.py)：`--table` 改为必填；单服务器表与完整部署可省略 `--server` 并由主表推导；核心独立阶段对多服务器表按服务器分组、`--server` 作为筛选器；表格类阶段统一解析与一致性检查；
- [wp_site_deploy/config.py](wp_site_deploy/config.py)：单服务器兼容入口 `resolve_site_server` 仍要求唯一后端服务器并校验显式 `--server`；新增 `resolve_server_groups` 逐行解析服务器并按首次出现顺序分组、`--server` 筛选与 `resolved_server`/`ip` 写回；新增 `resolve_reverse_targets_for_groups` 按行所属服务器解析入口目标，保留单服务器 `resolve_reverse_targets`、`validate_reverse_record_types`、`format_reverse_targets` 兼容入口；
- [wp_site_deploy/pipeline.py](wp_site_deploy/pipeline.py)、[wp_site_deploy/registrars/engine.py](wp_site_deploy/registrars/engine.py)：把 `registrar` 提示传入 NS 阶段，按提示优先、失败回退的顺序调用适配器；
- [cf_batch_activate.py](cf_batch_activate.py) 的 `--domains` 复用统一解析入口：无表头 `.conf`/`.txt` 直接报错；默认英文表头、中文别名、额外列忽略与旧英文表头映射均与主流程一致；`cloudflare_dns_tool.py --provision` 的域名配置表是独立配置输入，不属于统一建站主表；
- [PS/Web/Web.psm1](../../../../PS/Web/Web.psm1) 的 `Get-DomainUserDictFromTableLite` 保留为适配层 JSON 读取包装；[PS/WordPress/WordPress.psm1](../../../../PS/WordPress/WordPress.psm1) 的本地建站命令改为调用 Python `wp_site_local.py`，不再原地写回主表；
- PowerShell 包装 `Deploy-WpSitesOnline`：`-FromTable` 显式传入，`-HostName` 可省略或作为一致性校验；文档与示例同步更新；
- 配置模板 `Config/deploy_configs_templates/sites_template.csv` 改为默认英文表头（UTF-8 BOM），`Config/deploy_configs_templates/site_table.json` 作为可选别名配置骨架；用户真实别名配置留在本地 `deploy_configs/`，不提交仓库；
- 文档更新：[批量建站总览](Readme@批量建站总览.md)、[wp_site_deploy 部署说明](wp_site_deploy/README.md)、[建站命令行说明](Readme@建站命令行说明.md) 与 [本地建站环境依赖和流程说明](Readme@本地建站环境依赖和流程说明.md) 写明默认英文主表规范、中文兼容、额外列忽略、服务器值提取、显式路径、服务器与注册商语义。

## 关键决策与替代方案

| 决策 | 选择 | 替代方案与取舍 |
| --- | --- | --- |
| 解析实现位置 | Python 统一适配层，一份实现服务 Python 与 PowerShell | PowerShell 重写一套解析会随表头别名、分隔符处理漂移；只在转换脚本生成派生文件则与“主表直接驱动”目标不符，JSON 仅作为跨语言内部边界 |
| 主表默认表头 | 英文规范列名默认，中文与历史英文别名继续兼容，表头别名可配置 | 继续以中文表头为默认会让 Excel 编码与跨工具读写出问题概率更高；只接受固定英文会打断现有中文主表与已观察到的列名差异 |
| 多余列与列顺序 | 按表头名映射，列顺序无关；未识别列与空表头列忽略并警告 | 未知列直接报错会让带备注列或导出列的表格无法运行；静默忽略又不利于发现拼写错误，因此保留警告 |
| 服务器值格式 | 支持纯 IP 与带修饰噪音的值，提取唯一 IP 并拒绝多 IP/非法 IP | 只接受纯 IP 无法读取实际表格中的 `A(ip)`、`Aip`、`1(ip)` 等写法；宽松取第一个 IP 容易掩盖填错地址的歧义 |
| 默认路径 | 所有消费者显式传入表格路径 | 保留桌面默认路径省一次参数，但容易把样例表或旧批次当实际批次执行 |
| 服务器列 | 逐行映射 `server_config`；核心独立阶段按服务器分组执行，`--server` 作为筛选器；完整部署仍要求单服务器 | 完整部署与 `ledger --import-result` 的多服务器调度改动面更大，延后处理；同一域名多服务器副本模型不纳入；核心独立阶段先落地分组，避免手工拆表与结果归属不清 |
| 反代服务器列 | 可选、按行指定 Cloudflare 入口目标；留空继承所属服务器 `ip_reverse`，显式与所属后端同值即基础方案，独立反代必须匹配 `vps.vps_set` | 全表统一一个反代会让同一张表无法混用直连与不同反代；默认强制等于后端会改变现有依赖 `ip_reverse` 的批次行为，因此留空保持沿用所属服务器 `ip_reverse`；反代目标不校验 `vps.vps_set` 会在 routes 阶段才失败，故显式独立反代在解析/预检报错 |
| 基础方案 routes | 入口 IP 等于后端 IP 时自动不生成、不上传 `routes.map`，保留 `--skip-routes` 作为强制跳过开关 | 继续要求基础方案必须传 `--skip-routes` 会让行级混合表无法表达，且列已能明确判定基础方案 |
| 注册商列 | 可配置别名，NS 阶段优先尝试并允许回退 | 作为严格限定会在表内标签过时时误报失败；完全不用则失去减少无效查询的机会 |
| CF账号列 | 可选账号名；非空行按表列账号查询/写入，空白行用 `--cf-account`/默认/环境变量规则；未知账号在联网前报错 | 只靠命令行单账号无法在同一张表跟踪多账号；若接受邮箱/序号/自由文本会引入歧义与拼写风险，因此仅接受配置账号名并保持整列可缺省兼容旧表 |
| 标题空白 | 本地建站使用域名作为标题 | 保留模板原标题不改变模板内容，但与确认的“空白时用域名作标题”不一致；强制报错增加录入负担 |
| 插件标记 | `1` 移除，`0` 与空白不移除 | 保留三态需要模板侧默认策略，当前无对应配置来源；线上阶段删除插件无意义，因为线上先建空站 |

## 失败处理、回滚与数据安全

- **写入边界**：表格解析与预检在任何 Cloudflare、域名商、SSH、宝塔或本地站点文件写入前完成；失败时不产生外部修改；显式独立反代未在 `vps.vps_set` 配置、`vps.vps_set` 条目名含多个 IP、入口 IP 非法或 DNS 记录类型不兼容均在解析/预检报错；
- **不修改主表**：本地建站删除对输入文件的原地规范化写回；导出的 JSON 写到临时目录或调用方指定路径；主表只被人和编辑器修改；
- **主表错误可定位**：解析错误包含表头列名、行号和原因；多条错误合并输出并截断后续明细，退出码非零；反代解析错误包含域名与取值；被忽略的多余列在警告中列出前若干列名，避免拼写错误无声无息；
- **服务器与反代冲突**：服务器无法映射、空服务器、单服务器表显式 `--server` 不一致、完整部署遇到多服务器表与反代服务器无法匹配配置均在写入前中止；核心独立阶段的多服务器分组各自使用所属服务器配置与逐行入口目标，远端预检失败按服务器组隔离并写入结果 `server` 列，避免部分阶段跑在错误服务器或错误入口上；
- **模式切换残留**：把域名从增强反代切回基础方案或换到另一台反代后，旧反代远端 `routes.map` 中的对应域名行不会自动删除；此时 Cloudflare DNS 已指向新入口，不影响解析，需要时手动清理旧反代 map 并 reload nginx；
- **回滚**：本设计不迁移或删除用户数据，也不改写现有结果 CSV 与远端配置；代码回滚后旧读取逻辑仍可运行；旧表无 `reverse_server` 列或整列为空时行为与旧逻辑一致（留空沿用 `ip_reverse`）；别名配置缺失时回退内置映射，删除可选配置文件不会影响已有主表读取；
- **兼容边界**：不兼容无表头表（如 `table.conf`、`table-old.conf`、`.txt`），检测到后直接报错并提示改用模板；默认英文表头与中文表头并存时不会因表头语言切换而破坏历史批次；旧英文表头 CSV 中可识别列按别名继续生效，未识别列忽略并警告。

## 验证计划

- Python 离线单元测试覆盖：默认英文表头、列顺序打乱、额外列与空表头列忽略并警告、英文大小写/分隔符变体、中文表头兼容、UTF-8 BOM、GB2312、GBK、GB18030、UTF-16/UTF-32 BOM、BOM 与内容不符/未知编码报错、带引号换行/CRLF 的中文 TSV、中文逗号 CSV、自动分隔符识别、可配置注册商别名、空白标题归一化为域名、插件标记三态、重复语义列/非法列/重复域名/非法服务器与反代服务器/多服务器表解析、多服务器分组与 `--server` 筛选、单服务器 `--server` 冲突、无表头旧格式被拒绝，以及 NS/历史结果 CSV 与表头别名 JSON、人员映射 JSON 的 GB18030/UTF-16 回退；
- 服务器值测试覆盖：纯 IPv4/IPv6、方括号 IPv6、`A(ip)`、`Aip`、`1(ip)`、全角括号与字母、其余修饰噪音、服务器名称、同表不同写法归一化为同一 IP、多 IP 与非法 IP 报错、逐行 `resolved_server`/`ip` 写回、反代服务器列同样提取 IP；
- 反代目标测试覆盖：留空继承所属服务器 `ip_reverse`、显式与所属后端同值的基础方案、显式独立反代按 `servers` 名称/IP 或 `vps.vps_set` 条目名/IP 解析、`vps.vps_set` 缺失/多 IP 报错、按行混合服务器与反代分组、逐行后端 IP 与 `reverse_ip` 写回、记录类型与 IPv4/IPv6 目标兼容；
- routes 与 Cloudflare 阶段测试覆盖：按独立反代分组生成 map 且排除基础方案行、单目标沿用 `--routes-map`、多目标按反代 IP 派生路径与 IPv6 名称清理、混合后端服务器时每行使用各自后端 IP 生成路由、按行写入不同目标 IP 与 A/AAAA 记录、全表基础方案无需 `vps.vps_set`/`admin_id`/`--skip-routes`；
- 域名商引擎测试覆盖：注册商提示命中优先、提示未命中回退其他适配器、提示对应适配器报错后继续尝试、无提示保持原顺序；
- CLI 测试覆盖：完整部署与各阶段 `--table` 必填、`--server` 可由主表推导或筛选服务器组、`--local-debug` 只读计划与分组 map 输出、`--reverse-ip` 仅适用全表统一目标、预检命令退出码与错误输出、英文主表与带噪音服务器值预检、bt/bt-server/nginx 多服务器分组与远端预检失败隔离、结果 CSV `server` 列与 `wp_site_table.py validate` 多服务器摘要；
- 本地建站适配验证：用合成英文表分别运行 `wp_site_table.py export` 与 `wp_site_local.py build --dry-run`，确认 `Get-DomainUserDictFromTableLite` 字段映射、本地建站读取统一解析结果且不修改输入文件；
- 表头别名配置测试覆盖：自定义 `columns`/`registrars` 映射、内置别名合并、归一化后重复键报错、非法字段/顶层报错、`wp_site_table.py` 与 `cf_batch_activate.py` 的 `--table-config`、`deploy_defaults.json` 的 `paths.table_config` 优先级及显式参数覆盖；PowerShell 包装参数透传使用临时脚本验证 `-TableConfig` 到达 Python 入口；
- 全量离线测试与 `ruff`、`pyright` 检查；真实账号的 Cloudflare、域名商与宝塔写入不在本轮自动化验证范围，先用实际主表运行只读 `validate` 与 `--local-debug` 核对服务器、注册商和行数；
- 验收前使用合成数据覆盖成功与失败路径，不在仓库提交任何真实域名、服务器 IP、人员映射或账号配置。
