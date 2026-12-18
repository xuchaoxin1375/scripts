#!/usr/bin/env bash
set -euo pipefail

# =============================================================================
# 脚本名称: pull_migrate_pkgs.sh
# 功能描述: 按域名清单从备份服务器递归扫描并拉取站点包与数据库包
# 用法:     bash pull_migrate_pkgs.sh -r <host> [选项]
# 说明:     只匹配 <domain>.zst 与 <domain>.sql.zst；默认同域名同类型只保留
#           mtime 最新的一份；本地按远端 remote-base 下的相对路径保存。
# =============================================================================

VERSION=20261218.2230

TMP_WORK_DIR=""
JOBS=4
WORKER_PIDS=()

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

# shellcheck disable=SC2317 # EXIT trap 在 main 退出后调用，ShellCheck 会误判不可达
cleanup() {
	local pid
	for pid in "${WORKER_PIDS[@]:-}"; do
		[[ -n "$pid" ]] || continue
		kill_tree "$pid"
	done
	WORKER_PIDS=()
	if [[ -n "$TMP_WORK_DIR" && -d "$TMP_WORK_DIR" ]]; then
		rm -rf -- "$TMP_WORK_DIR" || true
	fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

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
从备份服务器扫描并拉取指定域名的站点包与数据库包.version:$VERSION

用法:
  $(basename "$0") -r <远程主机> [选项]

工作模式:
  默认模式      扫描远端 -> 匹配域名 -> 批量 rsync 拉取 -> 校验 -> 输出清单
  --dry-run     只扫描、匹配并报告结果，不创建本地目录、不传输文件
  两种模式都会输出缺失包与重复包统计；默认对同一域名同一类型只保留 mtime 最新的一份

选项:
  -r, --remote-host <host>      备份服务器地址（必填）
  -u, --remote-user <user>      SSH 用户（默认: root）
  -p, --port <port>             SSH 端口（默认: 22）
  -i, --identity-file <file>    SSH 私钥文件；不指定时由 ssh 使用默认密钥或 agent
  -f, --list-file <file>        域名清单文件（默认: \$HOME/migrate.txt，取每行第一列）
  --remote-base <dir>           备份服务器上的扫描根目录（默认: /www/wwwroot/xcx）
  --local-base <dir>            本地恢复基础目录（默认: /srv/uploads/uploader/recovery）
  --duplicates <newest|all>     同域名同类型出现多份时的策略（默认: newest）
  --verify <size|zstd>          下载后校验方式（默认: size；zstd 会额外执行 zstd -t）
  --manifest <file>             输出 TSV 清单路径；实际拉取时默认写入 local-base 下带时间戳的文件
  -j, --jobs <n>                并行 rsync 进程数（默认: 4，范围 1-16；按包大小均衡分片，逐 worker 流式输出日志）
  --force                       rsync 使用 --ignore-times 强制重新传输已存在文件
  -n, --dry-run                 只报告不传输；不创建 local-base、不传输文件
  -h, --help                    显示帮助信息

前置条件:
  - 本机已安装 ssh、rsync、awk、sort；使用 --verify zstd 时还需 zstd
  - 已配置到远程主机的 SSH 免密登录，主机公钥已存在于 known_hosts 或已手动登录过
  - 远程主机为 Linux，find 支持 -printf（GNU find）

示例:
  # 先预览：扫描远端并检查匹配、重复和缺失情况
  bash $(basename "$0") -r 192.0.2.10 -u root --dry-run \\
      --manifest /tmp/pull_migrate_preview.tsv

  # 实际拉取到默认目录，保留相对 /www/wwwroot/xcx 的子目录结构
  bash $(basename "$0") -r 192.0.2.10 -u root --jobs 4

  # 重新拉取并做 zstd 完整性校验
  bash $(basename "$0") -r 192.0.2.10 -u root --force --verify zstd

  # 拉取指定清单到指定基础目录，并保留全部重复包
  bash $(basename "$0") -r 192.0.2.10 -f /path/to/domains.txt \\
      --local-base /srv/uploads/uploader/recovery --duplicates all

行为约定:
  - 域名取清单每行第一列，跳过空行与 #、; 注释；处理 URL、端口、尾部点并转为小写
  - 只匹配 <domain>.zst（site）与 <domain>.sql.zst（sql）
  - 本地路径 = <local-base>/<相对 remote-base 的路径>，例如 s3/zlj/deployed/example.com.zst
  - newest 策略按 mtime 取最新一份，其余匹配项标记 duplicate_skipped；all 策略全部拉取
  - 缺失包照常拉取已存在的包，结束时返回非零退出码；dry-run 返回 0 表示扫描与匹配成功
  - 本地已有文件由 rsync 按大小与 mtime 判断跳过；--force 强制重传
  - 默认流式输出每个 worker 的完整 rsync 日志：逐包输出传输时间、相对路径、字节数与 --stats 统计，
    每行带 [worker N/M] 前缀；worker 启动/结束行包含编号、PID、分片包数与大小、耗时
  - 主进程每 15 秒汇总完成文件数、已完成/进行中字节数、总字节数与已用时间；失败 worker 会明确标出
  - 阶段日志带时间戳输出到标准错误；长时间运行建议放在 tmux/screen 中并重定向日志
  - 最终汇总与总耗时输出到标准输出
  - 退出码: 0 成功；1 远端连接/扫描/传输/校验/缺失失败；2 参数或配置错误
EOF
}

LIST_FILE="$HOME/migrate.txt"
REMOTE_HOST=""
REMOTE_USER="root"
PORT="22"
IDENTITY_FILE=""
REMOTE_BASE="/www/wwwroot/xcx"
LOCAL_BASE="/srv/uploads/uploader/recovery"
DUPLICATES="newest"
VERIFY="size"
MANIFEST_FILE=""
FORCE=0
DRY_RUN=0
REMOTE_TARGET=""
SSH_BASE_ARGS=()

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
		-r | --remote-host)
			require_arg "$@"
			REMOTE_HOST="$2"
			shift 2
			;;
		-u | --remote-user)
			require_arg "$@"
			REMOTE_USER="$2"
			shift 2
			;;
		-p | --port)
			require_arg "$@"
			PORT="$2"
			shift 2
			;;
		-i | --identity-file)
			require_arg "$@"
			IDENTITY_FILE="$2"
			shift 2
			;;
		-f | --list-file)
			require_arg "$@"
			LIST_FILE="$2"
			shift 2
			;;
		--remote-base)
			require_arg "$@"
			REMOTE_BASE="$2"
			shift 2
			;;
		--local-base)
			require_arg "$@"
			LOCAL_BASE="$2"
			shift 2
			;;
		--duplicates)
			require_arg "$@"
			DUPLICATES="$2"
			shift 2
			;;
		--verify)
			require_arg "$@"
			VERIFY="$2"
			shift 2
			;;
		--manifest)
			require_arg "$@"
			MANIFEST_FILE="$2"
			shift 2
			;;
		-j | --jobs)
			require_arg "$@"
			JOBS="$2"
			shift 2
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
	[[ -n "$REMOTE_HOST" ]] || die "缺少 -r/--remote-host 参数"
	[[ -r "$LIST_FILE" ]] || die "清单文件不存在或不可读: $LIST_FILE"
	if [[ -n "$IDENTITY_FILE" && ! -r "$IDENTITY_FILE" ]]; then
		die "SSH 私钥文件不存在或不可读: $IDENTITY_FILE"
	fi
	if ! [[ "$PORT" =~ ^[0-9]+$ ]] || ((PORT < 1 || PORT > 65535)); then
		die "端口无效: $PORT"
	fi
	[[ "$DUPLICATES" == "newest" || "$DUPLICATES" == "all" ]] || die "--duplicates 只支持 newest 或 all: $DUPLICATES"
	[[ "$VERIFY" == "size" || "$VERIFY" == "zstd" ]] || die "--verify 只支持 size 或 zstd: $VERIFY"
	if ! [[ "$JOBS" =~ ^[1-9][0-9]*$ ]] || ((JOBS < 1 || JOBS > 16)); then
		die "--jobs 必须是 1-16 之间的整数: $JOBS"
	fi
	[[ "$REMOTE_BASE" == /* ]] || die "--remote-base 必须是绝对路径: $REMOTE_BASE"
	REMOTE_BASE=$(trim_trailing_slashes "$REMOTE_BASE")
	LOCAL_BASE=$(trim_trailing_slashes "$LOCAL_BASE")
	[[ -n "$LOCAL_BASE" ]] || die "--local-base 不能为空"
	REMOTE_TARGET="${REMOTE_USER}@${REMOTE_HOST}"
}

check_dependencies() {
	local deps=(ssh rsync sed awk sort find mktemp date stat basename cp dirname ps)
	local dep
	for dep in "${deps[@]}"; do
		command -v "$dep" >/dev/null 2>&1 || fatal "缺少依赖命令: $dep"
	done
	if [[ "$VERIFY" == "zstd" ]]; then
		command -v zstd >/dev/null 2>&1 || fatal "使用 --verify zstd 需要 zstd"
	fi
}

build_ssh_args() {
	SSH_BASE_ARGS=(
		-o BatchMode=yes
		-o ConnectTimeout=10
		-o ServerAliveInterval=30
		-o ServerAliveCountMax=3
		-p "$PORT"
	)
	if [[ -n "$IDENTITY_FILE" ]]; then
		SSH_BASE_ARGS+=(-i "$IDENTITY_FILE")
	fi
}

shell_single_quote() {
	printf "'%s'" "${1//\'/\'\\\'\'}"
}

load_domains() {
	local destinations="$1"
	awk '
		{
			line = $0
			sub(/\r$/, "", line)
			sub(/^[ \t]+/, "", line)
			sub(/[ \t]+$/, "", line)
			if (line == "" || line ~ /^[#;]/) next
			split(line, fields, /[ \t]+/)
			d = fields[1]
			sub(/^[a-zA-Z][a-zA-Z0-9+.-]*:\/\//, "", d)
			sub(/[\/?#].*/, "", d)
			sub(/:.*/, "", d)
			sub(/\.$/, "", d)
			d = tolower(d)
			if (d != "") print d
		}
	' "$LIST_FILE" | LC_ALL=C sort -u >"$destinations"
}

scan_remote() {
	local index_raw="$1"
	local remote_cmd
	local scan_rc=0
	remote_cmd="find $(shell_single_quote "$REMOTE_BASE") -type f -name '*.zst' -printf '%P\\0%s\\0%T@\\0'"
	log "扫描远端: ${REMOTE_TARGET}:${REMOTE_BASE}"
	# shellcheck disable=SC2029 # remote_cmd 仅在客户端拼装，路径已通过 shell_single_quote 转义
	ssh "${SSH_BASE_ARGS[@]}" "$REMOTE_TARGET" "$remote_cmd" >"$index_raw" || scan_rc=$?
	if ((scan_rc != 0)); then
		if ((scan_rc == 255)); then
			fatal "SSH 连接或认证失败（退出码 255）；请确认免密登录与 known_hosts: ssh -o BatchMode=yes ${REMOTE_TARGET} 'echo ok'"
		fi
		fatal "远端扫描失败（退出码 $scan_rc）: $REMOTE_BASE"
	fi
}

parse_index() {
	local index_raw="$1"
	local index_tsv="$2"
	local rel size mtime
	: >"$index_tsv"
	while IFS= read -r -d '' rel && IFS= read -r -d '' size && IFS= read -r -d '' mtime; do
		[[ -n "$rel" ]] || continue
		printf '%s\t%s\t%s\n' "$rel" "$size" "$mtime" >>"$index_tsv"
	done <"$index_raw"
}

match_packages() {
	local domains_file="$1"
	local index_tsv="$2"
	local matches_file="$3"
	awk -F'\t' '
		FILENAME == ARGV[1] {
			wanted[$1] = 1
			next
		}
		{
			rel = $1
			size = $2
			mtime = $3
			n = split(rel, parts, "/")
			base = tolower(parts[n])
			if (base ~ /\.sql\.zst$/) {
				d = substr(base, 1, length(base) - 8)
				kind = "sql"
			} else if (base ~ /\.zst$/) {
				d = substr(base, 1, length(base) - 4)
				kind = "site"
			} else {
				next
			}
			if (!(d in wanted)) next
			print rel "\t" d "\t" kind "\t" size "\t" mtime
		}
	' "$domains_file" "$index_tsv" >"$matches_file"
}

select_packages() {
	local matches_file="$1"
	local matches_sorted="$2"
	local selected_file="$3"
	LC_ALL=C sort -t $'\t' -k2,2 -k3,3 -k5,5gr -k1,1 "$matches_file" >"$matches_sorted"
	if [[ "$DUPLICATES" == "newest" ]]; then
		awk -F'\t' '!seen[$2 FS $3]++' "$matches_sorted" >"$selected_file"
	else
		cp -- "$matches_sorted" "$selected_file"
	fi
}

find_missing() {
	local domains_file="$1"
	local selected_file="$2"
	local missing_file="$3"
	awk -F'\t' '
		FILENAME == ARGV[1] {
			wanted[$1] = 1
			next
		}
		{
			got[$2 FS $3] = 1
		}
		END {
			for (d in wanted) {
				if (!((d FS "site") in got)) print d "\tsite"
				if (!((d FS "sql") in got)) print d "\tsql"
			}
		}
	' "$domains_file" "$selected_file" | LC_ALL=C sort >"$missing_file"
}

format_duration() {
	local total="$1"
	local hours minutes seconds
	hours=$((total / 3600))
	minutes=$(((total % 3600) / 60))
	seconds=$((total % 60))
	printf '%02d:%02d:%02d' "$hours" "$minutes" "$seconds"
}

format_bytes() {
	local bytes="$1"
	awk -v b="$bytes" 'BEGIN {
		split("B KiB MiB GiB TiB", units, " ")
		value = b + 0
		i = 1
		while (value >= 1024 && i < 5) {
			value /= 1024
			i++
		}
		if (i == 1) printf "%.0f %s", value, units[i]
		else printf "%.2f %s", value, units[i]
	}'
}

print_summary() {
	local domains_count="$1"
	local matches_count="$2"
	local selected_count="$3"
	local missing_count="$4"
	local missing_domain_count="$5"
	local total_bytes="$6"
	local duplicate_skipped=$((matches_count - selected_count))

	printf '域名总数: %s\n' "$domains_count"
	printf '匹配包数: %s（选中 %s，重复跳过 %s）\n' "$matches_count" "$selected_count" "$duplicate_skipped"
	printf '缺失包数: %s（涉及 %s 个域名）\n' "$missing_count" "$missing_domain_count"
	printf '选中包总大小: %s\n' "$(format_bytes "$total_bytes")"
}

write_manifest() {
	local selected_file="$1"
	local matches_sorted="$2"
	local missing_file="$3"
	local verify_file="$4"
	local manifest_file="$5"
	local manifest_out="$TMP_WORK_DIR/pull_migrate_manifest.tsv"
	local manifest_body="$TMP_WORK_DIR/pull_migrate_manifest_body.tsv"
	local manifest_dir

	awk -F'\t' -v local_base="$LOCAL_BASE" '
		FILENAME == ARGV[1] {
			sel_rel[$1] = 1
			sel_key[$2 FS $3] = $1
			next
		}
		FILENAME == ARGV[2] {
			status_by_rel[$1] = $2
			next
		}
		FILENAME == ARGV[3] {
			rel = $1
			dom = $2
			kind = $3
			if (rel in sel_rel) {
				status = (rel in status_by_rel) ? status_by_rel[rel] : "unknown"
				print dom "\t" kind "\t" status "\t" rel "\t" $4 "\t" $5 "\t" (local_base "/" rel) "\t" ""
			} else {
				kept = sel_key[dom FS kind]
				if (kept == "") kept = "-"
				print dom "\t" kind "\tduplicate_skipped\t" rel "\t" $4 "\t" $5 "\t" "" "\tkept=" kept
			}
			next
		}
		FILENAME == ARGV[4] {
			print $1 "\t" $2 "\tmissing\t\t0\t0\t\tnot_found_on_remote"
		}
	' "$selected_file" "$verify_file" "$matches_sorted" "$missing_file" >"$manifest_body"

	{
		printf 'domain\tkind\tstatus\tremote_path\tsize\tmtime\tlocal_path\tnote\n'
		LC_ALL=C sort -t $'\t' -k1,1 -k2,2 -k3,3 "$manifest_body"
	} >"$manifest_out"

	manifest_dir=$(dirname -- "$manifest_file")
	mkdir -p -- "$manifest_dir" || fatal "无法创建清单目录: $manifest_dir"
	cp -- "$manifest_out" "$manifest_file" || fatal "无法写入清单文件: $manifest_file"
}

print_transfer_progress() {
	local selected_file="$1"
	local selected_count="$2"
	local total_bytes="$3"
	local elapsed="$4"
	local stats done_count done_bytes partial_bytes pct

	stats=$(find "$LOCAL_BASE" -type f -printf '%P\t%s\n' 2>/dev/null | awk -F'\t' '
		FILENAME == ARGV[1] {
			want[$1] = $4
			next
		}
		{
			rel = $1
			if (rel ~ /(^|\/)\.rsync-partial\//) {
				partial_bytes += $2
			} else if ((rel in want) && ($2 + 0) == (want[rel] + 0)) {
				done_count++
				done_bytes += $2
			}
		}
		END { printf "%d %.0f %.0f\n", done_count + 0, done_bytes + 0, partial_bytes + 0 }
	' "$selected_file" -) || stats="0 0 0"
	read -r done_count done_bytes partial_bytes <<<"$stats"
	pct=0
	if ((selected_count > 0)); then
		pct=$((done_count * 100 / selected_count))
	fi
	if ((partial_bytes > 0)); then
		log "传输进度: 完成 ${done_count}/${selected_count} 个（${pct}%），已完成 $(format_bytes "$done_bytes")，进行中 $(format_bytes "$partial_bytes")，总计 $(format_bytes "$total_bytes")，已用 $(format_duration "$elapsed")"
	else
		log "传输进度: 完成 ${done_count}/${selected_count} 个（${pct}%），$(format_bytes "$done_bytes") / $(format_bytes "$total_bytes")，已用 $(format_duration "$elapsed")"
	fi
}

run_worker_transfers() {
	local selected_file="$1"
	local selected_count="$2"
	local total_bytes="$3"
	shift 3
	local -a base_args=("$@")
	local jobs="$JOBS"
	local chunk_dir="$TMP_WORK_DIR/chunks"
	local rc_dir="$TMP_WORK_DIR/worker-rc"
	local sorted_by_size="$TMP_WORK_DIR/selected.by-size.tsv"
	local rel _rest chunk_file rc_file pid chunk_count chunk_bytes
	local start_sec now last_print
	local all_done worker_failed=0 worker_rc worker_count
	local -a worker_pids=() worker_rc_files=() worker_indices=()

	if ((jobs > selected_count)); then
		jobs=$selected_count
	fi
	mkdir -p -- "$chunk_dir" "$rc_dir"

	while IFS=$'\t' read -r rel _rest; do
		[[ -n "$rel" ]] || continue
		mkdir -p -- "$LOCAL_BASE/$(dirname -- "$rel")" || fatal "无法创建本地目录: $LOCAL_BASE/$(dirname -- "$rel")"
	done <"$selected_file"

	LC_ALL=C sort -t $'\t' -k4,4nr "$selected_file" >"$sorted_by_size"
	awk -F'\t' -v jobs="$jobs" -v dir="$chunk_dir" '
		{
			n++
			rels[n] = $1
			sizes[n] = $4 + 0
		}
		END {
			for (k = 1; k <= jobs; k++) {
				load[k] = 0
				counts[k] = 0
			}
			for (i = 1; i <= n; i++) {
				best = 1
				for (k = 2; k <= jobs; k++) if (load[k] < load[best]) best = k
				load[best] += sizes[i]
				counts[best]++
				out = dir "/chunk." best
				printf "%s\0", rels[i] > out
			}
			for (k = 1; k <= jobs; k++) {
				close(dir "/chunk." k)
				meta = dir "/chunk." k ".meta"
				printf "%d\t%.0f\n", counts[k] + 0, load[k] + 0 > meta
				close(meta)
			}
		}
	' "$sorted_by_size"

	local i
	for ((i = 1; i <= jobs; i++)); do
		chunk_file="$chunk_dir/chunk.$i"
		[[ -s "$chunk_file" ]] || continue
		chunk_count=0
		chunk_bytes=0
		if [[ -r "${chunk_file}.meta" ]]; then
			IFS=$'\t' read -r chunk_count chunk_bytes <"${chunk_file}.meta" || true
		fi
		rc_file="$rc_dir/rc.$i"
		(
			worker_start=$(date +%s)
			printf '[%s] [worker %d/%d pid=%d] 启动: 分片 %s 个包，%s\n' \
				"$(date '+%Y-%m-%d %H:%M:%S')" "$i" "$jobs" "$BASHPID" "$chunk_count" "$(format_bytes "$chunk_bytes")" >&2
			wrc=0
			rsync "${base_args[@]}" --from0 --files-from="$chunk_file" \
				--out-format='[%t] %n (%l bytes)' --stats \
				"${REMOTE_TARGET}:${REMOTE_BASE}/" "${LOCAL_BASE}/" 2>&1 |
				sed -u "s#^#[worker ${i}/${jobs}] #" >&2 || wrc=$?
			worker_end=$(date +%s)
			printf '[%s] [worker %d/%d pid=%d] 结束: 退出码 %d，耗时 %s\n' \
				"$(date '+%Y-%m-%d %H:%M:%S')" "$i" "$jobs" "$BASHPID" "$wrc" "$(format_duration $((worker_end - worker_start)))" >&2
			printf '%s\n' "$wrc" >"$rc_file"
		) &
		pid=$!
		WORKER_PIDS+=("$pid")
		worker_pids+=("$pid")
		worker_rc_files+=("$rc_file")
		worker_indices+=("$i")
	done

	worker_count=${#worker_pids[@]}
	if ((worker_count == 0)); then
		warn "没有可执行的 rsync worker"
		return 1
	fi
	log "已启动 ${worker_count} 个 rsync worker（请求 --jobs ${JOBS}，按包大小均衡）；逐包输出前缀 [worker N/${jobs}]，每 15 秒汇总进度"

	start_sec=$(date +%s)
	last_print=$start_sec
	while true; do
		all_done=1
		for rc_file in "${worker_rc_files[@]}"; do
			if [[ ! -f "$rc_file" ]]; then
				all_done=0
				break
			fi
		done
		if ((all_done == 1)); then
			break
		fi
		sleep 1
		now=$(date +%s)
		if ((now - last_print >= 15)); then
			print_transfer_progress "$selected_file" "$selected_count" "$total_bytes" "$((now - start_sec))"
			last_print=$now
		fi
	done
	print_transfer_progress "$selected_file" "$selected_count" "$total_bytes" "$(($(date +%s) - start_sec))"

	local k
	for k in "${!worker_pids[@]}"; do
		wait "${worker_pids[$k]}" 2>/dev/null || true
		worker_rc=$(cat -- "${worker_rc_files[$k]}" 2>/dev/null || printf '1')
		if ! [[ "$worker_rc" =~ ^[0-9]+$ ]]; then
			worker_rc=1
		fi
		if ((worker_rc != 0)); then
			worker_failed=1
			warn "worker ${worker_indices[$k]}/${jobs} 失败（退出码 ${worker_rc}）；完整输出见上方 [worker ${worker_indices[$k]}/${jobs}] 行"
		fi
	done
	WORKER_PIDS=()

	if ((worker_failed != 0)); then
		warn "rsync 传输存在失败 worker；已完成文件可保留，重跑可续传"
		return 1
	fi
	return 0
}

run_transfer() {
	local selected_file="$1"
	local selected_count="$2"
	local total_bytes="$3"
	local needed_kb avail_kb ssh_cmd
	local -a base_args
	local rc=0

	mkdir -p -- "$LOCAL_BASE" || fatal "无法创建本地目录: $LOCAL_BASE"

	needed_kb=$(((total_bytes + 1023) / 1024))
	avail_kb=""
	if command -v df >/dev/null 2>&1; then
		avail_kb=$(df -Pk -- "$LOCAL_BASE" 2>/dev/null | awk 'NR == 2 { print $4 }') || avail_kb=""
	fi
	if [[ "$avail_kb" =~ ^[0-9]+$ ]]; then
		log "本地可用空间: $(format_bytes $((avail_kb * 1024)))；选中包总大小: $(format_bytes "$total_bytes")"
		if ((needed_kb > avail_kb)); then
			warn "本地可用空间 ${avail_kb}KB 小于选中包总大小 ${needed_kb}KB；已存在文件可能被跳过，实际需求可能更小"
		fi
	fi

	ssh_cmd=$(printf '%q ' ssh "${SSH_BASE_ARGS[@]}")
	base_args=(
		-a
		--relative
		--partial
		--partial-dir=.rsync-partial
		--human-readable
		--no-compress
		-e "$ssh_cmd"
	)
	if [[ "$FORCE" -eq 1 ]]; then
		base_args+=(--ignore-times)
	fi

	log "开始传输 ${selected_count} 个包，总大小 $(format_bytes "$total_bytes")，目标目录: $LOCAL_BASE"
	print_transfer_progress "$selected_file" "$selected_count" "$total_bytes" 0
	run_worker_transfers "$selected_file" "$selected_count" "$total_bytes" "${base_args[@]}" || rc=$?
	if ((rc != 0)); then
		warn "rsync 传输返回非零退出码: $rc；已完成的文件可保留，重跑可续传"
	fi
	return "$rc"
}

verify_downloads() {
	local selected_file="$1"
	local verify_file="$2"
	local total="$3"
	local idx=0
	local rel dom kind size mtime local_path actual status

	: >"$verify_file"
	log "开始校验 ${total} 个包（方式: $VERIFY）"
	while IFS=$'\t' read -r rel dom kind size mtime; do
		idx=$((idx + 1))
		local_path="$LOCAL_BASE/$rel"
		status="ok"
		if [[ ! -f "$local_path" ]]; then
			status="missing_local"
		else
			actual=$(stat -c '%s' -- "$local_path" 2>/dev/null || printf '%s' "-1")
			if [[ "$actual" != "$size" ]]; then
				status="size_mismatch"
			elif [[ "$VERIFY" == "zstd" ]]; then
				if ! zstd -t -q -- "$local_path" >/dev/null 2>&1; then
					status="zstd_failed"
				fi
			fi
		fi
		printf '%s\t%s\n' "$rel" "$status" >>"$verify_file"
		if ((idx % 100 == 0)); then
			log "校验进度: $idx/$total"
		fi
	done <"$selected_file"
}

main() {
	parse_args "$@"
	validate_config
	check_dependencies
	build_ssh_args

	if ! TMP_WORK_DIR=$(mktemp -d "${TMPDIR:-/tmp}/pull_migrate_pkgs.XXXXXX"); then
		TMP_WORK_DIR=""
		fatal "无法创建临时目录"
	fi

	local start_ts total_end total_elapsed scan_start scan_end index_count match_start match_end
	local verify_start verify_end transfer_start transfer_end transfer_elapsed avg_bytes
	local domains_file="$TMP_WORK_DIR/domains.txt"
	local index_raw="$TMP_WORK_DIR/remote-index.bin"
	local index_tsv="$TMP_WORK_DIR/remote-index.tsv"
	local matches_file="$TMP_WORK_DIR/matches.tsv"
	local matches_sorted="$TMP_WORK_DIR/matches.sorted.tsv"
	local selected_file="$TMP_WORK_DIR/selected.tsv"
	local missing_file="$TMP_WORK_DIR/missing.tsv"
	local verify_file="$TMP_WORK_DIR/verify.tsv"
	local domains_count matches_count selected_count missing_count missing_domain_count total_bytes
	local transfer_rc=0 ok_count failed_count verify_bad_summary
	local dom kind

	start_ts=$(date +%s)

	load_domains "$domains_file"
	domains_count=$(awk 'END { print NR + 0 }' "$domains_file")
	if ((domains_count == 0)); then
		die "清单文件中没有有效域名: $LIST_FILE"
	fi

	scan_start=$(date +%s)
	scan_remote "$index_raw"
	parse_index "$index_raw" "$index_tsv"
	index_count=$(awk 'END { print NR + 0 }' "$index_tsv")
	scan_end=$(date +%s)
	log "远端扫描完成: $index_count 个 .zst 文件，耗时 $(format_duration $((scan_end - scan_start)))"

	match_start=$(date +%s)
	match_packages "$domains_file" "$index_tsv" "$matches_file"
	select_packages "$matches_file" "$matches_sorted" "$selected_file"
	find_missing "$domains_file" "$selected_file" "$missing_file"
	match_end=$(date +%s)
	log "匹配与缺失统计完成，耗时 $(format_duration $((match_end - match_start)))"

	matches_count=$(awk 'END { print NR + 0 }' "$matches_file")
	selected_count=$(awk 'END { print NR + 0 }' "$selected_file")
	missing_count=$(awk 'END { print NR + 0 }' "$missing_file")
	missing_domain_count=$(awk -F'\t' '{ print $1 }' "$missing_file" | LC_ALL=C sort -u | awk 'END { print NR + 0 }')
	total_bytes=$(awk -F'\t' '{ total += $4 } END { printf "%.0f\n", total + 0 }' "$selected_file")

	if [[ -z "$MANIFEST_FILE" && "$DRY_RUN" -eq 0 ]]; then
		MANIFEST_FILE="${LOCAL_BASE}/pull_migrate_$(date '+%Y%m%d_%H%M%S').tsv"
	fi

	print_summary "$domains_count" "$matches_count" "$selected_count" "$missing_count" "$missing_domain_count" "$total_bytes"

	if ((matches_count > selected_count)); then
		log "重复跳过 $((matches_count - selected_count)) 个包，明细见清单 duplicate_skipped 行"
	fi

	if ((missing_count > 0)); then
		if [[ -n "$MANIFEST_FILE" ]]; then
			log "缺失 $missing_count 个包（涉及 $missing_domain_count 个域名），完整缺失清单将写入: $MANIFEST_FILE"
		else
			warn "缺失 $missing_count 个包（涉及 $missing_domain_count 个域名）:"
			while IFS=$'\t' read -r dom kind; do
				printf '  %s\t%s\n' "$dom" "$kind" >&2
			done <"$missing_file"
		fi
	fi

	if ((selected_count == 0)); then
		warn "未找到任何匹配的 .zst 或 .sql.zst 包"
		: >"$verify_file"
		if [[ -n "$MANIFEST_FILE" ]]; then
			write_manifest "$selected_file" "$matches_sorted" "$missing_file" "$verify_file" "$MANIFEST_FILE"
			log "清单已写入: $MANIFEST_FILE"
		fi
		total_end=$(date +%s)
		total_elapsed=$((total_end - start_ts))
		printf '总耗时: %s\n' "$(format_duration "$total_elapsed")"
		exit 1
	fi

	if ((DRY_RUN == 1)); then
		awk -F'\t' '{ print $1 "\tselected" }' "$selected_file" >"$verify_file"
		if [[ -n "$MANIFEST_FILE" ]]; then
			write_manifest "$selected_file" "$matches_sorted" "$missing_file" "$verify_file" "$MANIFEST_FILE"
			log "预览清单已写入: $MANIFEST_FILE"
		fi
		total_end=$(date +%s)
		total_elapsed=$((total_end - start_ts))
		log "dry-run 完成：未创建本地目录、未传输文件，耗时 $(format_duration "$total_elapsed")"
		printf '总耗时: %s\n' "$(format_duration "$total_elapsed")"
		exit 0
	fi

	transfer_start=$(date +%s)
	run_transfer "$selected_file" "$selected_count" "$total_bytes" || transfer_rc=$?
	transfer_end=$(date +%s)
	transfer_elapsed=$((transfer_end - transfer_start))
	avg_bytes=0
	if ((transfer_elapsed > 0)); then
		avg_bytes=$((total_bytes / transfer_elapsed))
		log "rsync 传输结束: 耗时 $(format_duration "$transfer_elapsed")，按选中总大小估算平均速率 $(format_bytes "$avg_bytes")/s"
	else
		log "rsync 传输结束: 耗时不足 1 秒"
	fi

	verify_start=$(date +%s)
	verify_downloads "$selected_file" "$verify_file" "$selected_count"
	verify_end=$(date +%s)
	write_manifest "$selected_file" "$matches_sorted" "$missing_file" "$verify_file" "$MANIFEST_FILE"
	log "清单已写入: $MANIFEST_FILE"

	ok_count=$(awk -F'\t' '$2 == "ok" { count++ } END { print count + 0 }' "$verify_file")
	failed_count=$((selected_count - ok_count))
	log "校验完成: 成功 $ok_count 个，异常 $failed_count 个，耗时 $(format_duration $((verify_end - verify_start)))"
	if ((failed_count > 0)); then
		verify_bad_summary=$(awk -F'\t' '$2 != "ok" { count[$2]++ } END { for (k in count) printf "%s=%d ", k, count[k] }' "$verify_file")
		warn "校验异常分布: $verify_bad_summary"
	fi

	total_end=$(date +%s)
	total_elapsed=$((total_end - start_ts))
	printf '传输结果: 成功 %s 个，异常 %s 个，缺失 %s 个，重复跳过 %s 个\n' \
		"$ok_count" "$failed_count" "$missing_count" "$((matches_count - selected_count))"
	printf '总耗时: %s\n' "$(format_duration "$total_elapsed")"

	if ((transfer_rc != 0 || failed_count > 0 || missing_count > 0)); then
		exit 1
	fi
	exit 0
}

main "$@"
