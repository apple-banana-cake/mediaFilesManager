"""Author profiles, folder annotations, embedded management and original previews."""

import importlib.util
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import test_support  # noqa: F401
from PySide6.QtCore import QSize
from PySide6.QtGui import QFont, QFontDatabase, QImage, QColor, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from src import paths
from src.config_io import export_config, import_config_merge
from src.db import Database
from src.folder_rules import metadata_for_file, parse_folder_name
from src.importer import import_files
from src.importer import generate_thumbnail


class FeatureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        font_file = Path("C:/Windows/Fonts/msyh.ttc")
        if font_file.exists():
            font_id = QFontDatabase.addApplicationFont(str(font_file))
            families = QFontDatabase.applicationFontFamilies(font_id)
            if families:
                cls.app.setFont(QFont(families[0], 10))

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="mfm_features_")
        self.root = Path(self.tmp.name)
        self.db = Database(self.root / "library.db")
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.db.close)

    def test_author_and_platform_reuse_ignores_unicode_case(self):
        author = self.db.add_author("Straße")
        self.assertEqual(self.db.add_author(" STRASSE "), author)
        self.assertEqual(self.db.find_author("strasse")["id"], author)
        self.db.set_author_profile(author, "介绍", ["Pixiv", "PIXIV", "微博"])
        self.db.set_author_profile(author, None, ["pixiv", "X"], append=True)
        self.assertEqual(len(self.db.list_authors()), 1)
        self.assertEqual(len(self.db.list_platforms()), 3)
        self.assertEqual(self.db.get_author(author)["introduction"], "介绍")
        self.assertEqual(len(self.db.get_author_platforms(author)), 3)
        self.db.set_author_profile(author, "新介绍", ["Pixiv"])
        self.assertEqual(len(self.db.get_author_platforms(author)), 1)

    def test_legacy_case_variants_merge_without_losing_links(self):
        legacy = self.root / "legacy.db"
        with sqlite3.connect(legacy) as conn:
            conn.executescript("""
                CREATE TABLE author (id INTEGER PRIMARY KEY, name TEXT UNIQUE,
                    cover_media_id INTEGER, created_at TEXT);
                INSERT INTO author VALUES (1,'Alice',NULL,''),(2,'ALICE',NULL,'');
            """)
        conn.close()
        migrated = Database(legacy)
        try:
            self.assertEqual(len(migrated.list_authors()), 1)
            self.assertEqual(migrated.find_author("alice")["id"], 1)
            self.assertEqual(migrated.get_author(1)["introduction"], "")
            migrated.reopen()
            self.assertEqual(len(migrated.list_authors()), 1)
        finally:
            migrated.close()

    def test_nested_rules_inherit_tags_platforms_and_override_author(self):
        root = self.root / "[作者=Alice][平台=Pixiv][标签=风景] 合集"
        file = root / "[作者=Bob][标签=夜景,旅行] 子集" / "fixture.txt"
        metadata = metadata_for_file(file, [root])
        self.assertEqual(metadata["authors"], ["Bob"])
        self.assertEqual(metadata["platforms"], ["Pixiv"])
        self.assertEqual(metadata["tags"], ["风景", "夜景", "旅行"])
        immediate = metadata_for_file(file)
        self.assertEqual(immediate["platforms"], [])
        for key in ("发布者", "作者", "publisher", "AUTHOR"):
            self.assertEqual(parse_folder_name(f"[{key}=Alice]")["authors"], ["Alice"])
        self.assertEqual(parse_folder_name("普通相册 [2026]")["authors"], [])
        with self.assertRaises(ValueError):
            parse_folder_name("[作者=]")
        with self.assertRaises(ValueError):
            parse_folder_name("[作者=Alice")
        with self.assertRaises(ValueError):
            parse_folder_name("[AUTHOR=Alice][author=Bob")

    def test_legacy_case_merge_preserves_manual_links_and_profile(self):
        legacy = self.root / "duplicate-authors.db"
        seed = Database(legacy)
        mid = seed.insert_media("fixture", "media/fixture", "fixture", "other")
        first = seed.add_author("Alice")
        second = seed.add_author("Another")
        seed.add_authors_to_medias([mid], [first], auto=True)
        seed.add_authors_to_medias([mid], [second])
        seed.set_author_profile(second, "迁移保留的介绍", ["Pixiv"])
        seed.close()
        with sqlite3.connect(legacy) as conn:
            conn.execute("UPDATE author SET name = 'ALICE', name_key = NULL WHERE id = ?", (second,))
        conn.close()
        migrated = Database(legacy)
        try:
            self.assertEqual(migrated.get_author_ids_for_media(mid), {first})
            self.assertEqual(migrated.conn.execute(
                "SELECT auto FROM media_author WHERE media_id = ?", (mid,)).fetchone()[0], 0)
            self.assertEqual(migrated.get_author(first)["introduction"], "迁移保留的介绍")
            self.assertEqual([p["name"] for p in migrated.get_author_platforms(first)], ["Pixiv"])
            self.assertIsNone(migrated.get_author(second))
        finally:
            migrated.close()

    def test_import_copy_move_duplicate_annotations_and_opt_out(self):
        folder = self.root / "[作者=Alice][平台=Pixiv][标签=风景,旅行]"
        folder.mkdir()
        source = folder / "fixture.txt"
        source.write_bytes(b"generated fixture")
        existing = self.db.add_author("ALICE")
        self.db.set_author_profile(existing, "保留介绍", ["微博"])
        stats = import_files(self.db, [source], mode="move", metadata_roots=[folder])
        self.assertFalse(stats["failed"], stats)
        self.assertFalse(source.exists())
        mid = stats["imported"][0]
        self.assertEqual(self.db.get_author_ids_for_media(mid), {existing})
        self.assertEqual({t["name"] for t in self.db.get_tags_for_media(mid)}, {"风景", "旅行"})
        self.assertEqual(len(self.db.get_author_platforms(existing)), 2)
        self.assertEqual(self.db.get_author(existing)["introduction"], "保留介绍")
        source.write_bytes(b"generated fixture")
        repeated = import_files(self.db, [source], metadata_roots=[folder])
        self.assertEqual(repeated["duplicates"], [mid])
        other = folder / "second.txt"
        other.write_bytes(b"different fixture")
        stats = import_files(self.db, [other], recognize_folders=False)
        self.assertEqual(self.db.get_author_ids_for_media(stats["imported"][0]), set())

    def test_invalid_rule_does_not_move_source_or_create_record(self):
        folder = self.root / "[作者=]"
        folder.mkdir()
        source = folder / "invalid.txt"
        source.write_bytes(b"fixture")
        stats = import_files(self.db, [source], mode="move")
        self.assertEqual(len(stats["failed"]), 1)
        self.assertTrue(source.exists())
        self.assertEqual(self.db.list_media_raw(), [])

    def test_config_merge_preserves_biography_and_unions_platforms(self):
        author = self.db.add_author("Alice")
        self.db.set_author_profile(author, "源介绍", ["Pixiv"])
        archive = self.root / "configuration.zip"
        export_config(self.db, archive, include_thumbs=False)
        target = Database(self.root / "target.db")
        try:
            reused = target.add_author("ALICE")
            target.set_author_profile(reused, "本地介绍", ["微博"])
            import_config_merge(target, archive)
            self.assertEqual(len(target.list_authors()), 1)
            self.assertEqual(target.get_author(reused)["introduction"], "本地介绍")
            self.assertEqual(len(target.get_author_platforms(reused)), 2)
        finally:
            target.close()






if __name__ == "__main__":
    unittest.main()
