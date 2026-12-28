"""Private, per-library staging area. Only the media subtree is served to the editor."""
import base64
import hashlib
import json
import re
from datetime import datetime
from pathlib import Path

from .. import importer

CAPTURE_FIELDS = ("capture", "capture_site", "capture_id", "work_key", "work_total", "work_positions")


def write_json(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.unlink(missing_ok=True)
    with temporary.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, separators=(",", ":"))
    temporary.replace(path)


def read_json(path):
    if path.is_symlink() or path.stat().st_size > 64 * 1024 * 1024:
        raise ValueError("导入草稿文件无效")
    return json.loads(path.read_text(encoding="utf-8"))


def receipt_time(phone_ms=None):
    """Local library time when a private copy finished being written."""
    now = datetime.now()
    if phone_ms and re.fullmatch(r"[1-9][0-9]{12}", phone_ms):
        # A paired phone may have staged this file long before uploading it.
        now = min(now, datetime.fromtimestamp(int(phone_ms) / 1000))
    return now.isoformat(timespec="milliseconds")


def record_file(upload, path):
    # Append only after the entire file has been received. A killed upload
    # leaves at most one incomplete final line, never a selectable partial file.
    row = [path.relative_to(upload["root"]).as_posix(), upload["digests"][path], upload["received_at"][path]]
    with (upload["root"].parent / "received.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(row, ensure_ascii=False) + "\n")


def save_members(upload):
    root = upload["root"]
    original = upload.get("capture_files", upload["files"])
    kept = set(upload["files"])
    files = [[path.relative_to(root).as_posix(), upload["digests"][path], path in kept,
              path in upload.get("animation_files", ()), upload["received_at"][path]] for path in original]
    data = {"files": files, "incomplete": upload.get("incomplete", False)}
    if upload.get("trace"):
        data["trace"]=upload["trace"]
    if upload.get("transfer"):
        data["transfer"] = upload["transfer"]
    if upload.get("capture"):
        data.update({key: upload[key] for key in CAPTURE_FIELDS})
        data["urls"] = [asset["url"] for asset in upload["assets"]]
        if upload.get("avatar"):
            data["avatar"] = base64.b64encode(upload["avatar"][0]).decode("ascii")
    write_json(root.parent / "members.json", data)


def save_editor(upload, body):
    fields = ("items", "taxonomy", "group_name", "group_mode", "include_existing_ungrouped",
              "subdir", "position", "reviews", "import_tag_versions")
    draft = {key: body[key] for key in fields if key in body}
    for key in ("reviews", "position"):
        if key not in draft and key in upload.get("draft", {}):
            draft[key] = upload["draft"][key]
    write_json(upload["root"].parent / "editor.json", draft)
    upload["draft"] = draft


def load_upload(folder):
    root = folder / ("upload_" + folder.name)
    if root.resolve() != root or not root.is_dir():
        raise ValueError("导入目录无效")
    members = folder / "members.json"
    upload = dict(root=root, files=[], digests={}, received_at={}, state="uploading", pending_capture=True,
                  capture_auto_open=False, restored=True, sealed=True)
    if members.exists():
        data = read_json(members)
        if data.get("trace"):
            upload["trace"]=data["trace"]
        if data.get("transfer"):
            upload.update(transfer=data["transfer"], manual_claim=True, to_desktop=True)
        upload["incomplete"] = data.get("incomplete", False)
    else:
        rows = []
        journal = folder / "received.jsonl"
        if journal.is_symlink() or journal.stat().st_size > 64 * 1024 * 1024:
            raise ValueError("接收记录无效")
        with journal.open("rb") as received:
            for line in received:
                if line.endswith(b"\n"):
                    name, digest, *stamp = json.loads(line)
                    rows.append([name, digest, True, False, *stamp])
        data = {"files": rows}
        upload["incomplete"] = True
    if len(data["files"]) > 20000:
        raise ValueError("导入成员过多")
    for name, digest, keep, animation, *stamp in data["files"]:
        path = root / name
        if (not name or path.resolve() != path or not path.is_relative_to(root)
                or path.relative_to(root).as_posix() != name or ":" in name
                or not re.fullmatch("[a-f0-9]{64}", digest) or path in upload["digests"]):
            raise ValueError("导入成员无效")
        if keep and not path.is_file():
            raise ValueError("待导入文件缺失")
        if stamp:
            if len(stamp) != 1 or datetime.fromisoformat(stamp[0]).isoformat(timespec="milliseconds") != stamp[0]:
                raise ValueError("导入接收时间无效")
            received_at = stamp[0]
        else:
            # Older drafts were streamed into fresh private files. Their write
            # time is independent of the original file's dates and editor saves.
            staged = path if keep else folder / "staging"
            received_at = datetime.fromtimestamp(staged.stat().st_mtime).isoformat(timespec="milliseconds")
        upload["received_at"][path] = received_at
        upload["digests"][path] = digest
        if keep:
            upload["files"].append(path)
        if animation:
            upload.setdefault("animation_files", set()).add(path)
    if data.get("capture"):
        upload.update({key: data[key] for key in CAPTURE_FIELDS})
        upload["assets"] = [dict(url=url) for url in data["urls"]]
        upload["capture_files"] = tuple(upload["digests"])
        if data.get("avatar"):
            upload["avatar"] = (base64.b64decode(data["avatar"], validate=True), "image/png")
    else:
        upload["files"] = [p for p in upload["files"] if importer.media_type_for(p) != "other"]
    if (folder / "editor.json").exists():
        draft = read_json(folder / "editor.json")
        # A removal can commit just before the browser resaves its edits.
        retained = {p.relative_to(root).as_posix() for p in upload["files"]}
        draft["items"] = [row for row in draft["items"] if row["file"] in retained]
        upload["draft"] = draft
    if (folder / "progress.json").exists():
        marker = read_json(folder / "progress.json")
        if not re.fullmatch("[0-9a-f]{32}", marker["batch_id"]):
            raise ValueError("导入批次编号无效")
        upload["resume"] = marker
    return upload


class ImportDrafts:
    def __init__(self, database_path, mode):
        self.base = database_path.with_name("." + database_path.name + ".imports-" + mode)
        self.base = self.base.parent.resolve() / self.base.name
        if self.base.resolve() != self.base:
            raise ValueError("导入草稿目录无效")

    def create(self, uid):
        root = self.base / uid / ("upload_" + uid)
        root.mkdir(parents=True)
        (root.parent / "staging").touch()
        return root

    def restore(self, service, limit):
        if not self.base.is_dir():
            return
        folders = []
        for folder in self.base.iterdir():
            if not re.fullmatch("[0-9a-f]{32}", folder.name):
                continue
            try:
                if folder.resolve() == folder and (folder / "staging").is_file():
                    folders.append(((folder / "staging").stat().st_mtime_ns, folder))
            except (OSError, RuntimeError) as exc:
                service.diagnostics.event("import.restore_failed", "WARNING", error=str(exc))
        for _, folder in sorted(folders):
            if len(service.uploads) >= limit:
                break
            try:
                if ((folder / "retired").exists() or
                        not any((folder / f).exists() for f in ("members.json", "received.jsonl"))):
                    service.retired_upload_dirs.add(folder)
                    continue
                upload = load_upload(folder)
                if upload["files"]:
                    service.uploads[folder.name] = upload
                else:
                    service.retired_upload_dirs.add(folder)
            except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError) as exc:
                service.diagnostics.event("import.restore_failed", "WARNING", error=str(exc))
        service._clean_retired_uploads()


def fingerprint(snapshot):
    return hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()


def mark_progress(upload, batch_id, previous=None):
    # Never persist absolute retry paths. A running marker also covers a kill
    # between a committed media INSERT and the end of the import loop.
    marker = {"batch_id": batch_id}
    if previous:
        result, snapshot = previous
        marker.update(imported=result["imported"], expected=fingerprint(snapshot))
    write_json(upload["root"].parent / "progress.json", marker)
    return marker


def resume_progress(db, upload, files):
    marker = upload["resume"]
    batch = marker["batch_id"]
    known = marker.get("imported", [])
    members = db.import_batch_members(batch)
    snapshot = db.annotation_snapshot([m["id"] for m in members])
    conflict = ValueError("此前导入的媒体已变化。请保留库内修改，丢弃草稿后重新整理。")
    if any(row["group_id"] for row in members):
        raise conflict
    if "expected" in marker and (not set(known).issubset(snapshot)
            or fingerprint({mid: snapshot[mid] for mid in known}) != marker["expected"]):
        raise conflict
    by_digest = {m["sha256"]: m["id"] for m in members}
    result = dict(batch_id=batch, imported=[], duplicates=[], fallback=[], failed=[],
                  file_ids={}, retry_files=[], total=len(files), cancelled=False)
    known = set(known)
    for path in files:
        mid = by_digest.pop(upload["digests"][Path(path)], None)
        if mid is None:
            result["retry_files"].append(path)
            continue
        # After a hard kill, only take ownership of still untouched new rows.
        if mid not in known and (snapshot[mid]["original_name"] != Path(path).name
                or snapshot[mid]["source_context"] not in ("{}", "", None)
                or any(v for k, v in snapshot[mid].items() if k not in ("original_name", "source_context"))):
            raise conflict
        result["file_ids"][path] = mid
        result["imported"].append(mid)
    if by_digest:
        raise conflict
    return result, snapshot
