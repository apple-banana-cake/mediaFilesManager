"""Exercise the native window with an isolated demo library and Qt's Chromium."""
import os
import io
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--disable-gpu --no-sandbox")
import test_support
import json
import http.client
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from PySide6.QtCore import QEventLoop, QPoint, Qt, QTimer, QUrl
from PySide6.QtGui import QFontDatabase, QFont
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox
from src import paths
from src.db import Database
from src.desktop import DesktopWindow, LibraryPage
from src.web.demo import prepare_demo
from src.web.server import LibraryService, LocalServer
import test_web

requires_extension_browser = unittest.skipUnless(
    os.environ.get("MFM_TEST_EXTENSION_BROWSER") and test_support.node_executable(),
    "Set MFM_TEST_EXTENSION_BROWSER to a Chromium browser supporting unpacked extensions")

class DesktopTests(unittest.TestCase):
    request = test_web.WebTests.request

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        sandbox = prepare_demo()
        self.addCleanup(sandbox.cleanup)
        self.db = Database()
        self.addCleanup(self.db.close)
        self.service = LibraryService(self.db, runtime_mode="desktop")
        self.service.demo = True
        self.server = LocalServer(("127.0.0.1", 0), self.service)
        self.addCleanup(self.service.close, wait_for_requests=self.server.server_close)
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .02})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}/"
        self.chosen = []
        self.chooser_modes = []
        self.confirmations = []
        fixture = self
        class FixturePage(LibraryPage):
            def chooseFiles(self, mode, old_files, accepted_types):
                fixture.chooser_modes.append(mode)
                return fixture.chosen
            def javaScriptConfirm(self, origin, message):
                fixture.confirmations.append(message)
                return False
        page_class = patch("src.desktop.LibraryPage", FixturePage)
        page_class.start()
        self.addCleanup(page_class.stop)
        self.window = DesktopWindow(self.url, self.service.library_id, demo=True, service=self.service)
        self.addCleanup(self.window.dispose)
        destination = os.environ.get("MFM_DESKTOP_GUIDE_DIR")
        if destination:
            font_file = Path(os.environ.get("SystemRoot", "C:/Windows")) / "Fonts/msyh.ttc"
            if font_file.exists():
                font_id = QFontDatabase.addApplicationFont(str(font_file))
                families = QFontDatabase.applicationFontFamilies(font_id)
                if families:
                    self.window.menuBar().setFont(QFont(families[0], 11))
        self.window.show()
        self.wait(lambda: self.js("document.querySelectorAll('.media-card').length") > 0)

    def wait(self, condition):
        end = time.monotonic() + 15
        while time.monotonic() < end:
            if condition():
                return
            loop = QEventLoop()
            QTimer.singleShot(30, loop.quit)
            loop.exec()
        self.fail(f"Desktop UI timed out: {self.js('[location.hash, document.body.innerText.slice(-500)]')}")

    def js(self, expression):
        result = []
        loop = QEventLoop()
        def received(value):
            result.append(value)
            loop.quit()
        self.window.view.page().runJavaScript(f"JSON.stringify({expression})", 0, received)
        QTimer.singleShot(5000, loop.quit)
        loop.exec()
        self.assertTrue(result, "JavaScript response timed out")
        return json.loads(result[0]) if result[0] else None

    def click(self, selector):
        coords = self.js(f"""(()=>{{const el=document.querySelector({json.dumps(selector)});
            el.scrollIntoView({{block:'center',inline:'nearest',behavior:'instant'}}); const r=el.getBoundingClientRect();
            return [r.x+r.width/2,r.y+r.height/2,el.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2))];}})()""")
        self.assertTrue(coords.pop(), selector + " is covered")
        QTest.mouseClick(self.window.view.focusProxy(), Qt.LeftButton, pos=QPoint(*map(round, coords)))

    def test_source_search_opens_only_selected_url_in_browser(self):
        from urllib.parse import parse_qs, urlsplit
        with patch("src.desktop.runtime.open_browser") as browser:
            self.click('#navigation [data-route=tools]')
            self.wait(lambda: self.js("!!document.querySelector('.tool-card[data-route=source]')"))
            self.click('[data-route=source]')
            self.wait(lambda: self.js("!!document.querySelector('#source-query')"))
            self.js("document.querySelector('#source-query').value='风 & 光#1'")
            browser.assert_not_called()
            self.click('[data-engine="0"]')
            self.wait(lambda: browser.called)
            destination = urlsplit(browser.call_args.args[0])
            self.assertEqual((destination.hostname,destination.path), ("www.bing.com","/search"))
            self.assertEqual(parse_qs(destination.query), {"q":["风 & 光#1"]})
            self.click('[data-method=sound]')
            self.click('.source-services a')
            self.wait(lambda: browser.call_count == 2)
            self.assertEqual(browser.call_args.args[0], "https://aha-music.com/identify-songs-music-recognition-online")
            self.assertEqual(self.js("location.hash"), "#source")

    def test_source_search_native_file_and_frame_download(self):
        from PIL import Image
        source = next((paths.MEDIA_DIR / "image").glob("*.jpg"))
        self.chosen = [str(source)]
        self.click('#navigation [data-route=tools]')
        self.wait(lambda: self.js("!!document.querySelector('.tool-card[data-route=source]')"))
        self.click('[data-route=source]')
        self.wait(lambda: self.js("!!document.querySelector('[data-source-file]')"))
        self.click('[data-source-file]')
        self.wait(lambda: self.js("document.querySelector('.source-player img')?.naturalWidth>0"))
        self.assertEqual(self.js("document.querySelector('#source-query').value"), source.stem)
        target = paths.DATA_DIR / "saved-frame.png"
        with patch("src.desktop.QFileDialog.getSaveFileName", return_value=(str(target), "")):
            self.click('[data-save-frame]')
            self.wait(lambda: target.is_file() and not self.window.downloads)
        with Image.open(target) as frame:
            self.assertEqual(frame.format, 'PNG')
            self.assertLessEqual(max(frame.size), 1600)
            frame.verify()

    def test_library_help_and_close(self):
        self.wait(lambda: self.js("[...document.querySelectorAll('.media-card img')].some(i=>i.complete && i.naturalWidth>0)"))
        if os.environ.get("MFM_DESKTOP_GUIDE_DIR"):
            self.wait(lambda: self.js("[...document.querySelectorAll('.media-card img')].every(i=>i.complete && i.naturalWidth>0)"))
            QTest.qWait(350)
            self.capture_step(1)
        self.click("#help")
        self.wait(lambda: any(view.url().path() == "/guide.html" for view in self.window.references))
        self.window.busy = lambda: True
        with patch("src.desktop.QMessageBox.question", return_value=QMessageBox.No) as question:
            self.window.close()
            self.wait(lambda: question.called)
            self.assertTrue(self.window.isVisible())
        self.window.busy = lambda: False
        self.window.close()
        self.wait(lambda: not self.window.isVisible())

    def test_window_and_media_fullscreen_restore_previous_state(self):
        self.window.showMaximized()
        self.window.toggle_fullscreen()
        self.assertTrue(self.window.isFullScreen())
        self.js("""(()=>{const b=document.createElement('button');b.id='enter-media';
            b.textContent='Fullscreen';b.style='position:fixed;top:12px;left:15px;z-index:10000';
            b.onclick=()=>document.documentElement.requestFullscreen();document.body.append(b)})()""")
        self.click("#enter-media")
        self.wait(lambda: self.js("!!document.fullscreenElement"))
        self.window.toggle_fullscreen()
        self.wait(lambda: not self.js("!!document.fullscreenElement"))
        self.assertTrue(self.window.isFullScreen())
        self.window.toggle_fullscreen()
        self.assertTrue(self.window.isMaximized())
        self.assertFalse(self.window.isFullScreen())
        self.window.showNormal()
        size = self.window.size()
        self.window.toggle_fullscreen()
        self.window.toggle_fullscreen()
        self.assertEqual(self.window.size(), size)

    def test_scrollbar_colors_and_scroll_input(self):
        self.js("""(()=>{const box=document.createElement('div');box.id='scroll-test';
            box.style='overflow:auto;width:100px;height:80px';const child=document.createElement('div');
            child.style.height='200px';child.style.width='300px';box.append(child);document.body.prepend(box)})()""")
        thumb = "getComputedStyle(document.querySelector('#scroll-test'),'::-webkit-scrollbar-thumb').backgroundColor"
        transparent = "rgba(0, 0, 0, 0)"
        for dark, color in [(False, "rgb(128, 150, 139)"), (True, "rgb(139, 169, 155)")]:
            self.js(f"document.body.classList.toggle('dark',{json.dumps(dark)})")
            for selector in ["html", "#scroll-test"]:
                target = f"document.querySelector('{selector}')"
                self.assertEqual(self.js(f"getComputedStyle({target},'::-webkit-scrollbar-thumb').backgroundColor"), transparent)
                self.assertEqual(self.js(f"getComputedStyle({target},'::-webkit-scrollbar-track').backgroundColor"), transparent)
                self.assertEqual(self.js(f"getComputedStyle({target},'::-webkit-scrollbar').width"), "4px")
                self.assertEqual(self.js(f"getComputedStyle({target},'::-webkit-scrollbar-button').display"), "none")
            self.js(f"document.querySelector('#scroll-test').scrollTo({60 if dark else 0},50)")
            self.wait(lambda: self.js(thumb) == color)
            self.assertEqual(self.js("getComputedStyle(document.documentElement,'::-webkit-scrollbar-thumb').backgroundColor"),transparent)
            self.wait(lambda: self.js(thumb) == transparent)
        self.assertEqual(self.js("[document.querySelector('#scroll-test').scrollLeft,document.querySelector('#scroll-test').scrollTop]"), [60,50])

    def test_native_scrollbar_appears_only_during_scroll(self):
        from src.desktop import ScrollbarActivity, style_desktop_scrollbars
        from PySide6.QtWidgets import QScrollBar
        original = self.app.styleSheet()
        style_desktop_scrollbars(self.app)
        watcher = self.app.findChild(ScrollbarActivity)
        self.addCleanup(self.app.setStyleSheet,original)
        self.addCleanup(watcher.deleteLater)
        self.addCleanup(self.app.removeEventFilter,watcher)
        bar = QScrollBar(Qt.Vertical)
        self.addCleanup(bar.close)
        bar.resize(bar.sizeHint().width(), 120)
        bar.show()
        QTest.qWait(30)
        self.assertEqual(bar.width(),4)
        self.assertFalse(bar.property("mfmMoving"))
        idle = bar.grab().toImage()
        bar.setValue(40)
        self.assertTrue(bar.property("mfmMoving"))
        self.assertNotEqual(bar.grab().toImage(), idle)
        QTest.qWait(500)
        self.assertFalse(bar.property("mfmMoving"))
        self.assertEqual(bar.grab().toImage(), idle)

    def capture_step(self, step):
        destination = os.environ.get("MFM_DESKTOP_GUIDE_DIR")
        if destination:
            self.js("requestAnimationFrame(()=>requestAnimationFrame(()=>{window.desktopFramePainted=true}))")
            self.wait(lambda: self.js("window.desktopFramePainted===true"))
            loop = QEventLoop()
            QTimer.singleShot(900, loop.quit)
            loop.exec()
            path = Path(destination) / f"desktopWindow-{step}.webp"
            self.assertTrue(self.window.grab().save(str(path), "WEBP", 90))

    def test_native_import_chooser_and_download(self):
        source = next((paths.MEDIA_DIR / "image").glob("*.jpg"))
        self.click("#import")
        self.wait(lambda: self.js("document.querySelector('#modal').open"))
        QTest.qWait(150)
        self.capture_step(2)
        self.chosen = [str(source)]
        self.click("[data-action=pick-files]")
        self.wait(lambda: self.chooser_modes)
        self.assertEqual(self.chooser_modes, [LibraryPage.FileSelectOpenMultiple])
        self.wait(lambda: self.js("location.hash.startsWith('#edit') && !!document.querySelector('#editor-save')"))
        media_id = self.db.get_media_by_rel_path(paths.to_rel(source))["id"]
        target = paths.DATA_DIR / "desktop-test-download.jpg"
        with patch("src.desktop.QFileDialog.getSaveFileName", return_value=(str(target), "")):
            self.window.view.page().download(QUrl(self.url + f"media/{media_id}?download=1"))
            self.wait(lambda: target.is_file() and not self.window.downloads)
        self.assertEqual(target.read_bytes(), source.read_bytes())
        with patch("src.desktop.QMessageBox.question", return_value=QMessageBox.Yes) as question:
            self.window.close()
            self.wait(lambda: self.confirmations)
            self.assertIn("下次可继续导入", question.call_args.args[2])
        self.assertTrue(self.window.isVisible())

    def test_folder_picker_opens_import(self):
        self.chosen = [str(paths.MEDIA_DIR / "image")]
        self.click("#import")
        self.wait(lambda: self.js("document.querySelector('#modal').open"))
        self.click("[data-action=pick-folder]")
        self.wait(lambda: self.chooser_modes)
        self.assertEqual(self.chooser_modes, [LibraryPage.FileSelectUploadFolder])
        self.wait(lambda: self.js("location.hash.startsWith('#edit') && !!document.querySelector('#editor-save')"))

    def make_mp4(self, *, audio="aac"):
        tool = paths.find_tool("ffmpeg")
        if not tool or not paths.find_tool("ffprobe"):
            self.skipTest("ffmpeg and ffprobe are required for the playback fixture")
        source = paths.MEDIA_DIR / "落日山谷.mp4"
        command = [tool, "-loglevel", "error"]
        if os.environ.get("MFM_DESKTOP_GUIDE_DIR"):
            command += ["-loop", "1", "-framerate", "24", "-i", str(paths.MEDIA_DIR / "image/demo-10.jpg")]
        else:
            command += ["-f", "lavfi", "-i", "testsrc2=size=480x270:rate=24"]
        if audio:
            command += ["-f", "lavfi", "-i", "sine=frequency=440", "-c:a", audio]
        if os.environ.get("MFM_DESKTOP_GUIDE_DIR"):
            command += ["-vf", "crop=800:450:0:20,zoompan=z='1+on*0.0003':d=1:s=480x270:fps=24,format=yuv420p"]
        subprocess.run([*command, "-t", "18", "-c:v", "libx264", "-preset", "ultrafast", str(source)],
                       check=True, timeout=15)
        return source

    def test_av1_storage_playback(self):
        from src import smart_storage
        source = self.make_mp4()
        if b"libaom-av1" not in subprocess.check_output([paths.find_tool("ffmpeg"), "-hide_banner", "-encoders"]):
            self.skipTest("FFmpeg lacks AV1 support")
        output = paths.MEDIA_DIR / "av1.mp4"
        self.assertEqual(smart_storage.encode(source, output, "video", "compact", "balanced", lambda: False), ".mp4")
        mid = self.db.insert_media(output.name, paths.to_rel(output), output.name, "video", output.stat().st_size,
                                   width=480, height=270, duration=18)
        self.js(f"location.hash='#library?item={mid}'")
        self.wait(lambda: self.js("document.querySelector('#detail video')?.readyState>=2"))
        self.js("(()=>{window.movie=document.querySelector('#detail video');movie.muted=true;movie.play()})()")
        self.wait(lambda: self.js("movie.currentTime>.25 && movie.webkitAudioDecodedByteCount>0"))
        self.assertTrue(self.js("movie.videoWidth===480 && movie.webkitVideoDecodedByteCount>0"))

    def test_mp4_plays_in_page_and_gallery(self):
        source = self.make_mp4()
        original = source.read_bytes()
        mid = self.db.insert_media(source.name, paths.to_rel(source), source.name, "video", source.stat().st_size,
                                   width=480, height=270, duration=18)
        self.js(f"location.hash='#library?item={mid}'")
        self.wait(lambda: self.js("document.querySelector('#detail video')?.readyState>=2"))
        self.js("window.movie=document.querySelector('#detail video')")
        self.assertTrue(self.js("movie.controls && !movie.hidden && movie.videoWidth===480"))
        self.assertAlmostEqual(self.js("movie.duration"), 18, delta=.12)
        self.assertFalse(self.js("!!document.querySelector('[data-desktop-player]')"))
        self.js("(()=>{movie.muted=true;movie.volume=.42;movie.play()})()")
        self.wait(lambda: self.js("movie.currentTime>.2"))
        self.assertTrue(self.js("movie.webkitAudioDecodedByteCount>0 && movie.webkitVideoDecodedByteCount>0"))
        self.js("movie.pause()")
        self.click("#detail .playback-loop")
        self.wait(lambda: self.js("movie.loop && movie.paused"))
        self.assertAlmostEqual(self.js("movie.volume"), .42, places=5)
        self.js("movie.addEventListener('click',()=>movie.requestFullscreen(),{once:true})")
        self.click("#detail video")
        self.wait(lambda: self.js("document.fullscreenElement===movie"))
        self.window.toggle_fullscreen()
        self.wait(lambda: not self.js("!!document.fullscreenElement"))
        self.js("movie.pause()")
        self.js("movie.currentTime=14.4")
        self.wait(lambda: self.js("!movie.seeking && movie.readyState>=2 && movie.currentTime>14"))
        self.capture_step(3)
        self.js("movie.play()")
        self.wait(lambda: self.js("movie.currentTime>16.3 && movie.readyState>=2"))
        self.js("movie.currentTime=17.75")
        self.wait(lambda: self.js("!movie.seeking && movie.currentTime<2 && !movie.paused"))
        self.js("movie.currentTime=1.25")
        self.wait(lambda: self.js("!movie.seeking && movie.currentTime>=1 && movie.currentTime<4"))
        self.assertTrue(self.js("movie===document.querySelector('#detail video') && movie.muted && movie.loop"))
        self.js("location.hash='#roam?spec='+encodeURIComponent(JSON.stringify({mode:'gallery',q:'落日山谷.mp4'}))")
        card = f'.rv-gallery [data-rstar="{mid}"]'
        self.wait(lambda: self.js(f'!!document.querySelector({json.dumps(card)})'))
        self.js(f"""(()=>{{
            const card=document.querySelector({json.dumps(card)}).previousElementSibling;
            card.scrollIntoView({{block:'center',behavior:'instant'}});
            card.dispatchEvent(new PointerEvent('pointerover',{{bubbles:true,pointerType:'mouse'}}));
        }})()""")
        self.wait(lambda: self.js("document.querySelector('.rv-gallery video.ready')?.currentTime>0"))
        self.assertTrue(self.js("document.querySelector('.rv-gallery video').muted && movie.paused"))
        self.js(f'document.querySelector({json.dumps(card)}).previousElementSibling.click()')
        self.wait(lambda: self.js("document.querySelector('#roam-reader[open] video[controls]')?.readyState>=2"))
        self.assertFalse(self.js("!!document.querySelector('.rv-gallery video')"))
        self.assertFalse(self.js("document.querySelector('#toast').innerText.includes('DEMUXER_ERROR')"))
        self.assertFalse(self.window.references)
        self.assertEqual(self.request(f"/media/{mid}?download=1")[1], original)

    def test_silent_mp4_inline_staged_preview_and_retry(self):
        raw = self.make_mp4(audio=None).read_bytes()
        uid = self.service.upload_start()["upload_id"]
        self.service.upload_file(uid, "视频/云朵 #1.mp4", io.BytesIO(raw), len(raw))
        self.js(f"location.hash='#edit?upload={uid}'")
        self.wait(lambda: self.js("document.querySelector('.editor-preview video')?.readyState>=2"))
        self.js("window.movie=document.querySelector('.editor-preview video')")
        self.assertTrue(self.js("movie.controls && document.querySelector('.import-video-retry').hidden"))
        self.js("document.querySelector('.import-video-retry').click()")
        self.wait(lambda: self.js("movie.readyState>=2 && !movie.error"))
        self.js("(()=>{movie.muted=true;movie.currentTime=8;movie.play()})()")
        self.wait(lambda: self.js("movie.currentTime>8.25 && !movie.paused"))
        self.assertEqual(len(self.service.uploads[uid]["files"]), 1)
        self.assertFalse(self.window.references)

    def test_mp4_with_decodable_sound_but_unsupported_picture(self):
        source = self.make_mp4(audio="libmp3lame")
        mid = self.db.insert_media(source.name, paths.to_rel(source), source.name, "video", source.stat().st_size)
        self.js(f"location.hash='#library?item={mid}'")
        self.wait(lambda: self.js("document.querySelector('#detail video')?.videoWidth===480"))
        self.js("(()=>{const v=document.querySelector('#detail video');v.muted=true;v.play()})()")
        self.wait(lambda: self.js("document.querySelector('#detail video').currentTime>.2"))
        self.assertTrue(self.js("document.querySelector('#detail video').webkitAudioDecodedByteCount>0"))

    def test_mp4_with_decodable_picture_but_unsupported_sound(self):
        tool = paths.find_tool("ffmpeg")
        if not tool or not paths.find_tool("ffprobe"):
            self.skipTest("ffmpeg and ffprobe are required for the playback fixture")
        source = paths.MEDIA_DIR / "vp9-aac.mp4"
        subprocess.run([tool, "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=240x144:rate=12",
                        "-f", "lavfi", "-i", "sine=frequency=440", "-t", "4", "-c:v", "libvpx-vp9",
                        "-c:a", "aac", str(source)], check=True, timeout=15)
        mid = self.db.insert_media(source.name, paths.to_rel(source), source.name, "video", source.stat().st_size)
        self.js(f"location.hash='#library?item={mid}'")
        self.wait(lambda: self.js("document.querySelector('#detail video')?.readyState>=2"))
        self.js("(()=>{window.movie=document.querySelector('#detail video');movie.muted=true;movie.play()})()")
        self.wait(lambda: self.js("movie.currentTime>.2 && movie.webkitAudioDecodedByteCount>0"))
        self.assertTrue(self.js("movie.webkitVideoDecodedByteCount>0 && movie.videoWidth===240"))

    def test_native_webm_does_not_convert(self):
        tool = paths.find_tool("ffmpeg")
        if not tool:
            self.skipTest("ffmpeg is required for the playback fixture")
        source = paths.MEDIA_DIR / "native.webm"
        subprocess.run([tool, "-loglevel", "error", "-f", "lavfi", "-i",
                        "testsrc2=size=240x144:rate=12", "-t", "2", "-c:v", "libvpx", str(source)],
                       check=True, timeout=15)
        mid = self.db.insert_media(source.name, paths.to_rel(source), source.name, "video", source.stat().st_size)
        with patch.object(self.service.inline_playback, "segment") as convert:
            self.js(f"location.hash='#library?item={mid}'")
            self.wait(lambda: self.js("document.querySelector('#detail video')?.readyState>=2"))
            self.assertTrue(self.js(f"document.querySelector('#detail video').currentSrc.endsWith('/media/{mid}')"))
            convert.assert_not_called()

    def test_audio_only_inline_playback(self):
        tool = paths.find_tool("ffmpeg")
        if not tool or not paths.find_tool("ffprobe"):
            self.skipTest("ffmpeg and ffprobe are required for the playback fixture")
        source = paths.MEDIA_DIR / "声音.m4a"
        subprocess.run([tool, "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440",
                        "-t", "2", "-c:a", "aac", str(source)], check=True, timeout=15)
        mid = self.db.insert_media(source.name, paths.to_rel(source), source.name, "audio", source.stat().st_size)
        self.js(f"location.hash='#library?item={mid}'")
        self.wait(lambda: self.js("document.querySelector('#detail audio[controls]')?.readyState>=2"))
        # Chromium requires a user gesture even for muted audio-only elements.
        self.js("""document.querySelector('#detail .playback-loop').addEventListener('click',()=>{
            const a=document.querySelector('#detail audio');a.muted=true;a.play();
        },{once:true})""")
        self.click("#detail .playback-loop")
        self.wait(lambda: self.js("document.querySelector('#detail audio').currentTime>.15"))

    def test_inline_playback_limited_to_authenticated_media_and_draft_members(self):
        uid = self.service.upload_start()["upload_id"]
        route = "/api/playback"
        body = dict(source=f"/staged/{uid}/video.mp4", start=0)
        (self.service.uploads[uid]["root"] / "video.mp4").write_bytes(b"unregistered")
        self.assertEqual(self.request(route, body, {"X-Library-Token": "bad"})[0], 403)
        self.assertEqual(self.request(route, body, {"Origin": "https://example.org"})[0], 403)
        self.assertEqual(self.request(route, body)[0], 404)
        for source in ("file:///local.mp4", "https://example.org/path.mp4", "/media/../file",
                       f"/staged/{uid}/%2e%2e/members.json"):
            self.assertEqual(self.request(route, dict(body, source=source))[0], 400)
        self.service.upload_file(uid, "broken.mp4", io.BytesIO(b"test"), 4)
        body["source"] = f"/staged/{uid}/broken.mp4"
        self.assertEqual(self.request(route, dict(body, start=-1))[0], 400)
        with patch("src.web.playback.paths.find_tool", return_value=None):
            status, problem, _ = self.request(route, body)
            self.assertEqual(status, 400)
            self.assertIn("FFmpeg", problem["error"])

    def test_pairing_and_authenticated_activation(self):
        page = self.request("/connect-chrome")
        self.assertEqual(page[0], 200)
        self.assertIn(b'meta name="mfm-connection"', page[1])
        self.assertNotIn(b'src="/app.js"', page[1])
        self.assertEqual(page[2]["Cache-Control"], "no-store")
        external = self.request("/", headers={"User-Agent":"Chrome"})[1]
        self.assertIn(b"connect-chrome.js", external)
        self.assertNotIn(b'src="/app.js"', external)
        with patch("src.desktop.runtime.open_web_version") as launch_web:
            self.window.open_web_version()
        launch_web.assert_called_once_with(True)
        headers = {"Origin": "chrome-extension://" + "a"*32, "X-Bridge-Key": self.service.bridge_key}
        self.assertEqual(self.request("/bridge/show-desktop", {}, headers={"Origin": headers["Origin"]})[0], 403)
        self.window.showMinimized()
        self.assertEqual(self.request("/bridge/show-desktop", {}, headers=headers)[:2], (200, {"shown": True}))
        self.wait(lambda: not self.window.isMinimized())
        with patch("src.desktop.runtime.open_chrome_pairing", return_value=True) as launch:
            self.window.connect_chrome()
            self.assertTrue(self.window.pair_help.isVisible())
            self.assertIn(str(self.server.server_port), self.window.pair_help.informativeText())
            launch.assert_not_called()
            next(b for b in self.window.pair_help.buttons() if b.text()=="使用浏览器连接页").click()
        launch.assert_called_once_with(self.url + "connect-chrome")
        with patch("src.desktop.runtime.open_chrome_pairing", return_value=True) as open_status:
            self.window.retry_chrome()
            from src.web.bridge import CAPTURE_EXTENSION_ORIGIN
            open_status.assert_called_once_with(CAPTURE_EXTENSION_ORIGIN + "/options.html")
            import queue
            with patch.object(self.service, "bridge_queue", queue.Queue()) as outgoing:
                self.window.retry_chrome()
                self.assertEqual(outgoing.get_nowait(), {"type": "discover"})
            self.assertEqual(open_status.call_count, 1)

    def test_extension_pairs_directly_and_submits_to_desktop(self):
        import io
        from PIL import Image
        from PySide6.QtWidgets import QPushButton
        from test_capture import CaptureTests

        route = "/bridge/desktop-pair"
        extension = {"Origin": "chrome-extension://" + "a"*32, "X-Library-Token": ""}
        challenge = "0123456789abcdef"*2
        begin = {"challenge": challenge, "begin": True}
        poll = {"challenge": challenge, "begin": False}
        for invalid in ({"Origin": "https://example.org"}, {**extension, "Host": "example.org"}):
            self.assertEqual(self.request(route, begin, invalid)[0], 403)
        self.assertEqual(self.request(route, poll, extension)[0], 400)
        self.assertEqual(self.request(route, {"challenge": "wrong"}, extension)[0], 400)
        self.assertEqual(self.request(route, {**begin, "extra": "x"*256}, extension)[0], 400)
        self.window.connect_chrome()
        self.assertEqual(self.request(route, begin, extension)[:2], (200, {"pending": True}))
        self.wait(lambda: self.window.pair_bar and self.window.pair_bar.isVisible())
        self.assertFalse(self.window.pair_help.isVisible())
        self.assertIn(challenge[-6:].upper(), self.window.pair_label.text())
        buttons = {button.text(): button for button in self.window.pair_bar.findChildren(QPushButton)}
        buttons["拒绝"].click()
        self.assertEqual(self.request(route, poll, extension)[0], 403)

        self.request(route, begin, extension)
        with self.service.lock:
            self.service.pending_pair["expires"] = time.monotonic() - 1
        self.assertEqual(self.request(route, poll, extension)[0], 400)
        self.request(route, begin, extension)
        self.wait(lambda: self.window.pair_bar.isVisible())
        self.capture_step(4)
        buttons["允许连接"].click()
        self.assertEqual(self.request(route, poll, {**extension, "Origin": "chrome-extension://" + "b"*32})[0], 400)
        self.assertEqual(self.request(route, {**poll, "challenge": "c"*32}, extension)[0], 400)
        status, info, _ = self.request(route, poll, extension)
        self.assertEqual((status, info["mode"]), (200, "desktop"))
        self.assertEqual(self.request(route, poll, extension)[0], 400)
        headers = {**extension, "X-Bridge-Key": info["key"]}
        status, prepared, _ = self.request("/bridge/prepare", CaptureTests.payload(self, count=1), headers)
        self.assertEqual(status, 200, prepared)
        uid = prepared["upload_id"]
        png = io.BytesIO()
        Image.new("RGB", (24, 32), "seagreen").save(png, "PNG")
        self.assertEqual(self.request(f"/bridge/image?id={uid}&index=0", png.getvalue(), headers)[0], 200)
        self.assertEqual(self.request("/bridge/finish", {"upload_id": uid}, headers)[0], 200)
        self.wait(lambda: self.js("location.hash").endswith(uid))
        self.assertEqual(self.request("/api/capture/status?closing=service")[1]["pending_count"], 1)

    @requires_extension_browser
    def test_chromium_extension_direct_capture(self):
        self.exercise_chromium_capture(with_web=True)

    @requires_extension_browser
    def test_chromium_extension_desktop_only(self):
        self.exercise_chromium_capture(with_web=False)

    def exercise_chromium_capture(self, with_web):
        from PIL import Image
        web_port = 0
        if with_web:
            web = LibraryService(self.db, runtime_mode="web")
            server = LocalServer(("127.0.0.1", 0), web)
            self.addCleanup(web.close, wait_for_requests=server.server_close)
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .02})
            thread.start()
            self.addCleanup(thread.join)
            self.addCleanup(server.shutdown)
            web_port = server.server_port
        self.server.advertise_port((0, 0))
        with tempfile.TemporaryDirectory(prefix="mfm-extension-profile-") as profile:
            Image.new("RGB", (24, 32), "seagreen").save(Path(profile) / "fixture.png")
            child = subprocess.Popen([test_support.node_executable(), str(Path(__file__).with_name("desktop_extension_browser.mjs")),
                                      os.environ["MFM_TEST_EXTENSION_BROWSER"], profile, self.url,
                                      str(web_port), str(self.server.discovery_listener.server_port)],
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8")
            try:
                deadline = time.monotonic() + 55
                while child.poll() is None and time.monotonic() < deadline:
                    loop = QEventLoop()
                    QTimer.singleShot(50, loop.quit)
                    loop.exec()
            finally:
                if child.poll() is None:
                    child.kill()
                output = child.communicate(timeout=5)[0]
            self.assertEqual(child.returncode, 0, output)
            self.assertIsNone(self.window.pair_bar)
            if with_web:
                self.assertFalse(web.uploads)
            self.wait(lambda: self.js("location.hash.startsWith('#edit?upload=') && !!document.querySelector('#editor-save')"))

    def test_explicit_desktop_capture_waits_for_open_detail(self):
        from test_capture import CaptureTests
        self.js("document.querySelector('[data-open=\"18\"]').click()")
        self.wait(lambda: self.js("!!document.querySelector('#detail[open] [data-action=detail-close]')"))
        for auto_open in (True, False):
            uid = CaptureTests.upload(self, CaptureTests.payload(self, count=1))
            self.assertEqual(self.service.capture_finish(uid)["open_editor"], auto_open)
        headers = {"Origin": "chrome-extension://" + "a"*32, "X-Bridge-Key": self.service.bridge_key}
        self.assertEqual(self.request("/bridge/show-desktop", {"upload_id": uid}, headers)[1], {"shown": True})
        self.wait(lambda: self.service.requested_desktop_draft is None)
        self.assertTrue(self.js("document.querySelector('#detail').open"))
        self.js("document.querySelector('[data-action=detail-close]').click()")
        self.wait(lambda: self.js("location.hash").endswith(uid) and self.js("!!document.querySelector('#editor-save')"))
        self.assertTrue(self.service.uploads[uid]["editor_page"].startswith("desktop-"))

    def test_desktop_capture_warns_before_first_edit(self):
        from test_capture import CaptureTests
        uid = CaptureTests.upload(self, CaptureTests.payload(self, count=1))
        self.service.capture_finish(uid)
        browser = {"X-Library-Page": "web-page"}
        status, reply, _ = self.request("/api/capture/status", headers=browser)
        self.assertEqual(status, 200, reply)
        self.assertEqual(reply["drafts"], [])
        self.assertFalse(self.request("/api/capture/ack", {"upload_id": uid}, browser)[1]["claimed"])
        with patch("src.desktop.QMessageBox.question", return_value=QMessageBox.No) as question:
            self.window.close()
            self.wait(lambda: question.called)
            self.assertIn("下次可继续导入", question.call_args.args[2])
            self.assertTrue(self.window.isVisible())
        self.wait(lambda: self.js("location.hash").endswith(uid) and self.js("!!document.querySelector('#editor-save')"))
        self.assertTrue(self.service.uploads[uid]["editor_page"].startswith("desktop-"))
        headers = {"Origin": "chrome-extension://" + "a"*32, "X-Bridge-Key": self.service.bridge_key}
        self.assertEqual(self.request("/bridge/show-desktop", {"upload_id": uid}, headers)[1], {"shown": True})
        other = CaptureTests.upload(self, CaptureTests.payload(self, count=1))
        self.service.capture_finish(other)
        # A live editor lease must never redirect the extension to a browser.
        self.service.uploads[other].update(editor_page="web-page", last_seen=time.monotonic())
        self.assertEqual(self.request("/bridge/show-desktop", {"upload_id": other}, headers)[0], 400)


class DesktopLaunchTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows script host")
    def test_double_click_launchers_and_desktop_close(self):
        import site
        import venv
        from textwrap import dedent
        with tempfile.TemporaryDirectory(prefix="mfm launcher ") as temp:
            project = Path(temp)
            app_dir = project / "app"
            shutil.copytree(paths.APP_DIR, app_dir, ignore=shutil.ignore_patterns("__pycache__", "bin"))
            venv.EnvBuilder().create(project / ".venv")
            env = {**os.environ, "PYTHONPATH": os.pathsep.join(site.getsitepackages())}
            host = str(Path(os.environ["SystemRoot"]) / "System32/wscript.exe")
            for name in ("启动桌面版.vbs", "启动网页版.vbs"):
                shutil.copyfile(paths.APP_DIR.parent / name, project / name)
            (app_dir / "main.py").rename(app_dir / "library_main.py")
            (app_dir / "main.py").write_text(dedent("""\
                import ctypes, json, sys
                from pathlib import Path
                from PySide6.QtCore import QTimer
                from src.desktop import DesktopWindow
                import library_main
                result = {"args": sys.argv[1:], "console": bool(ctypes.windll.kernel32.GetConsoleWindow())}
                if "--desktop" in sys.argv:
                    original_show = DesktopWindow.show
                    def show(window):
                        original_show(window)
                        result["port"] = window.origin.port()
                        window.view.loadFinished.connect(lambda ok: QTimer.singleShot(300, window.close))
                    DesktopWindow.show = show
                    sys.argv.extend(["--port", "0", "--no-floating"])
                    result["exit"] = library_main.main()
                report = Path("pending.json")
                report.write_text(json.dumps(result))
                report.replace("result.json")
                """), encoding="utf-8")
            result_file = project / "result.json"
            for desktop in (True, False):
                name = "启动桌面版.vbs" if desktop else "启动网页版.vbs"
                subprocess.run([host, str(project / name)], env=env, timeout=25, check=True)
                deadline = time.monotonic() + 25
                while not result_file.exists() and time.monotonic() < deadline:
                    time.sleep(.05)
                result = json.loads(result_file.read_text())
                result_file.unlink()
                self.assertEqual(result["args"], ["--desktop"] if desktop else ["--console"])
                if desktop:
                    self.assertFalse(result["console"])
                    self.assertEqual(result["exit"], 0)
                    client = http.client.HTTPConnection("127.0.0.1", result["port"], timeout=3)
                    try:
                        with self.assertRaises(ConnectionRefusedError):
                            client.request("GET", "/api/health")
                    finally:
                        client.close()

    def test_modes_share_saved_library_and_keep_runtime_independent(self):
        from contextlib import ExitStack
        from src.runtime import activate_desktop
        with tempfile.TemporaryDirectory() as temp:
            # Request the same port in both launchers to exercise fallback as well as isolation.
            import socket
            with socket.socket() as available:
                available.bind(("127.0.0.1", 0))
                preferred = available.getsockname()[1]
            def api(port, route, body=None, headers=None, expected=200):
                client = http.client.HTTPConnection("127.0.0.1", port, timeout=8)
                try:
                    client.request("POST" if body is not None else "GET", route,
                                   body if isinstance(body, bytes) else json.dumps(body) if body is not None else None, headers or {})
                    reply = client.getresponse()
                    payload = reply.read()
                    self.assertEqual(reply.status, expected, payload[:400])
                    return json.loads(payload)
                finally:
                    client.close()

            for first, second in (("web", "desktop"), ("desktop", "web")):
                with self.subTest(first=first), ExitStack() as cleanup:
                    # Each order leaves a persistent draft. Start the next order with its own empty library.
                    project = Path(temp) / first
                    shutil.copytree(paths.APP_DIR, project / "app", ignore=shutil.ignore_patterns("__pycache__", "bin"))
                    command = [sys.executable, "-B", str(project / "app/main.py"), "--no-floating", "--port", str(preferred)]

                    def start(mode):
                        flag = "--desktop" if mode == "desktop" else "--no-browser"
                        log = cleanup.enter_context((project / (mode + ".log")).open("w+b", buffering=0))
                        proc = subprocess.Popen([*command, flag], stdout=log, stderr=subprocess.STDOUT,
                                                env={**os.environ, "PYTHONIOENCODING": "utf-8"})
                        def stop():
                            if proc.poll() is None:
                                proc.kill()
                            proc.wait(timeout=10)
                        cleanup.callback(stop)
                        deadline = time.monotonic() + 22
                        while time.monotonic() < deadline and proc.poll() is None:
                            output = (project / (mode + ".log")).read_bytes()
                            match = re.search(rb"Media library: http://127.0.0.1:(\d+)/", output)
                            if match:
                                port = int(match[1])
                                meta = api(port, "/api/bootstrap")
                                self.assertEqual(api(port, "/api/health")["runtime_mode"], mode)
                                if mode == "desktop":
                                    while not activate_desktop(meta["library_id"], port):
                                        self.assertLess(time.monotonic(), deadline)
                                        time.sleep(.1)
                                return proc, port, meta
                            time.sleep(.07)
                        self.fail((project / (mode + ".log")).read_text(encoding="utf-8", errors="replace")[-2400:])

                    proc_a, a, meta_a = start(first)
                    proc_b, b, meta_b = start(second)
                    self.assertEqual(a, preferred)
                    self.assertNotEqual(a, b)
                    self.assertEqual(meta_a["library_id"], meta_b["library_id"])
                    self.assertNotEqual(meta_a["settings"]["bridge_key"], meta_b["settings"]["bridge_key"])
                    headers_a = {"X-Library-Token": meta_a["token"]}
                    headers_b = {"X-Library-Token": meta_b["token"]}
                    api(b, "/api/shutdown", {}, headers_a, 403)
                    drafts = []
                    for port, headers in ((a, headers_a), (b, headers_b)):
                        drafts.append(api(port, "/api/upload/start", {}, headers)["upload_id"])
                    self.assertNotEqual(*drafts)
                    jobs = [{t["id"] for t in api(port, "/api/tasks")["items"]} for port in (a, b)]
                    self.assertTrue(all(jobs))
                    self.assertTrue(jobs[0].isdisjoint(jobs[1]))
                    api(b, "/api/upload/preview", {"upload_id":drafts[0]}, headers_b, 400)
                    api(a, "/api/task/cancel", {"id":next(iter(jobs[1]))}, headers_a, 400)
                    api(a, "/api/task/retry", {"id":next(iter(jobs[1]))}, headers_a, 400)
                    from test_capture import CaptureTests
                    from PIL import Image
                    from io import BytesIO
                    bridge_a = {"Origin":"chrome-extension://" + "a"*32,
                                "X-Bridge-Key":meta_a["settings"]["bridge_key"]}
                    bridge_b = {**bridge_a, "X-Bridge-Key":meta_b["settings"]["bridge_key"]}
                    api(b, "/bridge/status", headers=bridge_a, expected=403)
                    payload = CaptureTests.payload(self, count=1)
                    uid = api(a, "/bridge/prepare", payload, bridge_a)["upload_id"]
                    png = BytesIO()
                    Image.new("RGB", (24,32), "blue" if first=="web" else "red").save(png, "PNG")
                    api(a, "/bridge/image?id="+uid+"&index=0", png.getvalue(), bridge_a)
                    api(a, "/bridge/finish", {"upload_id":uid}, bridge_a)
                    closing = "/api/capture/status?closing=service"
                    self.assertEqual(api(a, closing)["pending_count"], 1)
                    self.assertEqual(api(b, closing)["pending_count"], 0)
                    self.assertEqual(api(b, "/bridge/work-status", {"source_url":payload["source_url"]}, bridge_b)["drafts"], [])
                    # A plain file import provides a saved media record while the capture stays pending.
                    file_query = "/api/upload/file?id=" + drafts[0] + "&name=" + first + ".png"
                    api(a, file_query, png.getvalue(), headers_a)
                    tid = api(a, "/api/import", {"upload_id":drafts[0]}, headers_a)["task_id"]
                    deadline = time.monotonic()+10
                    while True:
                        task = next(t for t in api(a, "/api/tasks")["items"] if t["id"]==tid)
                        if task["status"] not in ("queued","running"):
                            break
                        self.assertLess(time.monotonic(), deadline)
                        time.sleep(.1)
                    self.assertEqual(task["status"], "completed", task)
                    self.assertIn(first+".png", [row["original_name"] for row in api(b, "/api/media")["items"]])
                    api(a, "/api/manage", {"kind":"tag", "name":"shared-" + first}, headers_a)
                    self.assertIn("shared-" + first, [t["name"] for t in api(b, "/api/bootstrap")["tags"]])
                    other_ball = api(b, "/api/bootstrap")["settings"]["floating_enabled"]
                    api(a, "/api/settings", {"floating_enabled":not other_ball}, headers_a)
                    self.assertEqual(api(b, "/api/bootstrap")["settings"]["floating_enabled"], other_ball)
                    # An exclusive restore is rejected before consuming the uploaded file.
                    config_id = api(a, "/api/upload/start", {}, headers_a)["upload_id"]
                    api(a, "/api/upload/file?id="+config_id+"&name=fixture.zip", b"fixture", headers_a)
                    refused = api(a, "/api/config/import", {"upload_id":config_id, "mode":"replace"}, headers_a, 400)
                    self.assertIn("退出另一端", refused["error"])
                    api(a, "/api/upload/preview", {"upload_id":config_id}, headers_a)
                    duplicate = "--desktop" if first == "desktop" else "--no-browser"
                    self.assertEqual(subprocess.run([*command, duplicate], timeout=15).returncode, 0)
                    api(a, "/api/shutdown", {}, headers_a)
                    self.assertEqual(proc_a.wait(timeout=15), 0)
                    self.assertIsNone(proc_b.poll())
                    self.assertEqual(api(b, "/api/health")["runtime_mode"], second)
                    api(b, "/api/upload/preview", {"upload_id":drafts[1]}, headers_b)
                    api(b, "/api/shutdown", {}, headers_b)
                    self.assertEqual(proc_b.wait(timeout=15), 0)


if __name__ == "__main__":
    unittest.main()
