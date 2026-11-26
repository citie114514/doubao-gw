# -*- coding: utf-8 -*-
"""标定风控阈值：逐步加密请求频率，找出触发 710022004 的临界点。

结论会写进 pool.py 的 min_interval 默认值。
"""
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from probe_http import build_body
from probe_protocol import sess, url_for, extract


def one(s, text="只回复 OK"):
    b = build_body(text)
    for k in ("conversation_init_ext", "aggregate_params"):
        b["option"][k]["reasoning_effort"] = "0"
    b["option"]["model_config"]["reasoning_effort"] = 0
    t0 = time.time()
    r = s.post(url_for(), json=b, stream=True, timeout=120)
    if r.status_code != 200:
        return False, f"HTTP {r.status_code}", time.time() - t0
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
    errs = [d for e, d in frames if e == "STREAM_ERROR"]
    if errs:
        try:
            j = json.loads(errs[0])
            code = j.get("error_code")
            dec = (j.get("extra") or {}).get("decision", "")
            typ = ""
            if dec:
                try:
                    typ = json.loads(dec).get("type", "")
                except Exception:
                    pass
            return False, f"{code}/{typ}", time.time() - t0
        except Exception:
            return False, errs[0][:100], time.time() - t0
    t, _, conv, _ = extract(frames)
    return bool(t.strip()), t[:30], time.time() - t0


def main():
    s = sess()
    print("=== 阶段 1：连续 10 次无间隔 ===")
    ok = fail = 0
    first_fail_at = None
    for i in range(10):
        good, info, dt = one(s, f"回复 {i}")
        print(f"  [{i}] {'OK ' if good else 'ERR'} {info!r} {dt:.1f}s")
        if good:
            ok += 1
        else:
            fail += 1
            if first_fail_at is None:
                first_fail_at = i
        time.sleep(0.5)
    print(f"\n结果: {ok} OK / {fail} ERR，首次失败在第 {first_fail_at} 次")

    if fail:
        print("\n已触发风控，停止测试。恢复后再跑阶段 2。")
        return

    print("\n=== 阶段 2：间隔 5s，连发 10 次 ===")
    ok = fail = 0
    for i in range(10):
        good, info, dt = one(s, f"间隔测试 {i}")
        print(f"  [{i}] {'OK ' if good else 'ERR'} {info!r} {dt:.1f}s")
        ok += good
        fail += (not good)
        if not good:
            break
        time.sleep(5)
    print(f"\n结果: {ok} OK / {fail} ERR")


if __name__ == "__main__":
    main()
