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
- **不要只用简单文本替换**：WordPress 数据包含 PHP 序列化数组和 JSON 字符串，简单 SQL `REPLACE` 可能破坏长度字段或漏掉转义斜杠；优先使用 `wp search-replace` 处理常规表，针对 Elementor 使用 `wp elementor replace-urls`。
- **序列化与转义数据**：Elementor 的 `_elementor_data` 是 JSON，URL 常写成 `http:\/\/old.example.com\/...`；主题自定义器、小工具、菜单、表单动作和缓存 transient 也可能包含旧域名。
- **数据库兼容**：确认 MySQL 版本、字符集 `utf8mb4`、SQL mode、用户权限、表前缀与导入完整性；导入失败不要继续切换流量。
- **固定链接与重写**：执行 `wp rewrite flush` 或在后台保存固定链接；检查 nginx 伪静态模板是否与站点目录匹配。
- **残留旧域名**：Yoast 结构化数据、SEO indexable、表单提交记录、历史订单与邮件模板、过期 transient 可能仍引用旧域名；先备份，再限定范围清理或重建索引。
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
- Elementor 数据之外，Yoast 结构化数据、自定义 CSS、表单动作与邮件模板、第三方缓存 transient 也可能保留旧域名；通常不影响页面渲染，但做 SEO 验收时要抽查。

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

## 迁移后验收清单

- 首页、商品列表、商品详情、购物车、结算、我的账户和后台登录均能打开。
- 页面样式、图片、字体和图标完整，浏览器无 404 或 JS 报错，PHP 错误日志无新增异常。
- 搜索、筛选、加购、优惠券、订单创建、支付回调、邮件通知和第三方 Webhook 正常。
- `home`、`siteurl`、固定链接、canonical、robots.txt、Sitemap 和结构化数据均指向最终域名。
- 缓存与 CDN 命中正常，JS 挑战或限流配置没有误伤真实用户；保留回滚记录与旧域名跳转计划。
