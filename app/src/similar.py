"""相似图片检测：按 pHash 汉明距离查找相连的图片。"""

import threading

from PySide6.QtCore import QObject, Signal


def hamming(a: int, b: int) -> int:
    return (a ^ b).bit_count()


def phash_to_int(value):
    try:
        return int(value, 16)
    except (TypeError, ValueError):
        return None


def find_groups(media_rows, threshold: int, progress_cb=None,
                cancel_event=None):
    """media_rows: 含 id/phash 的行；返回 [[row, ...], ...]，组内 >= 2 张。"""
    entries = []
    for row in media_rows:
        if cancel_event is not None and cancel_event.is_set():
            return []
        value = phash_to_int(row["phash"])
        if value is not None:
            entries.append((row, value))
    if len(entries) < 2:
        return []

    threshold = max(0, min(64, int(threshold)))
    remaining = {value for _, value in entries}
    total = len(remaining)
    bands = []
    width = 64 // (threshold + 1)
    if threshold and width >= 7 and min(remaining) >= 0:
        # At most threshold differing bits leave at least one of these
        # disjoint bands unchanged. Full distances still decide every match.
        for index in range(threshold + 1):
            if cancel_event is not None and cancel_event.is_set():
                return []
            mask = ((1 << width) - 1) << (index * width)
            buckets = {}
            for value in remaining:
                buckets.setdefault(value & mask, []).append(value)
            bands.append((mask, buckets))

    component = {}
    while remaining:
        root = remaining.pop()
        pending = [root]
        while pending:
            if cancel_event is not None and cancel_event.is_set():
                return []
            value = pending.pop()
            component[value] = root
            if progress_cb and len(component) % 64 == 1:
                progress_cb(len(component) - 1, total)
            if not remaining or not threshold:
                continue
            if bands:
                candidates = set()
                for mask, buckets in bands:
                    candidates.update(buckets[value & mask])
                candidates.intersection_update(remaining)
            else:
                # For wide radii the short bands would admit most other hashes.
                candidates = remaining
            neighbors = [other for other in candidates if hamming(value, other) <= threshold]
            remaining.difference_update(neighbors)
            pending.extend(neighbors)

    if cancel_event is not None and cancel_event.is_set():
        return []
    groups = {}
    for row, value in entries:
        groups.setdefault(component[value], []).append(row)
    result = [group for group in groups.values() if len(group) >= 2]
    result.sort(key=lambda g: (-len(g), g[0]["id"]))
    if progress_cb:
        progress_cb(total, total)
    return result


class SimilarWorker(QObject):
    progress = Signal(int)
    finished = Signal(list)
    error = Signal(str)

    def __init__(self, database, threshold=8):
        super().__init__()
        self.database = database
        self.threshold = threshold
        self._cancel = threading.Event()

    def cancel(self):
        self._cancel.set()

    def run(self):
        try:
            rows = self.database.list_images_with_phash()
            self.progress.emit(0)
            groups = find_groups(
                rows, self.threshold,
                progress_cb=lambda d, t: self.progress.emit(
                    int(d * 100 / t) if t else 100
                ),
                cancel_event=self._cancel,
            )
            if not self._cancel.is_set():
                self.finished.emit(groups)
        except Exception as exc:
            self.error.emit(str(exc))
