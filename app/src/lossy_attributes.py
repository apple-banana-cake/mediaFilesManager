"""Filesystem metadata that should travel with a lossy replacement of a media file."""
import os
import stat
import sys
from pathlib import Path


if os.name == "nt":
    import ctypes as ct
    from ctypes import wintypes as wt

    _kernel = ct.WinDLL("kernel32", use_last_error=True)
    _advapi = ct.WinDLL("advapi32", use_last_error=True)

    def _api(lib, name, result, *args):
        fn = getattr(lib, name)
        fn.restype, fn.argtypes = result, args
        return fn

    class _Stream(ct.Structure):
        _fields_ = [("size", ct.c_longlong), ("name", wt.WCHAR * (260 + 36))]

    _volume_path = _api(_kernel, "GetVolumePathNameW", wt.BOOL, wt.LPCWSTR, wt.LPWSTR, wt.DWORD)
    _dword_p = ct.POINTER(wt.DWORD)
    _volume_info = _api(_kernel, "GetVolumeInformationW", wt.BOOL, wt.LPCWSTR, wt.LPWSTR, wt.DWORD,
                        _dword_p, _dword_p, _dword_p, wt.LPWSTR, wt.DWORD)
    _first = _api(_kernel, "FindFirstStreamW", wt.HANDLE, wt.LPCWSTR, ct.c_int, ct.POINTER(_Stream), wt.DWORD)
    _next = _api(_kernel, "FindNextStreamW", wt.BOOL, wt.HANDLE, ct.POINTER(_Stream))
    _find_close = _api(_kernel, "FindClose", wt.BOOL, wt.HANDLE)
    _get_sd = _api(_advapi, "GetFileSecurityW", wt.BOOL, wt.LPCWSTR, wt.DWORD, ct.c_void_p, wt.DWORD, _dword_p)
    _get_dacl = _api(_advapi, "GetSecurityDescriptorDacl", wt.BOOL, ct.c_void_p, ct.POINTER(wt.BOOL),
                     ct.POINTER(ct.c_void_p), ct.POINTER(wt.BOOL))
    _set_file_sd = _api(_advapi, "SetFileSecurityW", wt.BOOL, wt.LPCWSTR, wt.DWORD, ct.c_void_p)
    _set_control = _api(_advapi, "SetSecurityDescriptorControl", wt.BOOL, ct.c_void_p, wt.WORD, wt.WORD)
    _sd_control = _api(_advapi, "GetSecurityDescriptorControl", wt.BOOL, ct.c_void_p,
                       ct.POINTER(wt.WORD), _dword_p)
    _open = _api(_kernel, "CreateFileW", wt.HANDLE, wt.LPCWSTR, wt.DWORD, wt.DWORD,
                 ct.c_void_p, wt.DWORD, wt.DWORD, wt.HANDLE)
    _time_p = ct.POINTER(wt.FILETIME)
    _read_times = _api(_kernel, "GetFileTime", wt.BOOL, wt.HANDLE, _time_p, _time_p, _time_p)
    _write_times = _api(_kernel, "SetFileTime", wt.BOOL, wt.HANDLE, _time_p, _time_p, _time_p)
    _close = _api(_kernel, "CloseHandle", wt.BOOL, wt.HANDLE)
    _INVALID_HANDLE = wt.HANDLE(-1).value

    def _only_main_stream(path):
        item = _Stream()
        handle = _first(path, 0, ct.byref(item), 0)
        if handle == _INVALID_HANDLE:
            return ct.get_last_error() == 38  # ERROR_HANDLE_EOF on an empty file
        try:
            while item.name == "::$DATA":
                if not _next(handle, ct.byref(item)):
                    return ct.get_last_error() == 38
            return False
        finally:
            _find_close(handle)

    def _security_descriptor(path):
        # Owner/group/DACL and mandatory integrity label are readable without
        # the elevated audit privilege required to inspect a full audit SACL.
        flags = 0x01 | 0x02 | 0x04 | 0x10
        needed = wt.DWORD()
        _get_sd(path, flags, None, 0, ct.byref(needed))
        if not 0 < needed.value <= 1024 * 1024:
            return None
        buf = ct.create_string_buffer(needed.value)
        if _get_sd(path, flags, buf, len(buf), ct.byref(needed)):
            return buf
        return None

    def _preserve_acl(source, candidate):
        original = _security_descriptor(source)
        current = _security_descriptor(candidate)
        if original is None or current is None:
            return False
        if original.raw == current.raw:
            return True
        control, revision = wt.WORD(), wt.DWORD()
        if not _sd_control(original, ct.byref(control), ct.byref(revision)):
            return False
        dacl, present, defaulted = ct.c_void_p(), wt.BOOL(), wt.BOOL()
        if not _get_dacl(original, ct.byref(present), ct.byref(dacl), ct.byref(defaulted)) or not present:
            return False
        # SetNamedSecurityInfo re-inherits from the staging folder, which can
        # have a different DACL (notably a private TemporaryDirectory). Copy
        # the file's DACL as a unit. Request auto-inheritance only when the
        # source already has SE_DACL_AUTO_INHERITED, and verify the full result.
        descriptor = ct.create_string_buffer(original.raw, len(original))
        if control.value & 0x0400 and not _set_control(descriptor, 0x0100, 0x0100):
            return False
        if not _set_file_sd(candidate, 0x04, descriptor):
            return False
        current = _security_descriptor(candidate)
        # Do not install if ownership, label or access rules differ.
        return current is not None and current.raw == original.raw

    def _copy_times(source, candidate):
        birth, access = wt.FILETIME(), wt.FILETIME()
        src = _open(source, 0x80, 7, None, 3, 0x00200000, None)  # FILE_READ_ATTRIBUTES
        if src == _INVALID_HANDLE:
            return False
        try:
            if not _read_times(src, ct.byref(birth), ct.byref(access), None):
                return False
        finally:
            _close(src)
        dest = _open(candidate, 0x100, 7, None, 3, 0x00200000, None)  # FILE_WRITE_ATTRIBUTES
        if dest == _INVALID_HANDLE:
            return False
        try:
            return bool(_write_times(dest, ct.byref(birth), ct.byref(access), None))
        finally:
            _close(dest)

    def _windows_attributes(source, candidate, original):
        # Special files (including read-only, hidden, encrypted, offline and
        # reparse points) need semantics beyond a regular media replacement.
        ordinary = stat.FILE_ATTRIBUTE_ARCHIVE | stat.FILE_ATTRIBUTE_NORMAL | stat.FILE_ATTRIBUTE_COMPRESSED
        if original.st_file_attributes & ~ordinary:
            return False
        volume = ct.create_unicode_buffer(32768)
        flags = wt.DWORD()
        if not _volume_path(source, volume, len(volume)) or not _volume_info(
                volume.value, None, 0, None, None, ct.byref(flags), None, 0):
            return False
        if flags.value & 0x40000 and not (_only_main_stream(source) and _only_main_stream(candidate)):
            return False
        return (not flags.value & 8 or _preserve_acl(source, candidate)) and _copy_times(source, candidate)


def _linux_attributes(source, candidate, original, current):
    # POSIX ACLs, security labels and user attributes use the Linux xattr API.
    # A platform without access to all these attributes cannot verify a copy.
    if sys.platform != "linux" or not hasattr(os, "listxattr"):
        return False
    if original.st_mode & (stat.S_ISUID | stat.S_ISGID) or not original.st_mode & 0o222:
        return False
    if (original.st_uid, original.st_gid) != (current.st_uid, current.st_gid):
        os.chown(candidate, original.st_uid, original.st_gid)
    os.chmod(candidate, stat.S_IMODE(original.st_mode))
    names = set(os.listxattr(source))
    existing = set(os.listxattr(candidate))
    for key in existing - names:
        os.removexattr(candidate, key)
    for key in names:
        value = os.getxattr(source, key)
        if key not in existing or os.getxattr(candidate, key) != value:
            os.setxattr(candidate, key, value)
    os.utime(candidate, ns=(original.st_atime_ns, current.st_mtime_ns))
    return stat.S_IMODE(candidate.stat().st_mode) == stat.S_IMODE(original.st_mode)


def prepare_replacement(source: Path, candidate: Path) -> bool:
    """Copy/verify access rules before staging private content and before commit.

    Leave the candidate's modification time intact so clients revalidate it.
    Unsupported metadata, alternate streams, or permission errors skip the file.
    """
    try:
        original, current = source.lstat(), candidate.lstat()
        if (not stat.S_ISREG(original.st_mode) or not stat.S_ISREG(current.st_mode) or
                original.st_nlink != 1 or current.st_nlink != 1 or
                os.path.samestat(original, current) or original.st_dev != current.st_dev):
            return False
        if os.name == "nt":
            if current.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                return False
            return _windows_attributes(str(source), str(candidate), original)
        return _linux_attributes(source, candidate, original, current)
    except (OSError, NotImplementedError):
        return False
