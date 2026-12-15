#!/usr/bin/env python3
"""Deploy-WpSitesOnline 的 Python 入口（跨平台，不依赖 PowerShell）。

用法：
    python deploy_wpsitesonline.py --help
    python deploy_wpsitesonline.py --server server2 --cf-account account2 \
        --table /path/to/table.conf
    python -m wp_site_deploy --help   # 在 pys 目录下
"""

from __future__ import annotations

import sys
from pathlib import Path

_PYS_DIR = Path(__file__).resolve().parent
if str(_PYS_DIR) not in sys.path:
    sys.path.insert(0, str(_PYS_DIR))

from wp_site_deploy.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
