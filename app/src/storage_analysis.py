"""Read-only media analyses. A committed change requires a separate settings request."""
from collections import defaultdict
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


def estimate(db, mode, quality, cancel, progress):
    """Sample each format independently, counting a rejected trial as zero savings."""
    samples = defaultdict(list)
    totals = defaultdict(int)
    counts = defaultdict(int)
    rng = random.Random(42)
    for row in _rows(db, cancel):
        suffix = Path(row["rel_path"]).suffix.lower()
        if (row["lossy_sha256"] or not smart_storage.eligible_size(row["media_type"], row["file_size"]) or
                not smart_storage.output_suffix(row["media_type"], suffix, mode)):
            continue
        key = ".jpg" if suffix == ".jpeg" else suffix
        counts[key] += 1
        totals[key] += row["file_size"]
        limit = 2 if key in (".mp4", ".gif") else 6
        if len(samples[key]) < limit:
            samples[key].append(row)
        else:
            slot = rng.randrange(counts[key])
            if slot < limit:
                samples[key][slot] = row
    tested = saved = smaller = failed = 0
    total = sum(map(len, samples.values()))
    with tempfile.TemporaryDirectory(dir=paths.DATA_DIR, prefix=".mfm-estimate-") as temp:
        for key, rows in samples.items():
            sample_bytes = reduction = 0
            for row in rows:
                if cancel.is_set():
                    return {"cancelled": True}
                progress(tested, total, f"正在试压 {key} · {tested+1}/{total}")
                tested += 1
                sample_bytes += row["file_size"]
                target = Path(temp) / f"trial-{tested}.tmp"
                try:
                    source, before = media_storage.library_file(paths.from_rel(row["rel_path"]))
                    if before.st_nlink != 1 or before.st_size != row["file_size"]:
                        continue
                    target.touch(mode=0o600, exist_ok=False)
                    if not lossy_attributes.prepare_replacement(source, target):
                        continue
                    ext = smart_storage.encode(source, target, row["media_type"], mode, quality, cancel.is_set)
                    if not ext or (ext != source.suffix.lower() and source.with_suffix(ext).exists()):
                        continue
                    actual = media_storage.file_allocation(source, before)[0]
                    allocated = media_storage.file_allocation(target, target.stat())[0]
                    if actual is not None and allocated is not None and allocated < actual:
                        reduction += before.st_size - target.stat().st_size
                        smaller += 1
                except (OSError, ValueError, RuntimeError):
                    failed += 1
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
    message = f"{label} · 候选 {sum(counts.values())} 项，抽样 {tested} 项，达标 {smaller} 项。预计文件可减小约 {size}。"
    if failed:
        message += f"读取失败 {failed} 项。"
    return dict(estimated_bytes=saved, samples=tested, eligible=sum(counts.values()), mode=mode,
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
