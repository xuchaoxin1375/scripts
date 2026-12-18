[toc]

## 概述

本文集中维护 MySQL 内存与连接参数基线、OOM(Out Of Memory，内存耗尽)、连接数与 socket 故障排查，以及带日期的生产实例事件记录。日常 MySQL 配置流程（登录、免密、关闭 binlog、用户与防火墙等）见[服务器环境配置流程和迁移指南](Readme@服务器环境配置流程和迁移指南.md)；备份脚本相关的错误码、排查与续跑步骤见[站点备份脚本说明](backup_sites/README.get_site_pkgs.md)与[备份设计说明](backup_sites/DESIGN.backup_sites.md)。

## 2026-12-18 生产实例参数基线

2026-12-18 核查并调整的生产实例规格：约 1,218 个 WordPress 站点数据库、约 92,920 张表、约 333 GiB InnoDB 数据与索引、物理内存 503 GiB、PHP-FPM 的 `pm.max_children = 200`。基线参数已写入 `/etc/my.cnf` 并在运行实例生效，修改前应先备份原配置文件。

调整 MySQL 内存参数时，应先按实际站点规模、数据库体积、PHP-FPM 并发上限和物理内存核算内存预算，再决定参数值。宝塔预设的“128G~256G”等高内存方案会同时放大 `innodb_buffer_pool_size`、`tmp_table_size`、`max_heap_table_size` 和连接缓冲区，直接套用可能导致内存占用失控，并在高峰期触发系统 OOM killer 终止 `mysqld`。

核算内存预算时重点关注以下参数：

- `innodb_buffer_pool_size`：InnoDB 缓冲池，属于有上限的主要内存占用，应在物理内存允许范围内覆盖热点数据。该实例物理内存 503 GiB，缓冲池设置为 `128G`，约占物理内存的四分之一，为 PHP-FPM、临时表、系统缓存和故障余量保留充足空间。
- `tmp_table_size` 与 `max_heap_table_size`：单个查询的内存临时表上限，需按并发查询数相乘估算最坏占用。该实例 PHP-FPM 的 `pm.max_children = 200`，两者设置为 `128M` 时，200 个并发查询同时生成最大内存临时表的理论上限约为 25.6 GiB；原来的 `8192M` 设置理论上限超过 1.6 TiB，存在明显超配风险。
- `join_buffer_size`、`sort_buffer_size`、`read_buffer_size`、`read_rnd_buffer_size`：按连接分配的缓冲区；一个复杂查询可能分配多次，数百个连接同时执行复杂查询时会按连接数累积。当前基线分别为 `1M`、`2M`、`1M`、`1M`，避免沿用宝塔方案中的 `8M` 级别参数随连接数放大。
- `max_connections`：应覆盖 PHP-FPM 总 `pm.max_children`、定时任务、备份和管理连接的峰值，并保留余量。该值不是越大越好，需要与每连接内存预算一起评估。该实例 PHP-FPM 最大子进程数为 200，`max_connections = 500` 可提供约 2.5 倍余量；如果后续提高 PHP-FPM 子进程上限，应同步调高该值并重新核算内存。
- `key_buffer_size`：仅用于 MyISAM 索引缓存。站点数据库几乎全部为 InnoDB 时，不应保留数 GiB 的空闲缓存；该实例 MyISAM 数据不足 1 MiB，设置为 `128M`。
- `table_definition_cache`、`table_open_cache`、`open_files_limit`：面向多站点、多数据表场景。表定义缓存应覆盖活跃站点的表定义，避免在大量表之间频繁淘汰；该实例约 9.3 万张表，设置为 `table_definition_cache = 16384`，`table_open_cache = 16384`，`open_files_limit = 65535`。`table_definition_cache` 不占用文件描述符，增加它的内存开销远小于扩大表打开缓存。
- `max_allowed_packet`：控制单个网络包上限，常规 WordPress 站点与数据库导出设置为 `256M` 即可；原 `100G` 超过 MySQL 5.7 的实际上限，会被钳制到 `1G`，属于无效配置。

### 参数对照表

| 参数 | 调整前 | 当前基线 | 说明 |
| --- | --- | --- | --- |
| `innodb_buffer_pool_size` | `64G` | `128G` | 503 GiB 内存下覆盖更多热点数据 |
| `innodb_buffer_pool_instances` | `8` | `8` | 与 `128G` 搭配时每个实例约 16 GiB |
| `tmp_table_size` | `8192M` | `128M` | 限制单查询内存临时表上限 |
| `max_heap_table_size` | `8192M` | `128M` | 与 `tmp_table_size` 保持一致 |
| `max_connections` | `4000` | `500` | 匹配 PHP-FPM 最大子进程数 200 并保留余量 |
| `join_buffer_size` | `8192K` | `1M` | 降低多连接场景的内存放大 |
| `sort_buffer_size` | `8192K` | `2M` | 降低多连接场景的内存放大 |
| `read_buffer_size` | `8192K` | `1M` | 降低多连接场景的内存放大 |
| `read_rnd_buffer_size` | `8192K` | `1M` | 降低多连接场景的内存放大 |
| `thread_cache_size` | `2048` | `256` | 缓存线程数不超过最大连接数 |
| `max_allowed_packet` | `100G`（实际被钳制为 `1G`） | `256M` | 满足常规站点与导出需求 |
| `key_buffer_size` | `4096M` | `128M` | MyISAM 数据极少 |
| `table_definition_cache` | `400` | `16384` | 覆盖活跃站点的表定义 |
| `table_open_cache` | `16384` | `16384` | 满足 PHP-FPM 并发请求打开常用表 |
| `pid-file`、`log-error` | 未显式固定 | 固定到数据目录下路径 | 防止主机名变化导致启动脚本识别不到运行实例 |

### 调整步骤

调整参数前先备份 `/etc/my.cnf`。支持动态调整的参数可通过 `SET GLOBAL` 立即生效，再同步写入配置文件；不能动态调整的参数需安排维护窗口重启。MySQL 5.7 支持在线调整 `innodb_buffer_pool_size`，调整后可通过 `SHOW GLOBAL STATUS LIKE 'Innodb_buffer_pool_resize_status'` 查看结果，错误日志会记录各缓冲池实例扩容完成。调整完成后应核对 `SHOW GLOBAL VARIABLES` 与配置文件一致，并持续观察 `mysqld` 的 RSS 与错误日志。

- 建议设置 MySQL 服务告警（例如 `mysqld` 进程终止、端口不可用或内存超阈值时通知管理员）。
- 设置数据库登录密码和私有管理员配置。

## OOM 事件排查与 2026-12-17 复盘

2026-12-17 的生产实例发生过一次 `mysqld` 被 OOM killer 终止的事件：旧实例自 2026-05-28 运行，内核日志记录其 `anon-rss` 约 489 GiB；`nginx` 申请内存触发 OOM killer 后，系统选择终止 `mysqld`。同一时刻备份脚本相关进程内存很小，内存膨胀发生在 MySQL 服务端。旧实例配置存在明显内存放大项：`tmp_table_size`、`max_heap_table_size` 各为 `8G`，`max_connections` 为 `4000`，`join_buffer_size`、`sort_buffer_size`、`read_buffer_size`、`read_rnd_buffer_size` 各为 `8M`，`thread_cache_size` 为 `2048`。由于缺少事发前实例内存快照，无法把 489 GiB 占用唯一归因到某一项配置或 MySQL 5.7 长期运行积累，但已按上节基线收敛参数。

排查 OOM 时按以下证据定位：

- `systemctl status mysqld` 出现 `Active: failed (Result: oom-kill)`，或内核日志出现 `Out of memory: Killed process ... (mysqld)`；可用 `journalctl -k --since "2026-12-17 18:55" --until "2026-12-17 19:25" | grep -E "oom-kill|Killed process|anon-rss"` 查看被杀进程、内存占用和触发 OOM 的进程。
- 运行中查看 MySQL 内存占用：`ps -o pid,etime,rss,vsz,cmd -p $(pgrep -x mysqld)`；查看连接与缓冲池指标：`SHOW GLOBAL VARIABLES`、`SHOW GLOBAL STATUS WHERE Variable_name IN ('Threads_connected','Max_used_connections','Innodb_buffer_pool_pages_data','Innodb_buffer_pool_pages_total')`。
- 核对实际数据库规模与并发上限：`SELECT COUNT(*) FROM information_schema.schemata`、`SELECT COUNT(*) FROM information_schema.tables`、PHP-FPM 配置中的 `pm.max_children` 和 `SHOW GLOBAL STATUS LIKE 'Max_used_connections'`。不要只按宝塔预设档位或连接数猜测配置。
- 若实例运行期间 RSS 持续增长并接近物理内存上限，应先降低高风险参数并收敛连接上限；重启只能暂时释放内存，不能替代参数收敛与根因排查。计划内重启应安排在低峰维护窗口。

### 历史 OOM 日志样例（2026-05-31）

```shell
$ systemctl status mysql
× mysqld.service - LSB: start and stop MySQL
     Loaded: loaded (/etc/init.d/mysqld; generated)
     Active: failed (Result: oom-kill) since Sun 2026-05-31 21:51:50 CST; 10h ago
   Duration: 1d 13h 30min 39.896s
       Docs: man:systemd-sysv-generator(8)
    Process: 538556 ExecStart=/etc/init.d/mysqld start (code=exited, status=0/SUCCESS)
    Process: 848594 ExecStop=/etc/init.d/mysqld stop (code=exited, status=1/FAILURE)
        CPU: 2d 2h 17min 3.278s

May 30 08:20:51 s5 systemd[1]: Starting mysqld.service - LSB: start and stop MySQL...
May 30 08:21:04 s5 mysqld[538556]: Starting MySQL............. *
May 30 08:21:04 s5 systemd[1]: Started mysqld.service - LSB: start and stop MySQL.
May 31 21:51:44 s5 systemd[1]: mysqld.service: A process of this unit has been killed by the OOM killer.
May 31 21:51:49 s5 mysqld[538570]: /www/server/mysql/bin/mysqld_safe: line 199: 539161 Killed                  env MYSQLD_PARENT_PID=538570 nohup /www/server/mysql/bin/mysqld --defaults-file=/etc/my.cnf --basedir=/www/server/mysql -->
May 31 21:51:50 s5 mysqld[848594]: Shutting down MySQL..... * The server quit without updating PID file (/www/server/data/s5.pid).
May 31 21:51:50 s5 systemd[1]: mysqld.service: Control process exited, code=exited, status=1/FAILURE
May 31 21:51:50 s5 systemd[1]: mysqld.service: Failed with result 'oom-kill'.
May 31 21:51:50 s5 systemd[1]: mysqld.service: Consumed 2d 2h 17min 3.278s CPU time, 69.5G memory peak, 9.1G memory swap peak.
```

更多错误日志的排查需要查看 MySQL 错误日志（路径由 `log-error` 配置决定，宝塔环境通常位于 `/www/server/data/`）。

## 数据库连接数问题

连接数排查：

如果网站数量不多的时候部署网站没有遇到打不开的问题，但是随着服务器上网站的数量增多，一些不完善的模板可能会暴露出潜在的问题，例如数据库查询连接数持续积累而不释放，出现连接数占用异常的情况，甚至导致 mysql 客户端都连不上，例如：

```shell
ERROR 1040(HY000):Too many connections.
```

连接数配置和占用状态查询语句：

```sql
SHOW VARIABLES LIKE 'max_connections';
SHOW STATUS LIKE 'Threads_connected';
SHOW STATUS LIKE 'Threads_running';
SHOW STATUS LIKE 'Max_used_connections';
```

`max_connections` 需按 PHP-FPM 总 `pm.max_children` 与连接占用现状配置。WordPress 默认使用非持久连接，单次请求通常占用一个数据库连接；所有 PHP-FPM 子进程同时处理请求时，连接数约等于活跃子进程数，再叠加定时任务、备份和管理连接。该实例 PHP-FPM 的 `pm.max_children = 200`，`max_connections = 500` 可提供约 2.5 倍余量；若 `Max_used_connections` 接近上限或出现 `Too many connections`，应先排查模板或插件是否占用连接不释放、是否存在慢查询，再评估同时提高 PHP-FPM 并发与连接上限，并重新核算内存预算。

## mysqld socket 丢失与重复启动防护

现象：WordPress 与 `mysql -hlocalhost` 连接全部失败，报错类似 `ERROR 2002 (HY000): Can't connect to local MySQL server through socket '/tmp/mysql.sock' (2)`，但 `ss -ltnp | grep 3306` 显示 `mysqld` 仍监听 TCP 3306，且 `/tmp/mysql.sock` 不存在；此时使用 TCP 的 `mysql -h127.0.0.1` 可能仍可连接。PHP 与备份脚本通常采用 `localhost` 连接，连接失败会导致站点不可用和数据库备份失败。

原因通常是主机名变更后 pid 文件名不一致：init 脚本和 `mysqld_safe` 按当前主机名查找 `<current-hostname>.pid`，而旧实例的 pid 文件仍为 `<old-hostname>.pid`，启动脚本因此认为实例未运行，重复拉起第二个 `mysqld`；第二个实例在启动过程中删除 `/tmp/mysql.sock`，随后因 InnoDB 锁冲突退出，原实例继续运行但 socket 路径已不存在。

处置与防护：

- 在 `/etc/my.cnf` 的 `[mysqld]` 中固定 `pid-file` 与 `log-error` 为不随主机名变化的常量路径，例如 `pid-file = /www/server/data/mysqld.pid`、`log-error = /www/server/data/mysqld.err`；关键是配置文件、运行实例与启动脚本使用同一路径。
- 在 `/etc/init.d/mysqld` 的 `start` 分支入口增加检查：pid 文件存在、对应 pid 存活且 `/proc/<pid>/comm` 为 `mysqld` 时直接返回“MySQL is already running”，不再启动新的 `mysqld_safe`。该实例已加入此检查，并验证实例运行中执行 start 不会拉起重复进程。
- 已出现 socket 丢失时，先确认旧实例进程仍在运行（`ps -ef | grep mysqld`）。若 `systemctl stop mysqld` 因 pid 文件不一致无法停止，可在对应 pid 文件旁创建 `<pid-file>.shutdown` 后向 `mysqld` 发送 `SIGTERM`，等待进程退出且 `mysqld_safe` 不再拉起；随后执行 `systemctl start mysqld`，并检查 `/tmp/mysql.sock`、`mysql -hlocalhost -P3306 -u root -e 'SELECT 1'` 以及 PHP `mysqli` 或站点访问是否恢复。
- 重启后核对 `systemctl status mysqld`、MySQL 错误日志与 `ss -lxp | grep mysql`，确认只有一个实例监听目标 socket 和 3306 端口。

数据库备份脚本会优先解析站点 `wp-config.php` 的 `DB_NAME`，在出现连接失败时报 `DB_CONNECT_FAILED`，不会误报为 `DB_NOT_FOUND`；排查与续跑步骤见[站点备份脚本说明](backup_sites/README.get_site_pkgs.md#故障排查与失败续跑)。

2026-12-17 全量备份中的大量 `DB_NOT_FOUND` 来自旧脚本未解析 `wp-config.php` 的 `DB_NAME`（旧站点的 `wordpress` 目录为符号链接，数据库按解析后的真实目录名命名），并非 OOM 或数据库连接中断导致；完整证据与修复说明见[备份设计说明](backup_sites/DESIGN.backup_sites.md#2026-12-17-全量备份故障复盘)。

## 关联文档

- [服务器环境配置流程和迁移指南](Readme@服务器环境配置流程和迁移指南.md)：MySQL 日常配置、服务器初始化与迁移流程。
- [站点备份脚本说明](backup_sites/README.get_site_pkgs.md)：备份脚本错误码、故障排查与失败续跑。
- [备份设计说明](backup_sites/DESIGN.backup_sites.md)：备份实现设计与 2026-12-17 全量备份故障复盘。
