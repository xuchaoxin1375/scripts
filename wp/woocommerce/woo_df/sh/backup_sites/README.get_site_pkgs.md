## 站点备份脚本说明

本目录用于站点迁移的备份导出、推送与拉取，主要脚本为 [get_site_pkgs.sh](get_site_pkgs.sh)。备份流程、强制覆盖事务、并发锁与状态标记的完整设计见 [设计说明](DESIGN.backup_sites.md)。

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
- **改名导出**：启用 `--as` 或 `--rename` 时，站点扫描和数据库探测仍按源域名(及站点路径提取的用户名)进行，候选库依次为源站点 `wp-config.php` 的 `DB_NAME`、`<username>_<源域名>`、`<源域名>`、`www.<源域名>`；目标包路径、包内 SQL 文件名、并发锁文件名与状态标记名改用新域名，CSV 日志与失败列表的 `domain` 仍记录源域名，站点日志前缀和进度行以 `<用户>/<源域名>→<新域名>` 标识映射关系。SQL 内容保持原样，不替换其中的站点 URL，部署到新域名时由 `deploy_wp_full.sh` 的 `-N` 处理。改名为已存在的目标包且未指定 `--force` 时同样按已完成跳过。
- **强制覆盖模式**：`--force` 对 `-m` 指定的目录包和数据库包分别生效，只影响本次筛选命中的站点。新包先在目标目录的隐藏临时文件或临时目录中生成，经 `zstd -t` 校验并设置权限后再用 `mv -fT` 原子替换旧包；任何准备步骤失败都会清理临时产物并保留旧包。旧包被替换后不可恢复，需要版本保留时应依赖远端或独立备份。
- **即时传输模式**：启用标记时以标记文件判断是否已完成，标记路径为 `$STATUS_TAG_DIR/<username>/<pkg_name>`，文件记录时间、用户、包路径、模式；传输失败不会创建标记且保留本机包，下次运行会重新处理。禁用标记时，本机包已被删除视为传输完成，残留本机包会重试。
- **即时传输 + 强制模式**：开始前先清除目标旧成功标记；rsync 使用 `--ignore-times` 绕过大小/时间快速检查，确保重新上传；上传失败保留新本机包且不写新标记，后续普通运行会重试；上传成功后写入新标记。
- **并发锁**：实际备份站点时对 `$DEST_ROOT/.locks/<username>/<导出域名>.lock` 加 `flock` 锁，等待上限 60 秒；未改名时导出域名即源域名，改名导出时以新域名加锁，同时可防止不同源站点导出到同一目标名时互相覆盖。锁内重新判断完成状态并完成目录包与数据库包导出，避免并发普通/强制运行互相覆盖。
- **失败处理**：`tar` 返回 `1` 以外的非零状态、`tar` 变更告警后归档不可用、`zstd`、`zstd -t` 校验、`mysql`、`mysqldump`、原子替换、`rsync` 或标记创建失败都会记录失败并跳过成功标记；未找到可用数据库会按失败处理。`tar` 创建归档仅返回 `1`(文件在打包期间发生变更)且归档可用时不按失败处理，计入打包变更告警并继续。每个失败包都会记录稳定错误码与简短原因，并汇总到站点级失败列表和错误码统计，详见[失败错误码与报告](#失败错误码与报告)。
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

- 域名取清单每行第一列，支持空行、`#`/`;` 注释、URL、端口、尾部点并转为小写。
- 只匹配 `<domain>.zst` 与 `<domain>.sql.zst`；本地路径为 `/srv/uploads/uploader/recovery/<相对 /www/wwwroot/xcx 的路径>`。
- 同一域名同一类型出现多份时，默认 `--duplicates newest` 按 mtime 取最新；`--duplicates all` 保留全部。缺失包继续拉取已有包并返回非零退出码，清单状态标记 `missing`。
- 默认 `--jobs 4`（范围 1-16）按包大小均衡分片传输；默认流式输出每个 worker 的完整 rsync 日志，逐包显示传输时间、相对路径、字节数，行前缀 `[worker N/M]`；worker 启动/结束行包含编号、PID、分片包数与大小、耗时；主进程每 15 秒汇总完成进度。
- 下载后默认按远端索引校验大小；`--verify zstd` 会追加 `zstd -t`。失败或缺失可重跑，rsync 使用 `--partial` 续传；`--force` 强制重传。
- 输出 TSV 清单，字段为 `domain`、`kind`、`status`、`remote_path`、`size`、`mtime`、`local_path`、`note`；状态包括 `ok`、`duplicate_skipped`、`missing`、`size_mismatch`、`zstd_failed`、`missing_local`。
- 前置条件：已配置 SSH 免密登录且主机公钥在 known_hosts 中；远程为 GNU find；本机有 ssh、rsync、awk、sort、find。完整选项与退出码见 `--help`。

拉取后的目录布局与部署方案见[迁移包部署布局与方案](#迁移包部署布局与方案)。

### 迁移包部署布局与方案

`pull_migrate_pkgs.sh` 默认保留备份服务器的相对路径，拉取后的典型布局为：

```text
/srv/uploads/uploader/recovery/s1/<username>/deployed/<domain>.zst
/srv/uploads/uploader/recovery/s1/<username>/deployed/<domain>.sql.zst
/srv/uploads/uploader/recovery/s5/archived/<username>/deployed/<domain>.zst
```

`sN` 是备份服务器上的分组层，与部署目标无关；部分层下可能出现 `archived` 子目录。部署脚本 [deploy_wp_full.sh](../deploy_wp_full.sh) 以 `PACK_ROOT/<username>` 识别用户，因此不能直接把 `--pack-root` 指向 `recovery`：脚本会把 `s1`、`s2` 等当成用户目录，部署到 `/www/wwwroot/s1/...`，数据库名也会变成 `s1_<domain>`。下面按推荐顺序列出可行方案。

#### 方案一：按 sN 分层调用部署脚本（推荐，不移动数据）

建议新增一个薄封装脚本（例如 `deploy_recovery_layers.sh`），只负责枚举层、发现用户和拼接 `deploy_wp_full.sh` 参数，不复制或移动压缩包。职责如下：

- 枚举 `recovery/s[0-9]*`，按层顺序执行；`sN/archived` 作为额外的 `--pack-root` 单独执行，避免把 `archived` 当成用户。
- 每层只把包含 `.zst` 的用户目录传给 `--user-dir`；`--user-dir` 可重复。
- 固定传 `--ssp ''`。包位于 `<username>/deployed/` 下，部署脚本默认的 `*/deployed/*` 会跳过它们。
- 每层顺序执行，不并行层；部署脚本内部已通过 `--jobs` 并行。
- 每层写独立日志，结束时汇总各层退出码；默认继续后续层，最后有失败则非零退出。
- 支持 `--dry-run`、`--only s1,s3`、`--user-dir <username>` 等筛选入口。

普通层的调用形态：

```bash
bash /path/to/deploy_wp_full.sh \
    --pack-root /srv/uploads/uploader/recovery/s1 \
    --ssp '' --yes --jobs 5 \
    -K --enable-tag
```

`sN/archived` 层：

```bash
bash /path/to/deploy_wp_full.sh \
    --pack-root /srv/uploads/uploader/recovery/s5/archived \
    --ssp '' --yes --jobs 5 \
    -K --enable-tag
```

归档策略二选一，也可以组合：

- `-K/--keep-pack` + `--enable-tag`：保留压缩包；部署成功后写状态标记，重跑时跳过已标记站点。适合先验收、后清理。标记目录默认为 `/srv/uploads/uploader/status_tags`，需要重新部署某个站点时先删除对应标记。
- `--remove-after-deploy`：站点部署成功后删除该站的两个包，失败包保留可重试。适合直接迁移、节省空间；删除后如需保留副本，从备份服务器重新拉取。

`deploy_wp_full.sh --dry-run` 对每个任务返回非零，脚本整体会以 `1` 退出，这是模拟模式的预期行为；封装脚本应把它视为“dry-run 完成”，不要当成真实失败。

#### 方案二：合并到 `<username>/` 后单次部署（推荐，适合统一入口）

如果不想维护分层封装脚本，可以把同一用户的包合并到 `recovery/<username>/`，去掉 `sN` 和 `deployed` 两层：

```text
recovery/s1/<username>/deployed/<domain>.zst
recovery/s2/<username>/deployed/<domain>.zst
        ↓
recovery/<username>/<domain>.zst
```

合并后用一个 `--pack-root` 部署：

```bash
bash /path/to/deploy_wp_full.sh \
    --pack-root /srv/uploads/uploader/recovery \
    --user-dir <username> --yes --jobs 5
```

这个落点与部署脚本的原生流程一致：包在 `<username>/` 下，默认扫描可以找到；部署成功后脚本自动移动到 `<username>/deployed/`，下次默认扫描会跳过。合并时建议：

- 以 `deployed` 前一级目录名作为用户名，这样 `sN/<username>/deployed` 和 `sN/archived/<username>/deployed` 都能归并到同一用户。
- 合并前先做冲突预检；当前 `--duplicates newest` 选中的包按域名和类型唯一，正常不会重名，但仍应检查目标文件是否存在。
- 同文件系统内使用 `mv` 完成，不需要复制数据；合并后清理空的 `sN` 目录，保留拉取日志和清单。
- 合并只改变本地布局，不改变包内容；清单中的 `remote_path` 仍可用于追溯。
- 建议用独立脚本完成合并，至少支持 `--dry-run`、冲突预检、空目录清理和数量/字节核对。

#### 方案三：合并到 `<username>/deployed/`（兼容旧拉取习惯）

保留 `deployed` 层，布局为 `recovery/<username>/deployed/<domain>.zst`，与旧版 `rsync_pull_pkgs.sh` 的输出一致。部署命令需要显式包含 `deployed`：

```bash
bash /path/to/deploy_wp_full.sh \
    --pack-root /srv/uploads/uploader/recovery \
    --user-dir <username> --ssp '' --yes --jobs 5 \
    -K
```

因为包已经在 `<username>/deployed/` 下，默认的 `*/deployed/*` 会跳过，必须加 `--ssp ''`。部署脚本默认归档会把包 `mv` 到同一目录并报 same-file；非严格模式不会中断，但日志会出现错误。建议用 `-K` 保留原位，或 `--remove-after-deploy` 成功后删除。该方案可用，但命令和状态语义不如方案二直接。

#### 方案四：修改部署脚本适配 sN（不推荐）

让 `deploy_wp_full.sh` 识别 `sN` 和 `archived` 层，需要在任务收集、用户解析、`PACK_ROOT` 计算、数据库名和归档路径上同时改动，并回归既有的 `files/<username>` 流程。收益只是省掉一层封装或一次合并，风险和维护成本都高于方案一、方案二，因此不作为默认建议。

#### 选择建议

| 场景 | 建议 |
| --- | --- |
| 不想移动现有数据，按服务器层逐步部署 | 方案一：按 sN 分层调用 |
| 希望一个 `--pack-root` 处理全部用户，接受一次性本地移动 | 方案二：合并到 `<username>/` |
| 需要兼容旧 `rsync_pull_pkgs.sh` 的 `<username>/deployed/` 布局 | 方案三：合并到 `<username>/deployed/`，配 `--ssp ''` 和 `-K`/`--remove-after-deploy` |
| 想改部署脚本本身 | 方案四，不作为默认建议 |

无论选择哪种方案，正式部署前先用 `--dry-run` 核对用户和站点收集结果；`deploy_wp_full.sh` 的 dry-run 退出码 `1` 属于预期。
