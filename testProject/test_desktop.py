"""Exercise the native window with an isolated demo library and Qt's Chromium."""
import os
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
from PySide6.QtWidgets import QApplication, QCheckBox, QMessageBox
from src import paths
from src.db import Database
from src.desktop import DesktopWindow, LibraryPage
from src.web.demo import prepare_demo
from src.web.server import LibraryService, LocalServer
import test_web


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
        self.service = LibraryService(self.db)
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
        self.window = DesktopWindow(self.url, self.service.library_id, demo=True)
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

    def test_library_help_and_close(self):
        self.wait(lambda: self.js("[...document.querySelectorAll('.media-card img')].some(i=>i.complete && i.naturalWidth>0)"))
        if os.environ.get("MFM_DESKTOP_GUIDE_DIR"):
            self.wait(lambda: self.js("[...document.querySelectorAll('.media-card img')].every(i=>i.complete && i.naturalWidth>0)"))
            QTest.qWait(350)
            self.capture_step(1)
        self.click("#help")
        self.wait(lambda: any(view.url().path() == "/guide.html" for view in self.window.references))
        self.window.busy = lambda: True
        with patch("src.desktop.QMessageBox.question", return_value=QMessageBox.No):
            self.window.close()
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
        for dark, color in [(False, "rgb(128, 150, 139)"), (True, "rgb(96, 123, 107)")]:
            self.js(f"document.body.classList.toggle('dark',{json.dumps(dark)})")
            for selector in ["html", "#scroll-test"]:
                target = f"document.querySelector('{selector}')"
                self.assertEqual(self.js(f"getComputedStyle({target},'::-webkit-scrollbar-thumb').backgroundColor"), color)
                self.assertEqual(self.js(f"getComputedStyle({target},'::-webkit-scrollbar-button').display"), "none")
        self.js("document.querySelector('#scroll-test').scrollTo(60,50)")
        self.assertEqual(self.js("[document.querySelector('#scroll-test').scrollLeft,document.querySelector('#scroll-test').scrollTop]"), [60,50])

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
        self.window.close()
        self.wait(lambda: self.confirmations)
        self.assertTrue(self.window.isVisible())

    def test_folder_picker_opens_import(self):
        self.chosen = [str(paths.MEDIA_DIR / "image")]
        self.click("#import")
        self.wait(lambda: self.js("document.querySelector('#modal').open"))
        self.click("[data-action=pick-folder]")
        self.wait(lambda: self.chooser_modes)
        self.assertEqual(self.chooser_modes, [LibraryPage.FileSelectUploadFolder])
        self.wait(lambda: self.js("location.hash.startsWith('#edit') && !!document.querySelector('#editor-save')"))

    def test_mp4_in_desktop_player(self):
        tool = paths.find_tool("ffmpeg")
        if not tool:
            self.skipTest("ffmpeg is required to generate a test movie")
        source = paths.MEDIA_DIR / "fixture.mp4"
        subprocess.run([str(tool), "-loglevel", "error", "-f", "lavfi", "-i",
                        "testsrc2=size=240x144:rate=12", "-f", "lavfi", "-i", "sine=frequency=440",
                        "-t", "4", "-c:v", "libx264", "-c:a", "aac", str(source)], check=True, timeout=15)
        mid = self.db.insert_media(source.name, paths.to_rel(source), source.name, "video", source.stat().st_size)
        self.js(f"location.hash='#library?item={mid}'")
        self.wait(lambda: self.js("!!document.querySelector('#detail video')"))
        if self.js("document.createElement('video').canPlayType('video/mp4; codecs=\"avc1.42E01E\"')"):
            self.wait(lambda: self.js("document.querySelector('#detail video').readyState>=2"))
        else:
            self.wait(lambda: self.js("!!document.querySelector('#detail [data-desktop-player]')"))
            QTest.qWait(150)
            self.capture_step(3)
            self.click("#detail [data-desktop-player]")
            self.wait(lambda: self.window.player_window and self.window.player_window.player.position() > 0
                      and self.window.player_window.video.videoSink().videoFrame().isValid())
            controls = {box.text(): box for box in self.window.player_window.findChildren(QCheckBox)}
            controls["循环播放"].click()
            self.assertEqual(self.window.player_window.player.loops(), -1)
            controls["静音"].click()
            self.assertTrue(self.window.player_window.audio.isMuted())
            self.window.player_window.close()
            self.assertTrue(self.window.player_window.player.source().isEmpty())

    def test_pairing_and_authenticated_activation(self):
        page = self.request("/connect-chrome")
        self.assertEqual(page[0], 200)
        self.assertIn(b'meta name="mfm-connection"', page[1])
        self.assertNotIn(b'src="/app.js"', page[1])
        self.assertEqual(page[2]["Cache-Control"], "no-store")
        headers = {"Origin": "chrome-extension://" + "a"*32, "X-Bridge-Key": self.service.bridge_key}
        self.assertEqual(self.request("/bridge/show-desktop", {}, headers={"Origin": headers["Origin"]})[0], 403)
        self.window.showMinimized()
        self.assertEqual(self.request("/bridge/show-desktop", {}, headers=headers)[:2], (200, {"shown": True}))
        self.wait(lambda: not self.window.isMinimized())
        with patch("src.desktop.runtime.open_chrome_pairing", return_value=True) as launch:
            self.window.connect_chrome()
        launch.assert_called_once_with(self.url + "connect-chrome")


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

    def test_start_own_service_and_attach_to_existing_service(self):
        with tempfile.TemporaryDirectory() as temp:
            project = Path(temp)
            shutil.copytree(paths.APP_DIR, project / "app", ignore=shutil.ignore_patterns("__pycache__", "bin"))
            command = [sys.executable, "-B", str(project / "app/main.py"), "--no-floating", "--port", "0"]
            for owns_service in (True, False):
                with self.subTest(owns_service=owns_service):
                    processes = []
                    with (project / "console.log").open("w+b", buffering=0) as log:
                        def start(*args):
                            proc = subprocess.Popen([*command, *args], stdout=log, stderr=subprocess.STDOUT,
                                                    env={**os.environ, "PYTHONIOENCODING":"utf-8"})
                            processes.append(proc)
                            return proc
                        try:
                            first = start("--desktop" if owns_service else "--no-browser")
                            deadline = time.monotonic() + 20
                            while time.monotonic() < deadline:
                                output = (project / "console.log").read_bytes()
                                match = re.search(rb"Media library: http://127.0.0.1:(\d+)/", output)
                                if match or first.poll() is not None:
                                    break
                                time.sleep(.1)
                            self.assertIsNotNone(match, output.decode("utf-8", "replace"))
                            port = int(match[1])
                            def api(method, route, body=None, headers=None):
                                client = http.client.HTTPConnection("127.0.0.1", port, timeout=8)
                                try:
                                    client.request(method, route, body, headers or {})
                                    response = client.getresponse()
                                    self.assertEqual(response.status, 200)
                                    return json.loads(response.read())
                                finally:
                                    client.close()
                            info = api("GET", "/api/bootstrap")
                            if not owns_service:
                                start("--desktop")
                            from src.runtime import activate_desktop
                            deadline = time.monotonic() + 12
                            while not activate_desktop(info["library_id"], port):
                                self.assertLess(time.monotonic(), deadline, "Window did not register")
                                time.sleep(.1)
                            self.assertEqual(start("--desktop").wait(timeout=12), 0)
                            api("POST", "/api/shutdown", "{}", {"X-Library-Token": info["token"]})
                            for proc in processes:
                                try:
                                    code = proc.wait(timeout=15)
                                except subprocess.TimeoutExpired:
                                    self.fail((project / "console.log").read_text(encoding="utf-8", errors="replace")[-2400:])
                                self.assertEqual(code, 0)
                        finally:
                            for proc in reversed(processes):
                                if proc.poll() is None:
                                    proc.kill()
                                proc.wait(timeout=10)


if __name__ == "__main__":
    unittest.main()
