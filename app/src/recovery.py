"""Keep restorable library metadata while Qt delegates trashing to the OS."""

import json
import stat
from collections import OrderedDict

from PySide6.QtCore import QFile

from . import paths


def file_identity(target):
    info = target.stat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("目标不是媒体文件")
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]


def remove_to_archive(database, media_id, trash_file=False):
    row = database.get_media(media_id)
    if row is None:
        raise ValueError("媒体不存在")
    identity = None
    if trash_file:
        target = paths.from_rel(row["rel_path"])
        target.resolve().relative_to(paths.MEDIA_DIR.resolve())
        identity = file_identity(target)
    archive_id = database.prepare_archive(media_id, trash_file, trash_identity=identity)
    if trash_file:
        try:
            file = QFile(str(target))
            if not file.moveToTrash():
                raise OSError(file.errorString() or "系统回收站不可用，已保留原文件及记录")
        except Exception:
            database.discard_archive(archive_id)
            raise
    # If removing metadata fails after the OS operation, the archive remains.
    try:
        database.delete_media(media_id)
    except Exception:
        if not trash_file and database.get_media(media_id) is not None:
            database.discard_archive(archive_id)
        raise
    return archive_id


class ReturnedTrash:
    def __init__(self):
        self.cursor = 0
        self.mismatches = OrderedDict()

    def reconcile(self, db, mutations, stopped, restored):
        candidates = db.trash_candidates(self.cursor, 64)
        for row in candidates:
            if stopped.is_set():
                return
            self.cursor = row["id"]
            try:
                source = paths.from_rel(row["rel_path"]).resolve()
                if not source.is_relative_to(paths.MEDIA_DIR.resolve()):
                    continue
                identity = file_identity(source)
                original = json.loads(row["identity"]) if row["identity"] else None
                if not (identity[1] and identity == original):
                    if not row["digest"] or (row["size"] is not None and identity[2] != row["size"]):
                        continue
                    stamp = (identity, row["digest"])
                    if self.mismatches.get(row["id"]) == stamp:
                        continue
                    if paths.sha256_prefix(source, 64, stopped) != row["digest"]:
                        self.mismatches[row["id"]] = stamp
                        if len(self.mismatches) > 128:
                            self.mismatches.popitem(last=False)
                        continue
                while not mutations.acquire(timeout=.2):
                    if stopped.is_set():
                        return
                try:
                    if stopped.is_set():
                        return
                    if paths.from_rel(row["rel_path"]).resolve() != source or file_identity(source) != identity:
                        continue
                    db.restore_archive(row["id"])
                    restored()
                finally:
                    mutations.release()
            except (OSError, ValueError):
                continue
        if len(candidates) < 64:
            self.cursor = 0
