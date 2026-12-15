"""支持 ``python -m wp_site_deploy`` 与直接运行本文件。"""

from __future__ import annotations

import sys
from pathlib import Path

if __package__ in (None, ""):
    _PYS_DIR = Path(__file__).resolve().parent.parent
    if str(_PYS_DIR) not in sys.path:
        sys.path.insert(0, str(_PYS_DIR))

from wp_site_deploy.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
