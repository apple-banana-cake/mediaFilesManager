"""Read-only media tools. A job owns its inputs and exports, never library originals."""

import json
import shutil
import tempfile
import zipfile
from pathlib import Path
from urllib.parse import quote

from .. import paths, exporter
from . import tool_library, tool_images, tool_av

# Name, minimum/maximum files, allowed library types. Empty types mean a library report.
IMAGE = ("image",)
VIDEO = ("video", "animation")
MEDIA = ("image", "animation", "video", "audio")
TOOLS = {
    "lookup": ("以图搜库", 1, 1, IMAGE), "compare": ("图片对比", 2, 2, IMAGE),
    "gaps": ("组图查缺", 0, 0, ()), "colors": ("按颜色找图", 0, 0, ()),
    "videoMatch": ("视频查重", 2, 24, ("video",)),
    "convertPictures": ("批量转图", 1, 60, IMAGE), "collage": ("图片拼接", 2, 36, IMAGE),
    "crop": ("图片裁剪", 1, 1, IMAGE), "split": ("图片分割", 1, 1, IMAGE),
    "wallpaper": ("壁纸制作", 1, 1, IMAGE), "palette": ("图片取色", 1, 1, IMAGE),
    "inspect": ("媒体信息", 1, 1, MEDIA),
    "sheet": ("视频缩略图集", 1, 1, VIDEO), "videoClip": ("视频截取", 1, 1, VIDEO),
    "soundClip": ("音频剪辑", 1, 1, ("audio", "video")),
    "makeGif": ("制作 GIF", 1, 1, VIDEO), "frames": ("动图拆帧", 1, 1, ("animation", "image")),
    "statistics": ("媒体库统计", 0, 0, ()), "audit": ("媒体库体检", 0, 0, ()),
    "packageMedia": ("自定义导出", 1, 120, MEDIA),
}
MIB = 1024 * 1024


def receive(service, stream, length, resolve_media, *, phone_owner=None):
    """One authenticated request: 4-byte big-endian JSON size, JSON, then raw files in order."""
    if not 6 <= length <= 512 * MIB + 65540:
        raise ValueError("临时文件合计上限为 512 MiB。")
    size = int.from_bytes(stream.read(4), "big")
    if not 2 <= size <= min(65536, length - 4):
        raise ValueError("工具参数长度无效。")
    body = json.loads(stream.read(size))
    if not isinstance(body, dict) or not isinstance(body.get("tool"), str) or body["tool"] not in TOOLS:
        raise ValueError("请选择有效的工具。")
    tool, inputs, options = body["tool"], body.get("inputs"), body.get("options", {})
    name, minimum, maximum, kinds = TOOLS[tool]
    if not isinstance(inputs, list) or not minimum <= len(inputs) <= maximum or not isinstance(options, dict):
        raise ValueError(f"请为{name}选择 {minimum} 至 {maximum} 份文件。")
    remaining = length - size - 4
    if remaining > 512 * MIB:
        raise ValueError("临时文件合计过大。")
    scratch = tempfile.TemporaryDirectory(dir=service.root, prefix="input-")
    sources, labels = [], []
    try:
        for i, item in enumerate(inputs):
            if type(item) is int and 0 < item < 2**63:
                row = service.db.get_media(item)
                if not row or row["missing"] or row["media_type"] not in kinds:
                    raise ValueError("所选作品不可用，请重新选择。")
                sources.append((item, resolve_media(row)))
                labels.append((row["alias"] or row["original_name"] or "未命名")[:150])
                continue
            if tool == "packageMedia" or type(item) is not dict or type(item.get("bytes")) is not int:
                raise ValueError("文件参数无效。")
            count = item["bytes"]
            if not 0 < count <= remaining or (kinds == IMAGE and count > 96 * MIB):
                raise ValueError("文件为空、长度无效或图片超过 96 MiB。")
            remaining -= count
            target = Path(scratch.name) / f"input-{i}"
            with target.open("xb") as dest:
                while count:
                    chunk = stream.read(min(count, MIB))
                    if not chunk:
                        raise ValueError("临时文件传输中断。")
                    dest.write(chunk)
                    count -= len(chunk)
            sources.append((None, target))
            labels.append(Path(str(item.get("name") or f"文件 {i+1}")).name[:150])
        if remaining:
            raise ValueError("临时文件长度不匹配。")

        def work(cancel, progress, tid):
            out = service.root / tid
            try:
                out.mkdir()
                job = Job(service.db, tool, options, sources, out, cancel, progress)
                result = job.execute(resolve_media)
                if tool in ("compare", "videoMatch"):
                    result["labels"] = labels
                job.check()
                return result
            except Exception:
                shutil.rmtree(out, ignore_errors=True)
                if cancel.is_set():
                    return {"cancelled": True}
                raise
            finally:
                scratch.cleanup()

        with service.lock:
            ticket = service.submit(name, work, private=True)
            service.tasks[ticket["task_id"]].update(tool=tool, on_cancel=scratch.cleanup)
            if phone_owner is not None:
                service.tasks[ticket["task_id"]]["phone_owner"] = phone_owner
            return ticket
    except Exception:
        scratch.cleanup()
        raise


class Job:
    def __init__(self, db, tool, options, sources, out, cancel, progress):
        self.db, self.tool, self.options = db, tool, options
        self.sources, self.out, self.cancel, self.progress = sources, out, cancel, progress
        self.files = [source for _, source in sources]
        self.result = {"tool": tool}

    def check(self):
        if self.cancel.is_set():
            raise InterruptedError("已取消")

    def number(self, key, default, low, high, *, decimal=False):
        try:
            value = float(self.options.get(key, default))
            if low <= value <= high and (decimal or value.is_integer()):
                return value if decimal else int(value)
        except (TypeError, ValueError, OverflowError):
            pass
        raise ValueError(f"参数超出范围，请输入 {low} 到 {high} 之间的有效数值。")

    def choice(self, key, options):
        value = self.options.get(key, options[0])
        if value not in options:
            raise ValueError("不支持此选项。")
        return value

    def url(self, file):
        return f"/download/{self.out.name}/{quote(file.name)}"

    def output(self, file, message, preview=False):
        if not file.is_file() or not file.stat().st_size:
            raise ValueError("没有生成有效文件。")
        self.result.update(download=self.url(file), bytes=file.stat().st_size, message=message)
        if preview:
            self.result["preview"] = self.url(file)

    def execute(self, resolve_media):
        for mid, path in self.sources:
            self.check()
            if mid:
                row = self.db.get_media(mid)
                if not row or row["missing"] or resolve_media(row) != path:
                    raise ValueError("所选文件已移动或移除，请重新选择。")
            if not path.is_file():
                raise ValueError("文件已不可用。")
        if self.tool == "packageMedia":
            self.package()
        elif self.tool in ("statistics", "audit", "colors", "gaps", "lookup"):
            tool_library.run(self)
        elif self.tool == "inspect":
            if not tool_images.inspect(self):
                tool_av.run(self)
        elif self.tool in ("sheet", "videoClip", "soundClip", "makeGif", "videoMatch"):
            tool_av.run(self)
        else:
            tool_images.run(self)
        return self.result

    def package(self):
        folder = self.choice("folder", ["author", "group", "type", "flat"])
        naming = self.choice("naming", ["number", "original", "alias"])
        target = self.out / "作品.zip"
        if sum(p.stat().st_size for p in self.files) > 4 * 1024**3:
            raise ValueError("本次导出超过 4 GiB，请分批导出。")
        used, folders, folder_names = {}, {}, {}
        with zipfile.ZipFile(target, "w") as archive:
            for index, (mid, path) in enumerate(self.sources, 1):
                self.check()
                row = self.db.get_media(mid)
                authors = [a["name"] for a in self.db.get_authors_for_media(mid)]
                group = self.db.get_media(row["group_id"]) if row["group_id"] else None
                directory = {"author": authors[0] if authors else "未标记发布者",
                             "group": (group["alias"] or group["original_name"] or "未命名组") if group else "未分组",
                             "type": row["media_type"], "flat": ""}[folder]
                key = (directory, row["group_id"] if folder == "group" else None)
                if key not in folders:
                    folders[key] = exporter._unique_name(directory[:60], folder_names) + "/" if directory else ""
                original = exporter.download_name(row, path)
                name = {"number": f"{index:03}{path.suffix}", "original": original,
                        "alias": (row["alias"] + path.suffix) if row["alias"] else original}[naming]
                names = used.setdefault(key, {})
                filename = exporter._unique_name(name, names)
                with path.open("rb") as src, archive.open(folders[key] + filename, "w", force_zip64=True) as dest:
                    while chunk := src.read(MIB):
                        self.check()
                        dest.write(chunk)
                if self.options.get("metadata") == "yes":
                    info = dict(名称=row["alias"] or original, 发布者=authors,
                                标签=[t["name"] for t in self.db.get_tags_for_media(mid)],
                                来源=self.db.get_links("media", mid))
                    sidecar = exporter._unique_name(filename + ".json", names)
                    archive.writestr(folders[key] + sidecar, json.dumps(info, ensure_ascii=False, indent=2))
                self.progress(index, len(self.files), "正在打包作品")
        self.output(target, f"已导出 {len(self.files)} 个文件，原件未修改。")
