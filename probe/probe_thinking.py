# -*- coding: utf-8 -*-
"""验证思考内容（reasoning）到底落在哪个字段：thinking_block.content / summary / 10000+parent。"""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from probe_http import build_body
from probe_protocol import sess, url_for


def run(s, prompt, effort, model_key=None, label=""):
    b = build_body(prompt)
    if model_key:
        for k in ("conversation_init_ext", "model_config", "aggregate_params"):
            b["option"][k]["model_item_key"] = model_key
    b["option"]["conversation_init_ext"]["reasoning_effort"] = effort
    b["option"]["model_config"]["reasoning_effort"] = int(effort)
    b["option"]["aggregate_params"]["reasoning_effort"] = effort
    r = s.post(url_for(), json=b, stream=True, timeout=180)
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

    print(f"\n########## {label}  effort={effort} model={model_key or 'default'} ##########")
    print(f"HTTP {r.status_code}  帧数 {len(frames)}")
    evs = {}
    for e, _ in frames:
        evs[e] = evs.get(e, 0) + 1
    print("事件:", evs)

    # 分类统计
    summary_seen, think_content, tts, tb_text, chunk_delta = [], [], [], [], []
    for e, d in frames:
        try:
            j = json.loads(d) if d else {}
        except Exception:
            continue
        if e == "CHUNK_DELTA":
            if j.get("text"):
                chunk_delta.append(j["text"])
        elif e == "STREAM_CHUNK":
            for op in j.get("patch_op") or []:
                pv = op.get("patch_value") or {}
                po = op.get("patch_object")
                if po == 111 and pv.get("tts_content"):
                    tts.append(pv["tts_content"])
                elif po == 1:
                    for cb in pv.get("content_block") or []:
                        bt, c = cb.get("block_type"), cb.get("content") or {}
                        if bt == 10040:
                            th = c.get("thinking_block") or {}
                            for k in ("content", "text", "delta", "reasoning_content"):
                                if th.get(k):
                                    think_content.append((k, str(th[k])))
                        elif bt == 10000:
                            tb = c.get("text_block") or {}
                            if tb.get("summary"):
                                summary_seen.append(tb["summary"])
                            if tb.get("text") and not cb.get("parent_id"):
                                tb_text.append(tb["text"])

    print(f"\n  CHUNK_DELTA 片段: {len(chunk_delta)}  -> {''.join(chunk_delta)[:200]!r}")
    print(f"  tts_content 片段: {len(tts)}  -> 拼接 {len(''.join(tts))} chars")
    print(f"    {''.join(tts)[:300]!r}")
    print(f"  text_block.text: {len(tb_text)} -> {''.join(tb_text)[:200]!r}")
    print(f"  summary(思考摘要) {len(summary_seen)} 次: {summary_seen[:10]}")
    print(f"  thinking_block 内容字段: {len(think_content)} -> {think_content[:6]}")
    return frames


def main():
    s = sess()
    run(s, "9.11 和 9.9 哪个大？为什么？简短", "5", None, "默认模型深思考")
    run(s, "9.11 和 9.9 哪个大？为什么？简短", "5",
        "person-deepseek-v4-pro-ga-260813", "DeepSeek V4 Pro 深思考")
    run(s, "证明根号2是无理数，简短", "5", "person-kimi-k3-1-pro-261111", "Kimi K3.1 Pro 深思考")


if __name__ == "__main__":
    main()
