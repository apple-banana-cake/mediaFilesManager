"""按标签把媒体文件打包为 ZIP 压缩包。"""

import threading
import zipfile
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from . import paths
from .group_files import GROUPS_DIR_NAME, STANDALONE_TYPES


def download_name(row, path):
    name = row["original_name"] or path.name
    if row["lossy_sha256"] and path.suffix.lower() in (".webp", ".avif"):
        return str(Path(name).with_suffix(path.suffix))
    return name


def _unique_name(name, used) -> str:
    name = paths.sanitize_filename(str(name or "file")) or "file"
    base = name.split(".", 1)[0].rstrip().upper()
    if base in ("CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$") or (
            len(base) == 4 and base[:3] in ("COM", "LPT") and base[3] in "123456789¹²³"):
        name = "_" + name
    suffix = Path(name).suffix
    if len(suffix.encode("utf-16-le")) > 128:
        suffix = ""
    stem = name[:-len(suffix)] if suffix else name
    key = name.casefold()
    index = used.get(key, 0) + 1
    while True:
        ending = (f" ({index})" if index > 1 else "") + suffix
        budget = 510 - len(ending.encode("utf-16-le"))
        prefix = stem.encode("utf-16-le")[:budget].decode("utf-16-le", errors="ignore").rstrip(". ")
        candidate = (prefix or "file") + ending
        if candidate.casefold() not in used:
            break
        index += 1
    used[key] = index
    used.setdefault(candidate.casefold(), 1)
    return candidate


def export_media_zip(database, tag_ids, zip_path, progress_cb=None,
                     cancel_event=None) -> dict:
    """把带有任一选中标签的媒体打包到 zip_path，返回统计信息。"""
    tag_set = set(tag_ids)
    rows = database.list_media_raw(tag_ids=list(tag_set), tag_mode="any")
    expanded = []
    seen = set()
    folders = {}
    root_names = {}
    group_names = {}
    member_names = {}
    type_names = {}
    empty_groups = []

    def folder_for(group_id):
        if group_id not in folders:
            group = database.get_media(group_id)
            label = database.group_folder_name(group_id) or group['alias'] or group['original_name']
            root_names[GROUPS_DIR_NAME.casefold()] = 1
            folders[group_id] = GROUPS_DIR_NAME + '/' + _unique_name(label, group_names)
            member_names[group_id] = {}
        return folders[group_id]

    for row in rows:
        if row["media_type"] == "group":
            folder = folder_for(row['id'])
            members = database.get_group_items(row["id"])
            if not members:
                empty_groups.append(folder + '/')
            chosen = members
            if tag_set:
                group_only = tag_set & database.get_tag_ids_for_media(row["id"])
                matched = []
                for member in members:
                    member_tags = database.get_tag_ids_for_media(member["id"])
                    group_only.difference_update(member_tags)
                    if tag_set & member_tags:
                        matched.append(member)
                # A selected tag on the group alone expands to all its members.
                if not group_only:
                    chosen = matched
        else:
            chosen = [row]
        for member in chosen:
            if member["id"] in seen:
                continue
            seen.add(member["id"])
            expanded.append(member)
    files = []
    missing = 0
    for row in expanded:
        path = paths.from_rel(row['rel_path']).resolve()
        if not path.is_relative_to(paths.MEDIA_DIR.resolve()):
            raise ValueError('导出文件超出媒体目录')
        if row['group_id']:
            folder_for(row['group_id'])
        if path.is_file():
            files.append((row, path))
            if not row['group_id'] and row['media_type'] in STANDALONE_TYPES:
                root_names[row['media_type']] = 1
                type_names.setdefault(row['media_type'], {})
        else:
            missing += 1

    zip_path = Path(zip_path)
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = zip_path.parent / (zip_path.name + ".tmp")
    done = 0
    total = len(files)
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
            for folder in empty_groups:
                zf.writestr(folder, b'')
            for row, path in files:
                if cancel_event is not None and cancel_event.is_set():
                    raise RuntimeError("已取消")
                group_id = row['group_id']
                if group_id:
                    folder, used = folders[group_id], member_names[group_id]
                elif row['media_type'] in STANDALONE_TYPES:
                    folder, used = row['media_type'], type_names[row['media_type']]
                else:
                    folder, used = '', root_names
                name = _unique_name(download_name(row, path), used)
                if folder:
                    name = folder + '/' + name
                zf.write(path, name)
                done += 1
                if progress_cb:
                    progress_cb(done, total, name)
        tmp.replace(zip_path)
    finally:
        tmp.unlink(missing_ok=True)
    return {"path": str(zip_path), "count": len(files), "missing": missing}


class MediaExportWorker(QObject):
    progress = Signal(int, int, str)
    finished = Signal(dict)
    error = Signal(str)

    def __init__(self, database, tag_ids, zip_path):
        super().__init__()
        self.db = database
        self.tag_ids = list(tag_ids)
        self.zip_path = Path(zip_path)
        self._cancel = threading.Event()

    def cancel(self):
        self._cancel.set()

    def run(self):
        try:
            result = export_media_zip(
                self.db, self.tag_ids, self.zip_path,
                progress_cb=lambda d, t, n: self.progress.emit(d, t, n),
                cancel_event=self._cancel,
            )
            self.finished.emit(result)
        except Exception as exc:
            self.error.emit(str(exc))


def export_metadata_json(database, target):
    """Export readable catalog metadata using Qt's atomic save-file API."""
    import json
    from PySide6.QtCore import QSaveFile, QIODevice
    content = json.dumps(database.metadata_snapshot(), ensure_ascii=False, indent=2).encode("utf-8")
    output = QSaveFile(str(target))
    if not output.open(QIODevice.WriteOnly):
        raise OSError(output.errorString())
    if output.write(content) != len(content) or not output.commit():
        raise OSError(output.errorString())
    return {"path": str(target)}
