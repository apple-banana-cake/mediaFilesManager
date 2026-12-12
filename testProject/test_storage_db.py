"""Exercise the storage worker's persistent checkpoints using a disposable catalog."""

import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from pathlib import Path

import test_support  # noqa: F401 - redirects paths before app access
from src import paths
from src.db import Database


class StorageCheckTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Database(Path(folder.name) / "catalog.db")
        self.addCleanup(lambda: self.db.close())

    def add(self, name, kind="other"):
        return self.db.insert_media(name, f"media/{name}", name, kind)

    def ids(self, policy="mode-a", after=0, limit=64):
        return [row["id"] for row in self.db.storage_candidates(policy, after, limit)]

    def mark(self, policy="mode-a"):
        self.db.mark_storage_checked(policy, self.db.storage_candidates(policy, 0))

    def test_paging_modes_and_restart(self):
        first = self.add("first.bin")
        self.add("virtual", "group")
        self.db.set_missing([self.add("missing.bin")], True)
        second = self.add("second.bin")
        self.assertEqual(self.ids(limit=1), [first])
        self.assertEqual(self.ids(after=first), [second])
        self.mark()
        self.assertEqual(self.ids(), [])
        self.assertEqual(self.ids("mode-b"), [first, second])
        new = self.add("new.bin")
        self.assertEqual(self.ids(), [new])
        self.db.close()
        self.db = Database(self.db.path)  # regular process restart
        self.assertEqual(self.ids(), [new])
        self.mark("mode-b")
        self.assertEqual(self.ids(), [first, second, new])
        self.db.reset_storage_checks()
        self.assertEqual(self.ids("mode-b"), [first, second, new])

    def test_revision_migration_and_rollback(self):
        self.add("old.bin")
        self.db.get_or_create_author("Original")
        with self.db._lock, self.db.conn:
            self.db.conn.execute("DROP TRIGGER revision_tag_INSERT")
            self.db.conn.execute("DROP TABLE library_revision")
        self.db.close()
        self.db = Database(self.db.path)
        peer = Database(self.db.path)
        self.addCleanup(peer.close)
        baseline = self.db.change_versions()
        with self.assertRaisesRegex(ValueError, "rollback"):
            with peer._lock, peer.conn:
                peer.conn.execute("INSERT INTO tag(name) VALUES ('aborted')")
                raise ValueError("rollback")
        self.assertEqual(self.db.change_versions(), baseline)
        peer.add_tag("visible")
        self.assertGreater(self.db.change_versions()[1], baseline[1])
        self.assertEqual(self.db.find_author("ORIGINAL")["name"], "Original")

    def test_schema_initialization_waits_for_peer_storage_commit(self):
        mid = self.add("inflight.bin")
        peer = Database(self.db.path)
        self.addCleanup(peer.close)
        started = threading.Event()

        def initialize():
            with peer._lock:
                peer.conn.set_trace_callback(lambda sql: started.set() if sql.startswith("BEGIN") else None)
                try:
                    peer._initialize_schema()
                finally:
                    peer.conn.set_trace_callback(None)

        with ThreadPoolExecutor(1) as executor:
            with self.db._lock, self.db.conn:
                self.db.conn.execute("INSERT INTO storage_check (media_id, rel_path, policy_key) VALUES (?, ?, ?)",
                                     (mid, "media/inflight.bin", "mode-a"))
                future = executor.submit(initialize)
                self.assertTrue(started.wait(2))
                with self.assertRaises(TimeoutError):
                    future.result(timeout=.1)
            future.result(timeout=3)
        self.assertEqual(peer.storage_candidates("mode-a", 0), [])

    def test_replacement_rename_and_archive_restore(self):
        path = paths.MEDIA_DIR / "cache-original.bin"
        path.write_bytes(b"sample")
        mid = self.add(path.name)
        snapshot = self.db.storage_candidates("mode-a", 0)
        self.mark()
        self.db.rename_media(mid, "label only")
        self.assertEqual(self.ids(), [])
        self.db.rename_media(mid, "cache-renamed.bin", rename_file=True)
        self.db.mark_storage_checked("mode-a", snapshot)  # stale worker result
        self.assertEqual(self.ids(), [mid])
        self.db.rename_media(mid, path.name, rename_file=True)
        self.assertEqual(self.ids(), [mid])  # changing back must not revive old cache
        self.mark()
        self.db.set_missing([mid], True)
        self.db.mark_storage_checked("mode-a", snapshot)
        self.assertEqual(self.ids(), [])
        self.db.set_missing([mid], False)
        self.assertEqual(self.ids(), [mid])
        self.mark()
        self.db.set_missing([mid], False)  # importer replaced absent file before a scan
        self.assertEqual(self.ids(), [mid])
        self.mark()
        archive = self.db.prepare_archive(mid)
        self.db.delete_media(mid)
        self.db.mark_storage_checked("mode-a", snapshot)
        self.assertEqual(self.db.restore_archive(archive), mid)
        self.assertEqual(self.ids(), [mid])

    def test_old_library_and_configuration_replace(self):
        mid = self.add("old.bin")
        # Simulate an older library which has the media records but no cache.
        with self.db.conn:
            self.db.conn.execute("DROP TRIGGER invalidate_storage_check")
            self.db.conn.execute("DROP TABLE storage_check")
        self.db.reopen()
        self.assertEqual(self.ids(), [mid])
        self.mark()
        self.db.reopen()  # a configuration replacement can leave the same library path/IDs
        self.assertEqual(self.ids(), [mid])

    def test_upgrade_preexisting_storage_cache(self):
        mid = self.add("legacy.bin")
        with self.db.conn:
            self.db.conn.execute("ALTER TABLE storage_check DROP COLUMN allocated_bytes")
            self.db.conn.execute("ALTER TABLE storage_check DROP COLUMN file_identity")
            self.db.conn.execute("INSERT INTO storage_check VALUES (?, ?, ?)",
                                 (mid, "media/legacy.bin", "previous-format"))
        self.db.close()
        self.db = Database(self.db.path)
        self.assertEqual(self.db.storage_usage("previous-format"), {"bytes": 0, "unknown": 1})
        self.assertEqual(self.ids(), [mid])

    def test_physical_total_excludes_missing_groups_and_counts_shared_files_once(self):
        a, b, c, unknown = (self.add(n) for n in ["a", "b", "c", "unknown"])
        self.add("group", "group")
        self.db.set_missing([self.add("missing")], True)
        self.db.mark_storage_checked("current", self.db.storage_candidates("current", 0),
                                     allocations={a: (4096, "disk:1"), b: (4096, "disk:1"),
                                                  c: (8192, "disk:2")}, retry_ids={c, unknown})
        self.assertEqual(self.db.storage_usage("current"), {"bytes": 12288, "unknown": 1})
        self.assertEqual(self.ids("current"), [c, unknown])
        self.assertEqual(self.db.storage_usage("other-volume"), {"bytes": 0, "unknown": 4})
        self.db.delete_media(a)
        self.assertEqual(self.db.storage_usage("current")["bytes"], 12288)
        self.db.set_missing([b], True)
        self.assertEqual(self.db.storage_usage("current")["bytes"], 8192)


if __name__ == "__main__":
    unittest.main()
