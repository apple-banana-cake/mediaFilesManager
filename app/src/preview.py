"""Bounded-size image/video decoder shared by the web preview service."""
from pathlib import Path

from PIL import Image, ImageOps
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QImageReader
from . import paths
from .importer import _run, decoder_type_for
from .lossy_storage import MAX_IMAGE_BYTES, MAX_PIXELS


def _pillow_preview(path, size):
    """Some Qt installations lack AVIF or WebP image plugins."""
    try:
        if Path(path).stat().st_size > MAX_IMAGE_BYTES:
            return QImage()
        with Image.open(path, formats=("AVIF", "WEBP")) as image:
            if image.width * image.height > MAX_PIXELS:
                return QImage()
            ImageOps.exif_transpose(image, in_place=True)
            image.thumbnail((size.width(), size.height()), Image.Resampling.LANCZOS)
            rgba = image.convert("RGBA")
            return QImage(rgba.tobytes(), rgba.width, rgba.height, rgba.width * 4,
                          QImage.Format.Format_RGBA8888).copy()
    except (OSError, KeyError, SyntaxError, ValueError, Image.DecompressionBombError):
        return QImage()


def decode_original(path, kind, size, *, representative=False):
    kind = decoder_type_for(path, kind)
    if kind == "image":
        reader = QImageReader(str(path))
        reader.setAutoTransform(True)
        dimensions = reader.size()
        if dimensions.isValid() and (dimensions.width() > size.width() or dimensions.height() > size.height()):
            reader.setScaledSize(dimensions.scaled(size, Qt.KeepAspectRatio))
        decoded = reader.read()
        if decoded.isNull() and Path(path).suffix.lower() in (".avif", ".webp"):
            return _pillow_preview(path, size)
        return decoded
    if kind == "video":
        tool = paths.find_tool("ffmpeg")
        if tool:
            # Posters start with playback. AI tagging samples one second in when available.
            seek_options = (("-ss", "1"), ()) if representative else ((),)
            for seek in seek_options:
                result = _run([
                    tool, "-v", "error", *seek, "-i", str(path),
                    "-map", "0:V:0", "-frames:v", "1", "-vf",
                    f"scale='min(iw,{size.width()})':'min(ih,{size.height()})':force_original_aspect_ratio=decrease",
                    "-threads", "1", "-f", "image2pipe", "-vcodec", "png", "pipe:1",
                ], timeout=15)
                if result and result.returncode == 0:
                    image = QImage.fromData(result.stdout)
                    if not image.isNull():
                        return image
    return QImage()


