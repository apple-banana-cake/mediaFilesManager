"""Stage and install a verified encoding, including recoverable suffix changes."""

from contextlib import contextmanager
import os
import stat
from types import SimpleNamespace

from . import group_files, media_storage, paths, settings


def _linked(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


@contextmanager
def staging_file(*, cleanup_only=False):
    # A fixed, locked scratch file lives outside media scans/exports. On a crash
    # the OS releases the lock; the next process can discard the interrupted encode.
    directory = paths.DATA_DIR / ".mfm-lossy-work"
    if cleanup_only and not directory.exists():
        yield None
        return
    directory.mkdir(exist_ok=True)
    if _linked(directory.lstat()):
        raise ValueError("linked staging directory")
    lockfile = directory / "worker.lock"
    try:
        lock_info = lockfile.lstat()
    except FileNotFoundError:
        pass
    else:
        if _linked(lock_info) or not stat.S_ISREG(lock_info.st_mode) or lock_info.st_nlink != 1:
            raise ValueError("invalid staging lock")
    with lockfile.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        target = directory / "candidate.tmp"
        target.unlink(missing_ok=True)
        try:
            yield target
        finally:
            target.unlink(missing_ok=True)


def _source_stamp(info):
    return (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size, info.st_nlink)


def _recover(db, row, file, cancel_event, mutation_lock):
    # The file can be at either name after a crash. Never trust an extension
    # from a restored database as a path, or adopt unrelated bytes.
    ext = row["converted_ext"]
    if ext not in (None, ".webp", ".avif"):
        return "failed"
    if ext == file.suffix.lower():
        ext = None
    destination = file.with_suffix(ext) if ext else file
    current = file if os.path.lexists(file) else destination
    source, before = media_storage.library_file(current)
    actual = paths.sha256_prefix(source, 64, cancel_event)
    if actual not in (row["lossy_sha256"], row["sha256"]):
        return "failed"
    if not mutation_lock.acquire(blocking=False):
        return "deferred"
    try:
        fresh = db.get_media(row["id"])
        if (not fresh or fresh["rel_path"] != row["rel_path"] or fresh["lossy_sha256"] != row["lossy_sha256"]
                or _source_stamp(media_storage.library_file(current)[1]) != _source_stamp(before)):
            return "deferred"
        installed = actual == row["lossy_sha256"]
        new_rel = None
        if ext and installed:
            new_rel = paths.to_rel(destination)
            if db.get_media_by_rel_path(new_rel):
                return "failed"
            if current != destination:
                group_files.move_file(current, destination)
        elif current != file:
            return "failed"
        db.finish_lossy_replace(row["id"], row["lossy_sha256"], installed, new_rel)
        return "skipped" if installed else "original"
    finally:
        mutation_lock.release()


def process(db, row, enabled, cancelled, mutation_lock, busy, *, policy=None):
    """Return converted/skipped/deferred/failed. Encodes never hold DB or request locks."""
    if not enabled and not row["lossy_pending"]:
        return "skipped"
    file = paths.from_rel(row["rel_path"])
    mode, quality, paused = policy or ("legacy", "balanced", False)
    try:
        from . import lossy_attributes, lossy_storage, smart_storage

        cancel_event = SimpleNamespace(is_set=lambda: cancelled() or busy())
        if row["lossy_sha256"]:
            if not row["lossy_pending"]:
                return "skipped"
            with staging_file():
                result = _recover(db, row, file, cancel_event, mutation_lock)
            if result != "original" or not enabled:
                return "skipped" if result == "original" else result
        if mode == "legacy":
            if (row["media_type"] not in ("image", "video") or
                    file.suffix.lower() not in (".jpg", ".jpeg", ".png", ".webp", ".mp4")):
                return "skipped"
        elif not smart_storage.output_suffix(row["media_type"], file.suffix, mode):
            return "skipped"
        source, before = media_storage.library_file(file)
        if mode != "legacy" and not smart_storage.eligible_size(row["media_type"], before.st_size):
            return "skipped"
        attributes = getattr(before, "st_file_attributes", 0)
        unsafe = (stat.FILE_ATTRIBUTE_OFFLINE | stat.FILE_ATTRIBUTE_ENCRYPTED |
                  stat.FILE_ATTRIBUTE_READONLY | stat.FILE_ATTRIBUTE_SPARSE_FILE)
        if before.st_nlink != 1 or _linked(paths.MEDIA_DIR.lstat()) or attributes & unsafe:
            return "skipped"
        if row["file_size"] is not None and before.st_size != row["file_size"]:
            return "failed"
        with staging_file() as target:
            target.touch(mode=0o600, exist_ok=False)
            if not lossy_attributes.prepare_replacement(source, target):
                return "skipped"
            interrupted = False
            def stop_encoding():
                nonlocal interrupted
                interrupted |= cancelled() or busy()
                return interrupted
            if mode == "legacy":
                usable = lossy_storage.encode_candidate(source, target, cancelled=stop_encoding)
                ext = None
            else:
                usable = smart_storage.encode(source, target, row["media_type"], mode, quality, stop_encoding)
                ext = usable if usable != source.suffix.lower() else None
            if stop_encoding():
                return "deferred"
            if not usable:
                return "skipped"
            candidate = target.lstat()
            if (_linked(candidate) or not stat.S_ISREG(candidate.st_mode) or not candidate.st_size
                    or candidate.st_size * 10 > before.st_size * 9 or candidate.st_nlink != 1):
                return "failed"
            existing_bytes = media_storage.file_allocation(source, before)[0]
            output_bytes = media_storage.file_allocation(target, candidate)[0]
            if existing_bytes is None or output_bytes is None or existing_bytes <= output_bytes:
                return "skipped"
            original_hash = paths.sha256_prefix(source, 64, cancel_event)
            if row["sha256"] and original_hash != row["sha256"]:
                return "failed"
            encoded_hash = paths.sha256_prefix(target, 64, cancel_event)
            with target.open("r+b") as stream:
                os.fsync(stream.fileno())
            if not mutation_lock.acquire(blocking=False):
                return "deferred"
            try:
                # Recheck everything after encoding and inspection; never overwrite
                # a replacement file or install after settings were switched off.
                if cancelled() or settings.encoding_policy(settings.load()) != (mode, quality, paused) or paused:
                    return "deferred"
                _, current = media_storage.library_file(file)
                if _source_stamp(current) != _source_stamp(before):
                    return "failed"
                if not lossy_attributes.prepare_replacement(source, target):
                    return "skipped"
                destination = file.with_suffix(ext) if ext else file
                new_rel = paths.to_rel(destination) if ext else None
                if ext and (os.path.lexists(destination) or db.get_media_by_rel_path(new_rel)):
                    return "skipped"
                if not db.prepare_lossy_replace(row["id"], row["rel_path"], original_hash,
                                                before.st_size, encoded_hash, candidate.st_size, ext):
                    return "failed"
                os.replace(target, source)
                if ext:
                    group_files.move_file(file, destination)
                if os.name == "posix":
                    directory = os.open(source.parent, os.O_RDONLY | os.O_DIRECTORY)
                    try:
                        os.fsync(directory)
                    finally:
                        os.close(directory)
                db.finish_lossy_replace(row["id"], encoded_hash, True, new_rel)
            finally:
                mutation_lock.release()
        return "converted"
    except InterruptedError:
        return "deferred"
    except (ValueError, OSError, RuntimeError):
        return "failed"
