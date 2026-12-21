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
| `ssl_mode` | `--ssl-mode` 优先；否则读取 `cf_config` JSON 顶层 `ssl_mode` | `--ssl-mode` 优先；否则读取 JSON 顶层 `ssl_mode` | `flexible` | 不调用 SSL 设置，`provision_ssl` 为 `skipped`，`--provision` 结果 CSV 为 `no-ssl-mode` |
| `default_forward_email` | `--forward-email` 优先；否则读取 `cf_config` JSON 顶层 `default_forward_email` | `--forward-email` 优先；否则读取 JSON 顶层 `default_forward_email` | 空 | 不配置邮箱转发，`provision_email` 为 `no-forward-email` |
| `security_mode` | `--security` / `--no-security` 优先；否则读取 `cf_config` JSON 顶层 `security_mode` | `--security` / `--no-security` 优先；否则读取 JSON 顶层 `security_mode` | `1` | 不修改基础安全设置；未配置时按关闭处理 |
| 免费加速开关 | `--optimize`（默认）/ `--no-optimize` | `--optimize`（默认）/ `--no-optimize` | 开启 | 不修改加速设置 |
| DNS 记录类型 | `--record-type`，默认 `auto` 按目标 IP 自动选择 `A` 或 `AAAA` | 按域名表格 `ip` 或 `--server-ip` 自动选择 | `auto` | 无可用 IP 时不生成记录 |
| DNS 代理状态 | 默认开启；`--no-proxied` 关闭 | 默认开启；`--no-proxied` 关闭 | 开启（橙云） | 记录为仅 DNS 解析，不经过 Cloudflare 代理 |
| 泛解析记录 | 默认不写入 `*`；`--include-wildcard` 开启 | 默认不写入 `*`；`--include-wildcard` 开启 | 不写入 | 已存在的 `*` 记录不会被删除 |
| DNS TTL | `--ttl`，默认 `1` | `--ttl`，默认 `1` | `1`（Auto） | 使用 Cloudflare 自动 TTL |
| DNS 目标 IP | `server_config.json` 中目标服务器的 `ip_reverse`；缺失时回退到 `ip` | 域名表格中该域名的 `ip`、`--server-ip` 或账号 `default_server_ip` | `auto` | 无 IP 时不写入 DNS 记录 |

### 配置格式的关键限制

- `wp_site_deploy/paths.py` 的默认查找顺序是 `cf_config.csv`、`cf_config.json`、`cf_config.xlsx`、`cf_config.xls`。
- `load_cf_globals()` 只读取 `.json` 配置的顶层字段 `ssl_mode`、`security_mode`、`default_forward_email`；CSV/Excel 配置没有这些全局字段，读取结果为空。
- 因此，使用 `cf_config.csv` 或 `.xlsx` 运行 `wp_site_deploy` 且未传对应命令行参数时，即使表格中账号密钥正确，也会出现以下实际结果：
  - `provision_ssl` 为 `skipped`，SSL 模式不会被设置；
  - `provision_email` 为 `no-forward-email`，网站域名邮箱转发不会配置；
  - `provision_security` 只包含免费加速的设置结果，基础安全开关不会开启；
  - 免费加速仍然生效，默认开启。
- 启动时如果检测到上述配置为空，`wp_site_deploy` 会输出警告，列出缺失项及对应的命令行参数。
- 可以使用 JSON 格式的 Cloudflare 配置提供顶层字段，也可以直接给 `wp_site_deploy` 传入 `--ssl-mode`、`--forward-email`、`--security`/`--no-security`、`--optimize`/`--no-optimize` 覆盖或补齐；单独运行 `cloudflare_dns_tool.py --provision` 时同样支持这些参数。

JSON 配置示例（顶层全局字段 + 账号）：

```json
{
  "ssl_mode": "flexible",
  "security_mode": 1,
  "default_forward_email": "inbox@example.com",
  "accounts": {
    "account1": {
      "cf_api_token": "your_api_token"
    }
  }
}
```

`--provision` 的域名表格支持 `domain,ip,forward,security,ssl,Note` 列，其中 `ip`、`forward`、`security`、`ssl` 可按域名覆盖默认值；`.conf`/`.txt` 表格只读取每行第一个域名。`wp_site_deploy` 的统一中文主表不使用这些 provision 覆盖列，provision 默认值由配置与命令行参数决定。

## 实际配置内容

`wp_site_deploy` 在 CF provision 阶段调用 `provision_zone`，`--provision` 使用同一函数。实际写入内容如下：

| 项目 | 实际设置与行为 | 结果字段 |
| --- | --- | --- |
| DNS 记录 | 完整部署先在 zone/DNS 阶段写入 `@`、`www` 两条记录，目标为 `ip_reverse`（或回退的 `ip`），默认开启代理（橙云）；默认不写泛解析 `*`，显式传入 `--include-wildcard` 时才在 zone/DNS 与 provision 阶段同时写入 `*`。provision 阶段按相同记录名规则再次幂等写入（默认 `@`、`www`；开启时含 `*`）。记录写入采用同名同类型幂等 upsert，内容一致时跳过；域名表行内 IP 只用于 `routes.map`，不参与 Cloudflare DNS 目标选择 | `dns_status`、`provision_dns` |
| SSL 模式 | 若 `ssl_mode` 非空，调用 zone 设置接口把 `ssl` 设为指定模式。模板默认 `flexible`：浏览器到 Cloudflare 使用 Cloudflare 颁发的证书，Cloudflare 到源站使用 HTTP，不需要在服务器上创建和安装证书 | `provision_ssl` |
| 基础安全（`security_mode` 开启时） | `always_use_https=on`、`browser_check=on`、`security_level=medium` | `provision_security` |
| 免费加速（默认开启） | `speed_brain=on`、`0rtt=on`、`early_hints=on` | `provision_security` |
| 单项失败处理 | 各项设置逐个容错；失败项写入 `provision_security` 的 `ok=x/y;errors=...` 文本。该失败不会写入域名的 `errors` 列，也不会改变进程退出码 | 查看结果 CSV 的 `provision_security` 列或日志 |

说明：

- 完整部署中 DNS 目标 IP 统一取 `server_config.json` 的 `ip_reverse`（缺失时取 `ip`）；域名表中的每行 IP 只用于生成反代 `routes.map`，不会写入 Cloudflare DNS 记录。
- `flexible` 模式要求源站能够通过 HTTP 正常响应，不要在没有源站证书的情况下改为 `full` 或 `strict`；需要修改为其他模式时，应先在源站部署证书。
- 完整部署的 provision 阶段把 `do_activation` 设为关闭，结果 CSV 中的 `provision_activation` 固定为 `skipped`；激活状态由后续 `activation` 阶段写入。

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

Cloudflare Email Routing 用于接收发往网站域名地址的邮件，并按规则转发到目标邮箱。当前实现设置的是 catch-all 规则：把所有收件地址转发到 `default_forward_email`。

需要注意它的边界：

- 它是转发规则，不创建可登录的独立邮箱，也不负责网站发送外发邮件。
- 它只处理收件地址属于该 zone 域名的邮件，不会处理发往 Cloudflare 账号注册邮箱的通知邮件。
- 只有 zone 状态为 `active` 且目标邮箱已经完成验证时，邮箱转发才会真正配置完成。

### 前置条件与配置步骤

1. 在 Cloudflare 配置中填写目标邮箱 `default_forward_email`；`--provision` 可用 `--forward-email` 指定。
2. 确保 zone 已激活。Email Routing 要求 zone 为 `active`，未激活时 Cloudflare 返回 403/code 2009；当前实现会先把状态记为 `deferred:requires-active-zone`，不修改 DNS、MX 或路由。
3. 完成目标邮箱验证。`configure_email_routing` 会先检查目标邮箱是否已在 Cloudflare Email Routing 地址列表中验证：
   - 未验证时会创建或保留该地址，返回 `pending_verification`，不会修改 MX/SPF/DKIM、不会启用路由、不会设置 catch-all；
   - 验证邮件会发送到目标邮箱，需要人工点击验证链接后重新运行配置。
4. 目标邮箱验证通过后，脚本会查询 Cloudflare 要求的 MX/SPF/DKIM 记录并逐条幂等写入，启用 Email Routing，再把 catch-all 转发规则指向目标邮箱。

### 在完整部署中的时序

`wp_site_deploy` 的阶段顺序是：创建/复用 zone 并写 DNS → 并行执行 NS 更新、CF provision、宝塔建站 → 维护 nginx → 等待激活。DNS、SSL 模式、基础安全与加速在 provision 阶段直接写入，不等待激活；只有邮箱转发延后到激活后，各入口差异见上文 **激活状态与配置时序**。

因此：

- 新加入的 zone 在 provision 执行时通常还是 `pending`，邮箱转发会得到 `deferred:requires-active-zone`。
- 激活等待结束后，`wp_site_deploy` 会对已经是 `active` 且邮箱状态为 `deferred:requires-active-zone` 的域名自动补配一次邮箱转发；不需要为了等待激活后的邮箱步骤再手工重跑整条命令。
- 如果目标邮箱尚未验证，自动补配会得到 `pending_verification`，需要人工在目标邮箱点击验证邮件后重跑部署命令（或单独运行 `cloudflare_dns_tool.py --provision`）；如果 zone 在等待预算内仍未激活，则等激活后再重跑。`domain_fix.py` 的激活回访也有类似的激活后补配逻辑。

### 结果状态

| 状态 | 含义 | 处理方式 |
| --- | --- | --- |
| `ok` | 邮箱转发已启用并设置 catch-all | 用目标邮箱发送测试邮件确认收信 |
| `pending_verification:<信息>` | 目标邮箱尚未验证，未修改 DNS/MX/路由 | 在目标邮箱点击验证邮件后重跑 |
| `deferred:requires-active-zone` | zone 尚未激活，整步延期 | 等待 zone 变为 `active`；完整部署会在激活等待结束后自动补配一次 |
| `no-forward-email` | 未提供 `default_forward_email`；CSV/Excel 配置不会提供该字段 | 配置目标邮箱或使用 `--forward-email` |
| `error:<信息>` | 调用接口或设置 catch-all 失败 | 根据错误信息排查后重跑 |

已知限制：邮箱路由需要的 MX/SPF/DKIM 记录在 `configure_email_routing` 中逐条 upsert，某一条写入失败时只在 `--verbose` 的详细日志或 `--provision` 的详情中体现，不会改变 `email_status`/`provision_email` 的 `ok` 结果。收信异常时请使用 `--verbose` 重跑，或直接检查该 zone 的 DNS 记录。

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
3. 在 `cf_config` 中准备目标 CF 账号，重新执行部署并指定新的 `--cf-account`。部署会创建新 zone、写入 DNS、执行 provision；SSL 与邮箱转发可通过 JSON 顶层字段或 `--ssl-mode`、`--forward-email` 等命令行参数提供。
4. 新账号中的 zone 会分配新的两条 nameservers；NS 是按 zone 分配的，不能沿用旧账号的 NS。需要重新在注册商处改为新 NS，Spaceship 可用脚本提交，其他注册商需要在控制台手动修改。
5. 等待 NS 传播和 zone 激活，再检查 HTTPS 和邮箱转发。新账号若仍出现证书长时间未生效，只能继续等待或再次评估账号/域名状态。

## 投诉邮件与网站域名邮箱转发的区别

三种容易混淆的邮件链路如下：

| 邮件类型 | 目的地 | 路由方式 | 由谁配置 | 备注 |
| --- | --- | --- | --- | --- |
| 网站用户发来的邮件 | 发往网站域名下的地址（例如 `support@example.com`） | 网站域名 MX → Cloudflare Email Routing → catch-all 转发到 `default_forward_email` | 本流程的邮箱转发配置（`configure_email_routing`） | 需要 zone `active` 且目标邮箱已验证 |
| 邮箱转发目标验证邮件 | 发往 `default_forward_email` 目标邮箱 | Cloudflare Email Routing 向目标地址发送验证邮件 | 首次创建目标地址时由 Cloudflare 发出 | 需要人工点击验证链接 |
| Cloudflare 投诉/滥用通知 | 发往 Cloudflare 账号注册邮箱 | Cloudflare Trust & Safety 向账号邮箱发送通知，不经过网站域名的 Email Routing / catch-all | 账号级邮箱自身管理 | 现有投诉邮件处理脚本记录的来源为 `abuse@notify.cloudflare.com` |

结论：

- **网站域名邮箱转发**配置的是 `default_forward_email`，只影响发往网站域名的邮件。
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
| `provision_ssl` | SSL 设置结果；未配置 `ssl_mode` 时为 `skipped` |
| `provision_security` | 基础安全与免费加速的逐项结果汇总，例如 `ok=6/6` 或 `ok=4/6;errors=...` |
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
  --config /path/to/cf_config.json `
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
