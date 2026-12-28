"""Bounded batches for import drafts, with independent review receipts."""
import hashlib
import json
from collections import Counter
from dataclasses import dataclass

from . import ai_api, ai_cache, ai_tagging


def batches(body):
    groups = body.get("batches")
    if not isinstance(groups, list) or not 1 <= len(groups) <= 50:
        raise ValueError("请选择要打标的导入批次")
    seen = set()
    for group in groups:
        uid = group.get("upload_id") if isinstance(group, dict) else None
        if not isinstance(uid, str) or not uid or uid in seen:
            raise ValueError("导入批次无效或重复")
        seen.add(uid)
        items = group.get("items")
        if not isinstance(items, list) or not 1 <= len(items) <= 20000:
            raise ValueError("导入批次的作品数量无效")
    return groups


def inputs(body):
    for group in batches(body):
        common = group.get("common", {})
        if not isinstance(common, dict) or len(common) > 128:
            raise ValueError("批次公共词表无效")
        files = set()
        for item in group["items"]:
            name = item.get("file") if isinstance(item, dict) else None
            if not isinstance(name, str) or not name or name in files:
                raise ValueError("导入作品无效或重复")
            files.add(name)
            extra = item.get("tag_categories", {})
            if not isinstance(extra, dict):
                raise ValueError("批次候选标签无效")
            vocabulary = {**common, **extra}
            yield dict(item, upload_id=group["upload_id"], mode=body.get("mode", "media"),
                       categories=group.get("categories", []), common=list(common),
                       vocabulary=list(vocabulary), tag_categories=vocabulary)


def limit(body, name, default, maximum):
    value = body.get(name, default)
    if type(value) is not int or not 1 <= value <= maximum:
        raise ValueError(f"分批设置无效，请填写 1 至 {maximum} 之间的整数。")
    return value


@dataclass
class Work:
    index: int
    metadata: dict
    key: str
    receipt: str
    library: str
    text: str
    jpeg: bytes | None

    def turn(self, number, shared):
        override = "" if self.library == shared else "仅本件改用以下词表：" + self.library + "\n"
        return override + f"item={number}\nInput data:\n" + self.text, self.jpeg


def analyze(profile, body, prepare, on_fallback, cache, token, emit):
    prompts = profile["prompts"]
    tags_only = body.get("mode") == "tags_only"
    step = "classify" if tags_only else "single"
    rules = prompts["batch_tags" if tags_only else "batch_media"]
    identity = ai_cache.digest(["import-stream-v1", ai_api.Connections.test_key(profile).hex(),
                                profile.get("effort"), profile.get("effort_mode"), rules])
    max_bytes = limit(body, "max_mib", 32, 32) * 1024 * 1024
    max_images = limit(body, "max_images", 512, 512)
    budget = limit(body, "max_requests", 8, 100)
    estimate = body.get("estimate_only") is True
    totals, reports = Counter(), Counter()
    plan = dict(images=0, works=0, local=0, input_bytes=0, planned=0)
    attempts = successes = 0

    def summary():
        result = dict(requests=successes, usage=dict(totals))
        if attempts != successes or successes > 1:
            result.update(attempts=attempts, reports=dict(reports))
        return result

    def charge():
        nonlocal attempts
        emit("check", None)
        if attempts >= budget:
            raise ValueError(f"已达到本轮 {budget} 次请求上限。已保留收到的建议，可继续未完成的作品。")
        attempts += 1
        emit("attempt", attempts)

    def send(chunk):
        nonlocal successes
        # Reserve the first attempt before encoding, then count every protocol fallback as well.
        charge()
        started = False

        def before_send():
            nonlocal started
            if started:
                charge()
            started = True

        remaining = dict(enumerate(chunk, 1))
        counts = {}
        try:
            generate(dict(profile, before_send=before_send), rules, remaining, counts, on_fallback, cache, emit)
        except ai_api.AIConnectionError as error:
            if error.status != 413 or len(chunk) == 1 or not remaining:
                raise
        else:
            successes += 1
            totals.update(counts)
            reports.update(counts.keys())
            emit("usage", summary())
            return
        # Only a definite input rejection permits retrying. Never retry a disconnect or truncated output.
        rest = list(remaining.values())
        mid = (len(rest) + 1) // 2
        emit("split", len(rest))
        send(rest[:mid])
        if rest[mid:]:
            send(rest[mid:])

    def submit():
        plan["input_bytes"] += size
        plan["planned"] += 1
        if not estimate:
            send(chunk)

    chunk = []
    size = images = 0
    for index, item in enumerate(inputs(body)):
        emit("preparing", index)
        prepared = prepare(item)
        if prepared is None:
            if not estimate:
                emit("item", dict(index=index, skipped=True))
            continue
        metadata, jpeg = prepared
        key = ai_cache.digest([identity, metadata, hashlib.sha256(jpeg or b"").hexdigest()])
        receipt = ai_cache.digest([token, key])
        if item.get("reuse") == "auto":
            if item.get("completed") == receipt:
                plan["local"] += 1
                if not estimate:
                    emit("item", dict(index=index, unchanged=True, receipt=receipt))
                continue
            saved = cache.storage.get(key, validate=ai_tagging.valid_result)
            if saved is not None:
                plan["local"] += 1
                if not estimate:
                    emit("item", dict(saved[0], index=index, reused=True, receipt=receipt))
                continue
        library, work, _ = ai_api.tagging_input(metadata, prompts={step:""}, compact=profile["compact"])
        entry = Work(index, metadata, key, receipt, library,
                     json.dumps(work, ensure_ascii=False, separators=(",", ":")), jpeg)
        encoded = 4 * ((len(jpeg or b"") + 2) // 3)
        if chunk:
            extra = len(entry.turn(len(chunk) + 1, chunk[0].library)[0].encode()) + encoded
            if size + extra > max_bytes or (jpeg and images >= max_images) or len(chunk) >= 512:
                submit()
                chunk = []
        if not chunk:
            size = len((rules + library).encode())
            images = 0
            extra = len(entry.turn(1, library)[0].encode()) + encoded
        size += extra
        if size > max_bytes:
            raise ValueError(f"第 {index + 1} 件单独发送也超过输入上限，请调高每轮容量或精简词表。")
        images += int(bool(jpeg))
        plan["images"] += int(bool(jpeg))
        plan["works"] += 1
        chunk.append(entry)
    if chunk:
        submit()
    return plan if estimate else summary()


def generate(profile, rules, pending, counts, on_fallback, cache, emit):
    shared = pending[1].library
    turns = [entry.turn(number, shared) for number, entry in pending.items()]
    fragments = []

    def complete(line):
        reply = ai_api.parse_suggestions(line)
        number = reply.get("item", 1 if len(turns) == 1 else None)
        if type(number) is not int or number not in pending:
            raise ValueError("模型返回了缺失、重复或未知的作品编号，请继续未完成的作品。")
        entry = pending.pop(number)

        def infer(data, image):
            audit = {}
            rows = ai_api.suggest(profile, data, None, reply=reply, audit=audit)
            return rows, audit

        saved = ai_tagging.review_result(entry.metadata, None, "once", infer, None)
        cache.storage.put(entry.key, saved)
        emit("item", dict(saved[0], index=entry.index, receipt=entry.receipt, requests=0))

    def flush_line():
        line = "".join(fragments).strip()
        fragments.clear()
        if line and line.lower() not in ("```", "```json", "```ndjson"):
            complete(line)

    def activity(kind, text):
        emit("check", None)  # Stop reading upstream on disconnect, even between complete records.
        if kind == "output":
            for index, part in enumerate(text.split("\n")):
                if index:
                    flush_line()
                fragments.append(part)

    request = dict(profile, activity=activity, token_counts=counts, batch_tagging=True,
                   max_output_tokens=min(64000, 2048 * len(turns)))
    emit("generating", len(turns))
    ai_api.generate(request, "", prefix=rules + shared, turns=turns, on_fallback=on_fallback)
    flush_line()
    if pending:
        raise ValueError(f"模型漏答了 {len(pending)} 件作品，已保留收到的建议。请继续未完成的作品。")
