# -*- coding: utf-8 -*-
"""三协议端点验收：OpenAI Chat / OpenAI Responses / Anthropic Messages。

每个协议测：流式 + 非流式 + system 透传 + 临时会话。
"""
import json
import sys
import time

import requests

BASE = "http://127.0.0.1:7866"
OK, FAIL = [], []


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}  {detail}")
    return cond


def sse_frames(resp):
    """严格按 SSE 规范解析：data: 前缀必须存在。"""
    frames = []
    ev, data = None, ""
    for raw in resp.iter_lines(decode_unicode=False):
        if raw is None:
            continue
        line = raw.decode("utf-8", "replace")
        if line.startswith("event:"):
            ev = line[6:].strip()
            continue
        if line.startswith("data:"):
            data += line[5:].strip()
            continue
        if line.strip() != "":
            continue
        if ev or data:
            frames.append((ev, data))
        ev, data = None, ""
    if ev or data:
        frames.append((ev, data))
    return frames


def post_r(url, **kw):
    """对风控 429 退避重试（模拟真实客户端行为）。"""
    r = requests.post(url, **kw)
    for a in range(4):
        if r.status_code != 429:
            return r
        time.sleep(5 * (a + 1))
        r = requests.post(url, **kw)
    return r


SYS_PROMPT = "你是验收测试专用助手，回答必须以【TEST】开头，不要解释。"


def test_openai_chat():
    print("\n" + "=" * 66)
    print(" 1. OpenAI Chat Completions")
    print("=" * 66)

    # 非流式 + system 透传
    r = post_r(f"{BASE}/v1/chat/completions", json={
        "model": "deepseek-v4-flash",
        "messages": [
            {"role": "system", "content": SYS_PROMPT},
            {"role": "user", "content": "说一句话"},
        ],
    }, timeout=180)
    if r.status_code != 200:
        return check("chat 非流式", False, f"HTTP {r.status_code} {r.text[:150]}")
    j = r.json()
    c = j["choices"][0]["message"]["content"]
    check("chat 非流式 200", True, f"{len(c)} chars")
    check("chat system 透传生效", "TEST" in c, repr(c[:80]))

    # 流式
    r = post_r(f"{BASE}/v1/chat/completions", json={
        "model": "deepseek-v4-flash",
        "messages": [{"role": "user", "content": "数到三"}],
        "stream": True,
    }, stream=True, timeout=180)
    frames = sse_frames(r)
    bad = [d for _, d in frames if d and not d.startswith(("{", "["))]
    txt = []
    done = False
    for _, d in frames:
        if d == "[DONE]":
            done = True
            continue
        try:
            o = json.loads(d)
        except Exception:
            continue
        if "choices" in o:
            delta = o["choices"][0]["delta"]
            if delta.get("content"):
                txt.append(delta["content"])
    check("chat 流式 [DONE]", done)
    check("chat 流式有正文", len("".join(txt)) > 0, f"{len(''.join(txt))} chars")
    check("chat 流式帧格式合法", not bad, f"{len(bad)} 个异常帧")


def test_openai_responses():
    print("\n" + "=" * 66)
    print(" 2. OpenAI Responses（Codex 直连）")
    print("=" * 66)

    # 非流式
    r = post_r(f"{BASE}/v1/responses", json={
        "model": "deepseek-v4-flash",
        "instructions": SYS_PROMPT,
        "input": "说一句话",
    }, timeout=180)
    if r.status_code != 200:
        return check("responses 非流式", False, f"HTTP {r.status_code} {r.text[:200]}")
    j = r.json()
    check("responses 非流式 200", True)
    check("responses object 正确", j.get("object") == "response", j.get("object"))
    check("responses 有 output", isinstance(j.get("output"), list),
          f"{len(j.get('output') or [])} 项")
    texts = []
    for item in j.get("output") or []:
        if item.get("type") == "message":
            for c in item.get("content") or []:
                if c.get("type") == "output_text":
                    texts.append(c.get("text", ""))
    body = "".join(texts)
    check("responses 有正文", len(body) > 0, f"{len(body)} chars")
    check("responses instructions 透传", "TEST" in body, repr(body[:80]))
    check("responses 有 usage",
          isinstance((j.get("usage") or {}).get("input_tokens"), int),
          json.dumps(j.get("usage") or {}))

    # 流式
    r = post_r(f"{BASE}/v1/responses", json={
        "model": "deepseek-v4-flash",
        "input": "数到三",
        "stream": True,
    }, stream=True, timeout=180)
    frames = sse_frames(r)
    types = []
    deltas = []
    for _, d in frames:
        if not d or d == "[DONE]":
            continue
        try:
            o = json.loads(d)
        except Exception:
            continue
        types.append(o.get("type"))
        if o.get("type") == "response.output_text.delta":
            deltas.append(o.get("delta") or "")
    check("responses 流有 created", "response.created" in types)
    check("responses 流有 completed", "response.completed" in types)
    check("responses 流有正文", len("".join(deltas)) > 0, f"{len(''.join(deltas))} chars")
    # 关键：completed 帧必须带 usage
    comp = None
    for _, d in frames:
        if d and d != "[DONE]":
            try:
                o = json.loads(d)
                if o.get("type") == "response.completed":
                    comp = o
            except Exception:
                pass
    check("responses completed 带 usage",
          bool(comp and (comp.get("response") or {}).get("usage")),
          json.dumps((comp or {}).get("response", {}).get("usage") or {})[:120])


def test_anthropic():
    print("\n" + "=" * 66)
    print(" 3. Anthropic Messages（Claude Code 直连）")
    print("=" * 66)
    H = {"anthropic-version": "2023-06-01"}

    # 非流式
    r = post_r(f"{BASE}/v1/messages", headers=H, json={
        "model": "deepseek-v4-flash",
        "max_tokens": 1024,
        "system": SYS_PROMPT,
        "messages": [{"role": "user", "content": "说一句话"}],
    }, timeout=180)
    if r.status_code != 200:
        return check("messages 非流式", False, f"HTTP {r.status_code} {r.text[:200]}")
    j = r.json()
    check("messages 非流式 200", True)
    check("messages type=message", j.get("type") == "message", j.get("type"))
    check("messages role=assistant", j.get("role") == "assistant")
    texts = [b.get("text", "") for b in (j.get("content") or [])
             if b.get("type") == "text"]
    body = "".join(texts)
    check("messages 有正文", len(body) > 0, f"{len(body)} chars")
    check("messages system 透传", "TEST" in body, repr(body[:80]))
    check("messages 有 usage",
          isinstance((j.get("usage") or {}).get("output_tokens"), int))

    # 流式
    r = post_r(f"{BASE}/v1/messages", headers=H, json={
        "model": "deepseek-v4-flash",
        "max_tokens": 1024,
        "messages": [{"role": "user", "content": "数到三"}],
        "stream": True,
    }, stream=True, timeout=180)
    frames = sse_frames(r)
    types = []
    deltas = []
    for _, d in frames:
        if not d:
            continue
        try:
            o = json.loads(d)
        except Exception:
            continue
        types.append(o.get("type"))
        if o.get("type") == "content_block_delta":
            dd = o.get("delta") or {}
            if dd.get("type") == "text_delta":
                deltas.append(dd.get("text") or "")
    check("messages 流有 message_start", "message_start" in types)
    check("messages 流有 content_block_start", "content_block_start" in types)
    check("messages 流有 content_block_stop", "content_block_stop" in types)
    check("messages 流有 message_delta", "message_delta" in types)
    check("messages 流有 message_stop", "message_stop" in types)
    check("messages 流有正文", len("".join(deltas)) > 0, f"{len(''.join(deltas))} chars")

    # count_tokens
    r = requests.post(f"{BASE}/v1/messages/count_tokens", headers=H, json={
        "model": "deepseek-v4-flash", "max_tokens": 100,
        "messages": [{"role": "user", "content": "hello world " * 20}],
    }, timeout=30)
    check("count_tokens 200", r.status_code == 200)
    check("count_tokens 有 input_tokens",
          isinstance((r.json() or {}).get("input_tokens"), int),
          str((r.json() or {}).get("input_tokens")))

    # 错误形状：必须是 Anthropic 形状
    r = post_r(f"{BASE}/v1/messages", headers=H, json={
        "model": "deepseek-v4-flash", "max_tokens": 10, "messages": [],
    }, timeout=30)
    ok_shape = (r.status_code >= 400 and isinstance(r.json().get("error"), dict)
                and r.json().get("type") == "error")
    check("messages 错误形状为 Anthropic", ok_shape,
          f"HTTP {r.status_code} {r.text[:100]}")


def test_ephemeral():
    print("\n" + "=" * 66)
    print(" 4. 临时会话（客户端内无对话）")
    print("=" * 66)
    r = requests.get(f"{BASE}/admin/logs", timeout=20)
    if r.status_code != 200:
        return check("admin/logs", False, f"HTTP {r.status_code}")
    j = r.json()
    eph = j.get("ephemeral") or []
    check("有 ephemeral 删除记录", len(eph) > 0, f"{len(eph)} 条")
    ok_deletes = [e for e in eph if e.get("ok")]
    check("会话删除成功", len(ok_deletes) > 0,
          f"{len(ok_deletes)}/{len(eph)} 成功")
    if eph:
        print(f"        最近: {json.dumps(eph[-1], ensure_ascii=False)}")


def main():
    t0 = time.time()
    test_openai_chat()
    test_openai_responses()
    test_anthropic()
    test_ephemeral()
    print("\n" + "=" * 66)
    print(f" 结果：{len(OK)} PASS / {len(FAIL)} FAIL   ({time.time()-t0:.0f}s)")
    print("=" * 66)
    if FAIL:
        print("失败项：")
        for f in FAIL:
            print("  -", f)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
