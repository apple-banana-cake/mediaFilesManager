"""Website batches use synthetic original images and isolated library paths."""
import test_support
import io
import json
import subprocess
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from PIL import Image
from src import paths
from test_web import WebTests


class CaptureTests(unittest.TestCase):
    setUp = WebTests.setUp
    tearDown = WebTests.tearDown
    post = WebTests.post
    request = WebTests.request
    task = WebTests.task
    media = WebTests.media

    @unittest.skipUnless(test_support.node_executable(), 'Node is unavailable')
    def test_extension_adapter_fixtures(self):
        for script in ('test_capture_adapters.mjs', 'test_tiktok_adapter.mjs', 'test_bilibili_adapter.mjs',
                       'test_rule34_adapter.mjs', 'test_danbooru_adapter.mjs', 'test_capture_completion.mjs'):
            with self.subTest(script=script):
                result = subprocess.run([test_support.node_executable(), str(Path(__file__).with_name(script))],
                                        capture_output=True, text=True, encoding='utf-8', timeout=20)
                self.assertEqual(result.returncode, 0, result.stdout+result.stderr)


    def payload(self, site='pixiv', count=2):
        if site == 'pixiv':
            return dict(source_url='https://www.pixiv.net/artworks/151737034', page_count=count,
                        illust_type=0, title='Synthetic collection', description='Caption', tags=['Original'],
                        author=dict(id='123', name='Synthetic creator'),
                        assets=[dict(url=f'https://i.pximg.net/img-original/fixture_p{i}.png', kind='image', width=24, height=32) for i in range(count)])
        return dict(source_url='https://x.com/example/status/2120762394721108258', page_count=count,
                    title='Ignored title', description='First sentence!\nSecond sentence #not-a-tag', tags=[],
                    author=dict(handle='example', name='Synthetic X creator'),
                    assets=[dict(url=f'https://pbs.twimg.com/media/fixture{i}?format=png&name=orig', kind='image', width=24, height=32) for i in range(count)])

    def upload(self, body):
        prepared = self.service.capture_prepare(body)
        uid = prepared['upload_id']
        for i in range(len(body['assets'])):
            out = io.BytesIO()
            Image.new('RGB', (24, 32), (50+i*40, 90, 160)).save(out, 'PNG')
            data = out.getvalue()
            self.service.capture_upload(uid, i, io.BytesIO(data), len(data))
        return uid

    def test_capture_opens_editor_only_when_queue_was_empty(self):
        first = self.upload(self.payload(count=1))
        self.assertTrue(self.service.capture_finish(first)['open_editor'])
        headers = {'X-Library-Page': 'import-page'}
        self.assertTrue(self.request('/api/capture/ack', {'upload_id': first}, headers)[1]['claimed'])

        second = self.upload(self.payload(count=1))
        self.service.uploads[second]['animation'] = {'delays': [100]}
        result = self.service.capture_finish(second)
        self.assertFalse(result['open_editor'])
        task = {'task_id': result['task_id'], 'upload_id': second}
        route = '/bridge/capture-result'
        self.assertEqual(self.request(route, task)[0], 403)
        bridge = {'Origin': 'chrome-extension://' + 'a' * 32, 'X-Bridge-Key': self.service.bridge_key}
        self.assertEqual(self.request(route, {**task, 'upload_id': first}, bridge)[0], 404)
        self.assertEqual(self.task(result['task_id'])['status'], 'completed')
        self.assertEqual(self.request(route, task, bridge)[1], {'upload_id': second, 'open_editor': False})
        drafts = self.request('/api/capture/status')[1]['drafts']
        self.assertEqual([(draft['id'], draft['auto_open']) for draft in drafts], [(second, False)])
        for uid in (first, second):
            self.service.release_upload(uid)
        third = self.upload(self.payload(count=1))
        self.assertTrue(self.service.capture_finish(third)['open_editor'])

    def save(self, uid, **options):
        rows = self.service.editor_upload(uid)['items']
        with patch.object(self.service, 'refresh_icons'):
            result = self.task(self.service.editor_save(dict(upload_id=uid, items=rows, **options))['task_id'])
        self.assertEqual(result['status'], 'completed', result)
        return result['result']

    def tenor_payload(self):
        return dict(
            source_url='https://tenor.com/zh-TW/view/fixture-gif-345', page_count=1,
            title='Fixture GIF', description='A red dot moves.', tags=['Pixel Art'],
            published_at='2024-01-01T00:00:00Z', author=dict(name='Fixture', handle='fixture'),
            assets=[dict(url='https://media1.tenor.com/m/sample/fixture.gif', kind='image',
                         capture_type='animation', width=24, height=32)])

    def gif_bytes(self):
        first = Image.new('RGB', (24, 32), 'red')
        second = Image.new('RGB', (24, 32), 'green')
        buffer = io.BytesIO()
        first.save(buffer, 'GIF', save_all=True, append_images=[second], duration=[80, 140], loop=2)
        return buffer.getvalue()

    def test_tenor_animated_gif_confirm_preserves_bytes_and_metadata(self):
        body = self.tenor_payload()
        data = self.gif_bytes()
        uid = self.service.capture_prepare(body)['upload_id']
        self.service.capture_upload(uid, 0, io.BytesIO(data), len(data))
        self.assertEqual(self.service.capture_finish(uid)['upload_id'], uid)
        self.assertEqual(self.db.web_stats(), {})
        item, = self.service.editor_upload(uid)['items']
        self.assertEqual(item['media_type'], 'animation')
        self.assertEqual(item['alias'], body['title'])
        self.assertEqual(item['description'], body['description'])
        self.assertEqual(item['published_at'], body['published_at'])
        self.assertEqual([tag['name'] for tag in item['tags']], body['tags'])
        self.assertEqual([link['url'] for link in item['links']], [body['source_url'], body['assets'][0]['url']])
        author, = item['authors']
        self.assertEqual(author['links'][0]['url'], 'https://tenor.com/users/fixture')
        self.assertEqual(author['platforms'], ['Tenor'])
        mid, = self.save(uid)['imported']
        saved = paths.from_rel(self.db.get_media(mid)['rel_path'])
        self.assertEqual(self.db.get_media(mid)['media_type'], 'animation')
        self.assertEqual(saved.suffix, '.gif')
        self.assertEqual(saved.read_bytes(), data)
        status, raw, headers = self.request(f'/media/{mid}')
        self.assertEqual((status, headers['Content-Type'], raw), (200, 'image/gif', data))
        self.assertEqual(self.request(f'/preview/{mid}')[0], 200)

    def test_original_gif_from_pixiv_or_x_remains_a_gif(self):
        for site, illustration_type, address in [
            ('pixiv', 0, 'https://i.pximg.net/img-original/sample.gif'),
            ('pixiv', 2, 'https://i.pximg.net/img-original/sample.gif'),
            ('x', None, 'https://pbs.twimg.com/media/sample?name=orig&format=gif'),
        ]:
            with self.subTest(site=site, illustration_type=illustration_type):
                body = self.payload(site, 1)
                body['illust_type'] = illustration_type
                body['assets'][0]['url'] = address
                data = self.gif_bytes()
                uid = self.service.capture_prepare(body)['upload_id']
                self.service.capture_upload(uid, 0, io.BytesIO(data), len(data))
                self.service.capture_finish(uid)
                self.post('/api/capture/ack', dict(upload_id=uid))
                item, = self.service.editor_upload(uid)['items']
                self.assertEqual(item['media_type'], 'animation')
                saved = self.save(uid)
                mid, = saved['imported'] or saved['duplicates']
                row = self.db.get_media(mid)
                self.assertEqual(row['media_type'], 'animation')
                self.assertEqual(paths.from_rel(row['rel_path']).read_bytes(), data)

    def test_capture_errors_remain_visible_across_a_successful_capture(self):
        self.service.report_capture_error("fixture decoder: bad frame")
        self.service.report_capture_error("fixture decoder: missing track")
        uid = self.upload(self.payload(count=1))
        self.service.capture_finish(uid)
        status = self.service.get('/api/capture/status', {})
        self.assertEqual(status['upload_id'], uid)
        self.assertEqual(status['errors'], ["fixture decoder: bad frame", "fixture decoder: missing track"])
        again = self.service.get('/api/capture/status', {'after_error': [str(status['error_revision'])]})
        self.assertEqual(again['errors'], [])

    def test_pixiv_single_frame_cannot_replace_complete_ugoira(self):
        body = self.payload('pixiv', 1)
        body['illust_type'] = 2
        body['assets'][0]['url'] = 'https://i.pximg.net/img-original/sample_ugoira0.gif'
        with self.assertRaisesRegex(ValueError, '原始帧'):
            self.service.capture_prepare(body)
        body['assets'][0]['url'] = 'https://i.pximg.net/img-original/sample.gif'
        uid = self.service.capture_prepare(body)['upload_id']
        data = io.BytesIO()
        Image.new('RGB', (24, 32), 'red').save(data, 'GIF')
        self.service.capture_upload(uid, 0, io.BytesIO(data.getvalue()), len(data.getvalue()))
        with self.assertRaisesRegex(ValueError, '多帧'):
            self.service.capture_finish(uid)
        self.assertFalse(self.db.web_stats())

    def test_tenor_rejects_unrelated_pages_files_and_single_frame_images(self):
        for source_url, asset_url in [
            ('https://tenor.com/search/dot-gifs', 'https://media.tenor.com/sample/dot.gif'),
            ('https://tenor.com.example/view/dot-gif-345', 'https://media.tenor.com/sample/dot.gif'),
            ('https://tenor.com/view/dot-gif-345', 'https://media.tenor.com.example/sample/dot.gif'),
            ('https://tenor.com/view/dot-gif-345', 'https://media.tenor.com/sample/cover.png'),
        ]:
            with self.subTest(source_url=source_url, asset_url=asset_url):
                body = self.tenor_payload()
                body['source_url'] = source_url
                body['assets'][0]['url'] = asset_url
                with self.assertRaises(ValueError):
                    self.service.capture_prepare(body)
        first = Image.new('RGB', (24, 32), 'blue')
        for kind in ('PNG', 'single frame', 'truncated GIF'):
            with self.subTest(kind=kind):
                body = self.tenor_payload()
                uid = self.service.capture_prepare(body)['upload_id']
                image = io.BytesIO()
                if kind == 'truncated GIF':
                    data = self.gif_bytes()[:-4]
                else:
                    first.save(image, 'PNG' if kind == 'PNG' else 'GIF')
                    data = image.getvalue()
                self.service.capture_upload(uid, 0, io.BytesIO(data), len(data))
                with self.assertRaises(ValueError):
                    self.service.capture_finish(uid)
                self.assertIsNone(self.service.capture_pending)
                self.assertEqual(self.db.web_stats(), {})
                headers = {'Origin': 'chrome-extension://' + 'a'*32, 'X-Bridge-Key': self.service.bridge_key}
                status, _, _ = self.request('/bridge/error', dict(upload_id=uid, error='Invalid GIF'), headers)
                self.assertEqual(status, 200)
                self.assertNotIn(uid, self.service.uploads)
        next_uid = self.service.capture_prepare(self.tenor_payload())['upload_id']
        data = self.gif_bytes()
        self.service.capture_upload(next_uid, 0, io.BytesIO(data), len(data))
        self.service.capture_finish(next_uid)
        self.assertEqual(self.service.capture_pending, next_uid)

    def test_social_image_posts_preserve_order_and_stable_links(self):
        for platform, page, author, homepage in [
            ('TikTok', 'https://www.tiktok.com/@fixture/photo/101', dict(name='Creator', handle='fixture'),
             'https://www.tiktok.com/@fixture'),
            ('Bilibili', 'https://www.bilibili.com/opus/101', dict(name='Artist', id='123'),
             'https://space.bilibili.com/123'),
        ]:
            with self.subTest(platform=platform):
                images = ['https://p16-sign-va.tiktokcdn.com/'] * 2 if platform == 'TikTok' else [
                    f'https://i1.hdslb.com/bfs/new_dyn/fixture_{n}.png' for n in (1, 2)]
                body = dict(source_url=page, author=author, title='Fixture', page_count=2,
                            assets=[dict(url=url, kind='image', width=24, height=32) for url in images])
                uid = self.upload(body)
                self.service.capture_finish(uid)
                draft = self.service.editor_upload(uid)
                self.assertEqual(draft['group_mode'], 'group')
                self.assertEqual([row['file'] for row in draft['items']], ['0000.png', '0001.png'])
                for index, row in enumerate(draft['items']):
                    links = [item['url'] for item in row['links']]
                    self.assertEqual(links, [page, images[index]] if platform == 'Bilibili' else [page])
                    self.assertEqual(row['authors'][0]['links'][0]['url'], homepage)
                    self.assertEqual(row['authors'][0]['platforms'], [platform])
                # First discard, then verify a complete confirmed import on the second site.
                if platform == 'TikTok':
                    self.service.release_upload(uid)
                else:
                    saved = self.save(uid)
                    self.assertEqual(self.db.get_group_media_ids(saved['group_id']), saved['imported'])

    def test_social_rejects_unrelated_or_ephemeral_links(self):
        video = 'https://www.bilibili.com/video/BV1234567890/'
        tiktok = 'https://www.tiktok.com/@fixture/video/202'
        for page, pairs in [
            (video+'?token=fixture', [('video','https://cdn.bilivideo.com/')]),
            (video, [('video','https://cdn.bilivideo.com/secret-path?signature=fixture')]),
            (video, [('audio','https://cdn.bilivideo.com/')]),
            ('https://www.bilibili.com/opus/3', [('image','https://i0.hdslb.com/bfs/face/avatar.png')]),
            ('https://www.bilibili.com/opus/3', [('image','https://i0.hdslb.com/bfs/new_dyn/p.jpg@200w.png')]),
            ('https://www.tiktok.com/search', [('video','https://v16-webapp-prime.tiktok.com/')]),
            (tiktok, [('video','https://v16-webapp-prime.tiktok.com.example/')]),
            (tiktok, [('video','https://bad@v16-webapp-prime.tiktok.com/')]),
            (tiktok, [('video','https://v16-webapp-prime.tiktok.com/'), ('audio','https://cdn.bilivideo.com/')]),
        ]:
            with self.subTest(page=page, pairs=pairs), self.assertRaises(ValueError):
                self.service.capture_prepare(dict(source_url=page, author=dict(name='Creator',handle='fixture'),
                    assets=[dict(kind=kind,url=url) for kind,url in pairs], page_count=len(pairs)))
        self.assertFalse(self.service.uploads)

    def test_bilibili_dash_joins_verified_video_and_audio_as_one_item(self):
        ffmpeg, ffprobe = paths.find_tool('ffmpeg'), paths.find_tool('ffprobe')
        if not ffmpeg or not ffprobe:
            self.skipTest('Existing ffmpeg/ffprobe not configured')
        video, audio = self.service.root/'fixture-video.mp4', self.service.root/'fixture-audio.m4a'
        for path, source, encoder in [(video, 'color=c=blue:s=32x24:r=5:d=1', ['-c:v','libx264']),
                                      (audio, 'sine=frequency=500:duration=1', ['-c:a','aac'])]:
            subprocess.run([ffmpeg, '-v','error','-f','lavfi','-i',source,*encoder,str(path)],
                           capture_output=True,check=True,timeout=20)
        body = dict(source_url='https://www.bilibili.com/video/BV1234567890/?p=2', title='Second part',
                    author=dict(name='Creator'), assets=[
                        dict(kind='video',url='https://cdn-a.bilivideo.com/',width=32,height=24),
                        dict(kind='audio',url='https://cdn-b.bilivideo.com/')])
        uid = self.service.capture_prepare(body)['upload_id']
        for index, path in enumerate((video, audio)):
            self.service.capture_upload(uid, index, io.BytesIO(path.read_bytes()), path.stat().st_size)
        task = self.task(self.service.capture_finish(uid)['task_id'])
        self.assertEqual(task['status'], 'completed', task)
        row, = self.service.editor_upload(uid)['items']
        self.assertEqual((row['media_type'], row['authors'][0]['links']), ('video', []))
        self.assertEqual([link['url'] for link in row['links']], [body['source_url']])
        merged = self.service.uploads[uid]['root']/row['file']
        streams = subprocess.check_output([ffprobe,'-v','error','-show_entries','stream=codec_name',
                                           '-of','json',str(merged)], timeout=20)
        self.assertEqual([s['codec_name'] for s in json.loads(streams)['streams']], ['h264','aac'])
        self.assertFalse(self.db.web_stats())
        expected = merged.read_bytes()
        mid, = self.save(uid)['imported']
        self.assertEqual(paths.from_rel(self.db.get_media(mid)['rel_path']).read_bytes(), expected)

    def test_tiktok_rejects_invalid_video_and_releases_failed_draft(self):
        body = dict(source_url='https://www.tiktok.com/@fixture/video/202', title='Fixture',
                    author=dict(name='TikTok creator', handle='fixture'),
                    assets=[dict(kind='video', url='https://v19-webapp-prime.tiktok.com/')])
        uid = self.service.capture_prepare(body)['upload_id']
        data = b'<html>Unavailable</html>'
        self.service.capture_upload(uid, 0, io.BytesIO(data), len(data))
        task = self.task(self.service.capture_finish(uid)['task_id'])
        self.assertEqual(task['status'], 'failed', task)
        self.assertNotIn(uid, self.service.uploads)
        self.assertFalse(self.db.web_stats())

    def test_tiktok_video_bytes_survive_staging_and_confirmation(self):
        ffmpeg, ffprobe = paths.find_tool('ffmpeg'), paths.find_tool('ffprobe')
        if not ffmpeg or not ffprobe:
            self.skipTest('Existing ffmpeg/ffprobe not configured')
        clip = self.service.root/'portrait.mp4'
        subprocess.run([ffmpeg, '-v','error','-f','lavfi','-i','color=green:s=24x32:r=4:d=1',
                        '-c:v','libx264',str(clip)], check=True, capture_output=True, timeout=20)
        body = dict(source_url='https://www.tiktok.com/@fixture/video/202', title='Green portrait',
                    author=dict(name='Fixture',handle='fixture'), tags=['Green'],
                    assets=[dict(kind='video',url='https://v16-webapp-prime.tiktok.com/',width=24,height=32)])
        data = clip.read_bytes()
        uid = self.service.capture_prepare(body)['upload_id']
        self.service.capture_upload(uid, 0, io.BytesIO(data), len(data))
        task = self.task(self.service.capture_finish(uid)['task_id'])
        self.assertEqual(task['status'], 'completed', task)
        row, = self.service.editor_upload(uid)['items']
        self.assertEqual([link['url'] for link in row['links']], [body['source_url']])
        self.assertEqual(row['authors'][0]['links'][0]['url'], 'https://www.tiktok.com/@fixture')
        mid, = self.save(uid)['imported']
        self.assertEqual(paths.from_rel(self.db.get_media(mid)['rel_path']).read_bytes(), data)

    def danbooru_payload(self, suffix, capture_type, raw):
        digest = 'abcd0123456789abcdef0123456789ab'
        return dict(
            source_url='https://danbooru.donmai.us/posts/999999901', page_count=1,
            title='Danbooru #999999901', tags=['landscape'], author=dict(name='fixture_artist'),
            assets=[dict(url=f'https://cdn.donmai.us/original/ab/cd/{digest}.{suffix}',
                         kind='video' if capture_type == 'video' else 'image',
                         capture_type=capture_type, size=len(raw), width=24, height=32)])

    def stage_danbooru(self, body, raw):
        uid = self.service.capture_prepare(body)['upload_id']
        self.service.capture_upload(uid, 0, io.BytesIO(raw), len(raw))
        finished = self.service.capture_finish(uid)
        if 'task_id' in finished:
            task = self.task(finished['task_id'])
            self.assertEqual(task['status'], 'completed', task)
        return uid

    def test_danbooru_stills_and_animations_keep_original_bytes(self):
        for suffix, fmt, media_type in [
            ('jpg', 'JPEG', 'image'), ('png', 'PNG', 'image'), ('avif', 'AVIF', 'image'),
            ('webp', 'WEBP', 'image'), ('png', 'PNG', 'animation'),
            ('gif', 'GIF', 'animation'), ('webp', 'WEBP', 'animation'),
            ('avif', 'AVIF', 'animation'),
        ]:
            with self.subTest(suffix=suffix, media_type=media_type):
                buffer = io.BytesIO()
                with Image.new('RGB', (24,32), 'red') as first, Image.new('RGB', (24,32), 'blue') as second:
                    options = dict(save_all=True, append_images=[second], duration=[80,140]) if media_type == 'animation' else {}
                    first.save(buffer, fmt, **options)
                raw = buffer.getvalue()
                body = self.danbooru_payload(suffix, media_type, raw)
                uid = self.stage_danbooru(body, raw)
                item, = self.service.editor_upload(uid)['items']
                self.assertEqual(item['media_type'], media_type)
                self.assertEqual(item['links'][0]['url'], body['source_url'])
                self.assertEqual([t['name'] for t in item['tags']], ['landscape'])
                self.assertEqual(item['authors'][0]['platforms'], ['Danbooru'])
                mid, = self.save(uid)['imported']
                row = self.db.get_media(mid)
                self.assertEqual(row['media_type'], media_type)
                self.assertEqual(paths.from_rel(row['rel_path']).read_bytes(), raw)

    def test_danbooru_video_containers_keep_original_bytes(self):
        ffmpeg, ffprobe = paths.find_tool('ffmpeg'), paths.find_tool('ffprobe')
        if not ffmpeg or not ffprobe:
            self.skipTest('Existing ffmpeg/ffprobe not configured')
        for suffix, encoder in [('mp4','libx264'), ('webm','libvpx-vp9')]:
            with self.subTest(suffix=suffix):
                clip = self.service.root / ('danbooru-fixture.' + suffix)
                subprocess.run([ffmpeg, '-v', 'error', '-f', 'lavfi', '-i', 'color=green:s=24x32:r=4:d=1',
                                '-c:v', encoder, str(clip)], check=True, capture_output=True, timeout=20)
                raw = clip.read_bytes()
                uid = self.stage_danbooru(self.danbooru_payload(suffix, 'video', raw), raw)
                mid, = self.save(uid)['imported']
                saved = paths.from_rel(self.db.get_media(mid)['rel_path'])
                self.assertEqual((saved.suffix, saved.read_bytes()), ('.' + suffix, raw))

    def danbooru_zip(self, embedded, unsafe=False):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
            for index, color in ((1,'blue'), (0,'red')):
                png = io.BytesIO()
                with Image.new('RGB', (24,32), color) as frame:
                    frame.save(png, 'PNG')
                archive.writestr(f'{index:06d}.png', png.getvalue())
            if unsafe:
                archive.writestr('../unrelated.png', b'not an image')
            if embedded:
                archive.writestr('animation.json', json.dumps({'frames':[
                    {'file':'000000.png','delay':80}, {'file':'000001.png','delay':140}
                ]}))
        return buffer.getvalue()

    def test_danbooru_ugoira_preserves_frame_order_and_delays(self):
        for embedded in (True, False):
            with self.subTest(embedded=embedded):
                raw = self.danbooru_zip(embedded)
                body = self.danbooru_payload('zip', 'animation', raw)
                if not embedded:
                    body['assets'][0]['ugoira_delays'] = [80,140]
                uid = self.stage_danbooru(body, raw)
                row, = self.service.editor_upload(uid)['items']
                self.assertEqual((row['media_type'], row['file']), ('animation', 'animation.webp'))
                draft = self.service.uploads[uid]['root'] / row['file']
                with Image.open(draft) as image:
                    self.assertEqual(image.n_frames, 2)
                    for index, (color, duration) in enumerate([((255,0,0),80), ((0,0,255),140)]):
                        image.seek(index)
                        self.assertEqual(image.convert('RGB').getpixel((0,0)), color)
                        self.assertEqual(image.info['duration'], duration)
                if embedded:
                    mid, = self.save(uid)['imported']
                    self.assertEqual(self.db.get_media(mid)['media_type'], 'animation')
                else:
                    self.post('/api/upload/discard', dict(upload_id=uid))

    def test_danbooru_rejects_previews_wrong_length_and_incomplete_archives(self):
        raw = self.danbooru_zip(embedded=False)
        body = self.danbooru_payload('zip', 'animation', raw)
        original = body['assets'][0]['url']
        for altered in (original.replace('/original/', '/sample/'), original.replace('/ab/cd/', '/aa/bb/'),
                        original.replace('cdn.donmai.us', 'cdn.donmai.us.example')):
            body['assets'][0]['url'] = altered
            with self.assertRaises(ValueError):
                self.service.capture_prepare(body)
        excessive = io.BytesIO()
        with zipfile.ZipFile(excessive, 'w') as archive:
            for index in range(1002):
                archive.writestr(f'{index:06d}.png', b'')
        for raw in (raw, self.danbooru_zip(embedded=True, unsafe=True), excessive.getvalue()):
            body = self.danbooru_payload('zip', 'animation', raw)
            uid = self.service.capture_prepare(body)['upload_id']
            with self.assertRaisesRegex(ValueError, '下载大小'):
                self.service.capture_upload(uid, 0, io.BytesIO(raw[:-1]), len(raw)-1)
            self.service.capture_upload(uid, 0, io.BytesIO(raw), len(raw))
            task = self.task(self.service.capture_finish(uid)['task_id'])
            self.assertEqual(task['status'], 'failed', task)
            self.assertNotIn(uid, self.service.uploads)

    def rule34_payload(self, suffix, kind, capture_type):
        return dict(
            source_url='https://rule34.xxx/index.php?page=post&s=view&id=1234',
            page_count=1, title='Color study', tags=['pixel_art'],
            assets=[dict(url='https://fixture.rule34.xxx//images/7/fixture.' + suffix,
                         kind=kind, capture_type=capture_type, width=24, height=32)])

    def single_frame_animated_webp(self, data):
        # Keep VP8X and ANIM intact while removing the second ANMF chunk.
        offset, frames = 12, 0
        while offset + 8 <= len(data):
            size = int.from_bytes(data[offset + 4:offset + 8], 'little')
            end = offset + 8 + size + size % 2
            if data[offset:offset + 4] == b'ANMF':
                frames += 1
                if frames == 2:
                    payload = data[8:offset] + data[end:]
                    return b'RIFF' + len(payload).to_bytes(4, 'little') + payload
            offset = end
        self.fail('The synthetic WebP did not contain two animation frames')

    def test_rule34_artist_list_reaches_editor_and_database(self):
        for names in ([], ['Drawing'], ['Line art','Color']):
            with self.subTest(names=names):
                body=self.rule34_payload('png','image','image')
                body['authors']=[{'name':name} for name in names]
                uid=self.service.capture_prepare(body)['upload_id']
                raw=io.BytesIO()
                Image.new('RGB',(24,32),(20*len(names),30,40)).save(raw,'PNG')
                raw.seek(0)
                self.service.capture_upload(uid,0,raw,len(raw.getvalue()))
                self.service.capture_finish(uid)
                self.assertEqual([a['name'] for a in self.service.editor_upload(uid)['items'][0]['authors']],names)
                mid,=self.save(uid)['imported']
                self.assertCountEqual([a['name'] for a in self.db.get_authors_for_media(mid)],names)

        # A previously saved copy can acquire verified artist credits on a second import.
        body['authors']=[{'name':'New credit'}]
        uid=self.service.capture_prepare(body)['upload_id']
        raw.seek(0);self.service.capture_upload(uid,0,raw,len(raw.getvalue()))
        self.service.capture_finish(uid);self.save(uid)
        self.assertCountEqual([a['name'] for a in self.db.get_authors_for_media(mid)],names+['New credit'])

    def test_work_status_bridge_auth_and_legacy_sources(self):
        source='https://www.pixiv.net/artworks/444'
        request=dict(source_url=source,total=4)
        self.assertEqual(self.request('/bridge/work-status',request)[0],403)
        headers={'Origin':'chrome-extension://'+'a'*32,'X-Bridge-Key':self.service.bridge_key}
        self.assertEqual(self.request('/bridge/work-status',{'source_url':'https://example.org/test'},headers)[0],400)
        mid=self.media()
        self.db.put_links('media',mid,[dict(url=source,alias='Pixiv作品')])
        code,status,_=self.request('/bridge/work-status',request,headers)
        self.assertEqual((code,status['state'],status['media_ids'],status['positions']),(200,'partial',[mid],{}))
        other = self.media('another legacy item')
        self.db.put_links('media', other, [dict(url=source, alias='Pixiv作品')])
        status = self.service.work_status(dict(source_url=source, total=1))
        self.assertEqual((status['state'], status['count']), ('linked', 2))

    def test_work_status_partial_drafts_and_duplicates(self):
        body=self.payload(count=2)
        source=dict(source_url=body['source_url'],total=3)
        body.update(work_total=3,work_positions=[1,3])
        self.assertEqual(self.service.work_status(source)['state'],'none')
        uid=self.upload(body)
        self.service.capture_finish(uid)
        self.assertEqual(self.service.work_status(source)['drafts'],[uid])
        rows=self.service.editor_upload(uid)['items']
        self.assertTrue(rows[1]['alias'].endswith(' · 3'))
        self.service.remove_upload_item(uid,rows[0]['file'])
        self.save(uid)
        status=self.service.work_status(source)
        self.assertEqual((status['state'],list(status['positions']),status['drafts']),('partial',[3],[]))
        body['work_positions']=[1,2]
        uid=self.upload(body);self.service.capture_finish(uid);self.save(uid)
        status=self.service.work_status(source)
        self.assertEqual((status['state'],status['count']),('saved',3))
        removed = status['positions'][1]
        archive = self.db.prepare_archive(removed)
        self.db.delete_media(removed)
        self.assertEqual(self.service.work_status(source)['state'],'partial')
        self.db.restore_archive(archive)
        self.assertEqual(self.service.work_status(source)['positions'][1],removed)
        for invalid in ([1,1],[0,1],[1,4],[2,1]):
            with self.assertRaises(ValueError):self.service.capture_prepare({**body,'work_positions':invalid})

    def test_rule34_images_keep_verified_media_types_and_original_bytes(self):
        for suffix, fmt, frames, capture_type in [
            ('jpg', 'JPEG', 1, 'image'), ('png', 'PNG', 1, 'image'),
            ('webp', 'WEBP', 1, 'image'), ('webp', 'WEBP', 2, 'animation'),
            ('webp', 'WEBP', 1, 'animation'), ('gif', 'GIF', 2, 'animation'),
            ('gif', 'GIF', 1, 'animation'),
        ]:
            with self.subTest(fmt=fmt, frames=frames, capture_type=capture_type):
                body = self.rule34_payload(suffix, 'image', capture_type)
                expected_author = []
                if frames > 1:
                    body['author'] = dict(name='Fixture creator')
                    expected_author = [dict(name='Fixture creator', links=[], platforms=['Rule34'])]
                data = io.BytesIO()
                single_animated_webp = fmt == 'WEBP' and frames == 1 and capture_type == 'animation'
                with Image.new('RGB', (24, 32), 'red') as first, Image.new('RGB', (24, 32), 'green') as second:
                    options = (dict(save_all=True, append_images=[second], duration=100, loop=0)
                               if frames > 1 or single_animated_webp else {})
                    first.save(data, fmt, **options)
                raw = data.getvalue()
                if single_animated_webp:
                    raw = self.single_frame_animated_webp(raw)
                    with Image.open(io.BytesIO(raw)) as image:
                        self.assertEqual(image.n_frames, 1)
                stats_before = self.db.web_stats()
                uid = self.service.capture_prepare(body)['upload_id']
                self.service.capture_upload(uid, 0, io.BytesIO(raw), len(raw))
                self.service.capture_finish(uid)
                self.assertEqual(self.db.web_stats(), stats_before)
                item, = self.service.editor_upload(uid)['items']
                self.assertEqual(item['media_type'], capture_type)
                self.assertEqual(item['authors'], expected_author)
                self.assertEqual([tag['name'] for tag in item['tags']], ['pixel_art'])
                self.assertEqual([link['url'] for link in item['links']], [body['source_url'], body['assets'][0]['url']])
                mid, = self.save(uid)['imported']
                saved = self.db.get_media(mid)
                self.assertEqual(saved['media_type'], capture_type)
                self.assertEqual(paths.from_rel(saved['rel_path']).read_bytes(), raw)

    def test_rule34_video_containers_keep_original_bytes(self):
        ffmpeg, ffprobe = paths.find_tool('ffmpeg'), paths.find_tool('ffprobe')
        if not ffmpeg or not ffprobe:
            self.skipTest('Existing ffmpeg/ffprobe not configured')
        for suffix, encoder in [('mp4', 'libx264'), ('webm', 'libvpx-vp9')]:
            with self.subTest(suffix=suffix):
                clip = self.service.root / ('rule34-fixture.' + suffix)
                subprocess.run([ffmpeg, '-v', 'error', '-f', 'lavfi', '-i', 'color=green:s=24x32:r=4:d=1',
                                '-c:v', encoder, str(clip)], check=True, capture_output=True, timeout=20)
                raw = clip.read_bytes()
                body = self.rule34_payload(suffix, 'video', 'video')
                uid = self.service.capture_prepare(body)['upload_id']
                self.service.capture_upload(uid, 0, io.BytesIO(raw), len(raw))
                result = self.task(self.service.capture_finish(uid)['task_id'])
                self.assertEqual(result['status'], 'completed', result)
                item, = self.service.editor_upload(uid)['items']
                self.assertEqual(item['media_type'], 'video')
                mid, = self.save(uid)['imported']
                saved = paths.from_rel(self.db.get_media(mid)['rel_path'])
                self.assertEqual((saved.suffix, saved.read_bytes()), ('.' + suffix, raw))

    def test_rule34_rejects_other_pages_previews_and_invalid_files(self):
        for field, changed in [
            ('source_url', 'https://rule34.xxx/index.php?page=post&s=list&id=1234'),
            ('source_url', 'https://rule34.xxx/index.php?page=post&s=view&id=1234&id=1235'),
            ('url', 'https://evilrule34.xxx/images/7/fixture.png'),
            ('url', 'https://fixture.rule34.xxx/thumbnails/7/fixture.png'),
            ('url', 'https://fixture.rule34.xxx/images/7/sample_fixture.png'),
            ('url', 'https://fixture.rule34.xxx/images/7/fixture.png?signature=fixture'),
            ('capture_type', 'animation'),
        ]:
            with self.subTest(field=field, changed=changed):
                body = self.rule34_payload('png', 'image', 'image')
                (body if field == 'source_url' else body['assets'][0])[field] = changed
                with self.assertRaises(ValueError):
                    self.service.capture_prepare(body)
        webp, apng = io.BytesIO(), io.BytesIO()
        with Image.new('RGB', (24, 32), 'red') as first, Image.new('RGB', (24, 32), 'blue') as second:
            first.save(webp, 'WEBP')
            first.save(apng, 'PNG', save_all=True, append_images=[second], duration=100)
        for suffix, capture_type, raw in [
            ('png', 'image', webp.getvalue()),
            ('webp', 'animation', webp.getvalue()),
            ('png', 'image', apng.getvalue()),
        ]:
            with self.subTest(suffix=suffix, capture_type=capture_type):
                body = self.rule34_payload(suffix, 'image', capture_type)
                uid = self.service.capture_prepare(body)['upload_id']
                self.service.capture_upload(uid, 0, io.BytesIO(raw), len(raw))
                with self.assertRaises(ValueError):
                    self.service.capture_finish(uid)
                self.service.release_upload(uid)
        self.assertEqual(self.db.web_stats(), {})

    def test_pixiv_multipage_keeps_order_and_only_groups_after_confirmation(self):
        uid = self.upload(self.payload())
        self.service.capture_finish(uid)
        self.assertEqual(self.db.web_stats(), {})
        rows = self.service.editor_upload(uid)['items']
        self.assertEqual([r['file'] for r in rows], ['0000.png', '0001.png'])
        result = self.save(uid)
        self.assertEqual(self.db.get_group_media_ids(result['group_id']), result['imported'])
        group = self.db.get_media(result['group_id'])
        self.assertEqual(group['description'], 'Caption')
        self.assertEqual(len(self.db.get_tags_for_media(result['group_id'])), 1)
        self.assertEqual(len(self.db.get_authors_for_media(result['group_id'])), 1)

    def test_multipage_can_save_as_individual_media_with_metadata(self):
        body=self.payload();body['published_at']='2026-11-12T12:34:56Z'
        uid=self.upload(body);self.service.capture_finish(uid)
        draft=self.service.editor_upload(uid)
        self.assertEqual(draft['group_mode'],'group')
        self.assertEqual(draft['group_name'],'Synthetic collection')
        self.assertEqual(self.db.web_stats(),{})
        with patch.object(self.service,'refresh_icons'):
            result=self.task(self.post('/api/editor/save',dict(upload_id=uid,items=draft['items'],group_mode='individual'))['task_id'])
        self.assertEqual(result['status'],'completed',result)
        mids=result['result']['imported']
        self.assertEqual(len(mids),2)
        self.assertNotIn('group_id',result['result'])
        self.assertEqual(self.db.list_groups(),[])
        for mid in mids:
            row=self.db.get_media(mid)
            self.assertIsNone(row['group_id'])
            self.assertEqual(row['description'],'Caption')
            self.assertEqual(row['published_at'],body['published_at'])
            self.assertTrue(self.db.get_links('media',mid))
            self.assertEqual(self.db.get_tags_for_media(mid)[0]['name'],'Original')
            self.assertEqual(self.db.get_authors_for_media(mid)[0]['name'],'Synthetic creator')

    def test_group_choice_and_custom_name_keep_source_metadata(self):
        uid=self.upload(self.payload());self.service.capture_finish(uid)
        result=self.save(uid,group_mode='group',group_name='Chosen group')
        group=self.db.get_media(result['group_id'])
        self.assertEqual((group['original_name'],group['alias']),('Chosen group','Chosen group'))
        self.assertEqual(group['description'],'Caption')
        self.assertEqual(self.db.get_group_media_ids(group['id']),result['imported'])
        self.assertTrue(self.db.get_links('media',group['id']))

    def test_capture_needs_explicit_choice_to_group_existing_individual_media(self):
        uid=self.upload(self.payload());self.service.capture_finish(uid)
        original=self.save(uid,group_mode='individual')['imported']
        uid=self.upload(self.payload());self.service.capture_finish(uid)
        result=self.save(uid,group_mode='group')
        self.assertEqual(result['imported'],[])
        self.assertNotIn('group_id',result)
        self.assertTrue(result['group_message'])
        self.assertEqual(self.db.list_groups(),[])
        self.assertTrue(all(self.db.get_media(mid)['group_id'] is None for mid in original))

        self.db.set_alias(original[0], 'Curated before reimport')
        uid = self.upload(self.payload())
        self.service.capture_finish(uid)
        result = self.save(uid, group_mode='group', include_existing_ungrouped=True)
        self.assertEqual(result['imported'], [])
        self.assertEqual(self.db.get_group_media_ids(result['group_id']), original)
        self.assertEqual(self.db.get_media(original[0])['alias'], 'Curated before reimport')
        self.assertEqual(self.db.get_media(result['group_id'])['description'], 'Caption')

    def test_capture_group_conflict_preserves_existing_group_and_leaves_new_item_individual(self):
        uid = self.upload(self.payload())
        self.service.capture_finish(uid)
        saved = self.save(uid)
        group = saved['group_id']
        original = saved['imported']

        uid = self.upload(self.payload(count=3))
        self.service.capture_finish(uid)
        result = self.save(uid, group_mode='group', include_existing_ungrouped=True)
        new, = result['imported']
        self.assertTrue(result['group_message'])
        self.assertNotIn('group_id', result)
        self.assertNotIn('existing_group_id', result)
        self.assertEqual([row['id'] for row in self.db.list_groups()], [group])
        self.assertEqual(self.db.get_group_media_ids(group), original)
        self.assertIsNone(self.db.get_media(new)['group_id'])

    def test_publication_time_reaches_members_group_and_duplicate_without_overwrite(self):
        body=self.payload();body['published_at']='2026-11-12T20:34:56+08:00'
        uid=self.upload(body);self.service.capture_finish(uid)
        self.assertEqual(self.service.editor_upload(uid)['items'][0]['published_at'],'2026-11-12T12:34:56Z')
        result=self.save(uid);group=result['group_id'];members=self.db.get_group_media_ids(group)
        for mid in [group,*members]:self.assertEqual(self.db.get_media(mid)['published_at'],'2026-11-12T12:34:56Z')
        self.db.save_editor([dict(id=members[0],published_at=None),dict(id=members[1],published_at='2025-01-02T00:00:00Z')])
        uid=self.upload(body);self.service.capture_finish(uid);self.save(uid)
        self.assertEqual(self.db.get_media(members[0])['published_at'],'2026-11-12T12:34:56Z')
        self.assertEqual(self.db.get_media(members[1])['published_at'],'2025-01-02T00:00:00Z')
        self.assertEqual(self.db.get_group_media_ids(group),members)

    def test_diagnostics_have_counts_and_respect_existing_bridge_authentication(self):
        body={'events':[dict(phase='x.read',metrics={'scanned':10,'parent_missing':2,'accepted':3},error='')]}
        status,_,_=self.request('/bridge/diagnostics',body)
        self.assertEqual(status,403)
        status,_,_=self.request('/bridge/diagnostics',body,headers={'Origin':'chrome-extension://'+'a'*32,'X-Bridge-Key':self.service.bridge_key})
        self.assertEqual(status,200)
        self.assertIn('parent_missing',self.service.diagnostics.snapshot()['text'])
        with self.assertRaises(ValueError):self.service.record_capture_diagnostic({'events':[{'metrics':{'oversized':'x'*200}}]})
        status,logs,_=self.request('/api/logs')
        self.assertEqual(status,200);self.assertIn('capture.browser',logs['text'])
        self.post('/api/logs/clear',{})
        self.assertEqual(self.request('/api/logs')[1]['text'],'')

    def test_x_alias_keeps_decimals_and_url_until_sentence_end(self):
        for text, alias in (
            ('The price is 1.50 today. Next.', 'The price is 1.50 today.'),
            ('Open https://example.com/demo?v=1.0 now! More.', 'Open https://example.com/demo?v=1.0 now!'),
            ('第一句。第二句', '第一句。'), ('First line\nAnother line', 'First line')
        ):
            with self.subTest(text=text):
                body=self.payload('x',1)
                body['description']=text
                uid=self.upload(body)
                self.service.capture_finish(uid)
                item=self.service.editor_upload(uid)['items'][0]
                self.assertEqual((item['alias'],item['description']), (alias,text))
                self.service.post('/api/upload/discard',{'upload_id':uid})

    def test_x_metadata_without_hashtags_and_duplicate_does_not_reassign_groups(self):
        body = self.payload('x')
        first = self.upload(body)
        self.service.capture_finish(first)
        row = self.service.editor_upload(first)['items'][0]
        self.assertEqual(row['alias'], 'First sentence! · 1')
        self.assertEqual(row['description'], body['description'])
        self.assertEqual(row['tags'], [])
        self.assertEqual(row['authors'][0]['links'][0]['url'], 'https://x.com/example')
        result = self.save(first)
        members = self.db.get_group_media_ids(result['group_id'])
        second = self.upload(body)
        self.service.capture_finish(second)
        repeated = self.save(second)
        self.assertEqual(repeated['imported'], [])
        self.assertEqual(repeated['existing_group_id'], result['group_id'])
        self.assertNotIn('group_id', repeated)
        self.assertEqual(len(self.db.list_groups()), 1)
        self.assertEqual(self.db.get_group_media_ids(result['group_id']), members)
        self.assertEqual(self.db.get_media(members[0])['group_id'], result['group_id'])

    def test_x_hashtags_are_uncategorized_and_reuse_aliases_after_review(self):
        body=self.payload('x',1);body['tags']=['東方Project','Touhou_Project','touhou','art','東方']
        main=self.db.get_or_create_tag('东方project',self.db.get_or_create_category('作品'))
        existing=self.db.insert_media('tagged.png','media/tagged.png','tagged.png','image')
        self.db.save_editor([dict(id=existing)],[dict(id=main,aliases=['東方Project','Touhou_Project','touhou','東方'])])
        uid=self.upload(body);self.service.capture_finish(uid)
        rows=self.service.editor_upload(uid)['items']
        self.assertEqual([t['name'] for t in rows[0]['tags']],body['tags'])
        self.assertEqual(len(self.db.list_tags()),1)
        result=self.save(uid);mid=result['imported'][0]
        names={r['name']:r for r in self.db.get_tags_for_media(mid)}
        self.assertEqual(set(names),{'东方project','art'})
        self.assertIsNone(names['art']['category_id'])
        self.db.save_editor([dict(id=mid,notes='Personal',tags=[])])
        uid=self.upload(body);self.service.capture_finish(uid)
        repeated=self.save(uid)
        self.assertFalse(repeated['imported'])
        self.assertEqual(self.db.get_media(mid)['notes'],'Personal')
        self.assertEqual({r['name'] for r in self.db.get_tags_for_media(mid)},{'东方project','art'})
        self.post('/api/undo',{})
        self.assertEqual(self.db.get_tag_ids_for_media(mid),set())
        self.assertEqual(self.db.get_media(mid)['notes'],'Personal')

    def test_animation_preserves_original_pixels_and_frame_delays(self):
        body = self.payload(count=2)
        body.update(illust_type=2, page_count=1, animation=dict(delays=[40, 120]))
        original=body['assets'][0]['url'].replace('_p0','_ugoira0')+'?v=1'
        for asset in body['assets']:
            asset['url']=original
        with self.assertRaisesRegex(ValueError,'帧地址重复'):
            self.service.capture_prepare(body)
        body['assets'][1]['url']=original.replace('_ugoira0','_ugoira1')
        uid = self.upload(body)
        finished = self.service.capture_finish(uid)
        result = self.task(finished['task_id'])
        self.assertEqual(result['status'], 'completed', result)
        self.assertEqual(self.db.web_stats(), {})
        item = self.service.editor_upload(uid)['items'][0]
        self.assertEqual(item['media_type'], 'animation')
        path = self.service.uploads[uid]['root']/item['file']
        with Image.open(path) as image:
            self.assertEqual(image.size, (24, 32))
            self.assertEqual(image.n_frames, 2)
            for i, duration in enumerate((40, 120)):
                image.seek(i); image.load()
                self.assertEqual(image.info['duration'], duration)
                self.assertEqual(image.convert('RGB').getpixel((1, 1)), (50+i*40, 90, 160))
        saved = self.save(uid)
        self.assertEqual(self.db.get_media(saved['imported'][0])['media_type'], 'animation')

    def test_missing_page_wrong_dimensions_and_preview_urls_are_rejected(self):
        body = self.payload()
        prepared = self.service.capture_prepare(body)
        with self.assertRaises(ValueError):
            self.service.capture_finish(prepared['upload_id'])
        self.post('/api/upload/discard', prepared)
        body['assets'][0]['width'] = 48
        uid = self.upload(body)
        with self.assertRaisesRegex(ValueError, '尺寸'):
            self.service.capture_finish(uid)
        self.assertIsNone(self.service.capture_pending)
        self.post('/api/upload/discard', dict(upload_id=uid))
        for invalid in ('https://pbs.twimg.com/media/test?format=jpg&name=large', 'https://evil.example/original.png'):
            body = self.payload('x', 1)
            body['assets'][0]['url'] = invalid
            with self.assertRaises(ValueError):
                self.service.capture_prepare(body)
        body = self.payload()
        body['page_count'] = 3
        with self.assertRaises(ValueError):
            self.service.capture_prepare(body)

    def test_bridge_order_indices_and_limits(self):
        self.service.bridge_key = 'synthetic-key'
        headers = {'Origin': 'chrome-extension://'+'a'*32, 'X-Bridge-Key': self.service.bridge_key}
        status, prepared, _ = self.request('/bridge/prepare', self.payload(), headers)
        self.assertEqual(status, 200)
        uid = prepared['upload_id']
        data = io.BytesIO(); Image.new('RGB', (24, 32), 'red').save(data, 'PNG')
        self.assertEqual(self.request(f'/bridge/image?id={uid}&index=9', data.getvalue(), headers)[0], 400)
        for i in (1, 0):
            self.assertEqual(self.request(f'/bridge/image?id={uid}&index={i}', data.getvalue(), headers)[0], 200)
        self.assertEqual(self.request('/bridge/finish', dict(upload_id=uid), headers)[0], 200)
        self.assertEqual([r['file'] for r in self.service.editor_upload(uid)['items']], ['0000.png', '0001.png'])

    def test_video_validation_runs_in_background_without_importing_preview(self):
        body = self.payload('x', 1)
        body['assets'] = [dict(url='https://video.twimg.com/ext_tw_video/123/pu/vid/1280x720/main.mp4', kind='video')]
        uid = self.service.capture_prepare(body)['upload_id']
        self.service.capture_upload(uid, 0, io.BytesIO(b'video fixture'), 13)
        with patch('src.web.capture.paths.find_tool', return_value='ffprobe'), patch('src.web.capture.importer.probe_media', return_value=(1280, 720, 1.5)):
            result = self.task(self.service.capture_finish(uid)['task_id'])
        self.assertEqual(result['status'], 'completed', result)
        self.assertEqual(self.service.editor_upload(uid)['items'][0]['media_type'], 'video')
        self.assertEqual(self.db.web_stats(), {})

    def test_real_synthetic_mp4_is_validated_and_kept_byte_for_byte(self):
        ffmpeg, ffprobe = paths.find_tool('ffmpeg'), paths.find_tool('ffprobe')
        if not ffmpeg or not ffprobe:
            self.skipTest('Existing ffmpeg/ffprobe not configured')
        clip = self.service.root/'synthetic-clip.mp4'
        result = subprocess.run([str(ffmpeg), '-v', 'error', '-f', 'lavfi', '-i', 'color=c=blue:s=32x24:r=5:d=1', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(clip)], capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        data = clip.read_bytes()
        body = self.payload('x', 1)
        body['assets'] = [dict(url='https://video.twimg.com/vid/32x24/test.mp4', kind='video')]
        uid = self.service.capture_prepare(body)['upload_id']
        self.service.capture_upload(uid, 0, io.BytesIO(data), len(data))
        result = self.task(self.service.capture_finish(uid)['task_id'])
        self.assertEqual(result['status'], 'completed', result)
        row = self.service.editor_upload(uid)['items'][0]
        self.assertEqual((self.service.uploads[uid]['root']/row['file']).read_bytes(), data)
        mid, = self.save(uid)['imported']
        self.assertEqual(self.db.get_media(mid)['media_type'], 'video')
        self.db.save_editor([dict(id=mid, notes='Previously curated')])
        self.post('/api/capture/ack', dict(upload_id=uid))
        # An older capture lost X's animated_gif flag. Re-capturing the same
        # bytes should repair its classification without overwriting edits.
        body['assets'][0]['capture_type'] = 'animation'
        uid = self.service.capture_prepare(body)['upload_id']
        self.service.capture_upload(uid, 0, io.BytesIO(data), len(data))
        self.assertEqual(self.task(self.service.capture_finish(uid)['task_id'])['status'], 'completed')
        self.assertEqual(self.service.editor_upload(uid)['items'][0]['media_type'], 'animation')
        self.assertEqual(self.save(uid)['duplicates'], [mid])
        repaired = self.db.get_media(mid)
        self.assertEqual(repaired['media_type'], 'animation')
        self.assertEqual(repaired['notes'], 'Previously curated')
        self.assertEqual(paths.from_rel(repaired['rel_path']).read_bytes(), data)

    def test_mixed_image_animation_and_video_keep_original_group_order(self):
        ffmpeg,ffprobe=paths.find_tool('ffmpeg'),paths.find_tool('ffprobe')
        if not ffmpeg or not ffprobe:self.skipTest('Existing ffmpeg/ffprobe not configured')
        body=self.payload('x',1)
        body['assets'] += [dict(url=f'https://video.twimg.com/vid/32x24/{kind}.mp4',kind='video',capture_type=kind) for kind in ('animation','video')]
        body['page_count']=3
        uid=self.service.capture_prepare(body)['upload_id']
        image=io.BytesIO();Image.new('RGB',(24,32),'red').save(image,'PNG')
        data=image.getvalue();self.service.capture_upload(uid,0,io.BytesIO(data),len(data))
        for index,color in enumerate(('green','blue'),1):
            clip=self.service.root/f'mixed-{index}.mp4'
            result=subprocess.run([str(ffmpeg),'-v','error','-f','lavfi','-i',f'color=c={color}:s=32x24:r=5:d=1','-c:v','libx264','-pix_fmt','yuv420p',str(clip)],capture_output=True,timeout=15)
            self.assertEqual(result.returncode,0,result.stderr)
            data=clip.read_bytes();self.service.capture_upload(uid,index,io.BytesIO(data),len(data))
        self.assertEqual(self.task(self.service.capture_finish(uid)['task_id'])['status'],'completed')
        rows=self.service.editor_upload(uid)['items'];self.assertEqual([r['media_type'] for r in rows],['image','animation','video'])
        result=self.save(uid)
        self.assertEqual(self.db.get_group_media_ids(result['group_id']),result['imported'])
        self.assertEqual([self.db.get_media(mid)['media_type'] for mid in result['imported']],
                         ['image', 'animation', 'video'])

    def test_processing_draft_cannot_be_deleted_and_invalid_metadata_rolls_back(self):
        import threading
        entered, release = threading.Event(), threading.Event()
        uid = self.upload(self.payload('x', 1))
        body = self.service.uploads[uid]
        body['animation'] = dict(delays=[100])
        def encode(*args, **kwargs):
            entered.set()
            self.assertTrue(release.wait(5))
            raise ValueError('synthetic conversion failure')
        with patch('PIL.Image.Image.save', side_effect=encode):
            task = self.service.capture_finish(uid)['task_id']
            self.assertTrue(entered.wait(5))
            try:
                status, _, _ = self.request('/api/upload/discard', dict(upload_id=uid))
                self.assertEqual(status, 400)
                self.assertTrue(body['root'].is_dir())
            finally:
                release.set()
            self.assertEqual(self.task(task)['status'], 'failed')
        self.assertNotIn(uid, self.service.uploads)
        self.assertIsNone(self.service.capture_pending)
        self.assertIn('synthetic conversion failure', self.service.bridge_error)
        next_uid = self.service.capture_prepare(self.payload(count=1))['upload_id']
        self.post('/api/upload/discard', dict(upload_id=next_uid))
        self.post('/api/upload/discard', dict(upload_id=uid))
        for key, value in [('assets', ['bad']), ('author', []), ('tags', 'bad'), ('animation', [])]:
            malformed = self.payload()
            malformed[key] = value
            with self.assertRaises(ValueError):
                self.service.capture_prepare(malformed)
        self.assertFalse(self.service.uploads)

    def test_removed_comments_are_ignored_even_from_old_extensions(self):
        from src import settings
        body=self.payload('x',1)
        body['source_context']=dict(site='x',url=body['source_url'],comments=[dict(id='998877',parent_id=body['source_url'].split('/')[-1],name='Reader',handle='reader',text='Legacy reply',likes=70)])
        with patch.dict(settings.load(),{'x_capture_comments':True}):
            uid=self.upload(body);self.service.capture_finish(uid)
            rows=self.service.editor_upload(uid)['items']
            self.assertNotIn('source_context',rows[0])
            rows[0]['source_context']=body['source_context']
            with patch.object(self.service,'refresh_icons'):
                result=self.task(self.service.editor_save(dict(upload_id=uid,items=rows))['task_id'])
        self.assertEqual(result['status'],'completed',result)
        mid=result['result']['imported'][0]
        self.assertEqual(self.service.detail(mid)['source_context'],{})
        self.assertEqual(self.request('/bridge/options',{},headers={'Origin':'chrome-extension://'+'a'*32,'X-Bridge-Key':self.service.bridge_key})[1],{})
        self.db.save_editor([dict(id=mid,source_context=body['source_context'])])
        uid=self.upload(body);self.service.capture_finish(uid);self.save(uid)
        self.assertEqual(self.service.detail(mid)['source_context']['comments'][0]['likes'],70)



del WebTests

if __name__ == '__main__':
    unittest.main()
