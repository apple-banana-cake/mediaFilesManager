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

    def analysis(self, kind, **body):
        tid = self.service.post("/api/storage/" + kind, body)["task_id"]
        self.until(lambda: self.service.tasks[tid]["status"] not in ("queued", "running"))
        task = self.service.get("/api/tasks", {"id": [tid]})["items"][0]
        self.assertEqual(task["status"], "completed", task)
        return tid, task["result"]

    def test_smart_preview_pause_group_restore_and_export(self):
        from PIL import Image
        from src import exporter
        original = paths.DATA_DIR / "example.png"
        pixels = Image.linear_gradient("L").resize((600, 400)).convert("RGB")
        pixels.save(original, compress_level=0)
        mid = importer._import_one(self.db, original, "", "copy")["media_id"]
        gid = self.db.create_group("Examples", [mid])
        old = paths.from_rel(self.db.get_media(mid)["rel_path"])
        self.start(lambda *_: "skipped", supported=False)
        post = lambda **opts: self.service.post("/api/settings", opts)
        for options in [dict(media_encoding="smart"), dict(media_encoding="compact", encoding_confirmed=True),
                        dict(media_quality="small"), dict(storage_paused=1), dict(media_encoding="bad")]:
            with self.assertRaises(ValueError):
                post(**options)
        _, result = self.analysis("estimate", media_encoding="smart", media_quality="balanced")
        self.assertGreater(result["estimated_bytes"], 0)
        self.assertEqual(settings.get("media_encoding"), "original")
        self.assertEqual(old.read_bytes(), original.read_bytes())
        post(storage_paused=True)
        post(media_encoding="smart", encoding_confirmed=True)
        self.until(lambda: self.status()["phase"] == "paused")
        self.assertEqual(old.read_bytes(), original.read_bytes())
        post(storage_paused=False)
        self.until(lambda: self.status()["phase"] == "done" and self.status()["lossy_converted"] == 1)
        row = self.db.get_media(mid)
        self.assertEqual(row["original_name"], original.name)
        self.assertEqual(row["group_id"], gid)
        self.assertEqual(row["converted_ext"], ".webp")
        self.assertFalse(old.exists())
        stored = paths.from_rel(row["rel_path"])
        self.assertEqual(stored.suffix, ".webp")
        with Image.open(stored) as decoded:
            self.assertEqual(decoded.tobytes(), pixels.tobytes())
        self.assertEqual(self.service.storage.usage()["unknown"], 0)
        self.close()
        self.db.remove_from_group(gid, [mid])
        stored = paths.from_rel(self.db.get_media(mid)["rel_path"])
        self.assertEqual(stored.suffix, ".webp")
        archive = paths.DATA_DIR / "example.zip"
        exporter.export_media_zip(self.db, [], archive)
        with zipfile.ZipFile(archive) as zf:
            self.assertEqual(zf.read("image/example.webp"), stored.read_bytes())
        for f in (original, stored):
            self.assertEqual(importer._import_one(self.db, f, "", "copy")["media_id"], mid)
        stored.unlink()
        importer._import_one(self.db, original, "", "copy")
        restored = paths.from_rel(self.db.get_media(mid)["rel_path"])
        self.assertEqual(restored.suffix, ".png")
        self.assertEqual(restored.read_bytes(), original.read_bytes())

    def test_smart_conflict_keeps_both_files(self):
        from PIL import Image
        source = paths.MEDIA_DIR / "same-name.png"
        Image.new("RGB", (300, 200), "cyan").save(source, compress_level=0)
        previous = source.read_bytes()
        occupied = source.with_suffix(".webp")
        occupied.write_bytes(b"unregistered")
        mid = self.db.insert_media(source.name, paths.to_rel(source), source.name, "image", len(previous))
        self.start(lambda *_:"skipped", supported=False)
        _, result = self.analysis("estimate", media_encoding="smart", media_quality="balanced")
        self.assertEqual(result["skipped"], {"conflict": 1})
        self.assertIn("目标文件名已占用", result["group_message"])
        self.service.post("/api/settings", {"media_encoding":"smart", "encoding_confirmed":True})
        self.until(lambda: self.status()["phase"] == "done")
        self.assertEqual(source.read_bytes(), previous)
        self.assertEqual(occupied.read_bytes(), b"unregistered")
        self.assertIsNone(self.db.get_media(mid)["lossy_sha256"])
        self.assertFalse(self.db.get_media(mid)["lossy_pending"])

    def test_estimate_samples_png_sizes_and_explains_zero_without_writing(self):
        from PIL import Image
        from src import lossy_attributes
        for n, side in enumerate([128] * 8 + [500, 900]):
            path = paths.MEDIA_DIR / f"sample-{n}.png"
            Image.new("RGB", (side, side), (n, 0, 0)).save(path, compress_level=0)
            self.db.insert_media(path.name, paths.to_rel(path), path.name, "image", path.stat().st_size)
        self.start(lambda *_: "skipped", supported=False)
        with patch.object(lossy_attributes, "prepare_replacement", return_value=False):
            _, result = self.analysis("estimate", media_encoding="smart", media_quality="balanced")
        self.assertEqual((result["eligible"], result["samples"], result["qualified"]), (10, 6, 0))
        self.assertEqual(result["skipped"], {"attributes": 6})
        self.assertIn("权限或文件属性无法保留", result["group_message"])
        self.assertIn("未抽到", result["group_message"])
        self.assertNotIn("约 0 B", result["group_message"])
        self.assertFalse(list(paths.DATA_DIR.glob(".mfm-estimate-*")))
        self.assertFalse(list(paths.MEDIA_DIR.glob("*.webp")))

    def test_palette_estimate_matches_install_and_preserves_metadata_exclusion(self):
        from PIL import Image, PngImagePlugin
        pic = Image.new("P", (256, 256))
        pic.putpalette([240, 1, 2, 5, 100, 30])
        for i in range(2):
            path = paths.MEDIA_DIR / f"indexed-{i}.png"
            info = PngImagePlugin.PngInfo()
            if i:
                info.add_text("note", "retain")
            pic.save(path, pnginfo=info, compress_level=0, bits=8)
            self.db.insert_media(path.name, paths.to_rel(path), path.name, "image", path.stat().st_size)
        first = paths.MEDIA_DIR / "indexed-0.png"
        previous, protected = first.read_bytes(), path.read_bytes()
        self.start(lambda *_: "skipped", supported=False)
        _, result = self.analysis("estimate", media_encoding="smart", media_quality="balanced")
        self.assertEqual(result["qualified"], 1)
        self.assertEqual(result["skipped"], {"metadata": 1})
        self.assertEqual(first.read_bytes(), previous)
        self.service.post("/api/settings", {"media_encoding": "smart", "encoding_confirmed": True})
        self.until(lambda: self.status()["phase"] == "done" and self.status()["lossy_converted"] == 1)
        self.assertEqual(result["estimated_bytes"], len(previous) - first.with_suffix(".webp").stat().st_size)
        self.assertEqual(path.read_bytes(), protected)

    def test_smart_pause_inflight_resume_once_and_checkpoint(self):
        from PIL import Image
        from src import smart_storage
        source = paths.MEDIA_DIR / "interrupt.png"
        Image.new("RGB", (300, 200), "cyan").save(source, compress_level=0)
        original = source.read_bytes()
        mid = self.db.insert_media(source.name, paths.to_rel(source), source.name, "image", len(original))
        started, release = threading.Event(), threading.Event()
        real_encode = smart_storage.encode
        def block(*args):
            if not started.is_set():
                started.set()
                release.wait(5)
            return real_encode(*args)
        self.start(lambda *_:"skipped", supported=False)
        with patch.object(smart_storage, "encode", side_effect=block) as encode:
            self.service.post("/api/settings", {"media_encoding":"smart", "encoding_confirmed":True})
            try:
                self.assertTrue(started.wait(3))
                self.service.post("/api/settings", {"storage_paused":True})
            finally:
                release.set()
            self.until(lambda: self.status()["phase"] == "paused")
            self.assertEqual(source.read_bytes(), original)
            self.service.post("/api/settings", {"storage_paused":False})
            self.until(lambda: self.status()["lossy_converted"] == 1)
            self.assertEqual(self.db.get_media(mid)["converted_ext"], ".webp")
            self.service.storage.request(retry=True)
            self.until(lambda: self.status()["phase"] == "done")
            self.assertEqual(encode.call_count, 2)

    def test_smart_recovery_after_install_or_rename_with_policy_off(self):
        for moved in (False, True):
            name = f"pending-{moved}.png"
            source = paths.MEDIA_DIR / name
            content = b"converted" * 10
            mid = self.db.insert_media(name, paths.to_rel(source), name, "image", 8192)
            self.assertTrue(self.db.prepare_lossy_replace(mid, paths.to_rel(source),
                hashlib.sha256(b"old").hexdigest(), 8192, hashlib.sha256(content).hexdigest(), len(content), ".webp"))
            (source.with_suffix(".webp") if moved else source).write_bytes(content)
        self.start(lambda *_: "skipped", supported=False)
        self.until(lambda: self.status()["lossy_converted"] == 2)
        for row in self.db.list_media_raw():
            self.assertFalse(row["lossy_pending"])
            self.assertEqual(paths.from_rel(row["rel_path"]).read_bytes(), content)
            self.assertTrue(row["rel_path"].endswith(".webp"))

    def test_old_configuration_follows_new_suffix_without_reenabling(self):
        from PIL import Image
        from src import config_io
        src = paths.DATA_DIR / "older.png"
        Image.new("RGB", (320, 240), "red").save(src, compress_level=0)
        mid = importer._import_one(self.db, src, "", "copy")["media_id"]
        archive = paths.DATA_DIR / "before.zip"
        config_io.export_config(self.db, archive)
        self.start(lambda *_:"skipped", supported=False)
        self.service.post("/api/settings", {"media_encoding":"smart", "encoding_confirmed":True})
        self.until(lambda: self.status()["lossy_converted"] == 1)
        self.close()
        stored = self.db.get_media(mid)
        self.assertTrue(stored["rel_path"].endswith(".webp"))
        after = paths.DATA_DIR / "after.zip"
        config_io.export_config(self.db, after)
        import json
        with zipfile.ZipFile(after) as packed:
            self.assertEqual(json.loads(packed.read("settings.json"))["media_encoding"], "original")
        config_io.import_config_replace(self.db, archive)
        self.assertEqual(settings.get("media_encoding"), "original")
        self.start(lambda *_:"skipped", supported=False)
        self.until(lambda: self.status()["lossy_converted"] == 1)
        row = self.db.get_media(mid)
        self.assertEqual(row["rel_path"], stored["rel_path"])
        self.assertEqual(row["lossy_sha256"], stored["lossy_sha256"])
        self.assertFalse(row["missing"])

    def test_pixel_review_cross_format_alpha_and_pagination(self):
        from PIL import Image
        for i in range(63):
            image = Image.new("RGBA", (20, 20), (12, 23, 34, 88 if i != 62 else 89))
            path = paths.MEDIA_DIR / (f"{i}.webp" if i % 2 else f"{i}.png")
            image.save(path, lossless=True)
            self.db.insert_media(path.name, paths.to_rel(path), path.name, "image", path.stat().st_size)
        self.start(lambda *_: "skipped", supported=False)
        tid, result = self.analysis("pixels")
        self.assertEqual(result["pixel_count"], 1)
        self.assertNotIn("pixel_pages", result)
        pages = [self.service.get("/api/storage/pixels", {"id":[tid], "page":[str(i)]}) for i in range(2)]
        self.assertEqual([len(page["items"]) for page in pages], [60, 2])
        self.assertEqual(len(self.db.list_media_raw()), 63)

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

    def test_two_workers_never_process_the_same_page_together(self):
        entered, release = threading.Event(), threading.Event()
        applied = []
        def apply(path, mode):
            applied.append((path.name, mode))
            entered.set()
            self.assertTrue(release.wait(5))
            return "unchanged"

        self.add("shared.bin")
        peer_db = Database(self.db.path)
        self.addCleanup(peer_db.close)
        self.start(apply)
        try:
            self.assertTrue(entered.wait(5))
            desktop = LibraryService(peer_db, runtime_mode="desktop")
            self.addCleanup(desktop.close)
            self.until(lambda: desktop.storage.snapshot()["supported"])
            self.assertTrue(desktop.storage.page_lock.locked())
        finally:
            release.set()
        self.until(lambda: desktop.storage.snapshot()["phase"] == "done" and self.status()["phase"] == "done")
        self.assertEqual(applied, [("shared.bin", "balanced")])
        self.assertEqual(desktop.storage.usage(), self.service.storage.usage())
        self.mode("space")
        self.until(lambda: self.status()["phase"] == "done")
        desktop.get("/api/tasks", {})
        self.until(lambda: desktop.storage.snapshot()["mode"] == "space" and desktop.storage.snapshot()["phase"] == "done")
        self.assertEqual(applied, [("shared.bin", "balanced"), ("shared.bin", "space")])

    def test_peer_accounting_refreshes_totals_without_retrying_failed_files(self):
        applied = []
        mid = self.add("failed.bin")
        peer = Database(self.db.path)
        self.addCleanup(peer.close)
        self.start(lambda path, mode: applied.append(path.name) or "failed")
        self.until(lambda: self.status()["phase"] == "done")
        key = self.service.storage._usage_key
        peer.mark_storage_checked(key, [(mid, "media/failed.bin")],
                                  allocations={mid: (12345, "peer")}, retry_ids={mid})
        self.service.get("/api/tasks", {})
        self.until(lambda: self.service.storage.usage()["bytes"] == 12345)
        self.assertEqual(applied, ["failed.bin"])
        self.assertEqual(self.status()["failed"], 1)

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
