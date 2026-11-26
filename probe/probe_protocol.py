# -*- coding: utf-8 -*-
"""深挖协议：思考链结构、多轮续接、可用模型清单、SSE_REPLY_END 收尾语义。"""
import json
import os
import sys
import time
import uuid

import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GOLDEN = os.path.join(os.path.dirname(ROOT), "data", "golden_request.json")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cdp import CDP
from probe_http import QS, UA, DEVICE_ID, build_body


def sess():
    c = CDP().connect()
    ck = c.cookies()
    c.close()
    s = requests.Session()
    for k, v in ck.items():
        s.cookies.set(k, v, domain=".doubao.com")
    s.headers.update({
        "User-Agent": UA, "Content-Type": "application/json",
        "Accept": "text/event-stream", "Accept-Language": "zh-CN,zh;q=0.9",
        "Origin": "https://www.doubao.com", "Referer": "https://www.doubao.com/chat/",
    })
    return s


def url_for():
    return "https://www.doubao.com/chat/completion?" + "&".join(f"{k}={v}" for k, v in QS.items())


def run(s, body, label="", dump=False, timeout=180):
    print(f"\n########## {label} ##########")
    t0 = time.time()
    r = s.post(url_for(), json=body, stream=True, timeout=timeout)
    print(f"HTTP {r.status_code} ct={r.headers.get('content-type')} {time.time()-t0:.1f}s")
    if r.status_code != 200:
        print("BODY:", r.text[:1500])
        return None
    frames, ev, data = [], None, ""
    for raw in r.iter_lines(decode_unicode=False):
        if raw is None:
            continue
        line = raw.decode("utf-8", "replace")
        if line.startswith("event:"):
            ev = line[6:].strip()
        elif line.startswith("data:"):
            data += line[5:].strip()
        elif line == "":
            if ev:
                frames.append((ev, data))
            ev, data = None, ""
    from collections import Counter
    print("事件:", dict(Counter(e for e, _ in frames)))
    if dump:
        for e, d in frames:
            if e in ("SSE_ACK", "STREAM_MSG_NOTIFY", "STREAM_CHUNK", "STREAM_ERROR",
                     "SSE_REPLY_END", "CHUNK_DELTA"):
                print(f"\n--- {e} ---\n{d[:1600]}")
    return frames


def extract(frames):
    text, think, conv, sec = [], [], None, None
    for e, d in frames:
        try:
            j = json.loads(d) if d else {}
        except Exception:
            j = {}
        if e == "SSE_ACK":
            acm = j.get("ack_client_meta", {})
            conv = acm.get("conversation_id") or conv
            sec = acm.get("section_id") or sec
        elif e == "CHUNK_DELTA":
            if j.get("text"):
                text.append(j["text"])
        elif e == "STREAM_CHUNK":
            for op in j.get("patch_op", []):
                pv = op.get("patch_value") or {}
                for cb in pv.get("content_block") or []:
                    bt, c2 = cb.get("block_type"), cb.get("content") or {}
                    if bt == 10000:
                        t = (c2.get("text_block") or {}).get("text")
                        if t:
                            text.append(t)
                    elif bt == 10040:
                        tb = c2.get("thinking_block") or {}
                        for k in ("content", "text", "delta", "summary"):
                            if tb.get(k):
                                think.append(str(tb[k]))
        elif e == "SSE_REPLY_END":
            # 兜底：msg_finish_attr.brief
            for key in ("brief",):
                v = j.get(key) or (j.get("msg_finish_attr") or {}).get(key)
                if v:
                    text.append(str(v))
    return "".join(text), "".join(think), conv, sec


def main():
    s = sess()

    # 1) 思考模式（reasoning_effort 高）
    b = build_body("9.11 和 9.9 哪个大？只回答结论")
    b["option"]["conversation_init_ext"]["reasoning_effort"] = "5"
    b["option"]["model_config"]["reasoning_effort"] = 5
    b["option"]["aggregate_params"]["reasoning_effort"] = "5"
    b["option"]["need_deep_think"] = 10001
    f1 = run(s, b, "思考模式 reasoning_effort=5", dump=True)
    if f1:
        t, th, conv, sec = extract(f1)
        print(f"\n>>> 正文[{len(t)}]: {t[:400]}")
        print(f">>> 思考[{len(th)}]: {th[:400]}")
        print(f">>> conv={conv} sec={sec}")

    # 2) 多轮续接：带 conversation_id 追问
    if f1:
        conv = extract(f1)[2]
        b2 = build_body("刚才我问了什么？一句话回答")
        b2["client_meta"]["conversation_id"] = conv
        b2["client_meta"]["local_conversation_id"] = b["client_meta"]["local_conversation_id"]
        b2["option"]["need_create_conversation"] = False
        b2["option"]["conversation_init_option"]["need_ack_conversation"] = False
        b2["option"]["conversation_init_ext"]["reasoning_effort"] = "0"
        b2["option"]["model_config"]["reasoning_effort"] = 0
        b2["option"]["aggregate_params"]["reasoning_effort"] = "0"
        f2 = run(s, b2, f"多轮续接 conv={conv}", dump=True)
        if f2:
            t2, th2, conv2, _ = extract(f2)
            print(f"\n>>> 正文[{len(t2)}]: {t2[:400]}")
            print(f">>> conv2={conv2}")

    # 3) 模型清单探测（工作模式 mode_list 缓存接口）
    print("\n########## 模型清单接口 ##########")
    for path in [
        "/alice/mode/select/list",
        "/samantha/mode/list",
        "/alice/message/mode_list",
    ]:
        try:
            rr = s.get("https://www.doubao.com" + path, timeout=15)
            print(f"  GET {path} -> {rr.status_code} {rr.text[:200]}")
        except Exception as e:
            print(f"  GET {path} -> ERR {e}")


if __name__ == "__main__":
    main()
