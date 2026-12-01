# -*- coding: utf-8 -*-
"""Playwright 扫码登录：不依赖桌面客户端的自持授权路径。

## 原理（对应 workbuddy2api 的「浏览器内 OAuth」）

豆包网页版（www.doubao.com）的登录面板里，二维码的取码、轮询、签名
全部由豆包自己的前端 JS（passport SDK）完成——这正是纯 HTTP 做不到的
（check_qrconnect 需要 SDK 内部签名，实测 2035）。

Playwright 在这里只当**承载页面的浏览器**：
  1. headless Chromium 打开豆包 → 点「登录」→ 切二维码登录
  2. 截二维码元素 → 给面板显示
  3. 用户手机（抖音/豆包 App）扫码确认 —— 页面自己轮询、自己写 Cookie
  4. 登录成功后从 browser context 导出 doubao.com 域全部 Cookie
  5. 落盘 accounts.json —— 之后网关自持凭据运行，浏览器即销毁

桌面客户端全程不参与。得到的 Cookie 是 doubao.com 域的网页会话，
与客户端 CDP 采集的 Cookie 同域同形（客户端内嵌 Web 引擎，Cookie 共享），
网关侧零改动即可使用。

device_id 策略：网页登录后从 localStorage `client_device_info` /
`__msuuid__` 取，取不到则生成一个稳定随机 ID（19 位数字，与客户端
device_id 同形）并随凭据一起落盘——后续所有请求都用它，保持一致性。
"""
from __future__ import annotations

import json
import random
import threading
import time
from pathlib import Path
from typing import Any

BASE = "https://www.doubao.com"


def _gen_device_id() -> str:
    """与客户端 device_id 同形的 19 位数字 ID。"""
    return "".join([str(random.randint(1, 9))] + [str(random.randint(0, 9)) for _ in range(18)])


class PlaywrightQRLogin:
    """一次扫码登录会话（在独立线程里跑 Playwright）。"""

    def __init__(self, on_success=None, headless: bool = True):
        self.on_success = on_success
        self.headless = headless
        self.status = "pending"       # pending | qr_ready | scanned | success | failed
        self.message = "初始化浏览器…"
        self.qrcode_png = ""          # data:image/png;base64,...
        self.cookies: dict[str, str] = {}
        self.device_id = ""
        self.web_id = ""
        self.error = ""
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # -------------------------------------------------- 对外接口

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="doubao-qr-playwright")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def snapshot(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "message": self.message,
            "qrcode_png": self.qrcode_png,
            "cookies": len(self.cookies),
            "device_id": self.device_id,
            "error": self.error,
        }

    # -------------------------------------------------- 主体

    def _set(self, status: str, message: str) -> None:
        self.status = status
        self.message = message

    def _run(self) -> None:
        try:
            self._run_inner()
        except Exception as e:
            self._set("failed", f"异常：{e}")
            self.error = str(e)

    def _run_inner(self) -> None:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=self.headless)
            ctx = browser.new_context(
                user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                            "AppleWebKit/537.36 (KHTML, like Gecko) "
                            "Chrome/147.0.0.0 Safari/537.36"),
                viewport={"width": 1280, "height": 800},
                locale="zh-CN",
            )
            page = ctx.new_page()
            try:
                self._set("pending", "打开豆包网页…")
                page.goto(BASE, timeout=45000, wait_until="domcontentloaded")
                page.wait_for_timeout(3000)

                # 1) 点登录入口
                self._set("pending", "打开登录面板…")
                clicked = False
                for sel in ("text=登录", "[class*=login]", "button:has-text('登录')"):
                    try:
                        loc = page.locator(sel).first
                        if loc.count() and loc.is_visible():
                            loc.click(timeout=4000)
                            clicked = True
                            break
                    except Exception:
                        continue
                if not clicked:
                    # 有的形态未登录直接跳登录页
                    if "/login" not in page.url:
                        page.goto(BASE + "/login", timeout=30000)
                page.wait_for_timeout(2500)

                # 2) 找二维码元素并截图
                self._set("qr_ready", "等待扫码…")
                qr_png = self._capture_qr(page)
                if qr_png:
                    self.qrcode_png = "data:image/png;base64," + qr_png

                # 3) 轮询登录成功（cookie 出现 sessionid / url 变化）
                self._set("scanned" if False else "qr_ready",
                          "等待扫码确认（抖音/豆包 App）…")
                deadline = time.time() + 300   # 二维码一般 3-5 分钟有效
                logged = False
                while time.time() < deadline and not self._stop.is_set():
                    try:
                        cookies = ctx.cookies(BASE)
                        names = {c["name"] for c in cookies}
                        if "sessionid" in names or "sessionid_ss" in names:
                            logged = True
                            break
                    except Exception:
                        pass
                    # 未取到码时重试截取（面板可能刚打开）
                    if not self.qrcode_png:
                        qr_png = self._capture_qr(page)
                        if qr_png:
                            self.qrcode_png = "data:image/png;base64," + qr_png
                    time.sleep(2)

                if self._stop.is_set():
                    self._set("failed", "已取消")
                    return
                if not logged:
                    self._set("failed", "超时：300 秒内未完成扫码登录")
                    return

                # 4) 导出 Cookie + 设备标识
                self._set("pending", "登录成功，导出凭据…")
                cookies = ctx.cookies(BASE)
                for c in cookies:
                    if "doubao" in c.get("domain", "") and c.get("value"):
                        self.cookies[c["name"]] = c["value"]

                # device_id / web_id：优先页面 localStorage，退路生成
                try:
                    info = page.evaluate(
                        "(() => localStorage.getItem('client_device_info'))()")
                    if info:
                        self.device_id = str(json.loads(info).get("deviceId") or "")
                except Exception:
                    pass
                try:
                    w = page.evaluate(
                        "(() => localStorage.getItem('samantha_web_web_id'))()")
                    if w:
                        self.web_id = str(json.loads(w).get("web_id") or "")
                except Exception:
                    pass
                if not self.device_id:
                    self.device_id = _gen_device_id()

                self._set("success",
                          f"登录成功：device_id={self.device_id}，"
                          f"{len(self.cookies)} 个 Cookie")

                # 回调落盘
                if self.on_success is not None:
                    from .protocol import Identity
                    ident = Identity(cookies=dict(self.cookies),
                                     device_id=self.device_id,
                                     web_id=self.web_id)
                    try:
                        self.on_success(ident)
                    except Exception as e:
                        self.message += f"（落盘异常：{e}）"
            finally:
                try:
                    browser.close()
                except Exception:
                    pass

    # -------------------------------------------------- 二维码截取

    def _capture_qr(self, page) -> str:
        """从登录面板截二维码：优先元素截图，退路整页截图。"""
        import base64
        # 常见二维码形态：img[data:image/png] / canvas / iframe 内
        try:
            for img in page.locator("img").all():
                src = img.get_attribute("src") or ""
                if src.startswith("data:image"):
                    return src.split(",", 1)[1]
        except Exception:
            pass
        # iframe（passport 面板常嵌 iframe）
        try:
            for fr in page.frames:
                try:
                    for img in fr.locator("img").all():
                        src = img.get_attribute("src") or ""
                        if src.startswith("data:image"):
                            return src.split(",", 1)[1]
                except Exception:
                    continue
        except Exception:
            pass
        # 退路：整页截图（面板显示整页也能扫）
        try:
            shot = page.screenshot(type="png")
            return base64.b64encode(shot).decode()
        except Exception:
            return ""
