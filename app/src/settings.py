"""data/settings.json 的读写。"""

import json
import re
from threading import RLock

from . import paths

MEDIA_STORAGE_MODES = ("balanced", "space", "speed")
ROAM_TRIGGERS = ("hover", "visible")

DEFAULTS = {
    "floating_enabled": True,
    "capture_shortcut": "Shift+Alt+C",
    "bridge_key": "",
    "floating_position": [],
    "import_mode": "ask",
    "media_storage_mode": "balanced",
    "media_lossy_enabled": False,
    "theme": "light",
    "roam_home": True,
    "roam_enabled": True,
    "roam_trigger": "hover",
    "roam_animation": True,
    "roam_audio": True,
    "roam_video": True,
    "roam_groups": True,
    "roam_group_loop": True,
    "roam_media_loop": True,
    "roam_muted": False,
    "roam_volume": 100,
    "roam_delay_ms": 0,
    "roam_interval_s": 3,
    "similar_threshold": 8,
    "export_dir": "",
    "export_ask": True,
    "config_dir": "",
}

_cache = None
_write_lock = RLock()


def normalize_capture_shortcut(value):
    """Accept one chord and store the spelling used by the browser key listener."""
    if isinstance(value, str) and len(value) <= 80:
        parts = [part.strip().lower() for part in value.split("+")]
        aliases = {"control": "ctrl", "cmd": "meta", "win": "meta", "option": "alt"}
        parts = [aliases.get(part, part) for part in parts]
        modifiers = [mod for mod in ("ctrl", "shift", "alt", "meta") if mod in parts]
        keys = [part for part in parts if part not in modifiers]
        if modifiers and len(keys) == 1 and len(parts) == len(modifiers) + 1:
            key = keys[0]
            names = ("Space", "Enter", "Tab", "Escape", "Backspace", "Delete", "Insert", "Home", "End",
                     "PageUp", "PageDown", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight")
            named = next((name for name in names if name.lower() == key), None)
            if named:
                return "+".join([mod.title() for mod in modifiers] + [named])
            if re.fullmatch(r"[a-z0-9]|f(?:[1-9]|1[0-2])", key):
                return "+".join([mod.title() for mod in modifiers] + [key.upper()])
    raise ValueError("请输入至少一个修饰键（Ctrl、Shift、Alt 或 Meta）加一个字母、数字、F1–F12 或导航键，例如 Shift+Alt+C")


def _normalize(values) -> dict:
    data = dict(DEFAULTS)
    if not isinstance(values, dict):
        return data
    for key, allowed in (("import_mode", ("ask", "copy", "move")),
                         ("media_storage_mode", MEDIA_STORAGE_MODES),
                         ("roam_trigger", ROAM_TRIGGERS),
                         ("theme", ("light", "dark"))):
        if values.get(key) in allowed:
            data[key] = values[key]
    threshold = values.get("similar_threshold")
    if type(threshold) is int and 0 <= threshold <= 16:
        data["similar_threshold"] = threshold
    for key in ("export_dir", "config_dir"):
        if isinstance(values.get(key), str):
            data[key] = values[key]
    for key in ("media_lossy_enabled", "export_ask", "roam_home", "roam_enabled", "roam_animation", "roam_audio", "roam_video", "roam_groups",
                "roam_group_loop", "roam_media_loop", "roam_muted"):
        if type(values.get(key)) is bool:
            data[key] = values[key]
    for key, low, high in (("roam_volume", 0, 100), ("roam_delay_ms", 0, 5000),
                           ("roam_interval_s", 1, 60)):
        value = values.get(key)
        if type(value) is int and low <= value <= high:
            data[key] = value
    if isinstance(values.get("bridge_key"),str): data["bridge_key"]=values["bridge_key"][:128]
    if type(values.get("floating_enabled")) is bool: data["floating_enabled"]=values["floating_enabled"]
    try:
        data["capture_shortcut"] = normalize_capture_shortcut(values.get("capture_shortcut"))
    except ValueError:
        pass
    pos=values.get("floating_position")
    if isinstance(pos,list) and len(pos)==2 and all(type(v) is int and abs(v)<100000 for v in pos): data["floating_position"]=pos
    return data


def load(force: bool = False) -> dict:
    global _cache
    if _cache is not None and not force:
        return _cache
    data = dict(DEFAULTS)
    try:
        if paths.SETTINGS_PATH.exists():
            with open(paths.SETTINGS_PATH, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            data = _normalize(loaded)
    except (OSError, ValueError):
        pass
    _cache = data
    return data


def save(data: dict) -> None:
    global _cache
    merged = _normalize(data)
    with _write_lock:
        paths.DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = paths.SETTINGS_PATH.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(merged, f, ensure_ascii=False, indent=2)
        tmp.replace(paths.SETTINGS_PATH)
        _cache = merged


def get(key: str, default=None):
    return load().get(key, DEFAULTS.get(key, default))


def update(changes: dict) -> dict:
    with _write_lock:
        save({**load(), **changes})
        return load()


def set(key: str, value) -> None:
    update({key: value})
