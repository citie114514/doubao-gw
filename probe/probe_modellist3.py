# -*- coding: utf-8 -*-
"""深挖 _CHAT_APP_ 全局对象，取出工作模式真实模型目录。"""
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


DEEP = r"""
(() => {
  const out = {paths: [], menu: null, source: ''};
  const app = globalThis._CHAT_APP_;
  if (!app) return {err: 'no _CHAT_APP_'};

  // 递归找 menu_item_list，并记录路径
  const seen = new WeakSet();
  function walk(o, path, depth) {
    if (!o || typeof o !== 'object' || depth > 12) return;
    if (seen.has(o)) return;
    seen.add(o);
    if (Array.isArray(o.menu_item_list)) {
      out.paths.push({path: path + '.menu_item_list', n: o.menu_item_list.length});
      if (!out.menu) { out.menu = o.menu_item_list; out.source = path; }
    }
    for (const k of Object.keys(o)) {
      try { walk(o[k], path + '.' + k, depth + 1); } catch(e) {}
    }
  }
  walk(app, '_CHAT_APP_', 0);
  return out;
})()
"""


def main():
    tabs = requests.get(f"{HTTP}/json/list", timeout=5).json()
    t = [x for x in tabs if x.get("type") == "page" and "doubao-chat/chat" in x.get("url", "")]
    if not t:
        print("[!] 没有聊天页")
        return 1
    c = C(t[0]["webSocketDebuggerUrl"])
    c.call("Runtime.enable")

    r = c.eval(DEEP)
    if isinstance(r, dict) and "__err" in r:
        print("[!]", r["__err"])
        return 1
    print(f"=== menu_item_list 路径 {len(r.get('paths') or [])} ===")
    for p in (r.get("paths") or [])[:10]:
        print(f"  {p}")

    menu = r.get("menu")
    if menu:
        print(f"\n[+] 命中 {len(menu)} 项  source={r.get('source')}")
        with open("../data/model_menu.json", "w", encoding="utf-8") as f:
            json.dump({"source": r.get("source"), "items": menu},
                      f, ensure_ascii=False, indent=2)
        for it in menu:
            print(f"\n  {json.dumps(it, ensure_ascii=False)[:600]}")
        print("\n[+] ../data/model_menu.json")
        c.ws.close()
        return 0

    # 没命中就 dump 所有含 model 字样的 key
    r2 = c.eval(r"""
(() => {
  const out = [];
  const app = globalThis._CHAT_APP_;
  const seen = new WeakSet();
  function walk(o, path, depth) {
    if (!o || typeof o !== 'object' || depth > 10) return;
    if (seen.has(o)) return;
    seen.add(o);
    for (const k of Object.keys(o)) {
      if (/model|mode/i.test(k)) {
        let v;
        try { v = JSON.stringify(o[k]); } catch(e) { v = ''; }
        if (v && v.length > 2 && v.length < 60000) {
          out.push({path: path + '.' + k, len: v.length, head: v.slice(0, 160)});
        }
      }
      try { walk(o[k], path + '.' + k, depth + 1); } catch(e) {}
    }
  }
  walk(app, '_CHAT_APP_', 0);
  return out.slice(0, 60);
})()
""")
    print(f"\n=== 含 model/mode 的 key {len(r2) if isinstance(r2, list) else 0} 个 ===")
    if isinstance(r2, list):
        for x in r2[:40]:
            print(f"  {x['path']}  ({x['len']})")
            print(f"     {x['head'][:150]}")

    c.ws.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
