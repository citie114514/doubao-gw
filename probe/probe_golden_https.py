# -*- coding: utf-8 -*-
"""用黄金 body 在 https 页面里实测；关掉本机 sandbox 以适配无头/网关场景。"""
import json
import os
import sys
import time

import requests
import websocket

PORT = 30813
HTTP = f"http://127.0.0.1:{PORT}"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GOLDEN = os.path.join(os.path.dirname(ROOT), "data", "golden_request.json")


def open_page(url="https://www.doubao.com/chat/"):
    ver = requests.get(f"{HTTP}/json/version", timeout=5).json()
    bws = websocket.create_connection(ver["webSocketDebuggerUrl"], timeout=30,
                                      max_size=64 << 20, suppress_origin=True)
    bws.send(json.dumps({"id": 1, "method": "Target.createTarget", "params": {"url": url}}))
    while True:
        m = json.loads(bws.recv())
        if m.get("id") == 1:
            tid = m["result"]["targetId"]
            break
    bws.close()
    for _ in range(40):
        for t in requests.get(f"{HTTP}/json/list", timeout=5).json():
            if t.get("id") == tid and t.get("webSocketDebuggerUrl"):
                return t["webSocketDebuggerUrl"]
        time.sleep(1)
    raise RuntimeError("no ws")


class Conn:
    def __init__(self, ws_url):
        self.ws = websocket.create_connection(ws_url, timeout=180,
                                              max_size=256 << 20, suppress_origin=True)
        self.i = 0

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
        raise TimeoutError(method)

    def eval(self, expr, await_promise=False, timeout=180):
        r = self.call("Runtime.evaluate", {"expression": expr, "returnByValue": True,
                                           "awaitPromise": await_promise, "userGesture": True},
                      timeout=timeout)
        if r.get("exceptionDetails"):
            raise RuntimeError(json.dumps(r["exceptionDetails"], ensure_ascii=False)[:900])
        return r.get("result", {}).get("value")


def build_body(text="只回复两个字：收到"):
    """基于黄金 body 构造，去掉本机 sandbox 依赖。"""
    d = json.load(open(GOLDEN, encoding="utf-8"))
    body = None
    for k, v in d["bodies"].items():
        if not k.endswith("_resp"):
            body = json.loads(v)
    if body is None:
        raise RuntimeError("没有黄金 body")
    b = json.loads(json.dumps(body))  # deep copy
    import uuid

    lid = str(uuid.uuid4())
    mid = str(uuid.uuid4())
    b["client_meta"]["local_conversation_id"] = "local_" + str(int(time.time() * 1000)) + "0015"
    b["client_meta"]["conversation_id"] = ""
    b["messages"] = [{
        "local_message_id": lid,
        "content_block": [{
            "block_type": 10000,
            "content": {"text_block": {"text": text, "icon_url": "", "icon_url_dark": "",
                                       "summary": ""}, "pc_event_block": ""},
            "block_id": mid, "parent_id": "", "meta_info": [], "extra_info": {},
            "append_fields": [],
        }],
        "message_status": 0,
    }]
    opt = b["option"]
    opt["unique_key"] = mid
    opt["create_time_ms"] = int(time.time() * 1000)
    opt["need_create_conversation"] = True
    opt["conversation_init_ext"]["reasoning_effort"] = "0"
    # 关 sandbox，去掉本机路径依赖
    gtp = opt.get("general_task_param", {})
    gtp["client_option"]["enable_sandbox"] = False
    gtp["client_option"].pop("shared_folder_path", None)
    gtp["client_option"].pop("sandbox_id", None)
    gtp["thread_local_message_id"] = [lid]
    opt["general_task_param"] = gtp
    opt["model_config"]["reasoning_effort"] = 0
    opt["aggregate_params"]["reasoning_effort"] = "0"
    b["ext"]["general_task_param"] = json.dumps({
        "action": 0, "thread_local_message_id": [lid],
        "client_option": {"enable_sandbox": False, "os": "Windows"},
        "runtime_type": 2,
        "agent_task_param": opt["conversation_init_ext"]["agent_task_param"],
        "server_do_compare": True,
    }, ensure_ascii=False)
    b["ext"]["use_deep_think"] = "10001"
    return b


JS = r"""
(async () => {
  const out = {events: [], chunks: [], text: '', thinking: '', status: null, url: null,
               err: null, convId: null, raw: []};
  const qs = 'aid=582478&channel=win&chromium_version=147.0.7727.149&client_platform=pc_client'
    + '&device_id=' + (localStorage.getItem('client_device_info') ? JSON.parse(localStorage.getItem('client_device_info')).deviceId : '')
    + '&device_platform=web&doubao_device_platform=desktop&doubao_pc_version=2.38.8'
    + '&fp=verify_' + (localStorage.getItem('client_device_info') ? JSON.parse(localStorage.getItem('client_device_info')).deviceId : '')
    + '&language=zh&os=windows&pc_version=2.38.8&pkg_type=release_version&real_aid=582478'
    + '&region=CN&runtime=web&runtime_version=3.47.1&samantha_web=1&sys_region=CN'
    + '&tz_name=Asia%2FShanghai&use-olympus-account=1&version_code=20800';
  try {
    const resp = await fetch('/chat/completion?' + qs, {
      method: 'POST',
      headers: {'Content-Type': 'application/json', 'Accept': 'text/event-stream'},
      credentials: 'include',
      body: JSON.stringify(BODY_JSON),
    });
    out.status = resp.status;
    out.url = resp.url;
    if (!resp.ok) { out.err = 'HTTP ' + resp.status + ' ' + (await resp.text()).slice(0,900); return out; }
    const reader = resp.body.getReader();
    const dec = new TextDecoder();
    let buf = '';
    const t0 = Date.now();
    while (Date.now() - t0 < 90000) {
      const {done, value} = await reader.read();
      if (done) break;
      buf += dec.decode(value, {stream: true});
      let idx;
      while ((idx = buf.indexOf('\n\n')) >= 0) {
        const frame = buf.slice(0, idx);
        buf = buf.slice(idx + 2);
        let ev = '', data = '';
        for (const ln of frame.split('\n')) {
          if (ln.startsWith('event:')) ev = ln.slice(6).trim();
          else if (ln.startsWith('data:')) data += ln.slice(5).trim();
        }
        if (!ev) continue;
        out.events.push(ev);
        if (ev === 'SSE_ACK') {
          try { out.convId = JSON.parse(data).ack_client_meta.conversation_id; } catch(e) {}
        }
        if (out.raw.length < 40) out.raw.push(ev + ' ' + data.slice(0, 300));
        if (ev === 'CHUNK_DELTA') {
          try { const j = JSON.parse(data); out.chunks.push(j.text || ''); } catch(e) {}
        }
        if (ev === 'STREAM_CHUNK') {
          try {
            const j = JSON.parse(data);
            for (const p of (j.patch_op || [])) {
              const s = JSON.stringify(p);
              if (s.includes('10040')) out.thinking += s;
            }
          } catch(e) {}
        }
        if (ev === 'STREAM_ERROR') { out.err = 'STREAM_ERROR ' + data.slice(0, 600); }
        if (ev === 'SSE_REPLY_END') break;
      }
    }
    out.text = out.chunks.join('');
  } catch(e) { out.err = String(e && e.stack || e); }
  return out;
})()
"""


def main():
    ws_url = open_page()
    c = Conn(ws_url)
    c.call("Runtime.enable")
    for _ in range(40):
        st = c.eval("(() => ({r: document.readyState, b: typeof (window.bdms && window.bdms.frontierSign)}))()")
        if st["r"] == "complete" and st["b"] == "function":
            print("[+] 页面就绪")
            break
        time.sleep(1.5)

    body = build_body()
    print("[*] body 构造完成，sandbox 已关闭")
    expr = JS.replace("BODY_JSON", json.dumps(body, ensure_ascii=False))
    r = c.eval(expr, await_promise=True, timeout=150)

    print(f"\n=== status={r['status']} convId={r['convId']} ===")
    if r["err"]:
        print("ERR:", r["err"][:1200])
    from collections import Counter
    print("\n=== 事件 ===")
    for ev, n in Counter(r["events"]).items():
        print(f"  {ev} x{n}")
    print("\n=== 前几帧 ===")
    for x in r["raw"][:12]:
        print(" ", x[:260])
    print(f"\n=== 正文 ({len(r['text'])} chars) ===")
    print(r["text"][:1500])
    print(f"\n=== 思考 ({len(r['thinking'])} chars) ===")
    print(r["thinking"][:600])

    os.makedirs(os.path.join(ROOT, "data"), exist_ok=True)
    with open(os.path.join(ROOT, "data", "https_probe.json"), "w", encoding="utf-8") as f:
        json.dump(r, f, ensure_ascii=False, indent=2)
    print(f"\n[+] 落盘 {os.path.join(ROOT, 'data', 'https_probe.json')}")


if __name__ == "__main__":
    main()
