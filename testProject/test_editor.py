"""Editor, capture bridge and metadata compatibility; entirely synthetic fixtures."""
import test_support
import base64
import io
import json
import os
import socket
import struct
import unittest
from unittest.mock import patch
from PIL import Image
from test_web import WebTests
from src import paths, settings
from src.db import Database
from src.config_io import export_config, import_config_merge
from src.web.links import normalize_links, fetch_icon

class EditorTests(unittest.TestCase):
    setUp=WebTests.setUp
    tearDown=WebTests.tearDown
    request=WebTests.request
    post=WebTests.post
    media=WebTests.media
    task=WebTests.task

    def restart_service(self):
        self.tearDown()
        self.setUp()

    def test_receipt_time_survives_reverse_confirmation_and_duplicate_import(self):
        from src.searcher import SearchSpec
        stamps = ["2020-04-30T23:59:58.001", "2020-05-01T09:10:11.010", "2020-05-01T09:10:11.090"]
        with patch("src.web.import_drafts.receipt_time", side_effect=stamps):
            local = self.upload_images()
            capture = self.capture()
        draft = self.post("/api/editor/upload", dict(upload_id=local))
        items = draft["items"][::-1]
        items[0].update(imported_at="2099-01-01", published_at="2019-12-01T00:00:00Z")
        body = dict(upload_id=local, items=items, group_mode="group", group_name="分批接收")
        self.post("/api/editor/draft", body)
        self.restart_service()
        self.assertFalse(self.db.list_individual_media())

        def save(params):
            with patch.object(self.service, "refresh_icons"):
                task = self.task(self.post("/api/editor/save", params)["task_id"])
            self.assertEqual(task["status"], "completed", task)
            return task["result"]

        captured = self.post("/api/editor/upload", dict(upload_id=capture))
        newest, = save(dict(upload_id=capture, items=captured["items"]))["imported"]
        group = save(body)
        gid = group["group_id"]
        later, earlier = self.db.get_group_media_ids(gid)
        self.assertEqual([self.db.get_media(mid)["imported_at"] for mid in (earlier, later, newest)], stamps)
        self.assertEqual(self.db.get_media(later)["published_at"], items[0]["published_at"])
        self.assertEqual(self.db.get_media(gid)["imported_at"], stamps[1])
        for sort, expected in (("newest", [newest, gid]), ("oldest", [gid, newest])):
            rows = self.request("/api/media?sort=" + sort)[1]["items"]
            self.assertEqual([row["id"] for row in rows], expected)
        self.assertEqual(self.db.web_library_page(SearchSpec(collection="recent"), 0, 60, "newest")[1], 0)
        self.assertTrue(all(batch["created_at"] > stamps[-1] for batch in self.db.list_import_batches()))
        repeat = self.upload_images(count=1)
        duplicate = save(dict(upload_id=repeat, items=self.service.editor_upload(repeat)["items"]))
        self.assertEqual(duplicate["duplicates"], [earlier])
        self.assertEqual(self.db.get_media(earlier)["imported_at"], stamps[0])

    def test_legacy_receipt_time_from_private_files_and_interrupted_journal(self):
        from datetime import datetime
        old = datetime(2021, 5, 15, 13, 5, 7)
        sealed = self.upload_images(count=1)
        self.service.editor_upload(sealed)
        interrupted = self.upload_images(variant=1, count=1)
        with patch("src.web.import_drafts.receipt_time", return_value="2022-04-05T01:02:03.004"):
            current = self.upload_images(variant=2, count=1)
        for uid in (sealed, interrupted):
            path, = self.service.uploads[uid]["files"]
            os.utime(path, (old.timestamp(), old.timestamp()))
            manifest = path.parent.parent / ("members.json" if uid == sealed else "received.jsonl")
            data = json.loads(manifest.read_text(encoding="utf-8"))
            (data["files"][0] if uid == sealed else data).pop()
            manifest.write_text(json.dumps(data) + "\n", encoding="utf-8")
        self.restart_service()
        for uid in (sealed, interrupted, current):
            items = self.post("/api/editor/upload", dict(upload_id=uid))["items"]
            task = self.task(self.post("/api/editor/save", dict(upload_id=uid, items=items))["task_id"])
            self.assertEqual(task["status"], "completed", task)
            mid, = task["result"]["imported"]
            expected = "2022-04-05T01:02:03.004" if uid == current else old.isoformat(timespec="milliseconds")
            self.assertEqual(self.db.get_media(mid)["imported_at"], expected)

    def test_restart_keeps_local_and_capture_drafts_until_confirmed_or_discarded(self):
        from src.web.server import LibraryService
        local = self.upload_images(count=3)
        capture = self.capture()
        captured = self.post("/api/editor/upload", {"upload_id": capture})
        items = self.post("/api/editor/upload", {"upload_id": local})["items"]
        items[1].update(alias="保留的名称", tags=[{"name": "保留的标签"}])
        body = dict(upload_id=local, items=items, group_mode="group", group_name="草稿组", position=1,
                    reviews={"mode":"media", "media":[], "tags_only":[], "visited":[]})
        self.post("/api/editor/draft", body)
        removed = items.pop(0)
        self.post("/api/editor/remove-item", dict(upload_id=local, file=removed["file"]))
        roots = [u["root"] for u in self.service.uploads.values()]
        self.assertEqual(self.request("/api/capture/status?closing=service")[1]["pending_count"], 2)
        self.restart_service()
        peer = LibraryService(self.db, runtime_mode="desktop")
        try:
            self.assertFalse(peer.uploads)
        finally:
            peer.close()
        status = self.request("/api/capture/status")[1]
        self.assertEqual({d["id"] for d in status["drafts"]}, {local, capture})
        self.assertTrue(all(d["restored"] and not d["auto_open"] for d in status["drafts"]))
        self.assertFalse(self.db.list_individual_media())
        self.assertEqual(self.post("/api/editor/upload", {"upload_id": capture}), captured)
        self.post("/api/upload/discard", {"upload_id": capture})
        draft = self.post("/api/editor/upload", {"upload_id": local})
        self.assertEqual([r["file"] for r in draft["items"]], [r["file"] for r in items])
        self.assertEqual(draft["draft"]["group_name"], "草稿组")
        self.assertEqual(draft["draft"]["items"][-2]["alias"], "保留的名称")
        result = self.task(self.post("/api/editor/save", body)["task_id"])
        self.assertEqual(result["status"], "completed", result)
        self.assertEqual(self.db.get_media(result["result"]["imported"][0])["alias"], "保留的名称")
        self.restart_service()
        self.assertFalse(self.service.uploads)
        self.assertFalse(any(root.exists() for root in roots))

    def test_restart_during_receive_excludes_unfinished_files_and_unsafe_manifests(self):
        uid = self.upload_images(count=1)
        with self.assertRaisesRegex(ValueError, "上传中断"):
            self.service.upload_file(uid, "partial.png", io.BytesIO(b"x"), 3)
        broken = self.upload_images(count=1)
        self.service.editor_upload(broken)
        folder = self.service.uploads[broken]["root"].parent
        (folder / "members.json").write_text(json.dumps(dict(files=[["../staging", "a"*64, True, False]])))
        self.restart_service()
        self.assertEqual(list(self.service.uploads), [uid])
        result = self.post("/api/editor/upload", dict(upload_id=uid))
        self.assertTrue(result["incomplete"])
        self.assertEqual([i["file"] for i in result["items"]], ["local-0.png"])
        self.assertTrue((folder / "staging").exists())
        self.post("/api/upload/discard", dict(upload_id=uid))

    def test_restart_during_import_resumes_only_unfinished_files(self):
        from threading import Event
        from src import importer
        stamps = [f"2021-06-0{day}T12:00:00.000" for day in (1, 2, 3)]
        with patch("src.web.import_drafts.receipt_time", side_effect=stamps):
            uid = self.upload_images(count=3)
        items = self.service.editor_upload(uid)["items"]
        items[0]["alias"] = "第一件的名称"
        body = dict(upload_id=uid, items=items, group_mode="group", group_name="中断后继续")
        inserted = Event()
        original = importer._import_one
        def wait_for_close(*args):
            result = original(*args)
            inserted.set()
            self.service.stop_trash_checks.wait(5)
            return result
        with patch.object(importer, "_import_one", side_effect=wait_for_close):
            self.post("/api/editor/save", body)
            self.assertTrue(inserted.wait(3))
            self.restart_service()
        mid = self.db.list_individual_media()[0]["id"]
        self.assertEqual(len(self.db.list_individual_media()), 1)
        recovered = self.post("/api/editor/upload", dict(upload_id=uid))
        self.assertEqual(recovered["draft"]["items"], items)
        with patch.object(importer, "_import_one", wraps=original) as retry:
            finished = self.task(self.post("/api/editor/save", body)["task_id"])
            self.assertEqual(finished["status"], "completed", finished)
            self.assertEqual(retry.call_count, 2)
        self.assertEqual(finished["result"]["imported"][0], mid)
        self.assertEqual([self.db.get_media(i)["imported_at"] for i in finished["result"]["imported"]], stamps)
        self.assertEqual(len(self.db.list_import_batches()), 1)
        self.assertEqual(self.db.get_media(mid)["alias"], "第一件的名称")
        self.assertEqual(self.db.get_group_media_ids(self.db.get_media(mid)["group_id"]), finished["result"]["imported"])
        self.restart_service()
        self.assertFalse(self.service.uploads)

    def test_restart_recovers_commit_before_progress_and_protects_later_edits(self):
        from src import importer
        for variant in (0, 1):
            uid = self.upload_images(variant, count=1)
            items = self.service.editor_upload(uid)["items"]
            items[0]["alias"] = "草稿名称"
            body = dict(upload_id=uid, items=items)
            original = importer.import_files
            def interrupted(*args, **kwargs):
                result = original(*args, **kwargs)
                self.mid = result["imported"][0]
                raise RuntimeError("simulate process interruption")
            with patch.object(importer, "import_files", side_effect=interrupted):
                failed = self.task(self.post("/api/editor/save", body)["task_id"])
                self.assertEqual(failed["status"], "failed", failed)
            if variant:
                self.db.set_alias(self.mid, "库内新名称")
            self.restart_service()
            result = self.task(self.post("/api/editor/save", body)["task_id"])
            if variant:
                self.assertEqual(result["status"], "failed", result)
                self.assertEqual(self.db.get_media(self.mid)["alias"], "库内新名称")
                self.post("/api/upload/discard", {"upload_id": uid})
            else:
                self.assertEqual(result["status"], "completed", result)
                self.assertEqual(result["result"]["imported"], [self.mid])
                self.assertEqual(self.db.get_media(self.mid)["alias"], "草稿名称")

    def test_restart_after_process_exits_during_second_copy(self):
        import subprocess
        import sys
        from pathlib import Path
        uid = self.upload_images(count=2)
        items = self.service.editor_upload(uid)["items"]
        items[0]["alias"] = "已接收的草稿"
        # Other synthetic databases share this suite's temporary media tree.
        # A unique destination forces a copy even if the image bytes match.
        self.post("/api/editor/draft", dict(upload_id=uid, items=items, subdir=uid))
        database = self.db.path
        # Both the killed worker's own TemporaryDirectory and its library live
        # inside the parent's test_support sandbox, so the parent cleans both.
        worker = """
import test_support
import os, sys, time
from pathlib import Path
from src import paths, importer
from src.db import Database
from src.web.server import LibraryService
paths.DB_PATH = Path(sys.argv[1])
paths.DATA_DIR = paths.DB_PATH.parent
paths.MEDIA_DIR = paths.DATA_DIR / 'media'
paths.THUMBS_DIR = paths.DATA_DIR / 'thumbs'
paths.SETTINGS_PATH = paths.DATA_DIR / 'settings.json'
service = LibraryService(Database(paths.DB_PATH))
uid = sys.argv[2]
copy_file = importer.shutil.copy2
def interrupt_second(source, dest, *args, **kwargs):
    if Path(source).name == 'local-1.png':
        Path(dest).write_bytes(b'incomplete')
        os._exit(39)
    return copy_file(source, dest, *args, **kwargs)
importer.shutil.copy2 = interrupt_second
service.editor_save(dict(upload_id=uid, **service.uploads[uid]['draft']))
time.sleep(8)
os._exit(40)
"""
        self.tearDown()
        try:
            tmp = str(paths.DATA_DIR)
            result = subprocess.run([sys.executable, "-c", worker, str(database), uid],
                                    cwd=Path(__file__).parent, timeout=15,
                                    env=dict(os.environ, TMPDIR=tmp, TEMP=tmp, TMP=tmp))
        finally:
            self.setUp()
        self.assertEqual(result.returncode, 39)
        first, = self.db.list_individual_media()
        stage = self.service.uploads[uid]["root"].parent
        self.assertEqual((stage / "copy.tmp").read_bytes(), b"incomplete")
        saved = self.post("/api/editor/upload", dict(upload_id=uid))["draft"]
        result = self.task(self.post("/api/editor/save", dict(upload_id=uid, **saved))["task_id"])
        self.assertEqual(result["status"], "completed", result)
        self.assertEqual(len(self.db.list_individual_media()), 2)
        self.assertEqual(self.db.get_media(first["id"])["alias"], "已接收的草稿")
        self.assertEqual(len(self.db.list_import_batches()), 1)
        self.assertFalse(stage.exists())

    def test_ai_review_write_exclusion_and_expiry(self):
        from threading import Event
        from src.web.server import page_id
        tid=self.db.get_or_create_tag("已有标签")
        mid=self.media("并行浏览")
        owner=page_id.set("window-a")
        try:
            self.service.begin_tag_review("round-one")
            for path,body in [("/api/manage",dict(kind="category",name="不可写")),
                              ("/api/editor/save",{}),("/api/import",{}),("/api/config/import",{}),
                              ("/api/tags/move",{}),("/api/annotations",dict(ids=[mid],add_tags=[tid]))]:
                with self.assertRaisesRegex(ValueError,"标签整理"):self.service.post(path,body)
            self.service.post("/api/annotations",dict(ids=[mid],favorite=True))
            self.assertTrue(self.db.get_media(mid)["favorite"])
            self.assertTrue(self.service.post("/api/undo",{})["applied"])
            self.assertFalse(self.db.get_media(mid)["favorite"])
            other=page_id.set("window-b")
            try:
                self.service.post("/api/ai/review-release",dict(review_id="round-one"))
                with self.assertRaisesRegex(ValueError,"已结束"):
                    self.service.post("/api/tags/apply-review",dict(review_id="round-one"))
                with self.assertRaisesRegex(ValueError,"标签整理"):self.service.begin_tag_review("round-two")
            finally:
                page_id.reset(other)
            self.service.tag_review["seen"]-=181
            self.assertFalse(self.service.get("/api/tasks",{})["tag_review_busy"])
            self.service.post("/api/manage",dict(kind="tag",id=tid,name="现在可改"))
            self.assertEqual(self.db.get_tag(tid)["name"],"现在可改")
            release=Event()
            def importing(cancel,progress,task_id):
                release.wait(5)
                return {}
            self.service.submit("合成导入",importing,writes_tags=True)
            try:
                with self.assertRaisesRegex(ValueError,"正在导入或保存"):
                    self.service.begin_tag_review("during-import")
            finally:
                release.set()
        finally:
            page_id.reset(owner)

    def test_ai_whole_library_organizes_over_ten_thousand_tags_in_one_request(self):
        count=10021
        with self.db.conn:
            self.db.conn.executemany("INSERT INTO tag(name) VALUES(?)",((f"标签{i}",) for i in range(count)))
            self.db.conn.executemany("INSERT INTO category(name) VALUES(?)",((f"分类{i}",) for i in range(270)))
        tags=self.db.list_tags()
        source,target=tags[0]["id"],tags[-1]["id"]
        variants=[f"别名{i}" for i in range(25)]
        self.db.save_web_tag(tags[-1]["name"],target,aliases=variants)
        pid=self.service.ai_connections.change(dict(base="https://example.test",model="text"))["id"]
        self.addCleanup(self.service.ai_connections.change,dict(id=pid),True)
        moves=[dict(id=t["id"],action="move",category="分类269",reason="按现有分类") for t in tags[1:76]]
        merge=dict(id=source,action="merge",target_id=target,reason="两端标签同义")
        reply=json.dumps(dict(suggestions=[*moves,merge]))
        with patch("src.web.ai_api.generate",return_value=reply) as model:
            result=self.post("/api/ai/organize-tags",dict(profile_id=pid,scope="all"))
        model.assert_called_once()
        self.assertIsNone(model.call_args.args[2])
        data=json.loads(model.call_args.args[1].split("Input data:\n")[1])
        self.assertEqual(len(data["tags"]),count)
        categories=json.loads(model.call_args.kwargs["prefix"].split("库内分类：\n")[1])
        self.assertTrue({f"分类{i}" for i in range(270)}<=set(categories))
        self.assertEqual(set(next(t for t in data["tags"] if t[0]==target)[3]),set(variants))
        self.assertEqual(result["suggestions"],[*moves,merge])
        self.post("/api/tags/apply-review",dict(suggestions=result["suggestions"],expected=result["expected"]))
        self.assertIsNone(self.db.get_tag(source))
        self.assertTrue(all(self.db.tag_editor_state(p["id"])["category_name"]=="分类269" for p in moves))

    def test_ai_organization_reuse_tracks_snapshot_model_and_force(self):
        route="/api/ai/organize-tags"
        tid=self.db.get_or_create_tag("海鸥")
        other=self.db.get_or_create_tag("燕子")
        pid=self.service.ai_connections.change(dict(base="https://example.test/v1",model="text"))["id"]
        self.addCleanup(self.service.ai_connections.change,dict(id=pid),True)
        body=dict(profile_id=pid,ids=[tid,other],reuse="auto",effort="economy")
        reply=json.dumps({"suggestions":[["move",[tid,other],"鸟类","鸟名"]]})
        with patch("src.web.ai_api.generate",return_value=reply) as model:
            initial=self.post(route,body)
            self.assertEqual(len(initial["suggestions"]),2)
            self.assertEqual(self.post(route,dict(body,ids=[other,tid])),initial)
            model.assert_called_once()
            self.post(route,dict(body,reuse="refresh"))
            self.post(route,dict(body,model="other"))
            self.assertEqual(model.call_count,3)
            narrowed=self.post(route,dict(body,ids=[tid],reference_ids=[other]))
            self.assertEqual([s["id"] for s in narrowed["suggestions"]],[tid])
            self.db.save_web_tag("海鸥",tid,aliases=["seagull"])
            changed=self.post(route,body)
            self.assertNotEqual(changed["expected"],initial["expected"])
            self.assertEqual(model.call_count,5)
            self.assertEqual(self.post(route,body),changed)
            self.assertEqual(model.call_count,5)

    def test_ai_rule_modes_persist_reset_and_reject_stale_edits(self):
        from src.web.ai_rules import RuleBook
        api="/api/ai/rules"
        self.addCleanup(self.service.ai_rules.path.unlink,missing_ok=True)
        first=self.post(api,{})["modes"][0]
        saved=self.post(api,dict(action="save",id=first["id"],version=first["version"],
                                rules=dict(first["rules"],common="按鸟类细分")))["modes"][0]
        self.assertEqual(RuleBook().read()[first["id"]]["common"],"按鸟类细分")
        self.assertNotEqual(first["version"],saved["version"])
        self.assertEqual(self.request(api,dict(action="reset",id=first["id"],version=first["version"]))[0],400)
        self.assertEqual(self.request(api,dict(action="delete",id=first["id"],version=saved["version"]))[0],400)
        for override in (dict(name=" "),dict(name="均衡"),dict(strategy="invalid"),dict(common="x"*12001)):
            self.assertEqual(self.request(api,dict(action="create",rules={**first["rules"],"name":"新模式",**override}))[0],400)
        reset=self.post(api,dict(action="reset",id=first["id"],version=saved["version"]))
        self.assertEqual(reset["modes"][0],first)

    def test_ai_rule_formats_are_independent_on_wire_and_in_cache(self):
        api="/api/ai/rules"
        self.addCleanup(self.service.ai_rules.path.unlink,missing_ok=True)
        pid=self.service.ai_connections.change(dict(base="https://example.test/v1",model="text"))["id"]
        self.addCleanup(self.service.ai_connections.change,dict(id=pid),True)
        mode=dict(self.post(api,{})["modes"][0]["rules"],name="鸟类整理",common="COMMON",media="IMAGE",
                  classify="CLASSIFY",organize="LIBRARY",recheck="RECHECK",naming="NAMING")
        created=self.post(api,dict(action="create",rules=mode))
        rule=created["modes"][-1]
        body=dict(profile_id=pid,mode="tags_only",media_id=self.media(),reuse="auto",current=["001","燕子"],
                  categories=["鸟类"],rule_id=rule["id"],rule_version=rule["version"])
        def predict(profile,path,payload=None):
            if path=="models":
                return {"data":[dict(id="text",supported_reasoning_efforts=["low","high"])]}
            messages=payload["input"]
            self.assertEqual(payload["reasoning"]["effort"],effort)
            prompt=messages[0]["content"]
            self.assertTrue(prompt.startswith(preview["classify"]))
            self.assertNotIn("IMAGE",prompt)
            self.assertNotIn("LIBRARY",prompt)
            data=json.loads(messages[1]["content"][0]["text"].split("Input data:\n")[1])
            if compact:
                self.assertEqual(data["current"],[[1,"001"],[2,"燕子"]])
                reply=dict(classifications=[["鸟类",[2],"燕科"]],uncertain=[1])
            else:
                self.assertEqual(data["current"],[dict(name=n,category="") for n in body["current"]])
                reply=dict(suggestions=[dict(action="move",name="燕子",category="鸟类",reason="燕科")],uncertain=["001"])
            return {"output":[{"content":[{"type":"output_text","text":json.dumps(reply)}]}]}
        with patch("src.web.ai_api.request",side_effect=predict) as send:
            for effort in ("high","low"):
                for compact in (True,False):
                    preview=self.post(api,dict(action="preview",rules=mode,compact=compact))["prompts"]
                    args=dict(body,effort=effort,compact=compact)
                    result=self.post("/api/ai/tag",args)
                    self.assertFalse(result["reused"])
                    self.assertEqual([s["name"] for s in result["suggestions"]],["燕子"])
                    self.assertEqual(result["issues"]["uncertain"],["001"])
                    self.assertTrue(self.post("/api/ai/tag",args)["reused"])
            self.assertEqual(send.call_count,5)
            mode["common"]="CHANGED"
            newer=self.post(api,dict(action="save",id=rule["id"],version=rule["version"],rules=mode))["modes"][-1]
            self.assertEqual(self.request("/api/ai/tag",args)[0],400)
            preview=self.post(api,dict(action="preview",rules=mode,compact=compact))["prompts"]
            changed=self.post("/api/ai/tag",dict(args,rule_version=newer["version"],completed=result["receipt"]))
            self.assertFalse(changed["reused"])
            self.assertNotEqual(result["receipt"],changed["receipt"])
            self.assertEqual(send.call_count,6)
        tid=self.db.get_or_create_tag("燕子")
        reply=dict(suggestions=[dict(action="move",id=tid,category="鸟类",reason="鸟名")])
        with patch("src.web.ai_api.generate",return_value=json.dumps(reply)) as send:
            result=self.post("/api/ai/organize-tags",dict(profile_id=pid,ids=[tid],compact=False,rule_id=rule["id"]))
            self.assertEqual(result["suggestions"][0]["id"],tid)
            self.assertTrue(send.call_args.kwargs["prefix"].startswith(preview["organize"]))
            self.assertNotIn("CLASSIFY",send.call_args.kwargs["prefix"])
            self.assertEqual(json.loads(send.call_args.args[1].split("Input data:\n")[1])["tags"][0]["id"],tid)

    def test_ai_rule_full_format_review_and_single_pass_follow_preview(self):
        api="/api/ai/rules"
        self.addCleanup(self.service.ai_rules.path.unlink,missing_ok=True)
        pid=self.service.ai_connections.change(dict(base="https://example.test/v1",model="vision"))["id"]
        self.addCleanup(self.service.ai_connections.change,dict(id=pid),True)
        mode=dict(self.post(api,{})["modes"][0]["rules"],name="按名称归类",strategy="review",
                  classify="只分类已有标签",recheck="请仔细复核",media="逐一找出鸟类",common="不要猜测")
        rule=self.post(api,dict(action="create",rules=mode))["modes"][-1]
        uid=self.upload_images(count=1)
        body=dict(profile_id=pid,upload_id=uid,file=self.service.editor_upload(uid)["items"][0]["file"],
                  effort="auto_low",compact=False,rule_id=rule["id"],rule_version=rule["version"],
                  current=["001"],current_categories={"001":""},categories=["编号","鸟类"],vocabulary=["燕子"])
        move=dict(action="move",name="001",category="编号",reason="编号标签")
        add=dict(action="add",name="燕子",category="鸟类",reason="尾羽分叉")
        replies=[dict(suggestions=[],uncertain=["001"]),dict(suggestions=[add]),dict(suggestions=[move])]
        preview=self.post(api,dict(action="preview",rules=mode,compact=False))["prompts"]
        with patch("src.web.ai_api.generate",side_effect=list(map(json.dumps,replies))) as model:
            result=self.post("/api/ai/tag",body)
            self.assertEqual(result["requests"],3)
            self.assertCountEqual([s["name"] for s in result["suggestions"]],["燕子","001"])
            self.assertEqual(result["issues"]["uncertain"],[])
            for call,stage in zip(model.call_args_list,["classify","media","recheck"]):
                self.assertTrue(call.kwargs["prefix"].startswith(preview[stage]))
                self.assertEqual(bool(call.args[2]),stage=="media")
                data=json.loads(call.args[1].split("Input data:\n")[1])
                self.assertEqual(data["current"],[dict(name="001",category="")])
        mode["strategy"]="once"
        saved=self.post(api,dict(action="save",id=rule["id"],version=rule["version"],rules=mode))["modes"][-1]
        with patch("src.web.ai_api.generate",return_value=json.dumps(dict(suggestions=[move,add]))) as model:
            result=self.post("/api/ai/tag",dict(body,rule_version=saved["version"]))
            self.assertEqual(result["requests"],1)
            self.assertTrue(model.call_args.kwargs["prefix"].startswith(preview["single"]))
            self.assertNotIn("请仔细复核",model.call_args.kwargs["prefix"])

    def test_ai_economy_uses_known_controls_without_extra_lookup(self):
        pid=self.service.ai_connections.change(dict(base="https://example.test/v1",model="text"))["id"]
        self.addCleanup(self.service.ai_connections.change,dict(id=pid),True)
        body=dict(profile_id=pid,mode="tags_only",media_id=self.media(),current=["海鸥"],current_categories={"海鸥":"鸟类"},reuse="auto")
        catalog={"data":[dict(id="text",supported_reasoning_efforts=["none","high","low"])]}
        with patch("src.web.ai_api.request",return_value=catalog) as discover, patch("src.web.ai_api.suggest",return_value=[]) as predict:
            self.post("/api/ai/models",dict(id=pid,usage_model="text"))
            self.post("/api/ai/tag",dict(body,effort="economy"))
            self.assertEqual(predict.call_args.args[0]["effort"],"low")
            self.assertTrue(self.post("/api/ai/tag",dict(body,effort="low"))["reused"])
            self.assertFalse(self.post("/api/ai/tag",body)["reused"])
            self.assertNotIn("effort",predict.call_args.args[0])
            self.assertEqual(predict.call_count,2)
            discover.assert_called_once()

    def test_ai_test_and_save_discover_the_model_without_input(self):
        draft = dict(base="https://example.test/v1",test_id="auto-model-test")
        with patch("src.web.ai_api.models",return_value=["vision","other"]), patch("src.web.ai_api.generate",return_value="blue") as inference:
            response = self.post("/api/ai/test",draft)
            self.assertEqual((response["model"], response["models"]), ("vision",["vision","other"]))
            self.assertEqual(inference.call_args.args[0]["model"],"vision")
            result = self.post("/api/ai/save",draft)
            self.addCleanup(self.service.ai_connections.change,dict(id=result["id"]),True)
            profile = next(p for p in result["profiles"] if p["id"]==result["id"])
            self.assertEqual((profile["model"],profile["test_status"]),("vision","success"))
            self.assertEqual(inference.call_count,1)
        with patch("src.web.ai_api.request",return_value={"data":[]}):
            status, error, _ = self.request("/api/ai/save",dict(draft, id=profile["id"], model=""))
            self.assertEqual(status,400)
            self.assertIn("没有可用模型",error["error"])
        self.assertEqual(self.service.ai_connections.resolve({"id":profile["id"]})["model"],"vision")

    def test_ai_effort_validated_per_selected_model_without_saving(self):
        pid=self.service.ai_connections.change(dict(base="https://demo.example.test",model="plain"))["id"]
        self.addCleanup(self.service.ai_connections.change,dict(id=pid),True)
        catalog={"data":[{"id":"plain"},{"id":"vision","supported_reasoning_efforts":["high"]}]}
        uid=self.upload_images(count=1)
        body=dict(profile_id=pid,model="vision",upload_id=uid,file=self.service.editor_upload(uid)["items"][0]["file"])
        with patch("src.web.ai_api.request",return_value=catalog) as discover, patch("src.web.ai_api.suggest",return_value=[]) as predict:
            info=self.post("/api/ai/models",dict(id=pid,usage_model="vision"))
            self.assertEqual((info["model"], info["efforts"]),("vision",["high"]))
            self.assertEqual(self.request("/api/ai/tag",dict(body,effort="low"))[0],400)
            self.assertEqual(self.request("/api/ai/tag",dict(body,model="plain",effort="high"))[0],400)
            predict.assert_not_called()
            self.post("/api/ai/tag",dict(body,effort="high"))
            self.assertEqual(predict.call_args.args[0]["effort"],"high")
            self.post("/api/ai/tag",body)
            self.assertNotIn("effort",predict.call_args.args[0])
            discover.assert_called_once()
        self.assertEqual(self.service.ai_connections.resolve({"id":pid})["model"],"plain")

    def test_ai_local_reuse_tracks_actual_inputs_and_only_caches_success(self):
        uid=self.upload_images(count=1)
        pid=self.service.ai_connections.change(dict(base="https://example.test/v1",model="vision"))["id"]
        self.addCleanup(self.service.ai_connections.change,dict(id=pid),True)
        body=dict(profile_id=pid,upload_id=uid,file=self.service.editor_upload(uid)["items"][0]["file"],
                  current=[],vocabulary=["blue"],common=["blue"],tag_categories={"blue":"颜色"},reuse="auto")
        route="/api/ai/tag"
        with patch("src.web.ai_api.generate",return_value='{"add":[1]}') as model:
            first=self.post(route,body)
            self.assertFalse(first["reused"])
            second=self.post(route,body)
            self.assertTrue(second["reused"])
            self.assertEqual(second["suggestions"],first["suggestions"])
            self.assertTrue(self.post(route,dict(body,completed=first["receipt"]))["unchanged"])
            self.assertEqual(model.call_count,1)
            for override in (dict(title="different"),dict(current=["blue"]),dict(model="v2"),
                             dict(common=[]),dict(reuse="refresh")):
                result=self.post(route,dict(body,completed=first["receipt"],**override))
                self.assertFalse(result["reused"])
            self.assertEqual(model.call_count,6)
            with patch.object(self.service,"preview_jpeg",return_value=b"changed preview"):
                self.assertFalse(self.post(route,body)["reused"])
            self.assertEqual(model.call_count,7)
        with patch("src.web.ai_api.generate",side_effect=['invalid','{"suggestions":[]}']) as model:
            changed=dict(body,description="失败后重试")
            self.assertEqual(self.request(route,changed)[0],400)
            self.assertFalse(self.post(route,changed)["reused"])
            self.assertTrue(self.post(route,changed)["reused"])
            self.assertEqual(model.call_count,2)

    def test_ai_tags_only_uses_text_and_only_returns_category_changes(self):
        uid = self.upload_images(count=1)
        filename = self.service.editor_upload(uid)["items"][0]["file"]
        mid = self.media("private-fixture")
        self.db.set_missing([mid])
        profile = self.service.ai_connections.change(dict(base="https://example.test/v1",model="text"))["id"]
        self.addCleanup(self.service.ai_connections.change,dict(id=profile),True)
        url = "/api/ai/tag"
        body = dict(profile_id=profile, mode="tags_only", current=["海鸥","燕子","薄荷"], categories=["鸟类","植物"],
                    current_categories={"海鸥":"植物","燕子":"","薄荷":"植物"}, reuse="auto", title="private-title",
                    description="private-description", vocabulary=["private-candidate"])
        answer = dict(classifications=[dict(names=["海鸥","燕子","杜鹃"],category="鸟类",reason="都是鸟名")],
                      suggestions=[dict(action="add",name="海鸥",category="人物"),dict(action="remove",name="薄荷")],
                      public_display=dict(because_dirty="忽略"),new={"植物":["梅花"]})
        response = {"output":[{"content":[{"type":"output_text","text":json.dumps(answer)}]}]}
        with patch("src.web.ai_api.request",return_value=response) as request, patch.object(self.service,"preview_jpeg") as decode:
            first = self.post(url,dict(body,upload_id=uid,file=filename))
            self.assertCountEqual([(r["action"],r["name"],r["category"]) for r in first["suggestions"]],
                                  [("move","海鸥","鸟类"),("move","燕子","鸟类")])
            messages = request.call_args.args[2]["input"]
            self.assertIsInstance(messages[0]["content"],str)
            self.assertEqual([part["type"] for part in messages[-1]["content"]],["input_text"])
            data = json.loads(messages[-1]["content"][0]["text"].split("Input data:\n")[1])
            self.assertEqual(data,{"title":body["title"],"description":body["description"],
                                   "current":[[1,"海鸥","植物"],[2,"燕子"],[3,"薄荷","植物"]]})
            wire = json.dumps(messages,ensure_ascii=False)
            for private in ("private-candidate",filename):
                self.assertNotIn(private,wire)
            self.assertTrue(self.post(url,dict(body,media_id=mid))["reused"])
            self.assertTrue(self.post(url,dict(body,media_id=mid,current=[],current_categories={}))["skipped"])
            self.assertEqual(self.request(url,dict(body,mode="unknown",media_id=mid))[0],400)
            request.assert_called_once()
            for field in ("title","description"):
                self.assertFalse(self.post(url,dict(body,media_id=mid,**{field:"新的上下文"}))["reused"])
            decode.assert_not_called()

    def test_ai_economy_text_and_image_then_one_targeted_retry(self):
        uid=self.upload_images(count=1)
        pid=self.service.ai_connections.change(dict(base="https://example.test/v1",model="vision"))["id"]
        self.addCleanup(self.service.ai_connections.change,dict(id=pid),True)
        route="/api/ai/tag"
        current=["a","b","c","d","e","f"]
        body=dict(profile_id=pid,upload_id=uid,file=self.service.editor_upload(uid)["items"][0]["file"],
                  effort="economy",reuse="auto",current=current,current_categories={**dict.fromkeys(current,""),"f":"鸟类"},
                  categories=["鸟类","颜色"],vocabulary=["g"],tag_categories={"g":""})
        responses=[
            dict(classifications=[["鸟类",["1",2],"鸟名"],["颜色",[2],"颜色"]],uncertain=["3"]),
            dict(add=[1],suggestions=[dict(action="remove",name="e",reason="现标签有误")]),
            dict(classifications=[["鸟类",[1,2],"物种"]])]
        calls=[]
        def predict(profile,prompt,jpeg,**kw):
            calls.append((json.loads(prompt.split("Input data:\n")[1]),jpeg))
            profile["token_counts"]["input"]=10
            if jpeg:
                profile["token_counts"]["output"]=23
            return json.dumps(responses[len(calls)-1])
        with patch("src.web.ai_api.generate",side_effect=predict):
            result=self.post(route,body)
            self.assertEqual([bool(jpeg) for _,jpeg in calls],[False,True,False])
            self.assertEqual(calls[0][0]["current"],[[i,n] for i,n in enumerate(current[:5],1)])
            self.assertIn(["f","鸟类"],calls[0][0]["examples"])
            self.assertEqual(calls[2][0]["current"],[[1,"d"],[2,"g"]])
            self.assertEqual(result["requests"],3)
            self.assertEqual(result["usage"],dict(input=30,output=23))
            self.assertEqual(result["reports"],dict(input=3,output=1))
            self.assertEqual(result["issues"],dict(missing=[],uncertain=["c"],conflicts=["b"],invalid=0))
            self.assertCountEqual([(s["action"],s["name"]) for s in result["suggestions"]],
                                  [("add","g"),("remove","e"),("move","a"),("move","d")])
            self.assertEqual(next(s["category"] for s in result["suggestions"] if s["name"]=="g"),"鸟类")
            cached=self.post(route,body)
            self.assertTrue(cached["reused"])
            self.assertEqual(cached["issues"],result["issues"])
            self.assertEqual(cached["requests"],0)
            self.assertEqual(self.post(route,dict(body,completed=result["receipt"]))["unchanged"],True)
            self.assertEqual(len(calls),3)

    def test_ai_classification_uncertain_conflict_followup_and_failure(self):
        pid=self.service.ai_connections.change(dict(base="https://example.test/v1",model="text"))["id"]
        self.addCleanup(self.service.ai_connections.change,dict(id=pid),True)
        route="/api/ai/tag"
        body=dict(profile_id=pid,mode="tags_only",media_id=self.media(),reuse="auto",
                  current=["a","b","c"],current_categories={"a":"","b":"","c":""},categories=["鸟类","颜色"])
        first=json.dumps(dict(classifications=[["鸟类",[1,2],"鸟名"],["颜色",[2],"颜色"]],uncertain=[3]))
        second=json.dumps(dict(classifications=[["鸟类",[1],"名称"],["颜色",[2],"颜色"]]))
        with patch("src.web.ai_api.generate",side_effect=[first,first,second]) as model:
            simple=self.post(route,dict(body,effort="economy"))
            self.assertEqual(simple["requests"],1)
            self.assertEqual(len(simple["suggestions"]),1)
            accurate=self.post(route,dict(body,effort="accurate"))
            self.assertEqual(accurate["requests"],2)
            self.assertEqual(len(accurate["suggestions"]),3)
            self.assertEqual(json.loads(model.call_args.args[1].split("Input data:\n")[1])["current"],[[1,"b"],[2,"c"]])
        partial=json.dumps(dict(classifications=[["鸟类",[1],"名称"]]))
        with patch("src.web.ai_api.generate",side_effect=[partial,ValueError("超时"),partial]) as model:
            failed=self.post(route,dict(body,effort="balanced"))
            self.assertTrue(failed["issues"]["retry_failed"])
            self.assertEqual(len(failed["suggestions"]),1)
            self.assertNotIn("receipt",failed)
            retry=self.post(route,dict(body,effort="balanced"))
            self.assertFalse(retry["reused"])
            self.assertEqual(retry["issues"]["missing"],["c"])
            self.assertEqual(model.call_count,3)  # Keep the valid first pass and retry just the missing IDs.
            self.assertEqual(json.loads(model.call_args.args[1].split("Input data:\n")[1])["current"],[[1,"b"],[2,"c"]])

    def test_ai_import_stream_one_call_incremental_receipts_and_errors(self):
        from src.web import ai_api
        route="/api/ai/tag/stream"
        profile=self.service.ai_connections.change(dict(name="Local",format="responses",base="http://localhost:11434/v1",model="v"))["id"]
        self.addCleanup(self.service.ai_connections.change,dict(id=profile),True)
        batches=[dict(upload_id=self.upload_images(variant=i,count=1),common={word:"物品"},
                      items=[dict(file="local-0.png",title=word,reuse="auto")]) for i,word in enumerate(["伞","书"])]
        body=dict(profile_id=profile,batches=batches,rule_id="accurate")
        def submit():
            return [json.loads(line) for line in self.post(route,body).splitlines()]
        from email.message import Message
        def stream(*records):
            response=io.BytesIO("".join("data: "+json.dumps(event)+"\n\n" for event in records).encode())
            response.headers=Message()
            response.headers["Content-Type"]="text/event-stream"
            return response
        def delta(text):
            return dict(type="response.output_text.delta",delta=text)
        packets=[delta('{"item":1,"ad'),delta('d":[1]}\n{"item":'),delta('2,"add":[1]}'),
                 dict(type="response.completed",response=dict(usage=dict(input_tokens=30,output_tokens=10)))]
        with patch.object(ai_api,"build_opener") as opener:
            model=opener.return_value.open
            model.return_value=stream(*packets)
            self.assertEqual(self.request(route,body,{"X-Library-Token":""})[0],403)
            events=submit()
            model.assert_called_once()
            data=json.loads(model.call_args.args[0].data)
            self.assertTrue(data["stream"])
            self.assertEqual(len(data["input"]),3)
            for turn,word in zip(data["input"][1:],["伞","书"]):
                self.assertIn(word,turn["content"][0]["text"])
                self.assertEqual(turn["content"][1]["type"],"input_image")
            self.assertEqual(events[-1],dict(kind="result",value=dict(requests=1,usage=dict(input=30,output=10))))
            results=[e["value"] for e in events if e["kind"]=="item"]
            self.assertEqual([(r["index"],r["suggestions"][0]["name"]) for r in results],[(0,"伞"),(1,"书")])
            batches[0]["items"][0]["completed"]=results[0]["receipt"]
            cached=submit()
            model.assert_called_once()
            self.assertEqual(cached[-1]["value"]["requests"],0)
            self.assertTrue(cached[1]["value"]["unchanged"])
            self.assertTrue(cached[3]["value"]["reused"])
            batches[1]["items"][0]["file"]="../invalid"
            self.assertEqual(submit()[-1]["kind"],"error")
            model.assert_called_once()
        batches[1]["items"][0]["file"]="local-0.png"
        for group in batches:
            group["items"][0]["reuse"]="refresh"
        for bad in ('{"item":1,"add":[1]}','{"item":7,"add":[1]}','{"add":[1]}','{"item":2,"add":',''):
            with patch.object(ai_api,"request",return_value={"output":[{"content":[{"type":"output_text",
                    "text":'{"item":1,"add":[1]}\n'+bad}]}]}):
                events=submit()
                self.assertEqual(events[-1]["kind"],"error")
                self.assertEqual([e["value"]["index"] for e in events if e["kind"]=="item"],[0])
        batches[0]["items"][0]["title"]="中断后继续"
        with patch.object(ai_api,"build_opener") as opener:
            opener.return_value.open.return_value=stream(delta('{"item":1,"add":[1]}\n{"item":2'))
            events=submit()
            self.assertEqual(events[-1]["kind"],"error")
            self.assertIn("结束信号",events[-1]["value"])
            self.assertEqual([e["value"]["index"] for e in events if e["kind"]=="item"],[0])
            batches[0]["items"][0]["reuse"]="auto"
            opener.return_value.open.return_value=stream(delta('{"item":1,"add":[1]}'),packets[-1])
            resumed=submit()
            self.assertEqual(resumed[-1]["kind"],"result")
            self.assertTrue(resumed[1]["value"]["reused"])
            data=json.loads(opener.return_value.open.call_args.args[0].data)
            self.assertEqual(len(data["input"]),2)
            self.assertIn("书",data["input"][1]["content"][0]["text"])
        self.assertEqual(self.service.tag_writers,0)
        self.assertIsNone(self.db.find_tag("伞",None))

    def test_ai_import_stream_capacity_plan_split_and_hard_budget(self):
        from src.web import ai_api
        from urllib.error import HTTPError
        profile=self.service.ai_connections.change(dict(name="容量",format="responses",base="http://localhost:11434/v1",model="v"))["id"]
        self.addCleanup(self.service.ai_connections.change,dict(id=profile),True)
        body=dict(profile_id=profile,batches=[dict(upload_id=self.upload_images(variant=i,count=1),
                  items=[dict(file="local-0.png",title="容量"+str(i),reuse="refresh")]) for i in range(3)])
        def submit(**options):
            raw=self.post("/api/ai/tag/stream",dict(body,**options))
            return [json.loads(line) for line in raw.splitlines()]
        def reply(n):
            output="".join(json.dumps(dict(item=i+1,add=[]))+"\n" for i in range(n))
            return dict(output=[dict(content=[dict(type="output_text",text=output)])],usage=dict(input_tokens=20,output_tokens=5))
        with patch.object(ai_api,"request") as model:
            plan=submit(max_images=2,estimate_only=True)[-1]["value"]
            self.assertEqual((plan["images"],plan["planned"],plan["works"]),(3,2,3))
            self.assertGreater(plan["input_bytes"],1000)
            for invalid in (0,True,101,"1"):
                self.assertEqual(submit(max_requests=invalid)[-1]["kind"],"error")
            model.assert_not_called()
            model.side_effect=[ai_api.AIConnectionError("大",413),reply(2),reply(1)]
            events=submit()
            self.assertEqual([len(call.args[2]["input"]) for call in model.call_args_list],[4,3,2])
            self.assertEqual([e["value"]["index"] for e in events if e["kind"]=="item"],[0,1,2])
            self.assertEqual(events[-1]["value"],dict(requests=2,attempts=3,usage=dict(input=40,output=10),reports=dict(input=2,output=2)))
            model.side_effect=[reply(1)]
            events=submit(max_images=1,max_requests=1)
            self.assertIn("请求上限",events[-1]["value"])
            self.assertEqual(sum(e["kind"]=="item" for e in events),1)
        with patch.object(ai_api,"build_opener") as opener:
            http=opener.return_value.open
            def reject(status,msg):
                return HTTPError("http://localhost",status,"error",{},io.BytesIO(msg.encode()))
            http.side_effect=[reject(400,'{"error":{"code":"context_length_exceeded","message":"input"}}'),
                              reject(429,'too many images')]
            events=submit()
            self.assertEqual(http.call_count,2)
            self.assertIn("429",events[-1]["value"])
            http.side_effect=[reject(400,"stream not supported")]
            self.assertIn("请求上限",submit(max_requests=1)[-1]["value"])
            self.assertEqual(http.call_count,3)

    def test_ai_staged_preview_and_failure_leave_import_untouched(self):
        uid=self.upload_images(count=1)
        profile=self.service.ai_connections.change(dict(name="Local",format="responses",base="http://localhost:11434/v1",model="v"))["id"]
        self.addCleanup(self.service.ai_connections.change,dict(id=profile),True)
        row=self.service.editor_upload(uid)["items"][0]
        body=dict(profile_id=profile,upload_id=uid,file=row["file"],current=["red_background"],vocabulary=[])
        with patch("src.web.ai_api.generate",return_value='{"suggestions":[{"action":"remove","name":"red_background"}]}') as model:
            result=self.post("/api/ai/tag",body)
            self.assertEqual(result["suggestions"][0]["action"],"remove")
            self.assertTrue(model.call_args.args[2].startswith(b"\xff\xd8"))
            for invalid in ("../outside.png","unregistered.png"):
                self.assertEqual(self.request("/api/ai/tag",dict(body,file=invalid))[0],400)
            self.assertEqual(model.call_count,1)
        with patch("src.web.ai_api.generate",side_effect=ValueError("网络超时")):
            self.assertEqual(self.request("/api/ai/tag",body)[0],400)
        self.assertEqual(self.service.editor_upload(uid)["items"],[row])
        self.assertIsNone(self.db.find_tag("red_background",None))

    def test_reviewed_tags_on_duplicate_import_are_applied_as_deltas(self):
        uid=self.upload_images(variant=2,count=1)
        rows=self.service.editor_upload(uid)["items"]
        mid=self.task(self.post("/api/editor/save",dict(upload_id=uid,items=rows))["task_id"])
        mid=mid["result"]["imported"][0]
        keep=self.db.get_or_create_tag("keep",None)
        remove=self.db.get_or_create_tag("remove",None)
        self.db.add_tags_to_medias([mid],[keep,remove])
        uid=self.upload_images(variant=2,count=1)
        rows=self.service.editor_upload(uid)["items"]
        rows[0].update(tags=[{"name":"reviewed"},{"name":"unreviewed"}],reviewed_add=[0],reviewed_remove=[remove])
        self.task(self.post("/api/editor/save",dict(upload_id=uid,items=rows))["task_id"])
        self.assertEqual({t["name"] for t in self.db.get_tags_for_media(mid)},{"keep","reviewed"})

        uid=self.upload_images(variant=2,count=1)
        rows=self.service.editor_upload(uid)["items"]
        self.task(self.post("/api/editor/save",dict(upload_id=uid,items=rows,
                       taxonomy=[dict(id=remove,category_name="审核后分类",reviewed_move=True)]))["task_id"])
        self.assertEqual(self.db.tag_editor_state(remove)["category_name"],"审核后分类")
        self.assertEqual({t["name"] for t in self.db.get_tags_for_media(mid)},{"keep","reviewed"})
        uid=self.upload_images(variant=2,count=1)
        rows=self.service.editor_upload(uid)["items"]
        self.task(self.post("/api/editor/save",dict(upload_id=uid,items=rows,
                       taxonomy=[dict(id=keep,name="保留标记")]))["task_id"])
        self.assertEqual({t["name"] for t in self.db.get_tags_for_media(mid)},{"保留标记","reviewed"})

    def upload_images(self, variant=0, count=2):
        uid=self.post('/api/upload/start',{})['upload_id']
        for index in range(count):
            out=io.BytesIO();Image.new('RGB',(24,32),(40+variant*50,index*80,120)).save(out,'PNG')
            raw=out.getvalue()
            self.service.upload_file(uid,f'local-{index}.png',io.BytesIO(raw),len(raw))
        return uid

    def test_import_tag_versions_rechecked_in_queue_and_missing_reference_reported(self):
        tid = self.db.save_web_tag('海岸', aliases=['海边'])
        obsolete = self.db.get_or_create_tag('旧标签')
        uid = self.upload_images(count=1)
        items = self.service.editor_upload(uid)['items']
        items[0]['tags'] = [tid, obsolete]
        before = self.db.tag_editor_state(tid)
        body = dict(upload_id=uid, items=items,
                    taxonomy=[dict(id=tid, expected=before, category_name='风景')],
                    import_tag_versions={str(tid):before, str(obsolete):None})
        # Hold the serial worker after submission and change the tag before it can copy a file.
        with self.service.mutations:
            task = self.post('/api/editor/save', body)
            self.db.save_web_tag('海岸线', tid, '地点', aliases=['海岸', '海边'])
            self.db.delete_tag(obsolete)
        failed = self.task(task['task_id'])
        self.assertTrue(failed['recheck_import_tags'])
        self.assertEqual(failed['status'], 'failed')
        changed = self.post('/api/editor/save', body)
        latest = self.db.tag_editor_state(tid)
        self.assertEqual(changed, {'tag_conflicts': {str(tid):latest, str(obsolete):None}})
        self.assertEqual(self.db.list_media(), [])
        self.assertEqual(self.service.uploads[uid]['state'], 'uploading')
        # The editor explicitly drops the deleted reference and confirms its chosen field.
        body['import_tag_versions'] = {str(tid): latest}
        body['taxonomy'][0]['expected'] = latest
        items[0]['tags'] = [tid]
        saved = self.task(self.post('/api/editor/save', body)['task_id'])
        self.assertEqual(saved['status'], 'completed', saved)
        self.assertEqual(self.db.tag_editor_state(tid), {**latest, 'category_name':'风景'})

    def test_group_editor_member_details_are_bounded_ordered_and_focusable(self):
        mids=[self.media(f'editor-member-{i}') for i in range(67)]
        gid=self.db.create_group('Editor group',mids)
        tag=self.db.get_or_create_tag('Group detail tag')
        self.db.add_tags_to_medias([mids[64]],[tag])
        status,page,_=self.request(f'/api/members?id={gid}&details=1&limit=30&focus={mids[64]}')
        self.assertEqual(status,200)
        self.assertEqual((page['offset'],page['total']),(60,67))
        self.assertEqual([r['id'] for r in page['items']],mids[60:])
        self.assertEqual([t['id'] for t in page['items'][4]['tags']],[tag])
        self.assertIn('links',page['items'][0])
        self.assertIn('source_context',page['items'][0])
        large=self.request(f'/api/members?id={gid}&details=1&limit=999')[1]
        self.assertEqual(len(large['items']),60)
        normal=self.request(f'/api/members?id={gid}&limit=30')[1]
        self.assertNotIn('tags',normal['items'][0])
        outsider=self.media('not-in-editor-group')
        self.assertEqual(self.request(f'/api/members?id={gid}&details=1&focus={outsider}')[0],400)
        empty=self.db.create_group('Empty editor group',[])
        self.assertEqual(self.request(f'/api/members?id={empty}&details=1')[1]['items'],[])

    def test_detach_in_editor_is_atomic_with_metadata_and_undoable(self):
        first, last = [self.media(label) for label in ('first', 'last')]
        gid = self.db.create_group('Edited group', [first, last])
        tag = self.db.get_or_create_tag('Member label')
        self.db.add_tags_to_medias([first], [tag])
        body = dict(items=[dict(id=first, remove_from_group=gid, notes='kept notes'),
                           dict(id=last, remove_from_group=gid)])
        saved = self.task(self.post('/api/editor/save', body)['task_id'])
        self.assertEqual(saved['status'], 'completed', saved)
        self.assertEqual(self.db.get_group_media_ids(gid), [])
        self.assertTrue(paths.from_rel(self.db.get_media(first)['rel_path']).is_file())
        self.assertEqual(self.db.get_tag_ids_for_media(first), {tag})
        self.assertEqual(self.db.get_tag_ids_for_media(gid), set())
        self.assertEqual(self.db.get_media(first)['notes'], 'kept notes')
        self.post('/api/undo', {})
        self.assertEqual(self.db.get_group_media_ids(gid), [first, last])
        self.assertEqual(self.db.get_tag_ids_for_media(gid), {tag})
        self.assertFalse(self.db.get_media(first)['notes'])
        self.post('/api/redo', {})
        self.assertEqual(self.db.get_group_media_ids(gid), [])
        other = self.db.create_group('Moved elsewhere', [last])
        self.assertEqual(self.request('/api/undo', {})[0], 400)
        self.assertEqual(self.db.get_media(last)['group_id'], other)
        self.assertEqual(self.db.get_media(first)['notes'], 'kept notes')
        self.db.add_to_group(gid, [first])
        body['items'][0]['notes'] = 'stale change'
        failed = self.task(self.post('/api/editor/save', body)['task_id'])
        self.assertEqual(failed['status'], 'failed', failed)
        self.assertEqual(self.db.get_group_media_ids(gid), [first])
        self.assertEqual(self.db.get_media(first)['notes'], 'kept notes')

    def test_local_upload_defaults_to_individual_and_can_choose_group(self):
        for index,mode in enumerate((None,'group')):
            with self.subTest(mode=mode):
                uid=self.upload_images(index)
                draft=self.post('/api/editor/upload',dict(upload_id=uid))
                self.assertEqual(draft['group_mode'],'individual')
                for row in draft['items']:
                    row['tags']=[dict(name='Local tag',category_name='')]
                    row['authors']=[dict(name='Local creator')]
                options={} if mode is None else dict(group_mode=mode,group_name='Local collection')
                with patch.object(self.service,'refresh_icons'):
                    task=self.task(self.post('/api/editor/save',dict(upload_id=uid,items=draft['items'],**options))['task_id'])
                self.assertEqual(task['status'],'completed',task)
                result=task['result'];mids=result['imported']
                self.assertEqual(len(mids),2)
                if mode is None:
                    self.assertNotIn('group_id',result)
                    self.assertTrue(all(self.db.get_media(mid)['group_id'] is None for mid in mids))
                else:
                    gid=result['group_id']
                    self.assertEqual(self.db.get_group_media_ids(gid),mids)
                    self.assertEqual(self.db.get_media(gid)['original_name'],'Local collection')
                    self.assertEqual(self.db.get_tags_for_media(gid)[0]['name'],'Local tag')
                    self.assertEqual(self.db.get_authors_for_media(gid)[0]['name'],'Local creator')

    def test_clear_display_names_keeps_file_download_and_search(self):
        from urllib.parse import urlencode

        mid = self.media("untitled-fixture", b"synthetic file")
        self.db.save_editor([dict(id=mid, alias="Earlier title", notes="春日整理")])
        before = self.db.get_media(mid)
        for value in (None, "x" * 301):
            status, _, _ = self.request("/api/editor/save", dict(items=[dict(id=mid, original_name=value)]))
            self.assertEqual(status, 400)
        with patch.object(self.service, 'refresh_icons'):
            task = self.task(self.post("/api/editor/save", dict(items=[
                dict(id=mid, alias="   ", original_name="  ")
            ]))["task_id"])
        self.assertEqual(task["status"], "completed", task)
        row = self.request(f"/api/detail?id={mid}")[1]
        self.assertEqual((row["alias"], row["original_name"]), ("", ""))
        self.assertEqual(row["rel_path"], before["rel_path"])
        status, content, headers = self.request(f"/media/{mid}?download=1")
        self.assertEqual((status, content), (200, b"synthetic file"))
        self.assertEqual(headers["Content-Disposition"], "attachment; filename*=UTF-8''untitled-fixture.png")
        for keyword, expected in (("Earlier title", []), ("春日整理", [mid])):
            query = urlencode({"spec": json.dumps(dict(keyword=keyword))})
            items = self.request("/api/media?" + query)[1]["items"]
            self.assertEqual([item["id"] for item in items], expected)
        self.assertTrue(self.post("/api/undo", {})["applied"])
        restored = self.db.get_media(mid)
        self.assertEqual((restored["alias"], restored["original_name"]), ("Earlier title", before["original_name"]))
        self.assertTrue(self.post("/api/redo", {})["applied"])
        self.assertEqual(self.db.get_media(mid)["original_name"], "")

    def test_untitled_import_group_without_author(self):
        folders = set()
        for variant in range(2):
            uid = self.upload_images(variant)
            items = self.service.editor_upload(uid)['items']
            task = self.task(self.post('/api/editor/save', dict(upload_id=uid, items=items,
                                 group_mode='group', group_name='  '))['task_id'])
            self.assertEqual(task['status'], 'completed', task)
            gid = task['result']['group_id']
            self.assertEqual(self.db.get_media(gid)['original_name'], '')
            folder = self.db.group_folder_name(gid)
            self.assertTrue(folder.startswith('未命名组'))
            self.assertNotIn(folder, folders)
            folders.add(folder)
            members = self.db.get_group_media_ids(gid)
            self.assertEqual(len(members), 2)
            for mid in members:
                path = paths.from_rel(self.db.get_media(mid)['rel_path'])
                self.assertTrue(path.is_file())
                self.assertEqual(path.parent.name, folder)
            self.assertFalse(self.db.get_authors_for_media(gid))

    def test_capture_group_with_untitled_work_keeps_publisher(self):
        from test_capture import CaptureTests
        payload=CaptureTests.payload(self,count=2)
        payload['title']=''
        uid=CaptureTests.upload(self,payload)
        self.service.capture_finish(uid)
        draft=self.service.editor_upload(uid)
        self.assertEqual(draft['group_name'],'')
        with patch.object(self.service,'refresh_icons'):
            task=self.task(self.post('/api/editor/save',dict(upload_id=uid,items=draft['items'],
                           group_mode='group',group_name=draft['group_name']))['task_id'])
        self.assertEqual(task['status'],'completed',task)
        gid=task['result']['group_id']
        self.assertEqual(self.db.get_media(gid)['original_name'],'')
        self.assertTrue(self.db.group_folder_name(gid).startswith('未命名组'))
        self.assertEqual([a['name'] for a in self.db.get_authors_for_media(gid)],[payload['author']['name']])

    def test_import_group_options_are_validated_before_import(self):
        uid=self.upload_images()
        items=self.service.editor_upload(uid)['items']
        for options in (dict(group_mode='bad'),dict(group_mode=None),dict(group_mode=[]),
                        dict(group_mode='group',group_name='x'*301),
                        dict(group_mode='group',group_name=12),
                        dict(group_mode='group',include_existing_ungrouped='false'),
                        dict(group_mode='group',include_existing_ungrouped=1),
                        dict(group_mode='individual',include_existing_ungrouped=True)):
            with self.subTest(options=options):
                self.assertEqual(self.request('/api/editor/save',dict(upload_id=uid,items=items,**options))[0],400)
                self.assertEqual(self.service.uploads[uid]['state'],'uploading')
                self.assertEqual(self.db.web_stats(),{})
                self.assertEqual(self.service.tasks,{})
        single=self.upload_images(variant=2,count=1)
        self.assertEqual(self.request('/api/editor/save',dict(upload_id=single,items=self.service.editor_upload(single)['items'],group_mode='group'))[0],400)

    def test_remove_capture_member_preserves_source_order_and_saves_only_remaining(self):
        from test_capture import CaptureTests
        uid = CaptureTests.upload(self, CaptureTests.payload(self, count=3))
        self.service.capture_finish(uid)
        owner = {"X-Library-Page": "import-preview"}
        initial = self.request("/api/editor/upload", {"upload_id": uid}, owner)[1]["items"]
        self.assertEqual(len(initial), 3)
        remove = {"upload_id": uid, "file": initial[0]["file"]}
        self.assertEqual(self.request("/api/editor/remove-item", remove, {"X-Library-Page":"other-page"})[0], 400)
        self.assertEqual(self.request("/api/editor/remove-item", {**remove, "file": "../other.png"}, owner)[0], 400)
        self.assertEqual(self.request("/api/editor/remove-item", remove, owner)[0], 200)
        self.assertEqual(self.request("/api/editor/save", {"upload_id": uid, "items": initial}, owner)[0], 400)
        kept = self.request("/api/editor/upload", {"upload_id": uid}, owner)[1]["items"]
        self.assertEqual(kept, initial[1:])
        task = self.task(self.request("/api/editor/save", {"upload_id": uid, "items": kept}, owner)[1]["task_id"])
        self.assertEqual(task["status"], "completed", task)
        result = task["result"]
        self.assertEqual(len(result["imported"]), 2)
        self.assertEqual(self.db.get_group_media_ids(result["group_id"]), result["imported"])

    def test_same_batch_duplicate_groups_distinct_media_and_keeps_first_edits(self):
        uid = self.upload_images()
        original = self.service.uploads[uid]["files"][0].read_bytes()
        self.service.upload_file(uid, "copy.png", io.BytesIO(original), len(original))
        items = self.service.editor_upload(uid)["items"]
        self.assertFalse(any(row["in_library"] for row in items))
        for row, label in zip(items, ("First", "Other", "Copy")):
            row.update(alias=label, original_name=label + ".png", tags=[dict(name=label)])
        task = self.task(self.post("/api/editor/save", dict(upload_id=uid, items=items, group_mode="group"))["task_id"])
        self.assertEqual(task["status"], "completed", task)
        result = task["result"]
        first, other = result["imported"]
        self.assertEqual(result["duplicates"], [first])
        group = result["group_id"]
        self.assertEqual(self.db.get_group_media_ids(group), [first, other])
        self.assertEqual(self.db.get_media(first)["alias"], "First")
        self.assertEqual(self.db.get_media(first)["original_name"], "First.png")
        self.assertEqual([t["name"] for t in self.db.get_tags_for_media(first)], ["First"])
        status, library, _ = self.request("/api/media")
        self.assertEqual(status, 200)
        self.assertEqual([row["id"] for row in library["items"]], [group])
        self.assertEqual(library["total"], 1)

    def test_group_with_only_one_distinct_media_reports_why_it_stayed_individual(self):
        uid = self.upload_images(count=1)
        original = self.service.uploads[uid]["files"][0].read_bytes()
        self.service.upload_file(uid, "copy.png", io.BytesIO(original), len(original))
        body = dict(upload_id=uid, items=self.service.editor_upload(uid)["items"], group_mode="group")
        task = self.task(self.post("/api/editor/save", body)["task_id"])
        self.assertEqual(task["status"], "completed", task)
        result = task["result"]
        self.assertTrue(result["group_message"])
        self.assertNotIn("group_id", result)
        only, = result["imported"]
        self.assertEqual(result["duplicates"], [only])
        self.assertIsNone(self.db.get_media(only)["group_id"])

    def test_explicit_group_includes_existing_individual_and_preserves_its_edits(self):
        uid = self.upload_images(count=1)
        items = self.service.editor_upload(uid)["items"]
        items[0].update(alias="Curated title", tags=[dict(name="Curated tag")])
        initial = self.task(self.post("/api/editor/save", dict(upload_id=uid, items=items))["task_id"])
        old, = initial["result"]["imported"]

        uid = self.upload_images()
        old_draft, new_draft = self.service.editor_upload(uid)["items"]
        old_draft.update(alias="Replacement title", tags=[dict(name="Replacement tag")])
        body = dict(upload_id=uid, items=[new_draft, old_draft], group_mode="group",
                    group_name="Mixed group", include_existing_ungrouped=True)
        saved = self.task(self.post("/api/editor/save", body)["task_id"])
        self.assertEqual(saved["status"], "completed", saved)
        result = saved["result"]
        new, = result["imported"]
        self.assertEqual(result["duplicates"], [old])
        self.assertEqual(self.db.get_group_media_ids(result["group_id"]), [new, old])
        self.assertEqual(self.db.get_media(old)["alias"], "Curated title")
        self.assertEqual([t["name"] for t in self.db.get_tags_for_media(old)], ["Curated tag"])
        self.assertIsNone(self.db.find_tag("Replacement tag", None))

    def test_editor_can_retry_after_locked_import_batch(self):
        import sqlite3
        uid = self.upload_images(count=1)
        body = dict(upload_id=uid, items=self.service.editor_upload(uid)["items"])
        blocker = sqlite3.connect(self.db.path)
        try:
            # Keep the real SQLite lock test short; this database belongs to this case.
            self.db.conn.execute("PRAGMA busy_timeout=100")
            blocker.execute("BEGIN IMMEDIATE")
            failed = self.task(self.post("/api/editor/save", body)["task_id"])
            self.assertEqual(failed["status"], "failed", failed)
            self.assertIn("locked", failed["message"])
        finally:
            blocker.close()
        self.assertEqual(self.service.editor_upload(uid)["items"], body["items"])
        retried = self.task(self.post("/api/editor/save", body)["task_id"])
        self.assertEqual(retried["status"], "completed", retried)
        self.assertEqual(len(retried["result"]["imported"]), 1)
        self.assertNotIn(uid, self.service.uploads)

    def test_editor_resumes_unfinished_batch_without_reimporting_or_overwriting_edits(self):
        import sqlite3
        for variant, edit_in_library in enumerate((False, True)):
            uid = self.upload_images(variant, count=1)
            items = self.service.editor_upload(uid)["items"]
            items[0].update(alias="草稿名", tags=[dict(name="草稿标签")])
            body = dict(upload_id=uid, items=items)
            blocker = sqlite3.connect(self.db.path, check_same_thread=False)
            finish = self.db.finish_import_batch
            def simulate_concurrent_writer(*args):
                blocker.execute("BEGIN IMMEDIATE")
                return finish(*args)
            try:
                self.db.conn.execute("PRAGMA busy_timeout=100")
                with patch.object(self.db, "finish_import_batch", side_effect=simulate_concurrent_writer):
                    task = self.task(self.post("/api/editor/save", body)["task_id"])
                self.assertEqual(task["status"], "failed", task)
                self.assertIn("locked", task["message"])
            finally:
                blocker.close()
            mid = self.db.list_individual_media()[0]["id"]
            if edit_in_library:
                self.db.set_alias(mid, "库内新名")
            task = self.task(self.post("/api/editor/save", body)["task_id"])
            if edit_in_library:
                self.assertEqual(task["status"], "failed", task)
                self.assertEqual(self.db.get_media(mid)["alias"], "库内新名")
                self.post("/api/upload/discard", dict(upload_id=uid))
            else:
                self.assertEqual(task["status"], "completed", task)
                self.assertEqual(task["result"]["imported"], [mid])
                self.assertEqual(task["result"]["duplicates"], [])
                self.assertEqual(self.db.get_media(mid)["alias"], "草稿名")
                self.assertEqual([t["name"] for t in self.db.get_tags_for_media(mid)], ["草稿标签"])
            self.assertEqual(len(self.db.list_import_batches()), variant + 1)
            self.assertTrue(all(batch["status"] == "finished" for batch in self.db.list_import_batches()))
            self.assertNotIn(uid, self.service.uploads)

    def test_failed_group_metadata_save_leaves_imported_media_independent(self):
        from test_capture import CaptureTests
        uid=CaptureTests.upload(self,CaptureTests.payload(self))
        self.service.capture_finish(uid)
        items=self.service.editor_upload(uid)['items']
        save=self.db.save_editor
        def fail_group(edits,*args,**kwargs):
            if edits[0].get('id') and self.db.get_media(edits[0]['id'])['media_type']=='group':
                raise ValueError('synthetic group metadata failure')
            return save(edits,*args,**kwargs)
        with patch.object(self.service,'refresh_icons'),patch.object(self.db,'save_editor',side_effect=fail_group):
            result=self.task(self.post('/api/editor/save',dict(upload_id=uid,items=items,group_mode='group'))['task_id'])
        self.assertEqual(result['status'],'failed')
        self.assertEqual(self.db.list_groups(),[])
        self.assertEqual(len(self.db.list_individual_media()),2)
        self.assertTrue(all(r['group_id'] is None for r in self.db.list_individual_media()))
        self.assertEqual(self.service.uploads[uid]['state'],'uploading')
        self.assertEqual(self.request('/api/editor/remove-item', dict(upload_id=uid, file=items[0]['file']))[0], 400)
        body = dict(upload_id=uid, items=items, group_mode='group')
        with patch.object(self.service, 'refresh_icons'):
            retried = self.task(self.post('/api/editor/save', body)['task_id'])
        self.assertEqual(retried['status'], 'completed', retried)
        saved = retried['result']
        self.assertEqual(self.db.get_group_media_ids(saved['group_id']), saved['imported'])
        self.assertEqual(self.db.get_media(saved['group_id'])['description'], 'Caption')
        self.assertEqual(len(self.db.list_groups()), 1)

    def test_publication_time_review_undo_archive_and_configuration(self):
        mid=self.media();self.assertIsNone(self.db.get_media(mid)['published_at'])
        before=self.db.annotation_snapshot([mid])
        self.db.save_editor([dict(id=mid,published_at='2026-11-12T20:34:56+08:00')])
        self.assertEqual(self.db.get_media(mid)['published_at'],'2026-11-12T12:34:56Z')
        with self.assertRaises(ValueError):self.db.save_editor([dict(id=mid,alias='rollback',published_at='not-a-date')])
        self.assertNotEqual(self.db.get_media(mid)['alias'],'rollback')
        saved=self.db.annotation_snapshot([mid]);self.db.restore_annotations(before)
        self.assertIsNone(self.db.get_media(mid)['published_at'])
        self.db.restore_annotations(saved)
        self.db.sync_member_folder(mid)
        target=self.service.root/'time-backup.zip';export_config(self.db,target)
        imported=Database(self.service.root/'time-import.db')
        try:
            import_config_merge(imported,target)
            self.assertEqual(imported.get_media_by_rel_path(self.db.get_media(mid)['rel_path'])['published_at'],'2026-11-12T12:34:56Z')
        finally:imported.close()
        archive=self.db.prepare_archive(mid)
        self.db.delete_media(mid)
        self.db.restore_archive(archive)
        self.assertEqual(self.db.get_media(mid)['published_at'],'2026-11-12T12:34:56Z')

    def test_category_color_is_validated_and_commits_with_name(self):
        cid=self.db.save_web_category('Color',color='#AABBCC')
        tid=self.db.get_or_create_tag('Colored',cid)
        self.assertEqual(next(t for t in self.db.web_taxonomy()[0] if t['id']==tid)['category_color'],'#aabbcc')
        with self.assertRaises(ValueError):self.db.save_web_category('Must rollback',cid,color='red;display:none')
        self.assertEqual(self.db.get_category(cid)['name'],'Color')
        self.db.save_web_category('Renamed',cid)
        self.assertEqual(self.db.get_category_color(cid),'#aabbcc')
        self.db.save_web_category('Renamed',cid,color=None)
        self.assertIsNone(self.db.get_category_color(cid))

    def test_editor_transaction_rolls_back_classification_and_new_entities(self):
        mid=self.media();cid=self.db.get_or_create_category('Target')
        a=self.db.get_or_create_tag('Conflict');self.db.get_or_create_tag('Conflict',cid)
        with self.assertRaises(Exception):
            self.db.save_editor([dict(id=mid,description='must rollback')],[dict(id=a,category_name='Target')])
        self.assertEqual(self.db.get_media(mid)['description'],'')
        self.assertIsNone(self.db.get_tag(a)['category_id'])
        with self.assertRaises(ValueError):
            self.db.save_editor([dict(id=mid,alias='rollback',tags=[dict(name='New',category_name='Should rollback')],authors=[dict(name='')])])
        self.assertNotIn('Should rollback',[c['name'] for c in self.db.list_categories()])
        self.assertFalse(self.db.get_media(mid)['alias'])

    def test_description_links_and_undo_are_preserved(self):
        mid=self.media()
        with patch.object(self.service,'refresh_icons'):
            task=self.post('/api/editor/save',dict(items=[dict(id=mid,alias='Title',description='A\nB',notes='Personal',links=[dict(url='https://example.com/work',alias='Source')])]))
            self.assertEqual(self.task(task['task_id'])['status'],'completed')
        row=self.post('/api/selection',{'ids':[mid]})['items'][0]
        self.assertEqual((row['alias'],row['description'],row['notes']),('Title','A\nB','Personal'))
        self.assertEqual(row['links'][0]['alias'],'Source')
        self.post('/api/undo',{})
        self.assertEqual(self.db.get_media(mid)['description'],'')
        self.assertEqual(self.db.get_links('media',mid),[])
        self.post('/api/redo',{})
        self.assertEqual(self.db.get_media(mid)['description'],'A\nB')

    def capture(self):
        body=dict(source_url='https://www.pixiv.net/artworks/123',image_url='https://i.pximg.net/img-original/img/2026/01/01/00/00/00/123_p0.png',title='Captured title',description='Caption\nhttps://example.com',page_count=1,illust_type=0,tags=['Original','Tag'],author={'id':'456','name':'Synthetic Creator'})
        uid=self.service.capture_prepare(body)['upload_id']
        out=io.BytesIO();Image.new('RGB',(48,64),'#ABCDEF').save(out,'PNG');data=out.getvalue()
        self.service.upload_file(uid,'123_p0.png',io.BytesIO(data),len(data))
        self.service.capture_finish(uid)
        return uid

    def test_capture_stays_temporary_until_save_and_tags_start_uncategorized(self):
        uid=self.capture()
        self.assertEqual(self.db.web_stats(),{})
        self.assertEqual(self.db.web_taxonomy()[0],[])
        row=self.post('/api/editor/upload',{'upload_id':uid})['items'][0]
        self.assertEqual(row['alias'],'Captured title')
        self.assertEqual(row['tags'][0]['category_name'],'')
        with patch.object(self.service,'refresh_icons'):
            result=self.task(self.post('/api/editor/save',dict(upload_id=uid,items=[row]))['task_id'])
        self.assertEqual(result['status'],'completed',result)
        mid=result['result']['imported'][0]
        self.assertEqual(self.db.get_media(mid)['description'],'Caption\nhttps://example.com')
        self.assertTrue(all(r['category_id'] is None for r in self.db.get_tags_for_media(mid)))
        author=self.db.find_author('Synthetic Creator')
        self.assertEqual(self.db.get_links('author',author['id'])[0]['url'],'https://www.pixiv.net/users/456')
        self.assertEqual(self.db.get_author_platforms(author['id'])[0]['name'],'Pixiv')

    def test_cancel_capture_discards_files_and_does_not_create_tags(self):
        uid=self.capture();root=self.service.uploads[uid]['root']
        self.post('/api/upload/discard',{'upload_id':uid})
        self.assertFalse(root.exists())
        self.assertEqual(self.db.web_taxonomy()[0],[])

    def test_capture_aliases_reuse_canonical_tag_and_global_changes_clear_undo(self):
        main=self.db.get_or_create_tag('主标签')
        old=self.media('alias-existing')
        self.db.save_editor([dict(id=old)],[dict(id=main,aliases=['Original'])])
        uid=self.capture()
        row=self.post('/api/editor/upload',{'upload_id':uid})['items'][0]
        with patch.object(self.service,'refresh_icons'):
            result=self.task(self.post('/api/editor/save',dict(upload_id=uid,items=[row]))['task_id'])
        self.assertEqual(result['status'],'completed',result)
        mid=result['result']['imported'][0]
        self.assertIn(main,self.db.get_tag_ids_for_media(mid))
        self.assertFalse(any(t['name']=='Original' for t in self.db.web_taxonomy()[0]))
        self.post('/api/annotations',dict(ids=[old],notes='undo entry'))
        self.assertTrue(self.service.undo)
        with patch.object(self.service,'refresh_icons'):
            result=self.task(self.post('/api/editor/save',dict(items=[dict(id=old,tags=[])],taxonomy=[dict(id=main,delete=True)]))['task_id'])
        self.assertEqual(result['status'],'completed',result)
        self.assertFalse(self.service.undo)
        self.assertNotIn(main,self.db.get_tag_ids_for_media(mid))

    def test_capture_rejects_multi_animation_and_thumbnail(self):
        for body in [dict(page_count=2,illust_type=0),dict(page_count=1,illust_type=2),dict(page_count=1,illust_type=0,source_url='https://www.pixiv.net/artworks/123',image_url='https://i.pximg.net/c/600x600/img-master/123.jpg')]:
            with self.assertRaises(ValueError):self.service.capture_prepare(body)
        self.assertEqual(len(self.service.uploads),0)

    def test_bridge_requires_extension_origin_and_pairing_key(self):
        pair=self.post('/api/bridge/pair',{})['key']
        origin='chrome-extension://'+'a'*32
        self.assertEqual(self.request('/bridge/status')[0],403)
        self.assertEqual(self.request('/bridge/status',headers={'Origin':origin,'X-Bridge-Key':'wrong'})[0],403)
        status,data,headers=self.request('/bridge/status',headers={'Origin':origin,'X-Bridge-Key':pair})
        self.assertEqual(status,200,data)
        self.assertEqual(headers['Access-Control-Allow-Origin'],origin)
        self.assertEqual(self.request('/api/bootstrap',headers={'Origin':origin})[0],403)

    def test_websocket_delivers_float_commands_and_disconnects_cleanly(self):
        pair=self.post('/api/bridge/pair',{})['key']
        client=socket.create_connection(('127.0.0.1',self.server.server_port),timeout=3)
        try:
            request=f'GET /bridge/socket?key={pair} HTTP/1.1\r\nHost: 127.0.0.1:{self.server.server_port}\r\nOrigin: chrome-extension://'+('a'*32)+'\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: '+base64.b64encode(b'0123456789abcdef').decode()+'\r\nSec-WebSocket-Version: 13\r\n\r\n'
            client.sendall(request.encode());header=b''
            while b'\r\n\r\n' not in header:header+=client.recv(1)
            self.assertIn(b'101',header)
            def frame():
                head=client.recv(2)
                return json.loads(client.recv(head[1] & 127))
            old=settings.get("capture_shortcut")
            self.addCleanup(settings.set,"capture_shortcut",old)
            self.assertEqual(frame(),dict(type='capture_shortcut',value=old))
            self.post('/api/settings',dict(capture_shortcut='ctrl + ALT + k'))
            self.assertEqual(frame(),dict(type='capture_shortcut',value='Ctrl+Alt+K'))
            self.service.send_bridge('capture')
            head=client.recv(2);payload=client.recv(head[1]&127)
            self.assertEqual(json.loads(payload)['type'],'capture')
            mask=b'abcd';data=b'{"type":"ping"}'
            client.sendall(bytes([0x81,0x80+len(data)])+mask+bytes(v^mask[i%4] for i,v in enumerate(data)))
            head=client.recv(2);self.assertEqual(json.loads(client.recv(head[1]&127))['type'],'pong')
        finally:client.close()

    def test_config_merge_keeps_links_description_avatar_and_icon(self):
        mid=self.media();aid=self.db.get_or_create_author('Merge profile')
        self.db.save_editor([dict(id=mid,description='Public caption',links=[dict(url='https://example.com',alias='Origin')])])
        self.db.put_links('author',aid,[dict(url='https://example.com/u',alias='Portfolio')])
        self.db.put_icon('example.com',b'fixture icon','image/png');self.db.put_avatar(aid,b'fixture avatar','image/png')
        target=paths.DATA_DIR/'editor-config.zip';export_config(self.db,target)
        other=Database(paths.DATA_DIR/'merge-editor.db')
        try:
            import_config_merge(other,target)
            row, = other.list_individual_media()
            self.assertEqual(paths.from_rel(row['rel_path']).parent, paths.MEDIA_DIR / 'image')
            self.assertEqual(row['description'],'Public caption')
            self.assertEqual(other.get_links('media',row['id'])[0]['alias'],'Origin')
            author=other.find_author('Merge profile')
            self.assertEqual(other.get_links('author',author['id'])[0]['alias'],'Portfolio')
            self.assertEqual(other.avatar_data(author['id'])['content'],b'fixture avatar')
            self.assertEqual(other.icon_data('example.com')['content'],b'fixture icon')
        finally:other.close()

    def test_invalid_links_and_favicon_failure_use_placeholder_state(self):
        for url in ['javascript:alert(1)','file:///C:/example','https://u:p@example.com']:
            with self.assertRaises(ValueError):normalize_links([dict(url=url)])
        with patch('src.web.links.read_public',side_effect=OSError('offline')):
            self.assertEqual(fetch_icon('example.com'),(None,None))
        self.db.put_links('media', self.media('icon-placeholder'), [dict(url='https://example.com/work')])
        self.db.put_icon('example.com',None,None)
        self.assertIn('example.com',self.db.icon_hosts())
        self.db.put_icon('example.com',b'icon','image/png')
        self.assertNotIn('example.com',self.db.icon_hosts())
        self.assertIn('example.com',self.db.icon_hosts(True))

    def test_settings_icon_counts_and_retry_only_failed_hosts(self):
        mid = self.media('icon-states')
        self.db.put_links('media', mid, [
            {'url':'https://pending.example/a'}, {'url':'https://pending.example/b'},
            {'url':'https://SUCCESS.example/'}])
        author = self.db.get_or_create_author('icon author')
        self.db.put_links('author', author, [dict(url='https://retry.example/')])
        self.db.put_icon('removed.example', None, None)  # historical cache, no current links
        self.db.put_icon('success.example', b'png', 'image/png')
        self.db.put_icon('retry.example', None, None)
        status = lambda: self.request('/api/icons/status')[1]
        self.assertEqual(status(), dict(total=3, pending=1, failed=1, active=False))
        with patch('src.web.editor_service.fetch_icon', return_value=(b'png','image/png')) as fetch:
            self.post('/api/icons/refresh', {'all':False})
            # Join queued work even when the small synthetic fetch has already finished.
            self.service.network_pool.submit(lambda: None).result(timeout=5)
            fetch.assert_called_once_with('retry.example')
            self.assertEqual(status(), dict(total=3, pending=1, failed=0, active=False))
            fetch.reset_mock()
            self.post('/api/icons/refresh', {'all':True})
            self.service.network_pool.submit(lambda: None).result(timeout=5)
            self.assertEqual({c.args[0] for c in fetch.call_args_list},
                             {'success.example','retry.example','pending.example'})
            self.assertEqual(status(), dict(total=3, pending=0, failed=0, active=False))
            self.db.put_links('author', author, [])
            self.assertEqual(status(), dict(total=2, pending=0, failed=0, active=False))

    def test_link_host_migration_reuses_existing_icons(self):
        mid = self.media('icon-link-migration')
        self.db.put_links('media', mid, [dict(url='https://Example.com:443/work')])
        self.db.put_icon('example.com', None, None)
        with self.db._lock, self.db.conn:
            self.db.conn.execute("DROP INDEX idx_media_link_host")
            self.db.conn.execute("ALTER TABLE media_link DROP COLUMN host")
        self.db.reopen()
        self.assertEqual(self.db.icon_counts(), {'failed': 1})

    def test_settings_maintenance_counts_only_applicable_items(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory(dir=paths.DATA_DIR) as tmp, patch.object(paths, 'THUMBS_DIR', Path(tmp)):
            picture = self.db.insert_media('a.png','media/a.png','a','image',phash='f00d')
            second = self.db.insert_media('b.png','media/b.png','b','image')
            self.db.insert_media('c.wav','media/c.wav','c','audio')
            missing = self.db.insert_media('gone.png','media/gone.png','gone','image',phash='1234')
            self.db.set_missing([missing], True)
            self.db.create_group('empty', [])
            (Path(tmp) / f'{picture}.jpg').write_bytes(b'fixture thumbnail')
            (Path(tmp) / f'{second}.jpg').touch()  # interrupted thumbnail write
            (Path(tmp) / f'0{second}.jpg').write_bytes(b'unrelated filename')
            (Path(tmp) / '999999.jpg').write_bytes(b'orphaned thumbnail')
            with patch.object(self.db, '_disk_files', side_effect=AssertionError('unexpected media scan')):
                counts = self.request('/api/settings/maintenance')[1]
            self.assertEqual((counts['missing_files'], counts['comparable_images'], counts['missing_thumbnails']),
                             (1, 1, 1))
            self.assertGreaterEqual(counts['log_bytes'], 0)
            # A group can use its first available member preview within the same rebuild.
            Image.new('RGB', (40, 40), 'red').save(paths.MEDIA_DIR / 'b.png')
            gid = self.db.create_group('With a picture', [second])
            self.assertEqual(self.request('/api/settings/maintenance')[1]['missing_thumbnails'], 2)
            rebuilt = self.task(self.post('/api/rebuild-thumbs', {})['task_id'])
            self.assertEqual(rebuilt['result']['failed'], 0)
            self.assertEqual(rebuilt['result']['done'], 2)
            self.assertGreater((Path(tmp) / f'{gid}.jpg').stat().st_size, 0)
            self.assertEqual(self.request('/api/settings/maintenance')[1]['missing_thumbnails'], 0)

    def test_rebuild_skips_blocked_destinations_and_outside_cover_sources(self):
        import tempfile
        from pathlib import Path
        from src import config_io, importer
        with tempfile.TemporaryDirectory(dir=paths.DATA_DIR) as tmp, patch.object(paths, 'THUMBS_DIR', Path(tmp)):
            blocked = self.db.insert_media('blocked.png', 'media/blocked.png', 'Blocked', 'image')
            blocked_dest = importer.thumbnail_path(blocked)
            blocked_dest.mkdir()
            outside = Path(tmp).parent / 'external-cover-fixture.png'
            Image.new('RGB', (24, 24), 'blue').save(outside)
            cid = self.db.insert_media(outside.name, paths.to_rel(outside), 'External cover', 'image')
            importer.thumbnail_path(cid).write_bytes(b'cached')
            audio = self.db.insert_media('music.wav', 'media/music.wav', 'Audio', 'audio')
            self.db.set_media_cover_ref(audio, cid)
            picture = paths.MEDIA_DIR / 'rebuild-good.png'
            Image.new('RGB', (30, 30), 'red').save(picture)
            good = self.db.insert_media(picture.name, paths.to_rel(picture), 'Good', 'image')
            self.assertEqual(config_io.missing_thumbnail_count(self.db), 3)
            with patch.object(importer, 'generate_thumbnail', wraps=importer.generate_thumbnail) as generate:
                result = config_io.rebuild_missing_thumbs(self.db)
                generate.assert_called_once_with(picture, 'image', good)
            self.assertEqual(result, {'total': 3, 'done': 3, 'failed': 2})
            self.assertTrue(blocked_dest.is_dir())
            self.assertFalse(importer.thumbnail_path(audio).exists())
            self.assertEqual(config_io.missing_thumbnail_count(self.db), 2)

    def test_clear_cover_and_undo_restore_thumbnail(self):
        from src.importer import generate_thumbnail, thumbnail_path
        base=paths.MEDIA_DIR/'base-cover-fixture.png'
        cover=paths.MEDIA_DIR/'selected-cover-fixture.png'
        Image.new('RGB',(30,30),(180,50,40)).save(base)
        Image.new('RGB',(30,30),(20,60,190)).save(cover)
        mid=self.db.insert_media(base.name,paths.to_rel(base),base.name,'image')
        cid=self.db.insert_media(cover.name,paths.to_rel(cover),cover.name,'image')
        generate_thumbnail(base,'image',mid)
        self.db.set_media_cover(mid,cid)
        with patch.object(self.service,'refresh_icons'):
            task=self.post('/api/editor/save',dict(items=[dict(id=mid,cover_media_id=None)]))
            self.assertEqual(self.task(task['task_id'])['status'],'completed')
        with Image.open(thumbnail_path(mid)) as image:self.assertGreater(image.getpixel((0,0))[0],150)
        self.post('/api/undo',{})
        self.assertEqual(self.db.get_media(mid)['cover_media_id'],cid)
        with Image.open(thumbnail_path(mid)) as image:self.assertGreater(image.getpixel((0,0))[2],150)

    def test_extension_download_contains_manifest_and_adapter(self):
        import zipfile
        from pathlib import Path

        status, data, headers = self.request('/extension.zip')
        self.assertEqual(status, 200)
        self.assertIn('media-manager-chrome.zip', headers['Content-Disposition'])
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            manifest = json.loads(archive.read('manifest.json'))
            self.assertNotIn('default_popup', manifest['action'])
            self.assertIn('contextMenus', manifest['permissions'])
            required = {manifest['background']['service_worker'], manifest['options_page'],
                        'work.html', 'pixiv.js', 'x.js', 'tenor.js',
                        'tiktok.js', 'bilibili.js', 'rule34.js', 'danbooru.js', 'work.js', 'work.css'}
            for script in manifest['content_scripts']:
                required.update(script['js'])
                required.update(script.get('css', []))
            self.assertFalse(required - set(archive.namelist()))
            for icon in set(manifest['icons'].values()) | set(manifest['action']['default_icon'].values()):
                with self.subTest(icon=icon), Image.open(io.BytesIO(archive.read(icon))) as image:
                    self.assertEqual(image.format, 'PNG')
                    image.verify()
            project = Path(__file__).resolve().parents[1]
            self.assertEqual(archive.read('LICENSE').decode().splitlines(),
                             (project / 'LICENSE').read_text(encoding='utf-8').splitlines())

class FloatingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import os
        os.environ["QT_QPA_PLATFORM"]="offscreen"
        from PySide6.QtWidgets import QApplication
        cls.app=QApplication.instance() or QApplication([])

    def test_shortcuts_follow_live_settings_and_send_capture_command(self):
        from src.floating import FloatingBall
        from unittest.mock import Mock
        service=Mock(bridge_queue=object())
        old=settings.load().copy()
        try:
            settings.set("floating_enabled",True)
            from PySide6.QtCore import Qt
            from PySide6.QtTest import QTest
            ball=FloatingBall(service,"http://127.0.0.1:8765/")
            try:
                with patch.object(ball, 'check_foreground'):
                    ball.last_external_is_chrome=True
                    QTest.mouseClick(ball.ball,Qt.LeftButton)
                    QTest.mouseClick(ball.ball,Qt.RightButton)
                    self.assertEqual([c.args[0] for c in service.send_bridge.call_args_list],['capture','show'])
                    ball.last_external_is_chrome=False
                    if os.name=='nt':
                        QTest.mouseClick(ball.ball,Qt.LeftButton)
                        self.assertEqual(service.send_bridge.call_count,2)
                settings.set("floating_enabled",False);ball.sync()
                self.assertFalse(ball.isVisible())
            finally:ball.timer.stop();ball.close();ball.deleteLater();self.app.processEvents()
        finally:settings.save(old)

del WebTests  # Do not discover the imported helper's tests a second time.
if __name__=='__main__':unittest.main()
