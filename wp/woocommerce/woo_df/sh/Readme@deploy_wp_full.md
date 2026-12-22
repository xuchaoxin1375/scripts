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

## robots.txt 模板与 Sitemap 更新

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
- 本地 `Deploy-WpSitesLocal` 复制模板后会调用 `Update-WpSitesRobots`。该函数会移除已有的 `Sitemap:` 行，按当前域名重写三条 Sitemap：`Sitemap: https://www.<域名>/sitemap_index.xml`、`Sitemap: https://www.<域名>/sitemap_more.xml`、`Sitemap: https://www.<域名>/sitemap_new.xml`，保留其余规则，并以 UTF-8 无 BOM 与 LF 换行写入；重复执行结果一致。
- `Update-WpSitesRobots` 会把 `https://www.<域名>/...` 形式的域名规范化为裸域名，可处理协议、路径、`www.` 前缀与大小写；`robots.txt` 不存在时优先从仓库模板初始化，模板也不存在时生成仅含 Sitemap 行的文件。模板仍保持不含 `Sitemap`，作为唯一的标准规则来源。

### 服务端解压部署

- `deploy_wp_full.sh` 在 `process_site_root` 解压站点根目录并修改 `wp-config.php` 后调用 `update_robots_sitemap "$site_root" "$final_domain_name"`。
- 最终域名取 `UPDATE_DOMAIN_NAME`（`-N` 指定的新域名）或原 `domain_name`；函数移除现有 `Sitemap:` 行（大小写不敏感，兼容前导空白与 CRLF），按 `https://www.<最终域名>` 追加三条 Sitemap，保留其余自定义规则。重复执行结果一致，可用于域名更新部署。
- 若站点根目录缺少 `robots.txt`，先从 `$SH/robots.txt` 复制模板再写入 Sitemap；模板也不存在时创建仅含 Sitemap 行的文件并记录警告。
- 更新失败时只记录警告并继续站点部署；写入成功后由同一流程后续的 `chmod` 与 `chown` 统一设置权限和属主。
- `update_robots.sh` 是现有站点的批量同步工具，不会自动在解压部署中执行。它默认只预览，需要显式传入 `--apply` 才会写入；写入前备份原文件。支持两种 `--mode`：默认 `template` 用同目录 `robots.txt` 模板替换规则并按站点目录名重写三条 Sitemap（模板必须是纯 ASCII 英文且不包含 `Sitemap` 行）；`sitemap` 保留现有规则，仅移除旧 Sitemap 行并追加三条 Sitemap。两种模式都在 `--root` 下最多向下 `--depth` 层查找 `robots.txt`，不要求路径包含 `wordpress/` 目录。
- 批量同步常用参数：`--root` 指定扫描起点目录（默认 `/www/wwwroot`）；`--depth` 指定最大扫描深度（默认 `4`）；`--mode` 选择 `template` 或 `sitemap`；`--template` 指定其他模板（仅 `template` 模式）；`--backup-dir` 指定备份根目录（默认系统临时目录下 `robots_backup_<时间>`）；`--domain-map` 用每行 `<robots所在目录> <domain>` 覆盖按路径推导的域名。站点域名默认取 `robots.txt` 所在目录名，无效时回退取上一级目录名，仍无法推导时需使用 `--domain-map`。
- 修改模板或部署脚本后运行 `python -X utf8 -m unittest discover -s wp/woocommerce/woo_df/sh/tests -p "test_robots.py" -v`，验证模板纯 ASCII、不含 Sitemap，批量同步两种模式的 dry-run、备份、幂等、域名映射与深度范围，以及服务端 `update_robots_sitemap` 的旧 Sitemap 替换与缺文件兜底。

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
- 已有站点需要批量修复时使用 [repair_wp_elementor_migration.py](repair_wp_elementor_migration.py)：默认预览，`--apply` 需显式选择站点，修改前备份 Elementor 相关 postmeta 与 CSS，支持 `--warm` 预热和 TSV 报告；不要通过重跑本部署脚本修复在线站点。
- 故障现象、手工修复命令和验收步骤见 [Readme@服务器环境配置流程和迁移指南.md](Readme@服务器环境配置流程和迁移指南.md)，WordPress 迁移与 Elementor 问题汇总见 [Readme@WordPress迁移注意事项与常见坑.md](Readme@WordPress迁移注意事项与常见坑.md)。
