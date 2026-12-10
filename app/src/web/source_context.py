"""Validate legacy source metadata for backups and edits; no comment collection."""
import re
from urllib.parse import urlsplit


def normalize_source_context(value):
    if value in (None, {}):
        return {}
    if not isinstance(value, dict) or value.get('site') != 'x':
        raise ValueError('网站浏览资料无效')
    source = value.get('url', '')
    url = urlsplit(source)
    match = re.fullmatch(r'/[A-Za-z0-9_]+/status/(\d+)', url.path)
    if url.scheme != 'https' or url.hostname != 'x.com' or not match or url.username or url.password:
        raise ValueError('X作品来源无效')
    values = value.get('comments', [])
    if not isinstance(values, list) or len(values) > 5:
        raise ValueError('最多保存5条评论快照')
    result, seen = [], set()
    for comment in values:
        if not isinstance(comment, dict):
            raise ValueError('评论信息无效')
        cid, parent = comment.get('id'), comment.get('parent_id')
        handle, name, text, likes = (comment.get(k) for k in ('handle', 'name', 'text', 'likes'))
        if not isinstance(cid, str) or not cid.isdigit() or parent != match[1] or cid == parent or cid in seen:
            raise ValueError('评论归属无效或重复')
        if not isinstance(handle, str) or not re.fullmatch(r'[A-Za-z0-9_]{1,30}', handle):
            raise ValueError('评论发布者账号无效')
        if not isinstance(name, str) or not 1 <= len(name) <= 300 or not isinstance(text, str) or not text.strip() or len(text) > 10000 or type(likes) is not int or not 0 <= likes <= 10**12:
            raise ValueError('评论内容或点赞数无效')
        seen.add(cid)
        result.append(dict(id=cid,parent_id=parent,handle=handle,name=name,text=text,likes=likes,url=f'https://x.com/{handle}/status/{cid}'))
    captured = value.get('captured_at', '')
    if not isinstance(captured, str) or len(captured) > 50:
        raise ValueError('采集时间无效')
    return dict(site='x',url=source,comments=sorted(result,key=lambda c:(-c['likes'],c['id'])),captured_at=captured)
