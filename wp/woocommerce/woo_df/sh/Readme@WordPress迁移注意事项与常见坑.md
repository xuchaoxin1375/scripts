[toc]

## 适用范围与相关文档

本文汇总 WordPress 站点迁移前后容易忽略的问题和常见故障，重点覆盖 Elementor 页面构建器。具体部署流程、脚本参数和命令以以下文档为准：

- [Readme@服务器环境配置流程和迁移指南.md](Readme@服务器环境配置流程和迁移指南.md)：迁移主线、备份拉取、宝塔建站、插件更新和收尾。
- [Readme@deploy_wp_full.md](Readme@deploy_wp_full.md)：`deploy_wp_full.sh` 的部署行为与 Elementor 自动修复机制。
- [backup_sites/README.get_site_pkgs.md](backup_sites/README.get_site_pkgs.md)：站点备份、拉取和双列白名单部署。

## 迁移前

- **确认迁移范围**：明确源服务器与目标服务器、源域名与目标域名、是否保留旧域名跳转、哪些站点不迁移；记录每个站点的用户目录、所属人员、数据库前缀和特殊插件白名单。
- **停止或调整定时任务**：迁移前暂停自动备份、备份传输和站点 cron，避免新服务器尚未部署完成时被备份任务覆盖或重复写库。
- **备份数据库与文件**：导出 SQL 与站点根目录包；涉及 Elementor 时确认 `wp-content/uploads/elementor/` 也完整包含，不要只导出 `wp-content/themes` 和 `plugins`。
- **记录环境基线**：PHP、MySQL、WordPress、主题和插件版本，特别是 Elementor 与 Elementor Pro 版本、WooCommerce 版本和特殊支付插件。
- **准备测试与回滚方案**：保留旧服务器或旧备份包的可恢复版本；切换前用 hosts 或临时域名验证，不要直接覆盖唯一可用实例。

## 域名、数据库与固定链接

- **站点地址统一**：迁移后更新 `wp_options` 的 `home` 和 `siteurl`，统一为 `https://www.<domain>`；注意 `http`/`https`、带不带 `www`、大小写和端口。
- **wp-config 常量不要与数据库脱节**：`WP_HOME`/`WP_SITEURL` 会覆盖数据库 `home`/`siteurl`，但插件直接读取 `wp_options`、WP-CLI `wp option get` 与正文绝对 URL 不会跟随变化；不要只改常量或只改数据库其中一处。部署脚本会自动更新数据库两项并维护 HTTPS 托管块，部署收尾还会核对活跃 `WP_HOME`/`WP_SITEURL` 与数据库/最终域名的一致性，不一致时阻断该站部署；自定义常量须与新域名和数据库值一致（托管块不修改这两个自定义常量）。
- **不要只用简单文本替换**：WordPress 数据包含 PHP 序列化数组和 JSON 字符串，简单 SQL `REPLACE` 可能破坏长度字段或漏掉转义斜杠；优先使用 `wp search-replace` 处理常规表，针对 Elementor 使用 `wp elementor replace-urls`。
- **序列化与转义数据**：Elementor 的 `_elementor_data` 是 JSON，URL 常写成 `http:\/\/old.example.com\/...`；主题自定义器、小工具、菜单、表单动作和缓存 transient 也可能包含旧域名。
- **数据库兼容**：确认 MySQL 版本、字符集 `utf8mb4`、SQL mode、用户权限、表前缀与导入完整性；导入失败不要继续切换流量。
- **固定链接与重写**：执行 `wp rewrite flush` 或在后台保存固定链接；检查 nginx 伪静态模板是否与站点目录匹配。
- **残留旧域名**：Yoast 结构化数据、SEO indexable、表单提交记录、历史订单与邮件模板、过期 transient 可能仍引用旧域名；先备份，再限定范围清理或重建索引，Yoast 的影响与重建见本文 [Yoast SEO 与旧域名索引](#yoast-seo-与旧域名索引)。
- **定时任务与缓存**：清理对象缓存、页面缓存、transient；检查 `wp-cron` 是否被禁用以及系统 cron 是否正常触发。
- **WooCommerce 相关**：检查商店页面 ID、支付回调 URL、Webhook、邮件模板、订单归因和第三方支付插件配置；支付插件目录与版本不能用错。

## 文件、权限与插件

- **uploads 完整性**：确认 `wp-content/uploads` 下图片、缩略图、`elementor/` CSS 与字体目录完整；Linux 区分大小写，跨平台打包要检查文件名大小写。
- **权限与属主**：站点目录及上传目录应允许 PHP-FPM 用户写入，通常属主为 `www:www`；目录与文件权限沿用服务器基线，避免把备份机的 ACL 或 root 属主带过来导致 Elementor 无法生成 CSS。
- **共享插件软链接**：使用 `/www/<plugin>` 符号链接共享插件时，检查 `.user.ini` 的 `open_basedir` 是否包含共享目录，以及软链接目标权限是否允许 `www` 读取。
- **插件与 `functions.php` 更新**：备份包中的插件和主题 `functions.php` 通常过时，迁移后按白名单安装或更新；不要盲目覆盖站点专属支付插件、定制 `functions.php` 或子主题。
- **缺失插件与 PHP 警告**：`active_plugins` 记录了缺失插件时，日志可能出现 `file_exists(): open_basedir restriction` 或插件加载警告；核对插件目录、启用状态和必需支付网关。
- **主题与模板**：确认使用正确主题或子主题、Header/Footer 模板和菜单位置；不要遗漏自定义 CSS/JS、favicon、logo、社交图片。
- **敏感配置**：`wp-config.php` 数据库凭据、密钥盐、代理与支付配置只保留在正确环境，不复制到公开备份或仓库。

## 缓存、CDN 与反爬

- **Cloudflare 与 SSL**：确认 SSL 模式与源站证书匹配，否则容易出现 520、重定向循环或 403；切换后清理 Cloudflare 缓存。
- **页面与浏览器缓存**：迁移或改域名后清理页面缓存、浏览器缓存和 CDN；验收用无痕窗口或强制刷新，避免旧 CSS/HTML 干扰判断。
- **JS 挑战与反爬**：站点启用 JS 挑战时，`curl` 可能得到 302、403、444 或被 Cloudflare 包装成 520；应使用真实浏览器或白名单 UA，以 Network 404、控制台和渲染结果为准。
- **nginx 与宝塔配置**：检查站点根目录、伪静态、证书、`.well-known`、日志路径和限流规则；宝塔批量建站可能覆盖伪静态模板，需要重新确认。
- **验收前别开自动备份**：确认站点部署和数据库导入稳定后再恢复自动备份、CDN 切换和定时任务。

## Elementor 专项问题

Elementor 及 Elementor Pro 把页面结构、样式和模板分散保存在数据库元数据、生成 CSS 文件和缓存中，迁移时最容易出现数据库看起来正常但首页样式异常的情况。

### 数据层：旧域名与模板引用

- `wp_postmeta._elementor_data` 保存页面和模板 JSON，背景图、图片框、按钮链接、视频和自定义字段 URL 常是绝对地址，且 JSON 中斜杠被转义为 `\/`；简单 CSS `sed` 或只修改 `wp_options` 无法修复。
- 模板导入、站点克隆或历史更名后，数据里可能残留更早的第三方域名，例如 `old.example.com` 仍留在背景图 URL 中。
- Elementor Pro 的 Theme Builder（Header、Footer、Single、Archive）、Popup、全局模板、Loop Item 和 WooCommerce Builder 模板都各自有独立 post ID 与 `_elementor_data`，不要把首页修好就忽略模板。
- 动态标签（站点 URL、Logo、ACF 自定义字段、作者信息）可能引用旧站点或缺失字段；迁移后检查首页、商品页和归档页。
- Elementor 数据之外，Yoast 结构化数据、自定义 CSS、表单动作与邮件模板、第三方缓存 transient 也可能保留旧域名；通常不影响页面渲染，但做 SEO 验收时要按 [Yoast SEO 与旧域名索引](#yoast-seo-与旧域名索引) 抽查并重建索引。

### 样式与缓存层：生成 CSS 与元数据不一致

- 页面和模板样式通常生成在 `wp-content/uploads/elementor/css/post-<ID>.css`，还包括 kit（如 `post-12.css`）、Header、Footer 等模板 CSS。
- 如果迁移包漏掉某个 CSS 文件，但 `wp_postmeta._elementor_css` 仍标记 `status=file`，Elementor 前端会继续输出该文件链接，服务器返回 404 且不会自动重建，表现为布局错乱、标题不居中、商品栅格间距异常。
- `_elementor_element_cache` 保存渲染后的元素 HTML 缓存，`_elementor_page_assets` 保存页面资源依赖；改域名或替换数据后要清理，否则可能读到旧缓存。
- Elementor 样式打印方式可能是外链文件或内联样式；迁移后确认 `uploads/elementor/css` 目录可写，以及主题或插件没有强制缓存旧 CSS。
- Google Fonts、本地字体、图标字体 CSS 与资源文件如果缺失或缓存域名错误，会导致排版、图标显示异常。
- 排查时逐个确认：首页 HTML 引用的 `post-<ID>.css` 是否返回 200、错误日志是否有 `open() ... failed`、浏览器 Network 是否有 404、CSS 内是否含旧域名。

### 版本、运行与兼容性

- Elementor 与 Elementor Pro 版本需要匹配；只更新其中一个或直接复制旧插件目录容易导致编辑器或前端异常。
- 主题（如 WooCommerce 主题）与 Elementor、WooCommerce 版本组合也要核对，升级后检查容器布局、产品网格、购物车和结账小工具。
- Elementor 编辑器和 CSS 生成依赖 PHP 内存、上传目录写权限和 PHP 扩展；WP-CLI 内存限制较低时 `wp elementor replace-urls`、`flush-css --regenerate` 可能报 `Allowed memory size exhausted`，要以站点属主执行并适当提高 `memory_limit`。
- 优化插件（JS/CSS 合并压缩、延迟加载、页面缓存）和 Cloudflare 缓存可能掩盖或放大 Elementor 的 404 与 JS 错误，排查时先临时关闭缓存。
- 外部模板库、license 与 connect、远程图标或字体依赖不可用不会阻止页面渲染，但会导致保存或编辑体验异常。

### 迁移处理与验收

- `deploy_wp_full.sh` 已自动处理源域名到最终域名的 Elementor `_elementor_data` 替换和样式与元素缓存清理；细节、边界和手工 `wp elementor replace-urls`、`flush-css --regenerate` 命令见 [Readme@deploy_wp_full.md](Readme@deploy_wp_full.md) 与 [Readme@服务器环境配置流程和迁移指南.md](Readme@服务器环境配置流程和迁移指南.md) 的 Elementor 排障章节。
- 清理后首次访问会触发 Elementor 重建 CSS；不要因为第一次打开较慢就反复重建。若需要批量预生成，可在确认属主和内存限制后执行 `wp elementor flush-css --regenerate`。
- 若 Elementor 数据残留不属于源域名或目标域名的历史第三方域名，需要先备份，再对每个旧 URL 变体（`http://`、`https://`、带 `www.`、JSON 转义形式）分别执行 `wp elementor replace-urls`。
- 验收至少覆盖首页、Header、Footer、普通页面、商品详情、商品归档、购物车、结账和我的账户；检查浏览器控制台、Network 请求状态和 PHP 错误日志。

## Yoast SEO 与旧域名索引

Yoast SEO 会把页面、文章、商品、分类、作者等对象的 SEO 数据预生成到自定义表，迁移域名后这些表不会随 `wp_options.home`/`siteurl` 自动更新。Elementor 或页面布局正常，并不代表 SEO 输出已经指向新域名。

### 影响范围

- `wp_yoast_indexable` 保存 `permalink`、`permalink_hash`、`canonical`、`twitter_image`、`open_graph_image`、`open_graph_image_meta` 等字段；旧域名会导致页面头部的 `<link rel="canonical">`、`og:url`、Twitter/Open Graph 图片地址、JSON-LD `@id`/`url`/breadcrumb 以及 Sitemap 仍指向旧域名或更早的模板域名。
- `wp_yoast_seo_links` 保存站内/站外链接分析记录，残留旧 URL 主要影响后台 SEO 链接统计与后续分析，通常不影响页面渲染。
- 典型症状是页面能正常打开、广告图也正常，但搜索引擎抓取到的 canonical/结构化数据/站点地图指向已失效旧域名，或分享到社交平台时抓取旧地址/旧图片；这不会直接造成白屏或图片缺失，却会削弱新域名的收录、权重归并与分享展示。
- 多轮迁移或模板导入的站点常同时残留多个旧域名。例如首页只检查到 `https://www.apiculturestore.com/`，而 `wp_yoast_indexable` 中大量记录还包含更早的 `www.frenchhoneyfarm.com`；只替换最近一次域名不够，需按当前站点地址整体重建或完整映射全部旧域名。

### 是否值得重建、耗时如何

- 对正式对外、依赖搜索流量的站点值得做；对测试站、禁止索引的站点或已确认 Yoast 表中没有旧域名的站点可以跳过。
- 不要用 SQL 直接替换 `wp_yoast_indexable.permalink`：Yoast 用 `permalink_hash = <permalink 长度>:<md5(permalink)>` 定位索引记录，只改 URL 不更新哈希会造成索引查找不一致。优先使用 Yoast 自带 WP-CLI 重建。
- 耗时主要随 `wp_yoast_indexable` 记录数和站点插件复杂度增长，而不是随页面数量线性对应；WooCommerce 站可能有数万条 indexable（含商品、变体、分类、归档等）。执行前先统计行数与旧域名命中数，低峰期在后台分批运行，避免多个大站同时重建压满数据库/PHP。实测 `apiculturestoremeta.com` 约 2.1 万条 indexable，使用 `--interval=0` 重建耗时约 16 分钟；5 万~7 万条规模的站点应预留更长时间并严格错峰，不宜放进同步部署流程。
- `wp yoast index` 默认只处理未索引对象，已存在的旧记录不会被刷新；需要带 `--reindex`（会清空并重建 `wp_yoast_indexable` 与 `wp_yoast_indexable_hierarchy`）。`--interval` 默认 500000 微秒（0.5 秒），表示每批之间的等待；`--interval=0` 可去掉批间等待，但不会改变单条索引本身的 PHP/数据库开销。
- 重建只影响可再生的 SEO 索引表，不修改文章、商品、订单或页面内容；执行前仍应备份 Yoast 相关表，避免中途失败或需要回滚。

常用流程：

```bash
# 1. 先统计 Yoast 索引是否有旧域名（把 old.example.com 替换为实际旧域名）
#    以及 indexable 总行数，评估耗时
mysql -N -B <db_name> -e "
SELECT COUNT(*) AS total_indexables FROM wp_yoast_indexable;
SELECT COUNT(*) AS old_refs FROM wp_yoast_indexable
WHERE permalink LIKE '%old.example.com%'
   OR canonical LIKE '%old.example.com%'
   OR twitter_image LIKE '%old.example.com%'
   OR open_graph_image LIKE '%old.example.com%';
"

# 2. 备份 Yoast 表（密码通过 MYSQL_PWD 环境变量传入，不要写入命令历史）
mysqldump --single-transaction --quick <db_name> \
  wp_yoast_indexable wp_yoast_indexable_hierarchy wp_yoast_primary_term \
  wp_yoast_seo_links wp_yoast_migrations | gzip > /path/to/yoast_before.sql.gz

# 3. 以站点属主执行全量重建；内存不足时提高 memory_limit
sudo -u www php -d memory_limit=768M /usr/local/bin/wp \
  --path=/www/wwwroot/<user>/<domain>/wordpress \
  yoast index --reindex --skip-confirmation --interval=0
```

### 验收与回退

- 首页与商品页源码中的 `<link rel="canonical">`、`og:url`、`og:image`、JSON-LD `@id`/`url` 不再出现旧域名；`wp_yoast_indexable` 和 `wp_yoast_seo_links` 的旧域名命中数应为 0（若链接表有孤儿记录，可再运行 `wp yoast cleanup`）。
- 访问 `sitemap_index.xml` 与对应子 Sitemap，确认 URL 均使用最终域名；刷新 WordPress 固定链接与页面/CDN 缓存后再用无痕窗口抽查。
- 需要回退时停止重建，导入备份的 Yoast 表 SQL 恢复；随后刷新页面/对象缓存即可。

## 迁移后审计与修复策略

### 为什么有的站点正常、有的异常

- **旧版脚本的 CSS 文本替换只覆盖一种写法**：旧版 `deploy_wp_full.sh` 只对 `wp-content/uploads/elementor/css/post-*.css` 执行 `s/http:\/\/<源域名>/https:\/\/www.<最终域名>/g`。源站 CSS 中恰好是 `http://<源域名>/...` 的站点会被改成新域名，首页广告图看起来正常；CSS 中使用 `https://www.<旧域名>/...`、`https://<旧域名>/...` 或 `http://www.<旧域名>/...` 的站点匹配不到，广告图或背景图继续请求已失效旧域名，所以显示不出来。而且旧脚本没有改数据库 `_elementor_data`，只是把问题暂时藏在已生成的 CSS 中：以后保存 Elementor 页面、升级插件、清理缓存或重新生成样式时，旧地址会再次出现。
- **`WP_HOME`/`WP_SITEURL` 常量覆盖数据库**：若 `wp-config.php` 残留指向旧域名的活跃常量，WordPress 会优先使用常量地址，即使数据库 `home`/`siteurl` 已改成新域名，页面输出、Elementor 重新生成的 CSS 与资源地址仍可能落回旧域名；当前部署脚本已在收尾检查并阻断此类不一致，存量站点需删除错误常量或改为新域名。
- **首页 CSS 文件是否存在**：Elementor 首页 CSS `post-<首页ID>.css` 与 kit/Header/Footer 模板 CSS 完整时，页面可以直接加载完整样式；文件缺失但 `_elementor_css` 仍标记 `status=file` 时会持续 404。即使同一主题、同一批迁移，不同站点备份包中的 CSS 文件完整度也可能不同。
- **旧域名所在位置不同**：旧域名只出现在已生成的 CSS 文件里时，旧部署脚本的 CSS 文本替换可以让页面暂时正常；旧域名仍存在于 `_elementor_data` 的 JSON 中时属于潜在问题，一旦保存页面、升级插件或清理缓存触发 CSS 重建，旧图片地址会重新出现。
- **旧域名不是源包目录名**：多次改名或模板导入会让 `_elementor_data` 或旧 CSS 中保留更早的第三方域名；这种域名不是本次部署的 `domain_name`，自动替换不会命中，需要显式提供域名映射后修复。
- **表面正常不代表没有隐患**：首页 CSS 文件存在且已修补的站点，其首页数据里仍可能残留旧域名；另一些站点只有搜索、归档、弹窗等模板 CSS 元数据指向缺失文件，首页正常但访问对应页面才会异常。
- **主题相关性不是根因**：Astra、Woostify 等主题都有受影响站点。主题主要影响页面布局对 Elementor CSS 与 Theme Builder 模板的依赖程度，真正根因仍是数据库元数据、生成 CSS 文件和旧 URL 的一致性。
- **备份包与数据库可能不同步**：只更新数据库包的增量备份不会刷新站点目录包；如果数据库中的 `_elementor_data`、`_elementor_css` 或元素缓存比目录包里的生成 CSS 更新，部署后就会出现元数据指向缺失文件的问题。

### 修复放在迁移部署后，而不是改备份导出脚本

- **备份导出脚本保持通用**：`get_site_pkgs.sh` 负责扫描、打包、数据库导出、压缩校验、原子替换、改名导出和传输；不应解析 Elementor 私有元数据或绑定具体插件缓存策略，否则会降低脚本整洁性和通用性。
- **部署后修复更贴近问题**：修复对象是已部署站点的数据库元数据、旧 URL 和生成缓存，与 `deploy_wp_full.sh` 共用替换规则，可对已有站点幂等重跑，也能按首页影响、模板影响分批处理。
- **不要用部署脚本充当批量修复工具**：在在线站点上重跑 `deploy_wp_full.sh` 会重新解压站点包并导入 SQL，可能覆盖部署后的订单、内容、插件和 `functions.php` 修改。批量修复应使用独立的修复脚本。
- **备份一致性边界**：只备份数据库时可以配合旧目录包使用，但迁移部署后需要由部署或修复流程清理并重建可再生成缓存；这属于迁移后处理，不写入备份导出脚本。

### 独立修复脚本

[repair_wp_elementor_migration.py](repair_wp_elementor_migration.py) 用于修复已经部署的站点：

- 默认只读预览；`--apply` 必须显式指定 `--site`、`--site-file`、`--user` 或 `--all`，避免误改全部站点。
- 自动从站点目录同级的旧域名目录推导旧域名，也支持 `--domain-map` 文件按行指定 `<当前域名> <旧域名> [更多旧域名...]`。旧域名目录已删除或不是同级目录（多次改名、模板带入）时，自动推导只能得到当前域名，必须显式传 `--domain-map`；只读预览会列出 `other_hosts`/`needs_mapping`，不会静默替换第三方域名。
- 修改前备份相关 `wp_postmeta` 行（`postmeta_elementor_before.sql.gz`，使用 `REPLACE INTO` 安全恢复格式）和 Elementor CSS 目录（`elementor_css_before.tar.gz`）。
- 替换 `_elementor_data` 中的旧域名变体，删除 `_elementor_css`、`_elementor_element_cache`、`_elementor_page_assets` 元数据，清理 `uploads/elementor/css/*.css`。
- `--warm` 会向本机 nginx 发送一次首页请求以触发 CSS 重建，并检查首页 CSS 文件是否生成；`--report` 输出 TSV 报告便于分批对账。

常用流程：

```bash
# 只读预览指定站点或站点清单
MYSQL_PWD='<mysql-password>' python3 /www/sh/repair_wp_elementor_migration.py \
  --site old.example.com --report /path/to/preview.tsv

# 先对 1-2 个试点站点执行，修复后自动预热
MYSQL_PWD='<mysql-password>' python3 /www/sh/repair_wp_elementor_migration.py \
  --site pilot1.example.com --site pilot2.example.com --apply --warm \
  --backup-dir /www/backup/elementor_repair_<时间> --report /path/to/pilot.tsv

# 按审计得到的站点清单分批修复
MYSQL_PWD='<mysql-password>' python3 /www/sh/repair_wp_elementor_migration.py \
  --site-file /path/to/sites.txt --apply --warm \
  --backup-dir /www/backup/elementor_repair_<时间> --report /path/to/result.tsv

# 修复后幂等复查：needs_repair/front_css_missing 应为 False，old_hosts 应为空
MYSQL_PWD='<mysql-password>' python3 /www/sh/repair_wp_elementor_migration.py \
  --site-file /path/to/sites.txt --report /path/to/postcheck.tsv
```

回滚时按备份目录中的 `postmeta_elementor_before.sql.gz` 导入对应数据库恢复相关元数据，并将 `elementor_css_before.tar.gz` 解压回 `wp-content/uploads`；恢复后再次访问首页或清理缓存即可。备份 SQL 只包含 Elementor 相关 postmeta 行，使用 `REPLACE INTO`，不会删除其他文章、商品或订单数据。

存量排查不能只看当前首页是否显示广告图：旧版 CSS 文本替换可能已经把 `post-*.css` 中的 `http://<旧域名>` 改成新域名，页面暂时正常，但 `wp_postmeta._elementor_data` 仍保留旧 URL，下次重建缓存或保存 Elementor 页面时会再次出问题。可先用只读预览或 SQL 抽查：

```sql
SELECT COUNT(*) FROM wp_postmeta
WHERE meta_key = '_elementor_data' AND meta_value LIKE '%old.example.com%';
```

发现残留后按 `--site`/`--site-file` 分批修复并保留报告；旧域名不是同级目录时先在 `--domain-map` 中补充映射。

### 浏览器自动化验收

对启用 JS 挑战或 Cloudflare 的站点，`curl` 可能返回 302、403、444 或 520，不能作为页面正常的唯一依据。可使用 Playwright 等浏览器自动化工具加载 `https://www.<domain>/` 并检查：

- 等待挑战完成后，页面标题和正文是否加载；记录最终 URL 与文档响应状态。
- `wp-content/uploads/elementor/css/post-<ID>.css` 及首页引用资源是否返回 200，浏览器控制台是否有资源 404。
- `getComputedStyle(el).backgroundImage` 是否指向最终域名，图片是否存在破图。
- 对比修复前后截图与页面高度，检查 Header、首页主体、Footer 和商品栅格布局是否恢复。
- 修复脚本默认使用本机回环预热并检查 CSS 文件生成；公开访问验收仍建议用真实浏览器抽查，避免本机与 CDN/浏览器缓存差异。

修改修复脚本后运行 `python -X utf8 -m unittest discover -s wp/woocommerce/woo_df/sh/tests -p "test_repair_wp_elementor_migration.py" -v`，覆盖 SQL 变体与转义替换、域名/表前缀校验、CSS 清理、域名映射、站点发现和 `--apply` 选择保护。

## 迁移后验收清单

- 首页、商品列表、商品详情、购物车、结算、我的账户和后台登录均能打开。
- 页面样式、图片、字体和图标完整，浏览器无 404 或 JS 报错，PHP 错误日志无新增异常。
- 搜索、筛选、加购、优惠券、订单创建、支付回调、邮件通知和第三方 Webhook 正常。
- `home`、`siteurl`、固定链接、canonical、robots.txt、Sitemap 和结构化数据均指向最终域名。
- 缓存与 CDN 命中正常，JS 挑战或限流配置没有误伤真实用户；保留回滚记录与旧域名跳转计划。
