#!/usr/bin/env bash
# 清理 WordPress 插件目录中的 0 字节文件：找到后立即逐条打印并删除。
# 默认扫描 /www/wwwroot/*/*/wordpress/wp-content/plugins，可用 --dir 指定目录。
# 用法见 --help。
set -uo pipefail

readonly DEFAULT_ROOT="/www/wwwroot"
ROOT="$DEFAULT_ROOT"
ROOT_SET=false
DRY_RUN=false
declare -a TARGET_DIRS=()

usage() {
	cat <<'EOF'
用法: bash clean_wp_plugins_empty_files.sh [选项]

查找并立即删除 WordPress 插件目录中的 0 字节普通文件，仅处理 plugins 目录直属文件（父目录必须为 plugins），不进入插件子目录；仅含空白字符的非空文件不处理。
默认扫描 /www/wwwroot/*/*/wordpress/wp-content/plugins；找到文件后逐条打印并执行删除，不等全部扫描结束。
仅输出有命中的目录和文件记录；目录或整次扫描无命中时不输出日志，也不输出开头模式和末尾汇总。

工作模式:
  默认               发现 0 字节文件后立即打印并删除
  --dry-run          只逐条打印将删除的文件，不修改文件系统

选项:
  -d, --dir DIR      指定要扫描的 plugins 目录，可重复；使用 --dir 后不再扫描默认路径
  --root DIR         指定默认路径的根目录（默认: /www/wwwroot），与 --dir 不能同时使用
  --dry-run          只预览，不删除
  -h, --help         显示本帮助

前置条件:
  - --root / --dir 必须是绝对路径，目录需存在且可读；--dir 必须指向名为 plugins 的非符号链接目录；
  - 删除文件需要目录写权限；不跟随符号链接、不进入插件子目录、不删除空目录，仅含空白字符的非空文件不会被删除；
  - 删除失败时向 stderr 报错并继续处理其余文件，最终退出码为 1。

示例:
  bash clean_wp_plugins_empty_files.sh --dry-run
  bash clean_wp_plugins_empty_files.sh
  bash clean_wp_plugins_empty_files.sh --root /wwwdata/wwwroot
  bash clean_wp_plugins_empty_files.sh --dir /www/wwwroot/zw/example.com/wordpress/wp-content/plugins
EOF
}

die() {
	printf '错误: %s\n' "$*" >&2
	exit 2
}

normalize_abs_dir() {
	local value="$1"
	value="${value%/}"
	[[ -n "$value" ]] || value="/"
	printf '%s' "$value"
}

while (($# > 0)); do
	case "$1" in
	-d | --dir)
		(($# >= 2)) || die "参数 $1 缺少取值"
		[[ $ROOT_SET == false ]] || die "--root 与 --dir 不能同时使用"
		[[ "$2" == /* ]] || die "扫描目录必须是绝对路径: $2"
		TARGET_DIRS+=("$(normalize_abs_dir "$2")")
		shift 2
		;;
	--root)
		(($# >= 2)) || die "参数 $1 缺少取值"
		((${#TARGET_DIRS[@]} == 0)) || die "--root 与 --dir 不能同时使用"
		[[ "$2" == /* ]] || die "根目录必须是绝对路径: $2"
		ROOT="$(normalize_abs_dir "$2")"
		ROOT_SET=true
		shift 2
		;;
	--dry-run)
		DRY_RUN=true
		shift
		;;
	-h | --help)
		usage
		exit 0
		;;
	*)
		die "未知参数: $1（可用 --help 查看用法）"
		;;
	esac
done

for cmd in find rm; do
	command -v "$cmd" >/dev/null 2>&1 || die "缺少依赖命令: $cmd"
done

if ((${#TARGET_DIRS[@]} == 0)); then
	[[ -d "$ROOT" ]] || die "扫描根目录不存在: $ROOT"
	shopt -s nullglob
	for candidate in "$ROOT"/*/*/wordpress/wp-content/plugins; do
		if [[ -L "$candidate" ]]; then
			printf '警告: 跳过符号链接目录: %s\n' "$candidate" >&2
		elif [[ -d "$candidate" ]]; then
			TARGET_DIRS+=("$candidate")
		fi
	done
	shopt -u nullglob
	if ((${#TARGET_DIRS[@]} == 0)); then
		exit 0
	fi
else
	for dir in "${TARGET_DIRS[@]}"; do
		[[ "$dir" != "/" ]] || die "不能直接扫描根目录 /，请指定 plugins 目录"
		[[ ! -L "$dir" ]] || die "扫描目录不能是符号链接: $dir"
		[[ -d "$dir" ]] || die "扫描目录不存在: $dir"
		[[ "${dir##*/}" == "plugins" ]] || die "扫描目录必须指向名为 plugins 的目录: $dir"
	done
fi

rc=0
empty_count=0
deleted_count=0
failed_count=0
mode_printed=false

print_mode() {
	if [[ $mode_printed == true ]]; then
		return
	fi
	if [[ $DRY_RUN == true ]]; then
		printf '模式: dry-run（只预览，不删除）；扫描目录 %d 个。\n' "${#TARGET_DIRS[@]}"
	else
		printf '模式: 立即删除；扫描目录 %d 个。\n' "${#TARGET_DIRS[@]}"
	fi
	mode_printed=true
}

for dir in "${TARGET_DIRS[@]}"; do
	dir_printed=false
	exec 3< <(find -P "$dir" -maxdepth 1 -type f -empty -print0)
	find_pid=$!

	while IFS= read -r -d '' file <&3; do
		((empty_count++))
		print_mode
		if [[ $dir_printed == false ]]; then
			printf '扫描: %s\n' "$dir"
			dir_printed=true
		fi

		if [[ $DRY_RUN == true ]]; then
			printf '[dry-run] 将删除: %s\n' "$file"
			continue
		fi

		if rm -f -- "$file"; then
			((deleted_count++))
			printf '删除: %s\n' "$file"
		else
			printf '错误: 删除失败: %s\n' "$file" >&2
			((failed_count++))
			rc=1
		fi
	done

	exec 3<&-
	if ! wait "$find_pid"; then
		printf '错误: 扫描目录失败: %s\n' "$dir" >&2
		rc=1
	fi
done

if ((empty_count > 0)); then
	if [[ $DRY_RUN == true ]]; then
		printf '完成（dry-run）: 发现 0 字节文件 %d 个，未删除；失败 %d 个。\n' "$empty_count" "$failed_count"
	else
		printf '完成: 删除 0 字节文件 %d 个，失败 %d 个。\n' "$deleted_count" "$failed_count"
	fi
fi
exit "$rc"
