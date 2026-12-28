"""Regression checks using only disposable records and generated fixtures."""

import json
import sqlite3
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import test_support  # noqa: F401
from src import paths, settings
from src.config_io import export_config, inspect_config, import_config_merge, import_config_replace, _replace_file
from src.db import Database
from src.importer import _import_one, sanitize_subdir


class RegressionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="mfm_regression_")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db = Database(self.root / "library.db")
        self.addCleanup(self.db.close)

    def media(self, name="fixture"):
        return self.db.insert_media(name, f"media/{name}", name, "other")

    def test_scan_indexes_only_unclaimed_files_for_relocation(self):
        import hashlib
        media = self.root / "media"
        media.mkdir()
        with patch.multiple(paths, DATA_DIR=self.root, MEDIA_DIR=media):
            for index in range(100):
                path = media / f"registered-{index}.bin"
                path.write_bytes(bytes([index]))
                mid = self.db.insert_media(path.name, paths.to_rel(path), path.name, "other", 1,
                                           sha256=hashlib.sha256(bytes([index])).hexdigest())
            with patch.object(self.db, "_relocation_index", side_effect=AssertionError("unnecessary index")):
                self.assertEqual(self.db.scan_media_files()["missing"], 0)
            subdir = media / "nested"
            subdir.mkdir()
            path.rename(subdir / "moved.bin")
            with patch.object(paths, "sha256_prefix", wraps=paths.sha256_prefix) as digest:
                self.assertEqual(self.db.scan_media_files()["relocated"], 1)
                self.assertEqual(digest.call_count, 1)
            self.assertEqual(self.db.get_media(mid)["rel_path"], "media/nested/moved.bin")

    def test_media_zip_preserves_case_collisions_and_unions_selected_tags(self):
        from src.exporter import export_media_zip

        ids = []
        for idx, name in enumerate(("Photo.png", "PHOTO (2).png", "photo.PNG", "extra.png")):
            stored = paths.MEDIA_DIR / f"zip-fixture-{idx}.png"
            stored.write_bytes(f"contents-{idx}".encode())
            ids.append(self.db.insert_media(stored.name, paths.to_rel(stored), name, "image"))
        tag_a, tag_b = (self.db.add_tag(name) for name in ("A", "B"))
        self.db.add_tags_to_medias(ids[:2], [tag_a])
        self.db.add_tags_to_medias([ids[2]], [tag_b])

        archive = self.root / "export.zip"
        result = export_media_zip(self.db, [tag_a, tag_b], archive)
        self.assertEqual((result["count"], result["missing"]), (3, 0))
        self.assertFalse(self.db.list_media_raw(tag_ids=[tag_a, tag_b]))
        with zipfile.ZipFile(archive) as bundle:
            self.assertEqual(len({name.casefold() for name in bundle.namelist()}), 3)
            bundle.extractall(self.root / "unpacked")
        self.assertEqual({file.read_bytes() for file in (self.root / "unpacked/image").iterdir()},
                         {b"contents-0", b"contents-1", b"contents-2"})

        # B selects one member. A group-only tag includes both, even alongside B.
        gid = self.db.create_group("Bundle", ids[2:])
        group_tag = self.db.add_tag("Whole group")
        self.db.add_tags_to_medias([gid], [group_tag])
        for selected, count in (([tag_b], 1), ([group_tag], 2), ([tag_b, group_tag], 2), ([], 4)):
            with self.subTest(tags=selected):
                self.assertEqual(export_media_zip(self.db, selected, archive)["count"], count)

    def test_similar_groups_match_exhaustive_hamming_distances(self):
        import random
        import threading
        from src.similar import find_groups

        rng = random.Random(107)
        values = [0xd345532905bcfda4, 0xda47532805bcfda4, 0, 0, 1, 3, 15, (1 << 64) - 1]
        for _ in range(20):
            value = rng.getrandbits(64)
            # Differences at both ends of the hash, with transitive neighbors.
            values.extend([value, value ^ (1 << 63), value ^ (1 << 63) ^ 7])
        rows = [{"id": i, "phash": f"{v:016x}"} for i, v in enumerate(values)]
        rows.append({"id": len(rows), "phash": "invalid"})
        for threshold in (0, 1, 4, 8, 9, 16, 32, 64):
            with self.subTest(threshold=threshold):
                expected = [{i} for i in range(len(values))]
                for i, value in enumerate(values):
                    for j in range(i):
                        if (value ^ values[j]).bit_count() <= threshold and expected[i] is not expected[j]:
                            joined = expected[i] | expected[j]
                            for member in joined:
                                expected[member] = joined
                groups = find_groups(rows, threshold)
                self.assertEqual({tuple(sorted(r["id"] for r in group)) for group in groups},
                                 {tuple(sorted(group)) for group in expected if len(group) > 1})
        cancelled = threading.Event()
        self.assertEqual(find_groups(rows, 16, lambda *_: cancelled.set(), cancelled), [])

    def test_similar_blocks_keep_chains_order_fallback_and_cancellation(self):
        import random
        import threading
        from src import similar
        rng = random.Random(31071)
        hashes = [rng.getrandbits(64) for _ in range(730)]
        # Each link is eight bits apart. The end points are farther apart.
        hashes[49] = hashes[0] ^ 255
        hashes[621] = hashes[49] ^ (255 << 24)
        hashes.append(hashes[0])
        rows = [dict(id=i, phash=f"{value:016x}") for i, value in enumerate(hashes)]
        for threshold in (8, 10, 16):
            with patch.dict("sys.modules", {"numpy": None}):
                expected = similar.find_groups(rows, threshold)
            self.assertTrue(expected)
            self.assertEqual(similar.find_groups(rows, threshold), expected)
        cancel = threading.Event()
        self.assertEqual(similar.find_groups(rows, 10, lambda *_: cancel.set(), cancel), [])
        dense = [dict(id=i, phash=f"{i:016x}") for i in range(600)]
        self.assertEqual(similar.find_groups(dense, 16), [dense])

    def test_animation_import_filter_thumbnail_and_group_reading(self):
        from PIL import Image
        from src.importer import import_files, thumbnail_path
        still, next_frame = Image.new("RGB", (8, 6), "red"), Image.new("RGB", (8, 6), "blue")
        paths_in = [self.root / name for name in ("single.GIF", "animated.webp", "still.webp")]
        still.save(paths_in[0])
        still.save(paths_in[1], save_all=True, append_images=[next_frame], duration=90)
        still.save(paths_in[2])
        result = import_files(self.db, paths_in)
        self.assertFalse(result["failed"])
        ids = result["imported"]
        self.assertEqual([self.db.get_media(mid)["media_type"] for mid in ids], ["animation","animation","image"])
        self.assertEqual(self.db.count_media(media_type="animation"), 2)
        self.assertEqual(self.db.count_media(media_type="image"), 1)
        self.assertEqual(self.db.get_media(ids[1])["width"], 8)
        self.assertTrue(all(thumbnail_path(mid).is_file() for mid in ids))
        self.assertTrue(all(mid in {r["id"] for r in self.db.web_cover_candidates(images_only=True)[0]} for mid in ids))
        group = self.db.create_group("mixed", ids)
        summary = self.db.group_summaries([group])[group]
        self.assertTrue(summary["can_read"])
        self.assertEqual(summary["image_count"], 1)

    def test_legacy_animation_migration_merge_restore_and_background_identification(self):
        from PIL import Image
        from src.importer import webp_animation_flag
        def legacy(name, kind, resource=None):
            mid = self.db.insert_media(name, "media/" + name, name, kind)
            if resource:
                self.db.save_editor([{"id":mid, "links":[{"url":resource, "alias":"原图"}]}])
            return mid
        gif = legacy("motion.GIF", "image")
        pixiv = legacy("generated.webp", "image", "https://i.pximg.net/img-original/img/example_ugoira0.jpg")
        x = legacy("loop.mp4", "video", "https://video.twimg.com/tweet_video/a.mp4?tag=2")
        ordinary = legacy("video.mp4", "video", "https://video.twimg.com/ext_tw_video/a.mp4")
        unknown = legacy("local-static.webp", "image")
        archived = legacy("archived.gif", "image")
        archive = self.db.prepare_archive(archived)
        self.db.delete_media(archived)
        with self.db.conn:
            self.db.conn.execute("ALTER TABLE media DROP COLUMN webp_static_stamp")
        backup = self.root / "legacy.zip"
        export_config(self.db, backup, include_thumbs=False)
        self.db.reopen()
        self.db.restore_archive(archive)
        self.assertEqual([self.db.get_media(mid)["media_type"] for mid in (gif, pixiv, x, ordinary, unknown, archived)],
                         ["animation","animation","animation","video","image","animation"])
        merged = Database(self.root / "merged.db")
        self.addCleanup(merged.close)
        import_config_merge(merged, backup)
        self.assertEqual(merged.get_media_by_rel_path("media/loop.mp4")["media_type"], "animation")

        # Only existing WebP files need a header check. A changed file invalidates its cached result.
        file = paths.MEDIA_DIR / "local-static.webp"
        self.addCleanup(file.unlink, missing_ok=True)
        first = Image.new("RGB", (14, 12), "red")
        first.save(file)
        with patch("src.importer.webp_animation_flag", wraps=webp_animation_flag) as probe:
            self.db.scan_media_files()
            self.db.scan_media_files()
            self.assertEqual(probe.call_count, 1)
            first.save(paths.from_rel(self.db.get_media(unknown)['rel_path']), save_all=True,
                       append_images=[Image.new("RGB", first.size, "pink")], duration=75)
            self.db.scan_media_files()
            self.assertEqual(probe.call_count, 2)
        self.assertEqual(self.db.get_media(unknown)["media_type"], "animation")

    def test_manual_group_annotations_survive_member_removal(self):
        media = self.media()
        tag = self.db.add_tag("tag")
        author = self.db.add_author("author")
        self.db.add_tags_to_medias([media], [tag])
        self.db.add_authors_to_medias([media], [author])
        group = self.db.create_group("group", [media])
        self.db.add_tags_to_medias([group], [tag])
        self.db.add_authors_to_medias([group], [author])
        self.db.remove_tags_from_medias([media], [tag])
        self.db.remove_authors_from_medias([media], [author])
        self.assertEqual(self.db.get_tag_ids_for_media(group), {tag})
        self.assertEqual(self.db.get_author_ids_for_media(group), {author})

    def test_delete_category_merges_links_and_preserves_manual_flag(self):
        media = self.media()
        second = self.media("second")
        category = self.db.add_category("category")
        source = self.db.add_tag("same", category)
        target = self.db.add_tag("same")
        other = self.db.add_tag("other", category)
        self.db.add_tags_to_medias([media], [target], auto=True)
        self.db.add_tags_to_medias([media, second], [source])
        self.db.delete_category(category)
        self.assertIsNone(self.db.get_category(category))
        self.assertIsNone(self.db.get_tag(source))
        self.assertIsNone(self.db.get_tag(other)["category_id"])
        for mid in (media, second):
            self.assertEqual(self.db.get_tag_ids_for_media(mid), {target})
        self.assertEqual(self.db.conn.execute(
            "SELECT auto FROM media_tag WHERE media_id = ? AND tag_id = ?",
            (media, target),
        ).fetchone()[0], 0)

    def test_invalid_settings_fall_back_to_defaults(self):
        bad = dict(import_mode=[], theme=None, media_storage_mode="unknown", media_lossy_enabled="true", similar_threshold="invalid",
                   roam_enabled=0, roam_trigger="always", roam_animation="false", roam_audio="false",
                   roam_interval_s=0, roam_delay_ms=5001, roam_volume=True,
                   export_dir=42, config_dir=[], export_ask="false")
        with patch.object(paths, "SETTINGS_PATH", self.root / "settings.json"), \
                patch.object(settings, "_cache", None):
            paths.SETTINGS_PATH.write_text(json.dumps(bad), encoding="utf-8")
            self.assertEqual(settings.load(force=True), settings.DEFAULTS)
            settings.save(bad)
            self.assertEqual(settings.load(force=True), settings.DEFAULTS)
            good = dict(settings.DEFAULTS, theme="dark", media_storage_mode="speed", similar_threshold=16,
                        roam_trigger="visible", roam_animation=False, roam_audio=False,
                        roam_interval_s=60, roam_delay_ms=5000, roam_volume=0,
                        export_ask=False)
            settings.save(good)
            self.assertEqual(settings.load(force=True), good)

    def test_old_settings_get_balanced_storage_without_losing_preferences(self):
        with patch.object(paths, "SETTINGS_PATH", self.root / "settings.json"), \
                patch.object(settings, "_cache", None):
            paths.SETTINGS_PATH.write_text('{"theme":"dark"}', encoding="utf-8")
            self.assertEqual(settings.get("media_storage_mode"), "balanced")
            settings.update({"media_storage_mode": "space"})
            saved = settings.load(force=True)
            self.assertEqual((saved["theme"], saved["media_storage_mode"]), ("dark", "space"))

    def test_non_object_manifest_is_rejected(self):
        for value in ([], None, "text", 1):
            archive = self.root / "config.zip"
            with zipfile.ZipFile(archive, "w") as zf:
                zf.writestr("library.db", b"fixture")
                zf.writestr("manifest.json", json.dumps(value))
            with self.assertRaisesRegex(ValueError, "JSON"):
                inspect_config(archive)

    def test_roaming_settings_from_current_and_old_backups(self):
        with patch.object(paths, "SETTINGS_PATH", self.root / "settings.json"), patch.object(settings, "_cache", None):
            settings.update({"roam_trigger": "visible", "roam_animation": False, "roam_video": False})
            archive = self.root / "current.zip"
            export_config(self.db, archive, include_thumbs=False)
            settings.save({})
            import_config_replace(self.db, archive)
            restored = settings.load(force=True)
            self.assertEqual(restored["roam_trigger"], "visible")
            self.assertFalse(restored["roam_animation"])
            self.assertFalse(restored["roam_video"])

            old_archive = self.config_archive()
            with zipfile.ZipFile(old_archive, "a") as zf:
                zf.writestr("settings.json", json.dumps({"roam_enabled": False, "roam_delay_ms": 500}))
            import_config_replace(self.db, old_archive)
            restored = settings.load(force=True)
            self.assertEqual(restored["roam_trigger"], "hover")
            self.assertTrue(restored["roam_animation"])
            self.assertFalse(restored["roam_enabled"])
            self.assertEqual(restored["roam_delay_ms"], 500)

    def config_archive(self):
        source = Database(self.root / "source.db")
        try:
            source.insert_media("new", "media/new", "new", "other")
        finally:
            source.close()
        archive = self.root / "config.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.write(self.root / "source.db", "library.db")
        return archive

    def test_replace_uses_current_database_and_backs_it_up(self):
        self.media("old")
        default_db = self.root / "default.db"
        default_db.write_bytes(b"untouched")
        with patch.object(paths, "DB_PATH", default_db):
            result = import_config_replace(self.db, self.config_archive())
        self.assertEqual(default_db.read_bytes(), b"untouched")
        self.assertEqual(self.db.list_media_raw()[0]["original_name"], "new")
        backup = sqlite3.connect(self.root / result["backup"])
        try:
            self.assertEqual(backup.execute("SELECT original_name FROM media").fetchone()[0], "old")
        finally:
            backup.close()

    def test_replace_failure_reopens_current_database(self):
        self.media("old")
        with patch("src.config_io._replace_file", side_effect=OSError("fixture")):
            with self.assertRaises(OSError):
                import_config_replace(self.db, self.config_archive())
        self.assertEqual(self.db.list_media_raw()[0]["original_name"], "old")

    def test_lossy_consent_stays_with_current_library(self):
        with patch.object(paths, "SETTINGS_PATH", self.root / "settings.json"), patch.object(settings, "_cache", None):
            self.assertFalse(settings.get("media_lossy_enabled"))
            settings.update({"media_lossy_enabled": True, "theme": "dark"})
            archive = self.root / "backup.zip"
            export_config(self.db, archive, include_thumbs=False)
            with zipfile.ZipFile(archive) as zf:
                exported = json.loads(zf.read("settings.json"))
            self.assertFalse(exported["media_lossy_enabled"])
            self.assertTrue(settings.get("media_lossy_enabled"))
            foreign = self.config_archive()
            with zipfile.ZipFile(foreign, "a") as zf:
                zf.writestr("settings.json", json.dumps({"media_lossy_enabled": True, "theme": "dark"}))
            import_config_replace(self.db, foreign)
            self.assertFalse(settings.load(force=True)["media_lossy_enabled"])
            self.assertEqual(settings.get("theme"), "dark")

    def test_copy_failure_preserves_target(self):
        target = self.root / "target"
        target.write_bytes(b"untouched")
        with patch("src.config_io.shutil.copy2", side_effect=OSError("fixture")):
            with self.assertRaises(OSError):
                _replace_file(self.root / "unused", target)
        self.assertEqual(target.read_bytes(), b"untouched")

    def test_incomplete_schema_is_rejected_before_replacement(self):
        self.media("old")
        source = self.root / "invalid.db"
        with closing(sqlite3.connect(source)) as conn:
            conn.execute("CREATE TABLE media (id INTEGER PRIMARY KEY)")
            conn.commit()
        archive = self.root / "invalid.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.write(source, "library.db")
        with self.assertRaises(ValueError):
            import_config_replace(self.db, archive)
        self.assertEqual(self.db.list_media_raw()[0]["original_name"], "old")

    def test_import_cannot_escape_media_directory(self):
        source = self.root / "source.txt"
        source.write_text("generated fixture", encoding="utf-8")
        # Also guard direct callers that bypass subdirectory sanitization.
        with self.assertRaisesRegex(ValueError, "媒体目录"):
            _import_one(self.db, source, "../../outside", "copy")
        for raw in ("C:/outside", "folder/../child", "folder\\child"):
            subdir = sanitize_subdir(raw)
            dest = paths.MEDIA_DIR / subdir
            self.assertTrue(dest.resolve().is_relative_to(paths.MEDIA_DIR.resolve()))
            self.assertNotIn(":", subdir)


if __name__ == "__main__":
    unittest.main()
