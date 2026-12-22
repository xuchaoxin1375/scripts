"""本地批量建站阶段（Python 主实现）。

模块职责：
- ``config``：解析本地建站配置、环境变量与 ``deploy_defaults.json`` 的 ``local`` 节；
- ``robots``：按最终域名重写 robots.txt 的三条 Sitemap；
- ``runtime``：命令执行、进程/服务、nginx、hosts 与目录复制；
- ``mysql``：本地 MySQL 导入、导出、URL/标题更新与删库；
- ``build``：本地站点复制、配置、数据库、nginx/hosts 与配套命令生成；
- ``package``：导出数据库并压缩站点包；
- ``cli``：``wp_site_local.py`` 子命令入口。
"""

from __future__ import annotations
