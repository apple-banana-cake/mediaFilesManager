"""Reconcile registered originals with the storage preference, outside the request path."""

import threading
import time

from . import lossy_install, media_storage, paths, settings


class StorageMaintenance:
    # Changing the sampling rules should reconsider previously skipped media.
    POLICY_VERSION = 2  # Backfill allocation measurements from pre-accounting libraries.
    PAGE = 32

    def __init__(self, db, busy, diagnostics, *, mutation_lock=None):
        self.db = db
        self.busy = busy
        self.mutation_lock = mutation_lock or threading.Lock()
        self.diagnostics = diagnostics
        self.condition = threading.Condition()
        # Configuration replacement closes/reopens the DB. Finish the current file
        # before allowing that operation; never hold the database lock across I/O.
        self.library_gate = threading.Lock()
        self._closed = False
        self._pending = True
        self._reset = False
        self._generation = 0
        self._mode = settings.get("media_storage_mode")
        self._lossy = settings.get("media_lossy_enabled")
        self._status = self._fresh_status()
        self._usage = None
        self.thread = threading.Thread(target=self._run, name="media-storage", daemon=True)
        self.thread.start()

    def _fresh_status(self):
        return dict(mode=self._mode, phase="waiting", supported=False,
                    lossy_enabled=self._lossy, lossy_saved_bytes=None, lossy_converted=None, lossy_failed=0,
                    checked=0, compressed=0, decompressed=0, failed=0)

    def snapshot(self):
        with self.condition:
            return dict(self._status)

    def usage(self):
        with self.condition:
            return self._usage

    def _publish_usage(self, key, generation, scanning):
        usage = self.db.storage_usage(key)
        with self.condition:
            if generation == self._generation:
                self._usage = {**usage, "scanning": scanning}

    def request(self, *, retry=False):
        """Coalesce notifications; a mode switch supersedes work at a file boundary."""
        with self.condition:
            if self._closed:
                return
            mode = settings.get("media_storage_mode")
            lossy = settings.get("media_lossy_enabled")
            if retry or mode != self._mode or lossy != self._lossy:
                self._generation += 1
                self._mode = mode
                self._lossy = lossy
                self._status = self._fresh_status()
                self._usage = None
                # A stopped process may have changed the native attribute before
                # committing the page. Never resurrect an older mode's cache.
                self._reset = True
            self._pending = True
            self.condition.notify_all()

    def close(self):
        with self.condition:
            self._closed = True
            self.condition.notify_all()
        self.thread.join()

    def _current(self, generation):
        with self.condition:
            return not self._closed and generation == self._generation

    def _report(self, generation, **changes):
        with self.condition:
            if generation == self._generation:
                self._status.update(changes)

    def _run(self):
        media_storage.begin_background_io()
        try:
            with lossy_install.staging_file(cleanup_only=True):
                pass
        except (OSError, ValueError):
            pass  # Another process may still own the scratch file.
        while True:
            with self.condition:
                self.condition.wait_for(lambda: self._closed or self._pending)
                if self._closed:
                    return
                self._pending = False
                mode, lossy, generation = self._mode, self._lossy, self._generation
            try:
                self._reconcile(mode, lossy, generation)
            except Exception as exc:
                # An optimization failure must not prevent opening a library.
                self._report(generation, phase="error")
                with self.condition:
                    if generation == self._generation:
                        self._usage = {"bytes": None, "scanning": False}
                self.diagnostics.event("storage.failed", "ERROR", error_type=type(exc).__name__)

    def _reconcile(self, mode, lossy, generation):
        root = paths.MEDIA_DIR
        supported = media_storage.support_status(root)
        self._report(generation, supported=supported)
        identity = root.stat()
        policy = mode if supported else "measure"
        key = f"{self.POLICY_VERSION}:{identity.st_dev}:{identity.st_ino}:{policy}" + (":lossy1" if lossy else "")
        active = supported or lossy
        after = 0
        first_batch = True
        next_report = 0.0
        while self._current(generation):
            if not self.busy():
                with self.library_gate:
                    if not self._current(generation):
                        return
                    with self.condition:
                        reset = self._reset
                    if reset:
                        self.db.reset_storage_checks()
                        with self.condition:
                            if generation == self._generation:
                                self._reset = False
                    rows = self.db.storage_candidates(key, after, self.PAGE, encoding=True)
                    if not rows:
                        self._publish_usage(key, generation, scanning=False)
                        self._report(generation, phase="done" if active else "unsupported", **self.db.lossy_totals())
                        return
                    if first_batch:
                        self._report(generation, checked=0, compressed=0, decompressed=0, failed=0,
                                     lossy_failed=0, **self.db.lossy_totals())
                        first_batch = False
                    self._report(generation, phase="running" if active else "unsupported")
                    checked = []
                    allocations = {}
                    retry_ids = set()
                    deadline = time.monotonic() + .15
                    for row in rows:
                        if self.busy() or not self._current(generation):
                            break
                        rel = row["rel_path"]
                        file = paths.from_rel(rel)
                        encoded = lossy_install.process(self.db, row, lossy, lambda: not self._current(generation),
                                                        self.mutation_lock, self.busy)
                        if encoded == "deferred":
                            break
                        after = row["id"]
                        if encoded == "failed":
                            retry_ids.add(after)
                        outcome = media_storage.apply_mode(file, mode) if supported else "skipped"
                        if outcome not in ("compressed", "decompressed", "unchanged", "skipped"):
                            retry_ids.add(after)
                            outcome = "failed"  # Leave eligible for a later pass.
                        checked.append((after, rel))
                        allocations[after] = media_storage.disk_allocation(file)
                        if allocations[after][0] is None:
                            retry_ids.add(after)
                        with self.condition:
                            if generation == self._generation:
                                self._status["checked"] += 1
                                if encoded == "failed":
                                    self._status["lossy_failed"] += 1
                                if outcome in ("compressed", "decompressed", "failed"):
                                    self._status[outcome] += 1
                        if time.monotonic() >= deadline:
                            break
                    if checked:
                        self.db.mark_storage_checked(key, checked, allocations=allocations, retry_ids=retry_ids)
                        if time.monotonic() >= next_report:
                            self._publish_usage(key, generation, scanning=True)
                            self._report(generation, **self.db.lossy_totals())
                            next_report = time.monotonic() + 5
            # Yield between bursts, and sleep indefinitely once there is no work.
            with self.condition:
                self.condition.wait_for(lambda: self._closed or generation != self._generation,
                                        timeout=.25 if self.busy() else .08)
