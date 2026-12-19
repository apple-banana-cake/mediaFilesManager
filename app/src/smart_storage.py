"""Bounded, non-publishing conversions used by both estimates and storage maintenance."""
import hashlib
import struct
from pathlib import Path

from PIL import Image, ImageOps

from . import lossy_storage as codec

# Do not silently discard colour profiles, comments, density or unrecognised
# metadata when changing containers. Animated GIFs have a separate memory cap.
MAX_ANIMATION_PIXELS = 24_000_000
MAX_FRAMES = 300


def output_suffix(kind, suffix, mode):
    ext = suffix.lower()
    if mode in ("smart", "compact"):
        if (kind, ext) in (("image", ".png"), ("animation", ".gif")):
            return ".webp"
        if mode == "compact":
            if kind == "image" and ext in (".jpg", ".jpeg"):
                return ".avif"
            if kind == "video" and ext == ".mp4":
                return ".mp4"
    return None


def eligible_size(kind, size):
    limit = codec.MAX_VIDEO_BYTES if kind == "video" else codec.MAX_IMAGE_BYTES
    return 4096 <= (size or 0) <= limit


def _png(source, image, target):
    """Write a verified WebP, or return the reason for keeping the source."""
    if image.format != "PNG" or image.n_frames != 1:
        return "unsupported"
    options = codec._png_options(source, image, allow_palette=True)
    if not options:
        return "unsupported"
    # Text keys can collide with Pillow's built-in fields (e.g. transparency).
    # Reject non-transferable chunks before decoding the full raster.
    if options["pnginfo"].chunks or "dpi" in options or image.getexif().get(274, 1) != 1:
        return "metadata"
    image.load()
    metadata = {k: image.info[k] for k in ("icc_profile", "exif") if k in image.info}
    extra = image.info.keys() - metadata.keys()
    if extra and not (image.mode == "P" and extra == {"transparency"}):
        return "metadata"
    pixels = image.convert("RGBA") if image.mode == "P" else image
    pixels.save(target, "WEBP", lossless=True, exact=True, method=6, **metadata)
    with Image.open(target) as decoded:
        if (decoded.format != "WEBP" or decoded.size != image.size or decoded.n_frames != 1
                or any(decoded.info.get(k) != v for k, v in metadata.items())):
            return "verification"
        for y in range(0, pixels.height, 256):
            box = (0, y, pixels.width, min(y + 256, pixels.height))
            if decoded.crop(box).convert("RGBA").tobytes() != pixels.crop(box).convert("RGBA").tobytes():
                return "verification"
    return None


def _gif(image, target, cancelled):
    if image.format != "GIF" or image.info.get("loop") != 0:
        return "unsupported"
    frames, delays = [], []
    for index in range(MAX_FRAMES + 1):
        if cancelled():
            return "cancelled"
        try:
            image.seek(index)
        except EOFError:
            break
        if index == MAX_FRAMES or image.width * image.height * (index + 1) > MAX_ANIMATION_PIXELS:
            return "limits"
        if set(image.info) - {"version", "background", "extension", "loop", "duration", "transparency"}:
            return "metadata"
        if image.info.get("duration", 0) < 20:
            return "unsupported"
        frames.append(image.convert("RGBA"))
        delays.append(image.info["duration"])
    if len(frames) < 2:
        return "unsupported"
    frames[0].save(target, "WEBP", save_all=True, append_images=frames[1:], loop=0,
                   duration=delays, lossless=True, exact=True, method=4)
    with Image.open(target) as decoded:
        if decoded.n_frames != len(frames) or decoded.info.get("loop") != 0:
            return "verification"
        for i, frame in enumerate(frames):
            if cancelled():
                return "cancelled"
            decoded.seek(i)
            rgba = decoded.convert("RGBA")
            if (rgba.size != frame.size or rgba.tobytes() != frame.tobytes()
                    or decoded.info.get("duration") != delays[i]):
                return "verification"
    return None


def _jpeg(source, image, target, quality):
    if image.format != "JPEG" or image.mode != "RGB" or image.getexif().get(274, 1) != 1:
        return False
    if any(k not in ("APP0", "APP1", "APP2") for k, _ in image.applist):
        return False
    # Reject embedded previews, extra streams and metadata that cannot round trip.
    names = [k for k, _ in image.applist if k != "APP2"]
    if len(names) != len(set(names)) or image.info.get("jfif_unit", 0) or image.info.get("jfif_density", (1, 1)) != (1, 1):
        return False
    for key, value in image.applist:
        if key == "APP0" and (len(value) != 14 or not value.startswith(b"JFIF\0")):
            return False
        if key == "APP1" and not value.startswith(b"Exif\0\0"):
            return False
        if key == "APP2" and (not value.startswith(b"ICC_PROFILE\0") or not image.info.get("icc_profile")):
            return False
    with source.open("rb") as stream:
        stream.seek(-2, 2)
        if stream.read() != b"\xff\xd9":
            return False
    metadata = {k: image.info[k] for k in ("icc_profile", "exif") if k in image.info}
    if "AVIF" not in Image.SAVE:
        Image.init()
        if "AVIF" not in Image.SAVE:
            return False
    image.save(target, "AVIF", quality={"high": 80, "balanced": 65, "small": 50}[quality],
               speed=6, max_threads=2, **metadata)
    with Image.open(target) as decoded:
        decoded.load()
        return (decoded.format == "AVIF" and decoded.size == image.size and decoded.n_frames == 1
                and all(decoded.info.get(k) == v for k, v in metadata.items()))


def encode(source, target, kind, mode, quality, cancelled):
    """Return a validated extension or None. Only the caller may install the output."""
    return encode_trial(source, target, kind, mode, quality, cancelled)[0]


def encode_trial(source, target, kind, mode, quality, cancelled):
    """Share the install checks with the estimator and expose only a reason code."""
    ext = output_suffix(kind, source.suffix, mode)
    size = source.stat().st_size
    if not ext or not eligible_size(kind, size) or cancelled():
        return None, "unsupported"
    try:
        if ext == ".mp4":
            reason = None if codec._video_candidate(source, target, cancelled, quality) else "unsupported"
        else:
            with Image.open(source) as image:
                if image.width * image.height > codec.MAX_PIXELS:
                    return None, "limits"
                if ext == ".avif":
                    reason = None if _jpeg(source, image, target, quality) else "unsupported"
                elif kind == "animation":
                    reason = _gif(image, target, cancelled)
                else:
                    reason = _png(source, image, target)
        if reason or cancelled():
            return None, reason or "cancelled"
        if not 0 < target.stat().st_size * 10 <= size * 9:
            return None, "savings"
        return ext, None
    except (Image.DecompressionBombError, OSError, ValueError, KeyError, TypeError, SyntaxError,
            EOFError, OverflowError, IndexError, struct.error):
        return None, "error"


def pixel_digest(path: Path):
    """Compare display-oriented 8-bit RGBA, including hidden RGB and colour profile."""
    if path.stat().st_size > codec.MAX_IMAGE_BYTES:
        return None
    with Image.open(path) as image:
        if (image.mode not in ("RGB", "RGBA", "P", "L", "LA") or image.width * image.height > codec.MAX_PIXELS
                or getattr(image, "n_frames", 1) != 1):
            return None
        if image.format == "PNG":
            with path.open("rb") as stream:
                if stream.read(25)[24] > 8:
                    return None
        if image.format == "AVIF" and image.info.get("bit_depth", 8) > 8:
            return None
        ImageOps.exif_transpose(image, in_place=True)
        digest = hashlib.sha256(struct.pack(">II", *image.size))
        for field in ("icc_profile", "gamma", "chromaticity", "srgb"):
            value = image.info.get(field)
            digest.update(hashlib.sha256(value if isinstance(value, bytes) else repr(value).encode()).digest())
        rgba = image.convert("RGBA")
        for y in range(0, image.height, 256):
            digest.update(rgba.crop((0, y, image.width, min(y + 256, image.height))).tobytes())
        return digest.digest()
