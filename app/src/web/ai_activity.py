"""Project provider events onto the temporary, read-only tag review display."""
import json
import re

from .ai_cache import token_usage


MAX_CALLS = 48
MAX_DETAIL = 8192
PRIVATE_FIELD = re.compile(
    r"authorization|api[_-]?key|password|secret|token|cookie|signature|encrypted|^(data|key)$|base64", re.I)


def _public(value, depth=0):
    if depth > 8:
        return "…"
    if isinstance(value, dict):
        return {k: _public(v, depth+1) for k, v in value.items() if not PRIVATE_FIELD.search(k)}
    if isinstance(value, list):
        return [_public(v, depth+1) for v in value[:50]]
    if isinstance(value, str):
        return re.sub(r"(?i)(bearer\s+|[?&](?:key|token|api_key|signature)=)[^\s&]+", r"\1***", value)
    return value


class Activity:
    """Keep argument fragments by call, never interpreting them as instructions or suggestions."""

    def __init__(self, emit, secret=""):
        self.emit = emit
        self.secret = secret
        self.calls = {}
        self.calls_clipped = False
        self.model = self.reason = None
        self.usage = {}
        self.metrics = {}
        self.parts = {}
        self.has_thought = False

    def clean(self, text):
        return text.replace(self.secret, "***") if self.secret else text

    def detail(self, value):
        if isinstance(value, str) and value.lstrip().startswith(("{", "[")):
            try:
                value = json.loads(value)
            except (ValueError, RecursionError):
                return "参数不完整或过长，已省略"
        value = _public(value)
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)
        text = self.clean(text)
        return text[:MAX_DETAIL] + ("…（仅预览部分内容）" if len(text) > MAX_DETAIL else "")

    def report(self, fmt, data):
        """Usage is cumulative and can arrive after the last choice or before an error."""
        model = data.get("model") or data.get("modelVersion")
        if isinstance(model, str) and model and model != self.model:
            self.model = model
            self.emit("model", self.clean(model[:256]))
        field = "usageMetadata" if fmt == "gemini" else "usage"
        if isinstance(data.get(field), dict):
            self.usage.setdefault(field, {}).update(data[field])
        elif fmt == "ollama" and data.get("done"):
            self.usage.update({k: data[k] for k in ("prompt_eval_count", "eval_count") if k in data})
        else:
            return
        metrics = token_usage(fmt, self.usage)
        raw = self.usage.get(field, {})
        for source, fields in ((raw, ("total_tokens", "totalTokenCount")),
                               (raw.get("completion_tokens_details"), ("safety_tokens",)),
                               (raw.get("server_tool_use"), ("tool_search", "tool_fetch", "tool_image_search",
                                                           "web_search_requests", "web_fetch_requests"))):
            if isinstance(source, dict):
                for key in fields:
                    if type(source.get(key)) is int and source[key] >= 0:
                        metrics[key] = source[key]
        if metrics != self.metrics:
            self.metrics = metrics
            self.emit("usage", metrics)

    def text(self, kind, text):
        if isinstance(text, str) and text:
            self.has_thought |= kind == "reasoning"
            self.emit(kind, self.clean(text))

    def part(self, kind, index, part, text, *, full=False):
        # Responses can repeat a delta in text.done, output_item.done and response.completed.
        if not isinstance(text, str) or not text:
            return
        key = (kind, index, part)
        offset = self.parts.get(key, 0)
        chunk = text[offset:] if full else text
        self.parts[key] = offset + len(chunk)
        self.text(kind, chunk)

    def tool(self, key, name=None, *, ident=None, args=None, delta=None, status=None, result=None, step=None):
        if key not in self.calls:
            if len(self.calls) >= MAX_CALLS:
                if not self.calls_clipped:
                    self.emit("status", f"工具调用较多，仅展示前 {MAX_CALLS} 次。")
                    self.calls_clipped = True
                return
            self.calls[key] = {}
        call = self.calls[key]
        update = {}
        for field, value in (("name", name), ("id", ident), ("status", status), ("step", step)):
            if isinstance(value, str) and value:
                update[field] = self.clean(value[:256])
        if isinstance(delta, str) and delta and ("arguments" not in call or delta.strip()):
            old = call.get("_args", "")
            call["_args"] = (old + delta)[:MAX_DETAIL+1]
            update["size"] = call.get("size", 0) + len(delta)
            # Show complete arguments immediately, even if the provider pauses before finish_reason.
            if update["size"] <= MAX_DETAIL and delta.rstrip().endswith(("}", "]")):
                try:
                    args = json.loads(call["_args"])
                except (ValueError, RecursionError):
                    pass
        if args is not None and args != "":
            call.pop("_args", None)
            update["arguments"] = self.detail(args)
        if result is not None:
            update["result"] = self.detail(result)
        update = {k: v for k, v in update.items() if call.get(k) != v}
        if not update:
            return
        if "name" in update and "name" not in call:
            self.emit("tool", update["name"])  # Older phone clients only show this line.
        call.update(update)
        self.emit("tool_detail", dict(key=key, **update))

    def finish_args(self, key):
        # Parse complete JSON before publishing it so a split private field is never shown.
        args = self.calls.get(key, {}).pop("_args", None)
        if args:
            self.tool(key, args=args)

    def finish(self, reason=None):
        for key in self.calls:
            self.finish_args(key)
        if isinstance(reason, str) and reason and reason != self.reason:
            self.reason = reason
            self.emit("finish", self.clean(reason[:100]))

    def server_call(self, step, call, index=0):
        if not isinstance(call, dict):
            return
        key = f"server:{step}:{call.get('index', index)}"
        action = call.get("action")
        self.tool(key, call.get("type") or call.get("kind"), ident=call.get("id"), args=action,
                  step=str(step+1) if type(step) is int else None, status=call.get("status") or "in_progress",
                  result=call.get("sources") or call.get("page") or call.get("error"))

    def chat(self, message, event=None, *, stream=False):
        # DeepSeek sends live progress beside delta, and repeats completed calls inside it.
        if isinstance(event, dict):
            step = event.get("step", 0)
            if event.get("type") == "step_reasoning_done" and type(step) is int:
                self.emit("status", f"第 {step+1} 步思考结束")
            if isinstance(event.get("call"), dict):
                self.server_call(step, event["call"])
        replay = stream and self.has_thought
        for pos, group in enumerate(message.get("server_tool_calls") or []):
            if not isinstance(group, dict):
                continue
            if not replay:
                self.text("reasoning", group.get("reasoning_content"))
            for index, call in enumerate(group.get("calls") or []):
                self.server_call(group.get("index", pos), call, index)
        thought = message.get("reasoning_content") or message.get("thinking") or message.get("reasoning")
        if isinstance(thought, str):
            self.text("reasoning", thought)
        else:
            for part in message.get("reasoning_details") or []:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "reasoning.text":
                    self.text("reasoning", part.get("text"))
                elif part.get("type") == "reasoning.summary":
                    self.text("summary", part.get("summary"))
        self.text("summary", message.get("reasoning_summary"))
        self.text("refusal", message.get("refusal"))
        if isinstance(message.get("content"), list):
            for part in message["content"]:
                if not isinstance(part, dict):
                    continue
                if part.get("type") in ("reasoning", "reasoning_text", "thinking"):
                    self.text("reasoning", part.get("thinking") or part.get("text"))
                elif part.get("type") == "refusal":
                    self.text("refusal", part.get("refusal"))
        tools = message.get("tool_calls") or []
        if message.get("function_call"):
            tools = [dict(function=message["function_call"])]
        for pos, tool in enumerate(tools):
            if not isinstance(tool, dict):
                continue
            fn = tool.get("function") or tool.get("custom") or tool
            if not isinstance(fn, dict):
                continue
            key = f"chat:{tool.get('index', fn.get('index', pos))}"
            args = fn.get("arguments", fn.get("input"))
            partial = stream and isinstance(args, str)
            self.tool(key, fn.get("name"), ident=tool.get("id"), status=tool.get("status"),
                      delta=args if partial else None, args=None if partial else args)
        if message.get("annotations"):
            self.text("sources", self.detail(message["annotations"]))

    def response_item(self, item, index):
        kind = item.get("type", "")
        if kind == "reasoning":
            for field, label in (("summary", "summary"), ("content", "reasoning")):
                parts = item.get(field) or []
                if isinstance(parts, str):
                    self.part(label, index, 0, parts, full=True)
                elif isinstance(parts, list):
                    for pos, part in enumerate(parts):
                        if isinstance(part, dict) and part.get("type") in ("summary_text", "reasoning_text", "text"):
                            self.part(label, index, pos, part.get("text"), full=True)
        elif kind.endswith("_call") or kind in ("tool_search_output", "function_call_output"):
            self.tool(f"response:{index}", item.get("name") or kind,
                      ident=item.get("call_id") or item.get("id"), status=item.get("status"),
                      args=item.get("arguments", item.get("input", item.get("action", item.get("code")))),
                      result=item.get("output", item.get("results", item.get("outputs", item.get("error")))))
        elif kind == "message":
            for pos, part in enumerate(item.get("content") or []):
                self.part("refusal", index, pos, part.get("refusal"), full=True)
                if part.get("annotations"):
                    self.part("sources", index, pos, self.detail(part["annotations"]), full=True)

    def anthropic(self, block, index):
        kind = block.get("type", "")
        key = f"block:{index}"
        if kind in ("thinking", "thinking_delta"):
            self.text("reasoning", block.get("thinking"))
        elif kind == "redacted_thinking":
            self.emit("status", "服务隐藏了这段思考")
        elif kind in ("tool_use", "server_tool_use", "mcp_tool_use"):
            self.tool(key, block.get("name"), ident=block.get("id"), args=block.get("input") or None)
        elif kind == "input_json_delta":
            self.tool(key, delta=block.get("partial_json"))
        elif kind.endswith("tool_result"):
            ident = block.get("tool_use_id")
            key = next((k for k, v in self.calls.items() if ident and v.get("id") == ident), key)
            self.tool(key, result=block.get("content"), status="failed" if block.get("is_error") else "completed")

    def gemini(self, part):
        if part.get("thought"):
            self.text("summary", part.get("text"))
        for field in ("functionCall", "functionResponse", "executableCode", "codeExecutionResult"):
            data = part.get(field)
            if isinstance(data, dict):
                key = data.get("id") or str(len(self.calls))
                self.tool(f"gemini:{key}", data.get("name") or field, ident=data.get("id"),
                          args=data.get("args", data.get("code")), result=data.get("response", data.get("output")),
                          status=data.get("outcome"))
