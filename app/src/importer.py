"""导入管线：哈希命名、复制/移动、元数据、缩略图、感知哈希。"""

import json
import os
import shutil
import subprocess
import threading
from pathlib import Path

from PySide6.QtCore import QIODevice, QObject, QSaveFile, Signal

from . import group_files, paths
from .paths import sha256_prefix
from .folder_rules import metadata_for_file, apply_metadata

IMAGE_EXTS = {"jpg", "jpeg", "png", "webp", "bmp", "avif"}
AUDIO_EXTS = {"mp3", "wav", "flac", "ogg", "m4a", "aac"}
VIDEO_EXTS = {"mp4", "mkv", "avi", "mov", "webm", "flv", "wmv"}

TYPE_MAP = {"gif": "animation"}
for _ext in IMAGE_EXTS:
    TYPE_MAP[_ext] = "image"
for _ext in AUDIO_EXTS:
    TYPE_MAP[_ext] = "audio"
for _ext in VIDEO_EXTS:
    TYPE_MAP[_ext] = "video"


def webp_animation_flag(path):
    """Read only the RIFF header. None means the file could not be identified."""
    try:
        with Path(path).open("rb", buffering=0) as file:
            header = file.read(21)
    except OSError:
        return None
    if len(header) < 21 or header[:4] != b"RIFF" or header[8:12] != b"WEBP":
        return None
    if header[12:16] == b"VP8X":
        return bool(header[20] & 0x02)
    return False if header[12:16] in (b"VP8 ", b"VP8L") else None


def media_type_for(path) -> str:
    ext = file_ext(path)
    if ext == "webp" and webp_animation_flag(path):
        return "animation"
    return TYPE_MAP.get(ext, "other")


def decoder_type_for(path, media_type):
    """Choose the decoder from the stored format for logical animations."""
    if media_type == "animation":
        return "video" if file_ext(path) in VIDEO_EXTS else "image"
    return media_type


def file_ext(path) -> str:
    return Path(path).suffix.lower().lstrip(".")


def sanitize_subdir(name) -> str:
    if not name:
        return ""
    raw = str(name).replace("\\", "/")
    parts = [p.strip() for p in raw.split("/")]
    parts = [p for p in parts if p and p not in (".", "..")]
    return "/".join(filter(None, (paths.sanitize_filename(p) for p in parts)))


def _no_window_kwargs() -> dict:
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {}


def _run(cmd, timeout=60):
    try:
        return subprocess.run(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=timeout, **_no_window_kwargs()
        )
    except (OSError, subprocess.SubprocessError):
        return None


# ------------------------------------------------------------ 元数据
def _animation_seconds(path):
    """Read GIF delays or WebP ANMF headers without decoding frame pixels."""
    elapsed = 0
    with open(path, "rb") as source:
        header = source.read(12)
        if header[8:] == b"WEBP":
            limit = os.fstat(source.fileno()).st_size
            while source.tell() + 8 <= limit:
                chunk = source.read(8)
                length = int.from_bytes(chunk[4:], "little")
                end = source.tell() + length + length % 2
                if end > limit:
                    return None
                if chunk[:4] == b"ANMF" and length >= 16:
                    elapsed += int.from_bytes(source.read(16)[12:15], "little")
                source.seek(end)
        elif header[:6] in (b"GIF87a", b"GIF89a"):
            source.seek(13)
            if header[10] & 0x80:
                source.seek(3 << ((header[10] & 7) + 1), 1)
            delay = 0
            while True:
                block = source.read(1)
                if block == b"!":
                    if source.read(1) == b"\xf9":
                        control = source.read(6)
                        if len(control) != 6 or control[0] != 4:
                            return None
                        delay = int.from_bytes(control[2:4], "little") * 10
                        continue
                elif block == b",":
                    image = source.read(9)
                    if len(image) != 9:
                        return None
                    if image[8] & 0x80:
                        source.seek(3 << ((image[8] & 7) + 1), 1)
                    source.read(1)  # LZW minimum code size
                    elapsed += delay
                    delay = 0
                else:
                    break
                while (size := source.read(1)) and size[0]:
                    source.seek(size[0], 1)
    return elapsed / 1000 or None


def probe_media(path, media_type):
    """返回 (width, height, duration)。失败字段为 None。"""
    animation = media_type == "animation"
    media_type = decoder_type_for(path, media_type)
    width = height = duration = None
    if media_type == "image":
        try:
            from PIL import Image
            with Image.open(path) as img:
                width, height = img.size
                if img.getexif().get(274) in (5, 6, 7, 8):
                    width, height = height, width
                if animation:
                    duration = _animation_seconds(path)
        except Exception:
            pass
        return width, height, duration
    if media_type in ("audio", "video"):
        ffprobe = paths.find_tool("ffprobe")
        if ffprobe:
            result = _run([
                ffprobe, "-v", "error", "-print_format", "json",
                "-show_format", "-show_streams", str(path),
            ], timeout=30)
            if result and result.returncode == 0:
                try:
                    info = json.loads(result.stdout.decode("utf-8", "replace"))
                    for stream in info.get("streams", []):
                        if stream.get("codec_type") in ("video", "audio"):
                            width = stream.get("width") or width
                            height = stream.get("height") or height
                            duration = _to_float(stream.get("duration")) or duration
                            if media_type == "audio":
                                break
                            if width and height:
                                break
                    duration = _to_float(
                        info.get("format", {}).get("duration")
                    ) or duration
                except (ValueError, KeyError):
                    pass
    return width, height, duration


def _to_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------ 感知哈希
def compute_phash(path):
    try:
        import imagehash
        from PIL import Image
        with Image.open(path) as img:
            return str(imagehash.phash(img))
    except Exception:
        return None


# ------------------------------------------------------------ 缩略图
def thumbnail_path(media_id) -> Path:
    return paths.THUMBS_DIR / f"{media_id}.jpg"


def generate_thumbnail(source, media_type, media_id):
    """生成最长边 256px 的 JPEG 缩略图，失败返回 None。"""
    media_type = decoder_type_for(source, media_type)
    dest = thumbnail_path(media_id)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if media_type == "image":
        try:
            from PIL import Image, ImageOps
            with Image.open(source) as img:
                img = ImageOps.exif_transpose(img)
                if img.mode not in ("RGB", "L"):
                    img = img.convert("RGB")
                img.thumbnail((256, 256), Image.LANCZOS)
                img.save(dest, "JPEG", quality=85)
            return dest
        except Exception:
            return None
    if media_type == "video":
        ffmpeg = paths.find_tool("ffmpeg")
        if not ffmpeg:
            return None
        result = _run([
            ffmpeg, "-v", "error", "-i", str(source),
            "-map", "0:V:0", "-frames:v", "1", "-vf",
            "scale=256:256:force_original_aspect_ratio=decrease",
            "-q:v", "3", "-f", "image2pipe", "-c:v", "mjpeg", "pipe:1",
        ], timeout=60)
        if result and result.returncode == 0 and result.stdout:
            output = QSaveFile(str(dest))
            if (output.open(QIODevice.WriteOnly) and output.write(result.stdout) == len(result.stdout)
                    and output.commit()):
                return dest
        return None
    return None


def delete_thumbnail(media_id):
    try:
        thumbnail_path(media_id).unlink(missing_ok=True)
    except OSError:
        pass


# ------------------------------------------------------------ 导入
def import_files(database, files, target_subdir="", mode="copy",
                 progress_cb=None, cancel_event=None, metadata_roots=None,
                 recognize_folders=True, annotations=None, animation_files=(), *, defer_finish=False, batch_id=None,
                 copy_stage=None, received_at=None):
    """把文件导入 media 目录。返回统计字典。"""
    subdir = sanitize_subdir(target_subdir)
    if subdir and database.is_group_directory(subdir.split('/')[0]):
        raise ValueError('目标子目录是作品组文件夹。请另选目录，使用网页的「加入组」添加成员。')
    files = [Path(f) for f in files]
    animation_files = set(map(Path, animation_files))
    stats = {
        "imported": [],
        "duplicates": [],
        "failed": [],
        "fallback": [],
        "cancelled": False,
        "total": len(files),
    }
    batch_id = batch_id or database.begin_import_batch()
    stats["batch_id"] = batch_id
    stats["retry_files"] = []
    stats["file_ids"] = {}
    processed = 0
    for index, source in enumerate(files):
        if cancel_event is not None and cancel_event.is_set():
            stats["cancelled"] = True
            stats["retry_files"].extend(str(p) for p in files[index:])
            break
        if progress_cb:
            progress_cb(index, len(files), source.name)
        processed = index + 1
        try:
            metadata = (annotations.get(str(source)) if annotations is not None else
                        metadata_for_file(source, metadata_roots) if recognize_folders else None)
            result = _import_one(database, source, subdir, mode, source in animation_files, batch_id, copy_stage,
                                 received_at[source] if received_at is not None else None)
            stats["file_ids"][str(source)] = result["media_id"]
            if metadata:
                apply_metadata(database, result["media_id"], metadata)
        except Exception as exc:
            stats["failed"].append((source.name, str(exc)))
            stats["retry_files"].append(str(source))
            continue
        if result["status"] == "duplicate":
            stats["duplicates"].append(result["media_id"])
        elif result["status"] == "imported":
            stats["imported"].append(result["media_id"])
            if result.get("fallback"):
                stats["fallback"].append(source.name)
    if progress_cb:
        progress_cb(processed, len(files), "")
    if not defer_finish:
        database.finish_import_batch(batch_id, stats)
    return stats


def _copy_media(source, dest, copy_stage):
    if copy_stage is None:
        shutil.copy2(source, dest)
        return
    # Uploads and media live on the same library volume. Publish only a
    # complete copy, so a crash never leaves a truncated media file to scan.
    partial = copy_stage / "copy.tmp"
    partial.unlink(missing_ok=True)
    shutil.copy2(source, partial)
    if dest.exists():
        raise FileExistsError("目标路径已被占用，请重试导入")
    partial.replace(dest)


def _import_one(database, source: Path, subdir: str, mode: str, is_animation=False, batch_id=None,
                copy_stage=None, received_at=None):
    if not source.is_file():
        raise FileNotFoundError(f"文件不存在：{source}")

    ext = file_ext(source)
    media_type = "animation" if is_animation else media_type_for(source)
    digest = sha256_prefix(source, 64)
    file_name = f"{digest[:16]}.{ext}" if ext else digest[:16]
    old_dir = f"media/{subdir}" if subdir else "media"
    old_relative = f"{old_dir}/{file_name}"
    target = group_files.standalone_relative(old_relative, media_type)
    group_files.media_path(target)
    rel_dir = Path(target).parent.as_posix()

    existing = database.get_media_by_sha256(digest)
    if existing is None and rel_dir != old_dir:
        for stem in (digest[:16], digest):
            legacy_name = f"{stem}.{ext}" if ext else stem
            candidate = database.find_merge_media({'rel_path': f"{old_dir}/{legacy_name}", 'media_type': media_type})
            if candidate is not None and not candidate['sha256']:
                legacy = group_files.media_path(candidate['rel_path'])
                if ((legacy.is_file() and sha256_prefix(legacy, 64) == digest) or
                    (not os.path.lexists(legacy) and (stem == digest or candidate['file_size'] == source.stat().st_size))):
                    existing = candidate
                    break
    if existing is None:
        for stem in (digest[:16], digest):
            file_name = f"{stem}.{ext}" if ext else stem
            rel_path = f"{rel_dir}/{file_name}"
            dest = group_files.media_path(rel_path)
            candidate = database.get_media_by_rel_path(rel_path)
            if candidate is not None:
                matches = candidate["sha256"] == digest
                if not candidate["sha256"]:
                    matches = not dest.exists() or sha256_prefix(dest, 64) == digest
                if matches:
                    existing = candidate
                    break
                continue
            if dest.exists() and (not dest.is_file() or sha256_prefix(dest, 64) != digest):
                continue
            break
        else:
            raise FileExistsError("内容哈希目标路径已被不同文件占用，已保留现有文件")
    if existing:
        original = group_files.media_path(existing["rel_path"])
        if not original.exists():
            restored_rel = None
            if existing["converted_ext"] and digest == existing["sha256"]:
                if source.suffix.lower() not in (".jpg", ".jpeg", ".png", ".gif"):
                    raise ValueError("请使用原件的正确扩展名恢复媒体")
                original = original.with_suffix(source.suffix.lower())
                restored_rel = paths.to_rel(original)
                if os.path.lexists(original) or database.get_media_by_rel_path(restored_rel):
                    raise FileExistsError("原件恢复位置已被占用")
            database.check_media_parent(original.parent)
            original.parent.mkdir(parents=True, exist_ok=True)
            _copy_media(source, original, copy_stage)
            if existing["lossy_sha256"] and digest == existing["sha256"]:
                database.finish_lossy_replace(existing["id"], existing["lossy_sha256"], False, restored_rel)
            database.set_missing([existing["id"]], False)
        database.set_content_hash(existing["id"], digest)
        if media_type == "animation" and existing["media_type"] in ("image", "video"):
            database.mark_animation(existing["id"])
        else:
            database.sync_member_folder(existing['id'])
        stored = database.get_media(existing['id'])
        if not thumbnail_path(existing["id"]).exists():
            generate_thumbnail(paths.from_rel(stored['rel_path']), stored["media_type"], stored["id"])
        return {"status": "duplicate", "media_id": existing["id"]}

    database.check_media_parent(dest.parent)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fallback = False
    if dest.exists():
        pass
    else:
        same_file = False
        try:
            same_file = source.resolve() == dest.resolve()
        except OSError:
            pass
        if same_file:
            pass
        elif mode == "move":
            try:
                shutil.move(str(source), str(dest))
            except (OSError, shutil.Error):
                try:
                    shutil.copy2(source, dest)
                except OSError as exc:
                    raise RuntimeError(f"复制失败：{exc}") from exc
                fallback = True
        else:
            try:
                _copy_media(source, dest, copy_stage)
            except OSError as exc:
                raise RuntimeError(f"复制失败：{exc}") from exc

    width, height, duration = probe_media(dest, media_type)
    phash = compute_phash(dest) if media_type == "image" else None
    file_size = dest.stat().st_size if dest.exists() else source.stat().st_size

    media_id = database.insert_media(
        file_name=file_name,
        rel_path=rel_path,
        original_name=source.name,
        media_type=media_type,
        file_size=file_size,
        width=width,
        height=height,
        duration=duration,
        phash=phash,
        imported_at=received_at,
        sha256=digest,
        import_batch_id=batch_id,
        display_metadata_checked=bool(width and height),
    )
    generate_thumbnail(dest, media_type, media_id)
    return {"status": "imported", "media_id": media_id,
            "fallback": fallback}


def adopt_untracked_files(database, rel_paths, progress_cb=None):
    """把 data/media 中未登记的文件登记进数据库。"""
    adopted = []
    errors = []
    for index, rel in enumerate(rel_paths):
        if progress_cb:
            progress_cb(index, len(rel_paths), Path(rel).name)
        try:
            path = group_files.media_path(rel)
            if not path.is_file():
                continue
            media_type = media_type_for(path)
            width, height, duration = probe_media(path, media_type)
            phash = compute_phash(path) if media_type == "image" else None
            media_id = database.insert_media(
                file_name=path.name,
                rel_path=rel,
                original_name=path.name,
                media_type=media_type,
                file_size=path.stat().st_size,
                width=width,
                height=height,
                duration=duration,
                phash=phash,
                display_metadata_checked=bool(width and height),
            )
            generate_thumbnail(path, media_type, media_id)
            database.sync_member_folder(media_id)
            adopted.append(media_id)
        except Exception as exc:
            errors.append((rel, str(exc)))
    return adopted, errors


class ImportWorker(QObject):
    progress = Signal(int, int, str)
    finished = Signal(dict)
    error = Signal(str)

    def __init__(self, database, files, target_subdir="", mode="copy",
                 metadata_roots=None, recognize_folders=True):
        super().__init__()
        self.database = database
        self.files = list(files)
        self.target_subdir = target_subdir
        self.mode = mode
        self.metadata_roots = metadata_roots
        self.recognize_folders = recognize_folders
        self._cancel = threading.Event()

    def cancel(self):
        self._cancel.set()

    def run(self):
        try:
            stats = import_files(
                self.database, self.files, self.target_subdir, self.mode,
                progress_cb=lambda d, t, n: self.progress.emit(d, t, n),
                cancel_event=self._cancel,
                metadata_roots=self.metadata_roots,
                recognize_folders=self.recognize_folders,
            )
            self.finished.emit(stats)
        except Exception as exc:
            self.error.emit(str(exc))


def index_content_hashes(database, progress_cb=None, cancel_event=None):
    rows = [r for r in database.list_media_raw() if r["media_type"] != "group" and not r["sha256"]]
    indexed, failed = 0, []
    for index, row in enumerate(rows):
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("已取消内容指纹计算")
        if progress_cb:
            progress_cb(index, len(rows), row["original_name"])
        try:
            digest = paths.sha256_prefix(paths.from_rel(row["rel_path"]), 64, cancel_event)
            database.set_content_hash(row["id"], digest)
            indexed += 1
        except OSError as exc:
            failed.append((row["original_name"], str(exc)))
    return {"indexed": indexed, "failed": failed}
