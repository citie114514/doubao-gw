# -*- coding: utf-8 -*-
"""在豆包客户端内开一个真正的 https://www.doubao.com/chat/ 页面，
让字节自己的 fetch hook 注入 a_bogus + msToken，录下完整请求/响应。"""
import json
import sys
import time

import requests
import websocket

PORT = 30813
HTTP = f"http://127.0.0.1:{PORT}"


def open_page(url="https://www.doubao.com/chat/"):
    """用 browser 级 ws 建新 target。"""
    ver = requests.get(f"{HTTP}/json/version", timeout=5).json()
    bws = websocket.create_connection(
        ver["webSocketDebuggerUrl"], timeout=30, max_size=64 * 1024 * 1024, suppress_origin=True
    )

    def call(mid, method, params=None):
        bws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        while True:
            m = json.loads(bws.recv())
            if m.get("id") == mid:
                return m

    r = call(1, "Target.createTarget", {"url": url})
    bws.close()
    tid = r.get("result", {}).get("targetId")
    print(f"[+] createTarget -> {tid}")
    return tid


def page_ws(tid, wait=40):
    for _ in range(wait):
        tabs = requests.get(f"{HTTP}/json/list", timeout=5).json()
        for t in tabs:
            if t.get("id") == tid:
                if t.get("webSocketDebuggerUrl"):
                    return t["webSocketDebuggerUrl"], t.get("url")
        time.sleep(1)
    raise RuntimeError("target 没出现 ws")


class Conn:
    def __init__(self, ws_url):
        self.ws = websocket.create_connection(
            ws_url, timeout=120, max_size=128 * 1024 * 1024, suppress_origin=True
        )
        self.i = 0

    def call(self, method, params=None, timeout=120):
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
        raise TimeoutError(method)

    def eval(self, expr, await_promise=False, timeout=120):
        r = self.call(
            "Runtime.evaluate",
            {"expression": expr, "returnByValue": True, "awaitPromise": await_promise,
             "userGesture": True},
            timeout=timeout,
        )
        if r.get("exceptionDetails"):
            raise RuntimeError(json.dumps(r["exceptionDetails"])[:800])
        return r.get("result", {}).get("value")


def main():
    tid = open_page()
    ws_url, cur = page_ws(tid)
    print(f"[+] page ws ok, url={cur}")
    c = Conn(ws_url)
    c.call("Runtime.enable")
    c.call("Page.enable")

    # 等页面就绪 + 确认登录态
    for _ in range(40):
        st = c.eval("""(() => {
            let ls = -1, login = null;
            try { ls = Object.keys(localStorage).length; } catch(e) {}
            try { login = !!document.cookie.match(/sessionid=/); } catch(e) { login = 'blocked'; }
            return {
                ready: document.readyState,
                href: location.href,
                bdms: typeof (window.bdms && window.bdms.frontierSign),
                login, ls,
            };
        })()""")
        if st and st["ready"] == "complete" and st["bdms"] == "function":
            print("[+] 页面就绪:", json.dumps(st, ensure_ascii=False))
            break
        time.sleep(1.5)
    else:
        print("[!] 超时，最后状态:", st)

    # 在 https 上下文里跑请求
    probe = r"""
(async () => {
  const out = {events: [], raw: '', status: null, url: null, err: null, text: ''};
  const qs = 'aid=497858&device_platform=web&language=zh&pc_version=2.38.8&runtime_version=3.42.0&channel=webdaoliu_local_limit_small_windows';
  const body = BODY_JSON;
  try {
    const resp = await fetch('/chat/completion?' + qs, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      credentials: 'include',
      body: JSON.stringify(body),
    });
    out.status = resp.status;
    out.url = resp.url;
    if (!resp.ok) { out.err = 'HTTP ' + resp.status + ' ' + (await resp.text()).slice(0,800); return out; }
    const reader = resp.body.getReader();
    const dec = new TextDecoder();
    let buf = '';
    const t0 = Date.now();
    while (Date.now() - t0 < 60000) {
      const {done, value} = await reader.read();
      if (done) break;
      buf += dec.decode(value, {stream: true});
      const lines = buf.split('\n');
      buf = lines.pop();
      for (const ln of lines) {
        if (ln.startsWith('event:')) out.events.push(ln.slice(6).trim());
        if (ln.startsWith('data:') && out.raw.length < 12000) out.raw += ln.slice(5) + '\n';
      }
      if (out.events.includes('SSE_REPLY_END')) break;
    }
    out.text = buf.slice(0, 500);
  } catch(e) { out.err = String(e && e.stack || e); }
  return out;
})()
"""
    expr = probe.replace("BODY_JSON", json.dumps({
        "messages": [{
            "content": json.dumps({"text": "只回复两个字：收到"}, ensure_ascii=False),
            "content_type": 2001, "attachments": [], "references": [],
        }],
        "completion_option": {
            "is_regen": False, "with_suggest": True, "need_create_conversation": True,
            "launch_stage": 1, "is_replace": False, "is_delete": False,
            "is_ai_playground": False, "memory_type": 2, "message_from": 0,
            "use_deep_think": False, "use_auto_cot": False, "resend_for_regen": False,
            "enable_commerce_credit": False,
            "agent_mode": 1, "conversation_mode": 2, "mode_id": "3",
            "model_config": {"model_item_key": "person-deepseek-v4-1-flash-261017"},
        },
        "aggregate_params": {"model_item_key": "person-deepseek-v4-1-flash-261017"},
        "conversation_init_ext": {
            "model_item_key": "person-deepseek-v4-1-flash-261017", "reasoning_effort": "0",
        },
        "evaluate_option": {"web_ab_params": ""},
        "local_conversation_id": "_", "local_message_id": "_",
    }, ensure_ascii=False))

    r = c.eval(expr, await_promise=True, timeout=120)
    print(f"\n=== status={r['status']} ===")
    print("finalUrl:", (r["url"] or "")[:600])
    if r["err"]:
        print("ERR:", r["err"])
    from collections import Counter
    print("\n=== 事件 ===")
    for ev, n in Counter(r["events"]).items():
        print(f"  {ev} x{n}")
    print("\n=== raw ===")
    print(r["raw"][:6000])
    with open("../data/probe_raw.json", "w", encoding="utf-8") as f:
        json.dump(r, f, ensure_ascii=False, indent=2)
    print("\n[+] 落盘 ../data/probe_raw.json")


if __name__ == "__main__":
    main()
