#!/bin/bash
# 网站部署脚本,可以批量并行部署多个站点,可以指定并发数量.
# 对于对硬盘用户,请事先决定将网站部署到哪个盘(目录)中,通过-r指定要解压到的目录
# 如果你发现某个盘已经快满了，请及时更换默认的解压目录到另一个磁盘上(尤其是定时任务中的解压配置脚本参数)
# (如果条件允许,将多个磁盘合并为一个逻辑磁盘会便于使用,省去切换磁盘的麻烦)
# 尽管脚本可以检测可用磁盘并计算磁盘使用情况然后自动切换,但默认的自动切换策略不一定是用户想要的行为
# 特别是宝塔批量建站创建的网站路径需要和实际解压路径对应
# 或许我们可以用符号链接在相关磁盘目录下创建对应的符号解决,
# 但是符号连接毕竟和普通目录有差异,可能有权限问题需要额外配置.)
#
# 解压部署以外的功能:
#
# 执行正式的解压部署前检查数据库连通性,否则停止脚本
# 如果需要排查问题,或者发现脚本直接停止运行,使用-v选项打印详细信息.
# 统计运行时间,统计失败任务数量
# 部署指定路径下的站点(单个站点),支持指定站点压缩包名称(域名),脚本自动搜索满足该名称的站点包进行部署
# TODO:
# 1. 对于多个磁盘的服务器,检测磁盘使用情况自动处理解压位置(为每个盘事先设定一个项目目录)
# 2. 并发部署中的日志打印在终端容易错乱,改进此问题.

VERSION=20261226.1046
shopt -s extglob globstar
shopt -s nullglob
# === 配置参数 ===
# 依赖说明:依赖于外部的伪静态规则文件RewriteRules.LF.conf,以及一些实用性程序(7z,unzip等)

DEPLOY_MODE="auto" # 部署模式(批量解压或手动指定压缩包解压特定网站)
# 并发方案:
JOBS=5 # 默认并发数,根据服务器性能和实际情况调整
STRICT_MODE="false"
UPLOADER="uploader" # 默认uploader,成员通过(sftp等)上传到指定目录所用的专用用户名
UPLOADER_DIR="/srv/uploads/uploader"
PACK_ROOT="$UPLOADER_DIR/files" # 仅存放人员名目录

STATUS_TAG_DIR="$UPLOADER_DIR/status_tags" # 存放部署状态标记文件的目录(简单起见,将所有标记文件放到统一的目录中,而不分散存放)
ENABLE_TAG=true                           # 是否启用部署状态标记(默认启用,用于进度记录与续跑跳过;可用--disable-tag关闭)

REMOVE_AFTER_DEPLOY=false # 是否在部署完成后删除压缩包文件(默认false,按需归档),如果是迁移场景,在服务器空间有限的情况下启用此选项.

PLUGINS_HOME="/www"
PROJECT_HOME="/www/wwwroot"
SH_SYM="/www/sh"
SITE_DIR_PACK=""
FUNCTIONS_PHP="/www/functions.php"
ARCHIVE_FORMATS=(zip 7z tar lz4 zst)
# 磁盘使用率阈值(百分比,1-100),达到或超过时拒绝部署;命令行 --disk-usage-limit 覆盖此环境变量/默认值
DISK_USAGE_LIMIT="${DISK_USAGE_LIMIT:-90}"

# ARCHIVE_FORMATS_STR=$(IFS=,; echo "${ARCHIVE_FORMATS[*]}") #可以配合eval使用
# 默认的网站压缩包存放目录的共同祖先目录(下面有各个人员名的专属目录)
# 数据库连接默认值(覆盖顺序: 命令行选项 > 同名环境变量 > 以下默认值; 密码不设内置默认值)
DB_HOST="${DB_HOST:-localhost}" # 数据库主机
DB_USER="${DB_USER:-root}"
DB_PASSWORD="${DB_PASSWORD:-}"
DB_PORT="${DB_PORT:-3306}"

DEPLOYED_DIR="$UPLOADER_DIR/deployed_all"
PLUGIN_INSTALL_MODE="symlink"    # 插件安装模式: symlink(符号链接), copy(复制)
USER_DIRS=()                     #需要部署的用户目录,可以指定多个(重复使用-u选项指定人员目录名)
SITE_ROOT_NAME="wordpress"       # 站点根目录是否要包一层wordpress目录
SKIP_SCAN_PATTERN="*/deployed/*" # 对于部署指定包的模式下,功能find扫描参考跳过部分目录(*deployed*不如*/deployed/*严谨)
FAST=false                       #快速模式(将数据库的导入和网站的解压并行化,deploy_site内的局部并行,适合极速部署单个站点)
# 跳过解压网站根目录及其相关操作(假设已经解压过根目录包了),如果不想跳过则设为空串""即可.
SITE_ROOT_SKIP=false
# 跳过数据库导入(假设已经导入过sql文件了),此选项几乎不使用(完整流程会有步骤修改数据库中的某些字段)除非某次解压部分目录有异常而数据库导入处理是完成的;
# 否则,如果使用此选项跳过数据库导入,则需要注意手动修改
# TODO:在wp-config.php中设定home_url和site_url
SITE_DB_SKIP=false

# 统计后台作业pid
PIDS=()
DRY_RUN=false
ASSUME_ANSWER=""
FAILED=0
SUCCESSED=0
INTERRUPTED=false
INTERRUPT_SIGNAL=""
STOP_REASON=""
UNLAUNCHED_COUNT=0
BATCH_TOTAL=0
BATCH_SKIPPED=0
BATCH_PENDING=0
declare -A PID_TASK_MAP PID_TASK_MAP_FAILED PID_TASK_MAP_SUCCESSED

# wp配置文件编辑标记(首选插入位置)
APPEND_MARKER='Add any custom values between this line and the "stop editing" line'
# 部分精简模板移除了注释,找不到 APPEND_MARKER 时匹配 WordPress 加载语句作为兜底
WP_SETTINGS_ANCHOR_REGEX="^[[:space:]]*require(_once)?[[:space:]]*[(]?[[:space:]]*ABSPATH[[:space:]]*[.][[:space:]]*['\"]wp-settings[.]php['\"][[:space:]]*[)]?[[:space:]]*;[[:space:]]*$"
# 部署脚本托管的 HTTPS 配置块:整段移除旧写法后重建,保证多次部署语义幂等
WP_CONFIG_HTTPS_START_MARKER='/* >>> deploy-managed:https:start >>> */'
WP_CONFIG_HTTPS_END_MARKER='/* <<< deploy-managed:https:end <<< */'
SH=/www/sh # linux 软连接短路径风格

# 计算可用SH目录,通过变量引用来更改参数
# arguments:
#   $1: 需要被更改值的变量
# example:
#   get_sh_dir SH
get_sh_dir() {
    local -n _sh="$1"
    # 关闭shellcheck路径检查多余报错,尤其是其他平台开发时,使用source命令
    # shellcheck source=/dev/null
    SH1=$HOME/repos/scripts/wp/woocommerce/woo_df/sh # linux风格
    SH2="/c/repos""${SH1}"                           # git bash风格
    # 计算并确定可用的SH目录
    [[ -d $SH1 ]] && SH="$SH1"
    [[ -d $SH2 ]] && SH="$SH2"
    _sh="$SH"

}
get_sh_dir SH && SHELL_UTILS="$SH/shell_utils.sh" || exit 1
echo "deploy_script_version: $VERSION"
# shellcheck disable=SC1090
source "$SHELL_UTILS"

# 判断是否启用了verbose模式
verbose() {
    [[ $VERBOSE == "true" ]] && return 0
    return 1
}

# === 函数：显示帮助信息 ===
show_help() {
    cat <<- EOF
        用法：$0 [选项]

        描述:
          WordPress 站点批量部署脚本，支持并发部署、数据库导入、插件安装等功能。
          对于多硬盘服务器，可能需要设置 --pack-root 和 --project-home 参数。
         FAST 模式下并发执行时,注意:
         1. 两个子进程的 stdout/stderr 会混在一起，建议分别重定向
         2. & 会 fork 子进程，子进程中无法修改父进程的变量

        部署模式:
          -M, --deploy-mode MODE     部署模式：single(单站) 或 auto(批量扫描) (默认:$DEPLOY_MODE)
          --fast                     快速部署:部署站点的时候同时处理数据库的导入和站点根目录的解压(建议仅用在单个站点的部署上)

        路径配置:
          -p, --pack-root DIR        设置压缩包根目录 (默认:$PACK_ROOT)
          -r, --project-home DIR     设置站点项目目录 (默认:$PROJECT_HOME)
          --deployed-dir DIR         设置已部署包归档目录 (默认:$DEPLOYED_DIR)
          --site-sql-pack FILE       单站模式：设置数据库 SQL 压缩包路径
          -S, --site-dir-pack-standard FILE  单站模式：设置网站目录压缩包（标准路径）
          -P, --site-dir-pack FILE   单站模式：设置网站目录压缩包路径

        磁盘空间保护:
          --disk-usage-limit PERCENT 设置磁盘使用率阈值(百分比,范围 1-100;环境变量 DISK_USAGE_LIMIT,默认:$DISK_USAGE_LIMIT)
                                     启动预检、派发站点、站点开始与解压前检查 PACK_ROOT、PROJECT_HOME 和临时目录
                                     (TMPDIR,默认 /tmp)所在文件系统,达到或超过阈值时拒绝执行;--dry-run 跳过拒绝检查。
                                     清理建议(按优先级):
                                     - 高优先级: 无需追溯原包时启用 --remove-after-deploy(--rm),每站部署成功后立即删除该站压缩包。
                                     - 高优先级: 清理 deployed/ 归档旧包、解压残留临时文件,或将 --pack-root/--project-home 迁到更大磁盘。
                                     - 中优先级: 清理过期日志、无用缓存与不用的备份归档(确认无需追溯后再删除);仍不足时扩容磁盘。

        数据库配置(覆盖顺序: 命令行选项 > 同名环境变量 > 默认值; 数据库名按 <用户目录>_<最终域名> 生成):
          --db-user USER                            设置数据库用户名 (环境变量 DB_USER,默认:$DB_USER)
          --db-pass, --db-password PASS             设置数据库密码 (环境变量 DB_PASSWORD,默认空,未提供时尝试免密连接)
          --db-host HOST                            设置数据库主机 (环境变量 DB_HOST,默认:$DB_HOST)
          --db-port PORT                            设置数据库端口 (环境变量 DB_PORT,默认:$DB_PORT,范围 1-65535;
                                                    非 3306 时写入 wp-config.php 的 DB_HOST 为 HOST:PORT)

        站点配置:
        -u, -U, --user-dir DIR     指定用户目录（可多次使用以处理多个用户）
        -n, --domain-name NAME     设置网站域名
        -N, --update-domain-name NAME  更新已上传包网站的域名
        -W, --site-root-name NAME  设置站点根目录名称 (默认:$SITE_ROOT_NAME)
        --append-marker            设置 wp-config.php 文件中追加插入的标记(例如注释行 stop editing),新内容加查到该标记行下方.
        --uploader USER            设置 uploader 用户名 (默认:$UPLOADER)
        --tag-dir DIR              存放部署状态标记文件的目录(默认:$STATUS_TAG_DIR)
        --enable-tag               启用部署状态标记(默认已启用,保留兼容)
        --disable-tag, --no-tag    禁用部署状态标记(不记录逐站完成状态,重跑不自动跳过已完成站点)

        进度与续跑:
          默认启用持久化逐站完成标记: 启动先打印本批次发现/跳过/待部署站点数与并发、磁盘阈值、包处理策略;
          每站部署成功并完成收尾校验后先原子写完成标记,再按策略删除或归档压缩包;重跑自动跳过已完成站点,
          失败或中断站点因无完成标记会被重试。收到 INT/TERM 时停止派发新站点并等待在途站点完成当前部署,
          输出未派发数量与汇总后以 130/143 退出;未派发站点压缩包保持原状。--dry-run 不写标记。

        插件配置:
          -m, --plugin-install-mode MODE  插件安装模式：symlink(符号链接) 或 copy(复制) (默认:$PLUGIN_INSTALL_MODE)

        跳过选项:
          -R, --site-root-skip       跳过网站根目录解压
          -D, --site-db-skip         跳过数据库导入
          --ssp, --skip-scan-pattern PATTERN  扫描站点包时跳过指定目录模式 (默认:$SKIP_SCAN_PATTERN)

        压缩配置:
          --pack-format FORMAT       扫描站点包时限定压缩格式（如：zst,zip,tar 等）
          -K, --keep-pack, --no-move-pack  部署后压缩包原地不动（不移动归档到 deployed 目录）;
                                            若以人员为单位拷贝站点,在该人员所有包传输完毕前不适合使用此选项,否则不利于分辨哪些站已经解压完毕.
          --rm,--remove-after-deploy      部署完成后删除该站点的站点包和 SQL 压缩包(默认false,按需归档);
                                            磁盘空间紧张或迁移场景建议启用,部署成功后释放空间(仍在原处归档的包不会自动删除).

        并发与执行:
          -j, --jobs NUM             设置并发数 (默认:$JOBS)
          -T,--preview,--dry-run                  干运行模式（仅模拟，不实际执行）
          --yes, --force             自动确认所有交互提示
          --no                       自动拒绝所有交互提示
          -E, --strict-mode          严格模式（启用 set -euo pipefail）

        其他:
          -h, --help                 显示此帮助信息
          -V, --version              显示脚本版本
          -v, --verbose             显示详细日志

示例:
    # 批量部署（自动扫描）
    $0 --user-dir zlj --deploy-mode auto # -v # 使用-v 查看脚本运行详情,适用于故障排查和功能维护测试.

    # 单站部署（指定压缩包,使用-P指定包路径,使用相对路径时,会猜测一些行为,支持路径格式:人员名/deployed/域名(站点名)压缩包的解析
    $0 -P /srv/uploads/uploader/files/Bsite/deployed/domain.com.sql.zst # 其他参数,例如用指定的备份包复制一个具有新域名的站点,追加 -N new-domain.com  

    # 使用标准路径选项-S指定参数,要求路径符合"人员名/域名(站点名)压缩包",否则无法解析出站点所属人员
    $0  -P /srv/uploads/uploader/files/zlj/domain1.com.zst

    # 单站部署（指定域名自动搜索,需要指定人员名,然后指定域名(站点名),而不需要指定包名或包的路径,也不需要指定压缩包格式后缀）
    $0 -M single -u xcx -n domain1.com --dry-run


    # 单站重新部署(已经解压且被归档到deployed目录中,但发现需要更新域名的情况)
    # 指定要部署的站点域名及其所属人员,同时用新域名替代旧域名（根据旧域名自动搜索包路径)
    bash $0 -n domain.com -N new_domain.com --ssp '' # 搜索包路径时不排除deployed目录
    # 注意: 建议更改完域名并部署完成后,将新的包导出,同时删除旧域名包 # bash /www/sh/backup_sites/get_site_pkgs.sh --site new_domain.com 

    # 仅处理数据库或仅处理网站根目录
    bash $0 -M single -n domain1.com --site-db-skip    # 仅解压网站
    bash $0 -M single -n domain1.com --site-root-skip  # 仅导入数据库

    # 服务器迁移相关:

    ## 解压后保留压缩包
    bash $0 --user-dir xcx --ssp ''  --dry-run

    ## 针对单个站做导入(从备份服务器拉取后,针对性或者抽样测试部署) (这里假设我从备份服务器拉取z9这个服务器的所有站点,做整个服务器的迁移.)
    bash $0 --pack-root /srv/uploads/uploader/recovery/z9  --ssp '' -n <domain.com> 

    ## 解压完即删除压缩包文件,节省空间 (按人员逐个迁移:例如,针对人员username的所有包做部署,包路径示例:/srv/uploads/uploader/recovery/username/deployed/domain.com.zst)
    bash $0 --pack-root /srv/uploads/uploader/recovery --user-dir <username> --ssp '' --remove-after-deploy 

    # 磁盘使用率达到 85% 即拒绝部署(默认阈值为 90%,也可通过环境变量 DISK_USAGE_LIMIT 设置)
    bash $0 --user-dir zlj --disk-usage-limit 85

    # 可选的,覆盖配置文件中数据库配置.
    # 版本默认启用部署完成标记(--enable-tag 保留兼容);已完成站点重跑自动跳过,如需忽略标记可加 --disable-tag.
    # 注意,正式部署传输过来的所有网站(或按人员逐个处理时)建议启用即时删除,降低存储压力. --remove-after-deploy (但是若还未传输全部包完成,仅测试部署时不建议使用此选项)
    bash $0 --pack-root /srv/uploads/uploader/recovery/z9  --ssp ''  --enable-tag # --db-user <db_user> --db-pass <new_db_password>  # --remove-after-deploy 

版本：$VERSION

EOF
    exit 0
}

######################################
# Description:
#   命令行参数解析
# Globals:
#   None
# Arguments:
#   $1 - 脚本的所有参数("$@")
#
# Outputs:
# Returns:
#   0 on success, non-zero on error
# Example:
#   parse_args "$@"
######################################
parse_args() {

    while [[ "$#" -gt 0 ]]; do
        case $1 in
            -p | --pack-root)
                PACK_ROOT="$2"
                shift
                ;;
            --db-user)
                if [[ $# -lt 2 || -z "$2" ]]; then
                    echo "错误: 选项 $1 需要一个非空参数值" >&2
                    exit 1
                fi
                DB_USER="$2"
                shift
                ;;
            --db-pass | --db-password)
                if [[ $# -lt 2 ]]; then
                    echo "错误: 选项 $1 需要一个参数值" >&2
                    exit 1
                fi
                DB_PASSWORD="$2"
                shift
                ;;
            --db-host)
                if [[ $# -lt 2 || -z "$2" ]]; then
                    echo "错误: 选项 $1 需要一个非空参数值" >&2
                    exit 1
                fi
                DB_HOST="$2"
                shift
                ;;
            --db-port)
                if [[ $# -lt 2 || -z "$2" ]]; then
                    echo "错误: 选项 $1 需要一个非空参数值" >&2
                    exit 1
                fi
                DB_PORT="$2"
                shift
                ;;
            # --no-check-mysql)
            #     NO_CHECK_MYSQL="true"
            #     shift
            #     ;;
            -u | -U | --user-dir)
                # 指定用户目录,则将工作范围缩小到该目录下
                # USER_DIR="$2"
                # shift
                # ;;

                # 添加用户目录,可以使用多个此选项以添加多个用户目录
                USER_DIRS+=("$2")

                [[ ${#USER_DIRS} -gt 0 ]] && USER_DIR="${USER_DIRS[0]}"
                shift
                ;;
            --deployed-dir)
                DEPLOYED_DIR="$2"
                shift
                ;;
            -j | --jobs)
                JOBS="$2"
                shift
                ;;
            -m | --plugin-install-mode)
                PLUGIN_INSTALL_MODE="$2"
                shift
                ;;
            -r | --project-home)
                PROJECT_HOME="$2"
                shift
                ;;
            -M | --deploy-mode)
                DEPLOY_MODE="$2"
                shift
                ;;
            -S | --site-dir-pack-standard)
                SITE_DIR_PACK_STD="$2"
                shift
                ;;
            -P | --site-dir-pack)
                SITE_DIR_PACK="$2"
                shift
                ;;
            -n | --domain-name)
                # 自动启用单站点模式
                DOMAIN_NAME="$2"
                DEPLOY_MODE="single"
                shift
                ;;
            -N | --update-domain-name)
                # 当某个已上传包网站的域名需要更改时,使用此参数
                # 配合单包部署选项来使用.
                UPDATE_DOMAIN_NAME="$2"
                echo "[INFO] 域名更改模式已启用(使用此选项时自动启用-M single)"
                DEPLOY_MODE="single"
                shift
                ;;
            -W | --site-root-name)
                # 站点根目录是否要包一层目录名(通常是wordpress)
                SITE_ROOT_NAME="$2"
                shift
                ;;
            --append-marker)
                APPEND_MARKER="$2"
                shift
                ;;
            --uploader)
                UPLOADER="$2"
                shift
                ;;
            --tag-dir)
                if [[ $# -lt 2 || -z "$2" ]]; then
                    echo "错误: 选项 $1 需要一个非空参数值" >&2
                    exit 1
                fi
                STATUS_TAG_DIR="$2"
                shift
                ;;
            --enable-tag)
                ENABLE_TAG=true
                ;;
            --disable-tag | --no-tag)
                ENABLE_TAG=false
                ;;
            --disk-usage-limit)
                if [[ $# -lt 2 || -z "$2" ]]; then
                    echo "错误: 选项 $1 需要一个非空参数值" >&2
                    exit 1
                fi
                DISK_USAGE_LIMIT="$2"
                shift
                ;;
            --fast)
                FAST="true"
                ;;
            -T | --preview | --dry-run)
                DRY_RUN=true
                ;;
            # --force)
            #     FORCE=true
            #     ;;
            --yes | --force)
                ASSUME_ANSWER="y"
                shift
                ;;
            --no)
                ASSUME_ANSWER="n"
                shift
                ;;
            --ssp | --skip-scan-pattern)
                # 扫描站点包时跳过某些目录(例如指定deployed)
                SKIP_SCAN_PATTERN="$2"
                shift
                ;;
            --pack-format)
                # 自动扫描站点包时,要求文件后缀匹配指定格式,默认为空,不要求特定的压缩格式
                PACK_FORMAT="$2"
                shift
                ;;
            -K | --keep-pack | --no-move-pack)
                # 部署解压网站包后不做移动归档操作
                KEEP_PACK=true
                ;;
            --rm | --remove-after-deploy)
                REMOVE_AFTER_DEPLOY=true
                ;;
            -R | --site-root-only)
                # 仅处理网站根目录(而不处理数据库)
                SITE_ROOT_SKIP="true"
                ;;
            -D | --site-db-only)
                # 仅处理数据库的部署(而不处理站点根目录)
                SITE_DB_SKIP="true"
                ;;
            -E | --strict-mode)
                # 严格模式,使用set -euo pipefail
                STRICT_MODE="true"
                ;;
            -v | --verbose)
                # 输出详细日志
                VERBOSE="true"
                ;;
            -h | --help) show_help ;;
            *)
                echo "未知参数: $1"
                exit 1
                ;;
        esac
        shift
    done
}
# === 函数：校验数据库连接参数 ===
validate_db_config() {
    if [[ -z "$DB_USER" ]]; then
        echo "错误: 数据库用户名不能为空 (--db-user 或环境变量 DB_USER)" >&2
        exit 1
    fi
    if [[ -z "$DB_HOST" ]]; then
        echo "错误: 数据库主机不能为空 (--db-host 或环境变量 DB_HOST)" >&2
        exit 1
    fi
    if [[ -z "$DB_PORT" ]]; then
        echo "错误: 数据库端口不能为空 (--db-port 或环境变量 DB_PORT)" >&2
        exit 1
    fi
    if ! [[ $DB_PORT =~ ^[1-9][0-9]{0,4}$ ]] || ((10#$DB_PORT > 65535)); then
        echo "错误: 数据库端口必须是 1-65535 的整数: $DB_PORT" >&2
        exit 1
    fi
    if [[ "$DB_HOST" == *$'\n'* || "$DB_USER" == *$'\n'* || "$DB_PASSWORD" == *$'\n'* ]]; then
        echo "错误: 数据库主机、用户名或密码不能包含换行符" >&2
        exit 1
    fi
}
export -f validate_db_config

# === 函数：校验磁盘使用率阈值参数 ===
validate_disk_usage_limit() {
    if ! [[ "$DISK_USAGE_LIMIT" =~ ^[1-9][0-9]{0,2}$ ]] || ((10#$DISK_USAGE_LIMIT > 100)); then
        echo "错误: 磁盘使用率阈值必须是 1-100 的整数百分比: $DISK_USAGE_LIMIT (--disk-usage-limit 或环境变量 DISK_USAGE_LIMIT)" >&2
        exit 1
    fi
}
export -f validate_disk_usage_limit

parse_args "$@"
validate_disk_usage_limit
validate_db_config
# 严格模式(也可以用于调试(DEBUG)和故障排查,改进代码质量)
[[ $STRICT_MODE == "true" ]] && set -euo pipefail

# 移除PACK_ROOT末尾可能多出来的斜杠
PACK_ROOT="${PACK_ROOT%/}"
verbose && echo "加载shell工具函数库...[$SHELL_UTILS]"
# 定义日志文件路径
# LOG_FILE="/srv/uploads/uploader/files/deploy_wp_$($USER_DIR)_$(date +%Y%m%d_%H%M%S).log"
# LOG_DIR=$(dirname "$LOG_FILE") #获取日志文件字符串的目录,然后创建这个目录(如果不存在的话)
# mkdir -p "$LOG_DIR"
# 重定向标准输出和标准错误到日志文件
# exec > >(tee -a "$LOG_FILE") 2>&1

# 定义日志函数
log() {
    local message="$*"
    local dt
    dt="$(date '+%Y-%m-%d--%H:%M:%S')"
    message="[$dt] $message"
    echo "$message"
}
export -f log

# === 函数：输出磁盘空间不足时的清理建议(按优先级) ===
log_disk_space_tip() {
    log "清理建议[高优先级]: 无需追溯原包时启用 --remove-after-deploy(--rm)，每站成功部署后立即删除该站压缩包释放空间。"
    log "清理建议[高优先级]: 清理 deployed/ 归档旧包和解压残留临时文件，或将 --pack-root、--project-home 迁到容量更大的磁盘。"
    log "清理建议[中优先级]: 清理过期日志、无用缓存与不再需要的备份归档(确认无需追溯后再删除)；仍不足时扩容磁盘后重试。"
}
export -f log_disk_space_tip

# === 函数：解析磁盘检查路径到最近存在的祖先目录 ===
resolve_disk_check_path() {
    local path="$1"
    local parent
    if [[ -z "$path" ]]; then
        return 1
    fi
    while [[ ! -e "$path" ]]; do
        parent=$(dirname -- "$path") || return 1
        if [[ -z "$parent" || "$parent" == "$path" ]]; then
            return 1
        fi
        path="$parent"
    done
    printf '%s\n' "$path"
}
export -f resolve_disk_check_path

# === 函数：读取路径所在文件系统的使用率与挂载点 ===
# 输出格式: <使用率整数百分比>\t<挂载点>
get_disk_usage_info() {
    local path="$1"
    local df_output
    if ! df_output=$(df -Pk -- "$path" 2>/dev/null); then
        return 1
    fi
    printf '%s\n' "$df_output" | awk '
        NR == 2 {
            pct = $5
            sub(/%$/, "", pct)
            mount = $6
            for (i = 7; i <= NF; i++) {
                mount = mount " " $i
            }
            if (pct !~ /^[0-9]+$/ || mount == "") {
                exit 1
            }
            printf "%s\t%s\n", pct, mount
            found = 1
            exit 0
        }
        END {
            if (!found) {
                exit 1
            }
        }
    '
}
export -f get_disk_usage_info

# === 函数：检查部署相关路径所在文件系统使用率是否达到阈值 ===
# 检查 PACK_ROOT、PROJECT_HOME 与临时目录(默认 /tmp)所在文件系统，按挂载点去重；
# 任一文件系统使用率达到或超过 DISK_USAGE_LIMIT 时返回 1。
check_disk_space() {
    local stage="${1:-磁盘空间检查}"
    local limit="${DISK_USAGE_LIMIT:-90}"
    local tmp_dir="${TMPDIR:-/tmp}"
    local -a paths=("$PACK_ROOT" "$PROJECT_HOME" "$tmp_dir")
    local -A seen_mounts=()
    local path resolved usage_mount usage mount result=0 checked=0
    local max_usage=-1 max_mount="" max_path=""

    for path in "${paths[@]}"; do
        if ! resolved=$(resolve_disk_check_path "$path"); then
            log "Error❌ 磁盘空间检查[$stage]失败: 无法解析路径[$path]到已存在的目录"
            result=1
            continue
        fi
        if ! usage_mount=$(get_disk_usage_info "$resolved"); then
            log "Error❌ 磁盘空间检查[$stage]失败: 无法读取路径[$path](解析为[$resolved])所在文件系统的使用率"
            result=1
            continue
        fi
        IFS=$'\t' read -r usage mount <<<"$usage_mount"
        if [[ -n "${seen_mounts[$mount]:-}" ]]; then
            continue
        fi
        seen_mounts[$mount]=1
        checked=$((checked + 1))
        usage=$((10#$usage))
        if ((usage > max_usage)); then
            max_usage=$usage
            max_mount=$mount
            max_path=$path
        fi
        if ((usage >= limit)); then
            log "Error❌ 磁盘空间检查[$stage]未通过: 路径[$path] -> 文件系统[$mount] 使用率 ${usage}% 已达到或超过阈值 ${limit}%"
            result=1
        elif [[ "${VERBOSE:-}" == "true" ]]; then
            log "ℹ️ 磁盘空间检查[$stage]: 路径[$path] -> 文件系统[$mount] 使用率 ${usage}% (< ${limit}%)"
        fi
    done

    if ((result != 0)); then
        log_disk_space_tip
        return 1
    fi
    if ((checked == 0)); then
        log "Error❌ 磁盘空间检查[$stage]失败: 没有任何可检查的文件系统"
        log_disk_space_tip
        return 1
    fi
    log "ℹ️ 磁盘空间检查[$stage]通过: 已检查 ${checked} 个文件系统，最高使用率 ${max_usage}% (路径[$max_path]，文件系统[$max_mount]，阈值 ${limit}%)"
    return 0
}
export -f check_disk_space

# === 函数：计算站点完成标记文件路径 ===
site_tag_file_path() {
    local final_domain="$1"
    printf '%s/%s\n' "${STATUS_TAG_DIR%/}" "$final_domain"
}
export -f site_tag_file_path

# === 函数：判断站点是否已有完成标记 ===
is_site_completed() {
    local final_domain="$1"
    local tag_file
    tag_file=$(site_tag_file_path "$final_domain")
    [[ -f "$tag_file" ]]
}
export -f is_site_completed

# === 函数：原子写入站点完成标记 ===
# 先完整写入同目录临时文件再原子替换；配合删包流程时必须在删除压缩包前成功返回。
mark_site_completed() {
    local source_domain="$1"
    local final_domain="$2"
    local user_name="$3"
    local db_name="$4"
    local tag_file tag_dir tmp_file
    if [[ -z "$STATUS_TAG_DIR" || -z "$final_domain" ]]; then
        log "Error❌ 写入部署完成标记失败: 状态目录或域名无效 STATUS_TAG_DIR=[$STATUS_TAG_DIR] final_domain=[$final_domain]"
        return 1
    fi
    tag_file=$(site_tag_file_path "$final_domain")
    tag_dir=$(dirname -- "$tag_file")
    if ! mkdir -p -- "$tag_dir"; then
        log "Error❌ 创建部署状态目录失败: $tag_dir"
        return 1
    fi
    tmp_file=$(mktemp "${tag_file}.tmp.XXXXXX") || {
        log "Error❌ 创建部署完成标记临时文件失败: $tag_file"
        return 1
    }
    if ! printf 'source_domain=%s\nfinal_domain=%s\nuser_name=%s\ndb_name=%s\ncompleted_at=%s\n' \
        "$source_domain" "$final_domain" "$user_name" "$db_name" "$(date '+%Y-%m-%d %H:%M:%S')" >"$tmp_file"; then
        log "Error❌ 写入部署完成标记临时文件失败: $tmp_file"
        rm -f -- "$tmp_file"
        return 1
    fi
    chmod 644 "$tmp_file" 2>/dev/null || true
    if ! mv -f -- "$tmp_file" "$tag_file"; then
        log "Error❌ 替换部署完成标记失败: $tag_file"
        rm -f -- "$tmp_file"
        return 1
    fi
    log "🏁 已写入部署完成标记: $tag_file"
    return 0
}
export -f mark_site_completed

# === 函数：中断信号处理(停止派发并等待在途站点完成) ===
handle_interrupt() {
    local sig="$1"
    if [[ "$INTERRUPTED" == "true" ]]; then
        log "⚠️ 已处于中断收尾流程(再次收到信号 $sig)，继续等待在途站点完成。"
        return 0
    fi
    INTERRUPTED=true
    INTERRUPT_SIGNAL="$sig"
    log "⚠️ 收到中断信号($sig)：停止派发新站点，等待在途站点完成当前部署后再退出。"
}
export -f handle_interrupt

# === 函数：等待指定子任务完成(被中断信号打断时继续等待子进程退出) ===
wait_for_job() {
    local pid="$1"
    local rc=0
    while true; do
        if wait "$pid"; then
            rc=0
        else
            rc=$?
        fi
        if kill -0 "$pid" 2>/dev/null; then
            continue
        fi
        return "$rc"
    done
}
export -f wait_for_job

export -f confirm
# === 函数：检查必要的命令是否存在 ===
check_commands() {
    local commands=("mysql" "zstd" "tar") # "unzip" "7z" "lz4" #可选依赖
    local missing_commands=()

    for cmd in "${commands[@]}"; do
        if ! command -v "$cmd" &> /dev/null; then
            missing_commands+=("$cmd")
        fi
    done

    if [ ${#missing_commands[@]} -gt 0 ]; then
        log "Error❌ 错误: 以下命令未找到: ${missing_commands[*]}"
        log "请安装缺少的命令后再运行此脚本。"
        exit 1
    fi
}
export -f check_commands
# === 函数：生成 wp-config.php 的 HTTPS 托管配置块 ===
build_wp_config_https_block() {
    printf '%s\n' \
        "$WP_CONFIG_HTTPS_START_MARKER" \
        '/* 由 deploy_wp_full.sh 整段重写：强制后台使用 HTTPS，并根据反代头识别原始协议，请勿手改本段 */' \
        "define( 'FORCE_SSL_ADMIN', true );" \
        "if ( isset( \$_SERVER['HTTP_X_FORWARDED_PROTO'] )" \
        "    && 'https' === strtolower( (string) \$_SERVER['HTTP_X_FORWARDED_PROTO'] ) ) {" \
        "    \$_SERVER['HTTPS'] = 'on';" \
        '}' \
        "$WP_CONFIG_HTTPS_END_MARKER"
}
export -f build_wp_config_https_block

# === 函数：规范化 wp-config.php 的 HTTPS 配置(语义幂等) ===
# 先移除历史单行写法、独立 define、旧 if 判断块与既有托管块，再按锚点写入唯一一份托管块。
# 写入前做 php -l 校验（命令存在时）并通过同目录临时文件原子替换。
normalize_wp_config_https_block() {
    local wp_config_path="$1"
    local managed_block tmp_file lint_output anchor_mode awk_program

    if [ ! -f "$wp_config_path" ]; then
        log "Error❌ 错误：找不到 wp-config.php 文件：$wp_config_path"
        return 1
    fi

    if ! managed_block=$(build_wp_config_https_block); then
        log "Error❌ 生成 wp-config.php HTTPS 托管配置块失败"
        return 1
    fi

    if grep -Fq -- "$APPEND_MARKER" "$wp_config_path"; then
        anchor_mode="after_marker"
    elif grep -Eq -- "$WP_SETTINGS_ANCHOR_REGEX" "$wp_config_path"; then
        anchor_mode="before_wp_settings"
    else
        log "⚠️ 未找到 'stop editing' 注释行或 wp-settings.php 加载语句，无法写入 HTTPS 配置。请手动检查 wp-config.php: $wp_config_path"
        return 1
    fi

    tmp_file=$(mktemp "${wp_config_path}.tmp.XXXXXX") || {
        log "Error❌ 创建 wp-config.php 临时文件失败: $wp_config_path"
        return 1
    }

    awk_program=$(cat <<'AWK'
function ltrim(s) { sub(/^[ \t]+/, "", s); return s }
function rtrim(s) { sub(/[ \t]+$/, "", s); return s }
function trim(s) { return rtrim(ltrim(s)) }
function fail(message) {
    if (error == "") error = message
    exit 1
}
BEGIN {
    start_marker = ENVIRON["WP_CONFIG_HTTPS_START_MARKER"]
    end_marker = ENVIRON["WP_CONFIG_HTTPS_END_MARKER"]
    append_marker = ENVIRON["APPEND_MARKER"]
    settings_regex = ENVIRON["WP_SETTINGS_ANCHOR_REGEX"]
    managed_block = ENVIRON["HTTPS_MANAGED_BLOCK"]
    anchor_mode = ENVIRON["ANCHOR_MODE"]

    sq = "\047"
    dq = "\""
    qchars = "[" sq dq "]"
    https_assign_re = "^\\$_SERVER\\[" qchars "HTTPS" qchars "\\][[:space:]]*=[[:space:]]*" qchars "(on|1)" qchars "[[:space:]]*;?[[:space:]]*$"
    force_admin_re = "^define[[:space:]]*\\([[:space:]]*" qchars "FORCE_SSL_ADMIN" qchars "[[:space:]]*,[^)]*\\)[[:space:]]*;?[[:space:]]*$"
    force_login_re = "^define[[:space:]]*\\([[:space:]]*" qchars "FORCE_SSL_LOGIN" qchars "[[:space:]]*,[^)]*\\)[[:space:]]*;?[[:space:]]*$"
    legacy_if_re = "^if[[:space:]]*\\([[:space:]]*\\$_SERVER\\[" qchars "HTTP_X_FORWARDED_PROTO" qchars "\\][[:space:]]*===?[[:space:]]*" qchars "https" qchars "[[:space:]]*\\)[[:space:]]*\\{[[:space:]]*$"
    combined_re = "^\\$_SERVER\\[" qchars "HTTPS" qchars "\\][[:space:]]*=[[:space:]]*" qchars "on" qchars ";[[:space:]]*define[[:space:]]*\\([[:space:]]*" qchars "FORCE_SSL_LOGIN" qchars ",[^)]*\\);[[:space:]]*define[[:space:]]*\\([[:space:]]*" qchars "FORCE_SSL_ADMIN" qchars ",[^)]*\\);[[:space:]]*$"
    in_managed = 0
    inserted = 0
}
{
    raw = $0
    clean = raw
    sub(/\r$/, "", clean)
    line = trim(clean)

    if (in_managed) {
        if (line == end_marker) in_managed = 0
        next
    }
    if (line == start_marker) {
        in_managed = 1
        next
    }

    active_line = (line != "" && line !~ /^\/\// && line !~ /^#/ && line !~ /^\*/ && line !~ /^\/\*/)
    if (active_line) {
        # 旧版 if 反代判断块(条件 + HTTPS 赋值 + 闭合花括号)整体移除，结构不符合时保持原样
        if (line ~ legacy_if_re) {
            if ((getline next_line) > 0) {
                next_clean = next_line
                sub(/\r$/, "", next_clean)
                if (trim(next_clean) ~ https_assign_re) {
                    if ((getline close_line) > 0) {
                        close_clean = close_line
                        sub(/\r$/, "", close_clean)
                        close_trim = trim(close_clean)
                        if (close_trim == "}" || close_trim == "};") {
                            next
                        }
                        print raw
                        print next_line
                        print close_line
                        next
                    }
                    fail("旧版 HTTPS 判断块在文件末尾不完整: " FILENAME)
                }
                print raw
                print next_line
                next
            }
            fail("旧版 HTTPS 判断块不完整: " FILENAME)
        }
        if (line ~ combined_re || line ~ force_admin_re || line ~ force_login_re || line ~ https_assign_re) {
            next
        }
    }

    if (anchor_mode == "after_marker" && index(clean, append_marker) > 0) {
        print raw
        printf "%s\n", managed_block
        inserted = 1
        next
    }
    if (anchor_mode == "before_wp_settings" && clean ~ settings_regex) {
        printf "%s\n", managed_block
        inserted = 1
        print raw
        next
    }
    print raw
}
END {
    if (error != "") {
        print error > "/dev/stderr"
        exit 1
    }
    if (in_managed) {
        print "wp-config.php 中 deploy-managed HTTPS 配置块缺少结束标记: " FILENAME > "/dev/stderr"
        exit 1
    }
    if (!inserted) {
        print "wp-config.php 中未找到 HTTPS 配置插入锚点: " FILENAME > "/dev/stderr"
        exit 1
    }
}
AWK
)

    if ! HTTPS_MANAGED_BLOCK="$managed_block" \
        ANCHOR_MODE="$anchor_mode" \
        WP_CONFIG_HTTPS_START_MARKER="$WP_CONFIG_HTTPS_START_MARKER" \
        WP_CONFIG_HTTPS_END_MARKER="$WP_CONFIG_HTTPS_END_MARKER" \
        APPEND_MARKER="$APPEND_MARKER" \
        WP_SETTINGS_ANCHOR_REGEX="$WP_SETTINGS_ANCHOR_REGEX" \
        awk "$awk_program" "$wp_config_path" > "$tmp_file"; then
        log "Error❌ 规范化 wp-config.php HTTPS 配置失败: $wp_config_path"
        rm -f -- "$tmp_file"
        return 1
    fi

    if cmp -s -- "$wp_config_path" "$tmp_file"; then
        rm -f -- "$tmp_file"
        log "ℹ️ wp-config.php HTTPS 托管配置块已是最新，跳过写入。"
        return 0
    fi

    if command -v php >/dev/null 2>&1; then
        if ! lint_output=$(php -l "$tmp_file" 2>&1); then
            log "Error❌ wp-config.php 语法检查失败，未写入: $wp_config_path"
            log "$lint_output"
            rm -f -- "$tmp_file"
            return 1
        fi
    fi

    chmod --reference="$wp_config_path" "$tmp_file" 2>/dev/null || chmod 644 "$tmp_file"
    chown --reference="$wp_config_path" "$tmp_file" 2>/dev/null || true
    if ! mv -f -- "$tmp_file" "$wp_config_path"; then
        log "Error❌ 替换 wp-config.php 失败: $wp_config_path"
        rm -f -- "$tmp_file"
        return 1
    fi
    log "✅ wp-config.php HTTPS 托管配置块已写入。"
    return 0
}
export -f normalize_wp_config_https_block

# === 函数：转义 PHP 单引号字符串内容 ===
php_escape_single_quoted() {
    local value="$1"
    value="${value//\\/\\\\}"
    value="${value//\'/\\\'}"
    printf '%s' "$value"
}
export -f php_escape_single_quoted

# === 函数：执行 mysql 客户端命令 ===
# DB_PASSWORD 非空时通过 MYSQL_PWD 传入；为空时不设置该变量，沿用 ~/.my.cnf、
# mysql_config_editor 或已有 MYSQL_PWD 等客户端默认凭证配置。
mysql_cmd() {
    if [[ -n "${DB_PASSWORD:-}" ]]; then
        MYSQL_PWD="$DB_PASSWORD" mysql -h "$DB_HOST" -u "$DB_USER" -P "$DB_PORT" "$@"
    else
        mysql -h "$DB_HOST" -u "$DB_USER" -P "$DB_PORT" "$@"
    fi
}
export -f mysql_cmd

# === 函数：修改wp-config.php ===
update_wp_config() {
    local wp_config_path="$1"
    local db_port effective_db_host
    local escaped_db_host escaped_db_name escaped_db_user escaped_db_password
    local tmp_file awk_program

    if [ ! -f "$wp_config_path" ]; then
        log "Error❌ 错误：找不到 wp-config.php 文件：$wp_config_path"
        return 1
    fi

    log "正在修改 $wp_config_path ..."
    if [[ -z "${DB_PASSWORD:-}" ]]; then
        log "ℹ️ 未提供数据库密码，保留 wp-config.php 中原有 DB_PASSWORD 值（如需覆盖请使用 --db-pass 或环境变量 DB_PASSWORD）"
    fi

    # WordPress 通过 DB_HOST 的 host:port 形式使用非默认端口
    db_port="${DB_PORT:-3306}"
    effective_db_host="$DB_HOST"
    if [[ "$db_port" != "3306" && "$DB_HOST" != *:* && "$DB_HOST" != /* ]]; then
        effective_db_host="${DB_HOST}:${db_port}"
    fi

    escaped_db_host=$(php_escape_single_quoted "$effective_db_host")
    escaped_db_name=$(php_escape_single_quoted "$db_name")
    escaped_db_user=$(php_escape_single_quoted "$DB_USER")
    escaped_db_password=$(php_escape_single_quoted "${DB_PASSWORD:-}")

    tmp_file=$(mktemp "${wp_config_path}.tmp.XXXXXX") || {
        log "Error❌ 创建 wp-config.php 临时文件失败: $wp_config_path"
        return 1
    }
    awk_program=$(cat <<'AWK'
BEGIN {
    host = ENVIRON["WP_DB_HOST"]
    name = ENVIRON["WP_DB_NAME"]
    user = ENVIRON["WP_DB_USER"]
    password = ENVIRON["WP_DB_PASSWORD"]
}
{
    line = $0
    sub(/\r$/, "", line)
    if (line ~ /^[ \t]*define[ \t]*\([ \t]*['"]DB_HOST['"][ \t]*,/) {
        print "define( 'DB_HOST', '" host "' );"
        next
    }
    if (line ~ /^[ \t]*define[ \t]*\([ \t]*['"]DB_NAME['"][ \t]*,/) {
        print "define( 'DB_NAME', '" name "' );"
        next
    }
    if (line ~ /^[ \t]*define[ \t]*\([ \t]*['"]DB_USER['"][ \t]*,/) {
        print "define( 'DB_USER', '" user "' );"
        next
    }
    if (line ~ /^[ \t]*define[ \t]*\([ \t]*['"]DB_PASSWORD['"][ \t]*,/) {
        if (password != "") {
            print "define( 'DB_PASSWORD', '" password "' );"
        } else {
            print line
        }
        next
    }
    print line
}
AWK
)
    # 数据库密码等值通过环境变量传给 awk，避免出现在命令行参数/进程列表中
    if ! WP_DB_HOST="$escaped_db_host" \
        WP_DB_NAME="$escaped_db_name" \
        WP_DB_USER="$escaped_db_user" \
        WP_DB_PASSWORD="$escaped_db_password" \
        awk "$awk_program" "$wp_config_path" >"$tmp_file"; then
        log "Error❌ 更新 wp-config.php 数据库配置失败: $wp_config_path"
        rm -f -- "$tmp_file"
        return 1
    fi
    chmod --reference="$wp_config_path" "$tmp_file" 2>/dev/null || chmod 644 "$tmp_file"
    chown --reference="$wp_config_path" "$tmp_file" 2>/dev/null || true
    if ! mv -f -- "$tmp_file" "$wp_config_path"; then
        log "Error❌ 替换 wp-config.php 失败: $wp_config_path"
        rm -f -- "$tmp_file"
        return 1
    fi

    # 规范化 HTTPS 托管配置块(替代旧版按精确行去重后追加插入的方式)
    normalize_wp_config_https_block "$wp_config_path"
}
export -f update_wp_config

# === 函数：检查 wp-config.php 站点地址常量与数据库/最终域名一致性 ===
# 输出不一致项并返回状态：0 表示一致或未配置常量，1 表示存在不一致/无法静态解析。
wp_site_url_consistency_issues() {
    local wp_config_path="$1"
    local expected_url="${2%/}"
    local db_home="$3"
    local db_siteurl="$4"
    local issues=0
    local key value line constants_output found_constant=0

    if [ ! -f "$wp_config_path" ]; then
        log "Warning⚠️ 未找到 wp-config.php，跳过站点地址一致性检查: $wp_config_path"
        return 0
    fi

    # 数据库站点地址必须与最终地址一致（部署脚本已执行 UPDATE，这里校验结果）
    if [ "${db_home%/}" != "$expected_url" ]; then
        log "Error❌ 数据库 wp_options.home=[$db_home] 与最终站点地址[$expected_url] 不一致"
        issues=1
    fi
    if [ "${db_siteurl%/}" != "$expected_url" ]; then
        log "Error❌ 数据库 wp_options.siteurl=[$db_siteurl] 与最终站点地址[$expected_url] 不一致"
        issues=1
    fi

    # 仅解析活跃的单行静态 define；未配置常量时直接以数据库为准，不要求补写常量。
    if ! constants_output=$(awk '
        BEGIN {
            sq = "\047"
            dq = "\""
            qchars = "[" sq dq "]"
        }
        function trim(s) { sub(/^[ \t]+/, "", s); sub(/[ \t]+$/, "", s); return s }
        {
            line = $0
            sub(/\r$/, "", line)
            line = trim(line)
            if (line == "" || line ~ /^\/\// || line ~ /^#/ || line ~ /^\*/ || line ~ /^\/\*/) next
            if (line !~ /WP_HOME/ && line !~ /WP_SITEURL/) next
            key = (line ~ /WP_HOME/) ? "WP_HOME" : "WP_SITEURL"
            define_re = "^define[[:space:]]*\\([[:space:]]*" qchars key qchars "[[:space:]]*,[[:space:]]*.*\\)[[:space:]]*;?[[:space:]]*(//.*)?$"
            if (line !~ define_re) {
                if (line ~ /^define[[:space:]]*\(/ || line ~ ("^" qchars key qchars "[[:space:]]*,")) {
                    printf "%s\t__UNPARSED__\t%s\n", key, line
                }
                next
            }
            rest = line
            sub("^define[[:space:]]*\\([[:space:]]*" qchars key qchars "[[:space:]]*,[[:space:]]*", "", rest)
            sub("\\)[[:space:]]*;?[[:space:]]*(//.*)?$", "", rest)
            rest = trim(rest)
            q = substr(rest, 1, 1)
            if (length(rest) >= 2 && (q == sq || q == dq) && substr(rest, length(rest), 1) == q) {
                inner = substr(rest, 2, length(rest) - 2)
                if (index(inner, q) == 0) {
                    printf "%s\t%s\n", key, inner
                    next
                }
            }
            printf "%s\t__UNPARSED__\t%s\n", key, line
        }
    ' "$wp_config_path"); then
        log "Error❌ 解析 wp-config.php 站点地址常量失败: $wp_config_path"
        return 1
    fi

    while IFS=$'\t' read -r key value line; do
        [ -z "$key" ] && continue
        found_constant=1
        if [ "$value" = "__UNPARSED__" ]; then
            log "Error❌ wp-config.php 的 $key 不是可静态核对的字符串常量，无法确认与最终站点地址[$expected_url] 一致: $line"
            issues=1
            continue
        fi
        if [ "${value%/}" != "$expected_url" ]; then
            log "Error❌ wp-config.php 的 $key=[$value] 与最终站点地址[$expected_url] 不一致（该常量会覆盖数据库对应选项）"
            issues=1
        fi
    done <<< "$constants_output"

    if [ "$issues" -eq 0 ]; then
        if [ "$found_constant" -eq 1 ]; then
            log "✅ wp-config.php 自定义站点地址常量与数据库 home/siteurl 均指向最终站点地址: $expected_url"
        else
            log "ℹ️ wp-config.php 未定义活跃 WP_HOME/WP_SITEURL，使用数据库 home/siteurl 并指向最终站点地址: $expected_url"
        fi
    fi
    return "$issues"
}
export -f wp_site_url_consistency_issues

# === 函数：查询数据库并审计站点地址一致性 ===
audit_site_url_consistency() {
    local wp_config_path="$1"
    local db_name="$2"
    local final_domain="$3"
    local expected_url db_rows option value db_home="" db_siteurl=""

    if [ ! -f "$wp_config_path" ]; then
        log "Warning⚠️ 未找到 wp-config.php，跳过站点地址一致性检查: $wp_config_path"
        return 0
    fi
    if [ -z "$db_name" ] || [ -z "$final_domain" ]; then
        log "Error❌ 站点地址一致性检查参数无效: db_name=[$db_name] final_domain=[$final_domain]"
        return 1
    fi
    if ! [[ $final_domain =~ ^[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?$ ]]; then
        log "Error❌ 站点地址一致性检查域名无效: [$final_domain]"
        return 1
    fi
    expected_url="https://www.${final_domain}"

    if ! db_rows=$(mysql_cmd -N -B "$db_name" -e "SELECT option_name, option_value FROM wp_options WHERE option_name IN ('home','siteurl');" 2>&1); then
        log "Error❌ 查询数据库[$db_name] 的 home/siteurl 失败: $db_rows"
        return 1
    fi
    while IFS=$'\t' read -r option value; do
        case "$option" in
            home) db_home="$value" ;;
            siteurl) db_siteurl="$value" ;;
        esac
    done <<< "$db_rows"

    wp_site_url_consistency_issues "$wp_config_path" "$expected_url" "$db_home" "$db_siteurl"
}
export -f audit_site_url_consistency

# === 函数：按最终域名更新 robots.txt 的 Sitemap 指令 ===
# 若 robots.txt 不存在，则优先从模板 $SH/robots.txt 初始化（模板仅含 ASCII 英文规则）；
# 若存在，则移除旧 Sitemap 行并按最终域名追加三条 Sitemap，保留其余自定义规则。
update_robots_sitemap() {
    local site_root="$1"
    local domain="$2"
    local robots_file="$site_root/robots.txt"
    local template_file="$SH/robots.txt"
    local site_url="https://www.${domain}"
    local tmp_file

    if [[ -z "$site_root" || -z "$domain" ]]; then
        log "Warning⚠️ 更新 robots.txt 参数无效: site_root=[$site_root], domain=[$domain]"
        return 1
    fi

    if [[ ! -f "$robots_file" ]]; then
        if [[ -f "$template_file" ]]; then
            log "ℹ️ 未找到 robots.txt，使用模板初始化: $template_file"
            if ! cp "$template_file" "$robots_file"; then
                log "Error❌ 复制 robots.txt 模板失败: $template_file -> $robots_file"
                return 1
            fi
        else
            log "Warning⚠️ 未找到 robots.txt 与模板[$template_file]，将只写入 Sitemap 行"
            if ! : >"$robots_file"; then
                log "Error❌ 创建 robots.txt 失败: $robots_file"
                return 1
            fi
        fi
    fi

    tmp_file=$(mktemp "${robots_file}.XXXXXX") || {
        log "Error❌ 创建 robots.txt 临时文件失败: $robots_file"
        return 1
    }
    if ! awk '
        {
            sub(/\r$/, "")
            if (tolower($0) ~ /^[[:space:]]*sitemap[[:space:]]*:/) next
            lines[++n] = $0
        }
        END {
            while (n > 0 && lines[n] ~ /^[[:space:]]*$/) n--
            for (i = 1; i <= n; i++) print lines[i]
        }
    ' "$robots_file" >"$tmp_file"; then
        log "Error❌ 处理 robots.txt 失败: $robots_file"
        rm -f "$tmp_file"
        return 1
    fi

    local prefix=""
    if [[ -s "$tmp_file" ]]; then
        prefix=$'\n'
    fi
    if ! printf '%sSitemap: %s/sitemap_index.xml\nSitemap: %s/sitemap_more.xml\nSitemap: %s/sitemap_new.xml\n' \
        "$prefix" "$site_url" "$site_url" "$site_url" >>"$tmp_file"; then
        log "Error❌ 写入 robots.txt 失败: $robots_file"
        rm -f "$tmp_file"
        return 1
    fi

    if ! mv -f "$tmp_file" "$robots_file"; then
        log "Error❌ 替换 robots.txt 失败: $robots_file"
        rm -f "$tmp_file"
        return 1
    fi
    log "✅ robots.txt Sitemap 已更新: $site_url"
    return 0
}
export -f update_robots_sitemap

# === 函数：校验站点域名 ===
# 允许字母、数字、点、连字符和下划线，避免域名进入 SQL 或路径拼接时引入特殊字符。
is_valid_domain_name() {
    local domain="$1"
    [[ -n "$domain" && "$domain" =~ ^[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?$ ]]
}
export -f is_valid_domain_name

# === 函数：生成 Elementor 迁移修复 SQL ===
# 将旧域名在 Elementor JSON 数据中的普通与转义 URL 统一替换为最终域名，
# 并删除 Elementor 样式/元素缓存元数据；样式文件由前端首次访问时按新域名重建。
build_elementor_migration_sql() {
    local old_domain="$1"
    local new_domain="$2"
    local table_prefix="${3:-wp_}"
    local new_host="www.${new_domain}"
    local new_url="https://${new_host}"
    local plain_placeholder="__ELEMENTOR_MIGRATION_URL__"
    local escaped_placeholder="__ELEMENTOR_MIGRATION_ESCAPED_URL__"
    local expression="meta_value"
    local scheme
    local host
    local variant
    local suffix
    local escaped_old

    if ! is_valid_domain_name "$old_domain" || ! is_valid_domain_name "$new_domain"; then
        log "Error❌ 生成 Elementor 迁移 SQL 失败：域名无效 old=[$old_domain] new=[$new_domain]"
        return 1
    fi
    if [[ ! $table_prefix =~ ^[A-Za-z0-9_]+$ ]]; then
        log "Error❌ 生成 Elementor 迁移 SQL 失败：表前缀无效 [$table_prefix]"
        return 1
    fi

    # 匹配旧域名时必须带上紧邻的 URL 边界字符，防止把新域名前缀里的旧域名片段
    # （例如 old.example.com 迁移到 old.example.com.au）再次替换。
    # 先替换为占位符，最后统一写入目标地址，避免新旧域名存在包含关系时被连续替换。
    for variant in "http://${old_domain}" "https://${old_domain}" "http://www.${old_domain}" "https://www.${old_domain}"; do
        for suffix in "/" "?" "#" '"' ")" "]"; do
            expression="REPLACE(${expression}, '${variant}${suffix}', '${plain_placeholder}${suffix}')"
        done
        expression="REPLACE(${expression}, CONCAT('${variant}', CHAR(92)), CONCAT('${plain_placeholder}', CHAR(92)))"
    done
    for scheme in http https; do
        for host in "$old_domain" "www.${old_domain}"; do
            escaped_old="CONCAT('${scheme}:', CHAR(92), '/', CHAR(92), '/', '${host}')"
            expression="REPLACE(${expression}, CONCAT(${escaped_old}, CHAR(92)), CONCAT('${escaped_placeholder}', CHAR(92)))"
            for suffix in '"' "/" "?" "#"; do
                expression="REPLACE(${expression}, CONCAT(${escaped_old}, '${suffix}'), CONCAT('${escaped_placeholder}', '${suffix}'))"
            done
        done
    done
    expression="REPLACE(${expression}, '${plain_placeholder}', '${new_url}')"
    expression="REPLACE(${expression}, '${escaped_placeholder}', CONCAT('https:', CHAR(92), '/', CHAR(92), '/', '${new_host}'))"

    printf '%s\n' \
        "UPDATE ${table_prefix}postmeta" \
        "SET meta_value = ${expression}" \
        "WHERE meta_key = '_elementor_data'" \
        "  AND meta_value LIKE '%${old_domain}%';" \
        "DELETE FROM ${table_prefix}postmeta" \
        "WHERE meta_key IN ('_elementor_css', '_elementor_element_cache', '_elementor_page_assets');"
}
export -f build_elementor_migration_sql

# === 函数：在导入数据库后修复 Elementor 旧域名并清理缓存元数据 ===
update_elementor_after_import() {
    local db_name="$1"
    local old_domain="$2"
    local new_domain="$3"
    local table_prefix="${4:-wp_}"
    local sql

    if [[ -z "$db_name" ]]; then
        log "Error❌ 更新 Elementor 数据失败：数据库名为空"
        return 1
    fi
    if ! sql="$(build_elementor_migration_sql "$old_domain" "$new_domain" "$table_prefix")"; then
        return 1
    fi
    if ! mysql_cmd "$db_name" <<<"$sql"; then
        log "Error❌ 更新 Elementor 数据失败: 数据库=[$db_name], 旧域名=[$old_domain], 新域名=[$new_domain]"
        return 1
    fi
    log "✅ Elementor 旧域名引用已替换并清理样式/元素缓存: $db_name"
    return 0
}
export -f update_elementor_after_import

# === 函数：清理 Elementor 生成的 CSS 文件 ===
# 删除站点 uploads/elementor/css 下的 CSS 缓存文件；删除元数据后首次访问会重新生成。
cleanup_elementor_generated_css() {
    local site_root="$1"
    local css_dir="$site_root/wp-content/uploads/elementor/css"
    local file
    local removed=0
    local failed=0

    if [[ -z "$site_root" ]]; then
        log "Warning⚠️ 清理 Elementor CSS 参数无效: site_root 为空"
        return 1
    fi
    if [[ ! -d "$css_dir" ]]; then
        log "ℹ️ 未找到 Elementor CSS 目录，跳过缓存清理: $css_dir"
        return 0
    fi
    while IFS= read -r -d '' file; do
        if rm -f -- "$file"; then
            removed=$((removed + 1))
        else
            failed=$((failed + 1))
            log "Warning⚠️ 删除 Elementor CSS 文件失败: $file"
        fi
    done < <(find "$css_dir" -maxdepth 1 -type f -name '*.css' -print0)
    log "✅ 已清理 Elementor 生成 CSS 文件 ${removed} 个: $css_dir"
    if ((failed > 0)); then
        return 1
    fi
    return 0
}
export -f cleanup_elementor_generated_css

######################################
# === 函数：导入 SQL 文件到对应数据库 ===
# Description:
#
# Globals:
#   DB_HOST
#   DB_USER
#   DB_PASSWORD
#   DB_PORT
# Arguments:
#   $1 db_name 将要创建的完整数据库的名字(名结构通常为数据库所属人员名"前缀_网站域名")
#   $2 sql_file 被导入的 SQL 文件路径(文件名字通常和domain相关,但不是必须的)
#
# Outputs:
#   None
# Returns:
#   0 on success, non-zero on error
# Example:
#  import_sql_file "$domain_name" "$user_name" "$sql_file"
######################################
import_sql_file() {
    local db_name="$1"
    local sql_file="$2"

    log "📦 正在处理数据库: $db_name"

    # 导入前现检查是否有对应数据库存在,如果有先移除旧数据库!
    if mysql_cmd -e "DROP DATABASE IF EXISTS \`${db_name}\`;"; then
        log "🗑️ 旧数据库已删除。"
    else
        log "Error❌ 删除旧数据库失败，请检查数据库连接和权限。"
        return 1
    fi
    # 创建数据库(空数据库)
    if ! mysql_cmd <<<"CREATE DATABASE IF NOT EXISTS \`${db_name}\`;"; then
        log "Error❌ 创建数据库失败，请检查数据库连接和权限。"
        return 1
    fi

    # 导入 SQL 文件
    log "🚚 正在导入 SQL 文件: $sql_file 到数据库 $db_name"
    if mysql_cmd "$db_name" < "$sql_file"; then
        # log "✅ 数据库 $db_name 成功导入。"
        return 0
    else
        # log "Error❌ 导入失败，请检查 SQL 文件或数据库权限。"
        return 1
    fi
}
export -f import_sql_file

# === 函数：设置伪静态规则文件(通过复制文件到指定位置) ===
set_rewrte_rules_file() {
    # 将/www/wwwroot/RewriteRules.LF.conf 赋值到被部署网站的对于伪静态文件存路径:"/www/server/panel/vhost/rewrite/${domain}.conf"
    local domain="$1"
    local rewrite_template="/www/sh/nginx_conf/RewriteRules.LF.conf"
    local rewrite_target="/www/server/panel/vhost/rewrite/${domain}.conf"
    # 覆盖式将文件复制到目标位置
    if [ -f "$rewrite_template" ]; then
        # 强制性复制并详情输出，增加 -v 参数提升可读性，并添加错误处理
        log "🔄 正在复制伪静态规则文件到目标位置: $rewrite_target"
        if cp -v "$rewrite_template" "$rewrite_target"; then
            log "✅ 伪静态规则文件已成功复制到: $rewrite_target"
            # log "修改伪静态文件[$rewrite_target]的标志位使其无法被轻易修改或覆盖(比如宝塔添加对应目录下的站点时可以不被覆盖伪静态规则),但是宝塔api创建站点的操作将会执行失败"
            # chattr +i "$rewrite_target"  -V
        else
            log "Error❌ 复制伪静态规则文件失败: 源文件=$rewrite_template, 目标=$rewrite_target"
            return 1
        fi
    else
        log "Error❌ 未找到伪静态规则模板文件: $rewrite_template"
        return 1
    fi

}
export -f set_rewrte_rules_file

# ====检测文件是否为原生tar格式文件====
is_plain_tar_file() {
    local file_path="$1"
    [[ -f "$file_path" ]] && [[ $(file -b --mime-type "$file_path") == "application/x-tar" ]]
}
######################################
# === 函数：解压压缩文件（带完整性检查）===
# Description:
# 将压缩文件解压到指定位置(目录),解压网站根目录和数据库sql文件的zst文件
# 具体的格式转换为:将tar格式压缩成的zst包进行zstd解压和tar抽取
# 注意,如果解压的文件是从原文件直接zstd压缩,而没有预先tar处理再压缩的zst包,则解压可能会现出乎意料的错误.
# 此函数无法直接控制解压结束后得到的文件或目录名,只能控制到其父目录!
# 因此,如果要进一步操作,尤其是精确操作的话,需要你对压缩包的目录结构有了解
# Globals:
#   None
# Arguments:
#   $1 - 压缩包文件路径
#   $2 - 将文件解压到指定目录下
#
# Outputs:
# Returns:
#   0 on success, non-zero on error
# Example:
#
######################################
extract_archive() {
    local archive_file="$1"
    local expanded_under_dir="$2"

    # 参数校验
    if [ ! -f "$archive_file" ]; then
        log "Error❌ 压缩文件不存在: $archive_file"
        return 1
    fi

    if [ -z "$expanded_under_dir" ]; then
        log "Error❌ 目标目录未指定"
        return 1
    fi
    if ! check_disk_space "解压前[$(basename -- "$archive_file")]"; then
        log "Error❌ 解压前磁盘空间检查未通过，拒绝解压: $archive_file"
        return 1
    fi

    # 确保目标目录存在,否则创建此目录
    mkdir -p "$expanded_under_dir" -v

    log "🔍 正在处理压缩文件: $archive_file -> $expanded_under_dir"

    local ext="${archive_file##*.}"
    # tar文件临时名字
    local temp_output_file

    # 完整性检查函数（内联）
    check_integrity() {
        local cmd="$1"
        shift
        log "🧪 正在验证归档完整性..."
        # if ! "$cmd" --test "$@" >/dev/null 2>&1; then
        if ! "$cmd" --test "$@"; then
            log "Error❌ 压缩文件损坏或格式不支持: $archive_file"
            return 1
        fi
        log "✅ 压缩文件完整性验证通过"
    }

    # 根据扩展名处理不同格式
    case "$ext" in

        zst | zstd)
            # 这里是特化任务,根据团队规范,默认上传的包实际格式是tar.zst,即便后缀只有.zst而不是.tar.zst,其解压zst层后得到的文件是tar文件(二进制文件)
            # 在这个分支中,首先解压zst层,然后将解压后的内部tar文件再调用tar解压,得到文件(夹)
            log "🧪 正在验证 ZSTD 文件完整性..."
            if ! zstd -t "$archive_file" > /dev/null 2>&1; then
                log "Error❌ ZSTD 文件损坏或格式错误: $archive_file"
                return 1
            fi
            log "✅ ZSTD 文件完整性验证通过"
            # 解压结果保存成一个临时文件(tar格式的二进制文件)
            temp_output_file=$(mktemp -u)
            log "📦 正在解压 ZSTD 文件(得到临时tar文件)..."
            if ! zstd -T0 -d "$archive_file" -o "$temp_output_file"; then
                log "Error❌ 解压 ZSTD 文件失败"
                rm -f "$temp_output_file"
                return 1
            fi

            log "🧪 正在验证内部文件 (是否为TAR 文件以及tar文件完整性)..."
            # tar文件的测试,检查和解压
            if is_plain_tar_file "$temp_output_file"; then
                log "是原生tar文件"
            else
                log "不是原生tar文件"
            fi

            if ! tar -tf "$temp_output_file" > /dev/null 2>&1; then
                log "Error❌ 内部 TAR 文件损坏或者文件不是tar文件"
                rm -f "$temp_output_file"
                return 1
            fi

            log "📦 正在解包 TAR 数据..."
            if ! tar -xf "$temp_output_file" -C "$expanded_under_dir"; then
                log "Error❌ 解包 TAR 失败"
                rm -f "$temp_output_file"
                return 1
            fi
            # tar包临时文件已经抽取完毕,移除
            rm -f "$temp_output_file"
            ;;

        tar)
            log "🧪 正在验证 TAR 文件完整性..."
            if ! tar -tf "$archive_file" > /dev/null 2>&1; then
                log "Error❌ TAR 文件损坏或格式错误: $archive_file"
                return 1
            fi
            log "✅ TAR 文件完整性验证通过"

            log "📦 正在解包 TAR 文件..."
            if ! tar -xf "$archive_file" -C "$expanded_under_dir"; then
                log "Error❌ 解包 TAR 文件失败: $archive_file"
                return 1
            fi
            ;;
        zip)
            if ! check_integrity unzip "$archive_file"; then
                return 1
            fi
            log "📦 正在解压 ZIP 文件..."
            if ! unzip -q "$archive_file" -d "$expanded_under_dir"; then
                log "Error❌ 解压 ZIP 文件失败: $archive_file"
                return 1
            fi
            ;;

        gz | tgz)
            if ! check_integrity tar -tzf "$archive_file"; then
                return 1
            fi
            log "📦 正在解压 GZ/TGZ 文件..."
            if ! tar -xzf "$archive_file" -C "$expanded_under_dir"; then
                log "Error❌ 解压 GZ/TGZ 文件失败: $archive_file"
                return 1
            fi
            ;;

        bz2 | tbz2)
            if ! check_integrity tar -tjf "$archive_file"; then
                return 1
            fi
            log "📦 正在解压 BZ2/TBZ2 文件..."
            if ! tar -xjf "$archive_file" -C "$expanded_under_dir"; then
                log "Error❌ 解压 BZ2/TBZ2 文件失败: $archive_file"
                return 1
            fi
            ;;

        lz4)
            # 先测试是否能解压到 /dev/null
            log "🧪 正在验证 LZ4 文件完整性..."
            if ! lz4 -t "$archive_file" > /dev/null 2>&1; then
                log "Error❌ LZ4 文件损坏或格式错误: $archive_file"
                return 1
            fi
            log "✅ LZ4 文件完整性验证通过"

            temp_output_file=$(mktemp -u)
            log "📦 正在解压 LZ4 文件..."
            if ! lz4 -d "$archive_file" "$temp_output_file"; then
                log "Error❌ 解压 LZ4 文件失败"
                rm -f "$temp_output_file"
                return 1
            fi

            # 检查解压出的 tar 是否完整
            log "🧪 正在验证解包后的 TAR 文件完整性..."
            if ! tar -tf "$temp_output_file" > /dev/null 2>&1; then
                log "Error❌ 内部 TAR 文件损坏"
                rm -f "$temp_output_file"
                return 1
            fi

            log "📦 正在解包 TAR 数据..."
            if ! tar -xf "$temp_output_file" -C "$expanded_under_dir"; then
                log "Error❌ 解包 TAR 失败"
                rm -f "$temp_output_file"
                return 1
            fi

            rm -f "$temp_output_file"
            ;;

        *)
            # 使用 7z 处理其他格式（如 rar, 7z, xz, iso 等）
            log "🧪 正在使用 7z 验证归档完整性..."
            if ! 7z t "$archive_file" > /dev/null 2>&1; then
                log "Error❌ 7z 归档验证失败（文件损坏或不支持）: $archive_file"
                return 1
            fi
            log "✅ 7z 归档完整性验证通过"

            log "📦 正在使用 7z 解压..."
            if ! 7z x -y "$archive_file" -o"$expanded_under_dir" > /dev/null; then
                log "Error❌ 7z 解压失败: $archive_file"
                return 1
            fi
            ;;
    esac

    log "✅ 解压成功: $archive_file -> $expanded_under_dir"
    return 0
}
export -f extract_archive
# 安装插件
# 检查网站插件目录中的文件及其文件名(视为插件名,文件是插件需要安装的标记)
# 函数将在指定目录中检查插件是否存在,如果存在指定插件,则安装该插件(默认安装模式为符号链接)
# Args:
#   $1: 站点插件目录,供检索待安装插件标记文件
#   $2: 插件源目录所在目录,供检索指定插件是否存在(可用)
install_wp_plugin() {
    local site_plugins_home="$1"
    local source_plugins_home="$2"
    log "🔍 检查插件目录: $site_plugins_home 中的所有文件"
    [[ -d $site_plugins_home ]] || {
        log "Error❌ 站点插件目录不存在: $site_plugins_home"
        return 1
    }
    for plugin in "$site_plugins_home"/*; do
        # 将插件标记文件(或无效符号链接）或空目录视为插件要安装(覆盖)
        check_symboliclink "$plugin" &> /dev/null
        local sym_code=$? # check_symboliclink 返回 1表示参数是一个符号链接但确不是有效的链接,返回2表示参数不是一个符号链接
        # 这里我们要精确区分返回码,所以不能简单判断返回是否非0
        if [ -f "$plugin" ] || [[ $sym_code -eq 1 ]] || is_empty_dir "$plugin"; then
            local plugin_name
            plugin_name=$(basename "$plugin")
            [[ ${plugin_name} = *.php ]] && continue #跳过.php文件
            log "🔍 检查插件目录源: $plugin_name 是否可用."

            local from_plugin="$source_plugins_home/$plugin_name"
            local to_plugin="$site_plugins_home/$plugin_name"
            if [[ -d $from_plugin ]]; then
                log "✅ 插件存在: $plugin_name,准备安装(安装前会清空插件标记)"
                if [[ $PLUGIN_INSTALL_MODE = "symlink" ]]; then
                    rm -rf "$to_plugin" && ln -sfT "$from_plugin" "$to_plugin" -v
                elif [[ $PLUGIN_INSTALL_MODE = "copy" ]]; then
                    rm -rf "$to_plugin" && cp -r "$from_plugin" "$to_plugin"
                else
                    log "Error❌ 未知的插件安装模式: $PLUGIN_INSTALL_MODE"
                    return 1
                fi
            else
                log "Warning 插件源目录不存在: $plugin_name"
            fi
        fi
    done
}
export -f install_wp_plugin
# 安装functions.php文件
# Args:
#   $1:网站的主题目录
install_functions_php() {
    local site_themes_home="$1"
    local functions_php="$2"
    log "检查主题目录,functions.php路径并安装插件..."
    if [[ -f $functions_php ]]; then

        for dir in "$site_themes_home"/*/; do
            log "process theme dir [$dir]"
            if [ -d "$dir" ]; then
                \cp -vf "$functions_php" "$dir"
            fi
        done
    else
        log "ERROR:function.php文件[$functions_php] 不存在"
    fi
}
export -f install_functions_php
######################################
# Description:
#   部署单个站点
#   解压网站根目录的归档压缩包到指定目录
#   根据给定的压缩包路径计算配套的sql文件归档压缩包路径
#       首先解析网站域名,再构造sql文件名,拼接出完整sql文件路径
#       再导入对应的.sql文件(sql文件在前置步骤中解压完毕)
#   收尾:更改必要的目录权限和配置文件
# 关于解压根目录压缩包,需要兼容两种路径规范(十分相近,根目录仅差一层wordpress目录级别)
# 可以分为原生包和导出包,前者是建站人员初次打包的,根目录名是网站域名.后者是从服务器导出的,会多一层根目录名wordpress.
# 因此在解压完毕后(zst->tar->site_dir),需要将site_dir做分支判断处理
#
# Globals:
#   PACK_ROOT 标准的用户网站包存放目录
#   PROJECT_HOME 网站项目根目录(特别是不同磁盘上的网站项目要注意)
# Arguments:
#   $1 - user_name 部署到指定人员名目录下
#   $2 - domain_name 被部署的网站压缩文件(站点根目录压缩包)
#   $3 - site_dir_archive 站点根目录包
#   $4 - site_sql_archive 站点sql包
#
# Outputs:
# Returns:
#   0 on success, non-zero on error
# Example:
#
######################################
deploy_site() {
    # 在途站点忽略中断信号,由父进程停止派发并等待当前站点完成;避免删包/写状态顺序被信号打断
    trap '' INT TERM
    local user_name="$1"
    local domain_name="$2"
    local site_dir_archive="$3"
    local site_sql_archive="$4"
    usage="Usage:  -u <user_name> -d <domain_name> -a <site_dir_archive> -s <site_sql_archive> task_note "
    while getopts "u:d:a:s:" opt; do
        case "$opt" in
            u)
                user_name="$OPTARG"
                ;;
            d)
                domain_name="$OPTARG"
                ;;
            a)
                site_dir_archive="$OPTARG"
                ;;
            s)
                site_sql_archive="$OPTARG"
                ;;
            *)
                log "Error❌ 未知参数: $opt"
                echo "$usage"
                return 1
                ;;
        esac
    done

    verbose && log "[[ $user_name,$domain_name,$site_dir_archive,$site_sql_archive ]]"
    verbose && log "debug:[$*];OPTIND=$OPTIND"
    # 移除已经解析过的选项(准备接收位置参数)
    shift $((OPTIND - 1))
    local task_note="$1"

    # 合理假设备份包所在目录(同时也是人员包存放目录):
    local pack_dir="$PACK_ROOT/$user_name"
    # 已部署网站存放目录:
    ## 静态计算的已部署网站存放目录
    ## 另一种思路是存放到解压前包所在目录的子目录deployed中,可以更好区分已部署和未部署包(但这要一个显式的意图信号,适合迁移场景.)
    local deployed_dir="$pack_dir/deployed/"

    local sql_file="$pack_dir/$domain_name.sql"
    # 计算可能需要更正的最终的网站域名和数据库名(如果需要网站更名,不要直接覆盖domain_name,而是另起一个新名,因为后续原名要被多词使用!)
    local final_domain_name="${UPDATE_DOMAIN_NAME:-${domain_name}}"
    if ! is_valid_domain_name "$domain_name" || ! is_valid_domain_name "$final_domain_name"; then
        log "Error❌ 站点域名无效: domain_name=[$domain_name], final_domain_name=[$final_domain_name]"
        return 1
    fi
    local db_name="${user_name}_${final_domain_name}"
    if [[ $ENABLE_TAG == true ]] && is_site_completed "$final_domain_name"; then
        local tag_file
        tag_file=$(site_tag_file_path "$final_domain_name")
        log "存在部署状态标记文件[$tag_file],说明已经部署过了,跳过部署.如需重新部署,请删除此标记文件或使用 --disable-tag 后重试..."
        return 0
    fi
    log "[$task_note][$domain_name]📦 正在处理网站:  ============"

    # 检查关于domain_name网站的压缩包组
    # local extracted_domain_dir="$pack_dir/$domain_name"
    # local site_archives="$pack_dir/$domain_name.*"

    if ! [[ -f "$site_sql_archive" ]]; then
        log "Warning⚠️ 站点[$domain_name]的sql包文件[$site_sql_archive]不可用,确保包上传完毕并可用,等待下一轮再尝试"
        return 1
    fi
    if ! [[ -f "$site_dir_archive" ]]; then
        log "Warning⚠️ 站点[$domain_name]根目录压缩包[$site_dir_archive]不可用,确保包上传完毕并可用,等待下一轮再尝试"
        return 1
    fi
    # 测试模式下跳过实际解压和导入等操作
    if [[ $DRY_RUN == "true" ]]; then
        # log "#[$domain_name]模拟任务耗时睡眠"
        # time_consumption=$((RANDOM % 11 + 3))
        # time_consumption=3
        # sleep $time_consumption
        log "[DRY_RUN] End for $domain_name "
        return 1
    fi
    if ! check_disk_space "站点开始[$final_domain_name]"; then
        log "Error❌ 站点[$final_domain_name]部署前磁盘空间检查未通过，拒绝执行部署"
        return 1
    fi
    local URL_MODE_SQL="
UPDATE wp_options
SET option_value = 'https://www.${final_domain_name}'
WHERE option_name IN ('home', 'siteurl');
"
    # START-SQL-IMPORT 检查并导入对应的 SQL 文件
    process_db() {
        if ! check_disk_space "数据库处理[$final_domain_name]"; then
            log "Error❌ 站点[$final_domain_name]数据库处理前磁盘空间检查未通过，拒绝执行"
            return 1
        fi
        log "检查是否已经有.sql文件(解压过的)"
        if [[ -f $sql_file ]]; then
            log "已找到原sql文件[$sql_file],可能之前解压过"
        else
            log "开始解压站点[$domain_name]的sql文件"
            # 解压数据库压缩包,归档已解压文件,并可选地统计解压情况
            if process_sql_file "$user_name" "$site_sql_archive"; then
                log "✅ 站点[$domain_name]的sql文件解压成功"
            else
                log "Error❌ SQL备份文件处理失败: $site_sql_archive"
                log "跳过此站点的处理"
                return 1
            fi
        fi
        # 导入已经解压的数据库(import sql)
        if [ -f "$sql_file" ]; then
            log "🔍 找到 SQL 文件并导入数据库: $sql_file"
            if [[ $SITE_DB_SKIP != 'true' ]]; then
                if import_sql_file "$db_name" "$sql_file"; then
                    log "✅ 数据库[$db_name]导入成功"
                else
                    log "Error:数据库[$db_name]导入失败,跳过此站点部署"
                    return 1
                fi
            else
                log "跳过 $sql_file 的导入处理"
                # 返回
                return 1
            fi
            # 删除数据库文件.sql(已导入)
            log "🗑️ 删除数据库文件: $sql_file"
            rm -f "$sql_file" -v

            # === 配置数据库===

            if ! mysql_cmd "$db_name" -e "$URL_MODE_SQL"; then
                log "Error❌ 更新站点[$db_name]的 home/siteurl 失败"
                return 1
            fi
            if ! update_elementor_after_import "$db_name" "$domain_name" "$final_domain_name"; then
                log "Error❌ 修复站点[$db_name]的 Elementor 旧域名失败"
                return 1
            fi
        else
            log "Error❌ 未找到 SQL 文件: $sql_file"
            return 1
        fi
    }

    # END-SQL-IMPORT

    # START-DIR-EXPAND
    process_site_root() {
        if ! check_disk_space "站点解压[$final_domain_name]"; then
            log "Error❌ 站点[$final_domain_name]解压前磁盘空间检查未通过，拒绝执行解压"
            return 1
        fi
        log "开始处理网站[$final_domain_name]根目录..."

        # 网站根目录所在目录, 例如:/www/wwwroot/zsh/domain.com
        local site_domain_home="$PROJECT_HOME/$user_name/$final_domain_name"
        # local final_site_domain_home="$PROJECT_HOME/$user_name/$final_domain_name"
        #对于用7z打包domain.com为目录名的7z包,解压后得到domain.com目录 7z x $site_dir_archive -o$site_domain_home 执行结果得到目录$site_domain_home/domain.com,为了便于引用,将其赋值给变量$site_expanded_dir_raw,表示解压后得到的目录
        # 定义网站最终的根目录
        local site_root="$site_domain_home"
        #例如:/www/wwwroot/zsh/domain.com/
        if [[ -n $SITE_ROOT_NAME ]]; then
            site_root="$site_domain_home/$SITE_ROOT_NAME"
            # 例如:/www/wwwroot/zsh/domain.com/wordpress
        fi

        # 根据事先设计的目录压缩结构,配套的网站压缩包将会解压得到的目录有两种可能(事先规划):
        # 人员初次导出的原生包:(默认情况,根据需要可以进一步移动处理)
        local site_expanded_dir_raw="$site_domain_home/$domain_name"
        # 例如: /www/wwwroot/zsh/(final)domain.com/domain.com

        # 从服务器导出备份包:通常是形如: PROJECT_HOME/user_name/domain_name/SITE_ROOT_NAME
        # 例如:/www/wwwroot/zsh/domain.com/wordpress
        local site_expanded_dir_wp="$site_root" # 通常final和导出包没有关系,因为导出时域名一般是确定可用的,不需要更新.

        # 根目录下的其他目录(解压后要进行到额外处理)会用到的目录

        # 网站插件目录
        local plugins_dir="$site_root/wp-content/plugins"
        # 网站主题总目录
        local themes_dir="$site_root/wp-content/themes"
        # 网站根目录下的路径限制配置文件(防跨站open_basedir...)
        local user_ini="$site_root/.user.ini"

        log "解压之前,尝试清空目标目录[$site_root],以便后续干净插入新内容"
        if [ -d "$site_root" ]; then
            rm1 "$site_root" # 删除网站根目录
        fi
        log "创建网站根目录"
        mkdir -p "$site_root" -v
        # 解压网站文件|如果存在同名目录,则默认覆盖🎈
        # 原生包情况下(另一种是导出包)
        if [ -d "$site_expanded_dir_raw" ]; then
            log "⚠️ 检测到相关目录已存在: $site_expanded_dir_raw"

            log "正在强力删除现有目录[$site_expanded_dir_raw]并解压新内容 (预计得到目录:$site_expanded_dir_raw) ..."
            # rm -rf "$site_expanded_dir_raw" # 删除现有目录
            rm1 "$site_expanded_dir_raw" # 删除现有目录
        fi

        # 纯净解压(预先存在或残留的目录此时已经清理完毕.)
        if [[ $SITE_ROOT_SKIP == 'true' ]]; then
            log "跳过站点$site_dir_archive 包的解压"
            # 进入此分支后,就不会进入下面的解压分支,不要这里return 0;
        elif ! extract_archive "$site_dir_archive" "$site_domain_home"; then
            log "Error❌ 解压失败，本轮跳过此站部署: $domain_name"
            return 1
        else
            log "✅ 解压成功: $site_dir_archive "
            # 判断包的类型:原生包还是导出包
            if [[ -d $site_expanded_dir_raw ]]; then
                log "原生包-> $site_expanded_dir_raw"
                log "移动解压后的目录[$site_expanded_dir_raw]内容到目标目录wordpress[$site_root]🎈"
                if [[ -d $site_root ]]; then
                    log "目标目录[$site_root]已存在,直接移动解压内容到该目录"
                fi
                mv "$site_expanded_dir_raw"/* "$site_root" -f || return 1
            elif [[ -d $site_expanded_dir_wp ]]; then
                if is_empty_dir "$site_expanded_dir_wp"; then
                    log "Error:站点根目录[$site_expanded_dir_wp]为空,未将文件正确移动到目标目录,跳过处理,请检查此站点"
                    return 1
                else
                    log "导出包-> $site_expanded_dir_wp"
                    log "根目录已经符合预期,不需要移动根目录"
                fi
            fi

            log "检查需要安装的插件..."
            install_wp_plugin "$plugins_dir" "$PLUGINS_HOME"
            install_functions_php "$themes_dir" "$FUNCTIONS_PHP" || exit 1
            if [[ -f "$user_ini" ]]; then
                log "🔍 检测到 .user.ini 文件,设置open_basedir 放行公共插件目录"
                bash $SH_SYM/update_user_ini.sh -p "$user_ini" -t "$PLUGINS_HOME"
            else
                log "ℹ️ 未找到 .user.ini 文件，跳过权限设置(等待宝塔创建.user.ini)"
            fi
        fi

        # 站点根目录配置文件和插件相关处理和更改-------------------
        # 将可能阻碍登录后台wps-hide-login.bak这个插件目录改为wps-hide-login

        local wps_hide_login_dir="$plugins_dir/wps-hide-login"
        local wps_hide_login_dir_bak="${wps_hide_login_dir}.bak"

        if [ -d "$wps_hide_login_dir_bak" ]; then
            log "🔄 重命名 wps-hide-login.bak 为 wps-hide-login"
            # mv "$site_root/wps-hide-login.bak" "$site_root/wps-hide-login"
            mv "$wps_hide_login_dir_bak" "$wps_hide_login_dir"
        else
            log "ℹ️ 未找到 wps-hide-login.bak 目录，跳过重命名"
        fi

        # 检查是否为有效的 WordPress 目录
        if [ -f "$site_root/wp-config-sample.php" ] || [ -f "$site_root/wp-config.php" ] || [ -d "$site_root/wp-content" ]; then
            log "✅ 检测到有效的 WordPress 目录结构"
        else
            log "⚠️ 警告：目标目录可能不是有效的 WordPress 安装，未找到典型的 WordPress 文件"
        fi

        # === 修改 wp-config.php 文件 ===
        local wp_config_path="$site_root/wp-config.php"
        if [ -f "$wp_config_path" ]; then
            update_wp_config "$wp_config_path"
        else
            log "⚠️ 未找到 wp-config.php 文件，跳过 HTTPS 配置"
        fi

        # === 按最终域名更新 robots.txt 的 Sitemap（兼容 -N 更名部署）===
        update_robots_sitemap "$site_root" "$final_domain_name" || log "Warning⚠️ robots.txt Sitemap 更新失败，继续处理站点"

        log "===清理 Elementor 生成的样式缓存（首次访问自动重建）"
        cleanup_elementor_generated_css "$site_root" || log "Warning⚠️ 清理 Elementor CSS 缓存失败，继续处理站点"

        # 设置目录权限和所有者
        log "🔒 设置目录权限和所有者..."
        chmod -R 755 "$site_root" &> /dev/null
        chown -R www:www "$site_root" &> /dev/null

        # === 写入伪静态规则 ===
        # write_rewrite_rules "$domain_name"
        set_rewrte_rules_file "$domain_name"
        log "🔄 等待重载 nginx 配置,以便让伪静态生效"
        # 部署批次结束后再统一重启,减少重载次数提高效率
        # nginx -s reload
    }
    # END-DIR-EXPAND
    # 调用核心操作函数
    if [[ $FAST == "false" ]]; then
        process_db || return 1
        process_site_root || return 1
    else
        log "[$final_domain_name]并行处理数据库和站点根目录"
        local pid_db pid_root_dir
        process_db &
        pid_db=$!
        process_site_root &
        pid_root_dir=$!
        local status=0
        wait $pid_db || status=1
        wait $pid_root_dir || status=1
        [[ status -eq 1 ]] && return 1
    fi
    # 检查 wp-config.php 自定义 WP_HOME/WP_SITEURL、数据库 home/siteurl 与最终域名的一致性
    local site_root_check="$PROJECT_HOME/$user_name/$final_domain_name"
    if [[ -n $SITE_ROOT_NAME ]]; then
        site_root_check="$site_root_check/$SITE_ROOT_NAME"
    fi
    if ! audit_site_url_consistency "$site_root_check/wp-config.php" "$db_name" "$final_domain_name"; then
        log "Error❌ 站点[$final_domain_name] 站点地址一致性检查失败，本轮不归档压缩包且未创建状态标记；修复后重试"
        return 1
    fi
    # 先原子写入完成标记，再删除/归档压缩包；避免删包后中断导致无法判断站点是否已完成
    if [[ $ENABLE_TAG == true ]]; then
        if ! mark_site_completed "$domain_name" "$final_domain_name" "$user_name" "$db_name"; then
            log "Error❌ 站点[$final_domain_name]部署完成标记写入失败，保留压缩包且不归档/不删除；请修复状态目录后重试"
            return 1
        fi
    fi
    # ===如果上述操作没有出错(return 1没有执行),则按需执行文件归档或者移除操作
    if [[ $KEEP_PACK == "true" ]]; then
        log "站点包不归档到${deployed_dir}中,留在原地."
    elif [[ $REMOVE_AFTER_DEPLOY == "true" ]]; then
        log "按 --remove-after-deploy 立即删除已成功部署站点的压缩包: $site_sql_archive"
        if ! rm -fv -- "$site_sql_archive"; then
            log "Warning⚠️ 删除 SQL 压缩包失败: $site_sql_archive"
        fi
        log "按 --remove-after-deploy 立即删除已成功部署站点的压缩包: $site_dir_archive"
        if ! rm -fv -- "$site_dir_archive"; then
            log "Warning⚠️ 删除站点压缩包失败: $site_dir_archive"
        fi
    else
        mkdir -p "$deployed_dir" -v
        log "<<<归档:已用过的sql压缩包文件: $site_sql_archive >>>"
        mv "$site_sql_archive" "$deployed_dir" -f -v
        # mv "$site_sql_archive" "$DEPLOYED_DIR" -f -v
        log "<<<归档:顺利解压网站压缩文件[$site_dir_archive]>>>"
        mv "$site_dir_archive" "$deployed_dir" -fv
        # mv "$archive_file" "$DEPLOYED_DIR" -f
    fi

    log "[$task_note][$domain_name]✅ 完成站点部署( 检查/访问: https://www.$final_domain_name )=============="
    return 0
}

# === 函数：查找并处理SQL备份文件🎈 ===
# 此函数会分析传入的人员名和sql包文件名(针对一个站),构造对应的数据库名,并检查对应的文件是否存在
# 如果存在,则解压sql文件压缩包,如果不存在,则报错
# Arguments:
#   $1: 用户名
#   $2: SQL备份文件名
process_sql_file() {
    local user_name="$1"
    local archive_file="$2"

    # 获取域名（去掉.sql.zip或.sql.7z后缀）
    local domain_name="${archive_file%.sql*}"
    log "📦 正在处理网站 $domain_name 的SQL备份文件 $archive_file"

    # 解压SQL备份文件
    local user_dir="$PACK_ROOT/$user_name"
    # sql_archive="$user_dir/$archive_file"
    sql_archive="$archive_file"
    # 解压sql文件包
    if ! extract_archive "$sql_archive" "$user_dir"; then
        log "Error❌ 解压SQL备份文件失败: $archive_file"
        return 1
    fi

    # 查找解压后的SQL文件
    local sql_files
    mapfile -t -d '' sql_files < <(find "$user_dir" -name "*.sql" -type f -print0)

    if [ ${#sql_files[@]} -eq 0 ]; then
        log "Error❌ 在解压后的目录中未找到SQL文件"
        return 1
    fi
}
export -f process_sql_file

main() {
    trap 'handle_interrupt INT' INT
    trap 'handle_interrupt TERM' TERM

    log "🚀 ====开始部署 WordPress 站点和数据库..."

    # 检查必要的命令
    check_commands

    if [[ $DRY_RUN == "true" ]]; then
        log "ℹ️ dry-run 模式：跳过磁盘空间预检"
    elif ! check_disk_space "启动预检"; then
        log "Error❌ 磁盘空间预检未通过，拒绝执行部署（阈值 ${DISK_USAGE_LIMIT}%）"
        exit 1
    fi
    if [[ $ENABLE_TAG == "true" && $DRY_RUN != "true" ]]; then
        if ! mkdir -p -- "$STATUS_TAG_DIR"; then
            log "Error❌ 创建部署状态目录失败: $STATUS_TAG_DIR (可使用 --tag-dir 指定可写目录，或使用 --disable-tag 关闭状态记录)"
            exit 1
        fi
        verbose && log "🏁 部署状态目录: $STATUS_TAG_DIR"
    fi

    # 进入指定的网站备份包存放目录(切换工作目录便于处理)
    cd "$PACK_ROOT" || {
        log "Error❌ 无法进入目录: $PACK_ROOT"
        exit 1
    }
    verbose && log "📦 当前工作目录: $PACK_ROOT"

    # ==========按照待处理人员名(目录)数组,逐个用户地处理🎈====
    # 使用两个并行数组保存结果(分被记录压缩包所属的人员目录和网站名)
    local -a user_dir_names=()
    local -a site_names=()
    # 记录需要变更权限的用户目录(重置权限)
    local -a user_dir_need_deployed
    collect_tasks() {
        # if [[ $DEPLOY_MODE == "single" ]]; then
        if [[ $DEPLOY_MODE != "auto" ]]; then
            log "处理指定的站点[$SITE_DIR_PACK_STD]"
            local user_dir
            local site_name
            # 在需要用户确认解析结果的时候将need_check设置为1
            local need_check=0
            log "优先使用命令行中提供的相关选项参数"
            [[ -n "$USER_DIR" ]] && user_dir="$USER_DIR"
            [[ -n "$DOMAIN_NAME" ]] && site_name="$DOMAIN_NAME"
            # 如果给定的路径是以标准路径格式给出,则从中解析出人员名和域名.
            if [[ -n $SITE_DIR_PACK_STD ]]; then
                # 为了提高健壮性,这里考虑输入路径是相对路径的情况(仅提供了文件包名),构造候选路径
                local candidate_path=./"$USER_DIR/$SITE_DIR_PACK_STD"
                if [[ -f $candidate_path ]]; then
                    # 如果候选路径正确,那么对路径做标准化(将./移除)
                    SITE_DIR_PACK_STD="${candidate_path/\/.\//\/}"
                fi
                if ! [[ -f $SITE_DIR_PACK_STD ]]; then
                    log "Error:检查是否使用绝对路径,或确保路径存在[$(pwd)]"
                    return 1
                fi
                log "找到待处理站点(尝试按标准方式解析所属人员和域名): $SITE_DIR_PACK_STD"
                # user_dir+=($SITE_DIR_PACK)
            elif [ -f "$SITE_DIR_PACK" ]; then
                log "[Warning]:指定站点压缩包路径可能是不规范的路径!"
                # [[ -n "$USER_DIR" ]] && user_dir="$USER_DIR"
                # [[ -n "$DOMAIN_NAME" ]] && site_name="$DOMAIN_NAME"
            elif [[ -n "$DOMAIN_NAME" ]]; then
                # 仅提供网站包的名字(域名),而不提供包的路径的情况下尝试扫描确定路径
                site_name="$DOMAIN_NAME"
                # 搜索PACK_ROOT(及其子目录)下的站点名为site_name的压缩包
                local site_packs=()
                # 安全且兼容性强的find扫描文件保存到数组中的方法
                while IFS= read -r -d '' file; do
                    site_packs+=("$file")
                done < <(find "$PACK_ROOT/$USER_DIR" -path "$SKIP_SCAN_PATTERN" -prune -o -type f -iname "*${site_name}*" -print0)

                # 检查候选包路径数组长度
                local pack_num=${#site_packs[@]}
                if [[ $pack_num -eq 0 ]]; then
                    log "未找到任何文件,请检查文件名是否正确"
                    exit 1
                elif [[ $pack_num -gt 1 ]]; then
                    declare -p site_packs # 重要消息,予以打印!
                    log "共找到 $pack_num 个相关文件,使用第一个文件作为代表(用于提取domain_name),如果不合适,请在命令行(-P或-S)参数中提供路径!"

                fi
                SITE_DIR_PACK_STD="${site_packs[0]}"
                verbose && declare -p SITE_DIR_PACK_STD
                verbose && echo ""
                verbose && declare -p site_packs

                need_check=1

            else
                log "请指定待处理站点的路径或名字(域名)"
                exit 1
            fi
            # 下面的分支下,是脚本推测站点的所属人员和网站名,建议请求用户输入确认(输入y/n)
            # 优先从STD规范路径解析,如果给的不是STD路径,则用普通路径代替,赋值给archive_path
            local archive_path="${SITE_DIR_PACK_STD:-$SITE_DIR_PACK}"
            if [[ -z "$user_dir" ]]; then
                # SITE_DIR_PACK_STD="/srv/uploads/uploaders/files/john/domain1.com.sql.zst"
                local pack_dir
                pack_dir="$(dirname "$archive_path")" # 两种常见的可能: .../files/john,或.../files/john/deployed
                # 提取站点所属人员名(目录名),移除路径前缀
                if [[ $pack_dir == */deployed ]]; then
                    log "[warning]检测到初步提取的人员目录名为deployed.尝试往前一级提取."
                    local deployed="${pack_dir%/deployed}" # 如果路径以/deployed结尾,则去掉这个后缀,尝试得到人员目录的路径(不保证一定正确,当然需要用户确认核实)
                    user_dir="${deployed##*/}"             # john
                    log "[Warning]:纠偏:find搜索中的SKIP_SCAN_PATTERN设置为空"
                    SKIP_SCAN_PATTERN=''
                # [[ "$user_dir" == *deployed* ]] && log "[Warning]:解析的人员名不是预期值,请给出人员名(-u选项)或者将包组移出deployed"
                else
                    user_dir="${pack_dir##*/}" # john
                fi
                if [[ "$user_dir" == "deployed" ]]; then
                    user_dir="$(basename "$(dirname "$pack_dir")")"
                fi
                need_check=1
            fi
            if [[ -z "$site_name" ]]; then
                # 提取站点名(域名)
                site_name="$(basename "$archive_path")"
                site_name="${site_name%.*}"
                site_name="${site_name%.sql}" # domain1.com
                need_check=1
            fi
            if [[ $need_check -eq 1 ]]; then
                if [[ -n "$user_dir" && -n "$site_name" ]]; then
                    local new_domain_name_msg=""
                    if [[ $UPDATE_DOMAIN_NAME ]]; then
                        new_domain_name_msg="(new domain: $UPDATE_DOMAIN_NAME)"
                    fi
                    log "tips: user_dir:[$user_dir] site_name=[$site_name];$new_domain_name_msg"
                    if confirm "❓ [检查人员名目录和站点名是否都正确]是否继续处理该站点文件??" "y" "$ASSUME_ANSWER"; then
                        log "继续处理[$site_name]..."
                    else
                        log "跳过处理[$site_name]..."
                        return 1
                    fi

                else
                    echo "自动提取站点所属人员和网站名失败,请提供站点所属人员名(目录名)"
                fi
            fi

            user_dir_names+=("$user_dir")
            site_names+=("$site_name")
        else
            # START-DP(确定要部署网站的人员)
            local -a user_dirs
            # 如果指定了用户目录，则仅处理该目录,否则遍历所有子目录
            # if [ -n "$USER_DIR" ]; then
            #    user_dirs=("$USER_DIR")
            # 指定单目录时,将单个目录包装成数组(单个元素),便于后续统一两种情况为数组处理
            if [[ "${#USER_DIRS}" -gt 0 ]]; then
                user_dirs=("${USER_DIRS[@]}")
                verbose && log "🔍 仅处理指定用户目录: ${USER_DIRS[*]}"
            else
                verbose && log " 将自动扫描人员目录下的站点包"
                user_dirs=(*/) #直接使用通配匹配指定目录(PACK_ROOT)下的人员目录名
            fi
            # 否则遍历当前工作目录的所有子目录(计算用户目录名)
            # END-DP

            if [ ${#user_dirs[@]} -eq 0 ]; then
                log "Error❌ 在 $PACK_ROOT 中没有找到任何用户目录"
                exit 1
            fi
            log "🔍 找到 ${#user_dirs[@]} 个用户目录"
            for user_dir in "${user_dirs[@]}"; do
                # 去掉末尾斜杠(如果有的话)，得到人员名缩写
                local user_dir_name="${user_dir%/}"
                # 创建用于归档已经使用过的文件的目录(移动到当前user文件的deployed目录中,例如 为用户zsh /srv/uploads/uploader/files/zsh下的deployed目录中,如果不存在,则创建此目录 )
                verbose && log "📂 正在处理站点人员名所属目录: $user_dir_name"

                # 进入用户目录
                if ! cd "$PACK_ROOT/$user_dir_name"; then
                    log "Error❌ 无法进入用户目录: $PACK_ROOT/$user_dir_name"
                    continue
                fi

                # ===编写网站部署逻辑,并发可控===
                # 收集网站压缩包目录下的压缩包文件列表,基于此过滤并计算出待部署到网站名及对应的压缩包组
                # 简单单层通配扫描:
                # local sql_files=(*.sql*) # 这足够区分domain.xxx.sql开头的文件了
                # 如果有搜索深度的需要,可以考虑用find
                local sql_files=()
                while IFS= read -r -d '' sql_file; do
                    sql_files+=("$sql_file")
                done < <(find . -path "$SKIP_SCAN_PATTERN" -prune -o -type f -iname "?*.sql*" -printf "%f\0")
                # debug
                verbose && declare -p sql_files
                if [[ ${#sql_files[@]} -gt 0 ]]; then
                    log "[$user_dir_name]目录下有站点待部署"
                    user_dir_need_deployed+=("$user_dir")
                else
                    verbose && log "[$user_dir_name]目录下没有站点待部署"
                    continue

                fi

                # return 0
                local -A unique_map=() # 初始化为空

                for f in "${sql_files[@]}"; do
                    # 提取前缀：删除从 ".sql" 开始到结尾的所有内容
                    # 例如：backup.sql.gz -> backup
                    #      data.sql      -> data
                    local prefix="${f%%.sql*}"

                    # 如果该前缀还没存入 map，则存入（保留第一个遇到的完整文件名）
                    if [[ -z "${unique_map[$prefix]}" ]]; then
                        unique_map[$prefix]="$f"
                    fi
                done

                # 将去重后的结果重新写回普通数组(取key名字即可)
                local domain_names=("${!unique_map[@]}") # 网站名(域名)数组

                # 验证结果
                verbose && printf '%s\n' "${domain_names[@]}"

                # 分层处理(少嵌套逻辑,让代码容易阅读和调试)

                # 初步计算待处理的网站名(域名),没找到要给网站包(以sql包为代表即可),就成组加入两个任务数组中

                for domain_name in "${domain_names[@]}"; do
                    site_names+=("$domain_name")
                    user_dir_names+=("$user_dir_name")
                done
                verbose && declare -p site_names

                # 返回上级目录,准备下一个人员目录的处理
                cd "$PACK_ROOT" || exit
            done
            if [[ ${#user_dir_need_deployed[@]} -eq 0 ]]; then
                log "没有站点需要部署!"
                exit 0
            fi
        fi
    }
    collect_tasks
    # log "[Debug] 计算得到的待部署站点列表: "
    # declare -p site_names
    # declare -p user_dir_names

    start_tasks() {
        # START-C:核心调度部分(按合适的方式部署任务(网站域名)列表中的网站文件组)
        # for domain_name in "${site_names[@]}"; do
        local task_id=0
        local skipped=0
        local -a pending_indices=()
        if [[ $ENABLE_TAG == "true" ]]; then
            for i in "${!site_names[@]}"; do
                local candidate_domain="${site_names[$i]}"
                local candidate_final="${UPDATE_DOMAIN_NAME:-$candidate_domain}"
                if is_site_completed "$candidate_final"; then
                    skipped=$((skipped + 1))
                    log "⏭️ 站点[$candidate_domain]已有完成标记(目标[$candidate_final])，跳过部署"
                else
                    pending_indices+=("$i")
                fi
            done
        else
            pending_indices=("${!site_names[@]}")
        fi
        BATCH_TOTAL=${#site_names[@]}
        BATCH_SKIPPED=$skipped
        BATCH_PENDING=${#pending_indices[@]}
        local pack_policy="归档到 deployed/"
        if [[ $KEEP_PACK == "true" ]]; then
            pack_policy="原地保留(-K)"
        elif [[ $REMOVE_AFTER_DEPLOY == "true" ]]; then
            pack_policy="部署成功后立即删除(--remove-after-deploy)"
        fi
        local tag_policy="启用"
        [[ $ENABLE_TAG == "true" ]] || tag_policy="禁用"
        local user_dirs_desc="全部"
        [[ ${#USER_DIRS[@]} -gt 0 ]] && user_dirs_desc="${USER_DIRS[*]}"
        log "📋 本批次部署计划: 发现站点 ${BATCH_TOTAL} 个，已完成跳过 ${BATCH_SKIPPED} 个，待部署 ${BATCH_PENDING} 个；用户目录=${user_dirs_desc}；并发数=${JOBS}；磁盘阈值=${DISK_USAGE_LIMIT}%；状态标记=${tag_policy}；包处理=${pack_policy}"
        if [[ "$INTERRUPTED" == "true" ]]; then
            STOP_REASON="interrupted"
            UNLAUNCHED_COUNT=$BATCH_PENDING
            log "⚠️ 已收到中断信号，本批次不派发任何站点。"
            return 0
        fi
        if [[ "$BATCH_PENDING" -eq 0 ]]; then
            log "本批次没有需要部署的站点(全部已完成或无可部署站点)。"
            return 0
        fi
        local task_total=$BATCH_PENDING
        local batch_pos=0
        # START-for-sitenames
        for i in "${pending_indices[@]}"; do
            batch_pos=$((batch_pos + 1))
            if [[ "$INTERRUPTED" == "true" ]]; then
                STOP_REASON="interrupted"
                UNLAUNCHED_COUNT=$((BATCH_PENDING - batch_pos + 1))
                log "⚠️ 收到中断信号，停止派发当前及剩余站点(未派发 $UNLAUNCHED_COUNT 个)。"
                break
            fi
            local domain_name="${site_names[$i]}"
            local user_name="${user_dir_names[$i]}"
            # 计算合法后缀的网站压缩包相关文件(通常只有2个包),为了支持多种后缀(压缩格式),所以代码会比固定压缩格式的情况要多一些.
            # 计算当前站点($domain_name)的候选(可能)合法格式的压缩包
            local candidate_sql_archives=()
            local candidate_site_archives=()

            # START-C-P(计算最终的包文件路径)
            # candidate_sql_archives+=("$PACK_ROOT/$user_name"/**/"$domain_name".sql*"$PACK_FORMAT")
            # 为了保证能够在包更新后更准确地覆盖掉deployed中同名包(但是路径可能排在前面),这里用find来支持跳过 SKIP_SCAN_PATTERN
            mapfile -d '' -t candidate_sql_archives < <(find "$PACK_ROOT/$user_name" -path "$SKIP_SCAN_PATTERN" -prune -o -type f -name "*$domain_name.sql*$PACK_FORMAT" -printf "%p\0")
            mapfile -d '' -t candidate_site_archives < <(find "$PACK_ROOT/$user_name" -path "$SKIP_SCAN_PATTERN" -prune -o -type f ! -name "*.sql*$PACK_FORMAT" -and -name "*$domain_name*$PACK_FORMAT" -printf "%p\0")
            # for pack in "$PACK_ROOT/$user_name"/**/!(*.sql*); do
            # for pack in "$PACK_ROOT/$user_name"/**/"$domain_name"*; do
            #     # echo "$pack"
            #     # if [[ $pack == */"$domain_name"*"$PACK_FORMAT" ]]; then
            #     if [[ $pack != *.sql* && $pack == *"$PACK_FORMAT" ]]; then
            #         candidate_site_archives+=("$pack")
            #         break
            #     fi
            # done
            # for format in "${ARCHIVE_FORMATS[@]}"; do
            #     local candidate_pack="$PACK_ROOT/$user_name/$domain_name.$format"
            #     if [[ -f $candidate_pack ]]; then
            #         candidate_site_archives+=("$candidate_pack")
            #         break
            #     fi
            # done
            verbose && {
                log "current:[$domain_name]"
                declare -p candidate_sql_archives candidate_site_archives
            }
            # 计算网站包路径(根目录包和sql包)
            # Globals: ARCHIVE_FORMATS
            get_archive_path() {
                local -n candidate_archives="$1"
                local -n _result="$2"
                for archive in "${candidate_archives[@]}"; do
                    # log "debug:test sql file:[[$sql_archive]]"
                    local is_valid_format=0
                    fmt="${archive##*.}"
                    # 检测格式是否满足白名单列表中
                    for f in "${ARCHIVE_FORMATS[@]}"; do
                        if [[ "${fmt,,}" == "${f,,}" ]]; then
                            is_valid_format=1
                            break
                        fi
                    done
                    # 格式满足要求时直接结束查找,否则检验下一个是否满足格式要求
                    if [[ $is_valid_format -eq 1 ]]; then
                        # if [ -f "$sql_archive" ]; then
                        log "🗄️ 检测到(扩展名合适的)文件: $archive"
                        _result=$archive

                        # 注意break的位置!
                        break
                    fi
                done
                # echo "$result"
            }

            # 计算网站根目录包路径
            # site_dir_archive=$(get_archive_path candidate_site_archives)
            get_archive_path candidate_site_archives site_dir_archive
            # 计算网站sql包路径
            # site_sql_archive=$(get_archive_path candidate_sql_archives)
            get_archive_path candidate_sql_archives site_sql_archive
            # END-C-P

            # 串行部署(或者把JOBS改成1)
            # deploy_site "$user_name" "$domain_name" ...

            # START-C-W(并发方案)
            # & + wait -n 循环并发部署

            # 利用循环检测任务数，控制并发数!
            while true; do
                # 等待一个任务完成
                job_cnt=$(jobs -rp | wc -l)
                log "当前后台任务数:$job_cnt"
                if (("$job_cnt" < JOBS)); then
                    break
                fi
                if [[ "$INTERRUPTED" == "true" ]]; then
                    break
                fi

                log "等待一个任务完成..."
                wait -n || true
            done
            if [[ "$INTERRUPTED" == "true" ]]; then
                STOP_REASON="interrupted"
                UNLAUNCHED_COUNT=$((BATCH_PENDING - batch_pos + 1))
                log "⚠️ 收到中断信号，停止派发当前及剩余站点(未派发 $UNLAUNCHED_COUNT 个)。"
                break
            fi
            # debug:
            log "['tips:' user_name='$user_name', domain_name='$domain_name',site_dir_archive='$site_dir_archive', site_sql_archive='$site_sql_archive']"
            # 检查匹配是否出错
            if ! [[ $site_dir_archive == *"$domain_name"* && $site_sql_archive == *"$domain_name"* ]]; then
                log "Error❌ 站点[$domain_name]的根目录包和sql包路径计算出错了,请检查匹配规则和文件命名是否正确"
                # return 1
                continue
            else
                log "站点[$domain_name]和包文件名相匹配"
            fi
            ! [[ -f "$site_dir_archive" && -f "$site_sql_archive" ]] && {
                log "[$domain_name]缺少必要的站点包文件,本轮跳过此站点部署
                (若指定了包格式,请检查是否指定格式的包不存在,或取消包格式指定)"
                # return 1
                continue
            }
            if [[ "$INTERRUPTED" == "true" ]]; then
                STOP_REASON="interrupted"
                UNLAUNCHED_COUNT=$((BATCH_PENDING - batch_pos + 1))
                log "⚠️ 收到中断信号，停止派发当前及剩余站点(未派发 $UNLAUNCHED_COUNT 个)。"
                break
            fi
            if [[ $DRY_RUN != "true" ]] && ! check_disk_space "派发前[$domain_name]"; then
                STOP_REASON="disk"
                UNLAUNCHED_COUNT=$((BATCH_PENDING - batch_pos + 1))
                log "Error❌ 站点[$domain_name]因磁盘使用率检查未通过被拒绝执行，停止派发当前及后续站点(未派发 ${UNLAUNCHED_COUNT} 个，压缩包保持原状)"
                break
            fi
            # 创建后台作业;
            ((task_id++)) || true
            log "🚀 派发任务 ${task_id}/${task_total}: 用户[$user_name] 站点[$domain_name] (实际域名:${UPDATE_DOMAIN_NAME:-$domain_name})"
            deploy_site -u "$user_name" -d "$domain_name" -a "$site_dir_archive" -s "$site_sql_archive" "task_$task_id/$task_total" &

            local pid=$!
            PIDS+=($!)
            PID_TASK_MAP[$pid]="$domain_name"

            # END-C-W
        done
        #END-for-sitenames
        verbose && log "等待剩余后台任务结束"
        # log "统计失败任务数"
        local finished_count=0
        local launched_count=${#PIDS[@]}
        for pid in "${PIDS[@]}"; do
            if wait_for_job "$pid"; then
                exit_code=0
            else
                exit_code=$?
            fi
            local domain="${PID_TASK_MAP[$pid]}"
            finished_count=$((finished_count + 1))
            if [[ $exit_code -ne 0 ]]; then
                ((FAILED++)) || true
                log "任务[$pid]($domain)失败 (退出码 $exit_code)"
                PID_TASK_MAP_FAILED[$pid]="$domain"
            else
                ((SUCCESSED++)) || true
                log "任务[$pid]($domain)成功"
                PID_TASK_MAP_SUCCESSED[$pid]="$domain"
            fi
            log "📊 部署进度: 已结束 ${finished_count}/${launched_count} (待部署总数 ${BATCH_PENDING}，成功 ${SUCCESSED}，失败 ${FAILED}，已完成跳过 ${BATCH_SKIPPED}，未派发 ${UNLAUNCHED_COUNT})"
        done
        # wait

        verbose && log "所有后台任务结束"
        # END-C:结束所有后台任务
    }
    start_tasks
    end_tasks() {
        # 收尾(集中处理权限)
        local deployed_dir_need_chmod=()
        if [[ ${#USER_DIRS} -gt 0 ]]; then
            deployed_dir_need_chmod=("${USER_DIRS[@]}")
        else
            # deployed_dir_used_users=("$PACK_ROOT"/*/)
            deployed_dir_need_chmod=("${user_dir_need_deployed[@]}")
        fi
        verbose && declare -p deployed_dir_need_chmod
        for user_dir in "${deployed_dir_need_chmod[@]}"; do
            # 创建全局归档目录
            # deployed_dir="$DEPLOYED_DIR"
            # 为当前用户创建归档目录(deployed)
            user_dir="${user_dir%/}"

            deployed_dir="$PACK_ROOT/$user_dir/deployed/"
            # mkdir -p "$deployed_dir" -v
            log "检查归档目录[$deployed_dir]"
            if [[ -d "$deployed_dir" ]]; then
                # 更改计算得到的deployed文件夹权限
                log "🔒 更改${user_dir}的${deployed_dir}文件夹权限(设置目录权限和所有者)"
                chmod -R 755 "$deployed_dir"
                chown -R "$UPLOADER:$UPLOADER" "$deployed_dir"
            fi
        done
        # 部署批次结束后再统一重启,减少重载次数提高效率
        if [[ $DRY_RUN == "false" && ${#deployed_dir_need_chmod[@]} -gt 0 ]]; then
            log "==================重载Nginx 配置...================="
            nginx -s reload
        fi

        log "=====[dry:$DRY_RUN]部署结束！====="
        # log "失败的任务列表: ${PID_TASK_MAP_FAILED[*]}"
        # log "成功任务列表: ${PID_TASK_MAP_SUCCESSED[*]}"
        log "本批次发现站点数: ${BATCH_TOTAL}，已完成跳过: ${BATCH_SKIPPED}，待部署: ${BATCH_PENDING}"
        log "失败任务数: $FAILED"
        for site in "${PID_TASK_MAP_FAILED[@]}"; do
            log "$site"
        done
        log "成功任务数: $SUCCESSED"
        for site in "${PID_TASK_MAP_SUCCESSED[@]}"; do
            if [[ $UPDATE_DOMAIN_NAME ]]; then
                log "✅ https://$site -> https://www.$UPDATE_DOMAIN_NAME"
            else
                log "✅ https://www.$site"
            fi
        done
        if [[ -n "$STOP_REASON" ]]; then
            case "$STOP_REASON" in
                disk)
                    log "⚠️ 磁盘使用率达到阈值(${DISK_USAGE_LIMIT}%)，已停止派发后续站点；未派发/被拒绝站点数: ${UNLAUNCHED_COUNT}，对应压缩包保持原状。"
                    ;;
                interrupted)
                    log "⚠️ 本批次被中断(${INTERRUPT_SIGNAL:-信号})，已停止派发并等待在途站点完成；未派发站点数: ${UNLAUNCHED_COUNT}，未完成站点重跑可续跑。"
                    ;;
            esac
        elif [[ "$INTERRUPTED" == "true" ]]; then
            log "⚠️ 本批次被中断(${INTERRUPT_SIGNAL:-信号})，在途站点已完成；未完成站点重跑可续跑。"
        fi
        if [[ "$INTERRUPTED" == "true" ]]; then
            log "[dry:$DRY_RUN]⚠️ 部署已中断，未完成站点可直接重跑续跑；已完成站点已记录状态。"
            if [[ "$INTERRUPT_SIGNAL" == "TERM" ]]; then
                exit 143
            fi
            exit 130
        fi
        if [ "$FAILED" -gt 0 ] || [[ "$STOP_REASON" == "disk" ]]; then
            log "[dry:$DRY_RUN]⚠️ 有 $FAILED 个操作失败，请检查日志。"
            exit 1
        fi
    }
    end_tasks
    # exit 0
    return 0
}
if [ "$DRY_RUN" == "true" ]; then
    log "⚠️ 模拟运行,请勿将此结果用于生产环境!"
else
    args=(-H "$DB_HOST" -P "$DB_PORT" -u "$DB_USER")
    verbose && args+=(-v)
    declare -p args
    # 检查数据库连通性(如果无法连接,直接停止脚本.);密码通过 MYSQL_PWD 传递
    if [[ -n "$DB_PASSWORD" ]]; then
        MYSQL_PWD="$DB_PASSWORD" check_mysql "${args[@]}" || exit
    else
        check_mysql "${args[@]}" || exit
    fi
fi

start_time=$(date +%s)
main
end_time=$(date +%s)

seconds=$((end_time - start_time))
minutes=$((seconds / 60))
log "总耗时: ${seconds} 秒,合${minutes}分钟"
