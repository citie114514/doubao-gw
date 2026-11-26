# -*- coding: utf-8 -*-
"""从豆包客户端读取工作模式真实可选的模型清单。

JS 里 `chatInputStore.modeSelectConfigs.menu_item_list[]` 是模型选择器的数据源，
每项含 model_item_key / menu_type / item_id / agent_mode / title 等。
本脚本尝试三种方式拿到它：store 全局对象、localStorage、IndexedDB。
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

    def eval(self, e):
        r = self.call("Runtime.evaluate", {"expression": e, "returnByValue": True,
                                           "userGesture": True})
        if r.get("exceptionDetails"):
            return {"__err": str(r["exceptionDetails"])[:300]}
        return r.get("result", {}).get("value")


def main():
    tabs = requests.get(f"{HTTP}/json/list", timeout=5).json()
    t = [x for x in tabs if x.get("type") == "page" and "doubao-chat/chat" in x.get("url", "")]
    if not t:
        print("[!] 没有聊天页")
        return 1
    c = C(t[0]["webSocketDebuggerUrl"])
    c.call("Runtime.enable")

    # 1. 直接在页面里捞 menu_item_list
    js = r"""
(() => {
  const out = {found: [], storeKeys: [], ls: [], ss: []};
  // localStorage / sessionStorage
  try {
    for (let i = 0; i < localStorage.length; i++) {
      const k = localStorage.key(i);
      if (/modeSelect|menu_item|model_list|modelSelect/i.test(k)) out.ls.push(k);
    }
    for (let i = 0; i < sessionStorage.length; i++) {
      const k = sessionStorage.key(i);
      if (/modeSelect|menu_item|model_list|modelSelect/i.test(k)) out.ss.push(k);
    }
  } catch(e) {}
  // 全局对象里找 menu_item_list
  const g = (typeof globalThis !== 'undefined') ? globalThis : window;
  for (const k of Object.keys(g)) {
    try {
      const v = g[k];
      const s = JSON.stringify(v);
      if (s && s.length < 400000 && s.includes('menu_item_list')) {
        out.storeKeys.push({key: k, len: s.length});
      }
    } catch(e) {}
  }
  return out;
})()
"""
    r = c.eval(js)
    print("=== 候选存储 ===")
    print(json.dumps(r, ensure_ascii=False, indent=1)[:1500])

    # 2. IndexedDB
    js2 = r"""
(() => {
  return new Promise((resolve) => {
    const out = [];
    const req = indexedDB.databases();
    req.onsuccess = () => {
      const dbs = req.result || [];
      const names = dbs.map(d => d.name);
      // 逐个库扫 object store 的 key 路径
      function scan(dbName, depth) {
        if (depth > 1 || !dbName) return;
        try {
          const r = indexedDB.open(dbName);
          r.onsuccess = () => {
            const db = r.result;
            const stores = db.objectStoreNames;
            for (const st of stores) {
              const sr = db.transaction(st, 'readonly').objectStore(st);
              const kr = sr.openCursor();
              kr.onsuccess = () => {
                const cur = kr.result;
                if (cur) {
                  const v = JSON.stringify(cur.value);
                  if (v && v.includes('menu_item_list')) out.push({db: dbName, store: st, hit: 1});
                  cur.continue();
                }
              };
            }
            scan(dbName, depth + 1);
          };
          r.onerror = () => scan(dbName, depth + 1);
        } catch(e) { scan(dbName, depth + 1); }
      }
      for (const n of names) scan(n, 0);
      setTimeout(() => resolve(out), 8000);
    };
    req.onerror = () => resolve([]);
  });
})()
"""
    r2 = c.eval(js2)
    if r2 and not (isinstance(r2, dict) and "__err" in r2):
        print(f"\n=== IndexedDB 命中 {len(r2)} ===")
        print(json.dumps(r2, ensure_ascii=False)[:800])
    else:
        print("\nIndexedDB:", r2)

    # 3. 直接读 chatInputStore —— 试 Zustand 的常见挂载点
    js3 = r"""
(() => {
  const out = [];
  const tryKeys = ['chatInputStore','__chatInputStore','stores','__STORES__'];
  const g = globalThis;
  for (const k of tryKeys) {
    try {
      const v = g[k];
      if (v && typeof v === 'object') {
        out.push({key: k, keys: Object.keys(v).slice(0, 20)});
        const s = JSON.stringify(v);
        if (s.includes('menu_item_list')) out.push({key: k, HAS_MENU: 1, len: s.length});
      }
    } catch(e) {}
  }
  return out;
})()
"""
    r3 = c.eval(js3)
    print(f"\n=== 全局 store 探测 ===")
    print(json.dumps(r3, ensure_ascii=False, indent=1)[:1200])

    c.ws.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
