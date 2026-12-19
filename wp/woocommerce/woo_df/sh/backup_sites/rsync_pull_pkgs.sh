#!/bin/bash
# 适用于服务器迁移场景
# 老服务器上将网站包导出使用get_site_pkgs.sh ,可以指定白名单导出(可选立即推送到备份服务器上);
# 新服务器上使用本脚本拉取指定的网站包到指定目录中.
# 注意:修复这些遗漏的网站后,请重新更新插件和functions(如果是刚导出来的,也建议检查插件目录和functions.php文件)

VERSION=20261217.0920

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
UTILS_FILE="${SCRIPT_DIR}/../shell_utils.sh"
if [[ ! -r "$UTILS_FILE" ]]; then
	echo "错误: 找不到 shell_utils.sh: $UTILS_FILE" >&2
	exit 1
fi
# shellcheck source=/dev/null
source "$UTILS_FILE"
if ! declare -F rsync_copy >/dev/null; then
	echo "错误: shell_utils.sh 中未定义 rsync_copy 函数" >&2
	exit 1
fi

list_file=""
remote_host=""
user=""
server=""
adminer=""
port=22
local_base="/srv/uploads/uploader/recovery"
local_dir=""
remote_dir=""

die() {
	echo "错误: $*" >&2
	exit 2
}

usage="
拉取指定的网站包到指定目录中.version:$VERSION
Usage:
    $(basename "$0") [options]
Options:
    -h, --help                  显示帮助信息
    -f, -l, --list-file <file>  指定要拉取的网站包列表文件,eg: pkg_list.txt (每行一个域名或URL,支持#或;注释)
    -r, --remote-host <host>    指定远程主机,eg: 192.168.1.10
    -u, --user <user>           指定网站所属人员,eg: zlj
    -p, --port <port>           指定备份服务器的端口,default: 22
    -s, --server <server>       指定原服务器(被迁出)的名字,eg: s3
    -a, --adminer <adminer>     指定网站管理员,eg: xcx
    --local-base <dir>          指定本地恢复基础目录 (默认: /srv/uploads/uploader/recovery)

EXAMPLE:
# 拉取单个站(example.com)的包示例(这里用进程替换的写法<(echo 'example.com')来指定,可以免去手动创建白名单文件:
bash ~/sh/backup_sites/rsync_pull_pkgs.sh -f <(echo 'example.com') -r 192.0.2.10 -u zlj -a xcx -s s3

NOTES: 注意:修复这些遗漏的网站后,请重新更新插件和functions(如果是刚导出来的,也建议检查插件目录和functions.php文件)

"

require_arg() {
	[[ $# -ge 2 && -n "$2" ]] || die "选项 $1 需要一个非空参数"
}

parse_args() {
	while [[ $# -gt 0 ]]; do
		case "$1" in
		-h | --help)
			echo "$usage"
			exit 0
			;;
		-f | -l | --list-file)
			require_arg "$@"
			list_file="$2"
			shift 2
			;;
		-r | --remote-host)
			require_arg "$@"
			remote_host="$2"
			shift 2
			;;
		-u | --user)
			require_arg "$@"
			user="$2"
			shift 2
			;;
		-p | --port)
			require_arg "$@"
			port="$2"
			shift 2
			;;
		-s | --server)
			require_arg "$@"
			server="$2"
			shift 2
			;;
		-a | --adminer)
			require_arg "$@"
			adminer="$2"
			shift 2
			;;
		--local-base)
			require_arg "$@"
			local_base="$2"
			shift 2
			;;
		--)
			shift
			break
			;;
		-?*)
			echo "Unknown option: $1" >&2 #输出错误信息到标准错误
			echo "$usage" >&2
			exit 2
			;;
		*)
			die "未知参数: $1"
			;;
		esac
	done
	[[ $# -eq 0 ]] || die "存在无法识别的参数: $*"
}
parse_args "$@"

[[ -n "$list_file" ]] || die "缺少 -f/--list-file 参数"
[[ -r "$list_file" ]] || die "列表文件不存在或不可读: $list_file"
[[ -n "$remote_host" ]] || die "缺少 -r/--remote-host 参数"
[[ -n "$user" ]] || die "缺少 -u/--user 参数"
[[ -n "$server" ]] || die "缺少 -s/--server 参数"
[[ -n "$adminer" ]] || die "缺少 -a/--adminer 参数"
if ! [[ "$port" =~ ^[0-9]+$ ]] || ((port < 1 || port > 65535)); then
	die "端口无效: $port"
fi

while [[ "$local_base" != "/" && "$local_base" == */ ]]; do
	local_base="${local_base%/}"
done

# 构造本地路径和远程路径
local_dir="${local_base}/${user}/deployed"
remote_dir="/www/wwwroot/${adminer}/${server}/${user}/deployed"

# 打印并检查参数:
echo "user: $user"
echo "server: $server"
echo "local_dir: $local_dir"
echo "remote_dir: $remote_dir"
echo "list_file: $list_file"

trim() {
	local var="$*"
	var="${var#"${var%%[![:space:]]*}"}"
	var="${var%"${var##*[![:space:]]}"}"
	printf '%s' "$var"
}

# 将从URL或域名规范化后的主机名提取出来;保留非www子域名,不再按最后两段截断(兼容.com.cn等多级后缀)
get_main_domain() {
	printf '%s\n' "$1" |
		sed -E 's#^[a-zA-Z][a-zA-Z0-9+.-]*://##; s#/.*##; s#\?.*##; s#\#.*##; s#:.*##; s#[[:space:]]##g; s#^www\.##; s#\.$##'
}

# 读取域名列表,过滤空行、注释和重复项
declare -a raw_names=()
mapfile -t raw_names < <(tr -d '\r' <"$list_file") || true
declare -a names=()
declare -A seen_names=()
for raw in "${raw_names[@]}"; do
	line=$(trim "$raw")
	[[ -n "$line" ]] || continue
	if [[ "$line" == \#* || "$line" == \;* ]]; then
		continue
	fi
	name=$(get_main_domain "$line")
	if [[ -z "$name" ]]; then
		echo "警告: 无法解析域名，已跳过: $raw" >&2
		continue
	fi
	if [[ -n "${seen_names[$name]+x}" ]]; then
		continue
	fi
	seen_names["$name"]=1
	names+=("$name")
done

if [[ ${#names[@]} -eq 0 ]]; then
	echo "错误: 列表文件中没有有效域名: $list_file" >&2
	exit 1
fi

success=0
failed=0
for name in "${names[@]}"; do
	for pkg in "$remote_dir/${name}.zst" "$remote_dir/${name}.sql.zst"; do
		if rsync_copy -W -p "$port" "$remote_host" "$local_dir" "$pkg"; then
			((success++)) || true
		else
			echo "错误: 拉取失败: $pkg" >&2
			((failed++)) || true
		fi
	done
done

echo "拉取完成: 成功 $success 个包, 失败 $failed 个包"
if ((failed > 0)); then
	exit 1
fi
