# -*- coding: utf-8 -*-
"""OpenAI / Anthropic 三协议兼容 HTTP 服务（纯标准库，零 Web 框架依赖）。

端点：
  GET  /health
  GET  /v1/models
  POST /v1/chat/completions        OpenAI Chat Completions
  POST /v1/responses               OpenAI Responses（Codex 直连）
  POST /v1/messages                Anthropic Messages（Claude Code 直连）
  POST /v1/messages/count_tokens   Anthropic token 估算
  GET  /admin/status               号池 + 配置
  GET  /admin/logs                 最近请求
  POST /admin/checkin              手动签到
  GET  /admin/checkin              签到状态
  POST /admin/accounts/refresh     从客户端重新采集凭据
  POST /admin/accounts             手动注入账号
  DELETE /admin/accounts?name=     移除账号
  POST /admin/limits/reset         清冷却

三个端点共用同一条 chat 管道（选号 / 粘性 / 熔断 / 节流 / 用量全部继承），
差别只在入站解析与出站翻译（见 adapters.py）。
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from . import adapters as A
from .checkin import (
    DEFAULT_SCENE, CheckinScheduler, CheckinClient, load_state, record_result,
)
from .client import Account, DoubaoError
from .config import CONFIG_FILE, CFG, HOT_KEYS, clamp_effort
from .ephemeral import EphemeralCleaner, PromptConfig, build_text
from .identity import collect, load as load_identity, save as save_identity
from .login import LOGIN_HTML, LoginManager
from .pool import Pool
from .models import CATALOG
from .protocol import canonical

# 运行时配置：config.py 加载（env 缺省 + data/config.json 覆盖）。
# 这些是**可变全局**——面板改配置后由 CFG.apply() 热写回，立即生效。
CFG.load()
API_KEY = str(CFG.get("api_key") or "")
HOST = os.environ.get("DOUBAO_HOST", str(CFG.get("host") or "127.0.0.1"))
PORT = int(os.environ.get("DOUBAO_PORT", CFG.get("port") or 7866))
DEFAULT_MODEL = str(CFG.get("default_model") or "")

PROMPT_MODE = str(CFG.get("prompt_mode") or "passthrough")
PROMPT_FILE = str(CFG.get("prompt_file") or "")
EPHEMERAL = bool(CFG.get("ephemeral", True))

CHECKIN_ENABLED = bool(CFG.get("checkin_enabled", True))
CHECKIN_HOURS = list(CFG.get("checkin_hours") or [9])
CHECKIN_SCENE = str(CFG.get("checkin_scene") or DEFAULT_SCENE)

ADMIN_LOOPBACK_ONLY = bool(CFG.get("admin_loopback_only", True))
VERIFY_MAX_RETRIES = int(CFG.get("verify_max_retries", 6))

STARTED = time.time()
REQUEST_LOG: list[dict[str, Any]] = []
LOG_LOCK = threading.Lock()

PROMPT_CFG = PromptConfig(mode=PROMPT_MODE, custom_file=PROMPT_FILE)

# 网页登录：进程级单例
LOGIN_MGR = LoginManager()


def log_request(entry: dict[str, Any]) -> None:
    with LOG_LOCK:
        REQUEST_LOG.append(entry)
        if len(REQUEST_LOG) > 200:
            del REQUEST_LOG[: len(REQUEST_LOG) - 200]


def resolve_effort(model: str, body: dict[str, Any]) -> str:
    """把三协议的推理入参收敛成豆包的 reasoning_effort（"0"-"5"）。

    优先级（高到低）：
      1. body 显式参数 —— OpenAI `reasoning_effort`（"0"-"5" 数字串或
         minimal/low/medium/high 文本档）、Anthropic `thinking.effort`
      2. 模型名后缀 —— `-think`→5、`-expert`→4
      3. 面板配置的 `default_reasoning_effort`（默认 0=快速）
    """
    from .protocol import clamp_effort_str
    from .config import clamp_effort as _clamp

    v = body.get("reasoning_effort")
    if v is not None:
        return clamp_effort_str(v, "0")
    th = body.get("thinking")
    if isinstance(th, dict) and th.get("effort") is not None:
        return clamp_effort_str(th["effort"], "5")
    m = (model or "").lower()
    if "-expert" in m:
        return "4"
    if "-think" in m or m.endswith("-reason"):
        return "5"
    return str(_clamp(CFG.get("default_reasoning_effort", 0)))


# ---------------------------------------------------------------- Handler


# 下游 SSE 心跳间隔：上游静默超过该秒数就给客户端发一行 `: ping` 注释帧。
# 为什么必须有（参考 yyydsz/doubao2api 的 heartbeat_seconds）：
#   工作模式首字可能十几秒，中间层（nginx / Clash / 移动网络）会把「长时间无数据」
#   判成超时直接掐链，客户端表现就是「一直不动」。注释帧不影响任何 SSE 解析器。
STREAM_PING_INTERVAL = 15.0


def with_heartbeat(gen, ping):
    """把生成器包一层：超时无产出时调用 ping()，其余原样透传。"""
    import queue
    import threading

    q: queue.Queue = queue.Queue(maxsize=1024)
    _END = object()

    def work() -> None:
        try:
            for item in gen:
                q.put(item)
        except BaseException as e:  # noqa: BLE001 - 原样抛回主线程
            q.put(e)
        finally:
            q.put(_END)

    threading.Thread(target=work, daemon=True, name="doubao-stream").start()
    while True:
        try:
            item = q.get(timeout=STREAM_PING_INTERVAL)
        except queue.Empty:
            try:
                ping()
            except Exception:
                return
            continue
        if item is _END:
            return
        if isinstance(item, BaseException):
            raise item
        yield item


class Handler(BaseHTTPRequestHandler):
    server_version = "doubao-gw/2.0"
    protocol_version = "HTTP/1.1"

    # -------------------------------------------------- 工具

    def _json(self, obj: Any, status: int = 200) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(raw)

    def _err_openai(self, msg: str, status: int = 400,
                    code: str = "invalid_request_error") -> None:
        self._json({"error": {"message": msg, "type": code, "code": code}}, status)

    def _err_anthropic(self, msg: str, status: int = 400,
                       err_type: str = "invalid_request_error") -> None:
        self._json(A.anthropic_error(msg, err_type), status)

    def _body(self) -> dict[str, Any]:
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            return {}

    def _auth_ok(self) -> bool:
        if not API_KEY:
            return True
        h = self.headers.get("Authorization") or ""
        token = h[7:].strip() if h.lower().startswith("bearer ") else ""
        # Anthropic SDK 标准走 x-api-key
        if not token:
            token = (self.headers.get("x-api-key") or "").strip()
        # 浏览器直开面板：地址栏没法带 Authorization 头，支持三种等价入口
        #   ?key=xxx  /  cookie: dgw_key=xxx  /  面板内 JS 存的 cookie
        if not token:
            q = parse_qs(urlparse(self.path).query)
            token = (q.get("key") or q.get("api_key") or [""])[0].strip()
        if not token:
            ck = self.headers.get("Cookie") or ""
            for part in ck.split(";"):
                k, _, v = part.strip().partition("=")
                if k == "dgw_key":
                    token = v.strip()
                    break
        if API_KEY == "any":
            return bool(token)
        return token == API_KEY

    def _is_loopback(self) -> bool:
        return self.client_address[0] in ("127.0.0.1", "::1", "localhost")

    def _wants_anthropic(self) -> bool:
        """双协议共享端点（/v1/models）按 anthropic-version 头切形状。"""
        return bool(self.headers.get("anthropic-version"))

    def log_message(self, fmt: str, *args) -> None:
        sys.stderr.write(f"[{time.strftime('%H:%M:%S')}] {self.address_string()} {fmt % args}\n")

    # -------------------------------------------------- 路由

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers",
                         "authorization, x-api-key, anthropic-version, content-type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        u = urlparse(self.path)
        p = u.path.rstrip("/") or "/"

        if p in ("/health", "/healthz"):
            pool = self.server.pool  # type: ignore[attr-defined]
            return self._json({
                "status": "ok",
                "uptime": int(time.time() - STARTED),
                "accounts": len(pool),
                "models": len(CATALOG),
                "prompt_mode": PROMPT_CFG.mode,
                "ephemeral": EPHEMERAL,
                "checkin": CHECKIN_ENABLED,
                "port": PORT,
                "default_effort": int(CFG.get("default_reasoning_effort", 0)),
            })

        if p == "/v1/models":
            if not self._auth_ok():
                if self._wants_anthropic():
                    return self._err_anthropic("invalid api key", 401, "authentication_error")
                return self._err_openai("invalid api key", 401, "authentication_error")
            return self._models()

        if p == "/panel" or p == "/panel/":
            if not self._auth_ok():
                return self._json({"auth_required": True, "authenticated": False})
            # 用 ?key= 进来过就种 cookie：后续面板内跳转与刷新不用再带 key
            q = parse_qs(urlparse(self.path).query)
            return self._panel_page(bool(q.get("key") or q.get("api_key")))

        if p == "/admin/settings":
            if not self._auth_ok():
                return self._err_openai("invalid api key", 401, "authentication_error")
            return self._settings_get()
        if p == "/admin/stats":
            if not self._auth_ok():
                return self._err_openai("invalid api key", 401, "authentication_error")
            return self._stats()

        if p == "/login":
            return self._login_page()
        if p == "/login/status":
            return self._login_status()

        if p == "/admin/status":
            return self._admin_status()
        if p == "/admin/logs":
            return self._admin_logs()
        if p == "/admin/checkin":
            return self._admin_checkin_status()

        if p == "/":
            return self._json({"service": "doubao-gw", "version": "2.0",
                               "endpoints": [
                                   "/health", "/v1/models",
                                   "/v1/chat/completions", "/v1/responses",
                                   "/v1/messages", "/v1/messages/count_tokens",
                                   "/login",
                                   "/admin/status", "/admin/logs",
                                   "/admin/checkin",
                               ]})
        return self._err_openai("not found", 404, "not_found")

    def do_POST(self) -> None:
        u = urlparse(self.path)
        p = u.path.rstrip("/")

        if p == "/v1/chat/completions":
            return self._handle_chat()
        if p == "/v1/responses":
            return self._handle_responses()
        if p == "/v1/messages":
            return self._handle_messages()
        if p == "/v1/messages/count_tokens":
            return self._handle_count_tokens()

        if p == "/admin/settings":
            if not self._auth_ok():
                return self._err_openai("invalid api key", 401, "authentication_error")
            return self._settings_post()

        if p == "/login/cdp":
            return self._login_cdp()
        if p == "/login/qr":
            return self._login_qr()

        if p == "/admin/checkin":
            return self._admin_checkin_run()
        if p == "/admin/models/refresh":
            return self._admin_models_refresh()
        if p == "/admin/accounts/refresh":
            return self._admin_refresh()
        if p == "/admin/accounts/import-disk":
            return self._admin_import_disk()
        if p == "/admin/accounts":
            return self._admin_add()
        if p == "/admin/accounts/disable":
            return self._admin_disable()
        if p == "/admin/limits/reset":
            return self._admin_reset_limits()
        return self._err_openai("not found", 404, "not_found")

    def do_DELETE(self) -> None:
        u = urlparse(self.path)
        if u.path.rstrip("/") == "/admin/accounts":
            if not self._admin_guard():
                return
            name = (parse_qs(u.query).get("name") or [""])[0]
            pool = self.server.pool  # type: ignore[attr-defined]
            ok = pool.remove(name)
            pool.save()
            return self._json({"removed": ok, "name": name})
        return self._err_openai("not found", 404, "not_found")

    # -------------------------------------------------- 模型

    def _models(self) -> None:
        """返回客户端工作模式里真实可选的模型（动态发现，与客户端一致）。"""
        if self._wants_anthropic():
            data = [{
                "id": e.name, "type": "model", "display_name": e.name,
                "created_at": 0,
            } for e in CATALOG.entries]
            return self._json({
                "data": data, "has_more": False,
                "first_id": data[0]["id"] if data else None,
                "last_id": data[-1]["id"] if data else None,
            })
        data = CATALOG.public_list()
        # 思考模式别名（同一模型，只是 reasoning_effort 不同）
        for e in CATALOG.entries:
            data.append({
                "id": e.name + "-think", "object": "model", "created": 0,
                "owned_by": "doubao", "context_length": e.window,
                "display_name": e.name + " (深度思考)",
                "slug": e.slug + "-think", "memory_profile": e.memory_profile,
                "tags": e.tags,
            })
        return self._json({
            "object": "list",
            "data": data,
            "catalog": {"source": CATALOG.source, "count": len(CATALOG)},
        })

    # -------------------------------------------------- 管理

    # -------------------------------------------------- 网页登录

    def _login_page(self) -> None:
        raw = LOGIN_HTML.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _login_status(self) -> None:
        q = parse_qs(urlparse(self.path).query)
        sid = (q.get("id") or [""])[0]
        st = LOGIN_MGR.get(sid)
        if st is None:
            return self._err_openai("登录会话不存在或已过期", 404, "not_found")
        return self._json(st.to_public())

    def _login_cdp(self) -> None:
        """路径 A：从本机豆包客户端导入凭据。"""
        body = self._body()
        name = str(body.get("name") or "default")
        port = int(body.get("port") or 30813)

        pool = self.server.pool  # type: ignore[attr-defined]

        def on_success(acct_name: str, ident, state) -> None:
            from .protocol import Workspace
            old = pool.get(acct_name)
            pool.add(Account(name=acct_name, identity=ident,
                             workspace=old.workspace if old else Workspace()))
            save_identity(ident)
            pool.save()
            log_request({"t": int(time.time()), "proto": "login",
                         "model": "-", "status": "ok",
                         "account": acct_name, "chars": 0, "ms": 0,
                         "conv": f"cdp:{ident.device_id}"})

        LOGIN_MGR.on_success(on_success)
        st = LOGIN_MGR.start_cdp_import(name=name, port=port)
        return self._json(st.to_public())

    def _login_qr(self) -> None:
        """路径 B：取二维码（纯 HTTP 可取；扫码确认需浏览器 SDK）。"""
        st = LOGIN_MGR.start_qr()
        return self._json(st.to_public())

    # -------------------------------------------------- 面板

    def _panel_page(self, set_key_cookie: bool = False) -> None:
        import pathlib
        f = pathlib.Path(__file__).resolve().parent / "panel.html"
        raw = f.read_bytes() if f.exists() else             "<h1>panel.html 缺失</h1>".encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        if set_key_cookie:
            self.send_header("Set-Cookie",
                             f"dgw_key={API_KEY}; Path=/; Max-Age=2592000; SameSite=Lax")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _settings_get(self) -> None:
        v = CFG.values
        key = str(v.get("api_key") or "")
        masked = (key[:4] + "…" + "*" * 6) if key else ""
        return self._json({
            "config": {**v, "api_key": masked, "_api_key_set": bool(key)},
            "hot_keys": sorted(HOT_KEYS),
            "config_file": str(CONFIG_FILE),
            "loaded_from_file": CFG.loaded_from_file,
        })

    def _settings_post(self) -> None:
        """保存配置并热应用。host/port 只落盘，返回需重启提示。"""
        body = self._body()
        updates = body.get("updates") if isinstance(body.get("updates"), dict) else body
        if updates.get("api_key") == "__keep__":
            updates.pop("api_key", None)
        pool = self.server.pool  # type: ignore[attr-defined]
        sched = getattr(self.server, "scheduler", None)
        try:
            values, need_restart = CFG.save(updates)
        except (TypeError, ValueError) as e:
            return self._err_openai(f"配置非法: {e}", 400)
        CFG.apply(pool=pool, scheduler=sched)
        key = str(CFG.get("api_key") or "")
        masked = (key[:4] + "…" + "*" * 6) if key else ""
        return self._json({
            "ok": True,
            "applied_hot": [k for k in updates if k in HOT_KEYS and k not in need_restart],
            "need_restart": need_restart,
            "config": {**values, "api_key": masked, "_api_key_set": bool(key)},
        })

    def _stats(self) -> None:
        """请求日志聚合：总量 / 成功率 / 字符 / 延迟 / 按模型与账号分布。"""
        with LOG_LOCK:
            logs = list(REQUEST_LOG)
        now = time.time()
        total = len(logs)
        ok = sum(1 for x in logs if x.get("status") == "ok")
        errs = total - ok
        chars = sum(int(x.get("chars") or 0) for x in logs)
        think_chars = sum(int(x.get("think_chars") or 0) for x in logs)
        ms_list = [int(x.get("ms") or 0) for x in logs if x.get("status") == "ok"]
        avg_ms = sum(ms_list) // len(ms_list) if ms_list else 0
        by_model: dict[str, int] = {}
        by_account: dict[str, int] = {}
        by_proto: dict[str, int] = {}
        err_by_model: dict[str, int] = {}
        for x in logs:
            m = str(x.get("model") or "?")
            by_model[m] = by_model.get(m, 0) + 1
            if x.get("status") != "ok":
                err_by_model[m] = err_by_model.get(m, 0) + 1
            a = str(x.get("account") or "-")
            by_account[a] = by_account.get(a, 0) + 1
            pr = str(x.get("proto") or "?")
            by_proto[pr] = by_proto.get(pr, 0) + 1
        recent = sum(1 for x in logs if now - int(x.get("t") or 0) < 3600)
        return self._json({
            "window": "进程内存日志（最多 200 条）",
            "total": total, "ok": ok, "errors": errs,
            "success_rate": round(ok / total * 100, 1) if total else 0.0,
            "chars": chars, "think_chars": think_chars,
            "avg_ms": avg_ms, "recent_1h": recent,
            "by_model": by_model, "err_by_model": err_by_model,
            "by_account": by_account, "by_proto": by_proto,
        })

    def _admin_guard(self) -> bool:
        if ADMIN_LOOPBACK_ONLY and not self._is_loopback():
            self._err_openai("admin 仅允许回环访问", 403, "forbidden")
            return False
        return True

    def _admin_status(self) -> None:
        if not self._admin_guard():
            return
        pool = self.server.pool  # type: ignore[attr-defined]
        state = load_state()
        return self._json({
            "uptime": int(time.time() - STARTED),
            "pool": pool.status(),
            "config": {
                "prompt_mode": PROMPT_CFG.mode,
                "ephemeral": EPHEMERAL,
                "checkin_enabled": CHECKIN_ENABLED,
                "checkin_hours": CHECKIN_HOURS,
                "checkin_scene": CHECKIN_SCENE,
            },
            "checkin_state": state,
            "models": CATALOG.status(),
        })

    def _admin_logs(self) -> None:
        if not self._admin_guard():
            return
        with LOG_LOCK:
            logs = list(REQUEST_LOG[-100:])
        cleaner = getattr(self.server, "cleaner", None)  # type: ignore[attr-defined]
        return self._json({
            "logs": logs,
            "ephemeral": cleaner.log[-50:] if cleaner else [],
        })

    def _admin_checkin_status(self) -> None:
        if not self._admin_guard():
            return
        pool = self.server.pool  # type: ignore[attr-defined]
        out = []
        for acct in pool.accounts:
            try:
                c = CheckinClient(acct.identity)
                today = c.records_today()
                q = c.quota()
                out.append({
                    "account": acct.name,
                    "signed_today": bool(today),
                    "today_reward": sum(r.amount for r in today),
                    "today_time": today[0].when.strftime("%H:%M:%S") if today else "",
                    "subscription": q.subscription,
                    "incentive_used_percent": q.incentive_used_percent,
                })
            except Exception as e:
                out.append({"account": acct.name, "error": str(e)[:160]})
        return self._json({"accounts": out, "state": load_state()})

    def _admin_checkin_run(self) -> None:
        if not self._admin_guard():
            return
        body = self._body()
        pool = self.server.pool  # type: ignore[attr-defined]
        names = body.get("names") or None
        scene = body.get("scene") or CHECKIN_SCENE
        results = []
        for acct in pool.accounts:
            if names and acct.name not in names:
                continue
            try:
                c = CheckinClient(acct.identity)
                res = c.checkin(scene)
                res.account = acct.name
                record_result(res)
                results.append(res.to_dict())
            except Exception as e:
                results.append({"account": acct.name, "status": "failed",
                                "ok": False, "message": str(e)[:200]})
        ok = sum(1 for r in results if r.get("ok"))
        return self._json({"ok": ok == len(results) and bool(results),
                           "results": results})

    def _admin_refresh(self) -> None:
        if not self._admin_guard():
            return
        body = self._body()
        port = int(body.get("port") or 30813)
        name = body.get("name") or "default"
        pool = self.server.pool  # type: ignore[attr-defined]
        try:
            ident = collect(port)
        except Exception as e:
            return self._err_openai(f"采集失败: {e}", 502, "collect_error")
        old = pool.get(name)
        from .protocol import Workspace
        pool.add(Account(name=name, identity=ident,
                         workspace=old.workspace if old else Workspace()))
        save_identity(ident)
        pool.save()
        return self._json({"ok": True, "name": name,
                           "device_id": ident.device_id,
                           "cookies": len(ident.cookies)})

    def _admin_import_disk(self) -> None:
        """从**豆包客户端磁盘**直接解密 Cookie 导入（不需要客户端开着调试口）。

        仅 Windows 可用：依赖 DPAPI。容器里跑会给明确提示而不是 500。
        与 /admin/accounts/refresh（CDP 采集）互补：
          * CDP 采集要求客户端此刻开着
          * 磁盘解密只要客户端**曾经**登录过，之后可以完全关闭
        """
        if not self._admin_guard():
            return
        try:
            from .cookie_store import collect as collect_from_disk
        except Exception as e:
            return self._json({"ok": False, "error": f"cookie_store 不可用：{e}"})
        try:
            ident = collect_from_disk()
        except Exception as e:
            return self._json({
                "ok": False,
                "error": f"读取客户端 Cookie 失败：{e}",
                "hint": "依赖 Windows DPAPI，需在装有豆包客户端的机器上运行网关",
            })
        if ident is None or not ident.cookies:
            return self._json({"ok": False, "error": "没有解出任何 Cookie"})

        pool = self.server.pool  # type: ignore[attr-defined]
        name = (self._body() or {}).get("name") or "default"
        old = pool.get(name)
        from .protocol import Workspace
        pool.add(Account(name=name, identity=ident,
                         workspace=old.workspace if old else Workspace()))
        try:
            pool.save()
        except Exception:
            pass
        return self._json({
            "ok": True,
            "name": name,
            "cookies": len(ident.cookies),
            "device_id": ident.device_id,
            "sessionid": bool(ident.cookies.get("sessionid")),
            "note": "已从客户端磁盘导入，之后客户端可以完全关闭",
        })

    def _admin_add(self) -> None:
        if not self._admin_guard():
            return
        body = self._body()
        cookies = body.get("cookies") or {}
        device_id = str(body.get("device_id") or "")
        if isinstance(cookies, str):
            cookies = {k.strip(): v.strip()
                       for k, v in (p.split("=", 1) for p in cookies.split(";") if "=" in p)}
        if not cookies or not device_id:
            return self._err_openai("需要 cookies 与 device_id", 400)
        from .protocol import Identity
        pool = self.server.pool  # type: ignore[attr-defined]
        pool.add(Account(name=body.get("name") or "default",
                         identity=Identity(cookies=cookies, device_id=device_id,
                                           web_id=str(body.get("web_id") or ""))))
        pool.save()
        return self._json({"ok": True, "accounts": len(pool)})

    def _admin_disable(self) -> None:
        if not self._admin_guard():
            return
        body = self._body()
        pool = self.server.pool  # type: ignore[attr-defined]
        a = pool.get(body.get("name") or "")
        if not a:
            return self._err_openai("账号不存在", 404)
        a.disabled = bool(body.get("disabled", True))
        if not a.disabled:
            a.failures = 0
            a.cooldown_until = 0.0
            pool.reset_limits(a.name)
        pool.save()
        return self._json({"ok": True, "name": a.name, "disabled": a.disabled})

    def _admin_reset_limits(self) -> None:
        if not self._admin_guard():
            return
        body = self._body()
        pool = self.server.pool  # type: ignore[attr-defined]
        n = pool.reset_limits(body.get("name") or "")
        return self._json({"ok": True, "reset": n, "pool": pool.status()})

    def _admin_models_refresh(self) -> None:
        """从豆包客户端重新发现工作模式模型目录（与客户端保持一致）。"""
        if not self._admin_guard():
            return
        body = self._body()
        port = int(body.get("port") or 30813)
        ok, msg = CATALOG.refresh(port)
        return self._json({
            "ok": ok,
            "message": msg,
            "catalog": CATALOG.status(),
        }, 200 if ok else 502)

    # -------------------------------------------------- 三协议入口

    def _check_ready(self, anthropic: bool = False) -> bool:
        if not self._auth_ok():
            if anthropic:
                self._err_anthropic("invalid api key", 401, "authentication_error")
            else:
                self._err_openai("invalid api key", 401, "authentication_error")
            return False
        pool = self.server.pool  # type: ignore[attr-defined]
        if len(pool) == 0:
            msg = ("号池为空：请先运行 `python -m doubao_gw.identity --save` 采集凭据")
            if anthropic:
                self._err_anthropic(msg, 503, "overloaded_error")
            else:
                self._err_openai(msg, 503, "no_account")
            return False
        return True

    def _handle_chat(self) -> None:
        if not self._check_ready():
            return
        body = self._body()
        req = A.parse_openai_chat(body)
        if not (req.text or "").strip() and not req.history:
            return self._err_openai("messages 不能为空")
        return self._run(req, "openai-chat", body)

    def _handle_responses(self) -> None:
        if not self._check_ready():
            return
        body = self._body()
        req = A.parse_openai_responses(body)
        if not (req.text or "").strip() and not req.history:
            return self._err_openai("input 不能为空")
        return self._run(req, "openai-responses", body)

    def _handle_messages(self) -> None:
        if not self._check_ready(anthropic=True):
            return
        body = self._body()
        req = A.parse_anthropic(body)
        if not (req.text or "").strip() and not req.history:
            return self._err_anthropic("messages 不能为空")
        if not req.max_tokens:
            # Anthropic 协议 max_tokens 必填；缺省给个合理值
            req.max_tokens = 4096
        return self._run(req, "anthropic", body)

    def _handle_count_tokens(self) -> None:
        if not self._auth_ok():
            return self._err_anthropic("invalid api key", 401, "authentication_error")
        body = self._body()
        req = A.parse_anthropic(body)
        text = (req.system or "") + (req.text or "") + "".join(
            h.get("content", "") for h in req.history)
        return self._json({"input_tokens": max(1, int(len(text) / 1.7))})

    # -------------------------------------------------- 统一管道

    def _run(self, req: A.ChatRequest, proto: str, body: dict[str, Any]) -> None:
        pool = self.server.pool  # type: ignore[attr-defined]
        anthropic = proto == "anthropic"

        model_req = req.model or DEFAULT_MODEL
        model = canonical(model_req.replace("-think", "").replace("-expert", ""))
        req.effort = resolve_effort(model_req, body)

        # system 透传 + 历史压缩
        text = build_text(req, PROMPT_CFG, EPHEMERAL)
        if not text.strip():
            if anthropic:
                return self._err_anthropic("输入为空")
            return self._err_openai("输入为空")

        conv_in = "" if EPHEMERAL else req.conversation_id
        t0 = time.time()

        try:
            # 单账号最需要：冷却时等一会儿而不是立刻 503
            acct = pool.pick_wait(req.conversation_id,
                                  max_wait=float(CFG.get('cooldown_max_wait', 60)))
            client = pool.client(acct)
        except DoubaoError as e:
            if anthropic:
                return self._err_anthropic(str(e), 503, "overloaded_error")
            return self._err_openai(str(e), 503, "no_account")

        cid = A.new_id("chatcmpl-")
        if anthropic:
            cid = A.new_id("msg_")
        elif proto == "openai-responses":
            cid = A.new_id("resp_")

        if req.stream:
            return self._stream(req, proto, cid, model, text, conv_in,
                                acct, client, t0)
        return self._once(req, proto, cid, model, text, conv_in, acct, client, t0)

    def _err_for(self, proto: str, msg: str, kind: str) -> None:
        anthropic = proto == "anthropic"
        if kind == "verify":
            status, code = 429, "verification_required"
            msg = (f"{msg} | 风控临时拦截，稍后重试即可（不影响账号）；"
                   "也可先跑 python -m doubao_gw.checkin status 确认账号正常")
        elif kind == "auth":
            status, code = 401, "account_auth_failed"
        elif kind == "invalid_param":
            status, code = 400, "invalid_request_error"
        else:
            status, code = 502, "upstream_error"
        if anthropic:
            et = {"verify": "rate_limit_error", "auth": "authentication_error",
                  "invalid_param": "invalid_request_error"}.get(kind, "api_error")
            return self._err_anthropic(msg, status, et)
        return self._err_openai(msg, status, code)

    def _once(self, req, proto, cid, model, text, conv_in, acct, client, t0) -> None:
        pool = self.server.pool  # type: ignore[attr-defined]
        pool.wait_slot(acct)
        try:
            content, think, conv, _sec = client.chat_once(
                text, model, conversation_id=conv_in,
                effort=req.effort, history=None)
        except DoubaoError as e:
            kind = pool.note_failure(acct, str(e))
            log_request({"t": int(time.time()), "proto": proto, "model": model,
                         "status": "error", "err": str(e)[:200], "kind": kind,
                         "ms": int((time.time() - t0) * 1000)})
            return self._err_for(proto, str(e), kind)

        pool.note_success(acct)
        if not EPHEMERAL:
            pool.bind(conv, acct.name)
        self._cleanup(acct, conv)

        usage = A.estimate_usage(text, content)
        log_request({"t": int(time.time()), "proto": proto, "model": model,
                     "status": "ok", "chars": len(content),
                     "ms": int((time.time() - t0) * 1000),
                     "account": acct.name, "conv": conv,
                     "ephemeral": EPHEMERAL})

        if proto == "anthropic":
            return self._json(A.anthropic_response(cid, model, content, think, usage))
        if proto == "openai-responses":
            return self._json(A.responses_response(cid, model, content, think, usage))
        return self._json(A.openai_response(cid, model, content, think, conv, usage))

    def _stream(self, req, proto, cid, model, text, conv_in, acct, client, t0) -> None:
        pool = self.server.pool  # type: ignore[attr-defined]
        pool.wait_slot(acct)

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()

        def raw(b: bytes) -> None:
            self.wfile.write(b)
            self.wfile.flush()

        conv = conv_in
        chars = think_chars = 0
        err = ""
        err_kind = ""
        text_buf: list[str] = []
        think_buf: list[str] = []
        item_id = f"msg_{cid[-12:]}"
        rs_id = f"rs_{cid[-12:]}"
        # Anthropic 需要显式管理 content block index
        a_idx = -1
        a_think_open = False
        a_text_open = False

        try:
            if proto == "openai-chat":
                raw(A.openai_chunk(cid, model, {"role": "assistant", "content": ""}))
            elif proto == "openai-responses":
                raw(A.responses_created(cid, model))
            else:
                raw(A.anthropic_message_start(cid, model,
                                              max(1, int(len(text) / 1.7))))

            for chunk in with_heartbeat(
                client.stream(text, model, conversation_id=conv_in,
                              effort=req.effort, history=None),
                lambda: raw(b": ping\n\n"),
            ):
                if chunk.kind == "conv" and chunk.conversation_id:
                    conv = chunk.conversation_id
                    if not EPHEMERAL:
                        pool.bind(conv, acct.name)
                    if proto == "openai-chat":
                        raw(A.openai_chunk(cid, model, {"conversation_id": conv}))

                elif chunk.kind == "thinking" and chunk.text:
                    think_chars += len(chunk.text)
                    think_buf.append(chunk.text)
                    if proto == "openai-chat":
                        raw(A.openai_chunk(cid, model,
                                           {"reasoning_content": chunk.text}))
                    elif proto == "openai-responses":
                        raw(A.responses_reasoning_delta(rs_id, chunk.text))
                    else:
                        if not a_think_open:
                            a_idx += 1
                            raw(A.anthropic_block_start(a_idx, "thinking"))
                            a_think_open = True
                        raw(A.anthropic_block_delta(a_idx, chunk.text, "thinking"))

                elif chunk.kind == "text" and chunk.text:
                    chars += len(chunk.text)
                    text_buf.append(chunk.text)
                    if proto == "openai-chat":
                        raw(A.openai_chunk(cid, model, {"content": chunk.text}))
                    elif proto == "openai-responses":
                        raw(A.responses_delta(cid, model, chunk.text, item_id))
                    else:
                        if not a_text_open:
                            if a_think_open:
                                raw(A.anthropic_block_stop(a_idx))
                                a_think_open = False
                            a_idx += 1
                            raw(A.anthropic_block_start(a_idx, "text"))
                            a_text_open = True
                        raw(A.anthropic_block_delta(a_idx, chunk.text))

                elif chunk.kind == "error":
                    err = chunk.error
                    err_kind = "verify" if "710022004" in err else "upstream"
                    if proto == "anthropic":
                        raw(A.anthropic_sse_error(err, "rate_limit_error"
                                                  if err_kind == "verify" else "api_error"))
                    elif proto == "openai-responses":
                        raw(b"data: " + json.dumps(
                            {"type": "response.failed",
                             "response": {"id": cid, "status": "failed",
                                          "error": {"code": err_kind,
                                                    "message": err}}},
                            ensure_ascii=False).encode() + b"\n\n")
                    else:
                        raw(b"data: " + json.dumps(
                            {"error": {"message": err, "type": err_kind}},
                            ensure_ascii=False).encode() + b"\n\n")

            # 收尾
            full = "".join(text_buf)
            usage = A.estimate_usage(text, full)

            if proto == "anthropic":
                if a_think_open:
                    raw(A.anthropic_block_stop(a_idx))
                if a_text_open:
                    raw(A.anthropic_block_stop(a_idx))
                elif a_idx < 0:
                    # 一帧正文都没出：补一个空 text block，避免客户端解析失败
                    raw(A.anthropic_block_start(0, "text"))
                    raw(A.anthropic_block_stop(0))
                raw(A.anthropic_message_delta(usage["completion_tokens"]))
                raw(A.anthropic_message_stop())
            elif proto == "openai-responses":
                raw(A.responses_completed(cid, model, full,
                                          "".join(think_buf), usage))
                raw(b"data: [DONE]\n\n")
            else:
                raw(A.openai_chunk(cid, model, {}, finish="stop"))
                raw(b"data: [DONE]\n\n")

        except (BrokenPipeError, ConnectionResetError):
            err, err_kind = "client disconnected", "client"
        except DoubaoError as e:
            err = str(e)
            err_kind = "verify" if "710022004" in err else "upstream"
            try:
                if proto == "anthropic":
                    raw(A.anthropic_sse_error(err))
                else:
                    raw(b"data: " + json.dumps(
                        {"error": {"message": err, "type": err_kind}},
                        ensure_ascii=False).encode() + b"\n\n")
                    raw(b"data: [DONE]\n\n")
            except Exception:
                pass
        except Exception as e:
            err, err_kind = f"{type(e).__name__}: {e}", "internal"
        finally:
            if err and err_kind != "client":
                pool.note_failure(acct, err)
            elif not err:
                pool.note_success(acct)
            self._cleanup(acct, conv)
            log_request({"t": int(time.time()), "proto": proto, "model": model,
                         "status": "error" if err else "ok",
                         "chars": chars, "think_chars": think_chars,
                         "ms": int((time.time() - t0) * 1000),
                         "account": acct.name, "conv": conv,
                         "ephemeral": EPHEMERAL, "err": err[:200]})

    def _cleanup(self, acct, conv: str) -> None:
        """临时会话：用完删除豆包侧会话。"""
        if not EPHEMERAL or not conv:
            return
        cleaner: EphemeralCleaner | None = getattr(self.server, "cleaner", None)  # type: ignore
        if cleaner is None:
            return
        try:
            cleaner._sess = lambda: self.server.pool.client(acct).sess  # type: ignore
            cleaner.delete(conv)
        except Exception:
            pass


# ---------------------------------------------------------------- 启动


def build_server(host: str = HOST, port: int = PORT,
                 pool: Pool | None = None) -> ThreadingHTTPServer:
    if pool is None:
        pool = Pool.load()
        if len(pool) == 0:
            ident = load_identity()
            if ident is not None:
                pool.add(Account(name="default", identity=ident))
    srv = ThreadingHTTPServer((host, port), Handler)
    srv.pool = pool  # type: ignore[attr-defined]
    srv.cleaner = EphemeralCleaner(lambda: None, enabled=EPHEMERAL)  # type: ignore
    srv.daemon_threads = True
    return srv


def main(argv: list[str] | None = None) -> int:
    argv = argv or sys.argv[1:]
    host, port = HOST, PORT
    if "--host" in argv:
        host = argv[argv.index("--host") + 1]
    if "--port" in argv:
        port = int(argv[argv.index("--port") + 1])

    pool = Pool.load()
    if len(pool) == 0:
        print("[*] 号池为空，尝试从豆包客户端采集凭据…")
        try:
            ident = collect()
            pool.add(Account(name="default", identity=ident))
            save_identity(ident)
            pool.save()
            print(f"[+] 采集成功 device_id={ident.device_id} cookies={len(ident.cookies)}")
        except Exception as e:
            print(f"[!] 自动采集失败: {e}")
            print("[!] 服务会启动，但对话端点返回 503")

    srv = build_server(host, port, pool)

    # 签到调度
    if CHECKIN_ENABLED:
        sched = CheckinScheduler(pool, hours=CHECKIN_HOURS, scene=CHECKIN_SCENE)
        sched.start()
        srv.scheduler = sched  # type: ignore[attr-defined]

    print(f"[+] doubao-gw 监听 http://{host}:{port}")
    print(f"    端点    : /v1/chat/completions · /v1/responses · /v1/messages")
    print(f"    模型    : {len(CATALOG)} 个（{CATALOG.source}）")
    for _e in CATALOG.entries:
        print(f"      - {_e.name:<22} key={_e.key}  {_e.window//1000}k")
    print(f"    提示词  : {PROMPT_CFG.mode}")
    print(f"    临时会话: {'开启（客户端不留对话）' if EPHEMERAL else '关闭（服务端保上下文）'}")
    print(f"    签到    : {'每天 ' + ','.join(map(str, CHECKIN_HOURS)) + ' 点' if CHECKIN_ENABLED else '未启用'}")
    print(f"    认证    : {'开启 (Bearer / x-api-key)' if API_KEY else '关闭'}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n[*] 退出")
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
