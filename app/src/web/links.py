"""Validated HTTP links and bounded favicon fetching, no third-party service."""
import io
import ipaddress
import socket
from html.parser import HTMLParser
from urllib.parse import urlsplit, urlunsplit, urljoin
from urllib.request import Request, build_opener, HTTPRedirectHandler, ProxyHandler
from PIL import Image

def normalize_links(rows):
    if not isinstance(rows,list) or len(rows)>30: raise ValueError("最多保存30个链接")
    result=[]
    for row in rows:
        url=str(row.get("url", "")).strip()
        if not url: continue
        parts=urlsplit(url)
        if parts.scheme not in ("http","https") or not parts.hostname or parts.username or parts.password or len(url)>4096:
            raise ValueError("请填写有效的 http/https 链接")
        alias=str(row.get("alias", "")).strip()
        if len(alias)>300: raise ValueError("链接别名过长")
        url=urlunsplit(parts)
        if url not in {r["url"] for r in result}: result.append(dict(url=url,alias=alias))
    return result

def public_url(url):
    parts=urlsplit(url)
    if parts.scheme not in ("http","https") or not parts.hostname or parts.username or parts.password or parts.port not in (None,80,443):
        raise ValueError("网站图标地址无效")
    addresses=socket.getaddrinfo(parts.hostname,parts.port or (443 if parts.scheme=="https" else 80),type=socket.SOCK_STREAM)
    if not addresses or any(not ipaddress.ip_address(a[4][0]).is_global for a in addresses):
        raise ValueError("不获取内网地址的网站图标")
    return url

class Redirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(req,fp,code,msg,headers,public_url(newurl))

class Icons(HTMLParser):
    def __init__(self): super().__init__(); self.urls=[]
    def handle_starttag(self, tag, attrs):
        attrs=dict(attrs)
        if tag=="link" and "icon" in attrs.get("rel","").lower() and attrs.get("href"): self.urls.append(attrs["href"])

def read_public(url, limit):
    opener=build_opener(ProxyHandler({}),Redirect())
    with opener.open(Request(public_url(url),headers={"User-Agent":"MediaFilesManager/1.0"}),timeout=5) as response:
        data=response.read(limit+1)
        if len(data)>limit: raise ValueError("网站响应过大")
        return data

def png_image(data, maximum=128):
    with Image.open(io.BytesIO(data)) as image:
        if image.width*image.height>16000000: raise ValueError("图片过大")
        image.thumbnail((maximum,maximum))
        image=image.convert("RGBA")
        output=io.BytesIO(); image.save(output,"PNG")
        return output.getvalue(),"image/png"

def fetch_icon(host):
    base="https://"+host+"/"
    urls=[]
    try:
        parser=Icons(); parser.feed(read_public(base,512*1024).decode("utf-8",errors="replace"))
        urls=[urljoin(base,p) for p in parser.urls[:5]]
    except Exception: pass
    for url in urls+[urljoin(base,"favicon.ico")]:
        try: return png_image(read_public(url,1024*1024))
        except Exception: pass
    return None,None
