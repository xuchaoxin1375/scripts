[toc]

## Cloudflare 域名配置：SSL、安全加速、邮箱转发与投诉邮件

本文说明域名加入 Cloudflare 账号后，DNS 代理状态、SSL 模式、免费加速与基础安全、网站域名邮箱转发，以及 Cloudflare 投诉通知邮件的实际行为与操作约束。内容对应当前仓库中 `wp_site_deploy` 的 provision 阶段和 `cf_api/cloudflare_dns_tool.py --provision` 的实现。

相关流程边界：

- zone 创建、NS 获取、在 Spaceship 或其他注册商修改 NS、激活等待见 [ReadMe@CF账号添加域名@获取NS与激活.md](ReadMe@CF账号添加域名@获取NS与激活.md)。
- 完整在线部署的参数、配置路径、阶段顺序、退出码与已知限制见 [wp_site_deploy/README.md](wp_site_deploy/README.md)。
- 域名差集检测与补配回访见 [domain_fix/README.md](domain_fix/README.md)。

## 配置项与来源

`wp_site_deploy` 与 `cloudflare_dns_tool.py --provision` 共用同一套 `provision_zone` 实现，但参数来源不同。

| 配置项 | `wp_site_deploy` 来源 | `--provision` 来源 | 模板默认值 | 为空或关闭时的结果 |
| --- | --- | --- | --- | --- |
| `ssl_mode` | `--ssl-mode` 优先；否则读取默认参数 JSON 顶层 `ssl_mode` | `--ssl-mode` 优先；否则读取默认参数 JSON 顶层 `ssl_mode` | `flexible` | 不调用 SSL 设置，`provision_ssl` 为 `skipped`，`--provision` 结果 CSV 为 `no-ssl-mode` |
| 邮箱转发目标 | 按行所属 CF 账号解析：`--forward-email`（整批覆盖）> 账号配置 `forward_email` 列 > 账号注册邮箱 `cf_api_email` > 默认参数 JSON 顶层 `default_forward_email`（仅无注册邮箱账号兜底） | `--provision` 表格 `forward` 列 / `--forward-email` > 账号配置 `forward_email` 列 > 账号注册邮箱 > 默认参数 JSON `default_forward_email`（仅无注册邮箱账号兜底） | 空（默认走账号注册邮箱） | 无可解析目标时跳过邮箱转发，`provision_email` 为 `no-forward-email` |
| 邮箱前缀白名单 | 主表行级 `email_prefixes`/`邮箱前缀`（显式 `catch-all`/`all`/`*` 可切回 catch-all）> `deploy_defaults.json` 的 `cloudflare.default_email_prefixes` > 默认参数 JSON 顶层 `default_email_prefixes` > 空（catch-all） | 使用默认参数 JSON 顶层 `default_email_prefixes`；旧 `--provision` 表格没有行级前缀列 | 空（catch-all） | 为空时保持 catch-all；非空时仅接收列出的前缀并禁用 catch-all |
| `security_mode` | `--security` / `--no-security` 优先；否则读取默认参数 JSON 顶层 `security_mode` | `--security` / `--no-security` 优先；否则读取默认参数 JSON 顶层 `security_mode` | `1` | 不修改基础安全设置；未配置时按关闭处理 |
| 免费加速开关 | `--optimize`（默认）/ `--no-optimize` | `--optimize`（默认）/ `--no-optimize` | 开启 | 不修改加速设置 |
| DNS 记录类型 | `--record-type`，默认 `auto` 按每个域名的入口目标 IP 独立选择 `A` 或 `AAAA`（同一批可混用 IPv4/IPv6） | 按域名表格 `ip` 或 `--server-ip` 自动选择 | `auto` | 无可用 IP 时不生成记录 |
| DNS 代理状态 | 默认开启；`--no-proxied` 关闭 | 默认开启；`--no-proxied` 关闭 | 开启（橙云） | 记录为仅 DNS 解析，不经过 Cloudflare 代理 |
| 泛解析记录 | 默认不写入 `*`；`--include-wildcard` 开启 | 默认不写入 `*`；`--include-wildcard` 开启 | 不写入 | 已存在的 `*` 记录不会被删除 |
| DNS TTL | `--ttl`，默认 `1` | `--ttl`，默认 `1` | `1`（Auto） | 使用 Cloudflare 自动 TTL |
| DNS 目标 IP | 按主表每行解析：显式 `反代服务器` 列优先（基础方案为后端 `ip`，增强反代为独立反代 IP）；列留空或整列缺省时回退该服务器 `ip_reverse`，缺失再回退 `ip` | 域名表格中该域名的 `ip`、`--server-ip` 或账号 `default_server_ip` | `auto` | 无 IP 时不写入 DNS 记录 |

### 账号配置与默认参数配置

Cloudflare 配置拆成两个相互独立的来源，可分别保存、分别指定，也兼容旧版单文件 JSON：

- **账号配置**（`--cf-config` / `--config`）：推荐使用 CSV/Excel（如 `cf_config.csv`），便于用表格批量维护账号；除 `account`、`cf_api_email`、`cf_api_key` 等列外，可用可选列 `forward_email` 为该账号手动指定额外转发目标（留空即可，默认使用该账号注册邮箱 `cf_api_email`）。旧版包含 `accounts` 对象的 `cf_config.json` 仍可继续作为账号配置使用。账号配置默认按 `cf_config.csv`、`cf_config.xlsx`、`cf_config.xls`、旧版 `cf_config.json` 顺序查找。
- **默认参数配置**（`--cf-defaults`）：使用 JSON 文件（通常命名为 `cf_config.json`），只放顶层默认参数 `ssl_mode`、`security_mode`、`default_forward_email`、`default_email_prefixes`，不放账号密码；其中 `default_forward_email` 仅作无注册邮箱账号的旧全局兜底，不再覆盖各账号注册邮箱默认目标；`default_email_prefixes` 为可选邮箱前缀白名单默认值，未配置行内前缀时生效，空值表示 catch-all。模板见 [deploy_configs_templates/cf_config.json](../../../../Config/deploy_configs_templates/cf_config.json)，账号表示例见 [deploy_configs_templates/cf_config_accounts.csv](../../../../Config/deploy_configs_templates/cf_config_accounts.csv)。
- 未显式传 `--cf-defaults` 时的自动配对规则：账号配置为 CSV/Excel 时，读取其同目录下的 `cf_config.json`（存在才使用）；账号配置为旧版 JSON 时，读取该 JSON 自身的顶层字段。显式 `--cf-defaults` 始终优先。
- 项目内其他入口（`wp_site_stage.py` 的 `cf-provision`、`cloudflare_dns_tool.py --provision`、`domain_fix/domain_fix.py`）采用相同的独立配置规则；`domain_fix` 也支持相同的邮箱转发目标解析（域名行 `forward` > `--forward-email` > 账号 `forward_email` > 注册邮箱 > `default_forward_email`）与邮箱前缀白名单（域名行 `email_prefixes` > `default_email_prefixes`）。

默认参数 JSON 示例（不包含账号）：

```json
{
  "ssl_mode": "flexible",
  "security_mode": 1,
  "default_forward_email": "inbox@example.com",
  "default_email_prefixes": ""
}
```

账号表（CSV）示例（表头列名）：

```csv
account,cf_api_email,password,cf_api_key,email_routing_verified,forward_email,notes
account1,your_account@example.com,,your_global_api_key,true,,可选备注
```

注意事项：

- 邮箱转发目标按行所属 CF 账号解析：`--forward-email`（整批显式覆盖）> 账号配置 `forward_email` 列 > 账号注册邮箱 `cf_api_email` > 默认参数 JSON `default_forward_email`（仅无注册邮箱账号兜底）。账号 CSV 提供 `cf_api_email` 时通常不需要再填写 `forward_email`，会自动使用该账号注册邮箱。
- 邮箱前缀白名单解析：主表行内 `邮箱前缀`/`email_prefixes` 显式值优先（非空前缀表示只接收这些前缀，显式 `catch-all`/`all`/`*` 表示切回 catch-all）；行内未配置时取 `deploy_defaults.json` 的 `cloudflare.default_email_prefixes`，其次取 `cf_config.json` 顶层 `default_email_prefixes`，都为空时为 catch-all。设置默认前缀会对所有未显式配置的行生效，批量重跑前先确认影响范围。
- 没有可用的 SSL/安全默认参数来源（例如只有账号 CSV 且同目录没有 `cf_config.json`、也没有传 `--cf-defaults` 或对应命令行参数）时：`provision_ssl` 为 `skipped`，SSL 模式不会被设置；`provision_security` 只包含免费加速的设置结果，基础安全开关不会开启；免费加速仍然默认开启，启动时会输出缺失项警告。邮箱转发仍会按账号注册邮箱解析，只有账号无注册邮箱且无 `forward_email`/旧全局兜底时才为 `no-forward-email`。
- 命令行参数 `--ssl-mode`、`--forward-email`、`--security`/`--no-security`、`--optimize`/`--no-optimize` 始终优先于默认参数 JSON；只跑单个阶段或临时覆盖时可直接传参。
- 显式指定的 `--cf-defaults` 文件必须存在且为合法 JSON 对象；文件缺失或 JSON 格式错误会直接报错，而不是静默跳过默认参数。
- 旧版把 `accounts` 与顶层默认字段放在同一个 `cf_config.json` 的写法仍兼容；新版建议把账号分离到 CSV/Excel，把默认参数放在独立的 `cf_config.json`，两者通过同目录自动配对或分别用 `--cf-config` 与 `--cf-defaults` 指定。

`--provision` 的域名表格支持 `domain,ip,forward,security,ssl,Note` 列，其中 `ip`、`forward`、`security`、`ssl` 可按域名覆盖默认值；`.conf`/`.txt` 表格只读取每行第一个域名。`wp_site_deploy` 的统一建站主表不使用这些 provision 覆盖列，provision 默认值由配置与命令行参数决定。

## 实际配置内容

`wp_site_deploy` 在 CF provision 阶段调用 `provision_zone`，`--provision` 使用同一函数。实际写入内容如下：

| 项目 | 实际设置与行为 | 结果字段 |
| --- | --- | --- |
| DNS 记录 | 完整部署先在 zone/DNS 阶段为每个域名写入 `@`、`www` 两条记录，目标为该行解析出的入口 IP（基础方案为后端 `ip`，增强反代为独立反代 IP；`反代服务器` 列留空时取服务器 `ip_reverse`，缺省回退 `ip`），默认开启代理（橙云）；默认不写泛解析 `*`，显式传入 `--include-wildcard` 时才在 zone/DNS 与 provision 阶段同时写入 `*`。provision 阶段按相同记录名规则与逐行目标再次幂等写入（默认 `@`、`www`；开启时含 `*`）。记录写入采用同名同类型幂等 upsert，内容一致时跳过；`反代服务器` 列只决定 Cloudflare 入口 IP，增强反代时 `routes.map` 仍以后端服务器 `ip` 为回源目标 | `dns_status`、`provision_dns` |
| SSL 模式 | 若 `ssl_mode` 非空，调用 zone 设置接口把 `ssl` 设为指定模式。模板默认 `flexible`：浏览器到 Cloudflare 使用 Cloudflare 颁发的证书，Cloudflare 到源站使用 HTTP，不需要在服务器上创建和安装证书 | `provision_ssl` |
| 基础安全（`security_mode` 开启时） | `always_use_https=on`、`browser_check=on` | `provision_security` |
| 免费加速（默认开启） | `speed_brain=on`、`0rtt=on`、`early_hints=on` | `provision_security` |
| 单项失败处理 | 各项设置逐个容错；失败项写入 `provision_security` 的 `ok=x/y;errors=...` 文本。该失败不会写入域名的 `errors` 列，也不会改变进程退出码 | 查看结果 CSV 的 `provision_security` 列或日志 |

说明：

- `security_level` 不再由 provision 写入。Cloudflare 当前文档只保留 Under Attack 开关，威胁分数固定为 `0`；需要 Under Attack 模式时仅在遭受攻击期间临时开启，不作为日常配置。
- 完整部署与 `wp_site_stage.py cf-zone-dns` / `cf-provision` 的 DNS 目标 IP 按行解析，不再全表统一一个 IP：主表 `反代服务器` 列显式值时覆盖服务器默认 `ip_reverse`（基础方案指向后端 `ip`，增强反代指向独立反代 IP）；该列留空或整列缺省时取 `server_config.json` 的 `ip_reverse`（缺失时取 `ip`）。两种后端工作模式、列取值与 `vps.vps_set` 校验见 [wp_site_deploy/README.md](wp_site_deploy/README.md) 的 **后端工作模式：基础方案与增强反代**。独立的 `cloudflare_dns_tool.py --provision` 仍按其域名表/参数提供的 IP 写入。
- `flexible` 模式要求源站能够通过 HTTP 正常响应，不要在没有源站证书的情况下改为 `full` 或 `strict`；需要修改为其他模式时，应先在源站部署证书。
- 完整部署的 provision 阶段把 `do_activation` 设为关闭，结果 CSV 中的 `provision_activation` 固定为 `skipped`；激活状态由后续 `activation` 阶段写入。

## 免费套餐安全与爬虫防护建议

本节是面向免费套餐 WooCommerce 站点的手动配置建议，不属于 `wp_site_deploy` 或 `--provision` 自动写入范围。目标与 [robots.txt 模板与 Sitemap 更新](../sh/Readme@deploy_wp_full.md) 中的策略一致：提高普通脚本、无头浏览器的抓取成本，让正常浏览器自动通过，同时保留传统搜索引擎和 AI 搜索引用的流量。

### 功能选型

| 功能 | 免费套餐可用性 | 实际效果 | 建议 |
| --- | --- | --- | --- |
| DNS 代理（橙云） | 可用 | 让域名流量经过 Cloudflare 边缘，是所有边缘安全功能的前提 | 保持开启；现有 DNS 写入默认开启代理 |
| Always Use HTTPS 与免费加速 | 已由 provision 自动写入 | 跳转 HTTPS，启用 `speed_brain`、`0rtt`、`early_hints` | 保持开启，即 `security_mode=1` 与默认的 `--optimize` |
| Browser Integrity Check | 已由 provision 写入 `browser_check=on` | 检查异常或缺失的 HTTP 头，默认 Python UA 等客户端可能收到 403 与错误 1010 | 保持开启；合法 API 或监控客户端被返回 1010 时，让它发送可识别的 `User-Agent`，不需要伪装成浏览器 UA |
| WAF 自定义规则 + Managed Challenge | 可用；免费套餐有自定义规则额度，支持除 Log 外的动作，不支持正则表达式 | 对命中规则的请求动态选择非交互 JavaScript 验证或交互验证；大多数正常浏览器自动通过，`curl` 或 Python 脚本通常收到 403 与 `cf-mitigated: challenge` | 推荐作为主要的脚本拦截手段，优先用于登录、后台、XML-RPC 等高风险路径，使用 Managed Challenge 而不是 Block |
| Bot Fight Mode | 可用，全站开关 | 对云主机、无头浏览器等已知机器人模式发出计算型挑战；浏览器可自动通过，脚本无法执行 JavaScript | 仅建议没有 API、支付回调且不依赖搜索流量的简单站点开启；WooCommerce 主站默认不推荐开启，详见下文 |
| AI Crawler and Agent access policies | 可用，原 Block AI bots 设置 | 可分别设置 Search、Agent、Training 三类 AI 流量的动作：允许、拦截、仅通过 robots.txt 拒绝 | 推荐配置为 Search 允许、Agent 允许、Training 拦截或拒绝，与 robots 模板放行 AI 搜索、拒绝训练的取向一致；不要整体拦截全部 AI 爬虫 |
| AI Labyrinth | 可用 | 向页面注入仅爬虫可见的 `nofollow` 蜜罐链接，让不遵守规则且抓取蜜罐的 AI 爬虫陷入迷宫；遵守 no-crawl 指令的爬虫会忽略这些链接 | 可选开启；不影响页面外观与 SEO，也不会拦截遵守规则的允许爬虫，它不属于阻断措施 |
| Managed robots.txt / Bot Preference Sync | 可用 | 在源站 `robots.txt` 前追加 Cloudflare 托管指令与 Content Signals 内容 | 当前不要开启；仓库的 `robots.txt` 模板是唯一维护来源，已有默认拒绝组、训练爬虫拒绝组和三条 Sitemap，追加内容会引入第二个 `User-agent: *` 组并可能产生冲突或重复规则 |
| Under Attack Mode | 可用 | 对所有访问者展示 Managed Challenge | 仅在站点遭受攻击时临时开启，不作为日常配置，否则会影响 API、监控和正常自动化 |
| Super Bot Fight Mode | 需要 Pro 及以上 | 可按机器人类别设置动作、放行已验证机器人、支持跳过规则和静态资源保护 | 免费套餐不可用，不在本节配置范围 |

### 推荐落地方案

- **保持自动配置的基线**：通过 `--security` 或默认参数 JSON 顶层 `security_mode=1` 保持 Always Use HTTPS 与 Browser Integrity Check 开启。浏览器完整性检查不占用 WAF 自定义规则额度，能先挡掉一部分默认 `Python-urllib`、异常请求头等低质量客户端。只配置了账号 CSV/Excel、没有默认参数 JSON 且未传 `--security` 时，基础安全开关不会开启。
- **用 WAF 自定义规则做定向挑战**：在 Cloudflare 控制台的 **Security rules** 中创建自定义规则，动作选择 **Managed Challenge**。优先覆盖 `/wp-login.php`、`/xmlrpc.php` 和 `/wp-admin/`，同时排除 `/wp-admin/admin-ajax.php` 等 WooCommerce 或插件依赖的 AJAX 入口。Managed Challenge 对正常浏览器通常无感通过，只有可疑请求才会要求点击，脚本则无法通过并收到 403。
- **全站挑战需要先列排除项**：如果希望商品页也出现“`curl` 收到 403、浏览器正常打开”的效果，可以在自定义规则中把范围扩大到公开页面，但启用前必须确认并排除以下流量，启用后还要观察 Cloudflare 的 Security Events：
  - 已验证机器人，可用规则语言字段 `cf.client.bot` 配合 Skip 动作放行；如果放行的 AI 搜索爬虫不在已验证列表内，还要按其 User-Agent 额外放行，否则会与 robots 模板允许 AI 搜索索引的策略冲突。
  - WooCommerce 必需接口与回调：`/wp-admin/admin-ajax.php`、`/wp-json/`（区块编辑器、Store API 等可能依赖）、`/wc-api/` 以及带 `wc-api=`、`wc-ajax=` 查询参数的支付或前端回调。
  - 实际使用的支付网关 Webhook 或异步通知地址，以及站点静态资源；具体路径以启用的插件为准。
  - 全站挑战容易触发支付失败或 AI 搜索收录下降，无法确认排除项时，建议只挑战登录、后台与 XML-RPC 等高危路径。
- **按需设置 AI 爬虫策略**：在 **Security → Settings → Bot traffic → AI Crawler and Agent access policies** 中，将 Search 与 Agent 保持为允许，将 Training 设为拦截或拒绝。需要额外在边缘拦截不遵守 `robots.txt` 的训练爬虫时可选择拦截；Cloudflare 说明 Training 动作也适用于同时用于搜索和训练的混合用途爬虫，调整后要核对允许的 AI 搜索爬虫和常规搜索引擎仍能正常抓取。
- **保持 `robots.txt` 单一来源**：继续由 [robots.txt 模板](../sh/robots.txt) 和部署脚本维护规则与 Sitemap，不启用 Bot Preference Sync。如果以后改由 Cloudflare 管理 robots 指令，开启后必须用浏览器或 `curl` 检查实际返回的 `/robots.txt`，确认追加的 `User-agent: *` 组没有与模板的默认拒绝规则冲突。
- **可不开启 AI Labyrinth**：它是可选的蜜罐措施，对遵守规则的允许爬虫没有影响；如果不想让 Cloudflare 向 HTML 注入额外链接，保持关闭即可。

### Bot Fight Mode 的取舍

Bot Fight Mode 是免费套餐的一键式方案，开启后普通脚本和部分无头浏览器会收到计算型挑战，正常浏览器通常自动通过，表面效果与上述定向 Managed Challenge 相似，但在 WooCommerce 场景有明显限制：

- Bot Fight Mode 在全站生效，没有路径范围，也不能用 WAF 自定义规则、Page Rules 或 Skip 动作跳过；唯一的例外方式是在 IP Access Rules 中命中请求，或者关闭整个功能，或者升级到 Super Bot Fight Mode。
- 官方文档明确提示它可能挑战 API 或移动应用流量；当前文档也没有承诺对已验证搜索引擎爬虫完全豁免，社区中存在开启后误伤搜索爬虫的报告。启用后应在 Security Events 中按 Service 字段观察是否有 `Bot Fight Mode` 拦截正常流量。
- 如果站点没有支付回调、API、监控探测，也不依赖搜索或 AI 搜索流量，只想要一个开关式的脚本拦截，可以开启 Bot Fight Mode；否则更推荐关闭它，改用按路径控制的 Managed Challenge 自定义规则。

### 验证与排查

- 验证脚本是否被挑战：执行 `curl -sI https://www.example.com/`，被 Managed Challenge 或 Bot Fight Mode 挑战时通常返回 403，并带有 `cf-mitigated: challenge` 响应头；普通 403 拦截页没有该响应头。
- 验证浏览器：用正常浏览器访问同一路径，Managed Challenge 大多数情况下自动显示成功并跳转，只有可疑时才会出现交互验证。
- 区分拦截来源：Cloudflare 的 Block 规则、速率限制、Under Attack Mode、Browser Integrity Check 错误 1010 和源站自身的 403 都可能表现为 403，需要结合响应头、错误码与 Security Events 的 Service 字段判断。

官方依据与更新日期（2026-12-21 核对）：

- [Cloudflare 免费套餐 Bot 功能](https://developers.cloudflare.com/bots/plans/free/)
- [Bot Fight Mode](https://developers.cloudflare.com/bots/get-started/bot-fight-mode/)
- [WAF 自定义规则](https://developers.cloudflare.com/waf/custom-rules/)
- [Challenge Pages 与 Managed Challenge](https://developers.cloudflare.com/cloudflare-challenges/challenge-types/challenge-pages/)
- [识别 Challenge 响应头](https://developers.cloudflare.com/cloudflare-challenges/challenge-types/challenge-pages/detect-response/)
- [Browser Integrity Check](https://developers.cloudflare.com/waf/tools/browser-integrity-check/)
- [AI Crawler and Agent access policies](https://developers.cloudflare.com/bots/additional-configurations/block-ai-bots/)
- [AI Labyrinth](https://developers.cloudflare.com/bots/additional-configurations/ai-labyrinth/)
- [Managed robots.txt 设置](https://developers.cloudflare.com/bots/additional-configurations/managed-robots-txt/)

## 安全配置只读审计

`cloudflare_dns_tool.py --audit-security` 提供只读审计模式，不修改任何 DNS、zone 设置、WAF 规则或 Bot Management 配置。适合批量建站后核对免费套餐安全基线与 robots.txt 是否按预期落地；发现的问题会以警告或错误列出，不会自动修复。

```bash
# 审计指定域名并导出 CSV
python $pys/cf_api/cloudflare_dns_tool.py --audit-security `
  --audit-domain example.com `
  --audit-output /path/to/security-audit.csv

# 审计账号下所有 active zone，跳过 robots.txt 的 HTTP 抓取
python $pys/cf_api/cloudflare_dns_tool.py --audit-security --zone-status all --audit-no-http
```

模式与参数：

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `--audit-security` | 关闭 | 进入只读审计模式；不能与更新、删除、添加、导出、`--provision`、`--list-zones`、`--list-dns`、`--find-domain` 同时使用 |
| `--audit-domain ZONE` | 审计符合 `--zone-status` 的全部 zone | 限定审计域名，可重复指定；域名不存在时记为 `error` 并返回非零退出码 |
| `--audit-output PATH` | 不写文件 | 审计结果 CSV 路径（UTF-8-SIG），父目录自动创建 |
| `--audit-no-http` | 开启 HTTP 检查 | 跳过抓取 `https://www.<zone>/robots.txt` |
| `--zone-status` | `active` | 沿用全局参数；`all` 时包含非 active zone |

每个 zone 检查以下项目：

- DNS 代理：`@` 与 `www` 是否存在 A/AAAA/CNAME 记录以及是否开启橙云代理。
- zone 设置：`browser_check=on`、`always_use_https=on`；记录 `security_level`，若为 `under_attack` 给出警告。
- WAF 自定义规则：读取 `http_request_firewall_custom` 阶段入口规则集，统计规则数量与动作，检查是否存在 Managed Challenge、Challenge 或 JS Challenge 规则。
- Bot Management：读取 `fight_mode`、`ai_search`、`ai_user`、`ai_training`、`bot_preference_sync_enabled` 与 `crawler_protection`，按本文推荐策略检查：Bot Fight Mode 宜关闭、AI Search 与 Agent 宜保持允许、AI Training 宜拦截或拒绝、Bot Preference Sync 宜关闭。
- robots.txt：HTTP 抓取 `https://www.<zone>/robots.txt`（可用 `--audit-no-http` 跳过），检查 HTTP 状态、是否纯 ASCII、是否包含当前域名的三条 Sitemap，以及是否混入 Cloudflare 托管内容（`BEGIN Cloudflare Managed content` 或 `Content-signal:`）。

权限、结果与边界：

- API Token 除读取 zone、DNS 与 zone 设置的权限外，读取 WAF 自定义规则需要 `Zone WAF Read`，读取 Bot Management 需要 `Bot Management Read`。缺少某项权限时对应字段留空并在 `errors` 中记录，审计继续检查其余项目，退出码为 `1`。
- 退出码：`0`=审计完成且无读取/查找错误（允许存在警告）；`1`=存在 API 读取错误、账号读取错误或指定域名未找到。警告项不改变退出码，适合先看 CSV 的 `result` 与 `warnings` 列。
- CSV 列：`result`（`ok`/`warn`/`error`）、`account`、`zone`、`zone_id`、`zone_status`、`dns_proxy`、`browser_check`、`always_use_https`、`security_level`、`waf_rule_count`、`waf_actions`、`bot_fight_mode`、`ai_search`、`ai_user`、`ai_training`、`bot_preference_sync`、`ai_labyrinth`、`robots_http_status`、`robots_ascii`、`robots_sitemap_count`、`robots_sitemap_ok`、`robots_managed_content`、`warnings`、`errors`、`timestamp`。
- WAF 规则统计只读取阶段入口规则集，不展开 `execute` 动作引用的自定义规则集；`robots.txt` 抓取直连目标域名，可能受到 WAF Challenge、网络或代理影响，不代表搜索引擎爬虫的实际抓取结果。

## 激活状态与配置时序

DNS 记录、SSL 模式、基础安全与免费加速在 `pending` zone 上即可写入，不要求先激活。只有 Cloudflare Email Routing 要求 zone 为 `active`；未激活时调用返回 403/code 2009，当前实现把邮箱步骤记为 `deferred:requires-active-zone`，待激活后补配。

| 入口 | DNS、SSL、基础安全/加速 | 激活等待 | 邮箱转发 |
| --- | --- | --- | --- |
| 完整部署 `wp_site_deploy` | provision 阶段在激活等待之前执行，`do_activation=False`，新 zone 此时通常为 `pending` | 后续 activation 阶段轮询，默认约 10 分钟窗口 | 首次未激活记 `deferred:requires-active-zone`，激活等待后自动补配一次 |
| PowerShell `Add-CFZoneConfig` | 调用 `--provision --no-activation`，立即写入 | 不等待 | 未激活记 `deferred:requires-active-zone`，激活后重新运行命令补配 |
| 单独运行 `cloudflare_dns_tool.py --provision` | 先写入 DNS、SSL、基础安全/加速 | 配置写入之后、邮箱配置之前轮询到 `active` 或超时，默认 300 秒、每 5 秒一次 | 等待到 `active` 才配置；超时仍为未激活时记 `deferred:requires-active-zone` |
| 单独运行 `cloudflare_dns_tool.py --provision --no-activation` | 立即写入 | 跳过 | 未激活时直接记 `deferred:requires-active-zone` |

`--no-activation` 只跳过激活等待，不会跳过 DNS、SSL、基础安全或加速配置。`provision_zone` 的步骤顺序固定为 DNS → SSL 模式 → 基础安全/加速 → 可选激活等待 → 邮箱转发，单项失败只写入对应状态列，不中断其它步骤。

## 网站域名邮箱转发

Cloudflare Email Routing 用于接收发往网站域名地址的邮件，并按规则转发到目标邮箱。默认实现设置 catch-all 规则，把所有收件地址转发到按行所属 CF 账号解析出的目标邮箱（默认该账号注册邮箱；可用 `--forward-email` 或账号配置 `forward_email` 列覆盖）。配置主表 `邮箱前缀` / `email_prefixes` 或默认 `default_email_prefixes` 后进入前缀白名单模式：只接受列出的前缀，流程会自动创建托管命名规则并禁用 catch-all；具体配置与顺序见 [Cloudflare 域名邮箱(Email Routing)：用法、限制、API 与工具支持](ReadMe@Cloudflare域名邮箱@EmailRouting.md)；用专用中转域名集中接收一批账号邮件时的账号归属、多跳链路和同域循环坑见该文 **专用中转域名与衍生账号架构**。需要单独管理目标邮箱、任意命名规则、catch-all、子地址或只配置邮箱路由时，可使用配套 [cloudflare_email_routing_tool.py](cf_api/cloudflare_email_routing_tool.py)，用法见 [cf_api/ReadMe.md](cf_api/ReadMe.md)。

需要注意它的边界：

- 它是转发规则，不创建可登录的独立邮箱，也不负责网站发送外发邮件。
- 它只处理收件地址属于该 zone 域名的邮件，不会处理发往 Cloudflare 账号注册邮箱的通知邮件。
- 只有 zone 状态为 `active` 且目标邮箱已经完成验证时，邮箱转发才会真正配置完成。
- 转发目标不能与当前 zone 同域（例如给 `t.example` 配 `owner@t.example`）：Email Routing 没有本地邮箱，同域目标会再次进入本 zone 路由并形成循环退信；自动配置会在写入前返回 `error:` 拒绝，`cf-status` 会对已有配置告警。

### 前置条件与配置步骤

1. 转发目标默认使用该行所属 CF 账号的注册邮箱（`cf_api_email`），无需手工填写；需要手动指定时可用 `--forward-email`（整批覆盖）或账号配置 `forward_email` 列（按账号覆盖）；只有账号没有注册邮箱时才回退到默认参数 JSON 的 `default_forward_email`。额外指定的个人邮箱（如 Gmail）必须在当前 CF 账号中完成验证，否则不能作为该账号的转发目标。目标邮箱与当前 zone 同域时会在写入前直接返回 `error:` 拒绝（防转发循环），不修改 DNS/MX/路由或规则。
2. 确保 zone 已激活。Email Routing 要求 zone 为 `active`，未激活时 Cloudflare 返回 403/code 2009；当前实现会先把状态记为 `deferred:requires-active-zone`，不修改 DNS、MX 或路由。
3. 完成目标邮箱验证。`configure_email_routing` 会先检查目标邮箱是否已在当前 Cloudflare Email Routing 地址列表中验证；目标地址是账号级资源，在一个账号已验证不适用于其它账号：
   - 未验证时会创建或保留该地址，返回 `pending_verification`，不会修改 MX/SPF/DKIM、不会启用路由、不会设置 catch-all，转发配置保持无效/待验证；
   - 普通目标邮箱会收到验证邮件，需要人工点击验证链接后重新运行配置；若目标就是当前 CF 账号的注册邮箱，Cloudflare 通常会自动视为已验证而无需点击验证邮件，实际以目标地址 API 状态为准。
4. 目标邮箱验证通过后，脚本会查询 Cloudflare 要求的 MX/SPF/DKIM 记录并逐条幂等写入，任一条写入失败即返回 `error:邮箱路由所需 DNS 记录写入失败...` 且不继续启用或修改路由；全部写入成功后启用 Email Routing。未配置邮箱前缀时把 catch-all 转发规则指向目标邮箱；配置了邮箱前缀白名单时，为每个前缀创建/启用带 `wp-site:prefix:` 标记的 literal forward 规则，先回读确认前缀规则生效，再停用旧托管前缀规则（停用不删除），最后禁用 catch-all。规则创建/更新失败或存在非托管冲突时保持 catch-all 原状态并返回错误；从白名单切回 catch-all 时先恢复 catch-all 再停用托管规则。详见 [Cloudflare 域名邮箱说明](ReadMe@Cloudflare域名邮箱@EmailRouting.md)。

### 在完整部署中的时序

`wp_site_deploy` 的阶段顺序是：创建/复用 zone 并写 DNS → 并行执行 NS 更新、CF provision、宝塔建站 → 维护 nginx → 等待激活。DNS、SSL 模式、基础安全与加速在 provision 阶段直接写入，不等待激活；只有邮箱转发延后到激活后，各入口差异见上文 **激活状态与配置时序**。

因此：

- 新加入的 zone 在 provision 执行时通常还是 `pending`，邮箱转发会得到 `deferred:requires-active-zone`。
- 激活等待结束后，`wp_site_deploy` 会对已经是 `active` 且邮箱状态为 `deferred:requires-active-zone` 的域名自动补配一次邮箱转发（沿用该行或默认的邮箱前缀白名单模式）；不需要为了等待激活后的邮箱步骤再手工重跑整条命令。
- 如果目标邮箱在当前 CF 账号中尚未验证，自动补配会得到 `pending_verification`，需要人工在目标邮箱点击验证邮件后重跑部署命令（或单独运行 `cloudflare_dns_tool.py --provision`）；若目标就是该账号注册邮箱通常自动验证；如果 zone 在等待预算内仍未激活，则等激活后再重跑。`domain_fix.py` 的激活回访也有类似的激活后补配逻辑。

### 结果状态

| 状态 | 含义 | 处理方式 |
| --- | --- | --- |
| `ok` | 邮箱转发已启用并按当前模式完成配置（`catch-all` 或 `prefix-only` 前缀白名单） | 用目标邮箱发送测试邮件确认收信；结合 `provision_email_mode` / `provision_email_prefixes` 核对模式 |
| `pending_verification:<信息>` | 目标邮箱尚未验证，未修改 DNS/MX/路由 | 在目标邮箱点击验证邮件后重跑 |
| `deferred:requires-active-zone` | zone 尚未激活，整步延期 | 等待 zone 变为 `active`；完整部署会在激活等待结束后自动补配一次，并沿用该行的邮箱前缀模式 |
| `no-forward-email` | 账号无注册邮箱，且未配置 `forward_email` 列、`--forward-email` 或 `default_forward_email` | 在账号配置中填 `cf_api_email`/`forward_email`，或使用 `--forward-email`/默认参数 JSON |
| `error:<信息>` | 目标与当前域名同域（防转发循环）、调用接口、写入邮箱所需 DNS 记录、设置 catch-all、创建/更新前缀规则、回读确认或关闭 catch-all 失败 | 根据错误信息排查后重跑；同域目标需改为外部已验证真实邮箱；邮箱所需 DNS 记录写入失败时不继续启用或修改路由；白名单模式失败时 catch-all 未被关闭，托管规则沿用停用不删除语义 |

说明：邮箱路由需要的 MX/SPF/DKIM 记录在 `configure_email_routing` 中逐条 upsert；任一条写入失败时返回 `error:邮箱路由所需 DNS 记录写入失败...`，不继续启用路由或修改转发规则，也不写入成功部署记录，重跑会幂等重试缺失记录。

## SSL 生效等待与更换 Cloudflare 账号

### 证书生效延迟

- 把 SSL 模式设置为 `flexible` 是 zone 级设置，可在 `pending` 状态写入；`provision_zone` 先写 SSL、基础安全与加速，再按需等待激活，因此单独运行 `--provision` 时 SSL 也不会被激活等待阻塞。但 Cloudflare 为域名签发边缘证书需要时间，常见为几分钟到数小时，少数情况更久。
- 证书签发完成前，即使 zone 已经是 `active`，浏览器访问 HTTPS 也可能出现证书错误或握手失败；这属于等待期的现象，不是每次都要修改配置。
- 当前工具没有查询证书签发状态的步骤，也不等待证书生效；激活等待只判断 zone 状态是否为 `active`。
- 等待期间不要反复删除重加 zone 或频繁改配置；如果配置 API 有失败，按 provision 结果中的 `provision_ssl` / `provision_security` 字段补齐。

### 极端延迟时更换 Cloudflare 账号

更换账号没有自动化命令，需要按以下顺序手动处理：

1. 确认当前账号的 zone 已经是 `active`，并且 DNS 记录、SSL 模式等配置没有未修复的 API 错误，再判断是否为证书异常延迟。
2. 在旧 Cloudflare 账号中处理该 zone：使用 Cloudflare 的转移流程，或在确认可以重建的前提下删除旧 zone。同一域名同一时间只能存在于一个 Cloudflare 账号；删除 zone 会一起移除该账号中的 DNS 记录与 zone 设置。
3. 在账号配置中准备目标 CF 账号，重新执行部署并指定新的 `--cf-account`。部署会创建新 zone、写入 DNS、执行 provision；邮箱转发默认使用新账号注册邮箱（或该账号的 `forward_email` 列 / `--forward-email`），SSL 与安全参数可通过默认参数 JSON（`--cf-defaults` 或同目录 `cf_config.json`）或 `--ssl-mode`、`--security` 等命令行参数提供。
4. 新账号中的 zone 会分配新的两条 nameservers；NS 是按 zone 分配的，不能沿用旧账号的 NS。需要重新在注册商处改为新 NS，Spaceship 可用脚本提交，其他注册商需要在控制台手动修改。
5. 等待 NS 传播和 zone 激活，再检查 HTTPS 和邮箱转发。新账号若仍出现证书长时间未生效，只能继续等待或再次评估账号/域名状态。

## 投诉邮件与网站域名邮箱转发的区别

三种容易混淆的邮件链路如下：

| 邮件类型 | 目的地 | 路由方式 | 由谁配置 | 备注 |
| --- | --- | --- | --- | --- |
| 网站用户发来的邮件 | 发往网站域名下的地址（例如 `support@example.com`） | 网站域名 MX → Cloudflare Email Routing → 命名规则（如配置了邮箱前缀白名单）或 catch-all 转发到目标邮箱 | 本流程的邮箱转发配置（`configure_email_routing`） | 需要 zone `active` 且目标邮箱在当前账号已验证；白名单模式仅接受列出的前缀 |
| 邮箱转发目标验证邮件 | 发往按账号解析出的目标邮箱（普通额外邮箱） | Cloudflare Email Routing 向目标地址发送验证邮件 | 首次创建目标地址时由 Cloudflare 发出 | 需要人工点击验证链接；账号注册邮箱通常自动验证 |
| Cloudflare 投诉/滥用通知 | 发往 Cloudflare 账号注册邮箱 | Cloudflare Trust & Safety 向账号邮箱发送通知，不经过网站域名的 Email Routing / catch-all | 账号级邮箱自身管理 | 现有投诉邮件处理脚本记录的来源为 `abuse@notify.cloudflare.com` |

结论：

- **网站域名邮箱转发**配置的是按行所属 CF 账号解析出的目标邮箱（默认该账号注册邮箱），只影响发往网站域名的邮件。
- **Cloudflare 投诉通知**走 Cloudflare 账号本身的注册邮箱，和网站域名的 catch-all 无关；即使关闭网站域名邮箱转发，投诉通知仍会发送到该账号邮箱；反过来，把网站域名邮件转发到某邮箱也不会把投诉通知自动转过去。
- 如果希望集中处理投诉邮件，需要在 Cloudflare 账号注册邮箱对应的邮箱侧设置转发或规则，再把导出的 `.eml` 文件交给 [get_cf_complaint_emails_summary.py](get_cf_complaint_emails_summary.py) 解析。

投诉邮件处理脚本的使用方式：

- 把导出的 `.eml` 文件与脚本放在同一目录，运行 `python get_cf_complaint_emails_summary.py`，脚本扫描当前目录的 `.eml` 并生成 `Cloudflare_Abuse_Data_Final.xlsx`。
- 脚本不连接邮箱或调用 IMAP，只处理本地 `.eml` 文件；主要过滤来源为 `abuse@notify.cloudflare.com`。

## 结果字段与核对

`wp_site_deploy` 的结果 CSV 中与本章相关的字段：

| 字段 | 含义 |
| --- | --- |
| `dns_status` | zone/DNS 阶段写入 `@`、`www`（开启 `--include-wildcard` 时还包含 `*`）的结果，每个记录格式为 `名:状态` |
| `provision_activation` | provision 返回的激活状态；完整部署中固定为 `skipped`，以 `activation` 列为准 |
| `provision_dns` | provision 阶段对 `@`、`www` 的 DNS 写入结果 |
| `provision_email` | 邮箱转发结果，取值见上文状态表 |
| `provision_email_mode` | 邮箱转发模式：`catch-all` 或 `prefix-only`（旧部署记录可能为空） |
| `provision_email_prefixes` | 邮箱前缀白名单，逗号分隔的小写前缀；`catch-all` 模式为空 |
| `provision_ssl` | SSL 设置结果；未配置 `ssl_mode` 时为 `skipped` |
| `provision_security` | 基础安全与免费加速的逐项结果汇总，共 5 项，例如 `ok=5/5` 或 `ok=3/5;errors=...` |
| `provision_error` | provision 阶段的整体错误 |
| `activation` | 激活等待阶段的 zone 状态 |

常用核对命令：

```powershell
# 查看 zone 状态
python $pys/cf_api/cloudflare_dns_tool.py --list-zones --zone-status all

# 查看某个域名的 DNS 记录（核对 @、www、MX、SPF、DKIM；如显式开启泛解析，再核对 *）
python $pys/cf_api/cloudflare_dns_tool.py --list-dns example.com

# 单独补配配置；--no-activation 只跳过激活等待，DNS/SSL/安全/加速仍会写入
python $pys/cf_api/cloudflare_dns_tool.py --provision `
  --provision-table /path/to/domains.csv `
  --config /path/to/cf_config.csv `
  --ssl-mode flexible `
  --forward-email inbox@example.com `
  --security `
  --no-activation `
  --provision-output /path/to/provision.csv
```

## 相关文档

- [建站命令行说明](Readme@建站命令行说明.md)
- [Cloudflare 账号添加域名、获取 NS 与激活](ReadMe@CF账号添加域名@获取NS与激活.md)
- [wp_site_deploy 部署说明](wp_site_deploy/README.md)
- [Cloudflare DNS 工具说明](cf_api/ReadMe.md)
- [域名差集修复工具](domain_fix/README.md)
