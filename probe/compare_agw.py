# -*- coding: utf-8 -*-
"""抓「能成功的 AGW 请求」的完整出站头，用于对照签到请求缺什么。

做法：在页面里用 fetch 打一次额度接口（已知成功），
同时用 Network 域拿 requestWillBeSentExtraInfo 的真实出站头。
"""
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

    def eval(self, e, await_promise=False):
        r = self.call("Runtime.evaluate", {
            "expression": e, "returnByValue": True,
            "awaitPromise": await_promise, "userGesture": True,
        })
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

    # 页面内打三个 AGW 请求：额度(已知成功) / landing(失败) / checkin(失败)
    js = r"""
(async () => {
  const out = {};
  const cases = [
    ['quota',   '/alice/commerce/sale/subscription/quota/summary/', {}],
    ['landing', '/alice/ug/campaign/landing/get', {}],
    ['checkin', '/alice/ug/campaign/landing/checkin', {scene: 'pc_incentive_task_mvp_v3'}],
  ];
  for (const [name, path, body] of cases) {
    try {
      const r = await fetch(path, {
        method: 'POST',
        headers: {'Content-Type': 'application/json', 'Agw-Js-Conv': 'str'},
        credentials: 'include',
        body: JSON.stringify(body),
      });
      out[name] = {status: r.status, text: (await r.text()).slice(0, 600)};
    } catch(e) { out[name] = {err: String(e)}; }
  }
  return out;
})()
"""
    r = c.eval(js, await_promise=True)
    print("=== 页面内请求结果 ===")
    print(json.dumps(r, ensure_ascii=False, indent=2)[:3000])
    c.drain(3)

    # 抓真实出站头
    print("\n=== 真实出站头（requestWillBeSentExtraInfo）===")
    id2url = {}
    for m in c.ev:
        if m.get("method") == "Network.requestWillBeSent":
            id2url[m["params"]["requestId"]] = m["params"]["request"]["url"]
    for m in c.ev:
        if m.get("method") != "Network.requestWillBeSentExtraInfo":
            continue
        rid = m["params"].get("requestId")
        url = id2url.get(rid, "?")
        if not any(k in url for k in ("campaign", "quota", "checkin")):
            continue
        print(f"\n{'='*66}\n{url[:120]}")
        for k, v in (m["params"].get("headers") or {}).items():
            if k.startswith(":") and k not in (":authority", ":method", ":path"):
                continue
            print(f"  {k}: {str(v)[:180]}")

    c.ws.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
