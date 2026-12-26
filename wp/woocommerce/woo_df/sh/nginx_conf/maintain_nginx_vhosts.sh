#!/bin/bash
# /usr/bin/python3
# python3 /www/sh/nginx_conf/maintain_nginx_vhosts.py update -m old >> /var/log/maintain_nginx_vhosts.log 2>&1
set -o pipefail
if python3 /www/sh/nginx_conf/maintain_nginx_vhosts.py update -m old 2>&1 | tee -a /var/log/maintain_nginx_vhosts.log; then
    nginx -t && nginx -s reload
else
    echo "[ERROR]: maintain_nginx_vhosts.py 执行失败，跳过 nginx reload" >&2
    exit 1
fi
