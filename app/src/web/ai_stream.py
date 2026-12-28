"""Read provider SSE/NDJSON replies for the live tag review window."""
import json
from http.client import IncompleteRead
from io import StringIO
from .ai_activity import Activity
from .ai_cache import token_usage


OUTPUT_LIMIT = "模型已达到输出长度上限，未应用改动。请缩小整理范围、降低思考强度或选择输出容量更大的模型。"
INCOMPLETE_REPLY = "模型服务报告回复不完整，未生成可保存的建议。请重试或更换模型。"
INCOMPLETE_STREAM = "模型回复不完整，未收到正常结束信号。请检查连接或服务后重试。"
TOOLS_ONLY = "模型只返回了工具调用，没有给出标签建议。本页仅展示调用，不会代为执行。请检查服务或更换模型。"
STOP_ERRORS = {
    "aborted": "服务中止了本次生成，回复不完整，请稍后重试。",
    "insufficient_system_resource": "模型服务资源不足，回复不完整，请稍后重试。",
    "content_filter": "模型服务限制了本次回复，未生成可保存的建议。",
}


def response_text(data):
    return "".join(part["text"] for item in data.get("output", []) if item.get("type", "message") == "message"
                   for part in item.get("content") or [] if part.get("type") == "output_text")


def chat_content(message):
    content = message.get("content")
    if isinstance(content, list):
        return "".join(p["text"] for p in content if isinstance(p, dict)
                       and p.get("type") in ("text", "output_text") and isinstance(p.get("text"), str))
    return content


class ChatText:
    """Some compatible gateways wrap thinking in a leading <think> block, even across packets."""

    def __init__(self, activity):
        self.activity = activity
        self.pending = ""
        self.closing = None

    def feed(self, text, *, end=False):
        if not isinstance(text, str):
            return ""
        if self.closing == "":
            return text
        text = self.pending + text
        self.pending = ""
        if self.closing is None:
            start = text.lstrip()
            for tag in ("<think>", "<thinking>"):
                if start.startswith(tag):
                    self.closing = "</" + tag[1:]
                    text = start[len(tag):]
                    break
                if not end and tag.startswith(start):
                    self.pending = start
                    return ""
            else:
                self.closing = ""
                return text
        before, marker, after = text.partition(self.closing)
        if marker:
            self.closing = ""
        elif not end:
            cut = before.rfind("<")
            if cut >= 0 and self.closing.startswith(before[cut:]):
                self.pending = before[cut:]
                before = before[:cut]
        self.activity.text("reasoning", before)
        return after


def final_activity(fmt, data, emit, secret=""):
    """Emit details even when a non-streaming gateway returns only calls or a refusal."""
    activity = Activity(emit, secret)
    activity.report(fmt, data)
    if fmt == "responses":
        for index, item in enumerate(data.get("output") or []):
            activity.response_item(item, index)
        reason = (data.get("incomplete_details") or {}).get("reason") or data.get("status")
    elif fmt == "gemini":
        candidate = data["candidates"][0]
        for part in candidate.get("content", {}).get("parts", []):
            activity.gemini(part)
        reason = candidate.get("finishReason")
    elif fmt == "anthropic":
        for index, block in enumerate(data["content"]):
            activity.anthropic(block, index)
        reason = data.get("stop_reason")
    else:
        choice = data["choices"][0] if fmt == "chat" else data
        activity.chat(choice["message"])
        reason = choice.get("finish_reason") or choice.get("done_reason")
    activity.finish(reason)
    return activity


def packets(response, ndjson, limit):
    try:
        yield from _packets(response, ndjson, limit)
    except (IncompleteRead, ConnectionError) as exc:
        raise ValueError(INCOMPLETE_STREAM) from exc
    except TimeoutError as exc:
        raise ValueError("等待模型回复超时，收到的内容不完整。请缩小整理范围或稍后重试。") from exc
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("模型返回的流式数据不完整或格式有误。请检查连接和 API 格式后重试。") from exc


def _packets(response, ndjson, limit):
    size = 0
    lines = []
    while True:
        raw = response.readline(limit - size + 1)
        size += len(raw)
        if size > limit:
            raise ValueError("API 流式回复过大，已超过本机接收上限。请缩小整理范围。")
        line = raw.decode("utf-8").rstrip("\r\n")
        if ndjson and line:
            yield json.loads(line)
        elif line.startswith("data:"):
            lines.append(line[5:].lstrip(" "))
        elif not line and lines:
            payload = "\n".join(lines)
            lines.clear()
            if payload == "[DONE]":
                return
            yield json.loads(payload)
        if not raw:
            return


def read_reply(response, fmt, emit, limit, counts=None, *, secret=""):
    answer = StringIO()
    activity = Activity(emit, secret)
    chat_text = ChatText(activity)
    complete = truncated = incomplete = False

    def output(text):
        if isinstance(text, str) and text:
            answer.write(text)
            emit("output", text)

    for event in packets(response, fmt=="ollama", limit):
        if not isinstance(event,dict) or event.get("error") or event.get("type") in ("error","response.failed"):
            detail = (event.get("error") or (event.get("response") or {}).get("error") or event.get("message")) if isinstance(event, dict) else None
            if isinstance(detail, dict):
                detail = detail.get("message") or detail.get("code") or detail.get("type")
            raise ValueError("模型服务在生成途中返回错误" + (f"：{activity.clean(str(detail)[:2000])}" if detail else ""))
        kind = event.get("type")
        report = event.get("response") if fmt == "responses" else event
        if fmt == "anthropic" and kind == "message_start":
            report = event.get("message")
        if isinstance(report, dict):
            activity.report(fmt, report)
        if fmt == "responses":
            index = event.get("output_index", 0)
            key = f"response:{index}"
            if kind == "response.output_text.delta":
                output(event.get("delta"))
            elif kind in ("response.reasoning_summary_text.delta", "response.reasoning_summary_text.done",
                          "response.reasoning_text.delta", "response.reasoning_text.done",
                          "response.refusal.delta", "response.refusal.done"):
                label = "summary" if "summary" in kind else "refusal" if "refusal" in kind else "reasoning"
                pos = event.get("summary_index", event.get("content_index", 0))
                activity.part(label, index, pos, event.get("delta") or event.get("text") or event.get("refusal"),
                              full=kind.endswith(".done"))
            elif kind in ("response.output_item.added", "response.output_item.done"):
                item = event.get("item") or {}
                if kind.endswith(".added") and item.get("type") == "reasoning":
                    emit("status", "模型正在思考")
                activity.response_item(item, index)
                if kind.endswith(".done"):
                    activity.finish_args(key)
            elif isinstance(kind, str) and kind.startswith(("response.function_call_arguments.",
                    "response.custom_tool_call_input.", "response.mcp_call_arguments.", "response.code_interpreter_call_code.")):
                activity.tool(key, event.get("name"), delta=event.get("delta"),
                              args=event.get("arguments", event.get("input", event.get("code"))))
                if kind.endswith(".done"):
                    activity.finish_args(key)
            elif isinstance(kind, str) and "_call." in kind:
                activity.tool(key, status=kind.rsplit(".", 1)[-1])
            elif kind in ("response.completed", "response.incomplete"):
                complete = True
                final = event.get("response") or {}
                reason = (final.get("incomplete_details") or {}).get("reason")
                truncated |= reason == "max_output_tokens"
                incomplete |= kind == "response.incomplete" or final.get("status") == "incomplete"
                for index, item in enumerate(final.get("output") or []):
                    activity.response_item(item, index)
                # Some gateways send only a prefix as deltas, then the whole answer at completion.
                if final.get("output"):
                    text = response_text(final)
                    offset = answer.tell()
                    if len(text) > offset and text.startswith(answer.getvalue()):
                        output(text[offset:])
                activity.finish(reason or final.get("status") or kind.split(".")[-1])
        elif fmt == "anthropic":
            block = event.get("content_block", {}) if kind == "content_block_start" else event.get("delta", {})
            index = event.get("index", 0)
            if block.get("type") in ("text", "text_delta"):
                output(block.get("text"))
            elif kind == "content_block_stop":
                activity.finish_args(f"block:{index}")
            else:
                activity.anthropic(block, index)
            if kind == "message_delta":
                activity.finish(block.get("stop_reason"))
                truncated |= block.get("stop_reason") == "max_tokens"
            complete |= kind == "message_stop"
        elif fmt == "gemini":
            for candidate in event.get("candidates", [])[:1]:
                for part in candidate.get("content", {}).get("parts", []):
                    activity.gemini(part)
                    if not part.get("thought"):
                        output(part.get("text"))
                if candidate.get("finishReason"):
                    activity.finish(candidate["finishReason"])
                    complete = True
                    truncated |= candidate["finishReason"] == "MAX_TOKENS"
        else:
            if fmt == "chat":
                choices = event.get("choices", [])
                if not choices:
                    continue
                choice = choices[0]
                message = choice.get("delta") or choice.get("message") or {}
                reason = choice.get("finish_reason")
                complete |= bool(reason)
            else:
                choice = event
                message = event.get("message") or {}
                reason = event.get("done_reason")
                complete |= event.get("done") is True
            truncated |= reason == "length"
            activity.chat(message, choice.get("server_tool_event"), stream=True)
            output(chat_text.feed(chat_content(message)))
            if complete:
                output(chat_text.feed("", end=True))
                activity.finish(reason)
    if truncated:
        raise ValueError(OUTPUT_LIMIT)
    if incomplete:
        raise ValueError(INCOMPLETE_REPLY)
    if not complete:
        raise ValueError(INCOMPLETE_STREAM)
    activity.finish()
    if fmt == "chat" and activity.reason in STOP_ERRORS:
        raise ValueError(STOP_ERRORS[activity.reason])
    if counts is not None:
        counts.update(token_usage(fmt, activity.usage))
    if activity.calls and not answer.getvalue().strip():
        raise ValueError(TOOLS_ONLY)
    return answer.getvalue()
