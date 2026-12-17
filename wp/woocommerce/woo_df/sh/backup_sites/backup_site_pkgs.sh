#!/bin/bash

# 📦 服务器 A → 服务器 B 压缩包备份脚本（要求SSH 已配好免密）
# 仅备份指定目录中的压缩包，保留子目录结构
# 可选每日归档，支持多种压缩格式

# ========== 🔧 配置区（默认值，可被参数覆盖） ==========
BACKUP_SERVER=""
SOURCE_DIR="/srv/uploads/uploader/files"
BACKUP_DIR="/www/wwwroot/xcx/default"
LOG_FILE=""
USE_DATE_DIR=0
PORT=22         # 远程服务器的sshd服务监听的端口
PARALLEL_JOBS=1 # 并行 rsync 进程数, 默认 1 保持单进程串行; >1 时按文件分片并行传输
# ========== 🧩 支持的压缩包格式（可自行增删） ==========
INCLUDE_PATTERNS=(
	"*.zst" "*.tar.zst"
	"*.lz4"
	"*.zip"
	"*.tar.gz" "*.tgz"
	"*.tar.bz2" "*.tbz2"
	"*.tar.xz" "*.txz"
	"*.rar"
	"*.7z"
	"*.gz" "*.bz2" "*.xz"
)

die() {
	echo "错误: $*" >&2
	exit 2
}

# ========== 🏷️ 解析命令行参数和显示帮助 ==========
show_help() {
	cat <<EOF

 用法:
   bash $0 [选项]

 选项:
   -s, --source-dir <目录>      指定源目录 (默认: /srv/uploads/uploader/files)
   -b, --backup-server <地址>   指定备份服务器 (必填,格式 user@host;未指定用户名时可能尝试root身份登录)
   -p, --port <端口>           指定远程服务端的sshd服务监听的端口 (默认: 22)
   -j, --jobs <n>              并行传输的 rsync 进程数 (默认: 1; >1 时按压缩包文件分片并行, 适合大量小文件)
   -l, --log-file <文件>        指定日志文件 (默认: 源目录/backup-to-srv.log)
   -d, --backup-dir <目录>      指定备份目录 (默认: /www/wwwroot/xcx/default)
   --date-dir                   启用创建每日备份子目录 (如 2025-09-12),这不建议,对rsync检查增量不简便
   -h, --help                   显示帮助信息

 说明:
   并行模式(-j >1)会按 INCLUDE_PATTERNS 匹配文件名并分片, 为每个分片启动独立的 rsync/SSH 连接,
   保留子目录结构; 文件少、单文件大或低延迟局域网通常无需并行。并行模式不逐文件显示进度,
   临时分片文件随脚本退出清理。
   仅支持不含 / 或 ** 的 INCLUDE_PATTERNS(默认扩展名模式均满足); 需要路径规则时请保持 -j 1。

 示例:
   bash $0 -b root@example.com
   bash $0 -s /data/files -b user@host -d /backup
   bash $0 -s /data/files -b user@host -d /backup -j 4

EOF
}

require_arg() {
	[[ $# -ge 2 && -n "$2" ]] || die "选项 $1 需要一个非空参数"
}

while [[ $# -gt 0 ]]; do
	case "$1" in
	-s | --source-dir)
		require_arg "$@"
		SOURCE_DIR="$2"
		shift 2
		;;
	-b | --backup-server)
		require_arg "$@"
		BACKUP_SERVER="$2"
		shift 2
		;;
	-d | --backup-dir)
		require_arg "$@"
		BACKUP_DIR="$2"
		shift 2
		;;
	-l | --log-file)
		require_arg "$@"
		LOG_FILE="$2"
		shift 2
		;;
	-p | --port)
		require_arg "$@"
		PORT="$2"
		shift 2
		;;
	-j | --jobs)
		require_arg "$@"
		PARALLEL_JOBS="$2"
		shift 2
		;;
	--date-dir)
		USE_DATE_DIR=1
		shift
		;;
	-h | --help)
		show_help
		exit 0
		;;
	*)
		echo "未知参数: $1" >&2
		show_help >&2
		exit 2
		;;
	esac
done

if [[ -z "$BACKUP_SERVER" ]]; then
	die "-b/--backup-server 必填"
fi
if ! [[ "$PORT" =~ ^[0-9]+$ ]] || ((PORT < 1 || PORT > 65535)); then
	die "端口无效: $PORT"
fi
if ! [[ "$PARALLEL_JOBS" =~ ^[1-9][0-9]*$ ]]; then
	die "并行任务数必须是正整数: $PARALLEL_JOBS"
fi

while [[ "$SOURCE_DIR" != "/" && "$SOURCE_DIR" == */ ]]; do
	SOURCE_DIR="${SOURCE_DIR%/}"
done
while [[ "$BACKUP_DIR" != "/" && "$BACKUP_DIR" == */ ]]; do
	BACKUP_DIR="${BACKUP_DIR%/}"
done

if [ ! -d "$SOURCE_DIR" ]; then
	echo "[$(date '+%Y-%m-%d %H:%M:%S')] ❌ 源目录不存在: $SOURCE_DIR" >&2
	exit 1
fi

# 日志文件默认值
if [[ -z "$LOG_FILE" ]]; then
	LOG_FILE="$SOURCE_DIR/backup-to-srv.log"
fi

# ========== 📝 日志函数 ==========
log() {
	echo "[$(date '+%Y-%m-%d %H:%M:%S')] $1" | tee -a "$LOG_FILE"
}

shell_single_quote() {
	local s="$1"
	printf "'%s'" "${s//\'/\'\\\'\'}"
}

TMP_WORK_DIR=""
cleanup() {
	if [[ -n "$TMP_WORK_DIR" && -d "$TMP_WORK_DIR" ]]; then
		rm -rf -- "$TMP_WORK_DIR"
	fi
}
trap cleanup EXIT

is_archive_file() {
	local base="$1"
	local pattern
	for pattern in "${INCLUDE_PATTERNS[@]}"; do
		# shellcheck disable=SC2053 # INCLUDE_PATTERNS 有意使用 glob 通配模式匹配文件名
		if [[ "$base" == $pattern ]]; then
			return 0
		fi
	done
	return 1
}

validate_parallel_patterns() {
	local pattern
	for pattern in "${INCLUDE_PATTERNS[@]}"; do
		if [[ "$pattern" == */* || "$pattern" == *"**"* ]]; then
			log "❌ 错误: 并行模式不支持含 / 或 ** 的 INCLUDE_PATTERNS 模式: $pattern"
			return 1
		fi
	done
	return 0
}

run_parallel_rsync() {
	local raw_list path rel_path base
	local i idx=0 chunk_count=0
	local worker_log started_at
	local failed=0 j rc elapsed
	local -a chunk_files=()
	local -a chunk_counts=()
	local -a worker_pids=()
	local -a worker_logs=()
	local -a worker_starts=()

	if ! command -v find >/dev/null 2>&1 || ! command -v mktemp >/dev/null 2>&1; then
		log "❌ 错误: 并行模式需要 find 与 mktemp"
		return 1
	fi
	validate_parallel_patterns || return 1

	TMP_WORK_DIR=$(mktemp -d "${TMPDIR:-/tmp}/backup_site_pkgs.XXXXXX") || {
		log "❌ 错误: 无法创建并行传输临时目录"
		return 1
	}
	raw_list="$TMP_WORK_DIR/files.list"

	for ((i = 0; i < PARALLEL_JOBS; i++)); do
		chunk_files[$i]="$TMP_WORK_DIR/chunk.$i"
		chunk_counts[$i]=0
		if ! : >"${chunk_files[$i]}"; then
			log "❌ 错误: 无法创建临时分片文件: ${chunk_files[$i]}"
			return 1
		fi
	done

	if ! find -H "$SOURCE_DIR" -mindepth 1 ! -type d -print0 >"$raw_list" 2>>"$LOG_FILE"; then
		log "❌ 错误: 扫描源目录失败: $SOURCE_DIR"
		return 1
	fi

	while IFS= read -r -d '' path; do
		base="${path##*/}"
		if ! is_archive_file "$base"; then
			continue
		fi
		rel_path="${path#"$SOURCE_DIR"}"
		rel_path="${rel_path#/}"
		if ! printf '%s\0' "$rel_path" >>"${chunk_files[$idx]}"; then
			log "❌ 错误: 写入临时分片文件失败: ${chunk_files[$idx]}"
			return 1
		fi
		chunk_counts[$idx]=$((chunk_counts[idx] + 1))
		chunk_count=$((chunk_count + 1))
		idx=$(((idx + 1) % PARALLEL_JOBS))
	done <"$raw_list"

	if [[ "$chunk_count" -eq 0 ]]; then
		log "ℹ️ 未找到匹配 INCLUDE_PATTERNS 的压缩包，无需传输"
		return 0
	fi

	log "🔀 匹配到 $chunk_count 个压缩包，分片到最多 $PARALLEL_JOBS 个并行 rsync 任务"

	for ((i = 0; i < PARALLEL_JOBS; i++)); do
		if [[ "${chunk_counts[$i]}" -eq 0 ]]; then
			continue
		fi
		worker_log="$TMP_WORK_DIR/worker.$i.log"
		worker_starts[$i]=$(date +%s)
		log "🚀 启动 rsync worker $((i + 1))/$PARALLEL_JOBS: ${chunk_counts[$i]} 个文件"
		rsync -a --partial --relative \
			-e "ssh -o BatchMode=yes -o ConnectTimeout=10 -p $PORT" \
			--from0 --files-from="${chunk_files[$i]}" \
			"$SOURCE_DIR/" "$BACKUP_SERVER:$TARGET_DIR/" \
			>"$worker_log" 2>&1 &
		worker_pids[$i]=$!
		worker_logs[$i]="$worker_log"
	done

	for j in "${!worker_pids[@]}"; do
		rc=0
		wait "${worker_pids[$j]}" || rc=$?
		started_at="${worker_starts[$j]}"
		elapsed=$(($(date +%s) - started_at))
		if [[ "$rc" -eq 0 ]]; then
			log "✅ rsync worker $((j + 1)) 完成: ${chunk_counts[$j]} 个文件，耗时 ${elapsed} 秒"
		else
			failed=1
			log "❌ rsync worker $((j + 1)) 失败(退出码 $rc, ${chunk_counts[$j]} 个文件, 耗时 ${elapsed} 秒)"
			if [[ -s "${worker_logs[$j]}" ]]; then
				cat -- "${worker_logs[$j]}" >>"$LOG_FILE"
				cat -- "${worker_logs[$j]}" >&2
			fi
		fi
	done

	if [[ "$failed" -ne 0 ]]; then
		log "❌ 并行 rsync 备份存在失败任务，请查看日志: $LOG_FILE"
		return 1
	fi
	return 0
}

# 依赖检查
for cmd in rsync ssh; do
	if ! command -v "$cmd" &>/dev/null; then
		log "❌ 错误: $cmd 未安装，请先安装 $cmd"
		exit 1
	fi
done

LOG_DIR=$(dirname -- "$LOG_FILE")
if ! mkdir -p -- "$LOG_DIR"; then
	echo "[$(date '+%Y-%m-%d %H:%M:%S')] ❌ 错误: 无法创建日志目录: $LOG_DIR" >&2
	exit 1
fi
if ! touch -- "$LOG_FILE"; then
	echo "[$(date '+%Y-%m-%d %H:%M:%S')] ❌ 错误: 日志文件不可写: $LOG_FILE" >&2
	exit 1
fi

# ========== 🚀 开始执行 ==========
log "=== 🚀 启动压缩包备份任务 ==="

# 备份目标目录
if [[ "$USE_DATE_DIR" -eq 1 ]]; then
	TARGET_DIR="$BACKUP_DIR/$(date +%Y-%m-%d)"
else
	TARGET_DIR="$BACKUP_DIR"
fi

# 在服务器 B 上创建备份目录
log "📁 准备创建远程目录: $TARGET_DIR"
if ! ssh -o BatchMode=yes -o ConnectTimeout=10 -p "$PORT" "$BACKUP_SERVER" "mkdir -p -- $(shell_single_quote "$TARGET_DIR")" 2>>"$LOG_FILE"; then
	log "❌ 无法在 B 服务器创建目录，请检查网络或权限"
	exit 1
fi

# ========== ▶️ 执行备份 ==========
log "📤 开始同步压缩包到: $BACKUP_SERVER:$TARGET_DIR"

if [[ "$PARALLEL_JOBS" -gt 1 ]]; then
	if ! run_parallel_rsync; then
		exit 1
	fi
else
	# ========== 🔄 构建 rsync 命令 ==========
	RSYNC_CMD=(
		rsync
		-avP
		-e "ssh -o BatchMode=yes -o ConnectTimeout=10 -p $PORT"
		# -z #压缩传输,如果已经是压缩包,可以不使用,否则可能会影响传输速度
		--prune-empty-dirs
		--include="*/" # 保留子目录结构（关键！）
	)

	for pattern in "${INCLUDE_PATTERNS[@]}"; do
		RSYNC_CMD+=(--include="$pattern")
	done

	RSYNC_CMD+=(--exclude="*")  # 排除其他所有文件
	RSYNC_CMD+=("$SOURCE_DIR/") # 同步目录内容（注意末尾 /）
	RSYNC_CMD+=("$BACKUP_SERVER:$TARGET_DIR/")

	if ! "${RSYNC_CMD[@]}" 2>>"$LOG_FILE"; then
		log "❌ rsync 备份失败，请查看日志: $LOG_FILE"
		exit 1
	fi
fi

log "✅ 压缩包备份成功 → $BACKUP_SERVER:$TARGET_DIR"

log "=== 🎉 备份任务完成 ==="
