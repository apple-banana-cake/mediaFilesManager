"""Redirect test data access to a disposable library before app imports."""

import atexit
import os
import shutil
import subprocess
import sys
import tempfile
from functools import cache
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from src import paths, settings

_sandbox = tempfile.TemporaryDirectory(prefix="mfm_tests_")
atexit.register(_sandbox.cleanup)
paths.DATA_DIR = Path(_sandbox.name)
paths.MEDIA_DIR = paths.DATA_DIR / "media"
paths.THUMBS_DIR = paths.DATA_DIR / "thumbs"
paths.DB_PATH = paths.DATA_DIR / "library.db"
paths.SETTINGS_PATH = paths.DATA_DIR / "settings.json"
paths.MEDIA_DIR.mkdir()
paths.THUMBS_DIR.mkdir()
settings._cache = None


@cache
def node_executable():
    """Some version managers leave a node shim on PATH without an active runtime."""
    for directory in dict.fromkeys(os.get_exec_path()):
        candidate = shutil.which("node", path=directory) if directory else None
        if candidate:
            try:
                version = subprocess.run([candidate, "--version"], capture_output=True, timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                continue
            if version.returncode == 0 and version.stdout.startswith(b"v"):
                return candidate
    return None
