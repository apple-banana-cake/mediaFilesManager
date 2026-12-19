"""Read provider SSE/NDJSON replies for the live tag review window."""
import json
from http.client import IncompleteRead
from io import StringIO
from .ai_cache import token_usage


OUTPUT_LIMIT = "模型已达到输出长度上限，未应用改动。请缩小整理范围、降低思考强度或选择输出容量更大的模型。"
INCOMPLETE_REPLY = "模型服务报告回复不完整，未生成可保存的建议。请重试或更换模型。"
INCOMPLETE_STREAM = "模型回复不完整，未收到正常结束信号。请检查连接或服务后重试。"


def response_text(data):
    return "".join(part["text"] for item in data.get("output", []) for part in item.get("content") or []
                   if part.get("type") == "output_text")


def final_activity(fmt, data, emit):
    """Non-streaming gateways may still return a public summary or tool names."""
    if fmt == "responses":
        for item in data.get("output", []):
            if item.get("type") == "reasoning":
                for part in item.get("summary", []):
                    if part.get("type") == "summary_text" and part.get("text"):
                        emit("summary", part["text"])
            elif item.get("type", "").endswith("_call"):
                emit("tool", item.get("name") or item["type"])
    elif fmt == "gemini":
        for part in data["candidates"][0]["content"]["parts"]:
            if part.get("thought") and part.get("text"):
                emit("summary", part["text"])
            if part.get("functionCall", {}).get("name"):
                emit("tool", part["functionCall"]["name"])
    elif fmt == "anthropic":
        for block in data["content"]:
            if block.get("type") in ("tool_use", "server_tool_use") and block.get("name"):
                emit("tool", block["name"])
    else:
        message = data["choices"][0]["message"] if fmt == "chat" else data["message"]
        for tool in message.get("tool_calls", []):
            if tool.get("function", {}).get("name"):
                emit("tool", tool["function"]["name"])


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


def read_reply(response, fmt, emit, limit, counts=None):
    answer = StringIO()
    complete = truncated = incomplete = False
    last_phase = None
    usage = {}

    def show(kind, text):
        nonlocal last_phase
        if not isinstance(text,str) or not text:
            return
        if kind == "output":
            answer.write(text)
        if kind != "status" or last_phase != text:
            emit(kind,text)
        last_phase = text if kind == "status" else None

    for event in packets(response, fmt=="ollama", limit):
        if not isinstance(event,dict) or event.get("error") or event.get("type") in ("error","response.failed"):
            detail = (event.get("error") or (event.get("response") or {}).get("error") or event.get("message")) if isinstance(event, dict) else None
            if isinstance(detail, dict):
                detail = detail.get("message") or detail.get("code") or detail.get("type")
            raise ValueError("模型服务在生成途中返回错误" + (f"：{detail}" if detail else ""))
        kind = event.get("type")
        if counts is not None:
            # Usage packets are cumulative. Messages splits input and output across events.
            report = event.get("response") if fmt=="responses" else event
            if fmt=="anthropic" and kind=="message_start":
                report = event.get("message")
            if isinstance(report,dict):
                field = "usageMetadata" if fmt=="gemini" else "usage"
                if isinstance(report.get(field),dict):
                    usage.setdefault(field,{}).update(report[field])
                if fmt=="ollama" and report.get("done"):
                    usage.update({k:report[k] for k in ("prompt_eval_count","eval_count") if k in report})
        if fmt == "responses":
            if kind == "response.output_text.delta":
                show("output",event.get("delta"))
            elif kind == "response.reasoning_summary_text.delta":
                show("summary",event.get("delta"))
            elif kind == "response.output_item.added":
                item = event.get("item",{})
                if item.get("type")=="reasoning":
                    show("status","模型正在思考")
                elif item.get("type","").endswith("_call"):
                    show("tool",item.get("name") or item["type"])
            elif kind in ("response.completed","response.incomplete"):
                complete = True
                final = event.get("response") or {}
                truncated |= (final.get("incomplete_details") or {}).get("reason")=="max_output_tokens"
                incomplete |= kind=="response.incomplete" or final.get("status")=="incomplete"
                # Some gateways send only a prefix as deltas, then the whole answer at completion.
                if final.get("output"):
                    text = response_text(final)
                    offset = answer.tell()
                    if len(text) > offset and text.startswith(answer.getvalue()):
                        show("output", text[offset:])
        elif fmt == "anthropic":
            block = event.get("content_block",{}) if kind=="content_block_start" else event.get("delta",{})
            if block.get("type") in ("text","text_delta"):
                show("output",block.get("text"))
            elif block.get("type") in ("thinking","thinking_delta","redacted_thinking"):
                show("status","模型正在思考")
            elif block.get("type") in ("tool_use","server_tool_use"):
                show("tool",block.get("name"))
            if kind=="message_delta":
                truncated |= block.get("stop_reason")=="max_tokens"
            complete |= kind=="message_stop"
        elif fmt == "gemini":
            for candidate in event.get("candidates",[])[:1]:
                for part in candidate.get("content",{}).get("parts",[]):
                    show("summary" if part.get("thought") else "output",part.get("text"))
                    show("tool",part.get("functionCall",{}).get("name"))
                if candidate.get("finishReason"):
                    complete = True
                    truncated |= candidate["finishReason"]=="MAX_TOKENS"
        else:
            if fmt == "chat":
                choices = event.get("choices",[])
                if not choices:
                    continue
                message = choices[0].get("delta",{})
                reason = choices[0].get("finish_reason")
                complete |= bool(reason)
                truncated |= reason=="length"
            else:
                message = event.get("message",{})
                complete |= event.get("done") is True
                truncated |= event.get("done_reason")=="length"
            if message.get("reasoning_content") or message.get("thinking") or message.get("reasoning"):
                show("status","模型正在思考")
            show("output",message.get("content"))
            for tool in message.get("tool_calls",[]):
                show("tool",tool.get("function",{}).get("name"))
    if truncated:
        raise ValueError(OUTPUT_LIMIT)
    if incomplete:
        raise ValueError(INCOMPLETE_REPLY)
    if not complete:
        raise ValueError(INCOMPLETE_STREAM)
    if counts is not None:
        counts.update(token_usage(fmt, usage))
    return answer.getvalue()
