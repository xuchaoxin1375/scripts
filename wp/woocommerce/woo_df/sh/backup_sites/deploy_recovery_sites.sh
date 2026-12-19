#!/usr/bin/env bash
set -euo pipefail

# =============================================================================
# 脚本名称: deploy_recovery_sites.sh
# 功能描述: 按源域名映射逐站调用 deploy_wp_full.sh 部署已拉取的迁移包
# 用法:     bash deploy_recovery_sites.sh [选项]
# 说明:     每站一次调用部署脚本（同时处理该站站点包与 SQL 包）；按 mapping
#           文件第二列传入目标新域名；不移动压缩包，默认保留包以便追溯。
# =============================================================================

VERSION=20261219.0740

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
PACK_ROOT="${PACK_ROOT:-/srv/uploads/uploader/recovery}"
MAPPING_FILE="$HOME/migrate.txt"
DEPLOY_SCRIPT="$SCRIPT_DIR/../deploy_wp_full.sh"
PLAN_FILE=""
STATUS_DIR=""
LOG_DIR=""
RESULTS_FILE=""
JOBS=4
ONLY_DOMAINS=""
DRY_RUN=0
FORCE=0
REMOVE_AFTER=0
REWRITE_TEMPLATE="${REWRITE_TEMPLATE:-/www/sh/nginx_conf/RewriteRules.LF.conf}"
REWRITE_DIR="${REWRITE_DIR:-/www/server/panel/vhost/rewrite}"
WWWROOT="${WWWROOT:-/www/wwwroot}"

TMP_WORK_DIR=""
STAMP=""

log() {
	printf '[%s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >&2
}

warn() {
	printf '[%s] 警告: %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >&2
}

die() {
	printf '[%s] 错误: %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >&2
	exit 2
}

fatal() {
	printf '[%s] 错误: %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >&2
	exit 1
}

usage() {
	cat <<EOF
逐站调用 deploy_wp_full.sh 部署迁移包。version:$VERSION

用法:
  $(basename "$0") [选项]

工作模式:
  默认模式      校验映射与包配对 -> 逐站解压部署与数据库导入 -> 写入结果清单
  --dry-run     只生成计划、校验包配对与目标目录冲突，不创建状态/日志目录、不部署

选项:
  --pack-root <dir>        迁移包根目录（默认: $PACK_ROOT）
  -f, --mapping-file <file>   源域名与目标域名映射（默认: \$HOME/migrate.txt，两列制表符/空格分隔）
  --deploy-script <file>   部署脚本路径（默认: 与 backup_sites 同级的 deploy_wp_full.sh）
  --plan <file>            输出部署计划 TSV（默认: <pack-root>/deploy_plan_<时间戳>.tsv）
  --status-dir <dir>       已完成站点状态标记目录（默认: <pack-root>/deploy_status，可重跑续接）
  --log-dir <dir>          每站完整部署日志目录（默认: <pack-root>/deploy_logs_<时间戳>）
  --results <file>         本次结果 TSV（默认: <pack-root>/deploy_results_<时间戳>.tsv）
  -j, --jobs <n>           同时调用的部署进程数（默认: 4，范围 1-16）
  --only <domains>         仅处理指定源域名，逗号分隔
  --remove-after-deploy    部署成功后删除该站两个压缩包；默认使用 -K 保留原包
  --force                  忽略已完成状态标记重新部署（会重建目录与数据库）
  -n, --dry-run            干跑，不部署、不创建状态/日志目录
  -h, --help               显示帮助信息

前置条件:
  - mapping 文件每行两列：源域名 目标新域名；源、目标域名均需唯一且合法
  - pack-root 下包路径为 <sN>/<user>/deployed/<source>.zst 与 <source>.sql.zst；
    同一站的站点包与 SQL 包必须在同一 <sN>/<user>/deployed 目录
  - 依赖 bash、awk、find、sort、mysql、zstd、tar、nginx；部署脚本可读
  - 目标伪静态模板与 rewrite 目录存在；本脚本不创建宝塔站点/nginx vhost
  - 以有权限写 /www/wwwroot 与 /www/server/panel/vhost/rewrite 的用户执行

行为约定:
  - 每站调用一次 deploy_wp_full.sh：
      -M single -u <user> -n <source> -N <target> --pack-root <pack-root>/<sN>
      --ssp '' --yes -K 或 --remove-after-deploy
  - 默认 -K 保留原包；--remove-after-deploy 成功即删除该站两个包
  - 部署成功后补充复制伪静态到目标域名 rewrite 文件，并写入包含时间/目标/日志的完成标记
  - 状态标记位于 status-dir/<source>.done；重跑默认跳过已完成站点
  - 每站完整输出写入 log-dir/<source>.log，主进度与失败提示输出到标准错误
  - 界面站点 vhost 不在本脚本范围内；当前环境若宝塔无站点配置需另行创建
  - 退出码: 0 全部成功或干跑通过；1 部署/预检失败；2 参数或输入错误
EOF
}

require_arg() {
	[[ $# -ge 2 && -n "$2" ]] || die "选项 $1 需要一个非空参数"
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
	if ! [[ "$JOBS" =~ ^[1-9][0-9]*$ ]] || ((JOBS < 1 || JOBS > 16)); then
		die "--jobs 必须是 1-16 之间的整数: $JOBS"
	fi
	[[ -r "$REWRITE_TEMPLATE" ]] || die "伪静态模板不存在: $REWRITE_TEMPLATE"
	[[ -d "$REWRITE_DIR" && -w "$REWRITE_DIR" ]] || die "伪静态目录不存在或不可写: $REWRITE_DIR"
	[[ -d "$WWWROOT" && -w "$WWWROOT" ]] || die "站点根目录不存在或不可写: $WWWROOT"
	local dep
	for dep in bash awk find sort date mktemp dirname basename cp mkdir stat wc mysql zstd tar nginx; do
		command -v "$dep" >/dev/null 2>&1 || fatal "缺少依赖命令: $dep"
	done
	STAMP=$(date '+%Y%m%d_%H%M%S')
	PLAN_FILE="${PLAN_FILE:-$PACK_ROOT/deploy_plan_${STAMP}.tsv}"
	STATUS_DIR="${STATUS_DIR:-$PACK_ROOT/deploy_status}"
	LOG_DIR="${LOG_DIR:-$PACK_ROOT/deploy_logs_${STAMP}}"
	RESULTS_FILE="${RESULTS_FILE:-$PACK_ROOT/deploy_results_${STAMP}.tsv}"
}

# shellcheck disable=SC2317 # 仅由 EXIT trap 调用，ShellCheck 会误判不可达
kill_tree() {
	local pid="$1"
	local child
	while IFS= read -r child; do
		[[ -n "$child" ]] || continue
		kill_tree "$child"
	done < <(ps -o pid= --ppid "$pid" 2>/dev/null || true)
	kill -TERM "$pid" 2>/dev/null || true
}

# shellcheck disable=SC2317 # EXIT trap 调用
cleanup() {
	local pid
	while IFS= read -r pid; do
		[[ -n "$pid" ]] || continue
		kill_tree "$pid"
	done < <(jobs -rp 2>/dev/null || true)
	if [[ -n "$TMP_WORK_DIR" && -d "$TMP_WORK_DIR" ]]; then
		rm -rf -- "$TMP_WORK_DIR" || true
	fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

build_plan() {
	local mapping_tsv="$TMP_WORK_DIR/mapping.tsv"
	local mapping_err="$TMP_WORK_DIR/mapping.err"
	local packages_raw="$TMP_WORK_DIR/packages.raw"
	local packages_err="$TMP_WORK_DIR/packages.err"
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
				print "第 " NR " 行缺少目标域名: " line
				err++
				next
			}
			src = normalize(f[1])
			tgt = normalize(f[2])
			if (src !~ /^[a-z0-9][a-z0-9.-]*[a-z0-9]$/ || tgt !~ /^[a-z0-9][a-z0-9.-]*[a-z0-9]$/) {
				print "第 " NR " 行域名不合法: " f[1] " -> " f[2]
				err++
				next
			}
			if (src in src_seen) {
				print "重复源域名: " src "（第 " NR " 行）"
				err++
			}
			src_seen[src] = NR
			if (tgt in tgt_seen) {
				print "重复目标域名: " tgt "（第 " NR " 行）"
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
					print "目标域名与源域名冲突: " tgt
					err++
				}
			}
			if (err > 0) exit 1
		}
	' "$MAPPING_FILE" >"$mapping_tsv" 2>"$mapping_err" || {
		cat "$mapping_err" >&2
		die "映射文件校验失败: $MAPPING_FILE"
	}
	if [[ -s "$mapping_err" ]]; then
		cat "$mapping_err" >&2
		die "映射文件校验失败: $MAPPING_FILE"
	fi
	[[ -s "$mapping_tsv" ]] || die "映射文件中没有有效映射: $MAPPING_FILE"

	find "$PACK_ROOT" -type f -name '*.zst' -path '*/deployed/*' -printf '%P\t%s\n' >"$packages_raw" || fatal "扫描迁移包失败: $PACK_ROOT"

	awk -F'\t' '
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
			n = split(p, a, "/")
			if (n != 4 || a[1] !~ /^s[0-9]+$/ || a[3] != "deployed") {
				print "包路径不符合 sN/user/deployed/file 结构: " p
				errs++
				next
			}
			layer = a[1]
			user = a[2]
			base = a[4]
			if (base ~ /\.sql\.zst$/) {
				domain = base
				sub(/\.sql\.zst$/, "", domain)
				kind = "sql"
			} else {
				domain = base
				sub(/\.zst$/, "", domain)
				kind = "site"
			}
			if (!(domain in is_mapped)) {
				print "包域名不在映射文件中: " domain " (" p ")"
				errs++
				next
			}
			key = domain SUBSEP kind
			count[key]++
			if (count[key] == 1) {
				pkg_layer[key] = layer
				pkg_user[key] = user
				pkg_path[key] = p
				pkg_size[key] = sz
			} else {
				print "同一域名同一类型存在多份包: " domain " " kind " -> " p
				errs++
			}
		}
		END {
			for (i = 1; i <= mcount; i++) {
				d = order[i]
				ks = d SUBSEP "site"
				kq = d SUBSEP "sql"
				if (!(ks in count)) {
					print "缺少站点包: " d
					errs++
				}
				if (!(kq in count)) {
					print "缺少 SQL 包: " d
					errs++
				}
				if ((ks in count) && (kq in count)) {
					if (pkg_layer[ks] != pkg_layer[kq] || pkg_user[ks] != pkg_user[kq]) {
						print "同站包不在同一层/用户: " d " site=" pkg_layer[ks] "/" pkg_user[ks] " sql=" pkg_layer[kq] "/" pkg_user[kq]
						errs++
					} else {
						printf "%s\t%s\t%s\t%s\t%s\t%s\t%d\t%d\n", d, target_of[d], pkg_user[ks], pkg_layer[ks], pkg_path[ks], pkg_path[kq], pkg_size[ks], pkg_size[kq]
					}
				}
			}
			if (errs > 0) exit 1
		}
	' "$mapping_tsv" "$packages_raw" >"$TMP_WORK_DIR/plan.all.tsv" 2>"$packages_err" || {
		cat "$packages_err" >&2
		fatal "包配对校验失败"
	}
	if [[ -s "$packages_err" ]]; then
		cat "$packages_err" >&2
		fatal "包配对校验失败"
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
	log "部署计划已生成: $PLAN_FILE（站点 $((plan_count - 1)) 个）"

	local conflicts=0
	local existing_sources=0
	local source target user layer _rest target_dir
	while IFS=$'\t' read -r source target user layer _rest; do
		[[ "$source" == "source_domain" ]] && continue
		if [[ -f "$STATUS_DIR/${source}.done" && "$FORCE" -eq 0 ]]; then
			existing_sources=$((existing_sources + 1))
			continue
		fi
		target_dir="$WWWROOT/$user/$target"
		if [[ -e "$target_dir" ]]; then
			warn "目标目录已存在且无完成标记，可能被覆盖: $target_dir（源: $source）"
			conflicts=$((conflicts + 1))
		fi
	done <"$PLAN_FILE"
	if ((conflicts > 0)); then
		fatal "发现 $conflicts 个无完成标记的目标目录冲突；请确认后手动清理或使用 --force"
	fi
	log "已完成并跳过站点: ${existing_sources}"
}

deploy_one() {
	local source="$1"
	local target="$2"
	local user="$3"
	local layer="$4"
	local log_file="$LOG_DIR/${source}.log"
	local marker_file="$STATUS_DIR/${source}.done"
	local tmp_marker="$STATUS_DIR/.${source}.done.tmp"
	local result_file="$TMP_WORK_DIR/results/${source}.tsv"
	local site_root="$WWWROOT/$user/$target/wordpress"
	local start_sec end_sec elapsed rc=0 note=""
	local -a deploy_args
	local attempt=0

	start_sec=$(date +%s)
	log "开始部署: source=$source target=$target user=$user layer=$layer"
	mkdir -p -- "$LOG_DIR" "$STATUS_DIR" "$TMP_WORK_DIR/results" || fatal "无法创建日志/状态目录"
	deploy_args=(
		-M single
		-u "$user"
		-n "$source"
		-N "$target"
		--pack-root "$PACK_ROOT/$layer"
		--ssp ''
		--yes
	)
	if [[ "$REMOVE_AFTER" -eq 1 ]]; then
		deploy_args+=(--remove-after-deploy)
	else
		deploy_args+=(-K)
	fi
	bash "$DEPLOY_SCRIPT" "${deploy_args[@]}" >"$log_file" 2>&1 || rc=$?
	if [[ "$rc" -eq 0 ]]; then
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
	if [[ "$rc" -eq 0 ]]; then
		attempt=$(awk '/^\[.*\] 任务\[[0-9]+\]\(.*\)失败$/ { n++ } END { print n + 0 }' "$log_file")
		if [[ "$attempt" =~ ^[0-9]+$ ]] && ((attempt > 0)); then
			rc=96
			note="deploy_script_reported_failures:$attempt"
		fi
	fi
	end_sec=$(date +%s)
	elapsed=$((end_sec - start_sec))

	if [[ "$rc" -eq 0 ]]; then
		printf 'source=%s\ntarget=%s\nuser=%s\nlayer=%s\ncompleted_at=%s\nlog=%s\n' \
			"$source" "$target" "$user" "$layer" "$(date '+%Y-%m-%d %H:%M:%S')" "$log_file" >"$tmp_marker"
		mv -f -- "$tmp_marker" "$marker_file"
		note="ok"
		log "部署成功: source=$source target=$target elapsed=${elapsed}s log=$log_file"
	else
		rm -f -- "$tmp_marker" 2>/dev/null || true
		note="${note:-deploy_rc_${rc}}"
		warn "部署失败: source=$source target=$target rc=$rc elapsed=${elapsed}s log=$log_file"
		if [[ -f "$log_file" ]]; then
			{
				printf -- '--- %s 日志尾部 ---\n' "$source"
				tr '\r' '\n' <"$log_file" | tail -n 25
			} >&2 || true
		fi
	fi
	printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
		"$source" "$target" "$user" "$layer" "$([[ "$rc" -eq 0 ]] && echo success || echo failed)" "$rc" "$elapsed" "$note" >"$result_file"
	printf 'log=%s\n' "$log_file" >>"$result_file"
	return 0
}

run_deploy() {
	local total pending=0 running=0 skipped=0
	local source target user layer _rest
	local result_file

	total=$(awk 'END { print NR - 1 }' "$PLAN_FILE")
	mkdir -p -- "$LOG_DIR" "$STATUS_DIR" "$TMP_WORK_DIR/results" || fatal "无法创建运行目录"
	: >"$RESULTS_FILE"

	while IFS=$'\t' read -r source target user layer _rest; do
		[[ "$source" == "source_domain" ]] && continue
		if [[ -f "$STATUS_DIR/${source}.done" && "$FORCE" -eq 0 ]]; then
			skipped=$((skipped + 1))
			continue
		fi
		if ((running >= JOBS)); then
			wait -n 2>/dev/null || true
			running=$((running - 1))
		fi
		deploy_one "$source" "$target" "$user" "$layer" &
		running=$((running + 1))
		pending=$((pending + 1))
	done <"$PLAN_FILE"
	while ((running > 0)); do
		wait -n 2>/dev/null || true
		running=$((running - 1))
	done
	log "部署执行结束，本次提交 $pending 个，跳过已完成 $skipped 个，计划共 $total 个"

	{
		printf 'source_domain\ttarget_domain\tuser\tlayer\tstatus\texit_code\telapsed_sec\tnote\tlog_file\n'
		while IFS=$'\t' read -r source target user layer _rest; do
			[[ "$source" == "source_domain" ]] && continue
			result_file="$TMP_WORK_DIR/results/${source}.tsv"
			if [[ -f "$result_file" ]]; then
				local status rc elapsed note log_file
				IFS=$'\t' read -r source target user layer status rc elapsed note <"$result_file" || true
				log_file=$(sed -n 's/^log=//p' "$result_file" | head -1)
				printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$source" "$target" "$user" "$layer" "$status" "$rc" "$elapsed" "$note" "$log_file"
			elif [[ -f "$STATUS_DIR/${source}.done" ]]; then
				printf '%s\t%s\t%s\t%s\tskipped\t0\t0\tdone_marker\t\n' "$source" "$target" "$user" "$layer"
			else
				printf '%s\t%s\t%s\t%s\tmissing_result\t1\t0\tworker_result_missing\t\n' "$source" "$target" "$user" "$layer"
			fi
		done <"$PLAN_FILE"
	} >"$RESULTS_FILE"

	local success_count fail_count skip_count missing_vhost
	success_count=$(awk -F'\t' 'NR > 1 && $5 == "success" { n++ } END { print n + 0 }' "$RESULTS_FILE")
	fail_count=$(awk -F'\t' 'NR > 1 && $5 != "success" && $5 != "skipped" { n++ } END { print n + 0 }' "$RESULTS_FILE")
	skip_count=$(awk -F'\t' 'NR > 1 && $5 == "skipped" { n++ } END { print n + 0 }' "$RESULTS_FILE")
	missing_vhost=0
	while IFS=$'\t' read -r source target user layer status rc elapsed note log_file; do
		[[ "$source" == "source_domain" ]] && continue
		[[ -f "/www/server/panel/vhost/nginx/${target}.conf" ]] || missing_vhost=$((missing_vhost + 1))
	done <"$RESULTS_FILE"

	printf '计划站点数: %s\n' "$total"
	printf '本次成功: %s，本次失败: %s，跳过已完成: %s\n' "$success_count" "$fail_count" "$skip_count"
	printf '目标 vhost 缺失: %s / %s（本脚本不创建宝塔站点配置）\n' "$missing_vhost" "$total"
	printf '计划清单: %s\n' "$PLAN_FILE"
	printf '结果清单: %s\n' "$RESULTS_FILE"
	printf '每站日志目录: %s\n' "$LOG_DIR"
	if ((fail_count > 0)); then
		printf '失败站点:\n'
		awk -F'\t' 'NR > 1 && $5 != "success" && $5 != "skipped" { printf "  %s -> %s [%s] rc=%s note=%s log=%s\n", $1, $2, $5, $6, $8, $9 }' "$RESULTS_FILE"
		return 1
	fi
	return 0
}

main() {
	parse_args "$@"
	validate_config
	if ! TMP_WORK_DIR=$(mktemp -d "${TMPDIR:-/tmp}/deploy_recovery_sites.XXXXXX"); then
		TMP_WORK_DIR=""
		fatal "无法创建临时目录"
	fi

	log "校验映射与包配对: $MAPPING_FILE"
	build_plan

	local planned_count
	planned_count=$(awk 'END { print NR - 1 }' "$PLAN_FILE")
	if ((DRY_RUN == 1)); then
		local source target user layer _rest done_count=0
		while IFS=$'\t' read -r source target user layer _rest; do
			[[ "$source" == "source_domain" ]] && continue
			[[ -f "$STATUS_DIR/${source}.done" ]] && done_count=$((done_count + 1))
		done <"$PLAN_FILE"
		printf '计划站点数: %s\n' "$planned_count"
		printf '已完成并跳过: %s\n' "$done_count"
		printf '本次待部署: %s\n' "$((planned_count - done_count))"
		printf '部署计划: %s\n' "$PLAN_FILE"
		local by_layer
		by_layer=$(awk -F'\t' 'NR > 1 { c[$4]++ } END { for (k in c) printf "%s=%d ", k, c[k] }' "$PLAN_FILE" | tr ' ' '\n' | sort -V | tr '\n' ' ')
		printf '按层分布: %s\n' "$by_layer"
		printf 'dry-run 完成：未调用部署脚本、未创建状态/日志目录\n'
		exit 0
	fi

	run_deploy
}

main "$@"
