"""Read-only media analyses. A committed change requires a separate settings request."""
from collections import Counter, defaultdict
import os
import random
import tempfile
from pathlib import Path

from PIL import Image

from . import lossy_attributes, media_storage, paths, smart_storage


def _rows(db, cancel):
    after = 0
    while not cancel.is_set():
        rows = db.storage_candidates("analysis", after, limit=128, encoding=True)
        if not rows:
            return
        for row in rows:
            if cancel.is_set():
                return
            after = row["id"]
            if not row["lossy_pending"]:
                yield row


_SKIP_LABELS = {
    "attributes": "权限或文件属性无法保留",
    "limits": "超出处理上限",
    "metadata": "无法保留附加信息",
    "unsupported": "格式或编码条件不符",
    "verification": "无损校验未通过",
    "savings": "缩小不足 10%",
    "allocation": "磁盘占用未降低",
    "unknown": "无法核对磁盘占用",
    "changed": "文件已变化或有多个硬链接",
    "conflict": "目标文件名已占用",
    "error": "读取或编码失败",
}


def _trial(db, row, target, mode, quality, cancel):
    source, before = media_storage.library_file(paths.from_rel(row["rel_path"]))
    if before.st_nlink != 1 or before.st_size != row["file_size"]:
        return 0, "changed"
    target.touch(mode=0o600, exist_ok=False)
    if not lossy_attributes.prepare_replacement(source, target):
        return 0, "attributes"
    ext, reason = smart_storage.encode_trial(source, target, row["media_type"], mode, quality, cancel.is_set)
    if not ext:
        return 0, reason
    if ext != source.suffix.lower():
        destination = source.with_suffix(ext)
        if os.path.lexists(destination) or db.get_media_by_rel_path(paths.to_rel(destination)):
            return 0, "conflict"
    after = target.stat()
    actual = media_storage.file_allocation(source, before)[0]
    allocated = media_storage.file_allocation(target, after)[0]
    if actual is None or allocated is None:
        return 0, "unknown"
    if allocated >= actual:
        return 0, "allocation"
    return before.st_size - after.st_size, None


def estimate(db, mode, quality, cancel, progress):
    """Estimate per stratum, counting a rejected trial as zero savings."""
    samples = defaultdict(list)
    totals = defaultdict(int)
    counts = defaultdict(int)
    rng = random.Random(42)
    for row in _rows(db, cancel):
        suffix = Path(row["rel_path"]).suffix.lower()
        if (row["lossy_sha256"] or not smart_storage.eligible_size(row["media_type"], row["file_size"]) or
                not smart_storage.output_suffix(row["media_type"], suffix, mode)):
            continue
        fmt = ".jpg" if suffix == ".jpeg" else suffix
        # Avoid letting a few large PNGs dominate the estimate for smaller
        # ones. Reservoirs and bytes are independent for every size band.
        band = 0
        if fmt == ".png":
            band = int(row["file_size"] >= 512 * 1024) + int(row["file_size"] >= 2 * 1024**2)
        key = fmt, band
        counts[key] += 1
        totals[key] += row["file_size"]
        limit = {".png": 4, ".gif": 3, ".mp4": 2, ".jpg": 6}[fmt]
        if len(samples[key]) < limit:
            samples[key].append(row)
        else:
            slot = rng.randrange(counts[key])
            if slot < limit:
                samples[key][slot] = row
    tested = saved = smaller = 0
    skipped = Counter()
    total = sum(map(len, samples.values()))
    with tempfile.TemporaryDirectory(dir=paths.DATA_DIR, prefix=".mfm-estimate-") as temp:
        for key, rows in samples.items():
            sample_bytes = reduction = 0
            for row in rows:
                if cancel.is_set():
                    return {"cancelled": True}
                progress(tested, total, f"正在试压 {key[0]} · {tested+1}/{total}")
                tested += 1
                sample_bytes += row["file_size"]
                target = Path(temp) / f"trial-{tested}.tmp"
                try:
                    delta, reason = _trial(db, row, target, mode, quality, cancel)
                    if cancel.is_set() or reason == "cancelled":
                        return {"cancelled": True}
                    if reason:
                        skipped[reason] += 1
                    else:
                        reduction += delta
                        smaller += 1
                except (OSError, ValueError, RuntimeError):
                    skipped["error"] += 1
                finally:
                    target.unlink(missing_ok=True)
            saved += round(totals[key] * reduction / sample_bytes)
    label = "智能无损" if mode == "smart" else "极致节省 · " + {
        "high": "高画质", "balanced": "均衡", "small": "小体积"}[quality]
    if saved >= 1024**3:
        size = f"{saved/1024**3:.2f} GB"
    elif saved >= 1024**2:
        size = f"{saved/1024**2:.2f} MB"
    else:
        size = f"{saved/1024:.1f} KB" if saved else "0 B"
    eligible = sum(counts.values())
    message = f"{label} · 候选 {eligible} 项，抽样 {tested} 项，达标 {smaller} 项。"
    if smaller:
        message += f"预计文件可减小约 {size}。"
    elif not eligible:
        message += "没有符合格式和大小要求的待处理文件。"
    elif tested < eligible:
        message += "样本中没有达标文件，未抽到的文件仍可能节省空间。"
    if skipped:
        message += "跳过原因包括" + "、".join(f"{_SKIP_LABELS[k]} {n} 项" for k, n in skipped.most_common()) + "。"
    return dict(estimated_bytes=saved, samples=tested, eligible=eligible, mode=mode,
                qualified=smaller, skipped=dict(skipped),
                quality=quality, group_message=message, cancelled=cancel.is_set())


def pixels(db, cancel, progress):
    groups = defaultdict(list)
    checked = skipped = 0
    for row in _rows(db, cancel):
        if row["media_type"] != "image":
            continue
        if (checked + skipped) % 16 == 0:
            progress(0, 0, f"已核对 {checked} 张，跳过 {skipped} 张")
        try:
            source, _ = media_storage.library_file(paths.from_rel(row["rel_path"]))
            fingerprint = smart_storage.pixel_digest(source)
        except (Image.DecompressionBombError, OSError, ValueError, RuntimeError, SyntaxError, IndexError, TypeError):
            fingerprint = None
        if fingerprint is None:
            skipped += 1
            continue
        groups[fingerprint].append(row["id"])
        checked += 1
    if cancel.is_set():
        return {"cancelled": True}
    # Keep only IDs in task history. Fetch up-to-date display names by page.
    matches = [ids for ids in groups.values() if len(ids) > 1]
    pages = [(number, ids[i:i+60]) for number, ids in enumerate(matches, 1)
             for i in range(0, len(ids), 60)]
    return dict(pixel_pages=pages, pixel_count=len(matches), checked=checked, skipped=skipped,
                group_message=f"已核对 {checked} 张，跳过 {skipped} 张，找到 {len(matches)} 组像素相同的图片。")


def pixel_page(db, pages, index):
    if not 0 <= index < len(pages):
        raise ValueError("结果页不存在，请重新检查")
    group, ids = pages[index]
    rows = db.get_media_many(ids)
    items = [dict(id=r["id"], name=r["original_name"], format=Path(r["rel_path"]).suffix,
                  size=r["lossy_size"] or r["file_size"]) for r in rows if r["media_type"] == "image"]
    return dict(group=group, items=items, pages=len(pages), page=index)


def comparison_page(db, result, index):
    """Keep small groups together. Large groups continue on the next page."""
    if "pixel_pages" in result:
        merged = defaultdict(list)
        for number, ids in result["pixel_pages"]:
            merged[number].extend(ids)
        groups = merged.values()
    else:
        groups = ([row["id"] for row in group] for group in result["groups"])

    available = db.available_image_ids()
    blocked = defaultdict(set)
    for left, right in db.different_images():
        blocked[left].add(right)
        blocked[right].add(left)

    def candidates():
        for group in groups:
            live = [mid for mid in group if mid in available]
            # Split conflicting components without ever displaying a dismissed pair together.
            pool = set(live)
            if not any(blocked.get(mid) and not blocked[mid].isdisjoint(pool) for mid in live):
                yield live
                continue
            parts = []
            for mid in live:
                for part, forbidden in parts:
                    if mid not in forbidden:
                        part.append(mid)
                        forbidden.update(blocked.get(mid, ()))
                        break
                else:
                    parts.append(([mid], set(blocked.get(mid, ()))))
            for part, _ in parts:
                if len(part) == 1:
                    other = next((m for m in live if m!=part[0] and m not in blocked[part[0]]), None)
                    if other is not None:
                        part.append(other)
                yield part

    pages, page = [], []
    count = total = used = 0
    for live in candidates():
        if len(live) < 2:
            continue
        count += 1
        total += len(live)
        for start in range(0, len(live), 60):
            part = live[start:start+60]
            if len(page) == 10 or used + len(part) > 60:
                pages.append(page)
                page, used = [], 0
            page.append((count, len(live), start, part))
            used += len(part)
    if page:
        pages.append(page)
    index = max(0, min(index, len(pages)-1))
    current = pages[index] if pages else []
    rows = db.get_media_many([mid for _, _, _, part in current for mid in part])
    items = {r["id"]: dict(id=r["id"], name=r["original_name"], alias=r["alias"],
                           format=Path(r["rel_path"]).suffix.lstrip(".").upper(),
                           size=r["lossy_size"] or r["file_size"], width=r["width"],
                           height=r["height"], favorite=bool(r["favorite"]))
             for r in rows if r["media_type"] == "image" and not r["missing"]}
    return dict(total=total, count=count, page=index, pages=len(pages), threshold=result.get("threshold"),
                groups=[dict(number=n, total=length, start=start,
                             items=[items[mid] for mid in part if mid in items])
                        for n, length, start, part in current])
