# -*- coding: utf-8 -*-
"""截图客户端工作模式的模型下拉，证明目录里列出的模型在客户端里真实可选。"""
import base64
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

    def shot(self, path):
        r = self.call("Page.captureScreenshot", {"format": "png"})
        open(path, "wb").write(base64.b64decode(r["data"]))
        return path


def main():
    tabs = requests.get(f"{HTTP}/json/list", timeout=5).json()
    t = [x for x in tabs if x.get("type") == "page" and "doubao-chat/chat" in x.get("url", "")]
    if not t:
        print("[!] 没有聊天页")
        return 1
    c = C(t[0]["webSocketDebuggerUrl"])
    c.call("Runtime.enable")

    # 找底部模型选择器（形如 "DeepSeek V4.1 Flash\n高"）
    r = c.eval(r"""
(() => {
  const out = [];
  for (const e of document.querySelectorAll('*')) {
    if (e.children.length > 6) continue;
    const t = (e.innerText || '').trim();
    if (!t || t.length > 40) continue;
    if (!/(DeepSeek|Kimi|GLM|Qwen|豆包)/.test(t)) continue;
    const r = e.getBoundingClientRect();
    if (r.width < 20 || r.height < 8) continue;
    out.push({t: t.replace(/\n/g, ' | '), x: Math.round(r.x + r.width/2),
              y: Math.round(r.y + r.height/2), w: Math.round(r.width)});
  }
  // 取最靠下、最靠右的那个（底部输入栏）
  out.sort((a, b) => (b.y - a.y) || (b.x - a.x));
  return out.slice(0, 6);
})()
""")
    print(f"模型选择器候选: {json.dumps(r, ensure_ascii=False, indent=1)[:600]}")
    if not isinstance(r, list) or not r:
        print("[!] 没找到模型选择器")
        c.ws.close()
        return 1

    tgt = r[0]
    print(f"\n[*] 点击 {tgt['t']!r} ({tgt['x']},{tgt['y']})")
    for tn in ("mousePressed", "mouseReleased"):
        c.call("Input.dispatchMouseEvent", {
            "type": tn, "x": tgt["x"], "y": tgt["y"],
            "button": "left", "clickCount": 1,
        })
    time.sleep(2.5)

    # 截图下拉
    print("[+] 截图:", c.shot("../data/model_dropdown.png"))

    # 读下拉里的模型名
    r2 = c.eval(r"""
(() => {
  const out = [];
  for (const e of document.querySelectorAll('*')) {
    if (e.children.length > 2) continue;
    const t = (e.innerText || '').trim();
    if (!t || t.length > 30) continue;
    if (!/(DeepSeek|Kimi|GLM|Qwen|豆包)/.test(t)) continue;
    const r = e.getBoundingClientRect();
    if (!r.width) continue;
    out.push(t);
  }
  return [...new Set(out)];
})()
""")
    print(f"\n[+] 下拉里可见的模型（{len(r2) if isinstance(r2, list) else 0} 个）:")
    if isinstance(r2, list):
        for x in r2:
            print(f"    {x}")
        # 与目录比对
        try:
            sys.path.insert(0, ".")
            from doubao_gw.models import CATALOG
            names = {e.name for e in CATALOG.entries}
            print(f"\n[+] 目录里 {len(names)} 个，下拉里出现 {len(set(r2) & names)} 个")
            missing = names - set(r2)
            if missing:
                print(f"    下拉未直接可见（可能在滚动区）: {sorted(missing)}")
        except Exception as e:
            print(f"    比对失败: {e}")

    c.ws.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
