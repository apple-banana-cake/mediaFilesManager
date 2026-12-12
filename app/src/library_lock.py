"""Coordinate portable library files between the web and desktop processes."""
import os
import threading
import time


def try_lock(handle):
    handle.seek(0)
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (PermissionError, BlockingIOError):
        return False
    return True


class LibraryLock:
    """Closing the file releases the lock, including after an unexpected exit."""
    def __init__(self, path):
        self.path = path
        self.gate = threading.Lock()
        self.handle = None

    def acquire(self, blocking=True, timeout=-1):
        deadline = time.monotonic() + timeout if timeout >= 0 else None
        if not self.gate.acquire(blocking, timeout):
            return False
        handle = None
        try:
            handle = self.path.open("a+b", buffering=0)
            while not try_lock(handle):
                if not blocking or (deadline is not None and time.monotonic() >= deadline):
                    handle.close()
                    self.gate.release()
                    return False
                time.sleep(.04)
            self.handle = handle
            return True
        except BaseException:
            if handle is not None:
                handle.close()
            self.gate.release()
            raise

    def release(self):
        self.handle.close()
        self.handle = None
        self.gate.release()

    def locked(self):
        if not self.acquire(blocking=False):
            return True
        self.release()
        return False

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *args):
        self.release()
