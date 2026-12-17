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
PORT=22 # 远程服务器的sshd服务监听的端口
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
   -l, --log-file <文件>        指定日志文件 (默认: 源目录/backup-to-srv.log)
   -d, --backup-dir <目录>      指定备份目录 (默认: /www/wwwroot/xcx/default)
   --date-dir                   启用创建每日备份子目录 (如 2025-09-12),这不建议,对rsync检查增量不简便
   -h, --help                   显示帮助信息

 示例:
   bash $0 -b root@example.com
   bash $0 -s /data/files -b user@host -d /backup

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

# ========== ▶️ 执行备份 ==========
log "📤 开始同步压缩包到: $BACKUP_SERVER:$TARGET_DIR"

if "${RSYNC_CMD[@]}" 2>>"$LOG_FILE"; then
	log "✅ 压缩包备份成功 → $BACKUP_SERVER:$TARGET_DIR"
else
	log "❌ rsync 备份失败，请查看日志: $LOG_FILE"
	exit 1
fi

log "=== 🎉 备份任务完成 ==="
