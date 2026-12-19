"""Generate a smaller, same-format candidate. The caller owns replacement and cleanup."""
import json
import math
import os
import struct
import time
from pathlib import Path

from PIL import Image, PngImagePlugin
from PySide6.QtCore import QProcess

from . import paths


IMAGE_FORMATS = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".webp": "WEBP"}
MAX_PIXELS = 16_000_000
MAX_IMAGE_BYTES = 96 * 1024**2
MAX_VIDEO_BYTES = 8 * 1024**3
MAX_METADATA = 2 * 1024**2


def _png_options(path, image, *, allow_palette=False):
    # Keep text (including iTXt language fields), gamma and colour primaries as
    # their original chunks. Skip private, high-bit-depth and keyed-alpha PNGs.
    palette = allow_palette and image.mode == "P"
    if not palette and image.mode not in {"RGB", "RGBA"}:
        return None
    info = PngImagePlugin.PngInfo()
    metadata_size = 0
    with path.open("rb") as stream:
        stream.seek(8)
        while header := stream.read(8):
            length, kind = struct.unpack(">I4s", header)
            if kind == b"IHDR":
                if length != 13:
                    return None
                data = stream.read(length)
                if palette:
                    if data[8] not in (1, 2, 4, 8) or data[9] != 3:
                        return None
                elif data[8] != 8 or data[9] not in (2, 6):
                    return None
            elif palette and kind in (b"PLTE", b"tRNS"):
                # Only the lossless path expands the palette and checks every
                # RGBA value, including the colour under fully transparent pixels.
                if not 0 < length <= (768 if kind == b"PLTE" else 256):
                    return None
                stream.seek(length, 1)
            elif kind in (b"IDAT", b"IEND", b"iCCP", b"eXIf", b"pHYs"):
                if kind == b"pHYs" and "dpi" not in image.info:
                    # A unitless pHYs chunk describes pixel aspect, not DPI.
                    return None
                stream.seek(length, 1)
            elif kind in (b"tEXt", b"iTXt", b"zTXt", b"gAMA", b"sRGB", b"cHRM"):
                metadata_size += length
                if metadata_size > MAX_METADATA:
                    return None
                info.add(kind, stream.read(length))
            else:
                return None
            stream.seek(4, 1)  # chunk CRC
            if kind == b"IEND":
                if stream.read(1):
                    return None
                return {"pnginfo": info, **{k: image.info[k] for k in ("dpi", "exif", "icc_profile") if k in image.info}}
    return None


def _simple_webp(path):
    with path.open("rb") as stream:
        header = stream.read(12)
        if len(header) != 12 or int.from_bytes(header[4:8], "little") + 8 != path.stat().st_size:
            return False
        while header := stream.read(8):
            kind, size = struct.unpack("<4sI", header)
            if kind not in (b"VP8 ", b"VP8L", b"VP8X", b"ALPH", b"EXIF", b"XMP ", b"ICCP"):
                return False
            stream.seek(size + (size % 2), 1)
        return stream.tell() == path.stat().st_size


def _image_candidate(source, target, fmt, cancelled):
    with Image.open(source) as image:
        if image.format != fmt or image.width * image.height > MAX_PIXELS or getattr(image, "n_frames", 1) != 1:
            return False
        if fmt == "JPEG":
            # Skip embedded previews, compound files and APP markers we cannot
            # reproduce. Keep EXIF byte-for-byte, without rotating the pixels.
            prefixes = {"APP0": b"JFIF\0", "APP1": (b"Exif\0\0", b"http://ns.adobe.com/xap/1.0/\0"),
                        "APP2": b"ICC_PROFILE\0", "COM": b""}
            if image.mode not in ("RGB", "L") or any(
                k not in prefixes or not v.startswith(prefixes[k]) or (k == "APP0" and len(v) != 14)
                for k, v in image.applist
            ):
                return False
            if image.info.get("jfif_unit") == 0 and image.info.get("jfif_density") != (1, 1):
                return False
            # Multiple APP1 records can hold extended EXIF, or duplicate XMP.
            # Pillow only writes a single record of each kind.
            if len({(k, v[:5]) for k, v in image.applist if k != "APP2"}) != sum(
                    k != "APP2" for k, v in image.applist):
                return False
            with source.open("rb") as f:
                f.seek(-2, 2)
                if f.read(2) != b"\xff\xd9":
                    return False
            kwargs = {"quality": 82, **{k: image.info[k] for k in ("exif", "xmp", "icc_profile", "dpi", "comment") if k in image.info}}
        elif fmt == "WEBP":
            if not _simple_webp(source):
                return False
            kwargs = {"quality": 80, "method": 3, "exact": True,
                      **{k: image.info[k] for k in ("exif", "xmp", "icc_profile") if k in image.info}}
        else:
            kwargs = _png_options(source, image)
            if kwargs is None:
                return False
        if cancelled():
            return False
        image.load()
        if fmt == "PNG":
            # Round RGB to 32 levels per channel; leave the alpha plane exact.
            levels = [round(round(i * 31 / 255) * 255 / 31) for i in range(256)]
            lookup = levels * 3 + (list(range(256)) if image.mode == "RGBA" else [])
            with image.point(lookup) as reduced:
                reduced.save(target, format=fmt, **kwargs)
        else:
            image.save(target, format=fmt, **kwargs)
        if cancelled() or target.stat().st_size * 10 > source.stat().st_size * 9:
            return False
        with Image.open(target) as check:
            check.load()
            if check.format != fmt or check.size != image.size or check.mode != image.mode:
                return False
            return all(check.info.get(k) == v for k, v in image.info.items()
                       if k in ("icc_profile", "exif", "xmp", "dpi", "comment", "gamma", "chromaticity", "srgb"))


def _run(args, cancelled, *, probe=False, target=None, limit=0):
    """Bound captured metadata, child lifetime, and an unprofitable encode."""
    proc = QProcess()
    proc.setStandardErrorFile(QProcess.nullDevice())
    if not probe:
        proc.setStandardOutputFile(QProcess.nullDevice())
    buf = bytearray()
    deadline = time.monotonic() + (20 if probe else 1800)
    proc.start(args[0], args[1:])
    try:
        if not proc.waitForStarted(5000):
            raise OSError("无法启动视频处理工具")
        while proc.state() != QProcess.ProcessState.NotRunning:
            proc.waitForFinished(150)
            if probe:
                buf.extend(bytes(proc.readAllStandardOutput()))
            if cancelled() or time.monotonic() >= deadline or len(buf) > MAX_METADATA:
                return None
            if target is not None and target.exists() and target.stat().st_size > limit:
                return None
        if proc.exitStatus() == QProcess.ExitStatus.NormalExit and proc.exitCode() == 0:
            if probe:
                buf.extend(bytes(proc.readAllStandardOutput()))
                if len(buf) > MAX_METADATA:
                    return None
            return bytes(buf)
        return None
    finally:
        if proc.state() != QProcess.ProcessState.NotRunning:
            proc.kill()
            proc.waitForFinished(-1)


def _probe(tool, file, cancelled):
    command = [tool, "-v", "error", "-protocol_whitelist", "file", "-f", "mov",
               "-show_streams", "-show_format", "-show_chapters", "-of", "json", str(file)]
    result = _run(command, cancelled, probe=True)
    return json.loads(result) if result else {}


def _simple_mp4(info, codec="h264"):
    streams = info.get("streams", [])
    if (not 1 <= len(streams) <= 2 or info.get("chapters")
            or info["format"]["tags"].get("major_brand") not in ("isom", "mp41", "mp42", "avc1", "iso2")):
        return False
    video = streams[0]
    duration = float(video.get("duration", 0))
    return (video.get("codec_name") == codec and video.get("codec_tag_string") == ("av01" if codec == "av1" else "avc1")
            and video.get("avg_frame_rate") == video.get("r_frame_rate")
            and video.get("pix_fmt") == "yuv420p" and video.get("field_order") in ("progressive", "unknown")
            and not video.get("closed_captions") and not video.get("side_data_list")
            and not video.get("disposition", {}).get("attached_pic")
            and video.get("color_transfer") not in ("smpte2084", "arib-std-b67")
            and video["width"] * video["height"] <= 4096 * 2160
            and 0 < duration <= 2 * 3600 and int(video.get("nb_frames", 0)) > 0
            and (len(streams) == 1 or streams[1].get("codec_name") == "aac"))


def _same_video(source, output, codec="h264"):
    if not _simple_mp4(output, codec) or len(source["streams"]) != len(output["streams"]):
        return False
    # Container bookkeeping and the encoder name are expected to change.
    ignored_tags = {"major_brand", "minor_version", "compatible_brands", "encoder"}
    for original, candidate in zip([source["format"], *source["streams"]],
                                   [output["format"], *output["streams"]]):
        for key, value in original.get("tags", {}).items():
            if key not in ignored_tags and candidate.get("tags", {}).get(key) != value:
                return False
        for key in ("width", "height", "pix_fmt", "sample_aspect_ratio", "color_range",
                    "color_space", "color_transfer", "color_primaries", "nb_frames", "sample_rate",
                    "channels", "channel_layout", "disposition", "avg_frame_rate"):
            if codec == "av1" and key == "color_range" and {original.get(key), candidate.get(key)} <= {None, "tv"}:
                continue
            if original.get(key) != candidate.get(key):
                return False
        for key in ("duration", "start_time"):
            if not math.isclose(float(original.get(key, 0)), float(candidate.get(key, 0)), abs_tol=.002):
                return False
    return True


def _video_candidate(source, target, cancelled, av1_quality=None):
    ffmpeg, ffprobe = paths.find_tool("ffmpeg"), paths.find_tool("ffprobe")
    if not ffmpeg or not ffprobe:
        return False
    original = _probe(ffprobe, source, cancelled)
    if not _simple_mp4(original) or cancelled():
        return False
    codec = "av1" if av1_quality else "h264"
    encoder = ["libx264", "-threads:v", "1", "-preset", "veryfast", "-crf", "25"]
    if av1_quality:
        crf = {"high": "30", "balanced": "37", "small": "42"}[av1_quality]
        encoder = ["libaom-av1", "-threads:v", "2", "-cpu-used", "6", "-row-mt", "1",
                   "-b:v", "0", "-crf", crf]
    command = [ffmpeg, "-nostdin", "-y", "-v", "error", "-xerror", "-protocol_whitelist", "file",
               "-threads", "1", "-noautorotate", "-f", "mov", "-i", str(source),
               "-map", "0", "-map_metadata", "0", "-c:v", *encoder, "-fps_mode", "passthrough", "-c:a", "copy",
               "-movflags", "+faststart", "-f", "mp4", str(target)]
    limit = source.stat().st_size * 9 // 10
    if _run(command, cancelled, target=target, limit=limit) is None or target.stat().st_size > limit:
        return False
    return _same_video(original, _probe(ffprobe, target, cancelled), codec)


def encode_candidate(source: Path, target: Path, cancelled=lambda: False) -> bool:
    """Write caller-owned temporary target. True means validated and >=10% smaller.

    Only the caller may publish or delete the candidate. A false return can
    leave a partial/cancelled output, but never changes the source file.
    """
    source, target = Path(source), Path(target)
    if target.is_symlink() or (target.exists() and os.path.samefile(source, target)):
        raise ValueError("候选文件须与原件分开存放")
    if cancelled():
        return False
    ext = source.suffix.lower()
    size = source.stat().st_size
    if size < 4096:
        return False
    try:
        if ext in IMAGE_FORMATS and size <= MAX_IMAGE_BYTES:
            return _image_candidate(source, target, IMAGE_FORMATS[ext], cancelled)
        if ext == ".mp4" and size <= MAX_VIDEO_BYTES:
            return _video_candidate(source, target, cancelled)
    except (Image.DecompressionBombError, ValueError, KeyError, TypeError, SyntaxError, struct.error):
        # Malformed/unsupported input is never a valid replacement.
        return False
    return False
