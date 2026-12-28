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


def _batch_components(values, threshold, progress, cancel):
    """Connect all edges within the radius in bounded upper-triangular tiles."""
    try:
        import numpy as np
    except ImportError:
        return None
    if not hasattr(np, "bitwise_count"):
        return None
    hashes = np.asarray(values, dtype=np.uint64)
    n = len(values)
    parent = list(range(n))

    def root(k):
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k

    for start in range(0, n, 48):
        if progress:
            progress(start, n)
        block = hashes[start:start+48, None]
        for offset in range(start, n, 8192):
            if cancel is not None and cancel.is_set():
                return {}
            close = np.bitwise_count(block ^ hashes[None, offset:offset+8192]) <= threshold
            # Near-identical libraries are faster with the traversal below:
            # once it discovers a component it stops comparing assigned nodes.
            if close.size >= 8192 and np.count_nonzero(close) > close.size // 8:
                return None
            for i, line in enumerate(close, start):
                left = root(i)
                for col in np.flatnonzero(line):
                    j = offset + int(col)
                    if j > i:
                        right = root(j)
                        if left != right:
                            parent[right] = left
    return {value: root(i) for i, value in enumerate(values)}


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
    # Small radii are cheaper with sparse buckets. Avoid converting invalid
    # historical values or dropping them from the compatibility path.
    component = None
    if total >= 512 and 8 <= threshold <= 16 and min(remaining) >= 0 and max(remaining) < 1 << 64:
        component = _batch_components(list(remaining), threshold, progress_cb, cancel_event)
    if component is None:
        component = _sparse_components(remaining, threshold, progress_cb, cancel_event)
    if not component or (cancel_event is not None and cancel_event.is_set()):
        return []
    groups = {}
    for row, value in entries:
        groups.setdefault(component[value], []).append(row)
    result = [group for group in groups.values() if len(group) >= 2]
    result.sort(key=lambda g: (-len(g), g[0]["id"]))
    if progress_cb:
        progress_cb(total, total)
    return result


def _sparse_components(remaining, threshold, progress_cb, cancel_event):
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

    return component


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
