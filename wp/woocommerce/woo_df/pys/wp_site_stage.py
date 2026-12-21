#!/usr/bin/env python3
"""批量建站独立阶段入口（跨平台，Python）。

用法：
    python wp_site_stage.py --help
    python wp_site_stage.py ns --ns-table /path/to/domains_nameservers.csv
    python wp_site_stage.py activation --table /path/to/sites.csv
    python wp_site_stage.py cf-zone-dns --server server2 --table /path/to/sites.csv

完整阶段说明见 ``wp_site_deploy/README.md`` 与
``../Readme@批量建站总览@域名商与阶段独立执行.md``。
"""

from __future__ import annotations

import sys
from pathlib import Path

_PYS_DIR = Path(__file__).resolve().parent
if str(_PYS_DIR) not in sys.path:
    sys.path.insert(0, str(_PYS_DIR))

from wp_site_deploy.stage_cli import main

if __name__ == "__main__":
    raise SystemExit(main())
