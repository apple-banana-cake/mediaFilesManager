"""统一的路径计算。所有路径以程序所在目录为基准，保证便携性。"""

import hashlib
import os
import shutil
import sys
from pathlib import Path


def _app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


APP_DIR = _app_dir()
APP_ICON = Path(__file__).resolve().parent / "web/static/app-icon.svg"
BASE_DIR = APP_DIR.parent

DATA_DIR = BASE_DIR / "data"
MEDIA_DIR = DATA_DIR / "media"
THUMBS_DIR = DATA_DIR / "thumbs"
DB_PATH = DATA_DIR / "library.db"
SETTINGS_PATH = DATA_DIR / "settings.json"
BIN_DIR = APP_DIR / "bin"


def library_id(db_path: Path) -> str:
    """Identify this portable library without sending its local path to clients."""
    canonical = os.path.normcase(db_path.resolve())
    return hashlib.sha256(os.fsencode(canonical)).hexdigest()


def ensure_dirs() -> None:
    for d in (DATA_DIR, MEDIA_DIR, THUMBS_DIR, BIN_DIR):
        d.mkdir(parents=True, exist_ok=True)


def to_rel(path: Path) -> str:
    return path.resolve().relative_to(DATA_DIR.resolve()).as_posix()


def from_rel(rel: str) -> Path:
    return DATA_DIR / Path(rel)


def find_tool(name: str):
    exe = f"{name}.exe" if sys.platform == "win32" else name
    candidate = BIN_DIR / exe
    if candidate.exists():
        return str(candidate)
    return shutil.which(name)


_INVALID_FILENAME_CHARS = '<>:"/\\|?*'


def sha256_prefix(path, length: int = 16, cancel_event=None) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("已取消内容指纹计算")
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()[:length]


def sanitize_filename(name: str) -> str:
    if not name:
        return ""
    cleaned = str(name).strip()
    for char in _INVALID_FILENAME_CHARS:
        cleaned = cleaned.replace(char, "_")
    cleaned = "".join(c for c in cleaned if ord(c) >= 32)
    cleaned = cleaned.strip().rstrip(". ")
    if cleaned in (".", ".."):
        return ""
    return cleaned
