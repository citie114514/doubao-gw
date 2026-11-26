# -*- coding: utf-8 -*-
"""黄金样本采集：开启 Network 录制 -> 在客户端聊天页真实发一条消息 -> 抓 POST /chat/completion 的完整 body 与响应帧。"""
import json
import sys
import threading
import time

import requests
import websocket

PORT = 30813
HTTP = f"http://127.0.0.1:{PORT}"
TARGET_URL = "doubao-chat/chat"


def pick_target():
    for _ in range(20):
        tabs = requests.get(f"{HTTP}/json/list", timeout=5).json()
        for t in tabs:
            if t.get("type") == "page" and TARGET_URL in t.get("url", ""):
                return t
        time.sleep(1)
    raise RuntimeError("找不到聊天页")


class Conn:
    def __init__(self, ws_url):
        self.ws = websocket.create_connection(
            ws_url, timeout=180, max_size=256 * 1024 * 1024, suppress_origin=True
        )
        self.i = 0
        self.events = []

    def call(self, method, params=None, timeout=180):
        self.i += 1
        mid = self.i
        self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        end = time.time() + timeout
        while time.time() < end:
            m = json.loads(self.ws.recv())
            if m.get("id") == mid:
                if "error" in m:
                    raise RuntimeError(f"{method}: {m['error']}")
                return m.get("result", {})
            if "method" in m:
                self.events.append(m)
        raise TimeoutError(method)

    def eval(self, expr, await_promise=False, timeout=180):
        r = self.call("Runtime.evaluate", {
            "expression": expr, "returnByValue": True, "awaitPromise": await_promise,
            "userGesture": True,
        }, timeout=timeout)
        if r.get("exceptionDetails"):
            raise RuntimeError(json.dumps(r["exceptionDetails"])[:600])
        return r.get("result", {}).get("value")

    def drain(self, seconds):
        """纯接收事件。"""
        end = time.time() + seconds
        self.ws.settimeout(1.0)
        while time.time() < end:
            try:
                m = json.loads(self.ws.recv())
                if "method" in m:
                    self.events.append(m)
            except Exception:
                pass
        self.ws.settimeout(180)


def main():
    t = pick_target()
    print(f"[+] target: {t['url']}")
    c = Conn(t["webSocketDebuggerUrl"])
    c.call("Runtime.enable")
    c.call("Network.enable", {"maxPostDataSize": 5 * 1024 * 1024, "maxResourceBufferSize": 64 * 1024 * 1024})
    c.events.clear()

    # 确认当前是否工作模式
    state = c.eval(r"""(() => {
      const chip = document.querySelector('[data-testid="workspace-switch-chip"]');
      const ed = document.querySelector('.tiptap.ProseMirror, [contenteditable="true"]');
      return {
        chipText: chip ? chip.innerText.trim() : null,
        hasEditor: !!ed,
        url: location.href,
      };
    })()""")
    print("[*] 当前状态:", json.dumps(state, ensure_ascii=False))

    # 往编辑器注入文本（ProseMirror 需要 input 事件）
    PROMPT = "只回复两个字：收到"
    ok = c.eval(r"""(() => {
      const ed = document.querySelector('.tiptap.ProseMirror') || document.querySelector('[contenteditable="true"]');
      if (!ed) return 'no-editor';
      ed.focus();
      const sel = window.getSelection();
      const range = document.createRange();
      range.selectNodeContents(ed);
      sel.removeAllRanges(); sel.addRange(range);
      document.execCommand('insertText', false, PROMPT_TEXT);
      ed.dispatchEvent(new InputEvent('input', {bubbles: true, data: PROMPT_TEXT, inputType: 'insertText'}));
      return ed.innerText;
    })()""".replace("PROMPT_TEXT", json.dumps(PROMPT, ensure_ascii=False)))
    print("[*] 注入结果:", repr(ok))
    time.sleep(1)

    # 找发送按钮
    send = c.eval(r"""(() => {
      const cands = [...document.querySelectorAll('button, [role=button], div[class*="send"]')];
      const hits = cands.map((b,i) => ({
        i,
        text: (b.innerText||'').trim().slice(0,10),
        aria: b.getAttribute('aria-label')||'',
        testid: b.getAttribute('data-testid')||'',
        cls: (b.className||'').toString().slice(0,70),
        disabled: b.disabled === true || b.getAttribute('aria-disabled') === 'true',
      })).filter(x => /发送|send/i.test(x.text + x.aria + x.testid + x.cls));
      return hits;
    })()""")
    print("[*] 发送按钮候选:", json.dumps(send, ensure_ascii=False)[:1200])

    # 按回车发送（客户端通常 Enter 发送）
    c.eval(r"""(() => {
      const ed = document.querySelector('.tiptap.ProseMirror') || document.querySelector('[contenteditable="true"]');
      if (ed) { ed.focus(); }
      return true;
    })()""")
    for tname, code, key, vk in (("keyDown", "Enter", 13, 13), ("keyUp", "Enter", 13, 13)):
        c.call("Input.dispatchKeyEvent", {
            "type": tname, "key": "Enter", "code": "Enter",
            "windowsVirtualKeyCode": vk, "nativeVirtualKeyCode": vk,
            "text": "\r" if tname == "keyDown" else "",
        })
    print("[*] 已按 Enter，开始收流量…")
    c.drain(45)

    # 汇总
    reqs, bodies = {}, {}
    for m in c.events:
        p, meth = m.get("params", {}), m.get("method", "")
        if meth == "Network.requestWillBeSent":
            rid, url = p["requestId"], p["request"]["url"]
            if "chat/completion" in url or "/chat/" in url and "completion" in url:
                reqs[rid] = {"url": url, "method": p["request"]["method"],
                             "headers": p["request"].get("headers", {})}
                reqs[rid]["hasPostData"] = p["request"].get("hasPostData")
        elif meth == "Network.requestWillBeSentExtraInfo":
            rid = p.get("requestId")
            if rid in reqs:
                reqs[rid]["extraHeaders"] = p.get("headers", {})
        elif meth == "Network.responseReceived":
            rid = p.get("requestId")
            if rid in reqs:
                reqs[rid]["status"] = p["response"]["status"]
                reqs[rid]["respHeaders"] = p["response"].get("headers", {})
                reqs[rid]["mimeType"] = p["response"].get("mimeType")

    print(f"\n=== 捕获 {len(reqs)} 个 completion 请求 ===")
    for rid, info in reqs.items():
        print(f"\n--- {rid} {info['method']} {info['status']} ---")
        print("URL:", info["url"][:500])
        # 取 post body
        try:
            pd = c.call("Network.getRequestPostData", {"requestId": rid}, timeout=20)
            body = pd.get("postData", "")
            print(f"BODY ({len(body)} chars):")
            print(body[:4000])
            bodies[rid] = body
        except Exception as e:
            print("getPostData err:", e)
        # 响应体
        try:
            rb = c.call("Network.getResponseBody", {"requestId": rid}, timeout=20)
            txt = rb.get("body", "")
            print(f"RESP ({len(txt)} chars) 前 1500:")
            print(txt[:1500])
            bodies[rid + "_resp"] = txt
        except Exception as e:
            print("getResponseBody err:", e)

    import os
    os.makedirs("../data", exist_ok=True)
    with open("../data/golden_request.json", "w", encoding="utf-8") as f:
        json.dump({"requests": {k: {kk: vv for kk, vv in v.items()} for k, v in reqs.items()},
                   "bodies": bodies}, f, ensure_ascii=False, indent=2)
    print("\n[+] 落盘 ../data/golden_request.json")


if __name__ == "__main__":
    main()
