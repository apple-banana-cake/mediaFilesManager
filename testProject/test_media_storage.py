"""Physical storage and policy checks; never use a real library."""

import ctypes
import io
import os
import random
import stat
import unittest
import wave
from types import SimpleNamespace
from unittest.mock import patch

import test_support
from src import media_storage as storage, paths


class StoragePolicy(unittest.TestCase):
    def test_bounded_sample_distinguishes_media(self):
        random_bytes = random.Random(1).randbytes(64 * 1024)
        modest = (b"\0" * 2048 + random_bytes[:14336]) * 8
        for contents, balanced, space in ((random_bytes, False, False),
                                          (bytes(65536), True, True), (modest, False, True)):
            with self.subTest(size=len(contents)):
                self.assertEqual(storage._promising(io.BytesIO(contents), len(contents), .75), balanced)
                self.assertEqual(storage._promising(io.BytesIO(contents), len(contents), .9375), space)

    def test_unsupported_platform(self):
        with patch.object(storage.os, "name", "posix"):
            self.assertFalse(storage.support_status(paths.MEDIA_DIR))
            self.assertEqual(storage.apply_mode(paths.MEDIA_DIR / "absent.wav", "space"), "unsupported")
            storage.begin_background_io()


@unittest.skipUnless(storage.support_status(paths.MEDIA_DIR), "requires a writable NTFS fixture volume with compression")
class NativeStorage(unittest.TestCase):
    def test_space_accepts_modest_savings_balanced_skips(self):
        file = paths.MEDIA_DIR / "mixed.pcm"
        rng = random.Random(3)
        original = b"".join(bytes(2048) + rng.randbytes(14336) for _ in range(64))
        file.write_bytes(original)
        storage.apply_mode(file, "speed")
        self.assertEqual(storage.apply_mode(file, "balanced"), "skipped")
        self.assertEqual(storage.apply_mode(file, "space"), "compressed")
        self.assertEqual(file.read_bytes(), original)

    def test_round_trip_allocation_and_seek(self):
        # Synthetic PCM silence with an audible marker halfway through.
        file = paths.MEDIA_DIR / "round-trip.wav"
        with wave.open(str(file), "wb") as f:
            f.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            f.writeframes(bytes(512 * 1024) + b"\x32\x01" * 2048 + bytes(512 * 1024))
        original = file.read_bytes()
        if file.stat().st_file_attributes & stat.FILE_ATTRIBUTE_COMPRESSED:
            self.assertEqual(storage.apply_mode(file, "speed"), "decompressed")
        self.assertEqual(storage.apply_mode(file, "balanced"), "compressed")
        self.assertTrue(file.stat().st_file_attributes & stat.FILE_ATTRIBUTE_COMPRESSED)
        # Small fixture: high-order DWORD is zero.
        allocated = ctypes.windll.kernel32.GetCompressedFileSizeW(str(file), None)
        self.assertLess(allocated, len(original) // 2)
        with file.open("rb") as f:
            f.seek(512 * 1024)
            self.assertEqual(f.read(128), original[512 * 1024:512 * 1024 + 128])
        self.assertEqual(file.read_bytes(), original)
        self.assertEqual(storage.apply_mode(file, "space"), "unchanged")
        with patch.object(storage.shutil, "disk_usage", return_value=SimpleNamespace(free=1)):
            self.assertEqual(storage.apply_mode(file, "speed"), "failed")
        self.assertTrue(file.stat().st_file_attributes & stat.FILE_ATTRIBUTE_COMPRESSED)
        self.assertEqual(storage.apply_mode(file, "speed"), "decompressed")
        self.assertFalse(file.stat().st_file_attributes & stat.FILE_ATTRIBUTE_COMPRESSED)
        self.assertEqual(storage.apply_mode(file, "speed"), "unchanged")
        self.assertEqual(file.read_bytes(), original)

    def test_hardlink_is_not_modified(self):
        outsider = paths.DATA_DIR / "other-name.wav"
        file = paths.MEDIA_DIR / "linked.wav"
        outsider.write_bytes(bytes(65536))
        try:
            os.link(outsider, file)
        except PermissionError:
            self.skipTest("fixture filesystem does not permit creating a hardlink")
        with patch.object(storage, "_set_compression") as change:
            self.assertEqual(storage.apply_mode(file, "space"), "skipped")
            change.assert_not_called()

    def test_policy_error_and_path_boundaries(self):
        outsider = paths.DATA_DIR / "outsider.wav"
        outsider.write_bytes(bytes(65536))
        with patch.object(storage, "_set_compression") as change:
            self.assertEqual(storage.apply_mode(outsider, "space"), "skipped")
            self.assertEqual(storage.apply_mode(paths.MEDIA_DIR, "space"), "skipped")
            change.assert_not_called()
        # Already encoded data should cost only the bounded sample; a small
        # compressible item also stays plain. Undo directory inheritance first.
        plain = paths.MEDIA_DIR / "plain.wav"
        for contents in (b"x" * 2048, random.Random(2).randbytes(65536)):
            plain.write_bytes(contents)
            storage.apply_mode(plain, "speed")
            self.assertEqual(storage.apply_mode(plain, "space"), "skipped")
        plain.write_bytes(bytes(65536))
        with patch.object(storage, "support_status", return_value=False), patch.object(storage, "_promising") as probe:
            self.assertEqual(storage.apply_mode(plain, "space"), "unsupported")
            probe.assert_not_called()
        with patch.object(storage, "_set_compression", side_effect=PermissionError):
            self.assertEqual(storage.apply_mode(plain, "space"), "failed")
        self.assertEqual(plain.read_bytes(), bytes(65536))


if __name__ == "__main__":
    unittest.main()
