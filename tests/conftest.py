"""Ensure Bella package root is on sys.path during pytest discovery."""

from __future__ import annotations

import sys
from pathlib import Path

BELLA_ROOT = Path(__file__).resolve().parent.parent
if str(BELLA_ROOT) not in sys.path:
    sys.path.insert(0, str(BELLA_ROOT))
