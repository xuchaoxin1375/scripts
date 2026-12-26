## 站点备份脚本说明

本目录用于站点迁移的备份导出、推送与拉取，以及按映射批量部署恢复站点，主要脚本为 [get_site_pkgs.sh](get_site_pkgs.sh) 与 [deploy_recovery_sites.sh](deploy_recovery_sites.sh)。迁移验收后批量清理旧目标站点、数据库与残留配置使用上一级目录的 [remove_wp_sites.py](../remove_wp_sites.py)，完整用法见 [remove_wp_sites.py 使用说明](../Readme@remove_wp_sites.md)。备份流程、强制覆盖事务、并发锁、状态标记、迁移部署封装与站点批量移除的设计见 [设计说明](DESIGN.backup_sites.md)。

### get_site_pkgs.sh

#### 功能

- 扫描 `$SRC_ROOT/<username>/<domain>/wordpress` 目录；未指定过滤条件或使用 `-U auto` 时，自动计算源目录下全部有效用户目录（`$SRC_ROOT` 下一级目录，且其 `MINDEPTH` 至 `MAXDEPTH` 深度内至少包含一个带 `wp-content` 目录的 `wordpress` 站点目录）并扫描其站点，无需手工维护用户白名单。
- 支持按用户、用户白名单、站点白名单或单个站点筛选待备份站点；手工白名单仍可用于只备份部分用户或排除非目标目录。
- 支持改名导出：单站点用 `--site <旧域名> --as <新域名>`，批量用可重复的 `--rename <旧域名>=<新域名>`；目录包与数据库包均改用新名称输出(如 `<新域名>.zst`、`<新域名>.sql.zst`)，数据库仍按源站点的 `wp-config.php` 与源域名候选探测导出，不改写 SQL 内容。
- 支持 `--list-valid-users` 只读预览自动计算出的有效用户目录列表（每行一个），便于核实后再执行备份；该模式不执行备份、不连接 MySQL 或 SSH，也不写入目标目录、标记目录或日志。
- 站点扫描（包括自动模式、手工用户白名单、站点白名单和单站点模式）均要求候选 `wordpress` 目录内存在 `wp-content` 目录，避免把仅同名但并非 WordPress 站点根目录的目录纳入备份。
- 备份站点文件时以 tar 打包 `wordpress` 目录并排除常见缓存、日志和临时备份目录，再用 zstd 压缩为 `$DEST_ROOT/<username>/deployed/<domain>.zst`。
- 备份数据库时先从站点 `wp-config.php` 静态解析 `DB_NAME` 作为首选数据库名(支持字面量，以及变量赋值为 `basename(dirname(__FILE__))` 或 `basename(__DIR__)` 后传入 `DB_NAME` 的写法；符号链接按解析后的真实目录名计算，不执行 PHP 代码)，再依次回退尝试 `<username>_<domain>`、`<domain>`、`www.<domain>` 并去重，其他无法静态解析的动态写法也回退到该候选顺序；成功导出后用 tar 包装 `.sql` 文件并 zstd 压缩为 `$DEST_ROOT/<username>/deployed/<domain>.sql.zst`。
- 支持 `dir`、`db`、`full` 三种模式；`dir` 模式不检查也不依赖 MySQL。
- 支持 `--dry-run` 预览模式，不创建目标目录和标记目录，不连接 MySQL 或 SSH，不执行实际备份。
- 支持 `--immediately` 即时传输模式：目录包或数据库包导出、校验并原子替换完成后，立即通过 rsync 传输到远程服务器并删除本机包，传输前自动创建远程目录；成功上传后写入状态标记，上传失败时保留本机新包以便重试；每个包上传结束后输出包大小、上传耗时与平均速度。
- 支持状态标记与 CSV 进度日志；标记文件仅在即时传输模式下生效，按用户名隔离存放，内容包含完成时间、用户、包路径和模式；CSV 日志记录时间、用户、域名、模式、状态、包路径，以及失败时的错误码和原因。
- 输出计划阶段统计、带任务前缀的阶段日志、逐站点累计进度与结束汇总：计划阶段给出待备份站点数及目录包/数据库包任务数；运行期间在 `-j > 1` 且待执行站点多于 1 个时，各站点日志带 `[#任务序号/任务总数 用户/域名]` 前缀，否则仅带 `[用户/域名]`；并输出打包、压缩、校验、数据库探测与导出、SQL 打包、上传等阶段的开始/完成行；重点行适量使用图标(📦站点开始、✅完成、❌错误、⚠️警告、📋汇总标题)，交互终端自动使用 ANSI 颜色，重定向/管道保持无颜色转义；每完成一个站点输出以 `>>>` 开头、`<<<` 结尾的 `[进度 ...]` 行，包含完成比例、成功/失败/跳过计数、已用时间、最近完成站点及失败错误码；即时传输时输出每包上传大小、上传耗时与平均速度；结束后汇总成功/失败/跳过数量、总耗时、平均速率与传输统计，并按错误码统计失败原因、列出失败站点及具体原因。
- 支持 `--force` 强制重新导出：新包在目标目录内生成并校验通过后原子替换旧包；失败保留旧包，不创建成功标记。
- 支持按用户+站点粒度的 `flock` 并发锁，避免普通备份与强制备份并发覆盖同一站点。
- 打包期间文件发生变更时，若 `tar` 仅返回非致命的变更告警(退出码 `1`)且归档可用，按成功继续并在进度与结束汇总中统计告警；数据库包会额外验证归档可读且包含 SQL 文件。
- 失败时不创建成功标记，内部临时目录在正常或可捕获异常退出时自动清理；备份暂存文件在校验替换前失败时会被清理。

#### 依赖

- 必选：`bash`(4.2 及以上，进度时间使用内建 `printf` 时间格式)、`tar`、`zstd`；实际执行并行备份时还需要 GNU `parallel`。
- 数据库模式(`db`/`full`)：`mysql`、`mysqldump`。
- 即时传输模式：`ssh`、`rsync`，并要求已配置 SSH 免密登录。
- 并发控制：`flock` 用于站点备份互斥、进度日志并发写入和运行进度累计；缺失时会给出警告，站点锁、日志加锁与进度计数准确性均不可保证。

#### 推荐执行流程

1. 首次全量或大范围覆盖前，先用 `--dry-run` 预览计划；预览日志已包含自动计算出的有效用户目录，只需用户名列表时可单独使用 `--list-valid-users`：

   ```bash
   bash /path/to/get_site_pkgs.sh -s /www/wwwroot -m db --force --dry-run
   ```

2. 确认站点数量和用户目录后执行实际备份，并指定 CSV 进度日志：

   ```bash
   bash /path/to/get_site_pkgs.sh -s /www/wwwroot -d /srv/uploads/uploader/files \
       -m db --force -j 4 --log /path/to/backup_progress.csv
   ```

3. 运行期间通过标准输出中以 `>>>` 和 `<<<` 包裹的 `[进度 ...]` 行查看已完成站点数、成功/失败/跳过计数和已用时间；结束后核对汇总中的执行结果、失败原因统计、总耗时和失败站点列表(包含错误码与原因)，必要时结合 `--log` CSV 进度日志按用户、域名、包路径、错误码和失败原因复查。

日常增量备份可跳过 `--dry-run` 直接执行实际命令。阶段耗时和各项检查的必要性分析见 [设计说明](DESIGN.backup_sites.md#执行开销与流程取舍)。

#### 全量重建并即时传输(磁盘空间紧张)

需要在其他服务器上完整重建备份，或本机磁盘空间不足以同时保留全部新包时，可组合 `-m full --force -I`，在单个包校验成功后立即上传并从本机删除，再继续下一个包：

```bash
STAMP=$(date +%Y%m%d_%H%M%S)

bash /path/to/get_site_pkgs.sh \
    -s /www/wwwroot \
    -d /srv/uploads/uploader/files \
    -m full --force -I -j 2 \
    --remote-host <backup_server_ip> --remote-user root --remote-port 22 \
    --remote-path /path/to/backup/<hostname> \
    --tag-dir /path/to/status_tags/<hostname> \
    --log "/srv/uploads/uploader/files/full_immediate_${STAMP}.csv" \
    > "/srv/uploads/uploader/files/full_immediate_${STAMP}.log" 2>&1 &
```

要点：

- `--remote-path` 是远程存储基础目录，远程包路径为 `<remote-path>/<username>/deployed/<domain>.zst` 和 `<domain>.sql.zst`，与 `backup_site_pkgs.sh` 的目录结构一致；多台源服务器应使用不同基础目录或 `<hostname>` 子目录。
- `--force` 会重新导出所有命中的目录包和数据库包，并在即时传输时通过 rsync `--ignore-times` 覆盖远程同名包；旧远端包若不在此次站点集合内不会被删除，需要清空历史时可指定新的空 `--remote-path` 或在执行前单独清理。
- 建议为新的备份目标或新一轮全量重建指定独立的 `--tag-dir`，避免复用旧目标的状态标记；即时传输成功后本机包会被删除，已完成的包以标记文件为准。
- 即时传输仍会在本机目标目录中完成暂存、`zstd -t` 校验与原子替换，之后才上传并删除；`-j` 决定同时占用的暂存空间峰值，磁盘紧张时使用 `-j 1` 或 `-j 2`，不要通过跳过 `zstd -t` 节省空间。
- 需要配置 SSH 免密登录；实际执行前脚本会先测试 SSH 和 MySQL 连接，`--dry-run` 不连接 SSH，建议先单独确认登录和远程目录可写。
- 中断或部分上传失败后，可保留同一 `--tag-dir` 并去掉 `--force` 重新执行：已写标记的包会跳过，未写标记的包会重新导出和上传。具体排查与续跑命令见[故障排查与失败续跑](#故障排查与失败续跑)。

#### 常用示例

```bash
# 仅列出自动计算出的有效用户目录，核实后再执行备份
bash /path/to/get_site_pkgs.sh -s /path/to/wwwroot --list-valid-users

# 全量迁移：自动计算全部有效用户目录并预览扫描结果（无需手工准备 valid_users.ini）
bash /path/to/get_site_pkgs.sh -s /www/wwwroot -d /srv/uploads/uploader/files -m full -j 4 --dry-run

# 显式使用自动用户目录模式
bash /path/to/get_site_pkgs.sh -U auto -m full -j 4

# 备份指定用户的站点(同时备份文件和数据库)
bash /path/to/get_site_pkgs.sh -u xcx -j 4

# 仅备份用户白名单内站点的数据库
bash /path/to/get_site_pkgs.sh -U valid_users.ini -m db -j 4 -M 2

# 备份指定单个站点
bash /path/to/get_site_pkgs.sh --site example.com

# 将单个站点导出为新名称(目录包与数据库包均改用新名称)
bash /path/to/get_site_pkgs.sh --site example.com --as example.org -m full

# 批量改名导出(可重复指定映射，仅处理映射中列出的源站点)
bash /path/to/get_site_pkgs.sh --rename example.com=example.org --rename example.net=example.edu -m full

# 指定 MySQL 连接参数并记录进度日志
bash /path/to/get_site_pkgs.sh -u xcx -m full \
    --mysql-host 127.0.0.1 --mysql-port 3306 --mysql-user backup --mysql-pass '<mysql-pass>' \
    --log /path/to/backup_progress.csv

# 即时传输到备份服务器(指定 SSH 端口和远程基础目录)
bash /path/to/get_site_pkgs.sh -u xcx -I \
    --remote-host 192.0.2.10 --remote-port 2222 \
    --remote-path /www/wwwroot/uploader/server1
```

#### 参数与默认值

完整参数说明可通过 `bash /path/to/get_site_pkgs.sh --help` 查看。

- `-s, --src <dir>`：源目录，默认 `/www/wwwroot`。
- `-d, --dest <dir>`：备份存储基础目录，默认 `/srv/uploads/uploader/files`。
- `-m, --mode <dir|db|full>`：备份模式，默认 `full`。
- `-u, --user <username>`：只备份指定用户的站点。
- `-U, --valid-users <file|auto>`：用户目录名白名单文件，每行一个，支持 `#` 或 `;` 注释；值为 `auto` 时自动计算 `$SRC_ROOT` 下全部有效用户目录；可与 `-u` 同时使用且 `-u` 优先。`auto` 为保留值，若白名单文件本身名为 `auto`，请写为 `./auto` 或绝对路径。
- `--list-valid-users`：只读预览自动计算出的全部有效用户目录，按名称排序后每行输出一个用户名并退出；可配合 `-s`、`-L`、`-M` 使用，不能与 `-u`、`-U`、`-W`、`--site`、`--rename` 同时使用；不执行备份、不连接 MySQL 或 SSH，不写入目标目录、标记目录或日志。
- `-W, --whitelist-site <file>`：站点域名白名单文件，每行一个域名，支持 `#` 或 `;` 注释；不能与 `-u`/`-U` 同时使用。
- `--site, --domain <domain>`：备份单个站点；不能与 `-u`/`-U`/`-W` 同时使用。
- `--as <new_domain>`：与 `--site`/`--domain` 配合，把指定站点导出为新名称；新名称不能与旧域名相同，只能包含字母、数字、点、连字符和下划线，且不能以点开头或包含 `..`。输出包名与内部 SQL 文件名改用新名称，数据库仍从源站点配置探测导出，SQL 内容不改写；不能与 `--rename` 同时使用。
- `--rename <old=new>`：可重复指定改名导出映射，仅扫描映射中列出的旧域名站点并将其导出为新名称，相当于带映射的站点白名单；不能与 `-u`、`-U`、`-W`、`--site`、`--as` 同时使用。映射中旧域名、新域名均不能重复，且新旧名称不能相同。
- `-L, --mindepth`、`-M, --maxdepth`：find 扫描深度(相对于单个用户目录)，默认 `2` 到 `3`；扫描全部用户时自动各加一层。
- `-j, --jobs <n>`：并行备份的站点数，默认 `4`，必须是正整数；仅多站点任务时生效。
- `--zstd-threads <n>`：每个 zstd 进程使用的线程数，默认 `1`。
- `-D, --dry-run`：仅预览将执行的扫描与任务计划。
- `--force`：强制重新导出备份包；新包成功生成并通过校验后原子替换旧包，失败保留旧包。即时传输时强制重新上传并先清除旧成功标记。
- `-I, --immediately`：启用即时传输模式；需要同时指定 `--remote-host`。每个成功上传的包会写入状态标记，并在上传成功后删除本机包；全量重建与覆盖场景应与 `--force` 组合使用。
- `--remote-user`：SSH 用户，默认 `root`。
- `--remote-host`：SSH 主机，即时传输模式必填。
- `--remote-port`：SSH 端口，默认 `22`，同时用于连通性检查、远程建目录和 rsync。
- `--remote-adminer`：远程目录中的管理员目录名，可选；未指定时默认路径为 `/www/wwwroot/<hostname>`。
- `--remote-path`：远程存储基础目录，设置后优先于自动拼接的默认路径。
- `--tag-dir`：标记文件目录，默认 `$DEST_ROOT/../bak_status_tags`。
- `-T, --enable-tag <true|false>`：是否启用即时传输状态标记，默认 `true`；普通非即时模式不会创建或使用标记。
- `--log <file>`：CSV 进度日志文件路径，默认不记录；文件不存在或为空时自动写入表头 `time,user,domain,mode,status,package,error_code,error_detail`，`error_detail` 含逗号或引号时按 CSV 规则加双引号转义。已有日志若使用旧表头 `time,user,domain,mode,status,package`，本次继续按原 6 列格式追加并输出提示，不写入失败原因列；需要失败原因列时请使用新文件路径。
- `--mysql-host`：MySQL 主机，默认 `localhost`。
- `--mysql-port`：MySQL 端口，默认 `3306`。
- `--mysql-user`：MySQL 用户，默认 `root`。
- `--mysql-pass`：MySQL 密码，默认无；通过 `MYSQL_PWD` 环境变量传递给客户端，不写入命令行参数或日志。
- `-E, --strict-mode`：调试用严格模式(`set -euo pipefail`)。

#### 行为约定

- **退出码**：`0` 表示全部完成或预览成功；`1` 表示依赖缺失、连接失败或备份失败；`2` 表示参数或配置错误。
- **部分恢复**：`full` 模式下目录包和数据库包分别判断是否已完成；只补齐缺失的那一个，不重复覆盖已完成的包，除非使用 `--force`。
- **普通模式**：以目标备份包是否存在判断是否已完成；目标包已存在且未指定 `--force` 时跳过。
- **改名导出**：启用 `--as` 或 `--rename` 时，站点扫描和数据库探测仍按源域名(及站点路径提取的用户名)进行，候选库依次为源站点 `wp-config.php` 的 `DB_NAME`、`<username>_<源域名>`、`<源域名>`、`www.<源域名>`；目标包路径、包内 SQL 文件名、并发锁文件名与状态标记名改用新域名，CSV 日志与失败列表的 `domain` 仍记录源域名，站点日志前缀和进度行以 `<用户>/<源域名>→<新域名>` 标识映射关系。SQL 内容保持原样，不替换其中的站点 URL；部署到新域名时由 `deploy_wp_full.sh` 的 `-N` 改写数据库 `home`/`siteurl`、`wp-config.php` 数据库配置与 `robots.txt` Sitemap，正文与其它旧域名残留按 [Readme@deploy_wp_full.md](../Readme@deploy_wp_full.md) 的 **域名更换部署与旧域名清理** 处理。改名为已存在的目标包且未指定 `--force` 时同样按已完成跳过。
- **强制覆盖模式**：`--force` 对 `-m` 指定的目录包和数据库包分别生效，只影响本次筛选命中的站点。新包先在目标目录的隐藏临时文件或临时目录中生成，经 `zstd -t` 校验并设置权限后再用 `mv -fT` 原子替换旧包；任何准备步骤失败都会清理临时产物并保留旧包。旧包被替换后不可恢复，需要版本保留时应依赖远端或独立备份。
- **即时传输模式**：启用标记时以标记文件判断是否已完成，标记路径为 `$STATUS_TAG_DIR/<username>/<pkg_name>`，文件记录时间、用户、包路径、模式；传输失败不会创建标记且保留本机包，下次运行会重新处理。禁用标记时，本机包已被删除视为传输完成，残留本机包会重试。
- **即时传输 + 强制模式**：开始前先清除目标旧成功标记；rsync 使用 `--ignore-times` 绕过大小/时间快速检查，确保重新上传；上传失败保留新本机包且不写新标记，后续普通运行会重试；上传成功后写入新标记。
- **并发锁**：实际备份站点时对 `$DEST_ROOT/.locks/<username>/<导出域名>.lock` 加 `flock` 锁，等待上限 60 秒；未改名时导出域名即源域名，改名导出时以新域名加锁，同时可防止不同源站点导出到同一目标名时互相覆盖。锁内重新判断完成状态并完成目录包与数据库包导出，避免并发普通/强制运行互相覆盖。
- **失败处理**：`tar` 返回 `1` 以外的非零状态、`tar` 变更告警后归档不可用、`zstd`、`zstd -t` 校验、`mysql`、`mysqldump`、原子替换、`rsync` 或标记创建失败都会记录失败并跳过成功标记；未找到可用数据库会按失败处理。`tar` 创建归档仅返回 `1`(文件在打包期间发生变更)且归档可用时不按失败处理，计入打包变更告警并继续。每个失败包都会记录稳定错误码与简短原因，并汇总到站点级失败列表和错误码统计，详见[失败错误码与报告](#失败错误码与报告)。
- **职责边界**：脚本只负责通用文件与数据库备份，不解析或修复 WordPress 插件（如 Elementor）的缓存元数据。使用 `-m db` 仅更新数据库包时不会刷新已有站点目录包；若期间修改了页面模板、插件或主题文件，迁移部署后应由 `deploy_wp_full.sh` 或 [repair_wp_elementor_migration.py](../repair_wp_elementor_migration.py) 清理并重建可再生成缓存，策略见 [WordPress 迁移注意事项与常见坑](../Readme@WordPress迁移注意事项与常见坑.md)。
- **权限**：站点备份包权限设置为 `644`，SQL 备份包权限设置为 `600`，权限在原子替换前设置。
- **临时文件**：站点 tar 临时文件位于目标目录，SQL 导出在目标目录内的临时子目录完成；任务列表、运行进度与失败站点列表等脚本内部临时文件位于本次运行的临时目录并在退出时清理，不写入固定路径 `/www/site_dirs_list.txt`。
- **进度输出与汇总**：计划阶段输出匹配站点数、计划跳过站点数、待执行站点数以及目录包/数据库包任务数；运行期间仅当 `-j > 1` 且待执行站点多于 1 个时，工作进程的站点日志带 `[#任务序号/任务总数 用户/域名]` 前缀(任务序号为 GNU parallel 的输入顺序号而不是并发槽位，例如 `[#3/12 alice/example.com]`，用于在并发输出中定位任务归属与当前阶段)，单进程或仅 1 个待执行站点时只带 `[用户名/域名]` 前缀；并按站点输出 `阶段[打包|压缩|校验|数据库探测|数据库导出|SQL打包|上传] 开始/完成` 行；每个站点完成后输出一条以 `>>>` 开头、`<<<` 结尾的 `[进度]` 行，例如 `>>> [进度 949/1452 | 65.3%] 成功 948 | 失败 1 | 跳过 0 | 已用 00:30:05 | 最近完成: user/domain.com(失败[DB_NOT_FOUND]，耗时 8秒) <<<`，显示已完成/计划数、百分比、成功/失败/跳过计数、已用时间、最近完成站点、单站点耗时、失败错误码及该站点的打包变更告警次数(有告警时)。即时传输成功上传一个包后输出 `阶段[上传] 完成: <包名>，大小 <大小>，耗时 <耗时>，平均速度 <速度>`，上传失败时输出错误码与本次上传耗时。结束后输出成功/失败/跳过数量、打包变更告警次数与涉及站点数、总耗时、平均速率、并行任务数上限、本次实际并发上限、传输统计、失败原因统计、失败站点列表(含错误码与原因)和已指定的 CSV 日志路径。部分站点失败时仍输出汇总并以 `1` 退出；缺少 `flock` 时并发更新可能导致进度与传输统计不准确。
- **图标与终端颜色**：重点行少量使用图标提示：`📦` 站点开始、`✅` 站点或包完成、`❌` 错误(以 `错误` 开头的日志)、`⚠️` 警告(以 `警告` 开头的日志)、`📋` 备份任务汇总标题；进度行保留 `>>> ... <<<` 原格式。标准输出为交互终端且未设置 `NO_COLOR`、`TERM` 不为 `dumb` 时自动启用 ANSI 颜色(错误加粗红、警告黄、完成绿、阶段开始/任务前缀/传输统计青、进度与汇总加粗青、跳过变暗)；主进程判定后通过 `LOG_COLOR` 传给并行工作进程，因此经 GNU parallel 缓冲的日志也能着色。重定向到文件或管道时不输出颜色转义，`NO_COLOR=1` 或 `TERM=dumb` 也可显式关闭颜色；CSV 进度日志始终不含 ANSI 转义或任务前缀。图标在所有模式下保留为可读 UTF-8 文本。
- **传输统计与并行口径**：仅即时传输模式在结束汇总中输出成功上传包数、总大小、上传失败次数，以及两项速度指标：各包上传耗时合计与**单流加权平均速度**(成功上传总字节除以各包上传耗时合计，反映共享带宽下单流平均速度)，和按并行执行耗时折算的**聚合吞吐**(成功上传总字节除以并行执行阶段墙钟耗时，包含导出、压缩和本地校验等非传输时间，仅作端到端参考)。`-j` 同时运行多个站点工作进程，每个进程在导出校验后独立执行 rsync 上传，因此最多有与工作进程数相同的上传流并发，共享同一 SSH 连接和链路带宽；各流平均速度不直接相加为链路带宽。上传失败不写入标记且保留本机包，失败次数单独统计，不计入成功传输字节与速度计算。
- **自动计算有效用户目录**：未指定 `-u`/`-U`/`-W`/`--site`/`--rename` 时，脚本按全部用户扫描深度自动扫描 `$SRC_ROOT`，从匹配的站点路径中提取一级目录名并去重排序，记录在日志中后继续备份；`-U auto` 显式触发同一逻辑。具体判定步骤为：先执行 `find "$SRC_ROOT" -mindepth $((MINDEPTH + 1)) -maxdepth $((MAXDEPTH + 1)) \( -type d -o -type l \) -name wordpress` 找到候选站点根目录，并逐个确认候选目录下存在 `wp-content` 目录（`$candidate/wp-content` 可为目录或指向目录的符号链接），再取每个有效路径相对 `$SRC_ROOT` 的第一段目录名作为用户名，最后按字节序去重排序；默认 `MINDEPTH=2`、`MAXDEPTH=3` 时对应 `$SRC_ROOT/<username>/<domain>/wordpress` 及再多一层子目录的 `wordpress` 目录。缺少 `wp-content` 的候选目录会跳过并在标准错误输出警告。自动列表仅包含至少存在一个有效 `wordpress` 站点的一级目录，不依据目录名格式猜测，也不读取 `[valid_users.ini](valid_users.ini)`。若需要排除某些目录或只迁移部分用户，仍可使用手工白名单。
- **有效用户列表预览**：`--list-valid-users` 复用上述自动计算逻辑，将用户名排序后每行输出一个到标准输出并退出；错误信息输出到标准错误。预览过程不创建目标目录、标记目录或日志文件，不连接 MySQL 或 SSH，便于重定向保存或人工核实后再执行备份。使用 `-D/--dry-run` 执行正常计划预览时，日志也会逐个列出自动计算出的有效用户目录。

#### 失败错误码与报告

失败输出分为三层：

- **过程日志**：失败时输出 `错误[错误码]: 具体信息` 或 `警告[错误码]: 具体信息`，便于按错误码检索原始日志。
- **进度行**：失败站点在最近完成项中显示 `失败[错误码]`；目录包和数据库包同时失败时错误码以逗号连接，例如 `失败[DIR_TAR_FAILED,DB_NOT_FOUND]`。
- **结束汇总**：先输出 `失败原因统计`，按错误码汇总涉及站点数；再输出失败站点列表，每行为 `- user/domain [错误码] 原因`，同一站点多个包的失败原因以分号分隔并标明 `目录包:` 或 `数据库包:`。同一站点目录包和数据库包同时失败时，会在两个错误码统计中各计 1 个站点。

| 错误码 | 含义 | 常见场景 |
| --- | --- | --- |
| `PATH_PARSE_FAILED` | 路径解析失败 | 站点路径无法提取用户名或域名 |
| `DEST_PREPARE_FAILED` | 目标目录准备失败 | 无法创建 `$DEST_ROOT/<user>/deployed` |
| `LOCK_FAILED` | 站点锁失败 | 锁目录/锁文件创建失败或等待站点锁超时 |
| `TAG_REMOVE_FAILED` | 清除旧状态标记失败 | `--force` 即时模式开始前清除旧标记失败 |
| `DIR_PREPARE_FAILED` | 目录包暂存准备失败 | 无法创建目标目录或临时 tar 文件 |
| `DIR_TAR_FAILED` | 目录打包失败 | `tar` 打包返回错误，或变更告警后归档为空 |
| `DIR_ZSTD_FAILED` | 目录包压缩失败 | `zstd` 压缩失败或未生成预期 `.zst` 文件 |
| `DIR_VERIFY_FAILED` | 目录包校验失败 | 归档为空或 `zstd -t` 校验失败 |
| `DIR_CHMOD_FAILED` | 目录包权限设置失败 | `chmod 644` 失败 |
| `DIR_REPLACE_FAILED` | 目录包替换失败 | 原子替换目标目录包失败 |
| `DIR_TRANSFER_FAILED` | 目录包上传失败 | 即时模式下远程建目录或 `rsync` 上传失败 |
| `DIR_TAG_FAILED` | 目录包状态标记写入失败 | 即时模式写入状态标记失败 |
| `DB_PREPARE_FAILED` | 数据库包暂存准备失败 | 无法创建目标目录或临时 SQL 目录 |
| `DB_NOT_FOUND` | 未找到可用数据库 | `wp-config.php` 解析出的 `DB_NAME` 与回退候选均返回 `Unknown database`，确认不存在对应数据库 |
| `DB_CONNECT_FAILED` | 数据库连接失败 | `mysql` 客户端无法连接或连接中断，如 socket 丢失、服务未运行、网络异常等 |
| `DB_ACCESS_DENIED` | 数据库访问被拒绝 | 探测候选库时账号、密码或权限不足 |
| `DB_PROBE_FAILED` | 数据库探测失败 | 候选库探测返回除 `Unknown database` 外的其他错误 |
| `DB_DUMP_FAILED` | 数据库导出失败 | 候选库存在但 `mysqldump` 返回非零，原因中包含退出码和首条错误信息 |
| `DB_EMPTY` | 数据库导出结果为空 | 候选库存在但 `mysqldump` 输出为空 |
| `DB_TAR_FAILED` | SQL 归档打包失败 | `tar` 包装 `.sql` 失败，或变更告警后归档不可读/缺少 SQL 文件 |
| `DB_RENAME_FAILED` | SQL 归档重命名失败 | `mv` 重命名 `.sql.tar` 失败 |
| `DB_ZSTD_FAILED` | 数据库包压缩失败 | `zstd` 压缩 SQL 文件失败或未生成预期文件 |
| `DB_VERIFY_FAILED` | 数据库包校验失败 | 归档为空或 `zstd -t` 校验失败 |
| `DB_CHMOD_FAILED` | 数据库包权限设置失败 | `chmod 600` 失败 |
| `DB_REPLACE_FAILED` | 数据库包替换失败 | 原子替换目标数据库包失败 |
| `DB_TRANSFER_FAILED` | 数据库包上传失败 | 即时模式下远程建目录或 `rsync` 上传失败 |
| `DB_TAG_FAILED` | 数据库包状态标记写入失败 | 即时模式写入状态标记失败 |

`DB_NOT_FOUND` 的失败原因会列出实际尝试的候选数据库名(优先为 `wp-config.php` 解析出的 `DB_NAME`，后接去重后的回退候选)；`DB_CONNECT_FAILED`、`DB_ACCESS_DENIED`、`DB_PROBE_FAILED` 会附上首次非空 `mysql` 错误输出；`DB_DUMP_FAILED` 会附上失败的数据库名、`mysqldump` 退出码和首条非空错误输出。目录包和数据库包分别记录自己的错误码，因此 `full` 模式下目录包成功、数据库包失败时站点仍计为失败，原因只显示数据库包错误；CSV 日志中目录包行仍为 `success`，数据库包行为 `failed` 并带错误码与原因。

数据库导出调用 `mysqldump --single-transaction --quick --skip-lock-tables --no-tablespaces`，以流式方式导出 InnoDB 一致性快照，避免对在线站点加表锁，并跳过与恢复无关且开销较高的 tablespace 元数据查询。`-j` 控制同时执行的站点任务数，导出脚本自身的 tar/zstd/mysqldump 客户端进程内存占用较小；数据库服务端内存参数、连接上限和内存预算见[MySQL 运维与故障排查](../Readme@MySQL运维与故障排查.md)。

#### 故障排查与失败续跑

数据库包失败时先根据错误码区分原因，再决定是否续跑：

| 错误码或现象 | 优先检查 | 处理与恢复 |
| --- | --- | --- |
| `DB_CONNECT_FAILED`，错误信息包含 `ERROR 2002 ... /tmp/mysql.sock` | `ls -la /tmp/mysql.sock`、`systemctl status mysqld`、`ss -lxp \| grep mysql`、`mysql -hlocalhost -P3306 -u root -e 'SELECT 1'` | 本地 socket 缺失或实例异常；按 [mysqld socket 丢失与重复启动防护](../Readme@MySQL运维与故障排查.md#mysqld-socket-丢失与重复启动防护) 处理，确认命令行和 PHP `mysqli` 连接均恢复后再续跑 |
| `DB_CONNECT_FAILED`，包含 `ERROR 2003`/`2005`/`2006`/`2013`/`2055` 等 | MySQL 服务是否运行、TCP 3306 是否可达、`--mysql-host`/`--mysql-port` 参数、防火墙与网络 | 修复服务或连接参数后重试；不要把连接故障当作数据库不存在 |
| `DB_ACCESS_DENIED` | `--mysql-user`/`--mysql-pass`、`.my.cnf`、账号授权 | 修正凭据或授权后重试 |
| `DB_PROBE_FAILED` | 错误详情中的首条 `mysql` 错误输出 | 按具体错误排查；若为权限或服务异常，修复后重试 |
| `DB_NOT_FOUND` | `wp-config.php` 解析出的 `DB_NAME` 与回退候选 `<username>_<domain>`、`<domain>`、`www.<domain>` 是否存在 | 确认站点确实没有对应数据库时可忽略；否则核对 `wp-config.php` 的数据库配置与命名。旧站点常见 `wordpress` 目录为指向真实站点目录的符号链接，`wp-config.php` 通过 `basename(dirname(__FILE__))` 以真实目录名作为 `DB_NAME`，可对照失败原因中列出的候选名与 `readlink -f <site>/wordpress` |
| `DB_DUMP_FAILED` | 错误详情中的数据库名、`mysqldump` 退出码和首条错误、磁盘剩余空间 | 处理导出错误后重试；旧包和已有成功标记不受影响 |

续跑原则：

- **即时传输模式**：保留原来的 `--tag-dir`、`--remote-host`、`--remote-path` 等参数，去掉 `--force` 重新执行；已写入标记的目录包和数据库包会自动跳过，失败或未写标记的包会重新导出并上传。需要只补齐数据库包时使用 `-m db`，不要使用 `--force`，否则会清除命中站点的旧标记并重新导出所有包。
- **非即时模式**：去掉 `--force` 重新执行，目标目录中已存在且完整的包会跳过，缺失或失败的包会重试。
- **日志**：续跑时指定新的 `--log` 文件便于与故障前日志对照；需要保留历史时不要覆盖旧 CSV 文件。
- **历史数据库命名不匹配失败**：若旧版本因未解析 `wp-config.php` 的 `DB_NAME` 而批量报 `DB_NOT_FOUND`，升级脚本后按上述续跑原则去掉 `--force` 执行即可补齐失败站点，已有目录包和数据库包标记保持不变。
- **完成核验**：续跑结束后核对汇总中的成功/失败数量和失败站点列表；即时传输模式可统计 `--tag-dir` 下的标记文件数量与预期包数是否一致，并对新生成的 `.zst` 包执行 `zstd -t` 校验。

例如，一次使用独立状态标记目录的全量即时备份在数据库阶段因连接故障中断后，可在确认 MySQL 恢复后按以下形式续跑数据库包（路径与主机参数替换为实际值）：

```bash
bash /path/to/get_site_pkgs.sh \
    -s /www/wwwroot -d /srv/uploads/uploader/files \
    -m db -I -j 2 \
    --remote-host <backup_server_ip> --remote-user root --remote-port 22 \
    --remote-path /path/to/backup/<hostname> \
    --tag-dir /path/to/status_tags/<hostname> \
    --log /path/to/db_resume_progress.csv
```

上述命令不包含 `--force`，会跳过已有成功标记，仅处理上次失败的数据库包。服务端连接失败时脚本会在启动检查或首个候选库探测阶段直接报 `DB_CONNECT_FAILED` 并停止后续候选探测。

### backup_site_pkgs.sh

将本机源目录中的压缩包同步到备份服务器，保留子目录结构；默认使用单个 rsync 进程串行传输，可通过 `-j` 按压缩包文件分片并行传输。

```bash
# 默认单进程串行
bash /path/to/backup_site_pkgs.sh -b root@192.0.2.10 -s /srv/uploads/uploader/files -d /www/wwwroot/xcx/default -p 22

# 大量小压缩包按 4 个 rsync 进程并行传输
bash /path/to/backup_site_pkgs.sh -b root@192.0.2.10 -s /srv/uploads/uploader/files -d /www/wwwroot/xcx/default -p 22 -j 4
```

- `-b, --backup-server <user@host>` 必填。
- `-j, --jobs <n>`：并行 rsync 进程数，默认 `1`，必须是正整数。`n > 1` 时按 `INCLUDE_PATTERNS` 匹配文件名并分片，为每个分片启动独立的 rsync/SSH 连接，保留子目录结构；适合大量小压缩包且单流受链路延迟限制的场景。文件少、单文件大或低延迟局域网通常无需并行，多连接也会增加远端写入竞争。并行模式不逐文件显示进度，按 worker 输出启动、文件数与完成/失败汇总；任一 worker 失败都会记录日志并返回非零退出码，临时分片文件随脚本退出清理。
- 并行模式仅支持按文件名匹配的 `INCLUDE_PATTERNS`(不含 `/` 或 `**`，默认扩展名模式均满足)；需要路径规则时保持 `-j 1`，沿用 rsync 原生过滤语义。
- 源目录必须存在；依赖 `rsync`、`ssh`，并行模式另需 `find`、`mktemp`。
- 使用 SSH BatchMode 和超时设置，rsync 使用默认大小与修改时间检查，不再使用 `--size-only`。
- 无效参数或缺少参数返回非零退出码。

### rsync_pull_pkgs.sh

在新服务器上拉取指定站点包，列表文件每行一个域名或 URL，支持空行、`#` 或 `;` 注释和重复项去重。

```bash
bash /path/to/rsync_pull_pkgs.sh \
    -f /path/to/pkg_list.txt -r 192.0.2.10 -u zlj -s s3 -a xcx -p 22 \
    --local-base /srv/uploads/uploader/recovery
```

- 必填参数为 `-f`、`-r`、`-u`、`-s`、`-a`，缺失时返回非零退出码。
- 支持 `-f <(echo example.com)` 进程替换写法。
- 域名规范化只去除协议、路径、查询参数、端口、`www.` 前缀和末尾点，保留非 `www` 子域名及多级后缀(如 `example.com.cn`)。
- 每个站点尝试拉取 `<domain>.zst` 与 `<domain>.sql.zst`，任一拉取失败会记录错误并在结束时返回非零退出码。
- 本地基础目录可通过 `--local-base` 指定，默认 `/srv/uploads/uploader/recovery`。

### pull_migrate_pkgs.sh

按域名清单从备份服务器递归扫描并拉取指定包，适用于 `~/migrate.txt` 这类跨多个 `server/user` 子目录的迁移场景。与 `rsync_pull_pkgs.sh` 不同，它不要求预先知道包所属分组，先一次扫描远端 `/www/wwwroot/xcx` 下全部 `.zst` 文件，再批量拉取。

清单文件同时充当**拉取白名单**：每行取第一列作为源域名，只有清单中列出的站点会被匹配和拉取；若每行带有第二列，拉取阶段不会读取它。因此可直接复用部署阶段的双列 `~/migrate.txt`（第一列是待拉取的源包域名，第二列是后续部署的目标新域名）。

```bash
# 先预览：扫描远端、匹配域名，输出重复与缺失报告（不传输）
bash /path/to/pull_migrate_pkgs.sh -r 192.0.2.10 -u root \
    -f ~/migrate.txt --dry-run \
    --manifest /tmp/pull_migrate_preview.tsv

# 实际拉取：默认 4 个并行 rsync，保留相对目录结构
bash /path/to/pull_migrate_pkgs.sh -r 192.0.2.10 -u root \
    -f ~/migrate.txt --jobs 4

# 拉取后追加 zstd 完整性校验
bash /path/to/pull_migrate_pkgs.sh -r 192.0.2.10 -u root \
    -f ~/migrate.txt --verify zstd
```

- 域名只取清单每行第一列作为源域名白名单，支持空行、`#`/`;` 注释、URL、端口、尾部点并转为小写；配合部署时可复用双列 `migrate.txt`，第二列留给部署脚本使用。
- 只匹配 `<domain>.zst` 与 `<domain>.sql.zst`；本地路径为 `/srv/uploads/uploader/recovery/<相对 /www/wwwroot/xcx 的路径>`。
- 同一域名同一类型出现多份时，默认 `--duplicates newest` 按 mtime 取最新；`--duplicates all` 保留全部。缺失包继续拉取已有包并返回非零退出码，清单状态标记 `missing`。
- 默认 `--jobs 4`（范围 1-16）按包大小均衡分片传输；默认流式输出每个 worker 的完整 rsync 日志，逐包显示传输时间、相对路径、字节数，行前缀 `[worker N/M]`；worker 启动/结束行包含编号、PID、分片包数与大小、耗时；主进程每 15 秒汇总完成进度。
- 下载后默认按远端索引校验大小；`--verify zstd` 会追加 `zstd -t`。失败或缺失可重跑，rsync 使用 `--partial` 续传；`--force` 强制重传。
- 输出 TSV 清单，字段为 `domain`、`kind`、`status`、`remote_path`、`size`、`mtime`、`local_path`、`note`；状态包括 `ok`、`duplicate_skipped`、`missing`、`size_mismatch`、`zstd_failed`、`missing_local`。
- 前置条件：已配置 SSH 免密登录且主机公钥在 known_hosts 中；远程为 GNU find；本机有 ssh、rsync、awk、sort、find。完整选项与退出码见 `--help`。

拉取后的目录布局、双列映射部署步骤与状态恢复见下文 [deploy_recovery_sites.sh](#deploy_recovery_sitessh) 与 [迁移指南](../Readme@服务器环境配置流程和迁移指南.md)。

### deploy_recovery_sites.sh

#### 适用布局与映射

[deploy_recovery_sites.sh](deploy_recovery_sites.sh) 按域名映射逐站调用 [deploy_wp_full.sh](../deploy_wp_full.sh)，适用于 `pull_migrate_pkgs.sh` 拉取后的恢复目录，无需合并或移动现有包。典型布局：

```text
/srv/uploads/uploader/recovery/s1/<username>/deployed/<source>.zst
/srv/uploads/uploader/recovery/s1/<username>/deployed/<source>.sql.zst
```

映射文件默认 `~/migrate.txt`，每行两列 `源域名 目标新域名`（空格或制表符分隔，空行与 `#`/`;` 开头的注释忽略），源域名与目标域名分别唯一且合法，例如：

```text
source.example.com target.example.org
shop.example.net shop.example.com
```

该映射文件同时充当**部署白名单与改名映射**：只有列出的源域名会进入部署计划；第一列 `<source>` 对应备份包 `<source>.zst` 与 `<source>.sql.zst`，第二列 `<target>` 是部署后的新站点域名。目标新域名可与源域名相同（表示原名部署），但不能与其他行的源域名冲突。通常与 `pull_migrate_pkgs.sh` 共用同一份 `~/migrate.txt`：拉取阶段只读取第一列作为源包白名单，部署阶段读取两列映射。

- 同一站的站点包 `<source>.zst` 与 SQL 包 `<source>.sql.zst` 必须位于同一 `<sN>/<user>/deployed/` 目录；同一域名同一类型存在多份包、缺包或同站两包跨层/跨用户时，计划生成失败并返回 `2`。
- `sN` 作为 `--pack-root` 传给部署脚本；`archived` 目录不属于有效 `*/deployed/*` 路径，归档包需先移到同站另一包所在的 `deployed` 层级。
- 每站调用一次部署脚本，同时处理站点包与 SQL 包（`-M single -u <user> -n <source> -N <target> --pack-root <pack-root>/<sN> --ssp '' --yes --disable-tag -K`，或加 `--remove-after-deploy` 替代 `-K`；指定数据库连接信息时追加 `--db-user`/`--db-host`/`--db-port`，密码经环境变量 `DB_PASSWORD` 传入）。默认保留原包；`--disable-tag` 关闭部署脚本自身的完成标记，避免与包装脚本持久状态冲突。部署脚本按目标新域名重写 `robots.txt` Sitemap、数据库 `home`/`siteurl` 与 `wp-config.php` 数据库配置，成功后包装脚本补充复制伪静态模板到 `/www/server/panel/vhost/rewrite/<target>.conf`。改名部署不清理数据库正文、旧域名 vhost/rewrite、反代路由与 Cloudflare DNS 等残留，清理清单见 [Readme@deploy_wp_full.md](../Readme@deploy_wp_full.md) 的 **域名更换部署与旧域名清理**。
- 本脚本不创建宝塔站点或 nginx vhost；如需外网访问，站点创建方案、方式对比与验收步骤见[设计说明中的宝塔站点批量创建设计](DESIGN.backup_sites.md#宝塔站点批量创建设计)。

#### 工作模式

| 模式 | 触发方式 | 写入与连接行为 | 前置条件与结果 |
| --- | --- | --- | --- |
| 默认部署 | 不指定模式 | 获取状态目录单写者锁，创建状态/日志/结果目录，按映射生成计划并调用部署脚本 | 依赖重建检查与目标目录写权限；有失败/中断时以 `1` 退出 |
| 预览 `--dry-run` | `-n` 或 `--dry-run` | 只写计划文件，不获取锁、不创建状态/日志/结果目录、不调用部署脚本 | 冲突（映射不一致或未标记的已有目标目录）时以 `1` 退出 |
| 对账 `--report` | `--report`，且必须指定已有 `--plan` | 只读检查计划、状态标记与持久结果，不修改任何状态或目标；结果 TSV 写 stdout，摘要写 stderr | 输入非法以 `2` 退出；完成对账以 `0` 退出，不因存在非成功站点而改为非零 |

#### 参数与默认值

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `--pack-root <dir>` | `/srv/uploads/uploader/recovery` | 迁移包根目录 |
| `-f, --mapping-file <file>` | `$HOME/migrate.txt` | 源域名到目标域名的映射文件 |
| `--deploy-script <file>` | 同目录上级的 `deploy_wp_full.sh` | 单站部署脚本路径 |
| `--plan <file>` | 默认部署为 `<pack-root>/deploy_plan_<时间戳>.tsv` | 计划 TSV；`--report` 必填，且读取已有文件 |
| `--status-dir <dir>` | `<pack-root>/deploy_status` | 状态标记与单写者锁目录 |
| `--log-dir <dir>` | `<pack-root>/deploy_logs_<时间戳>` | 每站完整日志与持久逐项结果目录 |
| `--results <file>` | `<pack-root>/deploy_results_<时间戳>.tsv` | 最终/增量结果 TSV |
| `-j, --jobs <n>` | `4`（范围 `1-16`） | 固定 worker 数 |
| `--only <domains>` | 空 | 仅处理逗号分隔的指定源域名；未命中计划时报错 |
| `--db-user <user>` | 未指定 | 传给 `deploy_wp_full.sh --db-user`；未指定时使用部署脚本的环境变量或默认值 |
| `--db-pass, --db-password <pass>` | 未指定 | 数据库密码；包装脚本导出为 `DB_PASSWORD` 传给部署脚本，不进入子进程参数、日志与续跑命令；未指定时继承已有环境变量，仍未提供时部署脚本沿用 `.my.cnf` 等免密配置并保留 `wp-config.php` 原有密码 |
| `--db-host <host>` | 未指定 | 传给 `deploy_wp_full.sh --db-host`；未指定时使用部署脚本的环境变量或默认值 |
| `--db-port <port>` | 未指定 | 数据库端口，范围 `1-65535`；传给 `deploy_wp_full.sh --db-port` |
| `--remove-after-deploy` | 关闭 | 部署成功后删除该站两个包；默认保留原包 |
| `--force` | 关闭 | 忽略有效完成标记、映射不一致与已有目标目录冲突，强制重新部署全部命中站点；会覆盖目标站点目录与数据库且旧内容不保留 |
| `-n, --dry-run` | 关闭 | 预览模式 |
| `--report` | 关闭 | 只读对账模式；与 `--dry-run` 互斥 |
| `--quiet` | 关闭 | 仅保留错误/警告与最终汇总；与 `--verbose` 互斥 |
| `--verbose` | 关闭 | 除标准事件日志外，将部署脚本原始输出逐行加 `[worker k/N][任务 i/N]` 前缀流式写到 stderr；单站日志仍完整保存 |
| `--progress-interval <sec>` | `30`（范围 `1-3600`） | 周期进度汇总间隔 |
| `--heartbeat-interval <sec>` | `30`（范围 `1-3600`） | 活动任务心跳间隔；超时长任务附最近一行单站日志 |
| `-h, --help` | — | 显示帮助 |

#### 状态、锁与结果

- 每个站点在 `--status-dir` 下维护原子写入的状态文件：`<source>.running`、`<source>.done`、`<source>.failed`、`<source>.interrupted`；兼容旧版只含 `target/user/layer/completed_at/log` 的 `<source>.done` 标记。多状态并存时取 `updated_epoch` 最新者，旧版标记按 `0` 处理。
- 状态标记记录 `target`、`user`、`layer` 等身份字段；跳过 `done` 前会校验与当前计划一致，字段不匹配列为 `mapping_mismatch` 冲突而非静默跳过。`run_id` 只作来源追溯，不作为跨运行跳过条件。
- 默认续跑跳过有效 `done`，自动重试 `failed`、`interrupted` 以及启动时发现的过期 `running`（过期 `running` 会先原子转为 `interrupted` 并告警）。无状态标记但目标目录已存在列为冲突并终止，需核对清理或显式 `--force`。
- 同一 `--status-dir` 通过 `.deploy.lock` 的 `flock` 保证单写者；第二个默认部署实例会快速失败，不会改写状态或创建日志目录。`--report` 与 `--dry-run` 不获取锁、不写状态。
- 每个任务按“写 `running` 状态 → 调用部署脚本 → 先原子写 `<log-dir>/results.d/<source>.tsv` → 再原子切换终态标记”的顺序提交；最终 `--results` 在每项完成/状态变化后原子刷新，并在结束时重建为完整快照。崩溃夹缝中的结果可由状态与 `--report` 核对。
- 收到 `INT`/`TERM` 时停止 worker 及其整棵子进程树，等待 `5s` 后升级强制终止，并将在途项记为 `interrupted`、写入 `interrupted` 结果行与最终汇总；退出码为 `130`/`143`。

#### 日志与进度

- 默认（标准）级别：启动计划（计划总数、待部署、跳过/重试/强制数、并发请求与上限、各路径）、固定 worker 启停、逐站开始/成功/失败（含 `[worker k/N]`、`[任务 i/N]`、耗时、日志路径与失败错误摘要）、周期进度（总进度、本次完成、成功/失败/中断/活动/跳过、最近窗口速率、样本足够时标注估算的 ETA）及结束汇总（成功/失败/中断/跳过、总耗时、实际峰值并发、平均耗时/速率、失败/冲突清单、续跑命令）。
- `--verbose` 额外显示子进程原始输出；`--quiet` 仅错误/警告与最终汇总。非 TTY 环境单行输出，不使用动态刷新或 ANSI 覆盖。
- 结果数据与进度分流：默认部署的进度/日志全部写 stderr；`--report` 的逐站状态 TSV 与 `--dry-run` 预览摘要写 stdout；机器可读结果持久化到 `--results` 与 `results.d/`。
- `--report` 状态包括 `success`、`failed`、`interrupted`、`running`、`not_started`、`conflict`、`mapping_mismatch`、`missing_result`、`result_mismatch`；会校验标记中的 `result` 文件是否存在以及结果行身份/状态是否与标记一致。`running` 仅在 `.deploy.lock` 被持有且持有者运行 ID 匹配时判定，否则按过期 `running` 报告为 `interrupted`。

#### 依赖与前置条件

- 运行环境：Linux，Bash 4 及以上；依赖 `awk`、`find`、`sort`、`date`、`mktemp`、`flock`、`sleep`、`stat`、`tail`、`head`、`sed`、`grep`、`tr`、`ps`、`mysql`、`zstd`、`tar`、`nginx` 等命令；单站部署脚本还需满足 `deploy_wp_full.sh` 的数据库与文件系统条件。
- 目录与权限：`--pack-root`、映射文件与部署脚本可读；`WWWROOT`（默认 `/www/wwwroot`）、伪静态目录（默认 `/www/server/panel/vhost/rewrite`）与模板（默认 `/www/sh/nginx_conf/RewriteRules.LF.conf`）存在且可写。
- 部署脚本不会创建宝塔站点或 nginx vhost；`--remove-after-deploy` 会删除原包，执行前应确认可追溯要求。

#### 输出与退出码

- 计划清单、结果清单、每站日志（`<log-dir>/<source>.log`）与逐项持久结果（`<log-dir>/results.d/<source>.tsv`）落盘保存；状态目录保留 `.done`/`.failed`/`.interrupted` 标记与 `.deploy.lock`。
- 退出码：`0` 全部成功或全部跳过；`1` 存在失败/中断、预检冲突或运行期错误；`2` 参数、映射、计划或输入校验错误；`130`/`143` 被 `INT`/`TERM` 中断。

#### 常用命令

```bash
# 预览计划与状态冲突，不写状态/日志/结果目录
bash /path/to/deploy_recovery_sites.sh --dry-run

# 默认部署：保留原包、4 个 worker、默认映射 ~/migrate.txt
bash /path/to/deploy_recovery_sites.sh --jobs 4

# 部署后删除成功站点压缩包
bash /path/to/deploy_recovery_sites.sh --jobs 4 --remove-after-deploy

# 仅部署指定源域名
bash /path/to/deploy_recovery_sites.sh --only source.example.com,shop.example.net

# 指定 MySQL 连接信息部署（密码也可通过环境变量 DB_PASSWORD 提供）
bash /path/to/deploy_recovery_sites.sh --jobs 4 \
  --db-host 127.0.0.1 --db-port 3306 --db-user root --db-pass '<mysql-password>'

# 只读对账（必须提供既有计划文件）
bash /path/to/deploy_recovery_sites.sh --report --plan /path/to/deploy_plan_20260101_120000.tsv

# 静默模式只保留错误与最终汇总；详细模式流式显示部署脚本输出
bash /path/to/deploy_recovery_sites.sh --quiet
bash /path/to/deploy_recovery_sites.sh --verbose --progress-interval 15 --heartbeat-interval 30

# 中断或失败后续跑：保持同一 --status-dir，不加 --force
bash /path/to/deploy_recovery_sites.sh --jobs 4 --status-dir /srv/uploads/uploader/recovery/deploy_status
```

#### 目标映射写错后的重部署与旧实例清理

迁移部署后才发现目标域名写错、修正 `~/migrate.txt` 后重跑时，脚本会以 `mapping_mismatch` 冲突退出：冲突行同时列出当前映射目标与状态标记中的旧 `marker_target`，默认不跳过也不覆盖。若确认旧目标是错误部署，且部署后没有产生需要保留的订单、内容或插件修改，可按以下顺序重部署到新目标并清理旧实例；若旧目标已经对外服务并产生新写入，不要用 `--force` 覆盖式重部署，应在旧实例上迁移域名并替换数据库 URL。

1. 只读核对当前映射与状态：

   ```bash
   bash /path/to/deploy_recovery_sites.sh -f ~/migrate.txt --dry-run
   bash /path/to/deploy_recovery_sites.sh --report --plan /path/to/deploy_plan_<时间戳>.tsv
   ```

   `--dry-run` 只写计划 TSV，不创建状态/日志目录，也不调用部署脚本；存在冲突时返回 `1`。

2. 备份旧目标数据库与站点层配置，确认可回溯后再继续：

   ```bash
   mkdir -p /path/to/backup
   mysqldump --single-transaction --routines --triggers --events \
     --default-character-set=utf8mb4 '<user>_<old-target>' \
     | zstd -q -o /path/to/backup/db_<user>_<old-target>.sql.zst
   cp -a /www/server/panel/vhost/nginx/<old-target>.conf /path/to/backup/
   cp -a /www/server/panel/vhost/rewrite/<old-target>.conf /path/to/backup/
   ```

3. 按当前映射强制重部署受影响站点。`--force` 重新解压源包、重建新目标数据库并覆盖新目标目录与状态标记；它不会删除旧目标实例，也不会迁移旧目标部署后产生的数据：

   ```bash
   bash /path/to/deploy_recovery_sites.sh -f ~/migrate.txt \
     --force --jobs 2 --only source.example.com,other-source.example.net
   ```

   记录本次输出中的 `deploy_plan_<时间戳>.tsv`；后续建站与对账使用同一份计划。

4. 用部署计划为新目标创建宝塔站点并验证新站：

   ```bash
   /usr/bin/btpython /path/to/create_baota_sites.py \
     --plan /path/to/deploy_plan_<时间戳>.tsv \
     --only new-target.example.org,other-target.example.org --php 85
   ```

   删除旧目标前确认新目标的站点目录、数据库 `<user>_<new-target>`、vhost/rewrite、`home`/`siteurl` 与实际访问正常；`create_baota_sites.py --report --plan /path/to/deploy_plan_<时间戳>.tsv` 应无冲突。新库如仍检出旧目标域名，先修复再清理旧实例。

5. 新目标验证通过后，再按清单删除旧目标站点。推荐使用 `remove_wp_sites.py`（通过 `/usr/bin/btpython` 批量清理面板记录并统一重载一次，按 `--jobs` 有界并行删除站点顶层目录与数据库 `<user>_<old-target>`，同时清理日志和状态标记残留，提供进度、持久状态与中断续跑，完整说明见 [remove_wp_sites.py 使用说明](../Readme@remove_wp_sites.md)）；先跑 `--dry-run` 核对清单只包含待删除的旧目标，正式清理后可用 `--report` 只读复核：

   ```bash
   printf '%s\n' old-target.example.org other-target.example.org > /path/to/old_sites.txt
   /usr/bin/btpython /path/to/remove_wp_sites.py -s /path/to/old_sites.txt --dry-run
   /usr/bin/btpython /path/to/remove_wp_sites.py -s /path/to/old_sites.txt
   /usr/bin/btpython /path/to/remove_wp_sites.py -s /path/to/old_sites.txt --report
   ```

   旧入口 `remove_wp_sites.sh` 保持原样可用；它逐站调用 `btcli site del`，仅适用于小批量或兼容旧流程，大批量迁移优先使用 `remove_wp_sites.py`。

6. 检查并清理旧目标残留：

   - 使用 `remove_wp_sites.py` 时，脚本会清理并在结束时校验 `.conf.bak`、`well-known/<old-target>.conf`、`/www/wwwlogs/<old-target>.log`、`.error.log` 与 `baota_site_create_status/<old-target>.done/.failed` 等残留；使用旧 `remove_wp_sites.sh` 或需要人工复核时，`btcli site del` 仍可能留下这些文件，先用下方检索核对实际路径再清理；使用自定义 `--state-dir` 时按实际状态目录处理：

     ```bash
     find /www/server/panel/vhost/nginx /www/server/panel/vhost/rewrite /www/wwwlogs \
       -maxdepth 2 -iname '*<old-target>*' -print
     mysql -NBe "SHOW DATABASES LIKE '%<old-target>%';"

     rm -fv /www/server/panel/vhost/nginx/<old-target>.conf.bak
     rm -fv /www/server/panel/vhost/nginx/well-known/<old-target>.conf
     rm -fv /www/wwwlogs/<old-target>.log /www/wwwlogs/<old-target>.error.log
     rm -fv /srv/uploads/uploader/recovery/baota_site_create_status/<old-target>.done
     nginx -t
     ```

   - 保留历史部署计划、日志与结果文件供追溯；确认无需回溯后再归档或删除。部署状态目录中以源域名命名的标记已被本次重部署更新为新目标，无需手工重建。
   - 脚本不修改外部 DNS、CDN、反向代理路由与 SSL 证书；按业务决定旧目标 DNS/跳转策略，并完成新目标的域名解析与 HTTPS 配置。

### create_baota_sites.py

[create_baota_sites.py](create_baota_sites.py) 用于把已部署的 `wordpress` 目录与数据库登记为宝塔面板站点并生成 nginx vhost。脚本通过本机面板自带 Python（`/usr/bin/btpython`）调用宝塔内部 `panelSite.AddSite`，不经过 HTTP API；仅适用于本机 Linux 宝塔环境。输入支持 `deploy_recovery_sites.sh` 生成的部署计划 TSV（`--plan`）或宝塔批量文本（`--batch-file`，每行 `域名|根目录|FTP|数据库|PHP版本`），两者互斥必选其一。默认迁移模式要求站点目录已有 `wp-config.php` 并恢复迁移 rewrite 模板；`--new-site` 为普通新建网站模式，不要求站点已部署，创建后写入 WordPress 伪静态并保留已有 `.user.ini` 条目。本地批量入口 `wp_site_stage.py bt-server` 默认用 `--new-site` 调用本脚本，流程见 [服务器端宝塔建站阶段（bt-server）设计](../../pys/wp_site_deploy/DESIGN.bt-server.md)；完整方案对比与迁移约束见[设计说明中的宝塔站点批量创建设计](DESIGN.backup_sites.md#宝塔站点批量创建设计)。

#### 输入与创建语义

- **计划模式（`--plan`）**：按部署计划逐行读取 `source_domain/target_domain/user/layer`，固定绑定主域 `<target>` 与附加域名 `www.<target>`，根目录为 `<wwwroot>/<user>/<target>/wordpress`，PHP 版本取 `--php`（默认 `85`）。
- **宝塔批量模式（`--batch-file`）**：按宝塔文本逐行读取五列并以 `|` 分隔、支持 UTF-8 BOM 与 CRLF；域名列为逗号分隔的多域名列表，首项为主域（决定站点名、vhost 与 rewrite 文件名），其余为附加域名，全部转为小写并校验合法、全文件唯一；不支持带端口域名（仅 80 端口）。根目录列需为绝对路径且包含已部署的 `wp-config.php`；填 `0` 或 `1` 时按宝塔语义解析为 `<wwwroot>/<主域>`，同样需通过根目录与 `wp-config.php` 预检。FTP 与数据库列仅接受 `0`，填 `1` 或其他值在写操作前报错退出。PHP 版本取每行第 5 列，必须为已安装且有 nginx 配置的两位版本号；`--batch-file` 不能与 `--php` 同时使用。
- **普通建站模式（`--new-site`）**：兼容上面两种输入格式；不要求站点目录存在或包含 `wp-config.php`，也不读取迁移 rewrite 模板。创建后写入与 API 阶段一致的内置 WordPress 伪静态（可用 `--rewrite-template` 指定自定义模板）；站点目录已有 `.user.ini` 时在创建前快照并在创建后保留原条目与不可变属性，空站保持宝塔默认；不修改已有 WordPress 文件、不创建 FTP/数据库、不修改 SSL/DNS。
- 计划模式与批量文件模式均不创建 FTP 或数据库（FTP=0、数据库=0）；批量模式没有源域名、部署用户与 `sN` 层信息，`--report` 与结果 TSV 的对应列留空，状态标记仍记录主域、根目录、PHP 与全部域名。批量文本可作为 `--dry-run` 输出的往返输入（只要根目录为显式绝对路径并使用已安装 PHP）。
- 默认迁移模式每站创建后立即恢复 `/www/server/panel/vhost/rewrite/<target>.conf`（宝塔建站会截断该文件），并把站点根目录 `.user.ini` 的 `open_basedir` 补齐为 `<root>/:/tmp/:/www`（保留不可变属性）；`--new-site` 模式按普通新建网站语义执行，不强制补齐 `/www`。已有 `wp-config.php` 与 WordPress 文件不被改写；不创建 SSL 证书、不修改 DNS。
- 批处理格式预览/输入行：

  ```text
  <target>,<alias>...|/www/wwwroot/<user>/<target>/wordpress|0|0|85
  ```

- 每站创建记录首先原子写入 `<log-dir>/results.d/<target>.tsv`，再写入 `<state-dir>/<target>.done` 或 `.failed`；最终 `<results>` 为输入顺序的 TSV 快照。
- 默认先预检全部选中站点，存在路径/域名/PHP/状态冲突时在任何写操作前中止；无冲突后逐站串行创建，全部结束后统一执行 `nginx -t`，仅在有新建或修复时执行 `nginx -s reload`。不自动删除站点、vhost、WordPress 目录或数据库。
- 续跑先对账面板记录、全部域名绑定、vhost（含根目录、域名及 `enable-php-<php>.conf`）、rewrite、状态标记与（默认迁移模式）`.user.ini`：完整站点跳过；已有面板站点且 vhost/路径匹配、仅 rewrite 或 `.user.ini` 不完整时补齐并记为 `repaired`；路径/域名/vhost/状态身份冲突则中止报告。`--new-site` 模式不要求 `wp-config.php` 或站点目录存在，伪静态文件存在且非空即通过，空文件记为待修复。

#### 工作模式

以下为通用工作模式；`--new-site` 同样支持默认创建、`--dry-run` 与 `--report` 三种模式，创建与对账按普通新建网站语义执行（不要求站点目录或 `wp-config.php` 已存在）。

| 模式 | 触发方式 | 写入行为 | 结果 |
| --- | --- | --- | --- |
| 默认创建 | 不指定模式 | 单写者锁、预检、逐站 `AddSite`、恢复 rewrite 与 `.user.ini`、写入日志/结果/状态 | stdout 为空；进度与汇总写 stderr；有失败/冲突或 nginx 失败时返回 `1` |
| 批处理预览 | `-n` / `--dry-run` | 只读预检，不写站点、状态或日志目录 | stdout 输出待创建站点的宝塔批量格式行，stderr 输出各动作计数；有冲突返回 `1` |
| 只读对账 | `--report` | 只读检查输入与面板站点/域名/vhost/rewrite/`.user.ini`/状态标记 | stdout 输出状态 TSV；stderr 输出统计；完成返回 `0` |

#### 参数与默认值

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `--plan <file>` | 必填其一 | `deploy_recovery_sites.sh` 生成的部署计划 TSV；与 `--batch-file` 互斥 |
| `--batch-file <file>` | 必填其一 | 宝塔批量文本，每行五列：域名、根目录、FTP、数据库、PHP版本（竖线分隔）；与 `--plan` 互斥 |
| `--php <version>` | `85` | 仅 `--plan` 模式的两位 PHP 版本号；要求 `/www/server/php/<ver>/bin/php` 与 `enable-php-<ver>.conf` 实际存在；与 `--batch-file` 互斥 |
| `--wwwroot <dir>` | `/www/wwwroot` | 站点文件根目录；计划模式为 `<wwwroot>/<user>/<target>/wordpress`，批量模式根目录 `0`/`1` 解析为 `<wwwroot>/<主域>` |
| `--state-dir <dir>` | `<输入文件目录>/baota_site_create_status` | 单写者锁、逐站状态标记目录 |
| `--log-dir <dir>` | `<输入文件目录>/baota_site_create_logs_<时间戳>` | 单站日志与 `results.d/` 持久结果目录 |
| `--results <file>` | `<log-dir>/results.tsv` | 最终/增量结果 TSV |
| `--only <domains>` | 空 | 只处理指定目标域名或计划模式源域名（逗号分隔），用于单站冒烟或定向补建 |
| `--new-site` | 关闭 | 普通新建网站模式：不要求站点目录或 `wp-config.php` 已存在，写入 WordPress 伪静态并保留已有 `.user.ini` 条目 |
| `-n, --dry-run` | 关闭 | 批处理预览模式；与 `--report` 互斥 |
| `--report` | 关闭 | 只读对账模式；与 `--dry-run` 互斥 |
| `--quiet` | 关闭 | 仅错误/警告与最终汇总；与 `--verbose` 互斥 |
| `--verbose` | 关闭 | 输出面板 `AddSite` 返回与命令细节 |
| `--progress-interval <sec>` | `30`（1–3600） | 周期进度汇总间隔 |
| `--heartbeat-interval <sec>` | `30`（1–3600） | 单站处理心跳间隔 |
| `--rewrite-template <file>` | 迁移模式默认 `/www/sh/nginx_conf/RewriteRules.LF.conf` | 伪静态模板；`--new-site` 未指定时使用内置 WordPress 规则 |
| `--open-basedir-extra <dir>` | `/www` | 仅默认迁移模式写入 `.user.ini` 的额外共享目录 |

#### 依赖、状态与退出码

- 前置条件：Linux 宝塔面板已安装 Web 服务器与所选 PHP 版本、`/usr/bin/btpython` 可用、以 `root` 运行；`nginx -t` 必须通过。默认迁移模式还要求输入文件与全部站点根目录/`wp-config.php` 已部署且 rewrite 模板存在；`--new-site` 不要求站点目录或 `wp-config.php` 已存在，内置 WordPress 规则无需 rewrite 模板。
- 安全边界：`--batch-file` 仅兼容宝塔五列格式，不是通用宝塔建站器：不支持 FTP/数据库=1、非 80 端口；PHP 版本必须已安装。默认迁移模式强制执行 WordPress `wp-config.php` 检查、rewrite 模板恢复与 `.user.ini` 补齐；`--new-site` 不要求 `wp-config.php`，仍写入 WordPress 伪静态、保留已有 `.user.ini` 条目，不自动删除站点或文件。`--php` 仅用于计划模式，批量文件显式传 `--php` 返回 `2`。
- 不创建 SSL 证书、不修改 DNS。站点数据库 `home`/`siteurl` 当前为 `https://www.<target>`，在配置 HTTPS 证书前浏览器经 HTTP 访问会被 WordPress 重定向到 HTTPS。
- `--report` 状态包括 `ok`、`missing`、`incomplete`、`conflict`；`--dry-run` 动作计数包括待创建/待修复/已完成跳过/冲突。
- 退出码：`0` 全部成功、跳过或修复；`1` 存在失败/冲突、预检失败或 `nginx -t`/重载失败；`2` 参数、输入格式/字段错误（含批量文件中的 FTP/数据库非 0、PHP 不可用、域名/根目录重复）或输入错误；`130`/`143` 被 `INT`/`TERM` 中断。

#### 常用命令

```bash
# 只读预览单站批处理格式
/usr/bin/btpython /path/to/create_baota_sites.py --plan /path/to/plan.tsv --only target.example.com --dry-run

# 单站冒烟创建
/usr/bin/btpython /path/to/create_baota_sites.py --plan /path/to/plan.tsv --only target.example.com --php 85

# 续跑全量（已完成站点自动跳过；失败站点重试）
/usr/bin/btpython /path/to/create_baota_sites.py --plan /path/to/plan.tsv --php 85

# 只读对账
/usr/bin/btpython /path/to/create_baota_sites.py --plan /path/to/plan.tsv --php 85 --report

# 宝塔批量文本预览、创建与只读对账（FTP/数据库列必须为 0）
/usr/bin/btpython /path/to/create_baota_sites.py --batch-file /path/to/sites.txt --dry-run
/usr/bin/btpython /path/to/create_baota_sites.py --batch-file /path/to/sites.txt
/usr/bin/btpython /path/to/create_baota_sites.py --batch-file /path/to/sites.txt --report

# 普通新建网站模式（不要求 wp-config.php 或站点目录已存在）：预览、创建与只读对账
/usr/bin/btpython /path/to/create_baota_sites.py --batch-file /path/to/sites.txt --new-site --dry-run
/usr/bin/btpython /path/to/create_baota_sites.py --batch-file /path/to/sites.txt --new-site
/usr/bin/btpython /path/to/create_baota_sites.py --batch-file /path/to/sites.txt --new-site --report
```

批量文本格式（两种模式均要求 FTP/数据库列为 `0`、80 端口、已安装 PHP）：

```text
<target>,<alias>...|/www/wwwroot/<user>/<target>/wordpress|0|0|85
```

#### 其他布局方式

如不希望按映射逐站调用，也可先把各 `sN` 下的包合并到 `<username>/`，再直接调用 `deploy_wp_full.sh --user-dir <username>`；合并前需做冲突预检，同文件系统内用 `mv` 完成，并注意合并后清理空的 `sN` 目录。保持 `<username>/deployed/` 时调用部署脚本需显式加 `--ssp ''`，否则默认的 `*/deployed/*` 会跳过这些包。修改 `deploy_wp_full.sh` 适配 `sN` 层会同时影响用户解析、包扫描、归档与状态标签，不作为推荐方案。
