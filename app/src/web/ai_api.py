"""User-selected AI endpoints. Credentials stay outside exported library settings."""
import base64
import hashlib
import ipaddress
import json
import os
import re
import tempfile
import threading
import time
import uuid
from collections import OrderedDict
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request

from .. import paths
from ..library_lock import LibraryLock
from . import ai_cache, ai_reasoning, ai_rules, ai_stream
from .ai_rules import NAMING_RULES

FORMAT_PRESETS = {
    "responses": {"label": "OpenAI Responses", "base": "https://api.openai.com/v1"},
    "anthropic": {"label": "Anthropic Messages", "base": "https://api.anthropic.com/v1"},
    "gemini": {"label": "Google Gemini", "base": "https://generativelanguage.googleapis.com/v1beta"},
    "ollama": {"label": "Ollama", "base": "http://localhost:11434/api"},
}
FORMATS = {*FORMAT_PRESETS, "chat"}
CATEGORIES = {"general": "一般", "character": "角色", "copyright": "所属作品", "artist": "画师", "meta": "元信息"}
BROWSE_CATEGORIES = {"情境", "主题"}
PROVIDER_NAMES = {
    "openai.com": "OpenAI", "anthropic.com": "Anthropic", "googleapis.com": "Google",
    "deepseek.com": "DeepSeek", "openrouter.ai": "OpenRouter", "groq.com": "Groq",
    "bigmodel.cn": "智谱", "dashscope.aliyuncs.com": "通义", "moonshot.cn": "月之暗面",
    "ollama.com": "Ollama", "localhost:11434": "Ollama", "127.0.0.1:11434": "Ollama",
    "[::1]:11434": "Ollama",
}


def provider_name(base, fmt):
    if fmt == "ollama":
        return "Ollama"
    address = urlsplit(base)
    host = (address.hostname or "").rstrip(".")
    if address.netloc.lower() in PROVIDER_NAMES:
        return PROVIDER_NAMES[address.netloc.lower()]
    for domain, name in PROVIDER_NAMES.items():
        if host == domain or host.endswith("." + domain):
            return name
    return host[:120]


def short(value, maximum):
    if not isinstance(value, str) or len(value) > maximum or any(ord(c) < 32 for c in value):
        raise ValueError("API 配置包含无效字符或过长内容")
    return value.strip()


def windows_key(value, *, encrypt):
    """Protect a key with the current Windows user's DPAPI credentials."""
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]

    buffer = ctypes.create_string_buffer(value)
    source = Blob(len(value), ctypes.cast(buffer, ctypes.c_void_p))
    output = Blob()
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    fn = crypt.CryptProtectData if encrypt else crypt.CryptUnprotectData
    fn.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.POINTER(Blob),
                   ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    if not fn(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(output)):
        raise ValueError("Windows 无法保护或读取这个密钥，请在当前账户重新输入")
    try:
        return ctypes.string_at(output.data, output.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(output.data))


def reveal_key(profile):
    if profile.get("protection") == "dpapi" and profile["key"]:
        if os.name != "nt":
            raise ValueError("这个密钥由 Windows 保护，请在当前系统重新填写")
        return windows_key(base64.b64decode(profile["key"]), encrypt=False).decode()
    return profile.get("key", "")


class Connections:
    def __init__(self):
        self.path = paths.DATA_DIR / "ai-connections.json"
        self.lock = threading.RLock()
        self.write_lock = LibraryLock(paths.DATA_DIR / ".ai-connections.lock")
        self.draft_tests = {}
        self.catalog_tests = OrderedDict()

    def read(self):
        try:
            return json.loads(self.path.read_text("utf-8"))
        except FileNotFoundError:
            return []

    def public(self):
        with self.lock:
            return [dict(id=p["id"], name=p["name"], provider=provider_name(p["base"], p["format"]), format=p["format"], base=p["base"],
                         model=p["model"], model_tests=p.get("model_tests", {}), has_key=bool(p["key"]), test_status=p.get("test_status", "untested"))
                    for p in self.read()]

    def resolve(self, data):
        with self.lock:
            saved = next((p for p in self.read() if p["id"] == data.get("id")), None)
        if data.get("id") and not saved:
            raise ValueError("此 API 已移除")
        profile = dict(saved or {"format": "responses"})
        for field, limit in (("format", 20), ("name", 120), ("base", 2048), ("model", 300)):
            if field in data:
                profile[field] = short(data[field], limit)
        fmt = profile["format"]
        if fmt not in FORMATS:
            raise ValueError("请选择支持的 API 格式")
        if fmt == "chat" and (not saved or saved["format"] != "chat"):
            raise ValueError("接入 OpenAI 聊天接口请选择 Responses，工具会自动兼容 Chat Completions")
        base = profile.get("base", "").rstrip("/")
        parsed = urlsplit(base)
        host = parsed.hostname or ""
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = host.lower() == "localhost"
        if not host or parsed.username is not None or parsed.password is not None or parsed.query or parsed.fragment or (
                parsed.scheme != "https" and not (parsed.scheme == "http" and loopback)):
            raise ValueError("请输入 HTTPS 服务地址，本机服务也可使用 HTTP。密钥请填在单独的输入框。")
        profile["base"] = base
        if "key" in data:
            profile["key"] = short(data["key"], 4096)
        elif saved and saved["key"] and (saved["base"] != base or saved["format"] != profile["format"]):
            raise ValueError("更换服务地址或协议后请重新填写密钥，或选择清除密钥")
        else:
            profile["key"] = reveal_key(profile)
        profile.pop("protection", None)
        profile.setdefault("model", "")
        return profile

    def change(self, data, delete=False):
        with self.lock, self.write_lock:
            profiles = self.read()
            used_receipt = None
            if delete:
                profiles = [p for p in profiles if p["id"] != data.get("id")]
            else:
                p = self.resolve(data)
                if not p.get("name"):
                    p["name"] = provider_name(p["base"], p["format"])
                if not p["model"]:
                    raise ValueError("连接尚未取得可用模型，请重新获取模型目录")
                previous = next((old for old in profiles if old["id"] == p.get("id")), None)
                stamp = self.test_key(p)
                status = "untested"
                if previous and self.matches_test(previous, stamp):
                    status = previous.get("test_status", "untested")
                receipt = data.get("test_id")
                recent = self.draft_tests.get(receipt) if isinstance(receipt, str) else None
                if recent and recent[0] == stamp:
                    status = recent[1]
                    used_receipt = receipt
                catalog = self.catalog_tests.get(data.get("catalog_id")) if isinstance(data.get("catalog_id"), str) else None
                if not previous or not self.same_endpoint(previous, p):
                    p.pop("model_tests", None)
                if catalog and not catalog["superseded"] and catalog["endpoint"] == self.endpoint_key(p) and not catalog["remaining"]:
                    p["model_tests"] = catalog["results"].copy()
                grade = p.get("model_tests", {}).get(p["model"])
                p["test_status"] = self.grade_status(grade) if grade else status
                if p["key"] and os.name == "nt":
                    p["key"] = base64.b64encode(windows_key(p["key"].encode(), encrypt=True)).decode("ascii")
                    p["protection"] = "dpapi"
                if not p.get("id"):
                    if len(profiles) >= 64:
                        raise ValueError("最多可保存 64 个 API")
                    p["id"] = uuid.uuid4().hex
                    profiles.append(p)
                else:
                    profiles = [p if old["id"] == p["id"] else old for old in profiles]
            self.write(profiles)
            if used_receipt is not None:
                self.draft_tests.pop(used_receipt)
            return {"profiles": self.public(), "id": None if delete else p["id"]}

    @staticmethod
    def test_key(profile):
        # Compare the effective inputs without retaining draft credentials in memory.
        fields = [profile.get(k, "") for k in ("id", "format", "base", "model", "key")]
        return hashlib.sha256(json.dumps(fields).encode()).digest()

    @staticmethod
    def endpoint_key(profile):
        return Connections.test_key(dict(profile, model=""))

    def same_endpoint(self, saved, profile):
        return self.matches_test(dict(saved, model=""), self.endpoint_key(profile))

    @staticmethod
    def grade_status(grade):
        return "failure" if grade == "failure" else "success"

    def begin_catalog(self, profile, names):
        receipt = uuid.uuid4().hex
        with self.lock:
            endpoint = self.endpoint_key(profile)
            if profile.get("id"):
                for run in self.catalog_tests.values():
                    if run["endpoint"] == endpoint:
                        run["superseded"] = True
            self.catalog_tests[receipt] = dict(endpoint=endpoint, superseded=False,
                results=dict.fromkeys(names), remaining=set(names))
            if len(self.catalog_tests) > 64:
                self.catalog_tests.popitem(last=False)
        return receipt

    def catalog_run(self, profile, receipt):
        with self.lock:
            run = self.catalog_tests.get(receipt) if isinstance(receipt, str) else None
            if not run or run["endpoint"] != self.endpoint_key(profile) or profile["model"] not in run["results"]:
                raise ValueError("连接或模型目录已变化，请重新测试全部模型")
            return run

    def finish_probe(self, profile, receipt, grade):
        with self.lock, self.write_lock:
            run = self.catalog_run(profile, receipt)
            run["results"][profile["model"]] = grade
            run["remaining"].discard(profile["model"])
            if run["remaining"] or run["superseded"] or not profile.get("id"):
                return
            profiles = self.read()
            saved = next((p for p in profiles if p["id"] == profile["id"]), None)
            if saved and self.same_endpoint(saved, profile):
                saved["model_tests"] = run["results"].copy()
                saved["test_status"] = (self.grade_status(saved["model_tests"][saved["model"]])
                    if saved["model"] in saved["model_tests"] else "untested")
                self.write(profiles)

    def matches_test(self, saved, stamp):
        try:
            return self.test_key(dict(saved, key=reveal_key(saved))) == stamp
        except ValueError:
            return False  # A migrated key may need to be re-entered.

    def record_test(self, profile, status, receipt=None):
        stamp = self.test_key(profile)
        with self.lock, self.write_lock:
            profiles = self.read()
            saved = next((p for p in profiles if p["id"] == profile.get("id")), None)
            if saved and self.matches_test(saved, stamp):
                if profile["model"] in saved.get("model_tests", {}):
                    saved["model_tests"][profile["model"]] = "vision" if status == "success" else "failure"
                    saved["test_status"] = status
                    self.write(profiles)
                elif saved.get("test_status") != status:
                    saved["test_status"] = status
                    self.write(profiles)
                return
            if not isinstance(receipt, str) or not 1 <= len(receipt) <= 64:
                return
            self.draft_tests[receipt] = (stamp, status)
            if len(self.draft_tests) > 128:
                del self.draft_tests[next(iter(self.draft_tests))]

    def write(self, profiles):
        with tempfile.NamedTemporaryFile(dir=self.path.parent, prefix=".ai-", delete=False, mode="w", encoding="utf-8") as f:
            temp = Path(f.name)
            try:
                json.dump(profiles, f, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            except BaseException:
                f.close()
                temp.unlink(missing_ok=True)
                raise
        try:
            os.replace(temp, self.path)
        finally:
            temp.unlink(missing_ok=True)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class AIConnectionError(ValueError):
    """A request to the selected provider failed."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class ResponsesUnavailable(AIConnectionError):
    """The provider rejected the Responses endpoint before inference."""


class CacheControlUnavailable(AIConnectionError):
    """A Messages-compatible gateway rejected the optional cache marker."""


class RememberedChatUnavailable(AIConnectionError):
    """A previously confirmed chat endpoint is no longer present."""


def unsupported_responses(status, body):
    message = body.decode("utf-8", "replace").lower()
    if status == 404:
        missing_model = re.search(r'(?:model|deployment)[^\n]{0,160}(?:not[_ ]?found|does not exist|not available)'
                                  r'|(?:unknown|unsupported|invalid)[ _](?:model|deployment)|模型[^\n]{0,80}不存在', message)
        return missing_model is None
    if status in (405, 501):
        return True
    if status not in (400, 422):
        return False
    return any(term in message for term in ("unsupported endpoint", "unknown endpoint", "unrecognized request url",
                                            "responses api is not supported", "does not support the responses api",
                                            "only supports chat completions", "use /v1/chat/completions",
                                            "not supported in the v1/responses endpoint",
                                            "invalid url (post /v1/responses)", "does not support /v1/responses"))


def request(p, path, body=None):
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    fmt = p["format"]
    original_path, original_body = path, body
    hints = p.get("protocol_hints")
    stream_key = (Connections.test_key(p), "no_stream")
    activity = p.get("activity") if body is not None and p.get("stream_supported", True) else None
    if activity and hints and hints.has(stream_key):
        activity = None
    if p.get("tag_organization") and p.get("activity") and body is not None:
        p["activity"]("connection", {"format": fmt, "effort": p.get("effort"), "stream": bool(activity)})
    if activity:
        if fmt == "gemini":
            path = path.removesuffix(":generateContent") + ":streamGenerateContent?alt=sse"
        else:
            body = dict(body, stream=True)
            if fmt == "chat" and urlsplit(p["base"]).hostname in ("api.openai.com", "api.deepseek.com"):
                body["stream_options"] = {"include_usage": True}
        headers["Accept"] = ("application/x-ndjson" if fmt=="ollama" else "text/event-stream") + ", application/json"
    if fmt == "anthropic":
        headers["anthropic-version"] = "2023-06-01"
    if p["key"]:
        if fmt == "anthropic":
            headers["x-api-key"] = p["key"]
        elif fmt == "gemini":
            headers["x-goog-api-key"] = p["key"]
        else:
            headers["Authorization"] = "Bearer " + p["key"]
    data = None if body is None else json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
    req = Request(p["base"] + "/" + path, data=data, headers=headers)
    if p.get("before_send"):
        p["before_send"]()
    try:
        full_review = (p.get("tag_organization") or p.get("batch_tagging")) and body is not None
        max_bytes = 16 * 1024 * 1024 if full_review else 2_000_000
        with build_opener(NoRedirect()).open(req, timeout=600 if full_review else 60) as response:
            streaming = activity and response.headers.get_content_type() in ("text/event-stream","application/x-ndjson","application/ndjson")
            if activity and p.get("tag_organization"):
                activity("transport", "stream" if streaming else "json")
            if streaming:
                return ai_stream.read_reply(response,fmt,activity,max_bytes,p.get("token_counts"),secret=p.get("key"))
            raw = response.read(max_bytes + 1)
        if len(raw) > max_bytes:
            raise ValueError("API 回复过大")
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise ValueError("API 回复格式无效")
        return result
    except HTTPError as exc:
        try:
            detail = exc.read(8192)
            unsupported = (path == "responses" and exc.code in (400, 404, 405, 422, 501)
                           and unsupported_responses(exc.code, detail))
            stream_rejected = (activity and exc.code in (400, 404, 405, 422, 501) and
                               (re.search(rb"(?:stream(?:ing)?[^\n]{0,60}(?:not supported|unsupported|not allowed)|(?:unsupported|unknown|unrecognized)[^\n]{0,50}\bstream\b)", detail, re.I)
                                or (fmt == "gemini" and exc.code in (404, 405, 501))))
        except OSError:
            detail = b""
            unsupported = stream_rejected = False
        finally:
            exc.close()
        detail_text = detail.decode("utf-8", errors="replace").strip()
        try:
            payload = json.loads(detail_text)
            error = payload.get("error", payload) if isinstance(payload, dict) else payload
            if isinstance(error, dict):
                detail_text = str(error.get("message") or error.get("detail") or exc.reason)
        except ValueError:
            pass
        detail_text = detail_text or str(exc.reason)
        if p.get("key"):
            detail_text = detail_text.replace(p["key"], "[redacted]")
        if p.get("batch_tagging") and (exc.code == 413 or (exc.code in (400, 422) and re.search(
                r"context_length_exceeded|maximum context length|too many images|image limit exceeded|"
                r"request (?:body |entity )?too large|prompt is too long|input is too long|"
                r"(?:上下文长度|图片数量|输入长度)(?:已)?超(?:出|过)(?:限制|上限)",
                detail.decode("utf-8", "replace"), re.I))):
            raise AIConnectionError("服务报告输入容量超限，请减少每轮图片或文字。", 413) from None
        if stream_rejected:
            activity("status","服务未提供流式输出，正在等待完整回复")
            result = request(dict(p,stream_supported=False),original_path,original_body)
            if hints:
                hints.remember(stream_key)
            return result
        if unsupported:
            raise ResponsesUnavailable(f"服务不支持 Responses（HTTP {exc.code}）", exc.code) from None
        if (p.get("remembered_chat") and path == "chat/completions" and exc.code in (404,405,501)
                and unsupported_responses(exc.code, detail)):
            raise RememberedChatUnavailable("聊天接口已变化", exc.code) from None
        if (fmt == "anthropic" and exc.code in (400, 422) and b"cache_control" in detail.lower()
                and re.search(rb"unsupported|not supported|unknown|not permitted|not allowed|extra input|unrecognized", detail, re.I)):
            raise CacheControlUnavailable("服务不支持缓存标记", exc.code) from None
        raise AIConnectionError(f"API 返回 HTTP {exc.code}，请检查服务地址、密钥、模型权限和额度。{detail_text[:2000]}", exc.code) from None
    except (OSError, URLError, UnicodeError, json.JSONDecodeError) as exc:
        raise AIConnectionError(f"无法取得 API 的 JSON 回复：{exc}") from None


def image_priority(row):
    """Prefer advertised image-to-text support, preserving provider order on ties."""
    architecture = row.get("architecture")
    if not isinstance(architecture, dict):
        architecture = row
    inputs = architecture.get("input_modalities")
    outputs = architecture.get("output_modalities")
    if isinstance(outputs, list) and "text" not in outputs:
        return 2
    if isinstance(inputs, list):
        return 0 if "image" in inputs else 2
    capabilities = row.get("capabilities")
    if isinstance(capabilities, dict):
        image = capabilities.get("image_input")
        if isinstance(image, dict) and isinstance(image.get("supported"), bool):
            return 0 if image["supported"] else 2
    return 1


def models(p, *, controls=None):
    fmt = p["format"]
    route = "tags" if fmt == "ollama" else "models"
    found = {}
    seen_pages = set()
    while route not in seen_pages:
        seen_pages.add(route)
        data = request(p, route)
        entries = data.get("models" if fmt in ("gemini", "ollama") else "data")
        if not isinstance(entries, list):
            raise AIConnectionError("服务未返回模型目录，请检查 API 格式、基础地址和密钥权限")
        for row in entries:
            if not isinstance(row, dict):
                continue
            methods = row.get("supportedGenerationMethods")
            supports_generation = not (fmt == "gemini" and isinstance(methods, list) and "generateContent" not in methods)
            name = row.get("name" if fmt in ("gemini", "ollama") else "id")
            if fmt == "ollama" and not name:
                name = row.get("model")
            if not isinstance(name, str):
                continue
            name = name.strip()
            if fmt == "gemini":
                name = name.removeprefix("models/")
            if 0 < len(name) <= 300 and all(ord(c) >= 32 for c in name):
                priority = image_priority(row) if supports_generation else 3
                found[name] = min(found.get(name, priority), priority)
                if controls is not None:
                    mode, levels = ai_reasoning.control(fmt, name, row)
                    if mode or levels:
                        controls[name] = (mode, levels)
        if fmt == "gemini" and data.get("nextPageToken"):
            route = "models?" + urlencode({"pageToken": data["nextPageToken"]})
        elif fmt == "anthropic" and data.get("has_more") and data.get("last_id"):
            route = "models?" + urlencode({"after_id": data["last_id"]})
        else:
            break
    else:
        raise AIConnectionError("服务重复返回同一页模型目录，请稍后重试")
    if not found:
        raise AIConnectionError("服务的模型目录中没有可用模型，请检查密钥的模型权限或本机已安装的模型")
    return sorted(found, key=found.get)


class ModelCatalogs:
    """Short-lived discoveries scoped to the effective endpoint and credentials."""
    def __init__(self):
        self.cache = OrderedDict()
        self.lock = threading.Lock()

    def read(self, profile, *, refresh=False, cached_only=False):
        identity = [profile[k] for k in ("format", "base", "key")]
        key = hashlib.sha256(json.dumps(identity).encode()).digest()
        with self.lock:
            cached = self.cache.get(key)
            if not refresh and cached and time.monotonic() < cached[0]:
                self.cache.move_to_end(key)
                return cached[1]
            if cached_only:
                return None
        controls = {}
        names = models(profile, controls=controls)
        entry = (names, controls)
        with self.lock:
            self.cache[key] = (time.monotonic() + 300, entry)
            self.cache.move_to_end(key)
            if len(self.cache) > 32:
                self.cache.popitem(last=False)
        return entry

    def thinking(self, profile, catalog, model):
        names, controls = catalog
        if model not in names:
            return ("", [])
        with self.lock:
            if model in controls:
                return controls[model]
        if profile["format"] != "ollama":
            return ("", [])
        info = request(profile, "show", {"model": model})
        value = ai_reasoning.control("ollama", model, info)
        with self.lock:
            controls[model] = value
        return value

    def economical_effort(self, profile, preset="minimum"):
        """Use known controls without an extra catalog request."""
        fmt, model = profile["format"], profile["model"]
        host = urlsplit(profile["base"]).hostname
        deepseek = host == "api.deepseek.com" and fmt in ("chat", "responses")
        catalog = self.read(profile, cached_only=True)
        if catalog and model in catalog[0]:
            mode, levels = catalog[1].get(model, ("", []))
        elif host in ("api.openai.com", "generativelanguage.googleapis.com"):
            mode, levels = ai_reasoning.control(fmt, model, {})
        elif deepseek:
            mode, levels = "", []
        else:
            return {}
        if deepseek and (preset == "minimum" or preset == "economy" and "low" not in levels):
            return {"effort_mode":"deepseek", "effort":"none"}
        if preset == "minimum" and mode == "budget":
            if host == "generativelanguage.googleapis.com":
                return {"effort_mode":mode, "effort":"minimal" if model.startswith("gemini-2.5-pro") else "none"}
            if model.startswith("gemini-2.5-flash-lite"):
                return {}
        order = {"minimum": ("@off", "none", "minimal", "low"),
                 "economy": ("low", "minimal", "@off", "none"),
                 "balanced": ("medium", "low", "minimal"),
                 "accurate": ("high", "medium", "low", "@on")}
        for level in order[preset]:
            if level in levels:
                return {"effort_mode":"effort" if mode=="adaptive" and preset in ("economy","minimum") else mode, "effort":level}
        return {}


def shared_input(profile, prefix, options):
    host = urlsplit(profile.get("base", "")).hostname
    if host == "api.openai.com":
        if profile["format"] == "responses" and re.match(r"^gpt-(?:5\.6|6(?:\.\d+)?)(?:-|$)", profile["model"]):
            # Cache only the reusable text, never pay a cache-write premium for the unique image.
            options["prompt_cache_options"] = {"mode":"explicit"}
            return [{"type":"input_text", "text":prefix, "prompt_cache_breakpoint":{"mode":"explicit"}}]
        options["prompt_cache_key"] = hashlib.sha256(prefix.encode()).hexdigest()
    return prefix


def generate(p, prompt, jpeg=None, *, on_fallback=None, prefix=None, turns=None):
    model, fmt = p["model"], p["format"]
    hints = p.get("protocol_hints")
    chat_key = (Connections.test_key(p), "chat")
    if fmt == "responses" and hints and hints.has(chat_key):
        try:
            return generate(dict(p, format="chat", remembered_chat=True),prompt,jpeg,prefix=prefix,turns=turns)
        except RememberedChatUnavailable:
            hints.forget(chat_key)
    if not model:
        raise ValueError("连接尚未取得可用模型，请重新获取模型目录")
    options = ai_reasoning.request_fields(p)
    messages = []
    if prefix and fmt in ("chat", "responses"):
        messages.append(dict(role="user", content=shared_input(p, prefix, options)))
    try:
        for index, (text, preview) in enumerate(turns or [(prompt, jpeg)]):
            image = base64.b64encode(preview).decode("ascii") if preview else None
            if fmt in ("chat", "responses"):
                parts = [{"type":"input_text" if fmt=="responses" else "text", "text":text}]
                if image:
                    url = "data:image/jpeg;base64," + image
                    parts.append({"type":"input_image","image_url":url} if fmt=="responses"
                                 else {"type":"image_url","image_url":{"url":url}})
                messages.append(dict(role="user",content=parts))
            elif fmt == "anthropic":
                parts = [{"type":"text","text":text}]
                if image:
                    parts.insert(0, {"type":"image","source":dict(type="base64",media_type="image/jpeg",data=image)})
                if prefix and not index:
                    shared = dict(type="text", text=prefix)
                    marker_key = (Connections.test_key(p), "no_cache_control")
                    if not hints or not hints.has(marker_key):
                        shared["cache_control"] = {"type": "ephemeral"}
                    parts.insert(0, shared)
                messages.append(dict(role="user",content=parts))
            elif fmt == "gemini":
                parts = [{"text":text}]
                if prefix and not index:
                    parts.insert(0, {"text":prefix})
                if image:
                    parts.append({"inlineData":{"mimeType":"image/jpeg","data":image}})
                messages.append(dict(role="user",parts=parts))
            else:
                message = dict(role="user",content=(prefix + "\n" if prefix and not index else "") + text)
                if image:
                    message["images"] = [image]
                messages.append(message)
        if fmt == "chat":
            path, body = "chat/completions", dict(model=model,messages=messages,**options)
        elif fmt == "responses":
            path, body = "responses", dict(model=model,input=messages,store=False,**options)
        elif fmt == "anthropic":
            path, body = "messages", dict(model=model,max_tokens=p.get("max_output_tokens",2048),messages=messages,**options)
        elif fmt == "gemini":
            path = "models/" + quote(model.removeprefix("models/"), safe="") + ":generateContent"
            body = {"contents":messages,**options}
        else:
            path, body = "chat", dict(model=model,messages=messages,stream=False,**options)
        try:
            data = request(p,path,body)
        except CacheControlUnavailable:
            if fmt != "anthropic" or not prefix or "cache_control" not in shared:
                raise
            del shared["cache_control"]
            data = request(p,path,body)
            if hints:
                hints.remember(marker_key)
        except ResponsesUnavailable as unsupported:
            if on_fallback:
                on_fallback(unsupported.status)
            try:
                answer = generate(dict(p,format="chat"),prompt,jpeg,prefix=prefix,turns=turns)
                if hints:
                    hints.remember(chat_key)
                return answer
            except ValueError as exc:
                raise AIConnectionError(f"Responses 不可用，切换到 Chat Completions 后仍未成功。{exc}",getattr(exc,"status",None)) from None
        if isinstance(data,str):
            return data
        if "token_counts" in p:
            p["token_counts"].update(ai_cache.token_usage(fmt, data))
        activity = None
        if p.get("activity"):
            if p.get("tag_organization"):
                p["activity"]("status", "已收到服务的完整回复")
            activity = ai_stream.final_activity(fmt, data, p["activity"], p.get("key"))
        if fmt=="chat":
            answer = ai_stream.chat_content(data["choices"][0]["message"])
            truncated = data["choices"][0].get("finish_reason")=="length"
        elif fmt=="responses":
            answer = ai_stream.response_text(data)
            truncated = (data.get("incomplete_details") or {}).get("reason")=="max_output_tokens"
        elif fmt=="anthropic":
            answer = "".join(c["text"] for c in data["content"] if c["type"]=="text")
            truncated = data.get("stop_reason")=="max_tokens"
        elif fmt=="gemini":
            answer = "".join(v.get("text","") for v in data["candidates"][0].get("content",{}).get("parts",[]) if not v.get("thought"))
            truncated = data["candidates"][0].get("finishReason")=="MAX_TOKENS"
        else:
            answer = data["message"].get("content")
            truncated = data.get("done_reason")=="length"
        if activity and isinstance(answer,str):
            if fmt in ("chat", "ollama"):
                answer = ai_stream.ChatText(activity).feed(answer, end=True)
            if answer:
                p["activity"]("output",answer)
        if truncated:
            raise ValueError(ai_stream.OUTPUT_LIMIT)
        if fmt=="chat" and data["choices"][0].get("finish_reason") in ai_stream.STOP_ERRORS:
            raise ValueError(ai_stream.STOP_ERRORS[data["choices"][0]["finish_reason"]])
        if fmt=="responses" and data.get("status")=="incomplete":
            raise ValueError(ai_stream.INCOMPLETE_REPLY)
        if not isinstance(answer, str) or not answer.strip():
            if activity and activity.calls:
                raise ValueError(ai_stream.TOOLS_ONLY)
            raise ValueError("所选模型返回空内容，请检查模型能力")
        return answer.strip()
    except (KeyError, TypeError, IndexError, AttributeError) as exc:
        raise ValueError("回复与所选 API 格式不匹配，或服务未生成内容") from exc


DEFAULT_PROMPTS = ai_rules.prompts(ai_rules.BUILTINS["economy"], True)
PUBLIC_DISPLAY_TAGS = {"because_dirty": "nsfw_(because_dirty)", "because_other": "nsfw_(because_other)"}
EVIDENCE_CATEGORIES = {"主题", "情境", "所属作品", "copyright", "角色", "character", "画师", "artist", "meta", "元信息"}
PLACEHOLDERS = {"未分类", "未知", "不确定", "unknown", "uncategorized", "null", "none"}


def canonical_name(value):
    if not isinstance(value, str):
        return ""
    name = re.sub(r"\s+", "_", value.strip().lower())
    return name if 0 < len(name) <= 300 and not re.match(r"^[-~]|^[a-z_]+:", name) and all(ord(c)>=32 for c in name) else ""


def tagging_input(metadata, *, prompts=DEFAULT_PROMPTS, compact=True):
    details = {k:metadata[k] for k in ("type", "title", "description") if metadata.get(k)}
    if metadata.get("mode") == "tags_only":
        categories = json.dumps(sorted(set(metadata["categories"])), ensure_ascii=False, separators=(",", ":"))
        rows = [[i, name, metadata["current_categories"].get(name, "")] for i, name in enumerate(metadata["current"], 1)]
        current = [row if row[2] else row[:2] for row in rows]
        if metadata.get("examples"):
            details["examples"] = metadata["examples"]
        if not compact:
            current = [dict(name=name, category=category) for _,name,category in rows]
        rules = prompts["recheck" if metadata.get("recheck") else "classify"]
        return rules + "\n库内分类：\n" + categories, {"current":current, **details}, rows
    membership = metadata.get("tag_categories", {})
    fixed = sorted(set(metadata.get("common", ())))
    extra = sorted(set(metadata["vocabulary"]).difference(fixed))
    names = fixed + extra
    numbers = {name:idx for idx,name in enumerate(names, 1)}
    rows = [[numbers[name], name, membership.get(name, "")] for name in names]
    library = {"categories":sorted(set(metadata.get("categories", []))), "tags":rows[:len(fixed)]}
    current = []
    for name in dict.fromkeys(metadata["current"]):
        category = metadata.get("current_categories", {}).get(name, membership.get(name, ""))
        if name not in numbers:
            rows.append([len(rows)+1, name, category])
            current.append(rows[-1])
        elif category == membership.get(name, ""):
            current.append(numbers[name])
        else:
            current.append([numbers[name], category])
    # Keep shared tags ahead of per-work captions, even within the variable message.
    work = dict(extra=rows[len(fixed):len(names)], current=current, **details)
    if not compact:
        def labeled(entries):
            return [dict(name=name, category=category) for _,name,category in entries]
        library["tags"] = labeled(library["tags"])
        work["extra"] = labeled(work["extra"])
        work["current"] = [dict(name=name, category=metadata.get("current_categories", {}).get(name, membership.get(name,"")))
                           for name in dict.fromkeys(metadata["current"])]
    rules = prompts["media" if metadata.get("separate") else "single"]
    prefix = rules + "\nLibrary data:\n" + json.dumps(library, ensure_ascii=False, separators=(",", ":"))
    return prefix, work, rows


def suggestion_reply(p, prefix, work, jpeg, on_fallback, *, organization=False):
    payload = json.dumps(work, ensure_ascii=False, separators=(",", ":"))
    answer = generate(p, "Input data:\n" + payload, jpeg, prefix=prefix, on_fallback=on_fallback)
    return parse_suggestions(answer, organization=organization)


def parse_suggestions(answer, *, organization=False):
    answer = re.sub(r"^" + chr(96)*3 + r"(?:json)?\s*|\s*" + chr(96)*3 + r"$", "", answer, flags=re.I)
    try:
        reply = json.loads(answer)
        if not isinstance(reply, dict):
            raise TypeError()
        if "suggestions" not in reply and not organization and (
                isinstance(reply.get("classifications"), list) or isinstance(reply.get("public_display"), dict)
                or isinstance(reply.get("uncertain"), list) or isinstance(reply.get("add"), list) or isinstance(reply.get("new"), dict)):
            reply["suggestions"] = []
        if not isinstance(reply["suggestions"], list):
            raise TypeError()
        return reply
    except json.JSONDecodeError as exc:
        raise ValueError("模型返回的标签建议不是完整、有效的 JSON。请缩小范围重试或更换模型。") from exc
    except (ValueError, TypeError, KeyError) as exc:
        raise ValueError("模型未返回有效的标签建议，可重试或更换模型") from exc


def suggestion_items(p, metadata, jpeg, on_fallback, audit, reply=None):
    compact = p.get("compact", True)
    prefix, work, rows = tagging_input(metadata, prompts=p.get("prompts", DEFAULT_PROMPTS), compact=compact)
    if reply is None:
        reply = suggestion_reply(p, prefix, work, jpeg, on_fallback)
    by_number = {number:name for number,name,_ in rows}

    current = set(metadata["current"])

    def resolve(value, *, classification=False):
        if not compact:
            if classification and isinstance(value, str) and value in current:
                return value
            if classification:
                audit["invalid"] += 1
            return None
        if classification and isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,5}", value):
            value = int(value)
        name = by_number.get(value) if type(value) is int else None
        if classification and name not in current:
            audit["invalid"] += 1
            return None
        return name

    items = []
    tags_only = metadata.get("mode") == "tags_only"
    if isinstance(reply.get("uncertain"), list):
        for ref in reply["uncertain"]:
            if name := resolve(ref, classification=True):
                audit["uncertain"].add(name)
    for change in reply["suggestions"]:
        if isinstance(change, dict):  # Original object replies use literal names.
            items.append(change)
        elif isinstance(change, list) and (len(change)==4 or len(change)==3 and change[0]=="move"):
            action, ref, value = change[:3]
            reason = change[3] if len(change)==4 else ""
            if action=="move":
                for number in ref if isinstance(ref,list) else [ref]:
                    if name := resolve(number, classification=True):
                        items.append(dict(action="move",name=name,category=value,reason=reason))
                continue
            name = ref if action=="add" and isinstance(ref,str) else resolve(ref)
            if not name or not isinstance(reason, str) or not reason.strip():
                continue
            if action in ("remove","alias"):
                target = resolve(value)
                if not target and (action != "remove" or value is not None):
                    continue  # An invalid keep-ID must never become an unconditional removal.
                items.append(dict(action=action, name=name, target=target, reason=reason,
                                  category=metadata.get("tag_categories", {}).get(target)))
            elif action=="add" and isinstance(value,str):
                items.append(dict(action=action, name=name, category=value, reason=reason))
    if not tags_only:
        if compact and isinstance(reply.get("add"), list):
            for number in reply["add"]:
                if isinstance(number, str) and re.fullmatch(r"[1-9][0-9]{0,5}", number):
                    number = int(number)
                if type(number) is not int or not 1 <= number <= len(rows):
                    audit["invalid"] += 1
                    continue
                _, name, category = rows[number-1]
                if name not in current and category.casefold() not in EVIDENCE_CATEGORIES:
                    items.append(dict(action="add",name=name,category=category))
        if isinstance(reply.get("new"), dict):
            ordinary = {"general", "一般", *metadata.get("categories", [])}
            for category, names in reply["new"].items():
                if category not in ordinary or category.casefold() in EVIDENCE_CATEGORIES or not isinstance(names, list):
                    continue
                for name in names:
                    if isinstance(name, str) and (name not in current or not metadata.get("current_categories", {}).get(name)):
                        items.append(dict(action="add", name=name, category=category))
        display = reply.get("public_display")
        if isinstance(display, dict):
            for key, name in PUBLIC_DISPLAY_TAGS.items():
                reason = display.get(key)
                if isinstance(reason, str) and reason.strip():
                    items.append(dict(action="add", name=name, category="meta", reason=reason.strip()))
    if isinstance(reply.get("classifications"),list):
        for group in reply["classifications"]:
            if isinstance(group,list) and len(group) in (2,3) and isinstance(group[1],list):
                category, refs = group[:2]
                reason = group[2] if len(group)==3 else ""
                names = (resolve(ref, classification=True) for ref in refs)
            elif isinstance(group,dict) and isinstance(group.get("names"),list):
                category, names, reason = group.get("category"), group["names"], group.get("reason")
            else:
                audit["invalid"] += 1
                continue
            for name in names:
                if isinstance(name,str) and name in current:
                    items.append(dict(action="move",name=name,category=category,reason=reason))
                elif name is not None:
                    audit["invalid"] += 1
    return items


def category_spelling(category, categories):
    category = category.strip() if isinstance(category, str) else ""
    return categories.get(category.casefold(), categories.get(CATEGORIES.get(category.casefold()), category))


def suggest(p, metadata, jpeg, *, on_fallback=None, audit=None, reply=None):
    if audit is None:
        audit = {}
    audit.update(invalid=0, uncertain=set(), conflicts=set())
    proposals = []
    seen = set()
    moves = {}
    added = {}
    additions = 0
    membership = metadata.get("tag_categories", {})
    attached = {name: metadata.get("current_categories", {}).get(name, membership.get(name))
                for name in metadata["current"]}
    categories = {v.casefold(): v for v in (*metadata.get("categories", []), *membership.values(), *attached.values()) if v}
    unclassified = {name for name, category in attached.items() if category == ""}
    spellings = {}
    for name in attached:
        key = canonical_name(name)
        if key:
            spellings[key] = name if key not in spellings else None
    tags_only = metadata.get("mode") == "tags_only"
    for item in suggestion_items(p, metadata, None if tags_only else jpeg, on_fallback, audit, reply):
        action, name = item.get("action"), item.get("name")
        if tags_only and action != "move":
            continue
        if action not in ("add", "remove", "alias", "move") or not isinstance(name, str) or not 0 < len(name.strip()) <= 300:
            continue
        name = name.strip()
        target = item.get("target", "")
        reason = item.get("reason")
        category = item.get("category")
        if action == "alias" and name in attached and isinstance(target, str) and target in attached:
            # Both labels already describe this item. A library-wide merge is unnecessary.
            action = "remove"
        if action == "add":
            key = canonical_name(name)
            if key in PUBLIC_DISPLAY_TAGS.values():
                if attached.get(key) or not isinstance(reason, str) or not reason.strip():
                    continue
                category = membership.get(key) or "meta"
            elif key in {"sfw", "nsfw"} or key.startswith("nsfw_("):
                continue
            original = name if name in attached else spellings.get(key)
            if category and original in unclassified:
                action, name = "move", original
            elif key:
                name = name if name in membership else key
            else:
                continue
        elif action == "remove":
            if target is None:
                target = ""
            if name not in attached or not isinstance(target, str) or (target and (target not in attached or target == name)):
                continue
            category = attached[name]
        elif action == "alias" and (not isinstance(target, str) or target not in metadata["vocabulary"] or target == name
                                    or (name in metadata["vocabulary"] and name not in attached)):
            continue
        category = category_spelling(category, categories)
        has_reason = isinstance(reason,str) and bool(reason.strip())
        fallback = False
        if action in ("add","move") and category.casefold() in PLACEHOLDERS:
            audit["invalid"] += 1
            continue
        if action == "move":
            if name in attached and category and category.casefold() == (attached[name] or "").casefold():
                continue
            if (name in unclassified and category.casefold() in categories and not has_reason
                    and category.casefold() not in EVIDENCE_CATEGORIES):
                reason = "模型未提供理由，请核对分类。"
            if (name not in attached or not category
                    or len(category) > 300 or any(ord(c) < 32 for c in category)
                    or not isinstance(reason, str) or not reason.strip()):
                audit["invalid"] += 1
                continue
            if moves.setdefault(name, category) != category:
                audit["conflicts"].add(name)
        elif action=="add" and category.casefold() in EVIDENCE_CATEGORIES and not has_reason:
            audit["invalid"] += 1
            continue
        elif not category or len(category)>300 or any(ord(c)<32 for c in category) or (
                category not in CATEGORIES and category not in BROWSE_CATEGORIES and category.casefold() not in categories
                and (not isinstance(reason,str) or not reason.strip())):
            category = "" if action=="add" and name in membership else "general"
            fallback = True
        identity = (action, name if action in ("remove","move") else name.casefold())
        if action=="add" and identity in added and not fallback:
            prior = added[identity]
            if prior.pop("fallback", False):
                prior.update(category=category,reason=reason[:240] if has_reason else "")
            elif prior["category"] != category:
                audit["conflicts"].add(prior["name"])
        if identity not in seen:
            if action != "move" and name not in PUBLIC_DISPLAY_TAGS.values():
                if additions >= 40:
                    continue
                additions += 1
            proposals.append(dict(action=action, name=name, target=target if action in ("alias", "remove") else "",
                                  category=category,
                                  reason=reason[:240] if isinstance(reason, str) else ""))
            if action=="add":
                added[identity] = proposals[-1]
                if fallback:
                    proposals[-1]["fallback"] = True
            seen.add(identity)
    keep = {p["target"] for p in proposals if p["action"] == "remove" and p["target"]}
    proposals = [p for p in proposals if p["action"] not in ("remove","alias") or p["name"] not in keep]
    replaced = {p["name"] for p in proposals if p["action"] in ("alias","remove")}
    audit["conflicts"].update(moves.keys() & audit["uncertain"])
    audit["conflicts"].difference_update(replaced)
    excluded = replaced | audit["conflicts"]
    return [p for p in proposals if p["action"] not in ("add", "move") or p["name"] not in excluded]


def organization_items(changes):
    keys = {"rename":"name", "merge":"target_id", "move":"category", "split":"parts"}
    for change in changes:
        if isinstance(change, dict):
            yield change
        elif isinstance(change,list) and len(change)==4:
            action, source, value, reason = change
            if not isinstance(action,str) or action not in keys:
                continue
            if action == "split":
                if not isinstance(value,list) or not 2 <= len(value) <= 6 or not all(
                        isinstance(part,list) and len(part)==2 for part in value):
                    continue
                value = [dict(name=name, category=category) for name, category in value]
            ids = source if isinstance(source,list) and action in ("move","merge") else [source]
            for tid in ids:
                yield {"action":action, "id":tid, keys[action]:value, "reason":reason}


def organize_tags(profile, tags, category_names, on_fallback=None, *, source_ids=None, cache=None, refresh=False):
    sources = set(tags if source_ids is None else source_ids)
    categories = {v.casefold():v for v in [*category_names, *(t["category_name"] for t in tags.values())] if v}
    prefix = profile.get("prompts", DEFAULT_PROMPTS)["organize"] + "\n库内分类：\n" + json.dumps(sorted(categories.values()),ensure_ascii=False,separators=(",",":"))
    data = {"tags": []}
    for tid,t in sorted(tags.items()):
        entry = [tid,t["name"]]
        if t["category_name"] or t["aliases"]:
            entry.append(t["category_name"])
        if t["aliases"]:
            entry.append(t["aliases"])
        if not profile.get("compact", True):
            entry = dict(id=tid, name=t["name"], category=t["category_name"], aliases=t["aliases"])
        data.setdefault("tags" if tid in sources else "reference_tags", []).append(entry)

    def predict():
        if profile.get("activity"):
            profile["activity"]("status", f"已准备 {len(tags)} 个标签、{len(categories)} 个分类，正在等待模型回复")
        return request_organization(profile, prefix, data, on_fallback, tags, categories, sources)

    if cache is None:
        return predict()
    key = ai_cache.digest(["organization-v2", Connections.test_key(profile).hex(), profile.get("effort"),
                           profile.get("effort_mode"), prefix, data])
    proposals, reused = cache.resolve(key, refresh, predict,
        validate=lambda saved: validate_organization(saved, tags, categories, sources) == saved)
    if reused and profile.get("activity"):
        profile["activity"]("status","已复用本地整理结果，未再次请求模型")
    return proposals


def request_organization(profile, prefix, data, on_fallback, tags, categories, sources):
    profile = dict(profile, tag_organization=True)
    if profile.get("format") == "anthropic":
        # Messages requires an explicit output budget. Compatible gateways may omit the model-detail endpoint.
        try:
            limit = request(profile, "models/" + quote(profile["model"], safe="")).get("max_tokens")
        except AIConnectionError:
            limit = None
        if type(limit) is int and limit > 0:
            profile["max_output_tokens"] = limit
    reply = suggestion_reply(profile, prefix, data, None, on_fallback, organization=True)
    changes = reply["suggestions"]
    proposals = validate_organization(organization_items(changes), tags, categories, sources)
    # A three-field merge puts both IDs together without specifying which one survives.
    ambiguous = sum(1 for row in changes if isinstance(row, list) and len(row)==3 and row[0]=="merge")
    if ambiguous:
        message = f"模型有 {ambiguous} 条合并建议没有单独指定要保留的标签，已跳过。"
        if not proposals:
            raise ValueError(message + "请重新生成建议或更换模型。")
        if profile.get("activity"):
            profile["activity"]("status", message)
    return proposals


def validate_organization(items, tags, categories, sources):
    proposals, seen = [], set()
    for item in items:
        tid, action, reason = item.get("id"), item.get("action"), item.get("reason")
        if type(tid) is not int or tid not in sources or not isinstance(reason,str) or not reason.strip():
            continue
        if action == "rename":
            value = canonical_name(item.get("name"))
            if not value or value == tags[tid]["name"]:
                continue
            change = {"name": value}
        elif action == "move":
            value = category_spelling(item.get("category"),categories)
            if not value or len(value)>300 or any(ord(c)<32 for c in value) or value == tags[tid]["category_name"]:
                continue
            change = {"category": value}
        elif action == "split":
            parts = item.get("parts")
            if not isinstance(parts,list) or not 2 <= len(parts) <= 6:
                continue
            normalized = []
            names = {tags[tid]["name"].casefold()}
            for part in parts:
                if not isinstance(part,dict):
                    break
                name = canonical_name(part.get("name"))
                category = category_spelling(part.get("category"), categories)
                if not name or name.casefold() in names or not category or len(category)>300 or any(ord(c)<32 for c in category):
                    break
                names.add(name.casefold())
                normalized.append(dict(name=name,category=category))
            if len(normalized)!=len(parts):
                continue
            change = {"parts": normalized}
        elif action == "merge":
            target = item.get("target_id")
            if type(target) is not int or target not in tags or target == tid:
                continue
            change = {"target_id": target}
        else:
            continue
        if (tid,action) not in seen:
            proposals.append(dict(id=tid,action=action,reason=reason.strip()[:240],**change))
            seen.add((tid,action))
    return proposals

