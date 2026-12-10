"""Regression cases from the second functional review, using disposable libraries."""
import test_support
import io
import sqlite3
import subprocess
import threading
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from PIL import Image
import test_capture
import test_editor
from src import config_io, exporter, importer, paths
from src.db import Database
from src.recovery import remove_to_archive


class ReviewTests(unittest.TestCase):
    setUp = test_editor.EditorTests.setUp
    tearDown = test_editor.EditorTests.tearDown
    media = test_editor.EditorTests.media
    post = test_editor.EditorTests.post
    request = test_editor.EditorTests.request
    task = test_editor.EditorTests.task
    upload_images = test_editor.EditorTests.upload_images

    def test_archive_order_membership_and_cover(self):
        mids = [self.media(f'order-{n}') for n in range(3)]
        group = self.db.create_group('Group', mids)
        removed = [remove_to_archive(self.db, m) for m in mids[:2]]
        for archive in reversed(removed):
            self.db.restore_archive(archive)
        self.assertEqual(self.db.get_group_media_ids(group), mids)
        removed = [remove_to_archive(self.db, m) for m in (group, mids[0])]
        for archive in removed:
            self.db.restore_archive(archive)
        self.assertEqual(self.db.get_group_media_ids(group), mids)
        img = paths.MEDIA_DIR / 'cover-real.png'
        Image.new('RGB', (12, 8), 'red').save(img)
        pid = self.db.insert_media(img.name, paths.to_rel(img), img.name, 'image')
        aid = self.db.insert_media('track.wav', 'media/track.wav', 'track.wav', 'audio')
        self.db.set_media_cover(aid, pid)
        archive = remove_to_archive(self.db, pid)
        self.assertFalse(importer.thumbnail_path(aid).exists())
        self.db.restore_archive(archive)
        self.assertEqual(self.db.get_media(aid)['cover_media_id'], pid)
        self.assertTrue(importer.thumbnail_path(aid).is_file())

    def test_merge_refuses_distinct_content_before_writing_and_keeps_history(self):
        local = self.db.insert_media('same.png', 'media/same.png', 'local', 'image', sha256='1'*64)
        self.post('/api/annotations', dict(ids=[local], notes='local note'))
        db = Database(self.service.root / 'foreign.db')
        try:
            other = db.insert_media('same.png', 'media/same.png', 'other', 'image', sha256='2'*64)
            tag = db.get_or_create_tag('foreign only')
            db.add_tags_to_medias([other], [tag])
            source = self.service.root / 'config.zip'
            config_io.export_config(db, source)
        finally:
            db.close()
        uid = self.post('/api/upload/start', {})['upload_id']
        with source.open('rb') as stream:
            self.service.upload_file(uid, 'config.zip', stream, source.stat().st_size)
        task = self.task(self.post('/api/config/import', dict(upload_id=uid, mode='merge'))['task_id'])
        self.assertEqual(task['status'], 'failed')
        self.assertIn('内容不同', task['message'])
        self.assertIsNone(self.db.find_tag('foreign only', None))
        self.assertEqual(self.db.get_media(local)['notes'], 'local note')
        self.post('/api/undo', {})
        self.assertFalse(self.db.get_media(local)['notes'])

    def test_zip_names_are_windows_extractable(self):
        expected = {}
        for i, name in enumerate(('part:one.png', 'part_one.png', 'CON.png')):
            content = bytes([i])
            mid = self.media('zip-'+str(i), content)
            self.db.save_editor([dict(id=mid, original_name=name)])
            expected[content] = mid
        archive = self.service.root / 'media.zip'
        exporter.export_media_zip(self.db, [], archive)
        dest = self.service.root / 'extracted'
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(dest)
        self.assertEqual({f.read_bytes() for f in (dest / 'image').iterdir()}, set(expected))

    def test_invalid_backup_preview_and_failed_apply_preserve_history(self):
        mid = self.media('keep-history')
        self.post('/api/annotations', dict(ids=[mid],notes='keep'))
        for data in (b'not a database', b'SQLite format 3\x00' + bytes(128)):
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, 'w') as archive:
                archive.writestr('library.db',data)
            uid = self.post('/api/upload/start',{})['upload_id']
            self.service.upload_file(uid,'invalid.zip',io.BytesIO(buf.getvalue()),len(buf.getvalue()))
            if data.startswith(b'not'):
                self.assertEqual(self.request('/api/config/inspect',dict(upload_id=uid))[0],400)
            result=self.task(self.post('/api/config/import',dict(upload_id=uid,mode='merge'))['task_id'])
            self.assertEqual(result['status'],'failed')
            self.assertEqual(self.db.get_media(mid)['notes'],'keep')
            self.assertTrue(self.service.undo)
        self.post('/api/undo',{})
        self.assertFalse(self.db.get_media(mid)['notes'])

    def test_locked_annotation_commit_and_partial_import_can_resume_one_batch(self):
        for variant in ('write lock', 'missing file'):
            uid = self.upload_images(int(variant == 'write lock'))
            rows = self.service.editor_upload(uid)['items']
            rows[0].update(alias=variant, tags=[dict(name='retained')])
            body = dict(upload_id=uid, items=rows, group_mode='group', group_name='Recovered')
            if variant == 'write lock':
                blocker = sqlite3.connect(self.db.path, check_same_thread=False)
                self.db.conn.execute("PRAGMA busy_timeout=100")
                save = self.db.save_editor
                def locked(*args, **kwargs):
                    blocker.execute('BEGIN IMMEDIATE')
                    return save(*args, **kwargs)
                try:
                    with patch.object(self.db, 'save_editor', side_effect=locked):
                        result = self.task(self.post('/api/editor/save', body)['task_id'])
                    self.assertEqual(result['status'], 'failed')
                finally:
                    blocker.close()
            else:
                source = self.service.uploads[uid]['files'][1]
                away = source.with_suffix('.away')
                source.rename(away)
                try:
                    result = self.task(self.post('/api/editor/save', body)['task_id'])
                    self.assertEqual(len(result['result']['failed']), 1)
                finally:
                    away.rename(source)
            result = self.task(self.post('/api/editor/save', body)['task_id'])
            self.assertEqual(result['status'], 'completed', result)
            value = result['result']
            self.assertEqual(self.db.get_group_media_ids(value['group_id']), value['imported'])
            self.assertEqual(len(value['imported']), 2)
            self.assertEqual({r['import_batch_id'] for r in self.db.get_media_many(value['imported'])}, {value['batch_id']})
            self.assertEqual(self.db.get_media(value['imported'][0])['alias'], variant)
            self.assertEqual([t['name'] for t in self.db.get_tags_for_media(value['imported'][0])], ['retained'])
        self.assertEqual(len(self.db.list_import_batches()), 2)

    def test_two_clients_claim_one_capture_and_avatar_stays_with_creator(self):
        payload = test_capture.CaptureTests.payload(self, count=1)
        uid = test_capture.CaptureTests.upload(self, payload)
        image = self.service.uploads[uid]['files'][0].read_bytes()
        self.service.uploads[uid]['avatar'] = (image, 'image/png')
        self.service.capture_finish(uid)
        barrier = threading.Barrier(2)
        def claim(owner):
            barrier.wait(5)
            return self.request('/api/capture/ack', dict(upload_id=uid), {'X-Library-Page':owner})[1]['claimed']
        with ThreadPoolExecutor(max_workers=2) as pool:
            wins = list(pool.map(claim, ['left', 'right']))
        self.assertCountEqual(wins, [True, False])
        owner, other = ('left','right') if wins[0] else ('right','left')
        body = dict(upload_id=uid)
        for route in ('/api/editor/upload','/api/upload/discard'):
            self.assertEqual(self.request(route, body, {'X-Library-Page':other})[0], 400)
        header = {'X-Library-Page':owner}
        rows = self.request('/api/editor/upload', body, header)[1]['items']
        rows[0]['authors'].append(dict(name='Able'))
        with patch.object(self.service, 'refresh_icons'):
            result = self.task(self.request('/api/editor/save', dict(**body, items=rows), header)[1]['task_id'])
        self.assertEqual(result['status'], 'completed', result)
        self.assertIsNone(self.db.avatar_data(self.db.find_author('Able')['id']))
        self.assertEqual(self.db.avatar_data(self.db.find_author('Synthetic creator')['id'])['content'], image)

    def test_quick_save_history_rename_and_stale_page(self):
        mid = self.media('history')
        self.post('/api/annotations', dict(ids=[mid], notes='note', alias='alias'))
        self.post('/api/undo', {})
        self.post('/api/redo', {})
        row = self.db.get_media(mid)
        self.assertEqual((row['notes'], row['alias']), ('note', 'alias'))
        self.post('/api/annotations',dict(ids=[mid],favorite=True))
        self.post('/api/rename',dict(id=mid,name='new.png',physical=True))
        self.post('/api/undo',{})
        row = self.db.get_media(mid)
        self.assertEqual((row['file_name'],row['original_name'],row['favorite']), ('new.png','new.png',0))
        status, _, _ = self.request('/api/annotations',dict(ids=[mid],notes='stale',expected={'notes':''}))
        self.assertEqual(status,400)
        self.assertEqual(self.db.get_media(mid)['notes'],'note')

    def test_orientation_duration_and_legacy_rescan(self):
        exif = Image.Exif()
        exif[274] = 6
        path = paths.MEDIA_DIR / 'rotated.jpg'
        Image.new('RGB',(90,45),'red').save(path,exif=exif)
        self.assertEqual(importer.probe_media(path,'image')[:2], (45,90))
        legacy = self.db.insert_media(path.name, paths.to_rel(path), path.name, 'image', width=90, height=45)
        for suffix in ('gif', 'webp'):
            path = self.service.root / ('timed.'+suffix)
            first = Image.new('RGB',(13,16),'red')
            first.save(path,save_all=True,append_images=[Image.new('RGB', first.size, 'blue')],duration=[5000,7000])
            result = importer.import_files(self.db,[path])
            self.assertEqual(self.db.get_media(result['imported'][0])['duration'],12)
        self.db.scan_media_files()
        row = self.db.get_media(legacy)
        self.assertEqual((row['width'],row['height']),(45,90))

    def test_simultaneous_writes_and_independent_undo(self):
        mid = self.media('parallel')
        barrier = threading.Barrier(2)
        def submit(owner):
            header = {'X-Library-Page':owner}
            row = dict(id=mid, notes=owner, expected={'notes':''})
            barrier.wait(5)
            status, record, _ = self.request('/api/editor/save',dict(items=[row]),header)
            self.assertEqual(status,200)
            return self.task(record['task_id'])
        with ThreadPoolExecutor(max_workers=2) as pool:
            tasks = list(pool.map(submit, ('left','right')))
        self.assertCountEqual([r['status'] for r in tasks],['completed','failed'])
        winner = self.db.get_media(mid)['notes']
        self.assertIn(winner, ('left','right'))
        other = 'right' if winner == 'left' else 'left'
        self.assertEqual(self.request('/api/tasks',headers={'X-Library-Page':other})[1]['undo'], False)
        self.request('/api/undo',{}, {'X-Library-Page':other})
        self.assertEqual(self.db.get_media(mid)['notes'],winner)
        self.request('/api/annotations',dict(ids=[mid], notes='later'), {'X-Library-Page':other})
        self.assertEqual(self.request('/api/undo',{}, {'X-Library-Page':winner})[0],400)
        self.assertEqual(self.db.get_media(mid)['notes'],'later')

    def test_stale_author_tag_and_settings_forms(self):
        aid = self.db.get_or_create_author('Artist')
        base = dict(kind='author',id=aid)
        self.post('/api/manage',{**base,'introduction':'first','expected':{'introduction':''}})
        self.post('/api/manage',{**base,'name':'New name','expected':{'name':'Artist'}})
        status = self.request('/api/manage',{**base,'introduction':'stale','expected':{'introduction':''}})[0]
        self.assertEqual(status,400)
        self.assertEqual(self.db.get_author(aid)['introduction'],'first')
        tag = self.db.get_or_create_tag('Initial')
        self.post('/api/manage',dict(kind='tag',id=tag,name='Changed',category_name='',expected={'name':'Initial'}))
        self.assertEqual(self.request('/api/manage',dict(kind='tag',id=tag,name='Other',expected={'name':'Initial'}))[0],400)
        initial = self.service.metadata()['settings']['theme']
        next_theme = 'dark' if initial != 'dark' else 'light'
        try:
            self.post('/api/settings',dict(theme=next_theme,expected={'theme':initial}))
            self.assertEqual(self.request('/api/settings',dict(theme=initial,expected={'theme':initial}))[0],400)
            self.assertEqual(self.service.metadata()['settings']['theme'],next_theme)
        finally:
            self.post('/api/settings',dict(theme=initial))

    def test_video_odd_dimensions_encoded_for_mp4_and_mov(self):
        ffmpeg = paths.find_tool('ffmpeg')
        if not ffmpeg:
            self.skipTest('ffmpeg unavailable')
        source = self.service.root / 'odd.webm'
        subprocess.run([ffmpeg,'-v','error','-f','lavfi','-i','testsrc=size=321x239:rate=5:duration=0.6',
                        '-vf','format=yuv420p','-c:v','libvpx-vp9','-threads','1',str(source)], check=True, timeout=20)
        mid = importer.import_files(self.db,[source])['imported'][0]
        for target in ('mp4','mov'):
            task = self.task(self.post('/api/convert',dict(id=mid,format=target))['task_id'])
            self.assertEqual(task['status'],'completed',task)
            data = self.request(task['result']['download'])[1]
            out = self.service.root / ('output.'+target)
            out.write_bytes(data)
            self.assertEqual(importer.probe_media(out,'video')[:2],(322,240))

    def test_retry_oldest_import_keeps_its_input(self):
        uid = self.upload_images(count=1)
        source = self.service.uploads[uid]['files'][0]
        away = source.with_suffix('.away')
        source.rename(away)
        tid = self.post('/api/import',dict(upload_id=uid))['task_id']
        self.assertTrue(self.task(tid)['retryable'])
        away.rename(source)
        for _ in range(99):
            self.task(self.service.submit('test',lambda *_: {})['task_id'])
        retry = self.task(self.post('/api/task/retry',dict(id=tid))['task_id'])
        self.assertEqual(len(retry['result']['imported']),1,retry)
        self.assertLessEqual(len(self.service.tasks),100)


if __name__ == '__main__':
    unittest.main()
