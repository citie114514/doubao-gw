# -*- coding: utf-8 -*-
"""协议适配层：把三种客户端协议统一成内部 ChatRequest，再把内部产出翻译回目标协议。

支持的入站协议：
  * OpenAI Chat Completions   POST /v1/chat/completions
  * OpenAI Responses          POST /v1/responses
  * Anthropic Messages        POST /v1/messages   (+ /v1/messages/count_tokens)

设计要点：
  1. 只做「协议 <-> 内部 ChatRequest」的翻译，不碰选号/粘性/熔断——那些在 server 层。
  2. 流式翻译必须带规范 `data: ` 前缀（缺前缀时 eventsource 解析器会把事件当未知字段
     丢弃、以空 data 派发；curl 和子串断言都测不出，只有真实客户端会炸）。
  3. Anthropic 形状错误恒为 `{"type":"error","error":{...}}`，不因缺 anthropic-version 头而变。
"""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Iterator


# ---------------------------------------------------------------- 内部模型


@dataclass
class ChatRequest:
    """三种协议归一后的请求。"""
    model: str = ""
    text: str = ""                                  # 最后一条 user 文本
    system: str = ""                                # system / instructions 原文（透传）
    history: list[dict[str, str]] = field(default_factory=list)
    effort: str = "0"
    stream: bool = False
    conversation_id: str = ""
    max_tokens: int = 0
    temperature: float | None = None
    stop: list[str] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class ChatDelta:
    """内部产出（流式单帧）。"""
    text: str = ""
    thinking: str = ""
    conversation_id: str = ""


# ---------------------------------------------------------------- 文本抽取


def _flatten_content(content: Any) -> str:
    """把 string / parts 数组统一成纯文本。"""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for p in content:
            if isinstance(p, str):
                parts.append(p)
            elif isinstance(p, dict):
                t = p.get("type")
                if t in ("text", "input_text", "output_text", "summary_text"):
                    parts.append(str(p.get("text") or ""))
                elif t in ("image_url", "input_image", "image"):
                    parts.append("[图片]")
                elif t == "tool_result":
                    # Anthropic 工具结果：content 可以是字符串或 block 数组
                    parts.append(_flatten_content(p.get("content")))
                elif t == "tool_use":
                    parts.append(f"[调用工具 {p.get('name') or ''}]")
        return "".join(parts)
    return str(content)


# ---------------------------------------------------------------- OpenAI Chat


def parse_openai_chat(body: dict[str, Any]) -> ChatRequest:
    msgs = body.get("messages") or []
    req = ChatRequest(
        model=str(body.get("model") or ""),
        stream=bool(body.get("stream")),
        conversation_id=str(body.get("conversation_id") or ""),
        max_tokens=int(body.get("max_tokens") or 0),
        temperature=body.get("temperature"),
        raw=body,
    )
    stop = body.get("stop")
    if isinstance(stop, str):
        req.stop = [stop]
    elif isinstance(stop, list):
        req.stop = [str(s) for s in stop]

    sys_parts: list[str] = []
    last_user = ""
    hist: list[dict[str, str]] = []
    pending: str | None = None       # 待入历史的 user 文本

    def flush() -> None:
        nonlocal pending
        if pending is not None:
            hist.append({"role": "user", "content": pending})
            pending = None

    for m in msgs:
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "user")
        txt = _flatten_content(m.get("content"))
        if role in ("system", "developer"):
            if txt.strip():
                sys_parts.append(txt)
            continue
        if role == "user":
            # 上一条 user 还没进历史 -> 先入，保持原始顺序
            flush()
            pending = txt
        else:
            # assistant / tool：先把前面的 user 落进历史，再追加自己
            flush()
            if txt.strip():
                hist.append({"role": role, "content": txt})
    # 最后一条 user 是当前提问，不进历史
    last_user = pending if pending is not None else ""
    req.system = "\n\n".join(sys_parts)
    req.text = last_user
    req.history = hist
    return req


def openai_chunk(cid: str, model: str, delta: dict[str, Any],
                 finish: str | None = None) -> bytes:
    obj = {
        "id": cid, "object": "chat.completion.chunk",
        "created": int(time.time()), "model": model,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }
    return b"data: " + json.dumps(obj, ensure_ascii=False).encode("utf-8") + b"\n\n"


def openai_response(cid: str, model: str, content: str, reasoning: str,
                    conv: str, usage: dict[str, int] | None = None) -> dict[str, Any]:
    msg: dict[str, Any] = {"role": "assistant", "content": content}
    if reasoning:
        msg["reasoning_content"] = reasoning
    return {
        "id": cid, "object": "chat.completion", "created": int(time.time()),
        "model": model, "conversation_id": conv,
        "choices": [{"index": 0, "message": msg, "finish_reason": "stop"}],
        "usage": usage or {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }


# ---------------------------------------------------------------- OpenAI Responses


def parse_openai_responses(body: dict[str, Any]) -> ChatRequest:
    """Responses API：instructions + input（字符串或 item 数组）。"""
    req = ChatRequest(
        model=str(body.get("model") or ""),
        stream=bool(body.get("stream")),
        conversation_id=str(body.get("conversation_id") or ""),
        max_tokens=int(body.get("max_output_tokens") or 0),
        temperature=body.get("temperature"),
        raw=body,
    )

    instr = body.get("instructions")
    if isinstance(instr, str) and instr.strip():
        req.system = instr

    inp = body.get("input")
    last_user = ""
    hist: list[dict[str, str]] = []
    sys_extra: list[str] = []
    pending: str | None = None

    def flush() -> None:
        nonlocal pending
        if pending is not None:
            hist.append({"role": "user", "content": pending})
            pending = None

    if isinstance(inp, str):
        last_user = inp
    elif isinstance(inp, list):
        for item in inp:
            if isinstance(item, str):
                flush()
                pending = item
                continue
            if not isinstance(item, dict):
                continue
            typ = item.get("type")
            role = item.get("role")
            if typ == "message" or role:
                txt = _flatten_content(item.get("content"))
                if role in ("system", "developer"):
                    if txt.strip():
                        sys_extra.append(txt)
                elif role == "user":
                    flush()
                    pending = txt
                else:
                    flush()
                    if txt.strip():
                        hist.append({"role": role or "assistant", "content": txt})
            elif typ == "function_call_output":
                flush()
                out = _flatten_content(item.get("output"))
                if out.strip():
                    hist.append({"role": "tool", "content": out})
            elif typ == "function_call":
                flush()
                nm = item.get("name") or ""
                args = item.get("arguments") or ""
                hist.append({"role": "assistant",
                             "content": f"[调用工具 {nm}] {args}"})

    if sys_extra:
        req.system = "\n\n".join([req.system] + sys_extra).strip()
    req.text = pending if pending is not None else last_user
    req.history = hist

    # reasoning.effort
    r = body.get("reasoning")
    if isinstance(r, dict) and r.get("effort"):
        from .protocol import clamp_effort_str
        req.effort = clamp_effort_str(r["effort"], "0")
    return req


def responses_created(cid: str, model: str) -> bytes:
    obj = {
        "type": "response.created",
        "response": {
            "id": cid, "object": "response", "created_at": int(time.time()),
            "model": model, "status": "in_progress", "output": [],
        },
    }
    return b"data: " + json.dumps(obj, ensure_ascii=False).encode("utf-8") + b"\n\n"


def responses_delta(cid: str, model: str, text: str,
                    item_id: str, output_index: int = 0,
                    content_index: int = 0) -> bytes:
    obj = {
        "type": "response.output_text.delta",
        "item_id": item_id, "output_index": output_index,
        "content_index": content_index, "delta": text,
    }
    return b"data: " + json.dumps(obj, ensure_ascii=False).encode("utf-8") + b"\n\n"


def responses_reasoning_delta(item_id: str, text: str) -> bytes:
    obj = {
        "type": "response.reasoning_summary_text.delta",
        "item_id": item_id, "output_index": 0, "summary_index": 0, "delta": text,
    }
    return b"data: " + json.dumps(obj, ensure_ascii=False).encode("utf-8") + b"\n\n"


def responses_completed(cid: str, model: str, text: str, thinking: str,
                        usage: dict[str, int]) -> bytes:
    output: list[dict[str, Any]] = []
    if thinking:
        output.append({
            "type": "reasoning", "id": f"rs_{cid[-12:]}",
            "summary": [{"type": "summary_text", "text": thinking}],
        })
    output.append({
        "type": "message", "id": f"msg_{cid[-12:]}", "role": "assistant",
        "status": "completed",
        "content": [{"type": "output_text", "text": text, "annotations": []}],
    })
    obj = {
        "type": "response.completed",
        "response": {
            "id": cid, "object": "response", "created_at": int(time.time()),
            "model": model, "status": "completed",
            "output": output,
            "usage": {
                "input_tokens": usage.get("prompt_tokens", 0),
                "output_tokens": usage.get("completion_tokens", 0),
                "total_tokens": usage.get("total_tokens", 0),
                "output_tokens_details": {
                    "reasoning_tokens": max(1, len(thinking) // 3) if thinking else 0,
                },
            },
        },
    }
    return b"data: " + json.dumps(obj, ensure_ascii=False).encode("utf-8") + b"\n\n"


def responses_response(cid: str, model: str, text: str, thinking: str,
                       usage: dict[str, int]) -> dict[str, Any]:
    output: list[dict[str, Any]] = []
    if thinking:
        output.append({
            "type": "reasoning", "id": f"rs_{cid[-12:]}", "summary": [
                {"type": "summary_text", "text": thinking}],
        })
    output.append({
        "type": "message", "id": f"msg_{cid[-12:]}", "role": "assistant",
        "status": "completed",
        "content": [{"type": "output_text", "text": text, "annotations": []}],
    })
    return {
        "id": cid, "object": "response", "created_at": int(time.time()),
        "model": model, "status": "completed", "output": output,
        "usage": {
            "input_tokens": usage.get("prompt_tokens", 0),
            "output_tokens": usage.get("completion_tokens", 0),
            "total_tokens": usage.get("total_tokens", 0),
        },
    }


# ---------------------------------------------------------------- Anthropic Messages


def parse_anthropic(body: dict[str, Any]) -> ChatRequest:
    req = ChatRequest(
        model=str(body.get("model") or ""),
        stream=bool(body.get("stream")),
        conversation_id=str(body.get("conversation_id") or ""),
        max_tokens=int(body.get("max_tokens") or 0),
        temperature=body.get("temperature"),
        raw=body,
    )
    stop = body.get("stop_sequences")
    if isinstance(stop, list):
        req.stop = [str(s) for s in stop]

    sys_parts: list[str] = []
    sysv = body.get("system")
    if isinstance(sysv, str):
        sys_parts.append(sysv)
    elif isinstance(sysv, list):
        for b in sysv:
            if isinstance(b, dict) and b.get("type") == "text":
                sys_parts.append(str(b.get("text") or ""))
            elif isinstance(b, str):
                sys_parts.append(b)
    req.system = "\n\n".join(x for x in sys_parts if x.strip())

    last_user = ""
    hist: list[dict[str, str]] = []
    pending: str | None = None

    def flush() -> None:
        nonlocal pending
        if pending is not None:
            hist.append({"role": "user", "content": pending})
            pending = None

    for m in body.get("messages") or []:
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "user")
        content = m.get("content")
        txt = _flatten_content(content)
        # Claude Code 实测会在 messages 里放 role:"system"，容忍它
        if role in ("system", "developer"):
            if txt.strip():
                req.system = (req.system + "\n\n" + txt).strip()
            continue
        is_tool = (role == "tool" or (
            isinstance(content, list)
            and any(isinstance(b, dict) and b.get("type") == "tool_result"
                    for b in content)))
        if role == "user" and not is_tool:
            flush()
            pending = txt
        else:
            flush()
            if txt.strip():
                hist.append({"role": "tool" if is_tool else role, "content": txt})
    req.text = pending if pending is not None else last_user
    req.history = hist

    th = body.get("thinking")
    if isinstance(th, dict):
        from .protocol import clamp_effort_str
        if th.get("type") in ("enabled", "adaptive"):
            req.effort = clamp_effort_str(th.get("effort") or 5, "5")
    return req


def anthropic_message_start(msg_id: str, model: str, input_tokens: int) -> bytes:
    obj = {
        "type": "message_start",
        "message": {
            "id": msg_id, "type": "message", "role": "assistant", "model": model,
            "content": [], "stop_reason": None, "stop_sequence": None,
            "usage": {"input_tokens": input_tokens, "output_tokens": 1},
        },
    }
    return b"data: " + json.dumps(obj, ensure_ascii=False).encode("utf-8") + b"\n\n"


def anthropic_block_start(index: int, block_type: str = "text") -> bytes:
    if block_type == "thinking":
        blk = {"type": "thinking", "thinking": "", "signature": ""}
    else:
        blk = {"type": "text", "text": ""}
    obj = {"type": "content_block_start", "index": index, "content_block": blk}
    return b"data: " + json.dumps(obj, ensure_ascii=False).encode("utf-8") + b"\n\n"


def anthropic_block_delta(index: int, text: str,
                          block_type: str = "text") -> bytes:
    if block_type == "thinking":
        d = {"type": "thinking_delta", "thinking": text}
    else:
        d = {"type": "text_delta", "text": text}
    obj = {"type": "content_block_delta", "index": index, "delta": d}
    return b"data: " + json.dumps(obj, ensure_ascii=False).encode("utf-8") + b"\n\n"


def anthropic_block_stop(index: int) -> bytes:
    obj = {"type": "content_block_stop", "index": index}
    return b"data: " + json.dumps(obj, ensure_ascii=False).encode("utf-8") + b"\n\n"


def anthropic_message_delta(output_tokens: int, stop_reason: str = "end_turn") -> bytes:
    obj = {
        "type": "message_delta",
        "delta": {"stop_reason": stop_reason, "stop_sequence": None},
        "usage": {"output_tokens": output_tokens},
    }
    return b"data: " + json.dumps(obj, ensure_ascii=False).encode("utf-8") + b"\n\n"


def anthropic_message_stop() -> bytes:
    return b'data: {"type":"message_stop"}\n\n'


def anthropic_response(msg_id: str, model: str, text: str, thinking: str,
                       usage: dict[str, int]) -> dict[str, Any]:
    content: list[dict[str, Any]] = []
    if thinking:
        content.append({"type": "thinking", "thinking": thinking, "signature": ""})
    content.append({"type": "text", "text": text})
    return {
        "id": msg_id, "type": "message", "role": "assistant", "model": model,
        "content": content,
        "stop_reason": "end_turn", "stop_sequence": None,
        "usage": {
            "input_tokens": usage.get("prompt_tokens", 0),
            "output_tokens": usage.get("completion_tokens", 0),
        },
    }


def anthropic_error(msg: str, err_type: str = "api_error") -> dict[str, Any]:
    """Anthropic 形状恒定为 {"type":"error","error":{...}}。"""
    return {"type": "error", "error": {"type": err_type, "message": msg}}


def anthropic_sse_error(msg: str, err_type: str = "api_error") -> bytes:
    obj = {"type": "error", "error": {"type": err_type, "message": msg}}
    return b"data: " + json.dumps(obj, ensure_ascii=False).encode("utf-8") + b"\n\n"


# ---------------------------------------------------------------- 通用


def new_id(prefix: str) -> str:
    return prefix + uuid.uuid4().hex[:24]


def estimate_usage(prompt: str, completion: str) -> dict[str, int]:
    """豆包 SSE 不回 usage，按字符粗估（中文≈1.7 字符/token）。"""
    p = max(1, int(len(prompt) / 1.7))
    c = max(1, int(len(completion) / 1.7))
    return {"prompt_tokens": p, "completion_tokens": c, "total_tokens": p + c}
