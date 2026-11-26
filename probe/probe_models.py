# -*- coding: utf-8 -*-
"""枚举工作模式可用 model_item_key：并发小批量试，看是否 200 且有正文。"""
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from probe_http import build_body
from probe_protocol import sess, url_for, extract

CANDIDATES = [
    ("person-deepseek-v4-1-flash-261017", "DeepSeek V4.1 Flash"),
    ("person-deepseek-v4-pro-ga-260813", "DeepSeek V4 Pro"),
    ("person-kimi-k3-261111", "Kimi K3"),
    ("person-kimi-k3-1-pro-261111", "Kimi K3.1 Pro"),
    ("person-kimi-k3-1-pro-highspeed-261111", "Kimi K3.1 Pro Fast"),
    ("person-glm-5-3-261111", "GLM 5.3"),
    ("person-glm-5-3-flash-261111", "GLM 5.3 Flash"),
    ("seed-lite-7b", "豆包 2.1 Lite"),
    ("5", "豆包 2.1 Pro"),
    ("9", "auto"),
]


def set_model(body, key):
    body["option"]["conversation_init_ext"]["model_item_key"] = key
    body["option"]["model_config"]["model_item_key"] = key
    body["option"]["aggregate_params"]["model_item_key"] = key
    return body


def main():
    s = sess()
    results = []
    for key, label in CANDIDATES:
        b = build_body("说一个字：好")
        set_model(b, key)
        b["option"]["conversation_init_ext"]["reasoning_effort"] = "0"
        b["option"]["model_config"]["reasoning_effort"] = 0
        b["option"]["aggregate_params"]["reasoning_effort"] = "0"
        t0 = time.time()
        try:
            r = s.post(url_for(), json=b, stream=True, timeout=90)
            if r.status_code != 200:
                print(f"[{label}] {key} -> HTTP {r.status_code} {r.text[:200]}")
                results.append({"key": key, "label": label, "ok": False,
                                "err": f"HTTP {r.status_code}"})
                continue
            frames = []
            ev, data = None, ""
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
            text, think, conv, sec = extract(frames)
            errs = [d for e, d in frames if e == "STREAM_ERROR"]
            ok = bool(text.strip())
            print(f"[{label}] {key} -> {'OK' if ok else 'FAIL'} "
                  f"text={text[:40]!r} think={len(think)} {time.time()-t0:.1f}s "
                  f"{('ERR=' + errs[0][:120]) if errs else ''}")
            results.append({"key": key, "label": label, "ok": ok, "text": text[:100],
                            "think_len": len(think), "conv": conv,
                            "err": errs[0][:300] if errs else None})
        except Exception as e:
            print(f"[{label}] {key} -> EXC {e}")
            results.append({"key": key, "label": label, "ok": False, "err": str(e)})
        time.sleep(1.5)

    out = os.path.join(ROOT, "data", "model_probe.json")
    json.dump(results, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"\n[+] {out}")
    print("\n可用模型：")
    for r in results:
        if r.get("ok"):
            print(f"  {r['key']:45s} {r['label']}")


if __name__ == "__main__":
    main()
