# -*- coding: utf-8 -*-
"""从豆包网页版取全部脚本 URL，Python 侧下载后抠签到接口。

绕开页面内 fetch 的同源/CORS 问题：脚本本身在 CDN 上是公开静态资源。
"""
import json
import re
import sys
import time

import requests
import websocket

PORT = 30813
HTTP = f"http://127.0.0.1:{PORT}"
TARGET_PREFIX = "https://www.doubao.com/chat"
OUT = "data/js_grep.txt"

PATHS = re.compile(
    r"""['"`](/[a-z0-9_/\-]*(?:checkin|check_in|signin|sign_in|incentive|campaign|reward)[a-z0-9_/\-]*)['"`]""",
    re.I,
)


def cdp_eval(expr):
    tabs = requests.get(f"{HTTP}/json/list", timeout=5).json()
    cand = [x for x in tabs if x.get("type") == "page"
            and x.get("url", "").startswith(TARGET_PREFIX)]
    if not cand:
        raise RuntimeError("没有 doubao.com/chat 页面")
    ws = websocket.create_connection(cand[0]["webSocketDebuggerUrl"], timeout=180,
                                     max_size=64 << 20, suppress_origin=True)
    ws.send(json.dumps({"id": 1, "method": "Runtime.enable"}))
    while True:
        m = json.loads(ws.recv())
        if m.get("id") == 1:
            break
    ws.send(json.dumps({"id": 2, "method": "Runtime.evaluate", "params": {
        "expression": expr, "returnByValue": True,
    }}))
    while True:
        m = json.loads(ws.recv())
        if m.get("id") == 2:
            r = m.get("result", {}).get("result", {})
            ws.close()
            return r.get("value")


def main():
    urls = cdp_eval(r"""
(() => {
  const out = new Set();
  for (const e of performance.getEntriesByType('resource')) {
    if (e.initiatorType === 'script' || /\.js(\?|$)/.test(e.name)) out.add(e.name);
  }
  for (const s of document.querySelectorAll('script[src]')) out.add(s.src);
  return [...out];
})()
""")
    if not urls:
        print("[!] 没拿到脚本 URL")
        return 1
    print(f"[+] 脚本 {len(urls)} 个")

    s = requests.Session()
    s.headers.update({
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/147.0.7727.149 Safari/537.36"),
    })
    all_paths = {}
    snippets = []
    ok = fail = 0
    total_kb = 0
    for u in urls:
        try:
            r = s.get(u, timeout=25)
            if r.status_code != 200:
                fail += 1
                continue
            txt = r.text
            ok += 1
            total_kb += len(txt) // 1024
            for m in PATHS.finditer(txt):
                p = m.group(1)
                all_paths.setdefault(p, set()).add(u.split("/")[-1][:40])
            for kw in ("checkin", "campaign/landing", "incentive_task"):
                i = txt.find(kw)
                if i >= 0 and len(snippets) < 40:
                    snippets.append((u.split("/")[-1][:40], kw,
                                     txt[max(0, i - 400): i + 400]))
        except Exception:
            fail += 1

    print(f"[+] 下载 {ok} 成功 / {fail} 失败，共 {total_kb} KB")
    print(f"\n=== 接口路径 {len(all_paths)} 条 ===")
    for p in sorted(all_paths):
        print(f"  {p}")

    print(f"\n=== 上下文片段 {len(snippets)} 条 ===")
    with open(OUT, "w", encoding="utf-8") as f:
        for src, kw, sn in snippets:
            f.write(f"\n===== [{kw}] {src} =====\n{sn}\n")
    for src, kw, sn in snippets[:10]:
        print(f"\n--- [{kw}] {src} ---")
        print(sn[:600])
    print(f"\n[+] 全量片段 {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
