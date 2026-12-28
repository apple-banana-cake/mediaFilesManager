"""Batch validation and bounded reuse of features derived from local JPEG thumbnails."""
import itertools
import math
import os
import stat
import struct
import threading

from PIL import Image

from .. import media_storage, paths
from ..db import ThumbnailCache

_VECTOR = struct.Struct("<50d")
PAGE = 256


def _stamp(info):
    # On Windows fstat and directory metadata disagree about st_ctime after overwrites.
    return info.st_mtime_ns, info.st_size, getattr(info, "st_birthtime_ns", info.st_ctime_ns)


def _regular(info):
    return stat.S_ISREG(info.st_mode) and not (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _decode(path, root):
    from .visual import features

    # Never open a cached path. Recheck the root boundary and file at the point of use.
    target = path.resolve(strict=True)
    if target.parent != root or target != path:
        raise ValueError()
    with target.open("rb") as source:
        info = os.fstat(source.fileno())
        if not _regular(info):
            raise ValueError()
        with Image.open(source, formats=("JPEG",)) as image:
            if max(image.size) > 1024:
                raise ValueError()
            hist, layout, style = features(image)
            pixels = image.resize((24, 24)).convert("RGB").tobytes()
        if _stamp(info) != _stamp(os.fstat(source.fileno())):
            raise ValueError()
    return _stamp(info), _VECTOR.pack(*hist, *layout, *style), pixels


def unpack(data):
    values = _VECTOR.unpack(data)
    if not all(map(math.isfinite, values)) or max(map(abs, values)) > 5:
        raise ValueError()
    return values[:14], values[14:39], values[39:]


class Scan:
    def __init__(self, db, check):
        self.root = paths.THUMBS_DIR.resolve()
        self.check = check
        self.cache = ThumbnailCache(db.path)
        self.stamps = {}

    def __enter__(self):
        # Windows supplies metadata for ordinary files with the directory listing.
        try:
            with os.scandir(self.root) as entries:
                for entry in entries:
                    self.check()
                    number, suffix = os.path.splitext(entry.name)
                    if suffix != ".jpg" or not number.isascii() or not number.isdigit() or len(number) > 19:
                        continue
                    mid = int(number)
                    if entry.name != f"{mid}.jpg":
                        continue
                    try:
                        info = entry.stat(follow_symlinks=False)
                        if _regular(info):
                            self.stamps[mid] = _stamp(info)
                    except OSError:
                        continue
                    if len(self.stamps) >= self.cache.limit:
                        break
        except InterruptedError:
            raise
        except OSError:
            pass  # Individual checks also cover entries beyond the snapshot bound.
        self.cache.__enter__()
        return self

    def __exit__(self, *exc):
        self.cache.close()

    def page(self, rows, column="vector"):
        ids = [row["id"] for row in rows]
        cached = self.cache.fetch(ids, column)
        output, pending = [], []
        for mid in ids:
            self.check()
            path = self.root / f"{mid}.jpg"
            try:
                stamp = self.stamps.get(mid)
                if stamp is None:
                    info = path.lstat()
                    if not _regular(info):
                        raise ValueError()
                    stamp = _stamp(info)
                hit = cached.get(mid)
                if hit and hit[0] == stamp:
                    try:
                        if column == "vector":
                            value = unpack(hit[1])
                        elif column == "pixels" and not isinstance(hit[1], bytes):
                            raise ValueError()
                        else:
                            value = hit[1]
                        output.append(value)
                        continue
                    except (ValueError, TypeError, struct.error):
                        pass
                stamp, vector, pixels = _decode(path, self.root)
                pending.append((mid, *stamp, vector, pixels))
                output.append(unpack(vector) if column == "vector" else pixels)
            except (OSError, ValueError, RuntimeError, Image.DecompressionBombError):
                output.append(None)
        self.cache.save(pending)
        return output

    def batches(self, rows, column="vector"):
        iterator = iter(rows)
        while batch := list(itertools.islice(iterator, PAGE)):
            yield batch, self.page(batch, column)


class BackgroundIndex:
    """Warm the newest thumbnails on startup and after library jobs. Coalesce bursts."""
    def __init__(self, db, gate, busy, diagnostics):
        self.db, self.gate, self.busy, self.diagnostics = db, gate, busy, diagnostics
        self.stop = threading.Event()
        self.pending = threading.Event()
        self.pending.set()
        self.thread = threading.Thread(target=self._run, name="thumbnail-index", daemon=True)
        self.thread.start()

    def close(self):
        self.stop.set()
        self.pending.set()
        self.thread.join()

    def _check(self):
        if self.stop.is_set() or self.busy():
            raise InterruptedError()

    def _run(self):
        media_storage.begin_background_io()
        while self.pending.wait():
            if self.stop.wait(1.5):
                return
            self.pending.clear()
            try:
                self._check()
                with Scan(self.db, self._check) as scan:
                    before, remaining = 2**63 - 1, scan.cache.limit
                    active = set()
                    while remaining and scan.cache.conn is not None:
                        self._check()
                        with self.gate:
                            rows = self.db.visual_index_page(before, min(PAGE, remaining))
                        if not rows:
                            break
                        scan.page(rows, "present")
                        active.update(row["id"] for row in rows)
                        remaining -= len(rows)
                        before = rows[-1]["id"]
                    self._check()
                    scan.cache.discard_removed(active)
            except InterruptedError:
                self.pending.set()
            except Exception as exc:
                self.diagnostics.event("thumbnail.index_failed", "WARNING", error_type=type(exc).__name__)
