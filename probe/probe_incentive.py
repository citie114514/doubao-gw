# -*- coding: utf-8 -*-
"""点击网页版「免费领豆包工作 / 福利」入口，抓签到请求的完整 headers + body。

从 JS 源码知道个人菜单里有：
  data-testid="profile_menu_incentive_task_entry"   福利/激励任务
  data-testid="profile_menu_fission_activity_entry" 裂变活动
"""
import base64
import json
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
            return {"__err": str(r["exceptionDetails"])[:400]}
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
    tabs = requests.get(f"{HTTP}/json/list", timeout=5).json()
    cand = [x for x in tabs if x.get("type") == "page"
            and x.get("url", "").startswith(TARGET_PREFIX)]
    if not cand:
        print("[!] 没有 doubao.com/chat 页面")
        return 1
    c = C(cand[0]["webSocketDebuggerUrl"])
    c.call("Runtime.enable")
    c.call("Network.enable", {"maxPostDataSize": 5 * 1024 * 1024})
    c.ev.clear()

    # 1. 打开头像菜单
    print("[*] 打开头像/个人菜单")
    r1 = c.eval(r"""
(() => {
  // 找头像按钮：优先 data-testid，其次含用户名的底部按钮
  const sels = [
    '[data-testid*="avatar"]', '[data-testid*="profile"]',
    '[class*="avatar"]', '[class*="Avatar"]',
  ];
  for (const s of sels) {
    const el = document.querySelector(s);
    if (el) { el.click(); return {hit: s, text: (el.innerText||'').slice(0,30)}; }
  }
  return {hit: null};
})()
""")
    print(f"    头像点击: {json.dumps(r1, ensure_ascii=False)[:200]}")
    c.drain(3)

    # 2. 找 incentive_task entry
    probe = r"""
(() => {
  const out = {};
  const tids = [
    'profile_menu_incentive_task_entry',
    'profile_menu_fission_activity_entry',
    'profile_menu_subscription_entry',
  ];
  out.found = {};
  for (const t of tids) {
    const el = document.querySelector(`[data-testid="${t}"]`);
    if (el) {
      const r = el.getBoundingClientRect();
      out.found[t] = {
        text: (el.innerText||'').trim().slice(0,30),
        x: Math.round(r.x + r.width/2), y: Math.round(r.y + r.height/2),
        vis: !!(r.width && r.height),
      };
    }
  }
  // 兜底：找含"福利/免费/签到/领"的菜单项
  out.textHits = [];
  for (const e of document.querySelectorAll('*')) {
    if (e.children.length > 2) continue;
    const t = (e.innerText||'').trim();
    if (!t || t.length > 18) continue;
    if (!/福利|免费|签到|领|奖励|任务/.test(t)) continue;
    const r = e.getBoundingClientRect();
    if (!r.width) continue;
    out.textHits.push({t, x: Math.round(r.x+r.width/2), y: Math.round(r.y+r.height/2),
                       tid: e.getAttribute('data-testid')||''});
  }
  const seen = new Set();
  out.textHits = out.textHits.filter(x => { const k=x.t; if(seen.has(k))return false; seen.add(k); return true; });
  return out;
})()
"""
    r2 = c.eval(probe)
    print(f"\n[+] 菜单元素:\n{json.dumps(r2, ensure_ascii=False, indent=1)[:2000]}")

    # 3. 点击 incentive entry
    clicked = False
    if isinstance(r2, dict):
        tgt = (r2.get("found") or {}).get("profile_menu_incentive_task_entry")
        if tgt and tgt.get("vis"):
            print(f"\n[*] 点击 incentive_task_entry ({tgt['x']},{tgt['y']})")
            for tn in ("mousePressed", "mouseReleased"):
                c.call("Input.dispatchMouseEvent", {
                    "type": tn, "x": tgt["x"], "y": tgt["y"],
                    "button": "left", "clickCount": 1,
                })
            clicked = True
        elif r2.get("textHits"):
            h = r2["textHits"][0]
            print(f"\n[*] 兜底点击 {h['t']!r} ({h['x']},{h['y']})")
            for tn in ("mousePressed", "mouseReleased"):
                c.call("Input.dispatchMouseEvent", {
                    "type": tn, "x": h["x"], "y": h["y"],
                    "button": "left", "clickCount": 1,
                })
            clicked = True

    if clicked:
        c.drain(12)
        shot = c.call("Page.captureScreenshot", {"format": "png"})
        open("../data/incentive_page.png", "wb").write(base64.b64decode(shot["data"]))
        print("[+] ../data/incentive_page.png")

    # 4. 汇总 campaign 相关请求（完整 headers）
    print("\n=== campaign 请求（完整） ===")
    seen = set()
    for m in c.ev:
        if m.get("method") != "Network.requestWillBeSent":
            continue
        p = m["params"]
        u = p["request"]["url"]
        if "campaign" not in u and "incentive" not in u and "checkin" not in u:
            continue
        if u in seen:
            continue
        seen.add(u)
        print(f"\n{'='*70}")
        print(f"{p['request']['method']} {u}")
        print("--- HEADERS ---")
        for k, v in (p["request"].get("headers") or {}).items():
            print(f"  {k}: {v[:150]}")
        if p["request"].get("hasPostData"):
            try:
                pd = c.call("Network.getRequestPostData", {"requestId": p["requestId"]})
                print(f"--- BODY ---\n{pd.get('postData','')[:1200]}")
            except Exception as e:
                print(f"(body err {e})")

    # 5. 也抓 extra info headers（含 Cookie 之外的真实头）
    print("\n=== ExtraInfo headers（真实出站头）===")
    for m in c.ev:
        if m.get("method") != "Network.requestWillBeSentExtraInfo":
            continue
        h = m["params"].get("headers") or {}
        if not any("campaign" in str(h.get(k, "")) for k in h):
            # 直接用 requestId 关联
            pass
    # 简化：打印所有 extra info 的 header key 集合，找可疑头
    keys = set()
    for m in c.ev:
        if m.get("method") == "Network.requestWillBeSentExtraInfo":
            keys.update((m["params"].get("headers") or {}).keys())
    print("  出站 header 全集:")
    for k in sorted(keys):
        print(f"    {k}")

    c.ws.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
