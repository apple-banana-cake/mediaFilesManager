"""Separate, opt-in TLS endpoint for paired devices. Never expose the loopback handler."""
import hashlib
import hmac
import ipaddress
import json
import mimetypes
import os
import re
import secrets
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from . import importer, paths
from .web import import_drafts, tool_jobs
from .web.server import Handler, MAX_UPLOAD, page_id, safe_path

PRIVATE = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
READ = set("""
bootstrap media roam/items roam roam/themes detail members groups authors author-profile
author-feed cover-candidates archives tasks similar versions organize reading boards tools/picker tools/selection tools/page storage/pixels
""".split())
WRITE = set("""
editor/save roam/discover selection task/cancel similar versions organize reading boards video-mark storage/pixels export convert tags/apply-review tags/move
group/add annotations undo redo alias rename cover group group/rename group/member remove
restore collection settings manage ai/profiles ai/models ai/tag ai/organize-tags
ai/organize-tags/stream ai/review-release upload/start upload/discard
""".split())
PREFS = {"theme", "similar_threshold", "roam_home", "roam_enabled", "roam_trigger", "roam_animation",
         "roam_audio", "roam_video", "roam_groups", "roam_group_loop", "roam_media_loop",
         "roam_muted", "roam_volume", "roam_delay_ms", "roam_interval_s"}


def private(ip):
    return any(ipaddress.ip_address(ip) in net for net in PRIVATE)


def android_update():
    """Only advertise the packaged APK, never source files or a client-supplied path."""
    target = paths.BASE_DIR.resolve() / "dist" / "MediaFilesManager.apk"
    if target.resolve() != target or not target.is_file():
        return None, {}
    try:
        with target.open("rb") as stream:
            size = os.fstat(stream.fileno()).st_size
            if not 0 < size <= 128 * 1024 * 1024:
                raise ValueError
            with zipfile.ZipFile(stream) as apk:
                entry = apk.getinfo("assets/release.json")
                if entry.file_size > 1024 or not apk.getinfo("AndroidManifest.xml").file_size:
                    raise ValueError
                info = json.loads(apk.read(entry))
            if (not isinstance(info, dict) or info.get("package") != "cn.mfm.library"
                    or type(info.get("code")) is not int or not 0 < info["code"] <= 2100000000
                    or not isinstance(info.get("version"), str)
                    or not re.fullmatch(r"[0-9][.0-9a-zA-Z_+-]{0,63}", info["version"])):
                raise ValueError
            stream.seek(0)
            digest = hashlib.sha256()
            for part in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(part)
        return target, dict(code=info["code"], version=info["version"], size=size, sha256=digest.hexdigest())
    except (OSError, RuntimeError, KeyError, ValueError, zipfile.BadZipFile) as exc:
        raise ValueError("电脑上的手机安装包损坏或版本太旧，请更换新版 APK。") from exc


def addresses():
    try:
        return sorted({info[4][0] for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
                       if private(info[4][0])})
    except OSError:
        return []


def certificate(folder):
    pem = folder / "server.pem"
    if not pem.exists():
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            key, cert = Path(tmp) / "key", Path(tmp) / "cert"
            if os.name == "nt":
                # Windows PowerShell 5.1 / .NET Framework 4.7.2+. No certificate store changes.
                script = """
                $ErrorActionPreference = 'Stop'
                $rsa = [Security.Cryptography.RSACng]::new(3072)
                $req = [Security.Cryptography.X509Certificates.CertificateRequest]::new(
                    'CN=MediaLibrary', $rsa, [Security.Cryptography.HashAlgorithmName]::SHA256,
                    [Security.Cryptography.RSASignaturePadding]::Pkcs1)
                $now = [DateTimeOffset]::Now
                $cert = $req.CreateSelfSigned($now.AddDays(-1), $now.AddYears(10))
                [Convert]::ToBase64String($rsa.Key.Export([Security.Cryptography.CngKeyBlobFormat]::Pkcs8PrivateBlob))
                [Convert]::ToBase64String($cert.RawData)
                """
                exe = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
                result = subprocess.run([str(exe), "-NoProfile", "-NonInteractive", "-Command", script],
                                        check=True, timeout=45, capture_output=True,
                                        creationflags=subprocess.CREATE_NO_WINDOW)
                private_key, public = result.stdout.decode("ascii").splitlines()
                key.write_text(f"-----BEGIN PRIVATE KEY-----\n{private_key}\n-----END PRIVATE KEY-----\n"
                               f"-----BEGIN CERTIFICATE-----\n{public}\n-----END CERTIFICATE-----\n", encoding="ascii")
            else:
                subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:3072", "-nodes", "-days", "3650",
                                "-sha256", "-subj", "/CN=MediaLibrary", "-keyout", str(key), "-out", str(cert)],
                               check=True, timeout=45, capture_output=True)
                with key.open("ab") as stream:
                    stream.write(cert.read_bytes())
            key.chmod(0o600)
            key.replace(pem)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(pem)
    content = pem.read_text(encoding="ascii")
    der = ssl.PEM_cert_to_DER_cert(content[content.index("-----BEGIN CERTIFICATE-----"):])
    return ctx, hashlib.sha256(der).hexdigest()


class MobileAccess:
    def __init__(self, service):
        self.service = service
        self.folder = service.db.path.parent / (".phone-" + service.runtime_mode)
        self.port = 8876 if service.runtime_mode == "desktop" else 8875
        self.lock = threading.RLock()
        self.controls = threading.Lock()
        self.listener = None
        self.state = {"devices": {}, "address": ""}
        self.pair_code = self.error = ""
        self.expires = 0
        self.attempts = 0
        self.file = self.folder / "access.json"
        if self.file.exists():
            try:
                self.state = import_drafts.read_json(self.file)
                if self.state["address"]:
                    self.start(self.state["address"])
            except (OSError, ValueError, KeyError, subprocess.SubprocessError):
                self.error = "无法恢复手机服务，请检查电脑地址和端口，重新开启。"

    def start(self, ip):
        if ip not in addresses():
            raise ValueError("请选择本机当前的局域网地址。")
        self.folder.mkdir(mode=0o700, exist_ok=True)
        ctx, self.pin = certificate(self.folder)
        server = PhoneServer((ip, self.port), self, ctx)
        self.listener = server
        threading.Thread(target=server.serve_forever, args=(.1,), daemon=True).start()

    def stop(self):
        with self.lock:
            server, self.listener = self.listener, None
            self.pair_code = ""
        if server:
            server.shutdown()
            server.interrupt()
            server.server_close()

    def close(self):
        with self.controls:
            self.stop()

    def save(self, **updates):
        state = {**self.state, **updates}
        import_drafts.write_json(self.file, state)
        self.state = state

    def control(self, body):
        """Reached only by the authenticated local settings page."""
        with self.controls:
            if self.service.closed:
                raise ValueError("服务正在退出")
            action = body.get("action", "status")
            if action == "enable" and not self.listener:
                try:
                    self.start(body["address"])
                    self.save(address=body["address"])
                    self.error = ""
                except (OSError, subprocess.SubprocessError) as e:
                    self.stop()
                    raise ValueError("启动失败，请检查系统证书组件、端口和目录权限。") from e
            if action == "disable":
                self.stop()
                self.save(address="")
                self.error = ""
            with self.lock:
                if action == "pair" and self.listener:
                    self.pair_code = secrets.token_hex(10).upper()
                    self.expires = time.monotonic() + 180
                    self.attempts = 0
                elif action == "cancel":
                    self.pair_code = ""
                elif action == "revoke":
                    devices = dict(self.state["devices"])
                    devices.pop(body["id"], None)
                    self.save(devices=devices)
                    if self.listener:
                        self.listener.interrupt(body["id"])
                if time.monotonic() >= self.expires:
                    self.pair_code = ""
                return dict(enabled=bool(self.listener), address=self.state["address"], addresses=addresses(),
                            port=self.port, code=self.pair_code, error=self.error,
                            devices=[dict(id=k, name=v["name"]) for k, v in self.state["devices"].items()])

    def pair(self, server, body):
        with self.lock:
            if (server is not self.listener or not self.pair_code or self.attempts >= 8
                    or time.monotonic() >= self.expires):
                raise PermissionError
            verifier = body["verifier"]
            self.attempts += 1
            if not re.fullmatch("[a-f0-9]{64}", verifier):
                raise PermissionError
            # Bind both directions of the proof to this exact TLS certificate.
            def proof(role):
                msg = f"{role}:{self.pin}:{verifier}".encode("ascii")
                return hmac.digest(self.pair_code.encode("ascii"), msg, "sha256").hex()
            if not hmac.compare_digest(proof("phone"), body["proof"]):
                if self.attempts >= 8:
                    self.pair_code = ""
                raise PermissionError
            device = verifier[:16]
            record = dict(verifier=verifier, name=str(body["name"])[:60] or "Android")
            self.save(devices={**self.state["devices"], device: record})
            response = {"proof": proof("computer"), "library": self.pin}
            self.pair_code = ""
            return response

    def authenticate(self, server, request, header):
        if not re.fullmatch("Bearer [a-f0-9]{64}", header):
            raise PermissionError
        verifier = hashlib.sha256(header[7:].encode("ascii")).hexdigest()
        device = verifier[:16]
        with self.lock:
            record = self.state["devices"].get(device)
            if server is not self.listener or not record or not hmac.compare_digest(record["verifier"], verifier):
                raise PermissionError
            server.connections[request] = device
        return device


class PhoneServer(ThreadingHTTPServer):
    daemon_threads = False
    allow_reuse_address = False
    request_queue_size = 24

    def __init__(self, address, access, context):
        self.access, self.service, self.context = access, access.service, context
        self.slots = threading.BoundedSemaphore(16)
        self.connections = {}
        super().__init__(address, PhoneHandler)

    def verify_request(self, request, address):
        return private(address[0])

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            request.settimeout(10)
            conn = self.context.wrap_socket(request, server_side=True, do_handshake_on_connect=False)
            with self.access.lock:
                self.connections[conn] = None
            super().process_request(conn, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            with self.access.lock:
                self.connections.pop(request, None)
            self.slots.release()

    def handle_error(self, request, client_address):
        # Includes failed TLS handshakes. Do not log headers or bodies.
        pass

    def interrupt(self, device=None):
        with self.access.lock:
            for conn, owner in list(self.connections.items()):
                if device is None or owner == device:
                    try:
                        conn.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass


class PhoneHandler(Handler):
    def do_OPTIONS(self):
        self.send_error(403)

    def dispatch(self, write):
        self.close_connection = True
        try:
            self.handle_phone(write)
        except PermissionError:
            self.json({"error": "设备未授权、配对码已失效或此操作仅限电脑。"}, 403)
        except FileNotFoundError:
            self.json({"error": "文件不存在或已移除。"}, 404)
        except (ValueError, TypeError, KeyError) as exc:
            self.json({"error": self.server.service.error_message(exc)}, 400)
        except (ConnectionError, TimeoutError):
            pass
        except Exception:
            self.json({"error": "电脑处理失败，请检查电脑端任务。"}, 500)

    def handle_phone(self, write):
        svc, access = self.server.service, self.server.access
        if (svc.closed or "Origin" in self.headers or "Cookie" in self.headers or "Transfer-Encoding" in self.headers
                or self.headers.get("Host") != "%s:%d" % self.server.server_address
                or not self.path.startswith("/") or self.path.startswith("//")):
            raise PermissionError
        url = urlsplit(self.path)
        route, query = unquote(url.path), parse_qs(url.query, max_num_fields=100)
        length = int(self.headers.get("Content-Length", "-1"))
        if write and route == "/phone/pair" and 0 < length <= 1024:
            return self.json(access.pair(self.server, json.loads(self.rfile.read(length))))
        device = access.authenticate(self.server, self.connection, self.headers.get("Authorization", ""))
        page_id.set("phone-" + device + "-" + self.headers.get("X-Library-Page", "")[:36])
        owner = "android:" + hashlib.sha256(device.encode()).hexdigest()
        if not write:
            if route == "/phone/ready":
                return self.json(dict(ready=True, library=access.pin))
            if route in ("/phone/update", "/phone/update.apk"):
                target, release = android_update()
                if route == "/phone/update":
                    return self.json(release)
                if target is None or query.get("sha256") != [release["sha256"]]:
                    raise FileNotFoundError
                return self.file(target, target.name)
            if route == "/api/phone/drafts":
                with svc.lock:
                    now = time.monotonic()
                    drafts = []
                    for uid, batch in svc.uploads.items():
                        if (not batch.get("sealed") or not batch["files"] or batch.get("phone_owner")
                                or batch["state"] != "uploading"):
                            continue
                        name = ((batch.get("draft") or {}).get("group_name")
                                or (batch.get("capture") or {}).get("alias") or batch["files"][0].name)
                        drafts.append(dict(id="pc-" + uid, count=len(batch["files"]), name=name,
                                           busy=not svc.available_draft(batch, owner, now)))
                return self.json(dict(drafts=drafts, link=svc.phone_link_status(device)))
            if route.startswith(("/staged/", "/staged-avatar/")):
                parts = route.split("/", 3)
                uid = parts[2].removeprefix("pc-")
                with svc.lock:
                    batch = svc.uploads.get(uid, {})
                    if batch.get("editor_page") != owner or batch.get("state") != "uploading":
                        raise PermissionError
                    if parts[1] == "staged-avatar":
                        avatar = batch.get("avatar")
                        if not avatar:
                            raise FileNotFoundError
                    else:
                        if len(parts) != 4:
                            raise PermissionError
                        path = safe_path(batch["root"], parts[3])
                        if path not in batch["files"]:
                            raise PermissionError
                if parts[1] == "staged-avatar":
                    return self._send_content(*avatar)
                return self.file(path)
            if route.startswith("/api/") and route[5:] in READ:
                if route in ("/api/tools/page", "/api/storage/pixels"):
                    self.owned_result(device, query.get("id", [""])[0])
                    if route == "/api/storage/pixels" and query.get("review") != ["1"]:
                        raise PermissionError
                data = svc.get(route, query)
                if route == "/api/bootstrap":
                    data["token"] = "android"
                    data["settings"] = {k: v for k, v in data["settings"].items() if k in PREFS}
                if route == "/api/tasks":
                    for task in data["items"]:
                        if task.pop("phone_owner", None) != device:
                            task["read_only"] = True
                            task.pop("download", None)
                            if isinstance(task.get("result"), dict):
                                if task.get("tool"):
                                    task.pop("result", None)
                                else:
                                    task["result"] = {k: v for k, v in task["result"].items() if k != "download"}
                        task.pop("retryable", None)
                return self.json(data)
            if re.fullmatch(r"/(?:(?:media|thumb|preview|author-avatar)/[0-9]+|site-icon/[^/]+)", route):
                return self.serve_media(route, query)
            if re.fullmatch(r"/download/[a-f0-9]{32}/[^/\\]+", route):
                tid = route.split("/")[2]
                result = self.owned_result(device, tid)
                urls = [result.get("download"), result.get("sample"), result.get("preview"), *result.get("views", [])]
                if any(url and unquote(url) == route for url in urls):
                    return self.serve_media(route, query)
            raise PermissionError
        if route == "/api/tools/run":
            if self.headers.get_content_type() != "application/octet-stream":
                raise ValueError("请使用媒体工具提交文件。")
            return self.json(tool_jobs.receive(svc, self.rfile, length, self.media_path, phone_owner=device))
        if route == "/api/upload/file":
            uid, name = query["id"][0], query["name"][0]
            self.require_upload(uid, device)
            if (not 0 < length <= MAX_UPLOAD or "/" in name or "\\" in name or
                    Path(name).suffix.lower()[1:] not in importer.TYPE_MAP):
                raise ValueError("文件名、格式或大小不受支持。")
            # Never hold the shared library lock while waiting for a phone over Wi-Fi.
            with tempfile.TemporaryFile(dir=svc.root) as temp:
                remaining = length
                while remaining:
                    chunk = self.rfile.read(min(1024 * 1024, remaining))
                    if not chunk:
                        raise ValueError("上传中断")
                    temp.write(chunk)
                    remaining -= len(chunk)
                temp.seek(0)
                with svc.lock:
                    self.require_upload(uid, device)
                    result = svc.upload_file(uid, name, temp, length,
                                             phone_ms=self.headers.get("X-MFM-Received-Ms"))
                return self.json(result)
        if not 0 <= length <= 8 * 1024 * 1024:
            raise ValueError("请求过大")
        body = json.loads(self.rfile.read(length) or b"{}")
        if not isinstance(body, dict):
            raise ValueError("请求格式无效")
        if route == "/phone/files":
            filters = {key: body.get(key, []) for key in ("tags", "groups", "items")}
            if any(not isinstance(v, list) or len(v) > 1000 or any(type(i) is not int or i <= 0 for i in v)
                   for v in filters.values()):
                raise ValueError("请选择有效的离线范围，每类最多 1000 项。")
            rows = svc.db.mobile_files(int(body.get("after", 0)), favorites=body.get("favorites") is True,
                                       everything=body.get("all") is True, **filters)
            for row in rows:
                row["mime"] = mimetypes.guess_type(row.pop("file_name"))[0] or "application/octet-stream"
            return self.json(dict(items=rows, revision=svc.db.change_versions()[1]))
        if route == "/api/logs/event":
            return self.json({})
        if route == "/api/source-clip":
            return self.source_clip(body)
        if route == "/api/phone/tool-copy":
            return self.json(self.tool_copy(device, owner, body.get("id")))
        if route == "/api/phone/link":
            return self.json(svc.request_phone_link(device, body.get("url")))
        if route == "/api/phone/renew":
            with svc.lock:
                for key in body.get("ids", [])[:100]:
                    batch = svc.uploads.get(key.removeprefix("pc-"), {})
                    if batch.get("editor_page") == owner:
                        batch["last_seen"] = time.monotonic()
            return self.json({})
        if route in ("/api/phone/transfer", "/api/phone/receipt"):
            return self.json(self.transfer(route, device, body))
        if route == "/api/ai/tag/stream":
            from .web import ai_batch
            # Only computer drafts already handed to this device may be read together.
            page_id.set(owner)
            with svc.lock:
                for group in ai_batch.batches(body):
                    remote = re.fullmatch(r"pc-([0-9a-f]{32})", group["upload_id"])
                    if not remote:
                        raise ValueError("请先把手机本地批次传到电脑待导入，再接手打标。")
                    batch = svc.uploads.get(remote[1])
                    if (not batch or not batch.get("sealed") or batch.get("phone_owner")
                            or batch.get("editor_page") != owner):
                        raise PermissionError
                    group["upload_id"] = remote[1]
            return self.stream_tag_review(body, imports=True)
        remote = re.fullmatch(r"pc-([0-9a-f]{32})", str(body.get("upload_id", "")))
        if remote:
            if route not in ("/api/editor/upload", "/api/editor/draft", "/api/editor/handoff",
                             "/api/editor/remove-item", "/api/editor/save", "/api/upload/discard", "/api/ai/tag"):
                raise PermissionError
            page_id.set(owner)
            uid = body["upload_id"] = remote[1]
            with svc.lock:
                batch = svc.uploads.get(uid)
                if not batch or not batch.get("sealed") or batch.get("phone_owner"):
                    raise PermissionError
                if route == "/api/editor/upload":
                    if not svc.available_draft(batch, owner, time.monotonic()):
                        raise ValueError("此批次正在其他页面处理，请先在原编辑页交接。")
                    result = svc.post(route, body)
                    batch["manual_claim"] = True
                    batch.pop("to_desktop", None)
                    result["upload_id"] = "pc-" + uid
                elif batch.get("editor_page") != owner:
                    raise ValueError("此批次已交接，请重新打开。")
                else:
                    batch["last_seen"] = time.monotonic()
                    result = None
            if result is not None:
                return self.json(result)
        elif not route.startswith("/api/") or route[5:] not in WRITE:
            raise PermissionError
        if route == "/api/settings" and (set(body) - PREFS - {"expected"} or set(body.get("expected", {})) - PREFS):
            raise PermissionError
        if route == "/api/export" and body.get("kind") not in ("json", "media"):
            raise PermissionError
        if route == "/api/ai/models":
            if not body.get("id"):
                raise PermissionError
            body = {k: v for k, v in body.items() if k in (
                "id", "expected_base", "expected_format", "cached", "cached_only", "usage_model")}
        if route == "/api/ai/organize-tags/stream":
            return self.stream_tag_review(body)
        if route == "/api/task/cancel" and svc.tasks.get(body["id"], {}).get("phone_owner") != device:
            raise PermissionError
        if not remote and (body.get("upload_id") or route == "/api/upload/discard"):
            self.require_upload(body["upload_id"], device)
        if route == "/api/upload/start" and "from_tool" in body:
            raise PermissionError
        result = svc.post(route, body)
        if route == "/api/settings":
            result = {k: v for k, v in result.items() if k in PREFS}
        if route == "/api/upload/start":
            with svc.lock:
                svc.uploads[result["upload_id"]]["phone_owner"] = device
        if isinstance(result, dict) and "task_id" in result:
            with svc.lock:
                svc.tasks[result["task_id"]]["phone_owner"] = device
        return self.json(result)

    def owned_result(self, device, tid):
        svc = self.server.service
        with svc.lock:
            task = svc.tasks.get(tid, {})
            if task.get("phone_owner") != device or task.get("status") != "completed":
                raise PermissionError
            return task["result"]

    def tool_copy(self, device, owner, tid):
        """Open a regular PC draft from this device's output, without a Wi-Fi round trip."""
        svc = self.server.service
        result = self.owned_result(device, tid)
        url = unquote(result.get("download", ""))
        if not result.get("tool") or not url.startswith(f"/download/{tid}/"):
            raise ValueError("此结果不支持导入副本。")
        target = safe_path(svc.root / tid, url.split("/", 3)[3])
        if importer.media_type_for(target) == "other" or target.stat().st_size > 96 * tool_jobs.MIB:
            raise ValueError("仅支持导入 96 MiB 以内的单个媒体文件。")
        page_id.set(owner)
        uid = svc.post("/api/upload/start", {})["upload_id"]
        try:
            with svc.lock:
                svc.uploads[uid]["trace"]=svc.tasks.get(tid,{}).get("trace")
            with target.open("rb") as stream:
                svc.upload_file(uid, target.name, stream, target.stat().st_size)
            with svc.lock:
                svc.post("/api/upload/preview", {"upload_id": uid, "queue": True})
                svc.uploads[uid]["manual_claim"] = True
            return {"upload_id": "pc-" + uid}
        except Exception:
            svc.release_upload(uid)
            raise

    def transfer(self, route, device, body):
        """Seal a phone batch without submitting an import or writing library records."""
        svc = self.server.service
        client_id = body.get("client_id", "")
        if not re.fullmatch("[0-9a-f]{32}", client_id):
            raise ValueError("手机批次无效")
        receipt = hashlib.sha256((device + client_id).encode()).hexdigest()
        with svc.lock:
            existing = any(u.get("transfer") == receipt and not u.get("phone_owner")
                           for u in svc.uploads.values())
            if route == "/api/phone/receipt":
                return {"pending": existing}
            uid = body["upload_id"]
            self.require_upload(uid, device)
            if existing:
                svc.release_upload(uid)
                return {"pending": True}
            upload = svc.uploads[uid]
            if (upload["state"] != "uploading" or not upload["files"]
                    or len(upload["files"]) != body.get("count") or upload.get("sealed")):
                raise ValueError("请先完整上传本批文件")
            draft = body.get("draft")
            if draft:
                svc.post("/api/editor/draft", dict(draft, upload_id=uid))
            upload["transfer"] = receipt
            import_drafts.save_members(upload)
            upload.pop("phone_owner")
            upload.pop("editor_page", None)
            upload.update(sealed=True, pending_capture=True, manual_claim=True, to_desktop=True, capture_auto_open=False)
            return {"pending": True}

    def require_upload(self, uid, device):
        if self.server.service.uploads.get(uid, {}).get("phone_owner") != device:
            raise PermissionError
