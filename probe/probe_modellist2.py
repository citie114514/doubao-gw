# -*- coding: utf-8 -*-
"""从豆包客户端读取工作模式**真实可选**的模型目录。

JS 依据（7s.163581e4c1.js / async-business-input-mode-select.b140636348.js）：
  chatInputStore.modeSelectConfigs.menu_item_list[]   模型选择器数据源
  每项含：model_item_key / menu_type / item_id / agent_mode / title / desc ...

拿不到 store 时的兜底顺序：
  1. 全局对象里含 menu_item_list 的值
  2. localStorage / sessionStorage
  3. IndexedDB
  4. 直接展开 UI 的模型下拉，从 DOM 读（最可靠，但依赖界面）
"""
import json
import sys
import time

import requests
import websocket

PORT = 30813
HTTP = f"http://127.0.0.1:{PORT}"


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

    def eval(self, e, aw=False, timeout=180):
        r = self.call("Runtime.evaluate", {
            "expression": e, "returnByValue": True,
            "awaitPromise": aw, "userGesture": True,
        }, timeout=timeout)
        if r.get("exceptionDetails"):
            return {"__err": str(r["exceptionDetails"])[:400]}
        return r.get("result", {}).get("value")


DIG = r"""
(() => {
  const out = {menu: null, source: '', candidates: []};
  const g = globalThis;

  // A. 全局对象里找 menu_item_list
  for (const k of Object.keys(g)) {
    try {
      const v = g[k];
      if (!v || typeof v !== 'object') continue;
      const s = JSON.stringify(v);
      if (!s || s.length > 800000) continue;
      if (s.includes('menu_item_list')) {
        out.candidates.push({key: k, len: s.length});
        // 尝试挖出来
        const m = s.match(/"menu_item_list"\s*:\s*(\[[\s\S]*?\])\s*,\s*"/);
        if (m && !out.menu) { out.menu = JSON.parse(m[1]); out.source = 'global:' + k; }
      }
    } catch(e) {}
  }

  // B. localStorage / sessionStorage
  for (const store of [localStorage, sessionStorage]) {
    try {
      for (let i = 0; i < store.length; i++) {
        const k = store.key(i);
        const v = store.getItem(k) || '';
        if (v.includes('menu_item_list')) {
          out.candidates.push({key: 'ls:' + k, len: v.length});
          if (!out.menu) {
            try {
              const j = JSON.parse(v);
              const find = (o) => {
                if (!o || typeof o !== 'object') return null;
                if (Array.isArray(o.menu_item_list)) return o.menu_item_list;
                for (const kk of Object.keys(o)) {
                  const r = find(o[kk]);
                  if (r) return r;
                }
                return null;
              };
              const menu = find(j);
              if (menu) { out.menu = menu; out.source = 'ls:' + k; }
            } catch(e) {}
          }
        }
      }
    } catch(e) {}
  }
  return out;
})()
"""


def main():
    tabs = requests.get(f"{HTTP}/json/list", timeout=5).json()
    t = [x for x in tabs if x.get("type") == "page" and "doubao-chat/chat" in x.get("url", "")]
    if not t:
        print("[!] 没有聊天页")
        return 1
    print(f"[+] target {t[0]['url']}")
    c = C(t[0]["webSocketDebuggerUrl"])
    c.call("Runtime.enable")

    r = c.eval(DIG)
    if isinstance(r, dict) and "__err" in r:
        print("[!] eval err:", r["__err"])
        return 1

    print(f"\n=== 候选 {len(r.get('candidates') or [])} ===")
    for x in (r.get("candidates") or [])[:12]:
        print(f"  {x}")

    menu = r.get("menu")
    if menu:
        print(f"\n[+] 命中 menu_item_list（source={r.get('source')}），{len(menu)} 项")
        with open("../data/model_menu.json", "w", encoding="utf-8") as f:
            json.dump(menu, f, ensure_ascii=False, indent=2)
        for it in menu:
            print(f"  {json.dumps(it, ensure_ascii=False)[:300]}")
        print("\n[+] ../data/model_menu.json")
        c.ws.close()
        return 0

    print("\n[!] 全局/localStorage 都没命中，改读 UI 下拉")
    # 点开模型选择器
    r2 = c.eval(r"""
(() => {
  const cands = [...document.querySelectorAll('*')].filter(e => {
    const t = (e.innerText||'').trim();
    return /^(DeepSeek|Kimi|GLM|豆包|自动)/.test(t) && t.length < 40
      && e.getBoundingClientRect().width > 0 && e.children.length <= 4;
  });
  return cands.slice(0, 8).map(e => {
    const r = e.getBoundingClientRect();
    return {t: (e.innerText||'').trim().slice(0,40),
            x: Math.round(r.x+r.width/2), y: Math.round(r.y+r.height/2),
            tid: e.getAttribute('data-testid')||''};
  });
})()
""")
    print(f"模型按钮候选: {json.dumps(r2, ensure_ascii=False)[:800]}")

    if isinstance(r2, list) and r2:
        b = r2[0]
        print(f"\n[*] 点击 {b['t']!r} ({b['x']},{b['y']})")
        for tn in ("mousePressed", "mouseReleased"):
            c.call("Input.dispatchMouseEvent", {
                "type": tn, "x": b["x"], "y": b["y"],
                "button": "left", "clickCount": 1,
            })
        time.sleep(3)
        r3 = c.eval(DIG)
        menu = (r3 or {}).get("menu") if isinstance(r3, dict) else None
        if menu:
            print(f"[+] 展开后命中 {len(menu)} 项 source={(r3 or {}).get('source')}")
            with open("../data/model_menu.json", "w", encoding="utf-8") as f:
                json.dump(menu, f, ensure_ascii=False, indent=2)
            for it in menu:
                print(f"  {json.dumps(it, ensure_ascii=False)[:300]}")
            c.ws.close()
            return 0
        # DOM 兜底
        r4 = c.eval(r"""
(() => {
  const out = [];
  for (const e of document.querySelectorAll('*')) {
    if (e.children.length > 3) continue;
    const t = (e.innerText||'').trim();
    if (!t || t.length > 40) continue;
    if (!/DeepSeek|Kimi|GLM|豆包|自动|Lite|Pro|Flash/.test(t)) continue;
    const r = e.getBoundingClientRect();
    if (!r.width) continue;
    out.push({t, tid: e.getAttribute('data-testid')||''});
  }
  const seen = new Set();
  return out.filter(x => { if (seen.has(x.t)) return false; seen.add(x.t); return true; });
})()
""")
        print(f"\nDOM 候选: {json.dumps(r4, ensure_ascii=False, indent=1)[:1500]}")

    c.ws.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
