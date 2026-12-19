"""Reconcile registered originals with the storage preference, outside the request path."""

import threading
import time
from contextlib import contextmanager

from . import lossy_install, media_storage, paths, settings
from .library_lock import LibraryLock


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
        self.page_lock = LibraryLock(db.path.with_suffix(db.path.suffix + ".storage.lock"))
        self._closed = False
        self._pending = True
        self._usage_key = None
        self._usage_pending = False
        self._reset = False
        self._generation = 0
        self._mode = settings.get("media_storage_mode")
        self._policy = settings.encoding_policy(settings.load())
        self._status = self._fresh_status()
        self._usage = None
        self.thread = threading.Thread(target=self._run, name="media-storage", daemon=True)
        self.thread.start()

    def _fresh_status(self):
        return dict(mode=self._mode, phase="waiting", supported=False,
                    lossy_enabled=self._policy[0] == "legacy", encoding=self._policy[0],
                    quality=self._policy[1], paused=self._policy[2],
                    lossy_saved_bytes=None, lossy_converted=None, lossy_failed=0,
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
                self._usage_key = key
                self._usage = {**usage, "scanning": scanning}

    def refresh_usage(self):
        """A peer updated accounting. Read its totals without retrying any files."""
        with self.condition:
            if self._usage_key is not None and not self._closed:
                self._usage_pending = True
                self.condition.notify_all()

    def request(self, *, retry=False, peer=False):
        """Coalesce notifications; a mode switch supersedes work at a file boundary."""
        with self.condition:
            if self._closed:
                return
            prefs = settings.load()
            mode = prefs["media_storage_mode"]
            policy = settings.encoding_policy(prefs)
            if retry or mode != self._mode or policy != self._policy:
                reset = retry or mode != self._mode or policy[:2] != self._policy[:2]
                self._generation += 1
                self._mode = mode
                self._policy = policy
                self._status = self._fresh_status()
                self._usage_key = None
                self._usage = None
                # A stopped process may have changed the native attribute before
                # committing the page. Never resurrect an older mode's cache.
                # Only the process that changed the preference clears the old
                # checkpoints. A peer may already be using the new policy.
                self._reset = self._reset or (reset and not peer)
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
                self.condition.wait_for(lambda: self._closed or self._pending or self._usage_pending)
                if self._closed:
                    return
                usage_key = None if self._pending else self._usage_key
                self._pending = False
                self._usage_pending = False
                mode, policy, generation = self._mode, self._policy, self._generation
            try:
                if usage_key is None:
                    self._reconcile(mode, policy, generation)
                else:
                    with self.library_gate:
                        self._publish_usage(usage_key, generation, scanning=False)
            except Exception as exc:
                # An optimization failure must not prevent opening a library.
                self._report(generation, phase="error")
                with self.condition:
                    if generation == self._generation:
                        self._usage = {"bytes": None, "scanning": False}
                self.diagnostics.event("storage.failed", "ERROR", error_type=type(exc).__name__)

    @contextmanager
    def _page_lease(self):
        # Choose candidates only after acquiring the lease. Do not hold the
        # library write lock while probing or encoding a file.
        acquired = self.page_lock.acquire(timeout=.25)
        try:
            yield acquired
        finally:
            if acquired:
                self.page_lock.release()

    def _reset_checks_if_requested(self, generation):
        with self.condition:
            if not self._reset:
                return
        self.db.reset_storage_checks()
        with self.condition:
            # A second policy change during the reset must not be lost.
            if generation == self._generation:
                self._reset = False

    def _check_file(self, row, *, mode, policy, supported, generation):
        """Return the allocation and retry flag, or None to leave the cursor in place."""
        encoded = lossy_install.process(
            self.db, row, policy[0] != "original" and not policy[2], lambda: not self._current(generation),
            self.mutation_lock, self.busy, policy=policy,
        )
        if encoded == "deferred":
            return None

        if encoded == "converted" or row["lossy_pending"]:
            current = self.db.get_media(row["id"])
            if current:
                row["rel_path"] = current["rel_path"]
        file = paths.from_rel(row["rel_path"])
        outcome = media_storage.apply_mode(file, mode) if supported and not policy[2] else "skipped"
        if outcome not in ("compressed", "decompressed", "unchanged", "skipped"):
            outcome = "failed"
        allocation = media_storage.disk_allocation(file)
        retry = encoded == "failed" or outcome == "failed" or allocation[0] is None

        with self.condition:
            if generation == self._generation:
                self._status["checked"] += 1
                if encoded == "failed":
                    self._status["lossy_failed"] += 1
                if outcome in ("compressed", "decompressed", "failed"):
                    self._status[outcome] += 1
        return allocation, retry

    def _reconcile(self, mode, policy, generation):
        root = paths.MEDIA_DIR
        supported = media_storage.support_status(root)
        self._report(generation, supported=supported)
        identity = root.stat()
        volume_mode = mode if supported else "measure"
        encoding, quality, paused = policy
        key = f"{self.POLICY_VERSION}:{identity.st_dev}:{identity.st_ino}:{volume_mode}"
        if encoding != "original":
            # Revisit previously skipped PNGs and inherited Windows permissions.
            key += ":lossy1" if encoding == "legacy" else f":{encoding}2:{quality}"
        active = supported or encoding != "original"
        after = 0
        first_batch = True
        next_report = 0.0
        while self._current(generation):
            if not self.busy():
                with self._page_lease() as acquired, self.library_gate:
                    if not self._current(generation):
                        return
                    if not acquired:
                        continue
                    prefs = settings.load()
                    if mode != prefs["media_storage_mode"] or policy != settings.encoding_policy(prefs):
                        self.request(peer=True)
                        return
                    self._reset_checks_if_requested(generation)
                    rows = self.db.storage_candidates(key, after, self.PAGE, encoding=True, pending_only=paused)
                    if not rows:
                        self._publish_usage(key, generation, scanning=False)
                        self._report(generation, phase="paused" if paused else "done" if active else "unsupported",
                                     **self.db.lossy_totals())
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
                        row = dict(row)
                        if self.busy() or not self._current(generation):
                            break
                        result = self._check_file(
                            row, mode=mode, policy=policy, supported=supported, generation=generation,
                        )
                        if result is None:
                            break
                        after = row["id"]
                        checked.append((after, row["rel_path"]))
                        allocations[after], retry = result
                        if retry:
                            retry_ids.add(after)
                        if time.monotonic() >= deadline:
                            break

                    if checked and not paused:
                        self.db.mark_storage_checked(key, checked, allocations=allocations, retry_ids=retry_ids)
                        if time.monotonic() >= next_report:
                            self._publish_usage(key, generation, scanning=True)
                            self._report(generation, **self.db.lossy_totals())
                            next_report = time.monotonic() + 5
            # Yield between bursts, and sleep indefinitely once there is no work.
            with self.condition:
                self.condition.wait_for(lambda: self._closed or generation != self._generation,
                                        timeout=.25 if self.busy() else .08)
