"""Editor drafts and capture staging. No real library changes until save."""
from .. import importer
from ..folder_rules import metadata_for_file
from .links import fetch_icon
from .capture import CaptureService
from . import import_drafts

class EditorService(CaptureService):
    @staticmethod
    def check_expected(snapshot, expected):
        for key, baseline in expected.items():
            current = snapshot.get(key)
            if key in ("authors", "tags"):
                current = sorted(item[0] for item in current or [])
                baseline = sorted(baseline)
            elif key in ("alias", "description", "notes"):
                current = current or ""
                baseline = baseline or ""
            if key not in snapshot or current != baseline:
                raise ValueError("其他页面已修改同一项内容。请保留草稿，核对最新值后重新编辑。")

    def editor_upload(self, uid):
        with self.lock:
            upload=self.uploads[uid]
            if upload["state"]!="uploading": raise ValueError("导入批次已提交")
            existing = self.db.existing_content_hashes(upload["digests"][f] for f in upload["files"])
            if upload.get("capture"):
                self.diagnostics.event('capture.editor',capture_id=upload.get('capture_id') or uid,metrics=dict(items=len(upload['files'])))
                rows=self.capture_items(upload)
                for row in rows:
                    row["in_library"] = upload["digests"][upload["root"] / row["file"]] in existing
                return dict(items=rows,upload_id=uid,captured=True,
                            group_mode="group" if len(rows)>1 else "individual",group_name=upload['capture']['alias'])
            rows=[]
            for f in upload["files"]:
                kind=importer.media_type_for(f)
                if kind=="other": continue
                meta=metadata_for_file(f,[upload["root"]])
                rows.append(dict(file=f.relative_to(upload["root"]).as_posix(),original_name=f.name,
                    in_library=upload["digests"][f] in existing,
                    media_type=kind,alias="",notes="",description="",favorite=False,links=[],
                    tags=[dict(name=t,category_name="") for t in meta.get("tags",[])],
                    authors=[dict(name=a,platforms=meta.get("platforms",[])) for a in meta.get("authors",[])]))
            upload["files"] = [upload["root"] / row["file"] for row in rows]
            if not upload.get("sealed"):
                import_drafts.save_members(upload)
                upload["sealed"] = True
            return dict(items=rows,upload_id=uid,captured=False,group_mode="individual",
                        group_name=rows[0]['original_name'] if rows else "导入作品")

    def remove_upload_item(self, uid, filename):
        with self.lock:
            self.check_draft_page(uid)
            upload = self.uploads.get(uid)
            if not upload or upload["state"] != "uploading":
                raise ValueError("导入草稿不可编辑")
            if any(key in upload for key in ("editor_progress", "unfinished_import", "resume")):
                raise ValueError("此批次已开始入库，请重试保存或取消剩余整理。")
            for i, path in enumerate(upload["files"]):
                if path.relative_to(upload["root"]).as_posix() == filename:
                    upload["files"].pop(i)
                    try:
                        import_drafts.save_members(upload)
                    except Exception:
                        upload["files"].insert(i, path)
                        raise
                    return {}
            raise ValueError("该文件不在本次导入列表中")

    def finish_interrupted_import(self, upload, *, discard=False):
        result, before = upload["unfinished_import"]
        batch_id = result["batch_id"]
        owned = [row["id"] for row in self.db.get_media_many(result["imported"])
                 if row["import_batch_id"] == batch_id]
        # Directory changes, config restores or manual edits between attempts
        # must never give the draft ownership of another record.
        if not discard and (owned != result["imported"] or self.db.annotation_snapshot(owned) != before):
            raise ValueError("已导入的媒体在重试前发生变化。请丢弃草稿，在媒体库中继续整理。")
        self.db.finish_import_batch(batch_id, {**result, "imported": owned})
        del upload["unfinished_import"]
        return result

    def save_import_progress(self, upload, result):
        upload["editor_progress"] = (result, self.db.annotation_snapshot(result["imported"]))
        import_drafts.mark_progress(upload, result["batch_id"], upload["editor_progress"])
        upload.pop("resume", None)

    def import_upload_files(self, upload, files, subdir, progress, cancel, *, annotations=None, previous=None):
        if "unfinished_import" in upload:
            return self.finish_interrupted_import(upload)
        batch_id = previous["batch_id"] if previous else self.db.begin_import_batch()
        if annotations is None:
            upload["resume"] = import_drafts.mark_progress(upload, batch_id, upload.get("editor_progress"))
        result = importer.import_files(self.db, files, subdir, "copy", progress, cancel,
                                       recognize_folders=False, animation_files=upload.get("animation_files", ()),
                                       annotations=annotations, defer_finish=True,
                                       batch_id=batch_id, copy_stage=upload["root"].parent,
                                       received_at=upload["received_at"])
        if previous:
            for field in ("imported", "duplicates", "fallback"):
                result[field] = previous[field] + result[field]
            result["file_ids"] = {**previous["file_ids"], **result["file_ids"]}
            result["total"] = previous["total"]
        if annotations is None:
            self.save_import_progress(upload, result)
        try:
            self.db.finish_import_batch(result["batch_id"], result)
        except Exception:
            upload.pop("editor_progress", None)
            upload["unfinished_import"] = (result, self.db.annotation_snapshot(result["imported"]))
            raise
        return result

    def editor_save(self, body):
        items=body.get("items",[])
        taxonomy=body.get("taxonomy",[])
        if not isinstance(items,list) or not all(isinstance(item,dict) for item in items):
            raise ValueError('编辑内容无效')
        if body.get('upload_id') and self.uploads.get(body['upload_id'],{}).get('capture'):
            items=[{k:v for k,v in item.items() if k!='source_context'} for item in items]
        versions = body.get("import_tag_versions")
        if versions is not None and not body.get("upload_id"):
            raise ValueError("只有导入草稿可核对导入标签")
        if versions is None:
            self.db.validate_editor_draft(items,taxonomy)
        for item in items:
            for field in ("reviewed_add", "reviewed_remove"):
                if field not in item:
                    continue
                values = item[field]
                if not isinstance(values, list) or len(values) > 2000 or any(type(v) is not int for v in values):
                    raise ValueError("审核标签无效")
                if field == "reviewed_add" and any(not 0 <= v < len(item.get("tags", [])) for v in values):
                    raise ValueError("审核标签已变化")
                if field == "reviewed_remove" and any(v <= 0 for v in values):
                    raise ValueError("移除的标签无效")
        importer.sanitize_subdir(body.get("subdir",""))
        uid=body.get("upload_id")
        member_groups = set()
        for item in items:
            if "remove_from_group" in item:
                gid = item["remove_from_group"]
                if uid or type(gid) is not int or gid <= 0:
                    raise ValueError("只能从已有组中移出库内成员")
                member_groups.add(gid)
        if not isinstance(items,list) or not 1<=len(items)<=20000: raise ValueError("请选择待保存媒体")
        upload=self.uploads.get(uid) if uid else None
        if uid and (not upload or upload["state"]!="uploading"): raise ValueError("导入草稿已失效")
        group_mode=body.get("group_mode", "group" if upload and upload.get('capture') and len(items)>1 else "individual")
        if group_mode not in ("group", "individual"): raise ValueError("保存方式无效")
        if not uid and "group_mode" in body: raise ValueError("保存方式仅用于待导入媒体")
        include_existing = body.get("include_existing_ungrouped", False)
        if "include_existing_ungrouped" in body and (
                type(include_existing) is not bool or not uid or group_mode != "group"):
            raise ValueError("只有成组导入时才能选择是否将库中已有的独立媒体加入组")
        if group_mode=="group":
            capture = (upload or {}).get("capture")
            suggested_name = capture["alias"] if capture else items[0].get("alias") or items[0].get("original_name") or ""
            group_name = body.get("group_name", suggested_name)
            if len(items)<2: raise ValueError("组成组至少需要两份媒体")
            if not isinstance(group_name,str) or len(group_name)>300:
                raise ValueError("组名称须为不超过300字符的文本")
            group_name=group_name.strip()
        def work(cancel,progress,tid):
            for change in taxonomy:
                if change.get("expected"):
                    self.check_expected(self.db.tag_editor_state(change["id"]), change["expected"])
            if not uid:
                mids=[int(r["id"]) for r in items]
                history_ids = [*mids, *member_groups]
                before=self.db.annotation_snapshot(history_ids, member_groups=member_groups)
                for item in items:
                    self.check_expected(before.get(int(item["id"]), {}), item.get("expected", {}))
                tag_map=self.db.save_editor(items,taxonomy)
                if taxonomy or any(isinstance(t, dict) and "aliases" in t for r in items for t in r.get("tags", [])):
                    self.undo.clear(); self.redo.clear()
                else:
                    self.record_edit("annotation", before, self.db.annotation_snapshot(history_ids, member_groups=member_groups))
                self.refresh_icons()
                return dict(saved=mids,tag_map=tag_map)
            drafts_by_path = {str(files[row["file"]]): row for row in items}
            if "resume" in upload:
                recovered = import_drafts.resume_progress(self.db, upload, drafts_by_path)
                upload["editor_progress" if recovered[0]["retry_files"] else "unfinished_import"] = recovered
                del upload["resume"]
            previous = upload.get("editor_progress")
            if previous:
                prior, snapshot = previous
                owned = self.db.get_media_many(prior["imported"])
                if (len(owned) != len(prior["imported"])
                        or any(r["import_batch_id"] != prior["batch_id"] for r in owned)
                        or self.db.annotation_snapshot(prior["imported"]) != snapshot):
                    raise ValueError("此前导入的媒体已在其他页面修改。请保留库内修改，丢弃草稿后重新整理。")
            else:
                prior = None
            if prior is None or prior["retry_files"]:
                remaining = prior["retry_files"] if prior else list(drafts_by_path)
                result = self.import_upload_files(upload, remaining, body.get("subdir", ""), progress, cancel, previous=prior)
            else:
                result = prior
            if result["retry_files"]:
                if "editor_progress" not in upload:
                    upload["editor_progress"] = (result, self.db.annotation_snapshot(result["imported"]))
                return {k: v for k, v in result.items() if k not in ("retry_files", "file_ids")}
            imported=set(result["imported"])
            pending_edits = imported.copy()
            edits=[]
            tag_map={}
            for path, draft in drafts_by_path.items():
                mid = result["file_ids"].get(path)
                # A duplicate must never replace previously curated metadata.
                if mid in pending_edits:
                    edits.append({**draft, "id": mid})
                    pending_edits.remove(mid)
            duplicate_edits=[]
            for r in items:
                mid=result['file_ids'].get(str(files[r['file']]))
                if mid and mid not in imported:
                    additions = [r["tags"][i] for i in r.get("reviewed_add", [])]
                    if upload.get("capture_site") == "x":
                        additions = r.get("tags", [])
                    removals = r.get("reviewed_remove", [])
                    authors = r.get('authors', []) if upload.get('capture_site') == 'rule34' else []
                    if additions or removals or authors:
                        duplicate_edits.append(dict(id=mid, delta=True, tags=additions, remove_tags=removals, authors=authors))
            duplicate_times=[]
            source=upload.get('capture',{}).get('links',[{}])[0].get('url')
            if source:
                for row in items:
                    mid=result['file_ids'].get(str(files[row['file']]))
                    if mid and mid not in imported and row.get('published_at'):
                        duplicate_times.append((mid,row['published_at'],source))
                        group=self.db.get_media(mid)['group_id']
                        if group: duplicate_times.append((group,row['published_at'],source))
            before_duplicate_tags=self.db.annotation_snapshot([r['id'] for r in duplicate_edits]+[v[0] for v in duplicate_times])
            try:
                if taxonomy and not edits and not any(r.get("reviewed_add") or r.get("reviewed_remove") for r in items):
                    if not all(("name" in change or (change.get("reviewed_move") is True and "category_name" in change))
                               and set(change) <= {"id", "name", "category_name", "expected", "reviewed_move"} for change in taxonomy):
                        raise ValueError("没有新增媒体，未修改标签分类")
                    if not duplicate_edits:
                        duplicate_edits.append({"id": next(iter(result["file_ids"].values()))})
                if edits or duplicate_edits:
                    tag_map=self.db.save_editor([*edits,*duplicate_edits],taxonomy)
                trace=upload.get("trace")
                if trace:
                    for path in files.values():
                        mid=result["file_ids"].get(str(path))
                        if mid in imported and upload["digests"].get(path)==trace["digest"]:
                            self.db.record_output(mid," → ".join(trace["steps"]),trace["ids"])
                if upload.get('work_key'):
                    members = [(position, result['file_ids'][str(path)]) for position, path in
                               zip(upload['work_positions'], upload['capture_files'])
                               if str(path) in drafts_by_path and result['file_ids'].get(str(path))]
                    self.db.record_capture_members(upload['work_key'], upload['work_total'], members)
                for mid,value,source in duplicate_times:self.db.merge_published_at(mid,value,source)
                if taxonomy or any(isinstance(t, dict) and "aliases" in t for r in edits+duplicate_edits for t in r.get("tags", [])):
                    self.undo.clear(); self.redo.clear()
                elif before_duplicate_tags:
                    after=self.db.annotation_snapshot(list(before_duplicate_tags))
                    if before_duplicate_tags!=after:
                        self.record_edit("annotation", before_duplicate_tags, after)
                if upload.get("avatar") and edits:
                    linked = {a["id"] for a in self.db.get_authors_for_media(edits[0]["id"])}
                    for captured in upload.get("capture", {}).get("authors", []):
                        author = self.db.find_author(captured["name"])
                        if author and author["id"] in linked:
                            self.db.put_avatar(author["id"], *upload["avatar"])
                            break
            except Exception:
                # Files are already imported; keep their records and report the metadata failure.
                # The user can reopen those IDs in the editor, with all staging files retained.
                self.save_import_progress(upload, result)
                raise ValueError("文件已导入，整理信息尚未完成。请保留草稿并重试。")
            try:
                if group_mode == "group":
                    # Group creation can move multiple files. Recover the metadata
                    # already committed above if this process stops during that move.
                    self.save_import_progress(upload, result)
                    member_ids = [result["file_ids"][path] for path in drafts_by_path]
                    capture = upload.get("capture")
                    metadata = None
                    if capture:
                        metadata = dict(alias=group_name, description=capture["description"],
                                        published_at=items[0].get("published_at"), links=capture["links"])
                    outcome = self.db.create_import_group(group_name, member_ids, new_ids=imported,
                                                          include_existing_ungrouped=include_existing, metadata=metadata)
                    result.update(outcome)
            except Exception:
                self.save_import_progress(upload, result)
                raise ValueError('媒体已导入，但作品分组失败。请保留草稿并重试。')
            if upload.get('capture'):
                self.diagnostics.event('capture.saved',capture_id=upload.get('capture_id') or uid,metrics=dict(new=len(imported),duplicates=len(result.get('duplicates',[])),published_at=any(r.get('published_at') for r in items)))
            self.refresh_icons()
            if not result["retry_files"]:
                self.release_upload(uid)
            return {**{k:v for k,v in result.items() if k not in ("retry_files","file_ids")},"tag_map":tag_map}
        if not uid:
            return self.submit("保存媒体整理", work, writes_tags=True)

        def reopen_draft():
            with self.lock:
                if self.uploads.get(uid) is upload:
                    upload["state"] = "uploading"

        def import_draft(cancel, progress, tid):
            try:
                if versions is not None:
                    # The queue may have advanced after the initial check. Reopen the
                    # draft and let the editor retrieve fresh values before copying.
                    if self.db.changed_import_tags(versions):
                        with self.lock:
                            self.tasks[tid]["recheck_import_tags"] = True
                        raise ValueError("待导入标签已变化，请在导入页核对最新值。")
                    overlap = self.db.validate_editor_draft(items,taxonomy,review_import=True)
                    if overlap:
                        with self.lock:
                            self.tasks[tid]["import_tag_overlap"] = overlap
                        raise ValueError("请在导入页核对名称已被使用的标签：“" + overlap["current"]["name"] + "”。")
                return work(cancel, progress, tid)
            finally:
                reopen_draft()

        with self.lock:
            self.check_draft_page(uid)
            if self.uploads.get(uid) is not upload or upload["state"] != "uploading":
                raise ValueError("导入草稿已提交")
            files = {f.relative_to(upload["root"]).as_posix(): f for f in upload["files"]}
            if len(items) != len(files) or {r.get("file") for r in items} != set(files):
                raise ValueError("待导入成员已变化，请核对导入列表。")
            if versions is not None:
                conflicts = self.db.changed_import_tags(versions)
                if conflicts:
                    return {"tag_conflicts": conflicts}
            if not upload.get("sealed"):
                import_drafts.save_members(upload)
                upload["sealed"] = True
            import_drafts.save_editor(upload, body)
            task = self.submit("导入并保存整理信息", import_draft, writes_tags=True)
            upload["state"] = "importing"
            self.tasks[task["task_id"]]["on_cancel"] = reopen_draft
            return task

    def refresh_icons(self, all_icons=False, *, failed_only=False):
        def work():
            while True:
                with self.lock:
                    scopes = self.icon_scopes
                    self.icon_scopes = set()
                    if self.closed or not scopes:
                        self.icon_future = None
                        return
                for host in self.db.icon_hosts("all" in scopes, failed_only=scopes == {"failed"}):
                    if self.closed:
                        return
                    data, mime = fetch_icon(host)
                    self.db.put_icon(host, data, mime)
                    self.icon_revision += 1
        with self.lock:
            scope = "all" if all_icons else ("failed" if failed_only else "missing")
            self.icon_scopes.add(scope)
            if self.icon_future is None or self.icon_future.done():
                self.icon_future = self.network_pool.submit(work)
            return self.icon_future

