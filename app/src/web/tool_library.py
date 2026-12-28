"""Library reports keep only one result page in an HTTP response."""
import collections
import itertools
import json
import re
from pathlib import Path

from PIL import Image

from .. import importer, paths
from .tool_images import FORMATS, check_image


def report(job, rows, message):
    count = pages = 0
    iterator = iter(rows)
    while batch := list(itertools.islice(iterator, 36)):
        job.check()
        (job.out / f"page-{pages}.json").write_text(json.dumps(batch, ensure_ascii=False), encoding="utf-8")
        pages += 1
        count += len(batch)
    job.result.update(count=count, pages=pages, message=message(count))


def lookup(job):
    limit = job.number("distance", 8, 0, 24)
    source = job.files[0]
    try:
        with Image.open(source, formats=FORMATS) as im:
            check_image(im, source)
    except OSError:
        raise ValueError("请使用可读取的静态图片。") from None
    target = importer.compute_phash(source)
    digest = paths.sha256_prefix(source, 64, job.cancel)
    exact = []
    matches = []
    checked = skipped = 0
    for row in job.db.tool_scan("lookup"):
        job.check()
        if row["id"] == job.sources[0][0]:
            continue
        checked += 1
        if digest == (row["lossy_sha256"] or row["sha256"]):
            exact.append((row["id"], "文件指纹相同"))
        elif target and re.fullmatch("[0-9a-fA-F]{16}", row["phash"] or ""):
            distance = (int(target, 16) ^ int(row["phash"], 16)).bit_count()
            if distance <= limit:
                matches.append((distance, row["id"]))
        else:
            skipped += 1
    matches.sort()
    candidates = itertools.chain(exact, ((mid, f"画面指纹差 {d} 位") for d, mid in matches))
    report(job, candidates, lambda n: f"检查 {checked} 张，找到 {n} 张候选。{skipped} 张无法比较画面。")


def color_shares(samples, rgb, tolerance):
    try:
        import numpy as np
    except ImportError:
        return [sum((r-rgb[0])**2 + (g-rgb[1])**2 + (b-rgb[2])**2 <= tolerance**2
                    for r, g, b in zip(*[iter(raw)]*3)) / 576 * 100 for raw in samples]
    pixels = np.frombuffer(b"".join(samples), dtype=np.uint8).reshape((-1, 576, 3))
    delta = pixels - np.asarray(rgb, dtype=np.int32)
    counts = ((delta[:, :, 0]**2 + delta[:, :, 1]**2 + delta[:, :, 2]**2) <= tolerance**2).sum(axis=1)
    return [n / 576 * 100 for n in counts.tolist()]


def colors(job):
    color = job.options.get("color", "#579dc9")
    if not isinstance(color, str) or not re.fullmatch("#[0-9a-fA-F]{6}", color):
        raise ValueError("请选择颜色。")
    rgb = tuple(bytes.fromhex(color[1:]))
    tolerance = job.number("tolerance", 65, 10, 160)
    area = job.number("area", 10, 1, 100)
    matches, skipped, checked = [], 0, 0
    from .thumb_index import Scan
    with Scan(job.db, job.check) as scan:
        for rows, samples in scan.batches(job.db.tool_scan("colors"), "pixels"):
            checked += len(rows)
            job.progress(0, 1, f"已检查 {checked} 张缩略图")
            valid = [(row["id"], sample) for row, sample in zip(rows, samples) if sample is not None]
            skipped += len(rows) - len(valid)
            if valid:
                ids, pixels = zip(*valid)
                matches.extend((share, mid) for mid, share in zip(ids, color_shares(pixels, rgb, tolerance))
                               if share >= area)
    report(job, ((mid, f"近似颜色占 {share:.1f}%") for share, mid in sorted(matches, reverse=True)),
           lambda n: f"{color} · 找到 {n} 张，跳过 {skipped} 张无可用缩略图的图片。")


def audit(job):
    limit = job.number("small", 480, 1, 8000)
    large = job.number("large", 100, 1, 8192) * 1024**2
    labels = {"missing": "文件失效", "no_source": "无来源", "no_tag": "无标签",
              "no_author": "无发布者", "small": "短边过小", "large": "大文件"}
    focus = job.choice("focus", ["all", *labels])
    counts = collections.Counter()

    def rows():
        for row in job.db.tool_scan("audit"):
            job.check()
            found = [k for k in ("missing", "no_source", "no_tag", "no_author") if row[k]]
            if row["media_type"] == "image" and row["width"] and row["height"] and min(row["width"], row["height"]) < limit:
                found.append("small")
            if (row["file_size"] or 0) >= large:
                found.append("large")
            counts.update(found)
            if found and (focus == "all" or focus in found):
                yield row["id"], " · ".join(labels[k] for k in found)

    report(job, rows(), lambda n: f"当前条件下有 {n} 份文件待核对。按单个文件已登记的资料统计。")
    job.result["facts"] = [[label, counts[key]] for key, label in labels.items()]


def intervals(numbers, first, last):
    """Represent missing ranges without expanding arbitrary gaps in filenames."""
    previous = first - 1
    parts = []
    for value in itertools.chain(sorted(set(numbers)), [last + 1]):
        if value > previous + 1:
            parts.append(str(previous + 1) if value == previous + 2 else f"{previous+1}–{value-1}")
        previous = value
    return "、".join(parts[:15]) + ("…" if len(parts) > 15 else "")


def gaps(job):
    scope = job.choice("basis", ["both", "capture", "series"])

    def rows():
        if scope != "series":
            for key, entries in itertools.groupby(job.db.tool_scan("capture"), lambda row: row["work_key"]):
                job.check()
                series = list(entries)
                start = series[0]
                missing = intervals([r["position"] for r in series if not r["missing"]], 1, max(r["total"] for r in series))
                if missing:
                    yield start["group_id"] or start["media_id"], f"采集记录 {key[:80]} · 缺第 {missing} 项"
        if scope != "capture":
            for gid, entries in itertools.groupby(job.db.tool_scan("series"), lambda row: row["group_id"]):
                job.check()
                sequences = collections.defaultdict(list)
                for row in entries:
                    match = re.fullmatch(r"(.*?)([0-9]{1,8})", Path(row["original_name"]).stem)
                    if match and not match[1][-1:].isdigit():
                        sequences[match[1]].append(int(match[2]))
                for prefix, numbers in sequences.items():
                    if len(numbers) < 2:
                        continue
                    missing = intervals(numbers, min(numbers), max(numbers))
                    duplicate = [str(n) for n, count in collections.Counter(numbers).items() if count > 1]
                    clues = []
                    if missing:
                        clues.append("缺号 " + missing)
                    if duplicate:
                        clues.append("重号 " + "、".join(duplicate[:15]))
                    if numbers != sorted(numbers):
                        clues.append("顺序与编号不一致")
                    if clues:
                        yield gid, f"文件名 {prefix[:60]} · " + " · ".join(clues)

    report(job, rows(), lambda n: f"发现 {n} 条线索。跳号或部分采集可能是有意保留，请核对原作。")


def run(job):
    if job.tool == "visual":
        from .visual import search
        search(job, report)
    elif job.tool == "statistics":
        job.result.update(stats=job.db.tool_statistics(), message="按文件统计，含组内成员和已失效记录，大小取登记值。")
    else:
        {"lookup": lookup, "colors": colors, "audit": audit, "gaps": gaps}[job.tool](job)
