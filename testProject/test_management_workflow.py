"""Management workflows: native APIs are mocked; all library data is synthetic."""

import json
import os
import sqlite3
import tempfile
import threading
import unittest
import zipfile
import wave
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import test_support  # noqa: F401
from PySide6.QtCore import QObject, QThread, QTimer, Signal, Qt
from PySide6.QtGui import QFont, QFontDatabase, QPixmapCache
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from src import paths, settings, searcher
from src.config_io import import_config_replace, import_config_merge, export_config
from src.db import Database
from src.importer import import_files
from src.importer import index_content_hashes
from src.exporter import export_metadata_json
from src.converter import convert, _convert_av
from src.recovery import ReturnedTrash, remove_to_archive
from src.searcher import SearchSpec




def annotate(database, mids, **values):
    for field in ("tags","authors"):
        if "add_"+field in values:values[field]=values.pop("add_"+field)
    database.save_editor([dict(id=mid,delta=True,**values) for mid in mids])

class ManagementTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        font = Path("C:/Windows/Fonts/msyh.ttc")
        if font.exists():
            families = QFontDatabase.applicationFontFamilies(QFontDatabase.addApplicationFont(str(font)))
            if families:
                cls.app.setFont(QFont(families[0], 10))

    def setUp(self):
        QPixmapCache.clear()  # Separate fixture databases may reuse media IDs.
        self.tmp = tempfile.TemporaryDirectory(prefix="mfm_management_")
        self.root = Path(self.tmp.name)
        self.media_tmp = tempfile.TemporaryDirectory(dir=paths.MEDIA_DIR)
        self.db = Database(self.root / "library.db")
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.media_tmp.cleanup)
        self.addCleanup(self.db.close)

    def media(self, name="fixture.txt", content=b"generated fixture"):
        file = Path(self.media_tmp.name) / name
        file.write_bytes(content)
        mid = self.db.insert_media(file.name, paths.to_rel(file), name, "other")
        return mid, file

    def test_physical_rename_preserves_reserved_paths_and_rolls_back_disk_failure(self):
        mid, source = self.media("before.png", b"red")
        reserved_id, reserved = self.media("taken.png", b"green")
        reserved.unlink()
        self.db.set_missing([reserved_id], True)

        self.db.rename_media(mid, "taken.png", rename_file=True)
        renamed = source.with_name("taken (1).png")
        self.assertEqual(renamed.read_bytes(), b"red")
        self.assertEqual(self.db.get_media(mid)["rel_path"], paths.to_rel(renamed))
        self.assertFalse(reserved.exists())
        self.assertEqual(self.db.scan_media_files()["restored"], 0)

        with patch.object(Path, "rename", side_effect=PermissionError("fixture lock")):
            with self.assertRaises(PermissionError):
                self.db.rename_media(mid, "new.png", rename_file=True)
        self.assertEqual(self.db.get_media(mid)["original_name"], "taken.png")
        self.assertEqual(renamed.read_bytes(), b"red")

        def deny_commit(action, operation, *unused):
            if action == sqlite3.SQLITE_TRANSACTION and operation == "COMMIT":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        self.db.conn.set_authorizer(deny_commit)
        try:
            with self.assertRaises(sqlite3.DatabaseError):
                self.db.rename_media(mid, "commit-failed.png", rename_file=True)
        finally:
            self.db.conn.set_authorizer(None)
        self.assertEqual(self.db.get_media(mid)["rel_path"], paths.to_rel(renamed))
        self.assertEqual(renamed.read_bytes(), b"red")
        self.assertFalse(renamed.with_name("commit-failed.png").exists())
        self.db.rename_media(mid, "TAKEN (1).png", rename_file=True)
        self.assertIn("TAKEN (1).png", [file.name for file in renamed.parent.iterdir()])
        self.assertEqual(self.db.get_media(mid)["file_name"], "TAKEN (1).png")

    def test_relocation_checks_content_even_for_same_name_and_size(self):
        original = self.root / "original.txt"
        original.write_bytes(b"red")
        mid = import_files(self.db, [original], target_subdir=Path(self.media_tmp.name).name)["imported"][0]
        self.db.rename_media(mid, "picture.txt", rename_file=True)
        stored = paths.from_rel(self.db.get_media(mid)["rel_path"])
        stored.unlink()
        elsewhere = stored.parent / "moved"
        elsewhere.mkdir()
        wrong = elsewhere / stored.name
        wrong.write_bytes(b"green")
        self.assertEqual(self.db.scan_media_files()["missing"], 1)
        wrong.write_bytes(b"tan")
        self.assertFalse(self.db.relocate_media(mid))
        correct = elsewhere / "renamed.txt"
        correct.write_bytes(original.read_bytes())
        self.assertEqual(self.db.scan_media_files()["relocated"], 1)
        self.assertEqual(self.db.get_media(mid)["rel_path"], paths.to_rel(correct))

    def test_legacy_relocation_requires_a_unique_name_and_size(self):
        folder = Path(self.media_tmp.name)
        mid = self.db.insert_media("legacy.png", paths.to_rel(folder/"legacy.png"), "legacy", "image", 3)
        for sub in ("one", "two"):
            (folder/sub).mkdir()
            (folder/sub/"legacy.png").write_bytes(b"old")
        self.assertFalse(self.db.relocate_media(mid))
        (folder/"one"/"legacy.png").unlink()
        self.assertTrue(self.db.relocate_media(mid))
        self.assertEqual(self.db.get_media(mid)["rel_path"], paths.to_rel(paths.MEDIA_DIR/"image"/folder.name/"two"/"legacy.png"))

    def test_cross_group_move_refreshes_both_groups_and_preserves_manual_annotations(self):
        from src.importer import thumbnail_path
        moving = self.db.insert_media("first.png", "media/first.png", "first", "image")
        staying = self.db.insert_media("second.png", "media/second.png", "second", "image")
        for mid, data in ((moving, b"first thumbnail"), (staying, b"second thumbnail")):
            thumbnail_path(mid).write_bytes(data)
            self.addCleanup(thumbnail_path(mid).unlink, missing_ok=True)
        tag, manual_tag = self.db.add_tag("moving"), self.db.add_tag("manual")
        author, manual_author = self.db.add_author("moving"), self.db.add_author("manual")
        annotate(self.db, [moving], add_tags=[tag], add_authors=[author])
        old_group = self.db.create_group("old", [moving, staying])
        annotate(self.db, [old_group], add_tags=[manual_tag], add_authors=[manual_author])
        new_group = self.db.create_group("new", [])
        for gid in (old_group, new_group):
            self.addCleanup(thumbnail_path(gid).unlink, missing_ok=True)
        self.db.add_to_group(new_group, [moving])
        self.assertEqual(self.db.get_group_media_ids(old_group), [staying])
        self.assertEqual(self.db.get_tag_ids_for_media(old_group), {manual_tag})
        self.assertEqual(self.db.get_author_ids_for_media(old_group), {manual_author})
        self.assertEqual(thumbnail_path(old_group).read_bytes(), b"second thumbnail")
        self.assertEqual(self.db.get_tag_ids_for_media(new_group), {tag})
        self.assertEqual(self.db.get_author_ids_for_media(new_group), {author})
        self.assertEqual(thumbnail_path(new_group).read_bytes(), b"first thumbnail")

        with self.assertRaises(sqlite3.IntegrityError):
            self.db.set_group_items(old_group, [moving, 999999], name="bad edit")
        self.assertEqual(self.db.get_media(old_group)["original_name"], "old")
        self.assertEqual(self.db.get_group_media_ids(old_group), [staying])
        self.assertEqual(self.db.get_group_media_ids(new_group), [moving])

    @unittest.skipUnless(os.name == "nt", "Windows file sharing")
    def test_locked_group_cover_retries_after_reopen(self):
        from src.importer import thumbnail_path
        mids = [self.db.insert_media(str(i), f"media/{i}", str(i), "image") for i in (1, 2)]
        for mid in mids:
            thumbnail_path(mid).write_bytes(bytes([mid]))
            self.addCleanup(thumbnail_path(mid).unlink, missing_ok=True)
        group = self.db.create_group("locked", mids)
        cover = thumbnail_path(group)
        self.addCleanup(cover.unlink, missing_ok=True)
        with cover.open("rb") as reader:
            self.db.delete_media(mids[0])
            self.assertEqual(reader.read(), bytes([mids[0]]))
            self.assertEqual(self.db.get_group_media_ids(group), [mids[1]])
        self.db.reopen()
        self.db.retry_group_cover(group)
        self.assertEqual(cover.read_bytes(), bytes([mids[1]]))
        with cover.open("rb"):
            self.db.remove_from_group(group, [mids[1]])
        self.db.retry_group_cover(group)
        self.assertFalse(cover.exists())


    def test_trash_failure_keeps_file_record_and_annotations(self):
        mid, file = self.media()
        tag = self.db.add_tag("保留标签")
        self.db.add_tags_to_medias([mid], [tag])
        with patch("src.recovery.QFile") as native:
            native.return_value.moveToTrash.return_value = False
            native.return_value.errorString.return_value = "generated error"
            with self.assertRaises(OSError):
                remove_to_archive(self.db, mid, True)
        self.assertTrue(file.exists())
        self.assertIsNotNone(self.db.get_media(mid))
        self.assertEqual(self.db.get_tag_ids_for_media(mid), {tag})
        self.assertEqual(self.db.list_archives(), [])

    def test_record_restore_preserves_annotations_group_and_favorite(self):
        mid, file = self.media()
        tag = self.db.add_tag("标签")
        author = self.db.add_author("Alice")
        self.db.add_tags_to_medias([mid], [tag])
        self.db.add_authors_to_medias([mid], [author])
        group = self.db.create_group("组", [mid])
        self.assertFalse(file.exists())
        grouped_file = paths.from_rel(self.db.get_media(mid)['rel_path'])
        annotate(self.db,[mid], favorite=True, notes="保留备注")
        archive = remove_to_archive(self.db, mid)
        self.assertTrue(grouped_file.is_file())
        self.assertIsNone(self.db.get_media(mid))
        restored = self.db.restore_archive(archive)
        self.assertEqual(restored, mid)
        self.assertEqual(self.db.get_tag_ids_for_media(mid), {tag})
        self.assertEqual(self.db.get_author_ids_for_media(mid), {author})
        self.assertEqual(self.db.get_group_media_ids(group), [mid])
        self.assertEqual(self.db.get_media(mid)["notes"], "保留备注")
        self.assertTrue(self.db.get_media(mid)["favorite"])

    def test_returned_trash_restores_only_the_original_and_keeps_manual_archives(self):
        mid, file = self.media()
        other, _ = self.media("keep-record.txt")
        manual = remove_to_archive(self.db, other)
        annotate(self.db, [mid], favorite=True, notes="回收前的备注")
        parked = self.root / "simulated-trash"
        with patch("src.recovery.QFile") as native:
            native.return_value.moveToTrash.side_effect = lambda: bool(file.rename(parked))
            archive = remove_to_archive(self.db, mid, True)
        with self.assertRaisesRegex(ValueError, "请先在系统回收站"):
            self.db.restore_archive(archive)
        checker = ReturnedTrash()
        restored = Mock()
        def check():
            checker.reconcile(self.db, threading.Lock(), threading.Event(), restored)
        file.write_bytes(b"unrelated content")
        check()
        restored.assert_not_called()
        self.assertIsNone(self.db.get_media(mid))
        parked.replace(file)
        check()
        check()
        restored.assert_called_once()
        self.assertTrue(self.db.get_media(mid)["favorite"])
        self.assertEqual(self.db.get_media(mid)["notes"], "回收前的备注")
        self.assertEqual([record["id"] for record in self.db.list_archives()], [manual])

    def test_legacy_trash_matches_hash_before_restoring(self):
        file = Path(self.media_tmp.name) / "legacy.txt"
        file.write_bytes(b"abcd")
        media_id = self.db.insert_media(file.name, paths.to_rel(file), file.name, "other", 4,
                                        sha256=paths.sha256_prefix(file, 64))
        self.db.prepare_archive(media_id, True)
        self.db.delete_media(media_id)
        checker = ReturnedTrash()
        restored = Mock()
        file.write_bytes(b"bad!")
        checker.reconcile(self.db, threading.Lock(), threading.Event(), restored)
        self.assertIsNone(self.db.get_media(media_id))
        file.write_bytes(b"abcd")
        os.utime(file, (file.stat().st_mtime + 1, file.stat().st_mtime + 1))
        checker.reconcile(self.db, threading.Lock(), threading.Event(), restored)
        restored.assert_called_once()

    def test_restore_conflict_retains_recovery_information(self):
        mid, file = self.media()
        archive = remove_to_archive(self.db, mid)
        self.db.insert_media(file.name, paths.to_rel(file), "replacement", "other")
        with self.assertRaises(ValueError):
            self.db.restore_archive(archive)
        self.assertEqual(len(self.db.list_archives()), 1)



    def test_smart_filters_search_authors_platforms_and_saved_conditions(self):
        a, _ = self.media("a.txt")
        b, _ = self.media("b.txt", b"b")
        tag1, tag2 = self.db.add_tag("一"), self.db.add_tag("二")
        author = self.db.add_author("Alice")
        self.db.set_author_profile(author, "", ["Pixiv"])
        platform = self.db.list_platforms()[0]["id"]
        self.db.add_authors_to_medias([a], [author])
        self.db.add_tags_to_medias([a], [tag1])
        annotate(self.db,[a], favorite=True)
        self.assertEqual(searcher.count(self.db, SearchSpec(collection="favorites")), 1)
        self.assertEqual(searcher.count(self.db, SearchSpec(collection="untagged")), 1)
        self.assertEqual(searcher.count(self.db, SearchSpec(collection="unauthored")), 1)
        self.assertEqual(searcher.count(self.db, SearchSpec(author_id=author, platform_id=platform)), 1)
        self.assertEqual(searcher.count(self.db, SearchSpec(tag_ids=[tag1, tag2], tag_mode="any")), 1)
        self.assertEqual(searcher.count(self.db, SearchSpec(tag_ids=[tag1, tag2])), 0)
        self.db.save_collection("待整理", {"collection": "untagged"})
        spec = SearchSpec(**json.loads(self.db.list_collections()[0]["spec"]))
        self.assertEqual([r["id"] for r in searcher.search(self.db, spec)], [b])
        self.db.add_tags_to_medias([b], [tag2])
        self.assertEqual(searcher.count(self.db, spec), 0)


    def test_cancelled_import_keeps_retry_inputs_and_batch_status(self):
        source = self.root / "fixture.txt"
        source.write_bytes(b"cancel fixture")
        event = threading.Event()
        event.set()
        stats = import_files(self.db, [source], mode="move", cancel_event=event)
        self.assertTrue(stats["cancelled"])
        self.assertEqual(stats["retry_files"], [str(source)])
        self.assertTrue(source.exists())
        self.assertEqual(self.db.list_import_batches()[0]["status"], "cancelled")





    def test_failed_configuration_replace_rolls_back_database_settings_and_thumbs(self):
        mid, _ = self.media()
        source = Database(self.root / "candidate.db")
        source.insert_media("candidate", "media/candidate", "candidate", "other")
        source.close()
        archive = self.root / "candidate.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.write(self.root / "candidate.db", "library.db")
            zf.writestr("settings.json", '{"theme":"dark"}')
        settings_path = self.root / "settings.json"
        settings_path.write_text('{"theme":"light"}', encoding="utf8")
        thumbs = self.root / "thumbs"
        thumbs.mkdir()
        (thumbs / "fixture.jpg").write_bytes(b"synthetic thumbnail bytes")
        def fail(done, total, label):
            if done == 2:
                raise RuntimeError("generated replacement failure")
        with patch.object(paths, "SETTINGS_PATH", settings_path), patch.object(paths, "THUMBS_DIR", thumbs), patch.object(settings, "_cache", None):
            with self.assertRaises(RuntimeError):
                import_config_replace(self.db, archive, fail)
            self.assertIsNotNone(self.db.get_media(mid))
            self.assertEqual(settings.load(force=True)["theme"], "light")
            self.assertEqual((thumbs / "fixture.jpg").read_bytes(), b"synthetic thumbnail bytes")

    def test_content_hash_reuses_cross_folder_imports_and_indexes_old_records(self):
        mid, source = self.media()
        self.assertIsNone(self.db.get_media(mid)["sha256"])
        result = index_content_hashes(self.db)
        self.assertEqual(result["indexed"], 1)
        self.assertEqual(len(self.db.get_media(mid)["sha256"]), 64)
        other = self.root / "different-name.txt"
        other.write_bytes(source.read_bytes())
        stats = import_files(self.db, [other], target_subdir="another-folder")
        self.assertEqual(stats["duplicates"], [mid])
        self.assertEqual(stats["imported"], [])

    def test_json_metadata_export_keeps_notes_and_relations(self):
        mid, _ = self.media()
        author = self.db.add_author("Alice")
        annotate(self.db,[mid], add_authors=[author], favorite=True, notes="便携备注")
        target = self.root / "metadata.json"
        export_metadata_json(self.db, target)
        exported = json.loads(target.read_text(encoding="utf8"))
        self.assertEqual(exported["tables"]["media"][0]["notes"], "便携备注")
        self.assertEqual(exported["tables"]["media_author"][0]["author_id"], author)


    def test_qprocess_conversion_with_generated_audio(self):
        if not paths.find_tool("ffmpeg"):
            self.skipTest("Optional ffmpeg not available")
        source = self.root / "generated.wav"
        with wave.open(str(source), "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(8000)
            audio.writeframes(b"\x00\x00" * 800)
        output = convert(source, "audio", "wav", self.root)
        self.assertNotEqual(output, source)
        self.assertGreater(output.stat().st_size, 44)
        self.assertTrue(source.exists())

    def test_animation_conversion_keeps_frames_and_timing(self):
        from PIL import Image
        from PySide6.QtCore import QSize
        from src.preview import decode_original
        from src.converter import formats_for

        source = self.root / "motion.gif"
        frames = [Image.new("RGB", (8, 6), color) for color in ("red", "blue")]
        frames[0].save(source, save_all=True, append_images=frames[1:], duration=[80, 120], loop=2)
        self.assertIn("webp", formats_for("animation", source=source))
        self.assertIn("mp4", formats_for("animation", source="media/loop.mp4"))
        poster = decode_original(source, "animation", QSize(8, 6))
        self.assertEqual((poster.width(), poster.height()), (8, 6))
        self.assertEqual(convert(source, "animation", "gif", self.root).read_bytes(), source.read_bytes())
        webp = convert(source, "animation", "webp", self.root)
        restored = convert(webp, "animation", "gif", self.root)
        for path in (webp, restored):
            with Image.open(path) as result:
                self.assertEqual(result.n_frames, 2)
                for i, duration in enumerate((80, 120)):
                    result.seek(i)
                    result.load()
                    self.assertEqual(result.info["duration"], duration)
                self.assertEqual(result.info["loop"], 3 if path == webp else 2)

    def test_quiet_process_can_be_cancelled_without_waiting_for_stdout(self):
        from PySide6.QtCore import QProcess
        cancel = threading.Event()
        root = self.root
        class QuietProcess:
            MergedChannels, NotRunning, NormalExit = QProcess.MergedChannels, QProcess.NotRunning, QProcess.NormalExit
            running = False
            def setProcessChannelMode(self, mode):
                pass
            def start(self, program, args):
                self.running = True
                Path(args[-1]).write_bytes(b"partial fixture")
            def waitForStarted(self, timeout):
                return True
            def state(self):
                return QProcess.Running if self.running else QProcess.NotRunning
            def waitForReadyRead(self, timeout):
                cancel.set()
            def readAllStandardOutput(self):
                return b""
            def kill(self):
                self.running = False
            def waitForFinished(self, timeout):
                return True
            def close(self):
                pass
        with patch("src.converter.QProcess", QuietProcess):
            with self.assertRaisesRegex(RuntimeError, "取消"):
                _convert_av("fixture-executable", root / "input", "audio", "wav", root, "cancelled", cancel_event=cancel)
        self.assertFalse((self.root / "cancelled.wav").exists())


    def test_advanced_filters_and_excluded_tags(self):
        mid = self.db.insert_media("image", "media/image", "横向作品", "image", width=1920, height=1080, file_size=2 * 1024**2)
        tag = self.db.add_tag("排除项")
        self.assertEqual(searcher.count(self.db, SearchSpec(orientation="landscape", min_width=1000, min_size=1024**2)), 1)
        self.assertEqual(searcher.count(self.db, SearchSpec(orientation="portrait")), 0)
        self.db.add_tags_to_medias([mid], [tag])
        self.assertEqual(searcher.count(self.db, SearchSpec(exclude_tag_ids=[tag])), 0)
        with self.assertRaises(ValueError):
            SearchSpec.from_dict({"collection": None})

    def test_config_merge_remaps_saved_queries_and_preserves_new_metadata(self):
        source = Database(self.root / "source-config.db")
        try:
            mid = source.insert_media("source", "media/source", "source", "other")
            aid = source.add_author("Alice")
            source.set_author_profile(aid, "", ["Pixiv"])
            pid = source.list_platforms()[0]["id"]
            tid = source.add_tag("source-tag")
            annotate(source,[mid], add_tags=[tid], add_authors=[aid], favorite=True, notes="导入备注")
            source.save_collection("保存的筛选", {"author_id": aid, "platform_id": pid, "tag_ids": [tid]})
            archive = self.root / "metadata-config.zip"
            export_config(source, archive, include_thumbs=False)
        finally:
            source.close()
        other = self.db.add_author("Other")
        self.db.set_author_profile(other, "", ["OtherPlatform"])
        self.db.add_tag("local-tag")
        import_config_merge(self.db, archive)
        spec = SearchSpec.from_dict(json.loads(self.db.list_collections()[0]["spec"]))
        self.assertNotEqual(spec.author_id, aid)
        self.assertEqual(searcher.count(self.db, spec), 1)
        self.assertEqual(searcher.search(self.db, spec)[0]["notes"], "导入备注")
        self.assertTrue(searcher.search(self.db, spec)[0]["favorite"])

    def test_reimport_restores_missing_canonical_file(self):
        source = self.root / "reimport.txt"
        source.write_bytes(b"synthetic restoration fixture")
        initial = import_files(self.db, [source])
        mid = initial["imported"][0]
        destination = paths.from_rel(self.db.get_media(mid)["rel_path"])
        destination.unlink()
        self.db.set_missing([mid], True)
        repeated = import_files(self.db, [source], target_subdir="another")
        self.assertEqual(repeated["duplicates"], [mid])
        self.assertTrue(destination.exists())
        self.assertFalse(self.db.get_media(mid)["missing"])

    def test_short_hash_path_collision_preserves_both_files(self):
        source = self.root / "collision.txt"
        source.write_bytes(b"generated full hash collision test fixture")
        digest = paths.sha256_prefix(source, 64)
        old = paths.MEDIA_DIR / f"{digest[:16]}.txt"
        old.write_bytes(b"different existing fixture")
        self.addCleanup(lambda: old.unlink(missing_ok=True))
        old_id = self.db.insert_media(old.name, paths.to_rel(old), "existing", "other", sha256=paths.sha256_prefix(old, 64))
        result = import_files(self.db, [source])
        self.assertEqual(len(result["imported"]), 1)
        self.assertNotEqual(result["imported"][0], old_id)
        self.assertEqual(old.read_bytes(), b"different existing fixture")
        row = self.db.get_media(result["imported"][0])
        self.assertEqual(Path(row["file_name"]).stem, digest)


    def test_collections_and_dimensions_keep_matching_group_members_visible(self):
        mid = self.db.insert_media("wide", "media/wide", "wide", "image", width=1920, height=1080, file_size=2048)
        group = self.db.create_group("包含横图的组", [mid])
        annotate(self.db,[mid], favorite=True)
        results = searcher.search(self.db, SearchSpec(orientation="landscape", min_width=1000, collection="favorites"))
        self.assertEqual([r["id"] for r in results], [group])
        batch = self.db.begin_import_batch()
        self.db.finish_import_batch(batch, {"imported": [mid]})
        self.assertEqual([r["id"] for r in searcher.search(self.db, SearchSpec(collection="batch:" + batch))], [group])



    def test_conversion_callback_failure_stops_process_before_cleanup(self):
        from PySide6.QtCore import QProcess
        running = [True]
        process = Mock()
        process.state.side_effect = lambda: QProcess.Running if running[0] else QProcess.NotRunning
        process.waitForStarted.return_value = True
        process.readAllStandardOutput.return_value = b"out_time_us=100000\n"
        process.kill.side_effect = lambda: running.__setitem__(0, False)
        def cleanup(*args, **kwargs):
            self.assertFalse(running[0], "Output is still locked by ffmpeg")
        native = Mock(return_value=process, MergedChannels=QProcess.MergedChannels,
                      NotRunning=QProcess.NotRunning, NormalExit=QProcess.NormalExit)
        with patch("src.converter.QProcess", native), patch.object(Path, "unlink", cleanup):
            with self.assertRaisesRegex(ValueError, "generated callback failure"):
                _convert_av("fixture", self.root / "input", "audio", "wav", self.root,
                            "partial", duration=1,
                            progress_cb=Mock(side_effect=ValueError("generated callback failure")))
        process.kill.assert_called_once()



if __name__ == "__main__":
    unittest.main()
