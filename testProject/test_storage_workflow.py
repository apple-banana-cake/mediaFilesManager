"""Exercise storage scheduling, live reads and exports against disposable files."""

import http.client
import hashlib
import io
import stat
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import test_support  # noqa: F401 - sets all data paths before app imports
from src import importer, lossy_storage, media_storage, paths, settings
from src import lossy_install
from src.db import Database
from src.web.server import LibraryService, LocalServer


class StorageWorkflowTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=paths.DATA_DIR)
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        (root / "media").mkdir()
        (root / "thumbs").mkdir()
        self.enterContext(patch.multiple(paths, DATA_DIR=root, MEDIA_DIR=root / "media",
                                         THUMBS_DIR=root / "thumbs", SETTINGS_PATH=root / "settings.json"))
        self.enterContext(patch.object(settings, "_cache", None))
        self.db = Database(root / "test.db")
        self.addCleanup(self.db.close)
        self.service = None

    def start(self, outcome=None, supported=True):
        if outcome is not None:
            self.enterContext(patch.object(media_storage, "support_status", return_value=supported))
            self.enterContext(patch.object(media_storage, "apply_mode", side_effect=outcome))
        self.service = LibraryService(self.db)
        self.addCleanup(self.close)

    def close(self):
        if self.service is not None:
            self.service.close()
            self.service = None

    def add(self, name, content=b"sample"):
        path = paths.MEDIA_DIR / name
        path.write_bytes(content)
        return self.db.insert_media(name, paths.to_rel(path), name, "other", len(content))

    def until(self, getter):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            value = getter()
            if value:
                return value
            time.sleep(0.015)
        self.fail(f"Timed out; last storage status: {self.status()}")

    def status(self):
        return self.service.get("/api/storage/status", {})

    def mode(self, mode):
        result = self.service.post("/api/settings", {"media_storage_mode": mode})
        self.assertEqual(result["media_storage_mode"], mode)

    def test_lossy_install_and_reimport_both_representations(self):
        from PIL import Image
        source = paths.DATA_DIR / "high-quality.jpg"
        Image.effect_noise((640, 480), 76).convert("RGB").save(source, quality=100)
        digest = paths.sha256_prefix(source, 64)
        mid = importer._import_one(self.db, source, "", "copy")["media_id"]
        row = self.db.get_media(mid)
        file = paths.from_rel(row["rel_path"])
        self.start(lambda *_: "skipped", supported=False)
        self.until(lambda: self.status()["phase"] == "unsupported")
        self.assertEqual(file.read_bytes(), source.read_bytes())
        self.service.post("/api/settings", {"media_lossy_enabled": True, "lossy_confirmed": True})
        self.until(lambda: self.status()["lossy_converted"] == 1 and self.status()["phase"] == "done")
        encoded = file.read_bytes()
        self.assertLess(len(encoded), row["file_size"] * .9)
        self.assertEqual(self.status()["lossy_saved_bytes"], row["file_size"] - len(encoded))
        self.assertEqual(self.db.get_media(mid)["file_size"], source.stat().st_size)
        copied = paths.DATA_DIR / "exported.jpg"
        copied.write_bytes(encoded)
        for src in (copied, source):
            self.assertEqual(importer._import_one(self.db, src, "", "copy"),
                             {"status": "duplicate", "media_id": mid})
        self.assertEqual(self.db.get_media(mid)["sha256"], digest)
        self.close()
        with patch.object(lossy_storage, "encode_candidate", side_effect=AssertionError("second generation")):
            self.start(lambda *_: "skipped", supported=False)
            self.service.storage.request(retry=True)
            self.until(lambda: self.status()["phase"] == "done")
        self.assertEqual(file.read_bytes(), encoded)
        self.close()
        archive = self.db.prepare_archive(mid)
        self.db.delete_media(mid)
        self.assertEqual(self.db.restore_archive(archive), mid)
        for identity in (digest, hashlib.sha256(encoded).hexdigest()):
            self.assertEqual(self.db.get_media_by_sha256(identity)["id"], mid)
        # Restoring a missing encoded file from the full-quality source clears the marker.
        file.unlink()
        importer._import_one(self.db, source, "", "copy")
        self.assertIsNone(self.db.get_media(mid)["lossy_sha256"])
        self.assertEqual(file.read_bytes(), source.read_bytes())

    def test_interrupted_install_recovers_with_setting_off(self):
        # Both sides of the atomic rename are valid after process termination.
        ids = []
        for installed in (False, True):
            path = paths.MEDIA_DIR / ("True.jpg" if installed else "animation.mp4")
            original, encoded = b"original"*500, b"encoded"*100
            path.write_bytes(encoded if installed else original)
            mid = self.db.insert_media(path.name, paths.to_rel(path), path.name,
                                       "image" if installed else "video", len(original))
            self.assertTrue(self.db.prepare_lossy_replace(mid, paths.to_rel(path),
                            hashlib.sha256(original).hexdigest(), len(original),
                            hashlib.sha256(encoded).hexdigest(), len(encoded)))
            ids.append(mid)
        # An older X record can be reclassified while a prior install is pending.
        self.db.mark_animation(ids[0])
        stage = paths.DATA_DIR / ".mfm-lossy-work"
        stage.mkdir()
        (stage / "candidate.tmp").write_bytes(b"incomplete temporary file")
        self.start(lambda *_: "skipped", supported=False)
        self.until(lambda: self.status()["lossy_converted"] == 1)
        self.assertIsNone(self.db.get_media(ids[0])["lossy_sha256"])
        self.assertFalse(self.db.prepare_lossy_replace(ids[0], self.db.get_media(ids[0])["rel_path"],
                         hashlib.sha256(original).hexdigest(), len(original),
                         hashlib.sha256(encoded).hexdigest(), len(encoded)))
        self.assertFalse(self.db.get_media(ids[1])["lossy_pending"])
        self.assertEqual((paths.MEDIA_DIR/"True.jpg").read_bytes(), encoded)
        self.assertFalse((stage/"candidate.tmp").exists())

    def test_disabling_while_encoding_discards_candidate(self):
        started, release = threading.Event(), threading.Event()
        def encoding(source, target, *, cancelled):
            target.write_bytes(b"candidate")
            started.set()
            release.wait(5)
            return True
        file = paths.MEDIA_DIR / "original.jpg"
        file.write_bytes(b"media" * 2000)
        self.db.insert_media(file.name, paths.to_rel(file), file.name, "image", file.stat().st_size)
        self.enterContext(patch.object(lossy_storage, "encode_candidate", side_effect=encoding))
        self.start(lambda *_: "skipped", supported=False)
        self.service.post("/api/settings", {"media_lossy_enabled": True, "lossy_confirmed": True})
        try:
            self.assertTrue(started.wait(5))
            self.service.post("/api/settings", {"media_lossy_enabled": False})
        finally:
            release.set()
        self.until(lambda: self.status()["phase"] == "unsupported")
        self.assertEqual(file.read_bytes(), b"media" * 2000)

    def test_physical_no_saving_and_failed_replacement(self):
        file = paths.MEDIA_DIR / "source.jpg"
        original = b"source bytes" * 2000
        file.write_bytes(original)
        mid = self.db.insert_media(file.name, paths.to_rel(file), file.name, "image", len(original))
        def encode(src, target, **_):
            target.write_bytes(b"output")
            return True
        def process():
            return lossy_install.process(self.db, self.db.get_media(mid), True,
                                         lambda: False, threading.Lock(), lambda: False)
        settings.set("media_lossy_enabled", True)
        self.enterContext(patch.object(lossy_storage, "encode_candidate", side_effect=encode))
        with patch.object(media_storage, "file_allocation", return_value=(4096, "disk")):
            self.assertEqual(process(), "skipped")
        self.assertIsNone(self.db.get_media(mid)["lossy_sha256"])
        with patch.object(lossy_install.os, "replace", side_effect=PermissionError("in use")):
            self.assertEqual(process(), "failed")
        self.assertEqual(file.read_bytes(), original)
        self.assertFalse(self.db.lossy_totals()["lossy_converted"])
        self.assertFalse((paths.DATA_DIR/".mfm-lossy-work"/"candidate.tmp").exists())
        # Recovery resolves the pending intent against the original before retry.
        self.assertEqual(process(), "converted")
        self.assertEqual(file.read_bytes(), b"output")

    def test_catalog_task_restore_and_retry(self):
        calls = []
        fixed = threading.Event()

        def apply(path, mode):
            calls.append((path.name, mode))
            if path.name == "locked.bin" and not fixed.is_set():
                return "failed"
            return "compressed"

        self.add("locked.bin")
        self.add("old.bin")
        (paths.MEDIA_DIR / "unregistered.bin").write_bytes(b"not in catalog")
        self.start(apply)
        self.until(lambda: self.status()["failed"] == 1 and self.status()["compressed"] == 1)
        fixed.set()
        self.service.post("/api/storage/retry", {})
        self.until(lambda: calls.count(("locked.bin", "balanced")) >= 2 and self.status()["compressed"] >= 1)
        # A normal library write on its worker must wake storage, even after the
        # first page has finished; it may not require a manual retry or restart.
        result = {}
        def import_item(*_):
            result["id"] = self.add("new.bin")
        self.service.submit("synthetic import", import_item)
        self.until(lambda: ("new.bin", "balanced") in calls and self.status()["phase"] == "done")
        self.service.post("/api/remove", {"ids": [result["id"]], "trash": False})
        archive_id = self.db.list_archives()[0]["id"]
        self.service.post("/api/restore", {"id": archive_id})
        self.until(lambda: calls.count(("new.bin", "balanced")) == 2)
        self.assertFalse(any(n == "unregistered.bin" for n, _ in calls))

    def test_mode_switch_with_inflight_file(self):
        entered = threading.Event()
        release = threading.Event()
        applied = []

        def apply(path, mode):
            if mode == "speed":
                entered.set()
                if not release.wait(5):
                    raise TimeoutError("settings could not change while a file was being processed")
            applied.append(mode)
            return "decompressed" if mode == "speed" else "compressed"

        self.add("inflight.bin")
        self.start(apply)
        self.until(lambda: self.status()["compressed"] == 1)
        self.mode("speed")
        try:
            self.assertTrue(entered.wait(5))
            self.mode("balanced")  # same mode that was already cached before speed
        finally:
            release.set()
        self.until(lambda: applied == ["balanced", "speed", "balanced"])
        self.mode("space")
        self.until(lambda: applied[-1] == "space" and self.status()["mode"] == "space")
        self.assertEqual(settings.load(force=True)["media_storage_mode"], "space")

    def test_unsupported_volume_leaves_file_available(self):
        self.add("ordinary.bin")
        seen = []
        self.start(lambda *args: seen.append(args), supported=False)
        self.until(lambda: self.status()["phase"] == "unsupported")
        self.assertFalse(self.status()["supported"])
        self.until(lambda: self.service.storage.usage() and not self.service.storage.usage()["scanning"])
        actual, _ = media_storage.disk_allocation(paths.MEDIA_DIR / "ordinary.bin")
        self.assertEqual(self.service.get("/api/tasks", {})["disk_usage"],
                         {"bytes": actual, "unknown": 0, "scanning": False})
        self.mode("space")
        self.close()
        self.assertEqual(seen, [])
        self.assertEqual((paths.MEDIA_DIR / "ordinary.bin").read_bytes(), b"sample")

    def test_close_finishes_current_file_then_stops(self):
        entered = threading.Event()
        release = threading.Event()
        processed = []
        def apply(path, mode):
            processed.append(path.name)
            entered.set()
            release.wait(5)
            return "compressed"
        self.add("first.bin")
        self.add("second.bin")
        self.start(apply)
        self.assertTrue(entered.wait(5))
        service = self.service
        closer = threading.Thread(target=self.close)
        closer.start()
        try:
            self.until(lambda: service.closed)
            self.assertTrue(closer.is_alive())
        finally:
            release.set()
            closer.join(5)
        self.assertFalse(closer.is_alive())
        self.assertEqual(processed, ["first.bin"])

    def test_real_compressed_range_zip_and_speed(self):
        if not media_storage.support_status(paths.MEDIA_DIR):
            self.skipTest("requires a writable NTFS volume with file compression")
        # Non-uniform bytes expose offset mistakes; long repetitions compress well.
        content = bytes(range(127)) * 5000
        mid = self.add("range.bin", content)
        path = paths.MEDIA_DIR / "range.bin"
        self.start()
        compressed = lambda: bool(path.stat().st_file_attributes & stat.FILE_ATTRIBUTE_COMPRESSED)
        self.until(compressed)
        self.until(lambda: self.status()["phase"] == "done")
        compressed_usage = self.service.metadata()["disk_usage"]
        self.assertEqual(compressed_usage["unknown"], 0)
        self.assertLess(compressed_usage["bytes"], len(content))
        self.assertEqual(self.service.detail(mid)["file_size"], len(content))
        server = LocalServer(("127.0.0.1", 0), self.service)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        try:
            def get(url, headers=None):
                client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
                try:
                    client.request("GET", url, headers=headers or {})
                    response = client.getresponse()
                    return response.status, response.read()
                finally:
                    client.close()

            self.assertEqual(get(f"/media/{mid}", {"Range": "bytes=65000-68000"}),
                             (206, content[65000:68001]))
            tid = self.service.post("/api/export", {"kind": "media"})["task_id"]
            def completed():
                row = next(t for t in self.service.get("/api/tasks", {})["items"] if t["id"] == tid)
                return row if row["status"] not in ("queued", "running") else None
            job = self.until(completed)
            self.assertEqual(job["status"], "completed", job)
            code, archive = get(job["result"]["download"])
            self.assertEqual(code, 200)
            with zipfile.ZipFile(io.BytesIO(archive)) as zf:
                self.assertEqual(zf.read("range.bin"), content)
            self.assertTrue(compressed())  # neither reading nor exporting inflated the original on disk
            self.mode("speed")
            self.until(lambda: not compressed())
            self.until(lambda: self.status()["phase"] == "done")
            self.assertGreaterEqual(self.service.metadata()["disk_usage"]["bytes"], len(content))
            self.assertEqual(path.read_bytes(), content)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == "__main__":
    unittest.main()
