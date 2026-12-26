#!/bin/bash
# update_cf_ip_configs.sh
# 适用于定时任务中自动更新CF IP列表的脚本.
# 生成`cf-realip.conf`配置文件.可以通过命令行选项指定保存位置,默认保存到`/www/server/nginx/conf/cf-realip.conf`(宝塔用户的默认路径).
# 其他情况(非宝塔环境,例如轻量的vps环境),可以指定保存到其他路径,例如ubuntu(debian)系统,可以放到`/etc/nginx/conf.d/cf-realip.conf`中.
set -e
# 参数解析
usage="
拉取Cloudflare IP列表并生成Nginx配置文件
Usage:
  $(basename "$0") [options]
Options:
  -h, --help      显示帮助信息
  -s, --save-dir <dir|file>  指定保存目录或 cf-realip.conf 文件路径 (默认: /www/server/nginx/conf)
  -n, --no-reload-nginx  更新cf的ip列表配置后不主动重载nginx
"
reload_nginx=true
# === 可配置保存路径 ===
# SAVE_DIR="/etc/nginx/conf.d"   # 可根据需要修改
SAVE_DIR="/www/server/nginx/conf" # 保存路径
# 获取命令行参数
args_pos=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    -h | --help)
      echo "$usage"
      exit 0
      ;;
    -s | --save-dir)
      if [[ -z "$2" ]]; then
        echo "[ERROR]: -s/--save-dir 需要参数" >&2
        exit 2
      fi
      SAVE_DIR="$2"
      shift
      ;;
    -n | --no-reload-nginx)
      reload_nginx=false
      ;;
    --)
      shift
      break
      ;;
    -?*)
      echo "Unknown option: " >&2
      echo "$usage"
      exit 2
      ;;
    *)
      args_pos+=("$1")
      ;;
  esac
  shift
done
set -- "${args_pos[@]}"
# 参数解析并调整完毕
# -s 兼容传入目录或以 .conf 结尾的目标文件路径（文档中的 cron 示例使用文件路径）
if [[ "$SAVE_DIR" == *.conf ]]; then
  CF_REALIP_CONF="$SAVE_DIR"
  SAVE_DIR="$(dirname "$SAVE_DIR")"
else
  CF_REALIP_CONF="$SAVE_DIR/cf-realip.conf"
fi
# 如果路径不存在,则创建此目录
if [ ! -d "$SAVE_DIR" ]; then
  mkdir -p "$SAVE_DIR"
fi
CF_IPV4_FILE="$SAVE_DIR/cf-ips-v4.txt"
CF_IPV6_FILE="$SAVE_DIR/cf-ips-v6.txt"

TMP_DIR=$(mktemp -d "${SAVE_DIR%/}/.cf-ip.XXXXXX") || {
  echo "[ERROR]: 无法创建临时目录: $SAVE_DIR" >&2
  exit 1
}
cleanup() {
  rm -rf "$TMP_DIR"
}
trap cleanup EXIT
TMP_V4="$TMP_DIR/ips-v4.txt"
TMP_V6="$TMP_DIR/ips-v6.txt"
TMP_CONF="$TMP_DIR/cf-realip.conf"

# 先下载到临时文件并校验，避免失败时覆盖已有配置
curl -fsSL --connect-timeout 10 --max-time 30 https://www.cloudflare.com/ips-v4 -o "$TMP_V4"
curl -fsSL --connect-timeout 10 --max-time 30 https://www.cloudflare.com/ips-v6 -o "$TMP_V6"
sed -i 's/\r$//' "$TMP_V4" "$TMP_V6"
if [[ ! -s "$TMP_V4" || ! -s "$TMP_V6" ]] \
  || grep -Evq '^([0-9]{1,3}\.){3}[0-9]{1,3}/[0-9]{1,2}$' "$TMP_V4" \
  || grep -Evq '^[0-9A-Fa-f:]+/[0-9]{1,3}$' "$TMP_V6"; then
  echo "[ERROR]: Cloudflare IP 列表为空或格式异常，保留现有配置" >&2
  exit 1
fi

# 生成 Nginx 配置(读取校验后的 Cloudflare IP 列表)
{
  echo "# Cloudflare IPs [update at $(date +"%Y-%m-%d %H:%M:%S %Z")]"

  echo "# Cloudflare IPv4"
  while IFS= read -r ip; do
    echo "set_real_ip_from $ip;"
  done < "$TMP_V4"

  echo "# Cloudflare IPv6"
  while IFS= read -r ip; do
    echo "set_real_ip_from $ip;"
  done < "$TMP_V6"
  echo "# 末尾nginx配置行:real_ip_header语句."
  echo "real_ip_header CF-Connecting-IP;"

} > "$TMP_CONF"

BACKUP_CONF=""
if [[ -f "$CF_REALIP_CONF" ]]; then
  BACKUP_CONF="$TMP_DIR/cf-realip.conf.prev"
  cp -p "$CF_REALIP_CONF" "$BACKUP_CONF"
fi

mv -f "$TMP_V4" "$CF_IPV4_FILE"
mv -f "$TMP_V6" "$CF_IPV6_FILE"
mv -f "$TMP_CONF" "$CF_REALIP_CONF"
echo "[INFO]:Cloudflare IPs have been updated."
# 检查配置 & 重载 Nginx
if [[ $reload_nginx == true ]]; then
  # nginx -t && systemctl reload nginx
  if command -v nginx > /dev/null; then
    echo "Nginx is installed. Reloading nginx config."
    if ! nginx -t; then
      if [[ -n "$BACKUP_CONF" ]]; then
        cp -p "$BACKUP_CONF" "$CF_REALIP_CONF"
      else
        rm -f "$CF_REALIP_CONF"
      fi
      echo "[ERROR]: nginx -t 失败，已恢复原有 cf-realip.conf" >&2
      exit 1
    fi
    nginx -s reload
  else
    echo "Nginx is not installed. Skipping nginx -t and nginx -s reload." >&2
  fi
  echo "Nginx configuration has been reloaded."
else
  echo "Please reload nginx configuration to make the changes take effect.(nginx -t && nginx -s reload)"
fi
