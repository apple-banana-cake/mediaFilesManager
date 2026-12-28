"""Loopback-only, dependency-free HTTP adapter for the portable media library."""

import errno
import json
import mimetypes
import os
import re
import secrets
import select
import shutil
import sqlite3
import socket
import tempfile
import threading
import uuid
import html
import hashlib
import time
import queue
from contextvars import ContextVar, copy_context
from collections import OrderedDict, deque
from concurrent.futures import Future, ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

from .. import config_io, converter, exporter, importer, paths, settings, similar, storage_analysis
from ..folder_rules import metadata_for_file
from ..recovery import ReturnedTrash, remove_to_archive
from ..runtime import open_folder, reveal_file
from ..searcher import SearchSpec, count
from ..diagnostics import DiagnosticLog
from ..db import AITagCache
from ..library_lock import LibraryLock
from ..storage_maintenance import StorageMaintenance
from .editor_service import EditorService
from .playback import InlinePlayback, SEGMENT_SECONDS
from . import import_drafts, tool_jobs
from .thumb_index import BackgroundIndex
from . import ai_api, ai_batch, ai_cache, ai_rules, ai_tagging
from .links import png_image
from .bridge import CAPTURE_EXTENSION_ORIGIN, websocket

STATIC = Path(__file__).resolve().parent / "static"
# Only these assets are public. HTML with embedded connection data is handled separately.
STATIC_ASSETS = {
    "/": "index.html",
    "/favicon.ico": "app-icon.ico",
    "/image-viewer.js": "image-viewer.js",
    **{f"/{name}": name for name in """
        app-icon.svg dialog.js import-workspace.js import-tag-review.js app.js style.css
        scrollbars.css workspace.css controls.js management.js groups.js roaming.js playback.js desktop-playback.js
        settings-page.js extension-setup.js source-search.js source-search.css tools.js tools.css
        workshop.js workshop.css board.js board.css tool-flow.js reading.js habits.js organize.js versions.js tool-catalog.js phone-ui.js phone-ui.css
        ai-settings.js ai-rules.js ai-editor.js batch-tag-page.js ai-review.js authors.js
        authors.css editor.js quick-tags.js tag-search.js tag-pinyin.js editor.css links.js media-meta.js button-feedback.js tag-review.html
        tag-review.css tag-review.js tag-activity.js guide.html guide.css guide.js guide-content.js guide-images.js
        page-keys.js grid-speed.js discovery.js roam-home.js roam-reader.js roam-views.js roam-gallery.js roam-home.css
    """.split()},
}
BRIDGE_PORTS = {"web": (8765, 18765), "desktop": (8766, 18766)}
page_id = ContextVar("library_page", default="")
MAX_UPLOAD = 8 * 1024 ** 3
MAX_UPLOAD_BATCHES = 50
ANDROID_PAGE = re.compile(r"android:[a-f0-9]{64}")
REVIEW_BUSY = "标签整理正在使用标签库，请先保存或结束整理，再进行此操作。"
HTTP_LOG_PATH_WORDS = frozenset("""
    ack add ai alias annotations archives author-feed author-profile authors avatar bootstrap bridge
    cancel capture capture-result clear collection config convert cover cover-candidates delete delete-absent-records
    detail diagnostics discard editor error event export extension file finish group groups health icons image
    import inspect items logs maintenance manage media member members models move options pair prepare
    preview profiles rebuild-thumbs redo refresh remove remove-item rename report request restore retry reveal-file
    roam discover save scan selection settings setup shutdown similar socket start status storage tag tags task tasks
    source-clip test themes undo upload absent-records
""".split())

# Identify the code loaded into this process, rather than silently reusing stale code.
_APP = STATIC.parents[2]
_REVISION_PATTERNS = (
    "main.py", "src/*.py", "src/web/*.py", "src/web/static/*.html", "src/web/static/*.js",
    "src/web/static/*.css", "src/web/static/*.svg", "extension/manifest.json", "extension/*.js",
    "extension/*.css", "extension/*.html",
)
_revision = hashlib.sha256()
for _path in sorted(path for pattern in _REVISION_PATTERNS for path in _APP.glob(pattern)):
    _revision.update(_path.relative_to(_APP).as_posix().encode() + b"\0")
    _revision.update(_path.read_bytes())
BUILD_ID = _revision.hexdigest()[:16]


def safe_path(root, relative):
    root = Path(root).resolve()
    candidate = (root / relative).resolve()
    if not candidate.is_relative_to(root) or candidate == root:
        raise ValueError("文件路径超出允许范围")
    return candidate


def extension_directory():
    folder = safe_path(_APP, "extension")
    if folder != _APP / "extension" or not safe_path(folder, "manifest.json").is_file():
        raise ValueError("未找到项目自带的 Chrome 扩展，请重新解压完整项目。")
    return folder


def extension_setup(body):
    if body and (set(body) != {"open"} or body["open"] is not True):
        raise ValueError("只可查看或打开当前项目的扩展目录")
    folder = extension_directory()
    try:
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        version = manifest["version"]
        if not isinstance(version, str) or not re.fullmatch(r"\d+(?:\.\d+){0,3}", version):
            raise ValueError()
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ValueError("扩展清单损坏，请重新解压完整项目。") from exc
    # A one-file executable may unpack its resources outside the installation.
    # Never point Chrome at a temporary directory that disappears on exit.
    persistent = folder.is_relative_to(paths.APP_DIR.resolve())
    if body.get("open"):
        if not persistent:
            raise ValueError("请先将扩展 ZIP 解压到项目内的固定目录。")
        try:
            open_folder(folder)
        except OSError as exc:
            raise ValueError("无法打开扩展目录，请复制路径后手动打开。") from exc
    return dict(directory=str(folder) if persistent else "", version=version)


def ids(value):
    if not isinstance(value, list) or len(value) > 60 or any(type(v) is not int or v < 1 for v in value):
        raise ValueError("请选择当前页的媒体（最多 60 项）")
    return list(dict.fromkeys(value))


def name(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 300:
        raise ValueError("名称不能为空，且不能超过 300 字符")
    return value.strip()


class LibraryService(EditorService):
    def __init__(self, database, diagnostics=None, *, runtime_mode="web", mutations=None):
        self.runtime_mode = runtime_mode
        self.db = database
        self.library_id = paths.library_id(database.path)
        self.token = secrets.token_urlsafe(32)
        self.temp = tempfile.TemporaryDirectory(prefix="mfm_web_")
        self.root = Path(self.temp.name)
        self.lock = threading.RLock()
        self.mutations = mutations or threading.Lock()
        self.sync_lock = threading.Lock()
        self.db_version, self.library_revision = database.change_versions()
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="library")
        self.tasks = {}
        self.ai_connections = ai_api.Connections()
        self.ai_rules = ai_rules.RuleBook()
        self.ai_catalogs = ai_api.ModelCatalogs()
        self.ai_results = ai_cache.TagResults(AITagCache(database.path))
        self.ai_protocols = ai_cache.ProtocolHints()
        self.ai_slots = threading.BoundedSemaphore(2)
        self.tag_review = None
        self.tag_writers = 0
        self.uploads = {}
        self.requested_desktop_draft = None
        self.requested_desktop_item = None
        self.retired_upload_dirs = set()
        self.upload_cleanup_timer = None
        self.undo = []
        self.redo = []
        self.revision = 0
        self.last_writer = ""
        self.previous_writer_revision = 0
        self.closed = False
        self.returned_trash = ReturnedTrash()
        self.trash_future = None
        self.next_trash_check = 0
        self.stop_trash_checks = threading.Event()
        self.previews = OrderedDict()
        self.pending_previews = {}
        self.preview_bytes = 0
        self.network_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="site-icons")
        self.icon_scopes = set()
        self.icon_future = None
        self.bridge_queue = None
        self.phone_links = {}
        self.desktop_pair_prompt = None
        self.pending_pair = None
        self.bridge_error = ""
        self.capture_errors = deque(maxlen=16)
        self.capture_error_revision = 0
        self.bridge_seen = 0
        self.icon_revision = 0
        # Keep pairing across restarts without sharing a credential between the two modes.
        key_path = database.path.parent / (".bridge-" + runtime_mode + ".key")
        try:
            self.bridge_key = key_path.read_text(encoding="ascii").strip()
        except FileNotFoundError:
            self.bridge_key = (settings.get("bridge_key") if runtime_mode == "web" else "") or secrets.token_urlsafe(32)
            key_path.write_text(self.bridge_key, encoding="ascii")
        self.instance_id = uuid.uuid4().hex
        self.observed_settings = self.visible_settings()
        self.bridge_diagnostic = {"phase": "waiting", "message": "等待 Chrome 采集扩展自动连接。", "extension_version": ""}
        self.decode_slots = threading.BoundedSemaphore(2)
        self.inline_playback = InlinePlayback()
        self.diagnostics = diagnostics or DiagnosticLog()
        self.diagnostics.secrets = (self.token, self.bridge_key)
        self.diagnostics.event("service.start", version=BUILD_ID)
        self.drafts = import_drafts.ImportDrafts(database.path, runtime_mode)
        with self.lock:
            self.drafts.restore(self, MAX_UPLOAD_BATCHES)
        self.storage = StorageMaintenance(self.db, self.mutations.locked, self.diagnostics,
                                          mutation_lock=self.mutations)
        from ..mobile import MobileAccess
        self.mobile = MobileAccess(self)
        self.thumb_index = BackgroundIndex(self.db, self.storage.library_gate, self.mutations.locked, self.diagnostics)

    def close(self, wait_for_requests=None):
        with self.lock:
            self.closed = True
            self.stop_trash_checks.set()
            if self.upload_cleanup_timer is not None:
                self.upload_cleanup_timer.cancel()
            for task in self.tasks.values():
                task["cancel"].set()
        self.mobile.close()
        if wait_for_requests is not None:
            wait_for_requests()
        self.thumb_index.close()
        self.storage.close()
        self.pool.shutdown(wait=True)
        self.network_pool.shutdown(wait=True)
        for uid, upload in list(self.uploads.items()):
            if not upload["files"] or upload["state"] in ("capturing", "processing") or not any(
                    importer.media_type_for(p) != "other" for p in upload["files"]):
                self.release_upload(uid)
        try:
            self.temp.cleanup()
        except PermissionError as exc:
            # An external program can still own a Windows file handle after
            # our requests and workers have stopped.
            self.diagnostics.event("service.cleanup_failed", "WARNING", error=str(exc))
        self.diagnostics.event("service.stop")
        self.diagnostics.close()

    def send_bridge(self, action, **fields):
        if self.bridge_queue is None:
            raise ValueError("尚未连上 Chrome 采集扩展。请确认新版扩展已启用，打开作品面板即可立即检测两端。")
        try:
            self.bridge_queue.put_nowait(dict(type=action, **fields))
        except queue.Full:
            raise ValueError("正在等待浏览器响应，请稍后重试")

    def bridge_info(self):
        return dict(application="media-files-manager", protocol=2, key=self.bridge_key,
                    instance=self.instance_id, mode=self.runtime_mode)

    def pair_desktop(self, origin, body):
        challenge = body.get("challenge")
        if not isinstance(challenge, str) or not re.fullmatch(r"[0-9a-f]{32}", challenge):
            raise ValueError("连接请求无效，请重新打开扩展")
        with self.lock:
            if self.closed or self.runtime_mode != "desktop" or self.desktop_pair_prompt is None:
                raise ValueError("此地址没有可配对的桌面窗口")
            now = time.monotonic()
            pair = self.pending_pair
            if pair and pair["expires"] <= now:
                self.pending_pair = pair = None
            if pair and (pair["origin"] != origin or not secrets.compare_digest(pair["challenge"], challenge)):
                raise ValueError("桌面版正在核对另一条连接请求，请先处理该请求")
            if pair is None:
                if body.get("begin") is not True:
                    raise ValueError("连接请求已结束，请重新连接")
                self.pending_pair = pair = dict(origin=origin, challenge=challenge, expires=now+60, allowed=None)
                self.desktop_pair_prompt(challenge)
            if pair["allowed"] is None:
                return {"pending": True}
            self.pending_pair = None
            if not pair["allowed"]:
                raise PermissionError("桌面窗口已拒绝连接")
            return self.bridge_info()

    def decide_pair(self, challenge, allowed):
        with self.lock:
            pair = self.pending_pair
            if pair and pair["allowed"] is None and pair["challenge"] == challenge and pair["expires"] > time.monotonic():
                pair["allowed"] = allowed

    def rows(self, rows):
        result = [{k: v for k, v in dict(row).items() if k != 'source_context'} for row in rows]
        authors = self.db.authors_by_media([r["id"] for r in result])
        groups = self.db.group_summaries([r["id"] for r in result if r["media_type"] == "group"])
        for row in result:
            row["authors"] = authors.get(row["id"], [])
            if row["id"] in groups:
                row["group"] = groups[row["id"]]
        return result

    def client_settings(self):
        prefs = {**settings.load(), "bridge_key": self.bridge_key}
        for key in ("floating_enabled", "floating_position"):
            desktop_value = prefs.pop("desktop_" + key)
            if self.runtime_mode == "desktop":
                prefs[key] = desktop_value
        return prefs

    def visible_settings(self):
        prefs = self.client_settings()
        # Dragging the native ball does not change any page controls.
        prefs.pop("floating_position", None)
        return prefs

    def observe_changes(self):
        # Keep slow database reads out of the service lock (also used by task
        # progress callbacks). Serialize snapshots from overlapping page polls.
        with self.sync_lock:
            version, revision = self.db.change_versions()
            prefs = self.visible_settings()
            external = version != self.db_version
            changed = external and revision != self.library_revision
            storage_changed = any(prefs[k] != self.observed_settings[k]
                                  for k in settings.STORAGE_KEYS)
            if changed or prefs != self.observed_settings:
                with self.lock:
                    self.last_writer = ""
                    self.revision += 1
                    self.previous_writer_revision = self.revision
            self.observed_settings = prefs
            self.db_version, self.library_revision = version, revision
            if changed or storage_changed:
                self.storage.request(peer=True)
            elif external:
                self.storage.refresh_usage()

    def metadata(self):
        revision = self.revision
        tags, categories = self.db.web_taxonomy()
        return dict(token=self.token, revision=revision, integrity_ok=self.db.integrity_ok,
                    library_id=self.library_id,
                    stats=self.db.web_stats(), tags=tags, categories=categories,
                    tool_types={key:info[3] for key, info in tool_jobs.TOOLS.items()},
                    disk_usage=self.storage.usage(),
                    authors=self.db.web_authors(),
                    platforms=[dict(r) for r in self.db.list_platforms()],
                    collections=self.db.list_collections(), batches=self.db.list_import_batches(summary=True),
                    settings=self.client_settings(), ffmpeg=converter.ffmpeg_available(), demo=getattr(self, "demo", False))

    def roam_overview(self, seed, previous, older_only):
        recent = self.db.web_media(SearchSpec(collection="recent"), limit=5, available_only=True)
        fresh = {row["id"] for row in recent}
        candidates = self.db.roam_discovery("older", seed, previous, [], None, 50, SearchSpec(),
                                             SearchSpec(), limit=24, omit=tuple(fresh))
        authors = self.db.authors_by_media([row["id"] for row in candidates])
        tags = {row["id"]: self.db.get_tag_ids_for_media(row["id"]) for row in candidates}
        seen_authors, seen_tags, picked = set(), set(), []
        while candidates and len(picked) < 5:
            def diversity(row):
                mid = row["id"]
                return (mid in previous,
                        any(a["id"] in seen_authors for a in authors.get(mid, [])),
                        len(tags[mid] & seen_tags))

            best = min(candidates, key=diversity)
            candidates.remove(best)
            picked.append(best)
            seen_authors.update(a["id"] for a in authors.get(best["id"], []))
            seen_tags.update(tags[best["id"]])
        result = {"older": self.rows(picked)}
        if not older_only:
            result.update(
                recent=self.rows(recent),
                related=self.rows(self.db.web_roam_related(5)),
                authors=self.db.list_authors_with_cover(limit=5, with_works=True),
            )
        return result

    def discover(self, body):
        mode = body.get("mode", "mix")
        if mode not in ("time", "random", "anniversary", "surprise", "similar", "forgotten", "mix"):
            raise ValueError("请选择发现方式")
        seed = body.get("seed", 1)
        anchor = body.get("anchor")
        explore = body.get("explore", 50)
        if type(seed) is not int or type(explore) is not int or not 0 <= explore <= 100:
            raise ValueError("漫游参数无效")
        if mode == "similar" and (type(anchor) is not int or not 0 < anchor < 2**63 or not self.db.get_media(anchor)):
            raise ValueError("请从一件已有作品的详情进入相似延伸")
        history = body.get("history", [])
        if (not isinstance(history, list) or len(history) > 300
                or any(type(i) is not int or not 0 < i < 2**63 for i in history)):
            raise ValueError("浏览记录无效")
        previous = ids(body.get("previous", []))
        if any(i >= 2**63 for i in previous):
            raise ValueError("漫游记录无效")
        scope = SearchSpec.from_dict(body.get("scope", {}))
        filters = SearchSpec.from_dict(body.get("filters", {}))
        rows = self.db.roam_discovery(mode, seed, previous, history, anchor, explore, scope, filters)
        return dict(items=self.rows(rows))

    def roam_theme_covers(self, tag_ids, collection_ids, summaries=False, rules=()):
        covers = {}
        used = set()

        def add_cover(key, spec):
            rows = self.db.web_media(spec, limit=8, available_only=True, search_metadata=True)
            if summaries:
                ordered = sorted(rows, key=lambda row: row["id"] in used)
                selected = [row["id"] for row in ordered[:3]]
                if selected:
                    used.add(selected[0])
                total = self.db.count_media(spec.media_type, spec.keyword, spec.tag_ids,
                                            search_metadata=True, **spec.extra_filters())
                covers[key] = dict(ids=selected, total=total)
                return
            if not rows:
                return
            cover = next((row["id"] for row in rows if row["id"] not in used), rows[0]["id"])
            covers[key] = cover
            used.add(cover)

        for collection in self.db.list_collections() if collection_ids else ():
            cid = collection["id"]
            if cid in collection_ids:
                add_cover(f"collection:{cid}", SearchSpec.from_dict(json.loads(collection["spec"])))
        for tag_id in tag_ids:
            add_cover(f"tag:{tag_id}", SearchSpec(tag_ids=[tag_id]))
        for rule in rules:
            if rule in ('favorites', 'recent', 'video'):
                add_cover('rule:' + rule, SearchSpec(media_type='video') if rule == 'video' else SearchSpec(collection=rule))
        return covers

    def version_cards(self, mids):
        if not mids or any(mid>=2**63 for mid in mids):
            raise ValueError("请选择要对比的图片。")
        cards = []
        for row in self.db.get_media_many(mids):
            mid = row["id"]
            if row["media_type"]!="image":
                raise ValueError("版本管理仅支持静态图片。")
            cards.append(dict(id=mid, name=row["alias"] or row["original_name"], original=row["original_name"],
                              size=row["lossy_size"] or row["file_size"], width=row["width"], height=row["height"],
                              notes=row["notes"], description=row["description"], favorite=bool(row["favorite"]),
                              tags=[dict(id=t["id"],name=t["name"],category=t["category_name"]) for t in self.db.get_tags_for_media(mid)],
                              authors=[a["name"] for a in self.db.get_authors_for_media(mid)],
                              sources=[link["url"] for link in self.db.get_links("media",mid)]))
        if len(cards)!=len(mids):
            raise ValueError("图片已移除，请刷新。")
        return cards

    def detail(self, mid):
        row = self.db.get_media(mid)
        if row is None:
            raise FileNotFoundError("媒体不存在或已移除")
        folder = self.db.group_folder_relative(mid) if row['media_type'] == 'group' else None
        versions = self.db.version_members(mid) if row["media_type"]=="image" else []
        return {**dict(row), "history": self.db.media_history(mid), "versions": versions if len(versions)>1 else [], "disk_folder": f"data/{folder}" if folder else None,
                "marks": self.db.video_marks(mid) if row["media_type"]=="video" else [],
                "tags": [dict(r) for r in self.db.get_tags_for_media(mid)],
                "source_context": json.loads(row['source_context']),
                "authors": self.db.get_authors_for_media(mid),
                "links": self.db.get_links("media", mid),
                "member_count": self.db.count_group_items(mid) if row["media_type"] == "group" else 0,
                "group": self.db.group_summaries([mid]).get(mid) if row["media_type"] == "group" else None,
                "formats": converter.formats_for(row["media_type"], source=row["rel_path"])}

    @staticmethod
    def preview_jpeg(source, kind, size, *, representative=False):
        from PySide6.QtCore import QBuffer, QIODevice, QSize
        from ..preview import decode_original
        image = decode_original(source, kind, QSize(size, size), representative=representative)
        if image.isNull():
            raise ValueError("无法解码该媒体的画面")
        buffer = QBuffer()
        buffer.open(QIODevice.WriteOnly)
        if not image.save(buffer, "JPEG", 86):
            raise ValueError("无法生成媒体预览")
        return bytes(buffer.data())

    def preview(self, row, *, high_density=False):
        """Use the shared scaled original decoder; two decodes, bounded cache."""
        source = safe_path(paths.DATA_DIR, row["rel_path"])
        if not source.is_relative_to(paths.MEDIA_DIR.resolve()):
            raise PermissionError("媒体路径无效")
        stat = source.stat()
        size = 2560 if high_density and row["media_type"] in ("video", "animation") else 1280
        key = (str(source), stat.st_ino, stat.st_mtime_ns, stat.st_size, row["media_type"], size)
        with self.lock:
            if key in self.previews:
                self.previews.move_to_end(key)
                return self.previews[key]
            pending = self.pending_previews.get(key)
            if pending is None:
                future = self.pending_previews[key] = Future()
        if pending is not None:
            return pending.result()
        try:
            with self.decode_slots:
                try:
                    content = self.preview_jpeg(source, row["media_type"], size)
                except ValueError as exc:
                    raise FileNotFoundError("无法生成原文件预览") from exc
            with self.lock:
                self.previews[key] = content
                self.preview_bytes += len(content)
                while self.preview_bytes > 38 * 1024 * 1024 or len(self.previews) > 128:
                    _, old = self.previews.popitem(last=False)
                    self.preview_bytes -= len(old)
            future.set_result(content)
            return content
        except BaseException as error:
            future.set_exception(error)
            raise
        finally:
            with self.lock:
                del self.pending_previews[key]

    @staticmethod
    def task_info(task, summary=False):
        info = {k: v for k, v in task.items()
                if k not in ("cancel", "work", "source_dir", "run_cancelled", "on_cancel", "input_task", "trace")}
        if "pixel_pages" in info.get("result", {}):
            info["result"] = {k: v for k, v in info["result"].items() if k != "pixel_pages"}
            info["pixel_count"] = info["result"]["pixel_count"]
        if summary:
            result = info.pop("result", {})
            if "import_tag_overlap" in info:
                info["import_tag_overlap"] = True
            if "imported" in result:
                info["counts"] = {k: len(result.get(k, [])) for k in ("imported", "duplicates", "failed")}
            if "groups" in result:
                info["group_count"] = len(result["groups"])
            if isinstance(result.get("done"), int) and isinstance(result.get("failed"), int):
                info["rebuilt"] = result["done"] - result["failed"]
                info["failed"] = result["failed"]
            if result.get("download"):
                info["download"] = result["download"]
            if result.get("summary", {}).get("missing"):
                info["missing"] = result["summary"]["missing"]
        return info

    def get(self, route, query):
        def param(key, default=""):
            return query.get(key, [default])[0]

        offset = max(0, int(param("offset", "0")))
        if route == "/api/health":
            return dict(application="media-files-manager", version=2, bridge_protocol=2,
                        build=BUILD_ID, library_id=self.library_id, runtime_mode=self.runtime_mode, demo=getattr(self, "demo", False))
        if route == "/api/logs":
            return self.diagnostics.snapshot(param("limit", "200"))
        if route == "/api/tools/selection":
            return tool_jobs.selection(self.db, [int(v) for v in param("ids").split(",") if v])
        if route == "/api/tools/picker":
            kinds = tool_jobs.TOOLS[param("tool")][3]
            if not kinds:
                raise ValueError("此工具无需选择文件。")
            return self.db.tool_picker(kinds, param("q")[:300], min(offset, 2**31-1))
        if route == "/api/tools/page":
            tid, index = param("id"), int(param("page", 0))
            with self.lock:
                task = self.tasks.get(tid, {})
                if (not task.get("tool") or task["status"] != "completed" or
                        not 0 <= index < task["result"].get("pages", 0)):
                    raise ValueError("结果已过期，请重新检查。")
                file = safe_path(self.root, f"{tid}/page-{index}.json")
                batch = json.loads(file.read_text(encoding="utf-8"))
            current = {row["id"]: row for row in self.db.get_media_many([mid for mid, _ in batch])}
            return dict(items=[dict(id=mid, reason=reason, name=(current[mid]["alias"] or
                current[mid]["original_name"] or "未命名") if mid in current else "记录已移除",
                available=mid in current) for mid, reason in batch])
        if route == "/api/storage/status":
            return self.storage.snapshot()
        if route in ("/api/storage/pixels", "/api/similar"):
            similar_query = route == "/api/similar"
            if similar_query and not param("id"):
                return dict(comparable_images=self.db.comparable_image_count())
            with self.lock:
                task = self.tasks.get(param("id"), {})
                result = task.get("result", {})
            if task.get("status") != "completed" or ("groups" if similar_query else "pixel_pages") not in result:
                raise ValueError("没有可用的查重结果，请重新检查。")
            index = int(param("page", 0))
            if similar_query or param("review") == "1":
                return storage_analysis.comparison_page(self.db, result, index)
            return storage_analysis.pixel_page(self.db, result["pixel_pages"], index)
        if route == "/api/settings/maintenance":
            return dict(missing_files=self.db.count_missing(),
                        comparable_images=self.db.comparable_image_count(),
                        missing_thumbnails=config_io.missing_thumbnail_count(self.db),
                        log_bytes=self.diagnostics.disk_bytes())
        if route == "/api/settings/absent-records":
            return self.db.absent_records(offset)
        if route == "/api/icons/status":
            counts = self.db.icon_counts()
            with self.lock:
                active = self.icon_future is not None and not self.icon_future.done()
            return dict(total=sum(counts.values()), failed=counts.get("failed", 0),
                        pending=counts.get("pending", 0), active=active)
        if route == "/api/capture/status":
            return self._capture_status(query, param)
        if route == "/api/bootstrap":
            if param("initial") == "1":
                # Capture the task baseline first. Finishes during/after metadata
                # loading will still be observed by the browser's first poll.
                with self.lock:
                    states = [{"id": t["id"], "status": t["status"]}
                              for t in reversed(list(self.tasks.values()))]
                    review_busy = bool(self.current_tag_review())
                return {**self.metadata(), "task_states": states, "tag_review_busy": review_busy}
            return self.metadata()
        if route == "/api/media":
            spec = SearchSpec.from_dict(json.loads(param("spec", "{}")))
            rows, total = self.db.web_library_page(spec, offset, 60, param("sort"))
            return dict(items=self.rows(rows), total=total, offset=offset)
        if route == "/api/roam/items":
            scope = SearchSpec.from_dict(json.loads(param("scope", "{}")))
            filters = SearchSpec.from_dict(json.loads(param("filters", "{}")))
            return self.db.roam_page(scope, filters, offset, param("sort"), param("month"),
                                     param("timeline") == "1", int(param("seed")) if param("seed") else None,
                                     tuple(dict.fromkeys(int(v) for v in param("lead").split(",")[:15] if v)))
        if route == "/api/roam":
            seed = int(param("seed", "0"))
            previous = [int(value) for value in param("previous").split(",")[:60] if value]
            if any(i <= 0 or i >= 2**63 for i in previous):
                raise ValueError("漫游记录无效")
            return self.roam_overview(seed, previous, param("section") == "older")
        if route == "/api/roam/themes":
            tag_ids = dict.fromkeys(int(value) for value in param("tags").split(",")[:12] if value)
            collection_ids = {int(value) for value in param("collections").split(",")[:12] if value}
            return self.roam_theme_covers(tag_ids, collection_ids, param("format") == "summary",
                                          param("rules").split(",")[:3])
        if route == "/api/boards":
            bid=int(param("id",0))
            if not 0<=bid<2**63:
                raise ValueError("画板编号无效。")
            return self.db.boards(bid)
        if route == "/api/reading":
            return dict(position=self.db.reading_position())
        if route == "/api/organize":
            return self.db.organize_page(param("focus","later"),offset)
        if route == "/api/versions":
            groups = self.db.version_lists(param("ignored")=="1",offset)
            labels = {r["id"]:r["alias"] or r["original_name"] for r in self.db.get_media_many(
                list(dict.fromkeys(mid for group in groups[:12] for mid in group)))}
            return dict(groups=[[dict(id=mid,name=labels[mid]) for mid in group if mid in labels]
                                for group in groups[:12]],more=len(groups)>12)
        if route == "/api/detail":
            row = self.detail(int(param("id")))
            if param("roam") == "1" and row["media_type"] == "group":
                row["cover"] = self.db.roam_group_covers([row["id"]]).get(row["id"])
            return row
        if route == "/api/members":
            return self._group_members(param, offset)
        if route == "/api/groups":
            spec = SearchSpec(media_type="group", keyword=param("keyword"))
            return dict(items=self.rows(self.db.web_media(spec, offset, 60)), total=count(self.db, spec))
        if route == "/api/authors":
            keyword = param("keyword")
            authors = self.db.list_authors_with_cover(keyword, offset, 60)
            return dict(items=[{**r, "platforms": [dict(p) for p in self.db.get_author_platforms(r["id"])]}
                               for r in authors], total=self.db.count_authors(keyword))
        if route == "/api/author-profile":
            aid = int(param("id"))
            row = self.db.get_author(aid)
            if row is None:
                raise FileNotFoundError("发布者不存在")
            return {**dict(row), "aliases": self.db.author_aliases(aid), "links": self.db.get_links("author", aid), "has_avatar": bool(self.db.avatar_data(aid)), "platforms": [dict(r) for r in self.db.get_author_platforms(aid)]}
        if route == "/api/author-feed":
            return self._author_feed(param, offset)
        if route == "/api/cover-candidates":
            rows, total = self.db.web_cover_candidates(param("keyword"), offset, param("images_only") == "1")
            return dict(items=[dict(r) for r in rows], total=total)
        if route == "/api/archives":
            rows, total = self.db.web_archives(offset)
            return dict(items=rows, total=total)
        if route == "/api/tasks":
            return self._list_tasks(param)
        raise FileNotFoundError("接口不存在")

    def _capture_status(self, query, param):
        """Renew this page's drafts and deliver explicit desktop requests once."""
        with self.lock:
            now = time.monotonic()
            owner = page_id.get()
            closing = param("closing", "")
            if closing in ("service", "window"):
                return {"pending_count": sum(
                    (bool(u.get("capture")) or bool(u["files"]))
                    and (closing == "service" or not u.get("editor_page") or u["editor_page"].startswith("desktop-")
                         or now - u["last_seen"] > 120)
                    for u in self.uploads.values())}
            editing = set(query.get("editing", []))
            drafts = []
            for uid, upload in self.uploads.items():
                if upload["state"] != "uploading":
                    continue
                mine = bool(owner and upload.get("editor_page") == owner)
                if mine:
                    upload["last_seen"] = now
                    if uid in editing:
                        continue
                if self.available_draft(upload, owner, now):
                    files = upload["files"]
                    name = (upload.get("capture") or {}).get("alias") or (files[0].name if files else "")
                    drafts.append(dict(id=uid, name=name, auto_open=upload.get("capture_auto_open", True)))
                    if self.manual_open_only(upload):
                        drafts[-1]["manual"] = True
                    if upload.get("restored"):
                        drafts[-1]["restored"] = True
            after_error = int(param("after_error", "0"))
            errors = [msg for revision, msg in self.capture_errors if revision > after_error]
            requested = item = None
            if owner.startswith("desktop-"):
                requested = self.requested_desktop_draft
                self.requested_desktop_draft = None
                item, self.requested_desktop_item = self.requested_desktop_item, None
            return dict(upload_id=drafts[0]["id"] if drafts else None, drafts=drafts, requested=requested, requested_item=item,
                        errors=errors, error_revision=self.capture_error_revision,
                        error=self.bridge_error, connected=self.bridge_queue is not None,
                        icon_revision=self.icon_revision, connection=self.bridge_diagnostic)

    def _group_members(self, param, offset):
        mid = int(param("id"))
        row = self.db.get_media(mid)
        if row is None or row["media_type"] != "group":
            raise FileNotFoundError("组不存在")
        limit = max(1, min(60, int(param("limit", "60"))))
        if param('focus'):
            ordinal = self.db.group_member_index(mid, int(param('focus')))
            if ordinal is None:
                raise ValueError('该媒体已不在此组中，请重新打开编辑页')
            offset = ordinal // limit * limit
        members = self.db.group_page(mid, offset, limit)
        return dict(items=([self.detail(r['id']) for r in members] if param('details') == '1' else self.rows(members)),
                    total=self.db.count_group_items(mid), offset=offset)

    def _author_feed(self, param, offset):
        aid = int(param("author_id")) if param("author_id") else None
        empty_only = aid is None and param("empty_only") == "1"
        if aid is not None:
            authors = self.db.list_authors_with_cover(author_id=aid, limit=1)
            if not authors:
                raise FileNotFoundError("发布者不存在")
        else:
            authors = self.db.list_authors_with_cover(param("keyword"), offset, 6, empty_only=empty_only)
        result = []
        for author in authors:
            spec = SearchSpec(author_id=author["id"], keyword=param("keyword") if aid else "")
            works = [] if empty_only else self.db.web_media(spec, max(0, int(param("work_offset", "0"))) if aid else 0, 12 if aid else 4, sort="published")
            result.append({**author, "links": self.db.get_links("author", author["id"]), "has_avatar": bool(not author["cover_media_id"] and self.db.avatar_data(author["id"])), "platforms": [dict(r) for r in self.db.get_author_platforms(author["id"])],
                           "works": self.rows(works), "work_total": 0 if empty_only else count(self.db, spec)})
        return dict(items=result, total=1 if aid else self.db.count_authors(param("keyword"), empty_only=empty_only))

    def _list_tasks(self, param):
        if tid := param("id"):
            with self.lock:
                task = self.tasks.get(tid)
                return {"items": [self.task_info(task)] if task else []}
        summary = param("summary") == "1"
        self.observe_changes()
        with self.lock:
            now = time.monotonic()
            review = self.current_tag_review()
            if review and review["owner"] == page_id.get() and param("review") == review["id"]:
                review["seen"] = now
            if (not self.closed and now >= self.next_trash_check
                    and (self.trash_future is None or self.trash_future.done())):
                self.next_trash_check = now + 3
                self.trash_future = self.pool.submit(self.check_returned_trash)
            return {"items": [self.task_info(t, summary) for t in reversed(self.tasks.values())],
                    "tag_review_busy": bool(review),
                    "tag_review_owned": bool(self.owns_review(review, param("review"))),
                    "external_revision": self.previous_writer_revision if self.last_writer == page_id.get() else self.revision,
                    "undo": any(e[3] == page_id.get() for e in self.undo),
                    "redo": any(e[3] == page_id.get() for e in self.redo), "disk_usage": self.storage.usage()}

    def check_returned_trash(self):
        def restored():
            with self.lock:
                self.revision += 1
                self.previous_writer_revision = self.revision
                self.last_writer = ""
            self.storage.request()
            self.thumb_index.pending.set()

        try:
            self.returned_trash.reconcile(self.db, self.mutations, self.stop_trash_checks, restored)
        except Exception as error:
            self.diagnostics.event("recovery.check_failed", "WARNING", error_type=type(error).__name__)

    def submit(self, title, work, *, retain_task=None, writes_tags=False, private=False, refresh_library=True):
        with self.lock:
            if self.closed or sum(t["status"] in ("queued", "running") for t in self.tasks.values()) >= 16:
                raise ValueError("后台队列已满，请等待任务结束")
            protected = {retain_task}
            protected.update(t.get("input_task") for t in self.tasks.values() if t["status"] in ("queued", "running"))
            while len(self.tasks) >= 100:
                old = next((key for key, t in self.tasks.items()
                            if key not in protected and t["status"] not in ("queued", "running")), None)
                if old is None:
                    raise ValueError("任务记录正在使用中，请稍后重试。")
                shutil.rmtree(self.root / old, ignore_errors=True)
                if self.tasks[old].get("source_dir"):
                    shutil.rmtree(self.tasks[old]["source_dir"], ignore_errors=True)
                del self.tasks[old]
            tid = uuid.uuid4().hex
            self.tasks[tid] = dict(id=tid, title=title, status="queued", progress=0, writes_tags=writes_tags,
                                   refresh_library=refresh_library and not private,
                                   message="等待执行", cancel=threading.Event(), work=work)
        self.pool.submit(copy_context().run, self.run_task, tid, private)
        return {"task_id": tid}

    def run_task(self, tid, private=False):
        task = self.tasks[tid]

        def progress(done, total=100, label=""):
            with self.lock:
                task.update(progress=min(100, int(done * 100 / total)) if total else 0, message=str(label))

        def cancel_queued():
            # The submitter installs cleanup hooks while holding the service lock.
            with self.lock:
                cleanup = task.pop("on_cancel", None)
                task.pop("work", None)
                task["refresh_library"] = False
            if cleanup:
                cleanup()
            with self.lock:
                task.update(status="cancelled", message="服务已退出" if self.closed else "已取消")

        try:
            if not private:
                while not self.mutations.acquire(timeout=.2):
                    if self.closed or (task["cancel"].is_set() and not task.get("run_cancelled")):
                        cancel_queued()
                        return
            try:
                if task["cancel"].is_set() and not task.get("run_cancelled"):
                    cancel_queued()
                    return
                with self.lock:
                    task.update(status="running", message="正在处理")
                self.diagnostics.event("task.started", task_id=tid, kind=task['title'])
                result = task["work"](task["cancel"], progress, tid) or {}
                with self.lock:
                    # A committed non-cancellable operation must be reported as completed.
                    cancelled = result.get("cancelled", False)
                    task.update(status="cancelled" if cancelled else "completed", progress=100,
                                message="已取消" if cancelled else result.get("group_message", "已完成"), result=result)
                self.diagnostics.event("task.finished", task_id=tid, status="cancelled" if cancelled else "completed")
            finally:
                if not private:
                    self.mutations.release()
        except Exception as exc:
            import traceback
            self.diagnostics.event("task.failed", "ERROR", task_id=tid, error_type=type(exc).__name__, error=str(exc), trace=traceback.format_exc())
            with self.lock:
                task.update(status="cancelled" if task["cancel"].is_set() else "failed", message=self.error_message(exc))
        finally:
            # Task history needs results, but only retries need the input files
            # and draft data captured by the worker closure.
            with self.lock:
                task.pop("on_cancel", None)
                if not task.get("retryable"):
                    task.pop("work", None)
            # Includes partial imports and files rediscovered by the path scan.
            if task["refresh_library"]:
                self.storage.request()
                self.thumb_index.pending.set()

    def report_capture_error(self, message):
        with self.lock:
            self.bridge_error = self.diagnostics.safe_text(message)
            self.capture_error_revision += 1
            self.capture_errors.append((self.capture_error_revision, self.bridge_error))

    @property
    def capture_pending(self):
        """First unclaimed capture, for legacy status consumers."""
        return next((uid for uid, u in self.uploads.items() if u.get("pending_capture")), None)

    def available_draft(self, upload, owner, now):
        if upload["state"] != "uploading" or upload.get("phone_owner"):
            return False
        holder = upload.get("editor_page")
        if holder and now - upload["last_seen"] <= 120:
            return holder == owner
        if not holder and not upload.get("pending_capture"):
            return False
        return not self.reserved_for_desktop(upload, owner)

    @staticmethod
    def manual_open_only(upload):
        # All handoffs require a fresh claim before writing. Only deliveries to the
        # computer may join its active workspace without a separate click per batch.
        return upload.get("manual_claim") and not upload.get("to_desktop")

    def reserved_for_desktop(self, upload, owner):
        # Loopback page headers are capped at 64 characters. Longer identities
        # are assigned internally by the authenticated mobile listener only.
        return bool(upload.get("capture") and self.runtime_mode == "desktop"
                    and not owner.startswith("desktop-") and not ANDROID_PAGE.fullmatch(owner))

    def handoff_draft(self, uid):
        with self.lock:
            upload = self.uploads[uid]
            if (not page_id.get() or upload.get("editor_page") != page_id.get()
                    or upload["state"] != "uploading" or not upload.get("sealed")
                    or not upload["files"] or upload.get("phone_owner")):
                raise ValueError("请在当前编辑页交接完整的待导入批次")
            upload.pop("editor_page", None)
            upload.update(pending_capture=True, capture_auto_open=False, manual_claim=True,
                          to_desktop=bool(ANDROID_PAGE.fullmatch(page_id.get())))
            return {"pending": True}

    def error_message(self, exc):
        parts, seen = [], set()
        while exc is not None and id(exc) not in seen:
            seen.add(id(exc))
            detail = str(exc) or type(exc).__name__
            if detail not in parts:
                parts.append(detail)
            exc = exc.__cause__
        return self.diagnostics.safe_text("\n".join(parts))

    def check_draft_page(self, uid, *, claim=False):
        upload = self.uploads.get(uid)
        if not upload:
            return
        owner = upload.get("editor_page")
        now = time.monotonic()
        if upload.get("manual_claim") and not claim and owner != page_id.get():
            raise ValueError("此草稿已交接，请重新打开待导入批次。")
        if claim and (not owner or owner != page_id.get()) and self.reserved_for_desktop(upload, page_id.get()):
            raise ValueError("请在桌面窗口审核此采集草稿")
        if owner and owner != page_id.get() and (not claim or now - upload["last_seen"] <= 120):
            raise ValueError("此草稿正在另一个页面编辑，请在原页面继续")
        if claim and page_id.get():
            upload.update(editor_page=page_id.get(), last_seen=now)

    def release_upload(self, uid, retry_upload=None):
        with self.lock:
            upload = self.uploads.get(uid, retry_upload)
            if not upload:
                self._clean_retired_uploads()
                return
            if upload.get("phone_ticket") and not upload.get("sealed"):
                self.phone_link_event(upload["phone_ticket"], "failed")
            if "unfinished_import" in upload:
                self.finish_interrupted_import(upload, discard=True)
            folder = upload["root"].parent
            if folder != self.drafts.base / uid or folder.resolve() != folder:
                raise ValueError("导入草稿目录无效")
            (folder / "retired").touch()
            self.uploads.pop(uid, None)
            # A discarded batch must never expose a half-deleted file list.
            self.retired_upload_dirs.add(folder)
            self._clean_retired_uploads()

    def _clean_retired_uploads(self, attempt=0):
        # Call with self.lock held. Readers may own a preview on Windows.
        for folder in tuple(self.retired_upload_dirs):
            try:
                # Keep the retirement marker while a Windows reader holds the media.
                media = folder / ("upload_" + folder.name)
                if media.exists():
                    shutil.rmtree(media)
                shutil.rmtree(folder)
            except FileNotFoundError:
                pass
            except OSError:
                continue
            self.retired_upload_dirs.remove(folder)
        if self.retired_upload_dirs and not self.closed and self.upload_cleanup_timer is None and attempt < 4:
            def retry():
                with self.lock:
                    self.upload_cleanup_timer = None
                    if not self.closed:
                        self._clean_retired_uploads(attempt + 1)

            timer = threading.Timer(0.25 * 2 ** attempt, retry)
            timer.daemon = True
            self.upload_cleanup_timer = timer
            timer.start()

    def upload_start(self):
        with self.lock:
            self._clean_retired_uploads()
            if len(self.uploads) + len(self.retired_upload_dirs) >= MAX_UPLOAD_BATCHES:
                if self.retired_upload_dirs:
                    raise ValueError("临时文件仍在使用，请关闭相关预览或稍后再导入")
                raise ValueError(f"最多同时保留 {MAX_UPLOAD_BATCHES} 个待导入批次，请先完成或取消一批")
            uid = uuid.uuid4().hex
            folder = self.drafts.create(uid)
            self.uploads[uid] = {"root": folder, "files": [], "digests": {}, "received_at": {}, "state": "uploading"}
        return {"upload_id": uid}

    def upload_file(self, uid, filename, stream, length, *, phone_ms=None):
        parts = filename.replace("\\", "/").split("/")
        if len(parts) > 64 or any(not p or p in (".", "..") or paths.sanitize_filename(p) != p
                                 or ":" in p or re.match(r"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)", p, re.I) for p in parts):
            raise ValueError("上传文件名或目录无效")
        if not 0 <= length <= MAX_UPLOAD:
            raise ValueError("单个上传文件不能超过 8 GiB")
        with self.lock:
            upload = self.uploads.get(uid)
            if not upload or upload["state"] not in ("uploading", "capturing") or any(
                    key in upload for key in ("unfinished_import", "editor_progress", "resume", "sealed")):
                raise ValueError("上传批次已结束，请重新选择文件")
            if len(upload["digests"]) >= 20000:
                raise ValueError("单批最多导入 20000 个文件")
            target = safe_path(upload["root"], "/".join(parts))
            target.parent.mkdir(parents=True, exist_ok=True)
            # Exclusive create also rejects duplicate relative paths.
            with target.open("xb") as output:
                try:
                    digest = hashlib.sha256()
                    remaining = length
                    while remaining:
                        chunk = stream.read(min(1024 * 1024, remaining))
                        if not chunk:
                            raise ValueError("上传中断，请重新选择文件")
                        output.write(chunk)
                        digest.update(chunk)
                        remaining -= len(chunk)
                except Exception:
                    output.close()
                    target.unlink(missing_ok=True)
                    raise
            upload["digests"][target] = digest.hexdigest()
            upload["received_at"][target] = import_drafts.receipt_time(phone_ms)
            if upload["state"] == "uploading" and importer.media_type_for(target) != "other":
                import_drafts.record_file(upload, target)
            upload["files"].append(target)
        return {"received": length}

    def ai_fallback(self, status):
        self.diagnostics.event("ai.protocol_fallback", kind="responses", phase="chat", status=status)

    def ai_request(self, route, body, activity=None):
        if route == "/api/ai/rules":
            return self.ai_rules.manage(body)
        if route == "/api/ai/profiles":
            return {"profiles": self.ai_connections.public(), "providers": ai_api.PROVIDER_NAMES,
                    "formats": ai_api.FORMAT_PRESETS, "rule_modes":self.ai_rules.catalog(self.ai_rules.read())}
        if route == "/api/ai/delete":
            return self.ai_connections.change(body, delete=True)
        if route == "/api/ai/save":
            with self.ai_connections.lock:
                if self.ai_connections.resolve(body)["model"]:
                    return self.ai_connections.change(body)
        if route not in ("/api/ai/test", "/api/ai/models", "/api/ai/tag", "/api/ai/organize-tags", "/api/ai/save"):
            raise FileNotFoundError("AI 操作不存在")
        # Allow a model probe to wait its turn behind a simultaneous tagging request.
        probe = route == "/api/ai/test" and bool(body.get("catalog_id"))
        if not self.ai_slots.acquire(timeout=65 if probe else 0):
            raise ValueError("AI 请求繁忙，请稍后重试")
        try:
            if route in ("/api/ai/tag", "/api/ai/organize-tags"):
                if not body.get("profile_id"):
                    raise ValueError("请先选择 AI 连接")
                profile = self.ai_connections.resolve({"id": body["profile_id"]})
                profile["protocol_hints"] = self.ai_protocols
                if any(body.get("expected_" + key, profile[key]) != profile[key] for key in ("base", "format")):
                    raise ValueError("连接地址或格式已变化，请核对要使用的 AI 连接")
                if body.get("model"):
                    profile["model"] = ai_api.short(body["model"], 300)
                profile.update(self.ai_rules.resolve(body, organize=route=="/api/ai/organize-tags"))
                effort = ai_api.short(body.get("effort",""), 32)
                if effort in ai_rules.AUTO_EFFORTS:
                    profile.update(self.ai_catalogs.economical_effort(profile, ai_rules.AUTO_EFFORTS[effort]))
                elif route == "/api/ai/tag" and effort in ("economy","balanced","accurate"):
                    profile.update(self.ai_catalogs.economical_effort(profile, body["effort"]))
                elif body.get("effort") == "economy":
                    profile.update(self.ai_catalogs.economical_effort(profile))
                elif effort:
                    catalog = self.ai_catalogs.read(profile)
                    mode, levels = self.ai_catalogs.thinking(profile, catalog, profile["model"])
                    if effort not in levels:
                        raise ai_api.AIConnectionError("当前模型不支持所选思考强度，请刷新模型或选择「服务默认」")
                    profile.update(effort=effort, effort_mode=mode)
                if route == "/api/ai/organize-tags":
                    profile["token_counts"] = {}
                    if activity:
                        activity("status", "正在读取标签和分类")
                        profile = dict(profile, activity=activity)
                    if body.get("scope") == "all":
                        source_ids = None
                        tags, versions = self.db.tag_review_snapshot()
                    else:
                        source_ids = body.get("ids")
                        if not isinstance(source_ids, list) or not source_ids or any(type(t) is not int or t <= 0 for t in source_ids):
                            raise ValueError("请选择要整理的标签")
                        reference_ids = ids(body.get("reference_ids", []))
                        tags, versions = self.db.tag_review_snapshot(set(source_ids).union(reference_ids))
                    categories = [r["name"] for r in self.db.list_categories()]
                    reuse = body.get("reuse")
                    suggestions = ai_api.organize_tags(profile, tags, categories, self.ai_fallback, source_ids=source_ids,
                        cache=self.ai_results if reuse in ("auto", "refresh") else None, refresh=reuse=="refresh")
                    affected = {s["id"] for s in suggestions} | {s["target_id"] for s in suggestions if s["action"] == "merge"}
                    labels = {tid: tags[tid] for tid in affected}
                    return dict(suggestions=suggestions, tags=labels, expected={str(t): versions[str(t)] for t in affected},
                                usage=profile["token_counts"])
                if activity:
                    return ai_batch.analyze(profile, body, self.ai_tag_input, self.ai_fallback,
                                            self.ai_results, self.token, activity)
                return self.ai_tag(profile, body)
            profile = self.ai_connections.resolve(body)
            profile["protocol_hints"] = self.ai_protocols
            if route == "/api/ai/models":
                if any(body.get("expected_" + key, profile[key]) != profile[key] for key in ("base", "format")):
                    raise ValueError("连接地址或格式已变化，请重新打开编辑页")
                cached_only = body.get("cached_only") is True
                catalog = self.ai_catalogs.read(profile, refresh=not cached_only and body.get("cached") is not True,
                                                cached_only=cached_only)
                if catalog is None:
                    return {"discovered": False}
                result = {"models": catalog[0]}
                if body.get("test_all") is True:
                    result["catalog_id"] = self.ai_connections.begin_catalog(profile, catalog[0])
                if body.get("usage_model"):
                    requested = ai_api.short(body["usage_model"], 300)
                    selected = requested if requested in catalog[0] else catalog[0][0]
                    result.update(model=selected, efforts=[])
                    if cached_only and profile["format"] == "ollama" and selected not in catalog[1]:
                        return dict(result, discovered=False)
                    try:
                        result["efforts"] = self.ai_catalogs.thinking(profile, catalog, selected)[1]
                    except (ValueError, OSError) as exc:
                        self.diagnostics.event("ai.effort_unavailable", "WARNING", kind=profile["format"],
                                               status=getattr(exc, "status", None), error_type=type(exc).__name__)
                        result["notice"] = "已获取模型，未能读取思考档位，可使用服务默认设置。"+self.error_message(exc)
                return result
            if route == "/api/ai/save":
                available, _ = self.ai_catalogs.read(profile, refresh=True)
                with self.ai_connections.lock:
                    current = self.ai_connections.resolve(body)
                    if self.ai_connections.test_key(current) != self.ai_connections.test_key(profile):
                        raise ValueError("读取模型期间连接已更改，请重新保存")
                    result = self.ai_connections.change(dict(body, model=available[0]))
                return {**result, "models": available}
            receipt = body.get("catalog_id")
            if receipt:
                self.ai_connections.catalog_run(profile, receipt)
            try:
                result = {}
                if not profile["model"]:
                    available, _ = self.ai_catalogs.read(profile, refresh=True)
                    profile["model"] = available[0]
                    result["models"] = available
                from io import BytesIO
                from PIL import Image
                sample = BytesIO()
                Image.new("RGB", (64, 64), "#37638b").save(sample, "JPEG")
                ai_api.generate(profile, "Briefly describe the color of this test square.", sample.getvalue(), on_fallback=self.ai_fallback)
                result.update(model=profile["model"], message=f"测试成功，{profile['model']} 已响应测试图片")
            except ValueError as exc:
                if receipt:
                    grade = "failure"
                    status = getattr(exc, "status", None)
                    if status in (400, 415, 422) or (status is None and re.search(
                            r"image|vision|图片|图像", str(exc), re.I)):
                        try:
                            ai_api.generate(profile, "Reply with OK.", on_fallback=self.ai_fallback)
                            grade = "text"
                        except ValueError:
                            pass
                    self.ai_connections.finish_probe(profile, receipt, grade)
                    return {"grade": grade, "message": str(exc)[:500]}
                self.ai_connections.record_test(profile, "failure", body.get("test_id"))
                raise
            if receipt:
                self.ai_connections.finish_probe(profile, receipt, "vision")
                return dict(result, grade="vision")
            self.ai_connections.record_test(profile, "success", body.get("test_id"))
            self.diagnostics.event("ai.test_succeeded", kind=profile["format"])
            return result
        finally:
            self.ai_slots.release()

    def ai_tag(self, profile, body):
        prepared = self.ai_tag_input(body)
        if prepared is None:
            return {"suggestions": [], "skipped": True, "usage": {}}
        return ai_tagging.analyze(profile, *prepared, body, self.ai_fallback, self.ai_results, self.token)

    def ai_tag_input(self, body):
        mode = body.get("mode", "media")
        if mode not in ("media", "tags_only"):
            raise ValueError("未知的打标方式，请重新选择")
        tags_only = mode == "tags_only"
        uid = body.get("upload_id")
        if uid:
            with self.lock:
                self.check_draft_page(uid)
                upload = self.uploads.get(uid)
                if not upload or upload["state"] != "uploading":
                    raise ValueError("导入草稿已失效")
                source = safe_path(upload["root"], body["file"])
                if source not in upload["digests"] or source not in upload["files"]:
                    raise ValueError("媒体已从导入草稿移除")
                if not tags_only:
                    kind = "animation" if source in upload.get("animation_files", ()) else importer.media_type_for(source)
        else:
            row = self.db.get_media(int(body["media_id"]))
            if not row or row["media_type"] == "group" or (row["missing"] and not tags_only):
                raise ValueError("请选择可用的组成员或独立媒体")
            if body.get("group_id") and row["group_id"] != body["group_id"]:
                raise ValueError("组成员归属已变化，请重新打开编辑页")
            if not tags_only:
                source = safe_path(paths.DATA_DIR, row["rel_path"])
                if not source.is_relative_to(paths.MEDIA_DIR.resolve()):
                    raise PermissionError("媒体路径无效")
                kind = row["media_type"]
        metadata = {"mode": mode} if tags_only else {"type": kind}
        fields = [("current", 2000), ("categories", 256)]
        if not tags_only:
            fields.append(("vocabulary", 256))
        for field, limit in fields:
            values = body.get(field, [])
            if not isinstance(values, list) or len(values) > limit:
                raise ValueError("用于打标的标签列表过长")
            metadata[field] = sorted({ai_api.short(v, 300) for v in values})
        attached = body.get("current_categories", {})
        if not isinstance(attached, dict) or not attached.keys() <= set(metadata["current"]):
            raise ValueError("当前标签分类与作品标签不一致")
        metadata["current_categories"] = {name: ai_api.short(category, 300) for name, category in attached.items()}
        metadata["title"] = ai_api.short(body.get("title", ""), 300)
        metadata["description"] = str(body.get("description", ""))[:1600]
        jpeg = None
        if tags_only:
            if not metadata["current"]:
                return None
            for name in metadata["current"]:
                metadata["current_categories"].setdefault(name, "")
        else:
            membership = body.get("tag_categories", {})
            if not isinstance(membership, dict) or not membership.keys() <= set(metadata["vocabulary"]):
                raise ValueError("标签分类与候选列表不一致")
            metadata["tag_categories"] = {name: ai_api.short(category, 300) for name, category in membership.items()}
            for name in metadata["current"]:
                metadata["current_categories"].setdefault(name, metadata["tag_categories"].get(name, ""))
            common = body.get("common", [])
            if not isinstance(common, list) or len(common) > 128 or any(not isinstance(n, str) or n not in membership for n in common):
                raise ValueError("公共词表与候选列表不一致")
            metadata["common"] = sorted(set(common))
            if kind in ("image", "animation", "video"):
                with self.decode_slots:
                    jpeg = self.preview_jpeg(source, kind, 896, representative=True)
        return metadata, jpeg

    def current_tag_review(self):
        # Caller holds self.lock. A closed browser cannot strand the catalog.
        if self.tag_review and time.monotonic() - self.tag_review["seen"] > 180 and not self.tag_writers:
            self.tag_review = None
        return self.tag_review

    def begin_tag_review(self, review_id):
        if not isinstance(review_id, str) or not re.fullmatch(r"[a-zA-Z0-9-]{1,64}", review_id):
            raise ValueError("整理任务标识无效")
        with self.lock:
            if self.current_tag_review():
                raise ValueError(REVIEW_BUSY)
            if self.tag_writers or any(t.get("writes_tags") and t["status"] in ("queued", "running") for t in self.tasks.values()):
                raise ValueError("正在导入或保存标签，请等写入结束后再整理。")
            self.tag_review = dict(id=review_id, owner=page_id.get(), seen=time.monotonic())

    def owns_review(self, review, review_id):
        return review and review["id"] == review_id and review["owner"] == page_id.get()

    def end_tag_review(self, review_id):
        with self.lock:
            if self.owns_review(self.tag_review, review_id):
                self.tag_review = None

    def post(self, route, body, *, activity=None):
        if route == "/api/mobile":
            return self.mobile.control(body)
        review_id = body.get("review_id")
        if route == "/api/ai/review-release":
            self.end_tag_review(review_id)
            return {}
        if route == "/api/ai/organize-tags":
            temporary = uuid.uuid4().hex
            self.begin_tag_review(temporary)
            try:
                return self.ai_request(route, body)
            finally:
                self.end_tag_review(temporary)
        related = route in ("/api/upload/start", "/api/import", "/api/config/import", "/api/editor/save", "/api/ai/tag",
                            "/api/tags/apply-review", "/api/tags/move", "/api/undo", "/api/redo") or (
            route == "/api/manage" and body.get("kind") in ("tag", "category")) or (
            route == "/api/annotations" and (body.get("add_tags") or body.get("remove_tags")))
        if not related and route != "/api/task/retry":
            return self._post(route, body)
        with self.lock:
            review = self.current_tag_review()
            if route == "/api/task/retry":
                related = self.tasks.get(body.get("id"), {}).get("writes_tags", False)
            own_save = route == "/api/tags/apply-review" and self.owns_review(review, review_id)
            if route == "/api/tags/apply-review" and review_id and not own_save:
                raise ValueError("本次整理已结束，请重新生成建议。")
            # History is resolved under the mutation lock. Only a replay that
            # changes tags needs the review guard (see replay_edit).
            if review and related and not own_save and route not in ("/api/undo", "/api/redo"):
                raise ValueError(REVIEW_BUSY)
            if related:
                self.tag_writers += 1
        try:
            if route == "/api/ai/tag" and activity:
                return self.ai_request(route, body, activity)
            result = self._post(route, body)
            if own_save and body.get("continue_review") is not True:
                self.end_tag_review(review_id)
            return result
        finally:
            with self.lock:
                if related:
                    self.tag_writers -= 1

    def _post(self, route, body):
        """Queue background operations before taking the shared library write lock."""
        if route == "/api/roam/discover":
            return self.discover(body)
        if route.startswith("/api/ai/"):
            return self.ai_request(route, body)
        if route == "/api/storage/retry":
            self.storage.request(retry=True)
            return self.storage.snapshot()
        if route == "/api/storage/estimate":
            encoding, quality = body.get("media_encoding"), body.get("media_quality")
            if encoding not in ("smart", "compact") or quality not in settings.MEDIA_QUALITIES:
                raise ValueError("请选择试压方式和画质")
            return self.submit("空间优化预估", lambda c, p, t:
                               storage_analysis.estimate(self.db, encoding, quality, c, p), private=True)
        if route == "/api/storage/pixels":
            return self.submit("检查像素相同的图片", lambda c, p, t:
                               storage_analysis.pixels(self.db, c, p), private=True)
        if route == "/api/logs/event":
            return self._record_client_event(body)
        if route == "/api/logs/clear":
            self.diagnostics.clear()
            return {}
        if route == "/api/extension/setup":
            return extension_setup(body)
        if route == "/api/bridge/report":
            if self.bridge_queue is None:
                phase = body.get("phase")
                if phase not in ("waiting", "connecting", "error"):
                    raise ValueError("连接状态无效")
                self.bridge_diagnostic = dict(phase=phase, message=str(body.get("message", ""))[:500], extension_version=str(body.get("version", ""))[:40])
            return {}
        if route == "/api/bridge/pair":
            return dict(key=self.bridge_key)
        if route == "/api/capture/ack":
            with self.lock:
                uid = body.get("upload_id")
                upload = self.uploads.get(uid)
                claimed = bool(upload and self.available_draft(upload, page_id.get(), time.monotonic())
                               and not (body.get("append") and self.manual_open_only(upload)))
                if claimed:
                    self.check_draft_page(uid, claim=True)
                    upload.pop("pending_capture", None)
                return {"claimed": claimed}
        if route == "/api/capture/request":
            self.send_bridge("capture")
            return {}
        if route == "/api/icons/refresh":
            self.refresh_icons(bool(body.get("all")), failed_only=True)
            return dict(started=True)
        if route == "/api/editor/handoff":
            return self.handoff_draft(body["upload_id"])
        if route == "/api/editor/upload":
            with self.lock:
                uid = body["upload_id"]
                self.check_draft_page(uid, claim=True)
                data = self.editor_upload(uid)
                upload = self.uploads[uid]
                if upload.get("draft"):
                    data["draft"] = upload["draft"]
                if upload.get("incomplete"):
                    data["incomplete"] = True
                self.uploads[uid].pop("pending_capture", None)
                return data
        if route == "/api/editor/draft":
            with self.lock:
                uid = body["upload_id"]
                if self.uploads[uid].get("manual_claim"):
                    self.check_draft_page(uid)
                self.check_draft_page(uid, claim=True)
                upload = self.uploads[uid]
                items = body.get("items")
                if (upload["state"] != "uploading" or not isinstance(items, list)
                        or len(items) != len(upload["files"])
                        or not all(isinstance(row, dict) for row in items)
                        or {row.get("file") for row in items} != {
                            path.relative_to(upload["root"]).as_posix() for path in upload["files"]}):
                    raise ValueError("导入列表已变化，请重新核对草稿。")
                import_drafts.save_editor(upload, body)
                return {}
        if route == "/api/editor/remove-item":
            return self.remove_upload_item(body["upload_id"], body["file"])
        if route == "/api/editor/save":
            with self.lock:
                self.check_draft_page(body.get("upload_id"))
            return self.editor_save(body)
        if route == "/api/selection":
            mids = ids(body["ids"])
            return dict(tags=self.db.get_tag_counts_for_media(mids),
                        authors=self.db.get_author_counts_for_media(mids),
                        items=[self.detail(r["id"]) for r in self.db.get_media_many(mids)])
        if route == "/api/upload/start":
            if "from_tool" in body:
                with self.lock:
                    tid=body["from_tool"]
                    tool_jobs.output_source(self,tid,None,tool_jobs.MEDIA)
                    result=self.upload_start()
                    self.uploads[result["upload_id"]]["trace"]=self.tasks[tid].get("trace")
                    return result
            return self.upload_start()
        if route == "/api/upload/discard":
            return self._discard_upload(body)
        if route == "/api/upload/preview":
            return self._preview_upload(body)
        if route == "/api/import":
            return self._submit_import(body)
        if route == "/api/task/cancel":
            with self.lock:
                self.tasks[body["id"]]["cancel"].set()
            return {}
        if route == "/api/task/retry":
            return self._retry_task(body)
        if route == "/api/scan":
            return self.submit("检索媒体路径", lambda c, p, t: self.db.scan_media_files(cancel_event=c, progress_cb=p))
        if route == "/api/rebuild-thumbs":
            return self.submit("重建缺失缩略图", lambda c, p, t: {
                **config_io.rebuild_missing_thumbs(self.db, progress_cb=p, cancel_event=c), "cancelled": c.is_set()})
        if route == "/api/similar":
            threshold = max(0, min(16, int(body.get("threshold", 8))))

            def compare(cancel, progress, tid):
                groups = similar.find_groups(self.db.list_images_with_phash(), threshold, progress, cancel)
                return {"groups": [[dict(r) for r in group] for group in groups],
                        "threshold": threshold, "cancelled": cancel.is_set()}

            return self.submit("检查相似图片", compare, private=True)
        if route == "/api/export":
            return self._submit_export(body)
        if route == "/api/convert":
            return self._submit_conversion(body)
        if route == "/api/config/inspect":
            upload = self.uploads[body["upload_id"]]
            if len(upload["files"]) != 1:
                raise ValueError("请选择单个配置 ZIP")
            return config_io.inspect_config(upload["files"][0])
        if route == "/api/config/import":
            return self._submit_restore(body)

        # Only immediate edits reach this point. The task worker acquires its own lock.
        if not self.mutations.acquire(timeout=.5):
            raise ValueError("后台任务正在修改媒体库，请稍后再保存")
        try:
            result = self.mutate(route, body)
            if route in ("/api/undo", "/api/redo") and not result["applied"]:
                return result
            with self.lock:
                if self.last_writer != page_id.get():
                    self.previous_writer_revision = self.revision
                    self.last_writer = page_id.get()
                self.revision += 1
            return result
        finally:
            self.mutations.release()

    def _record_client_event(self, body):
        if "phase" not in body:
            self.record_capture_diagnostic(body)
        elif body["phase"] == "ai.batch":
            counts = {key: body.get(key) for key in ("completed", "failed")}
            outcome = body.get("outcome")
            if any(type(n) is not int or not 0 <= n <= 2**31-1 for n in counts.values()) or outcome not in ("stopped", "interrupted", "finished"):
                raise ValueError("打标统计无效")
            self.diagnostics.event("ai.batch", "WARNING" if counts["failed"] or outcome == "interrupted" else "INFO",
                                   status=outcome, metrics=counts)
            if isinstance(body.get("usage"), dict) and isinstance(body.get("reports"), dict):
                fields = ("input", "cached", "written", "uncached", "output", "reasoning")
                usage = {k: v for k, v in body["usage"].items() if k in (*fields, "requests", "reused")
                         and type(v) is int and 0 <= v < 2**53}
                coverage = {k: v for k, v in body["reports"].items() if k in fields
                            and type(v) is int and 0 < v <= usage.get("requests", 0)}
                self.diagnostics.event("ai.usage", status=outcome, metrics={**usage, "reports": coverage})
        elif body["phase"] == "ai.review_failed":
            accepted = body.get("accepted")
            if type(accepted) is not int or not 0 <= accepted <= 2**31-1:
                raise ValueError("审核统计无效")
            self.diagnostics.event("ai.review_failed", "WARNING", count=accepted)
        elif body["phase"] in ("roam.list_failed", "roam.poster_failed", "roam.card_playback_failed",
                               "roam.detail_failed", "roam.file_missing", "roam.preview_failed"):
            self.diagnostics.event(body["phase"], "WARNING")
        else:
            raise ValueError("未知的网页诊断阶段")
        return {}

    def _discard_upload(self, body):
        with self.lock:
            self.check_draft_page(body["upload_id"])
            upload = self.uploads.get(body["upload_id"])
            if upload and upload["state"] == "processing":
                raise ValueError("作品正在处理，请先在任务页取消或等待处理完成")
            if upload and upload["state"] == "importing":
                raise ValueError("正在导入，请先在任务页取消或等待处理完成")
            if upload and "resume" in upload:
                self.db.cancel_running_import(upload["resume"]["batch_id"])
            self.release_upload(body["upload_id"])
        return {}

    def _preview_upload(self, body):
        with self.lock:
            upload = self.uploads[body["upload_id"]]
            if upload["state"] != "uploading":
                raise ValueError("上传批次已提交")
            folders = {}
            for f in upload["files"]:
                if importer.media_type_for(f) == "other":
                    continue
                parent = f.parent.relative_to(upload["root"]).as_posix()
                if parent not in folders:
                    folders[parent] = dict(folder=parent, count=0, **metadata_for_file(f, [upload["root"]]))
                folders[parent]["count"] += 1
            if folders and body.get("queue"):
                import_drafts.save_members(upload)
                upload["sealed"] = True
                self.check_draft_page(body["upload_id"], claim=True)
            return {"folders": list(folders.values()), "total": sum(r["count"] for r in folders.values())}

    def _submit_import(self, body):
        uid = body["upload_id"]
        with self.lock:
            self.check_draft_page(uid)
            upload = self.uploads[uid]
            if upload["state"] != "uploading":
                raise ValueError("上传批次已提交")
            files = [f for f in upload["files"] if importer.media_type_for(f) != "other"]
            if not files:
                raise ValueError("没有可导入的图片、动图、音频或视频")
            by_folder = {}
            for row in body.get("folders", []):
                metadata = {key: [name(v) for v in row.get(key, [])] for key in ("authors", "tags", "platforms")}
                by_folder[row["folder"]] = metadata
            annotations = {str(f): by_folder.get(f.parent.relative_to(upload["root"]).as_posix()) for f in files}
            # The old folder endpoint has no editor in memory. Keep its choices
            # available in the normal import editor when the task queue is gone.
            upload["files"] = files
            import_drafts.save_members(upload)
            staged = []
            for path in files:
                meta = annotations[str(path)] or {}
                staged.append(dict(file=path.relative_to(upload["root"]).as_posix(),
                                   tags=[dict(name=t) for t in meta.get("tags", [])],
                                   authors=[dict(name=a, platforms=meta.get("platforms", []))
                                            for a in meta.get("authors", [])]))
            import_drafts.save_editor(upload, dict(items=staged, subdir=body.get("subdir", "")))
            remaining = list(files)

            def work(cancel, progress, tid):
                nonlocal remaining
                try:
                    result = self.import_upload_files(upload, remaining, body.get("subdir", ""),
                                                      progress, cancel, annotations=annotations)
                    remaining = [Path(f) for f in result["retry_files"]]
                    return {k: v for k, v in result.items() if k not in ("retry_files", "file_ids")}
                finally:
                    with self.lock:
                        self.tasks[tid]["retryable"] = bool(remaining)
                        if remaining:
                            upload["files"] = remaining
                            import_drafts.save_members(upload)
                            self.tasks[tid]["source_dir"] = upload["root"].parent
                            self.uploads.pop(uid, None)
                        else:
                            self.release_upload(uid, retry_upload=upload)

            result = self.submit("导入媒体", work, writes_tags=True)
            self.tasks[result["task_id"]]["run_cancelled"] = True
            upload["state"] = "importing"
            return result

    def _retry_task(self, body):
        with self.lock:
            task = self.tasks[body["id"]]
            if not task.get("retryable") or task["status"] in ("queued", "running"):
                raise ValueError("此任务没有可重试的输入")
            result = self.submit(task["title"] + "（重试）", task["work"], retain_task=body["id"], writes_tags=task.get("writes_tags", False))
            self.tasks[result["task_id"]]["run_cancelled"] = task.get("run_cancelled", False)
            task["retryable"] = False
            task.pop("work", None)
            if task.get("source_dir"):
                self.tasks[result["task_id"]]["source_dir"] = task.pop("source_dir")
            return result

    def _submit_export(self, body):
        kind = body.get("kind", "config")
        if kind not in ("config", "json", "media"):
            raise ValueError("导出格式无效")
        tag_ids = ids(body.get("tag_ids", []))

        def export(cancel, progress, tid):
            if kind == "media":
                # Older/imported catalogs may contain invalid paths. Validate before
                # handing any source files to the existing ZIP implementation.
                offset = 0
                while True:
                    batch = self.db.list_media_raw(offset=offset, limit=60)
                    for row in batch:
                        if row["media_type"] != "group":
                            target = safe_path(paths.DATA_DIR, row["rel_path"])
                            if not target.is_relative_to(paths.MEDIA_DIR.resolve()):
                                raise ValueError("媒体库存在超出媒体目录的文件路径，请先检查记录")
                    if len(batch) < 60:
                        break
                    offset += 60
            folder = self.root / tid
            folder.mkdir()
            target = folder / ("library.json" if kind == "json" else "media.zip" if kind == "media" else "library-backup.zip")
            if kind == "config":
                result = config_io.export_config(self.db, target, progress_cb=progress)
            elif kind == "json":
                result = exporter.export_metadata_json(self.db, target)
            else:
                result = exporter.export_media_zip(self.db, tag_ids, target, progress, cancel)
            return {"download": f"/download/{tid}/{quote(target.name)}", "summary": result}

        return self.submit("导出与备份", export, refresh_library=False)

    def _submit_conversion(self, body):
        row = self.detail(int(body["id"]))
        target = body["format"]
        allowed = set(row["formats"])
        if importer.decoder_type_for(row["rel_path"], row["media_type"]) == "video":
            allowed.update(converter.AUDIO_FORMATS)
        if target not in allowed:
            raise ValueError("不支持的转换格式")
        source = safe_path(paths.MEDIA_DIR, str(Path(row["rel_path"]).relative_to("media")))

        def convert(cancel, progress, tid):
            result = converter.convert(source, row["media_type"], target, self.root / tid,
                                       row["duration"], lambda n: progress(n, 100), cancel)
            return {"download": f"/download/{tid}/{quote(result.name)}"}

        return self.submit("转换媒体", convert, refresh_library=False)

    def _submit_restore(self, body):
        uid = body["upload_id"]
        upload = self.uploads[uid]
        if upload["state"] != "uploading" or len(upload["files"]) != 1:
            raise ValueError("配置包不可用")
        mode = body.get("mode", "merge")
        if mode not in ("merge", "replace"):
            raise ValueError("配置导入方式无效")
        peer = None
        if mode == "replace":
            other = "web" if self.runtime_mode == "desktop" else "desktop"
            peer = LibraryLock(paths.DATA_DIR / (".service-" + other))

        def cleanup_restore():
            try:
                self.release_upload(uid)
            finally:
                if peer is not None:
                    peer.release()

        def restore(cancel, progress, tid):
            try:
                fn = config_io.import_config_replace if mode == "replace" else config_io.import_config_merge
                with self.storage.library_gate:
                    result = fn(self.db, upload["files"][0], progress_cb=progress)
                    self.undo.clear()
                    self.redo.clear()
                    self.storage.request()
                    return result
            finally:
                cleanup_restore()

        with self.lock:
            self.check_draft_page(uid)
            if self.uploads.get(uid) is not upload or upload["state"] != "uploading":
                raise ValueError("配置包不可用")
            if peer is not None and not peer.acquire(blocking=False):
                raise ValueError("覆盖配置需要替换共用数据库，请退出另一端后重试")
            try:
                result = self.submit("恢复配置", restore, writes_tags=True)
            except BaseException:
                if peer is not None:
                    peer.release()
                raise
            self.tasks[result["task_id"]]["on_cancel"] = cleanup_restore
            upload["state"] = "importing"
        return result

    def record_edit(self, kind, before, after):
        changed = [mid for mid in before.keys() | after.keys() if before.get(mid) != after.get(mid)]
        if not changed:
            return
        owner = page_id.get()
        self.undo.append((kind, {i: before.get(i) for i in changed}, {i: after.get(i) for i in changed}, owner))
        self.undo = self.undo[-30:]
        self.redo = [entry for entry in self.redo if entry[3] != owner]

    def replay_edit(self, undo):
        source, dest = (self.undo, self.redo) if undo else (self.redo, self.undo)
        index = next((i for i in reversed(range(len(source))) if source[i][3] == page_id.get()), None)
        if index is None:
            return False
        kind, before, after, _ = source[index]
        expected, target = (after, before) if undo else (before, after)
        conflict = "相关内容已被其他操作修改，无法应用这条历史记录"
        if kind == "annotation":
            if any(expected[mid].get("tags") != values.get("tags") for mid, values in target.items()):
                with self.lock:
                    if self.current_tag_review():
                        raise ValueError(REVIEW_BUSY)
            member_groups = {mid for mid, values in target.items() if "members" in values}
            live = self.db.annotation_snapshot(target, member_groups=member_groups)
            for mid, values in target.items():
                for field, value in values.items():
                    if expected[mid][field] == value:
                        continue
                    if mid not in live or live[mid][field] != expected[mid][field]:
                        raise ValueError(conflict)
                    live[mid][field] = value
            self.db.restore_annotations(live, group_changes={
                gid: (expected[gid]["members"], target[gid]["members"]) for gid in member_groups
            })
        else:
            live = self.db.group_snapshot()
            if any(live.get(mid) != value for mid, value in expected.items()):
                raise ValueError(conflict)
            for state in target.values():
                if state and any(not (row := self.db.get_media(m)) or
                                 (row["group_id"] and row["group_id"] not in target) for m in state["members"]):
                    raise ValueError(conflict)
            self.db.restore_groups(target)
        dest.append(source.pop(index))
        return True

    def mutate(self, route, body):
        """Apply an immediate edit under the write lock acquired by _post."""
        db = self.db
        if route == "/api/tags/apply-review":
            return self._apply_tag_review(body)
        if route == "/api/tags/move":
            try:
                db.move_web_tags(ids(body["ids"]), str(body.get("category_name", "")))
            except sqlite3.IntegrityError as exc:
                raise ValueError("目标分类中有同名标签，本批修改已取消") from exc
            return {}
        if route == "/api/group/add":
            gid, mids = int(body["id"]), ids(body["ids"])
            group = db.get_media(gid)
            if not group or group["media_type"] != "group" or any(not db.get_media(mid) or db.get_media(mid)["media_type"] == "group" for mid in mids):
                raise ValueError("请选择组及有效的单个媒体")
            before = db.group_snapshot()
            db.add_to_group(gid, mids)
            self.record_edit("group", before, db.group_snapshot())
            return {}
        if route == "/api/annotations":
            return self._apply_annotations(body)
        if route in ("/api/undo", "/api/redo"):
            return {"applied": self.replay_edit(route.endswith("undo"))}
        if route == "/api/alias":
            db.set_alias(int(body["id"]), str(body.get("alias", ""))[:300])
            return {}
        if route == "/api/reveal-file":
            return self._reveal_file(body)
        if route == "/api/rename":
            return self._rename_media(body)
        if route == "/api/cover":
            mid, cover = int(body["id"]), body.get("cover_id")
            if db.get_media(mid) is None or (cover is not None and (not db.get_media(cover) or db.get_media(cover)["media_type"] not in ("image", "animation"))):
                raise ValueError("请选择有效的图片或动图封面")
            self.check_expected(dict(db.get_media(mid)), body.get("expected", {}))
            db.set_media_cover(mid, cover, bool(body.get("hidden")))
            return {}
        if route == "/api/group":
            return self._edit_group(body)
        if route == "/api/group/rename":
            self.check_expected(dict(db.get_media(int(body["id"])) or {}), body.get("expected", {}))
            before = db.group_snapshot()
            db.rename_group(int(body["id"]), name(body["name"]))
            self.record_edit("group", before, db.group_snapshot())
            return {}
        if route == "/api/group/member":
            return self._edit_group_member(body)
        if route == "/api/boards":
            return db.edit_board(body)
        if route == "/api/reading":
            db.save_position(body)
            return dict(position=db.reading_position())
        if route == "/api/video-mark":
            return dict(marks=db.edit_video_mark(body))
        if route == "/api/organize":
            if body.get("op") not in ("add","done"):
                raise ValueError("请选择整理操作。")
            db.queue_media(ids(body.get("ids")),body["op"]=="add")
            return {}
        if route == "/api/versions":
            mids = ids(body.get("ids"))
            if body.get("op")=="compare":
                return dict(items=self.version_cards(mids))
            db.edit_image_versions(body.get("op"),mids,body.get("preferred"))
            return {}
        if route == "/api/remove":
            return self._remove_media(body)
        if route == "/api/restore":
            mid = db.restore_archive(int(body["id"]))
            self.storage.request()
            self.thumb_index.pending.set()
            return {"id": mid}
        if route == "/api/collection":
            if body.get("delete"):
                db.delete_collection(int(body["id"]))
            else:
                from dataclasses import asdict
                db.save_collection(name(body["name"]), asdict(SearchSpec.from_dict(body["spec"])))
            return {}
        if route == "/api/settings":
            return self._save_settings(body)
        if route == "/api/settings/delete-absent-records":
            return self._delete_absent_records(body)
        if route == "/api/manage":
            return self._manage_entity(body)
        raise FileNotFoundError("接口不存在")

    def _apply_tag_review(self, body):
        db = self.db
        proposals = body.get("suggestions")
        if isinstance(proposals, list):
            for p in proposals:
                if isinstance(p, dict) and p.get("action") == "rename" and not (
                        p.get("name") and ai_api.canonical_name(p["name"]) == p["name"]):
                    raise ValueError("新名称须符合 AI 标签命名规范")
                if isinstance(p, dict) and p.get("action") == "split" and isinstance(p.get("parts"), list):
                    for part in p["parts"]:
                        if not isinstance(part, dict) or not part.get("name") or ai_api.canonical_name(part["name"]) != part["name"]:
                            raise ValueError("拆出标签的名称须符合 AI 标签命名规范")
        try:
            mapping = db.apply_tag_review(proposals, body.get("expected"))
        except sqlite3.IntegrityError as exc:
            raise ValueError("目标分类中已有同名标签，本批修改已取消") from exc
        self.undo.clear()
        self.redo.clear()
        return {"tag_map": mapping}

    def _apply_annotations(self, body):
        db = self.db
        mids = ids(body["ids"])
        before = db.annotation_snapshot(mids)
        if len(before) != len(mids) or not mids:
            raise ValueError("所选媒体已移除")
        after = {mid: {**v, "tags": list(v["tags"]), "authors": list(v["authors"])} for mid, v in before.items()}
        for key, getter in (("tags", db.get_tag), ("authors", db.get_author)):
            add, remove = ids(body.get("add_" + key, [])), ids(body.get("remove_" + key, []))
            if any(getter(i) is None for i in add):
                raise ValueError("标签或发布者已移除")
            for value in after.values():
                values = {i: auto for i, auto in value[key] if i not in remove}
                values.update({i: 0 for i in add})
                value[key] = list(values.items())
        for value in after.values():
            self.check_expected(value, body.get("expected", {}))
            if "alias" in body:
                alias = body["alias"]
                if not isinstance(alias, str) or len(alias) > 300:
                    raise ValueError("别名过长")
                value["alias"] = alias.strip() or None
            if "favorite" in body:
                value["favorite"] = int(bool(body["favorite"]))
            if "notes" in body:
                if not isinstance(body["notes"], str) or len(body["notes"]) > 100000:
                    raise ValueError("备注过长")
                value["notes"] = body["notes"]
        db.restore_annotations(after)
        self.record_edit("annotation", before, after)
        return {}

    def _reveal_file(self, body):
        db = self.db
        mid = body.get("id")
        if type(mid) is not int or mid < 1:
            raise ValueError("请选择单个媒体")
        row = db.get_media(mid)
        if row is None:
            raise FileNotFoundError("媒体不存在或已移除")
        group = row["media_type"] == "group"
        relative = db.group_folder_relative(mid) if group else row["rel_path"]
        if not relative:
            raise FileNotFoundError("尚未找到组文件夹，请重新检索路径" if group else "文件不在原位置，请重新检索路径")
        target = safe_path(paths.DATA_DIR, relative)
        root = paths.MEDIA_DIR.resolve()
        if target == root or not target.is_relative_to(root):
            raise PermissionError("媒体路径超出允许范围")
        exists = target.is_dir if group else target.is_file
        missing = "组文件夹不在原位置，请重新检索路径" if group else "文件不在原位置，请重新检索路径"
        if not exists():
            raise FileNotFoundError(missing)
        try:
            (open_folder if group else reveal_file)(target)
        except OSError as exc:
            if not exists():
                raise FileNotFoundError(missing) from None
            raise RuntimeError("无法打开组文件夹" if group else "无法在资源管理器中选中文件") from exc
        return {}

    def _rename_media(self, body):
        db = self.db
        mid = int(body["id"])
        row = db.get_media(mid)
        if row is None or row["media_type"] == "group":
            raise ValueError("请选择单个媒体")
        target = safe_path(paths.DATA_DIR, row["rel_path"])
        if not target.is_relative_to(paths.MEDIA_DIR.resolve()):
            raise ValueError("媒体路径超出允许范围")
        self.check_expected(dict(row), body.get("expected", {}))
        db.rename_media(mid, name(body["name"]), alias=body.get("alias", row["alias"]), rename_file=bool(body.get("physical")))
        return {}

    def _edit_group(self, body):
        db = self.db
        mids = ids(body["ids"])
        if any(not db.get_media(i) or db.get_media(i)["media_type"] == "group" for i in mids):
            raise ValueError("组中不能包含其他组")
        before = db.group_snapshot()
        gid = body.get("id")
        if gid:
            if not db.get_media(gid) or db.get_media(gid)["media_type"] != "group":
                raise ValueError("组不存在")
            db.set_group_items(gid, mids, name=name(body["name"]))
        else:
            if not mids:
                raise ValueError("请先选择媒体")
            gid = db.create_group(name(body["name"]), mids)
        after = db.group_snapshot()
        for key in before.keys() | after.keys():
            before.setdefault(key, None)
            after.setdefault(key, None)
        self.record_edit("group", before, after)
        return {"id": gid}

    def _edit_group_member(self, body):
        db = self.db
        gid, mid = int(body["id"]), int(body["member_id"])
        members = db.get_group_media_ids(gid)
        if mid not in members:
            raise ValueError("组成员不存在")
        before = db.group_snapshot()
        index = members.index(mid)
        if body.get("remove"):
            members.remove(mid)
        else:
            destination = max(0, min(len(members) - 1, index + int(body.get("direction", 0))))
            members.insert(destination, members.pop(index))
        db.set_group_items(gid, members)
        self.record_edit("group", before, db.group_snapshot())
        return {}

    def _remove_media(self, body):
        db = self.db
        mids = ids(body["ids"])
        for mid in mids:
            row = db.get_media(mid)
            if row is None:
                raise ValueError("媒体不存在")
            if row["media_type"] == "group" and body.get("trash"):
                raise ValueError("组只能移除记录，组内媒体文件将保留")
        try:
            for mid in mids:
                try:
                    remove_to_archive(db, mid, bool(body.get("trash")))
                finally:
                    # Thumbnail refresh can fail after the DELETE has committed.
                    if db.get_media(mid) is None:
                        self.undo.clear()
                        self.redo.clear()
        finally:
            self.storage.request()
            self.thumb_index.pending.set()
        return {}

    def _save_settings(self, body):
        if "expected" in body:
            body = dict(body)
            self.check_expected(self.client_settings(), body.pop("expected"))
        if "roam_trigger" in body and body["roam_trigger"] not in settings.ROAM_TRIGGERS:
            raise ValueError("漫游播放时机无效")
        if "roam_animation" in body and type(body["roam_animation"]) is not bool:
            raise ValueError("漫游动图播放设置无效")
        if "roam_home" in body and type(body["roam_home"]) is not bool:
            raise ValueError("漫游入口设置无效")
        mode = body.get("media_storage_mode")
        if "media_storage_mode" in body and mode not in settings.MEDIA_STORAGE_MODES:
            raise ValueError("媒体存储模式无效")
        if "media_lossy_enabled" in body:
            enabled = body["media_lossy_enabled"]
            if type(enabled) is not bool:
                raise ValueError("有损压缩设置无效")
            if enabled and body.get("lossy_confirmed") is not True:
                raise ValueError("启用前须确认有损压缩会永久改变库内原件")
            if enabled and body.get("media_encoding", "original") != "original":
                raise ValueError("同格式有损压缩不能与格式转换同时启用")
        if "storage_paused" in body and type(body["storage_paused"]) is not bool:
            raise ValueError("暂停状态无效")
        if "media_quality" in body and body["media_quality"] not in settings.MEDIA_QUALITIES:
            raise ValueError("画质无效")
        if "media_encoding" in body or "media_quality" in body:
            encoding = body.get("media_encoding")
            if encoding not in settings.MEDIA_ENCODINGS:
                raise ValueError("请选择媒体存储方案")
            if encoding != "original" and body.get("encoding_confirmed") is not True:
                raise ValueError("启用前须确认格式转换将永久替换原件")
            if encoding == "compact" and body.get("lossy_confirmed") is not True:
                raise ValueError("启用极致节省前须确认画质损失")
            body = {**body, "media_lossy_enabled": False}
        if "capture_shortcut" in body:
            body["capture_shortcut"] = settings.normalize_capture_shortcut(body["capture_shortcut"])
        body = dict(body)
        for key in ("floating_enabled", "floating_position"):
            body.pop("desktop_" + key, None)
            if self.runtime_mode == "desktop" and key in body:
                body["desktop_" + key] = body.pop(key)
        body.pop("bridge_key", None)
        with self.sync_lock:
            settings.update(body)
            # Only acknowledge our own fields. A simultaneous peer change
            # to a different setting must still reach this page.
            saved = self.client_settings()
            for key in body:
                visible = key.removeprefix("desktop_")
                if visible in self.observed_settings:
                    self.observed_settings[visible] = saved[visible]
        if any(k in body for k in settings.STORAGE_KEYS):
            self.storage.request()
        return saved

    def _delete_absent_records(self, body):
        db = self.db
        archives, missing = ids(body.get("archive_ids")), ids(body.get("missing_ids"))
        if not 1 <= len(archives) + len(missing) <= 60:
            raise ValueError("请选择当前页的记录（最多 60 项）")
        db.delete_absent_records(archives, missing)
        if missing:
            self.undo.clear()
            self.redo.clear()
            self.storage.request()
        return {"deleted": len(archives) + len(missing)}

    def _manage_entity(self, body):
        db = self.db
        kind, action = body["kind"], body.get("action", "save")
        mid = body.get("id")
        if kind not in ("tag", "category", "author"):
            raise ValueError("管理类型无效")
        if kind == "author" and action == "delete_empty":
            expected = body.get("expected")
            if type(mid) is not int or mid < 1:
                raise ValueError("请选择要删除的发布者")
            if not isinstance(expected, dict) or not isinstance(expected.get("name"), str):
                raise ValueError("请刷新后核对发布者姓名")
            db.delete_empty_author(mid, expected["name"])
            self.undo.clear()
            self.redo.clear()
            return {}
        if mid and "expected" in body:
            if kind == "author":
                current = self.get("/api/author-profile", {"id": [mid]})
                current["platforms"] = [p["name"] for p in current["platforms"]]
            elif kind == "tag":
                current = db.tag_editor_state(mid)
            else:
                current = dict(db.get_category(mid) or {})
            self.check_expected(current, body["expected"])
            if kind == "author" and action == "save":
                body = {**current, **body}
        if action == "delete":
            getattr(db, "delete_" + kind)(int(mid))
            self.undo.clear()
            self.redo.clear()
            return {}
        if kind == "author" and ("links" in body or "aliases" in body):
            if mid and 'links' not in body:
                old = db.get_author(mid)
                if old is None:
                    raise ValueError('发布者不存在')
                body = {**dict(old), 'links': db.get_links('author', mid), 'platforms': [r['name'] for r in db.get_author_platforms(mid)], **body}
            aid, mapping = db.save_author_editor(body, return_mapping=True)
            if mapping:
                self.undo.clear()
                self.redo.clear()
            self.refresh_icons()
            return {"id": aid, "author_map": mapping}
        label = name(body["name"])
        if kind == "category":
            return {"id": db.save_web_category(label, mid, **({"color": body["color"]} if "color" in body else {}))}
        if kind == "tag" and ("category_name" in body or "aliases" in body):
            old = db.get_tag(mid) if mid else None
            old_category = db.get_category(old['category_id']) if old and old['category_id'] else None
            category_name = body.get('category_name', old_category['name'] if old_category else '')
            tid, mapping = db.save_web_tag(label, mid, category_name, return_mapping=True,
                                      **({'aliases': body['aliases']} if 'aliases' in body else {}))
            if 'aliases' in body:
                self.undo.clear()
                self.redo.clear()
            return {"id": tid, "tag_map": mapping}
        if mid:
            getattr(db, "rename_" + kind)(int(mid), label)
        elif kind == "tag":
            mid = db.get_or_create_tag(label, body.get("category_id"))
        else:
            if kind == "author":
                existing = db.find_author(label)
                if existing:
                    return {"id": existing["id"]}
            mid = getattr(db, "get_or_create_" + kind)(label)
        if kind == "tag" and "category_id" in body:
            db.move_tag(mid, body["category_id"])
        if kind == "author":
            if "links" in body:
                db.put_links("author", mid, body["links"])
                self.refresh_icons()
            db.set_author_profile(mid, str(body.get("introduction", "")), body.get("platforms", []))
            if "cover_media_id" in body:
                cover = body["cover_media_id"]
                if cover is not None and not db.get_media(cover):
                    raise ValueError("封面媒体不存在")
                db.set_author_cover(mid, cover)
        return {"id": mid}


class LocalServer(ThreadingHTTPServer):
    daemon_threads = False
    block_on_close = True

    def __init__(self, address, service, *, advertised_port=None):
        if address[0] != "127.0.0.1":
            raise ValueError("网页版仅允许绑定本机 127.0.0.1")
        self.service = service
        self.advertised_port = advertised_port
        self.discovery_listener = None
        self.slots = threading.BoundedSemaphore(24)
        # Leave room for uploads and control requests even when multiple tabs are idle.
        self.reusable = threading.BoundedSemaphore(8)
        self.closing = False
        self.bridge_slots = threading.BoundedSemaphore(2)
        super().__init__(address, Handler)

    def advertise_port(self, ports=None):
        default, locator = ports or BRIDGE_PORTS[self.service.runtime_mode]
        if self.server_port in (default, locator):
            return
        try:
            listener = LocalServer(("127.0.0.1", locator), self.service, advertised_port=self.server_port)
        except OSError as exc:
            if exc.errno not in (errno.EADDRINUSE, 10048) and getattr(exc, "winerror", None) != 10013:
                raise
            return  # Another portable copy may already own the well-known address.
        threading.Thread(target=listener.serve_forever, kwargs={"poll_interval": .1}, daemon=True).start()
        self.discovery_listener = listener

    def server_close(self):
        self.closing = True
        if self.discovery_listener is not None:
            self.discovery_listener.shutdown()
            self.discovery_listener.server_close()
            self.discovery_listener = None
        super().server_close()

    def server_bind(self):
        if os.name == "nt":
            self.allow_reuse_address = False
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def process_request(self, request, client_address):
        self.slots.acquire()
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


class Handler(BaseHTTPRequestHandler):
    disable_nagle_algorithm = True
    reusable = False
    served = 0

    def handle(self):
        try:
            super().handle()
        except ConnectionError:
            # An idle browser tab can close a pooled socket at any time.
            pass
        finally:
            if self.reusable:
                self.server.reusable.release()

    def handle_one_request(self):
        self.protocol_version = "HTTP/1.0"
        if self.reusable:
            # On Windows shutting down the socket does not reliably interrupt
            # readline(). Check buffered/pipelined bytes before waiting for a new GET.
            self.connection.setblocking(False)
            buffered = self.rfile.peek(1)
            deadline = time.monotonic() + 2
            while not buffered:
                if self.server.closing or self.server.service.closed or time.monotonic() >= deadline:
                    self.close_connection = True
                    return
                if select.select([self.connection], [], [], .10)[0]:
                    break
            self.connection.settimeout(2)
        super().handle_one_request()

    def parse_request(self):
        if self.reusable:
            self.connection.settimeout(30)
        if not super().parse_request():
            return False
        self.served += 1
        return True

    def send_response(self, code, message=None):
        # Opt in only for length-delimited, bodyless local reads. The bridge, TLS
        # phone adapter, Range, uploads and streams retain their original lifecycle.
        if (isinstance(self.server, LocalServer) and self.command == "GET" and code in (200, 304)
                and self.request_version == "HTTP/1.1" and self.served < 96
                and not self.server.closing and not self.server.service.closed
                and not any(h in self.headers for h in ("Content-Length", "Transfer-Encoding", "Expect", "Range", "Upgrade"))
                and "close" not in ",".join(self.headers.get_all("Connection", [])).lower()):
            route = self.path.partition("?")[0]
            if (route in STATIC_ASSETS or route.startswith("/thumb/")
                    or route in ("/api/bootstrap", "/api/media", "/api/roam", "/api/roam/items")):
                if self.reusable or self.server.reusable.acquire(blocking=False):
                    self.reusable = True
                    self.close_connection = False
                    self.protocol_version = "HTTP/1.1"
        super().send_response(code, message)

    def log_message(self, *args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(30)

    def headers_common(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; style-src 'self'; script-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")

    def log_http_problem(self, status, exc=None):
        # Only known operation names enter the log. Resource paths may contain media names.
        path = self.path.partition("?")[0]
        parts = path.strip("/").split("/")
        root = parts[0]
        if root in ("api", "bridge"):
            route = path if len(parts) <= 3 and all(part in HTTP_LOG_PATH_WORDS for part in parts[1:]) else "/" + root
        elif root in ("media", "thumb", "preview", "download", "staged", "staged-avatar", "guide-images", "icon", "avatar"):
            route = "/" + root
        else:
            route = "/static"
        fields = dict(route=route, status=status, kind=self.command)
        if exc:
            fields["error_type"] = type(exc).__name__
            if isinstance(exc, ai_api.AIConnectionError) and exc.status:
                fields["metrics"] = {"provider_status": exc.status}
            if exc.__traceback__:
                import traceback
                frames = traceback.extract_tb(exc.__traceback__)[-12:]
                if status != 500:
                    frames = frames[-1:]
                fields["trace"] = " → ".join(f"{Path(f.filename).name}:{f.lineno} {f.name}"
                                             for f in frames)
        self.server.service.diagnostics.event("http.failed" if status == 500 else "http.rejected",
                                              "ERROR" if status == 500 else "WARNING", **fields)

    def json(self, value, status=200):
        try:
            self._json(value, status)
        except (ConnectionError, TimeoutError):
            # Browsers cancel in-flight thumbnail/API requests during navigation.
            pass

    def _json(self, value, status=200):
        content = json.dumps(value, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.headers_common()
        if self.path.startswith("/bridge/"):
            self.bridge_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(content)

    def check_request(self, write=False):
        expected = f"127.0.0.1:{self.server.server_port}"
        if self.headers.get("Host") != expected or self.headers.get("Sec-Fetch-Site") == "cross-site":
            raise PermissionError("仅允许从本机页面访问")
        if self.headers.get("Origin", "http://" + expected) != "http://" + expected:
            raise PermissionError("请求来源无效")
        if write and not secrets.compare_digest(self.headers.get("X-Library-Token", ""), self.server.service.token):
            raise PermissionError("页面已过期，请刷新后重试")

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        self.dispatch(False)

    def do_OPTIONS(self):
        try:
            self.check_bridge()
            self.send_response(204)
            self.bridge_headers()
            self.send_header("Content-Length", "0")
            self.end_headers()
        except PermissionError as exc:
            self.log_http_problem(403, exc)
            self.json({"error": str(exc)}, 403)

    def check_bridge(self):
        expected = f"127.0.0.1:{self.server.server_port}"
        origin = self.headers.get("Origin", "")
        if self.headers.get("Host") != expected or not re.fullmatch(r"chrome-extension://[a-p]{32}", origin):
            raise PermissionError("仅允许已配对的Chrome扩展")
        if self.path == "/bridge/discover":
            if self.command not in ("POST", "OPTIONS") or origin != CAPTURE_EXTENSION_ORIGIN:
                raise PermissionError("仅允许本项目的采集扩展自动连接")
            return
        # This single enrollment route authenticates with a one-use challenge and
        # an explicit decision in the native window instead of an existing key.
        if self.command == "POST" and self.path == "/bridge/desktop-pair" and self.server.service.runtime_mode == "desktop":
            return
        if self.command != "OPTIONS":
            value = self.headers.get("X-Bridge-Key", "") or parse_qs(urlsplit(self.path).query).get("key", [""])[0]
            if not self.server.service.bridge_key or not secrets.compare_digest(value, self.server.service.bridge_key):
                raise PermissionError("连接凭据已失效，请在扩展状态页重新检测两端")

    def bridge_headers(self):
        self.send_header("Access-Control-Allow-Origin", self.headers.get("Origin", ""))
        self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Headers", "Content-Type,X-Bridge-Key")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
        self.send_header("Access-Control-Allow-Private-Network", "true")

    def do_POST(self):
        self.dispatch(True)

    def stream_tag_review(self, body, *, imports=False):
        self.send_response(200)
        self.headers_common()
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

        def emit(kind, value):
            if imports and (service.closed or select.select([self.connection], [], [], 0)[0]):
                raise ConnectionAbortedError()
            if kind == "check":
                return
            packet = json.dumps({"kind": kind, "value": value}, ensure_ascii=False, separators=(",", ":"))
            self.wfile.write((packet + "\n").encode())
            self.wfile.flush()

        service = self.server.service
        review_id = body.get("review_id") or uuid.uuid4().hex
        started = keep_review = False
        try:
            try:
                if imports:
                    result = service.post("/api/ai/tag", body, activity=emit)
                    emit("result", result)
                    return
                service.begin_tag_review(review_id)
                started = True
                review = service.ai_request("/api/ai/organize-tags", body, activity=emit)
                with service.lock:
                    if not service.owns_review(service.current_tag_review(), review_id):
                        raise ValueError("本次整理已结束，请重新生成建议。")
                    service.tag_review["seen"] = time.monotonic()
                emit("result", review)
                keep_review = bool(body.get("review_id") and review["suggestions"])
            except ValueError as exc:
                self.log_http_problem(400, exc)
                emit("error", service.error_message(exc))
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                raise
            except Exception as exc:
                self.log_http_problem(500, exc)
                emit("error", service.error_message(exc))
        except OSError:
            pass  # The review window disconnected.
        finally:
            if started and not keep_review:
                service.end_tag_review(review_id)

    def _send_content(self, content, mime, *, cache_control=None):
        """Send an in-memory response. Large files and range requests use file()."""
        self.send_response(200)
        self.headers_common()
        self.send_header("Content-Type", mime)
        if cache_control is not None:
            self.send_header("Cache-Control", cache_control)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(content)

    def dispatch(self, write):
        page_id.set(self.headers.get("X-Library-Page", "")[:64])
        try:
            if self.server.advertised_port is not None and self.path != "/bridge/discover":
                raise FileNotFoundError("该端口仅用于查找媒体管理器")
            is_bridge = self.path.startswith("/bridge/")
            if is_bridge:
                self.check_bridge()
            else: self.check_request(write)
            url = urlsplit(self.path)
            route, query = unquote(url.path), parse_qs(url.query)
            service = self.server.service
            if write and self.path == "/bridge/discover":
                if self.headers.get("Content-Length", "0") != "0":
                    raise ValueError("自动发现请求不需要正文")
                if self.server.advertised_port is not None:
                    return self.json(dict(application="media-files-manager", mode=service.runtime_mode,
                                          port=self.server.advertised_port))
                return self.json(service.bridge_info())
            if is_bridge and not write:
                if route == "/bridge/socket":
                    if not self.server.bridge_slots.acquire(blocking=False):
                        raise ValueError("扩展连接过多")
                    try:
                        return websocket(self, service)
                    finally:self.server.bridge_slots.release()
                if route == "/bridge/status":
                    return self.json(dict(connected=True, protocol=2, instance=service.instance_id,
                                          desktop=service.runtime_mode == "desktop"))
                raise FileNotFoundError("桥接地址不存在")
            if write:
                length = int(self.headers.get("Content-Length", "-1"))
                if route == "/bridge/desktop-pair" and not 0 < length <= 256:
                    raise ValueError("连接请求大小无效")
                if route == "/bridge/image":
                    return self.json(service.capture_upload(query['id'][0], int(query.get('index', ['0'])[0]), self.rfile, length))
                if route == "/bridge/avatar":
                    if not 0 < length <= 1024*1024:
                        raise ValueError("头像过大")
                    service.uploads[query["id"][0]]["avatar"] = png_image(self.rfile.read(length), 256)
                    return self.json({})
                if route == "/api/tools/run":
                    return self.json(tool_jobs.receive(service, self.rfile, length, self.media_path))
                if route == "/api/upload/file":
                    stream = self.rfile
                    if 0 <= length <= 65536:
                        import io
                        stream = io.BytesIO(self.rfile.read(length))
                    return self.json(service.upload_file(query["id"][0], query["name"][0], stream, length))
                if not 0 <= length <= 8 * 1024 * 1024:
                    raise ValueError("请求大小无效")
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("请求必须是对象")
                if is_bridge:
                    if route == "/bridge/desktop-pair":
                        return self.json(service.pair_desktop(self.headers["Origin"], body))
                    if route == "/bridge/show-desktop":
                        if service.runtime_mode != "desktop":
                            return self.json({"shown": False})
                        from ..runtime import activate_desktop
                        uid = body.get("upload_id")
                        with service.lock:
                            if uid:
                                upload = service.uploads.get(uid)
                                if not upload or not upload.get("capture"):
                                    raise FileNotFoundError("采集草稿已结束")
                                holder = upload.get("editor_page", "")
                                if holder and not holder.startswith("desktop-") and time.monotonic()-upload["last_seen"] <= 120:
                                    raise ValueError("此草稿正在另一编辑页中审核")
                            item = body.get("media_id")
                            if item is not None and (type(item) is not int or not service.db.get_media(item)):
                                raise FileNotFoundError("媒体记录不存在")
                            shown = activate_desktop(service.library_id, self.server.server_port)
                            if not shown:
                                raise ValueError("桌面窗口正忙，采集草稿仍在桌面端待审核")
                            if item is not None:
                                service.requested_desktop_item = item
                            if uid:
                                service.requested_desktop_draft = uid
                        return self.json({"shown": shown})
                    if route == "/bridge/options":
                        return self.json({})
                    if route == "/bridge/diagnostics":
                        service.record_capture_diagnostic(body)
                        return self.json({})
                    if route == "/bridge/work-status":
                        return self.json(service.work_status(body))
                    if route == "/bridge/prepare":
                        return self.json(service.capture_prepare(body))
                    if route == "/bridge/finish":
                        return self.json(service.capture_finish(body["upload_id"]))
                    if route == "/bridge/capture-result":
                        return self.json(service.capture_result(body["task_id"], body["upload_id"]))
                    if route == "/bridge/error":
                        service.report_capture_error(body.get("error", "获取失败"))
                        uid = body.get("upload_id")
                        with service.lock:
                            if (uid and uid in service.uploads and service.uploads[uid]["state"] not in ("importing", "processing")
                                    and not service.uploads[uid].get("sealed")):
                                service.release_upload(uid)
                        return self.json({})
                    raise FileNotFoundError("桥接地址不存在")
                if route == "/api/shutdown":
                    self.json({"closed": True})
                    threading.Thread(target=self.server.shutdown, daemon=True).start()
                    return
                if route == "/api/ai/tag/stream":
                    return self.stream_tag_review(body, imports=True)
                if route == "/api/ai/organize-tags/stream":
                    return self.stream_tag_review(body)
                if route == "/api/playback":
                    return self.playback_segment(body)
                if route == "/api/source-clip":
                    return self.source_clip(body)
                return self.json(service.post(route, body))
            if route in ("/shortcut-keys.js", "/scrollbars.js"):
                return self.file(_APP / "extension" / route[1:], cache=True)
            if route == "/extension.zip":
                import zipfile
                extension = extension_directory()
                with tempfile.TemporaryDirectory(dir=service.root) as directory:
                    target = Path(directory) / "media-manager-chrome.zip"
                    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
                        for pattern in ("manifest.json", "*.js", "*.html", "*.css", "icons/*.png", "README.md", "LICENSE"):
                            for source in sorted(extension.glob(pattern)):
                                relative = source.relative_to(extension)
                                archive.write(safe_path(extension, relative), relative)
                    return self.file(target, target.name)
            if route.startswith("/api/"):
                return self.json(service.get(route, query))
            if route.startswith("/staged-avatar/"):
                upload = service.uploads[route.rsplit("/", 1)[1]]
                if not upload.get("avatar"):
                    raise FileNotFoundError("无采集头像")
                content, mime = upload["avatar"]
                return self._send_content(content, mime)
            if route.startswith("/staged/"):
                parts = route.split("/")
                with service.lock:
                    upload = service.uploads.get(parts[2])
                    if not upload or upload["state"] not in ("uploading", "capturing"):
                        raise FileNotFoundError("草稿已提交或丢弃")
                    folder = upload["root"]
                try:
                    return self.file(safe_path(folder, "/".join(parts[3:])))
                finally:
                    with service.lock:
                        if folder.parent in service.retired_upload_dirs:
                            service._clean_retired_uploads()
            if route.startswith(("/site-icon/", "/author-avatar/", "/preview/", "/media/", "/thumb/", "/download/")):
                return self.serve_media(route, query)
            if route in ("/", "/connect-chrome"):
                connection = service.bridge_info()
                marker = '<meta name="mfm-connection" content="'+html.escape(json.dumps(connection), quote=True)+'">'
                pairing = route == "/connect-chrome" or (service.runtime_mode == "desktop"
                          and "MediaFilesManagerDesktop" not in self.headers.get("User-Agent", ""))
                template = "connect-chrome.html" if pairing else "index.html"
                content = (STATIC/template).read_text(encoding="utf-8").replace('</head>', marker+'</head>').encode("utf-8")
                return self._send_content(content, "text/html; charset=utf-8", cache_control="no-store")
            if re.fullmatch(r"/guide-images/[a-zA-Z0-9-]+-[1-9][0-9]*\.webp", route):
                return self.file(safe_path(STATIC / "guide-images", route.rsplit("/", 1)[1]), cache=True)
            if route == "/connect-chrome.js":
                return self.file(STATIC / "connect-chrome.js", cache=True)
            if route not in STATIC_ASSETS:
                raise FileNotFoundError("页面不存在")
            return self.file(STATIC / STATIC_ASSETS[route], cache=True)
        except PermissionError as exc:
            self.log_http_problem(403, exc)
            self.json({"error": self.server.service.error_message(exc)}, 403)
        except FileNotFoundError as exc:
            self.log_http_problem(404, exc)
            self.json({"error": self.server.service.error_message(exc)}, 404)
        except ai_api.AIConnectionError as exc:
            self.log_http_problem(400, exc)
            self.json({"error": self.server.service.error_message(exc), "kind": "ai_connection"}, 400)
        except (ValueError, KeyError, TypeError, sqlite3.IntegrityError) as exc:
            self.log_http_problem(400, exc)
            self.json({"error": self.server.service.error_message(exc)}, 400)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception as exc:
            self.log_http_problem(500, exc)
            self.json({"error": self.server.service.error_message(exc)}, 500)

    @staticmethod
    def media_path(row):
        target = safe_path(paths.DATA_DIR, row["rel_path"])
        if not target.is_relative_to(paths.MEDIA_DIR.resolve()):
            raise PermissionError("媒体路径无效")
        return target

    def source_clip(self, body):
        service = self.server.service
        mid = body.get("id")
        if type(mid) is not int or not 0 < mid < 2**63:
            raise ValueError("请选择库中的音频或视频。")
        row = service.db.get_media(mid)
        if not row or row["missing"] or row["media_type"] not in ("audio", "video"):
            raise FileNotFoundError("没有可用的音频或视频。")
        clip = service.inline_playback.source_clip(
            self.media_path(row), body.get("start"),
            lambda: service.closed or bool(select.select([self.connection], [], [], 0)[0]))
        return self._send_content(clip, "audio/wav", cache_control="no-store")

    def playback_segment(self, body):
        service = self.server.service
        if service.runtime_mode != "desktop":
            raise PermissionError("仅限桌面版使用")
        route = unquote(body["source"])
        if re.fullmatch(r"/media/[1-9][0-9]*", route):
            row = service.db.get_media(int(route.split("/")[2]))
            if not row:
                raise FileNotFoundError("媒体不存在")
            target = self.media_path(row)
            kind = importer.decoder_type_for(target, row["media_type"])
        elif route.startswith("/staged/"):
            _, _, uid, relative = route.split("/", 3)
            with service.lock:
                upload = service.uploads.get(uid)
                if not upload or upload["state"] != "uploading":
                    raise FileNotFoundError("导入草稿不可用")
                target = safe_path(upload["root"], relative)
                if target not in upload["files"]:
                    raise FileNotFoundError("文件不在导入列表中")
                kind = importer.media_type_for(target)
        else:
            raise ValueError("播放来源无效")

        def cancelled():
            return service.closed or bool(select.select([self.connection], [], [], 0)[0])

        if body.get("check_audio") is True:
            return self.json({"aac": kind == "video" and service.inline_playback.needs_aac_decoder(target, cancelled)})
        data, duration, codecs = service.inline_playback.segment(
            target, kind, body["start"], body.get("preview", False), cancelled)
        self.send_response(200)
        self.headers_common()
        self.send_header("Content-Type", f"{kind}/webm")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Playback-Codecs", codecs)
        self.send_header("X-Playback-Duration", str(duration))
        self.send_header("X-Playback-Seconds", str(SEGMENT_SECONDS))
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def serve_media(self, route, query):
        service = self.server.service
        if route.startswith("/site-icon/"):
            row = service.db.icon_data(unquote(route.removeprefix("/site-icon/")))
            data = row["content"] if row and row["content"] else None
            if not data:
                raise FileNotFoundError("网站图标尚未获取")
            return self._send_content(data, row["mime"])
        if route.startswith("/author-avatar/"):
            row = service.db.avatar_data(int(route.rsplit("/", 1)[1]))
            if not row:
                raise FileNotFoundError("未设置发布者头像")
            return self._send_content(row["content"], row["mime"])
        if route.startswith("/preview/"):
            row = service.db.get_media(int(route.rsplit("/", 1)[1]))
            if row is None or row["media_type"] not in ("image", "animation", "video"):
                raise FileNotFoundError("没有原文件预览")
            content = service.preview(row, high_density=True) if query.get("size") == ["2560"] else service.preview(row)
            return self._send_content(content, "image/jpeg", cache_control="private, no-cache")
        if route.startswith("/media/") or route.startswith("/thumb/"):
            mid = int(route.rsplit("/", 1)[1])
            row = service.db.get_media(mid)
            if row is None or row["media_type"] == "group" and route.startswith("/media/"):
                raise FileNotFoundError("媒体不存在")
            if route.startswith("/thumb/"):
                if row["media_type"] == "group":
                    service.db.retry_group_cover(mid)
                target = safe_path(paths.THUMBS_DIR, f"{mid}.jpg")
                return self.file(target, cache=True)
            target = self.media_path(row)
            download = "download" in query or row["media_type"] == "other"
            return self.file(target, exporter.download_name(row, target) if download else None)
        if route.startswith("/download/"):
            parts = route.split("/")
            if len(parts) != 4 or parts[2] not in service.tasks or service.tasks[parts[2]]["status"] != "completed":
                raise FileNotFoundError("下载不存在或未完成")
            return self.file(safe_path(service.root / parts[2], parts[3]), parts[3])

    def file(self, target, download=None, cache=False):
        if not target.is_file():
            raise FileNotFoundError("文件不在原位置")
        with target.open("rb") as source:
            info = os.fstat(source.fileno())
            size = info.st_size
            etag = f'"{info.st_mtime_ns:x}-{size:x}"'
            if cache and self.headers.get("If-None-Match") == etag:
                self.send_response(304)
                self.headers_common()
                self.end_headers()
                return
            start, end, status = 0, size - 1, 200
            value = self.headers.get("Range")
            if value:
                match = re.fullmatch(r"bytes=(\d*)-(\d*)", value)
                if not match or not any(match.groups()):
                    start = size
                elif match[1]:
                    start = int(match[1])
                    end = min(int(match[2]), end) if match[2] else end
                else:
                    start = max(0, size - int(match[2]))
                    if int(match[2]) == 0:
                        start = size
                if start >= size or start > end:
                    self.log_http_problem(416)
                    self.send_response(416)
                    self.headers_common()
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                status = 206
            self.send_response(status)
            self.headers_common()
            self.send_header("Content-Type", mimetypes.guess_type(str(target))[0] or "application/octet-stream")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "private, no-cache" if cache else "no-store")
            if cache:
                self.send_header("ETag", etag)
            if download:
                self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(download, safe=""))
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            remaining = max(0, end - start + 1)
            self.send_header("Content-Length", str(remaining))
            self.end_headers()
            if self.command == "HEAD":
                return
            source.seek(start)
            while remaining:
                chunk = source.read(min(1024 * 1024, remaining))
                if not chunk:
                    self.close_connection = True
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)
