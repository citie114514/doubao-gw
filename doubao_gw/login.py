# -*- coding: utf-8 -*-
"""网页授权登录。

## 为什么豆包的扫码不能纯 HTTP 完成

实测（2026-11-27）：

| 接口 | 纯 HTTP | 说明 |
|---|---|---|
| `GET /passport/web/get_qrcode/?aid=497858&next=...` | ✅ **可用** | 返回 base64 PNG + token，无需签名 |
| `GET /passport/web/check_qrconnect/?...` | ❌ `2035 非法请求` | 需要 passport SDK 内部签名 |
| `POST /passport/web/check_qrconnect/` | ❌ `22 非法应用` | 同上 |

`check_qrconnect` 的签名由 passport SDK 内部计算（`x-tt-passport-aid-sign` 等），
不是 fetch hook 能自动补的 —— 实测在客户端页面里用 `fetch` 调同样 2035，
必须走 SDK 的 `qrcodeLogin.checkQrconnect()` 方法，而 SDK 未挂到全局。

**所以扫码登录必须有一个"能跑 SDK 的浏览器"。** 两条落地路径：

### 路径 A：CDP 导入（本模块主路径，已验证）
豆包客户端/浏览器已登录时，经 CDP 直接读 Cookie 与设备标识 ——
这是 `identity.py` 已验证的能力。本模块把它包成网页：
用户打开 `/login` → 点「从客户端导入」→ 网关经 CDP 拿凭据 → 落盘。

### 路径 B：Playwright 扫码（容器自持，需装 Chromium）
容器里没有客户端时，用 Playwright 打开豆包登录页，用户扫码，
Playwright 的浏览器上下文就有 Cookie 了。见 `qr_playwright.py`。

两条路都不改 `identity.py` 的凭据形状，落盘后网关行为完全一致。
"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from typing import Any

BASE = "https://www.doubao.com"
PASSPORT_AID = "497858"
QR_NEXT = "https://www.doubao.com/chat/"


@dataclass
class LoginState:
    """一次登录尝试的状态（供网页轮询）。"""
    id: str = ""
    method: str = ""          # cdp | playwright
    status: str = "pending"   # pending | qr_ready | scanned | success | failed
    message: str = ""
    qrcode_png: str = ""      # data:image/png;base64,...
    token: str = ""
    expire_at: int = 0
    cookies: int = 0
    device_id: str = ""
    started_at: float = field(default_factory=time.time)

    def to_public(self) -> dict[str, Any]:
        """给网页看的形状（不回传 Cookie 值本身）。"""
        return {
            "id": self.id,
            "method": self.method,
            "status": self.status,
            "message": self.message,
            "qrcode_png": self.qrcode_png,
            "expire_at": self.expire_at,
            "cookies": self.cookies,
            "device_id": self.device_id,
            "elapsed": int(time.time() - self.started_at),
        }


class LoginManager:
    """管理进行中的登录尝试。线程安全（网页会并发轮询）。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sessions: dict[str, LoginState] = {}
        self._seq = 0

    def new(self, method: str) -> LoginState:
        with self._lock:
            self._seq += 1
            sid = f"login-{int(time.time())}-{self._seq}"
            st = LoginState(id=sid, method=method, status="pending")
            # 只保留最近 10 个
            if len(self._sessions) > 10:
                oldest = sorted(self._sessions.values(), key=lambda x: x.started_at)[:5]
                for o in oldest:
                    self._sessions.pop(o.id, None)
            self._sessions[sid] = st
            return st

    def get(self, sid: str) -> LoginState | None:
        with self._lock:
            return self._sessions.get(sid)

    # ---------------------------------------------------------- CDP 导入

    def start_cdp_import(self, name: str = "default",
                         port: int = 30813) -> LoginState:
        """路径 A：从本机豆包客户端导入凭据（后台线程）。"""
        st = self.new("cdp")
        st.status = "pending"
        st.message = "正在连接豆包客户端…"

        def work() -> None:
            try:
                from .identity import collect
                st.message = f"连接 CDP 端口 {port}…"
                ident = collect(port)
                st.cookies = len(ident.cookies)
                st.device_id = ident.device_id
                st.status = "success"
                st.message = (f"导入成功：device_id={ident.device_id}，"
                              f"{len(ident.cookies)} 个 Cookie")
                # 交给 server 层落盘（通过回调）
                cb = self._on_success
                if cb is not None:
                    cb(name, ident, st)
            except Exception as e:
                st.status = "failed"
                st.message = f"导入失败：{e}"

        threading.Thread(target=work, daemon=True).start()
        return st

    # ---------------------------------------------------------- 扫码

    def start_qr(self) -> LoginState:
        """路径 B：取二维码（纯 HTTP 可取，无需签名）。"""
        st = self.new("playwright")
        try:
            import requests
            s = requests.Session()
            s.headers.update({
                "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                               "AppleWebKit/537.36 (KHTML, like Gecko) "
                               "Chrome/147.0.7727.149 Safari/537.36"),
                "Accept": "application/json, text/plain, */*",
                "Origin": BASE,
                "Referer": BASE + "/",
            })
            s.get(BASE + "/", timeout=15)
            r = s.get(f"{BASE}/passport/web/get_qrcode/",
                      params={"aid": PASSPORT_AID, "next": QR_NEXT}, timeout=15)
            d = (r.json() or {}).get("data") or {}
            if d.get("error_code") == 0 and d.get("qrcode"):
                st.status = "qr_ready"
                st.qrcode_png = d["qrcode"]
                st.token = str(d.get("token") or "")
                st.expire_at = int(d.get("expire_time") or 0)
                st.message = ("二维码已生成。请用**抖音/豆包 App** 扫码确认。"
                              "注意：扫码确认需要浏览器内 SDK 签名，"
                              "本网关无浏览器时请改用「从客户端导入」。")
            else:
                st.status = "failed"
                st.message = (f"取码失败：error_code={d.get('error_code')} "
                              f"{d.get('description') or ''}")
        except Exception as e:
            st.status = "failed"
            st.message = f"取码异常：{e}"
        return st

    # ---------------------------------------------------------- 回调

    _on_success = None

    def on_success(self, cb) -> None:
        """注册「导入成功」回调：cb(name, identity, state)。"""
        self._on_success = cb


# ---------------------------------------------------------------- 登录页 HTML

LOGIN_HTML = """<!doctype html>
<html lang="zh-CN"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>doubao-gw · 登录</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:#0d1117;color:#c9d1d9;font:15px/1.7 -apple-system,"Microsoft YaHei",sans-serif}
.wrap{max-width:760px;margin:0 auto;padding:40px 24px}
h1{font-size:24px;color:#e6edf3;margin:0 0 6px}
.sub{color:#6e7d8c;font-size:13px;margin-bottom:28px}
.card{background:#0f151c;border:1px solid #1f2a37;border-radius:10px;padding:20px;margin-bottom:16px}
.card h2{font-size:15px;color:#e6edf3;margin:0 0 8px;font-weight:600}
.card p{color:#7d8b99;font-size:13px;margin:0 0 14px}
button{background:#238636;color:#fff;border:0;border-radius:6px;padding:9px 18px;
  font-size:14px;cursor:pointer;font-family:inherit}
button:hover{background:#2ea043}
button:disabled{background:#21262d;color:#6e7d8c;cursor:not-allowed}
button.alt{background:#21262d;color:#c9d1d9}
button.alt:hover{background:#30363d}
pre{background:#010409;border:1px solid #1f2a37;border-radius:6px;padding:12px;
  font:12.5px/1.6 Consolas,monospace;color:#8b949e;overflow-x:auto;margin:12px 0 0;white-space:pre-wrap}
.qr{background:#fff;padding:10px;border-radius:8px;display:inline-block;margin:8px 0}
.qr img{display:block;width:200px;height:200px}
.tag{display:inline-block;padding:2px 8px;border-radius:4px;font-size:11px;
  background:#132e1a;color:#3fb950;margin-left:8px;vertical-align:middle}
.tag.warn{background:#2d2109;color:#d29922}
.tag.err{background:#3d1418;color:#f85149}
code{background:#161b22;color:#79c0ff;padding:1px 5px;border-radius:3px;font-size:12.5px}
</style></head><body><div class="wrap">
<h1>doubao-gw · 登录</h1>
<div class="sub">把豆包工作模式凭据导入网关。两种方式，任选其一。</div>

<div class="card">
<h2>方式 A：从豆包客户端导入 <span class="tag">推荐 · 已验证</span></h2>
<p>网关经 CDP 读取本机已登录客户端的 Cookie 与设备标识。
需要客户端以 <code>--remote-debugging-port=30813</code> 启动（网关可自动拉起）。</p>
<button id="btnA" onclick="startA()">从客户端导入</button>
<pre id="outA" style="display:none"></pre>
</div>

<div class="card">
<h2>方式 B：扫码登录 <span class="tag warn">需浏览器 SDK</span></h2>
<p>纯 HTTP 只能取到二维码；<b>扫码确认那一步需要 passport SDK 签名</b>
（实测纯 HTTP 返回 <code>2035 非法请求</code>，在页面里 fetch 同样如此）。
无浏览器时请用方式 A，或参考仓库里的 Playwright 扫码脚本。</p>
<button class="alt" id="btnB" onclick="startB()">生成二维码</button>
<div id="qrBox" style="display:none">
  <div class="qr"><img id="qrImg" alt="二维码"></div>
  <pre id="outB"></pre>
</div>
</div>

<div class="card">
<h2>导入后</h2>
<p>凭据落盘到 <code>data/accounts.json</code>（600 权限）。回到
<code>/v1/models</code> 即可看到模型；对话端点立即可用，无需重启。</p>
</div>
</div>
<script>
const api = (p, opt) => fetch(p, opt).then(r => r.json());
let pollA = null;

async function startA() {
  const btn = document.getElementById('btnA');
  const out = document.getElementById('outA');
  btn.disabled = true; btn.textContent = '连接中…';
  out.style.display = 'block'; out.textContent = '正在连接豆包客户端…';
  try {
    const j = await api('/login/cdp', { method: 'POST',
      headers: {'content-type':'application/json'}, body: '{}' });
    pollA = setInterval(async () => {
      const st = await api('/login/status?id=' + encodeURIComponent(j.id));
      out.textContent = `[${st.status}] ${st.message}`;
      if (st.status === 'success' || st.status === 'failed') {
        clearInterval(pollA);
        btn.disabled = false; btn.textContent = '重新导入';
        if (st.status === 'success') {
          out.textContent += `\\n\\ndevice_id = ${st.device_id}\\ncookies = ${st.cookies}`;
        }
      }
    }, 1200);
  } catch (e) {
    out.textContent = '请求失败：' + e;
    btn.disabled = false; btn.textContent = '从客户端导入';
  }
}

async function startB() {
  const btn = document.getElementById('btnB');
  btn.disabled = true; btn.textContent = '取码中…';
  try {
    const j = await api('/login/qr', { method: 'POST',
      headers: {'content-type':'application/json'}, body: '{}' });
    document.getElementById('qrBox').style.display = 'block';
    document.getElementById('outB').textContent = `[${j.status}] ${j.message}`;
    if (j.qrcode_png) document.getElementById('qrImg').src = j.qrcode_png;
  } catch (e) {
    document.getElementById('qrBox').style.display = 'block';
    document.getElementById('outB').textContent = '请求失败：' + e;
  }
  btn.disabled = false; btn.textContent = '重新取码';
}
</script>
</body></html>
"""
