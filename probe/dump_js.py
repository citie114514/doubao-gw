# -*- coding: utf-8 -*-
"""把网页版全部 JS 落到本地 data/js/，便于反复 grep 协议细节。"""
import hashlib
import json
import os
import sys

import requests
import websocket

PORT = 30813
HTTP = f"http://127.0.0.1:{PORT}"
TARGET_PREFIX = "https://www.doubao.com/chat"
OUT = "data/js"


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
        if json.loads(ws.recv()).get("id") == 1:
            break
    ws.send(json.dumps({"id": 2, "method": "Runtime.evaluate", "params": {
        "expression": expr, "returnByValue": True,
    }}))
    while True:
        m = json.loads(ws.recv())
        if m.get("id") == 2:
            v = m.get("result", {}).get("result", {})
            ws.close()
            return v.get("value")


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
    os.makedirs(OUT, exist_ok=True)
    s = requests.Session()
    s.headers["User-Agent"] = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                               "(KHTML, like Gecko) Chrome/147.0.7727.149 Safari/537.36")
    ok = 0
    for u in urls:
        name = u.split("/")[-1].split("?")[0]
        # 避免重名
        if not name.endswith(".js"):
            name = hashlib.md5(u.encode()).hexdigest()[:12] + ".js"
        dest = os.path.join(OUT, name)
        if os.path.exists(dest) and os.path.getsize(dest) > 0:
            ok += 1
            continue
        try:
            r = s.get(u, timeout=25)
            if r.status_code == 200:
                with open(dest, "w", encoding="utf-8") as f:
                    f.write(r.text)
                ok += 1
        except Exception:
            pass
    total = sum(os.path.getsize(os.path.join(OUT, f)) for f in os.listdir(OUT))
    print(f"[+] {ok}/{len(urls)} 脚本落盘 {OUT}  共 {total//1024//1024} MB")


if __name__ == "__main__":
    main()
