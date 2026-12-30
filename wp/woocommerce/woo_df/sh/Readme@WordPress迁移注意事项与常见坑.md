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

## PHP 运行时与内存预检

- **症状与根因**：PHP 进程内存不足时，页面可能在输出中途被 `PHP Fatal error: Allowed memory size of ... bytes exhausted` 截断，表现为页脚或部分区块缺失、空白页或 Elementor 样式生成失败。触发点通常在首页/商品页/后台加载大量数据或生成 Elementor CSS 时；WooCommerce、Elementor、Yoast 等重插件会显著提高内存需求。错误日志位于 `/www/wwwlogs/<domain>.error.log`，可用 `grep -n "Allowed memory size" ...` 查看。
- **配置分层**：站点前台实际 `memory_limit` 取决于 PHP-FPM pool 的 `php_admin_value[memory_limit]`（最高优先级且不可被覆盖）、站点 `.user.ini`、PHP-FPM pool 的 `php_value[memory_limit]`、对应版本的 `php.ini`，以及 `wp-config.php` 的 `WP_MEMORY_LIMIT`（WordPress 只会抬高而不会降低 PHP 限制）。宝塔环境各站点通常共用 `/www/server/php/<版本>/etc/php.ini` 与同一个 PHP-FPM，修改后要重载 PHP-FPM；CLI 使用的 `php-cli.ini` 与 FPM 的 `php.ini` 可能不同（本机 CLI 默认 128M），WP-CLI 仍应使用 `php -d memory_limit=768M`。`WP_MAX_MEMORY_LIMIT` 只用于后台提权，不能替代前台的 PHP 限制。
- **预检脚本**：[precheck_wp_php_runtime.py](precheck_wp_php_runtime.py) 只读扫描 `/www/wwwroot/*/*/wordpress` 布局的站点，结合 nginx vhost 的 `enable-php-<版本>.conf` 解析对应 PHP 配置，汇总 `memory_limit`、`max_execution_time`、上传限制、重插件栈、最近错误日志中的内存耗尽/执行超时次数与最近配置修改时间，不修改任何配置或数据库。
  - 默认阈值为建议最低 256M、危险 128M、错误日志回溯 24 小时；可用 `--min-memory-mb`、`--critical-memory-mb`、`--log-window-hours` 调整。
  - 结果标注 `ok`/`warn`/`fail`/`error`：当前配置修改后仍有致命错误、有效内存不高于危险阈值，或低于建议阈值且启用重插件时标为 `fail`；仅有历史错误或接近阈值时标为 `warn`。历史错误会同时给出 `mem_fatals_since_config` 区分是否已由当前配置修复；只有存在 `fail`/`error` 时退出码为 1，可放入迁移后或部署前检查。

  ```bash
  # 单个站点预检并输出报告
  python3 /www/sh/precheck_wp_php_runtime.py \
    --site ukhomepartsclub.com --report /tmp/php_runtime_ukhomepartsclub.tsv

  # 全量只读扫描，筛选指定用户或站点清单
  python3 /www/sh/precheck_wp_php_runtime.py --report /tmp/php_runtime_all.tsv
  python3 /www/sh/precheck_wp_php_runtime.py --user zw --log-window-hours 48
  ```

- **处理与验收**：确认站点属主和 PHP 版本后，在 `php.ini` 中把 `memory_limit` 提高到适合业务的值（本机以 `1G` 为基线，经重载 PHP-FPM 生效）；也可以只对单站设置 `.user.ini`，但需注意 FPM pool 的 `php_admin_value` 会覆盖它。修复后清理 Elementor/页面缓存，重新加载首页与商品页确认内容完整，并再次运行预检确认 `mem_fatals_since_config=0` 且状态恢复；旧错误未超过回溯窗口前可能仍显示 `warn`，属于历史记录提示而非当前配置仍失败。修改预检脚本后运行 `python -X utf8 -m unittest discover -s wp/woocommerce/woo_df/sh/tests -p "test_precheck_wp_php_runtime.py" -v`。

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

- `wp_yoast_indexable` 保存 `permalink`、`permalink_hash`、`canonical`、`twitter_image`、`open_graph_image`、`open_graph_image_meta` 等字段；默认未启用动态 permalink 时，Yoast 的 `<link rel="canonical">`、`og:url`、Open Graph/Twitter 图片和 JSON-LD 中的 `@id`/`url`/breadcrumb 会直接读取这些已存储的绝对 URL，所以域名迁移后仍可能指向旧域名或更早的模板域名。
- **Sitemap 不依赖 `wp_yoast_indexable` 里的 `permalink`**：Yoast 的 `WPSEO_Post_Type_Sitemap_Provider` 在请求时使用 `get_permalink()` 与 `home_url()` 生成 `<loc>`，`wp_options.home`/`siteurl` 正确时 Sitemap 会自动跟随最终主域名。只有 `home`/`siteurl` 被 `WP_HOME`/`WP_SITEURL` 常量覆盖、静态缓存未清或固定链接配置异常时，Sitemap 才会显示旧域名。
- `wp_yoast_seo_links` 保存站内/站外链接分析记录，残留旧 URL 主要影响后台 SEO 链接统计与后续分析，通常不影响页面渲染。
- 典型症状是页面能正常打开、广告图也正常、Sitemap 已是新域名，但页面头部的 canonical、`og:url`、社交分享图片或 JSON-LD 仍指向旧域名；这不会直接造成白屏或图片缺失，却会削弱新域名的收录、权重归并与分享展示。
- 多轮迁移或模板导入的站点常同时残留多个旧域名。例如首页只检查到 `https://www.apiculturestore.com/`，而 `wp_yoast_indexable` 中大量记录还包含更早的 `www.frenchhoneyfarm.com`；只替换最近一次域名不够，需要识别全部旧主机或提供显式映射。

### 为什么不改商品数据也要处理、是否值得重建

- Yoast 为了减少前台实时计算，把“对象 → 规范化 URL、canonical、社交图片、JSON-LD 地址”等结果预先存放在 `wp_yoast_indexable`；域名是这些绝对 URL 的一部分，修改 `home`/`siteurl` 不会回填已存在的索引行。这不是商品内容变了，而是 Yoast 的反规范化缓存需要改 URL 字段。
- 对正式对外、依赖搜索流量的站点值得处理；对测试站、禁止索引的站点或已确认 Yoast 表中没有旧域名的站点可以跳过。
- **优先定向更新 URL，不要默认全量重建**：使用 [repair_wp_yoast_migration.py](repair_wp_yoast_migration.py) 只替换已识别的旧域名 URL 字段、更新 `wp_yoast_seo_links.url`，并按 `LENGTH(permalink):MD5(permalink)` 重算 `permalink_hash`。实测 `apiculturestoremeta.com` 的 20,570 行 indexable、20,357 行含旧主机记录，含备份的定向修复约 10 秒；同样的数据执行 `wp yoast index --reindex` 耗时约 16 分钟。
- 不能只写 SQL `REPLACE(permalink, ...)` 而不管哈希：Yoast 用 `permalink_hash = <permalink 字节长度>:<md5(permalink)>` 定位索引记录，只改 URL 不更新哈希会造成索引查找不一致。脚本会在同一事务中重算哈希，并验证旧域名残留与哈希不一致数均为 0，失败自动回滚。
- **何时才需要全量重建**：定向脚本只改域名相关字段，不重建标题、描述、内部链接计数或其它派生 SEO 数据。若需要修复这些派生数据、索引表结构与当前 Yoast 版本不一致，或想重新计算整站 SEO 索引，再使用 `wp yoast index --reindex`。全量重建会清空并重算 `wp_yoast_indexable` 与 `wp_yoast_indexable_hierarchy`，耗时随 indexable 数量与插件复杂度增长；`--interval=0` 只去掉批间 0.5 秒等待，不减少单行索引开销。WooCommerce 站可能有数万条记录，应低峰后台执行并避免多个大站并发。
- `wp yoast index` 默认只处理未索引对象，已存在的旧记录不会被刷新；只有带 `--reindex` 才会刷新已有索引。初次安装 Yoast 时对象也是按批建立索引，但通常在后台分批进行，因此感知上不像一次性同步重建；已有数万商品的站点首次建立索引本身也需要时间。
- 重建只影响可再生的 SEO 索引表，不修改文章、商品、订单或页面内容；执行前仍应备份 Yoast 相关表，避免中途失败或需要回滚。

常用流程：

```bash
# 1. 只读预览：自动从 permalink 主机检测旧域名，输出影响行数与主机分布
MYSQL_PWD='<mysql-password>' python3 /www/sh/repair_wp_yoast_migration.py \
  --site example.com --report /path/to/yoast_preview.tsv

# 图片字段单独包含旧域名、permalink 中检测不到时，用映射文件补充旧域名
# printf 'example.com old-images.example.com\n' > /path/to/domain-map.tsv

# 2. 备份 Yoast 表并定向更新 URL 与 permalink_hash（事务失败会回滚）
MYSQL_PWD='<mysql-password>' python3 /www/sh/repair_wp_yoast_migration.py \
  --site example.com --apply --backup-dir /www/backup/yoast_repair_<时间> \
  --report /path/to/yoast_result.tsv

# 3. 仅在需要重建派生 SEO 数据时执行全量 reindex（代价高）
sudo -u www php -d memory_limit=768M /usr/local/bin/wp \
  --path=/www/wwwroot/<user>/<domain>/wordpress \
  yoast index --reindex --skip-confirmation --interval=0
```

### 验收与回退

- 首页与商品页源码中的 `<link rel="canonical">`、`og:url`、`og:image`、JSON-LD `@id`/`url` 不再出现旧域名；`wp_yoast_indexable` 和 `wp_yoast_seo_links` 的旧域名命中数应为 0，且 `permalink_hash <> CONCAT(LENGTH(permalink), ':', MD5(permalink))` 的行数为 0。
- `sitemap_index.xml` 与对应子 Sitemap 的 `<loc>` 应使用最终域名；这通常无需重建 Yoast 索引，只需确认 `home`/`siteurl`、固定链接与缓存正确。
- 定向修复的备份文件是 `yoast_tables_before.sql.gz`；需要回退时将对应站点备份目录中的 SQL 导入该站点数据库恢复 Yoast 表，再刷新页面/对象缓存。全量重建的回退同样使用执行前备份的 Yoast 表 SQL。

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
- 自动从站点目录同级的旧域名目录推导旧域名，并把 `.test`/`.local`/`.localhost`/`.invalid`/`.example` 保留测试域名自动识别为旧域名（忽略 `www.w3.org` 等 XML 命名空间），也支持 `--domain-map` 文件按行指定 `<当前域名> <旧域名> [更多旧域名...]`。旧域名目录已删除、是历史真实域名或不是同级目录（多次改名、模板带入）时，自动推导只能得到当前域名和保留测试域名，需显式传 `--domain-map`；只读预览会列出 `other_hosts`/`needs_mapping`，以及生成 CSS 中的 `css_old_hosts`/`css_other_hosts`，不会静默替换第三方域名。
- 修改前备份相关 `wp_postmeta` 行（`postmeta_elementor_before.sql.gz`，使用 `REPLACE INTO` 安全恢复格式）和 Elementor CSS 目录（`elementor_css_before.tar.gz`）；涉及小工具选项时另行备份 `wp_options` 中的 `widget_block`、`widget_text`、`widget_custom_html`、`widget_media_image`、`widget_media_gallery` 行为 `options_widgets_before.sql.gz`。
- 替换 `_elementor_data` 中的旧域名变体（覆盖 URL 边界与紧随其后的 `<` 锚文本场景），同步修复上述小工具选项中残留的旧域名 URL；小工具选项是 PHP 序列化数据，使用 PHP `unserialize`/`serialize` 更新以保持字符串长度正确，不直接对序列化文本做 SQL `REPLACE`。随后删除 `_elementor_css`、`_elementor_element_cache`、`_elementor_page_assets` 元数据，清理 `uploads/elementor/css/*.css`。
- `--warm` 会向本机 nginx 发送一次首页请求以触发 CSS 重建，并检查首页 CSS 文件是否生成；`--report` 输出 TSV 报告便于分批对账，包含 `css_old_hosts`、`css_other_hosts` 与 `widget_old_options` 便于预览只残留在 CSS 或小工具中的旧域名。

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

### 媒体文件缺失只读审计

[audit_wp_missing_media.py](audit_wp_missing_media.py) 用于只读扫描 `/www/wwwroot/*/*/wordpress` 布局站点中引用缺失的上传媒体文件与附件文件，统一输出问题报告；脚本不修改数据库、文件或缓存。

- 扫描范围：已发布页面/文章/商品的 Elementor `_elementor_data`、非 Elementor 文章 `post_content`、特色图 `_thumbnail_id`、站点 `site_logo`/`custom_logo`/`site_icon`、`widget_*` 与 `theme_mods_*` 选项。默认跳过 `elementor_library` 模板库以减少导入演示模板的旧引用噪音，需要时加 `--include-templates`；加 `--include-unused-attachments` 可额外列出全部缺失文件的附件元数据。
- 统一报告列：`user`、`domain`、`issue_type`、`scope`、`location`、`post_id`、`post_type`、`post_status`、`post_title`、`attachment_id`、`attachment_file`、`reference_url`、`relative_path`、`candidate_files`、`candidate_attachment_ids`、`detail`。`candidate_files`/`candidate_attachment_ids` 给出同目录同主文件名（含去掉末尾 `-数字` 后缀）的候选文件与附件，可识别扩展名或文件名后缀不一致（如 `.webp` 缺失但同目录有 `.png`，`frlogo3-1.png` 缺失但存在 `frlogo3.png`）；站点加载失败会输出 `site_error` 行，便于和问题条目统一对账。
- 报告格式按 `--report` 后缀选择：`.tsv`（默认）、`.csv`、`.jsonl`。依赖 Python 3.10+ 与 WP-CLI（默认命令 `wp`），无需 Python 第三方库；默认并发 `--workers 4`、单站超时 `--timeout 120`。默认扫描完成即返回 0、仅站点失败返回 1；加 `--fail-on-issues` 时发现问题也返回 1。

常用流程：

```bash
# 单站只读审计并打印汇总
python3 /www/sh/audit_wp_missing_media.py --site example.com

# 全站统一报告（TSV；.csv 可按后缀切换，带 UTF-8 BOM）
python3 /www/sh/audit_wp_missing_media.py \
  --root /www/wwwroot --workers 4 --report /path/to/wp_missing_media.tsv

# 按用户目录或站点清单分批审计
python3 /www/sh/audit_wp_missing_media.py \
  --user <user> --report /path/to/wp_missing_media.csv
python3 /www/sh/audit_wp_missing_media.py \
  --site-file /path/to/sites.txt --workers 4 --report /path/to/wp_missing_media.tsv

# 需要检查模板库或全部未引用附件时
python3 /www/sh/audit_wp_missing_media.py \
  --include-templates --include-unused-attachments \
  --report /path/to/all_media.jsonl
```

报告中的 `candidate_files`/`candidate_attachment_ids` 只提供修复线索，不代表脚本已自动修改站点；修复前仍应核对 `relative_path`、候选文件权限和附件元数据。修改审计脚本后运行 `python -X utf8 -m unittest discover -s wp/woocommerce/woo_df/sh/tests -p "test_audit_wp_missing_media.py" -v`，覆盖站点发现、WP-CLI 调用与输出解析、报告格式、退出码和统一报告写入。

### 浏览器自动化验收

对启用 JS 挑战或 Cloudflare 的站点，`curl` 可能返回 302、403、444 或 520，不能作为页面正常的唯一依据。可使用 Playwright 等浏览器自动化工具加载 `https://www.<domain>/` 并检查：

- 等待挑战完成后，页面标题和正文是否加载；记录最终 URL 与文档响应状态。
- `wp-content/uploads/elementor/css/post-<ID>.css` 及首页引用资源是否返回 200，浏览器控制台是否有资源 404。
- `getComputedStyle(el).backgroundImage` 是否指向最终域名，图片是否存在破图。
- 对比修复前后截图与页面高度，检查 Header、首页主体、Footer 和商品栅格布局是否恢复。
- 修复脚本默认使用本机回环预热并检查 CSS 文件生成；公开访问验收仍建议用真实浏览器抽查，避免本机与 CDN/浏览器缓存差异。Playwright 在无桌面服务器上可复用单个无头 Chromium 实例、限制并发页面数并在结束前关闭浏览器；等待 JS 挑战通过、页面标题/正文非空后再检查 `uploads/elementor/css/post-*.css` 响应 200、计算背景图与 `img`/`source` 属性不含旧域名、无旧域名请求与破图。数据库复查无残留只代表元数据已清理，不能替代真实渲染抽查；对批量修复可按用户/模板类型/旧域名类型抽样，并同时抽查 Elementor CSS 与 WordPress 小工具区块（`widget_block`）的图片渲染。

修改修复脚本后运行 `python -X utf8 -m unittest discover -s wp/woocommerce/woo_df/sh/tests -p "test_repair_wp_elementor_migration.py" -v`，覆盖 SQL 变体与转义替换、锚文本 `<` 边界、保留测试域名自动识别、CSS 主机扫描、CSS 清理、PHP 序列化小工具选项更新、域名映射、站点发现和 `--apply` 选择保护。

## 迁移后验收清单

- 首页、商品列表、商品详情、购物车、结算、我的账户和后台登录均能打开。
- 页面样式、图片、字体和图标完整，浏览器无 404 或 JS 报错，PHP 错误日志无新增异常。
- 搜索、筛选、加购、优惠券、订单创建、支付回调、邮件通知和第三方 Webhook 正常。
- `home`、`siteurl`、固定链接、canonical、robots.txt、Sitemap 和结构化数据均指向最终域名。
- 缓存与 CDN 命中正常，JS 挑战或限流配置没有误伤真实用户；保留回滚记录与旧域名跳转计划。
