"""Lossless storage for registered originals. Run apply_mode on a worker.

NTFS keeps the ordinary file and handles random reads itself. There is no
second file, recovery journal, decompression cache, or special reader.
"""

import ctypes
import os
import shutil
import stat
import zlib
from pathlib import Path

from . import paths


_KiB = 1024
_MiB = 1024 * _KiB
_MIN_SIZE = 64 * _KiB
# Maximum logical size and maximum sampled compressed/original ratio.
_POLICIES = {"balanced": (32 * _MiB, 0.75), "space": (30 * 1024 * _MiB, 0.9375)}
_SAMPLE = 16 * _KiB
_RESERVE = 16 * _MiB

if os.name == "nt":
    import msvcrt
    from ctypes import wintypes as wt

    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _dword_p = ctypes.POINTER(wt.DWORD)

    def _api(name, restype, *argtypes):
        fn = getattr(_kernel, name)
        fn.restype, fn.argtypes = restype, argtypes
        return fn

    _volume_path = _api("GetVolumePathNameW", wt.BOOL, wt.LPCWSTR, wt.LPWSTR, wt.DWORD)
    _drive_type = _api("GetDriveTypeW", wt.UINT, wt.LPCWSTR)
    _volume_info = _api("GetVolumeInformationW", wt.BOOL, wt.LPCWSTR, wt.LPWSTR, wt.DWORD,
                        _dword_p, _dword_p, _dword_p, wt.LPWSTR, wt.DWORD)
    _disk_info = _api("GetDiskFreeSpaceW", wt.BOOL, wt.LPCWSTR,
                      _dword_p, _dword_p, _dword_p, _dword_p)
    _final_name = _api("GetFinalPathNameByHandleW", wt.DWORD, wt.HANDLE, wt.LPWSTR,
                       wt.DWORD, wt.DWORD)
    _ioctl = _api("DeviceIoControl", wt.BOOL, wt.HANDLE, wt.DWORD, wt.LPVOID, wt.DWORD,
                  wt.LPVOID, wt.DWORD, _dword_p, wt.LPVOID)
    _current_thread = _api("GetCurrentThread", wt.HANDLE)
    _thread_priority = _api("SetThreadPriority", wt.BOOL, wt.HANDLE, ctypes.c_int)
    _read_info = _api("GetFileInformationByHandleEx", wt.BOOL, wt.HANDLE, ctypes.c_int,
                      wt.LPVOID, wt.DWORD)

    class _FileStandardInfo(ctypes.Structure):
        _fields_ = [("allocation", ctypes.c_int64), ("end", ctypes.c_int64),
                    ("links", wt.DWORD), ("delete_pending", wt.BOOLEAN), ("directory", wt.BOOLEAN)]


def begin_background_io():
    """Call once from a dedicated, disposable maintenance thread only."""
    if os.name == "nt":
        # THREAD_MODE_BACKGROUND_BEGIN lowers resource scheduling priorities
        # (including I/O), and disappears with the thread. Failure is harmless.
        _thread_priority(_current_thread(), 0x00010000)


def _local_drive(path):
    return (bool(path.anchor) and not path.anchor.startswith("\\\\")
            and _drive_type(path.anchor) in (2, 3, 6))  # removable, fixed, RAM disk


def support_status(root: Path) -> bool:
    """Read-only volume probe; do not try to compress a test file in the library."""
    if os.name != "nt" or not _local_drive(Path(root)):
        return False
    volume = ctypes.create_unicode_buffer(32768)
    fs = ctypes.create_unicode_buffer(64)
    flags, sectors, sector_size = wt.DWORD(), wt.DWORD(), wt.DWORD()
    return bool(
        _volume_path(str(root), volume, len(volume))
        and _drive_type(volume) in (2, 3, 6)
        and _volume_info(volume, None, 0, None, None, ctypes.byref(flags), fs, len(fs))
        and fs.value.upper() == "NTFS"
        and flags.value & 0x10  # FILE_FILE_COMPRESSION
        and not flags.value & 0x80000  # FILE_READ_ONLY_VOLUME
        and _disk_info(volume, ctypes.byref(sectors), ctypes.byref(sector_size), None, None)
        and 0 < sectors.value * sector_size.value <= 4096
    )


def _promising(stream, size, ratio):
    # Independently sample both ends and the middle. A zlib level-1 probe
    # estimates redundancy; it neither determines nor guarantees NTFS savings.
    output_size = 0
    for offset in (0, (size - _SAMPLE) // 2, size - _SAMPLE):
        stream.seek(offset)
        sample = stream.read(_SAMPLE)
        if len(sample) != _SAMPLE:
            return False
        output_size += len(zlib.compress(sample, 1))
    return output_size <= 3 * _SAMPLE * ratio


def _handle_path(handle):
    name = ctypes.create_unicode_buffer(32768)
    length = _final_name(handle, name, len(name), 0)
    if not 0 < length < len(name):
        raise ctypes.WinError(ctypes.get_last_error())
    # Normalize the extended Win32 spelling to the spelling returned by resolve.
    value = name.value
    if value.startswith("\\\\?\\UNC\\"):
        value = "\\\\" + value[8:]
    elif value.startswith("\\\\?\\"):
        value = value[4:]
    return Path(value)


def _set_compression(handle, enabled):
    # FSCTL_SET_COMPRESSION from winioctl.h. COMPRESSION_FORMAT_DEFAULT / NONE.
    compression = wt.USHORT(1 if enabled else 0)
    returned = wt.DWORD()
    if not _ioctl(handle, 0x0009C040, ctypes.byref(compression), ctypes.sizeof(compression),
                  None, 0, ctypes.byref(returned), None):
        raise ctypes.WinError(ctypes.get_last_error())


def library_file(file):
    """Allow paths below the library root, excluding symlinks and Windows reparse points."""
    rel = Path(file).relative_to(paths.MEDIA_DIR)
    if not rel.parts or any(part == ".." or ":" in part for part in rel.parts):
        raise ValueError("invalid library path")
    file = paths.MEDIA_DIR.resolve(strict=True)
    for part in rel.parts:
        file /= part
        info = file.lstat()
        is_reparse = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        if stat.S_ISLNK(info.st_mode) or is_reparse:
            raise ValueError("linked library path")
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("expected a regular media file")
    return file, info


def disk_allocation(file):
    """Allocated data bytes and filesystem identity, without reading the contents."""
    try:
        file, info = library_file(file)
        return file_allocation(file, info)
    except (ValueError, RuntimeError, OSError):
        return None, None


def file_allocation(file, info):
    """Measure a previously validated regular file (including an owned staging file)."""
    try:
        if os.name == "nt":
            if info.st_file_attributes & stat.FILE_ATTRIBUTE_OFFLINE:
                return None, None
            with file.open("rb", buffering=0) as stream:
                handle = msvcrt.get_osfhandle(stream.fileno())
                if _handle_path(handle) != file:
                    return None, None
                info = os.fstat(stream.fileno())
                allocation = _FileStandardInfo()
                if not _read_info(handle, 1, ctypes.byref(allocation), ctypes.sizeof(allocation)):
                    return None, None
                size = allocation.allocation
        elif hasattr(info, "st_blocks"):
            size = info.st_blocks * 512
        else:
            return None, None
        identity = f"{info.st_dev}:{info.st_ino}" if info.st_ino else None
        return size, identity
    except (ValueError, RuntimeError, OSError):
        return None, None


def apply_mode(file: Path, mode: str) -> str:
    """Best-effort; callers select registered media rows, never directory entries.

    compressed/decompressed: compression state changed; unchanged: already in the
    requested state; skipped: policy/safety check; unsupported: filesystem;
    failed: insufficient space, inaccessible or I/O error. No action overwrites media bytes.
    """
    if mode not in (*_POLICIES, "speed"):
        return "skipped"
    if os.name != "nt":
        return "unsupported"
    try:
        if not _local_drive(paths.MEDIA_DIR):
            return "unsupported"
        root = paths.MEDIA_DIR.resolve(strict=True)
        if not _local_drive(root):
            return "unsupported"
        file, before = library_file(file)
        if before.st_nlink != 1:
            return "skipped"
        attrs = before.st_file_attributes
        if attrs & (stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_ENCRYPTED
                    | stat.FILE_ATTRIBUTE_SPARSE_FILE | stat.FILE_ATTRIBUTE_OFFLINE):
            return "skipped"
        compress = mode != "speed"
        if bool(attrs & stat.FILE_ATTRIBUTE_COMPRESSED) == compress:
            return "unchanged"
        if compress:
            maximum, ratio = _POLICIES[mode]
            if not _MIN_SIZE <= before.st_size <= maximum:
                return "skipped"
        if not support_status(root):
            return "unsupported"
        if not compress and shutil.disk_usage(file.parent).free < before.st_size + _RESERVE:
            # Conservative: do not risk filling the volume, even if very little
            # of the logical file is currently allocated.
            return "failed"
        with file.open("r+b", buffering=0) as stream:
            handle = msvcrt.get_osfhandle(stream.fileno())
            current = os.fstat(stream.fileno())
            if (_handle_path(handle) != file or not os.path.samestat(before, current)
                    or current.st_nlink != 1 or current.st_size != before.st_size):
                return "skipped"
            if compress and not _promising(stream, current.st_size, ratio):
                return "skipped"
            _set_compression(handle, compress)
        return "compressed" if compress else "decompressed"
    except (ValueError, RuntimeError):  # outside the library, invalid path or symlink loop
        return "skipped"
    except OSError as exc:
        if getattr(exc, "winerror", None) in (1, 50):  # invalid function / not supported
            return "unsupported"
        return "failed"
