"""Short, in-memory WebM segments for codecs missing in Qt WebEngine."""

import io
import json
import math
import subprocess
import threading
import time
import wave
from collections import OrderedDict
from contextlib import contextmanager

from .. import paths


SEGMENT_SECONDS = 3
MAX_SEGMENT = 12 * 1024 * 1024
FORMATS = "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,flv,asf,mpeg,mpegts,mp3,ogg,flac,wav,aac"
INPUT_OPTIONS = ("-v", "error", "-protocol_whitelist", "file", "-format_whitelist", FORMATS)


def _run(command, cancelled):
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process:
        deadline = time.monotonic() + 25
        try:
            while not cancelled():
                try:
                    data, _ = process.communicate(timeout=.2)
                    if process.returncode or not data:
                        raise ValueError("无法解码这份媒体，请检查原文件和 FFmpeg。")
                    return data
                except subprocess.TimeoutExpired:
                    if time.monotonic() >= deadline:
                        raise ValueError("视频片段处理超时，请重试。")
            raise ConnectionAbortedError()
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()


class InlinePlayback:
    def __init__(self):
        self.slots = threading.BoundedSemaphore(2)
        self._lock = threading.Lock()
        self._metadata = OrderedDict()

    @contextmanager
    def _slot(self, cancelled):
        while not self.slots.acquire(timeout=.1):
            if cancelled():
                raise ConnectionAbortedError()
        try:
            if cancelled():
                raise ConnectionAbortedError()
            yield
        finally:
            self.slots.release()

    def _probe(self, path, cancelled):
        # Reuse just duration and audio codec, never the media or encoded segments.
        stat = path.stat()
        key = (path, stat.st_size, stat.st_mtime_ns)
        with self._lock:
            if key in self._metadata:
                self._metadata.move_to_end(key)
                return self._metadata[key]
        ffprobe = paths.find_tool("ffprobe")
        if not ffprobe:
            raise ValueError("请安装 ffprobe 以读取音视频信息。")
        info = json.loads(_run([ffprobe, *INPUT_OPTIONS, "-of", "json", "-show_entries",
                                "format=duration:stream=codec_type,codec_name,duration", str(path)], cancelled))
        streams = info.get("streams", [])
        duration = info.get("format", {}).get("duration") or next(
            (s["duration"] for s in streams if s.get("duration")), 0)
        result = float(duration), next((s.get("codec_name") for s in streams if s.get("codec_type") == "audio"), None)
        with self._lock:
            self._metadata[key] = result
            if len(self._metadata) > 64:
                self._metadata.popitem(last=False)
        return result

    def needs_aac_decoder(self, path, cancelled):
        # A VP9 or AV1 picture can play while Qt silently drops the AAC track.
        if path.suffix.lower() not in (".mp4", ".mov", ".mkv", ".flv") or not paths.find_tool("ffmpeg"):
            return False
        with self._slot(cancelled):
            return self._probe(path, cancelled)[1] == "aac"

    def source_clip(self, path, start, cancelled):
        """Return at most 20 seconds of mono audio without file tags or video."""
        if type(start) not in (float, int) or not 0 <= start <= 2**31 - 1:
            raise ValueError("请选择有效的声音起点。")
        ffmpeg = paths.find_tool("ffmpeg")
        if not ffmpeg:
            raise ValueError("未找到 FFmpeg，请改用原文件识别。")
        rate, seconds = 22050, 20
        limit = rate * seconds * 2
        with self._slot(cancelled):
            try:
                pcm = _run([ffmpeg, "-nostdin", *INPUT_OPTIONS, "-ss", str(start), "-threads", "2",
                            "-i", str(path), "-t", str(seconds), "-map", "0:a:0", "-vn",
                            "-ar", str(rate), "-ac", "1", "-fs", str(limit), "-f", "s16le", "pipe:1"],
                           cancelled)
            except ValueError as exc:
                raise ValueError("未能截取声音，请确认文件有音轨并将播放位置移到结尾前。") from exc
        output = io.BytesIO()
        with wave.open(output, "wb") as audio:
            audio.setparams((1, 2, rate, 0, "NONE", "not compressed"))
            audio.writeframes(pcm[:limit])
        return output.getvalue()

    def segment(self, path, kind, start, preview, cancelled):
        if type(start) is not int or start < 0 or start > 2**31-1 or type(preview) is not bool:
            raise ValueError("播放位置无效")
        if not path.is_file() or kind not in ("video", "audio"):
            raise FileNotFoundError("没有可播放的音视频")
        ffmpeg = paths.find_tool("ffmpeg")
        if not ffmpeg:
            raise ValueError("该编码需要 FFmpeg 和 ffprobe 才能在桌面版播放。")
        with self._slot(cancelled):
            duration, audio = self._probe(path, cancelled)
            if not math.isfinite(duration) or not 0 <= start < duration:
                raise ValueError("无法读取媒体时长或播放位置超出范围。")
            command = [ffmpeg, "-nostdin", *INPUT_OPTIONS, "-ss", str(start), "-threads", "2",
                       "-i", str(path), "-t", str(SEGMENT_SECONDS), "-map_metadata", "-1"]
            codecs = []
            if kind == "video":
                limit = 640 if preview else 1920
                scale = (f"scale='min(iw,{limit})':'min(ih,{limit})':"
                         "force_original_aspect_ratio=decrease:force_divisible_by=2")
                command += ["-map", "0:V:0", "-vf", scale, "-pix_fmt", "yuv420p",
                            "-c:v", "libvpx", "-deadline", "realtime", "-cpu-used", "6",
                            "-threads", "2", "-lag-in-frames", "0", "-b:v", "1M" if preview else "6M",
                            "-crf", "10", "-fpsmax", "30" if preview else "60"]
                codecs.append("vp8")
            if audio:
                # Vorbis avoids the Opus pre-skip that can put interleaved
                # WebM block timestamps out of order for Chromium's MSE parser.
                command += ["-map", "0:a:0", "-c:a", "libvorbis", "-ac", "2", "-ar", "48000", "-q:a", "5"]
                codecs.append("vorbis")
            if not codecs:
                raise ValueError("没有可播放的音轨")
            command += ["-fs", str(MAX_SEGMENT), "-f", "webm", "pipe:1"]
            data = _run(command, cancelled)
            if len(data) >= MAX_SEGMENT:
                raise ValueError("视频片段过大，无法预览。")
            return data, duration, ",".join(codecs)
