## abstract

部署指定网站包的设计

* 先从部署单个站点的实现入手
* 对于需要指定多个站点的方式,可以考虑用循环实现,无论是内部循环还是外部调用此脚本循环处理

单个站点的部署方案:
- 当前的部署思路是:根据指定的压缩包的所在目录(pack_root),扫描人员目录(提取为人员变量username),扫描人员目录下的压缩包组(archive),部署(deploy)网站文件(计算并提取包文件名中的网站名(通常是域名domain_name),解压压缩包组,并移动必要文件到指定目录(网站根目录),导入数据库,以及额外的修改收尾操作)
> deploy_site函数负责解压,其接收参数有:user_name,domain_name
- 分析:
  - 如果被指定的包路径符合上面的路径规律(包名domain_name和包文件父目录名是所属人员名username),那么其实用户只需要提供完整包路径即可,脚本中自行提取这些要素,就能将网站部署到正确位置;
  - 如果要更灵活,也就网站包路径不符合上述规律也能处理,那么需要用户通过参数指定其他必要参数(例如所属人员,甚至网站的域名.)
  - 如果要同时支持上述这些情况,由于要执行的操作目的最终是一样的,可以考虑将两种情况做一个统一处理,再根据这个统一的状态设计统一的部署操作;
  - 向更灵活,准确的表示方式看齐,那么对于符合规律的路径指定的方式虽然紧凑但是显然是要更严格的;
  - 我们考虑将提供完整路径情况下,解析其中的所属人员,域名等信息,并生成一个统一表示,再根据这个统一表示进行部署操作;
为了代码逻辑更加统一,减少代码嵌套深度,即便将内部循环搬出来,在外部遍历任务列表

## 磁盘空间保护

部署脚本在启动预检和部署过程中检查写入路径所在文件系统的使用率，达到阈值时拒绝继续执行，避免在空间紧张时解压或写入临时文件。

- 阈值配置：`--disk-usage-limit PERCENT`，覆盖顺序为**命令行选项 > 环境变量 `DISK_USAGE_LIMIT` > 默认值 `90`**；必须是 `1-100` 的整数百分比，非法值在参数解析阶段报错退出。
- 检查对象：包目录 `PACK_ROOT`、站点项目目录 `PROJECT_HOME` 与临时目录 `TMPDIR`(未设置时为 `/tmp`)；路径尚不存在时向上取最近存在的祖先目录。通过 `df -Pk` 读取容量列(整数百分比，向上取整)，按挂载点去重；任一文件系统使用率达到或超过阈值即失败，无法读取 `df` 结果时按失败处理。
- 阶段检查：`main` 启动预检失败时以退出码 `1` 退出，不处理任何站点；批量模式在派发每个站点前检查，失败时拒绝当前站点并停止派发后续站点，已启动任务自然收尾，未派发站点压缩包保持原状，最终以非零退出码结束；单站部署在 `deploy_site` 开始、数据库处理前、站点目录清理与解压前，以及 `extract_archive` 实际解压前再次检查，失败任务不归档、不删除压缩包、不写完成标记。
- `--dry-run` 只做模拟，不写入部署结果，跳过启动预检和运行中磁盘拒绝检查；阈值参数仍在解析阶段校验。
- 临时目录纳入检查的原因：zstd、lz4 等归档会先解压为临时 tar 文件后再抽取，临时目录空间不足同样会中断部署。

### 清理建议(按优先级)

| 优先级 | 建议 | 前提与边界 |
| --- | --- | --- |
| 高 | 无需追溯原包时启用 `--remove-after-deploy`(别名 `--rm`) | 每站部署成功、写入完成标记后立即删除该站站点包与 SQL 包；删除不可恢复，未完成站点不会删除 |
| 高 | 清理 `deployed/` 归档旧包、解压残留临时 tar 文件，或把 `--pack-root`、`--project-home` 迁移到容量更大的文件系统 | 删除或迁移前确认站点已上线且不再需要回溯；迁移后保持宝塔站点路径与新 `PROJECT_HOME` 对应 |
| 中 | 清理过期日志、无用缓存与不再需要的备份归档 | 确认日志与归档无审计或回溯需求后再删除 |
| 低 | 仍不足时扩容磁盘或调整挂载方案 | 涉及停机或分区调整，先备份并确认维护窗口 |

## 部署进度、完成标记与续跑

- 默认启用逐站完成标记：目录由 `--tag-dir DIR` 指定(默认 `/srv/uploads/uploader/status_tags`)，标记文件以最终域名命名，内容记录源域名、最终域名、用户、数据库名与完成时间；先写同目录临时文件再原子替换。`-N` 改名部署始终按最终目标域名读写标记。
- 每站完整部署并通过站点地址一致性检查后，先写入完成标记，再按包处理策略归档、原地保留或删除压缩包；先写标记再删包的顺序保证删包后中断仍能判断站点已完成。若在写入标记后、删除压缩包前被强制终止，完成标记仍有效，残留压缩包可在确认站点已上线后手工清理，重跑不会重复部署该站点。
- 启动计划：派发前输出本批次发现站点数、已完成跳过数、待部署数、用户目录、并发数、磁盘阈值、状态标记开关与包处理策略；已完成站点直接跳过并计入跳过数量。每站派发与单站日志带 `task_x/total` 前缀，每站结束输出成功、失败、跳过与未派发数量，结束汇总输出相同口径与失败站点列表。
- 续跑：重跑自动跳过已有完成标记的站点，失败或中断站点因没有完成标记会重新尝试；使用 `--disable-tag`(别名 `--no-tag`)关闭状态记录并忽略已有标记重新处理，`--enable-tag` 保留兼容。
- 中断处理：收到 `INT` 或 `TERM` 后停止派发新站点，等待在途站点完成当前部署(在途任务忽略中断信号直到本站收尾)，输出汇总与未派发站点数后以 `130` 或 `143` 退出；未派发站点压缩包保持原状，重跑可继续处理。`--dry-run` 不写入完成标记。
- `deploy_recovery_sites.sh` 自带持久状态与续跑，调用 `deploy_wp_full.sh` 时传入 `--disable-tag`，避免两套状态记录互相跳过。

## 数据库连接参数

`deploy_wp_full.sh` 通过命令行选项指定 MySQL 连接信息，覆盖顺序为**命令行选项 > 同名环境变量 > 内置默认值**：

| 选项 | 环境变量 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `--db-user USER` | `DB_USER` | `root` | 数据库用户名 |
| `--db-pass PASS`、`--db-password PASS` | `DB_PASSWORD` | 空 | 数据库密码；未提供时尝试免密连接 |
| `--db-host HOST` | `DB_HOST` | `localhost` | 数据库主机 |
| `--db-port PORT` | `DB_PORT` | `3306` | 数据库端口，范围 `1-65535` |

- 脚本不内置默认数据库密码；使用密码认证时通过 `--db-pass`、`--db-password` 或环境变量 `DB_PASSWORD` 提供，避免把凭据写入仓库或脚本。
- 未提供数据库密码时兼容免密配置：`mysql` 客户端调用不设置 `MYSQL_PWD`，沿用 `~/.my.cnf`、`mysql_config_editor`、auth_socket 或已有 `MYSQL_PWD` 等客户端默认凭证；`update_wp_config` 保留 `wp-config.php` 中原有的 `DB_PASSWORD`，不会写成空值。若包内 `wp-config.php` 缺少密码或与 `.my.cnf` 中的实际密码不同，仍需通过 `--db-pass`/`DB_PASSWORD` 传入；若数据库账号本身使用空密码且需要清空旧值，需手动调整 `wp-config.php`。
- 脚本仍会向 `mysql` 显式传递 `-h DB_HOST -u DB_USER -P DB_PORT`；`.my.cnf` 中的用户名、主机或端口与默认值不同时，需通过对应参数或环境变量指定。
- 数据库名没有命令行参数，按 `<人员目录名>_<最终域名>` 生成(例如 `user_example.com`)。
- 非 `3306` 端口部署时，`update_wp_config` 将 `wp-config.php` 的 `DB_HOST` 写成 `HOST:PORT`，避免 WordPress 仍连接默认端口；`DB_PORT` 同时用于 `mysql` 客户端连接与部署前连通性检查。
- `mysql` 客户端调用(含部署前 `check_mysql` 检查)通过 `MYSQL_PWD` 传递密码，密码不进入命令行参数；`update_wp_config` 通过环境变量向 `awk` 传值并转义 PHP 单引号字符串，密码包含 `/`、`&`、引号或反斜杠时可正常写入 `wp-config.php`。
- 用户名或主机为空、端口不在 `1-65535`、主机/用户名/密码包含换行符时，脚本在部署前报错退出；`--dry-run` 跳过数据库连通性检查。

## wp-config.php 的 HTTPS 配置与数据库站点地址

### 本地建站与服务器部署的职责

- 本地建站使用 HTTP 访问：本地站点数据库 `home`/`siteurl` 由 `wp_site_deploy/local` 写为 `http://<域名>`，本地模板与站点包不写入 `FORCE_SSL_ADMIN`、`FORCE_SSL_LOGIN` 或 `$_SERVER['HTTPS']`，避免本地后台被重定向到 HTTPS。
- 服务器解压部署时由 `deploy_wp_full.sh` 的 `update_wp_config` 接管：先改写 `DB_HOST`（非默认端口写成 `HOST:PORT`）、`DB_NAME`、`DB_USER`、`DB_PASSWORD`，再调用 `normalize_wp_config_https_block` 维护唯一一份 HTTPS 托管配置块。
- 浏览器到 Cloudflare 的 HTTP→HTTPS 跳转由 Cloudflare（Always Use HTTPS/HSTS）负责；源站 nginx 当前只监听 80、Cloudflare 以 HTTP 回源时，WordPress 通过托管块读取 `HTTP_X_FORWARDED_PROTO` 判断原始请求是否为 HTTPS。
- 如果后续源站改为监听 443 并使用 Cloudflare Full (strict)，PHP-FPM 会通过 nginx 的 FastCGI 参数直接得到 `HTTPS=on`，托管块中的 `X-Forwarded-Proto` 赋值不再是必需；若要彻底移除则需要同步调整部署脚本，否则下次部署仍会重新写入托管块。

### 托管配置块

`normalize_wp_config_https_block` 只维护以下唯一块（标记为 `/* >>> deploy-managed:https:start >>> */` 与 `/* <<< deploy-managed:https:end <<< */`）：

```php
/* >>> deploy-managed:https:start >>> */
/* 由 deploy_wp_full.sh 整段重写：强制后台使用 HTTPS，并根据反代头识别原始协议，请勿手改本段 */
define( 'FORCE_SSL_ADMIN', true );
if ( isset( $_SERVER['HTTP_X_FORWARDED_PROTO'] )
    && 'https' === strtolower( (string) $_SERVER['HTTP_X_FORWARDED_PROTO'] ) ) {
    $_SERVER['HTTPS'] = 'on';
}
/* <<< deploy-managed:https:end <<< */
```

- 锚点：优先插在包含 `APPEND_MARKER`（`Add any custom values between this line and the "stop editing" line`）的行之后；精简模板没有该注释时，回退插在匹配 `WP_SETTINGS_ANCHOR_REGEX` 的 `require_once ABSPATH . 'wp-settings.php';` 行之前；两者都缺失时记录警告并返回失败，不写入任何 HTTPS 改动。
- 去重与清理：整段移除已有的托管块；移除历史活跃写法（旧版单行组合 `$_SERVER['HTTPS'] = 'on'; define('FORCE_SSL_LOGIN', ...); define('FORCE_SSL_ADMIN', ...);`、独立单行 `FORCE_SSL_ADMIN`/`FORCE_SSL_LOGIN` 常量定义、独立无条件 `$_SERVER['HTTPS'] = 'on';` 赋值，以及旧的三行 `if ($_SERVER['HTTP_X_FORWARDED_PROTO'] == 'https') { ... }` 判断块）；以 `//`、`#`、`*`、`/*` 开头的注释行保持原样。只识别单行历史写法，复杂的自定义条件块或多行定义不会被自动清理，需要人工核对。
- 语义幂等：每次部署先清理旧写法再写入唯一托管块；内容未变化时跳过写入，重复执行结果一致且不产生临时文件残留。已有历史写法或重复定义的站点在下次覆盖部署时自动收敛，无需手工编辑；批量处理前先备份原 `wp-config.php` 并复核 `php -l`。
- 安全写入：生成同目录临时文件，内容变化时在 `php` 命令可用时先执行 `php -l` 校验，校验失败保留原文件并记录错误；通过后按原文件权限/属主设置临时文件并原子替换。php 不可用时跳过语法检查直接原子替换。
- 常量说明：`FORCE_SSL_ADMIN` 只强制后台与登录页使用 HTTPS；WordPress 在 `siteurl` 为 HTTPS 时本就会默认启用它，托管块显式定义用于固定意图。`FORCE_SSL_LOGIN` 自 WP 4.0 起已废弃，不再写入。`$_SERVER['HTTPS']` 仅在 Cloudflare 传入 `X-Forwarded-Proto: https` 时赋值，避免本地 HTTP 或绕过 Cloudflare 直连源站 HTTP 时被误判。

### 数据库站点地址 `siteurl`/`home`

- 部署脚本 `process_db` 导入 SQL 后仍执行 SQL 把 `wp_options` 的 `home`/`siteurl` 写为 `https://www.<最终域名>`，普通部署与 `-N` 改名部署都依赖这一步；当前 SQL 固定表名 `wp_options`，适用于现有 `wp_` 前缀，出现自定义表前缀时需同步修改。
- 不用 `WP_HOME`/`WP_SITEURL` 常量替代数据库更新：常量只覆盖 WordPress 核心的 `home_url()`/`site_url()`，插件或主题直接读取 `get_option('home')`/`get_option('siteurl')`、`wp option get`、后台“设置→常规”和部分缓存/SEO/邮件代码仍会看到数据库旧值；同时正文、`postmeta`、菜单与小工具中的绝对 URL 仍需迁移替换。核心地址与数据库选项保持一致，排障与验收才可复核。
- 自定义 `WP_HOME`/`WP_SITEURL` 常量若存在会优先于数据库，容易与新域名或数据库值冲突；托管块不写入也不修改这两个常量。确有需要时只在服务器环境统一维护，并确保其值与数据库 `home`/`siteurl` 一致。

### 站点地址一致性检查

- `deploy_site` 在 `process_db` 与 `process_site_root` 均成功后、归档压缩包与写入状态标记前调用 `audit_site_url_consistency`，以最终地址 `https://www.<最终域名>` 为基准核对数据库 `wp_options` 的 `home`/`siteurl` 与 `wp-config.php` 中活跃的自定义 `WP_HOME`/`WP_SITEURL`。
- 数据库检查始终执行：`home`/`siteurl` 缺少任一或值与最终地址不同都会报错；SQL 固定查询 `wp_options`，存在自定义表前缀时会在此暴露为数据库地址不一致。
- 常量检查按需执行：`wp-config.php` 未配置活跃 `WP_HOME`/`WP_SITEURL` 时跳过常量比较并以数据库为准；只配置其中一条时只核对已配置项；比较时忽略末尾 `/`。仅识别单行静态字符串 `define('WP_HOME', 'https://...')` 形式，以 `//`、`#`、`*`、`/*` 开头的注释行不计入。
- 动态表达式、字符串拼接、多行 `define` 或其他无法静态解析的写法会记录“不是可静态核对的字符串常量”错误；需要人工改为静态字符串或删除常量后重试。
- 任一不一致会输出具体实际值、期望值与文件路径，`deploy_site` 返回失败：本轮不归档压缩包且不创建部署状态标记，修复 `wp-config.php` 或数据库后重新部署；检查不会自动改写常量。
- 修改相关函数或文档后运行：

  ```bash
  python -X utf8 -m unittest discover -s wp/woocommerce/woo_df/sh/tests -p "test_deploy_wp_config_https.py" -v
  python -X utf8 -m unittest discover -s wp/woocommerce/woo_df/sh/tests -p "test_deploy_db_options.py" -v
  python -X utf8 -m unittest discover -s wp/woocommerce/woo_df/sh/tests -p "test_deploy_site_url_consistency.py" -v
  python -X utf8 -m unittest discover -s wp/woocommerce/woo_df/sh/tests -p "test_robots.py" -v
  python -X utf8 -m unittest discover -s wp/woocommerce/woo_df/sh/tests -p "test_deploy_elementor_migration.py" -v
  python -X utf8 -m unittest discover -s wp/woocommerce/woo_df/sh/tests -p "test_deploy_recovery_sites_db_args.py" -v
  python -X utf8 -m unittest discover -s wp/woocommerce/woo_df/sh/tests -p "test_deploy_disk_space.py" -v
  python -X utf8 -m unittest discover -s wp/woocommerce/woo_df/sh/tests -p "test_deploy_progress.py" -v
  ```

## robots.txt 模板与 Sitemap 更新

### 修改环节与职责

`robots.txt` 的规则统一来自 [robots.txt](robots.txt) 模板，域名相关部分由部署环节按站点目标域名生成。各环节的位置与职责如下：

| 环节 | 入口与调用位置 | 域名来源 | 行为 |
| --- | --- | --- | --- |
| 本地批量建站 | Python 入口 `wp_site_local.py build` 在复制模板后、目标目录存在 `wp-config.php` 时调用 `wp_site_deploy/local/robots.py` 重写 robots；PowerShell `Deploy-WpSitesLocal` 与 `Update-WpSitesRobots` 已改为薄包装 | 建站主表中的当前站点域名 | 移除已有 `Sitemap:` 行，追加三条 `https://www.<域名>/sitemap_*.xml`，保留其余规则；文件不存在时优先用仓库模板初始化，模板也缺失时只写三条 Sitemap；输出 UTF-8 无 BOM、LF，重复执行结果一致 |
| 服务端解压部署 | [deploy_wp_full.sh](deploy_wp_full.sh) 的 `process_site_root` 在解压站点并修改 `wp-config.php` 后调用 `update_robots_sitemap` | 最终域名：`-N` / `UPDATE_DOMAIN_NAME` 指定值，未指定时使用包名源域名 | 重写逻辑与本地一致；文件不存在时优先复制 `$SH/robots.txt`；写入失败只记录警告并继续部署，随后随站点统一设置权限和属主 |
| 双列映射迁移部署 | [deploy_recovery_sites.sh](backup_sites/deploy_recovery_sites.sh) 逐站调用 `deploy_wp_full.sh -n <source> -N <target>` | 目标新域名 `<target>` | 由 `deploy_wp_full.sh` 按目标新域名重写 Sitemap；包装脚本另补目标域名的伪静态文件 |
| 存量站点规则同步 | 手工运行 [update_robots.sh](update_robots.sh)，默认预览，加 `--apply` 才写入 | `robots.txt` 所在目录名（无效时回退上一级目录），或 `--domain-map` 中为 `robots` 所在目录指定的域名 | 支持 `--mode template`（默认，用同目录模板整份替换规则）与 `--mode sitemap`（保留现有规则，仅移除旧 Sitemap 行并追加三条 Sitemap）；在 `--root` 下最多向下 `--depth` 层扫描 `robots.txt`；写入前备份；不会随解压部署自动执行 |
| 线上开通流程 | `wp_site_deploy` 的宝塔阶段只创建空站点并写入伪静态 | 域名表中的域名 | 不写站点文件，也不生成 `robots.txt`；站点包解压部署时才生成 |
| 只读巡检 | [cloudflare_dns_tool.py](../pys/cf_api/cloudflare_dns_tool.py) 的 `--audit-security` | Cloudflare zone 域名 | 抓取 `https://www.<zone>/robots.txt`，检查 HTTP 状态、纯 ASCII、三条 Sitemap 与 Cloudflare 托管内容；说明见 [Cloudflare 域名配置说明](../pys/ReadMe@Cloudflare域名配置@SSL@邮箱转发与投诉邮件.md) |

### 模板与爬虫策略

- 标准模板位于同目录的 [robots.txt](robots.txt)，仅使用 ASCII 英文，避免编码导致乱码；模板不包含 `Sitemap` 行，由本地或服务端部署脚本按站点域名追加。
- 模板默认拒绝未列出的爬虫（`User-agent: *` 与 `Disallow: /`），显式允许的爬虫共享同一组路径规则：
  - 传统搜索引擎：Googlebot、Googlebot-Image、AdsBot-Google、AdsBot-Google-Mobile、Bingbot、YandexBot、DuckDuckBot、DuckDuckGo-Favicons-Bot、Applebot。
  - AI 搜索索引爬虫：OAI-SearchBot、Claude-SearchBot、PerplexityBot、meta-webindexer、Amzn-SearchBot、MistralAI-Index、DuckAssistBot。
  - 用户触发的 AI 抓取器：ChatGPT-User、Claude-User、Claude-Agent、Perplexity-User、meta-externalfetcher、MistralAI-User、Amzn-User、Google-Agent、Google-GeminiNotebook。
- 被允许的爬虫可以访问商品页等公开内容，但会屏蔽 `/wp-admin/`（保留 `/wp-admin/admin-ajax.php`）、`/wp-login.php`、`/wp-register.php`、`/xmlrpc.php`、`/readme.html`、`/license.txt`、`/cart/`、`/checkout/`、`/my-account/`、`/wishlist/`、`/add-to-cart/`、`/account/`、`/search/` 以及所有带查询参数的 URL（`/*?*`）。
- AI 训练与数据采集爬虫（GPTBot、ClaudeBot、Claude-Web、anthropic-ai、Google-Extended、GoogleOther、GoogleOther-Image、GoogleOther-Video、Google-CloudVertexBot、Applebot-Extended、CCBot、Bytespider、TikTokSpider、Amazonbot、cohere-ai、cohere-training-data-crawler、meta-externalagent、MistralAI-Training、AI2Bot、Ai2Bot-Dolma、Diffbot、ImagesiftBot、Omgilibot、omgili、YouBot、Timpibot、magpie-crawler、PanguBot）和 SEO/采集爬虫（AhrefsBot、SemrushBot、MJ12bot、DotBot、BLEXBot、DataForSeoBot 等）保持拒绝。
- `Google-Extended` 与 `Applebot-Extended` 是退出训练/非 Search grounding 的控制 token，本身不抓取页面；屏蔽它们不影响 Googlebot 在 Google 搜索及 AI Overviews/AI Mode 中的收录。若需要进入 Gemini 应用的 grounding，可移除 `Google-Extended`，代价是同时放开训练与非 Search 使用。
- `robots.txt` 只是爬虫协议，不是访问控制；`ChatGPT-User`、`Perplexity-User`、`Google-Agent`、`meta-externalfetcher`、`Amzn-User` 等用户触发抓取器按厂商说明可能不遵守该文件，需要强制拦截时应在 nginx 或 WAF 层处理。

### 本地建站与模板站

- 准备模板站根目录的 `robots.txt` 时直接使用上述模板；不要预先写入 `Sitemap` 行，也不要写入中文。
- 本地 `wp_site_local.py build` 复制模板站后，仅在目标目录存在 `wp-config.php` 时执行 robots 步骤（PowerShell `Deploy-WpSitesLocal` 为同一入口的薄包装）。会移除已有的 `Sitemap:` 行，按当前域名重写三条 Sitemap：`Sitemap: https://www.<域名>/sitemap_index.xml`、`Sitemap: https://www.<域名>/sitemap_more.xml`、`Sitemap: https://www.<域名>/sitemap_new.xml`，保留其余规则，并以 UTF-8 无 BOM 与 LF 换行写入；重复执行结果一致。目标目录缺少 `wp-config.php` 时不会执行该步骤，需要补齐站点结构后重跑或手工调用。
- `Update-WpSitesRobots`（PowerShell 薄包装）与 `wp_site_local.py robots` 共用同一实现，会把 `https://www.<域名>/...` 形式的域名规范化为裸域名，可处理协议、路径、`www.` 前缀与大小写；`robots.txt` 不存在时优先从仓库模板初始化，模板也不存在时只生成三条 Sitemap 行。模板仍保持不含 `Sitemap`，作为唯一的标准规则来源。

### 服务端解压部署

- `deploy_wp_full.sh` 在 `process_site_root` 解压站点根目录并修改 `wp-config.php` 后调用 `update_robots_sitemap "$site_root" "$final_domain_name"`。
- 最终域名取 `UPDATE_DOMAIN_NAME`（`-N` 指定的新域名）或原 `domain_name`；`-N` 应传裸域名（不带协议与 `www.`，服务端按原值拼接 `https://www.<域名>` 并用于数据库名）。函数移除现有 `Sitemap:` 行（大小写不敏感，兼容前导空白与 CRLF），按 `https://www.<最终域名>` 追加三条 Sitemap，保留其余自定义规则。重复执行结果一致，可用于域名更新部署。
- 若站点根目录缺少 `robots.txt`，先从 `$SH/robots.txt` 复制模板再写入 Sitemap；模板也不存在时创建仅含 Sitemap 行的文件并记录警告。
- 更新失败时只记录警告并继续站点部署；写入成功后由同一流程后续的 `chmod` 与 `chown` 统一设置权限和属主。
- `update_robots.sh` 是现有站点的批量同步工具，不会自动在解压部署中执行。它默认只预览，需要显式传入 `--apply` 才会写入；写入前备份原文件。支持两种 `--mode`：默认 `template` 用同目录 `robots.txt` 模板替换规则并按站点目录名重写三条 Sitemap（模板必须是纯 ASCII 英文且不包含 `Sitemap` 行）；`sitemap` 保留现有规则，仅移除旧 Sitemap 行并追加三条 Sitemap。两种模式都在 `--root` 下最多向下 `--depth` 层查找 `robots.txt`，不要求路径包含 `wordpress/` 目录。
- 批量同步常用参数：`--root` 指定扫描起点目录（默认 `/www/wwwroot`）；`--depth` 指定最大扫描深度（默认 `4`）；`--mode` 选择 `template` 或 `sitemap`；`--template` 指定其他模板（仅 `template` 模式）；`--backup-dir` 指定备份根目录（默认系统临时目录下 `robots_backup_<时间>`）；`--domain-map` 用每行 `<robots所在目录> <domain>` 覆盖按路径推导的域名。站点域名默认取 `robots.txt` 所在目录名，无效时回退取上一级目录名，仍无法推导时需使用 `--domain-map`。
- 修改模板或部署脚本后运行 `python -X utf8 -m unittest discover -s wp/woocommerce/woo_df/sh/tests -p "test_robots.py" -v`，验证模板纯 ASCII、不含 Sitemap，批量同步两种模式的 dry-run、备份、幂等、域名映射与深度范围，以及服务端 `update_robots_sitemap` 的旧 Sitemap 替换与缺文件兜底；本地 Python 实现测试包含在 `pytest wp_site_deploy/tests/test_local.py` 中，PowerShell 包装用 `pwsh -NoProfile -File ./PS/WpOnline/tests/Update-WpSitesRobots.Tests.ps1` 验证。

### 配置方式与边界

总体看，这套配置方式合理：规则集中在单一模板，域名相关的 Sitemap 在本地与服务端部署时按目标域名生成。需要注意以下边界：

- **规则与域名分离**：模板只维护爬虫策略与路径规则，保持纯 ASCII 且不含 Sitemap；三条 Sitemap 在本地建站或服务端部署时按站点域名生成。模板站复制、站点部署和站点改名都不会沿用模板或旧站点中的旧域名 Sitemap，这是当前配置方式合理的主要部分。
- **本地与服务端双环节**：本地建站负责生成站点包的 `robots.txt`；服务端解压部署会按最终域名再次重写 Sitemap，因此服务端部署不依赖本地包内的 Sitemap 是否正确，也覆盖了 `-N` 改名部署。线上开通流程不接触站点文件，不在该环节修改 `robots.txt`。
- **已有规则不被模板覆盖**：本地与服务端在文件已存在时只移除 `Sitemap:` 行并追加新 Sitemap，保留其余规则。若旧站点的自定义规则或注释中硬编码了旧域名，改名部署不会改写这些行；策略升级也不会自动同步到存量站点，需要使用 `update_robots.sh --apply`（`--mode template` 整份替换规则，`--mode sitemap` 仅刷新 Sitemap）并先备份。
- **模板缺失兜底有限**：`sh/robots.txt` 不存在时，服务端会记录警告并生成仅含三条 Sitemap 的文件；本地函数只生成三条 Sitemap，不保证爬虫规则完整。模板站应预置标准模板生成的 `robots.txt`，服务端应保持 `/www/sh/robots.txt` 可用。
- **Sitemap 文件名多处维护**：本地 Python 实现（`wp_site_deploy/local/robots.py`，供 `wp_site_local.py robots` 与 `Update-WpSitesRobots` 包装使用）、`deploy_wp_full.sh` 的 `update_robots_sitemap`、`update_robots.sh` 都硬编码 `sitemap_index.xml`、`sitemap_more.xml`、`sitemap_new.xml`，`cloudflare_dns_tool.py --audit-security` 也按三条检查；修改 Sitemap 文件名时需同步这些位置和测试。

### 修改模板时

- 新增允许的爬虫：把 `User-agent:` 加到允许组的 User-agent 列表中，复用组内路径限制。不要为它单独另起一个只写 `Allow: /` 的组，因为命名组不会继承 `*` 组的规则，会丢掉后台、购物车和查询参数等限制。
- 新增拒绝的爬虫：把 `User-agent:` 加到对应拒绝组，保持组尾的 `Disallow: /`。
- 模板只写 ASCII 英文，不写 `Sitemap` 行；Sitemap 由部署脚本按域名生成。
- 修改后使用 `robots-parser` 或在线 robots.txt 测试工具验证解析结果，并抽查允许/拒绝爬虫对商品页、后台、购物车和带查询参数 URL 的判定。

## Elementor 迁移修复

WordPress 站点迁移（尤其是通过 `-N` 更换域名）后，Elementor 首页和模板容易出现样式丢失、背景广告图消失等问题。脚本在部署流程中自动处理两类原因：

- **数据库中的旧域名引用**：`process_db` 导入 SQL 后更新 `wp_options` 的 `home`/`siteurl`，再调用 `update_elementor_after_import "$db_name" "$domain_name" "$final_domain_name"`。该函数把 `wp_postmeta._elementor_data` 中旧域名的 `http://`、`https://`、带 `www.` 以及 JSON 转义（`\/`）地址统一替换为 `https://www.<最终域名>`，并删除 `_elementor_css`、`_elementor_element_cache`、`_elementor_page_assets` 元数据。替换通过占位符一次完成，并匹配 URL 边界字符，避免新旧域名存在包含关系（如 `example.com` 与 `example.com.au`）时误替换或连续替换。
- **生成的 CSS 缓存文件**：`process_site_root` 在解压站点根目录后调用 `cleanup_elementor_generated_css "$site_root"`，删除 `wp-content/uploads/elementor/css/` 下的 `*.css` 缓存文件，保留目录和其他文件；随后由同一流程的 `chmod`/`chown` 统一设置权限与属主。首次访问站点时 Elementor 会按新域名和新元数据重新生成 CSS。即使原备份包缺少某个 `post-<ID>.css` 且 `_elementor_css` 仍标记为文件状态，该流程也会通过清理元数据恢复自动重建。

注意事项：

- 脚本只处理源包域名（`domain_name`）与最终域名（包名或 `-N`）之间的替换；若 Elementor 数据中还残留更早的第三方模板域名，需要按迁移指南手动使用 `wp elementor replace-urls` 处理。
- `_elementor_css`、`_elementor_element_cache`、`_elementor_page_assets` 与 `uploads/elementor/css/*.css` 都是可重建缓存，清理不会影响文章、页面或商品数据。
- 清理后首次访问会触发 Elementor 重建 CSS，页面会有一次性生成开销；如需批量预生成，可在站点根目录执行 `wp elementor flush-css --regenerate`，注意使用与站点文件相同的属主并提高 WP-CLI 内存限制。
- 修改相关函数后运行 `python -X utf8 -m unittest discover -s wp/woocommerce/woo_df/sh/tests -p "test_deploy_elementor_migration.py" -v`，验证 SQL 变体替换、URL 边界匹配、非法域名拒绝、CSS 缓存清理与幂等性；同时运行既有 robots 测试确认部署脚本函数未被破坏。
- 已有站点需要批量修复时使用 [repair_wp_elementor_migration.py](repair_wp_elementor_migration.py)：默认预览，`--apply` 需显式选择站点，修改前备份 Elementor 相关 postmeta、相关小工具 options 与 CSS，支持 `--warm` 预热和 TSV 报告；不要通过重跑本部署脚本修复在线站点。除同级旧域名目录与 `--domain-map` 外，脚本会把 `.test`/`.local`/`.localhost`/`.invalid`/`.example` 保留测试域名自动识别为旧域名（忽略 `www.w3.org` 等 XML 命名空间）；预览报告的 `css_old_hosts`/`css_other_hosts`、`widget_old_options` 会列出只残留在生成 CSS 或 `widget_block` 等小工具选项中的旧主机，修复时删除并重建 CSS、通过 PHP 反序列化安全更新小工具选项。其它历史真实旧域名仍需用 `--domain-map <文件>` 按行写明 `<当前域名> <旧域名> [更多旧域名...]`；未映射的第三方主机会保留在 `other_hosts`/`needs_mapping` 提示中，不会被静默替换。
- 页面空白、内容截断或广告图之外仍缺少部分区块时，还要检查 PHP 运行时配置：用 [precheck_wp_php_runtime.py](precheck_wp_php_runtime.py) 只读扫描 `memory_limit`、执行时间、`.user.ini`/PHP-FPM 覆盖与站点错误日志中的内存耗尽致命错误，用法和阈值见 [Readme@WordPress迁移注意事项与常见坑.md](Readme@WordPress迁移注意事项与常见坑.md) 的 PHP 运行时与内存预检章节。
- 旧版部署脚本只在 `uploads/elementor/css/post-*.css` 中执行 `s/http:\/\/<源域名>/https:\/\/www.<最终域名>/g`，没有更新数据库 `_elementor_data`，也匹配不到 `https://www.<旧域名>`；因此同一批迁移中会出现“有的站广告图正常（CSS 中恰好是 `http://<旧域名>`）、有的站广告图消失（CSS 中为 `https://www.<旧域名>`、CSS 缺失且 `_elementor_css` 仍是 `file`，或 `WP_HOME`/`WP_SITEURL` 仍指向旧域名）”的差异。当前脚本已改为数据库替换并删除样式缓存，`WP_HOME`/`WP_SITEURL` 由部署收尾一致性检查阻断，不再依赖 CSS 文本替换。
- 故障现象、手工修复命令和验收步骤见 [Readme@服务器环境配置流程和迁移指南.md](Readme@服务器环境配置流程和迁移指南.md)，WordPress 迁移与 Elementor 问题汇总见 [Readme@WordPress迁移注意事项与常见坑.md](Readme@WordPress迁移注意事项与常见坑.md)。

## 域名更换部署与旧域名清理

使用 `deploy_wp_full.sh -N <new_domain>` 或 [deploy_recovery_sites.sh](backup_sites/deploy_recovery_sites.sh) 的双列映射把旧站部署到新域名时，部署脚本只自动更新站点运行必需的一部分内容（含 Elementor 数据旧域名替换与样式缓存清理）；其余数据库正文、缓存、站点层与入口层配置仍可能保留源域名。以下按当前脚本行为列出自动范围与清理清单。

### 目标域名写错或映射不一致

- 已用错误目标域名完成部署后，再修正 `~/migrate.txt` 重跑 `deploy_recovery_sites.sh` 会得到 `mapping_mismatch` 冲突：输出同时列出当前映射目标和状态标记中的旧 `marker_target`，默认退出且不重新部署。这是防止静默跳过或误覆盖已有站点的保护，不要只删除状态标记绕过。
- 确认旧目标部署错误且部署后没有业务写入时，先备份旧目标数据库与 vhost/rewrite，再按 [目标映射写错后的重部署与旧实例清理](backup_sites/README.get_site_pkgs.md#目标映射写错后的重部署与旧实例清理) 用 `--force` 重部署到新目标、创建新目标宝塔站点，验证后使用 [remove_wp_sites.py](remove_wp_sites.py) 批量删除旧目标，先跑 `--dry-run` 再执行，说明见 [Readme@remove_wp_sites.md](Readme@remove_wp_sites.md)。
- `--force` 只按当前映射重新解压站点包、重建数据库并覆盖新目标目录，不会清理旧目标的站点目录、数据库、宝塔站点、vhost、rewrite、日志与建站状态；旧目标需另行清理并复查 `.conf.bak`、`well-known`、访问日志与建站状态标记等残留。
- 若旧目标已经对外服务并产生订单、内容或插件修改，不要用 `--force` 覆盖式重部署，应在旧实例上做域名与 URL 迁移，避免丢失部署后的数据。

### 自动更新范围

| 对象 | 自动更新行为 | 边界 |
| --- | --- | --- |
| 站点目录与数据库 | 站点解压到 `/www/wwwroot/<user>/<target>/wordpress`，数据库名使用 `<user>_<target>` 并导入 SQL | 旧目录与旧数据库不会自动删除 |
| `wp-config.php` | 文件存在时改写 `DB_HOST`（非默认端口写成 `HOST:PORT`）、`DB_NAME`、`DB_USER` 与数据库密码常量，并按托管块规范 HTTPS 配置：移除历史重复/废弃写法后写入唯一托管块（`FORCE_SSL_ADMIN` + 按 `X-Forwarded-Proto` 判断的 `$_SERVER['HTTPS']` 赋值），写入前 `php -l` 校验并原子替换 | 文件缺失时跳过并继续部署；不修改 `WP_HOME`、`WP_SITEURL`、`WP_CONTENT_URL`、`COOKIE_DOMAIN` 等自定义常量，也不处理其它硬编码域名；HTTPS 托管块的锚点、清理范围与幂等规则见上文 **wp-config.php 的 HTTPS 配置与数据库站点地址** |
| 数据库站点地址 | 执行 SQL 把 `wp_options` 中 `home`、`siteurl` 设为 `https://www.<target>` | 仅这两个选项，且当前 SQL 固定表名 `wp_options`（现有站点前缀均为 `wp_`）；不以 `WP_HOME`/`WP_SITEURL` 常量替代数据库更新，原因见上文；Elementor 数据中的旧域名引用由 Elementor 迁移修复处理，其余文章正文、`postmeta`、小工具、序列化选项、插件表等不批量替换 |
| 站点地址一致性检查 | 部署收尾调用 `audit_site_url_consistency`，以 `https://www.<target>` 为基准核对数据库 `home`/`siteurl` 与 `wp-config.php` 活跃的 `WP_HOME`/`WP_SITEURL`（如有） | 未配置常量时以数据库为准并通过；仅核对单行静态字符串，动态/多行写法报无法静态核对；任一值不一致时站点部署失败，不归档压缩包、不写状态标记，检查不改写常量 |
| `robots.txt` | 移除旧 `Sitemap:` 行并按目标域名追加三条 Sitemap；文件缺失时从 `$SH/robots.txt` 初始化 | 其它规则和注释保留；非 Sitemap 行中的旧域名不替换；写入失败只记警告，不阻断部署 |
| Elementor 数据与样式缓存 | 导入 SQL 后替换 `wp_postmeta._elementor_data` 中源域名 URL 并删除 `_elementor_css`、`_elementor_element_cache`、`_elementor_page_assets` 元数据；解压站点后删除 `wp-content/uploads/elementor/css/*.css` | 只处理源包域名到最终域名的替换；更早的第三方模板域名、其它缓存目录与其它数据库表不在自动范围，见上文 **Elementor 迁移修复** |
| Yoast SEO 索引 | 不自动处理。`wp_yoast_indexable` 的 `permalink`、`canonical`、`twitter_image`、`open_graph_image`、`open_graph_image_meta` 等字段与 `wp_yoast_seo_links` 可能保留旧域名或多轮迁移前的旧域名 | 影响 canonical、Open Graph、Twitter Card 与 JSON-LD 的域名一致性；Sitemap 通过 `get_permalink()`/`home_url()` 自动跟随 `home`/`siteurl`，不依赖这些索引行。需要时用 [repair_wp_yoast_migration.py](repair_wp_yoast_migration.py) 定向更新 URL 并重算 `permalink_hash`，只有需要重建派生 SEO 数据时才执行 `wp yoast index --reindex`（耗时高，不纳入默认解压部署） |
| 伪静态 rewrite | `deploy_recovery_sites.sh` 在部署成功后把伪静态模板复制到 `/www/server/panel/vhost/rewrite/<target>.conf` | `deploy_wp_full.sh` 当前按源域名写入 `<source>.conf`，直接使用 `-N` 时需自行补写目标域名 rewrite 并清理旧域名文件；包装脚本也不删除旧域名 rewrite |
| 状态标记与历史产物 | 部署完成标记默认启用，按最终域名原子写入并记录源/目标域名、用户与数据库元数据；成功后先写标记再归档或删除压缩包 | 旧版本按源域名创建的标记不再作为最终域名完成依据，需要重新部署一次或手工调整标记名；旧域名备份包、日志和归档目录不会自动清理 |

### 手动检查与清理

自动更新范围之外，按以下顺序处理旧域名残留。命令中的域名、用户与路径需替换为实际值，执行前先备份数据库和站点目录。

1. 确认源/目标映射与部署方式：批量改名优先使用 `deploy_recovery_sites.sh`，先用 `--dry-run` 核对计划；单站可使用 `deploy_wp_full.sh -M single -u <user> -n <source> -N <target>`，目标域名传裸域名，不带协议与 `www.`。
2. 检查 `wp-config.php` 与自定义代码：确认是否存在 `WP_HOME`、`WP_SITEURL`（这两个常量会覆盖数据库 `home`/`siteurl`，如存在须与新域名及数据库值一致）、`WP_CONTENT_URL`、`COOKIE_DOMAIN` 等硬编码常量，并搜索主题、插件与 `functions.php` 中残留的旧域名：

   ```bash
   grep -RIn --include='*.php' --include='*.js' --include='*.css' --include='*.html' 'old.example' /path/to/wordpress
   ```

3. 替换数据库正文与其它表中的旧域名：部署脚本只自动修改 `home`/`siteurl` 与 Elementor 的 `_elementor_data`，其余表需在备份后单独替换。使用 WP-CLI 时先跑 `--dry-run` 核对命中数量，再执行替换；序列化数据由 WP-CLI 处理，`--skip-columns=guid` 用于保留文章 GUID。旧域名可能同时存在 http/https 与带不带 `www` 的写法，应按实际存在的形式逐项检查：

   ```bash
   sudo -u www wp option get home --path=/path/to/wordpress
   sudo -u www wp option get siteurl --path=/path/to/wordpress

   sudo -u www wp search-replace 'https://www.old.example' 'https://www.new.example' --all-tables --skip-columns=guid --dry-run --path=/path/to/wordpress
   sudo -u www wp search-replace 'https://www.old.example' 'https://www.new.example' --all-tables --skip-columns=guid --path=/path/to/wordpress
   ```

4. 清理生成缓存与缓存层：部署流程已清理 Elementor 缓存元数据与生成 CSS；若之后仍出现旧域名，再清理 Elementor 生成的 CSS 与页面缓存并重新生成；同时清理页面缓存、对象缓存与 CDN 缓存，并检查 `wp-content/uploads` 下是否仍有旧域名。
5. 处理站点层与入口层：确认 `/www/server/panel/vhost/rewrite/<target>.conf` 存在并删除旧域名 rewrite；创建目标域名的宝塔站点与 nginx vhost，切换完成后停用或删除旧域名站点；使用增强反代时更新反代 `routes.map` 中的目标域名并清理旧域名路由后 reload；Cloudflare 侧为新域名完成 zone、DNS、SSL、邮箱转发与激活，旧域名 DNS/zone 是否保留或跳转按业务决定，不保留时清理相关记录。若需要把存量站点规则同步为当前模板，使用 `update_robots.sh --apply`（会先备份）。
6. 收口旧产物：按回溯需求归档或清理旧域名备份包、旧域名目录/数据库、旧域名日志与状态标记；不要把旧域名包继续作为新域名后续部署的来源。需要整站批量删除旧域名站点、数据库与残留时，使用 [remove_wp_sites.py](remove_wp_sites.py)（先 `--dry-run` 核对，再用 `--report` 复查），说明见 [Readme@remove_wp_sites.md](Readme@remove_wp_sites.md)。目标映射写错导致旧目标实例需要整站清理时，按 [目标映射写错后的重部署与旧实例清理](backup_sites/README.get_site_pkgs.md#目标映射写错后的重部署与旧实例清理) 备份、删除并清理残留。

### 旧域名残留检查

- 访问 `https://www.<target>/robots.txt`，确认只包含新的三条 Sitemap、没有旧域名；需要纳入批量检查时可运行 `cloudflare_dns_tool.py --audit-security --audit-domain <target>`。
- 检查首页、商品页与 `sitemap_index.xml` 的源码和跳转，确认 canonical、站点资源 URL 与 Sitemap 均指向新域名。
- 用 `wp option get home`、`wp option get siteurl` 确认站点地址为 `https://www.<target>`；用 `wp search-replace ... --dry-run` 或导出 SQL 搜索确认正文、`postmeta`、序列化选项中不再命中旧域名。
- 复查 `wp-config.php` 自定义常量、主题/插件硬编码、`robots.txt` 非 Sitemap 规则、Elementor CSS、宝塔站点与 vhost、伪静态 rewrite、反代 `routes.map` 与 Cloudflare DNS/zone 配置，确认没有把旧域名带入新站。
- 从备份中搜索或上线后请求旧域名时，明确旧域名应返回 404、跳转还是停用，避免旧域名继续指向新站或旧缓存。

## 相关文档

- [服务器环境配置流程和迁移指南](Readme@服务器环境配置流程和迁移指南.md)：迁移包拉取、双列映射部署与服务器侧配置。
- [backup_sites/README.get_site_pkgs.md](backup_sites/README.get_site_pkgs.md)：备份导出、改名导出与 `deploy_recovery_sites.sh` 用法。
- [本地建站环境与流程说明](../pys/Readme@本地建站环境依赖和流程说明.md)：本地模板站、批量复制与站点包准备。
- [Cloudflare 域名配置说明](../pys/ReadMe@Cloudflare域名配置@SSL@邮箱转发与投诉邮件.md)：Cloudflare 配置与 `--audit-security` 只读巡检。
