# -*- coding: utf-8 -*-
"""在网页版埋 fetch/XHR 日志钩子，然后走 UI 触发签到，读出完整真实请求。

关键：钩子必须在页面自己的代码之前生效，所以用 Object.defineProperty 覆写，
并保留原函数。之后读 window.__reqlog 即可拿到 headers + body。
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

HOOK = r"""
(() => {
  if (window.__hooked) return 'already';
  window.__hooked = true;
  window.__reqlog = [];
  const push = (o) => { try { window.__reqlog.push(o); } catch(e) {} };

  // ---- fetch ----
  const of = window.fetch;
  window.fetch = async function(input, init) {
    const rec = {kind: 'fetch', url: '', method: 'GET', headers: {}, body: null, ts: Date.now()};
    try {
      rec.url = typeof input === 'string' ? input : (input && input.url) || '';
      rec.method = ((init && init.method) || (input && input.method) || 'GET').toUpperCase();
      const h = (init && init.headers) || (input && input.headers) || {};
      if (h instanceof Headers) h.forEach((v, k) => rec.headers[k] = v);
      else if (Array.isArray(h)) h.forEach(([k, v]) => rec.headers[k] = v);
      else Object.assign(rec.headers, h);
      if (init && init.body) rec.body = typeof init.body === 'string' ? init.body : String(init.body);
    } catch(e) {}
    const p = of.apply(this, arguments);
    try {
      p.then(async (resp) => {
        rec.status = resp.status;
        if (/campaign|checkin|incentive|quota|reward/i.test(rec.url)) {
          try { rec.respText = await resp.clone().text(); } catch(e) {}
        }
      }).catch(() => {});
    } catch(e) {}
    push(rec);
    return p;
  };

  // ---- XHR ----
  const OX = window.XMLHttpRequest;
  function HX() {
    const x = new OX();
    const rec = {kind: 'xhr', url: '', method: 'GET', headers: {}, body: null, ts: Date.now()};
    const oo = x.open, os = x.setRequestHeader, od = x.send;
    x.open = function(m, u) { rec.method = (m||'GET').toUpperCase(); rec.url = String(u); return oo.apply(x, arguments); };
    x.setRequestHeader = function(k, v) { rec.headers[k] = v; return os.apply(x, arguments); };
    x.send = function(b) {
      if (b) rec.body = typeof b === 'string' ? b : String(b);
      x.addEventListener('load', () => {
        rec.status = x.status;
        if (/campaign|checkin|incentive|quota|reward/i.test(rec.url)) rec.respText = x.responseText;
      });
      push(rec);
      return od.apply(x, arguments);
    };
    return x;
  }
  HPT = HX;
  HX.prototype = OX.prototype;
  window.XMLHttpRequest = HX;
  return 'hooked';
})()
"""

FIND_AND_CLICK = r"""
(() => {
  // 1) 打开「更多」菜单（若已展开则跳过）
  const moreEl = [...document.querySelectorAll('*')].find(e => {
    const t = (e.innerText || '').trim();
    return t === '更多' && e.children.length <= 2;
  });
  if (moreEl && !window.__moreOpened) {
    moreEl.click();
    window.__moreOpened = true;
    return {step: 'opened-more'};
  }
  // 2) 找目标入口（不限制 children，用 textContent 全匹配）
  const targets = ['免费领豆包工作', '免费领', '福利中心', '签到', '每日签到', '领额度'];
  for (const t of targets) {
    const el = [...document.querySelectorAll('*')].find(e => {
      const txt = (e.innerText || e.textContent || '').trim();
      return txt === t || (txt.startsWith(t) && txt.length <= t.length + 8);
    });
    if (el) {
      const r = el.getBoundingClientRect();
      // 找最内层可点元素
      let target = el;
      const inner = el.querySelector('*');
      if (inner && inner.getBoundingClientRect().width > 0) target = inner;
      const rr = target.getBoundingClientRect();
      return {
        step: 'found', text: t,
        x: Math.round(rr.x + rr.width/2), y: Math.round(rr.y + rr.height/2),
        w: Math.round(rr.width), h: Math.round(rr.height),
        tag: target.tagName, cls: (target.className||'').toString().slice(0,80),
      };
    }
  }
  return {step: 'not-found', bodyTail: (document.body.innerText||'').slice(-400)};
})()
"""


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

    def eval(self, e):
        r = self.call("Runtime.evaluate", {"expression": e, "returnByValue": True,
                                           "userGesture": True})
        if r.get("exceptionDetails"):
            return {"__err": str(r["exceptionDetails"])[:400]}
        return r.get("result", {}).get("value")

    def shot(self, path):
        r = self.call("Page.captureScreenshot", {"format": "png"})
        open(path, "wb").write(base64.b64decode(r["data"]))
        return path


def main():
    tabs = requests.get(f"{HTTP}/json/list", timeout=5).json()
    cand = [x for x in tabs if x.get("type") == "page"
            and x.get("url", "").startswith(TARGET_PREFIX)]
    if not cand:
        print("[!] 没有 doubao.com/chat 页面")
        return 1
    c = C(cand[0]["webSocketDebuggerUrl"])
    c.call("Runtime.enable")

    print("[*] 安装钩子:", c.eval(HOOK))
    print("[*] 清空日志")
    c.eval("(() => { window.__reqlog = []; window.__moreOpened = false; return 1 })()")

    for attempt in range(4):
        r = c.eval(FIND_AND_CLICK)
        print(f"\n[步骤 {attempt}] {json.dumps(r, ensure_ascii=False)[:400]}")
        if not isinstance(r, dict):
            break
        if r.get("step") == "found":
            x, y = r["x"], r["y"]
            print(f"    点击 ({x},{y})")
            for tn in ("mousePressed", "mouseReleased"):
                c.call("Input.dispatchMouseEvent", {
                    "type": tn, "x": x, "y": y, "button": "left", "clickCount": 1,
                })
            time.sleep(6)
            break
        time.sleep(2)
    else:
        print("[!] 没找到入口")

    print("[+] 截图:", c.shot("../data/hook_after.png"))

    # 读日志
    log = c.eval("(() => window.__reqlog || [])()")
    print(f"\n=== 捕获 {len(log) if isinstance(log, list) else 0} 条请求 ===")
    hot = []
    if isinstance(log, list):
        for rec in log:
            u = rec.get("url") or ""
            if any(k in u for k in ("campaign", "checkin", "incentive", "quota",
                                     "reward", "ug/")):
                hot.append(rec)
    print(f"    其中 campaign 相关 {len(hot)} 条")
    for rec in hot:
        print(f"\n{'='*70}")
        print(f"{rec.get('method')} {rec.get('url')}  -> {rec.get('status')}")
        print("--- HEADERS ---")
        for k, v in (rec.get("headers") or {}).items():
            print(f"  {k}: {str(v)[:200]}")
        if rec.get("body"):
            print(f"--- BODY ---\n{str(rec['body'])[:1500]}")
        if rec.get("respText"):
            print(f"--- RESP ---\n{str(rec['respText'])[:1500]}")

    c.ws.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
