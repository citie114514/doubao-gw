# -*- coding: utf-8 -*-
"""最小 CDP 客户端：连豆包客户端的 remote-debugging-port，取 Cookie / localStorage / 调用页面签名函数。"""
import json
import time

import requests
import websocket


class CDP:
    def __init__(self, port=30813, url_filter="doubao.com"):
        self.port = port
        self.http = f"http://127.0.0.1:{port}"
        self.ws = None
        self._id = 0
        self.target = self._pick(url_filter)

    def _pick(self, url_filter):
        # 优先精确命中：真正的聊天页是 doubao://doubao-chat/chat
        priority = [
            lambda u: u.rstrip("/").endswith("doubao-chat/chat"),
            lambda u: url_filter in u,
            lambda u: "doubao.com" in u,
            lambda u: True,
        ]
        for _ in range(30):
            try:
                tabs = requests.get(f"{self.http}/json/list", timeout=5).json()
            except Exception:
                time.sleep(1)
                continue
            pages = [t for t in tabs if t.get("type") == "page"]
            for pred in priority:
                hit = [t for t in pages if pred(t.get("url", ""))]
                if hit:
                    return hit[0]
            time.sleep(1)
        raise RuntimeError("找不到 page target")

    def connect(self):
        self.ws = websocket.create_connection(
            self.target["webSocketDebuggerUrl"],
            timeout=60,
            max_size=64 * 1024 * 1024,
            suppress_origin=True,
        )
        return self

    def send(self, method, params=None, timeout=60):
        self._id += 1
        mid = self._id
        self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        deadline = time.time() + timeout
        while time.time() < deadline:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == mid:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error']}")
                return msg.get("result", {})
        raise TimeoutError(method)

    def eval(self, expr, await_promise=False, timeout=60):
        r = self.send(
            "Runtime.evaluate",
            {
                "expression": expr,
                "returnByValue": True,
                "awaitPromise": await_promise,
                "userGesture": True,
            },
            timeout=timeout,
        )
        if r.get("exceptionDetails"):
            raise RuntimeError(r["exceptionDetails"].get("text") or str(r["exceptionDetails"]))
        return r.get("result", {}).get("value")

    def cookies(self, urls=("https://www.doubao.com", "https://doubao.com")):
        out = {}
        for u in urls:
            try:
                for c in self.send("Network.getCookies", {"urls": [u]})["cookies"]:
                    out[c["name"]] = c["value"]
            except Exception:
                pass
        if not out:
            for c in self.send("Storage.getCookies")["cookies"]:
                if "doubao" in c["domain"] or "bytedance" in c["domain"]:
                    out[c["name"]] = c["value"]
        return out

    def close(self):
        if self.ws:
            try:
                self.ws.close()
            except Exception:
                pass
