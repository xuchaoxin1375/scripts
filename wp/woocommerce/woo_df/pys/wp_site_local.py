#!/usr/bin/env python3
"""本地批量建站阶段入口（跨平台，不依赖 PowerShell）。

用法：
    python wp_site_local.py preflight --table /path/to/table.csv
    python wp_site_local.py build --table /path/to/table.csv
    python wp_site_local.py clean --table /path/to/table.csv --execute
    python wp_site_local.py package --site-dir /path/to/site --mode zstd

完整参数见 ``python wp_site_local.py --help`` 与
``wp_site_deploy/local/README.md``。
"""

from __future__ import annotations

import sys
from pathlib import Path

_PYS_DIR = Path(__file__).resolve().parent
if str(_PYS_DIR) not in sys.path:
    sys.path.insert(0, str(_PYS_DIR))

from wp_site_deploy.local.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
