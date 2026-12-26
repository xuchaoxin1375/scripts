#!/usr/bin/env bash
set -euo pipefail

# =============================================================================
# 脚本名称: deploy_recovery_sites.sh
# 功能描述: 按源域名映射逐站调用 deploy_wp_full.sh 部署已拉取的迁移包
# 用法:     bash deploy_recovery_sites.sh [选项]
# 说明:     每站一次调用部署脚本（同时处理该站站点包与 SQL 包）；按 mapping
#           文件第二列传入目标新域名；默认保留压缩包以便追溯。
#           支持固定 worker 池、标准进度/心跳/汇总、持久化逐项结果与状态、
#           单写者锁、中断标记、对账报告与失败/中断续跑。
# =============================================================================

VERSION=20261225.1613

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
PACK_ROOT="${PACK_ROOT:-/srv/uploads/uploader/recovery}"
MAPPING_FILE="$HOME/migrate.txt"
DEPLOY_SCRIPT="$SCRIPT_DIR/../deploy_wp_full.sh"
PLAN_FILE=""
STATUS_DIR=""
LOG_DIR=""
RESULTS_FILE=""
RESULTS_DIR=""
JOBS=4
MAX_JOBS=16
ONLY_DOMAINS=""
DRY_RUN=0
FORCE=0
REMOVE_AFTER=0
REPORT=0
QUIET=0
VERBOSE=0
LOG_LEVEL=standard
PROGRESS_INTERVAL=30
HEARTBEAT_INTERVAL=30
TERMINATE_TIMEOUT=5
REWRITE_TEMPLATE="${REWRITE_TEMPLATE:-/www/sh/nginx_conf/RewriteRules.LF.conf}"
REWRITE_DIR="${REWRITE_DIR:-/www/server/panel/vhost/rewrite}"
WWWROOT="${WWWROOT:-/www/wwwroot}"
DB_USER_OPT=""
DB_PASSWORD_OPT=""
DB_HOST_OPT=""
DB_PORT_OPT=""

TMP_WORK_DIR=""
STAGE_ROOT=""
STAMP=""
RUN_ID=""
RUN_START_EPOCH=0
STOPPING=0
PENDING_QUEUE_FILE=""
SKIPPED_FILE=""
CONFLICT_FILE=""
QUEUE_COUNTER=""
QUEUE_LOCK=""
WORKER_TOTAL=0
PEAK_ACTIVE=0
ACTIVE_NOW=0
PENDING_TOTAL=0
SKIPPED_TOTAL=0
PLAN_TOTAL=0
RETRY_FAILED=0
RETRY_INTERRUPTED=0
FORCED_TOTAL=0
CONFLICTS=0
MAPPING_CONFLICTS=0
declare -A HB_LAST=()
declare -A PKG_SITE_PATH=()
declare -A PKG_SQL_PATH=()

M_SOURCE=""
M_STATE=""
M_TARGET=""
M_USER=""
M_LAYER=""
M_RUN_ID=""
M_WORKER=""
M_TASK_INDEX=""
M_TASK_TOTAL=""
M_STARTED_AT=""
M_STARTED_EPOCH=""
M_UPDATED_EPOCH=""
M_ELAPSED=""
M_EXIT_CODE=""
M_NOTE=""
M_LOG=""
M_RESULT=""
WORKER_PIDS=()

SELECTED_MARKER_STATE=""

timestamp() {
	date '+%Y-%m-%d %H:%M:%S'
}

epoch_ns() {
	date '+%s%N'
}

format_duration() {
	local total_sec=${1:-0}
	((total_sec < 0)) && total_sec=0
	local hour=$((total_sec / 3600))
	local minute=$(((total_sec % 3600) / 60))
	local second=$((total_sec % 60))
	if ((hour > 0)); then
		printf '%dh%02dm%02ds' "$hour" "$minute" "$second"
	elif ((minute > 0)); then
		printf '%dm%02ds' "$minute" "$second"
	else
		printf '%ds' "$second"
	fi
}

log() {
	[[ "$LOG_LEVEL" == "quiet" ]] && return 0
	printf '[%s] %s\n' "$(timestamp)" "$*" >&2
}

notice() {
	printf '[%s] %s\n' "$(timestamp)" "$*" >&2
}

warn() {
	printf '[%s] 警告: %s\n' "$(timestamp)" "$*" >&2
}

die() {
	printf '[%s] 错误: %s\n' "$(timestamp)" "$*" >&2
	exit 2
}

fatal() {
	printf '[%s] 错误: %s\n' "$(timestamp)" "$*" >&2
	exit 1
}

usage() {
	cat <<EOF
逐站调用 deploy_wp_full.sh 部署迁移包，支持进度、心跳、状态持久化与对账恢复。version:$VERSION

用法:
  $(basename "$0") [选项]

工作模式:
  默认模式      单写者锁定状态目录 -> 校验映射与包配对 -> 校验/对账状态 -> 固定 worker 池部署 -> 写入结果清单
  --dry-run     只生成计划并检查状态/目标目录冲突，不创建状态/日志目录、不获取锁、不部署
  --report      只读对账：结合已有计划文件与状态目录输出每站状态 TSV 与汇总，不改写状态或目标文件

选项:
  --pack-root <dir>          迁移包根目录（默认: $PACK_ROOT）
  -f, --mapping-file <file>  源域名与目标域名映射（默认: \$HOME/migrate.txt，两列制表符/空格分隔）
  --deploy-script <file>     部署脚本路径（默认: 与 backup_sites 同级的 deploy_wp_full.sh）
  --plan <file>              计划 TSV；默认模式输出到 <pack-root>/deploy_plan_<时间戳>.tsv，--report 必填
  --status-dir <dir>         状态标记目录（默认: <pack-root>/deploy_status）
  --log-dir <dir>            每站完整日志与持久逐项结果目录（默认: <pack-root>/deploy_logs_<时间戳>）
  --results <file>           最终结果 TSV（默认: <pack-root>/deploy_results_<时间戳>.tsv）
  -j, --jobs <n>             固定 worker 数（默认: 4，范围 1-$MAX_JOBS）
  --only <domains>           仅处理指定源域名，逗号分隔
  --db-user <user>           数据库用户名（传给 deploy_wp_full.sh 的 --db-user）
  --db-pass, --db-password <pass>
                             数据库密码（通过环境变量 DB_PASSWORD 传给部署脚本，不进入子进程参数或续跑命令）
  --db-host <host>           数据库主机（传给 deploy_wp_full.sh 的 --db-host）
  --db-port <port>           数据库端口，范围 1-65535（传给 deploy_wp_full.sh 的 --db-port）
  --remove-after-deploy      部署成功后删除该站两个压缩包；默认使用 -K 保留原包
  --force                    忽略有效完成标记、映射不一致与已有目标目录冲突并重新部署（覆盖目标站点目录与数据库）；不会清理旧目标目录、数据库、vhost/rewrite、日志与建站状态
  -n, --dry-run              干跑，不部署、不获取锁、不创建状态/日志目录
  --report                   只读对账模式，必须配合 --plan <计划文件>
  --quiet                    精简输出：仅错误/警告与最终汇总
  --verbose                  详细输出：额外流式显示部署子进程原始输出（逐行带 worker/task 前缀）
  --progress-interval <sec>  周期进度汇总间隔（默认: 30）
  --heartbeat-interval <sec> 活动任务心跳间隔（默认: 30）
  -h, --help                 显示帮助信息

前置条件:
  - mapping 文件每行两列：源域名 目标新域名；源、目标域名均需唯一且合法
  - pack-root 下包路径为 <sN>/<user>/deployed/<source>.zst 与 <source>.sql.zst；
    同一站的站点包与 SQL 包必须在同一 <sN>/<user>/deployed 目录；
    旧批次层目录（如 s1-2026-06）按 s1 处理并在部署时硬链接暂存，不移动原包；
    不符合该结构的包路径及未在映射中的包会被忽略并计入校验统计
  - 依赖 bash(4 及以上)、awk、find、sort、mysql、zstd、tar、nginx、flock、tail、sed、grep、tr、ps、sleep、stat 等
  - 目标伪静态模板与 rewrite 目录存在；本脚本不创建宝塔站点/nginx vhost
  - 以有权限写 /www/wwwroot 与 /www/server/panel/vhost/rewrite 的用户执行
  - 状态目录只允许一个写实例；锁文件为 <status-dir>/.deploy.lock

状态与恢复约定:
  - 每站状态原子写入 status-dir/<source>.{running,done,failed,interrupted}，旧版 <source>.done 标记兼容读取
  - 状态标记记录 target/user/layer 等身份字段；跳过完成项前校验与当前计划一致，映射不一致列为冲突
  - 映射不一致（mapping_mismatch）冲突会列出当前映射目标与状态标记中的旧 marker_target；确认旧目标部署错误且部署后无业务写入后，按 README.get_site_pkgs.md 的「目标映射写错后的重部署与旧实例清理」备份、用 --force 重部署并清理旧目标，不要只删除状态标记
  - 正常模式默认跳过有效 done；自动重试 failed 与 interrupted（含启动时发现的过期 running）
  - 无状态标记但目标目录已存在视为冲突并终止列出；--force 才显式覆盖；单写者锁始终生效
  - 每项结果先原子写入 <log-dir>/results.d/<source>.tsv，再切换状态标记；最终结果 TSV 增量更新并可由状态重建
  - 中断时终止 worker 及其子进程树（等待 TERMINATE_TIMEOUT=${TERMINATE_TIMEOUT}s 后升级 KILL），将在途项记为 interrupted
  - --quiet 仅保留错误/警告与最终汇总；进度、心跳、worker 事件写 stderr，--report 数据写 stdout
  - 退出码: 0 全部成功或跳过；1 存在失败/中断或运行失败；2 参数或输入错误；130/143 被中断
EOF
}

require_arg() {
	[[ $# -ge 2 && -n "$2" ]] || die "选项 $1 需要一个非空参数"
}

validate_positive_int() {
	local name="$1" value="$2" max="${3:-}"
	[[ "$value" =~ ^[1-9][0-9]*$ ]] || die "$name 必须是正整数: $value"
	if [[ -n "$max" ]] && ((value > max)); then
		die "$name 超出允许范围 1-$max: $value"
	fi
}

parse_args() {
	while [[ $# -gt 0 ]]; do
		case "$1" in
		-h | --help)
			usage
			exit 0
			;;
		--pack-root)
			require_arg "$@"
			PACK_ROOT="$2"
			shift 2
			;;
		-f | --mapping-file)
			require_arg "$@"
			MAPPING_FILE="$2"
			shift 2
			;;
		--deploy-script)
			require_arg "$@"
			DEPLOY_SCRIPT="$2"
			shift 2
			;;
		--plan)
			require_arg "$@"
			PLAN_FILE="$2"
			shift 2
			;;
		--status-dir)
			require_arg "$@"
			STATUS_DIR="$2"
			shift 2
			;;
		--log-dir)
			require_arg "$@"
			LOG_DIR="$2"
			shift 2
			;;
		--results)
			require_arg "$@"
			RESULTS_FILE="$2"
			shift 2
			;;
		-j | --jobs)
			require_arg "$@"
			JOBS="$2"
			shift 2
			;;
		--only)
			require_arg "$@"
			ONLY_DOMAINS="$2"
			shift 2
			;;
		--db-user)
			require_arg "$@"
			DB_USER_OPT="$2"
			shift 2
			;;
		--db-pass | --db-password)
			require_arg "$@"
			DB_PASSWORD_OPT="$2"
			shift 2
			;;
		--db-host)
			require_arg "$@"
			DB_HOST_OPT="$2"
			shift 2
			;;
		--db-port)
			require_arg "$@"
			validate_positive_int "--db-port" "$2" 65535
			DB_PORT_OPT="$2"
			shift 2
			;;
		--remove-after-deploy)
			REMOVE_AFTER=1
			shift
			;;
		--force)
			FORCE=1
			shift
			;;
		-n | --dry-run)
			DRY_RUN=1
			shift
			;;
		--report)
			REPORT=1
			shift
			;;
		--quiet)
			QUIET=1
			shift
			;;
		--verbose)
			VERBOSE=1
			shift
			;;
		--progress-interval)
			require_arg "$@"
			PROGRESS_INTERVAL="$2"
			shift 2
			;;
		--heartbeat-interval)
			require_arg "$@"
			HEARTBEAT_INTERVAL="$2"
			shift 2
			;;
		--)
			shift
			break
			;;
		-?*)
			echo "未知选项: $1" >&2
			usage >&2
			exit 2
			;;
		*)
			die "无法识别的参数: $1"
			;;
		esac
	done
	[[ $# -eq 0 ]] || die "存在无法识别的参数: $*"
	if ((QUIET == 1 && VERBOSE == 1)); then
		die "--quiet 与 --verbose 不能同时使用"
	fi
	if ((QUIET == 1)); then
		LOG_LEVEL=quiet
	elif ((VERBOSE == 1)); then
		LOG_LEVEL=verbose
	fi
	validate_positive_int "--jobs" "$JOBS" "$MAX_JOBS"
	validate_positive_int "--progress-interval" "$PROGRESS_INTERVAL" 3600
	validate_positive_int "--heartbeat-interval" "$HEARTBEAT_INTERVAL" 3600
	if ((REPORT == 1 && DRY_RUN == 1)); then
		die "--report 与 --dry-run 不能同时使用"
	fi
	if [[ -n "$DB_PASSWORD_OPT" ]]; then
		export DB_PASSWORD="$DB_PASSWORD_OPT"
	fi
}

trim_trailing_slashes() {
	local value="$1"
	while [[ "$value" != "/" && "$value" == */ ]]; do
		value="${value%/}"
	done
	printf '%s' "$value"
}

validate_config() {
	[[ -d "$PACK_ROOT" ]] || die "迁移包根目录不存在: $PACK_ROOT"
	PACK_ROOT=$(trim_trailing_slashes "$PACK_ROOT")
	[[ -r "$MAPPING_FILE" ]] || die "映射文件不存在或不可读: $MAPPING_FILE"
	[[ -r "$DEPLOY_SCRIPT" ]] || die "部署脚本不存在或不可读: $DEPLOY_SCRIPT"
	[[ -r "$REWRITE_TEMPLATE" ]] || die "伪静态模板不存在: $REWRITE_TEMPLATE"
	[[ -d "$REWRITE_DIR" && -w "$REWRITE_DIR" ]] || die "伪静态目录不存在或不可写: $REWRITE_DIR"
	[[ -d "$WWWROOT" && -w "$WWWROOT" ]] || die "站点根目录不存在或不可写: $WWWROOT"
	local dep
	for dep in bash awk find sort date mktemp dirname basename cp mkdir mv rm stat wc mysql zstd tar nginx \
		flock sleep tail head sed grep tr ps; do
		command -v "$dep" >/dev/null 2>&1 || fatal "缺少依赖命令: $dep"
	done
	STAMP=$(date '+%Y%m%d_%H%M%S')
	RUN_ID="${STAMP}-$$"
	PLAN_FILE="${PLAN_FILE:-$PACK_ROOT/deploy_plan_${STAMP}.tsv}"
	STATUS_DIR="${STATUS_DIR:-$PACK_ROOT/deploy_status}"
	LOG_DIR="${LOG_DIR:-$PACK_ROOT/deploy_logs_${STAMP}}"
	RESULTS_FILE="${RESULTS_FILE:-$PACK_ROOT/deploy_results_${STAMP}.tsv}"
	RESULTS_DIR="$LOG_DIR/results.d"
}

# shellcheck disable=SC2317 # 仅由 EXIT trap 调用，ShellCheck 会误判不可达
kill_tree() {
	local sig="$1"
	local pid="$2"
	local child
	while IFS= read -r child; do
		[[ -n "$child" ]] || continue
		kill_tree "$sig" "$child"
	done < <(ps -o pid= --ppid "$pid" 2>/dev/null || true)
	kill -s "$sig" "$pid" 2>/dev/null || true
}

# shellcheck disable=SC2317 # 由 trap/清理函数调用
terminate_active_worker_jobs() {
	local jobs_file="$TMP_WORK_DIR/active_jobs.$$.$RANDOM"
	jobs -pr >"$jobs_file" 2>/dev/null || true
	if [[ ! -s "$jobs_file" ]]; then
		rm -f -- "$jobs_file" || true
		return 0
	fi
	local -a pids=()
	local pid deadline
	while IFS= read -r pid; do
		[[ -n "$pid" ]] && pids+=("$pid")
	done <"$jobs_file"
	for pid in "${pids[@]}"; do
		kill_tree TERM "$pid"
	done
	deadline=$(($(date +%s) + TERMINATE_TIMEOUT))
	while :; do
		jobs -pr >"$jobs_file" 2>/dev/null || true
		if [[ ! -s "$jobs_file" ]]; then
			break
		fi
		if (($(date +%s) >= deadline)); then
			break
		fi
		sleep 0.2
	done
	for pid in "${pids[@]}"; do
		if kill -0 "$pid" 2>/dev/null; then
			kill_tree KILL "$pid"
		fi
	done
	for pid in "${pids[@]}"; do
		wait "$pid" 2>/dev/null || true
	done
	rm -f -- "$jobs_file" || true
}

# shellcheck disable=SC2317 # 仅由 EXIT trap 调用
cleanup() {
	if [[ -n "$TMP_WORK_DIR" && -d "$TMP_WORK_DIR" ]]; then
		terminate_active_worker_jobs || true
		rm -rf -- "$TMP_WORK_DIR" || true
	fi
	if [[ -n "$STAGE_ROOT" && -d "$STAGE_ROOT" ]]; then
		rm -rf -- "$STAGE_ROOT" || true
	fi
}
trap cleanup EXIT
trap 'handle_signal INT 130' INT
trap 'handle_signal TERM 143' TERM

build_plan() {
	local mapping_tsv="$TMP_WORK_DIR/mapping.tsv"
	local mapping_err="$TMP_WORK_DIR/mapping.err"
	local packages_raw="$TMP_WORK_DIR/packages.raw"
	local packages_err="$TMP_WORK_DIR/packages.err"
	local packages_stats="$TMP_WORK_DIR/packages.stats"
	local packages_awk_err="$TMP_WORK_DIR/packages.awk.err"
	local packages_paths="$TMP_WORK_DIR/package_paths.tsv"
	local plan_filtered="$TMP_WORK_DIR/plan.filtered.tsv"

	awk '
		function normalize(v,   s) {
			s = tolower(v)
			sub(/^[a-zA-Z][a-zA-Z0-9+.-]*:\/\//, "", s)
			sub(/[\/?#].*/, "", s)
			sub(/:.*/, "", s)
			sub(/\.$/, "", s)
			return s
		}
		{
			line = $0
			sub(/\r$/, "", line)
			sub(/^[ \t]+/, "", line)
			sub(/[ \t]+$/, "", line)
			if (line == "" || line ~ /^[#;]/) next
			n = split(line, f, /[ \t]+/)
			if (n < 2) {
				print "第 " NR " 行缺少目标域名: " line > "/dev/stderr"
				err++
				next
			}
			src = normalize(f[1])
			tgt = normalize(f[2])
			if (src !~ /^[a-z0-9][a-z0-9.-]*[a-z0-9]$/ || tgt !~ /^[a-z0-9][a-z0-9.-]*[a-z0-9]$/) {
				print "第 " NR " 行域名不合法: " f[1] " -> " f[2] > "/dev/stderr"
				err++
				next
			}
			if (src in src_seen) {
				print "重复源域名: " src "（第 " NR " 行）" > "/dev/stderr"
				err++
			}
			src_seen[src] = NR
			if (tgt in tgt_seen) {
				print "重复目标域名: " tgt "（第 " NR " 行）" > "/dev/stderr"
				err++
			}
			tgt_seen[tgt] = NR
			order[++count] = src
			target_of[src] = tgt
			print src "\t" tgt
		}
		END {
			for (i = 1; i <= count; i++) {
				src = order[i]
				tgt = target_of[src]
				if (tgt != src && (tgt in src_seen)) {
					print "目标域名与源域名冲突: " tgt > "/dev/stderr"
					err++
				}
			}
			if (err > 0) exit 1
		}
	' "$MAPPING_FILE" >"$mapping_tsv" 2>"$mapping_err" || {
		while IFS= read -r msg || [[ -n "$msg" ]]; do
			printf '[%s] 错误: %s\n' "$(timestamp)" "$msg" >&2
		done <"$mapping_err"
		die "映射文件校验失败: $MAPPING_FILE"
	}
	if [[ -s "$mapping_err" ]]; then
		while IFS= read -r msg || [[ -n "$msg" ]]; do
			printf '[%s] 错误: %s\n' "$(timestamp)" "$msg" >&2
		done <"$mapping_err"
		die "映射文件校验失败: $MAPPING_FILE"
	fi
	[[ -s "$mapping_tsv" ]] || die "映射文件中没有有效映射: $MAPPING_FILE"
	local mapping_count
	mapping_count=$(awk 'END { print NR + 0 }' "$mapping_tsv")
	log "映射校验通过: $MAPPING_FILE（有效映射 ${mapping_count} 条）"

	log "扫描迁移包根目录: $PACK_ROOT"
	find "$PACK_ROOT" -type f -name '*.zst' -path '*/deployed/*' -printf '%P\t%s\n' >"$packages_raw" || fatal "扫描迁移包失败: $PACK_ROOT"

	local awk_rc=0
	awk -v err_file="$packages_err" -v stats_file="$packages_stats" -v paths_file="$packages_paths" '
		BEGIN { FS = "\t" }
		FILENAME == ARGV[1] {
			m = $1
			order[++mcount] = m
			target_of[m] = $2
			is_mapped[m] = 1
			next
		}
		{
			p = $1
			sz = $2 + 0
			scanned++
			n = split(p, a, "/")
			base = a[n]
			if (base ~ /\.sql\.zst$/) {
				domain = base
				sub(/\.sql\.zst$/, "", domain)
				kind = "sql"
			} else if (base ~ /\.zst$/) {
				domain = base
				sub(/\.zst$/, "", domain)
				kind = "site"
			} else {
				domain = ""
				kind = ""
			}
			if (n != 4 || a[3] != "deployed" || a[1] !~ /^s[0-9]+([-_.].*)?$/) {
				ignored++
				if (domain != "" && (domain in is_mapped)) {
					ikey = domain SUBSEP kind
					ignored_count[ikey]++
					if (!(ikey in ignored_first)) ignored_first[ikey] = p
				}
				next
			}
			layer_dir = a[1]
			match(layer_dir, /^s[0-9]+/)
			layer = substr(layer_dir, RSTART, RLENGTH)
			user = a[2]
			if (!(domain in is_mapped)) {
				unmapped++
				next
			}
			matched++
			key = domain SUBSEP kind
			count[key]++
			if (count[key] == 1) all_paths[key] = p
			else all_paths[key] = all_paths[key] " 与 " p
			if (layer_dir == layer) {
				exact_count[key]++
				if (exact_count[key] == 1) {
					exact_layer[key] = layer
					exact_user[key] = user
					exact_path[key] = p
					exact_size[key] = sz
				}
			} else {
				nonexact_count[key]++
				if (nonexact_count[key] == 1) {
					nonexact_layer[key] = layer
					nonexact_user[key] = user
					nonexact_path[key] = p
					nonexact_size[key] = sz
				}
			}
		}
		END {
			for (i = 1; i <= mcount; i++) {
				d = order[i]
				for (j = 1; j <= 2; j++) {
					kind = (j == 1) ? "site" : "sql"
					key = d SUBSEP kind
					if (!(key in count)) continue
					ec = exact_count[key] + 0
					nc = nonexact_count[key] + 0
					if (ec == 1) {
						chosen_layer[key] = exact_layer[key]
						chosen_user[key] = exact_user[key]
						chosen_path[key] = exact_path[key]
						chosen_size[key] = exact_size[key]
						chosen_legacy[key] = 0
						if (nc > 0) ignored_dups += nc
					} else if (ec == 0 && nc == 1) {
						chosen_layer[key] = nonexact_layer[key]
						chosen_user[key] = nonexact_user[key]
						chosen_path[key] = nonexact_path[key]
						chosen_size[key] = nonexact_size[key]
						chosen_legacy[key] = 1
					} else {
						duplicates++
						print "同一域名同一类型存在多份包: " d " " kind " -> " all_paths[key] > err_file
					}
				}
				ks = d SUBSEP "site"
				kq = d SUBSEP "sql"
				if (!(ks in count)) {
					missing_site++
					msg = "缺少站点包: " d
					if (ks in ignored_count) {
						msg = msg "（同名包位于非标准路径: " ignored_first[ks]
						if (ignored_count[ks] > 1) msg = msg " 等 " ignored_count[ks] " 个"
						msg = msg "，请移动到 sN/user/deployed）"
					}
					print msg > err_file
				}
				if (!(kq in count)) {
					missing_sql++
					msg = "缺少 SQL 包: " d
					if (kq in ignored_count) {
						msg = msg "（同名包位于非标准路径: " ignored_first[kq]
						if (ignored_count[kq] > 1) msg = msg " 等 " ignored_count[kq] " 个"
						msg = msg "，请移动到 sN/user/deployed）"
					}
					print msg > err_file
				}
				if ((ks in chosen_path) && (kq in chosen_path)) {
					if (chosen_layer[ks] != chosen_layer[kq] || chosen_user[ks] != chosen_user[kq]) {
						mismatches++
						print "同站包不在同一层/用户: " d " site=" chosen_layer[ks] "/" chosen_user[ks] " sql=" chosen_layer[kq] "/" chosen_user[kq] > err_file
					} else {
						if (chosen_legacy[ks] == 1) legacy++
						if (chosen_legacy[kq] == 1) legacy++
						printf "%s\t%s\t%s\t%s\t%s\t%s\t%d\t%d\n", d, target_of[d], chosen_user[ks], chosen_layer[ks], chosen_path[ks], chosen_path[kq], chosen_size[ks], chosen_size[kq]
						printf "%s\t%s\t%s\n", d, chosen_path[ks], chosen_path[kq] > paths_file
					}
				}
			}
			printf "mapping\t%d\nscanned\t%d\nmatched\t%d\nignored\t%d\nunmapped\t%d\nlegacy\t%d\nmissing_site\t%d\nmissing_sql\t%d\nduplicates\t%d\nmismatches\t%d\nignored_dups\t%d\n", mcount, scanned, matched, ignored, unmapped, legacy, missing_site, missing_sql, duplicates, mismatches, ignored_dups > stats_file
			if (missing_site + missing_sql + duplicates + mismatches > 0) exit 1
		}
	' "$mapping_tsv" "$packages_raw" >"$TMP_WORK_DIR/plan.all.tsv" 2>"$packages_awk_err" || awk_rc=$?

	if [[ -s "$packages_awk_err" ]]; then
		while IFS= read -r msg || [[ -n "$msg" ]]; do
			printf '[%s] 错误: %s\n' "$(timestamp)" "$msg" >&2
		done <"$packages_awk_err"
	fi
	if [[ ! -s "$packages_stats" ]]; then
		fatal "包配对校验执行异常: awk 退出码=${awk_rc}（详见上方错误输出）"
	fi

	local -A pkg_stats=()
	while IFS=$'\t' read -r key value || [[ -n "$key" ]]; do
		[[ -n "$key" ]] && pkg_stats["$key"]="$value"
	done <"$packages_stats"
	log "[校验] 映射 ${pkg_stats[mapping]:-0} 个；扫描包 ${pkg_stats[scanned]:-0} 个（映射内命中 ${pkg_stats[matched]:-0} 个，采用非标准层目录 ${pkg_stats[legacy]:-0} 个；忽略非标准路径 ${pkg_stats[ignored]:-0} 个、未在映射 ${pkg_stats[unmapped]:-0} 个、非标准重复包 ${pkg_stats[ignored_dups]:-0} 个）"
	if [[ -s "$packages_err" ]]; then
		while IFS= read -r msg || [[ -n "$msg" ]]; do
			printf '[%s] 错误: %s\n' "$(timestamp)" "$msg" >&2
		done <"$packages_err"
	fi
	if ((awk_rc != 0)) || [[ -s "$packages_err" ]]; then
		fatal "包配对校验失败: 缺少站点包=${pkg_stats[missing_site]:-0} 缺少SQL包=${pkg_stats[missing_sql]:-0} 重复包=${pkg_stats[duplicates]:-0} 跨层/用户不一致=${pkg_stats[mismatches]:-0}（映射内命中=${pkg_stats[matched]:-0}，采用非标准层目录=${pkg_stats[legacy]:-0}，忽略非标准路径=${pkg_stats[ignored]:-0}，非标准重复包=${pkg_stats[ignored_dups]:-0}，详见上方日志）"
	fi

	if [[ -n "$ONLY_DOMAINS" ]]; then
		awk -F'\t' -v only="$ONLY_DOMAINS" '
			BEGIN {
				n = split(only, arr, ",")
				for (i = 1; i <= n; i++) {
					gsub(/^[ \t]+|[ \t]+$/, "", arr[i])
					if (arr[i] != "") want[arr[i]] = 1
				}
			}
			($1 in want) { print; found[$1] = 1; next }
			END {
				for (x in want) if (!(x in found)) {
					print "未在计划中找到源域名: " x > "/dev/stderr"
					err = 1
				}
				if (err) exit 1
			}
		' "$TMP_WORK_DIR/plan.all.tsv" >"$plan_filtered" || die "--only 指定的源域名无效: $ONLY_DOMAINS"
		mv -- "$plan_filtered" "$TMP_WORK_DIR/plan.all.tsv"
	fi

	[[ -s "$TMP_WORK_DIR/plan.all.tsv" ]] || fatal "部署计划为空"

	mkdir -p -- "$(dirname -- "$PLAN_FILE")" || fatal "无法创建计划目录: $(dirname -- "$PLAN_FILE")"
	{
		printf 'source_domain\ttarget_domain\tuser\tlayer\tsite_path\tsql_path\tsite_size\tsql_size\n'
		LC_ALL=C sort -t $'\t' -k1,1 "$TMP_WORK_DIR/plan.all.tsv"
	} >"$PLAN_FILE" || fatal "无法写入部署计划: $PLAN_FILE"

	local plan_count
	plan_count=$(awk 'END { print NR + 0 }' "$PLAN_FILE")
	((plan_count > 1)) || fatal "部署计划为空: $PLAN_FILE"
	PKG_SITE_PATH=()
	PKG_SQL_PATH=()
	if [[ -s "$packages_paths" ]]; then
		while IFS=$'\t' read -r d sp qp || [[ -n "$d" ]]; do
			[[ -n "$d" ]] || continue
			PKG_SITE_PATH["$d"]="$sp"
			PKG_SQL_PATH["$d"]="$qp"
		done <"$packages_paths"
	fi
	log "部署计划已生成: $PLAN_FILE（站点 $((plan_count - 1)) 个）"
}

validate_plan_file() {
	[[ -s "$PLAN_FILE" && -r "$PLAN_FILE" ]] || die "计划文件不存在或不可读: $PLAN_FILE"
	local header
	IFS= read -r header <"$PLAN_FILE" || die "计划文件为空: $PLAN_FILE"
	[[ "$header" == $'source_domain\ttarget_domain\tuser\tlayer\tsite_path\tsql_path\tsite_size\tsql_size' ]] ||
		die "计划文件表头不匹配: $PLAN_FILE"
}

parse_marker_file() {
	local file="$1"
	local default_state="$2"
	M_SOURCE=""
	M_STATE="$default_state"
	M_TARGET=""
	M_USER=""
	M_LAYER=""
	M_RUN_ID=""
	M_WORKER=""
	M_TASK_INDEX=""
	M_TASK_TOTAL=""
	M_STARTED_AT=""
	M_STARTED_EPOCH=""
	M_UPDATED_EPOCH=0
	M_ELAPSED=""
	M_EXIT_CODE=""
	M_NOTE=""
	M_LOG=""
	M_RESULT=""
	local line key val
	while IFS= read -r line || [[ -n "$line" ]]; do
		[[ "$line" == *=* ]] || continue
		key=${line%%=*}
		val=${line#*=}
		case "$key" in
		source) M_SOURCE="$val" ;;
		state) M_STATE="$val" ;;
		target) M_TARGET="$val" ;;
		user) M_USER="$val" ;;
		layer) M_LAYER="$val" ;;
		run_id) M_RUN_ID="$val" ;;
		worker) M_WORKER="$val" ;;
		task_index) M_TASK_INDEX="$val" ;;
		task_total) M_TASK_TOTAL="$val" ;;
		started_at) M_STARTED_AT="$val" ;;
		started_epoch) M_STARTED_EPOCH="$val" ;;
		updated_epoch) M_UPDATED_EPOCH="$val" ;;
		elapsed) M_ELAPSED="$val" ;;
		exit_code) M_EXIT_CODE="$val" ;;
		note) M_NOTE="$val" ;;
		log) M_LOG="$val" ;;
		result) M_RESULT="$val" ;;
		esac
	done <"$file"
	[[ "$M_UPDATED_EPOCH" =~ ^[0-9]+$ ]] || M_UPDATED_EPOCH=0
}

select_source_marker() {
	local source="$1"
	local state file epoch priority best_file="" best_state="" best_epoch=-1 best_priority=-1
	for state in "done" "failed" "interrupted" "running"; do
		file="$STATUS_DIR/${source}.${state}"
		[[ -f "$file" ]] || continue
		parse_marker_file "$file" "$state"
		epoch="$M_UPDATED_EPOCH"
		case "$state" in
		running) priority=1 ;;
		*) priority=3 ;;
		esac
		if ((epoch > best_epoch || (epoch == best_epoch && priority > best_priority))); then
			best_file="$file"
			best_state="$state"
			best_epoch="$epoch"
			best_priority="$priority"
		fi
	done
	if [[ -z "$best_file" ]]; then
		SELECTED_MARKER_STATE=""
		return 1
	fi
	parse_marker_file "$best_file" "$best_state"
	SELECTED_MARKER_STATE="${M_STATE:-$best_state}"
	return 0
}

marker_matches_plan() {
	local source="$1" target="$2" user="$3" layer="$4"
	[[ -z "$M_SOURCE" || "$M_SOURCE" == "$source" ]] || return 1
	[[ "$M_TARGET" == "$target" ]] || return 1
	[[ "$M_USER" == "$user" ]] || return 1
	[[ "$M_LAYER" == "$layer" ]] || return 1
	return 0
}

write_marker_atomic() {
	local final_path="$1"
	shift
	local dir tmp
	dir=$(dirname -- "$final_path")
	mkdir -p -- "$dir" || return 1
	tmp="$dir/.$(basename -- "$final_path").tmp.${BASHPID:-$$}.$RANDOM"
	if ! printf '%s\n' "$@" >"$tmp"; then
		rm -f -- "$tmp" 2>/dev/null || true
		return 1
	fi
	if ! mv -f -- "$tmp" "$final_path"; then
		rm -f -- "$tmp" 2>/dev/null || true
		return 1
	fi
	return 0
}

remove_other_state_files() {
	local source="$1"
	local keep_state="$2"
	local state file
	for state in "done" "failed" "interrupted" "running"; do
		[[ "$state" == "$keep_state" ]] && continue
		file="$STATUS_DIR/${source}.${state}"
		rm -f -- "$file" 2>/dev/null || true
	done
}

write_result_row() {
	local source="$1" target="$2" user="$3" layer="$4"
	local status="$5" rc="$6" elapsed="$7" note="$8" log_file="$9"
	local final_path="$RESULTS_DIR/${source}.tsv"
	local tmp="$RESULTS_DIR/.${source}.tsv.tmp.${BASHPID:-$$}.$RANDOM"
	if ! printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
		"$source" "$target" "$user" "$layer" "$status" "$rc" "$elapsed" "$note" "$log_file" >"$tmp"; then
		rm -f -- "$tmp" 2>/dev/null || true
		return 1
	fi
	if ! mv -f -- "$tmp" "$final_path"; then
		rm -f -- "$tmp" 2>/dev/null || true
		return 1
	fi
	return 0
}

normalize_stale_running_markers() {
	local file source count=0
	local now_epoch now_ns elapsed
	for file in "$STATUS_DIR"/*.running; do
		[[ -f "$file" ]] || continue
		source=${file##*/}
		source=${source%.running}
		parse_marker_file "$file" running
		now_epoch=$(date +%s)
		now_ns=$(epoch_ns)
		elapsed=0
		if [[ "$M_STARTED_EPOCH" =~ ^[0-9]+$ ]]; then
			elapsed=$((now_epoch - M_STARTED_EPOCH))
			((elapsed < 0)) && elapsed=0
		fi
		if write_marker_atomic "$STATUS_DIR/${source}.interrupted" \
			"source=${M_SOURCE:-$source}" \
			"target=${M_TARGET:-}" \
			"user=${M_USER:-}" \
			"layer=${M_LAYER:-}" \
			"state=interrupted" \
			"run_id=${M_RUN_ID:-}" \
			"worker=${M_WORKER:-}" \
			"task_index=${M_TASK_INDEX:-}" \
			"task_total=${M_TASK_TOTAL:-}" \
			"started_at=${M_STARTED_AT:-}" \
			"started_epoch=${M_STARTED_EPOCH:-0}" \
			"finished_at=$(timestamp)" \
			"finished_epoch=$now_epoch" \
			"updated_epoch=$now_ns" \
			"elapsed=$elapsed" \
			"exit_code=143" \
			"note=stale_running" \
			"log=${M_LOG:-}"; then
			rm -f -- "$file" 2>/dev/null || true
			count=$((count + 1))
		else
			warn "无法将过期进行中标记转为中断: $file"
		fi
	done
	if ((count > 0)); then
		warn "发现 $count 个过期进行中标记，已转为 interrupted 待重试"
	fi
}

record_conflict() {
	local source="$1" target="$2" user="$3" layer="$4" reason="$5"
	printf '%s\t%s\t%s\t%s\t%s\n' "$source" "$target" "$user" "$layer" "$reason" >>"$CONFLICT_FILE"
}

analyze_plan_state() {
	local mutate="$1"
	PLAN_TOTAL=0
	PENDING_TOTAL=0
	SKIPPED_TOTAL=0
	RETRY_FAILED=0
	RETRY_INTERRUPTED=0
	FORCED_TOTAL=0
	CONFLICTS=0
	MAPPING_CONFLICTS=0
	: >"$PENDING_QUEUE_FILE"
	: >"$SKIPPED_FILE"
	: >"$CONFLICT_FILE"

	if ((mutate == 1)); then
		normalize_stale_running_markers
	fi

	validate_plan_file
	local skip_header=1 source target user layer _rest
	local marker_exists=0 marker_state="" target_dir="" pending=0 reason=""
	while IFS=$'\t' read -r source target user layer _rest; do
		if ((skip_header == 1)); then
			skip_header=0
			continue
		fi
		[[ -n "$source" ]] || continue
		PLAN_TOTAL=$((PLAN_TOTAL + 1))
		marker_exists=0
		marker_state=""
		pending=0
		reason=""
		if select_source_marker "$source"; then
			marker_exists=1
			marker_state="$SELECTED_MARKER_STATE"
		fi
		if ((marker_exists == 1)); then
			if ! marker_matches_plan "$source" "$target" "$user" "$layer"; then
				if ((FORCE == 1)); then
					FORCED_TOTAL=$((FORCED_TOTAL + 1))
					pending=1
					warn "强制重部署（状态身份不匹配）: source=$source target=$target marker_state=$marker_state marker_target=${M_TARGET:-}"
					if [[ -n "${M_TARGET:-}" && "${M_TARGET:-}" != "$target" ]]; then
						warn "旧目标残留不会自动清理: old_target=${M_TARGET} site_dir=$WWWROOT/$user/${M_TARGET} db=${user}_${M_TARGET}；新站验证后按 README.get_site_pkgs.md 的「目标映射写错后的重部署与旧实例清理」处理"
					fi
				else
					CONFLICTS=$((CONFLICTS + 1))
					MAPPING_CONFLICTS=$((MAPPING_CONFLICTS + 1))
					record_conflict "$source" "$target" "$user" "$layer" "mapping_mismatch marker_state=$marker_state marker_target=${M_TARGET:-}"
					continue
				fi
			else
				case "$marker_state" in
				done)
					if ((FORCE == 1)); then
						FORCED_TOTAL=$((FORCED_TOTAL + 1))
						pending=1
						warn "强制重部署（已完成）: source=$source target=$target"
					else
						SKIPPED_TOTAL=$((SKIPPED_TOTAL + 1))
						printf '%s\t%s\t%s\t%s\t%s\n' "$source" "$target" "$user" "$layer" "$M_LOG" >>"$SKIPPED_FILE"
						continue
					fi
					;;
				failed)
					RETRY_FAILED=$((RETRY_FAILED + 1))
					pending=1
					;;
				interrupted | running)
					RETRY_INTERRUPTED=$((RETRY_INTERRUPTED + 1))
					pending=1
					;;
				*)
					CONFLICTS=$((CONFLICTS + 1))
					record_conflict "$source" "$target" "$user" "$layer" "unknown_marker_state=$marker_state"
					continue
					;;
				esac
			fi
		else
			target_dir="$WWWROOT/$user/$target"
			if [[ -e "$target_dir" ]]; then
				if ((FORCE == 1)); then
					FORCED_TOTAL=$((FORCED_TOTAL + 1))
					pending=1
					warn "强制重部署（目标目录已存在）: source=$source target=$target dir=$target_dir"
				else
					CONFLICTS=$((CONFLICTS + 1))
					record_conflict "$source" "$target" "$user" "$layer" "target_dir_exists: $target_dir"
					continue
				fi
			else
				pending=1
			fi
		fi
		if ((pending == 1)); then
			printf '%s\t%s\t%s\t%s\n' "$source" "$target" "$user" "$layer" >>"$PENDING_QUEUE_FILE"
		fi
	done <"$PLAN_FILE"
	PENDING_TOTAL=$(awk 'END { print NR + 0 }' "$PENDING_QUEUE_FILE")
}

print_conflicts() {
	[[ -s "$CONFLICT_FILE" ]] || return 0
	printf '冲突站点列表:\n' >&2
	awk -F'\t' '{ printf "  %s -> %s [%s] %s\n", $1, $2, $5, $4 }' "$CONFLICT_FILE" >&2
}

print_conflict_guidance() {
	local other_conflicts=$((CONFLICTS - MAPPING_CONFLICTS))
	if ((MAPPING_CONFLICTS > 0)); then
		notice "提示: $MAPPING_CONFLICTS 个站点为 mapping_mismatch（当前映射目标与状态标记中的旧 marker_target 不同）；确认旧目标部署错误且部署后无业务写入后，先备份旧库与配置，再用 --force 重部署。--force 不会清理旧目标目录、数据库、vhost/rewrite、日志与建站状态，步骤见 README.get_site_pkgs.md 的「目标映射写错后的重部署与旧实例清理」。"
	fi
	if ((other_conflicts > 0)); then
		notice "提示: $other_conflicts 个站点为已有目标目录或其他冲突；请先核对目录归属，--force 会覆盖已有目标目录与数据库。"
	fi
}

update_results_snapshot() {
	[[ -n "$RESULTS_DIR" && -d "$RESULTS_DIR" ]] || mkdir -p -- "$RESULTS_DIR"
	local dir tmp
	dir=$(dirname -- "$RESULTS_FILE")
	mkdir -p -- "$dir" || return 1
	tmp="$dir/.$(basename -- "$RESULTS_FILE").tmp.${BASHPID:-$$}.$RANDOM"
	local -A skipped_lines=()
	local s t u l lg line
	while IFS=$'\t' read -r s t u l lg; do
		[[ -n "$s" ]] || continue
		skipped_lines["$s"]="$s"$'\t'"$t"$'\t'"$u"$'\t'"$l"$'\t'"skipped"$'\t'"0"$'\t'"0"$'\t'"done_marker"$'\t'"$lg"
	done <"$SKIPPED_FILE"
	local skip_header=1 source target user layer _rest result_file
	{
		printf 'source_domain\ttarget_domain\tuser\tlayer\tstatus\texit_code\telapsed_sec\tnote\tlog_file\n'
		while IFS=$'\t' read -r source target user layer _rest; do
			if ((skip_header == 1)); then
				skip_header=0
				continue
			fi
			[[ -n "$source" ]] || continue
			result_file="$RESULTS_DIR/${source}.tsv"
			if [[ -f "$result_file" ]] && IFS= read -r line <"$result_file"; then
				printf '%s\n' "$line"
			elif [[ -v skipped_lines["$source"] ]]; then
				printf '%s\n' "${skipped_lines[$source]}"
			fi
		done <"$PLAN_FILE"
	} >"$tmp" || {
		rm -f -- "$tmp" 2>/dev/null || true
		return 1
	}
	mv -f -- "$tmp" "$RESULTS_FILE" || {
		rm -f -- "$tmp" 2>/dev/null || true
		return 1
	}
	return 0
}

count_result_files() {
	local count=0 file
	for file in "$RESULTS_DIR"/*.tsv; do
		[[ -f "$file" ]] || continue
		count=$((count + 1))
	done
	printf '%s' "$count"
}

get_result_counts() {
	local success=0 failed=0 interrupted=0 total=0 file
	local source target user layer status rc elapsed note log_file
	for file in "$RESULTS_DIR"/*.tsv; do
		[[ -f "$file" ]] || continue
		IFS=$'\t' read -r source target user layer status rc elapsed note log_file <"$file" || true
		total=$((total + 1))
		case "$status" in
		success) success=$((success + 1)) ;;
		failed) failed=$((failed + 1)) ;;
		interrupted) interrupted=$((interrupted + 1)) ;;
		esac
	done
	printf '%s %s %s %s\n' "$success" "$failed" "$interrupted" "$total"
}

write_running_marker() {
	local source="$1" target="$2" user="$3" layer="$4"
	local worker_id="$5" worker_total="$6" task_index="$7" task_total="$8"
	local started_at="$9" started_epoch="${10}" log_file="${11}"
	write_marker_atomic "$STATUS_DIR/${source}.running" \
		"source=$source" \
		"target=$target" \
		"user=$user" \
		"layer=$layer" \
		"state=running" \
		"run_id=$RUN_ID" \
		"worker=${worker_id}/${worker_total}" \
		"task_index=$task_index" \
		"task_total=$task_total" \
		"pid=${BASHPID:-$$}" \
		"started_at=$started_at" \
		"started_epoch=$started_epoch" \
		"updated_epoch=$(epoch_ns)" \
		"log=$log_file"
}

append_db_deploy_args() {
	local -n _args="$1"
	if [[ -n "$DB_USER_OPT" ]]; then
		_args+=(--db-user "$DB_USER_OPT")
	fi
	if [[ -n "$DB_HOST_OPT" ]]; then
		_args+=(--db-host "$DB_HOST_OPT")
	fi
	if [[ -n "$DB_PORT_OPT" ]]; then
		_args+=(--db-port "$DB_PORT_OPT")
	fi
}

extract_error_summary() {
	local log_file="$1"
	local summary=""
	if [[ -s "$log_file" ]]; then
		summary=$(tr -d '\r' <"$log_file" | grep -E '❌|Error|错误|失败|error|failed' | tail -n 1 | tr '\t' ' ' || true)
		if [[ -z "$summary" ]]; then
			summary=$(tr -d '\r' <"$log_file" | tail -n 1 | tr '\t' ' ' || true)
		fi
	fi
	summary=${summary//$'\r'/ }
	summary=${summary//$'\n'/ }
	summary=${summary//$'\t'/ }
	printf '%s' "${summary:-unknown_error}"
}

process_task() {
	local worker_id="$1" worker_total="$2" task_index="$3"
	local source="$4" target="$5" user="$6" layer="$7"
	local log_file="$LOG_DIR/${source}.log"
	local site_root="$WWWROOT/$user/$target/wordpress"
	local worker_tag="[worker ${worker_id}/${worker_total}]"
	local task_tag="[任务 ${task_index}/${PENDING_TOTAL}]"
	local started_at started_epoch finished_at finished_epoch elapsed rc=0 note="ok" status="success"
	local error_summary="" result_file="$RESULTS_DIR/${source}.tsv" line
	local -a deploy_args=()
	local attempt=0
	local site_pkg sql_pkg expected_site expected_sql deploy_pack_root stage_dir
	local stage_used=0 stage_failed=0

	started_at=$(timestamp)
	started_epoch=$(date +%s)
	if ! write_running_marker "$source" "$target" "$user" "$layer" "$worker_id" "$worker_total" \
		"$task_index" "$PENDING_TOTAL" "$started_at" "$started_epoch" "$log_file"; then
		warn "$worker_tag $task_tag 无法写入运行中状态: source=$source target=$target"
		return 0
	fi
	remove_other_state_files "$source" running
	log "$worker_tag $task_tag 开始部署: source=$source target=$target user=$user layer=$layer"

	site_pkg="${PKG_SITE_PATH[$source]:-}"
	sql_pkg="${PKG_SQL_PATH[$source]:-}"
	expected_site="$layer/$user/deployed/${source}.zst"
	expected_sql="$layer/$user/deployed/${source}.sql.zst"
	deploy_pack_root="$PACK_ROOT/$layer"
	if [[ -n "$site_pkg" && -n "$sql_pkg" ]] && [[ "$site_pkg" != "$expected_site" || "$sql_pkg" != "$expected_sql" ]]; then
		stage_dir="$STAGE_ROOT/$source/$layer/$user"
		if mkdir -p -- "$stage_dir" &&
			ln -f -- "$PACK_ROOT/$site_pkg" "$stage_dir/${source}.zst" &&
			ln -f -- "$PACK_ROOT/$sql_pkg" "$stage_dir/${source}.sql.zst"; then
			deploy_pack_root="$STAGE_ROOT/$source/$layer"
			stage_used=1
			if [[ "$LOG_LEVEL" == "verbose" ]]; then
				log "$worker_tag $task_tag 使用非标准路径包，已硬链接暂存: site=$site_pkg sql=$sql_pkg"
			fi
		else
			stage_failed=1
			note="stage_package_failed:$source"
			printf '[%s] 错误: 暂存非标准路径包失败: site=%s sql=%s stage=%s\n' "$(timestamp)" "$site_pkg" "$sql_pkg" "$stage_dir" >"$log_file"
		fi
	fi

	deploy_args=(
		-M single
		-u "$user"
		-n "$source"
		-N "$target"
		--pack-root "$deploy_pack_root"
		--ssp ''
		--yes
		--disable-tag
	)
	if ((REMOVE_AFTER == 1)); then
		deploy_args+=(--remove-after-deploy)
	else
		deploy_args+=(-K)
	fi
	append_db_deploy_args deploy_args

	if ((stage_failed == 0)); then
		if [[ "$LOG_LEVEL" == "verbose" ]]; then
			set +e
			bash "$DEPLOY_SCRIPT" "${deploy_args[@]}" 2>&1 | tee "$log_file" | while IFS= read -r line || [[ -n "$line" ]]; do
				printf '[%s] %s %s %s\n' "$(timestamp)" "$worker_tag" "$task_tag" "$line" >&2
			done
			rc=${PIPESTATUS[0]}
			set -e
		else
			rc=0
			bash "$DEPLOY_SCRIPT" "${deploy_args[@]}" >"$log_file" 2>&1 || rc=$?
		fi
	else
		rc=90
	fi

	if ((rc == 0)); then
		if [[ ! -d "$site_root" ]]; then
			rc=97
			note="site_root_missing:$site_root"
		elif ! cp -f -- "$REWRITE_TEMPLATE" "$REWRITE_DIR/${target}.conf"; then
			rc=98
			note="rewrite_copy_failed:$REWRITE_DIR/${target}.conf"
		elif [[ ! -s "$REWRITE_DIR/${target}.conf" ]]; then
			rc=99
			note="rewrite_file_empty:$REWRITE_DIR/${target}.conf"
		fi
	fi
	if ((rc == 0)); then
		attempt=$(awk '/^\[.*\] 任务\[[0-9]+\]\(.*\)失败$/ { n++ } END { print n + 0 }' "$log_file")
		if [[ "$attempt" =~ ^[0-9]+$ ]] && ((attempt > 0)); then
			rc=96
			note="deploy_script_reported_failures:$attempt"
		fi
	fi
	if ((rc == 0 && REMOVE_AFTER == 1 && stage_used == 1)); then
		if ! rm -f -- "$PACK_ROOT/$site_pkg" "$PACK_ROOT/$sql_pkg"; then
			warn "$worker_tag $task_tag 删除非标准路径原包失败: source=$source site=$site_pkg sql=$sql_pkg"
		fi
	fi
	finished_at=$(timestamp)
	finished_epoch=$(date +%s)
	elapsed=$((finished_epoch - started_epoch))
	((elapsed < 0)) && elapsed=0

	if ((rc == 0)); then
		if ! write_result_row "$source" "$target" "$user" "$layer" success 0 "$elapsed" "$note" "$log_file"; then
			rc=95
			note="result_write_failed"
			status=failed
		fi
	fi
	if ((rc != 0)); then
		status="failed"
		[[ -n "$note" && "$note" != "ok" ]] || note="deploy_rc_${rc}"
		error_summary=$(extract_error_summary "$log_file")
		if ! write_result_row "$source" "$target" "$user" "$layer" failed "$rc" "$elapsed" "$note" "$log_file"; then
			warn "$worker_tag $task_tag 无法写入失败结果记录: source=$source target=$target"
		fi
		if ! write_marker_atomic "$STATUS_DIR/${source}.failed" \
			"source=$source" \
			"target=$target" \
			"user=$user" \
			"layer=$layer" \
			"state=failed" \
			"run_id=$RUN_ID" \
			"worker=${worker_id}/${worker_total}" \
			"task_index=$task_index" \
			"task_total=$PENDING_TOTAL" \
			"started_at=$started_at" \
			"started_epoch=$started_epoch" \
			"finished_at=$finished_at" \
			"finished_epoch=$finished_epoch" \
			"updated_epoch=$(epoch_ns)" \
			"elapsed=$elapsed" \
			"exit_code=$rc" \
			"note=$note" \
			"log=$log_file" \
			"result=$result_file"; then
			warn "$worker_tag $task_tag 无法写入失败状态标记: source=$source target=$target"
		else
			remove_other_state_files "$source" failed
		fi
		warn "$worker_tag $task_tag 部署失败: source=$source target=$target user=$user layer=$layer rc=$rc elapsed=${elapsed}s note=$note error=$error_summary log=$log_file"
		return 0
	fi

	if write_marker_atomic "$STATUS_DIR/${source}.done" \
		"source=$source" \
		"target=$target" \
		"user=$user" \
		"layer=$layer" \
		"state=done" \
		"run_id=$RUN_ID" \
		"worker=${worker_id}/${worker_total}" \
		"task_index=$task_index" \
		"task_total=$PENDING_TOTAL" \
		"started_at=$started_at" \
		"started_epoch=$started_epoch" \
		"finished_at=$finished_at" \
		"finished_epoch=$finished_epoch" \
		"completed_at=$finished_at" \
		"updated_epoch=$(epoch_ns)" \
		"elapsed=$elapsed" \
		"exit_code=0" \
		"note=ok" \
		"log=$log_file" \
		"result=$result_file"; then
		remove_other_state_files "$source" "done"
	else
		warn "$worker_tag $task_tag 无法写入完成状态标记: source=$source target=$target"
	fi
	log "$worker_tag $task_tag 部署成功: source=$source target=$target user=$user layer=$layer elapsed=${elapsed}s log=$log_file"
	return 0
}

worker_main() {
	local worker_id="$1"
	local worker_total="$2"
	local -a tasks=()
	mapfile -t tasks <"$PENDING_QUEUE_FILE"
	local line index source target user layer _rest processed=0

	# 不继承主进程的状态目录锁与退出陷阱；避免 worker 退出时清理父进程临时目录。
	trap - EXIT INT TERM
	exec 9>&-
	exec 8>"$QUEUE_LOCK"
	log "[worker ${worker_id}/${worker_total}] 启动: pid=${BASHPID:-$$}"
	while :; do
		flock -x 8
		index=$(<"$QUEUE_COUNTER")
		index=$((index + 1))
		if ((index > ${#tasks[@]})); then
			flock -u 8
			break
		fi
		printf '%s\n' "$index" >"$QUEUE_COUNTER"
		flock -u 8
		line="${tasks[$((index - 1))]}"
		IFS=$'\t' read -r source target user layer _rest <<<"$line"
		if ! process_task "$worker_id" "$worker_total" "$index" "$source" "$target" "$user" "$layer"; then
			warn "[worker ${worker_id}/${worker_total}] [任务 ${index}/${PENDING_TOTAL}] 处理异常: source=$source target=$target"
		fi
		processed=$((processed + 1))
	done
	flock -u 8 2>/dev/null || true
	exec 8>&-
	log "[worker ${worker_id}/${worker_total}] 结束: 已处理 $processed 个任务"
	return 0
}

compute_active_metrics_and_heartbeats() {
	local now="$1"
	local file source started_epoch elapsed last_line log_file
	local active=0
	for file in "$STATUS_DIR"/*.running; do
		[[ -f "$file" ]] || continue
		parse_marker_file "$file" running
		[[ "${M_RUN_ID:-}" == "$RUN_ID" ]] || continue
		active=$((active + 1))
		started_epoch="${M_STARTED_EPOCH:-0}"
		[[ "$started_epoch" =~ ^[0-9]+$ ]] || started_epoch=0
		elapsed=$((now - started_epoch))
		((elapsed < 0)) && elapsed=0
		source=${file##*/}
		source=${source%.running}
		if ((elapsed >= HEARTBEAT_INTERVAL)); then
			last_log="${HB_LAST[$source]:-0}"
			if ((now - last_log >= HEARTBEAT_INTERVAL)); then
				HB_LAST["$source"]=$now
				log_file="${M_LOG:-}"
				last_line=""
				if [[ -n "$log_file" && -f "$log_file" ]]; then
					last_line=$(tr -d '\r' <"$log_file" | tail -n 1 | tr -d '\033' | tr '\t' ' ' || true)
					last_line=${last_line:0:160}
				fi
				[[ -n "$last_line" ]] || last_line='(暂无输出)'
				log "[心跳] [worker ${M_WORKER:-?}] [任务 ${M_TASK_INDEX:-?}/${M_TASK_TOTAL:-$PENDING_TOTAL}] 进行中: source=$source target=${M_TARGET:-?} elapsed=${elapsed}s log=${log_file:-?} last=$last_line"
			fi
		fi
	done
	ACTIVE_NOW=$active
	if ((active > PEAK_ACTIVE)); then
		PEAK_ACTIVE=$active
	fi
}

emit_progress_summary() {
	local now="$1"
	local success failed interrupted completed remaining overall_done
	local elapsed=0 window_start recent rate eta eta_sec pct overall_pct
	read -r success failed interrupted completed < <(get_result_counts)
	remaining=$((PENDING_TOTAL - completed))
	((remaining < 0)) && remaining=0
	overall_done=$((SKIPPED_TOTAL + completed))
	elapsed=$((now - RUN_START_EPOCH))
	((elapsed < 1)) && elapsed=1
	pct=$(awk -v c="$completed" -v t="$PENDING_TOTAL" 'BEGIN { if (t <= 0) printf "100.0"; else printf "%.1f", c * 100.0 / t }')
	overall_pct=$(awk -v c="$overall_done" -v t="$PLAN_TOTAL" 'BEGIN { if (t <= 0) printf "100.0"; else printf "%.1f", c * 100.0 / t }')
	window_start=$((now - 300))
	((window_start < RUN_START_EPOCH)) && window_start=$RUN_START_EPOCH
	recent=$(find "$RESULTS_DIR" -maxdepth 1 -type f -name '*.tsv' -newermt "@$window_start" 2>/dev/null | wc -l)
	rate=$(awk -v c="$recent" -v e="$elapsed" 'BEGIN { if (e <= 0) printf "0.00"; else printf "%.2f", c * 60.0 / e }')
	eta="未知"
	if ((recent >= 2 && remaining > 0)); then
		eta_sec=$(awk -v r="$remaining" -v rate="$rate" 'BEGIN { if (rate + 0 <= 0) print -1; else printf "%d", (r / (rate / 60.0)) + 0.5 }')
		if ((eta_sec >= 0)); then
			eta="~$(format_duration "$eta_sec")"
		fi
	fi
	log "[进度] 总进度 ${overall_done}/${PLAN_TOTAL} (${overall_pct}%) | 本次 ${completed}/${PENDING_TOTAL} (${pct}%) 成功=${success} 失败=${failed} 中断=${interrupted} 活动=${ACTIVE_NOW} 跳过=${SKIPPED_TOTAL} | 速率=${rate}站/min eta=${eta}"
}

ensure_result_file_owned() {
	local source="$1" target="$2" user="$3" layer="$4"
	local log_file="$LOG_DIR/${source}.log"
	local now_epoch now_ns result_file="$RESULTS_DIR/${source}.tsv"
	now_epoch=$(date +%s)
	now_ns=$(epoch_ns)
	if ! write_result_row "$source" "$target" "$user" "$layer" failed 1 0 "worker_result_missing" "$log_file"; then
		warn "无法写入缺失结果记录: source=$source target=$target"
	fi
	if ! write_marker_atomic "$STATUS_DIR/${source}.failed" \
		"source=$source" \
		"target=$target" \
		"user=$user" \
		"layer=$layer" \
		"state=failed" \
		"run_id=$RUN_ID" \
		"started_at=$(timestamp)" \
		"started_epoch=$now_epoch" \
		"finished_at=$(timestamp)" \
		"finished_epoch=$now_epoch" \
		"updated_epoch=$now_ns" \
		"elapsed=0" \
		"exit_code=1" \
		"note=worker_result_missing" \
		"log=$log_file" \
		"result=$result_file"; then
		warn "无法写入缺失结果状态标记: source=$source"
	else
		remove_other_state_files "$source" failed
	fi
	warn "任务缺少结果记录，已标记失败: source=$source target=$target"
}

record_missing_results() {
	local source target user layer _rest result_file
	while IFS=$'\t' read -r source target user layer _rest; do
		[[ -n "$source" ]] || continue
		result_file="$RESULTS_DIR/${source}.tsv"
		[[ -f "$result_file" ]] && continue
		ensure_result_file_owned "$source" "$target" "$user" "$layer"
	done <"$PENDING_QUEUE_FILE"
}

mark_running_interrupted() {
	local reason="$1"
	local file source target user layer now_epoch now_ns elapsed rc=143 note
	local result_file marker_state marker_note r_source="" r_target="" r_user="" r_layer="" r_status="" r_rc="" r_elapsed="" r_note="" r_log="" state_path
	for file in "$STATUS_DIR"/*.running; do
		[[ -f "$file" ]] || continue
		parse_marker_file "$file" running
		[[ "${M_RUN_ID:-}" == "$RUN_ID" ]] || continue
		source=${file##*/}
		source=${source%.running}
		target="${M_TARGET:-}"
		user="${M_USER:-}"
		layer="${M_LAYER:-}"
		now_epoch=$(date +%s)
		now_ns=$(epoch_ns)
		elapsed=0
		if [[ "${M_STARTED_EPOCH:-}" =~ ^[0-9]+$ ]]; then
			elapsed=$((now_epoch - M_STARTED_EPOCH))
			((elapsed < 0)) && elapsed=0
		fi
		note="interrupted_${reason}"
		result_file="$RESULTS_DIR/${source}.tsv"
		marker_state="interrupted"
		marker_note="$note"
		rc=143
		if [[ -f "$result_file" ]]; then
			if IFS=$'\t' read -r r_source r_target r_user r_layer r_status r_rc r_elapsed r_note r_log <"$result_file"; then
				[[ -n "$r_source" ]] && source="$r_source"
				[[ -n "$r_target" ]] && target="$r_target"
				[[ -n "$r_user" ]] && user="$r_user"
				[[ -n "$r_layer" ]] && layer="$r_layer"
				marker_note="${r_note:-$note}"
				[[ "$r_rc" =~ ^[0-9]+$ ]] && rc="$r_rc"
				[[ "$r_elapsed" =~ ^[0-9]+$ ]] && elapsed="$r_elapsed"
				case "$r_status" in
				success)
					marker_state="done"
					rc=0
					;;
				failed)
					marker_state="failed"
					;;
				*)
					marker_state="interrupted"
					;;
				esac
				result_file="$RESULTS_DIR/${source}.tsv"
			fi
		else
			write_result_row "$source" "$target" "$user" "$layer" interrupted "$rc" "$elapsed" "$note" "${M_LOG:-}" || true
		fi
		state_path="$STATUS_DIR/${source}.${marker_state}"
		if write_marker_atomic "$state_path" \
			"source=$source" \
			"target=$target" \
			"user=$user" \
			"layer=$layer" \
			"state=$marker_state" \
			"run_id=$RUN_ID" \
			"worker=${M_WORKER:-}" \
			"task_index=${M_TASK_INDEX:-}" \
			"task_total=${M_TASK_TOTAL:-}" \
			"started_at=${M_STARTED_AT:-}" \
			"started_epoch=${M_STARTED_EPOCH:-0}" \
			"finished_at=$(timestamp)" \
			"finished_epoch=$now_epoch" \
			"updated_epoch=$now_ns" \
			"elapsed=$elapsed" \
			"exit_code=$rc" \
			"note=$marker_note" \
			"log=${r_log:-${M_LOG:-}}" \
			"result=$result_file"; then
			remove_other_state_files "$source" "$marker_state"
		else
			warn "无法记录中断状态: source=$source state=$marker_state"
		fi
	done
}

print_final_summary() {
	local finalize_missing="${1:-1}"
	local now elapsed success failed interrupted processed
	local overall_done rerun_cmd rate
	if ((finalize_missing == 1)); then
		record_missing_results
		update_results_snapshot || warn "无法更新最终结果清单: $RESULTS_FILE"
	fi
	read -r success failed interrupted processed < <(get_result_counts)
	overall_done=$((SKIPPED_TOTAL + processed))
	now=$(date +%s)
	elapsed=$((now - RUN_START_EPOCH))
	((elapsed < 0)) && elapsed=0
	if ((elapsed > 0 && processed > 0)); then
		rate=$(awk -v c="$processed" -v e="$elapsed" 'BEGIN { printf "%.2f", c * 60.0 / e }')
	else
		rate="0.00"
	fi
	notice "[汇总] 计划站点数: $PLAN_TOTAL"
	notice "[汇总] 本次待部署: $PENDING_TOTAL，跳过已完成: $SKIPPED_TOTAL，本次成功: $success，失败: $failed，中断: $interrupted"
	notice "[汇总] 总耗时: $(format_duration "$elapsed")，实际峰值并发: ${PEAK_ACTIVE}/${WORKER_TOTAL}（请求并发 ${JOBS}，上限 ${MAX_JOBS}），平均速率: ${rate}站/min"
	if ((SKIPPED_TOTAL + processed < PLAN_TOTAL)); then
		notice "[汇总] 未完成站点: $((PLAN_TOTAL - SKIPPED_TOTAL - processed))（本轮未开始或未产出结果）"
	fi
	if ((failed > 0 || interrupted > 0)); then
		notice "[汇总] 失败/中断站点:"
		local s_source s_target s_user s_layer s_status s_rc s_elapsed s_note s_log
		while IFS=$'\t' read -r s_source s_target s_user s_layer s_status s_rc s_elapsed s_note s_log; do
			[[ "$s_source" == "source_domain" ]] && continue
			[[ "$s_status" == "failed" || "$s_status" == "interrupted" ]] || continue
			notice "  $s_source -> $s_target (user=$s_user layer=$s_layer) status=$s_status rc=$s_rc elapsed=${s_elapsed}s note=$s_note log=$s_log"
		done <"$RESULTS_FILE"
		rerun_cmd="bash $0 --pack-root $PACK_ROOT --mapping-file $MAPPING_FILE --jobs $JOBS --status-dir $STATUS_DIR"
		if ((REMOVE_AFTER == 1)); then
			rerun_cmd+=" --remove-after-deploy"
		fi
		if [[ -n "$DB_USER_OPT" ]]; then
			rerun_cmd+=" --db-user $(printf '%q' "$DB_USER_OPT")"
		fi
		if [[ -n "$DB_HOST_OPT" ]]; then
			rerun_cmd+=" --db-host $(printf '%q' "$DB_HOST_OPT")"
		fi
		if [[ -n "$DB_PORT_OPT" ]]; then
			rerun_cmd+=" --db-port $(printf '%q' "$DB_PORT_OPT")"
		fi
		notice "[汇总] 续跑命令: $rerun_cmd"
		if [[ -n "${DB_PASSWORD:-}" ]]; then
			notice "[汇总] 续跑需重新提供或保持数据库密码（--db-pass 或环境变量 DB_PASSWORD），续跑命令不保存密码"
		fi
	fi
	notice "[汇总] 计划清单: $PLAN_FILE"
	notice "[汇总] 结果清单: $RESULTS_FILE"
	notice "[汇总] 每站日志与持久结果目录: $LOG_DIR（逐项结果: $RESULTS_DIR）"
	notice "[汇总] 状态目录: $STATUS_DIR"
	if ((failed > 0 || interrupted > 0 || processed < PENDING_TOTAL)); then
		return 1
	fi
	return 0
}

handle_signal() {
	local sig="$1"
	local code="$2"
	if ((STOPPING == 1)); then
		return 0
	fi
	STOPPING=1
	notice "收到信号 $sig，正在停止 worker 并记录中断状态"
	terminate_active_worker_jobs
	mark_running_interrupted "$sig"
	update_results_snapshot || warn "无法更新中断后的结果清单: $RESULTS_FILE"
	print_final_summary 0 || true
	exit "$code"
}

acquire_lock() {
	mkdir -p -- "$STATUS_DIR" || fatal "无法创建状态目录: $STATUS_DIR"
	local lock_file="$STATUS_DIR/.deploy.lock"
	exec 9>>"$lock_file"
	if ! flock -n 9; then
		fatal "状态目录已有活动部署进程（锁文件: $lock_file）"
	fi
	printf 'run_id=%s\npid=%s\nstarted_at=%s\n' "$RUN_ID" "$$" "$(timestamp)" >"$lock_file" || true
	log "已获取状态目录单写者锁: $lock_file"
}

run_deploy() {
	acquire_lock
	analyze_plan_state 1
	if ((CONFLICTS > 0)); then
		print_conflicts
		print_conflict_guidance
		fatal "发现 $CONFLICTS 个冲突站点；请按上方提示核对/备份后重试，确需覆盖时显式使用 --force 覆盖"
	fi
	mkdir -p -- "$LOG_DIR" "$RESULTS_DIR" || fatal "无法创建日志/结果目录"
	RUN_START_EPOCH=$(date +%s)
	WORKER_TOTAL=$JOBS
	if ((PENDING_TOTAL < WORKER_TOTAL)); then
		WORKER_TOTAL=$PENDING_TOTAL
	fi
	update_results_snapshot || fatal "无法初始化结果清单: $RESULTS_FILE"
	: >"$QUEUE_LOCK"
	printf '0\n' >"$QUEUE_COUNTER"

	log "[启动] run_id=$RUN_ID plan_total=$PLAN_TOTAL pending=$PENDING_TOTAL skipped_done=$SKIPPED_TOTAL retry_failed=$RETRY_FAILED retry_interrupted=$RETRY_INTERRUPTED forced=$FORCED_TOTAL jobs_requested=$JOBS workers=$WORKER_TOTAL jobs_cap=$MAX_JOBS progress_interval=${PROGRESS_INTERVAL}s heartbeat_interval=${HEARTBEAT_INTERVAL}s level=$LOG_LEVEL"
	log "[启动] plan=$PLAN_FILE results=$RESULTS_FILE logs=$LOG_DIR status=$STATUS_DIR"

	if ((PENDING_TOTAL > 0)); then
		local w pid worker_count=0
		for ((w = 1; w <= WORKER_TOTAL; w++)); do
			worker_main "$w" "$WORKER_TOTAL" &
			WORKER_PIDS+=("$!")
			worker_count=$((worker_count + 1))
		done
		local last_snapshot_count=-1 result_count now last_summary
		last_summary=$RUN_START_EPOCH
		while :; do
			now=$(date +%s)
			compute_active_metrics_and_heartbeats "$now"
			result_count=$(count_result_files)
			if ((result_count != last_snapshot_count)); then
				update_results_snapshot || warn "无法增量更新结果清单: $RESULTS_FILE"
				last_snapshot_count=$result_count
			fi
			if ((now - last_summary >= PROGRESS_INTERVAL)); then
				emit_progress_summary "$now"
				last_summary=$now
			fi
			jobs -pr >"$TMP_WORK_DIR/active_jobs.txt" 2>/dev/null || true
			if [[ ! -s "$TMP_WORK_DIR/active_jobs.txt" ]]; then
				break
			fi
			sleep 1
		done
		for pid in "${WORKER_PIDS[@]}"; do
			if ! wait "$pid"; then
				warn "worker 进程异常退出: pid=$pid"
			fi
		done
	else
		log "[启动] 无待部署站点，跳过 worker 池"
	fi
	update_results_snapshot || warn "无法更新最终结果清单: $RESULTS_FILE"
	print_final_summary 1
	return $?
}

lock_held_readonly() {
	local lock_file="$1"
	[[ -f "$lock_file" ]] || return 1
	command -v flock >/dev/null 2>&1 || return 1
	(
		exec 8<"$lock_file" || exit 1
		if flock -n 8; then
			exit 1
		fi
		exit 0
	)
}

read_lock_run_id() {
	local lock_file="$1"
	local line val=""
	if [[ -r "$lock_file" ]]; then
		while IFS= read -r line || [[ -n "$line" ]]; do
			if [[ "$line" == run_id=* ]]; then
				val=${line#run_id=}
				break
			fi
		done <"$lock_file"
	fi
	printf '%s' "$val"
}

run_report() {
	STATUS_DIR="${STATUS_DIR:-$PACK_ROOT/deploy_status}"
	PLAN_FILE="${PLAN_FILE:-}"
	[[ -n "$PLAN_FILE" ]] || die "--report 必须配合 --plan <计划文件> 使用"
	WWWROOT="${WWWROOT:-/www/wwwroot}"
	validate_plan_file

	local lock_file="$STATUS_DIR/.deploy.lock"
	local lock_active=0 lock_run_id=""
	if lock_held_readonly "$lock_file"; then
		lock_active=1
		lock_run_id=$(read_lock_run_id "$lock_file")
	fi

	local count_success=0 count_failed=0 count_interrupted=0 count_running=0
	local count_not_started=0 count_conflict=0 count_mapping_mismatch=0 plan_count=0
	local count_missing_result=0 count_result_mismatch=0
	local skip_header=1 source target user layer _rest
	local status rc elapsed note log_file marker_state target_dir marker_expected_status=""
	local r_source r_target r_user r_layer r_status _
	local now_epoch
	now_epoch=$(date +%s)

	printf 'source_domain\ttarget_domain\tuser\tlayer\tstatus\texit_code\telapsed_sec\tnote\tlog_file\n'
	while IFS=$'\t' read -r source target user layer _rest; do
		if ((skip_header == 1)); then
			skip_header=0
			continue
		fi
		[[ -n "$source" ]] || continue
		plan_count=$((plan_count + 1))
		status="not_started"
		rc=0
		elapsed=0
		note=""
		log_file=""
		if select_source_marker "$source"; then
			marker_state="$SELECTED_MARKER_STATE"
			if ! marker_matches_plan "$source" "$target" "$user" "$layer"; then
				status="mapping_mismatch"
				rc=0
				elapsed=0
				note="marker_state=${marker_state};marker_target=${M_TARGET:-};marker_user=${M_USER:-};marker_layer=${M_LAYER:-}"
				log_file="${M_LOG:-}"
			else
				log_file="${M_LOG:-}"
				rc="${M_EXIT_CODE:-0}"
				elapsed="${M_ELAPSED:-0}"
				[[ "$rc" =~ ^[0-9]+$ ]] || rc=0
				[[ "$elapsed" =~ ^[0-9]+$ ]] || elapsed=0
				case "$marker_state" in
				done)
					status="success"
					note="${M_NOTE:-done_marker}"
					[[ "$note" == "ok" ]] || note="done_marker"
					;;
				failed)
					status="failed"
					note="${M_NOTE:-failed}"
					;;
				interrupted)
					status="interrupted"
					note="${M_NOTE:-interrupted}"
					;;
				running)
					if ((lock_active == 1)) && [[ -z "$lock_run_id" || "$lock_run_id" == "${M_RUN_ID:-}" ]]; then
						status="running"
						rc=0
						elapsed=0
						if [[ "${M_STARTED_EPOCH:-}" =~ ^[0-9]+$ ]]; then
							elapsed=$((now_epoch - M_STARTED_EPOCH))
							((elapsed < 0)) && elapsed=0
						fi
						note="active"
					else
						status="interrupted"
						rc=143
						elapsed=0
						if [[ "${M_STARTED_EPOCH:-}" =~ ^[0-9]+$ ]]; then
							elapsed=$((now_epoch - M_STARTED_EPOCH))
							((elapsed < 0)) && elapsed=0
						fi
						note="stale_running"
					fi
					;;
				*)
					status="mapping_mismatch"
					note="unknown_marker_state=$marker_state"
					;;
				esac
				if [[ "$status" != "mapping_mismatch" && -n "${M_RESULT:-}" ]]; then
					marker_expected_status=""
					case "$marker_state" in
					done) marker_expected_status="success" ;;
					failed) marker_expected_status="failed" ;;
					interrupted) marker_expected_status="interrupted" ;;
					esac
					if [[ -n "$marker_expected_status" ]]; then
						if [[ ! -f "$M_RESULT" ]]; then
							status="missing_result"
							note="result_missing: $M_RESULT"
						elif IFS=$'\t' read -r r_source r_target r_user r_layer r_status _ <"$M_RESULT"; then
							if [[ "$r_source" != "$source" || "$r_target" != "$target" || "$r_user" != "$user" || "$r_layer" != "$layer" || "$r_status" != "$marker_expected_status" ]]; then
								status="result_mismatch"
								note="marker_state=${marker_state};result_status=${r_status:-empty}"
							fi
						fi
					fi
				fi
			fi
		else
			target_dir="$WWWROOT/$user/$target"
			if [[ -e "$target_dir" ]]; then
				status="conflict"
				note="target_dir_exists: $target_dir"
			else
				status="not_started"
				note=""
			fi
		fi
		printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
			"$source" "$target" "$user" "$layer" "$status" "$rc" "$elapsed" "$note" "$log_file"
		case "$status" in
		success) count_success=$((count_success + 1)) ;;
		failed) count_failed=$((count_failed + 1)) ;;
		interrupted) count_interrupted=$((count_interrupted + 1)) ;;
		running) count_running=$((count_running + 1)) ;;
		not_started) count_not_started=$((count_not_started + 1)) ;;
		conflict) count_conflict=$((count_conflict + 1)) ;;
		mapping_mismatch) count_mapping_mismatch=$((count_mapping_mismatch + 1)) ;;
		missing_result) count_missing_result=$((count_missing_result + 1)) ;;
		result_mismatch) count_result_mismatch=$((count_result_mismatch + 1)) ;;
		esac
	done <"$PLAN_FILE"
	notice "[对账] 计划=${plan_count} success=${count_success} failed=${count_failed} interrupted=${count_interrupted} running=${count_running} not_started=${count_not_started} conflict=${count_conflict} mapping_mismatch=${count_mapping_mismatch} missing_result=${count_missing_result} result_mismatch=${count_result_mismatch}"
	notice "[对账] 计划文件: $PLAN_FILE"
	notice "[对账] 状态目录: $STATUS_DIR"
	return 0
}

main() {
	parse_args "$@"
	if ((REPORT == 1)); then
		run_report
		exit 0
	fi
	validate_config
	if ! TMP_WORK_DIR=$(mktemp -d "${TMPDIR:-/tmp}/deploy_recovery_sites.XXXXXX"); then
		TMP_WORK_DIR=""
		fatal "无法创建临时目录"
	fi
	STAGE_ROOT="$PACK_ROOT/.deploy_stage_${RUN_ID}"
	PENDING_QUEUE_FILE="$TMP_WORK_DIR/pending.tsv"
	SKIPPED_FILE="$TMP_WORK_DIR/skipped_done.tsv"
	CONFLICT_FILE="$TMP_WORK_DIR/conflicts.tsv"
	QUEUE_COUNTER="$TMP_WORK_DIR/queue.counter"
	QUEUE_LOCK="$TMP_WORK_DIR/queue.lock"

	log "校验映射与包配对: $MAPPING_FILE"
	build_plan

	if ((DRY_RUN == 1)); then
		analyze_plan_state 0
		printf '计划站点数: %s\n' "$PLAN_TOTAL"
		printf '已完成并跳过: %s\n' "$SKIPPED_TOTAL"
		printf '失败待重试: %s\n' "$RETRY_FAILED"
		printf '中断或过期进行中待重试: %s\n' "$RETRY_INTERRUPTED"
		printf '强制重部署: %s\n' "$FORCED_TOTAL"
		printf '冲突: %s\n' "$CONFLICTS"
		printf '本次待部署: %s\n' "$PENDING_TOTAL"
		printf '部署计划: %s\n' "$PLAN_FILE"
		local by_layer
		by_layer=$(awk -F'\t' 'NR > 1 { c[$4]++ } END { for (k in c) printf "%s=%d ", k, c[k] }' "$PLAN_FILE" | tr ' ' '\n' | sort -V | tr '\n' ' ')
		printf '按层分布: %s\n' "$by_layer"
		if ((CONFLICTS > 0)); then
			print_conflicts
			print_conflict_guidance
			printf 'dry-run 发现 %s 个冲突，未调用部署脚本、未创建状态/日志目录\n' "$CONFLICTS"
			exit 1
		fi
		printf 'dry-run 完成：未调用部署脚本、未创建状态/日志目录\n'
		exit 0
	fi

	run_deploy
}

main "$@"
