# -*- coding: utf-8 -*-
"""网关验收：全模型 + 流式/非流式 + 多轮 + 思考 + 错误路径。"""
import json
import sys
import time

import requests

BASE = "http://127.0.0.1:7866"

# 默认模型从服务端动态目录取（不硬编码）
try:
    _mj = requests.get(f"{BASE}/v1/models", timeout=15).json()
    _ids = [m["id"] for m in _mj["data"] if not m["id"].endswith("-think")]
    DEFAULT_MODEL = _ids[0] if _ids else "DeepSeek V4.1 Flash"
except Exception:
    DEFAULT_MODEL = "DeepSeek V4.1 Flash"
OK, FAIL = [], []


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}  {detail}")
    return cond


def chat(body, stream=False, timeout=180):
    r = requests.post(f"{BASE}/v1/chat/completions", json=body,
                      stream=stream, timeout=timeout)
    return r


def chat_r(body, stream=False, timeout=300, retries=3):
    """对风控 429 做退避重试，模拟真实客户端遇到临时拦截的行为。"""
    r = chat(body, stream=stream, timeout=timeout)
    for a in range(retries):
        if r.status_code == 200:
            return r
        time.sleep(4 * (a + 1))
        r = chat(body, stream=stream, timeout=timeout)
    return r


def collect_stream(r):
    text, think, conv, done = [], [], None, False
    for line in r.iter_lines(decode_unicode=False):
        if not line:
            continue
        s = line.decode("utf-8", "replace")
        if not s.startswith("data: "):
            continue
        p = s[6:]
        if p == "[DONE]":
            done = True
            break
        try:
            j = json.loads(p)
        except Exception:
            continue
        if "error" in j:
            continue
        d = j["choices"][0]["delta"]
        if d.get("conversation_id"):
            conv = d["conversation_id"]
        if d.get("content"):
            text.append(d["content"])
        if d.get("reasoning_content"):
            think.append(d["reasoning_content"])
    return "".join(text), "".join(think), conv, done


def main():
    print("=" * 64)
    print(" 1. 健康检查 / 模型清单")
    print("=" * 64)
    h = requests.get(f"{BASE}/health", timeout=10).json()
    check("health", h.get("status") == "ok", json.dumps(h, ensure_ascii=False))
    m = requests.get(f"{BASE}/v1/models", timeout=10).json()
    ids = [x["id"] for x in m["data"]]
    check("models 数量", len([i for i in ids if not i.endswith("-think")]) == 10,
          f"{len(ids)} 条（含 think 别名）")

    print()
    print("=" * 64)
    print(" 2. 全模型非流式（跟随客户端动态目录）")
    print("=" * 64)
    # 从 /v1/models 拿真实目录，不硬编码
    mj = requests.get(f"{BASE}/v1/models", timeout=15).json()
    models = [m["id"] for m in mj["data"] if not m["id"].endswith("-think")]
    cat = mj.get("catalog") or {}
    print(f"    目录来源={cat.get('source')} 共 {len(models)} 个")
    for mdl in models:
        t0 = time.time()
        try:
            r = chat({"model": mdl,
                      "messages": [{"role": "user", "content": "只回复 OK"}]})
            # 429 = 风控临时拦截，测试侧也退避重试，模拟真实客户端
            for attempt in range(4):
                if r.status_code == 200:
                    break
                time.sleep(4 * (attempt + 1))
                r = chat({"model": mdl,
                          "messages": [{"role": "user", "content": "只回复 OK"}]})
            if r.status_code != 200:
                check(f"model {mdl}", False, f"HTTP {r.status_code} {r.text[:100]}")
                continue
            j = r.json()
            c = j["choices"][0]["message"]["content"]
            check(f"model {mdl}", bool(c.strip()),
                  f"{len(c)} chars {time.time()-t0:.1f}s conv={j.get('conversation_id')}")
        except Exception as e:
            check(f"model {mdl}", False, str(e)[:100])
        time.sleep(2.5)   # 节流：风控是累积触发，串行压速降低误判

    print()
    print("=" * 64)
    print(" 3. 流式")
    print("=" * 64)
    r = chat_r({"model": DEFAULT_MODEL,
                 "messages": [{"role": "user", "content": "数到五，每个数字一行"}],
                 "stream": True}, stream=True)
    t, th, conv, done = collect_stream(r)
    check("stream 有正文", len(t) > 3, f"{len(t)} chars")
    check("stream [DONE]", done)
    check("stream conv_id", bool(conv), str(conv))
    print(f"       正文: {t[:120]!r}")

    print()
    print("=" * 64)
    print(" 4. 思考模式")
    print("=" * 64)
    r = chat_r({"model": DEFAULT_MODEL + "-think",
                 "messages": [{"role": "user", "content": "9.11 和 9.9 哪个大？"}],
                 "stream": True}, stream=True)
    t, th, conv, done = collect_stream(r)
    check("think 有正文", len(t) > 3, f"{len(t)} chars")
    check("think 有 reasoning", len(th) > 0, f"{len(th)} chars: {th[:60]!r}")

    print()
    print("=" * 64)
    print(" 5. 多轮上下文")
    print("=" * 64)
    try:
        ephemeral = requests.get(f"{BASE}/health", timeout=10).json().get("ephemeral", True)
    except Exception:
        ephemeral = True

    if ephemeral:
        # 临时会话模式：服务端不保留上下文，多轮靠客户端重发完整历史
        # （这正是 Claude Code / Codex 等 agent 客户端的真实用法）
        r1 = chat_r({"model": DEFAULT_MODEL,
                      "messages": [{"role": "user", "content": "我叫小明，记住这个名字"}]})
        ans1 = r1.json()["choices"][0]["message"]["content"]
        check("首轮有回复", bool(ans1.strip()), f"{len(ans1)} chars")

        r2 = chat_r({"model": DEFAULT_MODEL,
                      "messages": [
                          {"role": "user", "content": "我叫小明，记住这个名字"},
                          {"role": "assistant", "content": ans1},
                          {"role": "user", "content": "我叫什么？只回答名字"},
                      ]})
        ans2 = r2.json()["choices"][0]["message"]["content"]
        check("多轮（压历史）记住上下文", "小明" in ans2, f"{ans2[:80]!r}")

        # 客户端不应留对话：服务端会话列表应为空
        r3 = chat_r({"model": DEFAULT_MODEL,
                      "messages": [{"role": "user", "content": "第二次"}]})
        check("临时会话仍可继续对话", r3.status_code == 200)
    else:
        # 非临时模式：用 conversation_id 续接
        r1 = chat_r({"model": DEFAULT_MODEL,
                      "messages": [{"role": "user", "content": "我叫小明，记住这个名字"}]})
        cid = r1.json().get("conversation_id")
        check("首轮拿到 conv", bool(cid), str(cid))
        r2 = chat_r({"model": DEFAULT_MODEL, "conversation_id": cid,
                      "messages": [{"role": "user", "content": "我叫什么？只回答名字"}]})
        ans = r2.json()["choices"][0]["message"]["content"]
        check("多轮记住上下文", "小明" in ans, f"{ans[:80]!r}")

    print()
    print("=" * 64)
    print(" 6. 错误路径")
    print("=" * 64)
    r = chat({"model": DEFAULT_MODEL, "messages": []})
    check("空 messages -> 400", r.status_code == 400, f"HTTP {r.status_code}")
    r = chat({"model": "完全不存在的模型", "messages": [{"role": "user", "content": "hi"}]})
    check("未知模型 -> 回落默认", r.status_code == 200, f"HTTP {r.status_code}")
    r = requests.post(f"{BASE}/v1/chat/completions", data=b"not json",
                      headers={"Content-Type": "application/json"}, timeout=30)
    check("非法 JSON -> 400", r.status_code == 400, f"HTTP {r.status_code}")

    print()
    print("=" * 64)
    print(" 7. 长回答完整性（对照 brief 长度）")
    print("=" * 64)
    r = chat_r({"model": DEFAULT_MODEL,
                "messages": [{"role": "user",
                              "content": "用 300 字介绍 TCP 拥塞控制的四个阶段"}]})
    c = r.json()["choices"][0]["message"]["content"]
    check("长回答 >= 200 chars", len(c) >= 200, f"{len(c)} chars")

    print()
    print("=" * 64)
    print(f" 结果：{len(OK)} PASS / {len(FAIL)} FAIL")
    print("=" * 64)
    if FAIL:
        print("失败项：")
        for f in FAIL:
            print("  -", f)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
