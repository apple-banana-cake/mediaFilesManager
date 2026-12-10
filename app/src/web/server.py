"""Loopback-only, dependency-free HTTP adapter for the portable media library."""

import json
import mimetypes
import os
import random
import re
import secrets
import shutil
import sqlite3
import tempfile
import threading
import uuid
import html
import hashlib
import time
import queue
from contextvars import ContextVar, copy_context
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

from .. import config_io, converter, exporter, importer, paths, settings, similar
from ..folder_rules import metadata_for_file
from ..recovery import ReturnedTrash, remove_to_archive
from ..runtime import open_folder, reveal_file
from ..searcher import SearchSpec, count
from ..diagnostics import DiagnosticLog
from ..db import AITagCache
from ..storage_maintenance import StorageMaintenance
from .editor_service import EditorService
from . import ai_api, ai_cache
from .links import png_image
from .bridge import websocket

STATIC = Path(__file__).resolve().parent / "static"
page_id = ContextVar("library_page", default="")
MAX_UPLOAD = 8 * 1024 ** 3
MAX_UPLOAD_BATCHES = 50
REVIEW_BUSY = "标签整理正在使用标签库，请先保存或结束整理，再进行此操作。"
HTTP_LOG_PATH_WORDS = frozenset("""
    ack add ai alias annotations archives author-feed author-profile authors avatar bootstrap bridge
    cancel capture capture-result clear collection config convert cover cover-candidates delete delete-absent-records
    detail diagnostics discard editor error event export file finish group groups health icons image
    import inspect items logs maintenance manage media member members models move options pair prepare
    preview profiles rebuild-thumbs redo refresh remove remove-item rename report request restore retry reveal-file
    roam save scan selection settings shutdown similar socket start status storage tag tags task tasks
    test themes undo upload absent-records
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


def ids(value):
    if not isinstance(value, list) or len(value) > 60 or any(type(v) is not int or v < 1 for v in value):
        raise ValueError("请选择当前页的媒体（最多 60 项）")
    return list(dict.fromkeys(value))


def name(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 300:
        raise ValueError("名称不能为空，且不能超过 300 字符")
    return value.strip()


class LibraryService(EditorService):
    def __init__(self, database, diagnostics=None):
        self.db = database
        self.library_id = paths.library_id(database.path)
        self.token = secrets.token_urlsafe(32)
        self.temp = tempfile.TemporaryDirectory(prefix="mfm_web_")
        self.root = Path(self.temp.name)
        self.lock = threading.RLock()
        self.mutations = threading.Lock()
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="library")
        self.tasks = {}
        self.ai_connections = ai_api.Connections()
        self.ai_catalogs = ai_api.ModelCatalogs()
        self.ai_results = ai_cache.TagResults(AITagCache(database.path))
        self.ai_protocols = ai_cache.ProtocolHints()
        self.ai_slots = threading.BoundedSemaphore(2)
        self.tag_review = None
        self.tag_writers = 0
        self.uploads = {}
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
        self.preview_bytes = 0
        self.network_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="site-icons")
        self.icon_scopes = set()
        self.icon_future = None
        self.bridge_queue = None
        self.bridge_error = ""
        self.capture_errors = deque(maxlen=16)
        self.capture_error_revision = 0
        self.bridge_seen = 0
        self.icon_revision = 0
        self.bridge_key = settings.get("bridge_key", "")
        if not self.bridge_key:
            self.bridge_key=secrets.token_urlsafe(32)
            settings.set("bridge_key",self.bridge_key)
        self.instance_id=uuid.uuid4().hex
        self.bridge_diagnostic={"phase":"waiting","message":"尚未检测到Chrome扩展。请确认已加载新版扩展，并打开工具网页。","extension_version":""}
        self.decode_slots = threading.BoundedSemaphore(2)
        self.diagnostics = diagnostics or DiagnosticLog()
        self.diagnostics.secrets = (self.token, self.bridge_key)
        self.diagnostics.event("service.start", version=BUILD_ID)
        self.storage = StorageMaintenance(self.db, self.mutations.locked, self.diagnostics,
                                          mutation_lock=self.mutations)

    def close(self, wait_for_requests=None):
        with self.lock:
            self.closed = True
            self.stop_trash_checks.set()
            if self.upload_cleanup_timer is not None:
                self.upload_cleanup_timer.cancel()
            for task in self.tasks.values():
                task["cancel"].set()
        if wait_for_requests is not None:
            wait_for_requests()
        self.storage.close()
        self.pool.shutdown(wait=True)
        self.network_pool.shutdown(wait=True)
        for upload in self.uploads.values():
            if "unfinished_import" in upload:
                try:
                    self.finish_interrupted_import(upload, discard=True)
                except sqlite3.Error as exc:
                    self.diagnostics.event("import.finalize_failed", "WARNING", error=str(exc))
        try:
            self.temp.cleanup()
        except PermissionError as exc:
            # An external program can still own a Windows file handle after
            # our requests and workers have stopped.
            self.diagnostics.event("service.cleanup_failed", "WARNING", error=str(exc))
        self.diagnostics.event("service.stop")
        self.diagnostics.close()

    def send_bridge(self, action):
        if self.bridge_queue is None:
            raise ValueError("Chrome扩展尚未连接，请在设置中查看连接诊断")
        try: self.bridge_queue.put_nowait(dict(type=action))
        except queue.Full: raise ValueError("正在等待浏览器响应，请稍后重试")

    def rows(self, rows):
        result = [{k:v for k,v in dict(row).items() if k!='source_context'} for row in rows]
        authors = self.db.authors_by_media([r["id"] for r in result])
        groups = self.db.group_summaries([r["id"] for r in result if r["media_type"] == "group"])
        for row in result:
            row["authors"] = authors.get(row["id"], [])
            if row["id"] in groups:
                row["group"] = groups[row["id"]]
        return result

    def metadata(self):
        tags, categories = self.db.web_taxonomy()
        return dict(token=self.token, revision=self.revision, integrity_ok=self.db.integrity_ok,
                    library_id=self.library_id,
                    stats=self.db.web_stats(), tags=tags, categories=categories,
                    disk_usage=self.storage.usage(),
                    authors=self.db.web_authors(),
                    platforms=[dict(r) for r in self.db.list_platforms()],
                    collections=self.db.list_collections(), batches=self.db.list_import_batches(),
                    settings=settings.load(), ffmpeg=converter.ffmpeg_available(), demo=getattr(self, "demo", False))

    def roam_overview(self, seed, previous, older_only):
        recent = self.db.web_media(SearchSpec(collection="recent"), limit=5, available_only=True)
        fresh = {row["id"] for row in recent}
        older = [row for row in self.db.web_media(SearchSpec(), limit=160, sort="oldest",
                                                   available_only=True) if row["id"] not in fresh]
        today = self.db.now_iso()[:10]
        pool = [row for row in older if row["imported_at"][:10] < today]
        random.Random(seed).shuffle(pool)
        pool.sort(key=lambda row: row["id"] in previous)
        candidates = pool[:24]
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

    def detail(self, mid):
        row = self.db.get_media(mid)
        if row is None:
            raise FileNotFoundError("媒体不存在或已移除")
        folder = self.db.group_folder_relative(mid) if row['media_type'] == 'group' else None
        return {**dict(row), "disk_folder": f"data/{folder}" if folder else None,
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
        key = (str(source), stat.st_mtime_ns, stat.st_size, size)
        with self.lock:
            if key in self.previews:
                self.previews.move_to_end(key)
                return self.previews[key]
        with self.decode_slots:
            with self.lock:
                if key in self.previews:
                    return self.previews[key]
            try:
                content = self.preview_jpeg(source, row["media_type"], size)
            except ValueError as exc:
                raise FileNotFoundError("无法生成原文件预览") from exc
            with self.lock:
                if key in self.previews:
                    return self.previews[key]
                self.previews[key] = content
                self.preview_bytes += len(content)
                while self.preview_bytes > 38 * 1024 * 1024 or len(self.previews) > 128:
                    _, old = self.previews.popitem(last=False)
                    self.preview_bytes -= len(old)
            return content

    def get(self, route, query):
        one = lambda key, default="": query.get(key, [default])[0]
        offset = max(0, int(one("offset", "0")))
        if route == "/api/health":
            return dict(application="media-files-manager", version=2, bridge_protocol=2,
                        build=BUILD_ID, library_id=self.library_id, demo=getattr(self, "demo", False))
        if route == "/api/logs":
            return self.diagnostics.snapshot(one("limit", "200"))
        if route == "/api/storage/status":
            return self.storage.snapshot()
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
            with self.lock:
                now = time.monotonic()
                owner = page_id.get()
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
                after_error = int(one("after_error", "0"))
                errors = [msg for revision, msg in self.capture_errors if revision > after_error]
                return dict(upload_id=drafts[0]["id"] if drafts else None, drafts=drafts,
                            errors=errors, error_revision=self.capture_error_revision,
                            error=self.bridge_error, connected=self.bridge_queue is not None,
                            icon_revision=self.icon_revision, connection=self.bridge_diagnostic)
        if route == "/api/bootstrap":
            if one("initial") == "1":
                # Capture the task baseline first. Finishes during/after metadata
                # loading will still be observed by the browser's first poll.
                with self.lock:
                    states = [{"id": t["id"], "status": t["status"]}
                              for t in reversed(list(self.tasks.values()))]
                    review_busy = bool(self.current_tag_review())
                return {**self.metadata(), "task_states": states, "tag_review_busy": review_busy}
            return self.metadata()
        if route == "/api/media":
            spec = SearchSpec.from_dict(json.loads(one("spec", "{}")))
            rows, total = self.db.web_library_page(spec, offset, 60, one("sort"))
            return dict(items=self.rows(rows), total=total, offset=offset)
        if route == "/api/roam/items":
            scope = SearchSpec.from_dict(json.loads(one("scope", "{}")))
            filters = SearchSpec.from_dict(json.loads(one("filters", "{}")))
            return self.db.roam_page(scope, filters, offset, one("sort"), one("month"),
                                     one("timeline") == "1", int(one("seed")) if one("seed") else None,
                                     tuple(dict.fromkeys(int(v) for v in one("lead").split(",")[:15] if v)))
        if route == "/api/roam":
            seed = int(one("seed", "0"))
            previous = {int(value) for value in one("previous").split(",")[:5] if value}
            return self.roam_overview(seed, previous, one("section") == "older")
        if route == "/api/roam/themes":
            tag_ids = dict.fromkeys(int(value) for value in one("tags").split(",")[:12] if value)
            collection_ids = {int(value) for value in one("collections").split(",")[:12] if value}
            return self.roam_theme_covers(tag_ids, collection_ids, one("format") == "summary",
                                          one("rules").split(",")[:3])
        if route == "/api/detail":
            row = self.detail(int(one("id")))
            if one("roam") == "1" and row["media_type"] == "group":
                row["cover"] = self.db.roam_group_covers([row["id"]]).get(row["id"])
            return row
        if route == "/api/members":
            mid = int(one("id"))
            row = self.db.get_media(mid)
            if row is None or row["media_type"] != "group":
                raise FileNotFoundError("组不存在")
            limit = max(1, min(60, int(one("limit", "60"))))
            if one('focus'):
                ordinal = self.db.group_member_index(mid, int(one('focus')))
                if ordinal is None:
                    raise ValueError('该媒体已不在此组中，请重新打开编辑页')
                offset = ordinal // limit * limit
            members = self.db.group_page(mid, offset, limit)
            return dict(items=([self.detail(r['id']) for r in members] if one('details') == '1' else self.rows(members)),
                        total=self.db.count_group_items(mid), offset=offset)
        if route == "/api/groups":
            spec = SearchSpec(media_type="group", keyword=one("keyword"))
            return dict(items=self.rows(self.db.web_media(spec, offset, 60)), total=count(self.db, spec))
        if route == "/api/authors":
            keyword = one("keyword")
            authors = self.db.list_authors_with_cover(keyword, offset, 60)
            return dict(items=[{**r, "platforms": [dict(p) for p in self.db.get_author_platforms(r["id"])]}
                               for r in authors], total=self.db.count_authors(keyword))
        if route == "/api/author-profile":
            aid = int(one("id"))
            row = self.db.get_author(aid)
            if row is None:
                raise FileNotFoundError("发布者不存在")
            return {**dict(row), "aliases":self.db.author_aliases(aid), "links":self.db.get_links("author",aid), "has_avatar":bool(self.db.avatar_data(aid)), "platforms": [dict(r) for r in self.db.get_author_platforms(aid)]}
        if route == "/api/author-feed":
            aid = int(one("author_id")) if one("author_id") else None
            empty_only = aid is None and one("empty_only") == "1"
            if aid is not None:
                authors = self.db.list_authors_with_cover(author_id=aid, limit=1)
                if not authors:
                    raise FileNotFoundError("发布者不存在")
            else:
                authors = self.db.list_authors_with_cover(one("keyword"), offset, 6, empty_only=empty_only)
            result = []
            for author in authors:
                spec = SearchSpec(author_id=author["id"], keyword=one("keyword") if aid else "")
                works = [] if empty_only else self.db.web_media(spec, max(0, int(one("work_offset", "0"))) if aid else 0, 12 if aid else 4, sort="published")
                result.append({**author, "links":self.db.get_links("author",author["id"]), "has_avatar":bool(not author["cover_media_id"] and self.db.avatar_data(author["id"])), "platforms": [dict(r) for r in self.db.get_author_platforms(author["id"])],
                               "works": self.rows(works), "work_total": 0 if empty_only else count(self.db, spec)})
            return dict(items=result, total=1 if aid else self.db.count_authors(one("keyword"), empty_only=empty_only))
        if route == "/api/cover-candidates":
            rows, total = self.db.web_cover_candidates(one("keyword"), offset, one("images_only") == "1")
            return dict(items=[dict(r) for r in rows], total=total)
        if route == "/api/archives":
            rows, total = self.db.web_archives(offset)
            return dict(items=rows, total=total)
        if route == "/api/tasks":
            with self.lock:
                now = time.monotonic()
                review = self.current_tag_review()
                if review and review["owner"] == page_id.get() and one("review") == review["id"]:
                    review["seen"] = now
                if (not self.closed and now >= self.next_trash_check
                        and (self.trash_future is None or self.trash_future.done())):
                    self.next_trash_check = now + 3
                    self.trash_future = self.pool.submit(self.check_returned_trash)
                return {"items": [{k: v for k, v in t.items() if k not in ("cancel", "work", "source_dir", "run_cancelled", "on_cancel")}
                                  for t in reversed(list(self.tasks.values()))],
                        "tag_review_busy": bool(review),
                        "tag_review_owned": bool(self.owns_review(review,one("review"))),
                        "external_revision": self.previous_writer_revision if self.last_writer == page_id.get() else self.revision,
                        "undo": any(e[3] == page_id.get() for e in self.undo),
                        "redo": any(e[3] == page_id.get() for e in self.redo), "disk_usage": self.storage.usage()}
        raise FileNotFoundError("接口不存在")

    def check_returned_trash(self):
        def restored():
            with self.lock:
                self.revision += 1
                self.previous_writer_revision = self.revision
                self.last_writer = ""
            self.storage.request()

        try:
            self.returned_trash.reconcile(self.db, self.mutations, self.stop_trash_checks, restored)
        except Exception as error:
            self.diagnostics.event("recovery.check_failed", "WARNING", error_type=type(error).__name__)

    def submit(self, title, work, *, retain_task=None, writes_tags=False):
        with self.lock:
            if self.closed or sum(t["status"] in ("queued", "running") for t in self.tasks.values()) >= 16:
                raise ValueError("后台队列已满，请等待任务结束")
            while len(self.tasks) >= 100:
                old = next((key for key, t in self.tasks.items() if key != retain_task and t["status"] not in ("queued", "running")), None)
                if old is None:
                    break
                shutil.rmtree(self.root / old, ignore_errors=True)
                if self.tasks[old].get("source_dir"):
                    shutil.rmtree(self.tasks[old]["source_dir"], ignore_errors=True)
                del self.tasks[old]
            tid = uuid.uuid4().hex
            self.tasks[tid] = dict(id=tid, title=title, status="queued", progress=0, writes_tags=writes_tags,
                                   message="等待执行", cancel=threading.Event(), work=work)
        self.pool.submit(copy_context().run, self.run_task, tid)
        return {"task_id": tid}

    def run_task(self, tid):
        task = self.tasks[tid]
        def progress(done, total=100, label=""):
            with self.lock:
                task.update(progress=min(100, int(done * 100 / total)) if total else 0, message=str(label))
        try:
            with self.mutations:
                if task["cancel"].is_set() and not task.get("run_cancelled"):
                    if task.get("on_cancel"):
                        task["on_cancel"]()
                    with self.lock:
                        task.update(status="cancelled", message="已取消")
                    return
                with self.lock:
                    task.update(status="running", message="正在处理")
                self.diagnostics.event("task.started",task_id=tid,kind=task['title'])
                result = task["work"](task["cancel"], progress, tid) or {}
                with self.lock:
                    # A committed non-cancellable operation must be reported as completed.
                    cancelled = result.get("cancelled", False)
                    task.update(status="cancelled" if cancelled else "completed", progress=100,
                                message="已取消" if cancelled else result.get("group_message", "已完成"), result=result)
                self.diagnostics.event("task.finished",task_id=tid,status="cancelled" if cancelled else "completed")
        except Exception as exc:
            import traceback
            self.diagnostics.event("task.failed", "ERROR", task_id=tid, error_type=type(exc).__name__, error=str(exc), trace=traceback.format_exc())
            with self.lock:
                task.update(status="cancelled" if task["cancel"].is_set() else "failed", message=self.error_message(exc))
        finally:
            # Includes partial imports and files rediscovered by the path scan.
            self.storage.request()

    def report_capture_error(self, message):
        with self.lock:
            self.bridge_error = self.diagnostics.safe_text(message)
            self.capture_error_revision += 1
            self.capture_errors.append((self.capture_error_revision, self.bridge_error))

    @property
    def capture_pending(self):
        """First unclaimed capture, for legacy status consumers."""
        return next((uid for uid, u in self.uploads.items() if u.get("pending_capture")), None)

    @staticmethod
    def available_draft(upload, owner, now):
        if upload["state"] != "uploading":
            return False
        holder = upload.get("editor_page")
        if holder:
            return holder == owner or now - upload["last_seen"] > 120
        return bool(upload.get("pending_capture"))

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
            if "unfinished_import" in upload:
                self.finish_interrupted_import(upload, discard=True)
            self.uploads.pop(uid, None)
            # A discarded batch must never expose a half-deleted file list.
            self.retired_upload_dirs.add(upload["root"])
            self._clean_retired_uploads()

    def _clean_retired_uploads(self, attempt=0):
        # Call with self.lock held. Readers may own a preview on Windows.
        for folder in tuple(self.retired_upload_dirs):
            try:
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
            folder = self.root / ("upload_" + uid)
            folder.mkdir()
            self.uploads[uid] = {"root": folder, "files": [], "digests": {}, "state": "uploading"}
        return {"upload_id": uid}

    def upload_file(self, uid, filename, stream, length):
        parts = filename.replace("\\", "/").split("/")
        if len(parts) > 64 or any(not p or p in (".", "..") or paths.sanitize_filename(p) != p
                                 or ":" in p or re.match(r"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)", p, re.I) for p in parts):
            raise ValueError("上传文件名或目录无效")
        if not 0 <= length <= MAX_UPLOAD:
            raise ValueError("单个上传文件不能超过 8 GiB")
        with self.lock:
            upload = self.uploads.get(uid)
            if not upload or upload["state"] not in ("uploading", "capturing") or "unfinished_import" in upload:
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
            upload["files"].append(target)
            upload["digests"][target] = digest.hexdigest()
        return {"received": length}

    def ai_fallback(self, status):
        self.diagnostics.event("ai.protocol_fallback", kind="responses", phase="chat", status=status)

    def ai_request(self, route, body, activity=None):
        if route == "/api/ai/profiles":
            return {"profiles": self.ai_connections.public(), "providers": ai_api.PROVIDER_NAMES,
                    "formats": ai_api.FORMAT_PRESETS}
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
            if route in ("/api/ai/tag","/api/ai/organize-tags"):
                if not body.get("profile_id"):
                    raise ValueError("请先选择 AI 连接")
                profile = self.ai_connections.resolve({"id": body["profile_id"]})
                profile["protocol_hints"] = self.ai_protocols
                if any(body.get("expected_" + key, profile[key]) != profile[key] for key in ("base", "format")):
                    raise ValueError("连接地址或格式已变化，请核对要使用的 AI 连接")
                if body.get("model"):
                    profile["model"] = ai_api.short(body["model"], 300)
                if body.get("effort"):
                    effort = ai_api.short(body["effort"], 32)
                    catalog = self.ai_catalogs.read(profile)
                    mode, levels = self.ai_catalogs.thinking(profile, catalog, profile["model"])
                    if effort not in levels:
                        raise ai_api.AIConnectionError("当前模型不支持所选思考强度，请刷新模型或选择「服务默认」")
                    profile.update(effort=effort, effort_mode=mode)
                if route == "/api/ai/organize-tags":
                    if activity:
                        activity("status", "正在读取标签和分类")
                        profile = dict(profile, activity=activity)
                    if body.get("scope") == "all":
                        source_ids = None
                        tags, versions = self.db.tag_review_snapshot()
                    else:
                        source_ids = body.get("ids")
                        if not isinstance(source_ids,list) or not source_ids or any(type(t) is not int or t<=0 for t in source_ids):
                            raise ValueError("请选择要整理的标签")
                        reference_ids = ids(body.get("reference_ids", []))
                        tags, versions = self.db.tag_review_snapshot(set(source_ids).union(reference_ids))
                    categories = [r["name"] for r in self.db.list_categories()]
                    if activity:
                        activity("status", f"已准备 {len(tags)} 个标签、{len(categories)} 个分类，正在等待模型回复")
                    suggestions = ai_api.organize_tags(profile,tags,categories,self.ai_fallback, source_ids=source_ids)
                    affected = {s["id"] for s in suggestions} | {s["target_id"] for s in suggestions if s["action"]=="merge"}
                    labels = {tid: tags[tid] for tid in affected}
                    return dict(suggestions=suggestions,tags=labels,expected={str(t):versions[str(t)] for t in affected})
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
                return {"suggestions": [], "skipped": True, "usage": {}}
        else:
            membership = body.get("tag_categories", {})
            if not isinstance(membership, dict) or not membership.keys() <= set(metadata["vocabulary"]):
                raise ValueError("标签分类与候选列表不一致")
            metadata["tag_categories"] = {name: ai_api.short(category, 300) for name, category in membership.items()}
            common = body.get("common", [])
            if not isinstance(common, list) or len(common) > 128 or any(not isinstance(n, str) or n not in membership for n in common):
                raise ValueError("公共词表与候选列表不一致")
            metadata["common"] = sorted(set(common))
            if kind in ("image", "animation", "video"):
                with self.decode_slots:
                    jpeg = self.preview_jpeg(source, kind, 896, representative=True)
        usage = {}
        def predict():
            return ai_api.suggest(dict(profile, token_counts=usage), metadata, jpeg, on_fallback=self.ai_fallback)

        reuse = body.get("reuse")
        if reuse not in ("auto", "refresh"):
            return {"suggestions": predict(), "usage": usage}
        key = ai_cache.digest(["tag-result-v1", ai_api.Connections.test_key(profile).hex(), profile.get("effort"),
                               profile.get("effort_mode"), ai_api.CLASSIFY_RULES if tags_only else ai_api.RULES,
                               metadata, hashlib.sha256(jpeg or b"").hexdigest()])
        receipt = ai_cache.digest([self.token, key])
        if reuse == "auto" and body.get("completed") == receipt:
            return {"unchanged": True, "receipt": receipt}
        rows, reused = self.ai_results.resolve(key, reuse == "refresh", predict)
        return {"suggestions": rows, "receipt": receipt, "reused": reused, "usage": usage}

    def current_tag_review(self):
        # Caller holds self.lock. A closed browser cannot strand the catalog.
        if self.tag_review and time.monotonic() - self.tag_review["seen"] > 180 and not self.tag_writers:
            self.tag_review = None
        return self.tag_review

    def begin_tag_review(self, review_id):
        if not isinstance(review_id,str) or not re.fullmatch(r"[a-zA-Z0-9-]{1,64}",review_id):
            raise ValueError("整理任务标识无效")
        with self.lock:
            if self.current_tag_review():
                raise ValueError(REVIEW_BUSY)
            if self.tag_writers or any(t.get("writes_tags") and t["status"] in ("queued","running") for t in self.tasks.values()):
                raise ValueError("正在导入或保存标签，请等写入结束后再整理。")
            self.tag_review = dict(id=review_id,owner=page_id.get(),seen=time.monotonic())

    def owns_review(self, review, review_id):
        return review and review["id"] == review_id and review["owner"] == page_id.get()

    def end_tag_review(self, review_id):
        with self.lock:
            if self.owns_review(self.tag_review,review_id):
                self.tag_review = None

    def post(self, route, body):
        review_id = body.get("review_id")
        if route == "/api/ai/review-release":
            self.end_tag_review(review_id)
            return {}
        if route == "/api/ai/organize-tags":
            temporary = uuid.uuid4().hex
            self.begin_tag_review(temporary)
            try:
                return self.ai_request(route,body)
            finally:
                self.end_tag_review(temporary)
        related = route in ("/api/upload/start","/api/import","/api/config/import","/api/editor/save","/api/ai/tag",
                            "/api/tags/apply-review","/api/tags/move","/api/undo","/api/redo") or (
            route == "/api/manage" and body.get("kind") in ("tag","category")) or (
            route == "/api/annotations" and (body.get("add_tags") or body.get("remove_tags")))
        if not related and route != "/api/task/retry":
            return self._post(route,body)
        with self.lock:
            review = self.current_tag_review()
            if route == "/api/task/retry":
                related = self.tasks.get(body.get("id"),{}).get("writes_tags",False)
            own_save = route == "/api/tags/apply-review" and self.owns_review(review,review_id)
            if route == "/api/tags/apply-review" and review_id and not own_save:
                raise ValueError("本次整理已结束，请重新生成建议。")
            # History is resolved under the mutation lock. Only a replay that
            # changes tags needs the review guard (see replay_edit).
            if review and related and not own_save and route not in ("/api/undo","/api/redo"):
                raise ValueError(REVIEW_BUSY)
            if related:
                self.tag_writers += 1
        try:
            result = self._post(route,body)
            if own_save and body.get("continue_review") is not True:
                self.end_tag_review(review_id)
            return result
        finally:
            with self.lock:
                if related:
                    self.tag_writers -= 1

    def _post(self, route, body):
        if route.startswith("/api/ai/"):
            return self.ai_request(route, body)
        if route == "/api/storage/retry":
            self.storage.request(retry=True)
            return self.storage.snapshot()
        if route == "/api/logs/event":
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
                    usage = {k:v for k,v in body["usage"].items() if k in (*fields,"requests","reused")
                             and type(v) is int and 0 <= v < 2**53}
                    coverage = {k:v for k,v in body["reports"].items() if k in fields
                                and type(v) is int and 0 < v <= usage.get("requests", 0)}
                    self.diagnostics.event("ai.usage", status=outcome, metrics={**usage,"reports":coverage})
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
        if route == "/api/logs/clear":
            self.diagnostics.clear()
            return {}
        if route == "/api/bridge/report":
            if self.bridge_queue is None:
                phase=body.get("phase")
                if phase not in ("waiting","connecting","error"):raise ValueError("连接状态无效")
                self.bridge_diagnostic=dict(phase=phase,message=str(body.get("message",""))[:500],extension_version=str(body.get("version",""))[:40])
            return {}
        if route == "/api/bridge/pair":
            if not self.bridge_key:
                self.bridge_key=secrets.token_urlsafe(32)
                settings.set("bridge_key",self.bridge_key)
            return dict(key=self.bridge_key)
        if route == "/api/capture/ack":
            with self.lock:
                uid = body.get("upload_id")
                upload = self.uploads.get(uid)
                claimed = bool(upload and self.available_draft(upload, page_id.get(), time.monotonic()))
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
        if route == "/api/editor/upload":
            with self.lock:
                uid = body["upload_id"]
                self.check_draft_page(uid, claim=True)
                data = self.editor_upload(uid)
                self.uploads[uid].pop("pending_capture", None)
                return data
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
            return self.upload_start()
        if route == "/api/upload/discard":
            with self.lock:
                self.check_draft_page(body["upload_id"])
                upload = self.uploads.get(body["upload_id"])
                if upload and upload["state"] == "processing":
                    raise ValueError("作品正在处理，请先在任务页取消或等待处理完成")
                if upload and upload["state"] == "importing":
                    raise ValueError("正在导入，请先在任务页取消或等待处理完成")
                self.release_upload(body["upload_id"])
            return {}
        if route == "/api/upload/preview":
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
                    self.check_draft_page(body["upload_id"], claim=True)
                return {"folders": list(folders.values()), "total": sum(r["count"] for r in folders.values())}
        if route == "/api/import":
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
                                self.tasks[tid]["source_dir"] = upload["root"]
                                self.uploads.pop(uid, None)
                            else:
                                self.release_upload(uid, retry_upload=upload)
                result = self.submit("导入媒体", work, writes_tags=True)
                self.tasks[result["task_id"]]["run_cancelled"] = True
                upload["state"] = "importing"
                return result
        if route == "/api/task/cancel":
            with self.lock:
                self.tasks[body["id"]]["cancel"].set()
            return {}
        if route == "/api/task/retry":
            with self.lock:
                task = self.tasks[body["id"]]
                if not task.get("retryable") or task["status"] in ("queued", "running"):
                    raise ValueError("此任务没有可重试的输入")
                result = self.submit(task["title"] + "（重试）", task["work"], retain_task=body["id"], writes_tags=task.get("writes_tags",False))
                self.tasks[result["task_id"]]["run_cancelled"] = task.get("run_cancelled", False)
                task["retryable"] = False
                if task.get("source_dir"):
                    self.tasks[result["task_id"]]["source_dir"] = task.pop("source_dir")
                return result
        if route == "/api/scan":
            return self.submit("检索媒体路径", lambda c, p, t: self.db.scan_media_files(cancel_event=c, progress_cb=p))
        if route == "/api/rebuild-thumbs":
            return self.submit("重建缺失缩略图", lambda c, p, t: {
                **config_io.rebuild_missing_thumbs(self.db, progress_cb=p, cancel_event=c), "cancelled": c.is_set()})
        if route == "/api/similar":
            threshold = max(0, min(16, int(body.get("threshold", 8))))
            def compare(cancel, progress, tid):
                groups = similar.find_groups(self.db.list_images_with_phash(), threshold, progress, cancel)
                return {"groups": [[dict(r) for r in group] for group in groups], "cancelled": cancel.is_set()}
            return self.submit("检查相似图片", compare)
        if route == "/api/export":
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
            return self.submit("导出与备份", export)
        if route == "/api/convert":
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
            return self.submit("转换媒体", convert)
        if route == "/api/config/inspect":
            upload = self.uploads[body["upload_id"]]
            if len(upload["files"]) != 1:
                raise ValueError("请选择单个配置 ZIP")
            return config_io.inspect_config(upload["files"][0])
        if route == "/api/config/import":
            uid = body["upload_id"]
            upload = self.uploads[uid]
            if upload["state"] != "uploading" or len(upload["files"]) != 1:
                raise ValueError("配置包不可用")
            mode = body.get("mode", "merge")
            if mode not in ("merge", "replace"):
                raise ValueError("配置导入方式无效")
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
                    self.release_upload(uid)
            with self.lock:
                self.check_draft_page(uid)
                if self.uploads.get(uid) is not upload or upload["state"] != "uploading":
                    raise ValueError("配置包不可用")
                result = self.submit("恢复配置", restore, writes_tags=True)
                self.tasks[result["task_id"]]["on_cancel"] = lambda: self.release_upload(uid)
                upload["state"] = "importing"
            return result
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
            if any(expected[mid].get("tags") != values.get("tags") for mid,values in target.items()):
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
        db = self.db
        if route == "/api/tags/apply-review":
            proposals = body.get("suggestions")
            if isinstance(proposals,list):
                for p in proposals:
                    if isinstance(p,dict) and p.get("action")=="rename" and not (
                            p.get("name") and ai_api.canonical_name(p["name"])==p["name"]):
                        raise ValueError("新名称须符合 AI 标签命名规范")
                    if isinstance(p,dict) and p.get("action")=="split" and isinstance(p.get("parts"),list):
                        for part in p["parts"]:
                            if not isinstance(part,dict) or not part.get("name") or ai_api.canonical_name(part["name"])!=part["name"]:
                                raise ValueError("拆出标签的名称须符合 AI 标签命名规范")
            try:
                mapping = db.apply_tag_review(proposals,body.get("expected"))
            except sqlite3.IntegrityError as exc:
                raise ValueError("目标分类中已有同名标签，本批修改已取消") from exc
            self.undo.clear()
            self.redo.clear()
            return {"tag_map":mapping}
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
        if route in ("/api/undo", "/api/redo"):
            return {"applied": self.replay_edit(route.endswith("undo"))}
        if route == "/api/alias":
            db.set_alias(int(body["id"]), str(body.get("alias", ""))[:300])
            return {}
        if route == "/api/reveal-file":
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
        if route == "/api/rename":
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
        if route == "/api/cover":
            mid, cover = int(body["id"]), body.get("cover_id")
            if db.get_media(mid) is None or (cover is not None and (not db.get_media(cover) or db.get_media(cover)["media_type"] not in ("image", "animation"))):
                raise ValueError("请选择有效的图片或动图封面")
            self.check_expected(dict(db.get_media(mid)), body.get("expected", {}))
            db.set_media_cover(mid, cover, bool(body.get("hidden")))
            return {}
        if route == "/api/group":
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
        if route == "/api/group/rename":
            self.check_expected(dict(db.get_media(int(body["id"])) or {}), body.get("expected", {}))
            before = db.group_snapshot()
            db.rename_group(int(body["id"]), name(body["name"]))
            self.record_edit("group", before, db.group_snapshot())
            return {}
        if route == "/api/group/member":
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
        if route == "/api/remove":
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
            return {}
        if route == "/api/restore":
            mid = db.restore_archive(int(body["id"]))
            self.storage.request()
            return {"id": mid}
        if route == "/api/collection":
            if body.get("delete"):
                db.delete_collection(int(body["id"]))
            else:
                from dataclasses import asdict
                db.save_collection(name(body["name"]), asdict(SearchSpec.from_dict(body["spec"])))
            return {}
        if route == "/api/settings":
            if "expected" in body:
                body = dict(body)
                self.check_expected(settings.load(), body.pop("expected"))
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
            if "capture_shortcut" in body:
                body["capture_shortcut"] = settings.normalize_capture_shortcut(body["capture_shortcut"])
            prefs = settings.update(body)
            if mode is not None or "media_lossy_enabled" in body:
                self.storage.request()
            return prefs
        if route == "/api/settings/delete-absent-records":
            archives, missing = ids(body.get("archive_ids")), ids(body.get("missing_ids"))
            if not 1 <= len(archives) + len(missing) <= 60:
                raise ValueError("请选择当前页的记录（最多 60 项）")
            db.delete_absent_records(archives, missing)
            if missing:
                self.undo.clear()
                self.redo.clear()
                self.storage.request()
            return {"deleted": len(archives) + len(missing)}
        if route == "/api/manage":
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
            if kind=="author" and ("links" in body or "aliases" in body):
                if mid and 'links' not in body:
                    old=db.get_author(mid)
                    if old is None: raise ValueError('发布者不存在')
                    body={**dict(old),'links':db.get_links('author',mid),'platforms':[r['name'] for r in db.get_author_platforms(mid)],**body}
                aid,mapping=db.save_author_editor(body,return_mapping=True)
                if mapping: self.undo.clear();self.redo.clear()
                self.refresh_icons()
                return {"id":aid,"author_map":mapping}
            label = name(body["name"])
            if kind == "category":
                return {"id": db.save_web_category(label, mid, **({"color": body["color"]} if "color" in body else {}))}
            if kind == "tag" and ("category_name" in body or "aliases" in body):
                old=db.get_tag(mid) if mid else None
                old_category=db.get_category(old['category_id']) if old and old['category_id'] else None
                category_name=body.get('category_name',old_category['name'] if old_category else '')
                tid,mapping=db.save_web_tag(label,mid,category_name,return_mapping=True,
                                          **({'aliases':body['aliases']} if 'aliases' in body else {}))
                if 'aliases' in body:self.undo.clear();self.redo.clear()
                return {"id":tid,"tag_map":mapping}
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
                    db.put_links("author",mid,body["links"])
                    self.refresh_icons()
                db.set_author_profile(mid, str(body.get("introduction", "")), body.get("platforms", []))
                if "cover_media_id" in body:
                    cover = body["cover_media_id"]
                    if cover is not None and not db.get_media(cover):
                        raise ValueError("封面媒体不存在")
                    db.set_author_cover(mid, cover)
            return {"id": mid}
        raise FileNotFoundError("接口不存在")


class LocalServer(ThreadingHTTPServer):
    daemon_threads = False
    block_on_close = True

    def __init__(self, address, service):
        if address[0] != "127.0.0.1":
            raise ValueError("网页版仅允许绑定本机 127.0.0.1")
        self.service = service
        self.slots = threading.BoundedSemaphore(24)
        self.bridge_slots = threading.BoundedSemaphore(2)
        super().__init__(address, Handler)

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
        if self.path.startswith("/bridge/"): self.bridge_headers()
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
            self.send_header("Content-Length","0")
            self.end_headers()
        except PermissionError as exc:
            self.log_http_problem(403, exc)
            self.json({"error":str(exc)},403)

    def check_bridge(self):
        expected=f"127.0.0.1:{self.server.server_port}"
        origin=self.headers.get("Origin", "")
        if self.headers.get("Host")!=expected or not re.fullmatch(r"chrome-extension://[a-p]{32}",origin):
            raise PermissionError("仅允许已配对的Chrome扩展")
        if self.command!="OPTIONS":
            value=self.headers.get("X-Bridge-Key", "") or parse_qs(urlsplit(self.path).query).get("key",[""])[0]
            if not self.server.service.bridge_key or not secrets.compare_digest(value,self.server.service.bridge_key):
                raise PermissionError("连接凭据已失效，请刷新工具网页以自动重连")

    def bridge_headers(self):
        self.send_header("Access-Control-Allow-Origin",self.headers.get("Origin",""))
        self.send_header("Vary","Origin")
        self.send_header("Access-Control-Allow-Headers","Content-Type,X-Bridge-Key")
        self.send_header("Access-Control-Allow-Methods","GET,POST,OPTIONS")
        self.send_header("Access-Control-Allow-Private-Network","true")

    def do_POST(self):
        self.dispatch(True)

    def stream_tag_review(self, body):
        self.send_response(200)
        self.headers_common()
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

        def emit(kind, value):
            packet = json.dumps({"kind":kind, "value":value}, ensure_ascii=False, separators=(",", ":"))
            self.wfile.write((packet + "\n").encode())
            self.wfile.flush()

        service = self.server.service
        review_id = body.get("review_id") or uuid.uuid4().hex
        started = keep_review = False
        try:
            try:
                service.begin_tag_review(review_id)
                started = True
                review = service.ai_request("/api/ai/organize-tags", body, activity=emit)
                with service.lock:
                    if not service.owns_review(service.current_tag_review(),review_id):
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

    def dispatch(self, write):
        page_id.set(self.headers.get("X-Library-Page", "")[:64])
        try:
            is_bridge=self.path.startswith("/bridge/")
            if is_bridge: self.check_bridge()
            else: self.check_request(write)
            url = urlsplit(self.path)
            route, query = unquote(url.path), parse_qs(url.query)
            service = self.server.service
            if is_bridge and not write:
                if route=="/bridge/socket":
                    if not self.server.bridge_slots.acquire(blocking=False):raise ValueError("扩展连接过多")
                    try:return websocket(self,service)
                    finally:self.server.bridge_slots.release()
                if route=="/bridge/status": return self.json(dict(connected=True,protocol=2,instance=self.server.service.instance_id))
                raise FileNotFoundError("桥接地址不存在")
            if write:
                length = int(self.headers.get("Content-Length", "-1"))
                if route == "/bridge/image":
                    return self.json(service.capture_upload(query['id'][0],int(query.get('index',['0'])[0]),self.rfile,length))
                if route == "/bridge/avatar":
                    if not 0 < length <= 1024*1024: raise ValueError("头像过大")
                    service.uploads[query["id"][0]]["avatar"]=png_image(self.rfile.read(length),256)
                    return self.json({})
                if route == "/api/upload/file":
                    stream=self.rfile
                    if 0<=length<=65536:
                        import io
                        stream=io.BytesIO(self.rfile.read(length))
                    return self.json(service.upload_file(query["id"][0], query["name"][0], stream, length))
                if not 0 <= length <= 8 * 1024 * 1024:
                    raise ValueError("请求大小无效")
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("请求必须是对象")
                if is_bridge:
                    if route == "/bridge/show-desktop":
                        from ..runtime import activate_desktop
                        return self.json({"shown": activate_desktop(service.library_id, self.server.server_port)})
                    if route=="/bridge/options": return self.json({})
                    if route=="/bridge/diagnostics":
                        service.record_capture_diagnostic(body)
                        return self.json({})
                    if route=="/bridge/work-status": return self.json(service.work_status(body))
                    if route=="/bridge/prepare": return self.json(service.capture_prepare(body))
                    if route=="/bridge/finish": return self.json(service.capture_finish(body["upload_id"]))
                    if route=="/bridge/capture-result": return self.json(service.capture_result(body["task_id"],body["upload_id"]))
                    if route=="/bridge/error":
                        service.report_capture_error(body.get("error","获取失败"))
                        uid=body.get("upload_id")
                        with service.lock:
                            if uid and uid in service.uploads and service.uploads[uid]["state"] not in ("importing", "processing"):
                                service.release_upload(uid)
                        return self.json({})
                    raise FileNotFoundError("桥接地址不存在")
                if route == "/api/shutdown":
                    self.json({"closed": True})
                    threading.Thread(target=self.server.shutdown, daemon=True).start()
                    return
                if route == "/api/ai/organize-tags/stream":
                    return self.stream_tag_review(body)
                return self.json(service.post(route, body))
            if route == "/shortcut-keys.js":
                return self.file(_APP / "extension" / "shortcut-keys.js")
            if route == "/extension.zip":
                import zipfile
                extension = _APP / "extension"
                with tempfile.TemporaryDirectory(dir=service.root) as directory:
                    target = Path(directory) / "media-manager-chrome.zip"
                    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
                        for pattern in ("manifest.json", "*.js", "*.html", "*.css", "icons/*.png", "README.md", "LICENSE"):
                            for source in sorted(extension.glob(pattern)):
                                archive.write(source, source.relative_to(extension))
                    return self.file(target, target.name)
            if route.startswith("/api/"):
                return self.json(service.get(route, query))
            if route.startswith("/staged-avatar/"):
                upload=service.uploads[route.rsplit("/",1)[1]]
                if not upload.get("avatar"):raise FileNotFoundError("无采集头像")
                content,mime=upload["avatar"]
                self.send_response(200);self.headers_common();self.send_header("Content-Type",mime)
                self.send_header("Content-Length",str(len(content)));self.end_headers()
                if self.command!="HEAD":self.wfile.write(content)
                return
            if route.startswith("/staged/"):
                parts=route.split("/")
                with service.lock:
                    upload = service.uploads.get(parts[2])
                    if not upload or upload["state"] not in ("uploading", "capturing"):
                        raise FileNotFoundError("草稿已提交或丢弃")
                    folder = upload["root"]
                try:
                    return self.file(safe_path(folder, "/".join(parts[3:])))
                finally:
                    with service.lock:
                        if folder in service.retired_upload_dirs:
                            service._clean_retired_uploads()
            if route.startswith("/site-icon/"):
                row=service.db.icon_data(unquote(route.removeprefix("/site-icon/")))
                data=row["content"] if row and row["content"] else None
                if not data: raise FileNotFoundError("网站图标尚未获取")
                self.send_response(200); self.headers_common(); self.send_header("Content-Type",row["mime"])
                self.send_header("Content-Length",str(len(data))); self.end_headers()
                if self.command!="HEAD": self.wfile.write(data)
                return
            if route.startswith("/author-avatar/"):
                row=service.db.avatar_data(int(route.rsplit("/",1)[1]))
                if not row: raise FileNotFoundError("未设置发布者头像")
                self.send_response(200); self.headers_common(); self.send_header("Content-Type",row["mime"])
                self.send_header("Content-Length",str(len(row["content"]))); self.end_headers()
                if self.command!="HEAD": self.wfile.write(row["content"])
                return
            if route.startswith("/preview/"):
                row = service.db.get_media(int(route.rsplit("/", 1)[1]))
                if row is None or row["media_type"] not in ("image", "animation", "video"):
                    raise FileNotFoundError("没有原文件预览")
                content = service.preview(row, high_density=True) if query.get("size") == ["2560"] else service.preview(row)
                self.send_response(200)
                self.headers_common()
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Cache-Control", "private, no-cache")
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(content)
                return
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
                target = safe_path(paths.DATA_DIR, row["rel_path"])
                if not target.is_relative_to(paths.MEDIA_DIR.resolve()):
                    raise PermissionError("媒体路径无效")
                download = "download" in query or row["media_type"] == "other"
                return self.file(target, (row["original_name"] or target.name) if download else None)
            if route.startswith("/download/"):
                parts = route.split("/")
                if len(parts) != 4 or parts[2] not in service.tasks or service.tasks[parts[2]]["status"] != "completed":
                    raise FileNotFoundError("下载不存在或未完成")
                return self.file(safe_path(service.root / parts[2], parts[3]), parts[3])
            if route in ("/", "/connect-chrome"):
                connection=dict(application="media-files-manager",protocol=2,key=service.bridge_key,instance=service.instance_id)
                marker='<meta name="mfm-connection" content="'+html.escape(json.dumps(connection),quote=True)+'">'
                template = "connect-chrome.html" if route == "/connect-chrome" else "index.html"
                content=(STATIC/template).read_text(encoding="utf-8").replace('</head>',marker+'</head>').encode("utf-8")
                self.send_response(200);self.headers_common();self.send_header("Content-Type","text/html; charset=utf-8")
                self.send_header("Cache-Control","no-store");self.send_header("Content-Length",str(len(content)));self.end_headers()
                if self.command!="HEAD":self.wfile.write(content)
                return
            if re.fullmatch(r"/guide-images/[a-zA-Z0-9-]+-[1-9][0-9]*\.webp", route):
                return self.file(safe_path(STATIC / "guide-images", route.rsplit("/", 1)[1]), cache=True)
            if route == "/connect-chrome.js":
                return self.file(STATIC / "connect-chrome.js")
            assets = {"/": "index.html", "/favicon.ico": "app-icon.ico", "/image-viewer.js": "image-viewer.js", **{f"/{name}": name for name in
                      ("app-icon.svg", "dialog.js", "import-workspace.js", "import-tag-review.js", "app.js", "style.css", "scrollbars.css", "workspace.css", "controls.js", "management.js", "groups.js", "roaming.js", "playback.js", "settings-page.js", "ai-settings.js", "ai-editor.js", "batch-tag-page.js", "ai-review.js", "authors.js", "authors.css", "editor.js", "editor.css", "links.js", "media-meta.js",
                       "button-feedback.js", "tag-review.html", "tag-review.css", "tag-review.js", "guide.html", "guide.css", "guide.js", "guide-content.js", "guide-images.js", "page-keys.js", "roam-home.js", "roam-reader.js", "roam-views.js", "roam-gallery.js", "roam-home.css")}}
            if route not in assets:
                raise FileNotFoundError("页面不存在")
            return self.file(STATIC / assets[route])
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
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)
