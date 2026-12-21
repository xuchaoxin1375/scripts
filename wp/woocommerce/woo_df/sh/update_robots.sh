#!/bin/bash

# 旧脚本：按 /www/wwwroot/robots.txt 整体覆盖各站 robots.txt，不会按站点域名写入 Sitemap。
# 当前标准模板为同目录 robots.txt，服务端解压部署由 deploy_wp_full.sh 的 update_robots_sitemap 更新 Sitemap；
# 运行本脚本会丢失各站已有的 Sitemap 行，请勿用它代替解压部署脚本。

# 源robots.txt文件路径
src_robots="/www/wwwroot/robots.txt"

# 检查源文件是否存在
if [ ! -f "$src_robots" ]; then
  echo "源文件 $src_robots 不存在，请确认路径是否正确。"
  exit 1
fi

# 查找所有子目录中的 robots.txt 文件并替换
find /www/wwwroot/ -type f -name "wordpress/robots.txt" | while read -r file; do
  echo "正在处理: $file"
  cp -f "$src_robots" "$file"
done

echo "所有 robots.txt 文件已更新。"
