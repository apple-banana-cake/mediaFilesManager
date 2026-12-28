"""Exercise the browser API against disposable media, never the user's library."""
import test_support  # Isolate all paths before application imports.
import http.client
import io
import json
import random
import threading
import time
import unittest
import wave
import zipfile
from unittest.mock import patch
from urllib.parse import urlencode
from PIL import Image
from src import paths
from src.db import Database
from src.web import ai_api
from src.web.server import LibraryService, LocalServer


class WebTests(unittest.TestCase):
    def test_version_family_ignore_restore_and_merge(self):
        from src import config_io, storage_analysis
        route="/api/versions"
        db=self.db
        mids=[db.insert_media(f"version-{i}.png",f"media/version-{i}.png",f"版本{i}","image",100,3,4)
              for i in range(3)]
        a,b,c=mids
        db.save_editor([dict(id=a,notes="保留备注",links=[dict(url="https://example.org/work",alias="")])])
        def apply(op,ids,preferred=None):
            return self.post(route,dict(op=op,ids=ids,preferred=preferred))
        self.assertEqual(self.request(route,dict(op="join",ids=mids,preferred=a),{"X-Library-Token":""})[0],403)
        self.assertEqual(apply("compare",[a,b])["items"][0]["notes"],"保留备注")
        apply("ignore",[b,a])
        result=dict(groups=[[dict(id=m) for m in [a,b]]])
        self.assertEqual(storage_analysis.comparison_page(db,result,0)["count"],0)
        self.assertEqual(self.request(route,dict(op="join",ids=[a,b],preferred=a))[0],400)
        apply("restore",[a,b])
        self.assertEqual(storage_analysis.comparison_page(db,result,0)["count"],1)
        apply("join",[a,b],b)
        apply("ignore",[b,c])
        self.assertEqual(self.request("/api/detail?id="+str(a))[1]["versions"],[b,a])
        self.assertEqual(self.request(route,dict(op="join",ids=[a,c],preferred=a))[0],400)
        self.assertEqual(self.request(route,dict(op="ignore",ids=[a,b]))[0],400)
        self.assertEqual(db.version_members(a),[b,a])
        apply("primary",[a,b],a)
        archive=db.prepare_archive(b)
        db.delete_media(b)
        db.restore_archive(archive)
        self.assertEqual(db.version_members(a),[a,b])
        self.assertEqual(db.different_images(),[(b,c)])
        self.assertIsNone(db.get_media(a)["group_id"])
        archive=paths.DATA_DIR/"version-fixture.zip"
        config_io.export_config(db,archive,include_thumbs=False)
        target=Database(paths.DATA_DIR/"version-target.db")
        try:
            target.insert_media("other.png","media/other.png","其他","image",100,2,2)
            config_io.import_config_merge(target,archive)
            mapped=[target.get_media_by_rel_path(f"media/version-{i}.png")["id"] for i in range(3)]
            self.assertNotEqual(mapped[0],a)
            self.assertEqual(target.version_members(mapped[1]),mapped[:2])
            self.assertEqual(target.different_images(),[tuple(mapped[1:])])
        finally:
            target.close()
        apply("detach",[a])
        self.assertEqual(self.request(route)[1]["groups"],[])

    def test_extension_setup_only_opens_this_projects_folder(self):
        route = "/api/extension/setup"
        folder = paths.APP_DIR / "extension"
        expected = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        with patch("src.web.server.open_folder") as show:
            status, data, headers = self.request(route, {})
            self.assertEqual(status, 200)
            self.assertEqual(data, dict(directory=str(folder), version=expected["version"]))
            self.assertEqual(headers["Cache-Control"], "no-store")
            for forged in ({"X-Library-Token": ""}, {"Origin": "https://example.invalid"}):
                self.assertEqual(self.request(route, {"open": True}, forged)[0], 403)
            self.assertEqual(self.request(route, {"open": True, "path": ".."})[0], 400)
            self.assertEqual(self.request(route, {"open": 1})[0], 400)
            show.assert_not_called()
            self.assertEqual(self.post(route, {"open": True}), data)
            show.assert_called_once_with(folder)
            show.side_effect = OSError("test")
            self.assertIn("复制路径", self.request(route, {"open": True})[1]["error"])

    def test_extension_setup_missing_damaged_or_temporary_bundle(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        route = "/api/extension/setup"
        with TemporaryDirectory() as tmp, patch("src.web.server._APP", Path(tmp).resolve()), \
                patch("src.web.server.open_folder") as show:
            self.assertEqual(self.request(route, {})[0], 400)
            folder = Path(tmp) / "extension"
            folder.mkdir()
            manifest = folder / "manifest.json"
            manifest.write_text("{}", encoding="utf-8")
            self.assertEqual(self.request(route, {})[0], 400)
            manifest.write_text('{"version":"2.0"}', encoding="utf-8")
            self.assertEqual(self.post(route, {}), {"directory": "", "version": "2.0"})
            self.assertEqual(self.request(route, {"open": True})[0], 400)
            show.assert_not_called()

    def test_guide_assets_and_step_images(self):
        from src.web.server import STATIC
        self.assertEqual(self.request("/scrollbars.css")[1], (paths.APP_DIR / "extension/scrollbars.css").read_bytes())
        self.assertEqual(self.request("/scrollbars.js")[1], (paths.APP_DIR / "extension/scrollbars.js").read_bytes())
        for name in ("guide.html", "guide.css", "guide.js", "guide-content.js", "guide-images.js", "page-keys.js"):
            with self.subTest(asset=name):
                self.assertEqual(self.request("/" + name, method="HEAD")[0], 200)
        images = sorted((STATIC / "guide-images").glob("*.webp"))
        self.assertTrue(images, "The cookbook must ship with screenshots")
        for path in images:
            with self.subTest(image=path.name):
                status, body, headers = self.request("/guide-images/" + path.name)
                self.assertEqual(status, 200)
                self.assertEqual(headers["Content-Type"], "image/webp")
                with Image.open(io.BytesIO(body)) as screenshot:
                    self.assertEqual(screenshot.format, "WEBP")
                    self.assertEqual(screenshot.n_frames, 1)
                    screenshot.load()
        for route in ("/guide-images/", "/guide-images/missing-1.webp", "/guide-images/../app.js"):
            self.assertEqual(self.request(route)[0], 404)

    def test_local_read_reuse_rechecks_headers_and_preserves_close(self):
        client = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        self.addCleanup(client.close)
        def read(path, headers=None):
            client.request("GET", path, headers=headers or {})
            response = client.getresponse()
            response.read()
            return response
        resp = read("/app.js")
        self.assertFalse(resp.will_close)
        connection = client.sock
        self.assertEqual(read("/app.js", {"If-None-Match":resp.getheader("ETag")}).status, 304)
        self.assertEqual(read("/api/media").status, 200)
        self.assertIs(client.sock, connection)
        self.assertEqual(read("/api/media", {"Origin":"https://example.invalid"}).status, 403)
        self.assertIsNone(client.sock)
        for headers in ({"Connection":"close"}, {"Content-Length":"0"}, {"Range":"bytes=0-1"}):
            self.assertTrue(read("/app.js", headers).will_close)
        self.assertFalse(read("/grid-speed.js").will_close)
        client.request("POST", "/api/reading", body=b"{}")
        response = client.getresponse()
        response.read()
        self.assertEqual(response.status, 403)
        self.assertTrue(response.will_close)

    def test_local_read_reuse_reserves_workers_and_releases_idle(self):
        clients = []
        for i in range(9):
            client = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=4)
            self.addCleanup(client.close)
            clients.append(client)
            client.request("GET", "/api/media")
            response = client.getresponse()
            response.read()
            self.assertEqual(response.will_close, i >= 8)
        self.server.shutdown()
        start = time.monotonic()
        self.server.server_close()
        self.assertLess(time.monotonic() - start, 1.5)

    def test_cache_revalidation_only_for_static_files(self):
        _, content, headers = self.request("/app.js")
        etag = headers["ETag"]
        self.assertTrue(content)
        self.assertEqual(self.request("/app.js", headers={"If-None-Match": etag})[:2], (304, b""))
        self.assertEqual(self.request("/app.js", headers={"If-None-Match": '"old"'})[1], content)
        for route in ("/", "/connect-chrome", "/api/bootstrap"):
            self.assertEqual(self.request(route)[2]["Cache-Control"], "no-store")

    def test_peer_changes_refresh_the_library_but_storage_pages_do_not(self):
        from src import settings
        self.addCleanup(settings.save, dict(settings.load()))
        mid = self.media("shared-revision")
        peer = Database(self.db.path)
        self.addCleanup(peer.close)
        desktop = LibraryService(peer, runtime_mode="desktop")
        self.addCleanup(desktop.close)
        def revision():
            return self.request("/api/tasks?summary=1", headers={"X-Library-Page": "web"})[1]["external_revision"]
        initial = revision()
        desktop.post("/api/settings", {"floating_enabled": False, "floating_position": [4, 8]})
        self.assertEqual(revision(), initial)
        desktop.post("/api/settings", {"theme": "light" if settings.get("theme") == "dark" else "dark"})
        changed = revision()
        self.assertGreater(changed, initial)
        self.assertEqual(revision(), changed)
        peer.mark_storage_checked("first", [(mid, peer.get_media(mid)["rel_path"])])
        self.assertEqual(revision(), changed)
        peer.add_tag("from desktop")
        peer.mark_storage_checked("second", [(mid, peer.get_media(mid)["rel_path"])])
        self.assertGreater(revision(), changed)
        self.assertEqual(self.request("/api/bootstrap")[1]["tags"][0]["name"], "from desktop")

    def test_task_poll_summary_and_single_result(self):
        large = list(range(12000))
        payload = dict(imported=large, duplicates=[1, 2], failed=[["example", "detail"]])
        tid = self.service.submit("import", lambda *_: payload)["task_id"]
        self.task(tid)
        other = self.service.submit("similar", lambda *_: {"groups": [large]}, private=True)["task_id"]
        self.task(other)
        _, summary, _ = self.request("/api/tasks?summary=1")
        self.assertLess(len(json.dumps(summary)), 1600)
        newest, first = summary["items"]
        self.assertFalse(newest["refresh_library"])
        self.assertEqual(newest["group_count"], 1)
        self.assertEqual(first["counts"], dict(imported=12000, duplicates=2, failed=1))
        self.assertNotIn("result", first)
        self.assertEqual(self.request("/api/tasks?id=expired")[1]["items"], [])
        detail, = self.request("/api/tasks?id=" + tid)[1]["items"]
        self.assertEqual(detail["result"], payload)
        self.assertEqual(self.request("/api/tasks")[1]["items"][0]["result"]["groups"], [large])

    def test_duplicate_tools_pages_filter_removed_and_missing_images(self):
        mids = []
        for i in range(65):
            name = f"test-similar-{i}.png"
            mids.append(self.db.insert_media(name, "media/"+name, name, "image", 321, 96, 128,
                                             phash="0" if i < 63 else "ffff"))
        self.assertEqual(self.request("/api/similar")[1]["comparable_images"], 65)
        tid = self.post("/api/similar", {"threshold":0})["task_id"]
        self.assertEqual(self.task(tid)["status"], "completed")
        url = "/api/similar?id=" + tid
        first, second = [self.request(url+"&page="+str(p))[1] for p in range(2)]
        self.assertEqual((first["threshold"],first["count"],first["total"],first["pages"]), (0,2,65,2))
        self.assertEqual([len(g["items"]) for g in first["groups"]], [60])
        self.assertEqual([len(g["items"]) for g in second["groups"]], [3,2])
        self.assertEqual(second["groups"][0]["start"],60)
        rows = [r for p in (first,second) for g in p["groups"] for r in g["items"]]
        self.assertCountEqual([r["id"] for r in rows],mids)
        self.assertNotIn("rel_path",rows[0])
        self.db.delete_media(mids[-1])
        self.db.set_missing(mids[:3])
        updated = self.request(url+"&page=1")[1]
        self.assertEqual((updated["count"], updated["total"], updated["page"]), (1,60,0))
        self.assertEqual(self.request("/api/storage/pixels?review=1&id="+tid)[0], 400)
        self.assertEqual(self.request("/api/similar?id=expired")[0], 400)

    def test_cancel_while_peer_holds_library_lock(self):
        from src.library_lock import LibraryLock
        path = self.db.path.with_suffix(".test.lock")
        cleaned, ran = threading.Event(), threading.Event()
        with LibraryLock(path), patch.object(self.service, "mutations", LibraryLock(path)):
            with self.service.lock:
                tid = self.service.submit("queued", lambda *_: ran.set())["task_id"]
                self.service.tasks[tid]["on_cancel"] = cleaned.set
            self.post("/api/task/cancel", {"id": tid})
            self.assertTrue(cleaned.wait(2), "Cancellation waited for the other process")
            task = self.task(tid)
            self.assertEqual(task["status"], "cancelled")
            self.assertFalse(task["refresh_library"])
            self.assertFalse(ran.is_set())
        self.assertNotIn("work", self.service.tasks[tid])
        self.assertNotIn("on_cancel", self.service.tasks[tid])

    def test_preview_shares_decode_and_retries_after_failure(self):
        from concurrent.futures import ThreadPoolExecutor, Future
        row = self.db.get_media(self.media("parallel-preview"))
        for fail in (True, False):
            waiting = threading.Event()
            def decode(*args):
                self.assertTrue(waiting.wait(4))
                if fail:
                    raise ValueError("bad frame")
                return b"jpeg"

            class Waiter(Future):
                def result(self, *args, **kwargs):
                    waiting.set()
                    return super().result(*args, **kwargs)
            with patch("src.web.server.Future", Waiter), patch.object(self.service, "preview_jpeg", side_effect=decode) as decoded:
                with ThreadPoolExecutor(2) as pool:
                    calls = [pool.submit(self.service.preview, row) for _ in range(2)]
                    for call in calls:
                        if fail:
                            with self.assertRaises(FileNotFoundError):
                                call.result(timeout=5)
                        else:
                            self.assertEqual(call.result(timeout=5), b"jpeg")
                self.assertEqual(decoded.call_count, 1)
                self.assertFalse(self.service.pending_previews)
        self.assertEqual(self.service.preview_bytes, 4)

    def setUp(self):
        self.db = Database(paths.DATA_DIR / (self.id().split(".")[-1] + ".db"))
        self.service = LibraryService(self.db)
        self.server = LocalServer(("127.0.0.1", 0), self.service)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .02})
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.service.close()
        self.db.close()

    def request(self, path, body=None, headers=None, method=None):
        client = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=8)
        fields = {"X-Library-Token": self.service.token, **(headers or {})}
        content = json.dumps(body).encode() if isinstance(body, dict) else body
        try:
            client.request(method or ("POST" if body is not None else "GET"), path, content, fields)
            response = client.getresponse()
            content = response.read()
            if response.getheader("Content-Type", "").startswith("application/json"):
                content = json.loads(content)
            return response.status, content, dict(response.getheaders())
        finally:
            client.close()

    def post(self, path, body):
        status, data, _ = self.request(path, body)
        self.assertEqual(status, 200, data)
        return data

    def tool_request(self, tool, files=(), *, fails=False, **options):
        items = [{"bytes": len(f)} if isinstance(f, bytes) else f for f in files]
        header = json.dumps(dict(tool=tool, inputs=items, options=options)).encode()
        body = len(header).to_bytes(4, "big") + header + b"".join(f for f in files if isinstance(f, bytes))
        tid = self.post("/api/tools/run", body)["task_id"]
        deadline = time.monotonic() + 35
        while True:
            task = self.request("/api/tasks?id=" + tid)[1]["items"][0]
            if task["status"] not in ("queued", "running"):
                break
            self.assertLess(time.monotonic(), deadline, task)
            time.sleep(.04)
        self.assertEqual(task["status"], "failed" if fails else "completed", task)
        self.assertFalse(list(self.service.root.glob("input-*")))
        if not fails:
            return task["result"], tid

    def test_workshop_continue_output_and_expand_selection(self):
        buf = io.BytesIO()
        Image.new("RGB", (80,60), "#357777").save(buf, "PNG")
        data = buf.getvalue()
        a, b = self.media("left",data), self.media("right",data)
        gid = self.db.create_group("sails",[b,a])
        rows = self.request(f"/api/tools/selection?ids={gid}")[1]["items"]
        self.assertEqual([r["id"] for r in rows], [b,a])
        self.assertNotIn("rel_path",rows[0])
        result, tid = self.tool_request("collage",[b,a],layout="horizontal",edge=70)
        self.assertEqual(result["output_kind"],"image")
        cropped, _ = self.tool_request("crop",[{"result":tid}],width=30,height=40)
        self.assertEqual(Image.open(io.BytesIO(self.request(cropped["download"])[1])).size,(30,40))
        self.assertEqual(self.request("/api/tools/selection?ids=99999")[0],400)
        archive, zid = self.tool_request("split",[a],columns=2)
        self.assertNotIn("output_kind",archive)
        for tool,items in (("crop",[{"result":zid}]), ("videoClip",[{"result":tid}]),
                           ("crop",[{"result":"../bad"}]), ("crop",[{"result":tid,"path":"fake"}]),
                           ("packageMedia",[{"result":tid}]),("collage",[{"result":tid},{"result":tid}])):
            header=json.dumps(dict(tool=tool,inputs=items)).encode()
            self.assertEqual(self.request("/api/tools/run",len(header).to_bytes(4,"big")+header)[0],400)
        self.assertEqual(self.db.count_media(),1)

    def test_inspiration_board_bounds_concurrency_and_merge(self):
        from src import config_io
        mid=self.media("board-fixture")
        route="/api/boards"
        self.assertIsNone(self.request(route)[1]["board"])
        items=[dict(type="media",id=mid,x=5,y=7,w=350,h=220,zoom=180,cx=70),
               dict(type="note",text="便签 <b>字面</b>"),dict(type="color",color="#5db469")]
        data=dict(name="参考",cards=items)
        self.assertEqual(self.request(route,data,{"X-Library-Token":""})[0],403)
        for invalid in (dict(type="path"),dict(type="media",id=999999),dict(type="note",text="x"*1001),
                        dict(type="color",color="url(x)"),dict(type="note",x=2390),dict(type="media",id=True)):
            self.assertEqual(self.request(route,dict(data,cards=[invalid]))[0],400)
        board=self.post(route,data)["board"]
        self.assertEqual(board["cards"][0]["zoom"],180)
        updated=self.post(route,dict(board,name="灵感"))["board"]
        self.assertEqual(self.request(route,board)[0],400)
        self.assertEqual(self.request(route,dict(updated,cards=items*34))[0],400)
        self.assertEqual(self.request(route)[1]["board"]["cards"],updated["cards"])
        package=paths.DATA_DIR/"boards-fixture.zip"
        config_io.export_config(self.db,package,include_thumbs=False)
        dest=Database(paths.DATA_DIR/"boards-target.db")
        try:
            dest.insert_media("other.png","media/other.png","其他","image",100,2,2)
            config_io.import_config_merge(dest,package)
            mapped=dest.boards()["board"]["cards"][0]["id"]
            self.assertNotEqual(mid,mapped)
            self.assertEqual(dest.get_media(mapped)["original_name"],"board-fixture.png")
        finally:dest.close()
        self.post(route,dict(updated,delete=True))
        self.assertIsNone(self.request(route)[1]["board"])
        self.assertIsNotNone(self.db.get_media(mid))

    def test_visual_library_long_scan_reuses_features_and_refreshes_edits(self):
        from src.db import ThumbnailCache
        from src import importer
        from src.web import thumb_index

        mids = []
        for i in range(5):
            mid = self.media(f"scan-{i}")
            path = importer.thumbnail_path(mid)
            path.parent.mkdir(exist_ok=True, parents=True)
            Image.new("RGB", (60, 40), "blue").save(path)
            mids.append(mid)

        def blue_pictures():
            result, tid = self.tool_request("visual", query="蓝色")
            self.assertEqual(result["pages"], 1)
            rows = self.request("/api/tools/page?id=" + tid + "&page=0")[1]["items"]
            return {row["id"] for row in rows}

        # Scan more pictures than fit. Uncached tail entries must still be ranked.
        with patch.object(ThumbnailCache, "limit", 3), patch.object(thumb_index, "_decode", wraps=thumb_index._decode) as decode:
            self.assertEqual(blue_pictures(), set(mids))
            decode.reset_mock()
            self.assertEqual(blue_pictures(), set(mids))
            self.assertEqual(decode.call_count, 2)
            Image.new("RGB", (120, 90), "red").save(importer.thumbnail_path(mids[-1]))
            self.assertEqual(blue_pictures(), set(mids[:-1]))

    def test_visual_index_background_reopen_color_and_fallback(self):
        from src import importer
        from src.db import ThumbnailCache
        from src.web import thumb_index
        mid = self.media("persist")
        path = importer.thumbnail_path(mid)
        Image.new("RGB", (64, 48), "#579dc9").save(path)
        self.service.thumb_index.pending.set()
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            with ThumbnailCache(self.db.path) as cache:
                if cache.fetch([mid], "present"):
                    break
            time.sleep(.1)
        else:
            self.fail("background index not built")
        with patch.object(thumb_index, "_decode", side_effect=AssertionError("decoded an unchanged thumbnail")):
            self.assertEqual(self.tool_request("colors", color="#579dc9")[0]["count"], 1)
            self.assertEqual(self.tool_request("visual", query="冷色")[0]["count"], 1)
        path.unlink()
        self.assertEqual(self.tool_request("colors")[0]["count"], 0)
        Image.new("RGB", (53, 45), "#579dc9").save(path)
        # A corrupt independent cache must not prevent direct computation.
        ThumbnailCache(self.db.path).path.write_bytes(b"not a database")
        self.assertEqual(self.tool_request("colors")[0]["count"], 1)
        self.assertEqual(self.tool_request("visual", query="冷色")[0]["count"], 1)

    def test_visual_vector_matches_scalar(self):
        import random
        from src.web import visual, tool_library
        rng = random.Random(16)
        samples = [rng.randbytes(1728) for _ in range(40)]
        pictures = [visual.features(Image.frombytes("RGB", (24,24), raw)) for raw in samples]
        for focus in ("mix","color","style","layout"):
            winners = visual.nearest(pictures, pictures[:16], focus)
            expected = [max(pictures[:16], key=lambda p: visual.match(p, r, focus)) for r in pictures]
            self.assertEqual(winners, expected)
        rgb = (3, 176, 249)
        result = tool_library.color_shares(samples, rgb, 95)
        with patch.dict("sys.modules", {"numpy": None}):
            self.assertEqual(result, tool_library.color_shares(samples, rgb, 95))
            self.assertEqual(winners, visual.nearest(pictures, pictures[:16], "layout"))

    def test_visual_library_examples_layout_and_daily_exhibits(self):
        from src import importer
        mids=[]
        for index,color in enumerate(("#233aef","#273dee","#ef5a20","#e94412")):
            im=Image.new("RGB",(120,90),color)
            im.paste("white",(0,0,120,36) if index!=3 else (0,54,120,90))
            b=io.BytesIO()
            im.save(b,"PNG")
            mid=self.media(f"visual-{index}",b.getvalue())
            mids.append(mid)
            importer.generate_thumbnail(paths.MEDIA_DIR/f"visual-{index}.png","image",mid)
        tag=self.db.save_web_tag("海湾",aliases=["蓝港"])
        self.db.add_tags_to_medias([mids[0]],[tag])
        self.db.add_authors_to_medias(mids[1:3],[self.db.add_author("记录者")])
        def find(files=(),**options):
            result,tid=self.tool_request("visual",files,**options)
            if not result["pages"]:return []
            return self.request("/api/tools/page?id="+tid+"&page=0")[1]["items"]
        rows=find(query="蓝港")
        self.assertEqual([r["id"] for r in rows[:2]],mids[:2])
        self.assertIn("样例",rows[1]["reason"])
        self.assertEqual(find(query="lg")[0]["id"], mids[0])
        self.assertEqual(find(query="haiwan")[0]["id"], mids[0])
        self.assertEqual({r["id"] for r in find(query="暖色")},set(mids[2:]))
        self.assertFalse(find(query="不存在的文字"))
        self.assertEqual(find([mids[0]],focus="color")[0]["id"],mids[1])
        self.assertEqual(find([mids[0]],focus="layout")[-1]["id"],mids[3])
        self.assertTrue(find(exhibit="color"))
        self.assertEqual({r["id"] for r in find(exhibit="season")},set(mids))
        self.assertEqual({r["id"] for r in find(exhibit="author")},set(mids[1:3]))
        self.assertEqual([r["id"] for r in find(exhibit="tag")],mids[:1])
        self.tool_request("visual",fails=True)
        self.tool_request("visual",query="x"*161,fails=True)
        self.tool_request("visual",[mids[0]],exhibit="color",fails=True)

    def test_shared_reading_and_video_marks(self):
        from src import config_io
        db=self.db
        a,b=self.media("reading-a"),self.media("reading-b")
        group=db.create_group("书",[a,b])
        video=db.insert_media("film.webm","media/film.webm","短片","video",1024,320,200,duration=60)
        route="/api/reading"
        self.assertEqual(self.request(route,dict(id=a),{"X-Library-Token":""})[0],403)
        self.assertEqual(self.request(route,dict(id=group,member=video,mode="double"))[0],400)
        self.assertEqual(self.post(route,dict(id=group,member=b,mode="double"))["position"]["offset"],1)
        db.set_group_items(group,[b,a])
        self.assertEqual(self.request(route)[1]["position"]["offset"],0)
        self.assertEqual(self.request(route,dict(id=video,seconds=99))[0],400)
        self.assertEqual(self.post(route,dict(id=video,seconds=12.345))["position"]["seconds"],12.345)
        self.assertIsNone(self.post(route,dict(clear=True))["position"])
        route="/api/video-mark"
        payload=dict(media_id=video,seconds=8.345,label="日落",notes="远景",favorite=True)
        for forged in (dict(seconds=-1),dict(seconds=True),dict(media_id=a),dict(seconds=99),dict(label="x"*151)):
            self.assertEqual(self.request(route,{**payload,**forged})[0],400)
        marker=self.post(route,payload)["marks"][0]
        self.assertEqual(self.request(route,payload)[0],400)
        self.post(route,dict(payload,id=marker["id"],notes="全景"))
        self.assertEqual(self.request("/api/organize?focus=marked")[1]["items"][0]["id"],video)
        archive=db.prepare_archive(video)
        db.delete_media(video)
        db.restore_archive(archive)
        self.assertEqual(db.video_marks(video)[0]["notes"],"全景")
        package=paths.DATA_DIR/"marks-fixture.zip"
        config_io.export_config(db,package,include_thumbs=False)
        dest=Database(paths.DATA_DIR/"marks-target.db")
        try:
            config_io.import_config_merge(dest,package)
            child=dest.get_media_by_rel_path("media/film.webm")["id"]
            self.assertEqual(dest.video_marks(child)[0]["label"],"日落")
        finally:dest.close()
        mid=db.video_marks(video)[0]["id"]
        self.assertEqual(self.post(route,dict(id=mid,media_id=video,delete=True))["marks"],[])

    def test_organize_later_and_tool_origins(self):
        from src import config_io
        pic=io.BytesIO()
        Image.new("RGB",(62,72),"#42b999").save(pic,"PNG")
        a,b=[self.media(f"source-{n}",pic.getvalue()) for n in range(2)]
        route="/api/organize"
        self.assertEqual(self.request(route,dict(ids=[a],op="add"),{"X-Library-Token":""})[0],403)
        self.assertEqual(self.request(route,dict(ids=[a,9999],op="add"))[0],400)
        self.assertEqual(self.request(route)[1]["counts"]["later"],0)
        self.post(route,dict(ids=[a,b],op="add"))
        self.post(route,dict(ids=[b],op="done"))
        self.assertEqual(self.request(route)[1]["items"][0]["id"],a)
        self.assertEqual(self.request(route+"?focus=source")[1]["counts"]["source"],2)
        _,tid=self.tool_request("collage",[a,b],layout="horizontal",edge=72)
        result,tid=self.tool_request("crop",[dict(result=tid)],width=31,height=37)
        self.assertEqual(result["steps"],["图片拼接","图片裁剪"])
        self.assertNotIn("trace",self.task(tid))
        uid=self.post("/api/upload/start",dict(from_tool=tid))["upload_id"]
        payload=self.request(result["download"])[1]
        self.assertEqual(self.request("/api/upload/file?id="+uid+"&name=derived.png",payload)[0],200)
        self.post("/api/upload/preview",dict(upload_id=uid))
        t=self.post("/api/editor/save",dict(upload_id=uid,items=[dict(file="derived.png",tags=[],authors=[])]))
        task=self.task(t["task_id"])
        self.assertEqual(task["status"],"completed",task)
        derived=task["result"]["imported"][0]
        history=self.request(f"/api/detail?id={derived}")[1]["history"]
        self.assertEqual({row["id"] for row in history["sources"]},{a,b})
        self.assertEqual(self.db.media_history(b)["copies"][0]["id"],derived)
        self.assertEqual(self.request(route+"?focus=copies")[1]["counts"]["copies"],1)
        archive=self.db.prepare_archive(a)
        self.db.delete_media(a)
        self.db.restore_archive(archive)
        self.assertTrue(self.db.media_history(a)["later"])
        self.assertEqual(len(self.db.media_history(derived)["sources"]),2)
        package=paths.DATA_DIR/"history-fixture.zip"
        config_io.export_config(self.db,package,include_thumbs=False)
        dest=Database(paths.DATA_DIR/"history-other.db")
        try:
            dest.insert_media("other.png","media/other.png","其他","image",100,2,2)
            config_io.import_config_merge(dest,package)
            child=dest.get_media_by_rel_path(self.db.get_media(derived)["rel_path"])["id"]
            self.assertEqual(len(dest.media_history(child)["sources"]),2)
            self.assertEqual(dest.organize_page("later",0)["counts"]["later"],1)
        finally:dest.close()

    def test_workshop_pagination_cancellation_and_paths(self):
        for index in range(42):
            self.media(label=f"check-{index}")
        report, tid = self.tool_request("audit")
        self.assertEqual(report["pages"], 2)
        self.assertEqual(len(self.request(f"/api/tools/page?id={tid}&page=1")[1]["items"]), 6)
        self.assertEqual(self.request(f"/api/tools/page?id={tid}&page=2")[0], 400)
        self.assertNotIn("result", self.request("/api/tasks?summary=1")[1]["items"][0])
        outside = paths.DATA_DIR / "out-of-scope.png"
        outside.write_bytes(b"outside")
        mid = self.db.insert_media(outside.name, paths.to_rel(outside), "bad.png", "image")
        header = json.dumps(dict(tool="inspect", inputs=[mid])).encode()
        self.assertEqual(self.request("/api/tools/run", len(header).to_bytes(4, "big") + header)[0], 403)
        header = json.dumps(dict(tool="inspect", inputs=[{"bytes": 4, "name": "../bad.png"}])).encode()
        blocker = threading.Event()
        self.service.pool.submit(blocker.wait, 8)
        try:
            ticket = self.post("/api/tools/run", len(header).to_bytes(4, "big") + header + b"temp")
            self.assertEqual(len(list(self.service.root.glob('input-*'))), 1)
            self.post("/api/task/cancel", {"id":ticket["task_id"]})
        finally:
            blocker.set()
        self.service.pool.submit(lambda: None).result(8)
        self.assertEqual(self.service.tasks[ticket["task_id"]]["status"], "cancelled")
        self.assertFalse(list(self.service.root.glob('input-*')))
        self.assertEqual(outside.read_bytes(), b"outside")

    def test_workshop_picture_outputs(self):
        def png(color):
            buf = io.BytesIO()
            Image.new("RGB", (123, 85), color).save(buf, "PNG")
            return buf.getvalue()
        blue, red = png("blue"), png("red")
        for tool, files, options, dims in [
            ("crop", [blue], dict(width=43, y=12), (43, 73)),
            ("wallpaper", [blue], dict(width=256, height=192), (256, 192)),
            ("collage", [blue, red], dict(columns=2, edge=128), (264, 128)),
            ("convertPictures", [blue], dict(format="jpg", edge=90), (90, 62)),
        ]:
            with self.subTest(tool=tool):
                result, tid = self.tool_request(tool, files, **options)
                with Image.open(io.BytesIO(self.request(result["download"])[1])) as image:
                    self.assertEqual(image.size, dims)
        data, _ = self.tool_request("palette", [blue])
        self.assertEqual(data["swatches"][0][0], "#0000FF")
        data, _ = self.tool_request("compare", [blue, red])
        self.assertEqual(len(data["views"]), 3)
        self.assertIn(["格式", "PNG"], self.tool_request("inspect", [blue])[0]["facts"])
        buf = io.BytesIO()
        Image.new("RGB", (4, 6), "red").save(buf, format="GIF", save_all=True, duration=80,
            append_images=[Image.new("RGB", (4, 6), "green")])
        for tool, files, expected in [("frames", [buf.getvalue()], 3), ("convertPictures", [blue, red], 2),
                                       ("split", [blue], 2)]:
            result, _ = self.tool_request(tool, files)
            with zipfile.ZipFile(io.BytesIO(self.request(result["download"])[1])) as archive:
                self.assertEqual(len(archive.namelist()), expected)
                self.assertIsNone(archive.testzip())
        self.tool_request("crop", [red], x=200, fails=True)
        self.tool_request("split", [red], columns=20, rows=100, fails=True)
        self.tool_request("palette", [b"no image"], fails=True)

    def test_workshop_reports_and_permissions(self):
        from src.importer import generate_thumbnail, compute_phash
        ids = []
        for number in [3, 1]:
            path = paths.MEDIA_DIR / f"sample{number}.png"
            Image.new("RGB", (64, 45), "blue").save(path)
            blob = path.read_bytes()
            mid = self.db.insert_media(path.name, paths.to_rel(path), path.name, "image", len(blob),
                                       64, 45, phash=compute_phash(path))
            generate_thumbnail(path, "image", mid)
            ids.append(mid)
        group = self.db.create_group("图片示例", ids)
        self.db.record_capture_members("example", 3, [(1, ids[0]), (3, ids[1])])
        self.assertEqual(self.request("/api/tools/picker?tool=lookup&q=sample")[1]["total"], 2)
        self.assertEqual(self.tool_request("statistics")[0]["stats"]["totals"][0], 2)
        for tool, files, options in [("colors", [], {"color":"#0000ff"}), ("lookup", [blob], {}),
                                     ("audit", [], {}), ("gaps", [], {})]:
            with self.subTest(tool=tool):
                data, tid = self.tool_request(tool, files, **options)
                self.assertEqual(data["count"], 2, data)
                results = self.request("/api/tools/page?id=" + tid)[1]["items"]
                self.assertEqual(len(results), 2)
                if tool == "gaps":
                    self.assertEqual(results[0]["id"], group)
                    self.assertIn("缺第 2", results[0]["reason"])
                    self.assertIn("顺序", results[1]["reason"])
        data, _ = self.tool_request("packageMedia", ids, folder="group", metadata="yes")
        with zipfile.ZipFile(io.BytesIO(self.request(data["download"])[1])) as archive:
            self.assertEqual(archive.read("图片示例/001.png"), blob)
            self.assertEqual(json.loads(archive.read("图片示例/001.png.json"))["标签"], [])
        self.assertEqual(self.db.get_media(ids[0])["group_id"], group)
        self.assertEqual(self.request("/api/tools/run", b"******", {"X-Library-Token": "x"})[0], 403)
        for invalid in [b"", b"\x00\x00\xff\xff{}", b"\0\0\0\2{}"]:
            self.assertEqual(self.request("/api/tools/run", invalid)[0], 400)
        for args in [["../invalid"], [{"bytes": 55}], [group], [ids[0], ids[1]]]:
            body = json.dumps(dict(tool="lookup", inputs=args)).encode()
            self.assertEqual(self.request("/api/tools/run", len(body).to_bytes(4,"big")+body)[0], 400)
        self.assertFalse(list(self.service.root.glob("input-*")))

    @unittest.skipUnless(paths.find_tool("ffmpeg") and paths.find_tool("ffprobe"), "requires FFmpeg and ffprobe")
    def test_workshop_av_outputs(self):
        import subprocess
        path = paths.MEDIA_DIR / "tool-av.mp4"
        subprocess.run([paths.find_tool("ffmpeg"), "-v", "error", "-y", "-f", "lavfi", "-i",
                        "testsrc2=s=160x90:r=20:d=2", "-f", "lavfi", "-i", "sine=duration=2",
                        "-c:v", "libx264", "-c:a", "aac", str(path)], check=True)
        data = path.read_bytes()
        mid = self.db.insert_media(path.name, paths.to_rel(path), path.name, "video", len(data))
        self.assertTrue(self.tool_request("inspect", [mid])[0]["facts"])
        for tool, signature in [("soundClip", b"RIFF"), ("videoClip", b"ftyp"), ("makeGif", b"GIF"), ("sheet", b"\xff\xd8")]:
            with self.subTest(tool=tool):
                result, _ = self.tool_request(tool, [data], seconds=1, start=.4, fade=.2, rows=1, columns=2, sample=True)
                content = self.request(result["download"])[1]
                self.assertIn(signature, content[:16])
                self.assertGreater(len(content), 512)
                if tool == 'videoClip' and result.get("sample"):
                    self.assertIn(b"webm", self.request(result["sample"])[1][:100])
        self.assertEqual(self.tool_request("videoMatch", [mid, data])[0]["pairs"], [[1, 2, 5]])
        self.tool_request("videoClip", [mid], start=4, fails=True)
        self.assertEqual(data, path.read_bytes())

    def media(self, label="fixture", content=b"0123456789"):
        target = paths.MEDIA_DIR / (label + ".png")
        target.write_bytes(content)
        return self.db.insert_media(target.name, paths.to_rel(target), target.name, "image", len(content), 100, 70)

    @unittest.skipUnless(paths.find_tool("ffmpeg"), "requires FFmpeg")
    def test_source_clip_is_bounded_local_audio_and_requires_library_access(self):
        route = "/api/source-clip"
        target = paths.MEDIA_DIR / "source-sound.wav"
        with wave.open(str(target), "wb") as sound:
            sound.setparams((1, 2, 22050, 0, "NONE", "not compressed"))
            sound.writeframes(b"\x00\x00" * 22050 + b"\x11\x22" * (22050 * 23))
        original = target.read_bytes()
        mid = self.db.insert_media(target.name, paths.to_rel(target), "private.wav", "audio", len(original))
        body = {"id": mid, "start": 1.5}
        self.assertEqual(self.request(route, body, {"X-Library-Token": ""})[0], 403)
        for start, length in [(1.5, 20), (23, 1)]:
            status, data, headers = self.request(route, {"id": mid, "start": start})
            self.assertEqual(status, 200, str(data)[:120])
            self.assertEqual(headers["Content-Type"], "audio/wav")
            self.assertIn("no-store", headers["Cache-Control"])
            with wave.open(io.BytesIO(data)) as clip:
                self.assertEqual(clip.getparams()[:4], (1, 2, 22050, 22050 * length))
                self.assertEqual(clip.readframes(1), b"\x11\x22")
        for start in (-1, 30, "3", None, True, 2**31):
            self.assertEqual(self.request(route, {"id": mid, "start": start})[0], 400)
        self.assertEqual(self.request(route, {"id": self.media("source-image"), "start": 0})[0], 404)
        self.assertEqual(self.request(route, {"id": str(target), "start": 0})[0], 400)
        with patch("src.web.playback.paths.find_tool", return_value=None):
            self.assertEqual(self.request(route, body)[0], 400)
        self.assertEqual(target.read_bytes(), original)

    def test_reveal_file_uses_library_path_and_checks_request(self):
        route = "/api/reveal-file"
        mid = self.media("海角灯塔, 夕阳")
        group = self.db.create_group("照片", [mid])
        target = paths.from_rel(self.db.get_media(mid)["rel_path"])
        self.assertEqual(target.name, "海角灯塔, 夕阳.png")
        self.assertTrue(target.is_file())
        with patch("src.web.server.reveal_file") as reveal:
            self.assertEqual(self.request(route)[0], 404)
            self.assertEqual(self.request(route, {"id": mid}, {"X-Library-Token": ""})[0], 403)
            self.assertEqual(self.request(route, {"id": mid}, {"Origin": "https://example.invalid"})[0], 403)
            self.assertEqual(self.request(route, {"id": True})[0], 400)
            self.assertEqual(self.request(route, {"id": mid + group + 1})[0], 404)
            reveal.assert_not_called()
            self.post(route, {"id": mid, "path": "../elsewhere.png"})
            reveal.assert_called_once_with(target.resolve())
            reveal.reset_mock()
            target.unlink()
            status, body, _ = self.request(route, {"id": mid})
            self.assertEqual(status, 404)
            self.assertIn("请重新检索路径", body["error"])
            outside = paths.DATA_DIR / "outside.png"
            outside.write_bytes(b"fixture")
            other = self.db.insert_media(outside.name, paths.to_rel(outside), outside.name, "image", 7)
            self.assertEqual(self.request(route, {"id": other})[0], 403)
            reveal.assert_not_called()

    def test_reveal_file_opens_registered_group_directory(self):
        route = "/api/reveal-file"
        mid = self.media("组成员")
        group = self.db.create_group("灯塔照片", [mid])
        relative = self.db.group_folder_relative(group)
        directory = paths.from_rel(relative)
        self.assertTrue((directory / "组成员.png").is_file())
        with patch("src.web.server.open_folder") as open_directory, patch("src.web.server.reveal_file") as reveal:
            with patch.object(self.db, "group_folder_relative", return_value=None):
                status, body, _ = self.request(route, {"id": group})
                self.assertEqual(status, 404)
                self.assertIn("尚未找到组文件夹", body["error"])
            with patch.object(self.db, "group_folder_relative", return_value="media/缺失的组"):
                status, body, _ = self.request(route, {"id": group})
                self.assertEqual(status, 404)
                self.assertIn("组文件夹不在原位置", body["error"])
            with patch.object(self.db, "group_folder_relative", return_value="media"):
                self.assertEqual(self.request(route, {"id": group})[0], 403)
            open_directory.assert_not_called()
            self.post(route, {"id": group, "path": "media/另一个目录"})
            open_directory.assert_called_once_with(directory.resolve())
            reveal.assert_not_called()

    def test_combined_search_counts_pages_scopes_and_explicit_sort(self):
        from src.searcher import SearchSpec
        tag = self.db.save_web_tag("景物", aliases=["自然"])
        mids = [self.media(f"work-{n:03}") for n in range(146)]
        self.db.add_tags_to_medias(mids, [tag])
        self.db.save_editor([dict(id=mids[0], alias="work"), dict(id=mids[1], notes="排除")])
        spec = SearchSpec(keyword="work 自然 -排除")
        for sort in ("newest", "name"):
            for offset in (0, 60, 120, 360):
                reference = self.db.web_media(spec, offset, 60, sort, search_metadata=True)
                page, count = self.db.web_library_page(spec, offset, 60, sort)
                roam = self.db.roam_page(SearchSpec(), spec, offset, sort, "", False, None)
                self.assertEqual(count, 145)
                self.assertEqual(roam["total"], count)
                for actual in (page, roam["items"]):
                    self.assertEqual([r["id"] for r in actual], [r["id"] for r in reference])
                    self.assertTrue(all("hit_count" not in r for r in actual))
        scope = SearchSpec(keyword="work-00")
        narrow = self.db.roam_page(scope, spec, 0, "", "", False, None)
        self.assertEqual(narrow["total"], 9)
        self.assertEqual(narrow["items"][0]["id"], mids[0])
        with patch.object(self.db, "_combined_page", side_effect=AssertionError("single term or timeline")):
            self.assertEqual(self.db.web_library_page(SearchSpec(keyword="自然"),0,60,"newest")[1],146)
            self.assertEqual(self.db.roam_page(SearchSpec(),spec,0,"newest","",True,None)["total"],145)

    def test_tag_spelling_search_in_library_roam_and_picker(self):
        from src.searcher import SearchSpec
        db = self.db
        names = ["博丽灵梦", "宝可梦", "look_outside", "white_background", "东方Project", "Sky Blue-Hair",
                 "黑长直", "重庆", "音乐", "a_day_off", "BlueSkyClouds"]
        mids = [self.media(f"f{i}") for i in range(len(names))]
        tags = [db.save_web_tag(name) for name in names]
        for mid, tid in zip(mids, tags):
            db.add_tags_to_medias([mid], [tid])
        db.save_web_tag(names[0], tags[0], aliases=["Hakurei Reimu", "乐园巫女"])
        # The same words in a title or publisher must not acquire tag search keys.
        db.save_editor([dict(id=mids[-1], alias="博丽灵梦")])
        db.add_authors_to_medias([mids[-1]], [db.get_or_create_author("宝可梦")])

        def search(keyword, **filters):
            spec = dict(keyword=keyword, **filters)
            status, result, _ = self.request("/api/media?" + urlencode({"spec": json.dumps(spec)}))
            self.assertEqual(status, 200, result)
            roam = db.roam_page(SearchSpec(), SearchSpec(**spec), 0, "newest", "", False, None)
            self.assertEqual(result["total"], roam["total"])
            self.assertEqual([(r["id"], r.get("search_match")) for r in result["items"]],
                             [(r["id"], r.get("search_match")) for r in roam["items"]])
            return result["items"]

        for keyword, index in (("bllm", 0), ("Bll", 0), ("bolilingmeng", 0), ("BKM", 1),
                               ("baokemeng", 1), ("wb", 3), ("dfp", 4), ("sbh", 5),
                               ("hcz", 6), ("chongqing", 7), ("yinyue", 8), ("ado", 9), ("bsc", 10)):
            with self.subTest(keyword=keyword):
                rows = search(keyword)
                self.assertEqual([r["id"] for r in rows], [mids[index]])
                hit = rows[0]["search_match"]
                self.assertEqual(hit["field"], "tag")
                self.assertEqual(hit["before"] + hit["match"] + hit["after"], names[index])
        # Keep literal substrings like the "lo" in Clouds alongside word initials.
        self.assertCountEqual([r["id"] for r in search("lo")], [mids[2], mids[10]])
        self.assertIn(mids[8], [r["id"] for r in search("yy")])
        for keyword, name in (("HR", "Hakurei Reimu"), ("lywn", "乐园巫女")):
            hit = search(keyword)[0]["search_match"]
            self.assertEqual((hit["field"], hit["match"]), ("tag_alias", name))
        self.assertFalse(search("bllm", exclude_tag_ids=[tags[0]]))
        self.assertFalse(search("bl%m"))
        self.assertFalse(search("w_b"))
        self.assertFalse(search("bllm -hr"))
        self.assertFalse(search("bllmhr"))
        self.assertEqual([x["id"] for x in search("bllm hr")], [mids[0]])
        # A literal spelling remains a separate label and keeps exact-match priority.
        literal = db.save_web_tag("bllm")
        self.assertNotEqual(literal, tags[0])
        db.add_tags_to_medias([mids[2]], [literal])
        self.assertEqual([x["id"] for x in search("bllm")], [mids[2], mids[0]])
        db.save_web_tag("改名", literal)
        self.assertEqual([x["id"] for x in search("bllm")], [mids[0]])
        db.add_tags_to_medias([mids[0]], [db.add_tag("bllm_example")])
        self.assertEqual(search("bllm")[0]["search_match"]["match"], "bllm")
        group = db.create_group("group", mids[:2])
        self.assertEqual([x["id"] for x in search("bllm bkm")], [group])
        self.assertFalse(search("bllm -bkm"))
        self.assertEqual([r["id"] for r in db.tool_picker(["image"], "bkm", 0)["items"]], [mids[1]])

    def test_word_search_unifies_tags_authors_exclusions_and_exact_order(self):
        from src.searcher import SearchSpec
        tag = self.db.save_web_tag("海边", aliases=["seaside", "shore_line"])
        artist = self.db.get_or_create_author("Frame Studio")
        self.db.save_author_editor(dict(id=artist, name="Frame Studio", aliases=["西岸画室"],
                                        introduction="", links=[], platforms=[]))
        mid = self.media("bright")
        other = self.media("subseasides")
        self.db.add_tags_to_medias([mid], [tag])
        self.db.add_authors_to_medias([mid], [artist])
        self.db.save_editor([{"id":mid, "notes":"夏日 帆船"}, {"id":other, "notes":"夜景"}])

        def search(keyword):
            spec = SearchSpec(keyword=keyword)
            library, total = self.db.web_library_page(spec, 0, 60, "newest")
            roam = self.db.roam_page(SearchSpec(), spec, 0, "newest", "", False, None)
            self.assertEqual(total, roam["total"])
            self.assertEqual([(r["id"], r["search_match"]) for r in library],
                             [(r["id"], r.get("search_match")) for r in roam["items"]])
            return library

        self.assertEqual([x["id"] for x in search("seaside")], [mid, other])
        for keyword, field in [('seaside 西岸 -夜景', 'tag_alias'), ('Frame 海边', 'author'),
                               ('西岸 帆船', 'author_alias'), ('海边 -夜景', 'tag')]:
            rows = search(keyword)
            self.assertEqual([(r["id"], r["search_match"]["field"]) for r in rows], [(mid, field)])
        self.assertFalse(search('shore%line'))
        self.assertFalse(search('"海边 帆船"'))
        self.assertEqual([r["id"] for r in search('-西岸')], [other])
        self.assertEqual(search('"Frame Studio" -subseasides')[0]["id"], mid)
        group = self.db.create_group("travel", [mid, other])
        self.assertEqual(search("travel seaside")[0]["id"], group)
        self.assertFalse(search("travel -夜景"))
        self.assertFalse(search("seaside -西岸"))
        self.assertFalse(search("-夜景"))

    def test_media_content_search_matches_metadata_and_folded_members(self):
        photo = self.media("coast")
        first = self.media("page-one")
        second = self.media("page-two")
        group = self.db.create_group("Travel pages", [second, first])
        unrelated = self.media("NightXrain")
        url = "https://example.invalid/posts/shore?id=18"
        self.db.save_editor([
            {"id": photo, "alias": "Winter coast", "description": "作品拍摄于北海",
             "notes": "前文" * 45 + "留作雨夜场景参考", "links": [{"url": url, "alias": "原帖存档"}]},
            {"id": first, "notes": "Night_rain first detail"},
            {"id": second, "alias": "第二页", "description": "Night_rain second detail"},
            {"id": unrelated, "notes": "未选入"},
        ])

        def search(keyword, offset=0, **filters):
            query = urlencode({"spec": json.dumps(dict(keyword=keyword, **filters)), "offset": offset})
            status, data, _ = self.request("/api/media?" + query)
            self.assertEqual(status, 200, data)
            return data

        for keyword, field, match in (
            ("冬天", None, None),
            ("雨夜", "notes", "雨夜"),
            ("北海", "description", "北海"),
            (url, "url", url),
            ("原帖存档", "link_alias", "原帖存档"),
            ("winter", "alias", "Winter"),
            ("coast.png", "original_name", "coast.png"),
        ):
            with self.subTest(keyword=keyword):
                result = search(keyword)
                if field is None:
                    self.assertEqual((result["total"], result["items"]), (0, []))
                    continue
                self.assertEqual((result["total"], len(result["items"])), (1, 1))
                row = result["items"][0]
                self.assertEqual(row["id"], photo)
                hit = row["search_match"]
                self.assertEqual((hit["field"], hit["match"], hit["member"]), (field, match, None))
                if field == "notes":
                    self.assertTrue(hit["before"].startswith("…"))
                    self.assertIn("场景参考", hit["after"])

        result = search("night_rain", media_type="image")
        self.assertEqual((result["total"], [row["id"] for row in result["items"]]), (1, [group]))
        hit = result["items"][0]["search_match"]
        self.assertEqual((hit["field"], hit["match"], hit["member"]), ("description", "Night_rain", "第二页"))
        page = search("night_rain", offset=60)
        self.assertEqual((page["total"], page["items"]), (1, []))
        self.assertEqual(search("night%rain")["total"], 0)
        self.db.save_editor([{"id": photo, "notes": ""}])
        self.assertEqual(search("雨夜")["total"], 0)
        self.assertNotIn("search_match", search("")["items"][0])

    def task(self, tid):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            row = next(t for t in self.service.get("/api/tasks", {})["items"] if t["id"] == tid)
            if row["status"] not in ("queued", "running"):
                return row
            time.sleep(.01)
        self.fail("task timeout")

    @unittest.skipUnless(paths.find_tool("ffmpeg") and paths.find_tool("ffprobe"),
                         "Optional ffmpeg and ffprobe are unavailable")
    def test_extract_audio_from_mp4_animation(self):
        import subprocess
        target = paths.MEDIA_DIR / "capture-animation.mp4"
        subprocess.run([paths.find_tool("ffmpeg"), "-v", "error", "-y", "-f", "lavfi",
                        "-i", "color=size=32x24:duration=0.3", "-f", "lavfi",
                        "-i", "sine=duration=0.3", "-c:v", "libx264", "-c:a", "aac",
                        str(target)], check=True, timeout=15)
        mid = self.db.insert_media(target.name, paths.to_rel(target), target.name,
                                   "animation", target.stat().st_size)
        for fmt, codec in (("mp3", "mp3"), ("wav", "pcm_s16le"), ("flac", "flac")):
            with self.subTest(format=fmt):
                tid = self.post("/api/convert", {"id": mid, "format": fmt})["task_id"]
                task = self.task(tid)
                self.assertEqual(task["status"], "completed", task["message"])
                status, content, _ = self.request(task["result"]["download"])
                self.assertEqual(status, 200)
                probe = subprocess.run([paths.find_tool("ffprobe"), "-v", "error", "-show_entries",
                                        "stream=codec_name", "-of", "csv=p=0", "-i", "pipe:0"],
                                       input=content, capture_output=True, check=True, timeout=10)
                self.assertEqual(probe.stdout.decode().strip(), codec)

    def test_paging_filters_and_no_disk_scan(self):
        aid = self.db.get_or_create_author("Fixture Author")
        for i in range(125):
            mid = self.db.insert_media(f"{i}.png", f"media/{i}.png", f"item {i:03}.png", "image", i)
            if i < 3:
                self.db.add_authors_to_medias([mid], [aid])
        with patch.object(self.db, "_disk_files", side_effect=AssertionError("unexpected scan")):
            status, data, _ = self.request("/api/media")
            self.assertEqual((status, data["total"], len(data["items"])), (200, 125, 60))
            self.assertEqual(len(self.request("/api/media?offset=120")[1]["items"]), 5)
            query = urlencode({"spec": json.dumps({"author_id": aid}), "sort": "name"})
            rows = self.request("/api/media?" + query)[1]["items"]
            self.assertEqual(len(rows), 3)
            self.assertEqual(rows[0]["original_name"], "item 000.png")
            self.assertEqual(rows[0]["authors"][0]["id"], aid)

    def test_lossy_storage_requires_explicit_confirmation(self):
        from src import settings
        previous = dict(settings.load())
        self.addCleanup(settings.save, previous)
        self.post("/api/settings", {"media_lossy_enabled": False})
        for changes in ({"media_lossy_enabled": True}, {"media_lossy_enabled": True, "lossy_confirmed": 1},
                        {"media_lossy_enabled": "true", "lossy_confirmed": True}):
            self.assertEqual(self.request("/api/settings", changes)[0], 400)
            self.assertFalse(settings.get("media_lossy_enabled"))
        saved = self.post("/api/settings", {"media_lossy_enabled": True, "lossy_confirmed": True})
        self.assertTrue(saved["media_lossy_enabled"])
        self.assertNotIn("lossy_confirmed", saved)
        self.assertTrue(settings.load(force=True)["media_lossy_enabled"])
        self.post("/api/settings", {"media_lossy_enabled": False})
        self.assertEqual(self.request("/api/settings", {"media_lossy_enabled": True})[0], 400)

    def test_roaming_trigger_and_animation_settings(self):
        from src import settings
        self.addCleanup(settings.save, dict(settings.load()))
        self.post("/api/settings", {"roam_trigger": "visible", "roam_animation": False})
        for changes in ({"roam_trigger": "always", "roam_animation": True},
                        {"roam_trigger": "hover", "roam_animation": "true"}):
            self.assertEqual(self.request("/api/settings", changes)[0], 400)
        saved = settings.load(force=True)
        self.assertEqual(saved["roam_trigger"], "visible")
        self.assertFalse(saved["roam_animation"])
        saved = self.post("/api/settings", {"roam_trigger": "hover", "roam_animation": True})
        self.assertEqual(saved["roam_trigger"], "hover")
        self.assertTrue(saved["roam_animation"])

    def test_roam_discovery_coverage_preferences_and_visibility(self):
        route = "/api/roam/discover"
        def batch(mode, **options):
            return [r["id"] for r in self.post(route, dict(mode=mode, seed=13, **options))["items"]]

        ids = [self.db.insert_media(f"harbour{x}.png", f"media/harbour{x}.png", f"harbour{x}.png",
                                    "image", imported_at=f"201{x//120}-{x//10%12+1:02}-05T10:12:00")
               for x in range(240)]
        old = self.service.roam_overview(13, [], True)["older"]
        self.assertEqual(len({r["imported_at"][:7] for r in old}), 5)
        self.assertTrue(any(r["id"] not in ids[:160] for seed in range(1, 8)
                            for r in self.service.roam_overview(seed, [], True)["older"]))
        first = batch("time")
        self.assertEqual(len({ids.index(mid)//10 for mid in first}), 12)
        self.assertFalse(set(first).intersection(batch("time", previous=first)))
        recent = ids[:20]
        self.assertFalse(set(recent).intersection(batch("forgotten", history=recent)))
        self.db.set_missing(ids[-1:])
        self.db.create_group("empty", [])
        self.db.add_tags_to_medias(ids[:3], [self.db.get_or_create_tag("seafarer")])
        for n in (0,3):
            self.db.update_media_meta(ids[n], 80, 120, None, f"{n:016x}")
        self.assertEqual(set(batch("similar", anchor=ids[0])), set(ids[1:4]))
        self.assertEqual(set(batch("random", filters={"keyword":"seafarer"})),set(ids[:3]))
        self.assertNotIn(ids[-1], batch("random", scope={"keyword":"harbour239"}))
        self.assertFalse(batch("random", filters={"media_type":"group"}))
        self.assertTrue(set(batch("surprise", history=ids[:1])).isdisjoint(ids[:3]))
        self.assertTrue(set(batch("mix", history=ids[:1], explore=0)).intersection(ids[:3]))
        with patch.object(self.db,"now_iso",return_value="2026-05-07T01:00:00"):
            today = self.db.insert_media("may.png","media/may.png","may.png","image",imported_at="2020-05-07")
            anniversary=batch("anniversary")
            self.assertEqual(anniversary[0],today)
            self.assertTrue(all(self.db.get_media(mid)["imported_at"][5:7]=="05" for mid in anniversary))
        for invalid in ({"mode":"unknown"},{"mode":"similar"},{"history":[False]},{"history":ids*2},
                        {"previous":[-1]}, {"explore":101}, {"anchor":2**63,"mode":"similar"}):
            self.assertEqual(self.request(route,invalid)[0],400)

    def test_roam_long_history_preserves_first_positions_and_limits(self):
        records = [self.media(f"roam-index-{n}") for n in range(380)]
        self.db.add_tags_to_medias(records[:320], [self.db.get_or_create_tag("航海")])
        self.db.add_authors_to_medias(records[::2], [self.db.add_author("海员")])
        def picks(mode, **kwargs):
            result = self.post("/api/roam/discover", dict(mode=mode, seed=173, **kwargs))["items"]
            self.assertEqual(len({r["id"] for r in result}), min(12, len(result)))
            self.assertTrue(result)
            return result
        recent = records[:300]
        previous = records[300:360]
        for mode in ("forgotten", "surprise", "mix", "time"):
            options = dict(history=recent, previous=previous)
            rows = picks(mode, **options)
            self.assertEqual(len(rows), 12)
            self.assertEqual(rows, picks(mode, **options))
            self.assertTrue(set(previous).isdisjoint(r["id"] for r in rows))
            if mode == "forgotten":
                self.assertTrue(set(recent).isdisjoint(r["id"] for r in rows))
            if mode in ("mix", "surprise"):
                for row in rows:
                    idx = records.index(row["id"])
                    self.assertEqual(row["affinity"], int(idx < 320) + 2 * int(idx % 2 == 0))
        self.db.add_tags_to_medias(records[:4], [self.db.get_or_create_tag("小组")])
        order = picks("forgotten", history=[records[0], *records[1:4], records[0]], filters={"keyword":"小组"})
        self.assertEqual([r["id"] for r in order], records[:4][::-1])

    def test_roam_recommendations_are_bounded_distinct_and_explained(self):
        recent = self.media("favorite")
        matching = self.media("shared-tag")
        missing = self.media("missing")
        old = [self.media(f"old-{i}") for i in range(12)]
        with self.db.conn:
            self.db.conn.executemany("UPDATE media SET imported_at = '2016-01-01' WHERE id = ?", [(mid,) for mid in old])
        tag = self.db.get_or_create_tag("海边")
        self.db.add_tags_to_medias([recent, matching, missing], [tag])
        self.db.set_missing([missing])
        self.post("/api/annotations", {"ids": [recent], "favorite": True})
        self.db.create_group("空组", [])
        author = self.db.get_or_create_author("海岸作者")
        self.db.get_or_create_author("没有作品的作者")
        self.db.add_authors_to_medias([matching], [author])
        self.db.save_collection("标签合集", {"tag_ids": [tag]})
        cid = self.db.list_collections()[0]["id"]

        status, overview, _ = self.request("/api/roam?seed=1")
        self.assertEqual(status, 200, overview)
        self.assertEqual({row["id"] for row in overview["recent"]}, {recent, matching})
        first = [row["id"] for row in overview["older"]]
        self.assertEqual(len(first), 5)
        self.assertLessEqual(set(first), set(old))
        related = overview["related"]
        self.assertEqual([row["id"] for row in related], [matching])
        self.assertEqual((related[0]["reason"], related[0]["anchor_name"]), ("海边", "favorite.png"))
        self.assertEqual([row["id"] for row in overview["authors"]], [author])
        query = urlencode(dict(seed=2, previous=",".join(map(str, first)), section="older"))
        status, shuffled, _ = self.request("/api/roam?" + query)
        self.assertEqual(status, 200, shuffled)
        self.assertEqual(set(shuffled), {"older"})
        self.assertEqual(len(shuffled["older"]), 5)
        self.assertTrue(set(first).isdisjoint(row["id"] for row in shuffled["older"]))
        status, covers, _ = self.request(f"/api/roam/themes?tags={tag}&collections={cid}")
        self.assertEqual(status, 200, covers)
        self.assertEqual(set(covers), {f"tag:{tag}", f"collection:{cid}"})
        self.assertTrue(all(mid in (recent, matching) for mid in covers.values()))

    def test_roam_page_scopes_counts_months_and_seeded_order(self):
        ids = [self.media(f"scope-{i}") for i in range(68)]
        tag = self.db.get_or_create_tag("永久_标签")
        self.db.add_tags_to_medias(ids[:3], [tag])
        self.post("/api/annotations", {"ids": [ids[0],ids[-1]], "favorite": True})
        with self.db.conn:
            self.db.conn.executemany("UPDATE media SET imported_at=? WHERE id=?",
                                     [("2001-02-01",ids[0]),("2000-02-02",ids[1]),("",ids[2])])
        def read(scope=None, filters=None, **params):
            query = urlencode(dict(scope=json.dumps(scope or {}), filters=json.dumps(filters or {}), **params))
            status, data, _ = self.request("/api/roam/items?" + query)
            self.assertEqual(status, 200, data)
            return data
        with self.db.conn:
            self.db.conn.execute("UPDATE media SET file_name='physical-unique.png' WHERE id=?", (ids[1],))
        self.assertEqual(read(filters={"keyword":"physical-unique"})["items"][0]["id"],ids[1])
        scope = {"tag_ids":[tag]}
        data = read(scope, {"collection":"favorites", "keyword":"久_标"})
        self.assertEqual([r["id"] for r in data["items"]], [ids[0]])
        self.assertEqual(read(scope, {"media_type":"video"})["total"],0)
        timeline = read(scope, timeline=1)
        self.assertEqual([row["id"] for row in timeline["items"]], ids[:3])
        self.assertEqual(read(scope, timeline=1, month="2000-02")["total"], 1)
        data = read(scope, timeline=1, month="unknown")
        self.assertEqual([g["month"] for g in data["months"]], ["2001-02","2000-02","unknown"])
        self.assertEqual([r["id"] for r in data["items"]], [ids[2]])
        ordered = lambda **q: [r["id"] for r in read(**q)["items"]]
        page = ordered(seed=1193475061)
        self.assertEqual(page, ordered(seed=1193475061))
        self.assertNotEqual(page, ordered(seed=1957252891))
        self.assertEqual(set(page+ordered(seed=1193475061,offset=60)),set(ids))
        self.assertEqual(len(page),60)
        lead = ",".join(map(str,[ids[2],ids[-1],ids[0],ids[2]]))
        batch = ordered(seed=19,lead=lead)
        self.assertEqual(batch[:3],[ids[2],ids[-1],ids[0]])
        self.assertEqual(set(batch+ordered(seed=19,lead=lead,offset=60)),set(ids))
        self.assertEqual(ordered(scope=scope,seed=19,lead=lead),[ids[2],ids[0],ids[1]])

    def test_roam_group_uses_library_files_for_cover(self):
        first,second,custom = [self.media(name) for name in ("first","second","custom")]
        gid = self.db.create_group("Cover test",[first,second])
        def cover():
            status, row, _ = self.request(f"/api/detail?id={gid}&roam=1")
            self.assertEqual(status,200,row)
            return row["cover"]
        self.assertEqual(cover()["id"],first)
        self.db.set_missing([first])
        self.assertEqual(cover()["id"],second)
        self.db.set_media_cover_ref(gid,custom)
        self.assertEqual(cover()["id"],custom)
        _, result, _ = self.request("/api/roam/items")
        card = next(r for r in result["items"] if r["id"]==gid)
        self.assertEqual(card["cover"]["id"],custom)
        self.db.set_missing([second,custom])
        self.assertIsNone(cover())

    def test_diagnostics_for_http_failures_and_browser_reports(self):
        self.service.diagnostics.clear()
        self.assertEqual(self.request('/bridge/status?key=private-query', method='OPTIONS')[0],403)
        self.assertEqual(self.request('/staged/private-draft/private-media-name')[0],404)
        mid=self.media('diagnostics-fixture')
        self.assertEqual(self.request(f'/media/{mid}',headers={'Range':'bytes=9999-'})[0],416)
        with patch.object(self.service,'get',side_effect=RuntimeError('private-detail')):
            status, failure, _ = self.request('/api/detail?id=private-id')
            self.assertEqual((status, failure['error']), (500, 'private-detail'))
        self.post('/api/logs/event',dict(phase='roam.detail_failed',error='private-detail'))
        self.post('/api/logs/event',dict(phase='ai.batch',completed=2,failed=1,outcome='stopped'))
        for values in (dict(phase='ai.batch',completed=-1,failed=0,outcome='finished'),
                       dict(phase='private-phase')):
            self.assertEqual(self.request('/api/logs/event',values)[0],400)
        log=self.service.diagnostics.snapshot()['text']
        events=[json.loads(line) for line in log.splitlines()]
        rejected={(e['status'],e['route'],e['kind']) for e in events if e['event']=='http.rejected'}
        self.assertTrue({(403,'/bridge/status','OPTIONS'),(404,'/staged','GET'),(416,'/media','GET')} <= rejected)
        failure=next(e for e in events if e['event']=='http.failed')
        self.assertEqual((failure['status'],failure['error_type']),(500,'RuntimeError'))
        self.assertIn('dispatch',failure['trace'])
        self.assertIn('roam.detail_failed',[e['event'] for e in events])
        summary=next(e for e in events if e['event']=='ai.batch')
        self.assertEqual((summary['status'],summary['metrics']),('stopped',dict(completed=2,failed=1)))
        self.assertNotIn('private-',log)

    def test_ai_diagnostics_for_fallback_status_and_optional_model_details(self):
        self.service.diagnostics.clear()
        profile=dict(format='responses',model='private-model',base='http://localhost:11434/v1',key='')
        with patch.object(ai_api,'request',side_effect=[ai_api.ResponsesUnavailable('private-response',405),
                                                        {'choices':[{'message':{'content':'private-answer'}}]}]):
            self.post('/api/ai/test',profile)
        with patch.object(ai_api,'request',side_effect=ai_api.AIConnectionError('private-response',429)):
            self.assertEqual(self.request('/api/ai/test',profile)[0],400)
        with patch.object(self.service.ai_catalogs,'read',return_value=(['private-model'],{})), \
             patch.object(self.service.ai_catalogs,'thinking',side_effect=ai_api.AIConnectionError('private-info',503)):
            result=self.post('/api/ai/models',dict(profile,format='ollama',usage_model='private-model'))
            self.assertTrue(result['notice'])
        log=self.service.diagnostics.snapshot()['text']
        entries={e['event']:e for e in map(json.loads,log.splitlines())}
        self.assertEqual(entries['ai.protocol_fallback']['status'],405)
        self.assertEqual(entries['ai.test_succeeded']['kind'],'responses')
        self.assertEqual(entries['ai.effort_unavailable']['status'],503)
        self.assertEqual(entries['http.rejected']['metrics']['provider_status'],429)
        self.assertNotIn('private-',log)

    def test_http_security_and_upload_paths(self):
        for header in ({"Host": "evil.example"}, {"Origin": "https://evil.example"}, {"Sec-Fetch-Site": "cross-site"}):
            self.assertEqual(self.request("/api/bootstrap", headers=header)[0], 403)
        self.assertEqual(self.request("/api/scan", {}, {"X-Library-Token": "bad"})[0], 403)
        self.assertEqual(self.request("/../db.py")[0], 404)
        mid = self.db.insert_media("escape", "../private.txt", "escape", "other")
        self.assertEqual(self.request(f"/media/{mid}")[0], 400)
        uid = self.post("/api/upload/start", {})["upload_id"]
        for filename in ("../escape.png", "C:/escape.png", "/absolute.png", "dir/../x.png", "CON.png"):
            route = "/api/upload/file?" + urlencode({"id": uid, "name": filename})
            self.assertEqual(self.request(route, b"x")[0], 400)
        self.post("/api/upload/discard", {"upload_id": uid})

    def test_compact_storage_http_download_and_no_second_generation(self):
        from src import importer, settings
        Image.init()
        if "AVIF" not in Image.SAVE:
            self.skipTest("Pillow lacks AVIF")
        self.addCleanup(settings.save, dict(settings.load()))
        src = paths.DATA_DIR / "compact-check.jpg"
        Image.effect_noise((550, 360), 50).convert("RGB").save(src, quality=100)
        mid = importer._import_one(self.db, src, "", "copy")["media_id"]
        policy = {"media_encoding":"compact", "media_quality":"balanced", "encoding_confirmed":True}
        self.assertEqual(self.request("/api/settings", policy)[0], 400)
        self.post("/api/settings", {**policy, "lossy_confirmed":True})
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if self.service.storage.snapshot()["lossy_converted"] == 1:
                break
            time.sleep(.03)
        code, data, headers = self.request(f"/media/{mid}?download=1")
        self.assertEqual(code, 200)
        self.assertEqual(headers["Content-Type"], "image/avif")
        self.assertIn("compact-check.avif", headers["Content-Disposition"])
        with Image.open(io.BytesIO(data)) as decoded:
            self.assertEqual(decoded.format, "AVIF")
        self.assertEqual(self.request(f"/media/{mid}", headers={"Range":"bytes=1-19"})[:2], (206,data[1:20]))
        self.assertEqual(self.request(f"/preview/{mid}")[0], 200)
        self.post("/api/settings", {**policy, "media_quality":"small", "lossy_confirmed":True})
        self.post("/api/storage/retry", {})
        deadline = time.monotonic() + 5
        while self.service.storage.snapshot()["phase"] != "done":
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.03)
        self.assertEqual(self.request(f"/media/{mid}")[1], data)

    def test_confirmed_lossy_storage_download_range_export_and_duplicate(self):
        from src import settings
        self.addCleanup(settings.save, dict(settings.load()))
        self.post("/api/settings", {"media_lossy_enabled": False})
        source = io.BytesIO()
        pixels = random.Random(713).randbytes(512 * 512 * 3)
        Image.frombytes("RGB", (512, 512), pixels).save(source, "JPEG", quality=99, subsampling=0)
        original = source.getvalue()

        def upload():
            uid = self.post("/api/upload/start", {})["upload_id"]
            route = "/api/upload/file?" + urlencode({"id": uid, "name": "lossy-test.jpg"})
            self.assertEqual(self.request(route, original)[0], 200)
            tid = self.post("/api/import", {"upload_id": uid})["task_id"]
            task = self.task(tid)
            self.assertEqual(task["status"], "completed", task)
            return task["result"]

        mid = upload()["imported"][0]
        url = f"/media/{mid}?download=1"
        self.assertEqual(self.request(url)[1], original)
        self.post("/api/settings", {"media_lossy_enabled": True, "lossy_confirmed": True})
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            row = self.db.get_media(mid)
            if row["lossy_size"] and not row["lossy_pending"]:
                break
            time.sleep(.03)
        else:
            self.fail(f"JPEG was not converted: {self.service.storage.snapshot()}")
        self.assertEqual(row["file_size"], len(original))
        stored = self.request(url)[1]
        self.assertLess(len(stored), .9 * len(original))
        with Image.open(io.BytesIO(stored)) as img:
            self.assertEqual((img.format, img.size), ("JPEG", (512, 512)))
        self.assertEqual(self.request(url, headers={"Range":"bytes=10-55"})[:2], (206, stored[10:56]))
        tid = self.post("/api/export", {"kind": "media"})["task_id"]
        download = self.task(tid)["result"]["download"]
        with zipfile.ZipFile(io.BytesIO(self.request(download)[1])) as zf:
            self.assertEqual(zf.read("image/lossy-test.jpg"), stored)
        self.assertEqual(len(upload()["duplicates"]), 1)
        self.post("/api/settings", {"media_lossy_enabled": False})
        self.assertEqual(self.request(url)[1], stored)
        self.assertFalse(self.service.uploads)

    def test_web_server_rejects_desktop_playback_requests(self):
        mid = self.media("web-only")
        with patch.object(self.service.inline_playback, "segment") as convert:
            status, _, _ = self.request("/api/playback", dict(source=f"/media/{mid}", start=0))
            self.assertEqual(status, 403)
            convert.assert_not_called()

    def test_ranges_head_and_thumbnail_cache(self):
        mid = self.media()
        for value, wanted in (("bytes=2-5", b"2345"), ("bytes=7-", b"789"), ("bytes=-3", b"789")):
            status, content, headers = self.request(f"/media/{mid}", headers={"Range": value})
            self.assertEqual((status, content), (206, wanted))
            self.assertIn("Content-Range", headers)
        for value in ("bytes=99-", "bytes=-0", "bytes=7-2", "bytes=a-b", "bytes=0-1,4-6"):
            self.assertEqual(self.request(f"/media/{mid}", headers={"Range": value})[0], 416)
        self.assertEqual(self.request(f"/media/{mid}", method="HEAD")[1], b"")
        self.assertIn("attachment", self.request(f"/media/{mid}?download=1")[2]["Content-Disposition"])
        (paths.THUMBS_DIR / f"{mid}.jpg").write_bytes(b"thumb")
        status, content, headers = self.request(f"/thumb/{mid}")
        self.assertEqual((status, content), (200, b"thumb"))
        self.assertEqual(self.request(f"/thumb/{mid}", headers={"If-None-Match": headers["ETag"]})[0], 304)

    def test_imported_motion_posters_show_the_first_frame(self):
        import subprocess
        from src.importer import import_files
        ffmpeg = paths.find_tool("ffmpeg")
        if not ffmpeg:
            self.skipTest("Video fixture needs ffmpeg")
        for name, kind, length in (("video.mp4", "video", 2), ("loop.mp4", "animation", 1.5),
                                   ("short.mp4", "video", 0.5), ("loop.gif", "animation", 0),
                                   ("loop.webp", "animation", 0)):
            source = self.service.root / name
            if source.suffix == ".mp4":
                subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i",
                                f"color=red:s=32x24:r=4:d={length},drawbox=color=blue:t=fill:enable='gte(n,1)'",
                                "-c:v", "libx264", "-pix_fmt", "yuv420p", str(source)], check=True, timeout=20)
            else:
                red, blue = (Image.new("RGB", (32, 24), c) for c in ("red", "blue"))
                red.save(source, save_all=True, append_images=[blue], duration=[250, 1250], loop=0)
            result = import_files(self.db, [source], animation_files=[source] if kind == "animation" else [])
            mid, = result["imported"]
            self.assertEqual(self.db.get_media(mid)["media_type"], kind)
            for url in (f"/thumb/{mid}", f"/preview/{mid}", f"/preview/{mid}?size=2560"):
                with self.subTest(name=name, url=url):
                    status, content, _ = self.request(url)
                    self.assertEqual(status, 200)
                    with Image.open(io.BytesIO(content)) as poster:
                        r, g, b = poster.convert("RGB").getpixel((1, 1))
                    self.assertGreater(r - max(g, b), 150, (r, g, b))
            if source.suffix == ".mp4":
                sample = self.service.preview_jpeg(source, kind, 896, representative=True)
                with Image.open(io.BytesIO(sample)) as image:
                    r, _, b = image.getpixel((1, 1))
                self.assertTrue(b > r if length > 1 else r > b, (name, r, b))

    def test_batch_edit_undo_and_invalid_reference_rollback(self):
        first, second = self.media("first"), self.media("second")
        revision = self.service.revision
        self.assertEqual(self.post("/api/undo", {}), {"applied": False})
        self.assertEqual(self.service.revision, revision)
        tag = self.db.get_or_create_tag("Tag")
        self.db.add_tags_to_medias([first], [tag], auto=True)
        selection = self.post("/api/selection", {"ids": [first, second]})
        self.assertEqual(selection["tags"][str(tag)], 1)
        self.post("/api/annotations", {"ids": [first, second], "add_tags": [tag], "favorite": True})
        self.assertEqual(self.db.annotation_snapshot([first])[first]["tags"], [(tag, 0)])
        self.assertEqual(self.post("/api/undo", {}), {"applied": True})
        self.assertEqual(self.db.annotation_snapshot([first])[first]["tags"], [(tag, 1)])
        self.assertFalse(self.db.get_tag_ids_for_media(second))
        self.assertEqual(self.post("/api/redo", {}), {"applied": True})
        self.assertEqual(self.request("/api/annotations", {"ids": [first], "add_tags": [999], "notes": "bad"})[0], 400)
        self.assertEqual(self.db.get_media(first)["notes"], "")

    def test_group_order_history_and_restore(self):
        mids = [self.media(f"group-{i}") for i in range(3)]
        gid = self.post("/api/group", {"name": "Set", "ids": mids})["id"]
        folder = paths.from_rel(self.db.get_media(mids[0])['rel_path']).parent
        self.assertEqual(self.request(f'/api/detail?id={gid}')[1]['disk_folder'], 'data/' + paths.to_rel(folder))
        self.post("/api/group/member", {"id": gid, "member_id": mids[2], "direction": -1})
        self.assertEqual(self.db.get_group_media_ids(gid), [mids[0], mids[2], mids[1]])
        self.post("/api/undo", {})
        self.assertEqual(self.db.get_group_media_ids(gid), mids)
        self.post("/api/undo", {})
        self.assertIsNone(self.db.get_media(gid))
        self.assertTrue((paths.MEDIA_DIR / "image/group-0.png").is_file())
        self.post("/api/redo", {})
        self.assertEqual(self.db.get_group_media_ids(gid), mids)
        self.assertEqual(self.request("/api/group", {"name": "Nested", "ids": [gid]})[0], 400)
        self.post("/api/remove", {"ids": [mids[0]], "trash": False})
        self.assertTrue((folder / "group-0.png").is_file())
        archive = self.request("/api/archives")[1]["items"][0]
        self.post("/api/restore", {"id": archive["id"]})
        self.assertEqual(self.db.get_group_media_ids(gid), mids)

    def test_absent_records_exclude_reimports_and_recheck_before_delete(self):
        gone = self.media("archived-entry")
        original = paths.from_rel(self.db.get_media(gone)["rel_path"])
        self.post("/api/remove", {"ids": [gone], "trash": False})
        archive = self.request("/api/archives")[1]["items"][0]["id"]
        active = self.media("record-to-keep")
        missing = self.media("missing-member", b"missing member fixture")
        author = self.db.get_or_create_author("Archived artist")
        self.db.add_authors_to_medias([missing], [author])
        gid = self.db.create_group("Cleanup group", [active, missing])
        source = paths.from_rel(self.db.get_media(missing)["rel_path"])
        content = source.read_bytes()
        source.unlink()
        self.assertEqual(self.task(self.post("/api/scan", {})["task_id"])["status"], "completed")
        route = "/api/settings/absent-records"
        delete = "/api/settings/delete-absent-records"
        selected = {"archive_ids": [archive], "missing_ids": [missing]}
        self.assertEqual({(r["kind"], r["id"]) for r in self.request(route)[1]["items"]},
                         {("archive", archive), ("missing", missing)})
        source.write_bytes(content)
        self.assertEqual(self.request(delete, selected)[0], 400)
        self.assertIsNotNone(self.db.get_media(missing))
        self.assertEqual(self.request("/api/archives")[1]["total"], 1)
        source.unlink()
        self.assertEqual(self.post(delete, selected)["deleted"], 2)
        self.assertEqual(self.request(route)[1]["total"], 0)
        self.assertEqual(self.request("/api/archives")[1]["total"], 0)
        self.assertTrue(original.exists())
        self.assertEqual(self.db.get_group_media_ids(gid), [active])
        self.assertIsNotNone(self.db.get_author(author))
        self.assertEqual(self.db.count_author_usage(author), 0)
        self.assertEqual(self.request(delete, {"archive_ids": [], "missing_ids": [active]})[0], 400)
        # A reimport at a different path has a new ID but the same content fingerprint.
        old = self.db.insert_media("old.png", "media/old.png", "old.png", "image", sha256="a"*64)
        self.post("/api/remove", {"ids": [old], "trash": False})
        stale = self.request(route)[1]["items"][0]["id"]
        self.db.insert_media("new.png", "media/new.png", "new.png", "image", sha256="a"*64)
        self.assertEqual(self.request(route)[1]["total"], 0)
        self.assertEqual(self.request(delete, {"archive_ids": [stale], "missing_ids": []})[0], 400)
        legacy = self.db.insert_media("old-a", "media/old-a", "旧记录", "image", sha256="")
        self.post("/api/remove", {"ids": [legacy], "trash": False})
        self.db.insert_media("old-b", "media/old-b", "另一份旧记录", "image", sha256="")
        self.assertEqual(self.request(route)[1]["total"], 1)
        self.db.insert_media("old-a", "media/old-a", "重新导入", "image")
        self.assertEqual(self.request(route)[1]["total"], 0)

    def test_absent_record_pagination_and_restored_archive(self):
        mids = [self.media(f"cleanup-{i}") for i in range(62)]
        for batch in (mids[:60], mids[60:]):
            self.post("/api/remove", {"ids": batch, "trash": False})
        route = "/api/settings/absent-records"
        first, last = self.request(route)[1], self.request(route + "?offset=60")[1]
        self.assertEqual((first["total"], len(first["items"]), len(last["items"])), (62, 60, 2))
        selected = [row["id"] for row in last["items"]]
        self.post("/api/restore", {"id": selected[-1]})
        delete = "/api/settings/delete-absent-records"
        self.assertEqual(self.request(delete, {"archive_ids": selected, "missing_ids": []})[0], 400)
        self.post(delete, {"archive_ids": selected[:1], "missing_ids": []})
        self.assertEqual(self.request(route + "?offset=60")[1]["offset"], 0)
        self.assertEqual(self.request(route)[1]["total"], 60)

    def test_invalid_group_update_and_failed_remove_keep_history(self):
        first, second, other = [self.media(f"group-validation-{i}") for i in range(3)]
        gid = self.post("/api/group", {"name": "Original", "ids": [first, second]})["id"]
        self.post("/api/annotations", {"ids": [other], "favorite": True})
        self.post("/api/undo", {})
        history = (list(self.service.undo), list(self.service.redo))
        self.assertEqual(self.request("/api/group", {"id": gid, "name": " ", "ids": [other]})[0], 400)
        self.assertEqual(self.db.get_group_media_ids(gid), [first, second])
        self.assertEqual(self.db.get_media(gid)["original_name"], "Original")
        self.assertEqual(self.request("/api/remove", {"ids": [other, gid], "trash": True})[0], 400)
        self.assertIsNotNone(self.db.get_media(other))
        with patch("src.web.server.remove_to_archive", side_effect=OSError("trash failed")):
            self.assertEqual(self.request("/api/remove", {"ids": [other], "trash": True})[0], 500)
        self.assertEqual((self.service.undo, self.service.redo), history)
        self.post("/api/redo", {})
        self.assertTrue(self.db.get_media(other)["favorite"])
        self.post("/api/group", {"id": gid, "name": "Updated", "ids": [other]})
        self.assertEqual(self.db.get_group_media_ids(gid), [other])
        self.assertEqual(self.db.get_media(gid)["original_name"], "Updated")
        delete = self.db.delete_media
        def fail_after_delete(mid):
            delete(mid)
            raise PermissionError("thumbnail in use")
        with patch.object(self.db, "delete_media", side_effect=fail_after_delete):
            self.assertEqual(self.request("/api/remove", {"ids": [other]})[0], 403)
        self.assertIsNone(self.db.get_media(other))
        self.assertEqual((self.service.undo, self.service.redo), ([], []))

    def test_fifty_pending_upload_batches(self):
        batches = [self.post("/api/upload/start", {})["upload_id"] for _ in range(50)]
        status, error, _ = self.request("/api/upload/start", {})
        self.assertEqual(status, 400, error)
        self.assertIn("50", error["error"])
        self.post("/api/upload/discard", {"upload_id": batches[0]})
        replacement = self.post("/api/upload/start", {})["upload_id"]
        self.assertEqual(set(self.service.uploads), {*batches[1:], replacement})

    def test_discard_releases_draft_while_a_preview_file_is_open(self):
        uid = self.post("/api/upload/start", {})["upload_id"]
        folder = self.service.uploads[uid]["root"]
        for name in ("a.png", "b.png"):
            self.service.upload_file(uid, name, io.BytesIO(b"test"), 4)
        with (folder / "b.png").open("rb") as preview:
            self.post("/api/upload/discard", {"upload_id": uid})
            self.assertNotIn(uid, self.service.uploads)
            self.assertEqual(preview.read(), b"test")
            self.post("/api/upload/discard", {"upload_id": uid})
        deadline = time.monotonic() + 5
        while folder.exists() and time.monotonic() < deadline:
            time.sleep(.02)
        self.assertFalse(folder.exists())

    def test_upload_import_preview_dedup_convert_export(self):
        buffer = io.BytesIO()
        Image.new("RGB", (16, 12), "#789abc").save(buffer, "PNG")
        uid = self.post("/api/upload/start", {})["upload_id"]
        for filename in ("[作者=Alice][标签=Nature]/one.png", "[作者=Alice][标签=Nature]/two.png"):
            route = "/api/upload/file?" + urlencode({"id": uid, "name": filename})
            self.assertEqual(self.request(route, buffer.getvalue())[0], 200)
        preview = self.post("/api/upload/preview", {"upload_id": uid})
        self.assertEqual(preview["total"], 2)
        self.assertEqual(preview["folders"][0]["authors"], ["Alice"])
        preview["folders"][0]["authors"] = ["Edited"]
        tid = self.post("/api/import", {"upload_id": uid, "folders": preview["folders"]})["task_id"]
        task = self.task(tid)
        self.assertEqual(task["status"], "completed", task)
        self.assertEqual((len(task["result"]["imported"]), len(task["result"]["duplicates"])), (1, 1))
        mid = task["result"]["imported"][0]
        self.assertEqual(self.db.get_authors_for_media(mid)[0]["name"], "Edited")
        self.assertEqual(self.request(f"/preview/{mid}")[0], 200)
        self.assertNotIn(uid, self.service.uploads)
        tid = self.post("/api/convert", {"id": mid, "format": "webp"})["task_id"]
        converted = self.task(tid)
        self.assertEqual(converted["status"], "completed", converted)
        self.assertEqual(self.request(converted["result"]["download"])[0], 200)
        for kind in ("config", "json", "media"):
            task = self.task(self.post("/api/export", {"kind": kind})["task_id"])
            self.assertEqual(task["status"], "completed", task)
            self.assertEqual(self.request(task["result"]["download"])[0], 200)

    def test_cancel_queue_and_busy_save(self):
        entered, release = threading.Event(), threading.Event()
        def blocked(cancel, progress, tid):
            entered.set()
            release.wait(5)
            return {"cancelled": cancel.is_set()}
        tid = self.service.submit("blocked", blocked)["task_id"]
        try:
            self.assertTrue(entered.wait(2))
            queued = self.service.submit("queued", lambda *args: self.fail("cancelled task ran"))["task_id"]
            self.assertEqual(self.request("/api/settings", {"theme": "dark"})[0], 400)
            self.post("/api/task/cancel", {"id": queued})
            self.post("/api/task/cancel", {"id": tid})
        finally:
            release.set()
        self.assertEqual(self.task(tid)["status"], "cancelled")
        self.assertEqual(self.task(queued)["status"], "cancelled")

    def test_management_and_saved_filters(self):
        aid = self.post("/api/manage", {"kind": "author", "name": "Alice", "introduction": "Hello", "platforms": ["Pixiv"]})["id"]
        self.assertEqual(self.request(f"/api/author-profile?id={aid}")[1]["platforms"][0]["name"], "Pixiv")
        self.assertEqual(self.post("/api/manage", {"kind": "author", "name": "ALICE"})["id"], aid)
        self.assertEqual(self.db.get_author(aid)["introduction"], "Hello")
        self.post("/api/collection", {"name": "Saved", "spec": {"author_id": aid}})
        row = self.request("/api/bootstrap")[1]["collections"][0]
        self.assertEqual(json.loads(row["spec"])["author_id"], aid)
        self.post("/api/collection", {"id": row["id"], "delete": True})
        self.assertFalse(self.db.list_collections())

    def test_retry_failed_import_keeps_only_remaining_inputs(self):
        uid = self.post("/api/upload/start", {})["upload_id"]
        route = "/api/upload/file?" + urlencode({"id": uid, "name": "retry.png"})
        buffer = io.BytesIO()
        Image.new("RGB", (10, 10), "red").save(buffer, "PNG")
        received = "2021-05-20T13:14:15.016"
        with patch("src.web.import_drafts.receipt_time", return_value=received):
            self.assertEqual(self.request(route, buffer.getvalue())[0], 200)
        with patch("src.importer._import_one", side_effect=OSError("temporary failure")):
            tid = self.post("/api/import", {"upload_id": uid})["task_id"]
            self.assertTrue(self.task(tid)["retryable"])
        retried = self.post("/api/task/retry", {"id": tid})["task_id"]
        result = self.task(retried)
        self.assertEqual(result["status"], "completed", result)
        self.assertEqual(len(result["result"]["imported"]), 1)
        self.assertEqual(self.db.get_media(result["result"]["imported"][0])["imported_at"], received)
        self.assertFalse(result["retryable"])

    def test_rename_and_cover(self):
        mid, cover = self.media("rename-source"), self.media("cover-source")
        self.post("/api/rename", {"id": mid, "name": "renamed.png", "physical": True})
        self.assertEqual(self.db.get_media(mid)["rel_path"], "media/renamed.png")
        self.assertTrue((paths.MEDIA_DIR / "renamed.png").exists())
        self.post("/api/cover", {"id": mid, "cover_id": cover, "hidden": True})
        self.assertEqual(self.db.get_media(mid)["cover_media_id"], cover)

    def test_tag_category_creation_move_and_rollback(self):
        tid = self.post("/api/manage", {"kind":"tag", "name":"Tag", "category_name":" New category "})["id"]
        row = self.db.get_tag(tid)
        cid = row["category_id"]
        self.assertEqual(self.db.get_category(cid)["name"], "New category")
        self.assertEqual(self.post("/api/manage", {"kind":"tag", "name":"Tag", "category_name":"New category"})["id"], tid)
        other = self.post("/api/manage", {"kind":"tag", "name":"Tag", "category_name":"Elsewhere"})["id"]
        self.assertEqual(self.request("/api/tags/move", {"ids":[tid, other], "category_name":"Must roll back"})[0], 400)
        self.assertNotIn("Must roll back", [r["name"] for r in self.db.list_categories()])
        self.assertEqual(self.db.get_tag(tid)["category_id"], cid)
        self.post("/api/tags/move", {"ids":[tid], "category_name":"Moved"})
        self.assertEqual(next(r for r in self.db.web_taxonomy()[0] if r["id"] == tid)["category_name"], "Moved")
        self.post("/api/manage", {"kind":"tag", "id":tid, "name":"Renamed", "category_name":""})
        self.assertIsNone(self.db.get_tag(tid)["category_id"])

    def test_tag_management_aliases_preserve_category_and_clear_stale_history(self):
        cid=self.db.get_or_create_category('作品')
        main=self.db.get_or_create_tag('Main',cid)
        other=self.db.get_or_create_tag('Other')
        mid=self.media('tag-alias')
        self.post('/api/annotations',dict(ids=[mid],add_tags=[other]))
        self.assertTrue(self.service.undo)
        before=list(self.service.undo)
        self.assertEqual(self.request('/api/manage',dict(kind='tag',id=main,name='Renamed',category_name='Not saved',aliases='bad'))[0],400)
        self.assertEqual(self.service.undo,before)
        self.assertEqual(self.db.get_tag(main)['name'],'Main')
        self.assertNotIn('Not saved',[r['name'] for r in self.db.list_categories()])
        result=self.post('/api/manage',dict(kind='tag',id=main,name='Main',aliases=['Other','Alternate']))
        self.assertEqual(result['tag_map'],{str(other):main})
        self.assertEqual(self.db.get_tag(main)['category_id'],cid)
        self.assertEqual(self.db.get_tag_ids_for_media(mid),{main})
        self.assertFalse(self.service.undo);self.assertFalse(self.service.redo)
        self.post('/api/manage',dict(kind='tag',id=main,name='Main',aliases=[]))
        self.assertIsNone(self.db._find_tag_alias('Alternate'))
        self.assertEqual(self.db.get_tag_ids_for_media(mid),{main})

    def test_large_group_summary_reader_pages_and_add_existing(self):
        mids = [self.media(f"reader-{index}") for index in range(65)]
        gid = self.db.create_group("Reader", mids)
        media = self.request("/api/media")[1]["items"][0]
        self.assertEqual(media["group"]["member_count"], 65)
        self.assertEqual(media["group"]["previews"], mids[:4])
        self.assertTrue(self.request(f"/api/detail?id={gid}")[1]["group"]["can_read"])
        last = self.request(f"/api/members?id={gid}&offset=64&limit=2")[1]
        self.assertEqual([r["id"] for r in last["items"]], [mids[64]])
        self.assertEqual(len(self.request(f"/api/members?id={gid}&limit=5000")[1]["items"]), 60)
        another = self.media("another")
        old = self.db.create_group("Old", [another])
        self.post("/api/group/add", {"id":gid, "ids":[another]})
        self.assertEqual(self.db.get_group_media_ids(gid), mids + [another])
        self.assertFalse(self.db.get_group_media_ids(old))
        self.post("/api/undo", {})
        self.assertEqual(self.db.get_group_media_ids(old), [another])
        self.assertEqual(self.db.get_group_media_ids(gid), mids)
        mixed = self.db.insert_media("audio.wav", "media/fake-audio.wav", "audio.wav", "audio")
        self.db.add_to_group(gid, [mixed])
        self.assertFalse(self.request(f"/api/detail?id={gid}")[1]["group"]["can_read"])
        self.assertEqual(self.request("/api/members?id=999")[0], 404)

    def test_author_feed_keeps_groups_and_bounds_both_pages(self):
        aid = self.db.get_or_create_author("Creator")
        mids = [self.media(f"work-{i}") for i in range(3)]
        self.db.add_authors_to_medias(mids, [aid])
        gid = self.db.create_group("Multi-image work", mids[:2])
        data = self.request(f"/api/author-feed?author_id={aid}")[1]
        self.assertEqual(data["items"][0]["work_total"], 2)
        self.assertEqual({r["id"] for r in data["items"][0]["works"]}, {gid, mids[2]})
        group = next(r for r in data["items"][0]["works"] if r["id"] == gid)
        self.assertEqual(group["group"]["member_count"], 2)
        query = urlencode({"author_id":aid, "keyword":"work-0"})
        self.assertEqual(self.request("/api/author-feed?" + query)[1]["items"][0]["work_total"], 1)
        for index in range(7):
            self.db.get_or_create_author(f"Other creator {index}")
        self.assertEqual(len(self.request("/api/author-feed")[1]["items"]), 6)
        self.assertEqual(len(self.request("/api/author-feed?offset=6")[1]["items"]), 2)
        for index in range(16):
            mid = self.media(f"more-work-{index}")
            self.db.add_authors_to_medias([mid], [aid])
        data = self.request(f"/api/author-feed?author_id={aid}")[1]["items"][0]
        self.assertEqual((data["work_total"], len(data["works"])), (18, 12))
        self.assertEqual(len(self.request(f"/api/author-feed?author_id={aid}&work_offset=12")[1]["items"][0]["works"]), 6)
        self.assertEqual(self.request("/api/author-feed?author_id=999999")[0], 404)

    def test_empty_author_filter_and_checked_single_deletion(self):
        empty = [self.db.get_or_create_author(f"Studio {n}") for n in range(8)]
        self.db.save_author_editor(dict(id=empty[0], name="Studio 0", aliases=["Old_Studio"],
                                        introduction="", links=[], platforms=[]))
        grouped, missing, hidden = [self.media("author-filter-" + s) for s in ("member", "missing", "cover")]
        for mid, suffix in ((grouped, "group"), (missing, "missing"), (hidden, "cover")):
            self.db.add_authors_to_medias([mid], [self.db.get_or_create_author("Studio with " + suffix)])
        self.db.create_group("Artist group", [grouped])
        self.db.set_missing([missing], True)
        self.db.set_media_cover_ref(missing, hidden, True)
        archived = self.media("archived-artist-work")
        self.db.add_authors_to_medias([archived], [empty[-1]])
        self.post("/api/remove", {"ids": [archived], "trash": False})
        route = "/api/author-feed?empty_only=1"
        first, last = self.request(route)[1], self.request(route + "&offset=6")[1]
        self.assertEqual((first["total"], last["total"]), (8, 8))
        self.assertEqual([r["id"] for r in first["items"] + last["items"]], empty)
        self.assertEqual([r["id"] for r in self.request(route + "&keyword=old_studio")[1]["items"]], [empty[0]])
        candidate = last["items"][-1]
        remove = dict(kind="author", action="delete_empty", id=candidate["id"], expected={"name": candidate["name"]})
        self.assertTrue(candidate["has_no_works"])
        cover = self.request("/api/author-feed?keyword=Studio%20with%20cover")[1]["items"][0]
        self.assertEqual(cover["work_total"], 0)
        self.assertFalse(cover["has_no_works"])
        self.db.add_authors_to_medias([missing], [empty[-1]])
        self.assertEqual(self.request("/api/manage", remove)[0], 400)
        self.assertIsNotNone(self.db.get_author(empty[-1]))
        other = last["items"][0]
        self.assertEqual(self.request("/api/manage", {**remove, "id":other["id"]})[0], 400)
        self.post("/api/manage", {**remove, "id":other["id"], "expected":{"name":other["name"]}})
        self.assertIsNone(self.db.get_author(other["id"]))
        self.assertEqual(self.request(route)[1]["total"], 6)
        self.assertEqual(self.request("/api/author-feed")[1]["total"], 10)

    def test_author_publication_order_precedes_undated_works_across_pages(self):
        aid = self.db.get_or_create_author("Creator")
        dated = []
        for index in range(15):
            mid, _ = self.db.merge_media_row(dict(
                file_name=f"work-{index}.png", rel_path=f"media/work-{index}.png",
                original_name=f"work-{index}.png", media_type="image",
                imported_at=f"2026-10-{20-index:02}T12:00:00",
                # The newest pair share a publication time, with imports in reverse order.
                published_at=f"2025-01-{min(index+1,14):02}T12:00:00Z"))
            dated.append(mid)
        undated = [self.db.insert_media(
            f"undated-{index}.png", f"media/undated-{index}.png", f"undated-{index}.png",
            "image", imported_at=f"2027-01-{day:02}T12:00:00")
            for index, day in enumerate((1, 3, 2))]
        self.db.add_authors_to_medias(dated + undated, [aid])
        # Legacy empty dates must join NULL dates in the import-ordered tail.
        with self.db._lock, self.db.conn:
            self.db.conn.execute("UPDATE media SET published_at='' WHERE id=?", (undated[2],))
        gid = self.db.create_group("Multi-image work", dated[4:6])
        self.db.save_editor([dict(id=gid, published_at="2025-01-06T12:00:00Z")])
        collapsed = dated[:4] + [gid] + dated[6:]
        tail = [undated[1], undated[2], undated[0]]
        expected = list(reversed(collapsed)) + tail

        directory = self.request("/api/author-feed")[1]["items"][0]
        self.assertEqual([r["id"] for r in directory["works"]], expected[:4])
        self.assertEqual(directory["cover_id"], dated[-1])
        pages = [self.request(f"/api/author-feed?author_id={aid}&work_offset={offset}")[1]["items"][0]
                 for offset in (0, 12)]
        self.assertEqual([r["id"] for page in pages for r in page["works"]], expected)
        self.assertEqual([page["work_total"] for page in pages], [len(expected)] * 2)
        self.assertEqual(self.db.get_group_media_ids(gid), dated[4:6])
        query = urlencode({"author_id": aid, "keyword": "work-0"})
        filtered = self.request("/api/author-feed?" + query)[1]["items"][0]
        self.assertEqual([r["id"] for r in filtered["works"]], [dated[0]])
        self.assertEqual(filtered["work_total"], 1)
        self.assertEqual([r["id"] for r in self.db.list_author_works(aid)], list(reversed(dated)) + tail)
        self.assertEqual([r["id"] for r in self.db.list_author_works(aid, offset=14, limit=3)], [dated[0], *tail[:2]])

        # An explicit cover takes precedence over automatic publication ordering.
        self.db.set_author_cover(aid, undated[0])
        self.assertEqual(self.request("/api/author-feed")[1]["items"][0]["cover_id"], undated[0])
        self.db.set_author_cover(aid, None)
        self.db.save_editor([dict(id=mid, published_at=None) for mid in dated])
        self.assertEqual(self.request("/api/author-feed")[1]["items"][0]["cover_id"], undated[1])

    def test_explicit_media_sorts_keep_import_name_and_size_order(self):
        aid = self.db.get_or_create_author("Creator")
        older = self.db.merge_media_row(dict(
            file_name="a.png", rel_path="media/a.png", original_name="a.png", media_type="image",
            imported_at="2026-01-01T12:00:00", published_at="2025-12-01T12:00:00Z", file_size=10))[0]
        newer = self.db.merge_media_row(dict(
            file_name="b.png", rel_path="media/b.png", original_name="b.png", media_type="image",
            imported_at="2026-02-01T12:00:00", published_at="2025-01-01T12:00:00Z", file_size=20))[0]
        self.db.add_authors_to_medias([older, newer], [aid])
        for sort, expected in (("", [newer, older]), ("newest", [newer, older]),
                               ("oldest", [older, newer]), ("name", [older, newer]), ("size", [newer, older])):
            with self.subTest(sort=sort):
                query = urlencode({"spec": json.dumps({"author_id": aid}), "sort": sort})
                self.assertEqual([r["id"] for r in self.request("/api/media?" + query)[1]["items"]], expected)


if __name__ == "__main__":
    unittest.main()
