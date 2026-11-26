# -*- coding: utf-8 -*-
"""抓一次长回答的完整 SSE 原始帧，逐帧分析 patch 语义（追加 vs 替换）。"""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from probe_http import build_body
from probe_protocol import sess, url_for

PROMPT = "列出 5 个 Linux 常用命令，每个一行简短说明"


def main():
    s = sess()
    b = build_body(PROMPT)
    b["option"]["conversation_init_ext"]["reasoning_effort"] = "0"
    b["option"]["model_config"]["reasoning_effort"] = 0
    b["option"]["aggregate_params"]["reasoning_effort"] = "0"
    r = s.post(url_for(), json=b, stream=True, timeout=180)
    print(f"HTTP {r.status_code}")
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
    print(f"共 {len(frames)} 帧")

    # 逐帧打印 content_block 的文本内容 + patch 元信息
    n = 0
    for e, d in frames:
        if e != "STREAM_CHUNK":
            if e in ("SSE_REPLY_END", "STREAM_ERROR"):
                print(f"\n[{e}] {d[:400]}")
            continue
        try:
            j = json.loads(d)
        except Exception:
            continue
        for op in j.get("patch_op", []):
            po, pt = op.get("patch_object"), op.get("patch_type")
            pv = op.get("patch_value") or {}
            if po == 1:
                for cb in pv.get("content_block") or []:
                    bt = cb.get("block_type")
                    bid = (cb.get("block_id") or "")[:8]
                    c = cb.get("content") or {}
                    tb = c.get("text_block") or {}
                    th = c.get("thinking_block") or {}
                    txt = tb.get("text")
                    summ = tb.get("summary")
                    fin = cb.get("is_finish")
                    par = (cb.get("parent_id") or "")[:8]
                    vis = (cb.get("control_info") or {}).get("is_visible")
                    n += 1
                    print(f"{n:3d} po=1 pt={pt} bt={bt} id={bid} par={par} fin={fin} vis={vis} "
                          f"text={txt!r} summary={summ!r} think={list(th.keys())}")
            elif po == 50:
                ext = pv.get("ext") or {}
                keys = [k for k in ext if k in ("is_finish", "finish_reason_chat", "req_id")]
                if keys:
                    print(f"    po=50 pt={pt} ext={ {k: ext[k] for k in keys} }")
            elif po == 111:
                print(f"    po=111 tts={pv.get('tts_content')!r}")
            else:
                print(f"    po={po} pt={pt} pv_keys={list(pv.keys())[:6]}")

    out = os.path.join(ROOT, "data", "raw_frames.json")
    json.dump(frames, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"\n[+] 原始帧落盘 {out}")


if __name__ == "__main__":
    main()
