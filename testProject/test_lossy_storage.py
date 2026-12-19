"""Same-format, validated encodes on synthetic inputs in an isolated library."""
import test_support
import os
import random
import subprocess
import sys
import unittest
from unittest.mock import patch

from PIL import Image, PngImagePlugin

from src import lossy_attributes, lossy_storage as codec, paths, smart_storage


class SmartEncoding(unittest.TestCase):
    def test_palette_png_keeps_transparency_and_hidden_colors(self):
        source, target = paths.MEDIA_DIR / "palette.png", paths.MEDIA_DIR / "palette.tmp"
        pic = Image.new("P", (384, 256))
        pic.putpalette([10, 20, 30, 255, 80, 0, 12, 34, 56, 80, 90, 100])
        pic.putdata([0, 1, 2, 3] * (pic.width * pic.height // 4))
        for bits in (2, 8):
            pic.save(source, bits=bits, transparency=bytes([0, 127, 255, 0]), compress_level=0)
            with Image.open(source) as original:
                pixels = original.convert("RGBA").tobytes()
                self.assertIsNone(codec._png_options(source, original))  # legacy lossy path
            for mode in ("smart", "compact"):
                self.assertEqual(smart_storage.encode(source, target, "image", mode, "high", lambda: False), ".webp")
                with Image.open(target) as decoded:
                    self.assertEqual(decoded.convert("RGBA").tobytes(), pixels)
        info = PngImagePlugin.PngInfo()
        info.add_text("note", "must survive")
        pic.save(source, pnginfo=info, compress_level=0)
        self.assertEqual(smart_storage.encode_trial(source, target, "image", "smart", "high", lambda: False),
                         (None, "metadata"))

    def test_smart_checks_last_pixel_and_size_threshold(self):
        source, target = paths.MEDIA_DIR / "last.png", paths.MEDIA_DIR / "last.tmp"
        original = Image.new("RGB", (240, 300), "red")
        original.save(source, compress_level=0)
        different = original.convert("RGBA")
        different.putpixel((239, 299), (255, 0, 0, 0))
        different.save(target, "WEBP", lossless=True, exact=True)
        with patch.object(Image.Image, "save"):
            self.assertEqual(smart_storage.encode_trial(source, target, "image", "smart", "high", lambda: False),
                             (None, "verification"))
        noise = random.Random(11).randbytes(240 * 300 * 3)
        Image.frombytes("RGB", (240, 300), noise).save(source)
        self.assertEqual(smart_storage.encode_trial(source, target, "image", "smart", "high", lambda: False),
                         (None, "savings"))

    def test_keep_alpha_and_skip_unrepresentable_png_metadata(self):
        source, target = paths.MEDIA_DIR / "alpha.png", paths.MEDIA_DIR / "alpha.out"
        pic = Image.linear_gradient("L").resize((320, 240)).convert("RGBA")
        pic.putalpha(Image.linear_gradient("L").resize(pic.size))
        pic.save(source, compress_level=0)
        self.assertEqual(smart_storage.encode(source, target, "image", "smart", "balanced", lambda:False), ".webp")
        with Image.open(target) as decoded:
            self.assertEqual(pic.tobytes(), decoded.tobytes())
        info = PngImagePlugin.PngInfo()
        info.add_text("credit", "keep this")
        pic.save(source, pnginfo=info, compress_level=0)
        self.assertIsNone(smart_storage.encode(source, target, "image", "smart", "balanced", lambda:False))

    def test_animation_timing_and_single_play(self):
        source, target = paths.MEDIA_DIR / "timed.gif", paths.MEDIA_DIR / "timed.out"
        frames = [Image.new("RGB", (400, 350), color) for color in
                  ("red", "blue", "green", "yellow", "cyan", "purple", "white", "black")]
        for repeat in (0, 1):
            frames[0].save(source, save_all=True, append_images=frames[1:],
                           duration=[50,100]*4, loop=repeat)
            self.assertEqual(smart_storage.encode(source, target, "animation", "smart", "high", lambda:False),
                             None if repeat else ".webp")
        with Image.open(target) as decoded:
            for index, frame in enumerate(frames):
                decoded.seek(index)
                self.assertEqual(decoded.convert("RGB").tobytes(), frame.tobytes())
                self.assertEqual(decoded.info["duration"], [50,100][index%2])

    def test_avif_is_opt_in_and_obeys_quality(self):
        Image.init()
        if "AVIF" not in Image.SAVE:
            self.skipTest("Pillow lacks AVIF")
        source, target = paths.MEDIA_DIR / "photo.jpg", paths.MEDIA_DIR / "photo.tmp"
        Image.effect_noise((400, 300), 50).convert("RGB").save(source, quality=100)
        self.assertIsNone(smart_storage.encode(source, target, "image", "smart", "high", lambda:False))
        sizes = []
        for quality in ("high", "balanced", "small"):
            self.assertEqual(smart_storage.encode(source, target, "image", "compact", quality, lambda:False), ".avif")
            with Image.open(target) as decoded:
                self.assertEqual(decoded.size, (400, 300))
                self.assertEqual(decoded.format, "AVIF")
            sizes.append(target.stat().st_size)
        self.assertGreater(sizes[0], sizes[1])
        self.assertGreater(sizes[1], sizes[2])


class ReplacementAttributes(unittest.TestCase):
    def setUp(self):
        self.source = paths.MEDIA_DIR / "attributes-original"
        self.candidate = paths.MEDIA_DIR / "attributes-candidate"
        self.source.write_bytes(b"fixture")
        self.candidate.write_bytes(b"new")
        for file in (self.source, self.candidate):
            self.addCleanup(file.unlink, missing_ok=True)

    @unittest.skipUnless(os.name == "nt" or sys.platform == "linux", "supported filesystem attribute API")
    def test_regular_files_keep_candidate_modification_time(self):
        os.utime(self.source, (946684800, 946684800))
        stamp = self.candidate.stat().st_mtime_ns
        self.assertTrue(lossy_attributes.prepare_replacement(self.source, self.candidate))
        self.assertEqual(self.candidate.stat().st_mtime_ns, stamp)
        self.assertFalse(lossy_attributes.prepare_replacement(self.source, self.source))

    @unittest.skipUnless(os.name == "nt", "Windows named stream")
    def test_named_stream_skips_file_and_keeps_original_zone(self):
        stream = str(self.source) + ":Zone.Identifier"
        with open(stream, "wb") as f:
            f.write(b"[ZoneTransfer]\r\nZoneId=3")
        self.assertFalse(lossy_attributes.prepare_replacement(self.source, self.candidate))
        with open(stream, "rb") as f:
            self.assertIn(b"ZoneId=3", f.read())

    @unittest.skipUnless(os.name == "nt", "Windows DACL")
    def test_custom_file_dacl_is_copied_before_replacement(self):
        subprocess.run(["icacls", str(self.source), "/inheritance:d"],
                       stdout=subprocess.DEVNULL, check=True)
        subprocess.run(["icacls", str(self.source), "/grant:r", "*S-1-5-32-545:(R)"],
                       stdout=subprocess.DEVNULL, check=True)
        original = lossy_attributes._security_descriptor(str(self.source)).raw
        if original == lossy_attributes._security_descriptor(str(self.candidate)).raw:
            self.skipTest("fixture filesystem virtualizes custom DACLs")
        self.assertTrue(lossy_attributes.prepare_replacement(self.source, self.candidate))
        self.assertEqual(lossy_attributes._security_descriptor(str(self.candidate)).raw, original)

    @unittest.skipUnless(os.name == "nt", "Windows inherited DACL")
    def test_inherited_dacl_survives_different_staging_parent(self):
        folder = paths.MEDIA_DIR / "inherited"
        folder.mkdir()
        self.addCleanup(folder.rmdir)
        subprocess.run(["icacls", str(folder), "/grant:r", "*S-1-5-32-545:(OI)(CI)(R)"],
                       stdout=subprocess.DEVNULL, check=True)
        source = folder / "original"
        source.write_bytes(b"test")
        self.addCleanup(source.unlink)
        original = lossy_attributes._security_descriptor(str(source)).raw
        if original == lossy_attributes._security_descriptor(str(self.candidate)).raw:
            self.skipTest("fixture filesystem virtualizes inherited DACLs")
        self.assertTrue(lossy_attributes.prepare_replacement(source, self.candidate))
        self.assertEqual(lossy_attributes._security_descriptor(str(self.candidate)).raw, original)
        self.assertEqual(lossy_attributes._security_descriptor(str(source)).raw, original)


class ImageCandidates(unittest.TestCase):
    def setUp(self):
        self.target = paths.MEDIA_DIR / "candidate.part"
        self.addCleanup(self.target.unlink, missing_ok=True)
        self.image = Image.frombytes("RGB", (480, 360), random.Random(17).randbytes(480 * 360 * 3))
        self.addCleanup(self.image.close)

    def test_jpeg_preserves_orientation_and_metadata_and_source(self):
        source = paths.MEDIA_DIR / "metadata.jpg"
        exif = Image.Exif()
        exif[274] = 6
        self.image.save(source, quality=98, exif=exif, icc_profile=b"synthetic-profile", dpi=(120, 120))
        original = source.read_bytes()
        self.assertTrue(codec.encode_candidate(source, self.target))
        self.assertLessEqual(self.target.stat().st_size, len(original) * .9)
        self.assertEqual(source.read_bytes(), original)
        with Image.open(self.target) as result:
            self.assertEqual(result.size, self.image.size)
            self.assertEqual(result.getexif()[274], 6)
            self.assertEqual(result.info["icc_profile"], b"synthetic-profile")
            self.assertEqual(result.info["dpi"], (120, 120))

    def test_png_and_webp_keep_alpha_and_text(self):
        rgba = self.image.convert("RGBA")
        self.addCleanup(rgba.close)
        rng = random.Random(19)
        with Image.frombytes("L", rgba.size, rng.randbytes(rgba.width * rgba.height)) as alpha:
            rgba.putalpha(alpha)
        for fmt in ("PNG", "WEBP"):
            with self.subTest(fmt=fmt):
                source = paths.MEDIA_DIR / ("transparent." + fmt.lower())
                if fmt == "PNG":
                    text = PngImagePlugin.PngInfo()
                    text.add_itxt("Title", "合成图片", lang="zh")
                    rgba.save(source, pnginfo=text, compress_level=0)
                else:
                    rgba.save(source, lossless=True, xmp=b"metadata")
                self.assertTrue(codec.encode_candidate(source, self.target))
                with Image.open(self.target) as check:
                    self.assertEqual(check.getchannel("A").tobytes(), rgba.getchannel("A").tobytes())
                    if fmt == "PNG":
                        self.assertEqual(str(check.text["Title"]), "合成图片")
                    else:
                        self.assertEqual(check.info["xmp"], b"metadata")

    def test_reject_animation_disguised_files_and_no_savings(self):
        anim = paths.MEDIA_DIR / "animation.png"
        self.image.save(anim, save_all=True, append_images=[self.image.rotate(180)])
        self.assertFalse(codec.encode_candidate(anim, self.target))
        jpeg = paths.MEDIA_DIR / "photo.jpg"
        self.image.save(jpeg, quality=10)
        original = jpeg.read_bytes()
        self.assertFalse(codec.encode_candidate(jpeg, self.target))
        self.assertEqual(jpeg.read_bytes(), original)
        self.assertFalse(codec.encode_candidate(jpeg, self.target, lambda: True))
        with self.assertRaises(ValueError):
            codec.encode_candidate(jpeg, jpeg)
        self.image.save(jpeg, "PNG")
        self.assertFalse(codec.encode_candidate(jpeg, self.target))
        self.image.save(jpeg, quality=98)
        with jpeg.open("ab") as f:
            f.write(b"embedded clip")
        self.assertFalse(codec.encode_candidate(jpeg, self.target))

    def test_io_failure_leaves_original_intact(self):
        source = paths.MEDIA_DIR / "intact.jpg"
        self.image.save(source, quality=99)
        original = source.read_bytes()
        with patch.object(Image.Image, "save", side_effect=OSError("write error")):
            with self.assertRaises(OSError):
                codec.encode_candidate(source, self.target)
        self.assertEqual(source.read_bytes(), original)


@unittest.skipUnless(paths.find_tool("ffmpeg") and paths.find_tool("ffprobe"), "requires existing ffmpeg and ffprobe")
class VideoCandidates(unittest.TestCase):
    def test_h264_keeps_audio_and_timeline_and_skips_multiple_tracks(self):
        source = paths.MEDIA_DIR / "video.mp4"
        target = paths.MEDIA_DIR / "video-output.part"
        tool = paths.find_tool("ffmpeg")
        command = [tool, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=24",
                   "-f", "lavfi", "-i", "sine=frequency=440", "-t", "1", "-c:v", "libx264",
                   "-threads", "1", "-crf", "8", "-c:a", "aac", "-metadata", "title=Fixture",
                   "-metadata:s:a:0", "language=eng", str(source)]
        subprocess.run(command, check=True, timeout=30)
        original = source.read_bytes()
        self.assertTrue(codec.encode_candidate(source, target))
        self.assertEqual(source.read_bytes(), original)
        for file in (source, target):
            probe = codec._probe(paths.find_tool("ffprobe"), file, lambda: False)
            self.assertEqual(probe["format"]["tags"]["title"], "Fixture")
            self.assertEqual([s["codec_name"] for s in probe["streams"]], ["h264", "aac"])
        def audio(file):
            return subprocess.check_output([tool, "-v", "error", "-i", str(file),
                                            "-map", "0:a", "-c", "copy", "-f", "adts", "-"], timeout=30)
        self.assertEqual(audio(source), audio(target))
        if b"libaom-av1" in subprocess.check_output([tool, "-hide_banner", "-encoders"]):
            self.assertEqual(smart_storage.encode(source, target, "video", "compact", "balanced", lambda:False), ".mp4")
            streams = codec._probe(paths.find_tool("ffprobe"), target, lambda: False)["streams"]
            self.assertEqual([s["codec_name"] for s in streams], ["av1", "aac"])
            self.assertEqual(audio(source), audio(target))
        multi = paths.MEDIA_DIR / "two-audio.mp4"
        subprocess.run([tool, "-v", "error", "-y", "-i", str(source), "-map", "0", "-map", "0:a",
                        "-c", "copy", str(multi)], check=True, timeout=30)
        self.assertFalse(codec.encode_candidate(multi, target))


if __name__ == "__main__":
    unittest.main()
