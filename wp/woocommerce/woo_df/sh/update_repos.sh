#!/bin/bash
# 适用于服务器(带有root权限),不建议用于个人电脑,个人电脑使用专用版本的更新脚本(或命令行)
# 主要适配通过宝塔安装的nginx等服务软件.
#
# [本地linux环境模拟时,请切换到root用户sudo su root ]
# 1. 如果代码仓库尚不存在,就会全新clone;
# 2. 在代码仓库已经clone的情况下,使用此脚本会拉取最新代码,并进行配置服务器环境.
# 3. 处理代码克隆或更新之外,额外的操作通过选项来控制,例如是否更新nginx配置目录中的文件,以及是否覆盖主配置文件nginx.conf等操作.
# 然后可以按照需要,统一执行服务器配置文件修改;
#
# 仅clone:
# mkdir -p -v $HOME/repos && git clone --depth 1 https://gitee.com/xuchaoxin1375/scripts.git $HOME/repos/scripts
#
# 单独拉取并修复此脚本:(如果某次更新引入错误导致更新脚本不可用时,通过下面的命令恢复)
# curl -SfL https://raw.githubusercontent.com/xuchaoxin1375/scripts/refs/heads/main/wp/woocommerce/woo_df/sh/update_repos.sh -o $HOME/sh/update_repos.sh
# bash $HOME/sh/update_repos.sh

#
# 强制更新代码(放弃已有更改)
#git fetch origin
#git reset --hard origin/main
#git pull

# 严格模式
# set -euo pipefail #慎用,可能会因为部分错误(重载nginx失败)导致覆盖逻辑不触发,考虑将更新cf_ip的代码作为选项执行.

version=20261204.1740

echo "当前脚本版本: $version;"
# ip=$(curl -sm 5 ipinfo.io | grep -Po '"ip": "\K[^"]*')
HOSTNAME="server[$(hostname)]"
log() {
    local dt
    dt="$(date +%F-%T.%3N)"
    echo "[$HOSTNAME][$dt] $*"
}
# 检查 git 是否已安装且可执行,缺失时立即失败,避免被误报为网络故障.
require_git() {
    if ! command -v git >/dev/null 2>&1; then
        log "[ERROR]:未检测到 git 命令，无法克隆或更新仓库。" >&2
        log "[HINT]:请先安装 Git 后重试（Debian/Ubuntu: apt install -y git；CentOS/RHEL: yum install -y git）。" >&2
        exit 1
    fi
    if ! git --version >/dev/null 2>&1; then
        log "[ERROR]:git 命令存在但无法正常执行，请检查 Git 安装是否完整。" >&2
        exit 1
    fi
}
REPO_SOURCE='github' # gitee或github或gitlab (gitee可能对国外ip服务器用户限流或要求注册账号,优先使用github或gitlab)
BRANCH="main"        # 或 "master"，根据实际情况调整
NGINX_CONF_DIR="/www/server/nginx/conf"
NGINX_CONFD_VHOST="/www/server/panel/vhost/nginx"
NGINX_CONF_FILE="$NGINX_CONF_DIR/nginx.conf"
REAL_CDN_IP="cf" # 非默认模式将被记为all
# 将sh中常用的shell函数插入到bash和zsh的配置文件中以便自动加载.
UPDATE_SHELLRC=0
# 配置变量
SH_SYM="$HOME/sh"
SH_WWW="/www/sh" #末尾不要加斜杠/

# sh="$SH_SYM" # 简写或者直接用SH_SYM
_SCRIPT_REPO_BASE="repos/scripts"
_SH_RELATIVE="wp/woocommerce/woo_df/sh"

# 计算最终的SCRIPT_ROOT路径
SCRIPT_ROOT_DEFAULT="$HOME/$_SCRIPT_REPO_BASE" # 默认的仓库目录(scripts仓库总目录)
SCRIPT_ROOT="${SCRIPT_ROOT_DEFAULT}"    # /root/repos/scripts 或 /home/user/repos/scripts,历史遗留目录为/repos/scripts

# (服务器端)兼容历史遗留路径,此时符号链接指向SCRIPT_ROOT_SERVER为主
SCRIPT_ROOT_SERVER="/$_SCRIPT_REPO_BASE"
# [[ -d $SCRIPT_ROOT_SERVER ]] && ln -snfv "$SCRIPT_ROOT" "$SCRIPT_ROOT_SERVER"
if [[ -d $SCRIPT_ROOT_SERVER ]]; then
    SCRIPT_ROOT="$SCRIPT_ROOT_SERVER"
    if [[ -d "$SCRIPT_ROOT_DEFAULT" ]]; then
        rm -rf "$SCRIPT_ROOT_DEFAULT"
    else
        mkdir -pv "$(dirname "$SCRIPT_ROOT_DEFAULT")"
    fi
    ln -snvf "$SCRIPT_ROOT_SERVER" "$SCRIPT_ROOT_DEFAULT"
fi

# shell脚本目录(sh)
SH_SCRIPT_DIR="$SCRIPT_ROOT/$_SH_RELATIVE"
REMOVE_OLD=0

# exit 0

# 开发模式(不执行远程拉取操作)
DEV_MODE=0
# CLI flags
FORCE=0
UPDATE_CODE=0
UPDATE_CONFIG=0
# 检测当前是否是宝塔环境
ISBT=false
if command -v bt &> /dev/null && [[ -e /www/server/panel ]]; then
    echo "当前用户使用宝塔..."
    ISBT=true
fi

print_usage() {
    cat << EOF
Usage: $(basename "$0") [options]

echo "script version: $version"

Options:
    -r, --repo-source    指定仓库源，可以是 gitee 或 github 或 gitlab
    -c, --update-code    更新仓库代码（clone / reset /pull）
    -g, --update-config  更新配置文件和符号链接等（覆盖/创建/重载 nginx, fail2ban 等）
    -f, -F, --update-config-force  强制更新配置文件(包括覆盖nginx.conf),
                         
    --rm, --remove-old         删除仓库,完全重新clone(务必谨慎使用,考虑手动备份或者将原来可能自定义的文件备份出来)
    -D, --dev-mode       开发模式,不执行远程拉取操作.
    -b, --branch         指定分支名称，默认为 main
    -R, --real_cdn_ip    使用非默认的客户ip解析.
    -h, --help           显示本帮助信息并退出

If neither --update-code nor --update-config is specified, the script
will default to updating code only (equivalent to \$(--update-code)).

This script will clone or update the git repository at $SCRIPT_ROOT and
optionally update several symlinks and nginx/fail2ban configuration files.
EOF
}

# Copies $source to $dest only if $dest does not already exist.
# If $dest does exist, this function does nothing.
# This is useful for avoiding unnecessary overwrite of existing files.
# Example: copy_if_need /path/to/template /path/to/destination
copy_if_need() {
    local source="$1"
    local dest="$2"
    [[ -f "$dest" ]] || cp -v "$source" "$dest"
}
parse_args() {

    # 解析脚本命令行参数
    while [ "$#" -gt 0 ]; do
        case "$1" in
            --rm | --remove-old)
                REMOVE_OLD=1
                shift
                ;;
            -b | --branch)
                BRANCH="$2"
                shift 2
                ;;
            -c | --update-code)
                UPDATE_CODE=1
                shift
                ;;
            -g | --update-config)
                UPDATE_CONFIG=1
                shift
                ;;

            -f | -F | --update-config-force)
                UPDATE_CONFIG=1
                FORCE=1
                shift
                ;;
            -r | --repo-source)
                REPO_SOURCE="$2"
                shift 2
                ;;
            -t | --repo-path)
                SCRIPT_ROOT="$2"
                shift 2
                ;;
            -R | --real_cdn_ip)
                REAL_CDN_IP="all"
                # log "已启用使用非默认客户IP解析的选项"
                shift
                ;;
            -U | --shellrc-update)
                # log "正在更新shellrc文件..."
                UPDATE_SHELLRC=1
                shift
                ;;
            -D | --dev-mode)
                DEV_MODE=1
                shift
                ;;
            -h | --help)
                print_usage
                exit 0
                ;;
            --) # end of options
                shift
                break
                ;;
            -*)
                log "Unknown option: $1"
                print_usage >&2
                exit 2
                ;;
            *)
                # positional arg (not used) – ignore for now
                shift
                ;;
        esac
    done

}
parse_args "$@"
# 创建shell脚本目录的短路径(符号链接)
ln -snfv "$SH_SCRIPT_DIR" "$SH_SYM"
log "基础目录: $SCRIPT_ROOT;"
# 移除可能的就链接,重新创建链接
# unlink $SH_SYM # 可以使用unlink命令安全删除符号链接(不会误删目标目录内的文件)🎈
log "[INFO]:更新符号链接$SH_WWW"
if ! [[ -e "$SH_WWW" ]]; then
    log "[INFO]:尚不存在符号链接[$SH_WWW],直接创建."
elif [[ -L $SH_WWW ]]; then
    ls -ld $SH_WWW
    log "[INFO]:删除符号链接$SH_WWW,以便更新指向."
    rm -fv "${SH_WWW%/}"
# fi
# 如果不是符号链接(而是目录),则询问是否删除,以便创建符号链接
elif [[ -d $SH_WWW ]]; then
    while true; do
        log "[WARN]:$SH_WWW是目录,是否备份并重命名以继续?"
        read -rp "请输入[Y/N]:" answer
        case $answer in
            [Yy])
                # rm -rfv "$SH_WWW"
                mv -fv "$SH_WWW" "${SH_WWW}.bak.$(date +%Y%m%d-%H%M%S)"
                break
                ;;
            [Nn])
                log "[INFO]:取消创建符号链接"
                break
                # exit 0
                ;;
            *)
                log "[ERROR]:请输入[Y/N]"
                # exit 1
                ;;
        esac
    done
fi
# 统一在这里创建符号链接$SH_WWW
ln -snfv "$SH_SYM" "$SH_WWW"

# nginx主配置文件源(用于覆盖服务器上的旧版本)
NGINX_CONF_TPL_DIR="$SH_SYM/nginx_conf"
NGINX_CONF_TPL_STD="$NGINX_CONF_TPL_DIR/nginx_nginx.conf"
NGINX_CONF_TPL_OPENRESTY="$NGINX_CONF_TPL_DIR/nginx_openresty.conf"

# 代码仓库来源
REPO_URL="https://$REPO_SOURCE.com/xuchaoxin1375/scripts.git"
URL_GITEE="https://gitee.com/xuchaoxin1375/scripts.git"
URL_GITHUB="https://github.com/xuchaoxin1375/scripts.git"
URL_GITLAB="https://gitlab.com/xuchaoxin1375/scripts.git"

log "[INFO](update_repos.sh):repository source: [$REPO_SOURCE];from git: [$REPO_URL]" #🎈

# 默认行为:在非开发模式下, 如果没有指定 -c/--update-code 或 -g/--update-config, 则默认启用更新代码
if [ $DEV_MODE -eq 0 ] && [ "$UPDATE_CODE" -eq 0 ] && [ "$UPDATE_CONFIG" -eq 0 ]; then
    log "[INFO]:启用更新代码"
    UPDATE_CODE=1
fi
# 更新基础性配置
## vim配置(默认覆盖掉旧vim配置文件)
nvim_conf_dir="$HOME/.config/nvim"
[[ -d $nvim_conf_dir ]] || mkdir -p "$nvim_conf_dir"
ln -sfv "$SH_SYM"/vimrc.vim ~/.vimrc
# 下面的配置要小心冲突.
# ln -sfv "$SH_SYM"/vimrc.vim ~/.config/nvim/init.vim
nvim_mine=~/.config/nvim/lua/mine/
mkdir -pv $nvim_mine
ln -sfv "$SH_SYM"/nvim_base.lua $nvim_mine/
# 在neovim中引用配置文件
if grep 'nvim_base' ~/.config/nvim/init.lua -q; then
    log "已找到nvim基础配置行,已跳过插入"
else
    log "未找到nvim基础配置行,正在添加..."
    echo 'require("mine.nvim_base")' >> ~/.config/nvim/init.lua
fi

# ===从远程仓库拉取更新代码===
if [ "$UPDATE_CODE" -eq 1 ]; then
    require_git

    # 确保父目录存在
    mkdir -p "$(dirname "$SCRIPT_ROOT")"

    log "🚀 正在同步仓库到最新版本: $SCRIPT_ROOT"

    if [[ $REMOVE_OLD -eq 1 ]]; then
        log "🗑️ 删除旧仓库..."
        rm -rf "$SCRIPT_ROOT"
    fi
    # 判断目录是否存在，决定是克隆还是更新

    # 定义源的优先级(尝试顺序数组)：将指定的 REPO_SOURCE 放在首位，其他作为备份
    case "$REPO_SOURCE" in
        "github") SOURCES=("$URL_GITHUB" "$URL_GITEE" "$URL_GITLAB") ;;
        "gitlab") SOURCES=("$URL_GITLAB" "$URL_GITHUB" "$URL_GITEE") ;;
        *) SOURCES=("$URL_GITEE" "$URL_GITHUB" "$URL_GITLAB") ;; # 默认 Gitee 优先
    esac

    # 目录不存在或不是 Git 仓库：执行浅克隆
    if [ ! -d "$SCRIPT_ROOT/.git" ]; then
        # log "📁 未检测到 Git 仓库，正在执行浅克隆..."
        # rm -rf "$SCRIPT_ROOT" # 防止存在非 Git 目录（如普通文件夹）

        # if git clone --depth 1 "$REPO_URL_GITEE" "$SCRIPT_ROOT"; then
        #     log "✅ 克隆成功($REPO_SOURCE)"
        # elif git clone --depth 1 "$REPO_URL_GITEE" "$SCRIPT_ROOT"; then
        #     log "✅ 克隆成功(gitee)"
        # elif git clone --depth 1 "$REPO_URL_GITHUB" "$SCRIPT_ROOT"; then
        #     log "✅ 克隆成功(github)"
        # else
        #     log "❌ 克隆失败，请检查网络或仓库地址"
        #     exit 1
        # fi

        # 准备工作：清理可能存在的残留目录
        log "📁 未检测到有效 Git 仓库，正在准备执行浅克隆..."
        rm -rf "$SCRIPT_ROOT"

        #  循环尝试序列中的仓库源
        CLONE_SUCCESS=false
        for URL in "${SOURCES[@]}"; do
            [ -z "$URL" ] && continue # 跳过空地址

            log "📡 尝试从 $URL 克隆..."
            # --depth 1 配合 --single-branch
            if git clone --progress --depth 1 --single-branch -b "$BRANCH" "$URL" "$SCRIPT_ROOT"; then
                log "✅ 克隆成功！(源: $URL)"
                # 检查sh短路径(符号链接)的有效性
                if [[ ! -e "$SCRIPT_ROOT" ]]; then
                    log "无效目录或符号:SCRIPT_ROOT:[$SCRIPT_ROOT]." >&2
                    exit 1
                fi
                CLONE_SUCCESS=true
                break
            else
                log "⚠️  该源连接失败，尝试下一个..."
                rm -rf "$SCRIPT_ROOT" # 关键：失败后必须清理目录，否则下次 clone 会报错
            fi
        done

        #  最终检查
        if [ "$CLONE_SUCCESS" = false ]; then
            log "❌ 所有远程源均克隆失败，请检查网络、仓库地址或分支是否存在！" >&2
            exit 1
        fi
    else
        # 已存在 Git 仓库：进入目录并强制更新
        log "🔁 检测到现有仓库，正在强制更新到最新版本..."

        (
            cd "$SCRIPT_ROOT" || {
                log "❌ 无法进入目录: $SCRIPT_ROOT" >&2
                exit 1
            }
            # 循环尝试序列中的仓库源(自动重试方案)
            UPDATE_SUCCESS=false # 初始化状态开关

            for URL in "${SOURCES[@]}"; do
                [ -z "$URL" ] && continue

                log "📡 尝试从 $URL 更新..."

                # 1. 动态设置远程地址 (这里建议直接用 $URL 变量，而不是 $REPO_URL)
                if ! git remote set-url origin "$URL"; then
                    log "⚠️  无法设置远程地址，尝试下一个源..."
                    continue
                fi

                # 2. 执行 Fetch
                log "📥 正在拉取分支 $BRANCH..."
                if git fetch origin "$BRANCH"; then
                    # --- 如果 fetch 成功，进入重置阶段 ---
                    log "✅ Fetch 成功，正在同步本地代码..."

                    if git reset --hard origin/"$BRANCH"; then
                        log "✨ 仓库已成功更新到源: $URL"
                        UPDATE_SUCCESS=true
                        break # 【关键】跳出 for 循环，不再尝试后续的源
                    fi
                else
                    log "⚠️  源 $URL 连接失败或分支不存在，尝试下一个..."
                fi
            done

            # 最后检查是否所有源都失败了
            if [ "$UPDATE_SUCCESS" = false ]; then
                log "❌ 错误：所有配置的远程源均无法完成更新，请检查网络、仓库地址或分支是否存在！"
                exit 1
            fi

            # 单次尝试方案

            #  定义不同源的仓库基础地址 (根据你的实际情况修改)
            # case "$REPO_SOURCE" in
            #     "github")
            #         REPO_URL=$URL_GITHUB
            #         ;;
            #     "gitlab")
            #         REPO_URL=$URL_GITLAB
            #         ;;
            #     "gitee")
            #         REPO_URL=$URL_GITEE
            #         ;;
            #     *)
            #         log "⚠️ 未知的 REPO_SOURCE: $REPO_SOURCE，将尝试使用当前配置的 origin"
            #         REPO_URL=""
            #         ;;
            # esac

        )

    fi

    log "🎉 代码同步完成：$SCRIPT_ROOT"
fi

# ===更新配置文件或模板===
if [ "$UPDATE_CONFIG" -eq 1 ]; then

    log "更新cloudflare ip信息..."
    update_cf_ip="$SH_SYM"/nginx_conf/update_cf_ip_configs.sh # 将改为可选项而不再是默认行为.
    if [[ -e "$update_cf_ip" ]]; then
        bash "$update_cf_ip" -n
    else
        log "未找到更新脚本: $update_cf_ip" >&2

        exit 1
    fi

    # 更新符号链接
    # 目录的符号链接(需要小心处理避免出现循环符号链接).可以先移除再创建防止嵌套
    # [ -L "$SH_SYM" ] && rm -f "$SH_SYM"
    if [ -L "$SH_SYM" ]; then
        log "Removing existing symbolic link $SH_SYM"
        rm -rfv "$SH_SYM"

    else
        log "$SH_SYM does not exist or is not a symbolic link."
    fi

    # 兼容wsl (脚本测试开发)
    # [[ -d /mnt/c/ ]] && ln -s -T $SCRIPT_ROOT /repos/scripts

    # ln -s -T /repos/scripts/wp/woocommerce/woo_df /www/woo_df -fv
    # ln -s -T /www/woo_df/sh "$SH_SYM" -fv # 使用-T选项防止嵌套,而-f选项配合-T是会将重复运行符号创建语句效果覆盖而不报错
    # ln -s -T /www/woo_df/pys /www/pys -fv
    # 脚本文件的符号链接
    ln -snfv "$SH_SCRIPT_DIR" "$SH_SYM"
    ln -snfv "$SH_SYM"/deploy_wp_full.sh /deploy.sh
    ln -snfv "$SH_SYM"/update_repos.sh /update_repos.sh
    ln -snfv "$SH_SYM"/nginx_conf/update_nginx_vhosts_conf.sh /update_nginx_vhosts_conf.sh

    # 不直接覆盖real_cdn_ip.conf,允许用户保留自己的版本,除非没有这个文件.
    # ln -snfv "$SH_SYM"/nginx_conf/real_cdn_ip.conf $NGINX_CONF_DIR/real_cdn_ip.conf -fv
    # 移除就的符号链接
    [[ -L "$NGINX_CONF_DIR/real_cdn_ip.conf" ]] && rm -fv "$NGINX_CONF_DIR/real_cdn_ip.conf"
    copy_if_need "$SH_SYM"/nginx_conf/real_cdn_ip.conf $NGINX_CONF_DIR/real_cdn_ip.conf

    # NGINX_CONFD_VHOST (将宝塔的vhost目录创建符号链接到总配置目录,便于访问和管理)
    [[ $ISBT == true ]] && ln -snfv "$NGINX_CONFD_VHOST" $NGINX_CONF_DIR/vhosts_confd -fv
    # 日志由于root用户操作可能更改所有者和写入权限,可能导致日志写入问题.
    # [[ $ISBT == true ]] && ln -snfv "/www/wwwlogs" $NGINX_CONF_DIR/logs -fv

    # 通配批量复制文件
    # html文件包括js挑战用到的页面
    # cp "$SH_SYM"/nginx_conf/{com_*.conf,*.html} "$NGINX_CONF_DIR" -fv
    cp -fv "$SH_SYM"/nginx_conf/*.html "$NGINX_CONF_DIR"
    # 绕过com_basic.conf(如果已经存在的话,这里面可能被定制话修改过,视为和nginx.conf级别需要-f覆盖)
    # com_secret.conf 保存服务器独立签名密钥,不随仓库模板覆盖
    com_confs=("$SH_SYM"/nginx_conf/com_*.conf)
    for conf in "${com_confs[@]}"; do
        _conf_name=$(basename "$conf")
        if [[ $_conf_name == "com_secret.conf" ]]; then
            continue
        fi
        if [[ $_conf_name == "com_basic.conf" ]] && [[ "$FORCE" -eq 0 ]]; then
            log "按需复制com_basic.conf文件到nginx配置目录中..."
            copy_if_need "$conf" "$NGINX_CONF_DIR"
            continue
        fi
        # 其他com_*.conf文件直接覆盖
        cp -fv "$conf" "$NGINX_CONF_DIR"
    done

    # com_secret.conf：缺失或仍为占位内容时生成随机密钥，已有有效密钥不覆盖
    secret_conf="$NGINX_CONF_DIR/com_secret.conf"
    if [[ ! -s "$secret_conf" ]] || grep -qE 'your_secret_key_here|CHANGE_ME' "$secret_conf" 2>/dev/null; then
        secret_value=$(openssl rand -base64 32 2>/dev/null | tr -d '\r\n' || true)
        if [[ -z "$secret_value" ]]; then
            secret_value=$(head -c 32 /dev/urandom | base64 | tr -d '\r\n')
        fi
        if [[ -z "$secret_value" ]]; then
            log "[ERROR]:无法生成 com_secret.conf 密钥" >&2
            exit 1
        fi
        if ! printf 'set $sc_secret "%s";\n' "$secret_value" > "$secret_conf"; then
            log "[ERROR]:写入 com_secret.conf 失败: $secret_conf" >&2
            exit 1
        fi
        chmod 600 "$secret_conf"
        log "已生成 com_secret.conf 签名密钥（权限 600）"
    else
        log "保留现有 com_secret.conf 签名密钥"
    fi

    # 默认使用自动挑战页；已有部署可能已手工切换为交互版，非强制模式下不覆盖
    if [[ ! -f "$NGINX_CONF_DIR/js_challenge_openresty.html" ]] || [[ "$FORCE" -eq 1 ]]; then
        cp "$NGINX_CONF_DIR"/js_challenge_openresty_auto.html \
            "$NGINX_CONF_DIR"/js_challenge_openresty.html -fv
    else
        log "保留现有 js_challenge_openresty.html（如需重置为自动模板请使用 -f）"
    fi

    log "处理real_cdn_ip选项: $REAL_CDN_IP"
    if [[ "$REAL_CDN_IP" == "all" ]]; then

        # 移除宝塔设置的real_cdn_ip.conf配置文件(内容清空)
        echo "" > /www/server/panel/vhost/nginx/real_cdn_ip.conf

        # 修改公共配置文件
        sed -i -E '
  \|include /www/.*/cf-realip\.conf;| s/^/# /
  s|#[[:space:]]*(include real_cdn_ip\.conf;)|\1|
' "$NGINX_CONF_DIR/com_com.conf"
    fi

    # 判断nginx是否可用
    openresty=false
    if type nginx &> /dev/null; then
        nginx_version=$(nginx -v 2>&1)
        log "当前 nginx 已安装"
        if echo "$nginx_version" | grep 'openresty' &> /dev/null; then
            log "当前 nginx 为 openresty: ( $nginx_version )"
            openresty=true
        else
            log "当前 nginx 非 openresty"
        fi
    else
        log "nginx 未安装，跳过 nginx 配置更新"
        nginx_version=""
    fi

    # 如果启用了 --force 选项,则备份宝塔的 nginx.conf 文件 ("$NGINX_CONF_DIR"/nginx.conf)
    # 并使用 "$SH_SYM"/nginx_conf/nginx.conf 覆盖宝塔的 nginx.conf 文件
    if [ "$FORCE" -eq 1 ]; then
        # 备份当前nginx.conf
        BACKUP_TS=$(date +%Y%m%d) # %H%M%S
        if [ -f "$NGINX_CONF_FILE" ]; then
            log "🔒 Force enabled: backing up existing nginx.conf to ${NGINX_CONF_FILE}.bak.${BACKUP_TS}"
            cp -fv "$NGINX_CONF_FILE" "${NGINX_CONF_FILE}.bak.${BACKUP_TS}"
        else
            log "ℹ️ No existing nginx.conf to backup at $NGINX_CONF_FILE"
        fi

        log "🔁 Overwriting $NGINX_CONF_FILE with $SH_SYM/nginx_conf/nginx.conf"
        # cp -fv "$SH_SYM"/nginx_conf/nginx_nginx.conf "$NGINX_CONF_FILE"
        # 执行覆盖
        if [[ $openresty = true ]]; then
            log "检测到 openresty, 使用 openresty 配置文件"
            cp "$NGINX_CONF_TPL_OPENRESTY" $NGINX_CONF_FILE -fv
        elif [[ $nginx_version = *"nginx"* ]]; then
            log "使用标准 nginx 配置文件"
            cp "$NGINX_CONF_TPL_STD" $NGINX_CONF_FILE -fv
        fi
    fi

    # OpenResty 环境确保启用 com_basic.conf 中的 com_js_signed.conf include（非强制模式也生效）
    if [[ $openresty = true ]] && [[ -f "$NGINX_CONF_DIR/com_basic.conf" ]]; then
        if grep -qE '^[[:space:]]*#[[:space:]]*include .*com_js_signed\.conf;' "$NGINX_CONF_DIR/com_basic.conf"; then
            log "启用 com_basic.conf 中的 com_js_signed.conf include"
            sed -i.bak -E 's|^[[:space:]]*#[[:space:]]*(include .*com_js_signed\.conf;.*)|\1|' \
                "$NGINX_CONF_DIR/com_basic.conf"
        fi
    fi

    # 让nginx重新加载配置🎈
    nginx -t && nginx -s reload

    # ==fail2ban配置文件
    # 检查是否安装fail2ban,如果没有则跳过下面操作
    if [[ -d /etc/fail2ban ]]; then
        # 如果/etc/fail2ban/fai2ban.repos事先存在则先删除
        f2b_repos='/etc/fail2ban/fail2ban.repos'
        if [ -d $f2b_repos ]; then
            log "🗑️  删除已存在的符号链接或目录: $f2b_repos"
            rm -rfv "$f2b_repos"
        fi
        # 仓库中的fail2ban配置目录软链接到/etc/fail2ban/下(便于编辑器内编辑时参考)
        ln -s "$SH_SYM"/fail2ban/ $f2b_repos -fv
        # 自定义过滤器
        cp "$SH_SYM"/fail2ban/filter.d/* /etc/fail2ban/filter.d/ -fv

        # fail2ban源配置文件(.conf)
        cf_basic_tpl="$SH_SYM/fail2ban/action.d/cloudflare-tpl.conf"

        cf_mode_tpl="$SH_SYM/fail2ban/action.d/cloudflare-mode-tpl.conf"
        nginx_cf_jail_tpl="$SH_SYM/fail2ban/jail.d/nginx-cf-warn.conf"
        # 目标位置(.local)
        cf_action1='/etc/fail2ban/action.d/cloudflare1.local'
        cf_action2='/etc/fail2ban/action.d/cloudflare2.local'

        cf_mode='/etc/fail2ban/action.d/cloudflare-mode.local'
        nginx_cf_jail='/etc/fail2ban/jail.d/nginx-cf-warn.local'
        # 根据需要复制对应数量文件(注意编号)
        # 由于cp的-n参数在将来可能发生变化,且--update=none老版本cp可能不支持,所以这里使用判断语句
        # 直接cp默认不覆盖,但是会打印报错信息,观感不好,尽管可以重定向错误信息输出到空,但这不是很好
        # cp -nv "$cf_mode" /etc/fail2ban/action.d/cloudflare-mode.local
        # cp -nv "$cf_basic" /etc/fail2ban/action.d/cloudflare1.local
        # cp -nv "$cf_basic" /etc/fail2ban/action.d/cloudflare2.local

        copy_if_need "$cf_basic_tpl" "$cf_action1"
        copy_if_need "$cf_basic_tpl" "$cf_action2"
        copy_if_need "$cf_mode_tpl" "$cf_mode"
        copy_if_need "$nginx_cf_jail_tpl" "$nginx_cf_jail"
    else
        log "fail2ban 未安装，跳过 fail2ban 配置更新"
    fi

fi

# 让指定目录下所有脚本文件(.sh)可执行🎈
# shellcheck disable=SC2154
find "$SH_SYM" -type f \( -name "*.sh" -o -name "*.bash" \) -exec chmod +x {} \;

if [[ $UPDATE_SHELLRC == 1 ]]; then
    # 向bash,zsh配置文件导入常用的shell函数,比如wp命令行等
    bash "$SH_SYM"/shellrc_addition.sh && exec bash
fi
