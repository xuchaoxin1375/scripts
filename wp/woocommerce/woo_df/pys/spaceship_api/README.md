# Spaceship API Client 使用说明

本程序用于通过命令行管理 Spaceship 域名、DNS、联系人等。

## v2.3 变更

- `list-domains --export-csv` 默认列补充派生状态与 API 原始字段：
  - 派生列：`isExpired`、`daysUntilExpiry`、`isSuspended`、`lockStatus`、`exportedAt`；
  - 原始字段：`privacyContactForm`、`registrantContactId`、`adminContactId`、`techContactId`、`billingContactId`、`contactAttributes`。
- 派生状态按**同一导出时刻**计算，`exportedAt` 记录该时刻；`daysUntilExpiry` 负值表示已过期天数。
- 原有 15 列保持不变并排在前面；`--csv-fields` 可直接选用新增列。

## v2.2 变更

- 新增 `unlock-domains`：按 CSV 清单或账号扫描批量关闭转移锁；默认 dry-run，加 `--apply` 才执行。
- 转移码导出结束按账号核对服务端 `total`、唯一域名、差值与重复；不一致时以非零退出码提示。
- 需要单独解锁取码失败（过期/赎回期/停用）的域名时，用 `unlock-domains`，不必重新取全部转移码。

## v2.1 变更

- `--status normal` 现在表示**未停用且未过期**，过期域名默认不再归入正常范畴；只判断是否被停用请用 `--status suspended` 或 `is_suspended_domain()`。
- `is_normal_domain()` 同步调整为“未停用且未过期”，与 `--status abnormal`（停用 ∪ 过期）互补。
- `domain_fix.py` 的默认 `--ss-status normal` 随之自动排除过期域名，不再把过期域名当作“缺失域名”重新添加。
- `list-domains --all` / `--all-accounts` 增加分页/账号阶段进度，不再等到最后才输出提示。
- 统一使用 `--all-accounts`；`--from-all-accounts` 仅保留为隐藏兼容别名，使用时输出弃用警告。导出用 `--export-csv`，保存 JSON 用 `--output`。
- 修复全量分页在大量域名共享同一 `expirationDate` 时可能漏项的问题：分页内部改用唯一的 `name` 排序，拉取后再按 `--order-by` 本地排序。

## v2.0 更新要点

| 项目 | 旧行为 | 现在 |
|------|--------|------|
| 输出 | 进度、警告、数据全混在 stdout | **stdout 只放数据**,诊断全部走 stderr;`> out.json` / `\| jq` 永远干净 |
| 默认输出 | 每条命令 2~4 行进度 | 默认 `INFO`:过程日志与结果摘要(**含文件绝对路径**)、批量阶段进度可见;`-v` / `-vv` 看请求明细(DEBUG),`-q` 只保留警告 |
| 日志 | 零散 `print`,无法分级/落盘 | 标准 `logging`:分级、按模块(`http`/`health`)、JSON、滚动文件、TTY 彩色 |
| 错误 | `请求失败` 无信息量,异常被吞 | 类型化异常(401/403/404/429/网络),带 `detail`、`requestId`、HTTP 状态码 |
| 重试 | 无 | 幂等请求遇 429/5xx/连接错误按指数退避重试,遵守 `Retry-After`;**POST 不重试** |
| 并发 | `update_nameservers` 改写 `self.api_key`,多线程串号 | 每个账号独立客户端,自身凭证不再被改写 |
| 分页 | `skip` 被应用两次,漏数据 | 游标翻页,`skip`/`take` 语义正确 |
| 导入 | 打印版本号、`input()` 交互、`exit()` | 导入零副作用;库函数不打印、不交互 |
| 健康检查 | 无 | 新增 `check-account-health`,探测账号可用性并聚合域名停用情况 |
| 异常域名 | 只能判断"有没有 suspensions",过期域名被当成正常 | `--status abnormal` = **不可用**(停用 ∪ 过期);`--status normal` = **未停用且未过期**;CSV 增 `problems` 列写明原因 |

> 兼容性:`APIClient` / `get_auth` / `filter_domains_by_status` / `export_domains_to_csv` /
> `filter_out_expired` / `DEPLOY_CONFIGS` / `DEFAULT_CONFIG_PATH` 等对外符号与签名保持不变;
> `DEFAULT_CONFIG_PATH` 默认值改为 CSV,找不到时回退 JSON;`update_nameservers.py` 仍使用自己的 JSON 默认值。
> 语义变更:`is_normal_domain()` 与 `--status normal` 不再包含过期域名;需要旧行为（只看停用）请用
> `is_suspended_domain()` 或 `--status suspended`。

## 文档索引

- `README.md`（本文档，总入口）：`spaceship_api.py` 完整用法，覆盖域名/DNS/联系人管理、状态过滤与 CSV 导出。
- [README@update_nameservers.md](./README@update_nameservers.md)：批量更新域名服务器（`update_nameservers.py`）专用说明，含表格文件格式约定。
- [../domain_fix/README.md](../domain_fix/README.md)：spaceship 正常域名与 Cloudflare zone 差集检测/修复（`domain_fix.py`），并在重加域名后补齐 DNS、激活、邮箱转发、SSL 与基础安全/加速。
- [../Readme@批量建站总览.md](../Readme@批量建站总览.md)：批量建站阶段独立执行、已接入域名商、新 API 域名商适配器约定与无 API 人工流程；Spaceship 是内置 API 域名商适配器之一（另有 Hostinger、NameSilo、OpenProvider、Ultahost、Wix）。
- [spaceship_config_template_readonly.json](./spaceship_config_template_readonly.json) / [spaceship_config_template_readonly.csv](./spaceship_config_template_readonly.csv)：鉴权配置文件模板（JSON / CSV / XLSX 均可，XLSX 使用与 CSV 相同的表头）。
- [domains_nameservers_template_readonly.csv](./domains_nameservers_template_readonly.csv)：批量改 NS 的域名表格模板。
- `archived/`：历史版本存档。

> 参数命名规范：命令行选项统一使用连字符（`--order-by`），旧下划线写法（`--order_by`）已不再支持。

## 一、准备工作
1. 获取 Spaceship API Key 和 API Secret。
   - 登录 Spaceship 官网，进入 [API 管理页面](https://www.spaceship.com/zh/application/api-manager/)，创建并复制 API Key 和 Secret。
2. 配置 API 信息。
   - 推荐将 API 信息保存到 `spaceship_config.csv`（默认优先读取）；也支持 `spaceship_config.json` / `.xlsx`（表格），格式见下节；也可每次命令行加参数 `--api-key` 和 `--api-secret`。标准位置不存在时，会兼容 `domain_accounts/spaceship.csv` 备用路径。
3. 官方api和文档:[Spaceship public API documentation.](https://docs.spaceship.dev/)

### 配置文件格式（JSON / CSV / XLSX）

`--config` 支持三种格式，账号凭证字段一致：

- JSON：原有 `spaceship_config.json`，`accounts` 数组每项含 `account` / `api_key` / `api_secret`。
- CSV：每行一个账号，表头需包含 `account,api_key,api_secret`；第一行数据为默认账号。
- XLSX：读取第一个工作表，首行表头与 CSV 相同；需要 `openpyxl`（`python -m pip install openpyxl`）。

CSV 示例（可直接另存为 XLSX）：

```csv
account,api_key,api_secret
account1,your_short_api_key1,your_secret_long_string1
account2,your_short_api_key2,your_secret_long_string2
```

说明：

- 表头不区分大小写，空格和连字符会转成下划线（`API Key` 等价于 `api_key`）。
- 第一行数据为默认账号；用 `-a 账号名` 可指定其他账号。
- 只读取 `account` / `api_key` / `api_secret` 三列，其他列忽略。
- 空行会跳过；同一账号出现多次时，以后出现的凭证为准。
- 旧版 `.xls` 不支持，请另存为 `.xlsx` 或 CSV。
- 默认优先读取 `spaceship_config.csv`；若不存在则读 `domain_accounts/spaceship.csv`，最后回退 `spaceship_config.json`。`DEPLOY_CONFIGS` 环境变量可覆盖配置目录；XLSX 或其他路径通过 `--config` 指定。
- 模板：[spaceship_config_template_readonly.csv](./spaceship_config_template_readonly.csv)。

## 二、基本用法

所有命令均在命令行运行：
```cmd
python spaceship_api.py [子命令] [参数]
```

### 常用命令一览
| 功能             | 子命令                | 主要参数说明 |
|------------------|----------------------|-------------|
| 列出域名         | list-domains         | --take --skip --order-by --names-only --all --status --suspension-reason --lifecycle --exclude-expired --include-empty --export-csv --csv-fields --all-accounts --output |
| 检查账号健康     | check-account-health | --all-accounts --deep --json --csv --strict --workers(别名 health / account-health) |
| 查询域名详情     | get-domain           | --domain --all-accounts |
| 注册域名         | register-domain      | --domain --auto-renew --privacy-level |
| 删除域名         | delete-domain        | --domain |
| 续费域名         | renew-domain         | --domain --years --current-expiration-date |
| 恢复域名         | restore-domain       | --domain |
| 域名转移         | transfer-domain      | --domain --auth-code |
| 设置转移锁       | lock-domain          | --domain --is-locked --no-lock |
| 批量导出转移码   | export-transfer-codes | --all-accounts --accounts --unlock --csv --limit --workers --account-workers |
| 批量解锁转移锁   | unlock-domains       | --from-csv --all-accounts --accounts --apply --csv --workers --account-workers |
| 设置隐私保护     | privacy-domain       | --domain --privacy-level --user-consent |
| 设置邮箱保护     | email-protect        | --domain --contact-form |
| 查询DNS记录      | list-dns             | --domain --take --skip --order-by |
| 添加DNS记录      | add-dns              | --domain --type --name --address --ttl |
| 删除DNS记录      | delete-dns           | --domain --type --name --address |
| 创建联系人       | save-contact         | --first-name --last-name --email --country --phone 等 |
| 查询联系人       | get-contact          | --contact-id |
| 更新联系人       | update-contact       | --contact-id 其它信息 |
| 联系人属性管理   | save-contact-attr    | --type --euAdrLang --is-natural-person |
| 查询联系人属性   | get-contact-attr     | --contact-id |
| 查询异步操作     | get-async            | --operation-id |
| 查看域名nameservers | get-nameservers   | --domain |
| 更新域名nameservers | update-nameservers | --domain --provider --hosts |

### 批量拉取的阶段进度

`list-domains --all`、`--all-accounts` 以及一次拉取超过 100 条时，默认会在 **stderr**
输出阶段进度，不再等到最后才给结果：

```text
15:40:34 NOTICE  开始查询域名:配置=...,账号=WLL077,范围=全部,状态=normal,输出=...\normal.csv
15:40:35 NOTICE  拉取域名:第 1 页,已获取 100/402 个
15:40:38 NOTICE  拉取域名:第 2 页,已获取 200/402 个
15:40:43 NOTICE  拉取域名:第 4 页,已获取 400/402 个
15:40:44 NOTICE  拉取域名:第 5 页,已获取 402/402 个
15:40:44 NOTICE  过滤完成:389 个域名命中(状态=normal,剔除 13 个),耗时 13.4 秒
15:40:44 NOTICE  已导出 389 个域名(状态=normal) → ...\normal.csv
```

多账号查询会按账号汇总，并带上最近完成的账号：

```text
15:41:10 NOTICE  开始查询域名:配置=...,账号=全部(13),状态=normal,输出=...\normal.csv
15:41:12 NOTICE  拉取域名 1/13 个账号,已发现 0 个域名,失败 0 个账号;最近完成:Yu004(0 个)
15:41:14 NOTICE  拉取域名 7/13 个账号,已发现 235 个域名,失败 0 个账号;最近完成:qinsh1(100 个)
15:41:18 NOTICE  拉取完成:13/13 个账号,共 1212 个域名,失败 0 个账号,耗时 8.4 秒;最近完成:WLL077(402 个)
15:41:19 NOTICE  已导出 1138 个域名(状态=normal,来自 7 个账号,另有 6 个账号无命中已省略) → ...\normal.csv
```

- 进度行按时间节流（约 2 秒），并保证首页/末页、首个/末个账号一定输出；拉取很快时可能只看到开始和结束。
- 简单的 `list-domains`（默认 `--take 12`）只多一行 INFO 拉取日志，不会刷屏；请求明细仍只在 DEBUG 输出。
- 所有进度都在 stderr；stdout 仍只放数据，`> out.json`、`| jq` 不受影响。

### 全量分页的排序与完整性

`--all` / `--all-accounts` 需要多页拉取。Spaceship 的 `expirationDate` 存在大量重复值
（同一批注册的域名常共享同一时间），服务端按 `skip/take` 翻页时同值项顺序不稳定，
可能漏域名或重复。脚本内部固定用唯一的 `name` 排序翻页，拉取完再按 `--order-by`
本地排序：

- 全量结果完整，不再依赖服务端对同值项的稳定排序。
- 输出顺序仍由 `--order-by` 决定，默认 `expirationDate`。
- 旧导出文件不会自动补全；怀疑漏项时请重新导出。
- 转移码导出结束会输出完整性核对（服务端 `total`、唯一域名、差值与重复）；全量导出不一致时退出码非 0。
- 单页查询（`--take` 不超过 100）仍直接把 `--order-by` 传给服务端。

### 异常排查速查表

| 我想知道… | 命令 |
|-----------|------|
| 哪些账号不正常(封禁/限流/大面积停用) | `check-account-health --all-accounts --deep` |
| 每个账号被停用了多少域名、什么原因 | `check-account-health --all-accounts --deep --csv health.csv` |
| **哪些域名不可用(被停用/已过期)** | `list-domains --all-accounts --status abnormal --export-csv abnormal.csv` |
| **哪些域名正常、可用于建站** | `list-domains --all-accounts --status normal --export-csv normal.csv` |
| 哪些域名被停用(全部账号) | `list-domains --all-accounts --status suspended --export-csv suspended.csv` |
| 哪些域名已过期(该续费还是放弃) | `list-domains --all-accounts --status expired --export-csv expired.csv` |
| 哪些域名在宽限期(可平价续费) | `list-domains --all-accounts --lifecycle grace --export-csv grace.csv` |
| 哪些域名已进入赎回期 | `list-domains --all-accounts --lifecycle redemption --names-only` |
| **只看 RAA 验证失败的域名** | `list-domains --all-accounts --suspension-reason raaVerification --export-csv raa.csv` |
| 某个域名的完整详情 | `get-domain --domain x.com`(或加 `--all-accounts` 定位账号) |
| 某域名在哪个账号下 | `get-domain --all-accounts --domain x.com` |

> 提示:`--suspension-reason` 是**子串匹配、不区分大小写**,写 `raa` 也能命中 `raaVerification`;
> 指定原因后会自动只查被停用的域名,不需要再写 `--status suspended`。
> `--all-accounts` 查询默认**只输出有命中的账号**(失败账号除外),加 `--include-empty` 可看全部。
>
> **判定标准是"能不能用"**:不能用来建站提供访问的就算异常(被停用或已过期)。
> `expired` 是它的子集,只想看"到期了哪些"时用。

### 批量更新域名服务器(nameservers)🎈

这是重点任务,另见单独的文档介绍

 [README@update_nameservers.md](README@update_nameservers.md) 



## 三、命令示例

### 1. 列出全部域名
```cmd
python spaceship_api.py list-domains --all
```

#### 列出异常域名(`--status abnormal`)

**判定标准只有一条:它现在还能不能用来建站并提供访问。** 不能用,就是异常。

| 算异常(不可用) | 判据 | 为什么会不可用 |
|---|---|---|
| 被停用 | `suspensions` 非空 | 注册局/注册商处置(滥用投诉、法院要求、RAA 验证失败),解析被 `clientHold` 掐断 |
| 已过期 | `expirationDate <= 当前时间` | 到期未续费,不能再继续提供服务 |

```bash
# 所有账号的异常(不可用)域名
python spaceship_api.py list-domains --all-accounts --status abnormal --export-csv abnormal.csv
```

```
NOTICE  异常构成: 共 2012 个(停用 1370 / 过期 642)
NOTICE  已导出 2012 个域名(状态=abnormal,来自 20 个账号) → C://repos//configs//deploy_configs//domain_fix//abnormal.csv
```

CSV 的 `problems` 列写明每条的原因(正常为空):

```
suspended
expired
suspended;expired
```

> 「异常构成」按**主因互斥归类**(停用 > 过期),两项相加正好等于总数。
> 这里的「过期 642」指**未被停用的**过期域名;全部过期域名共 1017 个(其中 375 个同时被停用)。
> 想看被停用/过期的重叠情况,看 `problems` 列即可。

**不算异常的情况**,以及为什么:

| 情况 | 为什么不算 |
|---|---|
| 验证失败但尚未停用 | 此刻仍能正常访问,只是风险信号——看 CSV 的 `verificationStatus` 列 |
| 验证中(`pending`) | 还没出结果 |
| 正常注册期内 | 没事 |

> 宽限期 `grace1`/`grace2`、赎回期 `redemption` **不是独立的异常类型**:
> 它们只是"过期多久"的细节,已经包含在"已过期"里。想按阶段细分见下文 `--lifecycle`。

### 五种状态与「过期」的关系

| `--status` | 含义 | 是否包含过期域名 |
|-----------|------|-----------------|
| `all` | 全部 | 包含 |
| `normal` | **正常** = 未停用且未过期(具备建站基本条件) | **不包含** |
| `suspended` | 被停用 | 包含(过期且被停用的也算) |
| `abnormal` | **不可用** = 停用 ∪ 过期 | **包含** |
| `expired` | 仅已过期(不论是否被停用) | 只含过期的 |

`normal` 与 `abnormal` 互补:一个域名要么正常,要么异常,不会同时属于两边。
**过期就是不可用**:即使还在宽限期、解析暂时没停,也不能算正常,更不能直接拿来建站。

> 这里判断的是**域名状态**(是否停用/过期),不检查 DNS 解析、nameserver 配置或网站是否已部署。
> 能否真正访问,还需要站点侧配置正确。

`--exclude-expired` 是在上述结果上**再剔除**过期域名,可与任意状态组合。
`normal` 已经默认排除过期域名,所以对 `normal` 而言该参数是多余的;
它主要用于 `all`、`suspended`、`abnormal`,例如 `--status abnormal --exclude-expired` = 只看被停用、还没过期的。

### 域名生命周期(`lifecycleStatus`)说明

`lifecycleStatus` 表示域名当前处在注册生命周期的哪个阶段——**它回答"过期多久了",不改变
"已过期即不可用"这个判定**。

**Spaceship 官方文档没有公开这个字段的枚举**(示例里只出现过 `registered`),
下面的取值来自 2026-12 全账号 13230 个域名的实测统计,含义按行业通行的域名生命周期解释。

| 值 | 实测"已过期天数" | 实测数量 | 含义 | 能否平价续费 | 建议动作 |
|----|----------------|---------|------|------------|---------|
| `registered` | 尚未过期 | 12213 | 正常注册期内 | — | 无 |
| `grace1` | 0 ~ 6 天 | 193 | 过期后第 1 段宽限期 | 可以 | **尽快续费** |
| `grace2` | 7 ~ 28 天 | 482 | 宽限期第 2 段 | 可以 | **尽快续费** |
| `redemption` | 32 ~ 70 天 | 342 | 赎回期 | 否,需付赎回费 | 评估成本后赎回 |

时间轴:

```
        过期        +0~6天      +7~28天      +30~75天         之后
registered ──▶ grace1 ──▶ grace2 ──▶ redemption ──▶ 删除并释放
              └──── 宽限期:解析可能仍在,但已不算正常 ────┘
                                             └─ 解析已停,高价赎回 ─┘
```

几个要点:

- **为什么值得了解**:离开 `registered` 后,解析随时可能停,且越往后恢复成本越高——
  宽限期还能平价续费,赎回期就要付赎回费了。
- **`grace1` / `grace2` 是同一段宽限期的两截**,处理方式相同——续费。实测分界在过期后第 6/7 天,
  第二段到第 28 天结束,第 30 天左右进入赎回期。
- **代码没有硬编码 `grace1` / `grace2`**:`--lifecycle` 用子串匹配,Spaceship 以后新增状态
  (如 `pendingDelete`)也能直接筛,不用改代码。
- **进入 `redemption` 后解析基本已停**。`normal` 已默认排除过期域名,`domain_fix.py`
  不会再把它当成"缺失域名"重新加回来;真正要处理的是续费或赎回。

只想看某个阶段(`--lifecycle`,子串匹配,写 `grace` 可同时命中 `grace1` / `grace2`):

```bash
# 宽限期:还能平价续费,优先处理
python spaceship_api.py list-domains --all-accounts --lifecycle grace \
    --export-csv grace.csv --csv-fields account,name,lifecycleStatus,expirationDate

# 赎回期:解析多已停、成本高,单独评估
python spaceship_api.py list-domains --all-accounts --lifecycle redemption --names-only
```

#### 查询被停用的域名(含停用原因)

停用原因写在域名的 `suspensions[].reasonCode` 里,常见值:

| reasonCode | 含义 |
|------------|------|
| `abuse` | 滥用投诉(垃圾邮件/钓鱼/侵权等),最常见 |
| `raaVerification` | 注册人信息(RAA)验证失败,未在期限内验证 |
| `suspendCourt` | 法院 / 执法机构要求 |

**推荐写法**(新,支持按原因过滤 + 导出 CSV):

```bash
# 所有账号的被停用域名,CSV 里带原因
python spaceship_api.py list-domains --all-accounts --status suspended \
    --export-csv suspended.csv --csv-fields account,name,suspensions,expirationDate

# 只查单个账号:必须加 --all(原因过滤在本地进行,默认只取前 12 条)
python spaceship_api.py -a ACCOUNT list-domains --suspension-reason abuse --all --names-only

# 只看 RAA 验证失败
python spaceship_api.py list-domains --all-accounts --suspension-reason raaVerification \
    --export-csv raa.csv

# 多个原因一起查(重复传参或逗号分隔均可)
python spaceship_api.py list-domains --all-accounts \
    --suspension-reason raaVerification,suspendCourt --names-only

# 要完整详情(JSON 里含 nameservers / verificationStatus / eppStatuses 等)
python spaceship_api.py list-domains --all-accounts --suspension-reason raaVerification \
    --output raa.json
```

**旧写法仍可用**,并且现在也会带上原因码:

```bash
python spaceship_api.py list-domains --list-suspended-domains all suspend.json --brief
# 输出:[{"account":"...","domain":"x.com","reasonCodes":["abuse"],"registrationDate":"..."}]

# 旧入口同样支持按原因过滤
python spaceship_api.py list-domains --list-suspended-domains all raa.json --brief \
    --suspension-reason raaVerification
```

> 性能提示:Spaceship 没有「按原因查域名」的服务端接口,所以 `--all-accounts` 会先把
> 每个账号的域名列表拉全再本地过滤(22 个账号约 1~2 分钟,受 300 次/5 分钟限流保护)。
> 只想看某个账号时用 `-a 账号名` 并加 `--all` 会快很多(单账号也必须加 `--all`,否则只过滤默认前 12 条)。

#### 检查账号本身的健康状态(封禁 / 限流 / 停用)

Spaceship 官方 API **没有**「账号状态」端点,所以这里用**只读探测 + 域名停用聚合**来判断:

1. `GET /domains?take=1` 作为主探测,按状态码分类;
2. 若返回 403,再请求一个必然不存在的域名 —— 返回 404/400/422 说明鉴权本身通过(只是 scope 不足),
   仍然 403 则判定为**账号级拦截(疑似封禁)**;
3. `--deep` 时拉取全部域名,统计 `suspensions` 数量与 `reasonCode`。

状态取值:

| 状态 | 含义 | 可用 |
|------|------|------|
| `healthy` | 200,无被停用域名 | 是 |
| `degraded` | 200,但有域名被停用(按原因可申诉) | 是 |
| `suspected_banned` | 403 且鉴权探测也被拒,或全部域名被停用 | 否 |
| `forbidden` | 403,但账号鉴权正常(多为 key 缺 `domains:read` scope) | 否 |
| `invalid_credentials` | 401:key/secret 无效、被撤销,**或账号已封禁/注销**(API 无法区分) | 否 |
| `rate_limited` | 429,账号本身正常,只是超频 | 是 |
| `upstream_error` / `unreachable` | 5xx / 超时连不上(常见于代理配置不当) | 否 |

```bash
# 检查单个账号(默认配置里的账号,或 -a 指定)
python spaceship_api.py check-account-health

# 检查配置文件中全部账号,并导出 CSV
python spaceship_api.py check-account-health --all-accounts --deep --csv account_health.csv

# 交给程序处理(JSON),并把 DEGRADED 也视为失败(退出码 1,适合 CI/定时任务)
python spaceship_api.py check-account-health --all-accounts --deep --json --strict
```

> 关于「账号被封」:实测被封/注销的账号通常直接返回 **401**(凭证被一并吊销),
> 而不是 403。因此看到 `invalid_credentials` 时,先确认 key 是否被删,再确认账号是否还能登录后台。

#### 查询已购买的域名在哪个账号上

假设我有多个spaceship账号,但是最近购买的域名忘记是哪个账号买的,可以利用这些账号的api配置文件并发查询,快速获取结果

```bash
python C:\repos\scripts\wp\woocommerce\woo_df\pys\spaceship_api\spaceship_api.py get-domain --all-accounts --domain example.com
```

默认 `INFO` 会逐账号输出搜索结果（命中 / 404 未找到 / 探测失败原因），可用 `-q` 或 `--log-level` 调整。
只有所有可查询账号都返回 404 才报「不在任何已配置账号下」（退出码 3）；若部分账号鉴权或网络失败，
不会误报为域名不存在，而是列出失败账号并按失败类型返回退出码（鉴权 4 / 网络 5 / 其他 1）。



### 2. 查询某域名详情

```cmd
python spaceship_api.py get-domain --domain example.com
```

### 3. 查看域名nameservers
```cmd
python spaceship_api.py get-nameservers --domain example.com
```

### 4. 更新域名nameservers
- 使用基础服务商：
```cmd
python spaceship_api.py update-nameservers --domain example.com --provider basic
```
- 使用自定义nameservers：
```cmd
python spaceship_api.py update-nameservers --domain example.com --provider custom --hosts ns1.example.com ns2.example.com
```

### 5. 添加DNS记录
```cmd
python spaceship_api.py add-dns --domain example.com --type A --name www --address 1.2.3.4 --ttl 3600
```

### 6. 创建联系人
```cmd
python spaceship_api.py save-contact --first-name 张 --last-name 三 --email zhangsan@example.com --country CN --phone 13800000000
```

### 7. 批量导出转移码（取码 + 解锁）

`export-transfer-codes`（别名 `transfer-codes`）用于批量获取域名转移授权码（EPP/Auth Code），
可选关闭转移锁，并生成 Excel 可直接打开的 CSV 表格。

```bash
# 单账号小范围试跑：只读，不解锁
python spaceship_api.py -a dezhe export-transfer-codes --limit 1 --csv test.csv

# 指定账号：取码成功后解锁
python spaceship_api.py export-transfer-codes --accounts dezhe,WLL077 --unlock

# 全部配置账号：取码并解锁
python spaceship_api.py export-transfer-codes --all-accounts --unlock
```

行为说明：

- **默认只读**：不加 `--unlock` 只取码，不修改转移锁。
- **先取码后解锁**：只有取码成功的域名才会执行 `isLocked=false`；取码失败的域名（如已过期/赎回期）保持原锁定状态。需要单独解锁这些域名时，用下面的 `unlock-domains`。
- **账号范围**：`--accounts` 支持逗号分隔或重复传参；`--all-accounts` 使用配置中的全部账号；都不写时使用 `-a` 或配置默认账号。
- **重复域名去重**：同一账号内同名域名只处理一次（分页期间状态变化可能产生重复行）。
- **并发处理**：所有账号的域名任务进入同一个全局线程池，`--workers` 控制总并发（默认 8）；`--account-workers` 控制单账号并发（默认 4），避免单个账号域名多时触发限流。任务按账号轮转提交，不会让某个大账号堵住其他账号。
- **进度可见**：默认每 5 秒向 stderr 输出一行进度，包含完成数、百分比、成功/失败/跳过、速率和预计剩余时间；默认 `INFO` 已显示过程细节，`-q` 只保留警告，`-v` 额外输出请求明细（DEBUG）。
- **并发汇总**：启动和开始取码时打印生效的并发参数；结束时再输出一行汇总，包含账号拉取并发、取码并发（及上限）、单账号并发、耗时和平均速率，并提示可用 `--workers` / `--account-workers` 调整。
- **单条失败不中断**：401/403/429/网络/5xx 视为账号级失败，停止该账号并把未处理的域名标记为 `skipped`；其他域名级错误写入 `error` 列。并发时已在途的同账号请求可能同时失败，表格只保留最早一条账号级错误，其余改为 `skipped`。
- **接口权限**：API Key 需要 `domains:transfer` scope；缺失时该账号会返回 403，表格中记为 `error` / `skipped`。
- **默认输出**：`~/Desktop/transfer_codes/spaceship_transfer_codes_<YYYYMMDD_HHMMSS>.csv`；可用 `--csv` 指定路径。CSV 在全部任务结束后一次性写入，中断后需要重新运行。
- **敏感凭据**：CSV 含转移码，请保存在仓库外，不要提交到 Git、上传网盘或公开分享。命令检测到输出位于 Git 仓库内时会额外警告。

CSV 列（顺序即列顺序）：`account,name,unicodeName,registrationDate,expirationDate,lifecycleStatus,verificationStatus,eppStatuses,problems,lockStatusBefore,unlockResult,lockStatusAfter,authCode,authCodeExpires,status,error,checkedAt`。

其中 `authCodeExpires` 仅在 API 返回 `expires` 时有值，当前接口实际常为空；以注册商/注册局的实际有效期为准。

`status` 取值：

- `ok`：取码成功，解锁成功或无需解锁（只读模式）。
- `partial`：取码成功，但解锁失败。
- `error`：取码失败；`error` 列写明原因。
- `skipped`：账号级失败后未处理。
- `account-error`：账号域名列表拉取失败（如 401）。

需要重新锁定某个域名时：

```bash
python spaceship_api.py lock-domain --domain example.com --is-locked
```

### 8. 批量解锁转移锁（dry-run + apply）

`unlock-domains` 用于在不重新取转移码的情况下，批量关闭域名的转移锁。它有两种输入模式：

| 模式 | 触发方式 | 读取范围 | 适用场景 |
| --- | --- | --- | --- |
| CSV 清单 | `--from-csv PATH` | 只处理清单中的域名；`account` 列可选 | 处理上次导出的锁定域名清单，避免重新取 1000+ 个码 |
| 账号扫描 | `--all-accounts` 或 `--accounts` | 拉取账号当前域名，只处理锁定域名 | 定期巡检或不知道哪些域名仍锁定 |

```bash
# 1) 按锁定清单 dry-run：只生成报告，不修改域名
python spaceship_api.py unlock-domains --from-csv /path/to/spaceship_locked_domains.csv

# 2) 确认报告后执行
python spaceship_api.py unlock-domains --from-csv /path/to/spaceship_locked_domains.csv --apply

# 3) 扫描全部账号当前锁定域名（dry-run）
python spaceship_api.py unlock-domains --all-accounts

# 4) 只处理指定账号
python spaceship_api.py unlock-domains --accounts acct-a,acct-b --apply
```

行为说明：

- **默认 dry-run**：不加 `--apply` 只生成计划/报告，不调用解锁接口；确认后加 `--apply`。
- **CSV 格式**：至少需要 `name` 列；有 `account` 列时按账号路由，没有时使用 `-a`/配置默认账号。上次导出的 `spaceship_locked_domains_*.csv` 可直接使用。
- **只处理锁定域名**：CSV 中 `lockStatusBefore=unlocked` 的行会标记为 `already-unlocked` 并跳过；账号扫描只处理 `clientTransferProhibited` 的域名。
- **CSV 是快照**：`--from-csv` 不会重新查询当前锁状态；需要实时状态请用 `--all-accounts` / `--accounts` 扫描模式。
- **不取转移码**：解锁与取码分离，不会重新请求 `transfer/auth-code`，也不会在报告中写入转移码。
- **失败不中断**：单域名失败写入报告；401/403/429/网络/5xx 视为账号级失败，停止该账号并把剩余行标记为 `skipped`。
- **并发与进度**：`--workers` 控制总并发（默认 8），`--account-workers` 控制单账号并发（默认 4）；dry-run 不发起解锁请求，实际解锁并发显示为 0。
- **报告**：默认 `~/Desktop/transfer_codes/spaceship_unlock_report_<YYYYMMDD_HHMMSS>.csv`，可用 `--csv` 指定。报告列：`account,name,lifecycleStatus,expirationDate,problems,lockStatusBefore,unlockResult,lockStatusAfter,status,error,checkedAt`。
- **状态取值**：`planned`（dry-run 计划）、`ok`（解锁成功或原本已解锁）、`error`（解锁失败）、`account-error`（账号域名列表失败）、`skipped`（账号级失败后未处理）。
- **过期/停用域名**：接口可能返回 422；报告会记录错误，不会因此中断其他域名。解锁成功也不代表域名已可转移，仍需满足注册商/注册局的转移条件。

> 转移码导出中的 `--unlock` 仍然只在取码成功后解锁；取码失败的域名请用 `unlock-domains` 单独处理。

## 四、常见问题

- **`401` / `invalid_credentials`**:key 或 secret 错误、已被删除,或账号被封禁/注销(凭证被一并吊销)。
  先用 `check-account-health -a <账号>` 单独确认,再登录 Spaceship 后台核对账号状态。
- **`403` / `forbidden`**:API Key 缺少 `domains:read` 等 scope;若连不存在的域名也返回 403,
  则更可能是账号级限制,状态会显示为 `suspected_banned`。
- **`unreachable`**:本机网络/代理问题。脚本对连接失败会自动重试 3 次,仍失败时优先检查代理
  (`HTTP_PROXY`/`HTTPS_PROXY`)与 DNS,而不是怀疑域名不存在。
- **`429`**:超出速率限制(域名列表 300 次/5 分钟/账号;取码/改锁 5 次/域名/5 分钟),脚本会按 `Retry-After` 自动退避重试;批量导出可用 `--account-workers` 降低单账号并发。
- **过滤结果为空或不完整**:`--take` 是「过滤前」的数量(默认 12),单账号按状态/原因/生命周期过滤
  或导出全部时请加 `--all`;`--all-accounts` 会自动拉全量。`--status normal` 已表示
  **未停用且未过期**,无需再加 `--exclude-expired`。
- 配置文件缺失/JSON 语法错误会直接给出路径与解析错误(退出码 2),不再抛裸 traceback。

## 五、输出、退出码与通用选项

### stdout 与 stderr 的分工

- **stdout**:只放数据(JSON / CSV 行 / 域名列表 / 健康表格),可直接重定向或管道处理。
- **stderr**:所有进度、警告、错误。默认格式 `HH:MM:SS LEVEL 消息`;批量拉取的阶段进度见上文「批量拉取的阶段进度」。

```bash
# 干净的数据管道:进度不会污染 JSON
python spaceship_api.py list-domains --all > domains.json
jq '.items | length' domains.json
```

### 退出码

| 码 | 含义 |
|----|------|
| 0 | 成功 |
| 1 | 业务失败(如部分账号查询失败、健康检查发现不可用账号) |
| 2 | 配置/参数错误(配置文件缺失、CSV 列非法、账号不存在) |
| 3 | 域名或对象不存在 |
| 4 | 鉴权/权限错误(401 / 403) |
| 5 | 网络不可达(超时、代理、DNS) |
| 130 | 用户中断(Ctrl+C) |

### 通用选项(所有子命令可用)

| 选项 | 说明 |
|------|------|
| `-v/--verbose` | 增加详细度:默认 `INFO`(过程),`-v` / `-vv` 输出请求明细(DEBUG) |
| `-q/--quiet` | 只输出 WARNING 及以上(连结果摘要也不显示) |
| `--log-level LEVEL` | 显式指定级别(`NOTICE/INFO/DEBUG/WARNING/ERROR` 或数字),默认 `INFO` |
| `--log-level LOGGER=LEVEL` | 按子模块设置级别,可重复,如 `--log-level http=DEBUG` |
| `--log-json` | 日志改为一行一个 JSON,便于 `jq` / 采集 |
| `--no-color` | 禁用 ANSI 颜色(非 TTY 时本来就不上色) |
| `--log-file PATH` | 滚动日志文件(默认 5MB × 3 份) |
| `--log-max-bytes` / `--log-backups` | 调整滚动阈值与保留份数 |
| `--timeout SEC` | 单请求读取超时,默认 30 |
| `--retries N` | 幂等请求重试次数,默认 3(0 关闭) |
| `-a/--account NAME` | 指定账号;不存在时在交互终端下可选择,非 TTY 直接报错 |
| `--list-accounts` | 列出配置中的账号并退出 |
| `--version` | 打印版本 |

### 日志

日志用标准 `logging`,固定写 stderr(和可选的滚动文件),**永不写 stdout**。

级别设计(默认显示 `INFO` 及以上:过程日志、结果摘要、警告与错误;请求明细需 `-v`/`-vv` 或 `--log-level DEBUG`):

| 级别 | 内容 | 默认 |
|------|------|------|
| `DEBUG` | 每条 HTTP 请求、翻页细节、健康判断细节 | `-v` / `-vv` |
| `INFO` | 阶段级进度(开始查 N 个账号 / 拉取域名 / 按原因过滤 / 逐账号搜索结果) | ✅ 默认 |
| `NOTICE` | **最终结论**:导出了多少条、文件绝对路径、账号是否可用 | ✅ 默认 |
| `WARNING` | 部分账号失败、重试、被停用 | ✅ 默认 |
| `ERROR` | 鉴权/网络/配置错误 | ✅ 默认 |

```bash
# 默认:过程 + 结论
$ spaceship_api.py list-domains --all --suspension-reason abuse --export-csv abuse.csv
10:13:20 INFO    按停用原因过滤: abuse
10:13:20 INFO    账号 MENBO:拉取域名(take=0, skip=0)
10:13:16 NOTICE  已导出 7 个域名(状态=suspended) → C:\repos\configs\deploy_configs\abuse.csv

# -v / -vv:再加请求明细(DEBUG)
$ spaceship_api.py -vv list-domains --all --take 1
10:13:27 DEBUG   GET /domains -> 200 (3072ms, 第 1/4 次) params={'take': 100, ...}
10:13:27 DEBUG   账号 MENBO:取得 94 个域名

# 只看警告及以上(静默过程与结论)
$ spaceship_api.py -q list-domains --all --suspension-reason abuse --export-csv abuse.csv

# 只要某一块的细节
python spaceship_api.py --log-level http=DEBUG list-domains
python spaceship_api.py --log-level health=DEBUG check-account-health --all-accounts

# 落盘 + 机器可读
python spaceship_api.py --log-file logs/ss.log --log-json -vv list-domains > out.json
```

设计要点:

- **两级控制**:logger 级别负责过滤,handler 级别固定为 `NOTSET`。这样
  `--log-level http=DEBUG` 的子模块 DEBUG 才不会被全局 INFO 的 handler 挡掉。
- **logger 层级**:`spaceship_api`(主)/ `spaceship_api.http`(请求明细)/
  `spaceship_api.health`(健康判断),覆盖时写短名 `http=` 或全名都可。
- **颜色**:仅当输出目标是 TTY 且未设 `NO_COLOR` 时上色,重定向到文件/管道自动关闭,
  因此日志里的 ANSI 不会污染 `> log.txt`。
- **幂等**:重复调用 `setup_logging()` 不会叠加 handler,库被多次 import 也安全。
- **降噪**:`urllib3` / `requests` / `charset_normalizer` 固定压到 WARNING,
  `-v` 不会被连接池刷屏。
- **环境变量**:`SP_LOG_LEVEL`、`SP_LOG_FILE` 可作为默认值(命令行优先),`NO_COLOR` 关颜色。
- **未预期异常**:默认只打一行摘要并提示加 `-v`;加 `-v`(DEBUG)后输出完整堆栈。

## 六、进阶说明
- 支持批量操作（如列出全部域名）。
- 支持自定义nameservers和DNS记录。
- 联系人、属性、异步操作等均有对应命令。



- get-contact-attr: 查询联系人属性
- get-async: 查询异步操作状态

## 认证

可通过命令行参数 `--api-key` 和 `--api-secret`，或配置文件提供认证信息。
配置文件支持 JSON / CSV / XLSX，格式见「一、准备工作」的「配置文件格式」。
使用指定位置的配置文件,可以使用`--config`参数指定
例如
```bash
python spaceship_api.py --config C:\sites\wp_sites\spaceship_config.json get-domain  --domain stadtmarkt24.com
```
## list-domains 新参数说明

### 只输出域名（每行一个）

```bash
python spaceship_api.py list-domains --names-only
```
输出：
```
example.com
test.com
...
```

### 列出全部域名（忽略 take/skip 参数，自动分页）

```bash
python spaceship_api.py list-domains --all
```
输出所有域名信息（json格式）。

### 结合只输出域名和全部域名

```bash
python spaceship_api.py list-domains --all --names-only
```
输出所有域名，每行一个。

### 按状态过滤并导出 CSV

`--status` 可选 `all`（全部，默认）、`normal`（**未停用且未过期**）、`suspended`（被停用）、
`abnormal`（**不可用**=停用∪过期）、`expired`（仅过期），
各状态与过期的关系见上文「五种状态与『过期』的关系」。
需要按停用原因筛选时见后面的 `--suspension-reason`。

`normal` 默认就会排除过期域名，不需要再写 `--exclude-expired`。判定依据是
`expirationDate <= 当前时间`；**缺失或无法解析 `expirationDate` 的域名会被保留**，
需要结合 `lifecycleStatus` 或人工核对。`--exclude-expired` 仍可用于 `all`、`suspended`、
`abnormal` 等其他状态。

```bash
# 当前账号的正常域名导出为 CSV（未停用且未过期，具备建站基本条件）
python spaceship_api.py list-domains --all --status normal --export-csv normal.csv

# 所有账号的正常域名导出为 CSV
python spaceship_api.py list-domains --all --status normal --all-accounts --export-csv all_normal.csv

# 只导出需要的列（逗号分隔，缺省为全部默认列）
python spaceship_api.py list-domains --all --status normal --export-csv mini.csv --csv-fields name,expirationDate,account

# 同时保存一份过滤后的 JSON
python spaceship_api.py list-domains --all --status normal --export-csv normal.csv --output normal.json
```

默认 CSV 列（顺序即列顺序）：`account,name,unicodeName,registrationDate,expirationDate,autoRenew,isPremium,lifecycleStatus,verificationStatus,eppStatuses,suspensions,nsProvider,nameservers,privacyLevel,problems,isExpired,daysUntilExpiry,isSuspended,lockStatus,privacyContactForm,registrantContactId,adminContactId,techContactId,billingContactId,contactAttributes,exportedAt`。CSV 为 `utf-8-sig` 编码，Excel 可直接打开。

其中 `problems` 是**不可用原因**（`suspended` / `expired`，可用则为空），多标签用 `;` 连接，例如 `suspended;expired`。
具体到期时间看 `expirationDate`，过期阶段（宽限期/赎回期）看 `lifecycleStatus`。

新增列说明：

| 列 | 含义 |
|----|------|
| `isExpired` | 按导出时刻判断是否已过期（`TRUE`/`FALSE`；缺失或无法解析日期时为 `FALSE`，此时 `daysUntilExpiry` 为空） |
| `daysUntilExpiry` | 距到期天数：正数=剩余天数，`0`=今天到期，负数=已过期天数；无日期时为空 |
| `isSuspended` | 是否被停用（`suspensions` 非空） |
| `lockStatus` | 转移锁状态：`locked` / `unlocked` / `unknown`（由 `eppStatuses` 判断） |
| `privacyContactForm` | 隐私保护的联系表单开关（`privacyProtection.contactForm`） |
| `registrantContactId` / `adminContactId` / `techContactId` / `billingContactId` | 各角色联系人 ID |
| `contactAttributes` | 联系人属性 ID，多个用 `;` 连接 |
| `exportedAt` | 导出快照时间（UTC ISO-8601），同一次导出所有行相同 |

> `isExpired` / `daysUntilExpiry` / `problems` 都基于 `exportedAt` 这一次快照计算，不会逐行重新取时间。
> 判断规则与 `--status normal` / `--status expired` 一致：缺失或无法解析 `expirationDate` 时按“未过期”保留，并用空的 `daysUntilExpiry` 标记数据缺失。

注意：`--take` 为过滤前获取数量（默认 12），要过滤或导出全部域名请使用 `--all`；单账号按状态/原因/生命周期过滤同理。

### 按停用原因过滤（`--suspension-reason`）

```bash
# 单个账号：必须加 --all（原因过滤在本地进行，默认只取前 12 条）
python spaceship_api.py -a ACCOUNT list-domains --suspension-reason abuse --all --names-only

# 单个原因（子串匹配，raa → raaVerification）
python spaceship_api.py list-domains --all-accounts --suspension-reason raaVerification --export-csv raa.csv

# 多个原因：重复传参或逗号分隔都行
python spaceship_api.py list-domains --all-accounts \
    --suspension-reason abuse --suspension-reason suspendCourt --names-only
python spaceship_api.py list-domains --all-accounts --suspension-reason abuse,suspendCourt --names-only

# 与过期过滤叠加：被停用且未过期
python spaceship_api.py list-domains --all-accounts --suspension-reason abuse \
    --exclude-expired --export-csv abuse_unexpired.csv
```

- 指定 `--suspension-reason` 后**自动等价于 `--status suspended`**，不必重复写。
- **单账号必须加 `--all`**：原因过滤在本地进行，单账号默认只取 `--take`（12）条；不加 `--all` 可能静默返回空或不完整结果。`--all-accounts` 会自动拉全量，无需再写 `--all`。
- 匹配规则：不区分大小写、**子串匹配**（`raa` 命中 `raaVerification`）。
- CSV 的 `suspensions` 列会是 `abuse;raaVerification` 这种分号拼接形式，多原因一目了然。
- 无命中时输出空结果并以退出码 0 结束（不是错误）。

**`--all-accounts` 默认省略没有命中的账号**（22 个账号查一个稀有原因时，不会被 19 个空账号淹没）：

```bash
$ spaceship_api.py list-domains --all-accounts --suspension-reason suspendCourt
...
NOTICE  命中 3 个域名,来自 3 个账号,另有 17 个账号无命中已省略
```

- 查询**失败**的账号不会被省略（错误必须可见）。
- 需要完整账号列表时加 `--include-empty`。
- 导出时同样生效，结论里会带上账号数与省略数：

```bash
$ spaceship_api.py list-domains --all-accounts --suspension-reason suspendCourt --export-csv court.csv
NOTICE  已导出 3 个域名(状态=suspended,来自 3 个账号,另有 17 个账号无命中已省略) → C:\...\court.csv
```

## 其它示例

注册域名：

```bash
python spaceship_api.py register-domain --domain example.com --auto-renew --privacy-level high
```

查询 DNS 记录：

```bash
python spaceship_api.py list-dns --domain example.com
```

更多命令和参数请使用 `-h` 查看帮助。
- 查询联系人：
  ```bash
  python spaceship_api.py get-contact --contact-id 1ZdMXpapqp9...Azf5
  ```

### 异步操作
- 查询异步操作状态：
  ```bash
  python spaceship_api.py get-async --operation-id <id>
  ```

## 输出
- 数据 → stdout;诊断 → stderr,重定向互不干扰。
- **默认 `INFO` 输出过程日志与结果摘要**;写文件时给出**绝对路径**,可直接复制打开:
  ```
  NOTICE  已导出 7 个域名(状态=suspended) → C:\repos\configs\deploy_configs\abuse.csv
  ```
- `--output/-o` 存 JSON,`--export-csv` 导 CSV,`check-account-health --csv` 导健康报告。
- 相对路径、`~`、`..` 都会先规范成绝对路径再写入,父目录不存在会自动创建。
- 想看请求明细:`-v` / `-vv`(DEBUG);想只看警告及以上:`-q`。

## 测试

离线单元测试(不发起真实请求):

```bash
python -m pytest tests/test_spaceship_api.py -q
```

覆盖:分页与 skip/take 语义、204/错误码映射、重试策略(POST 不重试)、
健康状态分类(healthy / 401 / 403+探测 / 429 / 超时 / 全量停用)、
停用原因过滤(子串/大小写/多原因/CSV 原因列)、生命周期过滤(grace1/grace2/redemption)、
配置优先级与旧格式兼容、`update_nameservers` 不污染自身凭证、CSV 导出(含派生状态列与
API 原始字段补充、同次导出时间戳一致)、CLI 退出码、
日志子系统(幂等、级别过滤、INFO 默认级别、`-v`/`-vv` DEBUG 阶梯、按模块覆盖、JSON、
颜色、滚动文件、降噪)、多账号域名探测的失败分类、写文件后的绝对路径提示。

## 更多命令和参数
请运行：
```bash
python spaceship_api.py --help
```
查看所有支持的命令和参数。
