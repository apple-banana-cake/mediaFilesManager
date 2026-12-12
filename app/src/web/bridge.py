"""Authenticated loopback extension bridge; bounded RFC6455 text messages."""
import base64
import hashlib
import json
import queue
import secrets
import socket
import struct
import time

from .. import settings

# Chrome derives the installed extension's stable ID from its manifest public key.
CAPTURE_EXTENSION_ORIGIN = "chrome-extension://iaimeakcdgmoglolipnmgnodnibdaaca"

def websocket(handler, service):
    key=handler.headers.get("Sec-WebSocket-Key","")
    try:
        if len(base64.b64decode(key,validate=True))!=16: raise ValueError()
    except (ValueError, TypeError) as exc: raise ValueError("WebSocket握手无效") from exc
    handler.send_response(101)
    handler.send_header("Upgrade","websocket")
    handler.send_header("Connection","Upgrade")
    handler.send_header("Sec-WebSocket-Accept",base64.b64encode(hashlib.sha1((key+"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode())
    handler.end_headers()
    outgoing=queue.Queue(maxsize=8)
    service.bridge_queue=outgoing
    service.bridge_diagnostic=dict(phase="connected",message="Chrome扩展已自动连接。",extension_version="")
    handler.connection.settimeout(1)
    def send(value):
        data=json.dumps(value).encode()
        handler.wfile.write(bytes([0x81,len(data)])+data if len(data)<126 else b"\x81\x7e"+struct.pack("!H",len(data))+data)
        handler.wfile.flush()
    # Use select so buffered readers never get stuck after a timed-out partial frame.
    import select
    def exact(count):
        data=b""
        while len(data)<count:
            part=handler.connection.recv(count-len(data))
            if not part: raise ConnectionError()
            data+=part
        return data
    reason=""
    sent_shortcut = None
    try:
        while not service.closed:
            shortcut = settings.get("capture_shortcut")
            if shortcut != sent_shortcut:
                send(dict(type="capture_shortcut", value=shortcut))
                sent_shortcut = shortcut
            try:
                while True: send(outgoing.get_nowait())
            except queue.Empty: pass
            ready,_,_=select.select([handler.connection],[],[],.15)
            if not ready: continue
            head=exact(2)
            if head[0]&15==8: break
            if head[0]!=0x81 or not head[1]&128: raise ValueError("不支持的WebSocket消息")
            length=head[1]&127
            if length==126: length=struct.unpack("!H",exact(2))[0]
            if length>8192: raise ValueError("桥接消息过大")
            mask=exact(4); raw=exact(length)
            body=json.loads(bytes(v^mask[i%4] for i,v in enumerate(raw)))
            service.bridge_seen=time.monotonic()
            if body.get("type")=="hello":
                service.bridge_diagnostic=dict(phase="connected",message="Chrome扩展已自动连接。",extension_version=str(body.get("version",""))[:40])
                service.diagnostics.event("bridge.connected",version=str(body.get("version",""))[:40])
            if body.get("error"): service.report_capture_error(body["error"])
            if body.get("type")=="ping": send(dict(type="pong"))
            if body.get("type") == "phone_link":
                service.phone_link_event(body.get("ticket"), body.get("event"))
    except (OSError, ValueError) as exc:
        reason=service.error_message(exc)
    finally:
        if service.bridge_queue is outgoing:
            service.bridge_queue=None
            service.diagnostics.event("bridge.disconnected", "WARNING")
            service.bridge_diagnostic=dict(phase="error",message="Chrome扩展连接已断开，正在等待自动重连。请确认Chrome仍在运行。"+reason,extension_version=service.bridge_diagnostic.get("extension_version",""))
        handler.close_connection=True
