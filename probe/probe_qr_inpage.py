# -*- coding: utf-8 -*-
"""验证：在豆包客户端页面上下文里完成扫码登录（借页面自己的签名能力）。

如果这条路通，网页授权就可以做成：
  网关 /login 页 → 后台经 CDP 在页面里取码/轮询 → 用户扫码 → Cookie 回写网关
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
                                              max_size=64 << 20, suppress_origin=True)
        self.i = 0

    def call(self, m, p=None, timeout=120):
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

    def eval(self, e, aw=True, timeout=120):
        r = self.call("Runtime.evaluate", {
            "expression": e, "returnByValue": True,
            "awaitPromise": aw, "userGesture": True,
        }, timeout=timeout)
        if r.get("exceptionDetails"):
            return {"__err": str(r["exceptionDetails"])[:400]}
        return r.get("result", {}).get("value")


JS = r"""
(async () => {
  const out = {steps: []};
  const NEXT = 'https://www.doubao.com/chat/';

  // 1) 取二维码（页面内 fetch，走同源 + 页面签名 hook）
  try {
    const r = await fetch('https://www.doubao.com/passport/web/get_qrcode/?aid=497858&next=' + encodeURIComponent(NEXT), {
      method: 'GET', credentials: 'include',
    });
    const j = await r.json();
    out.qrcode_raw = { status: r.status, code: j.code, data: j.data ? {
      token: j.data.token, err: j.data.error_code, desc: j.data.description,
      qr_len: (j.data.qrcode || '').length,
    } : null };
    out.token = j?.data?.token || '';
  } catch (e) { out.qrcode_err = String(e); }

  if (!out.token) return out;

  // 2) 轮询一次（未扫码状态，看是否还被判非法请求）
  try {
    const url = 'https://www.doubao.com/passport/web/check_qrconnect/?aid=497858&next=' + encodeURIComponent(NEXT)
              + '&token=' + encodeURIComponent(out.token);
    const r2 = await fetch(url, { method: 'GET', credentials: 'include' });
    const j2 = await r2.json();
    out.check_raw = { status: r2.status, code: j2.code, data: j2.data };
  } catch (e) { out.check_err = String(e); }

  return out;
})()
"""


def main():
    tabs = requests.get(f"{HTTP}/json/list", timeout=5).json()
    t = [x for x in tabs if x.get("type") == "page" and "doubao-chat/chat" in x.get("url", "")]
    if not t:
        print("[!] 没有客户端聊天页")
        return 1
    c = C(t[0]["webSocketDebuggerUrl"])
    c.call("Runtime.enable")
    r = c.eval(JS)
    print(json.dumps(r, ensure_ascii=False, indent=2)[:2000])
    c.ws.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
