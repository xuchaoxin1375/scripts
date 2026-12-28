[toc]

## Cloudflare 域名邮箱(Email Routing)：用法、限制、API 与工具支持

本文说明在 Cloudflare 账号中为已激活域名启用 **Email Routing**(电子邮件路由)接收并转发邮件的配置方式、常见用法、风险与限制、Cloudflare API 能力，以及本仓库与参考项目 [cf_dashboard](https://github.com/xuchaoxin1375/cf_dashboard) 的配套支持。

Cloudflare 当前文档已将 Email Routing 归入 **Cloudflare Email Service**(云邮件服务)体系；控制台入口为 **Compute > Email Service > Email Routing**，部分旧文档或界面仍显示为 Email Routing 或 Email。Email Routing 继续按原方式工作，已有配置无需迁移。本文事实以 2026-12-23 核对的官方文档、社区反馈和本仓库代码为准；Cloudflare 的套餐、额度和控制台路径可能继续调整，实际操作前以控制台和官方文档为准。

相关文档：

- [Cloudflare 域名配置、SSL、邮箱转发与投诉邮件](ReadMe@Cloudflare域名配置@SSL@邮箱转发与投诉邮件.md)：本仓库 `wp_site_deploy`、`cloudflare_dns_tool.py --provision` 与 `Add-CFZoneConfig` 当前使用的邮箱转发配置流程和状态字段。
- [Cloudflare DNS 工具说明](cf_api/ReadMe.md)：`cloudflare_dns_tool.py` 的能力、参数与库方法。
- [wp_site_deploy 部署说明](wp_site_deploy/README.md)：建站流程、`cf-provision` 与 `cf-status` 的参数和结果字段。
- [在 Cloudflare 账号中添加域名并激活](ReadMe@CF账号添加域名@获取NS与激活.md)：zone 激活与 NS 修改流程。

## 结论摘要

- **Email Routing 是收信转发服务，不是独立邮箱。** Cloudflare 接收发往域名的邮件，按路由规则转发到账号内已验证的目标邮箱或交给 Worker 处理；Cloudflare 不提供可登录的邮箱账号，也不提供 IMAP/POP 收信、邮件存储、搜索、日历或联系人功能。
- **转发目标邮箱是账号级资源。** 同一个 Cloudflare 账号下只需添加并验证一次目标邮箱，即可被该账号下多个域名复用；不同 Cloudflare 账号之间不共享，一个账号已验证的地址在另一个账号中仍为未验证，域名转移到另一个账号后需要在新账号重新添加并验证目标邮箱。若目标地址就是该 Cloudflare 账号自身的注册邮箱，Cloudflare 通常会直接视为已验证并跳过单独的验证邮件；官方文档未单独承诺该例外，实际以目标地址 API 的 `verified` 字段或 `cf-status` 为准。
- **“创建多个同域名后缀邮箱”通常是指创建多个转发地址或别名。** 可以用命名路由规则、catch-all 规则或子地址(`+` 后缀)实现；这些地址最终都转发到已验证的目标邮箱，并不是多个独立邮箱。用于接收验证码在技术上可行，也是常见的域名别名用法，但存在平台风控、垃圾邮件、账号找回和合规风险，不适合作为批量注册或规避平台限制的工具。
- **转发目标不能是当前 zone 同域地址。** Email Routing 不是本地邮箱，把某域名的 catch-all 或规则指向同域地址会再次进入同一 zone 的路由并形成循环退信；自动配置会拒绝此类目标，`cf-status` 会告警。用专用中转域名批量提供地址时，中转域名应托管在独立账号并用外部真实邮箱作为目标，见下文 **专用中转域名与衍生账号架构**。
- **Cloudflare API 已覆盖主要管理能力。** 支持账号级目标地址的增删查改、zone 级启用/停用/设置、按收件人匹配的命名规则、catch-all 规则和所需 DNS 记录查询；普通目标邮箱仍需收件人点击 Cloudflare 验证邮件（账号注册邮箱通常自动验证），当前 API 参考未列出独立的重发验证接口。
- **邮件发送是另一项能力。** Email Routing 只负责入站；对外发信或回信需要 **Email Sending**([邮件发送](https://developers.cloudflare.com/email-service/get-started/send-emails/))，其域名接入配置、DNS 记录、套餐限制和额度独立于 Email Routing，且当前仍为 Beta。
- **本仓库已接入 Email Routing 常用管理能力。** `cloudflare_dns_tool.py` 提供目标地址、规则、设置与 catch-all 底层方法；`--provision`、`wp_site_deploy` 与 `Add-CFZoneConfig` 可自动配置网站域名 catch-all 转发；`cf-status` 可只读核对建站表状态；独立的 `cloudflare_email_routing_tool.py` 支持目标邮箱列表/添加/删除、命名规则列表/创建/更新/删除、catch-all 设置、子地址开关、仅邮箱路由 setup 与只读 status。重发验证（API 参考未提供）、停用路由/解锁记录、Worker 动作管理和 Email Sending 仍未接入 CLI。`cf_dashboard` 提供账号级目标邮箱和 zone 级 catch-all 的 WebUI 管理。

## 邮件链路与能力边界

```mermaid
flowchart LR
    A["外部发件人"] --> B["域名 MX<br>route1/2/3.mx.cloudflare.net"]
    B --> C["Cloudflare Email Routing"]
    C --> D["命名规则 / catch-all<br>或 Worker"]
    D --> E["已验证目标邮箱<br>(账号级复用)"]
```

**收信链路**为：发件人按域名 MX(Mail Exchange, 邮件交换记录)把邮件投递到 Cloudflare，Cloudflare 按目标收件地址匹配命名路由规则，未命中时再看 catch-all，最后转发到已验证的目标邮箱或交给 Worker。目标邮箱可以是个人邮箱或其他真实邮箱服务。

Email Routing 能实现的效果：

| 需求 | 实现方式 | 说明 |
| --- | --- | --- |
| 接收发往域名的邮件 | 启用 zone 的 Email Routing 并配置规则 | 需要域名使用 Cloudflare DNS、zone 为 `active`、目标邮箱已验证 |
| 接收 `support@example.com` 等指定地址 | 创建命名路由规则，匹配收件地址后转发 | 每个规则匹配一个收件地址模式；建站流程可通过主表 `邮箱前缀` 白名单自动创建并维护托管规则 |
| 仅接受指定前缀（白名单） | 创建/启用对应前缀的命名转发规则并禁用 catch-all | 未列入前缀的地址会被拒绝；仅通过建站流程维护的前缀规则带 `wp-site:prefix:` 名称标记 |
| 任意前缀都接收 | 启用 catch-all，动作为转发到已验证目标 | 未命中命名规则的邮件全部进入 catch-all；只支持根域名 apex；默认模式 |
| 在地址上附带用途标签 | 开启子地址(subaddressing)后使用 `user+标签@example.com` | 命中 `user@example.com` 的规则；`+标签` 保留给 Worker 和活动日志查看 |
| 过滤或丢弃特定地址 | 创建动作为 `drop` 的规则 | 不转发，也不要求目标地址 |
| 自定义处理、过滤、存档或转发到多个地址 | 规则动作选择 Worker，在 Worker 中调用 `forward()`、`reply()` 或 `setReject()` | 需要部署 Worker；不是基础转发的必需项 |
| 独立建邮箱、存储、搜索、发信 | Email Routing 不提供 | 需要外部邮箱服务；发信另见 Email Sending |

**不要混淆三个概念**：

- **Email Routing**：入站收信与转发，免费且入站不限量([Pricing](https://developers.cloudflare.com/email-service/platform/pricing/))。
- **Email Sending**：独立的外发邮件能力，当前 Beta；Workers Free 只能发往账号内已验证目标地址，Workers Paid 才可发往任意收件人并有月度额度([Limits](https://developers.cloudflare.com/email-service/platform/limits/)、[Pricing](https://developers.cloudflare.com/email-service/platform/pricing/))。
- **真实邮箱**：真正保存邮件并提供登录/收发的服务(如个人邮箱、企业邮箱或自建邮件系统)。Email Routing 的“域名邮箱”最终必须落到某个真实邮箱或 Worker。

## 用域名邮箱接收验证码和多地址：是否常见

### 技术上如何实现

Cloudflare 侧不创建独立邮箱账号；多个同域名后缀地址通过以下方式实现：

- **命名路由规则**：为 `a@example.com`、`b@example.com` 等分别创建规则，全部转发到同一个已验证目标邮箱。每个域名最多 200 条规则。
- **catch-all**：启用后，根域名下任意未命中命名规则的收件地址(如 `任意词@example.com`)都会转发到目标邮箱，无需逐个创建规则。catch-all 只支持根域名 apex；启用后所有未知地址都会被接收，也更容易收到垃圾邮件。
- **子地址(subaddressing)**：在 Email Routing 设置中开启后，一条 `user@example.com` 规则可以匹配 `user+标签@example.com`。`+标签` 不参与规则匹配，但会保留在 `message.to` 中，Worker 或活动日志可看到。它适合按网站/用途生成不同地址，但不是独立邮箱。

匹配优先级是 **已启用的命名规则优先于 catch-all**；同一地址模式存在多条规则时，只有列表靠前的一条生效。关闭 catch-all 后，没有匹配规则的收件地址会被拒绝，发件人通常不会重试；因此启用或关闭 catch-all、删除规则前要先确认影响范围。

### 用来接收验证码是否常见

**常见，但需要区分“收验证码”和“拥有独立邮箱”。** 域名所有者用别名、catch-all 或 `+` 子地址接收注册验证码、服务通知和隐私保护邮件，是邮件别名/隐私别名类工具的常见用法；SimpleLogin、Firefox Relay 一类服务也采用类似的转发思路。使用自建域名转发验证码在技术上通常可行，因为验证码邮件只是普通入站邮件，Cloudflare 会按规则转发到目标邮箱。

需要注意：

- **验证码最终进入的是目标邮箱**，不是 Cloudflare 控制台；目标邮箱不可用或被拦截时，验证码也收不到。
- **不要只用同一个邮箱给自己的地址发测试邮件**。部分邮件服务商会丢弃看起来由同一账号发出的邮件；测试转发时应从另一个邮箱发送，并检查目标邮箱的收件箱和垃圾箱。
- **部分网站可能对转发/别名邮箱有限制或风控**。用域名别名批量注册账号、规避平台验证或从事违反目标服务条款的行为，可能导致验证码拒收、域名或邮箱被标记，甚至影响域名信誉和 Cloudflare 账号；本文不将其作为批量注册或绕过平台控制的方案。
- **验证码往往涉及密码重置和账号找回**。只用一个目标邮箱接收大量地址的验证码，等于把这些入口集中在一个收件箱；目标邮箱应使用强密码和两步验证，敏感账号建议使用独立邮箱或独立域名，并保留正规找回方式。

### 常见且合理的用法

- 网站对外联系地址：`support@example.com`、`contact@example.com` 等转发到常用邮箱。
- 按服务生成别名：用 `signup+shop@example.com` 之类子地址区分订阅来源，便于排查泄露和归档。
- 个人隐私和反垃圾：为不同网站分配不同别名，统一转发到一个专用收件箱。
- 开发测试：临时域名或子域名接收测试邮件，配合 Worker 处理或存档。
- 不建议把承载现有企业邮箱的主域名根 MX 直接切换为 Email Routing；如只是想要别名，优先使用专用域名或子域名，避免影响现有业务邮件。

## 专用中转域名与衍生账号架构

这组概念用于说明“用一个专用域名接收一批账号的验证码，再把各业务域名的邮件汇入同一个真实邮箱”的常见链路。以下均使用脱敏标识。

| 角色 | 脱敏示例 | 说明 |
| --- | --- | --- |
| 专用中转域名 `T` | `t.example` | 专门注册用于接收转发邮件的域名；它本身不承载真实邮箱，靠 Email Routing 把任意 `*@t.example` 转到外部真实邮箱 |
| 独立 Cloudflare 账号 `A` | 用 `G` 注册的独立账号 | 托管 `T` 的账号；必须独立于依赖 `*@t.example` 地址的衍生账号，避免账号找回、安全通知和管理控制依赖自身域名邮箱 |
| 真实邮箱 `G` | `g@example.org` | 管理员控制的真实外部收件箱(如个人 Gmail)；作为账号 `A` 的注册邮箱和 `T` 的最终转发目标 |
| 衍生地址与衍生账号 | `a1@t.example`、`a2@t.example` | 借助 `T` 的 catch-all 生成的别名，用于注册平台账号或衍生 Cloudflare 账号；邮件经 `T` 转到 `G` |
| 衍生 Cloudflare 账号 | 以 `a1@t.example` 为注册邮箱的账号 | 用来托管业务域名；其账号注册邮箱本身是 `T` 的别名，因此验证码和通知也走 `T` 到 `G` |
| 业务域名 `d1.example` | `d1.example` | 添加到衍生 Cloudflare 账号的网站域名；在其上启用 Email Routing，把 `info@d1.example` 等收件地址转发到 `a1@t.example` |

**正确链路**：管理员先让 `T` 独立可控，再基于 `T` 创建衍生地址，最后让业务域名逐层汇入最终真实邮箱。

```mermaid
flowchart LR
    S["外部发件人"] --> D["业务域名 d1.example<br>info@d1.example"]
    D --> E1["衍生 CF 账号<br>d1.example 的 Email Routing"]
    E1 --> A1["中转地址 a1@t.example"]
    A1 --> E2["独立账号 A<br>t.example 的 catch-all"]
    E2 --> G["真实邮箱 G<br>管理员最终收件箱"]
```

图中每个箭头表示一次邮件转发。`d1.example` 的转发目标 `a1@t.example` 与 `d1.example` 不同域；`t.example` 的转发目标是独立账号 `A` 注册邮箱 `G`，与 `t.example` 不同域，链路最终落到真实邮箱，不会循环。

**配置顺序**：

1. 先准备独立 Cloudflare 账号 `A`(注册邮箱为真实邮箱 `G`)，把专用中转域名 `T` 加入 `A` 并激活。不要把 `T` 加入使用 `*@t.example` 邮箱的衍生账号。
2. 在账号 `A` 中确认 `G` 已验证(若 `G` 就是账号注册邮箱通常自动验证)，为 `T` 启用 Email Routing，补齐 MX/SPF/DKIM，并把 catch-all 目标设为 `G`。此时任意 `*@t.example` 地址都会转发到 `G`。
3. 用 `T` 的别名(如 `a1@t.example`、`a2@t.example`)注册平台账号或衍生 Cloudflare 账号。收到这些地址的邮件会先经过 `T` 的 catch-all，再到达 `G`。
4. 把业务域名 `d1.example` 添加到对应衍生 Cloudflare 账号并激活；在该衍生账号中为 `d1.example` 启用 Email Routing，将转发目标设为 `a1@t.example`(通常就是该账号注册邮箱，可自动视为已验证)。需要指定前缀时再创建 `info@d1.example` 等命名规则或前缀白名单。
5. 从另一个邮箱向 `info@d1.example` 发送测试邮件，确认最终 `G` 收到；用 `cf-status` 同时核对 `d1.example` 与 `t.example` 的路由、目标验证和 `warnings`。

**必须避免的循环**：

- **同域自转发**：Email Routing 不是本地邮箱，把某域名的规则或 catch-all 目标设为该域名下的地址(例如给 `t.example` 配 `a1@t.example`，或给 `d1.example` 配 `info@d1.example`)不会本地投递，而是再次进入同一 zone 的路由规则，形成转发循环并退信。上游把邮件转到 `a1@t.example` 时，`t.example` 的 catch-all 若仍指向任意 `*@t.example` 地址，就会在 `t.example` 这一跳循环，最终导致上游业务域名乃至原始发件人发送失败。
- **控制面自指**：`T` 应托管在独立账号 `A` 并指向真实邮箱 `G`；如果把 `T` 放进注册邮箱为 `a1@t.example` 的衍生账号，`T` 的账号控制、找回与安全通知都要依赖 `T` 自己的邮件链路，架构上形成自指。若暂时无法迁移，至少也要把该账号中 `T` 的 catch-all 与规则目标改为外部已验证真实邮箱，绝不能再指向 `*@t.example`。
- **建站表账号列写错会夺走中转域名**：主表 `CF账号` 列决定 zone 加到哪个账号。若 `T` 行误填成衍生账号(如以 `a1@t.example` 注册的账号)，批量部署在目标账号查不到 zone 时会新建 zone，并把注册商 NS 从独立账号 `A` 分配的 Cloudflare NS 改成新账号分配的 NS；原账号中的 zone 随即变为 `moved`，新账号的 provision 又会默认把 catch-all 指向该衍生账号注册邮箱，正好形成同域循环。建好 `T` 后应核对主表 `CF账号` 为独立账号 `A`，并避免把 `T` 放进衍生账号的波次表；若已误改，可把 NS 切回 `A` 的原 NS，确认原 zone 与转发规则恢复为 `active` 后，再删除误建账号中的重复 zone 并修正主表与波次输入。
- **多跳链路逐跳检查**：每个转发目标必须与当前 zone 不同域，且最终落到真实邮箱；不要只看第一跳 `d1.example` 到 `a1@t.example` 成功就认为链路可用，还要核对 `t.example` 的规则与目标验证。

**本仓库的防护**：

- `configure_email_routing` 在写入 DNS、启用路由或修改规则前，发现目标邮箱与当前 zone 同域会直接返回 `error:邮箱转发目标 ... 与当前域名 ... 相同，会形成转发循环...`。
- `cloudflare_email_routing_tool.py` 的 `setup`(沿用 `configure_email_routing`)、`rules add/update --forward-to` 与 `catch-all set --forward-to` 同样拒绝同域目标；`status` 会把已有规则或 catch-all 中的同域目标写入 `warnings`。
- `cf-status` 只读检查时，会对启用中的 catch-all 与命名规则转发目标检查同域地址，在 `warnings` 中报告 `邮箱转发目标使用当前域名下的地址，会形成转发循环: ...`，`result` 记为 `warn`。

## 启用与配置步骤

### 前置条件

- 域名已加入 Cloudflare 账号，nameservers 已改为 Cloudflare 分配值，zone 状态为 `active`。未激活 zone 调用邮箱路由启用接口会返回 403/code 2009。
- 域名当前没有其他邮件服务商的根域名 MX 记录。Email Routing 要求独占根域名 MX；如果已有 Google Workspace、Microsoft 365、Zoho 等 MX，直接启用会失败并报 error 2008(“Non-Cloudflare MX records exist”)，需要先按迁移流程切换。
- 至少准备一个可接收验证邮件的真实邮箱作为目标地址。目标地址属于 Cloudflare 账号，可被该账号下的多个域名复用；验证状态不跨 Cloudflare 账号共享。
- API 操作应使用最小权限 API Token，不要使用全局 API Key 或提交真实凭据到仓库。

**多账号与目标邮箱的解析规则**：若目标地址就是当前 Cloudflare 账号的注册邮箱，通常会被自动视为已验证，无需点击验证邮件；其它个人邮箱（如 Gmail）在当前账号下仍需点击 Cloudflare 验证邮件后才能用作转发目标。批量部署默认按域名行所属 CF 账号自动使用其注册邮箱 `cf_api_email`，不需要再手工填写全局目标邮箱；如需手动指定，优先级为：命令行 `--forward-email`（整批覆盖）> 账号配置 `forward_email` 列（按账号覆盖）> 账号注册邮箱 > 旧全局 `default_forward_email`（仅账号无注册邮箱时兜底）。`domain_fix` 采用相同的目标解析，并额外支持 `--zones-file` 行内 `forward` 覆盖（行内优先于 `--forward-email`）。额外指定的目标邮箱若未在当前 CF 账号验证，邮箱转发会返回 `pending_verification`，不修改 DNS/MX/路由，不会自动回退到注册邮箱；需先在该账号完成验证后重跑。

### 控制台配置步骤

1. 登录 Cloudflare 控制台，确认目标域名已激活且当前没有冲突的外部 MX 记录。
2. 进入 **Compute > Email Service > Email Routing > Destination Addresses**，添加目标邮箱。普通目标邮箱会收到 Cloudflare 验证邮件，打开邮件并点击 **Verify email address**；如果目标就是该 Cloudflare 账号的注册邮箱，通常会直接显示为已验证而无须点击邮件。验证前，转发规则不会生效，指向未验证地址的规则请求也会被 API 拒绝。
3. 进入 **Compute > Email Service > Email Routing**，选择域名并完成 **Onboard Domain**。Cloudflare 会在根域名添加并锁定以下记录：

   | 记录 | 名称 | 值或说明 |
   | --- | --- | --- |
   | MX | `@` | `route1.mx.cloudflare.net`、`route2.mx.cloudflare.net`、`route3.mx.cloudflare.net`，优先级由 Cloudflare 分配 |
   | TXT(SPF，Sender Policy Framework，发件人策略框架) | `@` | `v=spf1 include:_spf.mx.cloudflare.net ~all`；已有其他发信服务的 SPF 时必须合并，并保持 DNS lookup 不超过 10 次 |
   | TXT(DKIM，DomainKeys Identified Mail，域名密钥识别邮件) | `cf2024-1._domainkey` | Cloudflare 生成的 DKIM 公钥；选择器由 Cloudflare 提供 |

   DNS 变更通常在 5–15 分钟内传播，全球范围最长可能需要 24 小时。Cloudflare 管理的路由记录在控制台可能显示为锁定状态；迁移到其他邮件服务前应先解锁并并行验证，再移除 Cloudflare MX，避免断信。
4. 配置路由规则：

   - **指定地址**：在 **Routing Rules** 中创建规则，Email pattern 填本地部分(如 `support`)，Action 选 **Send to an email**，Destination 选已验证目标邮箱。
   - **任意地址(catch-all)**：在 **Routing Rules** 中启用 **Catch-all rule**，选择 Action 和已验证目标，然后保存。命名规则优先于 catch-all。
   - **子地址**：在 **Settings** 中开启子地址(subaddressing)，之后 `user+标签@example.com` 会匹配 `user@example.com` 规则。
5. 从另一个邮箱向目标域名地址(如 `support@example.com`)发送测试邮件，确认目标邮箱收件箱或垃圾箱收到。需要排查时查看 Cloudflare 的 **Activity log**，可看到转发状态以及 SPF/DKIM/DMARC(Domain-based Message Authentication, Reporting & Conformance，基于域名的消息认证、报告与一致性)认证结果。

### 已有邮箱服务的域名如何切换

如果域名当前已在使用其他邮件服务，不要直接删除旧 MX 后长期不配置规则：

1. 先添加并验证目标邮箱。
2. 删除原邮件服务商的根 MX 记录，紧接着启用 Cloudflare Email Routing。
3. 立即创建至少一条转发规则或启用 catch-all。MX 指向 Cloudflare 后，未匹配任何规则的邮件会被拒绝并返回 “Address does not exist”，发件人通常不会重试。
4. 在旧 MX 的 TTL 过期前保留旧邮箱服务账号，确认新链路稳定后再决定是否关闭旧服务；如果仍需旧服务发信，保留其 SPF `include:` 和 DKIM 记录(选择器不同通常不冲突)。
5. 对已有企业邮箱、重要业务邮件的域名，优先考虑使用单独域名或子域名承接别名，而不是改动现有根 MX。

### 使用本仓库自动配置

建站流程中的 `--provision` / `wp_site_deploy` 适合“目标地址确保 + DNS 补齐 + 启用路由 + 邮箱规则配置”的整站配置：邮箱前缀未配置时默认设置 catch-all；配置了前缀白名单时创建并维护托管命名规则，并在确认规则生效后禁用 catch-all；`domain_fix` 的重新添加与激活后回访补配使用同一套目标解析与前缀白名单规则（`--zones-file` 行内 `forward`/`email_prefixes` 优先）。配置方式、状态字段和前置条件见 [Cloudflare 域名配置、SSL、邮箱转发与投诉邮件](ReadMe@Cloudflare域名配置@SSL@邮箱转发与投诉邮件.md) 与 [wp_site_deploy 部署说明](wp_site_deploy/README.md)。

#### 仅接受指定前缀（前缀白名单模式）

`wp_site_deploy`、`wp_site_stage.py cf-provision` 与 `cloudflare_dns_tool.py --provision` 支持按前缀白名单收信：

- 主表新增可选列 `邮箱前缀` / `email_prefixes`：填写本地部分，多个用逗号、分号或空白分隔，例如 `support` 或 `support,contact`；非空表示该域名**只接收这些前缀**，其他未匹配地址会被 Cloudflare 拒绝（发件人通常不会重试）。
- 行内空白且没有显式配置时，回退到默认值：`deploy_defaults.json` 的 `cloudflare.default_email_prefixes` 优先，其次 `cf_config.json` 顶层 `default_email_prefixes`，两者都为空时为 catch-all 模式。
- 行内显式写 `catch-all`、`all` 或 `*` 表示该行明确切回 catch-all，即使全局配置了默认前缀也不会生效。
- 前缀只允许本地部分：以小写字母开头，可包含字母、数字、`.`、`_`、`+`、`-`，最长 64 个字符；最多 200 个前缀。完整邮箱地址（带 `@`）会在主表校验阶段报错。

配置行为与安全顺序：

1. 先校验前缀、确保目标邮箱已验证；未验证时仍返回 `pending_verification`，不修改 DNS/MX/规则。
2. 补齐 MX/SPF/DKIM 并启用 Email Routing。
3. 白名单模式：为每个前缀创建或启用 literal forward 规则，规则名称固定带 `wp-site:prefix:<前缀>` 标记；先检查前缀规则全部生效，再停用不再属于名单的托管规则（**停用但不删除**），最后才禁用 catch-all；任何步骤失败都保留 catch-all 原状态并返回错误，避免把收信全部切断。
4. 切回 catch-all 模式：先恢复并启用 catch-all 转发到目标邮箱，再停用已存在的托管前缀规则，不删除规则记录；用户自建的命名规则不会被流程修改。
5. 遇到已启用的非托管规则与白名单冲突（例如存在其他前缀规则、同地址规则指向别的目标或动作不是 forward）时，流程会报错并保持 catch-all，不继续禁用；需人工处理冲突规则后重跑。

状态、结果与部署记录：

- 结果 CSV 与 provision 证据新增 `provision_email_mode`（`catch-all` / `prefix-only`）与 `provision_email_prefixes`；`provision_email=ok` 表示当前模式已配置成功。
- 部署记录的 provision 参数指纹会在前缀非空时包含 `email_prefixes`；修改前缀名单后重跑不会错误跳过 provision。
- 前缀配置沿用现有批量任务控制语义：`Ctrl+C` 会停止当前运行的后续写入并写出已完成结果，已经写入的规则保留；重跑是幂等收敛，继续补齐未完成项；没有单独的暂停/继续命令，也不把停止等待等同于取消任务。

例如主表行：

```text
域名	注册商	CF账号	数据采集员	模板	网站标题	限制品类等级	服务器	反代ip	注册商账号参考	邮箱前缀
example.com	spaceship	account1	张三	1.fr		0	192.0.2.20	192.0.2.20	acc-ref	support,contact
```

**注意**：切换白名单时会关闭该域名 catch-all；之前会收到其他前缀邮件的发件人之后会被拒绝。先用 `cf-status` 只读核对当前规则，或先在测试域名验证后再批量应用。

如果只想管理邮箱路由（不动 SSL/安全/加速）或需要命名规则、目标邮箱管理、子地址等能力，使用配套工具 [cloudflare_email_routing_tool.py](cf_api/cloudflare_email_routing_tool.py)。全局参数放在子命令之前；除 `addresses list` 外，多账号配置时需用 `-s/--select-account` 指定唯一账号。常用命令：

| 需求 | 命令示例 |
| --- | --- |
| 列出账号级目标邮箱 | `python $pys/cf_api/cloudflare_email_routing_tool.py -s account1 addresses list` |
| 添加目标邮箱并发送验证邮件 | `python $pys/cf_api/cloudflare_email_routing_tool.py -s account1 addresses add inbox@example.org` |
| 删除目标邮箱(先预览) | `python $pys/cf_api/cloudflare_email_routing_tool.py -s account1 addresses delete inbox@example.org --dry-run` |
| 仅配置邮箱路由(补齐 DNS、启用、设置 catch-all) | `python $pys/cf_api/cloudflare_email_routing_tool.py -s account1 setup example.com --forward-to inbox@example.org` |
| 查看路由状态、catch-all、规则与所需 DNS | `python $pys/cf_api/cloudflare_email_routing_tool.py -s account1 status example.com` |
| 列出命名规则 | `python $pys/cf_api/cloudflare_email_routing_tool.py -s account1 rules list example.com` |
| 创建转发规则(只写本地部分时自动补域名) | `python $pys/cf_api/cloudflare_email_routing_tool.py -s account1 rules add example.com --address support --forward-to inbox@example.org` |
| 创建丢弃规则 | `python $pys/cf_api/cloudflare_email_routing_tool.py -s account1 rules add example.com --address spam --drop` |
| 启停或修改规则转发目标 | `python $pys/cf_api/cloudflare_email_routing_tool.py -s account1 rules update example.com RULE_ID --disable` |
| 删除命名规则(先预览) | `python $pys/cf_api/cloudflare_email_routing_tool.py -s account1 rules delete example.com RULE_ID --dry-run` |
| 设置 catch-all 转发/丢弃/禁用 | `python $pys/cf_api/cloudflare_email_routing_tool.py -s account1 catch-all set example.com --forward-to inbox@example.org` |
| 开启或关闭 `+` 子地址匹配 | `python $pys/cf_api/cloudflare_email_routing_tool.py -s account1 subaddress example.com on` |

退出码：`0` 成功；`1` 参数/API/状态错误；`2` 已受理但需人工跟进(目标邮箱待验证或 zone 未激活)；`130` 中断。`rules add/update` 与 `catch-all set --forward-to` 会先检查目标邮箱是否已验证；`addresses delete`、`rules delete` 与 `rules update` 支持 `--dry-run` 预览；`--json` 输出 JSON 并将日志改道到 stderr。详细模式表与选项说明见 [cf_api/ReadMe.md](cf_api/ReadMe.md)。

建站流程中 `--provision` 的最小示例(PowerShell，参数与配置路径按实际环境替换)：

```powershell
# 自动配置 DNS、SSL、安全、加速，并尝试配置 catch-all 邮箱转发
python $pys/cf_api/cloudflare_dns_tool.py --provision `
  --provision-table /path/to/domains.csv `
  --config /path/to/cf_config.csv `
  --ssl-mode flexible `
  --forward-email inbox@example.org `
  --security `
  --no-activation `
  --provision-output /path/to/provision.csv
```

说明：

- 批量部署默认使用域名所属 CF 账号的注册邮箱作为目标，无需额外填写；手动指定时可用 `--forward-email`（整批覆盖）或账号配置 `forward_email` 列（按账号覆盖）。独立默认参数 JSON(如 `cf_config.json`) 中的 `default_forward_email` 只作账号无注册邮箱时的旧全局兜底，`default_email_prefixes` 可作为未配置行内前缀时的默认邮箱前缀白名单；额外目标必须在当前 CF 账号中先完成验证。
- 目标邮箱未验证时，结果为 `pending_verification`，工具不会修改 DNS、MX 或路由；需到目标邮箱点击验证后重跑。
- 目标邮箱与当前域名同域时，结果为 `error:邮箱转发目标 ... 与当前域名 ... 相同，会形成转发循环...`，工具不会修改 DNS、MX、路由或规则；需改为外部已验证真实邮箱后重跑。
- zone 未激活时，邮箱步骤记为 `deferred:requires-active-zone`，待激活后重跑或由完整部署在激活等待后自动补配。
- 只读核对状态可使用 `wp_site_stage.py cf-status`(不修改远端配置)，例如：

```powershell
python $pys/wp_site_stage.py cf-status --cf-config /path/to/cf_config.csv `
  --cf-account account2 --table /path/to/table.csv
```

## 风险、局限与注意事项

### 不是独立邮箱，也不能代替收发一体服务

- Email Routing 只做入站邮件的路由和转发；没有邮箱登录入口、IMAP(Internet Message Access Protocol)/POP(Post Office Protocol) 收信、邮件存储、搜索、文件夹、日历或联系人。Cloudflare 不保存可稍后回来读取的邮箱内容；需要留存时应让目标邮箱保存，或用 Worker 配合 KV/R2 等存储自行实现。
- **发信和回信不是 Email Routing 的功能**。如需从域名地址向任意收件人发送或回复邮件，需要另外开通 Email Sending 或使用其他 SMTP/发信服务。Email Sending 需要独立的发送域配置，会在 `cf-bounce.<domain>` 下添加 MX/SPF、在 `cf-bounce._domainkey.<domain>` 添加 DKIM，并可能自动添加 `_dmarc` 记录；其额度和收件人限制与 Email Routing 不同。当前 Workers Free 仅能发送到账号内已验证目标地址，Workers Paid 可发送到任意收件人(含每月 3,000 封，之后按量计费)，且只支持事务性邮件，不支持营销邮件。
- Worker 的 `message.reply()` 可以做自动回复，但有条件：入站邮件必须有 `Message-ID`、DMARC 验证有效，回复发件域必须与收信域一致，且每封入站邮件只能回复一次；它不等同于用邮箱客户端正常回信。

### DNS 与 MX 记录风险

- Email Routing 要求根域名 MX 指向 Cloudflare；不能与根域名上的外部邮箱 MX 共存。已有企业邮箱的域名直接启用会失败(2008)；迁移时存在 MX 切换窗口和缓存 TTL，可能导致丢信或退信。
- 启用后 Cloudflare 会锁定它管理的 MX、SPF、DKIM 记录；禁用 Email Routing 或删除配置会移除 Cloudflare 添加的相关记录，停用前要确认不会中断仍在使用的邮件链路。
- 已有 SPF 记录时必须合并为一条，不能出现多个 `v=spf1` 记录；超过 10 次 DNS lookup 会导致 SPF 失败。路由 DKIM 选择器 `cf2024-1._domainkey` 与发送用 `cf-bounce._domainkey` 不同，不要互相覆盖。
- 启用 Email Routing 后到 DNS 生效前可能暂时无法收信；如果 catch-all 关闭且没有匹配规则，邮件会被拒收且发件人通常不会重试。
- 不要将转发目标配置为当前 zone 内的地址(例如给 `t.example` 配 `owner@t.example`)；Email Routing 没有本地邮箱，同域目标会形成转发循环并导致退信。自动配置入口会拒绝同域目标，`cf-status` 与 `cloudflare_email_routing_tool.py status` 会对已有配置告警；专用中转域名架构见上文 **专用中转域名与衍生账号架构**。

### 数量、大小与行为限制

| 项目 | 限制或说明 |
| --- | --- |
| 每个域名的路由规则 | 最多 200 条 |
| 每个账号的目标地址 | 最多 200 个目标地址；已验证目标地址在同一账号的所有域名间共享 |
| 单封入站邮件大小 | 最大 25 MiB，超过会被拒绝 |
| 每个 zone 可配置的域名数 | 最多 30 个(Email Routing 与 Email Sending 合计，包含 apex) |
| 转发动作的目标数 | 每条规则与 catch-all 只能指向一个已验证目标地址；要转发给多个目标需用 Worker 调用多次 `forward()` |
| catch-all 与子域名 | catch-all 只支持根域名 apex；子域名需要在 Email Routing 中添加并只能配置按地址的 literal 规则 |
| 子地址 | 需在设置中开启；`+detail` 不参与匹配但保留；更具体的 `user+detail@` 规则优先 |
| Worker 处理 | 复杂处理受 Workers CPU/内存限制，Free 套餐可能因 `EXCEEDED_CPU` 失败；需要更高限额时升级 Workers Paid |
| 自动回复引用数 | 入站邮件 `References` 超过 100 项时 `message.reply()` 会抛错，用于防止回复循环 |
| 发信额度 | 以 Email Sending 当前文档为准；Free 仅可发给账号内已验证目标，Paid 含每月 3,000 封，超出按量计费 |

### 验证码与投递可达性风险

- 转发不等于保证进入收件箱。Cloudflare 会为路由邮件配置 SPF/DKIM，但目标邮箱服务商仍可能基于原发件人认证、域名信誉、内容或过滤策略把邮件放入垃圾箱或拒收；需要检查垃圾箱和 Activity log 中的认证结果。
- 目标邮箱服务商、目标站点或收件人可能有额外限制；一些平台不欢迎或会拒绝别名、转发地址用于注册/验证，批量使用可能触发风控或账号封禁。
- 验证码、密码重置链接属于敏感信息；这会经过 Cloudflare 路由并最终落到目标邮箱，任何能控制 Cloudflare 账号或目标邮箱的人都可能影响这些地址的收信。
- 同一个目标邮箱不能作为唯一信任根承载所有重要账号；建议启用两步验证、定期检查转发规则，重要业务保留独立邮箱和恢复渠道。

### 账号、API 与隐私安全风险

- **目标地址是账号级共享资源**：验证一次后同账号下多个域名都能使用；如果删除目标地址，所有指向它的规则会自动停用；如果账号被入侵或 API Token 泄露，攻击者可能添加并验证自己的目标地址、改动规则或停用路由。
- **最小权限**：只给需要的账号和 zone 授予 Email Routing Addresses、Email Routing Rules、Zone Settings、DNS、Zone Read 等权限；不要使用全局 API Key，不把 Token 写进仓库或日志；定期轮换。
- **验证不可跳过**：普通 API 调用只能查询目标地址，`PATCH` 更新状态需要管理员权限才能设为 `verified`；非管理员只能把已验证地址改回未验证。不要把 API 当成绕过邮箱验证的手段；账号自身注册邮箱通常由 Cloudflare 自动标记为已验证，这是平台行为而非 API 绕过。
- **API 参考未提供独立重发验证接口**：当前 API 方法列表包含目标地址的列表、查询、创建、更新和删除；重发验证邮件在 Cloudflare 控制台的 Destination Addresses 页面操作。本仓库 CLI 在目标地址待验证时给出控制台操作提示，不提供重发命令。
- **日志与可见性**：Cloudflare 活动日志可筛选最近 30 分钟到 30 天的时间范围用于排查，记录的是邮件事件和认证/投递状态，不是可恢复的邮箱备份；账号成员或具备权限的 Token 可能看到这些事件及相关配置，敏感邮件仍应以目标邮箱和其安全策略为主。

## Cloudflare API 支持情况

### 作用域与核心结论

- **目标地址是账号级资源**：API 路径位于 `/accounts/{account_id}/email/routing/addresses`。同一 Cloudflare 账号下验证一次，可被该账号内多个 zone 的转发规则复用；不同账号之间不共享，域名转移账号后需要在新账号重新添加并验证。
- **路由设置、启用/停用、规则与 catch-all 是 zone 级资源**：API 路径位于 `/zones/{zone_id}/email/routing/...`。
- **API 能管理配置，但不读取邮箱内容**：没有可用的 IMAP/POP 或“读取收件箱”接口；Email Routing 的管理能力集中在地址、设置、规则和 DNS，邮件内容处理需要 Worker 或转发到真实邮箱。

### 账号级目标地址 API

以下接口均使用账号级路径，权限要求为 `Email Routing Addresses Read` 或 `Email Routing Addresses Write`(控制台权限列表可能显示为 Edit)：

- `GET /accounts/{account_id}/email/routing/addresses`：分页列出目标地址；支持 `page`、`per_page`(最大 50)、`direction` 和 `verified` 过滤。
- `GET /accounts/{account_id}/email/routing/addresses/{destination_address_identifier}`：读取单个目标地址。
- `POST /accounts/{account_id}/email/routing/addresses`：创建目标地址并触发 Cloudflare 向该邮箱发送验证邮件；请求体为 `{"email": "inbox@example.org"}`。
- `PATCH /accounts/{account_id}/email/routing/addresses/{destination_address_identifier}`：更新验证状态，请求体为 `{"status": "verified"}` 或 `{"status": "unverified"}`；非管理员通常只能将已验证地址改回未验证，设为 `verified` 需要管理员权限，不能替代收件人点击验证链接。
- `DELETE /accounts/{account_id}/email/routing/addresses/{destination_address_identifier}`：删除目标地址；所有以它为目标的转发规则会自动停用。

目标地址对象中的 `verified` 是验证时间(ISO 8601 字符串)或 `null`，不是布尔值；判断是否已验证应检查它是否非空，而不是仅检查字段是否存在。

### zone 级设置与 DNS API

- `GET /zones/{zone_id}/email/routing`：读取 zone 的 Email Routing 设置(如 `enabled`)；权限为 `Zone Settings Read`。
- `PATCH /zones/{zone_id}/email/routing` 或 `PUT /zones/{zone_id}/email/routing`：更新设置，支持 `skip_wizard`、`support_subaddress` 等字段；权限为 `Zone Settings Write`。文档明确 `enabled` 字段在该接口上是 no-op，启用/停用应使用下面的 DNS 端点。
- `GET /zones/{zone_id}/email/routing/dns`：查询启用路由所需的 DNS 记录(MX/SPF/DKIM)；权限为 `Zone Settings Read`。
- `POST /zones/{zone_id}/email/routing/dns`：启用 zone 的 Email Routing，并按 Cloudflare 说明添加和锁定必要的 MX、SPF 记录；权限为 `Zone Settings Write`；要求 zone 为 `active`。
- `DELETE /zones/{zone_id}/email/routing/dns`：禁用 Email Routing，并移除先前为 Email Routing 添加的 MX 等记录；权限为 `Zone Settings Write`；请求体可传 `{"name": "example.com"}`。

### 路由规则与 catch-all API

以下 zone 级规则接口需要 `Email Routing Rules Read` 或 `Email Routing Rules Write/Edit` 权限；跨账号或跨 zone 列规则的端点还涉及文档中的 `Email Routing Account Rules Read`，按当前 API 参考和目标范围配置 Token。

- `GET /zones/{zone_id}/email/routing/rules` 或 `GET /accounts/{account_id}/email/routing/rules`：列出 zone 或账号下已有路由规则；支持分页和 `enabled` 过滤。
- `POST /zones/{zone_id}/email/routing/rules`：创建命名路由规则。规则必须包含恰好一个 matcher(类型为 `literal`，字段为 `to`，值为完整收件地址，如 `support@example.com`)和一个 action，可选 `forward`、`drop`、`worker`；`forward` 只能包含一个已验证目标地址。
- `GET /zones/{zone_id}/email/routing/rules/{rule_identifier}`：读取单条规则。
- `PUT /zones/{zone_id}/email/routing/rules/{rule_identifier}`：更新规则动作、匹配条件或启停状态；`forward` 仍要求恰好一个已验证目标地址。
- `DELETE /zones/{zone_id}/email/routing/rules/{rule_identifier}`：删除规则；邮件会继续匹配其他规则，或在启用时落入 catch-all，否则被拒绝。
- `GET /zones/{zone_id}/email/routing/rules/catch_all`：读取 catch-all 规则。
- `PUT /zones/{zone_id}/email/routing/rules/catch_all`：启用/禁用 catch-all 或修改动作；matcher 只能为 `all`，`forward` 动作只能包含一个已验证目标地址。

创建指向未验证目标地址的转发规则会返回 HTTP 400，错误码 `2054`；`forward` 动作包含多个目标地址会返回 HTTP 422，错误码 `2007`。要转发给多个目标，可以先在账号内验证多个目标，再用 Worker 对每个目标调用 `forward()`。

命名转发规则的最小请求体示例：

```json
{
  "enabled": true,
  "name": "support to personal inbox",
  "matchers": [
    {
      "type": "literal",
      "field": "to",
      "value": "support@example.com"
    }
  ],
  "actions": [
    {
      "type": "forward",
      "value": ["inbox@example.org"]
    }
  ]
}
```

### API 权限建议

使用 Cloudflare API Token 而不是全局 API Key，并按账号与 zone 范围最小授权：

- 账号权限：`Email Routing Addresses Read`、`Email Routing Addresses Write`(或界面显示的 Edit)。
- Zone 权限：`Email Routing Rules Read`、`Email Routing Rules Write`(或 Edit)、`Zone Settings Read`、`Zone Settings Write`、`Zone Read`；需要由脚本写入 DNS 记录时再加 `DNS Read`、`DNS Write`。
- 列表或管理跨 zone 规则时，按 API 参考补充 `Email Routing Account Rules Read`；只管理单个 zone 时可把 Token 限定到对应 zone。
- Token 权限名称在 API 文档和控制台权限列表中可能使用 Read/Write 或 Read/Edit 两种称呼，以当前 Cloudflare 权限页和创建 Token 页的实际选项为准。

## 本仓库与 cf_dashboard 的支持现状

### 本仓库已接入的能力

本仓库通过 [cf_api/cloudflare_dns_tool.py](cf_api/cloudflare_dns_tool.py) 的 `CloudflareDNSUpdater` 方法接入 Email Routing API，并在建站工具链中封装为可选步骤：

| 方法或入口 | 对应能力 | 说明 |
| --- | --- | --- |
| `list_email_routing_addresses()` | 查询账号级目标地址列表 | 分页读取；代码兼容数组元素为字符串或对象，按 `verified` 字段判断验证状态 |
| `find_email_routing_address()` | 按邮箱精确查找账号级目标地址 | 忽略大小写；旧格式字符串归一化为未验证对象 |
| `create_email_routing_address()` | 创建目标地址 | 新地址会触发 Cloudflare 发送验证邮件 |
| `ensure_email_routing_address()` | 确保目标地址存在 | 已存在返回 `verified` 或 `unverified`；不存在则创建并返回待验证状态 |
| `delete_email_routing_address()` | 按地址 ID 删除目标地址 | 删除后 Cloudflare 会自动停用指向它的转发规则 |
| `get_email_routing_settings()` | 读取 zone 路由设置 | 对应 `GET /zones/{zone_id}/email/routing`；只读状态检查可传 `raise_errors` 区分读取失败 |
| `update_email_routing_settings()` | 更新 zone 路由设置 | 当前开放 `support_subaddress`、`skip_wizard`；`enabled` 在该接口上是 no-op |
| `get_email_routing_catch_all()` | 读取 catch-all 规则 | 对应 `GET /zones/{zone_id}/email/routing/rules/catch_all` |
| `update_email_routing_catch_all()` | 设置 catch-all 转发目标 | 对应 `PUT /zones/{zone_id}/email/routing/rules/catch_all`，保持原有简写方式 |
| `set_email_routing_catch_all()` | 设置 catch-all 转发/丢弃/禁用 | 支持 forward、drop 与禁用时保留原动作 |
| `get_email_routing_required_records()` | 读取启用路由所需 DNS 记录 | 对应 `GET /zones/{zone_id}/email/routing/dns` |
| `enable_email_routing()` | 启用 zone 的 Email Routing | 对应 `POST /zones/{zone_id}/email/routing/dns`；要求 zone 为 `active` |
| `list_email_routing_rules()` | 分页列出命名路由规则 | 对应 `GET /zones/{zone_id}/email/routing/rules`，支持 `enabled` 过滤 |
| `get_email_routing_rule()` | 读取单条命名路由规则 | 对应 `GET /zones/{zone_id}/email/routing/rules/{rule_id}` |
| `create_email_routing_rule()` | 创建命名转发/丢弃规则 | literal 匹配完整收件地址；forward 与 drop 二选一 |
| `update_email_routing_rule()` | 更新规则启停或转发目标 | 先读取当前规则合并 actions/matchers 后 PUT |
| `delete_email_routing_rule()` | 删除命名路由规则 | 对应 `DELETE /zones/{zone_id}/email/routing/rules/{rule_id}` |
| `configure_email_routing()` | 完整配置流程 | 目标邮箱与当前 zone 同域时直接返回 `error:` 拒绝(防循环)；先确保目标邮箱已验证，未验证时不改 DNS/MX/路由；验证通过后补齐所需记录、启用路由；`email_prefixes` 为空时设置 catch-all，非空时创建/维护托管前缀规则并在回读确认后禁用 catch-all |
| `--provision` / `wp_site_deploy` / `Add-CFZoneConfig` | 建站流程中的自动配置 | 默认使用所属 CF 账号注册邮箱，可按 `--forward-email`/账号 `forward_email` 列/旧全局 `default_forward_email` 兜底配置转发目标；未激活记 `deferred:requires-active-zone`，目标未验证记 `pending_verification`；配置 `邮箱前缀` 或 `default_email_prefixes` 时进入前缀白名单模式并输出 `email_mode`/`email_prefixes` |
| `domain_fix.py` | 差集修复与激活后回访补配 | 目标邮箱按 `--zones-file` 行内 `forward` > `--forward-email` > 账号 `forward_email` > 注册邮箱 > `default_forward_email` 解析；前缀按行内 `email_prefixes` > `default_email_prefixes` 解析；同样输出 `email_mode`/`email_prefixes` |
| `cf-status` | 只读状态核对 | 输出 `email_routing_enabled`、`email_routing_status`、`email_mode`、`email_prefixes`、`email_catch_all_enabled`、`email_catch_all_targets`、`email_target_verified`、`email_required_dns` 等字段；按主表/默认前缀核对已启用托管前缀规则与目标验证，并对启用规则或 catch-all 中的同域转发目标告警 |
| `cloudflare_email_routing_tool.py` | 独立邮箱路由 CLI | 封装目标邮箱列表/添加/删除、命名规则管理、catch-all 设置、子地址开关、仅邮箱路由 setup 与只读 status；`setup`、`rules add/update --forward-to` 与 `catch-all set --forward-to` 拒绝同域目标，`status` 对同域目标告警；使用 `-s` 指定账号，支持 `--json`、`--quiet`、`--dry-run` |

使用边界与已知限制：

- **建站自动配置的规则范围**：默认写 catch-all；配置邮箱前缀白名单时才创建/维护带 `wp-site:prefix:` 标记的托管转发规则，不创建 drop 规则、不改子地址、不修改非托管规则（存在启用中的非托管冲突规则时保持 catch-all 并报错）；需要 drop 规则、任意命名规则、子地址或单独管理时，使用 `cloudflare_email_routing_tool.py`、Cloudflare 控制台/API 或 `cf_dashboard`。切换模式时托管规则只停用不自动删除。
- **仍未接入的管理能力**：未提供重发验证邮件(当前 API 参考无独立接口)、目标地址验证状态 PATCH、停用 Email Routing/解锁记录、Worker 动作的 CLI 创建、IMAP/POP 收信、邮件内容读取、Email Workers 管理与 Email Sending 发信接入。
- **独立 CLI 的账号约束**：`addresses list` 可列出所选账号或全部账号；其余命令需要配置中只有一个账号或用 `-s/--select-account` 明确指定单个账号，避免账号级写入误作用到其他账号。`rules update/delete` 与 `addresses delete` 支持 `--dry-run` 预览。
- **目标地址验证通常需要人工点击邮件**：普通外部目标邮箱需要收件人点击 Cloudflare 验证邮件；若目标是当前 Cloudflare 账号的注册邮箱，通常会由平台自动标记为已验证。工具只负责创建地址、检查状态或提示待验证，不能跳过验证；目标未验证时规则/转发检查会阻止配置并提示到收件箱完成验证或到控制台重发。
- **DNS 记录写入失败会中止邮箱配置**：邮箱所需的 MX/SPF/DKIM 在 `configure_email_routing` 中逐条幂等写入；任一条写入失败时返回 `error:邮箱路由所需 DNS 记录写入失败...`，不继续启用路由或修改转发规则，`provision_email`/部署记录不会记为成功，重跑会幂等重试缺失记录。`--verbose` 可查看逐条记录状态。
- **账号配置里的 `email_routing_verified` 不是 API 验证状态**：`cf_config` 的 `email_routing_verified` 字段只是配置读取时的透传字段/本地标记，实际是否已验证应以 Cloudflare 目标地址 API、`cf-status` 或 `cloudflare_email_routing_tool.py status` 的检查结果为准。
- **只读与写入分离**：`cf-status` 和 `status` 不修改 DNS、SSL、安全、加速或邮箱配置；`--provision` 与 `setup` 会写入远端配置，运行前应确认目标域名和账号。

相关实现与测试见 [cloudflare_dns_tool.py](cf_api/cloudflare_dns_tool.py)、[cloudflare_email_routing_tool.py](cf_api/cloudflare_email_routing_tool.py)、[邮箱路由引擎安全边界测试](cf_api/tests/test_email_routing_engine.py)、[邮箱路由 CLI 测试](cf_api/tests/test_email_routing_cli.py)、[cf-status 测试](wp_site_deploy/tests/test_cf_status.py)、[domain_fix 邮箱测试](domain_fix/tests/test_domain_fix_email.py)、[邮箱路由配置说明](ReadMe@Cloudflare域名配置@SSL@邮箱转发与投诉邮件.md) 和 [cf_status.py](wp_site_deploy/stages/cf_status.py)。

### cf_dashboard 的配套支持

参考项目 [cf_dashboard](https://github.com/xuchaoxin1375/cf_dashboard) 是单机 WebUI，邮箱转发面板位于高级页，把账号级目标邮箱和 zone 级启用分成两列([使用说明](https://github.com/xuchaoxin1375/cf_dashboard/blob/main/webui/USAGE.md))：

- **账号级目标邮箱**：选择账号后列出该账号全部目标地址(含已验证和待验证)，可添加新目标邮箱并触发验证邮件，可刷新验证状态；目标地址按账号复用。
- **zone 级启用与 catch-all**：选择域名和已验证目标地址后，先检查 zone 是否为 `active`、目标是否已验证、是否存在非 Cloudflare MX 冲突，再启用路由并设置 catch-all；同样只配置 catch-all，指定前缀的命名规则按说明到 Cloudflare 控制台维护。
- **后端接口**([后端路由](https://github.com/xuchaoxin1375/cf_dashboard/blob/main/webui/backend/routers/email_routing.py)、[领域服务](https://github.com/xuchaoxin1375/cf_dashboard/blob/main/webui/backend/services/email_routing.py))：
  - `GET /api/v1/email-routing/addresses`：查询账号级目标地址，可按邮箱返回单条验证状态。
  - `POST /api/v1/email-routing/addresses`：添加目标地址并触发验证邮件。
  - `GET /api/v1/email-routing/status`：查询 zone 路由状态、catch-all、所需记录与 MX 冲突。
  - `POST /api/v1/email-routing/complete`：目标已验证后启用路由并设置 catch-all。
- **引擎层**：`cf_engine/email_routing.py` 提供与 Cloudflare API 对应的目标地址、设置、DNS、启用和 catch-all 方法；同样没有命名规则管理和发信能力。

### 能力对照

| 能力 | 本仓库 CLI/Python/PowerShell | cf_dashboard | Cloudflare 控制台/API |
| --- | --- | --- | --- |
| 列出账号级目标邮箱 | `cloudflare_email_routing_tool.py addresses list`、库方法；`cf-status` 可核对 catch-all 目标验证状态 | WebUI 支持 | 控制台页面与 API 支持 |
| 添加目标邮箱并触发验证 | `addresses add`、`ensure_email_routing_address`、`--provision` | WebUI 支持 | 控制台与 API 支持 |
| 查询目标邮箱验证状态 | 库方法、`--provision`、`cf-status` 与 `status` 支持 | WebUI 支持 | 控制台与 API 支持 |
| 删除目标地址 | `addresses delete [--dry-run]` | 未接入(按项目说明到控制台处理) | 控制台与 API 支持 |
| 启用 zone 的 Email Routing 并补齐 DNS | `setup`(仅邮箱路由)、`cloudflare_dns_tool.py --provision`、`wp_site_deploy`、`Add-CFZoneConfig` | WebUI 支持 | 控制台与 API 支持 |
| 设置 catch-all 转发/丢弃/禁用 | `catch-all set`、`setup`、`--provision`(账号注册邮箱 / `forward_email` / `--forward-email`) | WebUI 支持转发 | 控制台与 API 支持 |
| 创建/修改/启停/删除命名路由规则 | `rules add/update/delete/list` 支持 forward/drop；Worker 动作未接入 CLI | 未接入(按项目说明到控制台维护) | 控制台与 API 支持 |
| 开启/关闭 `+` 子地址匹配 | `subaddress DOMAIN on/off` | 未接入 | 控制台与 API 支持 |
| 修改目标地址验证状态、重发验证 | 未接入 | 未接入 | 控制台支持重发；API 支持状态更新(需管理员权限) |
| 停用 Email Routing、解锁 DNS 记录 | 未接入 | 未接入 | 控制台与 API 支持 |
| 只读汇总路由状态/所需 DNS | `status`、`cf-status` | 状态接口支持部分检查 | 控制台与 API 支持 |
| Email Workers、邮件内容处理 | 未接入 | 未接入 | Cloudflare 控制台/Workers API 支持 |
| Email Sending 外发 | 未接入 | 未接入 | Cloudflare Email Service 支持(当前 Beta) |

## 推荐落地清单

- **先确认域名是否承载现有邮箱**。如果已有 Google Workspace、Microsoft 365 等根 MX，不要直接启用 Email Routing；使用单独域名或子域名承接别名，或按迁移流程做好备份和切换。
- **先添加并验证目标邮箱**。目标邮箱可以是个人邮箱，但建议使用专门的收件箱或专用标签，开启强密码和两步验证；同一 Cloudflare 账号下多个域名可复用该已验证目标。
- **按用途选择规则形态**。对外联系地址用命名规则最清晰；需要任意前缀时再用 catch-all；需要按网站生成别名时优先考虑 `+` 子地址，减少 catch-all 带来的垃圾邮件和误收风险。
- **用独立测试邮件验收**。从另一个邮箱向目标域名地址发信，检查目标收件箱和垃圾箱；如使用仓库自动化，运行 `cf-status` 核对 `email_routing_enabled`、`email_mode`、`email_prefixes`、`email_catch_all_enabled`、`email_target_verified`、`email_required_dns` 与 `warnings`。
- **区分收信与发信**。只需要收验证码和用户邮件时，Email Routing 足够；需要从域名地址回复用户或发通知时，另评估 Email Sending(注意当前 Beta 状态、套餐额度、发送域 DNS 和事务性邮件限制)或其他邮件服务。
- **控制权限和审计**。为 Cloudflare 账号开启两步验证；API Token 只授予所需账号和 zone 的最小权限；不要把 Token、目标邮箱验证链接或真实用户邮件写入仓库；定期检查目标地址、规则和活动日志。

## 参考来源

官方文档(核对日期：2026-12-22)：

- [Cloudflare Email Service 总览](https://developers.cloudflare.com/email-service/)
- [Route emails：启用与首条转发规则](https://developers.cloudflare.com/email-service/get-started/route-emails/)
- [Domain configuration：MX、SPF、DKIM、锁定记录与从其他服务迁移](https://developers.cloudflare.com/email-service/configuration/domains/)
- [Destination addresses：账号级目标地址与验证](https://developers.cloudflare.com/email-service/configuration/destination-addresses/)
- [Email routing rules：命名规则、catch-all、子地址与动作](https://developers.cloudflare.com/email-service/configuration/email-routing-addresses/)
- [Configure subdomains：子域名与 catch-all 限制](https://developers.cloudflare.com/email-service/configuration/subdomains/)
- [Limits：规则、目标地址、邮件大小、Workers 与发信限制](https://developers.cloudflare.com/email-service/platform/limits/)
- [Pricing：入站不限量与发信套餐](https://developers.cloudflare.com/email-service/platform/pricing/)
- [Activity log：路由/发信状态与认证结果](https://developers.cloudflare.com/email-service/observability/logs/)
- [Troubleshooting：认证、MX 冲突与投递排查](https://developers.cloudflare.com/email-service/reference/troubleshooting/)
- [FAQ：发信用途与滥用报告](https://developers.cloudflare.com/email-service/reference/faq/)
- [Workers API：email()、forward()、reply()、setReject()](https://developers.cloudflare.com/email-service/api/route-emails/email-handler/)
- [Send emails：Email Sending 入门](https://developers.cloudflare.com/email-service/get-started/send-emails/)
- [API 参考：Email Routing](https://developers.cloudflare.com/api/resources/email_routing/)
- [API：目标地址列表](https://developers.cloudflare.com/api/email-routing/addresses/methods/list/)
- [API：创建目标地址](https://developers.cloudflare.com/api/email-routing/addresses/methods/create/)
- [API：更新目标地址](https://developers.cloudflare.com/api/email-routing/addresses/methods/edit/)
- [API：删除目标地址](https://developers.cloudflare.com/api/email-routing/addresses/methods/delete/)
- [API：创建路由规则](https://developers.cloudflare.com/api/email-routing/rules/methods/create/)
- [API：更新 catch-all 规则](https://developers.cloudflare.com/api/email-routing/rules/catch-all/methods/update/)
- [API：Email Routing 设置](https://developers.cloudflare.com/api/email-routing/settings/methods/edit/)
- [API：启用 Email Routing](https://developers.cloudflare.com/api/email-routing/methods/enable/)
- [API：停用 Email Routing](https://developers.cloudflare.com/api/email-routing/methods/disable/)
- [API Token 权限列表](https://developers.cloudflare.com/fundamentals/api/reference/permissions/)

仓库内相关材料：

- [Cloudflare 域名配置、SSL、邮箱转发与投诉邮件](ReadMe@Cloudflare域名配置@SSL@邮箱转发与投诉邮件.md)
- [Cloudflare DNS 工具说明](cf_api/ReadMe.md)
- [cloudflare_dns_tool.py](cf_api/cloudflare_dns_tool.py)
- [cloudflare_email_routing_tool.py](cf_api/cloudflare_email_routing_tool.py)
- [邮箱路由引擎测试](cf_api/tests/test_email_routing_engine.py)
- [邮箱路由 CLI 测试](cf_api/tests/test_email_routing_cli.py)
- [cf_status.py](wp_site_deploy/stages/cf_status.py)
- [PS/Cloudflare/Cloudflare.psm1](../../../../PS/Cloudflare/Cloudflare.psm1)
- [cf_dashboard](https://github.com/xuchaoxin1375/cf_dashboard) 与 [邮箱转发使用说明](https://github.com/xuchaoxin1375/cf_dashboard/blob/main/webui/USAGE.md)
