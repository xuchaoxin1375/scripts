#!/usr/bin/env bash
set -euo pipefail

# 批量更新现有站点的 robots.txt。
# 支持两种模式：
# - template（默认）：用标准模板生成 robots.txt 并覆盖，按站点域名追加三条 Sitemap；
# - sitemap：保留现有规则，仅移除旧 Sitemap 行并按站点域名追加三条 Sitemap。
# 默认只预览；写入需显式传入 --apply，且写入前先备份旧文件。
# 扫描起点由 --root 指定，最大扫描深度由 --depth 指定（默认 4）。

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
readonly SCRIPT_DIR
readonly DEFAULT_ROOT="/www/wwwroot"
readonly DEFAULT_TEMPLATE="$SCRIPT_DIR/robots.txt"
WORK_DIR=""
BACKUP_DIR=""

declare -A DOMAIN_MAP=()

log() {
    printf '[%s] INFO:  %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*"
}

warn() {
    printf '[%s] WARN:  %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >&2
}

die() {
    printf '[%s] ERROR: %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >&2
    exit 1
}

cleanup() {
    if [[ -n "$WORK_DIR" && -d "$WORK_DIR" ]]; then
        rm -rf "$WORK_DIR"
    fi
}
trap cleanup EXIT

usage() {
    cat <<EOF
用法: $(basename "$0") [选项]

将 robots.txt 模板或现有站点的 Sitemap 行批量同步到现有站点（默认只预览，不写入）：

工作模式:
  template                从模板生成 robots.txt 并覆盖原文件，再按站点域名追加三条 Sitemap（默认）
  sitemap                 保留现有 robots.txt 其余规则，仅移除旧 Sitemap 行并追加三条 Sitemap

扫描规则:
- 在 --root 下最多向下 --depth 层查找文件名为 robots.txt 的文件；
- 站点域名默认取 robots.txt 所在目录名，无效时回退取上一级目录名，可用 --domain-map 覆盖；
- 默认 dry-run；写入需要显式 --apply，写入前先备份旧文件。

选项:
  --apply                 执行写入；不加时只预览将变更的站点
  --mode MODE             工作模式: template（默认）或 sitemap
  --root DIR              扫描起点目录（默认: /www/wwwroot）
  --depth N               最大扫描深度（默认: 4；在 --root 下最多向下 N 层查找 robots.txt）
  --template PATH         robots 模板路径，仅 template 模式使用（默认: 同目录 robots.txt）
  --backup-dir DIR        备份根目录（默认: 系统临时目录下 robots_backup_<时间>）
  --domain-map FILE       域名映射表，每行 "<robots所在目录> <domain>"，用于覆盖按路径推导的域名
  -h, --help              显示本帮助

前置条件:
  - template 模式的模板必须是纯 ASCII 英文，且不包含 Sitemap 行；
  - 目标 robots.txt 相对 --root 的深度不超过 --depth，路径不以 wordpress/ 结尾时同样会处理；
  - --apply 会覆盖目标 robots.txt，写入前将原文件备份到 --backup-dir。

示例:
  $(basename "$0") --root /www/wwwroot
  $(basename "$0") --mode sitemap --root /www/wwwroot --apply
  $(basename "$0") --root /www/wwwroot/zjh --depth 3 --apply
  $(basename "$0") --root /www/wwwroot --apply --backup-dir /path/to/backup
  $(basename "$0") --root /www/wwwroot --domain-map /path/to/domain-map.txt --apply
EOF
}

normalize_domain() {
    local domain="$1"
    domain="${domain,,}"
    domain="${domain#http://}"
    domain="${domain#https://}"
    domain="${domain%%/*}"
    domain="${domain%%\?*}"
    domain="${domain%%#*}"
    domain="${domain#www.}"
    domain="${domain%.}"
    if [[ -z "$domain" || ! "$domain" =~ ^[a-z0-9.-]+$ || "$domain" != *.* || "$domain" == *..* ]]; then
        return 1
    fi
    printf '%s' "$domain"
}

derive_domain_from_path() {
    local site_root="$1"
    local candidate normalized
    for candidate in "$(basename "$site_root")" "$(basename "$(dirname "$site_root")")"; do
        if normalized=$(normalize_domain "$candidate"); then
            printf '%s' "$normalized"
            return 0
        fi
    done
    return 1
}

validate_template() {
    local template="$1"
    local non_ascii
    [[ -f "$template" ]] || die "模板文件不存在: $template"
    [[ -s "$template" ]] || die "模板文件为空: $template"
    non_ascii=$(LC_ALL=C tr -d '\011\012\015\040-\176' <"$template" | wc -c | tr -d ' ')
    if [[ "$non_ascii" -ne 0 ]]; then
        die "模板包含非 ASCII 字符，请先修正: $template"
    fi
    if LC_ALL=C grep -qiE '^[[:space:]]*Sitemap[[:space:]]*:' "$template"; then
        die "模板不应包含 Sitemap 行（Sitemap 会按站点域名生成）: $template"
    fi
}

load_domain_map() {
    local map_file="$1"
    local line key value
    [[ -f "$map_file" ]] || die "域名映射表不存在: $map_file"
    while IFS= read -r line || [[ -n "$line" ]]; do
        line="${line%$'\r'}"
        [[ -z "$line" || "$line" =~ ^[[:space:]]*# ]] && continue
        read -r key value _ <<<"$line"
        if [[ -z "${key:-}" || -z "${value:-}" ]]; then
            die "域名映射表行格式错误（应为 \"<site-root> <domain>\"）: $line"
        fi
        local normalized
        normalized=$(normalize_domain "$value") || die "域名映射表中的域名无效: $value"
        DOMAIN_MAP["${key%/}"]="$normalized"
    done <"$map_file"
}

append_sitemap_lines() {
    local output="$1"
    local domain="$2"
    local site_url="https://www.${domain}"
    if [[ -s "$output" ]]; then
        printf '\n' >>"$output"
    fi
    printf 'Sitemap: %s/sitemap_index.xml\nSitemap: %s/sitemap_more.xml\nSitemap: %s/sitemap_new.xml\n' \
        "$site_url" "$site_url" "$site_url" >>"$output"
}

render_robots() {
    local template="$1"
    local domain="$2"
    local output="$3"
    awk '
        {
            sub(/\r$/, "")
            if (tolower($0) ~ /^[[:space:]]*sitemap[[:space:]]*:/) next
            lines[++n] = $0
        }
        END {
            while (n > 0 && lines[n] ~ /^[[:space:]]*$/) n--
            for (i = 1; i <= n; i++) print lines[i]
        }
    ' "$template" >"$output"
    append_sitemap_lines "$output" "$domain"
}

render_sitemap_only() {
    local source="$1"
    local domain="$2"
    local output="$3"
    LC_ALL=C awk '
        {
            line = $0
            sub(/\r$/, "", line)
            if (line ~ /^[[:space:]]*[Ss][Ii][Tt][Ee][Mm][Aa][Pp][[:space:]]*:/) next
            lines[++n] = line
        }
        END {
            while (n > 0 && lines[n] ~ /^[[:space:]]*$/) n--
            for (i = 1; i <= n; i++) print lines[i]
        }
    ' "$source" >"$output"
    append_sitemap_lines "$output" "$domain"
}

main() {
    local apply=false
    local mode="template"
    local root="$DEFAULT_ROOT"
    local depth=4
    local template="$DEFAULT_TEMPLATE"
    local backup_dir=""
    local domain_map=""

    while [[ $# -gt 0 ]]; do
        case "$1" in
            --apply)
                apply=true
                shift
                ;;
            --mode)
                [[ $# -ge 2 ]] || die "--mode 需要一个参数"
                case "$2" in
                    template | sitemap)
                        mode="$2"
                        ;;
                    *)
                        die "无效模式: $2（可选 template、sitemap）"
                        ;;
                esac
                shift 2
                ;;
            --root)
                [[ $# -ge 2 ]] || die "--root 需要一个目录参数"
                root="$2"
                shift 2
                ;;
            --depth)
                [[ $# -ge 2 ]] || die "--depth 需要一个正整数参数"
                if [[ ! "$2" =~ ^[1-9][0-9]*$ ]]; then
                    die "--depth 需要正整数: $2"
                fi
                depth="$2"
                shift 2
                ;;
            --template)
                [[ $# -ge 2 ]] || die "--template 需要一个文件路径参数"
                template="$2"
                shift 2
                ;;
            --backup-dir)
                [[ $# -ge 2 ]] || die "--backup-dir 需要一个目录参数"
                backup_dir="$2"
                shift 2
                ;;
            --domain-map)
                [[ $# -ge 2 ]] || die "--domain-map 需要一个文件路径参数"
                domain_map="$2"
                shift 2
                ;;
            -h | --help)
                usage
                exit 0
                ;;
            *)
                die "未知参数: $1（使用 --help 查看用法）"
                ;;
        esac
    done

    [[ -d "$root" ]] || die "扫描起点目录不存在: $root"
    root="${root%/}"
    if [[ "$mode" == "template" ]]; then
        validate_template "$template"
    fi
    if [[ -n "$domain_map" ]]; then
        load_domain_map "$domain_map"
    fi

    WORK_DIR=$(mktemp -d)
    local targets_file="$WORK_DIR/targets"
    find "$root" -maxdepth "$depth" -type f -name 'robots.txt' -print0 >"$targets_file" ||
        die "扫描站点 robots.txt 失败: $root"
    if [[ ! -s "$targets_file" ]]; then
        die "未找到任何目标文件: $root 下最大深度 $depth 的 robots.txt"
    fi

    if [[ "$apply" == true ]]; then
        if [[ -z "$backup_dir" ]]; then
            backup_dir="${TMPDIR:-/tmp}/robots_backup_$(date '+%Y%m%d-%H%M%S')"
        fi
        BACKUP_DIR="${backup_dir%/}"
        case "$BACKUP_DIR/" in
            "$root"/*)
                warn "备份目录位于站点根目录内，备份文件可能被 Web 访问: $BACKUP_DIR"
                ;;
        esac
        log "写入模式（$mode）：变更文件将备份到 $BACKUP_DIR"
    else
        log "预览模式（$mode）：不写入任何文件；加 --apply 才会执行写入"
    fi

    local total=0
    local changed=0
    local skipped=0
    local failed=0
    local robots_file site_root normalized rendered_key backup_path tmp_target

    while IFS= read -r -d '' robots_file; do
        total=$((total + 1))
        site_root=$(dirname "$robots_file")
        rendered_key="${site_root%/}"

        if [[ -n "${DOMAIN_MAP[$rendered_key]:-}" ]]; then
            normalized="${DOMAIN_MAP[$rendered_key]}"
        else
            if ! normalized=$(derive_domain_from_path "$site_root"); then
                warn "无法从路径推导有效域名，请使用 --domain-map 指定: $robots_file"
                failed=$((failed + 1))
                continue
            fi
        fi

        local rendered
        rendered=$(mktemp "$WORK_DIR/rendered.XXXXXX")
        if [[ "$mode" == "template" ]]; then
            if ! render_robots "$template" "$normalized" "$rendered"; then
                warn "生成 robots.txt 失败: $robots_file"
                failed=$((failed + 1))
                continue
            fi
        else
            if ! render_sitemap_only "$robots_file" "$normalized" "$rendered"; then
                warn "重写 Sitemap 行失败: $robots_file"
                failed=$((failed + 1))
                continue
            fi
        fi

        if [[ -f "$robots_file" ]] && cmp -s "$rendered" "$robots_file"; then
            skipped=$((skipped + 1))
            log "无需变更: $robots_file (domain=$normalized)"
            continue
        fi

        if [[ "$apply" != true ]]; then
            changed=$((changed + 1))
            log "[DRY-RUN] 将更新: $robots_file (domain=$normalized)"
            continue
        fi

        backup_path="$BACKUP_DIR/${robots_file#"$root"/}"
        if ! mkdir -p "$(dirname "$backup_path")" || ! cp -p "$robots_file" "$backup_path"; then
            warn "备份原 robots.txt 失败，跳过写入: $robots_file -> $backup_path"
            failed=$((failed + 1))
            continue
        fi

        tmp_target=$(mktemp "$(dirname "$robots_file")/.robots.txt.XXXXXX")
        if ! cat "$rendered" >"$tmp_target"; then
            rm -f "$tmp_target"
            warn "写入临时 robots.txt 失败: $robots_file"
            failed=$((failed + 1))
            continue
        fi
        chmod --reference="$robots_file" "$tmp_target" 2>/dev/null || true
        chown --reference="$robots_file" "$tmp_target" 2>/dev/null || true
        if ! mv -f "$tmp_target" "$robots_file"; then
            rm -f "$tmp_target"
            warn "替换 robots.txt 失败: $robots_file"
            failed=$((failed + 1))
            continue
        fi
        changed=$((changed + 1))
        log "已更新: $robots_file (domain=$normalized, backup=$backup_path)"
    done <"$targets_file"

    if [[ "$apply" == true ]]; then
        log "完成：扫描 $total 个文件，更新 $changed，未变更 $skipped，失败 $failed"
    else
        log "预览完成：扫描 $total 个文件，待更新 $changed，未变更 $skipped，失败 $failed"
        if [[ "$changed" -gt 0 ]]; then
            log "确认无误后加 --apply 执行写入。"
        fi
    fi
    if [[ "$failed" -gt 0 ]]; then
        return 1
    fi
    return 0
}

main "$@"
