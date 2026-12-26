## 备份脚本设计说明

本文补充 `backup_sites` 目录中站点备份导出、强制覆盖、即时传输、状态标记、并发控制与迁移部署封装的完整设计约束和实现机制。使用说明和参数列表见 [README.get_site_pkgs.md](README.get_site_pkgs.md)。

### 目标与范围

- 将 `$SRC_ROOT/<username>/<domain>/wordpress` 导出为站点文件包和数据库包，兼容现有迁移流程的包名与内部目录结构。
- 默认跳过已完成备份，支持按用户、用户白名单、站点白名单或单站点筛选；未指定过滤条件(或使用 `-U auto`)时，自动计算源目录下全部有效用户目录，便于全量迁移而无需手工维护白名单。
- 支持改名导出：`--site <旧域名> --as <新域名>` 或可重复的 `--rename <旧域名>=<新域名>`。源站点扫描、数据库候选探测与 CSV 记录的 `domain` 仍使用源域名；输出目录包、数据库包、包内 SQL 文件名、并发锁与状态标记使用新域名，SQL 内容不改写。
- 支持按白名单从备份服务器拉取迁移包：`pull_migrate_pkgs.sh` 只取清单第一列作为源域名白名单，在备份服务器 `/www/wwwroot/xcx` 下递归发现并拉取对应 `<domain>.zst` 与 `<domain>.sql.zst`，不要求预先知道包所属 `server/user` 子目录。
- 支持按双列白名单映射部署：`deploy_recovery_sites.sh` 读取每行 `源域名 目标新域名` 的 `~/migrate.txt`，只处理清单列出的源包，并将 `<源域名>` 的站点包与 SQL 包部署为 `<目标新域名>`；映射文件同时是部署白名单。
- `--force` 提供显式、可预测的覆盖入口：新备份成功并校验通过后才替换旧包，失败时保留旧包。
- 支持即时传输模式下“导出、传输、删除本机包、写状态标记”的完整状态机，保证失败可重试。
- 默认不提供历史版本保留；覆盖只在新包可用时发生，历史保留由远端备份或其他归档机制承担。

### 组件职责

| 文件 | 职责 | 执行位置 |
| --- | --- | --- |
| [get_site_pkgs.sh](get_site_pkgs.sh) | 扫描站点(含自动计算有效用户目录)、判断完成状态、导出目录包与数据库包、强制覆盖、即时传输、写进度日志与状态标记 | 源站点所在服务器 |
| [backup_site_pkgs.sh](backup_site_pkgs.sh) | 将已导出的压缩包同步到备份服务器，保留子目录结构 | 源站点所在服务器 |
| [rsync_pull_pkgs.sh](rsync_pull_pkgs.sh) | 按站点列表从备份服务器拉取指定包到本地恢复目录 | 新服务器 |
| [pull_migrate_pkgs.sh](pull_migrate_pkgs.sh) | 按域名清单递归扫描备份服务器并批量拉取指定包，支持去重、缺失报告、并行与进度/清单 | 新服务器 |
| [deploy_recovery_sites.sh](deploy_recovery_sites.sh) | 按源/目标域名映射生成计划、对账状态、固定 worker 池逐站调用部署脚本，持久化结果并支持中断恢复 | 新服务器 |
| [../remove_wp_sites.py](../remove_wp_sites.py) | 迁移验收后按清单批量移除旧目标站点顶层目录、精确数据库名、面板记录与残留配置，支持只读预检/对账、有界并行清理与中断续跑 | 旧站点所在服务器 |

### 核心设计原则

- **先暂存后替换**：目录包和数据库包都在目标目录所在文件系统内完成暂存、校验和权限设置，再用 `mv -fT` 原子替换最终路径。
- **失败保留旧包**：任何导出、校验或替换前步骤失败，只清理临时产物，不删除已有备份。
- **完成状态可区分**：普通模式看目标包，即时传输模式看状态标记或本机包残留状态；强制模式先使旧标记失效。
- **并发互斥**：同一用户的同一域名在同一时刻只允许一个备份进程执行，锁内重新判断完成状态。
- **数据库名优先取站点配置**：备份前从 `wp-config.php` 静态解析 `DB_NAME`，不执行 PHP 代码；兼容字面量以及 `basename(dirname(__FILE__))`/`basename(__DIR__)` 变量赋值，符号链接按解析后的真实目录名计算；解析失败时回退原有候选名。
- **改名映射与导出名分离**：命令行解析后把 `--site ... --as ...` 或 `--rename old=new` 写入本次运行临时目录的映射文件并导出路径，计划阶段与并行工作进程用同一函数按源域名解析导出名；`--rename` 同时充当站点白名单，映射文件不落盘到持久目录。
- **凭据不落地**：MySQL 密码通过 `MYSQL_PWD` 传给客户端，不进入命令行参数、日志或终端输出。

### 导出主流程

```mermaid
flowchart TD
    A["解析参数并校验配置<br>过滤条件、模式、端口、深度"] --> B["扫描站点列表并去重<br>按用户/站点白名单或自动计算有效用户目录"]
    B --> C["生成备份计划<br>分别判断 dir/db 是否需备份<br>--force 忽略完成状态"]
    C --> D{"存在待备份站点?"}
    D -- "否" --> E["输出统计并正常结束"]
    D -- "是" --> F["检查依赖与连接<br>按需检查 MySQL/SSH"]
    F --> G["GNU parallel 并行执行"]
    G --> H["站点级 flock 锁<br>锁内重新判断完成状态"]
    H --> I["按需执行目录包/数据库包导出<br>暂存、校验、原子替换"]
    I --> J{"即时传输模式?"}
    J -- "否" --> K["写进度日志并结束"]
    J -- "是" --> L["rsync 上传并删除本机包<br>强制模式使用 --ignore-times"]
    L --> M["上传成功后更新状态标记"]
    M --> K
```

备份计划阶段只做筛选、统计和任务编排，不创建目标目录。`--dry-run` 只输出计划和任务列表，不创建目标目录、标记目录或临时任务以外的持久文件，不连接 MySQL 或 SSH。

有效用户目录定义为 `$SRC_ROOT` 的一级目录，且在该目录下存在至少一个满足 `MINDEPTH` 至 `MAXDEPTH` 深度且包含 `wp-content` 目录的 `wordpress` 站点目录。未指定 `-u`/`-U`/`-W`/`--site` 时，扫描阶段按全部用户深度扫描源目录，从匹配的站点路径中提取一级目录名、去重排序并记录到日志，随后生成备份计划；`-U auto` 显式触发同一流程。具体计算过程为：使用 `find "$SRC_ROOT" -mindepth $((MINDEPTH + 1)) -maxdepth $((MAXDEPTH + 1)) \( -type d -o -type l \) -name wordpress` 收集候选站点根目录路径，逐个检查 `$candidate/wp-content` 是否为目录（跟随符号链接），跳过缺少 `wp-content` 的候选目录并向标准错误输出警告，再按相对 `$SRC_ROOT` 的第一段目录名提取用户名并用 `LC_ALL=C sort -u` 去重排序。目录名格式不参与合法性判断，只依据目录结构与典型 `wp-content` 子目录；需要排除非目标目录或只迁移部分用户时使用手工白名单。站点白名单与单站点扫描使用同一 `is_wordpress_root` 判断，避免把同名空目录或非 WordPress 目录纳入备份。

`--list-valid-users` 是同一计算逻辑的只读预览入口：仅将有效用户目录名按每行一个输出到标准输出后退出，不创建目标目录、标记目录或日志文件，不连接 MySQL 或 SSH；不能与 `-u`/`-U`/`-W`/`--site` 组合，可配合 `-s`、`-L`、`-M` 调整扫描源目录和深度；缺少 `wp-content` 等警告输出到标准错误，不污染标准输出的用户名列表。正常备份或 `--dry-run` 计划预览时，日志会逐个列出自动计算出的有效用户目录，供执行前核对。

### 强制覆盖事务

`--force` 只影响本次筛选命中的站点和 `-m` 指定的备份类型。目录包和数据库包分别在各自事务中完成替换；两者任一失败都会返回非零退出码，但已成功替换的另一个包保持新版本。

```mermaid
flowchart TD
    A["开始导出: 普通模式或 --force"] --> B{"即时模式且启用标记<br>处于强制模式?"}
    B -- "是" --> C["锁内清除对应旧标记"]
    B -- "否" --> D["进入目标目录暂存"]
    C --> D
    D --> E{"备份类型?"}
    E -- "目录包" --> F["目标目录创建隐藏 tar 临时文件<br>tar 打包 wordpress"]
    E -- "数据库包" --> G["目标目录创建隐藏临时子目录<br>解析 wp-config.php DB_NAME 与回退候选<br>并 mysqldump"]
    F --> H["zstd 压缩到临时 .zst 文件"]
    G --> I["tar 包装 .sql 并 zstd 压缩到临时文件"]
    H --> J["zstd -t 完整性校验<br>设置 644 权限"]
    I --> K["zstd -t 完整性校验<br>设置 600 权限"]
    J --> L["mv -fT 原子替换目标包"]
    K --> M["mv -fT 原子替换目标包"]
    L --> N{"即时传输模式?"}
    M --> N
    N -- "否" --> O["记录成功进度"]
    N -- "是" --> P["rsync 上传<br>--force 时附加 --ignore-times"]
    P --> Q{"上传成功?"}
    Q -- "否" --> R["保留本机新包<br>不写标记，记录失败"]
    Q -- "是" --> S["原子写入状态标记<br>更新时间/用户/包/模式"]
    S --> O
```

#### 暂存与替换规则

- **目录包**：临时 tar 文件和临时 `.zst` 文件都位于目标目录内，文件名为隐藏的 `.${export_domain}.tar.XXXXXX` 形式(未改名时即源域名)；校验与权限设置完成后用 `mv -fT` 替换 `$DEST_ROOT/<username>/deployed/<export_domain>.zst`。
- **数据库包**：在目标目录内创建隐藏临时子目录 `.${export_domain}.sql.XXXXXX`，在其中完成 `<export_domain>.sql` 导出、tar 包装和 zstd 压缩；数据库候选仍按源站点 `wp-config.php` 与源域名构造，SQL 内容不改写；校验与权限设置完成后原子替换 `<export_domain>.sql.zst`，最后删除临时子目录。
- **打包变更告警**：`tar` 创建归档返回 `1` 时，GNU tar 表示归档期间有文件发生变化，属于非致命告警。目录包在归档非空时记录告警并继续压缩、校验与替换；数据库包额外执行 `tar -tf <archive> <sql-name>` 确认归档可读且包含 SQL 文件后继续。`tar` 返回 `1` 以外的非零状态，或告警后归档为空、不可用、缺少 SQL 文件时仍按失败处理；告警次数与涉及站点计入结束汇总。
- **目标异常处理**：如果最终路径已被目录占用，`atomic_replace_file` 直接报错，不会把文件移动到目录内部。
- **校验范围**：`zstd -t` 校验压缩流完整性和校验和；tar 与 mysqldump 的退出码在压缩前检查。若需要更极端的位级校验，可在此基础上增加完整解包测试。
- **失败清理**：tar、zstd、校验、chmod 或替换失败时删除本次临时文件/临时目录，旧目标包保持不变；只有替换成功后才会记录成功。每个失败路径都会设置错误码与原因，主要失败日志带 `错误[错误码]` 或 `警告[错误码]` 前缀。
- **权限**：权限在替换前设置到临时文件，避免替换后出现权限窗口；SQL 备份为 `600`，站点文件包为 `644`。

### 即时传输与状态标记

状态标记只在 `-I/--immediately` 且 `-T true`(默认)时启用，路径为 `$STATUS_TAG_DIR/<username>/<pkg_name>`。标记内容是键值文本，包含完成时间、用户、包路径和备份模式，写入时先写临时标记再原子替换。

```mermaid
stateDiagram-v2
    state "待完成" as Pending
    state "已完成" as Complete
    [*] --> Pending
    Pending --> Complete: 导出校验并上传成功，写入标记
    Pending --> Pending: 导出或上传失败，不写标记并保留本机包
    Complete --> Pending: 强制模式开始前清除旧标记
    Pending --> Complete: 重试成功
```

| 场景 | 完成判断 | 完成状态位置 | `--force` 行为 | 失败后的状态 |
| --- | --- | --- | --- | --- |
| 普通非即时模式 | 目标包存在 | 目标目录包文件 | 重新暂存并原子替换目标包 | 旧包保留，不写成功日志 |
| 即时模式且启用标记 | 标记文件存在 | `$STATUS_TAG_DIR/<user>/<pkg>` | 先清除旧标记，再导出、上传、写新标记 | 清除旧标记，保留本机新包，下次普通运行会重试 |
| 即时模式且禁用标记 | 本机包不存在视为已完成 | 本机目标目录 | 重新导出并上传 | 残留本机包表示未完成，下次普通运行会重试 |
| 目标最终路径被目录占用 | 不视为可替换包 | 目标目录路径 | 替换阶段报错并清理临时文件 | 原目录保持不变 |

即时传输的 rsync 行为：

- 非强制模式使用默认大小与修改时间快速检查。
- 强制模式附加 `--ignore-times`，确保远端内容被重新传输，避免同大小、同时间粒度下跳过覆盖。
- rsync 默认通过远端临时文件完成写入后重命名目标文件；上传成功后脚本删除本机包并更新标记。
- 上传失败时不删除本机新包，避免丢失刚导出的备份；也不写新标记，使后续普通运行能够触发重试。
- 上传速度观测：每个包在 rsync 前通过 `stat` 读取字节数，并在 rsync 前后取毫秒时间戳(优先 Bash 5 内建 `EPOCHREALTIME`，回退到 `date`，再回退到秒级)计算本包平均速度；成功完成后输出包名、大小、上传耗时与平均速度，失败时输出本次耗时。rsync 保持 `-aq` 静默，不启用 `--info=progress2` 实时进度，避免与 GNU parallel `--line-buffer` 及多流并行输出冲突，具体取舍见[已实施优化与后续项](#已实施优化与后续项)。

即时传输与磁盘空间、全量重建的约束：

- 每个工作进程仍需在本机目标目录内完成暂存、tar 包装、zstd 压缩、`zstd -t` 校验和原子替换，上传成功后才删除本机包；并发数 `-j` 决定同时占用的暂存空间峰值，磁盘紧张时应降低 `-j`，而不是跳过校验。
- `-I --force` 会对每个包重新导出并上传；强制模式下 rsync 附加 `--ignore-times` 覆盖远端同名包，rsync 默认通过远端临时文件加重命名完成写入，不会在传输中断时直接破坏远端旧包。
- 即时传输只覆盖本次站点集合中的同名包，不删除远端其他旧包。为新备份目标或新一轮全量重建指定独立的 `--remote-path` 与 `--tag-dir`，避免旧标记导致跳过，或在需要清理历史包时先单独处理远端目录。

### 并发控制

- 实际执行站点备份前，通过 `flock -w 60` 对 `$DEST_ROOT/.locks/<username>/<export_domain>.lock` 加锁；改名导出时以新域名加锁，使不同源站点导出到同一目标名也互斥。
- 锁覆盖“完成状态判断、旧标记清理、目录包导出、数据库包导出、即时上传、标记更新”整个站点流程。
- 计划阶段在锁外完成统计，工作进程在锁内重新判断完成状态；如果其他进程已完成备份，本进程记录跳过并正常退出。
- 系统缺少 `flock` 时给出警告，站点互斥和日志并发写入失去加锁保护；目标环境默认应安装 `flock`。

### 资源与内存边界

- `-j` 控制同时执行的站点任务数；每个任务同一时刻最多运行一个 tar/zstd 或一个 `mysqldump` 客户端，三者均为流式或块处理，客户端内存占用很小，默认并发已设上限。
- 大数据量备份的主要内存风险通常在 MySQL 服务端而非导出脚本：`tmp_table_size`、`max_heap_table_size`、`max_connections` 与每连接缓冲区(`join/sort/read_buffer_size` 等)相乘可能远超物理内存，长时间运行的实例还可能积累内存碎片或异常增长。导出期间仍应监控 MySQL RSS 并保持服务端参数处于合理范围，避免把导出脚本的并发上限当作服务端内存保护。
- 数据库服务端配置与内存预算的完整基线、OOM 事件排查步骤和 socket 故障处置见[MySQL 运维与故障排查](../Readme@MySQL运维与故障排查.md)。

#### 2026-12-17 全量备份故障复盘

- **OOM 终止**：2026-12-17 19:18:41，`nginx` 申请内存触发内核 OOM killer，终止自 2026-05-28 运行的 `mysqld`（PID 1142834）；内核日志记录 `anon-rss:489523128kB`。同一时刻备份相关进程 `mysqldump` 约 3 MB、`zstd` 约 5 MB、`parallel` 约 13 MB，内存膨胀位于 MySQL 服务端，不是导出脚本并发导致的客户端内存问题。旧实例配置存在明显放大项：`tmp_table_size`、`max_heap_table_size` 各为 `8G`，`max_connections` 为 `4000`，`join_buffer_size`、`sort_buffer_size`、`read_buffer_size`、`read_rnd_buffer_size` 各为 `8M`，`thread_cache_size` 为 `2048`。由于缺少事发前实例内存快照，无法把 489 GiB 占用唯一归因于某一项参数或 MySQL 5.7 长期运行积累。
- **socket 丢失**：`mysqld` 被 OOM 终止后，`mysqld_safe` 于 19:19:31 拉起新实例，19:20:35 就绪；主机名变化后旧实例使用旧主机名 pid 文件，init 启动脚本按当前主机名查找 pid 文件失败，于 19:21:11 误判实例未运行并启动第二个 `mysqld`。第二个实例在启动过程中删除 `/tmp/mysql.sock`，随后因无法锁定 `/www/server/data/ibdata1` 重试约两分钟后退出；原实例继续监听 TCP 3306，但所有 `localhost` 连接均报 `ERROR 2002`。
- **数据库命名不匹配(批量失败主因)**：2026-12-17 全量备份 CSV 中 1,089 个站点的目录包全部成功，数据库包 283 个成功、806 个失败且错误码均为 `DB_NOT_FOUND`；失败记录分布在整个运行时段，与同一用户的其他成功站点交错。核查失败站点的 `wordpress` 目录均为指向真实站点目录的符号链接，`wp-config.php` 通过 `basename(dirname(__FILE__))` 取真实目录名作为 `DB_NAME`，而旧脚本只探测 `<username>_<domain>`、`<domain>`、`www.<domain>`，因此把实际存在的数据库误判为不存在。该批失败不是 OOM 或数据库连接中断导致，备份脚本客户端内存占用很小；修复后优先静态解析 `wp-config.php` 的 `DB_NAME` 再回退旧候选，解析结果覆盖该批全部 806 个失败站点。
- **连接类错误曾误报**：旧版脚本丢弃 `mysql` stderr，无法区分连接失败与数据库不存在；修复后连接类错误报 `DB_CONNECT_FAILED`，权限类报 `DB_ACCESS_DENIED`，其他探测错误报 `DB_PROBE_FAILED`，仅全部候选库都返回 `Unknown database` 时才报 `DB_NOT_FOUND`；启动连接检查与候选库探测都会保留首条 MySQL 错误输出。
- **恢复与防护**：停止旧实例并重新启动后 `/tmp/mysql.sock` 恢复；固定 `pid-file` 与 `log-error` 路径并在 `/etc/init.d/mysqld` 的 `start` 分支增加已运行检查，避免重复启动；按站点规模和并发上限收敛 MySQL 内存参数、调整缓冲池与表定义缓存（2026-12-18 核查为 1,218 个数据库、约 92,920 张表、约 333 GiB InnoDB 数据与索引、503 GiB 内存、PHP-FPM `pm.max_children = 200`，调整后 `innodb_buffer_pool_size = 128G`、`tmp_table_size`/`max_heap_table_size = 128M`、`max_connections = 500`、每连接缓冲区 `1M~2M`、`key_buffer_size = 128M`、`table_definition_cache = 16384`）；`mysqldump` 增加 `--single-transaction --quick --skip-lock-tables --no-tablespaces`，以流式方式导出一致性快照并跳过 tablespace 元数据查询；已完成的包保留成功标记，剩余数据库包可沿用同一 `--tag-dir` 且不加 `--force` 续跑，步骤见[故障排查与失败续跑](README.get_site_pkgs.md#故障排查与失败续跑)。
- **剩余风险**：参数收敛降低 OOM 概率，但无法完全排除 MySQL 5.7 长期运行内存增长或异常查询导致的超限；仍需监控 `mysqld` RSS 与错误日志，若持续上涨应安排维护窗口重启并进一步定位。导出脚本只能报告服务端连接错误，不能替代服务端内存限制与监控。此外 MySQL 5.7 已停止官方支持，长期应安排升级评估，并在升级前于副本验证数据库导出与恢复流程。

### 压缩包备份并行传输

`backup_site_pkgs.sh` 默认保持单 rsync 进程(`-j 1`)，行为与原有实现一致；仅在显式指定 `-j/--jobs > 1` 时启用按文件分片并行。默认不自动并行，因为并行只对大量小文件或高延迟链路可能有收益，同时会增加 SSH 连接数、远端目录元数据竞争和脚本复杂度；未做真实链路吞吐基准，建议按实际链路对比 `-j 2`、`-j 4` 与默认值后再选用。

- **文件发现与分片**：`find -H "$SOURCE_DIR" -mindepth 1 ! -type d -print0` 收集文件与符号链接，按 `INCLUDE_PATTERNS` 对文件名 basename 做 glob 匹配，过滤后轮询写入最多 N 个 NUL 分隔临时分片文件；不跟随符号链接目录，不把目录本身加入文件列表。匹配模式含 `/` 或 `**` 时并行模式直接报错，避免与 rsync 原生过滤语义不一致；串行模式仍使用 rsync 原生 include/exclude。
- **传输**：每个非空分片启动一个 `rsync -a --partial --relative --from0 --files-from=<分片>` 进程，经独立 SSH 连接写入同一远端目标目录；`--files-from` 隐含 `--relative` 与目录创建，只传输列出的文件并保留子目录结构，不产生空目录；各分片文件名互斥，默认增量检查与串行模式一致。
- **进度与失败**：并行模式不逐文件显示 rsync 进度，仅输出每个 worker 的启动、文件数、完成/失败和耗时；所有 worker 都会等待结束，任一非零退出码都会将该 worker 输出追加日志并在标准错误输出，主进程以 `1` 退出。临时目录通过 `EXIT` trap 清理。
- **已知限制**：并行模式按文件数量轮询分片，不按文件大小均衡；大量文件大小差异明显时可能出现负载不均，文件很少时应降低 `-j` 或保持默认 `1`。

### 数据布局与日志

| 路径 | 用途 |
| --- | --- |
| `$DEST_ROOT/<username>/deployed/<domain>.zst` | 站点文件备份包，解压后为 `wordpress` 目录的 tar；改名导出时 `<domain>` 为导出新域名 |
| `$DEST_ROOT/<username>/deployed/<domain>.sql.zst` | 数据库备份包，解压后为包含 `<domain>.sql` 的 tar；改名导出时包名与包内 SQL 文件名使用新域名 |
| `$DEST_ROOT/.locks/<username>/<domain>.lock` | 站点级并发锁文件；改名导出时 `<domain>` 为导出新域名 |
| `$STATUS_TAG_DIR/<username>/<pkg_name>` | 即时传输成功标记及元数据 |
| `--log <file>` 指定的 CSV | 进度日志，新建文件表头为 `time,user,domain,mode,status,package,error_code,error_detail` |

- 进度日志每完成一个目录包或数据库包写入一行，状态为 `success` 或 `failed`；安装 `flock` 时对日志文件加锁写入。失败行的 `error_code` 为稳定错误码，`error_detail` 为简短原因；成功行后两列为空。已有日志若使用旧表头 `time,user,domain,mode,status,package`，脚本继续按原 6 列格式追加并输出提示，避免新旧列错位。
- 退出码约定：`0` 成功或预览成功；`1` 依赖缺失、连接失败、备份失败或部分失败；`2` 参数或配置错误。
- 工作进程收到站点锁超时、导出失败、校验失败、替换失败或上传失败时返回非零，GNU parallel 非零时主进程返回 `1`。

### 进度统计与结束汇总

脚本在计划阶段和运行阶段输出累计计数，便于使用者在标准输出中判断进度，无需另行解析 CSV 进度日志。该能力不新增命令行参数，运行期状态文件均位于本次运行的临时目录并随退出清理。

- **计划阶段**：输出匹配站点总数、已有完成备份而无需处理的站点数、需要备份的站点数，以及待备份的目录包、数据库包任务数量和已有并跳过的包数量；`--dry-run` 在计划末尾输出相同口径的待备份站点与包任务数量后退出，不创建持久目录或状态文件。
- **任务前缀与阶段日志**：当并行上限与待执行站点数均大于 1 时，`run_jobs` 设置并导出 `TASK_SEQUENCE_ENABLED=1`，工作进程入口按 GNU parallel 的输入顺序号设置 `CURRENT_TASK_PREFIX`，解析出用户与域名后更新为 `[#任务序号/任务总数 用户/域名]`(开始任务解析路径前为 `[#任务序号/任务总数]`)；单进程(`-j 1`)或仅 1 个待执行站点时 `TASK_SEQUENCE_ENABLED=0`，解析后仅设置 `[用户/域名]`，开始任务行不显示前缀，避免串行输出噪音。`log()` 自动给工作进程的站点日志加此前缀，但保持进度行(`>>>` 开头)原有格式不加前缀。站点开始、打包、压缩、校验、数据库探测与导出、SQL 打包、上传等阶段输出 `阶段[阶段名] 开始/完成` 行，用于在多个站点并行时辨认每个任务当前所处阶段及来源。站点开始日志带 `📦`、目录/数据库包完成日志带 `✅`、以 `错误`/`警告` 开头的日志分别补充 `❌`/`⚠️`、结束汇总标题带 `📋`。
- **运行阶段**：每个站点执行完成(成功、失败或因锁内重新检查而跳过)后，工作进程把本次站点的成功/失败上传次数、上传字节数与上传耗时(毫秒)连同站点结果交给 `record_site_progress`，在 `flock` 保护下更新 `$WORK_TMP_DIR/run_progress.state` 中的累计计数(键包含 `success`、`failed`、`skipped`、`warnings`、`warning_sites`、`done`、`transfer_files`、`transfer_failed`、`transfer_bytes`、`transfer_ms`)，并输出一行以 `>>>` 开头、`<<<` 结尾的 `[进度 ...]` 日志，字段使用 ` | ` 分隔，包含已完成站点数与计划执行站点数、完成百分比、成功/失败/跳过数量、自脚本启动起计算的已用时间，以及最近完成站点、结果、单站点耗时和该站点触发的打包变更告警次数(有告警时显示)。失败站点在结果中附带错误码，例如 `失败[DB_NOT_FOUND]`；同一站点目录包和数据库包均失败时错误码逗号连接。
- **单包上传日志**：`rsync_pack` 在上传开始输出包名、大小和目标路径，在 rsync 成功结束输出 `阶段[上传] 完成: <包名>，大小 <大小>，耗时 <耗时>，平均速度 <速度>`；上传失败输出 `错误[RSYNC_FAILED]` 与本次耗时，不增加成功字节或成功耗时累计，也不写标记并保留本机包。上传字节数与耗时只累计成功上传的包，失败次数单独累计到 `transfer_failed`。
- **结束汇总**：GNU parallel 返回后输出站点与包任务统计、执行结果、打包变更告警次数与涉及站点数、总耗时、平均速率、并行任务数上限和本次实际并发上限；即时传输模式另输出成功上传包数、总大小、上传失败次数，以及两项速度指标：各包上传耗时合计与**单流加权平均速度**(成功上传总字节除以各包上传耗时合计)，和按并行执行耗时折算的**聚合吞吐**(成功上传总字节除以 GNU parallel 并行执行阶段墙钟耗时，包含导出、压缩和本地校验等非传输时间)。存在失败站点时先按错误码输出失败原因统计，再列出失败站点，格式为 `<username>/<domain> [错误码] 原因`(路径解析早期失败时列出站点路径)，同一站点多个包的失败原因以分号分隔并标明包类型；指定 `--log` 时同时输出 CSV 日志路径。部分站点失败时仍输出结束汇总，脚本以 `1` 退出。
- **并行传输口径**：`-j` 同时运行多个站点工作进程，每个进程按“导出、校验、原子替换、rsync 上传、写标记”顺序处理各自站点，因此同时进行的 rsync 上传流数量不超过工作进程数，多个上传流共享同一 SSH 连接与链路带宽；单流加权平均速度反映共享带宽下各流传输字节加权的平均速率，按并行执行耗时折算的聚合吞吐受打包/压缩与传输重叠影响，两者不能直接相加作为链路带宽。实时进度不作为默认输出，原因见[已实施优化与后续项](#已实施优化与后续项)。
- **终端颜色与显示降级**：`main()` 启动时由 `init_log_color` 按标准输出是否终端、`NO_COLOR` 是否为空及 `TERM` 是否不为 `dumb` 决定 `LOG_COLOR`；由于 GNU parallel 工作进程标准输出经管道缓冲、不能再用 `-t 1` 判断，主进程把 `LOG_COLOR` 导出给工作进程。终端启用 ANSI 颜色(错误加粗红、警告黄、完成绿、阶段开始/任务前缀/传输统计青、进度与汇总加粗青、跳过变暗)，重定向/管道及显式关闭时不输出颜色转义；图标独立于颜色开关保留，CSV 日志不包含任务前缀与图标/颜色。
- **并发与降级**：进度累计、传输统计与失败站点列表写入共用独立锁文件 `$WORK_TMP_DIR/run_progress.lock`，与站点锁和 CSV 日志锁互不嵌套。缺少 `flock` 时计划阶段给出警告，站点互斥、CSV 并发写入和进度累计失去锁保护，此时并发完成事件可能导致计数与传输统计不准确。
- **时间戳实现**：日志、CSV 进度日志和进度汇总使用 Bash 内建的 `printf '%(...)T'` 获取时间并格式化为本地时间，避免每个站点或每行日志创建外部 `date` 进程；上传耗时使用 `now_ms_into` 获取毫秒时间戳，优先 Bash 5 内建 `EPOCHREALTIME`，旧版本回退到 `date +%s%3N` 或秒级时间并做零耗时保护；脚本因此要求 Bash 4.2 及以上版本。

### 失败原因与错误码

每个失败包在记录失败时写入稳定错误码与简短原因，CSV 行、过程日志、进度行和结束汇总共用同一码表。

- **错误码分类**：站点准备与路径问题使用 `PATH_PARSE_FAILED`、`DEST_PREPARE_FAILED`、`LOCK_FAILED`、`TAG_REMOVE_FAILED`；目录包使用 `DIR_` 前缀(`DIR_PREPARE_FAILED`、`DIR_TAR_FAILED`、`DIR_ZSTD_FAILED`、`DIR_VERIFY_FAILED`、`DIR_CHMOD_FAILED`、`DIR_REPLACE_FAILED`、`DIR_TRANSFER_FAILED`、`DIR_TAG_FAILED`)；数据库包使用 `DB_` 前缀(`DB_PREPARE_FAILED`、`DB_NOT_FOUND`、`DB_CONNECT_FAILED`、`DB_ACCESS_DENIED`、`DB_PROBE_FAILED`、`DB_DUMP_FAILED`、`DB_EMPTY`、`DB_TAR_FAILED`、`DB_RENAME_FAILED`、`DB_ZSTD_FAILED`、`DB_VERIFY_FAILED`、`DB_CHMOD_FAILED`、`DB_REPLACE_FAILED`、`DB_TRANSFER_FAILED`、`DB_TAG_FAILED`)。完整对照表见使用说明。
- **数据库名解析与探测**：备份前先从 `<wp_dir>/wp-config.php`(缺失时尝试站点目录上一级)静态解析 `DB_NAME`，不执行 PHP 代码；支持字面量以及变量赋值为 `basename(dirname(__FILE__))` 或 `basename(__DIR__)` 的写法，后者按 `readlink -f` 解析符号链接后的真实目录名计算。解析结果作为首选候选，再追加去重后的 `<username>_<domain>`、`<domain>`、`www.<domain>` 回退候选。依次探测候选库时，探测 stderr 写入临时目录内的错误文件并提取首条非空行；只有返回 `Unknown database` 才继续尝试下一个候选，全部候选确认不存在时记录 `DB_NOT_FOUND` 并列出候选库名。连接类错误记录 `DB_CONNECT_FAILED` 并立即停止后续候选探测，认证/权限类错误记录 `DB_ACCESS_DENIED`，其他探测错误记录 `DB_PROBE_FAILED`；候选库存在但 `mysqldump` 返回非零记录 `DB_DUMP_FAILED`，原因包含数据库名、退出码和首条非空错误输出；候选库存在但导出结果为空记录 `DB_EMPTY`。`mysqldump` 使用 `--single-transaction --quick --skip-lock-tables --no-tablespaces`，避免在线导出加表锁并跳过开销较高的 tablespace 元数据查询；其 stderr 同样只提取首条非空行写入汇总。
- **包级到站点级汇总**：`backup_site_dir` 与 `backup_site_db` 失败时调用 `fail_pkg` 同时更新工作进程内的 `LAST_ERROR_CODE`/`LAST_ERROR_DETAIL` 并写入 CSV 日志；`backup_one_site` 收集各包错误并追加为站点级错误码列表与原因列表，写入失败站点列表临时文件(制表符分隔，字段含标签、错误码、原因)。站点进入包备份前的失败通过 `set_site_failure` 直接设置站点级错误码。
- **结束汇总统计**：读取失败站点列表时按逗号拆分错误码并累计站点数，错误码按字节序排序输出；同一站点多个错误码会分别计入各自统计。
- **字段清理与 CSV 转义**：错误详情在进入失败站点列表和 CSV 前替换换行与制表符为空格；CSV 字段含逗号或双引号时使用双引号包裹并将内部双引号转义为 `""`；旧 6 列 CSV 表头不写入错误列，保持向后兼容。

### 执行开销与流程取舍

本节记录一次全量数据库备份中的阶段耗时与检查项评估，用于确定推荐执行流程和后续优化优先级。耗时数据来自 2026-12-17 在源服务器上的一次全量 `-m db --force` 运行(9 个有效用户目录、匹配 1216 个站点)，属于该规模下的实测样本，不作为固定常量。

#### 阶段耗时实测

| 阶段 | 实测耗时 | 主要开销来源 | 是否建议保留 |
| --- | --- | --- | --- |
| 扫描有效用户与站点(`find` 与 `wp-content` 存在性检查) | 单次约 4-6 秒 | 按 `MINDEPTH`/`MAXDEPTH` 遍历用户和站点目录，并逐个检查候选目录的 `wp-content` | 保留；有效用户与站点判定的基础，耗时随目录规模增长 |
| 输出站点列表并生成备份计划 | 千级站点约 20-26 秒(优化前样本) | 实测版本中逐站点通过命令替换调用 `dirname`、`basename`、`extract_username`，`log` 每行调用外部 `date`；路径解析与时间戳优化实施后，完整站点列表整表写入日志和逐站点任务日志仍产生输出开销 | 筛选和计划逻辑必要；路径与时间戳优化已实施，输出收敛可选 |
| MySQL 候选库探测 | 通常每个站点一次 `mysql` 连接，命中 `wp-config.php` 解析出的 `DB_NAME` 后立即导出；解析失败或库名不一致时最多回退尝试三个候选 | 优先按 `wp-config.php` 的 `DB_NAME` 执行 `USE`，再按去重后的 `<username>_<domain>`、`<domain>`、`www.<domain>` 顺序回退 | 保留探测目的；可改为启动时查询一次 `SHOW DATABASES` 后在内存中匹配 |
| 数据库导出、tar 包装与 zstd 压缩 | 随数据量增长，是运行时间主体 | `mysqldump --single-transaction --quick --skip-lock-tables --no-tablespaces` 导出并写盘、tar 包装、zstd 压缩 | 保留；tar 包装是包格式兼容约定，zstd 是压缩格式 |
| `zstd -t` 完整性校验 | 每个包一次完整读取和解压校验，随压缩包大小线性增长 | 读取并解压校验刚生成的 `.zst` 包 | 默认保留；原子替换前验证压缩流完整性的主要检查，覆盖生产备份时不要关闭 |

表中耗时来自优化前版本的实测样本；优化后在同为 1216 个站点的合成目录上用相同 `--dry-run` 参数复测，总耗时从约 21.3 秒降到约 0.9 秒(本地合成目录与缓存条件，不代表生产站点导出耗时)。

#### 流程建议

- **首次全量或大范围 `--force`**：先运行一次 `--dry-run` 预览；预览日志已包含自动计算出的有效用户目录和站点计划，无需再单独运行 `--list-valid-users`。仅当只需要用户名列表或需要机器可读输出时单独使用 `--list-valid-users`。
- **日常增量备份**：直接执行实际备份并指定 `--log`；脚本会按目标包是否存在跳过已完成站点，`--dry-run` 只会重复一次扫描和计划。
- **本次全量实操**：先运行 `--list-valid-users`、再 `--dry-run`、最后实际执行，额外承担约一分钟的重复扫描和计划开销。在耗时以小时计的全量导出前可以接受，但不应固化为默认必经步骤。
- **保留默认检查**：`wp-content` 判定、MySQL 连接与候选库探测、站点 `flock` 锁、`zstd -t` 校验均不建议为缩短固定开销而关闭。需要提升速度时，应优先优化计划阶段的进程创建与日志输出，而不是删除正确性检查。

#### 已实施优化与后续项

- **已实施：路径解析去子进程**：用户名、域名和包名改用 shell 参数展开及变量写入辅助函数提取，避免逐站点通过命令替换调用 `dirname`、`basename`、`extract_username`；日志、CSV 进度日志与状态标记时间戳改用 Bash 内建 `printf '%(...)T'` 格式，消除逐行外部 `date` 进程；逐站点进度输出复用内建时间格式，只在站点完成时增加一次受 `flock` 保护的计数更新与一行日志。2026-12-17 在 1216 个合成站点目录上对比优化前后 `--dry-run` 总耗时：约 21.3 秒降至约 0.9 秒，输出行数一致。
- **已实施：并行可观测性与传输速度统计(2026-12-18)**：站点日志增加 `[#任务序号/任务总数 用户/域名]` 前缀(仅 `-j > 1` 且待执行站点多于 1 个时包含任务序号/总数，单进程或单站点仅保留 `[用户/域名]`)并发起终端图标/颜色增强(重点行使用 📦/✅/❌/⚠️/📋 图标与 ANSI 颜色，重定向/管道或 NO_COLOR/TERM=dumb 时不输出颜色)，打包、压缩、校验、数据库探测与导出、SQL 打包、上传输出 `阶段[阶段名] 开始/完成` 行；每个包 rsync 完成后输出大小、耗时与平均速度；进度状态文件新增成功/失败上传计数、上传字节与上传耗时，结束汇总分别给出单流加权平均速度和按并行执行耗时折算的聚合吞吐。取舍记录：采用阶段日志加完成后平均速度，未直接对 rsync 启用 `--info=progress2` 实时进度；在 rsync 3.2.8 非终端重定向实测中该选项以 `\r` 刷新进度，经 GNU parallel `--line-buffer` 缺少换行缓冲，多流并行时还会产生混合刷新、日志量膨胀以及共享带宽瞬时速度被误读的问题。若后续需要观察单个大包长时间传输，可增加默认关闭的显式进度开关再评估。测量函数优先使用 Bash 5 内建 `EPOCHREALTIME`，避免逐包创建 `date` 子进程，同时保留旧版本回退。
- **计划阶段日志输出收敛(可选)**：完整站点列表整表写入日志与逐站点任务日志仍是主要输出开销；如后续需要把预览作为常规巡检入口，可把完整站点列表改为 `--verbose` 控制或只输出数量，并仅在目标包或标记存在时输出强制覆盖提示。触发条件：备份执行频繁、站点规模继续增长。
- **数据库清单一次性加载(条件纳入)**：启动时执行一次 `SHOW DATABASES` 并缓存结果，在计划或工作进程中按 `wp-config.php` 解析出的 `DB_NAME` 与去重回退候选匹配，避免每个站点额外建立一次以上 `mysql` 连接，并可在计划阶段直接列出无匹配库的站点。收益主要是减少连接次数和提前暴露失败项，对总耗时影响小于计划阶段的日志输出开销。
- **暂不实施**：为 `zstd -t` 增加默认跳过的开关、降低 `flock` 保护或移除 tar 包装都会削弱正确性或破坏包格式兼容，除非实际性能分析证明这些环节成为不可接受的瓶颈，且已明确接受对应风险。

### 按白名单拉取与双列映射部署方案

迁移包的拉取与部署共用同一份双列清单（默认 `~/migrate.txt`，每行 `源域名 目标新域名`）。拉取阶段只取第一列作为源包白名单，部署阶段读取两列并在部署白名单范围内把源包映射到目标新域名；两阶段之间以远端原始相对路径衔接，不要求先合并或移动本地包。

```mermaid
flowchart LR
    M["migrate.txt 双列清单<br>每行: 源域名 目标新域名"] --> P["pull_migrate_pkgs.sh<br>读取第一列作为源域名白名单"]
    P --> R["一次递归扫描远端 .zst<br>匹配 site/sql 包并处理重复与缺失"]
    R --> L["本地 recovery/sN/user/deployed/<br>源包与 SQL 包"]
    M --> D["deploy_recovery_sites.sh<br>读取两列映射: 源域名 → 目标新域名"]
    L --> D
    D --> T["逐站调用 deploy_wp_full.sh<br>站点 + 数据库部署到目标新域名"]
```

#### 白名单拉取：`pull_migrate_pkgs.sh`

[pull_migrate_pkgs.sh](pull_migrate_pkgs.sh) 面向包分散在多个备份服务器分组层、只迁移指定站点的场景，不依赖预先知道包路径：

- **白名单解析**：读取 `-f/--list-file`（默认 `$HOME/migrate.txt`）时跳过空行与 `#`/`;` 注释；每行按空白、制表符拆分后只取第一列作为源域名，去除协议、路径/查询、端口和末尾点并转为小写、去重；第二列不参与匹配，可留作后续 `deploy_recovery_sites.sh` 的目标域名映射。
- **远端发现与匹配**：一次 SSH 递归扫描 `--remote-base`（默认 `/www/wwwroot/xcx`）下全部 `.zst` 文件（GNU `find`），按文件名 basename 精确匹配 `<domain>.zst`（`site`）与 `<domain>.sql.zst`（`sql`），因此备份包位于 `s1`、`s2`、`archived` 等任意分层目录都可发现。
- **选择与缺失**：同域名同类型存在多份时默认 `--duplicates newest` 按远端 mtime 选最新一份，`all` 保留全部；其余匹配项在清单中记为 `duplicate_skipped`。按清单逐个域名分别核对站点包与 SQL 包，缺失项写入清单但不阻断其余包的拉取。
- **拉取与校验**：默认按包大小均衡分片启动 `--jobs 4` 个 rsync，将选中文件按远端相对路径写入 `--local-base`（默认 `/srv/uploads/uploader/recovery`）；rsync 使用 `--partial` 支持续传。下载后默认校验本地文件大小与远端索引一致，`--verify zstd` 追加 `zstd -t`；失败可重跑，`--force` 强制重传。
- **清单与模式**：输出 TSV 清单（`domain`、`kind`、`status`、`remote_path`、`size`、`mtime`、`local_path`、`note`）供对账与追溯；`--dry-run` 只扫描、匹配并报告，不创建本地目录、不传输文件；参数或配置错误返回 `2`，实际拉取遇到传输、校验或缺失问题返回 `1`。

#### 双列映射部署：`deploy_recovery_sites.sh`

[deploy_recovery_sites.sh](deploy_recovery_sites.sh) 按同一份双列映射逐站部署拉取后的包：第一列 `<source>` 限定要处理的源包，第二列 `<target>` 是部署后的目标新域名；`<target>` 可以与 `<source>` 相同（原名部署），但目标域名不能与其他行的源域名冲突。没有出现在清单中的源包不参与部署，未知冲突目标目录不会静默覆盖。映射校验、`sN/archived` 布局、双包同层配对、`--dry-run`/`--report`、状态锁与中断恢复等实现约束见下文[迁移部署封装设计](#迁移部署封装设计)。

### 迁移部署封装设计

[deploy_recovery_sites.sh](deploy_recovery_sites.sh) 面向 `pull_migrate_pkgs.sh` 拉取后的分层恢复目录，在不移动压缩包的前提下按 `~/migrate.txt` 第二列的源/目标映射逐站部署。该文件同时限定部署白名单：仅处理清单中列出的源域名；第一列为待部署的源包域名，第二列为目标新域名。

#### 职责与边界

- 一次调用处理一站，读取同一 `<sN>/<user>/deployed/` 下的站点包与 SQL 包，并调用 [deploy_wp_full.sh](../deploy_wp_full.sh) 的 `-M single -u <user> -n <source> -N <target> --pack-root <pack-root>/<sN> --ssp '' --yes --disable-tag -K`（`--remove-after-deploy` 替代 `-K`；指定数据库连接信息时追加 `--db-user`/`--db-host`/`--db-port`，密码导出为 `DB_PASSWORD` 传给子进程，不进入命令行参数与日志），避免拆成站点/数据库两次调用产生半站状态；`--disable-tag` 关闭部署脚本自身的完成标记，避免与包装脚本持久状态冲突。
- 封装层不复制包内容、不修改压缩包、不替代单站部署逻辑；默认保留压缩包，成功后补充复制伪静态模板到目标域名 rewrite 文件。
- 改名部署的自动更新范围与旧域名残留清理边界（数据库正文、Elementor 缓存、旧域名 vhost/rewrite、反代路由、Cloudflare DNS 等）见 [Readme@deploy_wp_full.md](../Readme@deploy_wp_full.md) 的 **域名更换部署与旧域名清理**。
- 映射不一致（`mapping_mismatch`）冲突会同时显示当前目标和状态标记中的旧 `marker_target`，默认退出而不重部署；`--force` 只按当前映射重部署，不清理旧目标的目录、数据库、vhost/rewrite、日志与建站状态。修正错误目标域名后的流程见 [README.get_site_pkgs.md](README.get_site_pkgs.md#目标映射写错后的重部署与旧实例清理)。
- 脚本不创建宝塔站点与 nginx vhost；这类站点层操作需在部署封装之外处理，避免把环境相关站点配置耦合进批量恢复脚本。
- `sN` 与 `archived` 不是目标用户目录：计划生成阶段按路径结构校验并拒绝跨层/跨用户配对，`archived` 下的包需要预先移到对应的 `deployed` 层级。

#### 状态机、锁与结果提交

状态目录使用 `flock` 对 `.deploy.lock` 加单写者锁；第二个写实例在进入预检前失败，不修改状态也不创建日志目录。`--dry-run` 与 `--report` 不拿写锁、不改状态。

```mermaid
stateDiagram-v2
    [*] --> pending
    pending --> running: 写 running 标记并启动部署脚本
    running --> done: 结果校验通过并写 results.d 项
    running --> failed: 部署或校验失败并写失败结果
    running --> interrupted: 收到终止信号或启动时发现过期 running
    failed --> running: 默认续跑重试
    interrupted --> running: 默认续跑重试
    done --> running: 强制重部署
```

- 状态以 `status-dir/<source>.{running,done,failed,interrupted}` 原子文件保存（临时文件后 `mv`），文件记录 target/user/layer、run_id、worker、task、时间、退出码、备注、日志与结果路径。同时存在多个状态文件时按 `updated_epoch` 最大值判定，旧版仅有 `.done` 的标记按时间戳 `0` 兼容读取。
- 跳过 `done` 前校验 target/user/layer 与当前计划一致；字段不匹配或计划变更记为冲突，禁止静默跳过。`run_id` 仅表示来源运行，不参与跨运行完成判断。
- 单站结果先原子写入 `<log-dir>/results.d/<source>.tsv`，再切换终态标记；最终结果 TSV 在结果集合变化时原子重建，中断或崩溃后可由状态与逐项结果恢复对账。`--report` 只读校验计划、状态以及标记指向的结果文件和身份字段，区分 `success`、`failed`、`interrupted`、`running`、`not_started`、`conflict`、`mapping_mismatch`、`missing_result`、`result_mismatch`。
- 无状态标记但目标目录已存在视为未知冲突，需人工核对或显式 `--force`；`--force` 实际绕过完成标记、映射不一致与目标目录预检并重新部署全部命中站点，其覆盖破坏性在帮助中写明。信号处理按 `TERM` 递归终止 worker 子进程树，等待 5 秒后升级 `KILL`，并将仍在途项写为 `interrupted` 结果。

#### worker 池与可观测性

- 固定 `--jobs` 个 worker 从共享待部署队列领取任务，稳定标识为 `[worker k/N]`，任务序号为本次待部署队列顺序 `[任务 i/N]`；worker 启动/结束与逐站开始/成功/失败/心跳行均带归属与时间戳。并发数超过待部署数时按待部署数缩减并记录实际 worker 数。
- 默认标准级别将计划、worker 事件、周期进度（总进度、成功/失败/中断/活动/跳过、最近窗口吞吐与有足够样本时的估算 ETA，每 30 秒可配置）与结束汇总写入 stderr；`--quiet` 只保留错误/警告与最终汇总，`--verbose` 将子进程输出逐行加 worker/task 前缀流式转发同时写单站日志。非 TTY 全部使用完整行输出，不输出动态覆盖或 ANSI 序列。
- 每个 `.running` 标记按 `--heartbeat-interval` 输出心跳与最近一行单站日志摘要；汇总包含总耗时、实际峰值并发、平均速率、失败/中断清单与续跑命令（续跑命令不带 `--force`，避免重复覆盖已完成站点）。

#### 验证范围

- 隔离 mock 部署脚本与临时目录验证：`--dry-run`、成功与跳过、失败默认重试、映射不一致、已有目标冲突与 `--force`、单写者锁、运行期结果增量可见、真实 `TERM` 中断与进程树清理、过期 `running` 归一化、`--quiet`/`--verbose`、旧版 `.done` 兼容，以及 `--report` 对缺失或不匹配结果和持久化状态的识别。
- 真实 799 站全量部署后以 `--report` 只读核验状态成功数与计划一致，并用 `--dry-run` 确认零待部署、零冲突；不修改已完成站点的状态与结果文件。

### 宝塔站点批量创建设计

迁移部署封装只负责 `wordpress` 文件、数据库与伪静态文件，不创建宝塔站点或 nginx vhost。本节记录 799 个已部署站点在宝塔面板下的批量建站方案、备选方式对比与安全约束；实施脚本与验收证据见后续部署记录。

后续新增的普通新建网站模式（`--new-site`）与本地入口 `wp_site_stage.py bt-server` 支持不要求站点文件已部署的批量建站，并保留已有 `.user.ini` 条目；其设计、实现与验收边界见 [服务器端宝塔建站阶段（bt-server）设计](../../pys/wp_site_deploy/DESIGN.bt-server.md)。本节默认迁移模式的约束与结论保持不变。

#### 方式对比与选择

| 方式 | 做法 | 优点 | 限制与风险 | 结论 |
| --- | --- | --- | --- | --- |
| 宝塔 HTTP API | 按站点调用面板 API 添加站点 | 官方接口，可远程调用，适合小批量与远程场景 | 每站 HTTP 往返与鉴权开销大，799 站速度慢；请求超时/失败重试与逐站进度需额外处理 | 不用于本次大批量；保留为少量补建入口 |
| 宝塔批量文本格式 | 在面板界面粘贴按“域名 / 根目录 / FTP / 数据库 / PHP版本”五列组成的多行内容，底层调用 `panelSite.create_website_multiple` | 官方批量入口，单次请求只重载一次服务，格式简单 | 一次调用缺少逐站进度与持久结果；中断后需另查已建站点；浏览器粘贴 799 行与请求超时不便；建站后仍需恢复 rewrite 与 `.user.ini` | 采用其相同底层逻辑与字段语义，但不直接依赖面板界面提交 |
| `btcli site add` | 循环调用命令行逐站添加 | 官方 CLI，单站操作方便 | 无批量命令；单次启动实测约 0.64 秒，799 次仅启动开销约 8–9 分钟；默认逐站调用 `serviceReload()`，且同样截断 rewrite | 不用于本次大批量 |
| `btpython` 调用面板内部 `panelSite`（选用） | 本地通过面板自带 Python 加载 `public`、`panelSite`，逐站调用 `AddSite(..., multiple=1)`，完成后统一校验并重载一次 | 复用官方 `AddSite` 创建逻辑与数据库记录；无 HTTP 往返；可做预检、单写者锁、逐站进度、心跳、持久状态、失败续跑与 `--report` 对账；每站建站后立即恢复 rewrite 与 `.user.ini` | 依赖本机宝塔内部 `panelSite` 接口与版本；需预检字段、保护已有文件、失败时不自动删除 WordPress 数据 | 选用；仅限本机 Linux 宝塔环境执行 |
| 直接写 nginx 配置与面板 SQLite | 直接生成 vhost、写 `sites`/`domain` 表并重载 | 速度最快、输出完全可控 | 绕过宝塔内部创建逻辑，容易漏字段、权限、日志目录、端口/域名绑定关系；后续面板操作易冲突 | 不采用 |

#### 环境约束与关键发现

- 预检时面板 `sites` 与 `domain` 表均为空，`nginx -t` 通过；目标域名 799 个均唯一且满足宝塔域名正则，最长标签 27 字符；799 个 `wordpress/wp-config.php` 与 799 个数据库名均已核对存在。
- 当前仅安装 **PHP 85（PHP 8.5.13）**；站点 WordPress 版本集中在 6.8.2（745 个），其余为 6.9.4、6.8、6.8.1、6.7.2。`public.get_php_versions()` 虽列出多个配置版本，但只有 `/www/server/php/85/bin/php` 实际存在；预检必须按可执行文件校验，不能只信版本列表。
- 站点根目录必须填写 `/www/wwwroot/<user>/<target>/wordpress`。宝塔批量文本的根目录填 `1` 会生成 `/www/wwwroot/<target>`，与实际 WordPress 目录不一致；填自定义根目录前一并校验目录与 `wp-config.php` 存在。
- 部署脚本将数据库 `home`/`siteurl` 写为 `https://www.<target>`，所有目标映射值均不带 `www.`。为让主域名与 `www` 别名落到同一站点，并保持面板站点名（即 rewrite 文件名）为 `<target>`，主域使用 `<target>`，附加域名加入 `www.<target>`，即批量格式中域名列为 `<target>,www.<target>`。当前无 SSL 证书、未创建 443 监听，且面板 `vhost/nginx` 无站点配置；本阶段只创建 HTTP vhost 不申请证书，HTTPS/ACME 与 DNS 切换作为独立后续阶段，未配置前浏览器经 HTTP 访问可能被 WordPress 重定向到 `https://www.<target>`。
- 宝塔 `AddSite` 的 `nginxAdd()` 会以 `open(urlrewriteFile, 'w+').close()` 截断 `/www/server/panel/vhost/rewrite/<site>.conf`。必须在每站创建成功后立即从 `/www/sh/nginx_conf/RewriteRules.LF.conf` 原子恢复该文件，再统一重载，避免批量期间伪静态为空。
- 宝塔 `init_site_files()` 会删除并重写站点根目录 `.user.ini`，仅设置 `open_basedir=<root>/:/tmp/`；部署脚本使用共享插件目录 `/www`，已有 303 个站点的 `.user.ini` 包含 `/www`，其余 496 个等待宝塔创建。建站后必须为全部站点补齐 `/www`（等价于执行 `/www/sh/update_user_ini.sh -t /www`），并保持文件不可变属性。
- 宝塔建站会在已有根目录中补建 `index.html`、`404.html` 与 `.user.ini`，不会清空已有 WordPress 文件；预检与验收需确认 `wp-config.php` 未被改动。FTP 与数据库参数均填 `0`，避免创建空数据库或 FTP 账号；数据库已由部署脚本导入。

#### 批量格式与执行状态机

每站对应一行批处理语义（供人工预览和面板界面备份使用）：

```text
<target>,www.<target>|/www/wwwroot/<user>/<target>/wordpress|0|0|85
```

本地脚本按下列顺序执行单站事务：

```mermaid
stateDiagram-v2
    [*] --> preflight
    preflight --> skipped: 面板站点/vhost/rewrite/user.ini 已完整且状态匹配
    preflight --> repaired: 面板站点与 vhost 存在，仅 rewrite 或 user.ini 待补齐
    preflight --> conflict: 路径/域名冲突、根目录或 wp-config 缺失、vhost 缺失、PHP 不可用
    preflight --> create: 面板无站点且预检通过
    create --> done: AddSite(multiple=1) 成功，立即恢复 rewrite 与 .user.ini，写结果与完成标记
    create --> failed: AddSite 失败或后置校验失败，写失败结果与失败标记
    repaired --> done: 补齐 rewrite/user.ini 并校验 vhost 后写完成标记
    done --> reload: 全部站点后校验 nginx -t 并统一重载服务
    failed --> [*]: 保留状态供续跑
    conflict --> [*]: 中止并报告，需人工处理
```

- 执行前获取状态目录单写者锁（`flock`）；默认创建阶段不打乱已有 WordPress 数据，不提供自动删除站点或根目录的 `--force`。支持 `--dry-run` 生成批处理预览与预检报告、`--only <target,...>` 做单站冒烟/定向补建、`--report` 只读核对输入与面板站点/vhost（含根目录、全部域名与 `enable-php-<php>.conf`）/rewrite/user.ini/域名绑定/状态标记。输入支持部署计划 TSV（`--plan`）与宝塔批量文本（`--batch-file`，见下节兼容输入）。
- 默认先逐站预检全部命中站点，存在冲突时在任何写操作前终止；无冲突后逐站调用 `AddSite(..., multiple=1)`，不逐站重载。每站成功后依次恢复 rewrite、补齐 `.user.ini`、校验 vhost 与面板记录，再原子写入 `results.d/<target>.tsv` 与状态标记 `<target>.done`；失败写入 `.failed` 并保留日志。
- 续跑依据面板现有站点记录、vhost（含根目录、全部域名与 PHP 配置包含项）、rewrite、`.user.ini` 与状态标记（含目标、路径、PHP 与全部域名）对账：完整匹配跳过；面板已有站点且 vhost 与路径匹配但 rewrite 或 `.user.ini` 不完整时补齐并记为 `repaired`；面板路径不匹配、vhost 缺失、域名绑定冲突或状态身份不一致按冲突报告，不静默覆盖或删除重建。
- 运行中输出标准日志（计划、逐站进度 `i/N`、耗时、成功/失败/跳过/修复计数、周期进度、速率/ETA、心跳、结束汇总与续跑命令），默认写 stderr；`--dry-run` 预览写入 stdout；状态与日志持久化，支持 `--quiet`/`--verbose`。
- 全部站点完成后统一执行 `nginx -t`，通过后调用面板服务重载一次；配置校验失败时不重载并返回非零退出码。

#### 兼容输入：宝塔批量文本

在保留部署计划 TSV（`--plan`）行为不变的前提下，脚本支持通过 `--batch-file <file>` 读取与宝塔面板“批量添加站点”一致的五列文本：每行 `域名|根目录|FTP|数据库|PHP版本`，UTF-8（兼容 BOM 与 CRLF），忽略空行；`--plan` 与 `--batch-file` 互斥且必选其一。

| 宝塔列 | 兼容处理 | 预检与失败行为 |
| --- | --- | --- |
| 域名 | 逗号分隔的多域名列表，首项为主域（决定站点名、vhost 与 rewrite 文件名），其余为附加域名；统一转小写 | 仅支持 80 端口（带 `:port` 拒绝）；需通过域名正则；全文件唯一（含主域与别名） |
| 根目录 | 绝对路径，规范化重复 `/` 与末尾 `/`；填 `0` 或 `1` 按宝塔语义解析为 `<wwwroot>/<主域>` | 拒绝空白字符；需存在根目录与 `wp-config.php`；全文件根目录唯一 |
| FTP | 仅接受 `0` | 填 `1` 或其他值在写操作前报错并退出 `2`；不创建 FTP 或凭据 |
| 数据库 | 仅接受 `0` | 填 `1` 或其他值在写操作前报错并退出 `2`；不创建数据库或凭据 |
| PHP 版本 | 每行必填两位版本号，逐站用于 `AddSite`、vhost/状态/结果校验 | 要求 `/www/server/php/<ver>/bin/php` 与 `enable-php-<ver>.conf` 存在；`--php` 仅用于计划模式，与 `--batch-file` 同用按参数错误退出 `2` |

- 批量文本不含部署计划中的源域名、部署用户与 `sN` 层，`--report` 与结果 TSV 对应列留空；状态标记仍记录主域、根目录、PHP 与全部域名，续跑按面板记录、vhost、rewrite、`.user.ini` 与状态标记判断跳过、修复或冲突。
- 该兼容仅限迁移站点登记入口，不是通用宝塔建站器：仍强制执行 `wp-config.php` 预检、恢复迁移 rewrite 模板并补齐 `.user.ini` 的 `/www` 共享目录；不扩展 FTP/数据库创建、非 80 端口或任意通用站点配置，避免静默生成凭据/数据库或改坏非目标站点配置。
- `--dry-run` 输出的宝塔批量行与 `--batch-file` 输入语义对齐（显式根目录、`0|0`、每行 PHP），可保存后作为兼容清单重新输入。

#### 冒烟与全量验收步骤

- 先使用 PHP 85 按 `--only <smoke-target>` 创建单站冒烟：核对面板 `sites`/`domain` 表（主域与 `www` 别名均绑定同一站点、路径为自定义 `wordpress` 目录）、vhost 配置存在、rewrite 文件与模板逐字节一致、`.user.ini` 包含站点目录与 `/www`、`wp-config.php` 未被修改、`nginx -t` 通过且服务重载成功。
- 在本机通过 `curl --resolve` 以 `Host` 访问冒烟站，确认请求进入 WordPress（预期可能返回指向 `https://www.<smoke-target>` 的 301，或正常页面），检查 PHP/nginx 错误日志无致命错误；若 PHP 8.5 与 WordPress 6.8/6.9 出现兼容错误，停止全量，转为评估安装其他 PHP 版本。
- 冒烟通过后去掉 `--only` 续跑全量：已建冒烟站按完成状态跳过，处理剩余站点；结束后核对计划/成功/修复/跳过/失败数量一致、面板站点与域名数量、vhost 与 rewrite 完整性、`nginx -t` 与重载结果。
- 回滚或清理仅通过人工确认后进行，只删除面板站点/vhost 记录，不自动删除 `/www/wwwroot` 下 WordPress 文件或 MySQL 数据库；失败站点保留状态与日志用于排查续跑。
- 2026-12-19 执行结果：799 站全部登记完成（1 站冒烟 + 798 站全量续跑，0 失败/冲突）；面板站点 799、域名绑定 1598，`--report` 对账 `ok=799`，`nginx -t` 与重载均成功；`.user.ini` 已补齐 `/www`，rewrite 与模板一致，`wp-config.php` 未被修改。HTTPS 证书与 DNS 切换仍为后续独立阶段。

### 批量站点移除设计

迁移或域名替换验证完成后，旧目标站点通过 [remove_wp_sites.py](../remove_wp_sites.py) 清理；完整用法、参数、清理范围与验收说明见 [Readme@remove_wp_sites.md](../Readme@remove_wp_sites.md)。

- **调用方式**：`/usr/bin/btpython` 单进程调用本机 `panelSite.DeleteSite(multiple=1)`，固定 `path=0`、`database=0`、`ftp=0`，不经过逐站 `btcli` 子进程，也不在单站删除时重载服务。
- **处理流程**：只读预检与身份解析 -> 状态目录单写者锁 -> 串行清理面板记录与配置残留 -> 一次 `nginx -t` 与 Web 服务重载 -> 按 `--jobs`（默认 4）并行删除站点顶层目录、`DROP DATABASE` 精确数据库名并清理日志与状态标记 -> 最终复查面板、数据库、目录与残留 -> 写逐站状态与结果快照。
- **安全边界**：多目录、身份或状态不一致、已完成状态但仍有残留等冲突在任何删除前中止；`success` 状态续跑前必须实际校验无残留；不提供暂停和强制覆盖，收到 `SIGINT`/`SIGTERM` 时停止派发并终止在途子进程组，在途项记为 `interrupted`，重跑继续未完成项。
- **效率与兼容**：旧 [remove_wp_sites.sh](../remove_wp_sites.sh) 逐站调用 `btcli site del`，本机实测仅 `btcli site show` 启动约 0.73 秒，且逐站重载；新方案避免每站进程启动和服务重载，并将目录删除与数据库删除并行化。旧脚本保持原样，新脚本依赖本机宝塔内部 `panelSite` 接口，面板升级后需复核。

### 已知限制与演进方向

- 默认不保留历史版本：`--force` 成功替换后旧本地包不可恢复；需要版本链时应结合远端备份或独立归档。
- 完整性校验以 `zstd -t` 为主，不默认解包 tar 做全量内容校验，以控制大站点备份耗时。
- 站点锁依赖 `flock`；在同一主机本机文件系统或正确支持锁语义的共享目录上有效，跨主机并发写同一目标需要目标文件系统支持相应锁语义。
- rsync 覆盖远端依赖远端 rsync 的临时文件加重命名默认行为；未启用 `--inplace`，也不对远端历史文件做保留。
- 进程被 `SIGKILL` 或主机断电时可能残留隐藏的暂存文件/目录，但不会直接污染正式目标包，后续可通过文件名前缀识别清理。
