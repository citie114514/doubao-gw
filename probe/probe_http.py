# -*- coding: utf-8 -*-
"""验证：纯 HTTP（无浏览器、无 a_bogus）带 Cookie 直连 /chat/completion 能否跑通工作模式。"""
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

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/147.0.7727.149 Safari/537.36 SamanthaDoubao/2.38.8")

DEVICE_ID = "<DEVICE_ID>"

QS = {
    "aid": "582478", "channel": "win", "chromium_version": "147.0.7727.149",
    "client_platform": "pc_client", "device_id": DEVICE_ID, "device_platform": "web",
    "doubao_device_platform": "desktop", "doubao_pc_version": "2.38.8",
    "fp": f"verify_{DEVICE_ID}", "language": "zh", "os": "windows", "pc_version": "2.38.8",
    "pkg_type": "release_version", "real_aid": "582478", "region": "CN", "runtime": "web",
    "runtime_version": "3.47.1", "samantha_web": "1", "sys_region": "CN",
    "tea_uuid": DEVICE_ID, "tz_name": "Asia/Shanghai", "use-olympus-account": "1",
    "version_code": "20800", "web_id": "7712465126618665",
}


def build_body(text):
    d = json.load(open(GOLDEN, encoding="utf-8"))
    body = None
    for k, v in d["bodies"].items():
        if not k.endswith("_resp"):
            body = json.loads(v)
    b = json.loads(json.dumps(body))
    lid, mid = str(uuid.uuid4()), str(uuid.uuid4())
    b["client_meta"]["local_conversation_id"] = "local_" + str(int(time.time() * 1000)) + "0015"
    b["client_meta"]["conversation_id"] = ""
    b["messages"] = [{
        "local_message_id": lid,
        "content_block": [{
            "block_type": 10000,
            "content": {"text_block": {"text": text, "icon_url": "", "icon_url_dark": "",
                                       "summary": ""}, "pc_event_block": ""},
            "block_id": mid, "parent_id": "", "meta_info": [], "extra_info": {},
            "append_fields": [],
        }],
        "message_status": 0,
    }]
    opt = b["option"]
    opt["unique_key"] = mid
    opt["create_time_ms"] = int(time.time() * 1000)
    opt["need_create_conversation"] = True
    opt["conversation_init_ext"]["reasoning_effort"] = "0"
    gtp = opt.get("general_task_param", {})
    gtp["client_option"]["enable_sandbox"] = False
    for k in ("shared_folder_path", "sandbox_id"):
        gtp["client_option"].pop(k, None)
    gtp["thread_local_message_id"] = [lid]
    opt["general_task_param"] = gtp
    opt["model_config"]["reasoning_effort"] = 0
    opt["aggregate_params"]["reasoning_effort"] = "0"
    b["ext"]["general_task_param"] = json.dumps({
        "action": 0, "thread_local_message_id": [lid],
        "client_option": {"enable_sandbox": False, "os": "Windows"},
        "runtime_type": 2,
        "agent_task_param": opt["conversation_init_ext"]["agent_task_param"],
        "server_do_compare": True,
    }, ensure_ascii=False)
    b["ext"]["use_deep_think"] = "10001"
    return b


def get_cookies():
    c = CDP().connect()
    ck = c.cookies()
    c.close()
    return ck


def parse_sse(resp):
    events, text, thinking, conv = [], [], [], None
    ev = data = None
    for raw in resp.iter_lines(decode_unicode=False):
        if raw is None:
            continue
        line = raw.decode("utf-8", "replace")
        if line.startswith("event:"):
            ev = line[6:].strip()
        elif line.startswith("data:"):
            data = (data or "") + line[5:].strip()
        elif line == "":
            if ev:
                events.append(ev)
                if ev == "SSE_ACK" and data:
                    try:
                        conv = json.loads(data)["ack_client_meta"]["conversation_id"]
                    except Exception:
                        pass
                elif ev == "STREAM_CHUNK" and data:
                    try:
                        j = json.loads(data)
                    except Exception:
                        j = {}
                    for op in j.get("patch_op", []):
                        pv = op.get("patch_value") or {}
                        for cb in pv.get("content_block", []) or []:
                            bt = cb.get("block_type")
                            c2 = cb.get("content") or {}
                            if bt == 10000:
                                t = (c2.get("text_block") or {}).get("text")
                                if t:
                                    text.append(t)
                            elif bt == 10040:
                                tb = c2.get("thinking_block") or {}
                                for k in ("content", "text", "delta"):
                                    if tb.get(k):
                                        thinking.append(str(tb[k]))
                elif ev == "CHUNK_DELTA" and data:
                    try:
                        t = json.loads(data).get("text")
                        if t:
                            text.append(t)
                    except Exception:
                        pass
                elif ev == "STREAM_ERROR" and data:
                    events.append("ERR:" + data[:300])
            ev = data = None
    return events, "".join(text), "".join(thinking), conv


def main():
    ck = get_cookies()
    print(f"[+] {len(ck)} cookies: {sorted(ck)}")
    sess = requests.Session()
    for k, v in ck.items():
        sess.cookies.set(k, v, domain=".doubao.com")
    sess.headers.update({
        "User-Agent": UA,
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Origin": "https://www.doubao.com",
        "Referer": "https://www.doubao.com/chat/",
    })

    body = build_body("只回复两个字：收到")
    url = "https://www.doubao.com/chat/completion?" + "&".join(f"{k}={v}" for k, v in QS.items())
    print(f"[*] POST {url[:180]}...")
    t0 = time.time()
    r = sess.post(url, json=body, stream=True, timeout=120)
    print(f"[*] HTTP {r.status_code}  ct={r.headers.get('content-type')}  {time.time()-t0:.1f}s")
    if r.status_code != 200:
        print("BODY:", r.text[:1200])
        return
    events, text, thinking, conv = parse_sse(r)
    from collections import Counter
    print(f"[*] convId={conv}")
    print("\n=== 事件 ===")
    for ev, n in Counter(events).items():
        print(f"  {ev} x{n}")
    print(f"\n=== 正文 ({len(text)}) ===\n{text[:800]}")
    print(f"\n=== 思考 ({len(thinking)}) ===\n{thinking[:400]}")
    json.dump({"cookies": ck, "device_id": DEVICE_ID, "events": events, "text": text},
              open(os.path.join(ROOT, "data", "http_probe.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
