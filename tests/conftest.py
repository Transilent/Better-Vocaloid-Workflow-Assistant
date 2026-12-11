"""Pytest bootstrap and per-test isolation fixtures (zero runtime impact without pytest)."""
from __future__ import annotations

import os
from pathlib import Path
import sys

APP_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = APP_ROOT / "src"

os.environ.setdefault("VWA_TESTING", "1")
os.environ.setdefault("BVWA_TESTING", "1")
os.environ.setdefault("PYTHONUTF8", "1")
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

for entry in (str(APP_ROOT), str(SRC_DIR), str(APP_ROOT / "tools")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

try:
    import pytest
except ImportError:
    pytest = None

if pytest is not None:

    @pytest.fixture(autouse=True)
    def _vwa_isolated_env(monkeypatch, tmp_path: Path):
        """Isolate environment variables and scratch directories for each pytest test."""
        temp_dir = tmp_path / "temp"
        temp_dir.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv("VWA_TESTING", "1")
        monkeypatch.setenv("BVWA_TESTING", "1")
        monkeypatch.setenv("TEMP", str(temp_dir))
        monkeypatch.setenv("TMP", str(temp_dir))
        monkeypatch.setenv("NUMBA_CACHE_DIR", str(tmp_path / "numba-cache"))
        monkeypatch.setenv("VWA_CAS_CACHE_DIR", str(tmp_path / "cas-cache"))
        return tmp_path
