#!/usr/bin/env python3
"""Unified entry point for Art Launch Studio.

Usage:
    python3 studio.py
    python3 studio.py --project my-series
    python3 studio.py --project my-series --page sound
    python3 studio.py --port 8765 --no-open
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from review_server import main  # noqa: E402

if __name__ == "__main__":
    main()
