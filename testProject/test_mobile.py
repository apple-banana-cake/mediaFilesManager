"""Run the opt-in phone service on loopback only, with a throwaway key and synthetic library."""
import test_support
import hashlib
import hmac
import http.client
import io
import json
import os
import queue
from pathlib import Path
import secrets
import ssl
import subprocess
import tempfile
import time
import unittest
import zipfile
from datetime import datetime
from unittest.mock import patch

from PIL import Image
from src import mobile, paths
from src.db import Database
from src.web.server import LibraryService, LocalServer, page_id


class PhoneTests(unittest.TestCase):
    def setUp(self):
        self.db = Database(paths.DATA_DIR / (self._testMethodName + ".db"))
        self.addCleanup(self.db.close)
        self.service = LibraryService(self.db)
        self.addCleanup(self.service.close)
        self.access = self.service.mobile
        self.assertFalse(self.access.control({})["enabled"])
        self.assertFalse(mobile.private("127.0.0.1"))
        self.assertFalse(mobile.private("203.0.113.1"))
        self.assertTrue(mobile.private("192.168.3.1"))
        for name, f in [("addresses", lambda: ["127.0.0.1"]), ("private", lambda host: host == "127.0.0.1")]:
            p = patch.object(mobile, name, f)
            p.start()
            self.addCleanup(p.stop)
        self.access.port = 0
        self.control("enable", address="127.0.0.1")
        self.token = secrets.token_hex(32)
        self.ctx = ssl.create_default_context(cadata=ssl.DER_cert_to_PEM_cert(self.cert()))
        self.ctx.check_hostname = False

    def cert(self):
        import socket
        with socket.create_connection(self.access.listener.server_address, timeout=5) as tcp:
            with ssl._create_unverified_context().wrap_socket(tcp) as sock:
                der = sock.getpeercert(binary_form=True)
                self.assertEqual(hashlib.sha256(der).hexdigest(), self.access.pin)
                return der

    def control(self, action, **kwargs):
        return self.service.post("/api/mobile", dict(action=action, **kwargs))

    def request(self, path, body=None, status=200, auth=True, **headers):
        client = http.client.HTTPSConnection(*self.access.listener.server_address, context=self.ctx, timeout=10)
        if auth:
            headers["Authorization"] = "Bearer " + self.token
        try:
            raw = json.dumps(body).encode() if isinstance(body, dict) else body
            client.request("GET" if body is None else "POST", path, raw, headers)
            res = client.getresponse()
            data = res.read()
            self.assertEqual(res.status, status, (path, data[:180]))
            if res.getheader("Content-Type", "").startswith("application/json"):
                return json.loads(data)
            return data
        finally:
            client.close()

    def pair(self):
        code = self.control("pair")["code"]
        verifier = hashlib.sha256(self.token.encode()).hexdigest()
        def proof(role):
            return hmac.digest(code.encode(), f"{role}:{self.access.pin}:{verifier}".encode(), "sha256").hex()
        body = dict(name="Android 测试", verifier=verifier, proof=proof("phone"))
        self.request("/phone/pair", dict(body, proof="bad"), 403, auth=False)
        self.assertEqual(self.request("/phone/pair", body, auth=False)["proof"], proof("computer"))
        self.request("/phone/pair", body, 403, auth=False)
        self.assertNotIn(verifier, str(self.control("status")))
        return verifier[:16]

    @staticmethod
    def release(folder, code=5, package="cn.mfm.library"):
        target=folder / "dist/MediaFilesManager.apk"
        target.parent.mkdir(exist_ok=True)
        with zipfile.ZipFile(target, "w") as apk:
            apk.writestr("assets/release.json", json.dumps(dict(code=code,version="1.4",package=package)))
            apk.writestr("AndroidManifest.xml",b"fixture")
        return target

    def test_phone_tag_review_activity_stays_on_authenticated_stream(self):
        self.pair()
        tid=self.db.get_or_create_tag("雪景")
        profile=self.service.ai_connections.change(dict(name="测试",format="responses",
            base="http://localhost:11434/v1",model="local"))["id"]
        self.addCleanup(self.service.ai_connections.change,dict(id=profile),True)
        path="/api/ai/organize-tags/stream"
        query=dict(profile_id=profile,ids=[tid],reuse="auto")
        reply=dict(model="deepseek-flash",status="completed",output=[
            dict(type="reasoning",content=[dict(type="reasoning_text",text="核对名称")],encrypted_content="hidden"),
            dict(type="web_search_call",action=dict(query="雪景",signature="hidden"),status="completed"),
            dict(type="message",content=[dict(type="output_text",text='{"suggestions":[]}')])])
        with patch("src.web.ai_api.request",return_value=reply) as model:
            self.request(path,query,status=403,auth=False)
            model.assert_not_called()
            stream=self.request(path,query)
            self.assertNotIn(b"hidden",stream)
            events={e["kind"]:e["value"] for e in map(json.loads,stream.splitlines())}
            self.assertEqual(events["model"],"deepseek-flash")
            self.assertEqual(events["reasoning"],"核对名称")
            self.assertIn("雪景",events["tool_detail"]["arguments"])
            self.assertEqual(events["result"]["suggestions"],[])
            cached=self.request(path,query)
            self.assertNotIn(b"tool_detail",cached)
            self.assertNotIn(b"reasoning",cached)
            model.assert_called_once()

    def test_paired_android_update_checks_current_package_and_revocation(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(paths,"BASE_DIR",Path(tmp)):
            self.request("/phone/update",status=403,auth=False)
            device=self.pair()
            self.assertEqual(self.request("/phone/update"),{})
            target=self.release(Path(tmp))
            blob=target.read_bytes()
            digest=hashlib.sha256(blob).hexdigest()
            self.assertEqual(self.request("/phone/update"),dict(code=5,version="1.4",size=len(blob),sha256=digest))
            uri="/phone/update.apk?sha256="+digest
            self.request(uri,status=403,auth=False)
            self.request("/phone/update.apk",status=404)
            self.request("/phone/update.apk/../release.json",status=403)
            self.assertEqual(self.request(uri),blob)
            self.release(Path(tmp),code=6)
            self.request(uri,status=404)
            for code,package in ((0,"cn.mfm.library"),(5,"other.app")):
                self.release(Path(tmp),code,package)
                self.request("/phone/update",status=400)
            target.write_bytes(b"incomplete")
            self.request("/phone/update",status=400)
            self.control("revoke",id=device)
            self.request("/phone/update",status=403)
            self.request(uri,status=403)

    def test_device_lifecycle(self):
        self.request("/api/bootstrap", status=403, auth=False)
        self.request("/api/bootstrap", status=403)
        device = self.pair()
        self.assertTrue(self.request("/phone/ready")["ready"])
        self.access.close()
        original = mobile.MobileAccess.start
        def ephemeral(access, address):
            access.port = 0
            original(access, address)
        with patch.object(mobile.MobileAccess, "start", ephemeral):
            self.access = self.service.mobile = mobile.MobileAccess(self.service)
        self.assertTrue(self.request("/phone/ready")["ready"])
        self.control("revoke", id=device)
        self.request("/api/media", status=403)
        self.control("disable")
        self.assertFalse(self.access.control({})["enabled"])
        with self.assertRaises(ValueError):
            LocalServer(("192.168.1.10", 0), self.service)

    def test_expiration_and_cancelled_transfer(self):
        self.control("pair")
        self.access.expires = time.monotonic() - 1
        self.assertFalse(self.control("status")["code"])
        self.pair()
        batch = self.request("/api/upload/start", {})
        route = "/api/upload/file?id=" + batch["upload_id"] + "&name=part.png"
        self.request(route, b"selected file")
        self.request("/api/upload/discard", batch)
        self.assertNotIn(batch["upload_id"], self.service.uploads)
        self.request(route, b"late file", 403)
        self.assertEqual(self.request("/api/media")["total"], 0)

    def test_link_targets_authenticated_extension_and_exact_work(self):
        self.pair()
        route = "/api/phone/link"
        link = "https://www.pixiv.net/en/artworks/151737034?utm_source=sharing"
        self.request(route, dict(url=link), 400)
        self.service.bridge_queue = queue.Queue()
        self.service.bridge_diagnostic["extension_version"] = "1.16.0"
        for bad in ("https://localhost/", "http://x.com/a/status/1", "https://x.com:8888/a/status/1",
                    "https://x.com@127.0.0.1/a/status/1", "https://x.com.evil.test/a/status/1"):
            self.request(route, dict(url=bad), 400)
        self.assertTrue(self.service.bridge_queue.empty())
        self.assertTrue(self.request(route, dict(url=link))["pending"])
        self.request(route, dict(url=link), 400)
        request = self.service.bridge_queue.get_nowait()
        self.assertEqual(request["type"], "phone_link")
        self.assertEqual(request["url"], link.split("?")[0])
        from test_capture import CaptureTests
        body = CaptureTests.payload(self, count=1)
        body["phone_ticket"] = request["ticket"]
        with self.assertRaises(ValueError):
            self.service.capture_prepare(dict(body, source_url="https://www.pixiv.net/artworks/123"))
        uid = CaptureTests.upload(self, body)
        self.assertFalse(self.service.capture_finish(uid)["open_editor"])
        state = self.request("/api/phone/drafts")
        self.assertFalse(state["link"]["pending"])
        self.assertEqual(state["drafts"][0]["id"], "pc-" + uid)
        self.assertEqual(self.request("/api/media")["total"], 0)
        self.service.runtime_mode = "desktop"
        remote = dict(upload_id="pc-" + uid)
        self.assertTrue(self.request("/api/editor/upload", remote)["captured"])
        self.request("/api/editor/handoff", remote)
        self.assertTrue(self.service.uploads[uid]["pending_capture"])

    def test_multiple_phone_transfers_keep_independent_claims_and_receipts(self):
        self.pair()
        token=page_id.set("desktop-receiving")
        self.addCleanup(page_id.reset,token)
        def transfer(number):
            batch=self.request("/api/upload/start",{})
            uid=batch["upload_id"]
            self.addCleanup(self.service.release_upload,uid)
            image=io.BytesIO()
            Image.new("RGB",(32,32),(number*40,135,205)).save(image,"PNG")
            self.request("/api/upload/file?id="+uid+"&name=photo.png",image.getvalue())
            body=dict(**batch,client_id=f"{number:032x}",count=1,
                      draft=dict(items=[dict(file="photo.png",alias=f"批次{number}",tags=[])]))
            self.assertTrue(self.request("/api/phone/transfer",body)["pending"])
            return uid
        first,second=transfer(1),transfer(2)
        retry=transfer(2)
        self.assertNotIn(retry,self.service.uploads)
        pending=self.service.get("/api/capture/status",{})["drafts"]
        self.assertEqual([entry["id"] for entry in pending],[first,second])
        self.assertTrue(all(not entry["auto_open"] and not entry.get("manual") for entry in pending))
        self.assertTrue(all("editor_page" not in self.service.uploads[uid] for uid in (first,second)))
        with self.assertRaisesRegex(ValueError,"交接"):
            self.service.post("/api/editor/draft",dict(upload_id=second,items=[dict(file="photo.png")]))
        self.assertTrue(self.service.post("/api/capture/ack",dict(upload_id=first))["claimed"])
        # Another device can claim a pending batch between a desktop poll and its acknowledgement.
        remote=dict(upload_id="pc-"+second)
        self.assertEqual(self.request("/api/editor/upload",remote)["draft"]["items"][0]["alias"],"批次2")
        append=dict(upload_id=second,append=True)
        self.assertFalse(self.service.post("/api/capture/ack",append)["claimed"])
        self.request("/api/editor/handoff",remote)
        self.assertTrue(self.service.post("/api/capture/ack",append)["claimed"])
        self.assertTrue(all(item["busy"] for item in self.request("/api/phone/drafts")["drafts"]))
        self.service.post("/api/editor/handoff",dict(upload_id=second))
        self.assertFalse(self.service.post("/api/capture/ack",append)["claimed"])
        self.assertEqual(self.request("/api/editor/upload",remote)["draft"]["items"][0]["alias"],"批次2")
        self.assertEqual(self.request("/api/media")["total"],0)

    def test_bidirectional_handoff_lease_preview_and_confirm(self):
        self.pair()
        batch = self.request("/api/upload/start", {})
        uid = batch["upload_id"]
        remote = dict(upload_id="pc-" + uid)
        data = io.BytesIO()
        Image.new("RGB", (24,32), "green").save(data, "PNG")
        staged = datetime(2021, 6, 1, 11, 30, 29, 123000)
        self.request("/api/upload/file?id="+uid+"&name=demo.png",data.getvalue(),
                     **{"X-MFM-Received-Ms": str(round(staged.timestamp() * 1000))})
        client = dict(client_id="b"*32)
        self.assertFalse(self.request("/api/phone/receipt",client)["pending"])
        self.assertEqual(self.request("/api/phone/drafts")["drafts"], [])
        self.request("/api/editor/upload",remote,403)
        row = dict(file="demo.png", alias="手机草稿", tags=[dict(name="雨",category_name="")])
        self.request("/api/phone/transfer",dict(**batch,**client,count=2),400)
        self.assertTrue(self.request("/api/phone/transfer",dict(**batch,**client,count=1,
                        draft=dict(items=[row],position=0)))["pending"])
        self.assertTrue(self.request("/api/phone/receipt",client)["pending"])
        self.request("/api/upload/discard",batch,403)
        self.request("/api/upload/file?id="+uid+"&name=extra.png",data.getvalue(),403)
        self.assertEqual(self.request("/api/media")["total"],0)
        path = "/staged/pc-"+uid+"/demo.png"
        self.request(path,status=403)
        token = page_id.set("desktop-test")
        self.addCleanup(page_id.reset,token)
        self.assertEqual(self.service.post("/api/editor/upload",batch)["draft"]["items"][0],row)
        self.assertTrue(self.request("/api/phone/drafts")["drafts"][0]["busy"])
        self.request("/api/editor/upload",remote,400)
        row["alias"]="电脑草稿"
        self.service.post("/api/editor/draft",dict(**batch,items=[row]))
        self.service.post("/api/editor/handoff",batch)
        with self.assertRaises(ValueError):
            self.service.post("/api/editor/draft",dict(**batch,items=[row]))
        self.assertEqual(self.request("/api/editor/upload",remote)["draft"]["items"][0],row)
        self.assertEqual(self.request(path),data.getvalue())
        tagging="/api/ai/tag/stream"
        profile=self.service.ai_connections.change(dict(name="Local",format="responses",base="http://localhost:11434/v1",model="v"))["id"]
        self.addCleanup(self.service.ai_connections.change,dict(id=profile),True)
        query=dict(profile_id=profile,batches=[dict(**remote,items=[dict(file="demo.png")])])
        with patch("src.web.ai_api.request",return_value={"output":[{"content":[{"type":"output_text",
                   "text":'{"item":1,"suggestions":[]}'}]}]}) as model:
            events=[json.loads(line) for line in self.request(tagging,query).splitlines()]
            self.assertEqual(events[-1]["kind"],"result",events)
            model.assert_called_once()
            rules = model.call_args.args[2]["input"][0]["content"]
            self.assertIn("不创建或使用 artist", rules)
            self.assertIn("优先用简短的中文名", rules)
            self.assertIn("不再细分", rules)
            self.request(tagging,dict(query,batches=[dict(upload_id=uid,items=[row])]),400)
            self.request(tagging,dict(query,batches=query["batches"]+[dict(upload_id="pc-"+"0"*32,items=[row])]),403)
            model.assert_called_once()
        self.assertEqual(self.request(path,status=206,Range="bytes=4-8"),data.getvalue()[4:9])
        self.request("/staged/pc-"+uid+"/other.png",status=403)
        self.service.uploads[uid]["last_seen"]-=125
        self.request("/api/phone/renew",dict(ids=[remote["upload_id"]]))
        with self.assertRaises(ValueError):
            self.service.post("/api/editor/upload",batch)
        row["alias"]="手机改名"
        self.request("/api/editor/draft",dict(**remote,items=[row]))
        self.request("/api/editor/handoff",remote)
        self.request(tagging,query,403)
        self.request(path,status=403)
        self.request("/api/editor/save",dict(**remote,items=[row]),400)
        self.assertEqual(self.request("/api/media")["total"],0)
        self.assertEqual(self.service.post("/api/editor/upload",batch)["draft"]["items"][0],row)
        self.service.post("/api/editor/handoff",batch)
        self.request("/api/editor/upload",remote)
        with patch.object(self.service,"refresh_icons"):
            result = self.task(self.request("/api/editor/save",dict(**remote,items=[row])))
        self.assertEqual(len(result["imported"]),1)
        self.assertEqual(self.db.get_media(result["imported"][0])["imported_at"], staged.isoformat(timespec="milliseconds"))
        self.assertEqual(self.request("/api/phone/drafts")["drafts"],[])

    def test_offline_pages_and_selection(self):
        self.pair()
        ids = []
        for i in range(62):
            name = f"sample-{i}.wav"
            ids.append(self.db.insert_media(name, "media/"+name, name, "audio"))
        self.request("/api/annotations", {"ids": [ids[0]], "favorite": True})
        scope = dict(favorites=True, items=ids[1:])
        first = self.request("/phone/files", scope)["items"]
        self.assertEqual(len(first), 60)
        second = self.request("/phone/files", dict(scope, after=first[-1]["id"]))["items"]
        self.assertEqual([item["id"] for item in first+second], ids)
        self.assertEqual(self.request("/phone/files", {"favorites": True})["items"][0]["id"], ids[0])
        self.assertNotIn("rel_path", first[0])

    @unittest.skipUnless(os.environ.get("MFM_TEST_JAVA"), "set MFM_TEST_JAVA to run JDK transport checks")
    def test_android_transport(self):
        import importlib.util
        root = Path(__file__).resolve().parents[1]
        spec = importlib.util.spec_from_file_location("apk", root / "android/build.py")
        apk = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(apk)
        jdk = apk.locate("JAVA_HOME", "jdk") / "bin"
        platform = apk.locate("MFM_PLATFORM", "platform") / "android.jar"
        ids,originals=[],[]
        for ext,color in (("jpg","red"),("png","blue")):
            src=paths.MEDIA_DIR/("private-name."+ext)
            Image.new("RGB",(80,40),color).save(src)
            originals.append(src.read_bytes())
            ids.append(self.db.insert_media(src.name,paths.to_rel(src),src.name,"image",src.stat().st_size))
        gid=self.db.create_group("private-group",ids[::-1])
        self.pair()
        page=self.request(f"/api/members?id={gid}&limit=60&offset=0")
        self.assertEqual([row["id"] for row in page["items"]],ids[::-1])
        self.assertEqual((page["total"],page["offset"]),(2,0))
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run([jdk / ("javac" + apk.EXE), "-encoding", "UTF-8", "-classpath", platform,
                            "-d", tmp, root / "android/src/cn/mfm/library/Connection.java",
                            root / "android/src/cn/mfm/library/ShareFiles.java",
                            root / "testProject/PhoneTransport.java"], check=True)
            with patch.object(paths,"BASE_DIR",Path(tmp)):
                package=self.release(Path(tmp)).read_bytes()
                subprocess.run([jdk / ("java" + apk.EXE), "-classpath", tmp + os.pathsep + str(platform),
                                "cn.mfm.library.PhoneTransport", "127.0.0.1:" + str(self.access.listener.server_port),
                                self.access.pin,hashlib.sha256(package).hexdigest(),str(len(package)),
                                tmp, *[str(row["id"]) for row in page["items"]]],
                               input=self.control("pair")["code"] + "\n", text=True, check=True, timeout=30)
            files=list((Path(tmp)/'shares').iterdir())
            self.assertCountEqual([file.suffix for file in files],['.png','.zip'])
            self.assertEqual(next(file for file in files if file.suffix=='.png').read_bytes(),originals[1])
            with zipfile.ZipFile(next(file for file in files if file.suffix=='.zip')) as archive:
                self.assertEqual(archive.namelist(),['000001.png','000002.jpg'])
                self.assertEqual([archive.read(entry) for entry in archive.infolist()],originals[::-1])
                self.assertFalse(archive.comment or any(entry.comment or entry.extra for entry in archive.infolist()))

    def test_smart_storage_offline_manifest_and_ranges(self):
        from src import settings
        self.addCleanup(settings.save, dict(settings.load()))
        self.pair()
        src = paths.MEDIA_DIR / "offline-gradient.png"
        Image.linear_gradient("L").resize((350, 200)).convert("RGB").save(src, compress_level=0)
        mid = self.db.insert_media(src.name, paths.to_rel(src), src.name, "image", src.stat().st_size)
        self.service.post("/api/settings", {"media_encoding":"smart", "encoding_confirmed":True})
        deadline = time.monotonic() + 8
        while not self.db.get_media(mid)["lossy_size"] or self.db.get_media(mid)["lossy_pending"]:
            if time.monotonic() > deadline:
                self.fail(str(self.service.storage.snapshot()))
            time.sleep(.03)
        data = self.request(f"/media/{mid}")
        item = self.request("/phone/files", {"all":True})["items"][0]
        self.assertEqual((item["mime"], item["file_size"]), ("image/webp", len(data)))
        self.assertEqual(item["digest"], hashlib.sha256(data).hexdigest())
        self.assertEqual(self.request(f"/media/{mid}", status=206, Range="bytes=0-19"), data[:20])
        self.request("/api/storage/estimate", {}, 403)
        self.request("/api/settings", {"media_encoding":"compact", "encoding_confirmed":True}, 403)

    def test_separate_authority(self):
        self.pair()
        self.assertIn("comparable_images", self.request("/api/similar"))
        self.assertEqual(self.request("/api/versions")["groups"], [])
        self.assertEqual(self.request("/api/organize")["items"], [])
        self.request("/api/organize", dict(op="add",ids=[999]),400)
        self.assertIsNone(self.request("/api/reading")["position"])
        board=self.request("/api/boards",dict(name="手机灵感",cards=[dict(type="note",text="本地便签")]))["board"]
        self.assertEqual(self.db.boards()["board"]["id"],board["id"])
        self.assertIsNone(self.request("/api/boards",dict(board,delete=True))["board"])
        self.request("/api/reading",dict(id=999),400)
        self.request("/api/video-mark",dict(media_id=999,seconds=1),400)
        self.request("/api/upload/start", {"from_tool":"not-mine"},403)
        self.request("/api/versions", {"op":"ignore","ids":[1,2]}, 400)
        self.assertEqual(self.request("/api/roam/discover", {"mode":"random"}), {"items":[]})
        self.request("/api/roam/discover", {"mode":"similar"}, 400)
        self.request("/api/storage/pixels?review=1", status=403)
        self.assertEqual(self.request("/api/tools/picker?tool=lookup")["total"], 0)
        self.request("/api/tools/page?id=abc", status=403)
        self.request("/api/tools/run", {}, 400)
        for path in ("/api/mobile", "/api/shutdown", "/api/config/import", "/api/bridge/pair",
                     "/api/ai/save", "/api/ai/rules", "/api/reveal-file", "/api/capture/request", "/api/scan"):
            self.request(path, {}, 403)
        for path in ("/", "/bridge/status", "/api/health", "/api/logs", "/api/capture/status", "/staged/1/a"):
            self.request(path, status=403)
        for key in ("Origin", "Cookie", "Host"):
            self.request("/api/media", status=403, **{key: "example.invalid"})
        self.request("/api/settings", {"media_lossy_enabled": True}, 403)
        self.request("/api/export", {"kind":"config"}, 403)
        info = self.request("/api/bootstrap?initial=1")
        self.assertNotIn("bridge_key", info["settings"])
        self.assertNotIn(self.service.token, str(info))
        self.assertNotIn(self.service.bridge_key, str(info))
        self.assertEqual(info["token"], "android")
        self.assertEqual(self.request("/api/media")["total"], 0)
        other = self.service.upload_start()
        self.request("/api/upload/file?id="+other["upload_id"]+"&name=a.png", b"bad", 403)
        self.request("/api/upload/discard", other, 403)
        self.service.release_upload(other["upload_id"])

    def test_phone_batch_similarity(self):
        import random
        self.pair()
        rng = random.Random(96)
        ids = []
        for i in range(521):
            name = f"sim-{i}.jpg"
            value = i if i < 2 else rng.getrandbits(64)
            ids.append(self.db.insert_media(name, "media/"+name, name, "image", phash=f"{value:016x}"))
        task = self.request("/api/similar", {"threshold": 8})
        self.task(task)
        page = self.request("/api/similar?id="+task["task_id"])
        self.assertEqual([r["id"] for r in page["groups"][0]["items"]], ids[:2])
        picks = self.request("/api/roam/discover", dict(mode="forgotten", history=ids[:300], previous=ids[300:360]))
        self.assertEqual(len(picks["items"]), 12)
        self.assertTrue(all(item["id"] in ids[360:] for item in picks["items"]))

    def test_phone_tools_and_device_isolation(self):
        self.pair()
        other = self.token
        self.token = secrets.token_hex(32)
        self.pair()
        mine = self.token
        buf = io.BytesIO()
        Image.new("RGB", (40, 80), "#34a897").save(buf, "PNG")
        image = buf.getvalue()
        src = paths.MEDIA_DIR / "cloud.png"
        src.write_bytes(image)
        mid = self.db.insert_media(src.name, paths.to_rel(src), src.name, "image", len(image), 40, 80)
        self.assertEqual(self.request("/api/tools/picker?tool=compare")["items"][0]["id"], mid)

        def submit(tool, inputs, raw=b"", status=200, **options):
            header = json.dumps(dict(tool=tool, inputs=inputs, options=options)).encode()
            return self.request("/api/tools/run", len(header).to_bytes(4, "big") + header + raw, status,
                                **{"Content-Type": "application/octet-stream"})

        submit("compare", [mid, dict(bytes=len(image)+1)], image, 400)
        self.request("/api/tools/run", image, 403, auth=False)
        ticket = submit("compare", [mid, dict(name="local.png", bytes=len(image))], image)
        result = self.task(ticket)
        for path in result["views"]:
            self.assertTrue(self.request(path).startswith(b"\x89PNG"))
        tid = ticket["task_id"]
        self.assertEqual(self.request(f"/api/tools/selection?ids={mid}")["items"][0]["id"],mid)
        continued=self.task(submit("crop",[dict(result=tid)]))
        self.assertEqual(continued["output_kind"],"image")
        self.request(f"/download/{tid}/page-0.json", status=403)
        self.request("/api/source-clip", {"id":mid}, 404)
        from src import importer
        importer.generate_thumbnail(src, "image", mid)
        for ticket in (submit("colors", [], color="#34a897"), submit("visual", [], query="冷色")):
            self.assertEqual(self.task(ticket)["count"], 1)
        analog = submit("audit", [])
        self.task(analog)
        pixels = self.request("/api/storage/pixels", {})
        self.task(pixels)
        review = "/api/storage/pixels?review=1&id="+pixels["task_id"]
        self.assertIn("groups", self.request(review))
        self.request("/api/storage/pixels?id="+pixels["task_id"], status=403)
        self.token = other
        self.request(review, status=403)
        self.request("/api/tools/page?id="+analog["task_id"], status=403)
        self.request("/api/phone/tool-copy", {"id":tid}, 403)
        submit("crop",[dict(result=tid)],status=400)
        self.request("/api/task/cancel", {"id":tid}, 403)
        self.assertNotIn("result", self.request("/api/tasks?id="+tid)["items"][0])
        for path in result["views"]:
            self.request(path, status=403)
        self.token = mine
        draft = self.request("/api/phone/tool-copy", {"id":tid})
        self.assertTrue(draft["upload_id"].startswith("pc-"))
        self.assertEqual(len(self.request("/api/editor/upload", draft)["items"]), 1)
        self.request("/api/upload/discard", draft)
        self.assertEqual(self.request("/api/media")["total"], 1)
        self.assertEqual(src.read_bytes(), image)

    def task(self, result):
        for _ in range(300):
            row = self.request("/api/tasks?id=" + result["task_id"])["items"][0]
            if row["status"] not in ("queued", "running"):
                self.assertEqual(row["status"], "completed", row)
                return row["result"]
            time.sleep(.05)
        self.fail("task did not finish")

    def test_confirmed_group_import_ranges_and_preservation(self):
        self.pair()
        staged = datetime(2022, 8, 1, 17, 30, 1)
        pictures = {}
        for i in range(2):
            data = io.BytesIO()
            Image.new("RGB", (40, 20), ("#184935", "#80bdff")[i]).save(data, "PNG")
            pictures[f"demo{i}.png"] = data.getvalue()

        def submit():
            batch = self.request("/api/upload/start", {})
            route = "/api/upload/file?id=" + batch["upload_id"] + "&name="
            self.request(route + "../a.png", b"data", 400)
            self.request(route + "test.txt", b"data", 400)
            for name, data in pictures.items():
                stamp = str(int(staged.timestamp() * 1000)) if name == "demo0.png" else "9999999999999"
                self.assertEqual(self.request(route + name, data, **{"X-MFM-Received-Ms": stamp})["received"], len(data))
            return batch

        batch = submit()
        self.assertEqual(self.request("/api/media")["total"], 0)
        items = [dict(file=name, alias="示例", tags=[dict(name="风景", category_name="")]) for name in pictures]
        with patch.object(self.service, "refresh_icons"):
            result = self.task(self.request("/api/editor/save", dict(**batch, items=items, group_mode="group", group_name="组")))
            mids = result["imported"]
            self.assertEqual(len(mids), 2)
            gid = result["group_id"]
            self.assertEqual(self.db.get_media(mids[0])["imported_at"], staged.isoformat(timespec="milliseconds"))
            last = self.db.get_media(mids[1])["imported_at"]
            self.assertLessEqual(datetime.fromisoformat(last), datetime.now())
            self.assertEqual(self.db.get_media(gid)["imported_at"], last)
            self.assertEqual(self.request("/api/members?id="+str(gid))["total"],2)
            self.assertEqual(self.request("/media/"+str(mids[0]), status=206, Range="bytes=2-8"), pictures["demo0.png"][2:9])
            self.assertTrue(self.request("/thumb/"+str(mids[0])))
            self.assertTrue(self.request("/preview/"+str(mids[1])))
            self.task(self.request("/api/editor/save",dict(items=[dict(id=gid,favorite=True,expected=dict(favorite=0))])))
            tid = self.db.get_tags_for_media(mids[0])[0]["id"]
            for filt in (dict(all=True), dict(favorites=True), dict(groups=[gid]), dict(tags=[tid])):
                rows = self.request("/phone/files", filt)["items"]
                self.assertEqual({r["id"] for r in rows},set(mids))
                self.assertEqual(rows[0]["mime"],"image/png")
            self.assertEqual(len(self.request("/phone/files", dict(items=[mids[1]]))["items"]),1)
            self.assertFalse(self.request("/phone/files", {})["items"])
            self.request("/phone/files", {"tags":["bad"]},400)
            duplicate = self.task(self.request("/api/editor/save",dict(**submit(),items=items)))
            self.assertEqual(len(duplicate["duplicates"]),2)
            self.assertEqual(len(self.request("/phone/files",dict(all=True))["items"]),2)

    def tearDown(self):
        self.access.control({"action":"disable"})


if __name__ == "__main__":
    unittest.main()
