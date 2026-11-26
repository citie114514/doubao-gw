# -*- coding: utf-8 -*-
"""在豆包网页版（www.doubao.com）找签到入口，抓真实签到请求。

网页版有「每日签到领额度」的活动页，桌面客户端不一定暴露。
"""
import base64
import json
import sys
import time

import requests
import websocket

PORT = 30813
HTTP = f"http://127.0.0.1:{PORT}"
WEB = "https://www.doubao.com/chat/"


def open_page(url):
    ver = requests.get(f"{HTTP}/json/version", timeout=5).json()
    bws = websocket.create_connection(ver["webSocketDebuggerUrl"], timeout=30,
                                      max_size=64 << 20, suppress_origin=True)
    bws.send(json.dumps({"id": 1, "method": "Target.createTarget", "params": {"url": url}}))
    while True:
        m = json.loads(bws.recv())
        if m.get("id") == 1:
            tid = m["result"]["targetId"]
            break
    bws.close()
    for _ in range(40):
        for t in requests.get(f"{HTTP}/json/list", timeout=5).json():
            if t.get("id") == tid and t.get("webSocketDebuggerUrl"):
                return t["webSocketDebuggerUrl"]
        time.sleep(1)
    raise RuntimeError("no ws")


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
            return {"__err": str(r["exceptionDetails"])[:300]}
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
    ws = open_page(WEB)
    c = C(ws)
    c.call("Runtime.enable")
    c.call("Network.enable", {"maxPostDataSize": 5 * 1024 * 1024})
    for _ in range(40):
        st = c.eval("(() => ({r: document.readyState, h: location.href}))()")
        if st and st.get("r") == "complete":
            print(f"[+] 页面就绪 {st.get('h')}")
            break
        time.sleep(1.5)
    c.ev.clear()

    # 全站扫「签到」相关文案
    probe = r"""
(() => {
  const out = {hits: [], allText: ''};
  const kw = /签到|福利|领取|奖励|积分|额度/;
  const all = [...document.querySelectorAll('*')];
  for (const e of all) {
    if (e.children.length > 3) continue;
    const t = (e.innerText || '').trim();
    if (!t || t.length > 30 || !kw.test(t)) continue;
    const r = e.getBoundingClientRect();
    if (r.width < 4 || r.height < 4) continue;
    out.hits.push({
      tag: e.tagName, text: t,
      cls: (e.className || '').toString().slice(0, 70),
      testid: e.getAttribute('data-testid') || '',
      x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2),
    });
  }
  const seen = new Set();
  out.hits = out.hits.filter(x => { const k = x.text; if (seen.has(k)) return false; seen.add(k); return true; });
  return out;
})()
"""
    r = c.eval(probe)
    print(f"\n[+] 网页版找到 {len(r.get('hits', [])) if r else 0} 个候选")
    for x in (r or {}).get("hits", [])[:25]:
        print(f"   {x['text']!r:22s} {x['tag']:5s} testid={x['testid'][:28]:28s} ({x['x']},{x['y']})")

    # 试直接导航到活动页
    for path in ["/chat/", "/activity", "/ug/campaign", "/incentive"]:
        pass

    # 点第一个非"额度管理"的候选
    cands = [x for x in (r or {}).get("hits", []) if "额度管理" not in x["text"]]
    if cands:
        first = cands[0]
        print(f"\n[*] 点击 {first['text']!r} ({first['x']},{first['y']})")
        for tn in ("mousePressed", "mouseReleased"):
            c.call("Input.dispatchMouseEvent", {
                "type": tn, "x": first["x"], "y": first["y"],
                "button": "left", "clickCount": 1,
            })
        c.drain(15)
        shot = c.call("Page.captureScreenshot", {"format": "png"})
        open("../data/web_checkin.png", "wb").write(base64.b64decode(shot["data"]))
        print("[+] ../data/web_checkin.png")
        r2 = c.eval(probe)
        print(f"[+] 点击后候选 {len(r2.get('hits', [])) if r2 else 0} 个")
        for x in (r2 or {}).get("hits", [])[:25]:
            print(f"   {x['text']!r:22s} ({x['x']},{x['y']})")

    # 汇总网络
    print("\n=== 相关请求 ===")
    seen = set()
    for m in c.ev:
        if m.get("method") != "Network.requestWillBeSent":
            continue
        p = m["params"]
        u = p["request"]["url"]
        if not any(k in u for k in ("campaign", "checkin", "signin", "reward",
                                    "quota", "incentive", "ug/", "task")):
            continue
        if u in seen:
            continue
        seen.add(u)
        print(f"\n{p['request']['method']} {u[:220]}")
        if p["request"].get("hasPostData"):
            try:
                pd = c.call("Network.getRequestPostData", {"requestId": p["requestId"]},
                            timeout=15)
                print(f"  BODY: {pd.get('postData','')[:800]}")
            except Exception:
                pass


if __name__ == "__main__":
    main()
