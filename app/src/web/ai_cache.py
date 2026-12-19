"""AI request coalescing, protocol hints and provider-reported token counts."""
from collections import OrderedDict
from concurrent.futures import Future
from hashlib import sha256
import json
from threading import Lock
from time import monotonic


def digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class ProtocolHints:
    """Remember confirmed compatibility for a connection/model for one hour."""
    def __init__(self):
        self.entries = OrderedDict()
        self.lock = Lock()

    def has(self, key):
        with self.lock:
            return self.entries.get(key, 0) > monotonic()

    def forget(self, key):
        with self.lock:
            self.entries.pop(key, None)

    def remember(self, key):
        with self.lock:
            self.entries[key] = monotonic() + 3600
            self.entries.move_to_end(key)
            if len(self.entries) > 128:
                self.entries.popitem(last=False)


class TagResults:
    def __init__(self, storage):
        self.storage = storage
        self.pending = {}
        self.lock = Lock()

    def resolve(self, key, refresh, predict, *, validate=None, cacheable=None):
        with self.lock:
            pending = self.pending.get(key)
            if pending is None:
                if not refresh:
                    result = self.storage.get(key, validate=validate)
                    if result is not None:
                        return result, True
                self.pending[key] = future = Future()
        if pending is not None:
            return pending.result(), True
        try:
            result = predict()
            if cacheable is None or cacheable(result):
                self.storage.put(key,result)
            future.set_result(result)
            return result, False
        except BaseException as exc:
            future.set_exception(exc)
            raise
        finally:
            with self.lock:
                del self.pending[key]


def token_usage(fmt, response):
    usage = response.get("usageMetadata" if fmt == "gemini" else "usage")
    usage = usage if isinstance(usage, dict) else {}
    details = usage.get("input_tokens_details") or usage.get("prompt_tokens_details") or {}
    output = usage.get("output_tokens_details") or usage.get("completion_tokens_details") or {}
    read = details.get("cached_tokens") if isinstance(details, dict) else None
    write = details.get("cache_write_tokens") if isinstance(details, dict) else None
    reasoning = output.get("reasoning_tokens") if isinstance(output, dict) else None
    total = usage.get("input_tokens", usage.get("prompt_tokens"))
    generated = usage.get("output_tokens", usage.get("completion_tokens"))
    missed = None
    if fmt == "anthropic":
        read, write = usage.get("cache_read_input_tokens"), usage.get("cache_creation_input_tokens")
        if type(total) is int:
            total += sum(n for n in (read, write) if type(n) is int)
    elif fmt == "gemini":
        total, read = usage.get("promptTokenCount"), usage.get("cachedContentTokenCount")
        generated, reasoning = usage.get("candidatesTokenCount"), usage.get("thoughtsTokenCount")
        if type(generated) is int and type(reasoning) is int:
            generated += reasoning
    elif fmt == "ollama":
        total, generated = response.get("prompt_eval_count"), response.get("eval_count")
    elif fmt in ("chat", "responses"):
        hit = usage.get("prompt_cache_hit_tokens")
        missed = usage.get("prompt_cache_miss_tokens")
        if type(hit) is int and hit >= 0:
            read = hit
            if type(missed) is int and missed >= 0:
                total = hit + missed
    fields = dict(input=total, cached=read, written=write, output=generated, reasoning=reasoning)
    if type(missed) is int and missed >= 0:
        fields["uncached"] = missed
    elif type(total) is int and type(read) is int and 0 <= read <= total:
        fields["uncached"] = total - read  # Includes newly written tokens.
    return {k:v for k,v in fields.items() if type(v) is int and v >= 0}
