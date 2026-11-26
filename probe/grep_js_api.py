# -*- coding: utf-8 -*-
"""从豆包网页版已加载的 JS bundle 里抠出签到/活动相关接口路径。

比点 UI 快得多：performance.getEntriesByType('resource') 拿到全部脚本 URL，
再 fetch 回来正则匹配 checkin / campaign / incentive 附近的路径字面量。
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


class C:
    def __init__(self, ws_url):
        self.ws = websocket.create_connection(ws_url, timeout=180,
                                              max_size=256 << 20, suppress_origin=True)
        self.i = 0

    def call(self, m, p=None, timeout=180):
        self.i += 1
        mid = self.i
        self.ws.send(json.dumps({"id": mid, "method": m, "params": p or {}}))
        end = time.time() + timeout
        while time.time() < end:
            r = json.loads(self.ws.recv())
            if r.get("id") == mid:
                if "error" in r:
                    raise RuntimeError(f"{m}: {r['error']}")
                return r.get("result", {})
        raise TimeoutError(m)

    def eval(self, e, await_promise=False, timeout=180):
        r = self.call("Runtime.evaluate", {
            "expression": e, "returnByValue": True,
            "awaitPromise": await_promise, "userGesture": True,
        }, timeout=timeout)
        if r.get("exceptionDetails"):
            return {"__err": str(r["exceptionDetails"])[:300]}
        return r.get("result", {}).get("value")

    def close(self):
        try:
            self.ws.close()
        except Exception:
            pass


def main():
    tabs = requests.get(f"{HTTP}/json/list", timeout=5).json()
    cand = [x for x in tabs if x.get("type") == "page"
            and x.get("url", "").startswith(TARGET_PREFIX)]
    if not cand:
        print("[!] 没有 https://www.doubao.com/chat 页面")
        return 1
    t = cand[0]
    print(f"[+] target {t['url']}")
    c = C(t["webSocketDebuggerUrl"])
    c.call("Runtime.enable")

    # 1. 拿全部已加载脚本 URL
    urls = c.eval(r"""
(() => {
  const out = new Set();
  for (const e of performance.getEntriesByType('resource')) {
    if (e.initiatorType === 'script' || /\.js(\?|$)/.test(e.name)) out.add(e.name);
  }
  for (const s of document.querySelectorAll('script[src]')) out.add(s.src);
  return [...out];
})()
""")
    print(f"[+] 已加载脚本 {len(urls) if isinstance(urls, list) else 0} 个")

    # 2. 在页面里 fetch 每个脚本，正则找接口
    #    注意：要在页面上下文 fetch（同源，带 cookie）
    js = r"""
(async () => {
  const urls = URLS;
  const pats = [
    /['"`](\/[a-z0-9_\/\-]*(?:checkin|check_in|signin|sign_in|incentive|campaign|reward|task)[a-z0-9_\/\-]*)['"`]/gi,
  ];
  const found = new Set();
  const kw = [];
  let scanned = 0, bytes = 0;
  for (const u of urls) {
    try {
      const r = await fetch(u, {credentials: 'include'});
      if (!r.ok) continue;
      const txt = await r.text();
      scanned++; bytes += txt.length;
      for (const p of pats) {
        let m;
        p.lastIndex = 0;
        while ((m = p.exec(txt)) !== null) found.add(m[1]);
      }
      // 附近上下文：含 checkin 的片段
      const idx = txt.indexOf('checkin');
      if (idx >= 0 && kw.length < 30) {
        kw.push({url: u, snippet: txt.slice(Math.max(0, idx - 260), idx + 260)});
      }
      const idx2 = txt.indexOf('campaign/landing');
      if (idx2 >= 0 && kw.length < 60) {
        kw.push({url: u, snippet: txt.slice(Math.max(0, idx2 - 400), idx2 + 400)});
      }
    } catch (e) {}
  }
  return {paths: [...found], snippets: kw, scanned, bytes};
})()
"""
    expr = js.replace("URLS", json.dumps(urls))
    r = c.eval(expr, await_promise=True, timeout=180)
    if isinstance(r, dict) and "__err" in r:
        print("[!] eval 失败:", r["__err"])
        c.close()
        return 1

    print(f"[+] 扫描 {r.get('scanned')} 个脚本，{r.get('bytes', 0)//1024} KB")
    paths = r.get("paths") or []
    print(f"\n=== 命中路径 {len(paths)} 条 ===")
    for p in sorted(set(paths)):
        print(f"  {p}")

    print(f"\n=== 片段 {len(r.get('snippets') or [])} 条 ===")
    for s in (r.get("snippets") or [])[:8]:
        print(f"\n--- {s['url'][-70:]} ---")
        print(s["snippet"][:700])

    c.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
