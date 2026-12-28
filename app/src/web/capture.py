"""Validated, ordered website capture staging. Never writes library records."""
import copy
import io
import json
import math
import re
import secrets
import struct
import subprocess
import time
import zipfile
from pathlib import Path
from urllib.parse import urlsplit, parse_qs
from PIL import Image
from .. import importer, paths
from . import import_drafts


def _social_page(url):
    if url.scheme != 'https' or url.fragment:
        return None
    if url.netloc == 'www.tiktok.com' and not url.query:
        match = re.fullmatch(r'/@[A-Za-z0-9_.]{1,64}/(video|photo)/[0-9]+/?', url.path)
        if match:
            return 'TikTok', 'image' if match[1] == 'photo' else 'video'
    if url.netloc == 'www.bilibili.com':
        if re.fullmatch(r'/opus/[0-9]+/?', url.path) and not url.query:
            return 'Bilibili', 'image'
        if re.fullmatch(r'/video/BV[A-Za-z0-9]{10}/?', url.path) and (
                not url.query or re.fullmatch(r'p=[1-9][0-9]*', url.query)):
            return 'Bilibili', 'video'
    return None


def _social_asset(platform, resource, kind):
    """Accept a stable article image or the origin of a short-lived download."""
    if resource.scheme != 'https' or resource.query or resource.fragment or resource.netloc != resource.hostname:
        raise ValueError('作品资源地址无效')
    host = resource.hostname or ''
    if platform == 'Bilibili' and kind == 'image':
        if re.fullmatch(r'i[012]\.hdslb\.com', host) and re.fullmatch(
                r'/bfs/(article|new_dyn|album)/[A-Za-z0-9_-]+\.(jpe?g|png|gif|webp)', resource.path, re.I):
            return Path(resource.path).suffix.lower(), resource.geturl()
    elif resource.path in ('', '/'):
        if platform == 'Bilibili' and host.endswith('.bilivideo.com'):
            return ('.m4a' if kind == 'audio' else '.mp4'), None
        if platform == 'TikTok':
            if kind == 'video' and host in ('v16-webapp-prime.tiktok.com', 'v19-webapp-prime.tiktok.com', 'v16-webapp.tiktok.com'):
                return '.mp4', None
            if kind == 'image' and re.fullmatch(r'p[0-9]+(?:-[a-z0-9-]+)?\.tiktokcdn\.com', host):
                return '.img', None  # The CDN's file extension need not describe its image encoding.
    raise ValueError('作品资源地址或类型无效')


def _rule34_suffix(resource, kind, capture_type):
    host = resource.hostname or ''
    if (resource.scheme != 'https' or resource.netloc != host or resource.query or resource.fragment
            or not re.fullmatch(r'(?:[a-z0-9-]+\.)?rule34\.xxx', host)):
        raise ValueError('Rule34 原始资源地址无效')
    match = re.fullmatch(r'/{1,2}images/[0-9]+/([a-z0-9_-]+)\.(jpe?g|png|gif|webp|mp4|webm)',
                         resource.path, re.IGNORECASE)
    if not match or re.match(r'(?:sample|thumbnail)(?:[_-]|$)', match[1], re.IGNORECASE):
        raise ValueError('Rule34 原始资源地址无效')
    fmt = match[2].lower()
    if fmt in ('mp4', 'webm'):
        valid = kind == 'video' and capture_type == 'video'
    else:
        types = {'gif': ('animation',), 'webp': ('image', 'animation')}
        valid = kind == 'image' and capture_type in types.get(fmt, ('image',))
    if not valid:
        raise ValueError('Rule34 原始资源格式和采集类型不符')
    return '.' + fmt


def _danbooru_suffix(resource, kind, capture_type):
    prefix = {'cdn.donmai.us': '/original/', 'danbooru.donmai.us': '/data/original/'}.get(resource.netloc)
    if (resource.scheme != 'https' or not prefix or resource.query or resource.fragment
            or not resource.path.startswith(prefix)):
        raise ValueError('Danbooru 原文件地址无效')
    match = re.fullmatch(r'(?:([0-9a-f]{2})/([0-9a-f]{2})/)?([0-9a-f]{32})\.(jpe?g|png|gif|webp|avif|mp4|webm|zip)',
                         resource.path[len(prefix):])
    if not match or (match[1] and match[1] + match[2] != match[3][:4]):
        raise ValueError('Danbooru 原文件地址无效')
    fmt = match[4]
    if fmt in ('mp4', 'webm'):
        valid = kind == capture_type == 'video'
    else:
        supported = {'gif': ('animation',), 'zip': ('animation',), 'png': ('image', 'animation'),
                     'webp': ('image', 'animation'), 'avif': ('image', 'animation')}
        valid = kind == 'image' and capture_type in supported.get(fmt, ('image',))
    if not valid:
        raise ValueError('Danbooru 原文件格式与所选类型不符')
    return '.' + fmt


def _valid_delays(delays, count):
    return (isinstance(delays, list) and 1 <= len(delays) == count <= 1000
            and all(type(value) is int and 1 <= value <= 60000 for value in delays)
            and sum(delays) <= 1800000)


def _read_danbooru_frames(path, asset, frames, cancelled):
    try:
        with path.open('rb') as raw:
            # Bound the directory before ZipFile eagerly allocates an object for each entry.
            raw.seek(max(0, path.stat().st_size - (65535 + 22 + 20)))
            footer = raw.read()
            offset = footer.rfind(b'PK\x05\x06')
            if offset < 0 or len(footer) - offset < 22:
                raise ValueError('Danbooru 动图压缩包不完整')
            disk, start_disk, disk_count, count, size, _, comment = struct.unpack_from('<4H2IH', footer, offset + 4)
            if (disk or start_disk or disk_count != count or count > 1001 or size > 1024**2
                    or offset + 22 + comment != len(footer)
                    or (offset >= 20 and footer[offset-20:offset-16] == b'PK\x06\x07')):
                raise ValueError('Danbooru 动图压缩包的目录超出限制或不受支持')
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            if len(entries) != count:
                raise ValueError('Danbooru 动图压缩包的目录与文件数量不符')
            images = {}
            manifest = None
            for entry in entries:
                name = entry.filename
                if entry.flag_bits & 1 or entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    raise ValueError('Danbooru 动图压缩包的编码不受支持')
                if name == 'animation.json' and manifest is None and entry.file_size <= 64 * 1024:
                    manifest = entry
                elif re.fullmatch(r'[0-9]{6}\.(?:jpg|jpeg|png)', name) and name not in images:
                    images[name] = entry
                else:
                    raise ValueError('Danbooru 动图压缩包含无效或重复文件')
            if (not 1 <= len(images) <= 1000 or sum(entry.file_size for entry in images.values()) > 64 * 1024**2):
                raise ValueError('Danbooru 动图压缩包的帧数或解压大小超过限制')
            if manifest is not None:
                data = json.loads(archive.read(manifest))
                if isinstance(data, dict):
                    source = data.get('ugokuIllustData', data)
                    data = source.get('frames') if isinstance(source, dict) else None
                if not isinstance(data, list) or any(not isinstance(row, dict) or not isinstance(row.get('file'), str) for row in data):
                    raise ValueError('Danbooru 动图的帧清单无效')
                order = [row['file'] for row in data]
                delays = [row.get('delay') for row in data]
            else:
                order = sorted(images)
                delays = asset.get('ugoira_delays')
                if any(int(name[:6]) != index for index, name in enumerate(order)):
                    raise ValueError('Danbooru 动图的帧编号不连续')
            if set(order) != set(images) or len(order) != len(images) or not _valid_delays(delays, len(images)):
                raise ValueError('Danbooru 动图缺少完整帧和时序')
            decoded = 0
            for filename in order:
                if cancelled():
                    raise ValueError('已取消采集处理')
                with Image.open(io.BytesIO(archive.read(images[filename]))) as frame:
                    width, height = frame.size
                    expected = 'PNG' if filename.endswith('.png') else 'JPEG'
                    decoded += width * height * 4
                    if (frame.format != expected or getattr(frame, 'is_animated', False)
                            or (asset['width'] and width != asset['width'])
                            or (asset['height'] and height != asset['height'])
                            or (frames and frame.size != frames[0].size) or decoded > 256 * 1024**2):
                        raise ValueError('Danbooru 动图的帧格式、尺寸或解码大小无效')
                    frames.append(frame.convert('RGBA'))
            return delays
    except (zipfile.BadZipFile, json.JSONDecodeError, UnicodeError) as exc:
        raise ValueError('Danbooru 动图压缩包或帧清单损坏') from exc


def _join_bilibili_tracks(video, audio, cancelled):
    tool = paths.find_tool('ffmpeg')
    if not tool:
        raise ValueError('合并哔哩哔哩的音视频需要 ffmpeg，请先配置音视频工具')
    output = video.with_name('video.mp4')
    # Both downloads are complete MP4 track files. Limit the demuxer to local
    # MP4 input, select the expected streams explicitly, and copy their bytes.
    local_mov = ['-protocol_whitelist', 'file', '-f', 'mov']
    cmd = [tool, '-v', 'error', '-nostdin', '-y', *local_mov, '-i', str(video),
           *local_mov, '-i', str(audio), '-map', '0:V:0', '-map', '1:a:0',
           '-map_metadata', '-1', '-map_chapters', '-1', '-c', 'copy', str(output)]
    with subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)) as process:
        deadline = time.monotonic() + 600
        try:
            while process.poll() is None:
                if cancelled():
                    raise ValueError('已取消采集处理')
                if time.monotonic() >= deadline:
                    raise ValueError('合并音视频超时，请重试')
                try:
                    process.wait(timeout=.2)
                except subprocess.TimeoutExpired:
                    pass
            if process.returncode or not output.is_file():
                raise ValueError('无法合并哔哩哔哩的视频与音轨，请重新打开对应分P')
            if output.stat().st_size > 1024**3:
                raise ValueError('合并后的作品超过 1 GiB')
        finally:
            if process.poll() is None:
                process.kill()
    return output


def _verify_social_video(path, asset):
    tool = paths.find_tool('ffprobe')
    if not tool:
        raise ValueError('视频采集需要 ffprobe，请先配置音视频工具')
    webm = path.suffix == '.webm'
    demuxer = 'matroska' if webm else 'mov'
    result = importer._run([tool, '-v', 'error', '-protocol_whitelist', 'file', '-f', demuxer,
                            '-select_streams', 'V:0', '-show_entries', 'stream=width,height:format=duration',
                            '-of', 'json', str(path)], timeout=30)
    if result and result.returncode == 0:
        try:
            info = json.loads(result.stdout)
            stream = info['streams'][0]
            duration = float(info['format']['duration'])
            width, height = int(stream['width']), int(stream['height'])
        except (KeyError, IndexError, TypeError, ValueError):
            pass
        else:
            if width > 0 and height > 0 and math.isfinite(duration) and duration > 0:
                if ((asset['width'] and width != asset['width']) or (asset['height'] and height != asset['height'])):
                    raise ValueError('下载视频尺寸与所选版本不符')
                return
    fmt = 'WebM' if webm else 'MP4'
    raise ValueError(f'无法验证下载的 {fmt} 视频，请刷新作品后再获取')


def _capture_authors(platform, author, page_path):
    if platform in ('Tenor', 'Bilibili', 'Rule34', 'Danbooru') and (author is None or author == {}):
        return []
    if not isinstance(author, dict):
        raise ValueError('发布者资料无效')
    name = author.get('name', '')
    if not isinstance(name, str) or not name.strip() or len(name) > 300:
        raise ValueError('发布者名称无效')
    if platform == 'Pixiv':
        identity = str(author.get('id', ''))
        if not identity.isdigit():
            raise ValueError('Pixiv发布者ID无效')
        homepage = f'https://www.pixiv.net/users/{identity}'
    elif platform == 'X':
        handle = author.get('handle', '')
        if not isinstance(handle, str) or not re.fullmatch(r'[A-Za-z0-9_]{1,30}', handle):
            raise ValueError('X发布者账号无效')
        if handle.lower() != page_path.split('/')[1].lower():
            raise ValueError('帖子与发布者身份不一致')
        homepage = f'https://x.com/{handle}'
    elif platform == 'Bilibili':
        if not author.get('id'):
            return [dict(name=name.strip(), links=[], platforms=[platform])]
        identity = str(author.get('id', ''))
        if not re.fullmatch(r'[1-9][0-9]*', identity):
            raise ValueError('哔哩哔哩发布者ID无效')
        homepage = f'https://space.bilibili.com/{identity}'
    elif platform == 'TikTok':
        handle = page_path.split('/')[1][1:]
        if str(author.get('handle', '')).casefold() != handle.casefold():
            raise ValueError('TikTok 作品与发布者账号不一致')
        homepage = f'https://www.tiktok.com/@{handle}'
    elif platform in ('Rule34', 'Danbooru'):
        return [dict(name=name.strip(), links=[], platforms=[platform])]
    else:
        handle = author.get('handle', '')
        if not isinstance(handle, str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,100}', handle) or handle in ('.', '..'):
            raise ValueError('Tenor发布者账号无效')
        homepage = f'https://tenor.com/users/{handle}'
    return [dict(name=name.strip(), links=[dict(url=homepage, alias=f'{platform}主页')], platforms=[platform])]


def _capture_page(source):
    if not isinstance(source, str) or len(source) > 4096:
        raise ValueError("作品地址无效")
    url = urlsplit(source)
    pixiv = url.scheme == 'https' and url.hostname == 'www.pixiv.net' and re.fullmatch(r'/(?:[a-z]{2}/)?artworks/\d+', url.path)
    x = url.scheme == 'https' and url.hostname == 'x.com' and re.fullmatch(r'/[A-Za-z0-9_]+/status/\d+', url.path)
    tenor = url.scheme == 'https' and url.netloc == 'tenor.com' and re.fullmatch(
        r'/(?:[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})*/)?view/(?:[^/]+-)?[0-9]+/?', url.path)
    rule34 = (url.scheme == 'https' and url.netloc == 'rule34.xxx'
              and url.path == '/index.php' and not url.fragment
              and re.fullmatch(r'page=post&s=view&id=[1-9][0-9]*', url.query))
    danbooru = (url.scheme == 'https' and url.netloc == 'danbooru.donmai.us' and not url.query
                and not url.fragment and re.fullmatch(r'/posts/[1-9][0-9]*', url.path))
    social = _social_page(url)
    if not (pixiv or x or tenor or rule34 or danbooru or social) or url.username or url.password:
        raise ValueError('请打开受支持站点的作品，再重新获取')
    platform = social[0] if social else ('Pixiv' if pixiv else 'X' if x else 'Rule34' if rule34
                                         else 'Danbooru' if danbooru else 'Tenor')
    if rule34:
        identity = parse_qs(url.query)['id'][0]
    elif platform == 'Bilibili':
        identity = url.path.rstrip('/') + (('?' + url.query) if url.query and url.query != 'p=1' else '')
    else:
        identity = re.search(r'[0-9]+/?$', url.path)[0].rstrip('/')
    return platform, platform + ':' + identity


def phone_work_link(value):
    """Build only direct HTTPS work URLs. Never navigate to arbitrary shared text."""
    if not isinstance(value, str) or len(value) > 4096 or re.search(r'[\s\\\x00-\x1f]', value):
        raise ValueError("请粘贴一条完整的作品链接")
    url = urlsplit(value)
    if url.scheme != 'https' or url.netloc.lower() != url.hostname:
        raise ValueError("请使用 HTTPS 作品详情页链接")
    host = {'twitter.com': 'x.com', 'www.twitter.com': 'x.com', 'www.x.com': 'x.com',
            'mobile.twitter.com': 'x.com', 'pixiv.net': 'www.pixiv.net',
            'www.rule34.xxx': 'rule34.xxx', 'm.bilibili.com': 'www.bilibili.com'}.get(url.hostname, url.hostname)
    path = url.path.rstrip('/')
    params = parse_qs(url.query, max_num_fields=100)
    query = ''
    if host == 'rule34.xxx':
        if params.get('page') != ['post'] or params.get('s') != ['view']:
            raise ValueError("请使用单帖详情链接")
        query = '?page=post&s=view&id=' + params.get('id', [''])[0]
    elif host == 'www.bilibili.com' and path.startswith('/video/') and 'p' in params:
        query = '?p=' + params['p'][0]
    elif host == 'x.com':
        path = re.sub(r'/(?:photo|video)/[0-9]+$', '', path)
    elif host == 'tenor.com':
        if not re.fullmatch(r'/[A-Za-z0-9_%./-]+', path) or '..' in path:
            raise ValueError("请使用 Tenor 动图详情链接")
    clean = 'https://' + host + path + query
    _, key = _capture_page(clean)
    return clean, key


def _work_selection(body, count):
    total = body.get('work_total', count)
    positions = body.get('work_positions', list(range(1, count + 1)))
    if (type(total) is not int or not count <= total <= 1000 or not isinstance(positions, list)
            or len(positions) != count or any(type(p) is not int or not 1 <= p <= total for p in positions)
            or positions != sorted(set(positions))):
        raise ValueError('作品选择的序号或总数无效')
    return total, positions


class CaptureService:
    def request_phone_link(self, device, value):
        url, key = phone_work_link(value)
        with self.lock:
            version = self.bridge_diagnostic.get('extension_version', '')
            if (self.bridge_queue is None or not re.fullmatch(r'\d+\.\d+\.\d+', version)
                    or tuple(map(int, version.split('.'))) < (1, 16, 0)):
                raise ValueError("请在电脑 Chrome 启用并重新加载 1.16.0 或更新版采集扩展")
            cutoff = time.monotonic() - 1800
            self.phone_links = {k: job for k, job in self.phone_links.items() if job['started'] >= cutoff}
            if self.phone_link_status(device).get('pending'):
                raise ValueError("上一个链接仍在获取，请稍后再试")
            ticket = secrets.token_hex(16)
            self.send_bridge('phone_link', url=url, ticket=ticket)
            self.phone_links[device] = dict(ticket=ticket, key=key, started=time.monotonic(),
                                            pending=True, message='正在电脑 Chrome 打开作品…')
            return self.phone_link_status(device)

    def phone_link_status(self, device):
        with self.lock:
            job = self.phone_links.get(device)
            if not job:
                return {}
            if job['pending'] and time.monotonic() - job['started'] > (1800 if job.get('received') else 90):
                job.update(pending=False, message='获取超时，请检查电脑扩展和待导入列表后重试。')
            return dict(pending=job['pending'], message=job['message'])

    def phone_link_event(self, ticket, event):
        messages = {'reading': '正在读取作品并下载原件…', 'draft': '已有待导入草稿，可在列表中接手。',
                    'saved': '此作品已入库，可在媒体库查看。', 'partial': '部分媒体已入库，请在电脑扩展中选择剩余项。',
                    'busy': '电脑正在获取其他作品，请稍后重试。', 'ready': '获取完成，请在电脑待导入列表中打开。',
                    'failed': '未能获取，请检查作品链接、电脑端登录和网络后重试。'}
        with self.lock:
            for job in self.phone_links.values():
                if job['ticket'] == ticket and job['pending'] and event in messages:
                    job.update(message=messages[event], pending=event == 'reading', received=True)

    def work_status(self, body):
        source = body.get('source_url')
        _, key = _capture_page(source)
        total = body.get('total', 0)
        if type(total) is not int or not 0 <= total <= 1000:
            raise ValueError('作品项数无效')
        found = self.db.capture_members(key, source)
        known = {row['position']:row['media_id'] for row in found if row['position']}
        ids = list(dict.fromkeys(row['media_id'] for row in found))
        legacy = {row['media_id'] for row in found if not row['position']} - set(known.values())
        count = len(known) + len(legacy)
        total = total or max((row['total'] for row in found), default=0)
        with self.lock:
            drafts = [uid for uid, upload in self.uploads.items() if upload.get('work_key') == key
                      and upload['state'] == 'uploading' and upload.get('files')]
            owners = {uid:self.uploads[uid].get('editor_page','') for uid in drafts}
        state = 'none'
        if count:
            if not total or count > total or any(position > total for position in known):
                state = 'linked'
            else:
                state = 'partial' if count < total else 'saved'
        return dict(state=state, count=count, total=total, positions=known, media_ids=ids, drafts=drafts, draft_owners=owners)

    def record_capture_diagnostic(self, body):
        events=body.get('events',[])
        if not isinstance(events,list) or len(events)>30:
            raise ValueError('诊断事件过多')
        for item in events:
            if not isinstance(item,dict): raise ValueError('诊断事件无效')
            metrics=item.get('metrics',{})
            if not isinstance(metrics,dict) or len(metrics)>80 or any(not re.fullmatch(r'[a-zA-Z0-9_]{1,60}',str(k)) or not isinstance(v,(bool,int,float,str,type(None))) or isinstance(v,str) and len(v)>160 for k,v in metrics.items()):
                raise ValueError('诊断指标无效')
            self.diagnostics.event('capture.browser',phase=str(item.get('phase',''))[:80],site=str(item.get('site',''))[:20],capture_id=str(item.get('capture_id',''))[:50],post_id=str(item.get('post_id',''))[:30],version=str(item.get('version',''))[:30],metrics=metrics,error=str(item.get('error',''))[:1000])

    def capture_prepare(self, body):
        source = body.get('source_url', '')
        platform, work_key = _capture_page(source)
        url = urlsplit(source)
        pixiv, x, tenor, rule34, danbooru = (platform == name for name in ('Pixiv','X','Tenor','Rule34','Danbooru'))
        social = _social_page(url)
        assets = body.get('assets')
        legacy = assets is None
        if legacy:
            if not pixiv or body.get('page_count') != 1 or body.get('illust_type') == 2:
                raise ValueError('多图/动图需要更新Chrome扩展，不能只保存预览图')
            assets = [dict(url=body.get('image_url', ''), kind='image')]
        if not isinstance(assets, list) or not 1 <= len(assets) <= 1000:
            raise ValueError('作品资源数量必须在1至1000项之间')
        if tenor and len(assets) != 1:
            raise ValueError('每个 Tenor 详情页只能采集一张动图')
        if rule34 and (len(assets) != 1 or body.get('page_count') != 1):
            raise ValueError('每个 Rule34 详情页只能采集一份原始文件')
        if danbooru and (len(assets) != 1 or body.get('page_count') != 1):
            raise ValueError('每个 Danbooru 详情页只能采集一份原始文件')
        if social:
            kinds = [asset.get('kind') if isinstance(asset, dict) else None for asset in assets]
            if social[1] == 'image':
                if any(k != 'image' for k in kinds) or body.get('page_count') != len(assets):
                    raise ValueError('未取得完整的作品图片')
            elif kinds != ['video'] and not (platform == 'Bilibili' and kinds == ['video', 'audio']):
                raise ValueError('未取得当前作品完整的视频或音轨')
        animation = body.get('animation')
        if animation is not None:
            delays = animation.get('delays') if isinstance(animation, dict) else None
            if not pixiv or not _valid_delays(delays, len(assets)):
                raise ValueError('动图帧时序无效')
        checked = []
        for i, asset in enumerate(assets):
            if not isinstance(asset, dict):
                raise ValueError('作品资源信息无效')
            address = asset.get('url', '')
            resource = urlsplit(address)
            kind = asset.get('kind', 'image')
            capture_type = asset.get('capture_type', kind)
            valid = resource.scheme == 'https' and not resource.username and not resource.password
            if social:
                suffix, address = _social_asset(platform, resource, kind)
            elif rule34:
                suffix = _rule34_suffix(resource, kind, capture_type)
            elif danbooru:
                suffix = _danbooru_suffix(resource, kind, capture_type)
            elif pixiv:
                valid = valid and (resource.hostname or '').endswith('.pximg.net') and '/img-original/' in resource.path and kind == 'image'
            elif tenor:
                valid = (valid and kind == 'image' and resource.netloc in ('media.tenor.com', 'media1.tenor.com')
                         and re.fullmatch(r'/(?:m/)?[\w-]+/[^/]+\.gif', resource.path, re.IGNORECASE))
            elif kind == 'image':
                valid = valid and resource.hostname == 'pbs.twimg.com' and resource.path.startswith('/media/') and parse_qs(resource.query).get('name') == ['orig']
            elif kind == 'video':
                valid = valid and resource.hostname == 'video.twimg.com' and resource.path.lower().endswith('.mp4')
            else:
                valid = False
            if not valid:
                raise ValueError('未取得原始资源地址，未使用预览图代替')
            if not (social or rule34 or danbooru):
                if kind == 'video':
                    suffix = '.mp4'
                elif pixiv or tenor:
                    suffix = Path(resource.path).suffix.lower()
                else:
                    suffix = '.' + parse_qs(resource.query).get('format', ['jpg'])[0]
                if suffix not in ('.jpg', '.jpeg', '.png', '.webp', '.gif', '.mp4'):
                    raise ValueError('不支持的采集资源格式')
            width, height = asset.get('width', 0), asset.get('height', 0)
            if any(type(v) is not int or v < 0 or v > 100000 for v in (width, height)):
                raise ValueError('原始资源尺寸无效')
            if tenor and not (width and height):
                raise ValueError('缺少 Tenor 动图原始尺寸')
            is_x_animation = bool(x and kind == 'video' and capture_type == 'animation')
            checked.append(dict(url=address, kind=kind, is_x_animation=is_x_animation, capture_type=capture_type,
                                filename=Path(resource.path).name if legacy else f'{i:04d}{suffix}', width=width, height=height))
            if danbooru:
                size = asset.get('size', 0)
                if type(size) is not int or not 0 <= size <= (512 if kind == 'video' else 64) * 1024**2:
                    raise ValueError('Danbooru 原文件超出采集大小限制')
                checked[-1]['size'] = size
                timing = asset.get('ugoira_delays')
                if suffix == '.zip' and timing is not None:
                    if not isinstance(timing, list) or not _valid_delays(timing, len(timing)):
                        raise ValueError('Danbooru 动图的帧时序无效')
                    checked[-1]['ugoira_delays'] = timing
        if animation and len({asset['url'] for asset in checked}) != len(checked):
            raise ValueError('动图原始帧地址重复，请更新扩展后重新采集')
        direct_ugoira_gif = pixiv and body.get('illust_type') == 2 and not animation
        if direct_ugoira_gif:
            path = urlsplit(checked[0]['url']).path.lower()
            if (len(checked) != 1 or body.get('page_count') != 1 or not path.endswith('.gif')
                    or re.search(r'_ugoira\d+\.gif$', path)):
                raise ValueError('缺少整张 GIF 或动图原始帧和时序')
        if pixiv and not legacy and not animation and body.get('page_count') != len(checked):
            raise ValueError('未取得完整作品，页数不一致')
        if rule34 and 'authors' in body:
            entries = body['authors']
            if not isinstance(entries, list) or len(entries) > 2000:
                raise ValueError('Rule34 作者列表无效')
            authors = []
            seen = set()
            for entry in entries:
                for author in _capture_authors(platform, entry, url.path):
                    name_key = author['name'].casefold()
                    if name_key not in seen:
                        authors.append(author)
                        seen.add(name_key)
        else:
            authors = _capture_authors(platform, body.get('author', {}), url.path)
        logical_count = 1 if animation or checked[-1]['kind'] == 'audio' else len(checked)
        work_total, positions = _work_selection(body, logical_count)
        description = str(body.get('description', ''))[:100000]
        tags = body.get('tags', [])
        if not isinstance(tags, list) or len(tags) > 2000 or any(not isinstance(t, str) or not t.strip() or len(t) > 300 for t in tags):
            raise ValueError('作品标签无效或过多')
        title = re.split(r'(?<=[。！？])|(?<=[.!?])(?=\s)|[\r\n]', description.strip(), maxsplit=1)[0][:300] if x else str(body.get('title', ''))[:300]
        from ..media_time import normalize_published_at
        links = [dict(url=source, alias=f'{platform}作品')]
        if checked[0]['url']:
            links.append(dict(url=checked[0]['url'], alias='原始资源'))
        row = dict(alias=title, description=description, notes='', favorite=False, published_at=normalize_published_at(body.get('published_at')),
                   original_name=checked[0]['filename'], links=links,
                   tags=[dict(name=t, category_name='') for t in tags],
                   authors=authors)
        trace=str(body.get('capture_id',''))[:50]
        self.diagnostics.event('capture.prepared',capture_id=trace,site=platform.lower(),metrics=dict(assets=len(checked),published_at=bool(row.get('published_at'))))
        with self.lock:
            ticket = body.get('phone_ticket')
            if ticket:
                job = next((j for j in self.phone_links.values() if j['ticket'] == ticket and j['pending']), None)
                if not job or job['key'] != work_key or job.get('claimed'):
                    raise ValueError("作品与手机请求不符或请求已结束")
            result = self.upload_start()
            if ticket:
                job['claimed'] = True
                self.uploads[result['upload_id']]['phone_ticket'] = ticket
            self.uploads[result['upload_id']].update(work_key=work_key, work_total=work_total, work_positions=positions, capture=row, capture_site=platform.lower(), capture_id=trace, assets=checked, animation=animation, require_animated_gif=bool(tenor or direct_ugoira_gif), state='capturing')
        return {**result, 'files': [a['filename'] for a in checked]}

    def capture_upload(self, uid, index, stream, length):
        with self.lock:
            upload = self.uploads[uid]
            if upload['state'] != 'capturing' or not 0 <= index < len(upload['assets']):
                raise ValueError('采集资源索引或状态无效')
            asset = upload['assets'][index]
            limit = (512 if asset['kind'] in ('video', 'audio') else 64) * 1024**2
            if not 0 < length <= limit or upload.get('capture_bytes', 0) + length > 1024**3:
                raise ValueError('采集资源超出大小限制（图片64MiB、视频512MiB、作品1GiB）')
            if asset.get('size') and length != asset['size']:
                raise ValueError('下载大小与 Danbooru 原文件信息不符，请重新获取')
            result = self.upload_file(uid, asset['filename'], stream, length)
            upload['capture_bytes'] = upload.get('capture_bytes', 0) + length
            return result

    def capture_finish(self, uid):
        self.diagnostics.event('capture.finish',capture_id=self.uploads.get(uid,{}).get('capture_id') or uid)
        with self.lock:
            upload = self.uploads[uid]
            files = [upload['root'] / a['filename'] for a in upload['assets']]
            if upload['state'] != 'capturing' or len(upload['files']) != len(files) or any(not f.is_file() for f in files):
                raise ValueError('作品资源尚未接收完整')
            open_editor = not upload.get('phone_ticket') and not any(
                other is not upload and (
                    other['state'] in ('processing', 'importing')
                    or (other['state'] == 'uploading' and bool(other['files']))
                )
                for other in self.uploads.values()
            )
            upload['state'] = 'processing'
        site = upload['capture_site']
        danbooru_zip = site == 'danbooru' and files[0].suffix == '.zip'

        def process(cancel=None):
            frames, decoded = [], 0
            image_formats = {}
            assets = upload['assets']
            delays = upload['animation']['delays'] if upload['animation'] else None
            def cancelled():
                return self.closed or (cancel is not None and cancel.is_set())
            try:
                if assets[-1]['kind'] == 'audio':
                    files[:] = [_join_bilibili_tracks(*files, cancelled)]
                for path, asset in zip(files, assets):
                    if cancelled():
                        raise ValueError('已取消采集处理')
                    if danbooru_zip:
                        delays = _read_danbooru_frames(path, asset, frames, cancelled)
                    elif asset['kind'] == 'image':
                        with Image.open(path) as image:
                            if image.format not in ('PNG', 'JPEG', 'WEBP', 'GIF') and not (site == 'danbooru' and image.format == 'AVIF'):
                                raise ValueError('采集图片格式无效')
                            if path.suffix == '.img':
                                image_formats[path] = {'PNG':'.png', 'JPEG':'.jpg', 'WEBP':'.webp', 'GIF':'.gif'}[image.format]
                            if site == 'bilibili' and Image.registered_extensions().get(path.suffix) != image.format:
                                raise ValueError('下载图片格式与正文原图信息不符')
                            if site in ('rule34', 'danbooru'):
                                if Image.registered_extensions().get(path.suffix) != image.format:
                                    raise ValueError('下载图片编码与原文件格式不符')
                                apng = image.get_format_mimetype() == 'image/apng'
                                if site == 'rule34' and apng:
                                    raise ValueError('Rule34 暂不支持 APNG 动图')
                                animated = image.format == 'GIF' or apng or (image.format == 'AVIF' and image.is_animated)
                                if image.format == 'WEBP':
                                    animated = importer.webp_animation_flag(path)
                                    if animated is None or (not animated and image.is_animated):
                                        raise ValueError('无法验证 WebP 原文件类型')
                                captured_type = 'animation' if animated else 'image'
                                if captured_type != asset['capture_type']:
                                    raise ValueError('下载的作品与所选的图片或动图类型不符')
                            if path.suffix.lower() == '.gif' and image.format != 'GIF':
                                raise ValueError('下载的文件与声明的 GIF 格式不符')
                            if upload['require_animated_gif'] and not image.is_animated:
                                raise ValueError('作品必须是多帧 GIF 动图')
                            if upload['require_animated_gif'] or (site in ('rule34', 'danbooru') and image.format == 'GIF'):
                                with path.open('rb') as raw:
                                    raw.seek(-1, 2)
                                    if raw.read(1) != b';':
                                        raise ValueError('动图下载不完整，请重新获取')
                            width, height = image.size
                            if (asset['width'] and width != asset['width']) or (asset['height'] and height != asset['height']):
                                raise ValueError('下载图片尺寸与原图信息不符，未保存较小预览图')
                            if upload['animation']:
                                decoded += width * height * 4
                                if decoded > 256 * 1024**2 or (frames and image.size != frames[0].size):
                                    raise ValueError('动图帧尺寸不一致或解码总量超过256MiB')
                                frames.append(image.convert('RGBA'))
                            else:
                                image.verify()
                    elif site in ('tiktok', 'bilibili', 'rule34', 'danbooru'):
                        _verify_social_video(path, asset)
                    else:
                        if not paths.find_tool('ffprobe'):
                            raise ValueError('视频采集需要现有ffprobe，请先配置音视频工具')
                        width, height, duration = importer.probe_media(path, 'video')
                        if not width or not height or duration is None:
                            raise ValueError('视频验证失败，未保存视频预览图')
                if frames:
                    output = upload['root'] / 'animation.webp'
                    frames[0].save(output, 'WEBP', save_all=True, append_images=frames[1:], duration=delays, loop=0, lossless=True, quality=100, method=4)
                    files[:] = [output]
                # Some sources distribute animations as frames or MP4. Keep their verified
                # classification with the staged file even if the user reorders the draft.
                animations = set(files) if frames else {
                    path for path, asset in zip(files, assets)
                    if asset['is_x_animation'] or (site == 'danbooru' and asset['capture_type'] == 'animation')
                }
                # Generated media have different content from their uploaded tracks or frames.
                generated = {path: paths.sha256_prefix(path, 64, cancel) for path in files
                             if path not in upload['digests']}
                with self.lock:
                    upload['digests'].update(generated)
                    for path in generated:
                        upload['received_at'][path] = import_drafts.receipt_time()
                    for i, path in enumerate(files):
                        if path in image_formats:
                            target = path.with_suffix(image_formats[path])
                            path.rename(target)
                            upload['digests'][target] = upload['digests'].pop(path)
                            upload['received_at'][target] = upload['received_at'].pop(path)
                            assets[i]['filename'] = target.name
                            files[i] = target
                    upload['animation_files'] = animations
                    upload['capture_files'] = tuple(files)
                    upload['files'] = files
                    import_drafts.save_members(upload)
                    upload['sealed'] = True
                    upload['state'] = 'uploading'
                    upload['pending_capture'] = True
                    upload['capture_auto_open'] = open_editor
                    if upload.get('phone_ticket'):
                        upload['manual_claim'] = True
                        self.phone_link_event(upload['phone_ticket'], 'ready')
                    self.bridge_error = ''
            except Exception as exc:
                with self.lock:
                    upload['state'] = 'capturing'
                if isinstance(exc, (OSError, Image.DecompressionBombError)):
                    raise ValueError('原始媒体解码失败，请检查作品资源') from exc
                raise
            finally:
                for frame in frames:
                    frame.close()
        if upload['animation'] or danbooru_zip or any(a['kind'] == 'video' for a in upload['assets']):
            def work(cancel, progress, tid):
                try:
                    if cancel.is_set():
                        raise ValueError('已取消采集处理')
                    process(cancel)
                    return dict(upload_id=uid, open_editor=open_editor)
                except Exception as exc:
                    self.report_capture_error(self.error_message(exc))
                    self.release_upload(uid)
                    raise
            with self.lock:
                try:
                    task = self.submit('处理采集作品', work, private=True)
                except Exception:
                    upload['state'] = 'capturing'
                    raise
                self.tasks[task['task_id']]['on_cancel'] = lambda: self.release_upload(uid)
                self.tasks[task['task_id']]['capture_upload'] = uid
            return dict(upload_id=uid, open_editor=open_editor, **task)
        process()
        return dict(upload_id=uid, open_editor=open_editor)

    def capture_result(self, task_id, uid):
        with self.lock:
            task = self.tasks.get(task_id)
            if not task or not uid or task.get('capture_upload') != uid:
                raise FileNotFoundError('采集处理任务不存在')
            if task['status'] in ('queued', 'running'):
                return {'pending': True}
            if task['status'] != 'completed':
                raise ValueError(task['message'])
            return task['result']

    def capture_items(self, upload):
        rows = []
        retained = set(upload['files'])
        files = upload['capture_files']
        for i, f in enumerate(files):
            if f not in retained:
                continue
            row = copy.deepcopy(upload['capture'])
            kind = 'animation' if f in upload.get('animation_files', ()) else importer.media_type_for(f)
            row.update(file=f.relative_to(upload['root']).as_posix(), original_name=f.name, media_type=kind)
            if upload.get('work_total', len(files)) > 1:
                row['alias'] = f"{row['alias']} · {upload['work_positions'][i]}"[:300]
                if upload['assets'][i]['url']:
                    row['links'][1] = dict(url=upload['assets'][i]['url'], alias='原图')
            if upload.get('avatar'):
                for author in row['authors']:
                    author['avatar_preview'] = '/staged-avatar/' + upload['root'].name.removeprefix('upload_')
            rows.append(row)
        return rows
