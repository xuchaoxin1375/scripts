#!/bin/bash
# shellcheck disable=SC2317,SC2329 # 这些函数会被 export -f 后由 GNU parallel 或 trap 间接调用
# 脚本功能和设计
# 脚本支持多个选项,满足备份指定网站(可通过网站白名单文件来指定备份哪些网站),也可以指定工作目录及其下面的需要参与备份的目录名(可能是网站所属人员的名字代号或拼写)来备份某个人员的站点;
# 未指定任何过滤条件(或使用 -U auto)时,自动计算源目录下全部有效用户目录(至少包含一个含 wp-content 的 wordpress 站点目录的一级目录)并扫描其站点.
# 无论是哪种方式,基本思路是指定的任务通过计算直接或间接(比如find扫描指定目录下的所有网站)得到需要执行打包备份的网站根目录路径列表,然后遍历这些路径调用一个网站打包函数完整站点备份;并且可选的,允许同时对多个网站进行备份.
# 如果本机磁盘空间紧张,可以使用 -I 考虑即时传输备份方案(打包后立刻传输到备份服务器并根据传输结果处理本机包,要求配置ssh免密);
# 即时传输模式下,如果启用状态标记(默认启用),备份并传输成功后会在标记目录创建对应用户/包名的标记文件,便于中断后恢复判断.
# 日志方案:可通过 --log 指定 CSV 进度日志文件,记录时间,用户,域名,模式,状态,包路径,失败错误码与失败原因;并发写入使用 flock 加锁(系统无 flock 时退化为直接追加).
# 进度输出:计划阶段输出站点与包任务统计;运行期间各站点日志在并行上限>1且待执行站点>1时带 [#任务序号/任务总数 用户/域名] 前缀,否则仅带 [用户/域名],并输出阶段开始/完成行;每完成一个站点输出累计[进度]行;即时传输成功时输出包大小、上传耗时与平均速度;结束时输出成功/失败/跳过统计、失败原因汇总、失败站点列表(含错误码与原因)、总耗时、平均速率与传输统计.
# 终端显示:重点行适量使用图标(📦站点开始、✅完成、❌错误、⚠️警告、📋汇总标题)和 ANSI 颜色(仅在标准输出为终端且未设置 NO_COLOR、TERM=dumb 时启用);重定向/管道及 CSV 日志不输出颜色转义.
# 传输并行说明:即时传输模式下各站点工作进程独立执行 rsync 上传,多流共享同一 SSH 连接和链路带宽;汇总中的单流加权平均速度与按并行执行耗时折算的聚合吞吐口径不同,单流速度不直接相加为带宽.
# 标记文件方案:标记文件按用户隔离存放在 $STATUS_TAG_DIR/<username>/<包名>,只在即时传输模式下生效;普通备份以目标包是否存在判断是否完成.
#
# ===========
# 注意事项:
# export 让并发子进程能够访问相关变量🎈
#
# 0.执行此脚本时建议暂停服务器网站的服务(比如暂停nginx服务,防止备份过程中文件发生变化而导致tar过程出现错误或不一致);
# 建议白天执行备份任务,降低应为服务器暂停而导致的丢单损失
# 1.此脚本主要用于处理历史遗留的备份问题,专门为没有压缩包而只有站点各目录和对应的活跃数据库情况下进行备份
# (备份文件的格式(结构)保持我们惯例的站点压缩包结构,比如domain.com.zst,以及对应网站的domain.com.sql.zst)
# 2.关于数据库文件备份和导出,建议配置免密登录,不仅更安全,代码也更加简单(免密登录mysql配置方案有许多,自行查阅资料配置)
# 3.完整性检查:备份完后可以运行一段批量检查文件完整性检查的代码,防止某些文件压缩过程中出错(尤其是被意外终止脚本的情况)
# 4.线程数不要开太高,虽然服务器核心很多,但是tar和zstd算法容易打满磁盘IO,备份速度的主要瓶颈不在cpu而在于磁盘上!
VERSION_UTILS=20261218.2033

SRC_ROOT="/www/wwwroot"
DEST_ROOT="/srv/uploads/uploader/files" # 备份文件存储目录
SITE_ROOT=""                            # 单个站点备份
EXPORT_AS_NAME=""                       # 与 --site 配合的新导出名称
declare -a RENAME_SPECS=()              # --rename 旧域名=新域名 规格列表
RENAME_MAP_FILE=""                      # 改名映射文件(供并行子进程查询)
DRY_RUN=0
FORCE=0
PARALLEL_JOBS=4      #不要过多
ZSTD_THREADS=1       # 每个zstd进程使用的线程数,避免与并行任务叠加后占满CPU
LOCK_WAIT_SECONDS=60 # 并发站点锁等待秒数

# 并发子进程内部需要访问的变量
LOG_FILE=""    # 备份进度日志文件路径(可选,建议加锁机制)
FILTER_USER="" # 仅备份指定人员的站点.
MINDEPTH=2
MAXDEPTH=3
VALID_USERS=""
VALID_USERS_AUTO=0 # 1 表示当前用户列表由源目录自动计算得到
LIST_VALID_USERS=0 # 1 表示仅列出自动计算出的有效用户目录后退出
WHITELIST_SITE=""
STATUS_TAG_DIR=""
ENABLE_TAG=true
MODE="full"       # db,dir,full.分别表示:仅备份数据库,仅备份文件,还是两者都备份(默认)
IMMEDIATELY=false # 网站文件导出后立即传输到备份服务器并删除本机包
HOSTNAME=$(hostname)
# mysql链接参数
declare -a MYSQL_ARGS=()
MYSQL_HOST="localhost"
MYSQL_PORT="3306"
MYSQL_USER="root"
MYSQL_PASS=""

# 传输相关参数
REMOTE_USER="root"
REMOTE_HOST=""
REMOTE_PORT="22"
REMOTE_ADMINER_NAME=""
REMOTE_PATH_BASE=""
# 统计量:本轮运行扫描并备份所有匹配的站点(数量)
SITE_COUNT=0
SITE_EXISTING=0
SITE_TO_BACKUP=0
# 计划阶段的包任务数量
DIR_TASKS=0
DB_TASKS=0
DIR_SKIPPED=0
DB_SKIPPED=0

# 运行进度统计状态(由并行工作进程在 flock 保护下累计)
PROGRESS_STATE_FILE=""
PROGRESS_FAILED_FILE=""
PROGRESS_LOCK_FILE=""
RUN_TOTAL=0
SCRIPT_START_EPOCH=0
RUN_START_MS=0
RUN_END_MS=0
SITE_TAR_WARNINGS=0
# 运行期站点日志前缀(工作进程内设置),进度行保持原有 [进度] 格式
CURRENT_TASK_PREFIX=""
# 1 表示并行上限与待执行站点数均大于 1，此时站点日志显示任务序号/总数
TASK_SEQUENCE_ENABLED=0
# 单个站点工作进程内累计的传输统计，站点完成时并入进度状态文件
SITE_TRANSFER_FILES=0
SITE_TRANSFER_FAILED=0
SITE_TRANSFER_BYTES=0
SITE_TRANSFER_MS=0
# 当前包/站点的失败错误码与原因(由各工作进程维护)
LAST_ERROR_CODE=""
LAST_ERROR_DETAIL=""
SITE_PROGRESS_ERROR_CODE=""
SITE_PROGRESS_ERROR_DETAIL=""
VERIFY_FAILURE_REASON=""
RSYNC_FAILURE_REASON=""
LOG_HAS_ERROR_COLUMNS=0
# 1 表示终端交互输出启用 ANSI 颜色；由主进程按标准输出是否为终端决定并传给工作进程
LOG_COLOR=0

# 严格模式开关
STRICT_MODE="false"
WORK_TMP_DIR=""
SITE_LIST_RAW=""
SITE_LIST_FILE=""
JOBS_FILE=""

die() {
	echo "错误: $*" >&2
	exit 2
}

show_help() {
	local remote_path_default="${REMOTE_PATH_BASE:-/www/wwwroot/<adminer>/<hostname>}"
	cat <<EOF

站点批量备份脚本.

version: $VERSION_UTILS
运行期间各站点日志在并行上限 >1 且待执行站点多于 1 个时带 [#任务序号/任务总数 用户/域名] 前缀(用于在并发输出中定位所属工作进程与站点)，否则仅带 [用户/域名]；并按站点输出打包、压缩、校验、数据库探测与导出、上传等阶段的开始/完成行；重点行适量使用图标(📦站点开始、✅完成、❌错误、⚠️警告、📋汇总标题)，标准输出为终端时自动使用 ANSI 颜色(设置 NO_COLOR 或 TERM=dumb 可关闭)，重定向/管道不输出颜色转义。每完成一个站点输出以 >>> 和 <<< 包裹的累计[进度]行，失败站点附带错误码。即时传输成功时输出包大小、上传耗时与平均速度。结束时输出成功/失败/跳过统计、失败原因汇总、失败站点列表(含错误码与原因)、打包变更告警、总耗时、平均速率与传输统计(成功包数、总大小、失败次数、单流加权平均速度及按并行执行耗时折算的聚合吞吐)。多流并行上传共享链路带宽，单流速度不直接相加为链路带宽。
常见错误码: DB_NOT_FOUND(未找到可用数据库)、DB_CONNECT_FAILED(数据库连接失败)、DB_ACCESS_DENIED(数据库访问被拒绝)、DB_PROBE_FAILED(数据库探测失败)、DB_DUMP_FAILED(数据库导出失败)、DIR_TAR_FAILED(目录打包失败)等,完整列表见 README.get_site_pkgs.md。
数据库备份优先静态解析站点 wp-config.php 的 DB_NAME(支持字面量及 basename(dirname(__FILE__))/basename(__DIR__)),无法解析时回退尝试 <username>_<domain>、<domain>、www.<domain>。
打包期间文件发生变更且 tar 仅返回非致命告警(退出码 1)时按成功处理，并统计告警次数。

用法：$0 [选项]
-s, --src <src_root>     项目目录:网站根目录所在总目录 (默认：$SRC_ROOT)
-d, --dest <dest_root>   备份存储基础目录 (默认：$DEST_ROOT)
-m, --mode <mode>        备份模式，dir表示仅备份文件，db表示仅备份数据库，full表示同时备份文件和数据库 (默认：$MODE)
-u, --user <username>    仅备份指定人员的站点(人员专属目录名，通常是人名拼音缩写),从而仅备份指定用户的网站目录下的站点
-U, --valid-users <file|auto> 白名单文件,指定需要处理的人员目录名列表(每行一个,支持#或;注释);
                         值为 auto 时自动计算 $SRC_ROOT 下全部有效用户目录
                         (一级目录内至少包含一个带 wp-content 目录的 wordpress 站点目录)
    --list-valid-users   仅输出自动计算出的有效用户目录列表(每行一个)后退出,
                         不执行备份、不连接MySQL或SSH、不写入目标或标记目录
-W, --whitelist-site <file> 白名单文件，指定需要处理的网站 (域名) 列表(每行一个,支持#或;注释)
-L, --mindepth <n>       find 扫描的最小深度(相对于人员目录,默认：$MINDEPTH)
-M, --maxdepth <n>       find 扫描的最大深度(相对于人员目录,默认：$MAXDEPTH)
--site, --domain <site_name or domain> 备份指定的单个网站(指定域名(网站名),而不是网站根目录)
                         不指定 -u/-U/-W/--site/--rename 时自动计算源目录下全部有效用户目录并扫描其站点.
    --as <new_domain>    与 --site/--domain 配合，将站点导出为新名称:
                         目录包与数据库包改用新名称(如 <new_domain>.zst、<new_domain>.sql.zst)，
                         数据库仍按源站点 wp-config.php 与源域名候选导出，SQL 内容不改写
    --rename <old=new>   可重复指定改名导出映射，仅扫描映射中的旧域名站点并将其导出为新名称;
                         映射中的旧域名充当站点白名单，可与 --as 之外的导出选项组合，
                         但不能与 -u/-U/-W/--site/--as 同时使用

-I, --immediately        目录包或数据库包导出并校验后立即传输到备份服务器并删除本机包(本机磁盘紧张时使用)
    --remote-user <user> 远程服务器SSH登录用户名 (默认：$REMOTE_USER)
    --remote-host <host> 远程服务器SSH登录主机地址 (-I 时必填)
    --remote-port <port> 远程服务器SSH登录端口 (默认：$REMOTE_PORT)
    --remote-adminer <name> 远程存储目录中的管理员目录名(可选)
    --remote-path <path> 远程服务器上的存储路径基础目录 (默认：$remote_path_default)

-D, --dry-run            预览模式，仅显示将执行的操作，不创建目录或连接服务
    --force              强制重新导出，新包校验成功后原子替换已存在的备份(失败保留旧包)
-j, --jobs <n>           并行备份的站点数 (默认：$PARALLEL_JOBS;仅多站点任务时生效)
    --zstd-threads <n>   每个zstd进程使用的线程数 (默认：$ZSTD_THREADS)
-h, --help               显示本帮助信息

--tag-dir                即时备份模式的状态标记文件保存目录
                         (默认：<dest_root>/../bak_status_tags)
-T, --enable-tag <true|false> 是否启用状态标记模式 (默认：$ENABLE_TAG)
                         仅在 -I/--immediately 即时传输模式下生效
-E, --strict-mode        使用 set -euo pipefail 严格模式(调试用)

    --log <file>         备份进度CSV日志文件路径(默认：不记录),不存在的文件会自动创建表头
                         新建日志表头为 time,user,domain,mode,status,package,error_code,error_detail；
                         已有旧 6 列表头文件继续按原格式追加，不写入失败原因列

    --mysql-host <host>  MySQL 主机地址 (默认：$MYSQL_HOST)
    --mysql-port <port>  MySQL 端口 (默认：$MYSQL_PORT)
    --mysql-user <user>  MySQL 用户名 (默认：$MYSQL_USER)
    --mysql-pass <pass>  MySQL 密码 (默认：无;通过 MYSQL_PWD 环境变量传给客户端)

约束:
-u 与 -U 可同时使用(-u 优先); -W/--whitelist-site 不能与 -u/-U 同时使用;
--site/--domain 不能与 -u/-U/-W 同时使用.
--as 必须与 --site/--domain 同时使用, 且不能与 --rename 同时使用.
--rename 不能与 -u/-U/-W/--site/--as 同时使用.
--list-valid-users 不能与 -u/-U/-W/--site/--rename 同时使用, 可配合 -s/-L/-M 使用.
-U 的 auto 为保留值; 若白名单文件本身名为 auto, 请写为 ./auto 或绝对路径.
改名导出只改变输出包名(含数据库包名)与内部 SQL 文件名, 数据库仍从源站点配置导出且不改写 SQL 内容.

示例:
  # 指定 MySQL 主机和端口
  bash $0 --mysql-host 192.168.1.100 --mysql-port 3306

  # 指定 MySQL 用户名和密码
  bash $0 --mysql-user myuser --mysql-pass '<mysql-pass>'

  # 组合使用 MySQL 参数并指定备份存储目录
  bash $0 -d /srv/uploads/uploader/files \\
    --mysql-host localhost --mysql-port 3306 \\
    --mysql-user root --mysql-pass '<mysql-pass>'

  # 用户白名单中仅备份指定用户,并指定 MySQL 用户名和密码
  bash $0 --valid-users valid_users.ini -u xcx --jobs 2 \\
    --mysql-user myuser --mysql-pass '<mysql-pass>'

  # 扫描白名单用户的所有站点,仅备份数据库,最大扫描深度为 2,预览执行计划
  bash $0 -U valid_users.ini -m db -j 4 -M 2 -D

  # 仅列出自动计算出的有效用户目录,供核实后再执行备份
  bash $0 -s /www/wwwroot --list-valid-users

  # 全量迁移: 自动计算全部有效用户目录并预览,无需手工准备 valid_users.ini
  bash $0 -s /www/wwwroot -m full -j 4 -D

  # 显式使用自动用户目录模式
  bash $0 -U auto -m full -j 4

  # 全量备份全部有效用户目录下站点的数据库,强制覆盖旧包并记录 CSV 进度日志
  bash $0 -s /www/wwwroot -d /srv/uploads/uploader/files \\
    -m db --force -j 4 --log /srv/uploads/uploader/files/db_backup_progress.csv

  # 全量重建并即时传输: 打包校验后立即上传到备份服务器并删除本机包(磁盘紧张时建议降低 -j)
  bash $0 -s /www/wwwroot -d /srv/uploads/uploader/files \\
    -m full --force -I -j 2 \\
    --remote-host <backup_server_ip> --remote-path /path/to/backup/<hostname> \\
    --tag-dir /path/to/status_tags/<hostname> \\
    --log /srv/uploads/uploader/files/full_immediate_progress.csv

  # 备份单个站点(按网站名自动搜索站点根目录,可用 -s 指定项目目录,默认 /www/wwwroot)
  bash $0 --site domain.com

  # 将单个站点导出为新名称(目录包与数据库包均改用新名称)
  bash $0 --site example.com --as example.org -m full

  # 批量改名导出(可重复指定映射,仅处理映射中列出的源站点)
  bash $0 --rename example.com=example.org --rename example.net=example.edu -m full

  # 直接指定站点白名单
  bash $0 -m db -j 4 -M 2 -D -W w.txt

  # 按用户即时传输到远程服务器
  bash $0 -u xcx -m db -j 4 -M 2 -I \\
    --remote-host <your_server_b_ip> \\
    --remote-path /www/wwwroot/<adminer>/<hostname>/

EOF
}

require_arg() {
	[[ $# -ge 2 && -n "$2" ]] || die "选项 $1 需要一个非空参数"
}

# 参数解析
parse_args() {
	while [[ $# -gt 0 ]]; do
		case "$1" in
		-s | --src)
			require_arg "$@"
			SRC_ROOT="$2"
			shift 2
			;;
		-d | --dest)
			require_arg "$@"
			DEST_ROOT="$2"
			shift 2
			;;
		-u | --user)
			require_arg "$@"
			FILTER_USER="$2"
			shift 2
			;;
		-U | --valid-users)
			require_arg "$@"
			VALID_USERS="$2"
			shift 2
			;;
		-m | --mode)
			require_arg "$@"
			MODE="$2"
			shift 2
			;;
		--domain | --site)
			require_arg "$@"
			SITE_ROOT="$2"
			shift 2
			;;
		--as)
			require_arg "$@"
			EXPORT_AS_NAME="$2"
			shift 2
			;;
		--rename)
			require_arg "$@"
			RENAME_SPECS+=("$2")
			shift 2
			;;
		-W | --whitelist-site)
			require_arg "$@"
			WHITELIST_SITE="$2"
			shift 2
			;;
		--list-valid-users)
			LIST_VALID_USERS=1
			shift
			;;
		-L | --mindepth)
			require_arg "$@"
			MINDEPTH="$2"
			shift 2
			;;
		-M | --maxdepth)
			require_arg "$@"
			MAXDEPTH="$2"
			shift 2
			;;
		-I | --immediately)
			IMMEDIATELY=true
			shift
			;;
		-D | --dry-run)
			DRY_RUN=1
			shift
			;;
		-j | --jobs)
			require_arg "$@"
			PARALLEL_JOBS="$2"
			shift 2
			;;
		--zstd-threads)
			require_arg "$@"
			ZSTD_THREADS="$2"
			shift 2
			;;
		-h | --help)
			show_help
			exit 0
			;;
		--remote-user)
			require_arg "$@"
			REMOTE_USER="$2"
			shift 2
			;;
		--remote-host)
			require_arg "$@"
			REMOTE_HOST="$2"
			shift 2
			;;
		--remote-port)
			require_arg "$@"
			REMOTE_PORT="$2"
			shift 2
			;;
		--remote-adminer)
			require_arg "$@"
			REMOTE_ADMINER_NAME="$2"
			shift 2
			;;
		--remote-path)
			require_arg "$@"
			REMOTE_PATH_BASE="$2"
			shift 2
			;;
		--mysql-host)
			require_arg "$@"
			MYSQL_HOST="$2"
			shift 2
			;;
		--mysql-port)
			require_arg "$@"
			MYSQL_PORT="$2"
			shift 2
			;;
		--mysql-user)
			require_arg "$@"
			MYSQL_USER="$2"
			shift 2
			;;
		--mysql-pass)
			require_arg "$@"
			MYSQL_PASS="$2"
			shift 2
			;;
		--force)
			FORCE=1
			shift
			;;
		--tag-dir)
			require_arg "$@"
			STATUS_TAG_DIR="$2"
			shift 2
			;;
		-T | --enable-tag)
			require_arg "$@"
			ENABLE_TAG="$2"
			shift 2
			;;
		-E | --strict-mode)
			STRICT_MODE="true"
			shift
			;;
		--log)
			require_arg "$@"
			LOG_FILE="$2"
			shift 2
			;;
		--)
			shift
			break
			;;
		*)
			echo "未知参数: $1" >&2
			show_help >&2
			exit 2
			;;
		esac
	done
	[[ $# -eq 0 ]] || die "存在无法识别的参数: $*"
}

normalize_path() {
	local path="$1"
	while [[ "$path" != "/" && "$path" == */ ]]; do
		path="${path%/}"
	done
	printf '%s' "${path:-/}"
}

# 校验导出新名称: 允许域名样式字符, 禁止路径分隔符与 .. 以免逃逸目标目录
is_valid_export_name() {
	local name="$1"
	[[ -n "$name" ]] || return 1
	[[ "$name" != .* && "$name" != *..* ]] || return 1
	[[ "$name" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]]
}

# 校验 --rename 规格列表并检查重复项
validate_rename_specs() {
	local spec src dst
	local -A seen_src=() seen_dst=()
	for spec in "${RENAME_SPECS[@]}"; do
		[[ "$spec" == *=* ]] || die "--rename 参数格式应为 旧域名=新域名: $spec"
		src="${spec%%=*}"
		dst="${spec#*=}"
		[[ "${dst#*=}" == "$dst" ]] || die "--rename 参数只能包含一个等号: $spec"
		[[ -n "$src" && -n "$dst" ]] || die "--rename 参数中的新旧域名都不能为空: $spec"
		is_valid_export_name "$src" || die "无效的旧站点名: $src"
		is_valid_export_name "$dst" || die "无效的新站点名: $dst"
		[[ "$src" != "$dst" ]] || die "--rename 的新旧域名不能相同: $src"
		[[ -z "${seen_src[$src]:-}" ]] || die "--rename 中旧域名重复: $src"
		[[ -z "${seen_dst[$dst]:-}" ]] || die "--rename 中新域名重复: $dst"
		seen_src["$src"]=1
		seen_dst["$dst"]=1
	done
	return 0
}

validate_config() {
	[[ "$MODE" == "dir" || "$MODE" == "db" || "$MODE" == "full" ]] || die "无效的备份模式: $MODE (可选: dir, db, full)"
	[[ "$PARALLEL_JOBS" =~ ^[1-9][0-9]*$ ]] || die "并行任务数必须是正整数: $PARALLEL_JOBS"
	[[ "$ZSTD_THREADS" =~ ^[0-9]+$ ]] || die "zstd线程数必须是非负整数: $ZSTD_THREADS"
	[[ "$MINDEPTH" =~ ^[0-9]+$ && "$MAXDEPTH" =~ ^[0-9]+$ ]] || die "扫描深度必须是非负整数: mindepth=$MINDEPTH maxdepth=$MAXDEPTH"
	((MINDEPTH <= MAXDEPTH)) || die "mindepth($MINDEPTH) 不能大于 maxdepth($MAXDEPTH)"
	[[ "$ENABLE_TAG" == "true" || "$ENABLE_TAG" == "false" ]] || die "enable-tag 只能是 true 或 false: $ENABLE_TAG"
	if ! [[ "$REMOTE_PORT" =~ ^[0-9]+$ ]] || ((REMOTE_PORT < 1 || REMOTE_PORT > 65535)); then
		die "远程端口无效: $REMOTE_PORT"
	fi
	[[ "$DRY_RUN" == "0" || "$DRY_RUN" == "1" ]] || die "dry-run 状态无效"
	[[ "$FORCE" == "0" || "$FORCE" == "1" ]] || die "force 状态无效"

	SRC_ROOT=$(normalize_path "$SRC_ROOT")
	DEST_ROOT=$(normalize_path "$DEST_ROOT")
	[[ -d "$SRC_ROOT" ]] || die "源目录不存在: $SRC_ROOT"

	if [[ -n "$WHITELIST_SITE" && (-n "$FILTER_USER" || -n "$VALID_USERS") ]]; then
		die "-W/--whitelist-site 不能与 -u/-U 同时使用"
	fi
	if [[ -n "$SITE_ROOT" && (-n "$WHITELIST_SITE" || -n "$FILTER_USER" || -n "$VALID_USERS") ]]; then
		die "--site/--domain 不能与 -u/-U/-W 同时使用"
	fi
	if [[ "$LIST_VALID_USERS" == "1" && (-n "$FILTER_USER" || -n "$VALID_USERS" || -n "$WHITELIST_SITE" || -n "$SITE_ROOT" || ${#RENAME_SPECS[@]} -gt 0) ]]; then
		die "--list-valid-users 不能与 -u/-U/-W/--site/--rename 同时使用"
	fi
	if [[ -n "$EXPORT_AS_NAME" ]]; then
		[[ -n "$SITE_ROOT" ]] || die "--as 需要与 --site/--domain 同时使用"
		[[ ${#RENAME_SPECS[@]} -eq 0 ]] || die "--as 不能与 --rename 同时使用"
		is_valid_export_name "$EXPORT_AS_NAME" || die "无效的新导出名称: $EXPORT_AS_NAME"
		[[ "$EXPORT_AS_NAME" != "$SITE_ROOT" ]] || die "--as 的新导出名称不能与 --site 相同: $EXPORT_AS_NAME"
	fi
	if [[ ${#RENAME_SPECS[@]} -gt 0 ]]; then
		[[ -z "$SITE_ROOT" ]] || die "--rename 不能与 --site/--domain 同时使用"
		[[ -z "$WHITELIST_SITE" ]] || die "--rename 不能与 -W/--whitelist-site 同时使用"
		[[ -z "$FILTER_USER" && -z "$VALID_USERS" ]] || die "--rename 不能与 -u/-U 同时使用"
		validate_rename_specs
	fi

	if [[ "$IMMEDIATELY" == "true" ]]; then
		[[ -n "$REMOTE_HOST" ]] || die "-I/--immediately 需要指定 --remote-host"
		[[ -n "$REMOTE_USER" ]] || die "-I/--immediately 需要指定非空的 --remote-user"
		if [[ -z "$REMOTE_PATH_BASE" ]]; then
			if [[ -n "$REMOTE_ADMINER_NAME" ]]; then
				REMOTE_PATH_BASE="/www/wwwroot/${REMOTE_ADMINER_NAME}/${HOSTNAME}"
			else
				REMOTE_PATH_BASE="/www/wwwroot/${HOSTNAME}"
			fi
		fi
		REMOTE_PATH_BASE=$(normalize_path "$REMOTE_PATH_BASE")
		if [[ "$REMOTE_PATH_BASE" == *"'"* || "$REMOTE_PATH_BASE" == *$'\n'* ]]; then
			die "远程路径不能包含单引号或换行符: $REMOTE_PATH_BASE"
		fi
	else
		if [[ -n "$REMOTE_PATH_BASE" ]]; then
			REMOTE_PATH_BASE=$(normalize_path "$REMOTE_PATH_BASE")
		fi
	fi

	if [[ -z "$STATUS_TAG_DIR" ]]; then
		STATUS_TAG_DIR="${DEST_ROOT}/../bak_status_tags"
	fi
	STATUS_TAG_DIR=$(normalize_path "$STATUS_TAG_DIR")
}

# 移除字符串边缘空白字符
trim() {
	local var="$*"
	# 移除开头空格
	var="${var#"${var%%[![:space:]]*}"}"
	# 移除结尾空格
	var="${var%"${var##*[![:space:]]}"}"
	printf '%s' "$var"
}

# 测试SSH连接是否成功的函数
ssh_test() {
	local host="$1"
	local user="${2:-root}"
	local port="${3:-22}"

	ssh \
		-o BatchMode=yes \
		-o ConnectTimeout=5 \
		-p "$port" \
		"${user}@${host}" exit

	local status=$?

	if [ $status -eq 0 ]; then
		echo "✅ SSH connection success: ${user}@${host}:${port}"
	else
		echo "❌ SSH connection failed: ${user}@${host}:${port}"
	fi

	return $status
}

#Function: isCommandInstalled()
#
#Brief: Checks if a command or a package is installed, by trying to run it
#
#Argument 1($1): command to test if it's installed
#Usage example :
#  if ! isCommandInstalled ls ; then echo "You can install it with \"sudo dnf install tree\""; fi
isCommandInstalled() {
	if [ $# -ne 1 ]; then
		echo "Invalid number of parameters provided" >&2
		return 1
	fi
	if ! command -v "$1" &>/dev/null; then
		echo "$1 is not installed" >&2
		return 1
	fi
	return 0
}

# 定义日志函数
# 根据标准输出是否终端决定是否启用 ANSI 颜色；颜色仅影响终端显示，不写入 CSV 日志。
# GNU parallel 工作进程的标准输出经由管道缓冲，因此由主进程判定后通过 LOG_COLOR 传入。
init_log_color() {
	LOG_COLOR=0
	if [[ -t 1 && -z "${NO_COLOR:-}" && "${TERM:-dumb}" != "dumb" ]]; then
		LOG_COLOR=1
	fi
	return 0
}

# 输出日志行；工作进程内的站点日志在并行执行时自动带 [#任务序号/任务总数 用户/域名] 前缀，
# 单进程或单站点时仅带 [用户/域名]；错误/警告行补充图标，重点行在交互终端着色；全局进度行(>>> 开头)保持原文本格式。
log() {
	local message="$1"
	local dt task_prefix="" style_prefix="" style_suffix=""
	local c_reset="" c_cyan="" c_bold_red="" c_yellow="" c_green="" c_bold_cyan="" c_dim=""
	printf -v dt '%(%Y-%m-%d--%H:%M:%S)T' -1
	case "$message" in
	错误*) message="❌ ${message}" ;;
	警告*) message="⚠️ ${message}" ;;
	esac
	if [[ -n "${CURRENT_TASK_PREFIX:-}" && "$message" != ">>> "* ]]; then
		task_prefix="[${CURRENT_TASK_PREFIX}]"
	fi
	if [[ "${LOG_COLOR:-0}" == "1" ]]; then
		c_reset=$'\e[0m'
		c_cyan=$'\e[36m'
		c_bold_red=$'\e[1;31m'
		c_yellow=$'\e[33m'
		c_green=$'\e[32m'
		c_bold_cyan=$'\e[1;36m'
		c_dim=$'\e[2m'
		if [[ -n "$task_prefix" ]]; then
			task_prefix="${c_cyan}${task_prefix}${c_reset}"
		fi
		case "$message" in
		❌* | 错误*) style_prefix="$c_bold_red" ;;
		⚠️* | 警告*) style_prefix="$c_yellow" ;;
		✅* | 阶段*完成:*) style_prefix="$c_green" ;;
		📦* | 阶段*开始:*) style_prefix="$c_cyan" ;;
		">>> "* | 📋* | "====="*) style_prefix="$c_bold_cyan" ;;
		"[跳过"*) style_prefix="$c_dim" ;;
		传输统计:* | 传输速度:*) style_prefix="$c_cyan" ;;
		esac
		if [[ -n "$style_prefix" ]]; then
			style_suffix="$c_reset"
		fi
	fi
	if [[ -n "$task_prefix" ]]; then
		message="${task_prefix} ${style_prefix}${message}${style_suffix}"
	else
		message="${style_prefix}${message}${style_suffix}"
	fi
	echo "[$dt] $message"
}

# 输出带阶段名的站点日志，参数: 阶段名 详情
log_stage() {
	local stage="$1"
	local detail="$2"
	log "阶段[${stage}] ${detail}"
	return 0
}

# 获取当前时间戳(毫秒)写入指定变量，优先使用 Bash 5 内建 EPOCHREALTIME，
# 避免为每个包创建 date 子进程；回退使用 date，再回退到秒级精度。
now_ms_into() {
	local out_var="$1"
	local ts="${EPOCHREALTIME:-}"
	local sec frac parsed epoch
	if [[ "$ts" == *.* || "$ts" == *,* ]]; then
		ts="${ts/,/.}"
		sec="${ts%%.*}"
		frac="${ts#*.}"
		if [[ "$sec" =~ ^[0-9]+$ && "$frac" =~ ^[0-9]+$ ]]; then
			frac="${frac}000"
			printf -v "$out_var" '%s' "$((10#$sec * 1000 + 10#${frac:0:3}))"
			return 0
		fi
	fi
	if parsed=$(date +%s%3N 2>/dev/null) && [[ "$parsed" =~ ^[0-9]+$ ]]; then
		printf -v "$out_var" '%s' "$parsed"
		return 0
	fi
	printf -v epoch '%(%s)T' -1
	printf -v "$out_var" '%s' "$((epoch * 1000))"
	return 0
}

# 将字节数格式化为易读大小(1024进制，保留两位小数)，结果写入指定变量
format_bytes_into() {
	local out_var="$1"
	local bytes="${2:-0}"
	local unit="" divisor=1 whole=0 fraction=0
	[[ "$bytes" =~ ^[0-9]+$ ]] || bytes=0
	if ((bytes >= 1099511627776)); then
		unit="TB"
		divisor=1099511627776
	elif ((bytes >= 1073741824)); then
		unit="GB"
		divisor=1073741824
	elif ((bytes >= 1048576)); then
		unit="MB"
		divisor=1048576
	elif ((bytes >= 1024)); then
		unit="KB"
		divisor=1024
	else
		printf -v "$out_var" '%d B' "$bytes"
		return 0
	fi
	whole=$((bytes / divisor))
	fraction=$(((bytes % divisor) * 100 / divisor))
	printf -v "$out_var" '%d.%02d %s' "$whole" "$fraction" "$unit"
	return 0
}

# 将毫秒耗时格式化为可读文本(保留 0.01 秒精度)，结果写入指定变量
format_duration_ms_into() {
	local out_var="$1"
	local ms="${2:-0}"
	local seconds hundredths minutes remainder_seconds hours remainder_minutes
	[[ "$ms" =~ ^[0-9]+$ ]] || ms=0
	seconds=$((ms / 1000))
	hundredths=$(((ms % 1000) / 10))
	if ((seconds >= 3600)); then
		hours=$((seconds / 3600))
		remainder_minutes=$(((seconds % 3600) / 60))
		remainder_seconds=$((seconds % 60))
		printf -v "$out_var" '%d小时%02d分%02d.%02d秒' "$hours" "$remainder_minutes" "$remainder_seconds" "$hundredths"
	elif ((seconds >= 60)); then
		minutes=$((seconds / 60))
		remainder_seconds=$((seconds % 60))
		printf -v "$out_var" '%d分%02d.%02d秒' "$minutes" "$remainder_seconds" "$hundredths"
	else
		printf -v "$out_var" '%d.%02d秒' "$seconds" "$hundredths"
	fi
	return 0
}

# 根据字节数与耗时(毫秒)计算并格式化平均传输速度，结果写入指定变量
format_rate_into() {
	local out_var="$1"
	local bytes="${2:-0}"
	local elapsed_ms="${3:-0}"
	local rate=0 formatted_rate=""
	[[ "$bytes" =~ ^[0-9]+$ ]] || bytes=0
	[[ "$elapsed_ms" =~ ^[0-9]+$ ]] || elapsed_ms=0
	if ((elapsed_ms <= 0)); then
		printf -v "$out_var" '%s' "无法计算"
		return 0
	fi
	rate=$((bytes * 1000 / elapsed_ms))
	if ((bytes > 0 && rate == 0)); then
		printf -v "$out_var" '%s' "<1 B/s"
		return 0
	fi
	format_bytes_into formatted_rate "$rate"
	printf -v "$out_var" '%s/s' "$formatted_rate"
	return 0
}

format_clock_into() {
	local out_var="$1"
	local total="${2:-0}"
	local h m s
	((total < 0)) && total=0
	h=$((total / 3600))
	m=$(((total % 3600) / 60))
	s=$((total % 60))
	printf -v "$out_var" '%02d:%02d:%02d' "$h" "$m" "$s"
}

format_duration_into() {
	local out_var="$1"
	local total="${2:-0}"
	local h m s
	((total < 0)) && total=0
	h=$((total / 3600))
	m=$(((total % 3600) / 60))
	s=$((total % 60))
	if ((h > 0)); then
		printf -v "$out_var" '%d小时%d分%d秒' "$h" "$m" "$s"
	elif ((m > 0)); then
		printf -v "$out_var" '%d分%d秒' "$m" "$s"
	else
		printf -v "$out_var" '%d秒' "$s"
	fi
}

# 清理错误详情中的换行与制表符,避免破坏日志和制表符分隔的失败列表
sanitize_detail_into() {
	local out_var="$1"
	local value="${2:-}"
	value="${value//$'\r'/ }"
	value="${value//$'\n'/ }"
	value="${value//$'\t'/ }"
	printf -v "$out_var" '%s' "$value"
}

# 失败错误码对应的简短中文说明,用于结束汇总与统计
failure_code_label() {
	case "$1" in
	PATH_PARSE_FAILED) printf '路径解析失败' ;;
	DEST_PREPARE_FAILED) printf '目标目录准备失败' ;;
	LOCK_FAILED) printf '站点锁失败' ;;
	TAG_REMOVE_FAILED) printf '清除旧状态标记失败' ;;
	DIR_PREPARE_FAILED) printf '目录包暂存准备失败' ;;
	DIR_TAR_FAILED) printf '目录打包失败' ;;
	DIR_ZSTD_FAILED) printf '目录包压缩失败' ;;
	DIR_VERIFY_FAILED) printf '目录包校验失败' ;;
	DIR_CHMOD_FAILED) printf '目录包权限设置失败' ;;
	DIR_REPLACE_FAILED) printf '目录包替换失败' ;;
	DIR_TRANSFER_FAILED) printf '目录包上传失败' ;;
	DIR_TAG_FAILED) printf '目录包状态标记写入失败' ;;
	DB_PREPARE_FAILED) printf '数据库包暂存准备失败' ;;
	DB_NOT_FOUND) printf '未找到可用数据库' ;;
	DB_CONNECT_FAILED) printf '数据库连接失败' ;;
	DB_ACCESS_DENIED) printf '数据库访问被拒绝' ;;
	DB_PROBE_FAILED) printf '数据库探测失败' ;;
	DB_DUMP_FAILED) printf '数据库导出失败' ;;
	DB_EMPTY) printf '数据库导出结果为空' ;;
	DB_TAR_FAILED) printf 'SQL 归档打包失败' ;;
	DB_RENAME_FAILED) printf 'SQL 归档重命名失败' ;;
	DB_ZSTD_FAILED) printf '数据库包压缩失败' ;;
	DB_VERIFY_FAILED) printf '数据库包校验失败' ;;
	DB_CHMOD_FAILED) printf '数据库包权限设置失败' ;;
	DB_REPLACE_FAILED) printf '数据库包替换失败' ;;
	DB_TRANSFER_FAILED) printf '数据库包上传失败' ;;
	DB_TAG_FAILED) printf '数据库包状态标记写入失败' ;;
	*) printf '未知错误' ;;
	esac
}

# 将错误详情转义为单个 CSV 字段(包含逗号或引号时加双引号)
csv_escape_into() {
	local out_var="$1"
	local value="${2:-}"
	value="${value//$'\r'/ }"
	value="${value//$'\n'/ }"
	if [[ "$value" == *','* || "$value" == *'"'* ]]; then
		value="${value//\"/\"\"}"
		value="\"${value}\""
	fi
	printf -v "$out_var" '%s' "$value"
}

# 读取文本文件的第一条非空行,用于提取 mysqldump 等命令的错误摘要
read_first_line_into() {
	local out_var="$1"
	local file="$2"
	local line=""
	if [[ -r "$file" ]]; then
		while IFS= read -r line || [[ -n "$line" ]]; do
			line="${line%$'\r'}"
			if [[ -n "${line//[[:space:]]/}" ]]; then
				break
			fi
			line=""
		done <"$file"
	fi
	printf -v "$out_var" '%s' "$line"
}

# 记录当前包失败的错误码与原因,供站点级汇总与 CSV 日志使用
fail_pkg() {
	local username="$1"
	local domain="$2"
	local mode="$3"
	local package="$4"
	local code="$5"
	local detail="${6:-}"
	local clean_detail=""
	sanitize_detail_into clean_detail "$detail"
	LAST_ERROR_CODE="$code"
	LAST_ERROR_DETAIL="$clean_detail"
	write_progress_log "failed" "$username" "$domain" "$mode" "$package" "$code" "$clean_detail"
	return 0
}

# 记录站点在进入包备份前的失败原因
set_site_failure() {
	local code="$1"
	local detail="${2:-}"
	local clean_detail=""
	sanitize_detail_into clean_detail "$detail"
	SITE_PROGRESS_ERROR_CODE="$code"
	SITE_PROGRESS_ERROR_DETAIL="$clean_detail"
	return 0
}

# 追加包级失败原因到站点级汇总(同一站点可能目录包与数据库包同时失败)
append_site_failure() {
	local code="$1"
	local detail="${2:-}"
	local clean_detail=""
	sanitize_detail_into clean_detail "$detail"
	if [[ -n "$SITE_PROGRESS_ERROR_CODE" ]]; then
		SITE_PROGRESS_ERROR_CODE="${SITE_PROGRESS_ERROR_CODE},${code}"
	else
		SITE_PROGRESS_ERROR_CODE="$code"
	fi
	if [[ -n "$SITE_PROGRESS_ERROR_DETAIL" ]]; then
		SITE_PROGRESS_ERROR_DETAIL="${SITE_PROGRESS_ERROR_DETAIL}；${clean_detail}"
	else
		SITE_PROGRESS_ERROR_DETAIL="$clean_detail"
	fi
	return 0
}

load_progress_state() {
	PROGRESS_DONE=0
	PROGRESS_SUCCESS=0
	PROGRESS_FAILED=0
	PROGRESS_SKIPPED=0
	PROGRESS_WARNINGS=0
	PROGRESS_WARNING_SITES=0
	PROGRESS_TRANSFER_FILES=0
	PROGRESS_TRANSFER_FAILED=0
	PROGRESS_TRANSFER_BYTES=0
	PROGRESS_TRANSFER_MS=0
	[[ -r "$PROGRESS_STATE_FILE" ]] || return 0

	local key value
	while IFS='=' read -r key value || [[ -n "$key" ]]; do
		value="${value%$'\r'}"
		[[ "$value" =~ ^[0-9]+$ ]] || continue
		case "$key" in
		success) PROGRESS_SUCCESS="$value" ;;
		failed) PROGRESS_FAILED="$value" ;;
		skipped) PROGRESS_SKIPPED="$value" ;;
		warnings) PROGRESS_WARNINGS="$value" ;;
		warning_sites) PROGRESS_WARNING_SITES="$value" ;;
		transfer_files) PROGRESS_TRANSFER_FILES="$value" ;;
		transfer_failed) PROGRESS_TRANSFER_FAILED="$value" ;;
		transfer_bytes) PROGRESS_TRANSFER_BYTES="$value" ;;
		transfer_ms) PROGRESS_TRANSFER_MS="$value" ;;
		esac
	done <"$PROGRESS_STATE_FILE"
	PROGRESS_DONE=$((PROGRESS_SUCCESS + PROGRESS_FAILED + PROGRESS_SKIPPED))
	return 0
}

# 在已持有进度锁的前提下更新累计计数并输出一条[进度]日志
_update_progress_locked() {
	local outcome="$1"
	local label="$2"
	local duration_seconds="$3"
	local warning_count="${4:-0}"
	local error_code="${5:-}"
	local error_detail="${6:-}"
	local transfer_files="${7:-0}"
	local transfer_failed="${8:-0}"
	local transfer_bytes="${9:-0}"
	local transfer_ms="${10:-0}"
	local outcome_text
	local clean_code="" clean_detail=""

	[[ "$warning_count" =~ ^[0-9]+$ ]] || warning_count=0
	[[ "$transfer_files" =~ ^[0-9]+$ ]] || transfer_files=0
	[[ "$transfer_failed" =~ ^[0-9]+$ ]] || transfer_failed=0
	[[ "$transfer_bytes" =~ ^[0-9]+$ ]] || transfer_bytes=0
	[[ "$transfer_ms" =~ ^[0-9]+$ ]] || transfer_ms=0
	sanitize_detail_into clean_code "$error_code"
	sanitize_detail_into clean_detail "$error_detail"
	load_progress_state
	case "$outcome" in
	success)
		PROGRESS_SUCCESS=$((PROGRESS_SUCCESS + 1))
		outcome_text="成功"
		;;
	skipped)
		PROGRESS_SKIPPED=$((PROGRESS_SKIPPED + 1))
		outcome_text="跳过"
		;;
	*)
		outcome="failed"
		PROGRESS_FAILED=$((PROGRESS_FAILED + 1))
		outcome_text="失败"
		if [[ -n "$clean_code" ]]; then
			outcome_text="失败[${clean_code}]"
		fi
		;;
	esac
	PROGRESS_DONE=$((PROGRESS_SUCCESS + PROGRESS_FAILED + PROGRESS_SKIPPED))
	PROGRESS_WARNINGS=$((PROGRESS_WARNINGS + warning_count))
	if ((warning_count > 0)); then
		PROGRESS_WARNING_SITES=$((PROGRESS_WARNING_SITES + 1))
	fi
	PROGRESS_TRANSFER_FILES=$((PROGRESS_TRANSFER_FILES + transfer_files))
	PROGRESS_TRANSFER_FAILED=$((PROGRESS_TRANSFER_FAILED + transfer_failed))
	PROGRESS_TRANSFER_BYTES=$((PROGRESS_TRANSFER_BYTES + transfer_bytes))
	PROGRESS_TRANSFER_MS=$((PROGRESS_TRANSFER_MS + transfer_ms))

	if ! printf 'success=%d\nfailed=%d\nskipped=%d\nwarnings=%d\nwarning_sites=%d\ndone=%d\ntransfer_files=%d\ntransfer_failed=%d\ntransfer_bytes=%d\ntransfer_ms=%d\n' \
		"$PROGRESS_SUCCESS" "$PROGRESS_FAILED" "$PROGRESS_SKIPPED" "$PROGRESS_WARNINGS" "$PROGRESS_WARNING_SITES" "$PROGRESS_DONE" \
		"$PROGRESS_TRANSFER_FILES" "$PROGRESS_TRANSFER_FAILED" "$PROGRESS_TRANSFER_BYTES" "$PROGRESS_TRANSFER_MS" >"$PROGRESS_STATE_FILE"; then
		log "警告: 无法写入进度统计文件: $PROGRESS_STATE_FILE"
		return 0
	fi
	if [[ "$outcome" == "failed" ]]; then
		if ! printf '%s\t%s\t%s\n' "$label" "$clean_code" "$clean_detail" >>"$PROGRESS_FAILED_FILE"; then
			log "警告: 无法写入失败站点列表: $PROGRESS_FAILED_FILE"
		fi
	fi

	local total="${RUN_TOTAL:-0}"
	local percent_text="0.0%"
	if [[ "$total" =~ ^[1-9][0-9]*$ ]]; then
		local percent_tenths=$((PROGRESS_DONE * 1000 / total))
		printf -v percent_text '%d.%d%%' $((percent_tenths / 10)) $((percent_tenths % 10))
	fi
	local now elapsed elapsed_clock duration_text warning_text=""
	printf -v now '%(%s)T' -1
	elapsed=$((now - ${SCRIPT_START_EPOCH:-now}))
	((elapsed < 0)) && elapsed=0
	format_clock_into elapsed_clock "$elapsed"
	format_duration_into duration_text "$duration_seconds"
	if ((warning_count > 0)); then
		warning_text="，打包变更告警 ${warning_count} 次"
	fi
	log ">>> [进度 ${PROGRESS_DONE}/${total} | ${percent_text}] 成功 ${PROGRESS_SUCCESS} | 失败 ${PROGRESS_FAILED} | 跳过 ${PROGRESS_SKIPPED} | 已用 ${elapsed_clock} | 最近完成: ${label}(${outcome_text}，耗时 ${duration_text}${warning_text}) <<<"
	return 0
}

record_site_progress() {
	local outcome="$1"
	local label="$2"
	local duration_seconds="$3"
	local warning_count="${4:-0}"
	local error_code="${5:-}"
	local error_detail="${6:-}"
	local transfer_files="${7:-0}"
	local transfer_failed="${8:-0}"
	local transfer_bytes="${9:-0}"
	local transfer_ms="${10:-0}"

	if command -v flock &>/dev/null; then
		{
			if ! flock -w "$LOCK_WAIT_SECONDS" 7; then
				log "警告: 等待进度统计文件锁超时(${LOCK_WAIT_SECONDS}s): $PROGRESS_LOCK_FILE"
				return 0
			fi
			_update_progress_locked "$outcome" "$label" "$duration_seconds" "$warning_count" "$error_code" "$error_detail" \
				"$transfer_files" "$transfer_failed" "$transfer_bytes" "$transfer_ms"
		} 7>>"$PROGRESS_LOCK_FILE" || log "警告: 无法打开进度统计锁文件: $PROGRESS_LOCK_FILE"
	else
		_update_progress_locked "$outcome" "$label" "$duration_seconds" "$warning_count" "$error_code" "$error_detail" \
			"$transfer_files" "$transfer_failed" "$transfer_bytes" "$transfer_ms"
	fi
	return 0
}

# 从站点路径中提取用户名(相对源目录的第一级目录),结果写入指定变量,避免命令替换创建子shell
extract_username_into() {
	local out_var="$1"
	local path="$2"
	local root="${3:-$SRC_ROOT}"
	local rel="" extracted_username

	while [[ "$root" != "/" && "$root" == */ ]]; do
		root="${root%/}"
	done
	[[ -n "$root" ]] || root="/"

	if [[ "$root" == "/" ]]; then
		rel="${path#/}"
	elif [[ "$path" == "$root/"* ]]; then
		rel="${path#"$root/"}"
	else
		printf -v "$out_var" '%s' ""
		log "警报: 路径 $path 不在源目录 $root 下" >&2
		return 1
	fi

	extracted_username="${rel%%/*}"
	if [[ -z "$extracted_username" || "$extracted_username" == "$rel" ]]; then
		printf -v "$out_var" '%s' ""
		log "警报: 无法从路径 $path 提取用户名" >&2
		return 1
	fi

	printf -v "$out_var" '%s' "$extracted_username"
	return 0
}

# 从站点根目录路径中提取域名目录名,结果写入指定变量
site_domain_from_path_into() {
	local out_var="$1"
	local wp_dir="$2"
	local parent

	while [[ "$wp_dir" != "/" && "$wp_dir" == */ ]]; do
		wp_dir="${wp_dir%/}"
	done
	parent="${wp_dir%/*}"
	if [[ -z "$parent" || "$parent" == "$wp_dir" ]]; then
		printf -v "$out_var" '%s' ""
		return 1
	fi
	printf -v "$out_var" '%s' "${parent##*/}"
	return 0
}

# 根据源域名查询改名映射，未配置映射时输出源域名本身
resolve_export_domain_into() {
	local out_var="$1"
	local source_domain="$2"
	local resolved="$source_domain"
	local src dst

	if [[ -n "${RENAME_MAP_FILE:-}" && -r "$RENAME_MAP_FILE" ]]; then
		while IFS=$'\t' read -r src dst || [[ -n "$src" ]]; do
			src="${src%$'\r'}"
			dst="${dst%$'\r'}"
			if [[ "$src" == "$source_domain" && -n "$dst" ]]; then
				resolved="$dst"
				break
			fi
		done <"$RENAME_MAP_FILE"
	fi
	printf -v "$out_var" '%s' "$resolved"
	return 0
}

# 检查用户是否在白名单中
is_user_in_whitelist() {
	local username="$1"

	if [[ -z "$VALID_USERS" ]]; then
		return 0
	fi

	grep -Fxq -- "$username" <(tr -d '\r' <"$VALID_USERS")
}

mysql_cmd() {
	if [[ -n "$MYSQL_PASS" ]]; then
		MYSQL_PWD="$MYSQL_PASS" mysql "$@"
	else
		mysql "$@"
	fi
}

mysqldump_cmd() {
	local -a safe_args=(--single-transaction --quick --skip-lock-tables --no-tablespaces)
	if [[ -n "$MYSQL_PASS" ]]; then
		MYSQL_PWD="$MYSQL_PASS" mysqldump "${safe_args[@]}" "$@"
	else
		mysqldump "${safe_args[@]}" "$@"
	fi
}

build_mysql_args() {
	MYSQL_ARGS=()
	[[ -n "$MYSQL_HOST" ]] && MYSQL_ARGS+=("-h" "$MYSQL_HOST")
	[[ -n "$MYSQL_PORT" ]] && MYSQL_ARGS+=("-P" "$MYSQL_PORT")
	[[ -n "$MYSQL_USER" ]] && MYSQL_ARGS+=("-u" "$MYSQL_USER")
	return 0
}

######################################
# Description:
# 检查MySQL连接是否可用
######################################
check_mysql_connection() {
	local conn_err=""
	build_mysql_args
	log "正在检查MySQL连接 (${MYSQL_USER}@${MYSQL_HOST}:${MYSQL_PORT})..."

	if [[ $DRY_RUN -eq 1 ]]; then
		log "[预览] 将测试MySQL连接"
		return 0
	fi

	if conn_err=$(mysql_cmd "${MYSQL_ARGS[@]}" -e "SELECT 1" 2>&1 >/dev/null); then
		log "MySQL连接成功"
		return 0
	else
		conn_err="${conn_err%%$'\n'*}"
		log "错误: 无法连接到MySQL服务器${conn_err:+: $conn_err}，请检查连接参数和服务器状态"
		return 1
	fi
}

# 检查白名单文件是否存在
check_listfile() {
	local listfile="$1"
	if [[ -n "$listfile" && "$listfile" != "auto" && ! -r "$listfile" ]]; then
		log "错误: 列表文件(白名单) $listfile 不存在或不可读"
		exit 1
	fi
}

get_tag_file() {
	local username="$1"
	local pkg_path="$2"
	printf '%s/%s/%s\n' "$STATUS_TAG_DIR" "$username" "${pkg_path##*/}"
}

tags_enabled() {
	[[ "$ENABLE_TAG" == "true" && "$IMMEDIATELY" == "true" ]]
}

# 判断包是否已完成(返回0表示已完成可跳过,返回1表示需要备份)
is_pkg_completed() {
	local pkg_path="$1"
	local username="$2"

	if [[ "$IMMEDIATELY" == "true" ]]; then
		if tags_enabled; then
			[[ -f "$(get_tag_file "$username" "$pkg_path")" ]]
		else
			# 即时传输且未启用标记时: 本机包已删除视为传输完成; 残留的本机包视为未完成以便重试
			[[ ! -f "$pkg_path" ]]
		fi
	else
		[[ -f "$pkg_path" ]]
	fi
}

remove_tag() {
	local pkg_path="$1"
	local username="$2"
	if ! tags_enabled; then
		return 0
	fi
	local tag_file
	tag_file=$(get_tag_file "$username" "$pkg_path")
	if [[ -e "$tag_file" ]]; then
		if ! rm -f -- "$tag_file"; then
			log "错误: 无法清除旧标记文件 $tag_file"
			return 1
		fi
		log "已清除旧标记文件 $tag_file"
	fi
	return 0
}

create_tag() {
	local pkg_path="$1"
	local username="$2"
	local mode="${3:-}"
	if ! tags_enabled; then
		return 0
	fi

	local tag_file
	tag_file=$(get_tag_file "$username" "$pkg_path")
	local tag_dir="${tag_file%/*}"
	local tmp_tag timestamp

	if ! mkdir -p -- "$tag_dir"; then
		log "错误: 无法创建标记目录 $tag_dir"
		return 1
	fi
	if ! tmp_tag=$(mktemp "${tag_dir}/.tag.XXXXXX"); then
		log "错误: 无法创建临时标记文件: $tag_dir"
		return 1
	fi
	printf -v timestamp '%(%Y-%m-%d %H:%M:%S)T' -1
	if ! printf 'time=%s\nuser=%s\npackage=%s\nmode=%s\n' "$timestamp" "$username" "$pkg_path" "$mode" >"$tmp_tag"; then
		rm -f -- "$tmp_tag"
		log "错误: 无法写入临时标记文件: $tmp_tag"
		return 1
	fi
	if ! mv -fT -- "$tmp_tag" "$tag_file"; then
		rm -f -- "$tmp_tag"
		log "错误: 无法更新标记文件 $tag_file"
		return 1
	fi
	log "已创建标记文件 $tag_file 来标识备份完成"
	return 0
}

write_progress_log() {
	local status="$1"
	local username="$2"
	local domain="$3"
	local mode="$4"
	local package="$5"
	local error_code="${6:-}"
	local error_detail="${7:-}"
	[[ -n "$LOG_FILE" ]] || return 0

	local timestamp line escaped_detail=""
	printf -v timestamp '%(%Y-%m-%d %H:%M:%S)T' -1
	if [[ "$LOG_HAS_ERROR_COLUMNS" == "1" ]]; then
		csv_escape_into escaped_detail "$error_detail"
		line="${timestamp},${username},${domain},${mode},${status},${package},${error_code},${escaped_detail}"
	else
		line="${timestamp},${username},${domain},${mode},${status},${package}"
	fi
	if command -v flock &>/dev/null; then
		if ! { flock -w 30 9 && printf '%s\n' "$line" >&9; } 9>>"$LOG_FILE"; then
			log "警告: 写入进度日志失败: $LOG_FILE"
		fi
	else
		if ! printf '%s\n' "$line" >>"$LOG_FILE"; then
			log "警告: 写入进度日志失败: $LOG_FILE"
		fi
	fi
	return 0
}

shell_single_quote() {
	local s="$1"
	printf "'%s'" "${s//\'/\'\\\'\'}"
}

verify_zstd_archive() {
	local path="$1"
	VERIFY_FAILURE_REASON=""
	log_stage "校验" "开始: $path (zstd -t)"
	if [[ ! -s "$path" ]]; then
		VERIFY_FAILURE_REASON="归档文件为空或不存在"
		log "错误[VERIFY_FAILED]: 归档文件为空或不存在: $path"
		return 1
	fi
	if ! zstd -t "$path" >/dev/null 2>&1; then
		VERIFY_FAILURE_REASON="zstd -t 完整性校验失败"
		log "错误[VERIFY_FAILED]: zstd 完整性校验失败: $path"
		return 1
	fi
	log_stage "校验" "完成: $path"
	return 0
}

atomic_replace_file() {
	local src="$1"
	local dest="$2"
	if [[ -d "$dest" && ! -L "$dest" ]]; then
		log "错误: 目标路径是目录，无法替换为备份文件: $dest"
		return 1
	fi
	mv -fT -- "$src" "$dest"
}

rsync_pack() {
	local pkg="$1"
	local username="$2"
	local pkg_name authority remote_dir remote_full_path
	local file_size=0 size_text="未知大小" start_ms end_ms elapsed_ms elapsed_text rate_text

	RSYNC_FAILURE_REASON=""
	pkg_name="${pkg##*/}"
	authority="${REMOTE_USER}@${REMOTE_HOST}"
	remote_dir="${REMOTE_PATH_BASE}/${username}/deployed"
	remote_full_path="${authority}:${remote_dir}"
	if file_size=$(stat -c %s -- "$pkg" 2>/dev/null) && [[ "$file_size" =~ ^[0-9]+$ ]]; then
		format_bytes_into size_text "$file_size"
	else
		file_size=0
		size_text="未知大小"
	fi
	log_stage "上传" "开始: $pkg_name (大小 $size_text) -> ${remote_full_path}/，完成后删除本机包"

	now_ms_into start_ms
	if ! ssh -o BatchMode=yes -o ConnectTimeout=10 -p "$REMOTE_PORT" "$authority" "mkdir -p -- $(shell_single_quote "$remote_dir")"; then
		now_ms_into end_ms
		elapsed_ms=$((end_ms - start_ms))
		((elapsed_ms < 0)) && elapsed_ms=0
		format_duration_ms_into elapsed_text "$elapsed_ms"
		SITE_TRANSFER_FAILED=$((SITE_TRANSFER_FAILED + 1))
		RSYNC_FAILURE_REASON="无法在远程服务器创建目录: $remote_dir"
		log "错误[RSYNC_FAILED]: 无法在远程服务器创建目录 $remote_dir (耗时 $elapsed_text)"
		return 1
	fi

	local -a rsync_opts=(-aq -e "ssh -o BatchMode=yes -o ConnectTimeout=10 -p $REMOTE_PORT" --remove-source-files)
	if [[ $FORCE -eq 1 ]]; then
		# 强制覆盖时绕过 rsync 默认的大小/时间快速检查，确保内容确实重新传输
		rsync_opts+=(--ignore-times)
	fi
	now_ms_into start_ms
	if rsync "${rsync_opts[@]}" "$pkg" "${remote_full_path}/"; then
		now_ms_into end_ms
		elapsed_ms=$((end_ms - start_ms))
		((elapsed_ms < 0)) && elapsed_ms=0
		format_duration_ms_into elapsed_text "$elapsed_ms"
		if ((file_size > 0)); then
			format_rate_into rate_text "$file_size" "$elapsed_ms"
		else
			rate_text="无法计算"
		fi
		if ! rm -f -- "$pkg"; then
			log "警告: 传输成功但删除本地包失败: $pkg"
		fi
		SITE_TRANSFER_FILES=$((SITE_TRANSFER_FILES + 1))
		SITE_TRANSFER_BYTES=$((SITE_TRANSFER_BYTES + file_size))
		SITE_TRANSFER_MS=$((SITE_TRANSFER_MS + elapsed_ms))
		log_stage "上传" "完成: $pkg_name，大小 $size_text，耗时 $elapsed_text，平均速度 $rate_text"
		return 0
	else
		now_ms_into end_ms
		elapsed_ms=$((end_ms - start_ms))
		((elapsed_ms < 0)) && elapsed_ms=0
		format_duration_ms_into elapsed_text "$elapsed_ms"
		SITE_TRANSFER_FAILED=$((SITE_TRANSFER_FAILED + 1))
		RSYNC_FAILURE_REASON="rsync 上传失败: ${remote_full_path}/${pkg_name}"
		log "错误[RSYNC_FAILED]: rsync 传输 $pkg 到远程服务器失败!(耗时 $elapsed_text)"
		return 1
	fi
}

backup_site_dir() {
	local wp_dir="$1"
	local username="$2"
	local domain="$3"
	local export_domain="$4"
	local dest_path="$5"
	local tar_dir dest_dir tar_path stage_zst tar_rc=0 tar_fail_detail tag_file

	[[ -n "$export_domain" ]] || export_domain="$domain"
	LAST_ERROR_CODE=""
	LAST_ERROR_DETAIL=""
	dest_dir="${dest_path%/*}"
	if ! mkdir -p -- "$dest_dir"; then
		log "错误[DIR_PREPARE_FAILED]: 无法创建备份目录 $dest_dir"
		fail_pkg "$username" "$domain" "dir" "$dest_path" "DIR_PREPARE_FAILED" "无法创建备份目录: $dest_dir"
		return 1
	fi
	tar_path=$(mktemp "${dest_dir}/.${export_domain}.tar.XXXXXX") || {
		log "错误[DIR_PREPARE_FAILED]: 无法在目标目录创建临时tar文件: $dest_dir"
		fail_pkg "$username" "$domain" "dir" "$dest_path" "DIR_PREPARE_FAILED" "无法在目标目录创建临时tar文件: $dest_dir"
		return 1
	}
	stage_zst="${tar_path}.zst"
	tar_dir="${wp_dir%/*}"

	log_stage "打包" "开始: $wp_dir (排除缓存和日志，临时文件 $tar_path)"
	# 每10000个文件输出一个进度信息检查点
	# 跳过不重要的内容的轻量备份(这里打包的文件夹指定为wordpress,
	# 其他用户如果使用此套代码要注意原本的目录结构,可能需要自行调整tar打包的命令行)
	# !! 续行符附近要小心编辑,\后面不能有空格,只能是回车符(键),注释不要插在内部
	tar --exclude='wp-content/cache' \
		--exclude='wp-content/uploads/cache' \
		--exclude='wp-content/uploads/wpo' \
		--exclude='wp-content/uploads/wp-rocket' \
		--exclude='wp-content/uploads/backupbuddy_temp' \
		--exclude='wp-content/uploads/*-cache' \
		--exclude='wp-content/updraft' \
		--exclude='wp-content/ai1wm-backups' \
		--exclude='wp-content/backups' \
		--exclude='wp-content/tmp' \
		--exclude='wp-content/upgrade' \
		--exclude='wp-content/*.log' \
		--exclude='wp-content/*.sql' \
		--exclude='wp-content/*.zip' \
		--exclude='wp-content/*.tar.gz' \
		--exclude='wp-content/debug.log' \
		-c -h -f "$tar_path" \
		--checkpoint=10000 \
		-C "$tar_dir" wordpress || tar_rc=$?
	if [[ $tar_rc -eq 1 && -s "$tar_path" ]]; then
		SITE_TAR_WARNINGS=$((SITE_TAR_WARNINGS + 1))
		log "警告[tar]: 打包期间检测到文件变更(退出码 1)，归档已生成，按成功继续: $wp_dir"
	elif [[ $tar_rc -ne 0 ]]; then
		if [[ $tar_rc -eq 1 ]]; then
			tar_fail_detail="tar 打包返回退出码 1 但归档为空: $wp_dir"
		else
			tar_fail_detail="tar 打包失败(退出码 $tar_rc): $wp_dir"
		fi
		log "错误[DIR_TAR_FAILED]: $tar_fail_detail"
		rm -f -- "$tar_path" "$stage_zst"
		fail_pkg "$username" "$domain" "dir" "$dest_path" "DIR_TAR_FAILED" "$tar_fail_detail"
		return 1
	fi
	log_stage "打包" "完成: $wp_dir -> $tar_path"

	log_stage "压缩" "开始: $tar_path (zstd -T${ZSTD_THREADS} --rm)"
	if ! zstd -T"$ZSTD_THREADS" --rm -f "$tar_path"; then
		log "错误[DIR_ZSTD_FAILED]: 压缩失败: $tar_path"
		rm -f -- "$tar_path" "$stage_zst"
		fail_pkg "$username" "$domain" "dir" "$dest_path" "DIR_ZSTD_FAILED" "zstd 压缩失败"
		return 1
	fi
	if [[ ! -f "$stage_zst" ]]; then
		log "错误[DIR_ZSTD_FAILED]: 未生成预期的压缩文件: $stage_zst"
		rm -f -- "$tar_path" "$stage_zst"
		fail_pkg "$username" "$domain" "dir" "$dest_path" "DIR_ZSTD_FAILED" "zstd 未生成预期压缩文件"
		return 1
	fi
	log_stage "压缩" "完成: $stage_zst"
	if ! verify_zstd_archive "$stage_zst"; then
		rm -f -- "$stage_zst"
		fail_pkg "$username" "$domain" "dir" "$dest_path" "DIR_VERIFY_FAILED" "${VERIFY_FAILURE_REASON:-zstd 完整性校验失败}"
		return 1
	fi
	if ! chmod 644 -- "$stage_zst"; then
		log "错误[DIR_CHMOD_FAILED]: 设置文件权限失败: $stage_zst"
		rm -f -- "$stage_zst"
		fail_pkg "$username" "$domain" "dir" "$dest_path" "DIR_CHMOD_FAILED" "设置目录包权限失败"
		return 1
	fi
	if ! atomic_replace_file "$stage_zst" "$dest_path"; then
		log "错误[DIR_REPLACE_FAILED]: 替换备份包失败: $stage_zst -> $dest_path"
		rm -f -- "$stage_zst"
		fail_pkg "$username" "$domain" "dir" "$dest_path" "DIR_REPLACE_FAILED" "替换目录包失败: $dest_path"
		return 1
	fi

	if [[ "$IMMEDIATELY" == "true" ]]; then
		if ! rsync_pack "$dest_path" "$username"; then
			local transfer_detail="${RSYNC_FAILURE_REASON:-rsync 上传失败}"
			log "错误[DIR_TRANSFER_FAILED]: 目录包上传失败: $transfer_detail"
			fail_pkg "$username" "$domain" "dir" "$dest_path" "DIR_TRANSFER_FAILED" "$transfer_detail"
			return 1
		fi
		log "✅ 站点文件已传输到远程服务器: ${REMOTE_PATH_BASE}/${username}/deployed"
	else
		log "✅ 站点文件已备份到: $dest_path"
	fi

	if ! create_tag "$dest_path" "$username" "dir"; then
		tag_file=$(get_tag_file "$username" "$dest_path")
		log "错误[DIR_TAG_FAILED]: 写入状态标记失败: $tag_file"
		fail_pkg "$username" "$domain" "dir" "$dest_path" "DIR_TAG_FAILED" "写入状态标记失败: $tag_file"
		return 1
	fi
	write_progress_log "success" "$username" "$domain" "dir" "$dest_path"
	return 0
}

# 从 wp-config.php 静态解析 DB_NAME，结果写入指定变量，不执行 PHP 代码。
# 支持字面量 define('DB_NAME', '...')，以及先赋值变量再 define 的
# basename(dirname(__FILE__)) / basename(__DIR__)（按符号链接解析后的真实目录名计算）。
# 无法解析时返回 1。
wp_config_db_name_into() {
	local out_var="$1"
	local wp_config="$2"
	local line expr var_name assign_expr compact_expr db_name=""
	local resolved_config="" resolved_dir=""
	local -a lines=()

	printf -v "$out_var" '%s' ""
	[[ -r "$wp_config" ]] || return 1
	mapfile -t lines <"$wp_config" || return 1

	for line in "${lines[@]}"; do
		line="${line%$'\r'}"
		[[ "$line" =~ ^[[:space:]]*(//|#|\*|/\*) ]] && continue
		if [[ "$line" =~ ^[[:space:]]*define[[:space:]]*\([[:space:]]*[\'\"]DB_NAME[\'\"][[:space:]]*,[[:space:]]*(.*)\)[[:space:]]*\; ]]; then
			expr="${BASH_REMATCH[1]}"
			expr="${expr#"${expr%%[![:space:]]*}"}"
			expr="${expr%"${expr##*[![:space:]]}"}"
			if [[ "$expr" =~ ^[\'\"]([^\'\"]*)[\'\"]$ ]]; then
				db_name="${BASH_REMATCH[1]}"
				break
			fi
			compact_expr="${expr//[[:space:]]/}"
			if [[ "$compact_expr" == 'basename(dirname(__FILE__))' || "$compact_expr" == 'basename(__DIR__)' ]]; then
				resolved_config=$(readlink -f -- "$wp_config" 2>/dev/null) || resolved_config="$wp_config"
				resolved_dir="${resolved_config%/*}"
				db_name="${resolved_dir##*/}"
				break
			fi
			if [[ "$expr" =~ ^\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?$ ]]; then
				var_name="${BASH_REMATCH[1]}"
				for assign_expr in "${lines[@]}"; do
					assign_expr="${assign_expr%$'\r'}"
					[[ "$assign_expr" =~ ^[[:space:]]*\$${var_name}[[:space:]]*=[[:space:]]*(.*)\;[[:space:]]*$ ]] || continue
					expr="${BASH_REMATCH[1]}"
					expr="${expr#"${expr%%[![:space:]]*}"}"
					expr="${expr%"${expr##*[![:space:]]}"}"
					if [[ "$expr" =~ ^[\'\"]([^\'\"]*)[\'\"]$ ]]; then
						db_name="${BASH_REMATCH[1]}"
						break 2
					fi
					compact_expr="${expr//[[:space:]]/}"
					if [[ "$compact_expr" == 'basename(dirname(__FILE__))' || "$compact_expr" == 'basename(__DIR__)' ]]; then
						resolved_config=$(readlink -f -- "$wp_config" 2>/dev/null) || resolved_config="$wp_config"
						resolved_dir="${resolved_config%/*}"
						db_name="${resolved_dir##*/}"
						break 2
					fi
				done
				break
			fi
		fi
	done

	if [[ -z "$db_name" ]]; then
		return 1
	fi
	printf -v "$out_var" '%s' "$db_name"
	return 0
}

backup_site_db() {
	local username="$1"
	local domain="$2"
	local export_domain="$3"
	local dest_dir="$4"
	local zst_sql_path="$5"
	local wp_dir="${6:-}"
	local stage_dir="" sql_dump_path="" sql_tar="" stage_zst=""
	local wp_config_db_name="" wp_config="" parent_dir="" dbname existing duplicate=0
	local -a db_candidates=()
	local db_dumped=0 candidate_text=""
	local dump_err_file="" dump_err_text="" dump_rc=0
	local probe_err_file="" probe_err_text="" probe_error_code="" probe_error_detail=""
	local dump_fail_detail="" empty_detail="" failure_code="" failure_detail=""
	local tag_file

	[[ -n "$export_domain" ]] || export_domain="$domain"
	LAST_ERROR_CODE=""
	LAST_ERROR_DETAIL=""
	build_mysql_args
	if [[ -n "$wp_dir" ]]; then
		wp_config="${wp_dir}/wp-config.php"
		if [[ ! -r "$wp_config" ]]; then
			parent_dir="${wp_dir%/*}"
			if [[ -n "$parent_dir" && "$parent_dir" != "$wp_dir" && -r "${parent_dir}/wp-config.php" ]]; then
				wp_config="${parent_dir}/wp-config.php"
			else
				wp_config=""
			fi
		fi
	fi
	if [[ -n "$wp_config" ]] && wp_config_db_name_into wp_config_db_name "$wp_config"; then
		db_candidates+=("$wp_config_db_name")
	fi
	for dbname in "${username}_${domain}" "${domain}" "www.${domain}"; do
		[[ -n "$dbname" ]] || continue
		duplicate=0
		for existing in "${db_candidates[@]}"; do
			if [[ "$existing" == "$dbname" ]]; then
				duplicate=1
				break
			fi
		done
		if [[ $duplicate -eq 0 ]]; then
			db_candidates+=("$dbname")
		fi
	done
	for dbname in "${db_candidates[@]}"; do
		[[ -n "$dbname" ]] || continue
		candidate_text="${candidate_text:+$candidate_text、}${dbname}"
	done
	log "将尝试导出数据库: ${candidate_text}，并用 zstd 压缩"

	if ! mkdir -p -- "$dest_dir"; then
		log "错误[DB_PREPARE_FAILED]: 无法创建备份目录 $dest_dir"
		fail_pkg "$username" "$domain" "db" "$zst_sql_path" "DB_PREPARE_FAILED" "无法创建备份目录: $dest_dir"
		return 1
	fi
	if ! stage_dir=$(mktemp -d "${dest_dir}/.${export_domain}.sql.XXXXXX"); then
		log "错误[DB_PREPARE_FAILED]: 无法在目标目录创建SQL临时目录: $dest_dir"
		fail_pkg "$username" "$domain" "db" "$zst_sql_path" "DB_PREPARE_FAILED" "无法在目标目录创建SQL临时目录: $dest_dir"
		return 1
	fi
	sql_dump_path="${stage_dir}/${export_domain}.sql"
	sql_tar="${sql_dump_path}.tar"
	stage_zst="${sql_dump_path}.zst"
	dump_err_file="${stage_dir}/mysqldump.err"
	probe_err_file="${stage_dir}/mysql_probe.err"

	log_stage "数据库探测" "开始: 候选 ${candidate_text}"
	for dbname in "${db_candidates[@]}"; do
		if [[ -z "$dbname" ]]; then
			continue
		fi
		log_stage "数据库探测" "尝试: $dbname"
		: >"$probe_err_file" 2>/dev/null || true
		if ! mysql_cmd "${MYSQL_ARGS[@]}" -e "USE \`${dbname//\`/\`\`}\`;" >/dev/null 2>"$probe_err_file"; then
			probe_err_text=""
			read_first_line_into probe_err_text "$probe_err_file"
			case "$probe_err_text" in
			*"Unknown database"*)
				continue
				;;
			*"Can't connect"* | *"Lost connection"* | *"server has gone away"* | *"ERROR 2002"* | *"ERROR 2003"* | *"ERROR 2005"* | *"ERROR 2006"* | *"ERROR 2013"* | *"ERROR 2055"*)
				probe_error_code="DB_CONNECT_FAILED"
				probe_error_detail="${probe_err_text:-mysql 客户端连接失败}"
				log "错误[DB_CONNECT_FAILED]: 探测数据库 $dbname 时无法连接 MySQL: $probe_error_detail"
				break
				;;
			*"Access denied"* | *"ERROR 1044"* | *"ERROR 1045"* | *"ERROR 1142"* | *"ERROR 1227"*)
				if [[ -z "$probe_error_code" ]]; then
					probe_error_code="DB_ACCESS_DENIED"
					probe_error_detail="${probe_err_text:-数据库访问被拒绝}"
				fi
				continue
				;;
			*)
				if [[ -z "$probe_error_code" ]]; then
					probe_error_code="DB_PROBE_FAILED"
					probe_error_detail="${probe_err_text:-数据库探测失败}"
				fi
				continue
				;;
			esac
		fi

		log_stage "数据库探测" "命中: $dbname"
		rm -f -- "$sql_dump_path" "$sql_tar" "$stage_zst" "$dump_err_file"
		dump_rc=0
		log_stage "数据库导出" "开始: $dbname -> $sql_dump_path"
		mysqldump_cmd "${MYSQL_ARGS[@]}" "$dbname" >"$sql_dump_path" 2>"$dump_err_file" || dump_rc=$?
		if [[ $dump_rc -ne 0 ]]; then
			dump_err_text=""
			read_first_line_into dump_err_text "$dump_err_file"
			log "警告[DB_DUMP_FAILED]: mysqldump 导出数据库 $dbname 失败(退出码 $dump_rc)${dump_err_text:+: $dump_err_text}"
			dump_fail_detail="${dump_fail_detail:+$dump_fail_detail；}${dbname}(退出码 ${dump_rc}${dump_err_text:+: $dump_err_text})"
			rm -f -- "$sql_dump_path" "$dump_err_file"
			continue
		fi
		if [[ ! -s "$sql_dump_path" ]]; then
			log "警告[DB_EMPTY]: 数据库 $dbname 导出结果为空"
			empty_detail="${empty_detail:+$empty_detail；}${dbname}"
			rm -f -- "$sql_dump_path"
			continue
		fi
		log_stage "数据库导出" "完成: $dbname -> $sql_dump_path"

		log_stage "SQL打包" "开始: $sql_dump_path -> $sql_tar"
		local sql_base="${sql_dump_path##*/}" tar_rc=0
		tar -cf "$sql_tar" -C "$stage_dir" "$sql_base" || tar_rc=$?
		if [[ $tar_rc -eq 1 ]] && tar -tf "$sql_tar" "$sql_base" >/dev/null 2>&1; then
			SITE_TAR_WARNINGS=$((SITE_TAR_WARNINGS + 1))
			log "警告[tar]: 打包SQL文件期间检测到文件变更(退出码 1)，归档可读，按成功继续: $sql_dump_path"
		elif [[ $tar_rc -eq 1 ]]; then
			log "错误[DB_TAR_FAILED]: 打包SQL文件返回退出码 1，但归档不可读或缺少 SQL 文件: $sql_dump_path"
			rm -rf -- "$stage_dir"
			fail_pkg "$username" "$domain" "db" "$zst_sql_path" "DB_TAR_FAILED" "SQL 文件打包告警后归档不可读或缺少 SQL 文件"
			return 1
		elif [[ $tar_rc -ne 0 ]]; then
			log "错误[DB_TAR_FAILED]: 打包SQL文件失败(退出码 $tar_rc): $sql_dump_path"
			rm -rf -- "$stage_dir"
			fail_pkg "$username" "$domain" "db" "$zst_sql_path" "DB_TAR_FAILED" "SQL 文件打包失败(退出码 $tar_rc)"
			return 1
		fi
		if ! mv -f -- "$sql_tar" "$sql_dump_path"; then
			log "错误[DB_RENAME_FAILED]: 重命名SQL归档失败: $sql_tar"
			rm -rf -- "$stage_dir"
			fail_pkg "$username" "$domain" "db" "$zst_sql_path" "DB_RENAME_FAILED" "重命名SQL归档失败"
			return 1
		fi
		log_stage "SQL打包" "完成: $sql_tar -> $sql_dump_path"

		log_stage "压缩" "开始: $sql_dump_path -> $stage_zst (zstd -T${ZSTD_THREADS})"
		if ! zstd -T"$ZSTD_THREADS" --rm -f "$sql_dump_path"; then
			log "错误[DB_ZSTD_FAILED]: 压缩SQL文件失败: $sql_dump_path"
			rm -rf -- "$stage_dir"
			fail_pkg "$username" "$domain" "db" "$zst_sql_path" "DB_ZSTD_FAILED" "zstd 压缩SQL文件失败"
			return 1
		fi
		if [[ ! -f "$stage_zst" ]]; then
			log "错误[DB_ZSTD_FAILED]: 未生成预期的SQL压缩文件: $stage_zst"
			rm -rf -- "$stage_dir"
			fail_pkg "$username" "$domain" "db" "$zst_sql_path" "DB_ZSTD_FAILED" "zstd 未生成预期SQL压缩文件"
			return 1
		fi
		log_stage "压缩" "完成: $stage_zst"
		if ! verify_zstd_archive "$stage_zst"; then
			rm -rf -- "$stage_dir"
			fail_pkg "$username" "$domain" "db" "$zst_sql_path" "DB_VERIFY_FAILED" "${VERIFY_FAILURE_REASON:-zstd 完整性校验失败}"
			return 1
		fi
		if ! chmod 600 -- "$stage_zst"; then
			log "错误[DB_CHMOD_FAILED]: 设置SQL备份文件权限失败: $stage_zst"
			rm -rf -- "$stage_dir"
			fail_pkg "$username" "$domain" "db" "$zst_sql_path" "DB_CHMOD_FAILED" "设置数据库包权限失败"
			return 1
		fi
		if ! atomic_replace_file "$stage_zst" "$zst_sql_path"; then
			log "错误[DB_REPLACE_FAILED]: 替换SQL备份包失败: $stage_zst -> $zst_sql_path"
			rm -rf -- "$stage_dir"
			fail_pkg "$username" "$domain" "db" "$zst_sql_path" "DB_REPLACE_FAILED" "替换数据库包失败: $zst_sql_path"
			return 1
		fi

		rm -rf -- "$stage_dir"
		db_dumped=1
		log "数据库 $dbname 已导出并压缩到: $zst_sql_path"
		break
	done

	if [[ $db_dumped -eq 0 ]]; then
		if [[ -n "$dump_fail_detail" ]]; then
			failure_code="DB_DUMP_FAILED"
			failure_detail="mysqldump 导出失败: $dump_fail_detail"
		elif [[ -n "$empty_detail" ]]; then
			failure_code="DB_EMPTY"
			failure_detail="数据库导出结果为空: $empty_detail"
		elif [[ -n "$probe_error_code" ]]; then
			failure_code="$probe_error_code"
			case "$probe_error_code" in
			DB_CONNECT_FAILED) failure_detail="无法连接 MySQL，未执行数据库导出: $probe_error_detail" ;;
			DB_ACCESS_DENIED) failure_detail="数据库访问被拒绝: $probe_error_detail" ;;
			*) failure_detail="数据库探测失败: $probe_error_detail" ;;
			esac
		else
			failure_code="DB_NOT_FOUND"
			failure_detail="未找到可用数据库(已尝试候选: ${candidate_text})"
		fi
		log "错误[${failure_code}]: 站点 $domain (用户 $username) 未完成数据库备份: $failure_detail"
		rm -rf -- "$stage_dir"
		fail_pkg "$username" "$domain" "db" "$zst_sql_path" "$failure_code" "$failure_detail"
		return 1
	fi

	if [[ "$IMMEDIATELY" == "true" ]]; then
		if ! rsync_pack "$zst_sql_path" "$username"; then
			local transfer_detail="${RSYNC_FAILURE_REASON:-rsync 上传失败}"
			log "错误[DB_TRANSFER_FAILED]: 数据库包上传失败: $transfer_detail"
			fail_pkg "$username" "$domain" "db" "$zst_sql_path" "DB_TRANSFER_FAILED" "$transfer_detail"
			return 1
		fi
		log "✅ 数据库备份已传输到远程服务器: ${REMOTE_PATH_BASE}/${username}/deployed"
	else
		log "✅ 数据库备份已保存到: $zst_sql_path"
	fi

	if ! create_tag "$zst_sql_path" "$username" "db"; then
		tag_file=$(get_tag_file "$username" "$zst_sql_path")
		log "错误[DB_TAG_FAILED]: 写入状态标记失败: $tag_file"
		fail_pkg "$username" "$domain" "db" "$zst_sql_path" "DB_TAG_FAILED" "写入状态标记失败: $tag_file"
		return 1
	fi
	write_progress_log "success" "$username" "$domain" "db" "$zst_sql_path"
	return 0
}

######################################
# Description:
# 	备份单个站点
# 函数会分析传入的站点根目录路径,按照约定的规则提取网站域名,构造合适的网站压缩包路径(包名和域名相关)
# 例如计算得出的域名为domain.com,那么会压缩得到domain.com.zst以及domain.com.sql.zst
# 注意,为了解压时流程的一致性等因素,这里的包在压缩成.zst文件之前都会先压缩成.tar文件,即便是当文件的.sql
# 不仅如此,作为过渡包到tar文件名中不会保留.tar,但是不要因为没有.tar就忽略了这个中间格式,在解压时不要漏掉用tar解压.
# tar包在zstd打包结束后,会自动移除,以节约空间.
######################################
backup_one_site() {
	local wp_dir="$1"
	local username="" domain export_domain dest_dir dest_path dest_db_path
	local site_label export_hint=""
	local do_dir=0 do_db=0 rc=0 lock_open=0
	local pkg_error_code pkg_error_detail

	SITE_PROGRESS_OUTCOME="failed"
	SITE_PROGRESS_LABEL="$wp_dir"
	SITE_PROGRESS_ERROR_CODE=""
	SITE_PROGRESS_ERROR_DETAIL=""

	_release_site_lock() {
		if [[ $lock_open -eq 1 ]]; then
			exec 8>&- || true
			lock_open=0
		fi
		return 0
	}

	if [[ -n "$FILTER_USER" ]]; then
		username="$FILTER_USER"
	else
		if ! extract_username_into username "$wp_dir" "$SRC_ROOT"; then
			set_site_failure "PATH_PARSE_FAILED" "无法从路径提取用户名: $wp_dir"
			log "错误[PATH_PARSE_FAILED]: 无法从路径 $wp_dir 提取用户名"
			return 1
		fi
	fi
	if [[ -z "$username" ]]; then
		set_site_failure "PATH_PARSE_FAILED" "站点路径用户名为空: $wp_dir"
		log "错误[PATH_PARSE_FAILED]: 站点路径 $wp_dir 的用户名为空"
		return 1
	fi

	if ! site_domain_from_path_into domain "$wp_dir"; then
		set_site_failure "PATH_PARSE_FAILED" "无法从路径提取域名: $wp_dir"
		log "错误[PATH_PARSE_FAILED]: 无法从路径 $wp_dir 提取域名"
		return 1
	fi
	resolve_export_domain_into export_domain "$domain"
	site_label="${username}/${domain}"
	if [[ "$export_domain" != "$domain" ]]; then
		site_label="${username}/${domain}→${export_domain}"
		export_hint="，导出为 $export_domain"
	fi
	SITE_PROGRESS_LABEL="$site_label"
	if [[ "${TASK_SEQUENCE_ENABLED:-0}" == "1" && -n "${PARALLEL_SEQ:-}" ]]; then
		CURRENT_TASK_PREFIX="#${PARALLEL_SEQ}/${RUN_TOTAL:-0} ${site_label}"
	else
		CURRENT_TASK_PREFIX="${site_label}"
	fi
	dest_dir="${DEST_ROOT}/${username}/deployed"
	dest_path="${dest_dir}/${export_domain}.zst"
	dest_db_path="${dest_dir}/${export_domain}.sql.zst"

	# 同一站点(目录包+数据库包)跨进程互斥，避免并发普通/强制备份相互覆盖；
	# 以导出名称加锁，防止不同源站点导出到同一目标名时发生覆盖
	if command -v flock &>/dev/null; then
		local lock_dir="${DEST_ROOT}/.locks/${username}"
		local lock_file="${lock_dir}/${export_domain}.lock"
		if ! mkdir -p -- "$lock_dir"; then
			set_site_failure "LOCK_FAILED" "无法创建站点锁目录: $lock_dir"
			log "错误[LOCK_FAILED]: 无法创建站点锁目录 $lock_dir"
			return 1
		fi
		if ! exec 8>>"$lock_file"; then
			set_site_failure "LOCK_FAILED" "无法打开站点锁文件: $lock_file"
			log "错误[LOCK_FAILED]: 无法打开站点锁文件 $lock_file"
			return 1
		fi
		if ! flock -w "$LOCK_WAIT_SECONDS" 8; then
			set_site_failure "LOCK_FAILED" "等待站点锁超时(${LOCK_WAIT_SECONDS}s): $lock_file"
			log "错误[LOCK_FAILED]: 等待站点锁超时(${LOCK_WAIT_SECONDS}s): $lock_file"
			exec 8>&- || true
			return 1
		fi
		lock_open=1
	fi

	if [[ "$MODE" == "dir" || "$MODE" == "full" ]]; then
		if [[ $FORCE -eq 1 ]] || ! is_pkg_completed "$dest_path" "$username"; then
			do_dir=1
		else
			log "[跳过[dir]] 发现已完成备份 $dest_path,[user: $username]"
		fi
	fi
	if [[ "$MODE" == "db" || "$MODE" == "full" ]]; then
		if [[ $FORCE -eq 1 ]] || ! is_pkg_completed "$dest_db_path" "$username"; then
			do_db=1
		else
			log "[跳过[db]] 发现已完成备份 $dest_db_path,[user: $username]"
		fi
	fi

	if [[ $do_dir -eq 0 && $do_db -eq 0 ]]; then
		log "[跳过[$MODE]] 站点 $domain${export_hint} 的备份均已完成，跳过。"
		SITE_PROGRESS_OUTCOME="skipped"
		_release_site_lock
		return 0
	fi

	# 强制重新导出前先使旧成功标记失效，避免失败后普通运行仍按旧标记跳过
	if [[ $FORCE -eq 1 ]] && tags_enabled; then
		if [[ $do_dir -eq 1 ]]; then
			if ! remove_tag "$dest_path" "$username"; then
				set_site_failure "TAG_REMOVE_FAILED" "清除目录包旧状态标记失败: $dest_path"
				log "错误[TAG_REMOVE_FAILED]: 清除目录包旧状态标记失败: $dest_path"
				_release_site_lock
				return 1
			fi
		fi
		if [[ $do_db -eq 1 ]]; then
			if ! remove_tag "$dest_db_path" "$username"; then
				set_site_failure "TAG_REMOVE_FAILED" "清除数据库包旧状态标记失败: $dest_db_path"
				log "错误[TAG_REMOVE_FAILED]: 清除数据库包旧状态标记失败: $dest_db_path"
				_release_site_lock
				return 1
			fi
		fi
	fi

	log "📦 正在备份站点[根目录]: $wp_dir，用户 $username，域名 $domain${export_hint}; [$MODE]..."
	if ! mkdir -p -- "$dest_dir"; then
		set_site_failure "DEST_PREPARE_FAILED" "无法创建备份目录: $dest_dir"
		log "错误[DEST_PREPARE_FAILED]: 无法创建备份目录 $dest_dir"
		_release_site_lock
		return 1
	fi

	if [[ $do_dir -eq 1 ]]; then
		if ! backup_site_dir "$wp_dir" "$username" "$domain" "$export_domain" "$dest_path"; then
			rc=1
			pkg_error_code="${LAST_ERROR_CODE:-DIR_UNKNOWN}"
			pkg_error_detail="${LAST_ERROR_DETAIL:-目录包备份失败}"
			append_site_failure "$pkg_error_code" "目录包: $pkg_error_detail"
		fi
	fi
	if [[ $do_db -eq 1 ]]; then
		if ! backup_site_db "$username" "$domain" "$export_domain" "$dest_dir" "$dest_db_path" "$wp_dir"; then
			rc=1
			pkg_error_code="${LAST_ERROR_CODE:-DB_UNKNOWN}"
			pkg_error_detail="${LAST_ERROR_DETAIL:-数据库包备份失败}"
			append_site_failure "$pkg_error_code" "数据库包: $pkg_error_detail"
		fi
	fi
	if [[ $rc -eq 0 ]]; then
		SITE_PROGRESS_OUTCOME="success"
	else
		SITE_PROGRESS_OUTCOME="failed"
	fi
	_release_site_lock
	return "$rc"
}

# GNU parallel 的工作进程入口: 调用单站点备份并记录运行进度与结束状态
run_backup_one_site() {
	local wp_dir="$1"
	local rc=0 start_epoch end_epoch duration_seconds
	SITE_PROGRESS_OUTCOME="failed"
	SITE_PROGRESS_LABEL="$wp_dir"
	SITE_PROGRESS_ERROR_CODE=""
	SITE_PROGRESS_ERROR_DETAIL=""
	SITE_TAR_WARNINGS=0
	SITE_TRANSFER_FILES=0
	SITE_TRANSFER_FAILED=0
	SITE_TRANSFER_BYTES=0
	SITE_TRANSFER_MS=0
	CURRENT_TASK_PREFIX=""
	if [[ "${TASK_SEQUENCE_ENABLED:-0}" == "1" && -n "${PARALLEL_SEQ:-}" ]]; then
		CURRENT_TASK_PREFIX="#${PARALLEL_SEQ}/${RUN_TOTAL:-0}"
	fi
	log "开始任务: $wp_dir"

	printf -v start_epoch '%(%s)T' -1
	if backup_one_site "$wp_dir"; then
		rc=0
	else
		rc=$?
	fi
	printf -v end_epoch '%(%s)T' -1
	duration_seconds=$((end_epoch - start_epoch))
	((duration_seconds < 0)) && duration_seconds=0
	record_site_progress "${SITE_PROGRESS_OUTCOME:-failed}" "${SITE_PROGRESS_LABEL:-$wp_dir}" "$duration_seconds" "$SITE_TAR_WARNINGS" "${SITE_PROGRESS_ERROR_CODE:-}" "${SITE_PROGRESS_ERROR_DETAIL:-}" "$SITE_TRANSFER_FILES" "$SITE_TRANSFER_FAILED" "$SITE_TRANSFER_BYTES" "$SITE_TRANSFER_MS"
	return "$rc"
}

cleanup() {
	local rc=$?
	if [[ -n "${WORK_TMP_DIR:-}" && -d "$WORK_TMP_DIR" ]]; then
		rm -rf -- "$WORK_TMP_DIR" 2>/dev/null || true
	fi
	trap - EXIT
	exit "$rc"
}

prepare_whitelists() {
	local spec src dst
	if [[ -n "$SITE_ROOT" ]]; then
		WHITELIST_SITE="${WORK_TMP_DIR}/site_whitelist.txt"
		printf '%s\n' "$SITE_ROOT" >"$WHITELIST_SITE" || die "无法写入临时站点白名单文件"
	fi
	if [[ -n "$FILTER_USER" ]]; then
		VALID_USERS="${WORK_TMP_DIR}/user_whitelist.txt"
		printf '%s\n' "$FILTER_USER" >"$VALID_USERS" || die "无法写入临时用户白名单文件"
	fi
	if [[ -n "$EXPORT_AS_NAME" || ${#RENAME_SPECS[@]} -gt 0 ]]; then
		RENAME_MAP_FILE="${WORK_TMP_DIR}/rename_map.tsv"
		: >"$RENAME_MAP_FILE" || die "无法创建改名映射文件: $RENAME_MAP_FILE"
		if [[ -n "$EXPORT_AS_NAME" ]]; then
			printf '%s\t%s\n' "$SITE_ROOT" "$EXPORT_AS_NAME" >>"$RENAME_MAP_FILE" || die "无法写入改名映射文件: $RENAME_MAP_FILE"
			log "改名导出映射: $SITE_ROOT -> $EXPORT_AS_NAME"
		else
			# --rename 同时充当站点白名单，只扫描映射中列出的源域名
			WHITELIST_SITE="${WORK_TMP_DIR}/rename_site_whitelist.txt"
			: >"$WHITELIST_SITE" || die "无法创建改名站点白名单文件: $WHITELIST_SITE"
			for spec in "${RENAME_SPECS[@]}"; do
				src="${spec%%=*}"
				dst="${spec#*=}"
				printf '%s\t%s\n' "$src" "$dst" >>"$RENAME_MAP_FILE" || die "无法写入改名映射文件: $RENAME_MAP_FILE"
				printf '%s\n' "$src" >>"$WHITELIST_SITE" || die "无法写入改名站点白名单文件: $WHITELIST_SITE"
				log "改名导出映射: $src -> $dst"
			done
		fi
		export RENAME_MAP_FILE
	fi
}

# 判断目录是否为典型 WordPress 站点根目录(至少包含 wp-content 目录,允许其本身或 wp-content 为符号链接)
is_wordpress_root() {
	local wp_dir="$1"
	[[ -d "${wp_dir}/wp-content" ]]
}

# 查找指定目录下的典型 WordPress 站点根目录,将匹配路径追加到输出文件
find_wordpress_roots() {
	local base="$1"
	local min_depth="$2"
	local max_depth="$3"
	local out_file="$4"
	local found_file="${WORK_TMP_DIR}/find_wordpress.raw"
	local wp_dir

	: >"$found_file" || return 1
	if ! find "$base" -mindepth "$min_depth" -maxdepth "$max_depth" \( -type d -o -type l \) -name wordpress >"$found_file"; then
		log "警告: 扫描目录时出现错误: $base" >&2
	fi

	while IFS= read -r wp_dir || [[ -n "$wp_dir" ]]; do
		wp_dir="${wp_dir%$'\r'}"
		[[ -n "$wp_dir" ]] || continue
		if is_wordpress_root "$wp_dir"; then
			if ! printf '%s\n' "$wp_dir" >>"$out_file"; then
				return 1
			fi
		else
			log "警告: 跳过缺少 wp-content 目录的 wordpress 目录: $wp_dir" >&2
		fi
	done <"$found_file"
	return 0
}

append_find_results() {
	local base="$1"
	local min_depth="$2"
	local max_depth="$3"

	if [[ ! -d "$base" ]]; then
		log "警告: 目录不存在，跳过: $base" >&2
		return 0
	fi
	find_wordpress_roots "$base" "$min_depth" "$max_depth" "$SITE_LIST_RAW"
}

# 从扫描出的站点路径列表中提取一级用户名目录并去重排序
collect_valid_users_from_sites() {
	local sites_file="$1"
	local out_file="$2"
	local raw_users="${WORK_TMP_DIR}/auto_valid_users.raw"
	local wp_dir username

	: >"$raw_users" || return 1
	while IFS= read -r wp_dir || [[ -n "$wp_dir" ]]; do
		wp_dir="${wp_dir%$'\r'}"
		[[ -n "$wp_dir" ]] || continue
		if extract_username_into username "$wp_dir" "$SRC_ROOT"; then
			if ! printf '%s\n' "$username" >>"$raw_users"; then
				return 1
			fi
		fi
	done <"$sites_file"

	LC_ALL=C sort -u -- "$raw_users" >"$out_file" || return 1
	return 0
}

# 扫描源目录并按深度规则计算全部有效用户目录
compute_all_valid_users() {
	local out_file="$1"
	local raw_sites="${WORK_TMP_DIR}/all_sites_for_users.raw"

	: >"$raw_sites" || return 1
	find_wordpress_roots "$SRC_ROOT" $((MINDEPTH + 1)) $((MAXDEPTH + 1)) "$raw_sites" || return 1
	collect_valid_users_from_sites "$raw_sites" "$out_file"
}

log_auto_valid_users() {
	local users_file="$1"
	local -a users=()
	mapfile -t users <"$users_file"
	if [[ ${#users[@]} -eq 0 ]]; then
		log "自动计算出的有效用户目录: (无)"
	else
		log "自动计算出的有效用户目录(${#users[@]} 个):"
		local user
		for user in "${users[@]}"; do
			log "  - $user"
		done
	fi
}

scan_sites() {
	local raw="" target="${WORK_TMP_DIR}/sites.txt"
	raw="$SITE_LIST_RAW"
	: >"$raw" || die "无法创建临时站点列表文件"

	local auto_users=0
	if [[ "$VALID_USERS" == "auto" || (-z "$VALID_USERS" && -z "$FILTER_USER" && -z "$WHITELIST_SITE" && -z "$SITE_ROOT") ]]; then
		auto_users=1
	fi

	if [[ $auto_users -eq 1 ]]; then
		VALID_USERS_AUTO=1
		if [[ "$VALID_USERS" == "auto" ]]; then
			log "使用自动计算用户目录模式(-U auto): $SRC_ROOT"
		else
			log "未指定过滤条件，自动计算源目录全部有效用户目录: $SRC_ROOT"
		fi
		log "将在 $SRC_ROOT 下查找深度为 $((MINDEPTH + 1))-$((MAXDEPTH + 1)) 且包含 wp-content 的 wordpress 目录"
		append_find_results "$SRC_ROOT" $((MINDEPTH + 1)) $((MAXDEPTH + 1))
		VALID_USERS="${WORK_TMP_DIR}/auto_valid_users.txt"
		collect_valid_users_from_sites "$raw" "$VALID_USERS" || die "无法计算有效用户目录列表"
		log_auto_valid_users "$VALID_USERS"
	elif [[ -n "$VALID_USERS" ]]; then
		log "使用人员名白名单: $VALID_USERS"
		local -a valid_users=()
		mapfile -t valid_users < <(tr -d '\r' <"$VALID_USERS")
		log "有效用户列表:${valid_users[*]}"
		local user
		for user in "${valid_users[@]}"; do
			user=$(trim "$user")
			[[ -n "$user" ]] || continue
			[[ "$user" == \#* || "$user" == \;* ]] && continue
			log "扫描指定人员目录级别[$SRC_ROOT/$user]..."
			log "将在 $SRC_ROOT/$user 下查找深度为 $MINDEPTH-$MAXDEPTH 的 wordpress 目录"
			append_find_results "${SRC_ROOT}/${user}" "$MINDEPTH" "$MAXDEPTH"
		done
	elif [[ -n "$WHITELIST_SITE" ]]; then
		log "使用域名白名单文件: $WHITELIST_SITE"
		local -a sites=()
		mapfile -t sites < <(tr -d '\r' <"$WHITELIST_SITE")
		local site dir nullglob_was_set=0
		if shopt -q nullglob; then
			nullglob_was_set=1
		fi
		shopt -s nullglob
		for site in "${sites[@]}"; do
			site=$(trim "$site")
			[[ -n "$site" ]] || continue
			if [[ "$site" == \#* || "$site" == \;* ]]; then
				log "Jump line [$site]"
				continue
			fi
			local -a matches=("$SRC_ROOT"/*/"$site"/wordpress)
			if [[ ${#matches[@]} -eq 0 ]]; then
				log "[警告] 站点 $site 不存在"
				continue
			fi
			for dir in "${matches[@]}"; do
				if [[ ! -d "$dir" && ! -L "$dir" ]]; then
					log "[警告] 站点 $dir 不是有效目录或符号链接"
				elif ! is_wordpress_root "$dir"; then
					log "[警告] 站点 $dir 缺少 wp-content 目录，跳过"
				else
					printf '%s\n' "$dir" >>"$raw"
				fi
			done
		done
		if [[ $nullglob_was_set -eq 0 ]]; then
			shopt -u nullglob
		fi
	else
		log "未指定已知筛选模式，扫描源目录全部站点: $SRC_ROOT"
		append_find_results "$SRC_ROOT" $((MINDEPTH + 1)) $((MAXDEPTH + 1))
	fi

	if [[ ! -s "$raw" ]]; then
		: >"$target"
	else
		awk 'NF && !seen[$0]++' "$raw" >"$target" || die "整理站点列表失败"
	fi
	SITE_LIST_FILE="$target"
	return 0
}

plan_backups() {
	SITE_COUNT=0
	SITE_EXISTING=0
	SITE_TO_BACKUP=0
	DIR_TASKS=0
	DB_TASKS=0
	DIR_SKIPPED=0
	DB_SKIPPED=0
	: >"$JOBS_FILE" || die "无法创建临时任务列表文件"

	local wp_dir username domain export_domain dest_dir dest_path dest_db_path need_dir need_db export_hint=""
	while IFS= read -r wp_dir || [[ -n "$wp_dir" ]]; do
		[[ -n "$wp_dir" ]] || continue
		wp_dir="${wp_dir%$'\r'}"
		[[ -n "$wp_dir" ]] || continue

		if [[ -n "$FILTER_USER" ]]; then
			username="$FILTER_USER"
		else
			if ! extract_username_into username "$wp_dir" "$SRC_ROOT"; then
				log "警告: 无法从路径 $wp_dir 提取用户名，跳过"
				continue
			fi
		fi
		if [[ -z "$FILTER_USER" && -n "$VALID_USERS" && "$VALID_USERS_AUTO" != "1" ]] && ! is_user_in_whitelist "$username"; then
			log "[跳过] 用户 $username 不在白名单中，跳过处理"
			continue
		fi

		if ! site_domain_from_path_into domain "$wp_dir"; then
			log "警告: 无法从路径 $wp_dir 提取域名，跳过"
			continue
		fi
		resolve_export_domain_into export_domain "$domain"
		export_hint=""
		if [[ "$export_domain" != "$domain" ]]; then
			export_hint="(导出名 $export_domain)"
		fi
		((SITE_COUNT++)) || true
		dest_dir="${DEST_ROOT}/${username}/deployed"
		dest_path="${dest_dir}/${export_domain}.zst"
		dest_db_path="${dest_dir}/${export_domain}.sql.zst"
		need_dir=0
		need_db=0

		if [[ "$MODE" == "dir" || "$MODE" == "full" ]]; then
			if [[ $FORCE -eq 1 ]] || ! is_pkg_completed "$dest_path" "$username"; then
				need_dir=1
				((DIR_TASKS++)) || true
			else
				((DIR_SKIPPED++)) || true
				log "[跳过[dir]] 发现已完成备份 $dest_path,[user: $username]"
			fi
		fi
		if [[ "$MODE" == "db" || "$MODE" == "full" ]]; then
			if [[ $FORCE -eq 1 ]] || ! is_pkg_completed "$dest_db_path" "$username"; then
				need_db=1
				((DB_TASKS++)) || true
			else
				((DB_SKIPPED++)) || true
				log "[跳过[db]] 发现已完成备份 $dest_db_path,[user: $username]"
			fi
		fi

		if [[ $need_dir -eq 1 || $need_db -eq 1 ]]; then
			((SITE_TO_BACKUP++)) || true
			printf '%s\n' "$wp_dir" >>"$JOBS_FILE"
			if [[ $need_dir -eq 1 ]]; then
				if [[ $FORCE -eq 1 ]]; then
					if [[ -e "$dest_path" ]] || { tags_enabled && [[ -f "$(get_tag_file "$username" "$dest_path")" ]]; }; then
						log " 将强制覆盖已存在的压缩包 $dest_path"
					else
						log " 将强制重新导出压缩包 $dest_path"
					fi
				fi
				log "[任务[dir]] 将为站点 $domain${export_hint} 创建备份归档任务[$dest_path],请耐心等待"
			fi
			if [[ $need_db -eq 1 ]]; then
				if [[ $FORCE -eq 1 ]]; then
					if [[ -e "$dest_db_path" ]] || { tags_enabled && [[ -f "$(get_tag_file "$username" "$dest_db_path")" ]]; }; then
						log " 将强制覆盖已存在的压缩包 $dest_db_path"
					else
						log " 将强制重新导出压缩包 $dest_db_path"
					fi
				fi
				log "[任务[db]] 将为站点 $domain${export_hint} 创建备份归档任务[$dest_db_path],请耐心等待"
			fi
		else
			((SITE_EXISTING++)) || true
		fi
	done <"$SITE_LIST_FILE"
	return 0
}

check_dependencies() {
	[[ $DRY_RUN -eq 0 ]] || return 0
	[[ -s "$JOBS_FILE" ]] || return 0

	local missing=0 cmd
	local -a cmds=(tar zstd parallel)
	if [[ "$MODE" == "db" || "$MODE" == "full" ]]; then
		cmds+=(mysql mysqldump)
	fi
	if [[ "$IMMEDIATELY" == "true" ]]; then
		cmds+=(ssh rsync)
	fi

	for cmd in "${cmds[@]}"; do
		if ! isCommandInstalled "$cmd"; then
			log "错误: 缺少依赖命令 $cmd"
			missing=1
		fi
	done
	[[ $missing -eq 0 ]] || return 1

	if ! command -v flock &>/dev/null; then
		log "警告: 未安装 flock，站点并发锁、进度日志并发写入与运行进度累计将不可靠"
	fi
	if [[ "$MODE" == "db" || "$MODE" == "full" ]]; then
		if ! check_mysql_connection; then
			return 1
		fi
	fi
	if [[ "$IMMEDIATELY" == "true" ]]; then
		log "正在测试SSH连接到远程服务器 $REMOTE_HOST..."
		if ! ssh_test "$REMOTE_HOST" "$REMOTE_USER" "$REMOTE_PORT"; then
			log "错误: 无法连接到远程服务器 $REMOTE_HOST，请检查SSH连接参数和服务器状态"
			return 1
		fi
	fi
	return 0
}

init_log_file() {
	[[ $DRY_RUN -eq 0 ]] || return 0
	[[ -n "$LOG_FILE" ]] || return 0

	local log_dir header=""
	log_dir=$(dirname -- "$LOG_FILE")
	if ! mkdir -p -- "$log_dir"; then
		log "错误: 无法创建日志目录 $log_dir"
		exit 1
	fi
	LOG_HAS_ERROR_COLUMNS=0
	if [[ ! -s "$LOG_FILE" ]]; then
		if ! printf 'time,user,domain,mode,status,package,error_code,error_detail\n' >>"$LOG_FILE"; then
			log "错误: 无法写入日志文件 $LOG_FILE"
			exit 1
		fi
		LOG_HAS_ERROR_COLUMNS=1
	else
		IFS= read -r header <"$LOG_FILE" || true
		header="${header%$'\r'}"
		if [[ "$header" == *",error_code,error_detail" ]]; then
			LOG_HAS_ERROR_COLUMNS=1
		else
			log "提示: 已有 CSV 日志使用旧表头，本次继续按原 6 列格式追加，不写入失败原因列"
		fi
	fi
	return 0
}

log_run_summary() {
	load_progress_state

	local now elapsed duration_text rate_text rate_tenths actual_parallel
	printf -v now '%(%s)T' -1
	elapsed=$((now - SCRIPT_START_EPOCH))
	((elapsed < 0)) && elapsed=0
	format_duration_into duration_text "$elapsed"

	if ((elapsed > 0 && PROGRESS_DONE > 0)); then
		rate_tenths=$((PROGRESS_DONE * 600 / elapsed))
		printf -v rate_text '%d.%d 站点/分钟' $((rate_tenths / 10)) $((rate_tenths % 10))
	else
		rate_text="无法计算"
	fi
	actual_parallel="$PARALLEL_JOBS"
	if ((RUN_TOTAL < actual_parallel)); then
		actual_parallel="$RUN_TOTAL"
	fi

	log "📋 ===== 备份任务汇总 ====="
	log "站点统计: 匹配 $SITE_COUNT 个，计划跳过(已有备份) $SITE_EXISTING 个，计划执行 $RUN_TOTAL 个"
	log "包任务统计: 目录包 $DIR_TASKS 个，数据库包 $DB_TASKS 个"
	log "执行结果: 成功 $PROGRESS_SUCCESS 个，失败 $PROGRESS_FAILED 个，跳过 $PROGRESS_SKIPPED 个；已处理 $PROGRESS_DONE/$RUN_TOTAL 个"
	log "打包变更告警: $PROGRESS_WARNINGS 次(涉及 $PROGRESS_WARNING_SITES 个站点，相关包按成功处理)"
	log "耗时: $duration_text；平均速率: $rate_text；并行任务数上限: $PARALLEL_JOBS，本次实际并发不超过: $actual_parallel"
	if [[ "$IMMEDIATELY" == "true" ]]; then
		if ((PROGRESS_TRANSFER_FILES + PROGRESS_TRANSFER_FAILED == 0)); then
			log "传输统计: 本次未发生上传"
		else
			local transfer_size_text transfer_duration_text transfer_rate_text transfer_aggregate_text
			local run_elapsed_ms=0 run_elapsed_text="0.00秒"
			format_bytes_into transfer_size_text "$PROGRESS_TRANSFER_BYTES"
			if ((PROGRESS_TRANSFER_MS > 0)); then
				format_duration_ms_into transfer_duration_text "$PROGRESS_TRANSFER_MS"
				format_rate_into transfer_rate_text "$PROGRESS_TRANSFER_BYTES" "$PROGRESS_TRANSFER_MS"
			else
				transfer_duration_text="0.00秒"
				transfer_rate_text="无法计算"
			fi
			run_elapsed_ms=$((RUN_END_MS - RUN_START_MS))
			((run_elapsed_ms < 0)) && run_elapsed_ms=0
			if ((run_elapsed_ms > 0)); then
				format_duration_ms_into run_elapsed_text "$run_elapsed_ms"
			fi
			transfer_aggregate_text="无法计算"
			if ((run_elapsed_ms > 0 && PROGRESS_TRANSFER_BYTES > 0)); then
				format_rate_into transfer_aggregate_text "$PROGRESS_TRANSFER_BYTES" "$run_elapsed_ms"
			fi
			log "传输统计: 成功上传 $PROGRESS_TRANSFER_FILES 个包，共 $transfer_size_text；上传失败 $PROGRESS_TRANSFER_FAILED 次"
			log "传输速度: 各包上传耗时合计 $transfer_duration_text，单流加权平均速度 $transfer_rate_text；按并行执行耗时(${run_elapsed_text})折算聚合吞吐 $transfer_aggregate_text"
		fi
	fi
	if [[ -s "$PROGRESS_FAILED_FILE" ]]; then
		local -a failed_sites=()
		mapfile -t failed_sites <"$PROGRESS_FAILED_FILE"
		local -A failure_counts=()
		local line site code detail c label
		local -a codes=()
		for line in "${failed_sites[@]}"; do
			IFS=$'\t' read -r site code detail <<<"$line"
			[[ -n "$code" ]] || continue
			IFS=',' read -ra codes <<<"$code"
			for c in "${codes[@]}"; do
				[[ -n "$c" ]] || continue
				failure_counts["$c"]=$((${failure_counts["$c"]:-0} + 1))
			done
		done
		if ((${#failure_counts[@]} > 0)); then
			log "失败原因统计:"
			while IFS= read -r c; do
				[[ -n "$c" ]] || continue
				label=$(failure_code_label "$c")
				log "  - $c(${label}): ${failure_counts[$c]} 个站点"
			done < <(printf '%s\n' "${!failure_counts[@]}" | LC_ALL=C sort)
		fi
		log "失败站点列表(${#failed_sites[@]} 个):"
		for line in "${failed_sites[@]}"; do
			IFS=$'\t' read -r site code detail <<<"$line"
			if [[ -n "$code" && -n "$detail" ]]; then
				log "  - $site [$code] $detail"
			elif [[ -n "$code" ]]; then
				log "  - $site [$code]"
			elif [[ -n "$detail" ]]; then
				log "  - $site $detail"
			else
				log "  - $site"
			fi
		done
	else
		log "失败站点列表: 无"
	fi
	if [[ -n "$LOG_FILE" ]]; then
		log "CSV 进度日志: $LOG_FILE"
	fi
	return 0
}

run_jobs() {
	if [[ ! -s "$JOBS_FILE" ]]; then
		log "没有需要备份的站点。"
		return 0
	fi
	if [[ $DRY_RUN -eq 1 ]]; then
		log "[预览] 共 $SITE_TO_BACKUP 个站点待备份，包任务 $((DIR_TASKS + DB_TASKS)) 个(目录包 $DIR_TASKS 个，数据库包 $DB_TASKS 个)，未实际执行"
		return 0
	fi

	PROGRESS_STATE_FILE="${WORK_TMP_DIR}/run_progress.state"
	PROGRESS_FAILED_FILE="${WORK_TMP_DIR}/failed_sites.txt"
	PROGRESS_LOCK_FILE="${WORK_TMP_DIR}/run_progress.lock"
	RUN_TOTAL="$SITE_TO_BACKUP"
	local prefix_desc="[用户/域名]"
	if ((PARALLEL_JOBS > 1 && RUN_TOTAL > 1)); then
		TASK_SEQUENCE_ENABLED=1
		prefix_desc="[#任务序号/任务总数 用户/域名]"
	else
		TASK_SEQUENCE_ENABLED=0
	fi
	if ! printf 'success=0\nfailed=0\nskipped=0\nwarnings=0\nwarning_sites=0\ndone=0\ntransfer_files=0\ntransfer_failed=0\ntransfer_bytes=0\ntransfer_ms=0\n' >"$PROGRESS_STATE_FILE"; then
		log "错误: 无法初始化进度统计文件: $PROGRESS_STATE_FILE"
		return 1
	fi
	: >"$PROGRESS_FAILED_FILE" || {
		log "错误: 无法初始化失败站点列表文件: $PROGRESS_FAILED_FILE"
		return 1
	}
	export PROGRESS_STATE_FILE PROGRESS_FAILED_FILE PROGRESS_LOCK_FILE RUN_TOTAL SCRIPT_START_EPOCH TASK_SEQUENCE_ENABLED

	export -f backup_one_site backup_site_dir backup_site_db wp_config_db_name_into
	export -f extract_username_into site_domain_from_path_into resolve_export_domain_into normalize_path log log_stage build_mysql_args mysql_cmd mysqldump_cmd
	export -f get_tag_file tags_enabled is_pkg_completed create_tag remove_tag
	export -f write_progress_log shell_single_quote verify_zstd_archive atomic_replace_file rsync_pack
	export -f run_backup_one_site record_site_progress _update_progress_locked load_progress_state
	export -f format_clock_into format_duration_into now_ms_into format_bytes_into format_duration_ms_into format_rate_into
	export -f sanitize_detail_into failure_code_label csv_escape_into read_first_line_into
	export -f fail_pkg set_site_failure append_site_failure

	log "开始并行执行: 共 $RUN_TOTAL 个站点任务，并行上限 $PARALLEL_JOBS，站点日志前缀为${prefix_desc}"
	if [[ "$IMMEDIATELY" == "true" ]]; then
		log "即时传输由各站点工作进程在导出校验后独立执行 rsync 上传，多流共享链路带宽"
	fi

	now_ms_into RUN_START_MS
	local parallel_status=0
	if ! parallel --line-buffer -j "$PARALLEL_JOBS" -a "$JOBS_FILE" run_backup_one_site; then
		parallel_status=1
		log "错误: 部分站点备份失败，请检查上方日志和下方失败站点列表。"
	else
		log "✅ 所有待备份站点任务执行完成。"
	fi
	now_ms_into RUN_END_MS
	log_run_summary
	return "$parallel_status"
}

main() {
	init_log_color
	parse_args "$@"

	if [[ "$STRICT_MODE" == "true" ]]; then
		set -euo pipefail
		trap 'echo "Error: 命令在行 $LINENO 执行失败 (退出码:$?)." >&2' ERR
	fi

	validate_config
	printf -v SCRIPT_START_EPOCH '%(%s)T' -1

	if [[ "$LIST_VALID_USERS" == "1" ]]; then
		WORK_TMP_DIR=$(mktemp -d "${TMPDIR:-/tmp}/get_site_pkgs.XXXXXX") || die "无法创建临时目录"
		trap cleanup EXIT
		trap 'exit 130' INT
		trap 'exit 143' TERM
		local users_file="${WORK_TMP_DIR}/valid_users.txt"
		compute_all_valid_users "$users_file" || die "无法计算有效用户目录列表"
		if [[ -s "$users_file" ]]; then
			cat -- "$users_file"
		fi
		exit 0
	fi

	# 导出子进程需要的变量(数组无法通过export传递给并行子进程,子进程内重新构建MYSQL_ARGS)
	export FILTER_USER DEST_ROOT FORCE DRY_RUN VALID_USERS MINDEPTH MAXDEPTH
	export MODE IMMEDIATELY ENABLE_TAG STATUS_TAG_DIR LOG_FILE SRC_ROOT ZSTD_THREADS LOCK_WAIT_SECONDS
	export HOSTNAME REMOTE_HOST REMOTE_USER REMOTE_PORT REMOTE_ADMINER_NAME REMOTE_PATH_BASE
	export MYSQL_HOST MYSQL_PORT MYSQL_USER MYSQL_PASS LOG_HAS_ERROR_COLUMNS LOG_COLOR

	log "脚本版本: $VERSION_UTILS"
	log "备份模式: $MODE"
	log "即时传输: $IMMEDIATELY"
	log "状态标记模式: $(if tags_enabled; then printf 'true'; else printf 'false'; fi)"
	log "状态标记目录: $STATUS_TAG_DIR"
	log "将使用并行任务数: $PARALLEL_JOBS"
	log "zstd线程数: $ZSTD_THREADS"

	WORK_TMP_DIR=$(mktemp -d "${TMPDIR:-/tmp}/get_site_pkgs.XXXXXX") || die "无法创建临时目录"
	trap cleanup EXIT
	trap 'exit 130' INT
	trap 'exit 143' TERM
	SITE_LIST_RAW="${WORK_TMP_DIR}/sites.raw"
	JOBS_FILE="${WORK_TMP_DIR}/jobs.txt"

	check_listfile "$VALID_USERS"
	check_listfile "$WHITELIST_SITE"
	prepare_whitelists

	if [[ -n "$SITE_ROOT" ]]; then
		log "指定备份站点:SITE_ROOT=$SITE_ROOT"
	fi
	log "正在扫描匹配的 wordpress 目录..."
	scan_sites

	log "已匹配到的站点列表:"
	if [[ -s "$SITE_LIST_FILE" ]]; then
		nl -ba "$SITE_LIST_FILE"
	else
		log "(无)"
	fi

	plan_backups

	if [[ $SITE_COUNT -eq 0 ]]; then
		if [[ -n "$FILTER_USER" ]]; then
			log "未找到用户 $FILTER_USER 的 wordpress 站点"
		elif [[ "$VALID_USERS_AUTO" == "1" ]]; then
			log "自动计算的有效用户目录中未找到需要处理的 wordpress 站点"
		elif [[ -n "$VALID_USERS" ]]; then
			log "根据用户目录白名单文件 $VALID_USERS 未找到需要处理的 wordpress 站点"
		elif [[ -n "$WHITELIST_SITE" ]]; then
			log "根据站点白名单文件 $WHITELIST_SITE 未找到需要处理的 wordpress 站点"
		else
			log "未找到任何满足指定条件的 wordpress 站点"
		fi
	else
		log "查找完成，共匹配到 $SITE_COUNT 个站点"
		log "其中 $SITE_EXISTING 个站点无需处理(已有完成备份)，$SITE_TO_BACKUP 个站点需要备份"
		log "待备份包任务: 共 $((DIR_TASKS + DB_TASKS)) 个(目录包 $DIR_TASKS 个，数据库包 $DB_TASKS 个；已有并跳过: 目录包 $DIR_SKIPPED 个，数据库包 $DB_SKIPPED 个)"
		if [[ $FORCE -eq 1 ]]; then
			log "使用 --force 选项将强制重新导出，并在新包校验成功后原子替换已有备份"
		fi
	fi

	init_log_file

	if ! check_dependencies; then
		exit 1
	fi

	if ! run_jobs; then
		exit 1
	fi
	exit 0
}

main "$@"
