"""Test setup: every test run gets its own empty data folder, so nothing touches real data.
Run from server/:  python -m pytest tests -q
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

SERVER = Path(__file__).resolve().parent.parent
os.environ["JARVIS_DATA"] = tempfile.mkdtemp(prefix="jarvis-unit-")
os.environ.setdefault("GEMINI_API_KEY", "test-key-not-real")
sys.path.insert(0, str(SERVER))
Path(os.environ["JARVIS_DATA"]).mkdir(parents=True, exist_ok=True)
