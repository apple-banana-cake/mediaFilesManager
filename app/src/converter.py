"""格式转换与音频分离（图片用 Pillow，音视频用 ffmpeg）。"""

import os
import shutil
import subprocess
import threading
from pathlib import Path

from PySide6.QtCore import QObject, Signal, QProcess

from . import paths
from .importer import decoder_type_for

IMAGE_FORMATS = ("jpg", "png", "webp", "bmp", "avif", "gif", "tiff")
AUDIO_FORMATS = ("mp3", "m4a", "wav", "flac", "ogg")
VIDEO_FORMATS = ("mp4", "mkv", "mov", "webm", "avi", "gif")

AUDIO_CODECS = {
    "mp3": ["-c:a", "libmp3lame", "-b:a", "192k"],
    "m4a": ["-c:a", "aac", "-b:a", "192k"],
    "wav": ["-c:a", "pcm_s16le"],
    "flac": ["-c:a", "flac"],
    "ogg": ["-c:a", "libvorbis", "-q:a", "5"],
}

VIDEO_CODECS = {
    "mp4": ["-c:v", "libx264", "-preset", "medium", "-crf", "23",
            "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart"],
    "mkv": ["-c:v", "libx264", "-preset", "medium", "-crf", "23",
            "-c:a", "aac", "-b:a", "192k"],
    "mov": ["-c:v", "libx264", "-preset", "medium", "-crf", "23",
            "-c:a", "aac", "-b:a", "192k"],
    "webm": ["-c:v", "libvpx-vp9", "-crf", "32", "-b:v", "0",
             "-c:a", "libopus", "-b:a", "128k"],
    "avi": ["-c:v", "mpeg4", "-q:v", "5",
            "-c:a", "libmp3lame", "-b:a", "192k"],
}

GIF_FILTER = ("fps=12,scale=480:-1:flags=lanczos,"
              "split[s0][s1];[s0]palettegen[p];[s1][p]paletteuse")


def ffmpeg_available() -> bool:
    return paths.find_tool("ffmpeg") is not None


def formats_for(media_type: str, mode: str = "convert", *, source=None):
    """返回目标格式元组。mode: convert | extract_audio。"""
    if media_type == "animation":
        return VIDEO_FORMATS if source and decoder_type_for(source, media_type) == "video" else IMAGE_FORMATS
    if media_type == "image":
        return IMAGE_FORMATS
    if media_type == "audio":
        return AUDIO_FORMATS
    if media_type == "video":
        if mode == "extract_audio":
            return AUDIO_FORMATS
        return VIDEO_FORMATS
    return ()


def unique_output_path(directory: Path, stem: str, ext: str) -> Path:
    directory = Path(directory)
    candidate = directory / f"{stem}.{ext}"
    counter = 1
    while candidate.exists():
        candidate = directory / f"{stem} ({counter}).{ext}"
        counter += 1
    return candidate


def _no_window_kwargs() -> dict:
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {}


def _convert_image(source: Path, target: str, output_dir: Path,
                   stem: str) -> Path:
    from PIL import Image, ImageOps

    ext = target.lower()
    out = unique_output_path(output_dir, stem, ext)
    with Image.open(source) as img:
        img = ImageOps.exif_transpose(img)
        save_kwargs = {}
        if ext in ("jpg", "jpeg"):
            if img.mode in ("RGBA", "LA", "P"):
                rgba = img.convert("RGBA")
                background = Image.new("RGB", rgba.size, (255, 255, 255))
                background.paste(rgba, mask=rgba.split()[-1])
                img = background
            elif img.mode != "RGB":
                img = img.convert("RGB")
            save_kwargs = {"quality": 92}
        elif ext == "png":
            if img.mode not in ("RGB", "RGBA", "L", "LA", "P", "I", "F"):
                img = img.convert("RGBA")
            save_kwargs = {"optimize": True}
        elif ext == "webp":
            save_kwargs = {"quality": 90}
        elif ext == "bmp":
            img = img.convert("RGB")
        elif ext == "avif":
            save_kwargs = {"quality": 80}
        elif ext == "gif":
            img = img.convert("P", palette=Image.ADAPTIVE)
        img.save(out, **save_kwargs)
    return out


def _convert_animated_image(source, target, output_dir, cancel_event):
    from PIL import Image, ImageSequence

    out = unique_output_path(output_dir, source.stem, target)
    frames, durations = [], []
    try:
        with Image.open(source) as image:
            loop = image.info.get("loop")
            for frame in ImageSequence.Iterator(image):
                if cancel_event is not None and cancel_event.is_set():
                    raise RuntimeError("已取消")
                if len(frames) >= 1000 or (len(frames) + 1) * image.width * image.height * 4 > 256 * 1024**2:
                    raise ValueError("动图转换超过 1000 帧或 256 MiB 解码上限")
                frames.append(frame.convert("RGBA"))
                durations.append(frame.info.get("duration", 0))
        options = {"duration": durations, "save_all": True, "append_images": frames[1:]}
        if target == "webp":
            # GIF without a loop extension plays once. A finite GIF loop count
            # counts repeats after the first pass, WebP counts total plays.
            plays = 1
            if loop is not None:
                plays = min(loop + 1, 65535) if loop else 0
            options.update(lossless=True, loop=plays)
        elif loop != 1:
            options["loop"] = max(0, (loop or 0) - 1)
        frames[0].save(out, **options)
        return out
    except Exception:
        out.unlink(missing_ok=True)
        raise
    finally:
        for frame in frames:
            frame.close()


def _parse_progress_time(line: str):
    try:
        if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
            return int(line.split("=", 1)[1].strip()) / 1_000_000
        if line.startswith("out_time="):
            text = line.split("=", 1)[1].strip()
            parts = text.split(":")
            if len(parts) == 3:
                return (int(parts[0]) * 3600 + int(parts[1]) * 60
                        + float(parts[2]))
    except (ValueError, IndexError):
        return None
    return None


def has_audio_stream(source) -> bool:
    """用 ffprobe 判断文件是否含音频轨；无法判断时返回 True。"""
    ffprobe = paths.find_tool("ffprobe")
    if not ffprobe:
        return True
    try:
        result = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "a",
             "-show_entries", "stream=index", "-of", "csv=p=0",
             str(source)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=30, **_no_window_kwargs()
        )
    except (OSError, subprocess.SubprocessError):
        return True
    return bool(result.stdout.strip())


def _convert_av(ffmpeg: str, source: Path, media_type: str, target: str,
                output_dir: Path, stem: str, duration=None,
                progress_cb=None, cancel_event=None) -> Path:
    ext = target.lower()
    if (media_type == "video" and ext in AUDIO_CODECS
            and not has_audio_stream(source)):
        raise RuntimeError("该视频不包含音频轨道，无法提取音频")
    out = unique_output_path(output_dir, stem, ext)
    if ext == "gif":
        cmd = [ffmpeg, "-y", "-v", "error", "-i", str(source),
               "-vf", GIF_FILTER, "-loop", "0"]
    elif ext in AUDIO_CODECS:
        cmd = [ffmpeg, "-y", "-v", "error", "-i", str(source), "-vn"]
        cmd += AUDIO_CODECS[ext]
    elif ext in VIDEO_CODECS:
        cmd = [ffmpeg, "-y", "-v", "error", "-i", str(source)]
        if ext in ("mp4", "mov", "mkv"):
            cmd += ["-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2"]
        cmd += VIDEO_CODECS[ext]
    else:
        raise RuntimeError(f"不支持的目标格式：{ext}")
    cmd += ["-progress", "pipe:1", "-nostats", str(out)]

    process = QProcess()
    process.setProcessChannelMode(QProcess.MergedChannels)
    tail = []
    buffer = b""

    def consume(line):
        text = line.decode("utf-8", "replace").strip()
        seconds = _parse_progress_time(text)
        if seconds is not None and duration and progress_cb:
            progress_cb(max(0, min(99, int(seconds / duration * 100))))
        elif text and "=" not in text:
            tail.append(text)
            del tail[:-20]

    try:
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("已取消")
        process.start(cmd[0], cmd[1:])
        if not process.waitForStarted(5000):
            raise RuntimeError("无法启动 ffmpeg：" + process.errorString())
        while process.state() != QProcess.NotRunning:
            if cancel_event is not None and cancel_event.is_set():
                process.kill()
                process.waitForFinished(5000)
                raise RuntimeError("已取消")
            process.waitForReadyRead(100)
            buffer += bytes(process.readAllStandardOutput())
            lines = buffer.split(b"\n")
            buffer = lines.pop()
            for line in lines:
                consume(line)
        buffer += bytes(process.readAllStandardOutput())
        for line in buffer.split(b"\n"):
            consume(line)
        if process.exitStatus() != QProcess.NormalExit or process.exitCode() != 0:
            raise RuntimeError("ffmpeg 转换失败：" + (" ".join(tail)[-400:] or process.errorString()))
        if progress_cb:
            progress_cb(100)
        return out
    except Exception:
        # Windows cannot remove a partial output while ffmpeg still owns it.
        if process.state() != QProcess.NotRunning:
            process.kill()
            process.waitForFinished(5000)
        out.unlink(missing_ok=True)
        raise
    finally:
        if process.state() != QProcess.NotRunning:
            process.kill()
            process.waitForFinished(5000)
        process.close()


def convert(source: Path, media_type: str, target: str, output_dir: Path,
            duration=None, progress_cb=None, cancel_event=None) -> Path:
    """转换 source 并输出到 output_dir，返回新文件路径。"""
    source = Path(source)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    if not source.exists():
        raise FileNotFoundError(f"源文件不存在：{source}")
    stem = source.stem or "converted"
    target = target.lower().lstrip(".")
    if media_type == "animation":
        if target == source.suffix.lower().lstrip("."):
            out = unique_output_path(output_dir, stem, target)
            try:
                shutil.copyfile(source, out)
                if cancel_event is not None and cancel_event.is_set():
                    raise RuntimeError("已取消")
            except Exception:
                out.unlink(missing_ok=True)
                raise
            return out
        media_type = decoder_type_for(source, media_type)
        if media_type == "image" and target in ("gif", "webp"):
            return _convert_animated_image(source, target, output_dir, cancel_event)
    if media_type == "image":
        return _convert_image(source, target, output_dir, stem)
    ffmpeg = paths.find_tool("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("未找到 ffmpeg，无法转换音视频文件")
    return _convert_av(ffmpeg, source, media_type, target, output_dir, stem,
                       duration, progress_cb, cancel_event)


class ConvertWorker(QObject):
    progress = Signal(int)
    finished = Signal(dict)
    error = Signal(str)

    def __init__(self, database, source: Path, media_type: str, target: str,
                 output_dir: Path, duration=None, import_after=True):
        super().__init__()
        self.db = database
        self.source = Path(source)
        self.media_type = media_type
        self.target = target
        self.output_dir = Path(output_dir)
        self.duration = duration
        self.import_after = import_after
        self._cancel = threading.Event()

    def cancel(self):
        self._cancel.set()

    def run(self):
        try:
            out = convert(
                self.source, self.media_type, self.target, self.output_dir,
                duration=self.duration,
                progress_cb=self.progress.emit,
                cancel_event=self._cancel,
            )
            media_id = None
            if self.import_after:
                from .importer import import_files
                stats = import_files(self.db, [out], "", "copy")
                if stats["imported"]:
                    media_id = stats["imported"][0]
                elif stats["duplicates"]:
                    media_id = stats["duplicates"][0]
            self.finished.emit({"path": str(out), "media_id": media_id})
        except Exception as exc:
            self.error.emit(str(exc))
