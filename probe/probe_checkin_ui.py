# -*- coding: utf-8 -*-
"""在豆包客户端里找签到入口并抓真实请求。

思路：
  1. 打开客户端，用 Network 全量录制
  2. 遍历侧栏 / 设置 / 头像菜单，找"签到""福利""任务"入口
  3. 点进去，抓所有 ug/campaign / checkin / signin / reward 相关请求
"""
import json
import sys
import time

import requests
import websocket

PORT = 30813
HTTP = f"http://127.0.0.1:{PORT}"


def pick():
    tabs = requests.get(f"{HTTP}/json/list", timeout=5).json()
    for t in tabs:
        if t.get("type") == "page" and "doubao-chat/chat" in t.get("url", ""):
            return t
    raise RuntimeError("no chat page")


class C:
    def __init__(self, ws_url):
        self.ws = websocket.create_connection(ws_url, timeout=180,
                                              max_size=256 << 20, suppress_origin=True)
        self.i = 0
        self.ev = []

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
            if "method" in r:
                self.ev.append(r)
        raise TimeoutError(m)

    def eval(self, e):
        r = self.call("Runtime.evaluate", {"expression": e, "returnByValue": True,
                                           "userGesture": True})
        if r.get("exceptionDetails"):
            return None
        return r.get("result", {}).get("value")

    def drain(self, sec):
        end = time.time() + sec
        self.ws.settimeout(1.0)
        while time.time() < end:
            try:
                m = json.loads(self.ws.recv())
                if "method" in m:
                    self.ev.append(m)
            except Exception:
                pass
        self.ws.settimeout(180)


def main():
    t = pick()
    print(f"[+] target {t['url']}")
    c = C(t["webSocketDebuggerUrl"])
    c.call("Runtime.enable")
    c.call("Network.enable", {"maxPostDataSize": 5 * 1024 * 1024})
    c.ev.clear()

    # 找签到入口候选
    probe = r"""
(() => {
  const out = {candidates: []};
  const kw = /签到|福利|任务|奖励|积分|额度|领奖|签到领/;
  const all = [...document.querySelectorAll('*')];
  for (const e of all) {
    if (e.children.length > 2) continue;
    const t = (e.innerText || '').trim();
    if (!t || t.length > 20 || !kw.test(t)) continue;
    const r = e.getBoundingClientRect();
    if (r.width < 4 || r.height < 4) continue;
    out.candidates.push({
      tag: e.tagName, text: t,
      cls: (e.className || '').toString().slice(0, 80),
      testid: e.getAttribute('data-testid') || '',
      x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2),
    });
  }
  // 去重
  const seen = new Set();
  out.candidates = out.candidates.filter(x => {
    const k = x.text + x.x + ',' + x.y;
    if (seen.has(k)) return false; seen.add(k); return true;
  });
  return out;
})()
"""
    r = c.eval(probe)
    print(f"\n[+] 找到 {len(r['candidates']) if r else 0} 个候选入口")
    for x in (r or {}).get("candidates", [])[:20]:
        print(f"   {x['text']!r:16s} {x['tag']:6s} testid={x['testid'][:30]:30s} ({x['x']},{x['y']})")

    # 点第一个候选
    if r and r["candidates"]:
        first = r["candidates"][0]
        print(f"\n[*] 点击 {first['text']!r}")
        for tn in ("mousePressed", "mouseReleased"):
            c.call("Input.dispatchMouseEvent", {
                "type": tn, "x": first["x"], "y": first["y"],
                "button": "left", "clickCount": 1,
            })
        c.drain(12)
        # 截图看结果
        import base64
        shot = c.call("Page.captureScreenshot", {"format": "png"})
        open("../data/checkin_ui.png", "wb").write(base64.b64decode(shot["data"]))
        print("[+] ../data/checkin_ui.png")

        # 再扫一次页面看有没有新入口
        r2 = c.eval(probe)
        print(f"\n[+] 点击后候选 {len(r2['candidates']) if r2 else 0} 个")
        for x in (r2 or {}).get("candidates", [])[:20]:
            print(f"   {x['text']!r:16s} ({x['x']},{x['y']})")

    # 汇总所有相关网络请求
    print("\n=== 相关网络请求 ===")
    hits = []
    for m in c.ev:
        if m.get("method") != "Network.requestWillBeSent":
            continue
        p = m["params"]
        u = p["request"]["url"]
        if any(k in u for k in ("campaign", "checkin", "signin", "sign_in",
                                "reward", "quota", "incentive", "ug/")):
            hits.append((p["requestId"], p["request"]["method"], u, p))
    seen = set()
    for rid, meth, u, p in hits:
        if u in seen:
            continue
        seen.add(u)
        print(f"\n{meth} {u[:200]}")
        if p["request"].get("hasPostData"):
            try:
                pd = c.call("Network.getRequestPostData", {"requestId": rid}, timeout=15)
                print(f"  BODY: {pd.get('postData','')[:600]}")
            except Exception as e:
                print(f"  (no body: {e})")
    if not hits:
        print("  (无)")


if __name__ == "__main__":
    main()
