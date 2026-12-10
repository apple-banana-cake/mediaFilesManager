"""Group membership and the physical library agree, using disposable originals."""

import hashlib
import os
import sqlite3
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from PIL import Image

import test_support
from src import group_files, paths
from src.config_io import export_config, import_config_merge, import_config_replace
from src.db import Database
from src.exporter import export_media_zip
from src.importer import import_files
from src.recovery import remove_to_archive


class GroupFolderTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        data = self.root / 'data'
        self.enterContext(patch.multiple(paths, DATA_DIR=data, MEDIA_DIR=data / 'media',
                                       THUMBS_DIR=data / 'thumbs', DB_PATH=data / 'library.db'))
        paths.MEDIA_DIR.mkdir(parents=True)
        paths.THUMBS_DIR.mkdir()
        self.db = Database()
        self.addCleanup(self.db.close)

    def media(self, relative, content, media_type='other'):
        path = paths.MEDIA_DIR / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return self.db.insert_media(path.name, paths.to_rel(path), path.name, media_type,
                                    file_size=len(content), sha256=hashlib.sha256(content).hexdigest())

    def stored(self, media_id):
        return paths.from_rel(self.db.get_media(media_id)['rel_path'])

    def test_empty_titles_keep_folder_members_zip_and_merged_config(self):
        first = self.media("one/photo.txt", b"first")
        second = self.media("two/photo.txt", b"second")
        group = self.db.create_group("Collection", [first, second])
        originals = [self.stored(mid) for mid in (first, second)]
        self.db.save_editor([dict(id=mid, alias="", original_name="") for mid in (group, first, second)])
        self.assertEqual(self.db.group_folder_name(group), "Collection")
        self.assertEqual(self.db.get_group_media_ids(group), [first, second])
        archive = self.root / "untitled.zip"
        export_media_zip(self.db, [], archive)
        with zipfile.ZipFile(archive) as stream:
            for mid, original in zip((first, second), originals):
                self.assertEqual(self.stored(mid), original)
                self.assertEqual(stream.read("组/Collection/" + original.name), original.read_bytes())
        config = self.root / "untitled-config.zip"
        export_config(self.db, config)
        with closing(Database(self.root / "merged.db")) as merged:
            import_config_merge(merged, config)
            restored = merged.get_media_by_rel_path(self.db.get_media(group)["rel_path"])
            self.assertEqual(restored["original_name"], "")
            self.assertEqual(merged.group_folder_name(restored["id"]), "Collection")
            members = merged.get_group_media_ids(restored["id"])
            self.assertEqual([paths.from_rel(merged.get_media(mid)["rel_path"]) for mid in members], originals)

    def test_new_visual_import_uses_type_even_with_subdirectories_and_duplicate_animation(self):
        static = self.root / 'view.png'
        animated = self.root / 'view.webp'
        cover = Image.new('RGB', (12, 12), 'blue')
        cover.save(static)
        cover.save(animated, save_all=True, append_images=[Image.new('RGB', cover.size, 'green')], duration=80)
        records = import_files(self.db, [static, animated])['imported']
        self.assertEqual([self.stored(mid).parent for mid in records],
                         [paths.MEDIA_DIR / 'image', paths.MEDIA_DIR / 'animation'])
        self.assertEqual([self.stored(mid).read_bytes() for mid in records], [static.read_bytes(), animated.read_bytes()])
        clip = self.media('video/旅行/clip.mp4', b'synthetic MP4', 'video')
        copy = self.root / 'copy.mp4'
        copy.write_bytes(self.stored(clip).read_bytes())
        result = import_files(self.db, [copy], animation_files=[copy])
        self.assertEqual(result['duplicates'], [clip])
        self.assertEqual(self.stored(clip), paths.MEDIA_DIR / 'animation/旅行/clip.mp4')
        custom = self.root / 'fresh.gif'
        cover.save(custom)
        mid, = import_files(self.db, [custom], target_subdir='animation/旅行')['imported']
        self.assertEqual(self.stored(mid).parent, paths.MEDIA_DIR / 'animation/旅行')
        group = self.db.create_group('旅行相册', [mid, records[0]])
        self.db.scan_media_files()
        self.assertEqual(import_files(self.db, [custom])['duplicates'], [mid])
        self.assertEqual(self.stored(mid).parent, paths.MEDIA_DIR / '组/旅行相册')
        self.db.delete_group(group)
        self.assertEqual(self.stored(mid).parent, paths.MEDIA_DIR / 'animation/旅行')
        self.assertEqual(self.stored(records[0]).parent, paths.MEDIA_DIR / 'image')

    def test_audio_video_import_and_release_keep_custom_subdirectories(self):
        for kind, name in [('audio', '录音.wav'), ('video', '短片.mp4')]:
            for subdir in ('', '旅行', f'{kind}/现场'):
                with self.subTest(kind=kind, subdir=subdir):
                    source = self.root / name
                    source.write_bytes(f'{kind}/{subdir}'.encode())
                    mid, = import_files(self.db, [source], target_subdir=subdir)['imported']
                    stored = self.stored(mid)
                    self.assertEqual(stored.parent, paths.MEDIA_DIR / kind / subdir.removeprefix(kind + '/'))
                    self.assertEqual(stored.read_bytes(), source.read_bytes())
                    group = self.db.create_group('现场', [mid])
                    self.assertEqual(self.stored(mid).parent, paths.MEDIA_DIR / '组/现场')
                    self.assertFalse(stored.exists())
                    self.assertEqual(import_files(self.db, [source])['duplicates'], [mid])
                    self.assertEqual(self.db.get_media(mid)['group_id'], group)
                    self.db.delete_group(group)
                    self.assertEqual(self.stored(mid), stored)
                    self.assertEqual(stored.read_bytes(), source.read_bytes())

    def test_legacy_audio_video_scan_merge_and_zip(self):
        song = self.media('旅行/song.wav', b'song', 'audio')
        video_path = paths.MEDIA_DIR / 'clip.mp4'
        video_path.write_bytes(b'clip')
        clip = self.db.insert_media('clip.mp4', 'media/clip.mp4', 'clip.mp4', 'video', 4)
        member = self.media('other.mp4', b'grouped clip', 'video')
        group = self.db.create_group('现场', [member])
        occupied = paths.MEDIA_DIR / 'video/clip.mp4'
        occupied.parent.mkdir()
        occupied.write_bytes(b'keep')
        backup = self.root / 'legacy.zip'
        export_config(self.db, backup)

        self.db.scan_media_files()
        self.assertEqual(self.stored(song), paths.MEDIA_DIR / 'audio/旅行/song.wav')
        self.assertEqual(self.stored(clip), paths.MEDIA_DIR / 'video/clip (2).mp4')
        self.assertFalse(video_path.exists())
        self.assertFalse((paths.MEDIA_DIR / '旅行/song.wav').exists())
        self.assertEqual(self.stored(member), paths.MEDIA_DIR / '组/现场/other.mp4')
        self.assertEqual(import_config_merge(self.db, backup)['media_created'], 0)
        self.assertEqual(occupied.read_bytes(), b'keep')
        archive = self.root / 'files.zip'
        export_media_zip(self.db, [], archive)
        with zipfile.ZipFile(archive) as bundle:
            self.assertCountEqual(bundle.namelist(), ['audio/song.wav', 'video/clip.mp4', '组/现场/other.mp4'])
            self.assertEqual(bundle.read('video/clip.mp4'), b'clip')
        self.db.remove_from_group(group, [member])
        self.assertEqual(self.stored(member), paths.MEDIA_DIR / 'video/other.mp4')

    def test_visual_migration_collision_old_backup_missing_file_and_release(self):
        photo = self.media('旅行/p.png', b'legacy static', 'image')
        animated = self.media('p.gif', b'legacy animation', 'animation')
        grouped = self.media('g.gif', b'member', 'animation')
        group = self.db.create_group('Keep', [grouped])
        missing = self.media('later.png', b'missing', 'image')
        self.stored(missing).unlink()
        existing = paths.MEDIA_DIR / 'image/旅行/p.png'
        existing.parent.mkdir(parents=True)
        existing.write_bytes(b'never overwrite')
        unknown = paths.MEDIA_DIR / 'loose.png'
        unknown.write_bytes(b'untracked')
        config = self.root / 'old-paths.zip'
        export_config(self.db, config)
        self.db.scan_media_files()
        self.assertEqual(self.stored(photo), paths.MEDIA_DIR / 'image/旅行/p (2).png')
        self.assertEqual(self.stored(animated), paths.MEDIA_DIR / 'animation/p.gif')
        self.assertEqual(self.stored(grouped), paths.MEDIA_DIR / '组/Keep/g.gif')
        self.assertEqual(existing.read_bytes(), b'never overwrite')
        self.assertTrue(unknown.is_file())
        self.assertTrue(self.db.get_media(missing)['missing'])
        self.stored(missing).write_bytes(b'missing')
        self.assertEqual(import_config_merge(self.db, config)['media_created'], 0)
        self.assertEqual(self.stored(missing), paths.MEDIA_DIR / 'image/later.png')
        archive = self.root / 'files.zip'
        export_media_zip(self.db, [], archive)
        with zipfile.ZipFile(archive) as bundle:
            self.assertEqual(bundle.read('image/p.png'), b'legacy static')
            self.assertEqual(bundle.read('animation/p.gif'), b'legacy animation')
            self.assertEqual(bundle.read('组/Keep/g.gif'), b'member')
        self.db.remove_from_group(group, [grouped])
        self.assertEqual(self.stored(grouped), paths.MEDIA_DIR / 'animation/g.gif')

    def test_blocked_visual_folder_keeps_old_path_and_retries(self):
        photo = self.media('held.png', b'held', 'image')
        blocker = paths.MEDIA_DIR / 'image'
        blocker.write_bytes(b'occupied')
        self.assertEqual(self.db.scan_media_files()['folder_pending'], 1)
        self.assertEqual(self.stored(photo), paths.MEDIA_DIR / 'held.png')
        self.assertEqual(blocker.read_bytes(), b'occupied')
        blocker.unlink()
        self.assertNotIn('folder_pending', self.db.scan_media_files())
        self.assertEqual(self.stored(photo), blocker / 'held.png')
        self.assertEqual(self.stored(photo).read_bytes(), b'held')

    def test_pre_fingerprint_backup_and_reimport_after_destination_collision(self):
        source = self.root / 'picture.png'
        Image.new('RGB', (8, 8), 'yellow').save(source)
        content = source.read_bytes()
        name = hashlib.sha256(content).hexdigest()[:16] + '.png'
        (paths.MEDIA_DIR / name).write_bytes(content)
        record = self.db.insert_media(name, 'media/' + name, source.name, 'image', len(content))
        backup = self.root / 'legacy.zip'
        export_config(self.db, backup)
        reserved = paths.MEDIA_DIR / 'image' / name
        reserved.parent.mkdir()
        reserved.write_bytes(b'keep')
        self.db.scan_media_files()
        self.assertNotEqual(reserved, self.stored(record))
        self.assertEqual(self.stored(record).parent, reserved.parent)
        self.assertEqual(import_config_merge(self.db, backup)['media_created'], 0)
        self.assertEqual(import_files(self.db, [source])['duplicates'], [record])
        self.assertEqual(reserved.read_bytes(), b'keep')

    def test_visual_folder_guide_example(self):
        still = self.media('海边.png', b'still', 'image')
        animation = self.media('风车.gif', b'animation', 'animation')
        nested = self.media('旅行/日落.jpg', b'trip', 'image')
        audio = self.media('录音.wav', b'audio', 'audio')
        video = self.media('短片.mp4', b'video', 'video')
        grouped = self.media('封面.jpg', b'cover', 'image')
        grouped_animation = self.media('翻页.gif', b'pages', 'animation')
        self.db.create_group('相册', [grouped, grouped_animation])
        if output := os.environ.get('MFM_VISUAL_GUIDE_DIR'):
            from capture_folder_tree import capture
            capture(Path(output) / 'visualFolders-1.webp')
        self.db.scan_media_files()
        expected = ['image/海边.png', 'animation/风车.gif', 'image/旅行/日落.jpg', 'audio/录音.wav', 'video/短片.mp4',
                    '组/相册/封面.jpg', '组/相册/翻页.gif']
        self.assertEqual([self.stored(mid).relative_to(paths.MEDIA_DIR).as_posix() for mid in
                          (still, animation, nested, audio, video, grouped, grouped_animation)], expected)
        if output:
            capture(Path(output) / 'visualFolders-2.webp')

    def reopen_as_flat_library(self, backup=None):
        updates = []
        for group in self.db.list_groups():
            directory = self.db.group_folder_name(group['id'])
            old_folder = paths.MEDIA_DIR / directory
            old_folder.mkdir(exist_ok=True)
            for member in self.db.get_group_items(group['id']):
                source = self.stored(member['id'])
                target = old_folder / source.name
                source.rename(target)
                updates.append((paths.to_rel(target), member['id']))
            (paths.MEDIA_DIR / '组' / directory).rmdir()
        self.db.close()
        with closing(sqlite3.connect(paths.DB_PATH)) as legacy, legacy:
            legacy.executemany('UPDATE media SET rel_path=? WHERE id=?', updates)
            legacy.execute('ALTER TABLE group_folder DROP COLUMN nested')
        if backup:
            with zipfile.ZipFile(backup, 'w') as archive:
                archive.write(paths.DB_PATH, 'library.db')
        self.db = Database()
        self.addCleanup(self.db.close)

    def test_flat_groups_migrate_without_touching_audio_video_or_untracked_files(self):
        song = self.media('audio/song.txt', b'song')
        clip = self.media('video/clip.txt', b'clip')
        standalone = self.media('video/independent.txt', b'independent')
        group = self.db.create_group('Travel', [clip, song])
        empty = self.db.create_group('Empty', [])
        named_like_container = self.db.create_group('组', [])
        self.reopen_as_flat_library()
        self.assertEqual(self.db.group_folder_relative(group), 'media/Travel')
        self.assertTrue(self.db.is_group_directory('Travel'))
        note = paths.MEDIA_DIR / 'Travel/notes.txt'
        note.write_bytes(b'untracked')
        occupied = paths.MEDIA_DIR / '组/Travel/keep.txt'
        occupied.parent.mkdir()
        occupied.write_bytes(b'keep')
        self.assertNotIn('folder_pending', self.db.scan_media_files())
        destination = paths.MEDIA_DIR / '组/Travel (2)'
        self.assertEqual([self.stored(clip), self.stored(song)], [destination / 'clip.txt', destination / 'song.txt'])
        self.assertEqual(self.db.group_folder_relative(empty), 'media/组/Empty')
        self.assertFalse((paths.MEDIA_DIR / 'Empty').exists())
        self.assertTrue((paths.MEDIA_DIR / '组/Empty').is_dir())
        self.assertEqual(self.db.group_folder_relative(named_like_container), 'media/组/组')
        self.assertFalse(self.db.is_group_directory('Travel'))
        self.assertTrue(self.db.is_group_directory('组'))
        self.assertEqual(self.db.get_group_media_ids(group), [clip, song])
        self.assertEqual(note.read_bytes(), b'untracked')
        self.assertEqual(occupied.read_bytes(), b'keep')
        self.assertEqual(self.stored(standalone), paths.MEDIA_DIR / 'video/independent.txt')
        self.db.scan_media_files()
        self.assertEqual(self.stored(song), destination / 'song.txt')
        self.db.delete_group(group)
        self.assertEqual(self.stored(song), paths.MEDIA_DIR / 'audio/song.txt')
        self.assertEqual(self.stored(clip), paths.MEDIA_DIR / 'video/clip.txt')
        self.assertFalse(destination.exists())

    def test_flat_migration_retries_and_old_config_reuses_nested_directory(self):
        member = self.media('video/page.txt', b'source')
        group = self.db.create_group('Gallery', [member])
        config = self.root / 'flat.zip'
        self.reopen_as_flat_library(config)
        container = paths.MEDIA_DIR / '组'
        container.rmdir()
        container.write_bytes(b'occupied')
        result = self.db.scan_media_files()
        self.assertEqual(result['folder_pending'], 1)
        self.assertEqual(self.db.group_folder_relative(group), 'media/Gallery')
        self.assertEqual(self.stored(member).read_bytes(), b'source')
        self.assertEqual(container.read_bytes(), b'occupied')
        container.unlink()
        self.db.scan_media_files()
        self.assertEqual(self.stored(member), container / 'Gallery/page.txt')
        self.assertFalse((paths.MEDIA_DIR / 'Gallery').exists())
        import_config_replace(self.db, config)
        self.assertEqual(self.stored(member), container / 'Gallery/page.txt')
        self.assertEqual(self.db.group_folder_relative(group), 'media/组/Gallery')
        self.assertEqual(self.stored(member).read_bytes(), b'source')

    def test_merge_flat_backup_and_zip_with_reserved_container_name(self):
        member = self.media('audio/song.txt', b'original audio')
        self.db.create_group('Tour', [member])
        self.media('misc/组', b'standalone')
        config = self.root / 'flat.zip'
        self.reopen_as_flat_library(config)
        self.db.close()
        with closing(Database(self.root / 'merged.db')) as merged:
            import_config_merge(merged, config)
            row = merged.get_media_by_sha256(hashlib.sha256(b'original audio').hexdigest())
            self.assertEqual(row['rel_path'], 'media/组/Tour/song.txt')
            self.assertEqual(row['ungrouped_path'], 'media/audio/song.txt')
            self.assertFalse((paths.MEDIA_DIR / 'Tour').exists())
            archive_path = self.root / 'media.zip'
            export_media_zip(merged, [], archive_path)
            with zipfile.ZipFile(archive_path) as archive:
                self.assertEqual(archive.read('组/Tour/song.txt'), b'original audio')
                self.assertEqual(archive.read('组 (2)'), b'standalone')
            self.assertEqual(merged.get_media_by_rel_path('media/misc/组')['original_name'], '组')

    def test_real_files_follow_group_and_never_overwrite(self):
        first = self.media('source/page.txt', b'one')
        second = self.media('other/page.txt', b'two')
        stranger = paths.MEDIA_DIR / '组/Trip' / 'private.txt'
        stranger.parent.mkdir(parents=True)
        stranger.write_bytes(b'keep')
        group = self.db.create_group('Trip', [second, first])
        folder = paths.MEDIA_DIR / '组/Trip (2)'
        self.assertEqual({self.stored(first).parent, self.stored(second).parent}, {folder})
        self.assertEqual({item.read_bytes() for item in folder.iterdir()}, {b'one', b'two'})
        self.assertFalse((paths.MEDIA_DIR / 'source/page.txt').exists())
        target = self.db.create_group('CON', [])
        self.db.add_to_group(target, [first])
        self.assertEqual(self.stored(first).parent.name, '_CON')
        self.assertEqual(self.db.get_group_media_ids(group), [second])
        self.db.rename_group(target, 'New/Name')
        self.assertEqual(self.stored(first).parent.name, 'New_Name')
        self.assertFalse((paths.MEDIA_DIR / '组/_CON').exists())
        self.db.set_alias(target, 'Display')
        self.assertEqual(self.stored(first).parent.name, 'Display')
        archive = remove_to_archive(self.db, target)
        self.assertEqual(self.stored(first), paths.MEDIA_DIR / 'source/page.txt')
        self.assertFalse((paths.MEDIA_DIR / '组/Display').exists())
        self.db.restore_archive(archive)
        home = paths.MEDIA_DIR / 'source/page.txt'
        home.write_bytes(b'unrelated')
        self.db.save_editor([{'id': first, 'remove_from_group':target}])
        self.assertEqual(self.stored(first).parent, home.parent)
        self.assertEqual(self.stored(first).read_bytes(), b'one')
        self.assertEqual(home.read_bytes(), b'unrelated')
        self.assertEqual(stranger.read_bytes(), b'keep')
        inside = folder / 'user note.txt'
        inside.write_bytes(b'note')
        self.db.delete_group(group)
        self.assertEqual(inside.read_bytes(), b'note')
        self.assertEqual(self.stored(second), paths.MEDIA_DIR / 'other/page.txt')

    def test_move_failure_rolls_back_files_group_name_and_order(self):
        first = self.media('a.txt', b'a')
        second = self.media('b.txt', b'b')
        group = self.db.create_group('Old', [first, second])
        original = group_files.move_file

        def busy(source, target):
            if target.name == 'b.txt' and target.parent.name == 'New':
                raise PermissionError('fixture file in use')
            original(source, target)

        with patch.object(group_files, 'move_file', side_effect=busy), self.assertRaisesRegex(group_files.GroupFolderBusy, '撤回'):
            self.db.set_group_items(group, [second, first], name='New')
        self.assertEqual(self.db.group_folder_name(group), 'Old')
        self.assertEqual(self.db.get_media(group)['original_name'], 'Old')
        self.assertEqual(self.db.get_group_media_ids(group), [first, second])
        self.assertEqual([self.stored(item).read_bytes() for item in (first, second)], [b'a', b'b'])
        self.assertFalse((paths.MEDIA_DIR / '组/New').exists())

    @unittest.skipUnless(os.name == 'nt', 'Windows file sharing semantics')
    def test_busy_windows_file_is_reported_and_next_scan_finishes(self):
        first = self.media('first.txt', b'first')
        second = self.media('second.txt', b'second')
        group = self.db.create_group('Gallery', [first, second])
        misplaced = paths.MEDIA_DIR / 'second.txt'
        self.stored(second).rename(misplaced)
        with misplaced.open('rb'):
            result = self.db.scan_media_files()
            self.assertEqual(result['folder_pending'], 1)
            self.assertTrue(misplaced.is_file())
            self.assertEqual(self.db.get_group_media_ids(group), [first, second])
        self.assertNotIn('folder_pending', self.db.scan_media_files())
        self.assertFalse(misplaced.exists())
        self.assertEqual(self.stored(second).read_bytes(), b'second')
        self.assertEqual(self.stored(second).parent.name, 'Gallery')

    def test_legacy_scan_missing_member_and_duplicate_import(self):
        member = self.media('old/place.txt', b'legacy')
        sibling = self.media('old/later.txt', b'later')
        group = self.db.create_group('Legacy', [member, sibling])
        for item in (member, sibling):
            self.stored(item).rename(paths.MEDIA_DIR / 'old' / self.stored(item).name)
        (paths.MEDIA_DIR / '组/Legacy').rmdir()
        self.db.close()
        with closing(sqlite3.connect(paths.DB_PATH)) as legacy, legacy:
            legacy.execute('DROP TABLE group_folder')
            legacy.execute('UPDATE media SET rel_path=ungrouped_path WHERE ungrouped_path IS NOT NULL')
            legacy.execute('DROP INDEX idx_media_home_path')
            legacy.execute('ALTER TABLE media DROP COLUMN ungrouped_path')
        self.db = Database()
        self.addCleanup(self.db.close)
        (paths.MEDIA_DIR / 'old/later.txt').unlink()
        self.assertFalse((paths.MEDIA_DIR / '组/Legacy').exists())
        self.db.scan_media_files()
        self.assertEqual(self.stored(member), paths.MEDIA_DIR / '组/Legacy/place.txt')
        self.assertTrue(self.db.get_media(sibling)['missing'])
        replacement = self.root / 'duplicate.txt'
        replacement.write_bytes(b'later')
        result = import_files(self.db, [replacement])
        self.assertEqual(result['duplicates'], [sibling])
        self.assertEqual(self.stored(sibling), paths.MEDIA_DIR / '组/Legacy/later.txt')
        self.assertTrue(replacement.is_file())
        self.db.scan_media_files()
        self.assertEqual(self.db.get_group_media_ids(group), [member, sibling])
        self.assertEqual(self.db.list_untracked_files(), [])
        with self.assertRaisesRegex(ValueError, '组文件夹'):
            import_files(self.db, [replacement], target_subdir='组/Legacy/subfolder')

    def test_config_merge_and_filtered_zip_keep_members_and_home_paths(self):
        first = self.media('in/photo.txt', b'one')
        second = self.media('other/photo.txt', b'two')
        standalone = self.media('single.txt', b'solo')
        group = self.db.create_group('Summer', [second, first])
        self.db.create_group('Empty', [])
        tag = self.db.add_tag('selected')
        self.db.add_tags_to_medias([first], [tag])
        config = self.root / 'config.zip'
        export_config(self.db, config)
        media_zip = self.root / 'media.zip'
        export_media_zip(self.db, [tag], media_zip)
        with zipfile.ZipFile(media_zip) as archive:
            self.assertEqual(archive.namelist(), ['组/Summer/photo.txt'])
            self.assertEqual(archive.read('组/Summer/photo.txt'), b'one')
        export_media_zip(self.db, [], media_zip)
        with zipfile.ZipFile(media_zip) as archive:
            self.assertIn('组/Empty/', archive.namelist())
            self.assertEqual(archive.read('single.txt'), b'solo')
            self.assertEqual({archive.read(name) for name in archive.namelist() if name.startswith('组/Summer/')}, {b'one', b'two'})
        self.db.remove_from_group(group, [first])
        result = import_config_merge(self.db, config)
        self.assertEqual(result['media_created'], 0)
        self.assertEqual(self.db.get_group_id_for_media(first), group)
        self.assertEqual(self.stored(first).parent.name, 'Summer')
        self.assertEqual(self.stored(standalone).name, 'single.txt')
        with closing(Database(self.root / 'new-library.db')) as merged:
            import_config_merge(merged, config)
            restored = merged.get_media_by_sha256(hashlib.sha256(b'one').hexdigest())
            self.assertEqual(merged.group_folder_name(restored['group_id']), 'Summer')
            self.assertEqual(restored['ungrouped_path'], 'media/in/photo.txt')
        local_group = self.db.create_group('Local edit', [first])
        result = import_config_merge(self.db, config)
        self.assertIn('保留原有组归属', result['group_message'])
        self.assertEqual(self.db.get_group_id_for_media(first), local_group)
        self.assertEqual(self.stored(first).parent.name, 'Local edit')

    def test_replace_with_older_standalone_snapshot_releases_folder(self):
        member = self.media('previous/a.txt', b'original')
        config = self.root / 'standalone.zip'
        export_config(self.db, config)
        self.db.create_group('Since backup', [member])
        self.assertEqual(self.stored(member).parent.name, 'Since backup')
        import_config_replace(self.db, config)
        self.assertIsNone(self.db.get_group_id_for_media(member))
        self.assertEqual(self.stored(member), paths.MEDIA_DIR / 'previous/a.txt')
        self.assertEqual(self.stored(member).read_bytes(), b'original')
        self.assertFalse((paths.MEDIA_DIR / '组/Since backup').exists())

    def test_outside_path_fails_closed_and_leaves_other_members_untouched(self):
        first = self.media('first.txt', b'one')
        outside = self.root / 'private.txt'
        outside.write_bytes(b'outside')
        invalid = self.db.insert_media('private.txt', 'media/../../private.txt', 'invalid', 'other')
        with self.assertRaises(ValueError):
            self.db.create_group('Unsafe', [first, invalid])
        self.assertEqual(outside.read_bytes(), b'outside')
        self.assertEqual(self.stored(first).read_bytes(), b'one')
        self.assertFalse((paths.MEDIA_DIR / '组/Unsafe').exists())
        self.assertFalse(self.db.list_groups())


if __name__ == '__main__':
    unittest.main()
