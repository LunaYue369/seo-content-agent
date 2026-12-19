"""Puts the repository root on sys.path so tests import modules the way the app does. No fixtures, no network."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
