[toc]

## 概述

`remove_wp_sites.py` 用于在本机宝塔环境批量移除指定域名对应的站点、数据库、面板记录与残留配置。它通过 `/usr/bin/btpython` 单进程调用宝塔内部 `panelSite.DeleteSite(multiple=1)` 清理面板记录与站点配置，统一重载一次 Web 服务，再对站点目录删除和 `DROP DATABASE` 做有界并行；同时提供逐站进度、心跳、周期汇总、持久状态、只读对账与中断续跑。

本脚本是批量站点移除的推荐入口。旧入口 [remove_wp_sites.sh](remove_wp_sites.sh) 继续保留原样，仅用于兼容旧流程，不自动替换或停用；是否切换入口由使用者另行决定。旧脚本的批量删除仍存在每站启动一次 `btcli` 与逐站重载、MySQL 参数被局部变量遮蔽、仅按退出码统计成功、残留文件未清理等问题，新脚本不继承这些问题。

## 适用范围与前置条件

- 仅适用于本机 Linux 宝塔环境，通过 `/usr/bin/btpython` 运行；依赖宝塔面板内部模块 `public`、`panelSite` 与 `database`，面板版本升级后需复核接口行为。
- 需要 root 权限；`mysql` 客户端、`nginx` 与 `chattr` 命令需可用；缺少 `chattr` 时记录警告，但遇到不可变属性文件导致删除失败时按失败处理。
- 输入名单每行一个域名，支持 UTF-8(BOM)、CRLF、空行与 `#` 注释行；域名统一转小写并按安全字符集校验，重复项去重并记录警告，非法行在预检阶段报错退出。
- 脚本不会备份数据库或站点目录；执行前应自行确认目标清单、新目标验收结果与必要的备份，先运行 `--dry-run` 核对计划。
- 脚本不修改 DNS、CDN、反代路由和上层目录，不删除 FTP 账号、其他站点或其他数据库。

## 删除范围

每个待删站点按以下范围清理并逐项校验，全部项目均完成才记为成功。

- 站点顶层目录：项目根目录下 `<root>/<owner>/<domain>` 整个目录(包含 `wordpress` 与嵌套子目录)，不是只删除面板记录的 `wordpress` 子目录。
- 数据库：精确名为 `<owner>_<domain>` 的数据库，通过 `DROP DATABASE IF EXISTS` 删除并复查不存在；同时清理面板中与该名称完全一致的同名数据库记录(若存在)，不按模糊匹配删除其他数据库。
- 面板站点记录：通过 `panelSite.DeleteSite(multiple=1)` 删除站点、域名绑定与面板站点记录，参数固定 `path=0`、`database=0`、`ftp=0`，避免触发面板回收站移动目录或删除非预期数据库/FTP。
- 面板配置与残留：主 vhost(nginx/apache)、rewrite、extension、open_basedir、proxy/redirect/dir_auth、SSL 证书目录、openlitespeed 相关配置，以及 `.conf.bak`、`well-known/<domain>.conf` 等已知残留。
- 日志与状态标记：`/www/wwwlogs/<domain>.log`、`/www/wwwlogs/<domain>.error.log` 与 `<domain>-*.log`；建立站点状态目录中的 `<domain>.done`、`<domain>.failed` 标记(默认检查 `/srv/uploads/uploader/recovery/baota_site_create_status` 与输入文件同级的 `baota_site_create_status`，可用 `--create-state-dir` 重复指定)。
- 不删除站点所在的 `<owner>` 上层目录；不删除站点目录之外的文件与数据库。

## 命令与参数

### 入口

```bash
/usr/bin/btpython /path/to/remove_wp_sites.py -s /path/to/sites.txt [options]
```

旧脚本兼容参数保留：`-r/--project-root`、`-s/--site-list-file`、`-H/--db-host`、`-P/--db-port`、`-u/--db-user`、`-p/--db-password`、`-v/--verbose`、`--dry-run`。`-p` 省略参数值时交互输入密码，密码通过子进程环境变量 `MYSQL_PWD` 传递，不进入命令行参数与日志。

### 工作模式与选项

| 选项 | 默认值 | 说明 |
| --- | --- | --- |
| `-s, --site-list-file <file>` | 必填 | 待移除域名列表；每行一个域名 |
| `-r, --project-root <dir>` | 可重复，默认 `/www/wwwroot` 与 `/wwwdata/wwwroot` | 项目根目录；只在存在的根目录下扫描 |
| `-H, --db-host <host>` | 不指定时使用 mysql 客户端默认配置 | MySQL 主机 |
| `-P, --db-port <port>` | 不指定时使用 mysql 客户端默认配置 | MySQL 端口 |
| `-u, --db-user <user>` | 不指定时使用 mysql 客户端默认配置 | MySQL 用户 |
| `-p, --db-password [pass]` | 不指定时使用 mysql 客户端默认配置 | MySQL 密码；不带参数值时交互输入 |
| `-j, --jobs <n>` | `4` | 目录删除、数据库删除与残留清理的并行 worker 数，范围 1-64 |
| `--only <domain,...>` | 不限制 | 只处理指定域名，用于冒烟或定向清理；必须包含在名单中 |
| `--dry-run, -n` | 关 | 只读预检并输出计划 TSV 到 stdout，不删除、不创建状态或日志目录；存在冲突返回 `1` |
| `--report` | 关 | 只读对账，输出每站状态 TSV 到 stdout、汇总到 stderr；不写任何文件 |
| `--state-dir <dir>` | `<输入文件目录>/remove_wp_sites_state` | 单写者锁、逐站状态 JSON 目录 |
| `--log-dir <dir>` | `<输入文件目录>/remove_wp_sites_logs_<时间戳>` | 本次运行的逐站日志、逐项结果与最终结果 TSV 目录 |
| `--results <file>` | `<日志目录>/results.tsv` | 最终结果 TSV 路径 |
| `--create-state-dir <dir>` | 可重复；默认见删除范围 | 清理 `<domain>.done/.failed` 状态标记的目录 |
| `--progress-interval <sec>` | `30` | 周期进度汇总间隔，范围 1-3600 |
| `--heartbeat-interval <sec>` | `30` | 长项心跳间隔，范围 1-3600 |
| `--quiet` | 关 | 只输出错误、警告与最终汇总 |
| `--verbose, -v` | 关 | 输出调试信息与子进程原始输出摘要 |
| `-h, --help` | — | 打印用法、默认值与示例 |

`--quiet` 与 `--verbose` 互斥；`--dry-run` 与 `--report` 互斥。

### 核心示例

```bash
# 只读预览待删除站点、数据库与残留
/usr/bin/btpython /path/to/remove_wp_sites.py -s /path/to/old_sites.txt --dry-run

# 正式批量删除，默认 4 个清理 worker
/usr/bin/btpython /path/to/remove_wp_sites.py -s /path/to/old_sites.txt

# 指定数据库连接参数、并发与日志目录
/usr/bin/btpython /path/to/remove_wp_sites.py -s /path/to/old_sites.txt \
  -H 127.0.0.1 -u root --jobs 8 --log-dir /path/to/logs

# 只读核对状态与现存残留
/usr/bin/btpython /path/to/remove_wp_sites.py -s /path/to/old_sites.txt --report
```

## 处理流程

```mermaid
flowchart TD
    A["解析名单与参数"] --> B["只读预检: 面板站点/项目目录/数据库/残留/历史状态"]
    B -->|"冲突或非法输入"| X["报告并退出, 不执行删除"]
    B -->|"只有跳过项"| S["输出汇总并退出"]
    B --> C["获取状态目录单写者锁"]
    C --> D["阶段一: 串行调用 panelSite.DeleteSite(multiple=1)<br/>清理面板记录与配置文件"]
    D --> E["nginx -t 并统一重载一次"]
    E -->|"校验或重载失败"| Y["中止后续清理, 记录失败供续跑"]
    E --> F["阶段二: 有界并行 worker<br/>删除站点目录 / DROP DATABASE / 清理日志与状态标记"]
    F --> G["阶段三: 复查面板/数据库/目录残留<br/>写入逐站状态与结果快照"]
    G --> H["输出汇总、失败清单与续跑命令"]
```

### 预检与身份解析

- 一次扫描全部项目根目录的两层结构，建立 `域名 -> (owner, 站点目录)` 索引，不再逐站点、逐根目录重复 `find`。
- 一次读取面板站点列表与 MySQL 数据库列表；对每个域名按文件系统目录、面板站点路径与数据库名反推 `owner` 与 `<owner>_<domain>`。
- 同一域名在多个根目录或不同 owner 下冲突、面板路径不在对应站点顶层目录内、状态文件损坏或身份字段不一致时，记为冲突并在任何删除前中止。
- `--dry-run` 输出计划 TSV(域名、owner、站点目录、数据库、面板站点 ID、现存对象与残留数、动作、问题)；`--report` 输出只读对账 TSV，`report_status` 取值为 `present`、`residual_only`、`removed`、`not_found` 或 `conflict`，并附带状态文件结论。

### 阶段一：面板清理与统一重载

- 待处理站点逐站调用 `panelSite.DeleteSite(multiple=1)`，仅清理面板记录、域名绑定、vhost、rewrite、extension、证书目录等；不调用每站 `serviceReload()`。
- 随后显式清理面板配置残留路径(含 `.conf.bak`、`well-known/<domain>.conf`、未清的 extension/cert 等)并校验补缺。
- 所有站点面板清理结束后执行一次 `nginx -t`，通过后调用面板服务重载；校验或重载失败时中止阶段二，未完成的站点记为失败，修复后重跑即可续跑。
- 单个站点面板删除失败时保留其站点目录与数据库，不进入阶段二，避免产生面板记录仍存在但文件/数据库已删除的半残状态。

### 阶段二：并行清理与逐站校验

- 固定 `--jobs` 个 worker 从共享队列领取站点，稳定标识为 `[worker k/N]`，任务序号为本次待处理队列顺序 `[任务 i/N]`。
- 每个 worker 顺序执行：`chattr -R -ia` 后 `rm -rf --` 删除站点顶层目录并校验不存在；执行 `DROP DATABASE IF EXISTS` 与存在性复查；删除日志与状态标记；校验残留路径全部清除。
- 每个 worker 通过独立进程组启动外部命令并登记 PID；进度心跳显示当前 worker、任务、阶段与已用时间。
- 阶段三再次查询数据库列表与面板站点列表，确认成功站点没有数据库或面板记录残留；发现残留时把对应站点改记为失败并写出清单。

### 状态、对账与中断续跑

- 状态目录由 `flock` 单写者锁保护；逐站状态以 `<state-dir>/sites/<domain>.json` 原子写入，字段包含域名、owner、站点目录、数据库、面板站点 ID、运行标识、状态(`running`/`success`/`failed`/`interrupted`)、阶段、备注、时间与日志/结果路径。
- 逐站结果先原子写入 `<log-dir>/results.d/<domain>.tsv`，再原子切换状态文件，最后重建 `<log-dir>/results.tsv`；中断或崩溃后可由状态与结果对账。
- 重跑同一命令时先对账：状态为 `success`、身份字段与当前推导一致且三类对象与残留均不存在的站点跳过并记为 `skipped:already_removed`；状态为 `failed`/`interrupted`/过期 `running` 的站点继续处理；状态为 `success` 但仍有残留时按冲突中止，避免误删重建后的新站点；无任何现存对象且无状态的站点记为 `skipped:not_found`。
- 收到 `SIGINT`/`SIGTERM` 时停止派发新任务，阶段二向在途子进程组发送 `SIGTERM` 并在超时后升级 `SIGKILL`，在途站点记为 `interrupted`，已完成结果与状态保留；退出码为 `130`/`143`。不提供暂停；需要中止时停止后用同一命令续跑剩余项。
- 不提供强制覆盖已完成状态的开关；状态冲突需人工核对或改用新的状态目录。

## 可观测性与日志

- 进度、心跳、逐站事件、警告与错误写 stderr；`--dry-run`/`--report` 的结果 TSV 写 stdout，保持可管道化。
- 默认标准级别输出开始计划(输入总数、去重后数量、待删除/跳过/冲突、并发数、面板与数据库统计)、阶段边界、逐站完成行、每 30 秒周期进度(完成比例、成功/失败/跳过/中断/活动数、最近窗口速率与样本足够时的估算 ETA，否则标注未知)、长项心跳与结束汇总。
- 结束汇总包含总耗时、成功/失败/跳过/未处理/中断数量、平均速率、实际并发峰值、面板耗时、清理阶段耗时、Web 重载结果、失败站点与原因、日志/状态/结果路径及不含密码的续跑命令。
- 逐站日志写入 `<log-dir>/<domain>.log`，记录命令、阶段、耗时与失败输出；日志目录持久保留。`--quiet` 仅保留错误/警告与最终汇总；`--verbose` 额外输出调试信息与带 worker/任务前缀的子进程输出。
- 非 TTY、重定向与管道场景只输出完整行，不使用动态刷新或 ANSI 控制序列。

## 退出码

- `0`：全部站点成功、已完成跳过或确认为不存在；Web 重载成功。
- `1`：存在失败、冲突、未处理项、校验失败或 Web 重载失败。
- `2`：参数、输入文件、面板环境或数据库连接预检错误。
- `130`/`143`：收到 `SIGINT`/`SIGTERM` 中断。

## 方案对比与取舍

| 方式 | 做法 | 效率与风险 | 结论 |
| --- | --- | --- | --- |
| 现有 `btcli site del` 串行 | 每站启动一次 `btcli`，`yes` 回答交互确认 | 本机实测仅 `btcli site show` 启动约 0.73 秒，`btcli site add` 约 0.64 秒；每站默认重载一次 Web 服务；批量时有重载风暴与面板并发写风险；只清面板记录时数据库绕过宝塔的情况清不干净 | 旧脚本保留但不再作为大批量推荐 |
| 纯 Bash 并行 `mysql + btcli` | `xargs`/GNU parallel 并发执行旧命令 | 实现较小，但 `btcli` 启动与逐站重载仍存在，大量并发调用面板有 SQLite/JSON 配置竞争风险，进度与失败归属难做 | 不采用 |
| `btpython` 单进程批量面板清理 + 有界并行清理(选用) | 调用 `panelSite.DeleteSite(multiple=1)` 串行清面板记录，统一重载一次；目录与数据库清理用有界 worker 并行 | 复用官方 `DeleteSite` 逻辑，避免每站进程启动与重载；目录删除与 `DROP DATABASE` 是主要耗时，可并行；支持持久状态、进度与续跑；依赖宝塔内部接口 | 采用 |
| 直接写 nginx 配置与面板 SQLite | 绕过 `panelSite` 直接删文件和数据库表 | 速度最快但容易漏掉域名绑定、证书目录、面板索引与内建钩子，面板版本升级后更易冲突 | 不采用 |

旧脚本额外缺陷：`parse_args` 中 `local` 变量遮蔽 MySQL 连接参数；`if ((verbose))` 未调用函数导致日志开关异常；成功计数依赖 `btcli` 退出码；每站每根目录重复 `find`；`yes | btcli` 配合默认 `path=1` 在回收站开启时可能把目录移入回收站而非真正删除；未校验输入域名，未清理日志、`.conf.bak`、`well-known` 与状态标记。新脚本逐项修正这些问题。

## 测试与验收

- 使用隔离临时目录与假面板/假数据库后端验证：输入解析、预检身份解析与冲突、dry-run 与 report 只读、完整删除流程与面板调用参数、残留清理与校验、单写者锁、失败后重跑续跑、已完成跳过、状态冲突中止、Web 重载失败中止、并发 worker 日志归属与结果快照、进度与心跳输出、最终校验失败回写与中断后续跑。
- 验证过程不调用真实面板删除接口，不操作本机现有站点与数据库；只读 dry-run/report 使用合成不存在域名验证真实 btpython/mysql 入口。
- 静态检查运行 `ruff check` 与 `ruff format --check`；单元测试使用 `python3 -X utf8 -m unittest discover -s wp/woocommerce/woo_df/sh/tests -p "test_remove_wp_sites.py" -v`。
- 上线前先在一台服务器上对 1-2 个测试站点执行 `--dry-run` 与正式清理，再用 `--report` 核对无残留，最后再执行全量清单。
