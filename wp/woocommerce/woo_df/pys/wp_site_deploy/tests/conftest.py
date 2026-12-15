from __future__ import annotations

import sys
from pathlib import Path

PYS_DIR = Path(__file__).resolve().parents[2]
if str(PYS_DIR) not in sys.path:
    sys.path.insert(0, str(PYS_DIR))
