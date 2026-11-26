# -*- coding: utf-8 -*-
"""凭据采集：从豆包桌面客户端的 CDP 调试口拿 Cookie / device_id / web_id。

为什么走 CDP 而不是读磁盘：
  Chromium 以独占方式锁住 Cookies 库（CreateFile 共享读也会被拒绝，err=32），
  而 DPAPI+App-Bound Encryption 在 v20 之后即便读到也要额外的 elevation 服务。
  客户端自己开着的 DevTools 口既给了 Cookie，也保证 device_id/web_id 与登录态同源。

用法：
  1) 豆包客户端需以 --remote-debugging-port=PORT 启动（首次可用 launch() 自动重启）
  2) python -m doubao_gw.identity            # 采集并打印
  3) python -m doubao_gw.identity --save     # 落盘到 data/identity.json
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import requests

from .protocol import Identity

DEFAULT_PORT = 30813
DOUBAO_EXE_CANDIDATES = [
    Path(os.path.expandvars(r"%LOCALAPPDATA%\Doubao\Application\app\Doubao.exe")),
    Path(r"C:\Program Files\Doubao\Doubao.exe"),
]
DATA_DIR = Path(__file__).resolve().parent.parent / "data"
IDENTITY_FILE = DATA_DIR / "identity.json"


# ---------------------------------------------------------------- CDP 底层


def _http(port: int) -> str:
    return f"http://127.0.0.1:{port}"


def cdp_alive(port: int = DEFAULT_PORT) -> bool:
    try:
        r = requests.get(f"{_http(port)}/json/version", timeout=2)
        return r.status_code == 200
    except Exception:
        return False


def find_doubao_exe() -> Path | None:
    for p in DOUBAO_EXE_CANDIDATES:
        if p.exists():
            return p
    return None


def launch(port: int = DEFAULT_PORT, kill_existing: bool = True) -> bool:
    """以调试口启动豆包。kill_existing=True 会先关掉已在跑的客户端。"""
    exe = find_doubao_exe()
    if exe is None:
        return False
    if cdp_alive(port):
        return True
    if kill_existing:
        subprocess.run(
            ["taskkill", "/IM", "Doubao.exe", "/F"],
            capture_output=True, check=False,
        )
        time.sleep(3)
    os.environ.pop("ELECTRON_RUN_AS_NODE", None)
    # 用 WMI 创建可脱离当前 Job Object，避免被父进程收走
    ps = (
        f'$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create '
        f'-Arguments @{{ CommandLine = \'"{exe}" --remote-debugging-port={port} '
        f'--remote-allow-origins=*\' }}; $r.ReturnValue'
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                   capture_output=True, check=False)
    for _ in range(40):
        if cdp_alive(port):
            return True
        time.sleep(1)
    return False


def _pick_page(port: int, timeout: float = 30.0) -> dict:
    """优先挑真正的聊天页，其次任何 doubao.com 页面。"""
    prio = [
        lambda u: u.rstrip("/").endswith("doubao-chat/chat"),
        lambda u: "doubao.com/chat" in u,
        lambda u: "doubao.com" in u,
        lambda u: True,
    ]
    end = time.time() + timeout
    while time.time() < end:
        try:
            tabs = requests.get(f"{_http(port)}/json/list", timeout=5).json()
        except Exception:
            time.sleep(1)
            continue
        pages = [t for t in tabs if t.get("type") == "page"]
        for pred in prio:
            hit = [t for t in pages if pred(t.get("url", ""))]
            if hit:
                return hit[0]
        time.sleep(1)
    raise RuntimeError(f"端口 {port} 上找不到可用的豆包页面")


class _Conn:
    """极简 CDP WebSocket 客户端（只用到 Runtime.evaluate / Network.getCookies）。"""

    def __init__(self, ws_url: str, timeout: float = 30):
        import websocket
        self.ws = websocket.create_connection(
            ws_url, timeout=timeout, max_size=32 << 20, suppress_origin=True
        )
        self.i = 0

    def call(self, method: str, params: dict | None = None, timeout: float = 30):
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

    def eval(self, expr: str, await_promise: bool = False, timeout: float = 30):
        r = self.call("Runtime.evaluate", {
            "expression": expr, "returnByValue": True,
            "awaitPromise": await_promise, "userGesture": True,
        }, timeout=timeout)
        if r.get("exceptionDetails"):
            raise RuntimeError(str(r["exceptionDetails"])[:500])
        return r.get("result", {}).get("value")

    def close(self):
        try:
            self.ws.close()
        except Exception:
            pass


# ---------------------------------------------------------------- 采集


_COOKIE_JS = r"""
(() => {
  try { return document.cookie || ''; } catch(e) { return ''; }
})()
"""

_DEVICE_JS = r"""
(() => {
  const out = {device_id: '', web_id: '', version: '', runtime: ''};
  try {
    const raw = localStorage.getItem('client_device_info');
    if (raw) {
      const j = JSON.parse(raw);
      out.device_id = j.deviceId || j.deviceIdCustom || '';
      out.version = j.clientVersion || j.appVersion || '';
    }
  } catch(e) {}
  try {
    const w = localStorage.getItem('samantha_web_web_id');
    if (w) {
      const j = JSON.parse(w);
      out.web_id = j.web_id || '';
    }
  } catch(e) {}
  try {
    const b = localStorage.getItem('client_brand_info');
    if (b) {
      const j = JSON.parse(b);
      out.version = out.version || j.version || '';
      out.runtime = j.chromiumVersion || '';
    }
  } catch(e) {}
  return out;
})()
"""


def collect(port: int = DEFAULT_PORT, auto_launch: bool = True) -> Identity:
    """从运行中的豆包客户端采集完整 Identity。"""
    if not cdp_alive(port):
        if not auto_launch:
            raise RuntimeError(f"CDP 端口 {port} 未就绪")
        if not launch(port):
            raise RuntimeError(
                f"无法在端口 {port} 启动豆包客户端；"
                f"请手动运行: Doubao.exe --remote-debugging-port={port}"
            )

    page = _pick_page(port)
    conn = _Conn(page["webSocketDebuggerUrl"])
    try:
        # 1) Cookie：优先 Network 域（含 HttpOnly），退回 document.cookie
        cookies: dict[str, str] = {}
        for url in ("https://www.doubao.com", "https://doubao.com"):
            try:
                for c in conn.call("Network.getCookies", {"urls": [url]})["cookies"]:
                    cookies[c["name"]] = c["value"]
            except Exception:
                pass
        if not cookies:
            raw = conn.eval(_COOKIE_JS) or ""
            for part in raw.split(";"):
                if "=" in part:
                    k, v = part.split("=", 1)
                    cookies[k.strip()] = v.strip()
        if "sessionid" not in cookies and "sessionid_ss" not in cookies:
            raise RuntimeError("未拿到登录 Cookie（sessionid 缺失），请先在客户端登录豆包")

        # 2) 设备标识
        info = conn.eval(_DEVICE_JS) or {}
        device_id = str(info.get("device_id") or "").strip()
        web_id = str(info.get("web_id") or "").strip()
        if not device_id:
            # 兜底：从 s_v_web_id 或 cookie 推
            sv = cookies.get("s_v_web_id", "")
            device_id = sv.split("_")[1] if "_" in sv else ""
        if not device_id:
            raise RuntimeError("拿不到 device_id")

        return Identity(
            cookies=cookies,
            device_id=device_id,
            web_id=web_id,
            pc_version=str(info.get("version") or "2.38.8"),
        )
    finally:
        conn.close()


# ---------------------------------------------------------------- 持久化


def save(ident: Identity, path: Path | None = None) -> Path:
    p = path or IDENTITY_FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({
        "cookies": ident.cookies,
        "device_id": ident.device_id,
        "web_id": ident.web_id,
        "pc_version": ident.pc_version,
        "runtime_version": ident.runtime_version,
        "channel": ident.channel,
        "aid": ident.aid,
        "saved_at": int(time.time()),
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.chmod(p, 0o600)
    except Exception:
        pass
    return p


def load(path: Path | None = None) -> Identity | None:
    p = path or IDENTITY_FILE
    if not p.exists():
        return None
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not d.get("cookies") or not d.get("device_id"):
        return None
    return Identity(
        cookies=d["cookies"],
        device_id=d["device_id"],
        web_id=d.get("web_id", ""),
        pc_version=d.get("pc_version", "2.38.8"),
        runtime_version=d.get("runtime_version", "3.47.1"),
        channel=d.get("channel", "win"),
        aid=d.get("aid", "582478"),
    )


def refresh(port: int = DEFAULT_PORT, path: Path | None = None) -> Identity:
    ident = collect(port)
    save(ident, path)
    return ident


def main(argv: list[str]) -> int:
    port = DEFAULT_PORT
    if "--port" in argv:
        port = int(argv[argv.index("--port") + 1])
    try:
        ident = collect(port)
    except Exception as e:
        print(f"[!] {e}", file=sys.stderr)
        return 1
    print(f"[+] device_id = {ident.device_id}")
    print(f"[+] web_id    = {ident.web_id}")
    print(f"[+] version   = {ident.pc_version}")
    print(f"[+] cookies   = {len(ident.cookies)} 个")
    for k in sorted(ident.cookies):
        v = ident.cookies[k]
        print(f"      {k} = {v[:44]}{'...' if len(v) > 44 else ''}")
    if "--save" in argv:
        p = save(ident)
        print(f"\n[+] 已保存 {p}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
