"""Bounded, asynchronous diagnostic events. No request bodies or credentials."""
import json
import logging
import queue
import re
import threading
from collections import deque
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import urlsplit

from . import paths


class DiagnosticLog:
    def __init__(self, directory=None, max_bytes=2 * 1024 * 1024, backups=2):
        self.root = Path(directory) if directory else paths.DATA_DIR / "logs"
        self.error = ""
        try: self.root.mkdir(parents=True, exist_ok=True)
        except OSError as exc: self.error = type(exc).__name__
        self.file = self.root / "application.log"
        self.backups = backups
        self.handler = RotatingFileHandler(self.file, maxBytes=max_bytes, backupCount=backups, encoding="utf-8", delay=True)
        self.handler.setFormatter(logging.Formatter("%(message)s"))
        self.handler.handleError = lambda record: setattr(self, "error", "write_failed")
        self.queue = queue.Queue(maxsize=512)
        self.secrets = ()
        self.dropped = 0
        self.memory = deque(maxlen=500)
        self.closed = False
        self.thread = threading.Thread(target=self._run, name="diagnostic-log", daemon=True)
        self.thread.start()

    def _scrub(self, value, depth=0):
        if depth > 3:
            return "…"
        if isinstance(value, dict):
            return {str(k)[:60]: self._scrub(v, depth + 1) for k, v in list(value.items())[:50]
                    if not re.search(r"token|key|cookie|authorization|password|body|content|text|headers", str(k), re.I)}
        if isinstance(value, (bool, int, float)) or value is None:
            return value
        return self.safe_text(value)

    def safe_text(self, value):
        value = str(value)[:4000]
        for secret in self.secrets:
            if secret:
                value = value.replace(secret, "[redacted]")
        def hide_url(match):
            try:
                url = urlsplit(match[0])
                return f"{url.scheme}://{url.hostname or ''}{url.path}" + ("?[redacted]" if url.query else "")
            except ValueError:
                return "[url]"
        value = re.sub(r"https?://[^\s<>\"']+", hide_url, value)
        value = re.sub(r"(?i)\b(bearer\s+)[\w.~-]+", r"\1[redacted]", value)
        value = re.sub(r"(?i)\b(token|key|cookie|authorization|password)\s*[:=]\s*[^\s,;]+", r"\1=[redacted]", value)
        return value

    def event(self, event, level="INFO", **fields):
        if self.closed:
            return
        allowed = {"phase", "site", "capture_id", "post_id", "route", "status", "reason", "error", "error_type", "trace", "metrics", "count", "version", "task_id", "kind"}
        record = {"time": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), "level": level,
                  "event": str(event)[:80], **self._scrub({k: v for k, v in fields.items() if k in allowed})}
        line = json.dumps(record, ensure_ascii=False, allow_nan=False)
        if len(line.encode("utf-8")) > 16 * 1024:
            record = {k: record[k] for k in ("time", "level", "event")}
            record["reason"] = "event_fields_exceeded_limit"
            line = json.dumps(record, ensure_ascii=False)
        try:
            self.queue.put_nowait(("write", line, None))
        except queue.Full:
            self.dropped += 1

    def _run(self):
        while True:
            action, content, done = self.queue.get()
            try:
                if action == "stop":
                    return
                if action == "write":
                    self.memory.append(content)
                    self.handler.handle(logging.LogRecord("media-manager", logging.INFO, "", 0, content, (), None))
                elif action == "clear":
                    self.handler.acquire()
                    try:
                        if self.handler.stream:
                            self.handler.stream.close()
                            self.handler.stream = None
                        for index in range(self.backups + 1):
                            target = self.file if index == 0 else self.file.with_name(self.file.name + f".{index}")
                            target.unlink(missing_ok=True)
                        self.error = ""
                        self.memory.clear()
                    finally:
                        self.handler.release()
                else:
                    self.handler.flush()
            except OSError as exc:
                self.error = type(exc).__name__
            finally:
                if done:
                    done.set()
                self.queue.task_done()

    def _control(self, action):
        if self.closed:
            return
        done = threading.Event()
        try: self.queue.put((action, None, done), timeout=2)
        except queue.Full: raise ValueError("日志队列繁忙，请稍后重试") from None
        if not done.wait(3):
            raise ValueError("日志仍在处理中，请稍后重试")
        if action == "clear" and self.error:
            raise ValueError("无法清除日志，请检查日志目录权限")

    def disk_bytes(self):
        """Size of the current log and its bounded set of rotated files."""
        total = 0
        for index in range(self.backups + 1):
            path = self.file if not index else self.file.with_name(f"{self.file.name}.{index}")
            try:
                total += path.stat().st_size
            except FileNotFoundError:
                continue
            except OSError:
                return None
        return total

    def snapshot(self, limit=200):
        limit = max(1, min(500, int(limit)))
        self._control("flush")
        if self.error:
            lines=list(self.memory)[-limit:]
            raw="\n".join(lines).encode('utf-8')
            text=raw[-256*1024:].decode('utf-8',errors='ignore')
            if len(raw)>256*1024:text=text.partition('\n')[2]
            return {"text": text, "count": len(text.splitlines()), "dropped": self.dropped, "error": self.error}
        chunks, remaining = [], 256 * 1024
        self.handler.acquire()
        try:
            for index in range(self.backups + 1):
                target = self.file if not index else self.file.with_name(self.file.name + f".{index}")
                if target.is_file() and remaining:
                    with target.open("rb") as stream:
                        size = stream.seek(0, 2)
                        start = max(0, size - remaining)
                        stream.seek(start)
                        raw = stream.read(remaining)
                        remaining -= len(raw)
                    text = raw.decode("utf-8", errors="ignore")
                    if start:
                        text = text.partition("\n")[2]
                    chunks.insert(0, text)
        finally:
            self.handler.release()
        lines = "".join(chunks).splitlines()[-limit:]
        return {"text": "\n".join(lines), "count": len(lines), "dropped": self.dropped, "error": self.error}

    def clear(self):
        self._control("clear")
        self.dropped = 0

    def close(self):
        if self.closed:
            return
        self._control("stop")
        self.closed = True
        self.thread.join(timeout=3)
        self.handler.close()
