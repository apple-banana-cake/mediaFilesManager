"""配置包导出/导入：包含数据库、设置与可选缩略图，不含媒体文件。"""

import datetime
import json
import os
import shutil
import sqlite3
import stat
import tempfile
import zipfile
from pathlib import Path

from . import group_files, media_storage, paths, settings
from .importer import thumbnail_path

FORMAT_VERSION = 1
MANIFEST_NAME = "manifest.json"
DB_NAME = "library.db"
SETTINGS_NAME = "settings.json"
THUMBS_PREFIX = "thumbs/"


def _retain_local_encodings(database, candidate):
    """An older snapshot can describe a PNG that is now stored as a WebP."""
    for stored in database.converted_media():
        if not stored["sha256"] or stored["converted_ext"] not in (None, ".webp", ".avif"):
            continue
        old = candidate.get_media_by_sha256(stored["sha256"])
        if not old or old["sha256"] != stored["sha256"] or old["lossy_sha256"]:
            continue
        changed_path = old["rel_path"] != stored["rel_path"]
        try:
            if changed_path and (os.path.lexists(group_files.media_path(old["rel_path"])) or
                                 candidate.get_media_by_rel_path(stored["rel_path"])):
                continue
            current, info = media_storage.library_file(paths.from_rel(stored["rel_path"]))
            if info.st_size != stored["lossy_size"] or paths.sha256_prefix(current, 64) != stored["lossy_sha256"]:
                continue
        except (ValueError, OSError, RuntimeError):
            continue
        if candidate.prepare_lossy_replace(old["id"], old["rel_path"], stored["sha256"], stored["file_size"],
                                           stored["lossy_sha256"], stored["lossy_size"], stored["converted_ext"]):
            candidate.finish_lossy_replace(old["id"], stored["lossy_sha256"], True,
                                           stored["rel_path"] if changed_path else None)


def _timestamp() -> str:
    return datetime.datetime.now().strftime("%Y%m%d%H%M%S%f")


def _safe_extract(zf: zipfile.ZipFile, dest: Path) -> None:
    dest = dest.resolve()
    for member in zf.infolist():
        target = (dest / member.filename).resolve()
        try:
            target.relative_to(dest)
        except ValueError:
            raise ValueError("配置包包含非法路径，已中止导入") from None
        zf.extract(member, dest)


def _validate_sqlite(db_path: Path) -> None:
    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute("PRAGMA integrity_check").fetchone()
        if not row or row[0] != "ok":
            raise ValueError("配置包内的数据库文件损坏")
        tables = {
            r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        if "media" not in tables:
            raise ValueError("配置包内的数据库缺少 media 表")
        required = {
            "media": {"id", "file_name", "rel_path", "original_name",
                      "media_type", "file_size", "width", "height",
                      "duration", "phash", "imported_at", "missing"},
            "category": {"id", "name"},
            "tag": {"id", "name", "category_id"},
            "media_tag": {"media_id", "tag_id"},
        }
        for table, columns in required.items():
            actual = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
            if not columns <= actual:
                raise ValueError(f"配置包内的数据库缺少必要表或字段：{table}")
    except sqlite3.DatabaseError as exc:
        raise ValueError(f"配置包内的数据库无效：{exc}") from exc
    finally:
        conn.close()


def inspect_config(zip_path) -> dict:
    """读取配置包 manifest，返回信息字典；非法包抛出 ValueError。"""
    zip_path = Path(zip_path)
    if not zip_path.exists():
        raise ValueError("文件不存在")
    try:
        with zipfile.ZipFile(zip_path) as zf:
            names = set(zf.namelist())
            if DB_NAME not in names:
                raise ValueError("不是有效的配置包：缺少 library.db")
            manifest = {}
            if MANIFEST_NAME in names:
                try:
                    manifest = json.loads(
                        zf.read(MANIFEST_NAME).decode("utf-8")
                    )
                except (ValueError, UnicodeDecodeError):
                    manifest = {}
            if not isinstance(manifest, dict):
                raise ValueError("配置包清单必须是 JSON 对象")
            with zf.open(DB_NAME) as database_file:
                if database_file.read(16) != b"SQLite format 3\x00":
                    raise ValueError("配置包内的 library.db 不是有效的 SQLite 数据库")
            manifest["has_thumbs"] = any(
                name.startswith(THUMBS_PREFIX) and name.endswith(".jpg")
                for name in names
            )
            manifest["has_settings"] = SETTINGS_NAME in names
            return manifest
    except zipfile.BadZipFile as exc:
        raise ValueError(f"不是有效的 ZIP 文件：{exc}") from exc


def export_config(database, zip_path, include_thumbs=True,
                  progress_cb=None) -> dict:
    """导出配置包。progress_cb(done, total, label)。"""
    zip_path = Path(zip_path)
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="mfm_export_"))
    try:
        snapshot = tmp / DB_NAME
        database.snapshot_to(snapshot)

        settings_snapshot = tmp / SETTINGS_NAME
        portable_settings = {**settings.load(), **settings.SAFE_ENCODING}
        settings_snapshot.write_text(json.dumps(portable_settings, ensure_ascii=False, indent=2), encoding="utf-8")

        stats = database.export_stats()
        thumb_files = []
        if include_thumbs and paths.THUMBS_DIR.exists():
            media_ids = database.list_media_ids()
            for thumb in paths.THUMBS_DIR.glob("*.jpg"):
                try:
                    if int(thumb.stem) in media_ids:
                        thumb_files.append(thumb)
                except ValueError:
                    continue

        manifest = {
            "app": "mediaFilesManager",
            "format": FORMAT_VERSION,
            "exported_at": datetime.datetime.now().isoformat(
                timespec="seconds"
            ),
            "media_count": stats["media"],
            "missing_count": stats["missing"],
            "tag_count": stats["tags"],
            "category_count": stats["categories"],
            "author_count": stats.get("authors", 0),
            "include_thumbs": bool(include_thumbs),
            "thumbs_count": len(thumb_files),
        }

        total = 3 + len(thumb_files)
        done = 0

        def report(label):
            nonlocal done
            done += 1
            if progress_cb:
                progress_cb(done, total, label)

        if progress_cb:
            progress_cb(0, total, "正在创建数据库快照")
        tmp_zip = zip_path.parent / (zip_path.name + ".tmp")
        try:
            with zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.write(snapshot, DB_NAME)
                report("正在写入数据库")
                zf.write(settings_snapshot, SETTINGS_NAME)
                report("正在写入设置")
                for thumb in thumb_files:
                    zf.write(thumb, THUMBS_PREFIX + thumb.name)
                    report(f"正在写入缩略图 {thumb.name}")
                zf.writestr(
                    MANIFEST_NAME,
                    json.dumps(manifest, ensure_ascii=False, indent=2),
                )
                report("正在写入清单")
            tmp_zip.replace(zip_path)
        finally:
            tmp_zip.unlink(missing_ok=True)
        return {"path": str(zip_path), **manifest}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _replace_file(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    # Stage on the same filesystem so a failed copy cannot truncate the target.
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as handle:
        staged = Path(handle.name)
    try:
        shutil.copy2(source, staged)
        staged.replace(target)
    finally:
        staged.unlink(missing_ok=True)


def import_config_replace(database, zip_path, progress_cb=None) -> dict:
    """覆盖导入：替换当前数据库与设置，并恢复缩略图（自动备份旧文件）。"""
    zip_path = Path(zip_path)
    inspect_config(zip_path)
    tmp = Path(tempfile.mkdtemp(prefix="mfm_import_"))
    try:
        with zipfile.ZipFile(zip_path) as zf:
            _safe_extract(zf, tmp)
        source_db = tmp / DB_NAME
        _validate_sqlite(source_db)

        if progress_cb:
            progress_cb(0, 3, "正在备份当前配置")
        stamp = _timestamp()
        target_db = database.path
        backup_db = Path(f"{target_db}.bak.{stamp}")
        backup_settings = Path(f"{paths.SETTINGS_PATH}.bak.{stamp}")
        backup_thumbs = paths.THUMBS_DIR.with_name(f"{paths.THUMBS_DIR.name}.bak.{stamp}")
        settings_existed = paths.SETTINGS_PATH.exists()
        thumbs_existed = paths.THUMBS_DIR.exists()
        # Migrate/validate the candidate before touching the live configuration.
        from .db import Database
        candidate = Database(source_db)
        try:
            _retain_local_encodings(database, candidate)
        finally:
            candidate.close()
        previous_folders = database.registered_group_folders()
        database.snapshot_to(backup_db)
        if settings_existed:
            shutil.copy2(paths.SETTINGS_PATH, backup_settings)
        if thumbs_existed:
            shutil.copytree(paths.THUMBS_DIR, backup_thumbs)
        database.close()
        try:
            for suffix in ("-wal", "-shm"):
                Path(f"{target_db}{suffix}").unlink(missing_ok=True)
            if progress_cb:
                progress_cb(1, 3, "正在替换数据库")
            _replace_file(source_db, target_db)
            settings_source = tmp / SETTINGS_NAME
            if settings_source.exists():
                loaded = json.loads(settings_source.read_text(encoding="utf-8"))
                if not isinstance(loaded, dict):
                    raise ValueError("设置文件必须是 JSON 对象")
                # Consent belongs to the active library, never to an imported ZIP.
                settings.save({**loaded, **settings.SAFE_ENCODING})
            else:
                settings.update(settings.SAFE_ENCODING)
            if progress_cb:
                progress_cb(2, 3, "正在恢复缩略图")
            shutil.rmtree(paths.THUMBS_DIR, ignore_errors=True)
            paths.THUMBS_DIR.mkdir(parents=True, exist_ok=True)
            for thumb in (tmp / "thumbs").glob("*.jpg"):
                shutil.copy2(thumb, paths.THUMBS_DIR / thumb.name)
            database.reopen()
        except Exception:
            database.close()
            for suffix in ("-wal", "-shm"):
                Path(f"{target_db}{suffix}").unlink(missing_ok=True)
            shutil.copy2(backup_db, target_db)
            if settings_existed:
                shutil.copy2(backup_settings, paths.SETTINGS_PATH)
            else:
                paths.SETTINGS_PATH.unlink(missing_ok=True)
            shutil.rmtree(paths.THUMBS_DIR, ignore_errors=True)
            if thumbs_existed:
                shutil.copytree(backup_thumbs, paths.THUMBS_DIR)
            else:
                paths.THUMBS_DIR.mkdir(parents=True, exist_ok=True)
            settings.load(force=True)
            raise
        finally:
            database.reopen()
        scan = database.scan_media_files(previous_folders=previous_folders)
        if progress_cb:
            progress_cb(3, 3, "导入完成")
        return {
            "mode": "replace",
            "backup": f"{target_db.name}.bak.{stamp}",
            "missing": scan["missing"],
            "restored": scan["restored"],
            **{key: scan[key] for key in ('folder_pending', 'group_message') if key in scan},
            "thumbs": len(list(paths.THUMBS_DIR.glob("*.jpg"))),
        }
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def import_config_merge(database, zip_path, progress_cb=None) -> dict:
    """合并导入：把配置包中的媒体记录、标签与缩略图并入当前库（不改设置）。"""
    zip_path = Path(zip_path)
    inspect_config(zip_path)
    tmp = Path(tempfile.mkdtemp(prefix="mfm_import_"))
    try:
        with zipfile.ZipFile(zip_path) as zf:
            _safe_extract(zf, tmp)
        source_db = tmp / DB_NAME
        _validate_sqlite(source_db)

        conn = sqlite3.connect(str(source_db))
        conn.row_factory = sqlite3.Row
        try:
            categories = conn.execute("SELECT * FROM category").fetchall()
            tags = conn.execute("SELECT * FROM tag").fetchall()
            medias = [dict(r) for r in conn.execute("SELECT * FROM media")]
            links = conn.execute("SELECT * FROM media_tag").fetchall()
            try:
                groups = conn.execute("SELECT * FROM media_group ORDER BY group_id, position, media_id").fetchall()
            except sqlite3.OperationalError:
                groups = []
            try:
                authors = conn.execute("SELECT * FROM author").fetchall()
            except sqlite3.OperationalError:
                authors = []
            try:
                media_authors = conn.execute(
                    "SELECT * FROM media_author"
                ).fetchall()
            except sqlite3.OperationalError:
                media_authors = []
            try:
                platform_links = conn.execute(
                    "SELECT ap.author_id, p.name FROM author_platform ap "
                    "JOIN platform p ON p.id = ap.platform_id"
                ).fetchall()
            except sqlite3.OperationalError:
                platform_links = []
            def optional_table(name):
                try:
                    return [dict(r) for r in conn.execute(f"SELECT * FROM {name}")]
                except sqlite3.OperationalError:
                    return []
            source_platforms = optional_table("platform")
            source_batches = optional_table("import_batch")
            boards = optional_table("inspiration_board")
            marks = optional_table("video_mark")
            later = optional_table("organize_later")
            histories = optional_table("tool_history")
            origins = optional_table("tool_origin")
            versions = optional_table("image_version")
            different = optional_table("different_image")
            source_folders = {row['group_id']: (row['name'], bool(row.get('nested', 0)), row.get('label'))
                              for row in optional_table('group_folder')}
            source_collections = optional_table("smart_collection")
            source_tag_aliases = optional_table("tag_alias")
            source_author_aliases = optional_table("author_alias")
            from .searcher import SearchSpec
            from dataclasses import asdict
            for collection in source_collections:
                collection["parsed"] = asdict(SearchSpec.from_dict(json.loads(collection["spec"])))
        finally:
            conn.close()

        total = len(medias) + 2
        done = 0

        def report(label):
            nonlocal done
            done += 1
            if progress_cb:
                progress_cb(done, total, label)

        # Reject conflicting identities before writing even the taxonomy.
        known_paths = {os.path.normcase(p): p for p in database.all_rel_paths()}
        fingerprints = {}
        for media in medias:
            key = os.path.normcase(media["rel_path"])
            media["rel_path"] = known_paths.setdefault(key, media["rel_path"])
            if key not in fingerprints:
                current = database.find_merge_media(media)
                fingerprints[key] = current["sha256"] if current else None
            digest = media.get("sha256")
            if fingerprints[key] and digest and fingerprints[key].lower() != digest.lower():
                raise ValueError(f"同一路径的媒体内容不同，已取消合并：{media['rel_path']}")
            if digest:
                fingerprints[key] = digest

        category_map = {}
        for category in categories:
            category_id = database.get_or_create_category(category["name"])
            category_map[category["id"]] = category_id
            if "color" in category.keys() and category["color"]:
                database.set_category_color(category_id, category["color"])
        tag_map = {}
        for tag in tags:
            category_id = category_map.get(tag["category_id"])
            tag_map[tag["id"]] = database.get_or_create_tag(
                tag["name"], category_id
            )
        tag_map = database.merge_tag_aliases(source_tag_aliases, tag_map)
        platform_map = {row["id"]: database.get_or_create_platform(row["name"]) for row in source_platforms}
        database.merge_import_batches(source_batches)
        author_map = {}
        platforms_by_author = {}
        for link in platform_links:
            platforms_by_author.setdefault(link["author_id"], []).append(link["name"])
        for author in authors:
            existing = database.find_author(author["name"])
            author_map[author["id"]] = (
                existing["id"] if existing
                else database.add_author(author["name"])
            )
            target_author = database.get_author(author_map[author["id"]])
            introduction = (author["introduction"] if "introduction" in author.keys()
                            and not target_author["introduction"] else None)
            database.set_author_profile(
                target_author["id"], introduction,
                platforms_by_author.get(author["id"], []),
                append=True,
            )
        author_map = database.merge_author_aliases(source_author_aliases, author_map)
        report("正在合并分类与标签")

        media_map = {}
        created = 0
        existing = 0
        for media in medias:
            new_id, is_new = database.merge_media_row(dict(media))
            media_map[media["id"]] = new_id
            if is_new:
                created += 1
            else:
                existing += 1
            report(f"正在合并媒体 {media['original_name']}")

        for link in links:
            media_id = media_map.get(link["media_id"])
            tag_id = tag_map.get(link["tag_id"])
            if media_id and tag_id:
                is_auto = bool(link["auto"]) if "auto" in link.keys() else False
                database.add_tags_to_medias(
                    [media_id], [tag_id], auto=is_auto
                )

        for link in media_authors:
            media_id = media_map.get(link["media_id"])
            author_id = author_map.get(link["author_id"])
            if media_id and author_id:
                is_auto = bool(link["auto"]) if "auto" in link.keys() else False
                database.add_authors_to_medias(
                    [media_id], [author_id], auto=is_auto
                )

        grouped = {}
        for group in groups:
            group_id = media_map.get(group["group_id"])
            media_id = media_map.get(group["media_id"])
            if group_id and media_id:
                grouped.setdefault(group['group_id'], []).append(media_id)
        preserved = sum(database.merge_group_members(media_map[source_id], members, *source_folders.get(source_id, ()))
                        for source_id, members in grouped.items())

        for media in medias:
            if "cover_media_id" not in media.keys():
                continue
            cover_src = media["cover_media_id"]
            target = media_map.get(media["id"])
            if not target or not cover_src:
                continue
            cover_target = media_map.get(cover_src)
            if cover_target:
                hidden = bool(media["cover_hidden"]) \
                    if "cover_hidden" in media.keys() else False
                database.set_media_cover_ref(target, cover_target, hidden)

        database.merge_web_metadata(source_db,media_map,author_map)
        for board in boards[:40]:
            try:
                cards=[]
                for item in json.loads(board["cards"]):
                    if item.get("type")=="media":
                        if item.get("id") not in media_map:
                            continue
                        item["id"]=media_map[item["id"]]
                    cards.append(item)
                database.edit_board(dict(name=board["name"],cards=cards))
            except (ValueError,TypeError,AttributeError,RecursionError):
                continue  # Same-name local boards take precedence.
        for mark in marks:
            if target:=media_map.get(mark["media_id"]):
                try:
                    database.edit_video_mark({**mark,"id":None,"media_id":target,"delete":False})
                except ValueError:
                    continue  # Preserve a local entry at the same time.
        queued = [media_map[row["media_id"]] for row in later if row["media_id"] in media_map]
        for start in range(0,len(queued),60):
            database.queue_media(queued[start:start+60])
        mapped_origins = {}
        for row in origins:
            if row["source_id"] in media_map:
                mapped_origins.setdefault(row["result_id"],[]).append(media_map[row["source_id"]])
        for row in histories:
            target = media_map.get(row["media_id"])
            if target and not database.media_history(target)["steps"]:
                database.record_output(target,str(row["steps"]),mapped_origins.get(row["media_id"],[]))
        families = {}
        for row in versions:
            mid = media_map.get(row["media_id"])
            if mid:
                families.setdefault(row["family"], []).append((not row["preferred"], mid))
        for family in families.values():
            members = list(dict.fromkeys(mid for _, mid in sorted(family)))
            if 2 <= len(members) <= 60 and not any(database.version_members(mid) for mid in members):
                try:
                    database.edit_image_versions("join", members, members[0])
                except ValueError:
                    continue  # Keep conflicting local decisions.
        for pair in different:
            members = [media_map.get(pair[k]) for k in ("first_id", "second_id")]
            if all(members) and len(set(members)) == 2 and members[1] not in database.version_members(members[0]):
                database.edit_image_versions("ignore", members)

        for author in authors:
            if "cover_media_id" not in author.keys():
                continue
            cover_src = author["cover_media_id"]
            target = author_map.get(author["id"])
            if not target or not cover_src:
                continue
            cover_target = media_map.get(cover_src)
            if cover_target and not database.get_author(target)['cover_media_id']:
                database.set_author_cover(target, cover_target)

        existing_collections = {r["name"] for r in database.list_collections()}
        for collection in source_collections:
            if collection["name"] in existing_collections:
                continue
            spec = collection["parsed"]
            for key in ("tag_ids", "exclude_tag_ids"):
                spec[key] = [tag_map.get(tid, -1) for tid in spec[key]]
            if spec["author_id"] is not None:
                spec["author_id"] = author_map.get(spec["author_id"], -1)
            if spec["platform_id"] is not None:
                spec["platform_id"] = platform_map.get(spec["platform_id"], -1)
            database.save_collection(collection["name"], spec)
            existing_collections.add(collection["name"])

        copied_thumbs = 0
        with zipfile.ZipFile(zip_path) as zf:
            names = set(zf.namelist())
            for source_id, target_id in media_map.items():
                member = f"{THUMBS_PREFIX}{source_id}.jpg"
                if member not in names:
                    continue
                target = thumbnail_path(target_id)
                if target.exists():
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(member) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                copied_thumbs += 1

        scan = database.scan_media_files()
        if preserved:
            scan['group_message'] = (scan.get('group_message') or '配置已合并') + f'；{preserved} 项媒体保留原有组归属。'
        return {
            "mode": "merge",
            "media_created": created,
            "media_existing": existing,
            "tags": len(tag_map),
            "authors": len(author_map),
            "thumbs_copied": copied_thumbs,
            **{key: scan[key] for key in ('folder_pending', 'group_message') if key in scan},
            "missing": scan["missing"],
            "restored": scan["restored"],
        }
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def thumbnail_state(path):
    """Check a thumbnail by metadata only. Never write through a link or a directory."""
    try:
        info = path.stat(follow_symlinks=False)
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "blocked"
    if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return "blocked"
    return "ready" if info.st_size else "missing"


def missing_thumbnail_count(database):
    """Inspect directory entries in batches. Settings never decode or open an original."""
    total = database.thumbnail_candidate_count()
    if not total:
        return 0
    present = 0
    batch = []
    try:
        with os.scandir(paths.THUMBS_DIR) as entries:
            for entry in entries:
                stem, dot, ext = entry.name.rpartition(".")
                if not dot or os.path.normcase(ext) != "jpg" or not stem.isascii() or not stem.isdecimal():
                    continue
                if stem.startswith("0") or len(stem) > 19 or int(stem) >= 2**63 or thumbnail_state(entry) != "ready":
                    continue
                batch.append(int(stem))
                if len(batch) == 256:
                    present += database.thumbnail_candidate_count(batch)
                    batch.clear()
    except FileNotFoundError:
        return total
    except OSError:
        return None
    if batch:
        present += database.thumbnail_candidate_count(batch)
    return max(0, total - present)


def rebuild_missing_thumbs(database, progress_cb=None,
                           cancel_event=None) -> dict:
    """为缺少缩略图的现有媒体重新生成缩略图。"""
    from .importer import generate_thumbnail, thumbnail_path

    total = missing_thumbnail_count(database)
    done = failed = 0
    # Group covers depend on member thumbnails, including ones rebuilt in this run.
    for groups in (False, True):
        after_id = 0
        while rows := database.thumbnail_candidates(after_id, groups):
            for row in rows:
                if cancel_event is not None and cancel_event.is_set():
                    return {"total": total, "done": done, "failed": failed}
                after_id = row["id"]
                target = thumbnail_path(after_id)
                state = thumbnail_state(target)
                if state == "ready":
                    continue
                if state == "missing":
                    try:
                        if row["cover_media_id"]:
                            database.refresh_media_cover(after_id)
                        elif groups:
                            database.refresh_group_cover(after_id)
                        else:
                            source = paths.from_rel(row["rel_path"]).resolve()
                            if source.is_relative_to(paths.MEDIA_DIR.resolve()) and source.is_file():
                                generate_thumbnail(source, row["media_type"], after_id)
                    except (OSError, RuntimeError, ValueError):
                        # Other eligible media can still be repaired.
                        pass
                done += 1
                if thumbnail_state(target) != "ready":
                    failed += 1
                if progress_cb:
                    progress_cb(done, total or done, row["original_name"])
    return {"total": done, "done": done, "failed": failed}
