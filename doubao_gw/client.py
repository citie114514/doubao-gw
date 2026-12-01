# -*- coding: utf-8 -*-
"""豆包工作模式逆向网关 —— HTTP 客户端层。

直连 https://www.doubao.com/chat/completion。
实测结论：不需要 a_bogus / X-Bogus / msToken，纯 Cookie 即可（见 docs/PROTOCOL.md）。
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Iterator

import requests

from .protocol import (
    BASE, CHAT_PATH, Chunk, Identity, StreamState, Workspace,
    build_payload, canonical, parse_sse,
)

RETRYABLE = (429, 500, 502, 503, 504)

# 风控临时拦截的重试策略。实测依据：豆包客户端收到 710022004 后**立即重发**，
# 第二条请求即 200 正常出字；多次实测中隔几秒再发也恢复。所以这里做**持久重试**：
# 次数给足、间隔递增，宁可多等几秒也不把瞬时拦截报成永久失败。
VERIFY_RETRY_DELAYS = (0.8, 1.5, 3.0, 5.0, 8.0, 12.0)
VERIFY_MAX_RETRIES = len(VERIFY_RETRY_DELAYS)
# 输入字符预算：豆包单请求输入有硬上限（10 万字符实测可用、24 万实测必炸），
# 超限报 710020202 invalid param。首请求按预算截断；上游仍报 710020202
# 时按 0.6 递减预算重发（最多 2 次）。
INPUT_CHAR_BUDGET = 180_000


@dataclass
class Account:
    """一个豆包账号（一套 Cookie + 设备标识）。"""
    name: str
    identity: Identity
    workspace: Workspace = field(default_factory=Workspace)
    disabled: bool = False
    failures: int = 0
    last_error: str = ""
    last_used: float = 0.0
    cooldown_until: float = 0.0

    def session(self) -> requests.Session:
        s = requests.Session()
        for k, v in self.identity.cookies.items():
            s.cookies.set(k, v, domain=".doubao.com")
        s.headers.update(self.identity.headers())
        return s

    def available(self) -> bool:
        return not self.disabled and time.time() >= self.cooldown_until


class DoubaoError(RuntimeError):
    def __init__(self, message: str, *, code: str = "", status: int = 0):
        super().__init__(message)
        self.code = code
        self.status = status


class DoubaoClient:
    """单个账号的会话客户端（持有 requests.Session 复用连接）。"""

    def __init__(self, account: Account, timeout: float = 180.0):
        self.account = account
        self.timeout = timeout
        self._sess: requests.Session | None = None

    @property
    def sess(self) -> requests.Session:
        if self._sess is None:
            self._sess = self.account.session()
        return self._sess

    def reset(self) -> None:
        if self._sess is not None:
            try:
                self._sess.close()
            except Exception:
                pass
        self._sess = None

    def url(self) -> str:
        q = self.account.identity.query()
        return f"{BASE}{CHAT_PATH}?" + "&".join(f"{k}={v}" for k, v in q.items())

    # ------------------------------------------------------------ 流式

    def stream(
        self,
        text: str,
        model: str = "",
        *,
        conversation_id: str = "",
        local_conversation_id: str | None = None,
        effort: int | str = 0,
        history: list[dict[str, str]] | None = None,
        retry_verify: bool = True,
    ) -> Iterator[Chunk]:
        """发起一轮对话，边收边吐归一化 Chunk。

        两类自动重试（都在**任何内容吐出之前**命中才安全，一旦有正文输出
        就如实透传/抛错，否则会重复内容）：
          * 710022004 风控临时拦截 —— 短退避重发（客户端自己也是这么做的）
          * 710020202 输入超限 —— 豆包对单请求输入有硬上限且不报友好错误，
            首请求已按预算截断；仍超限时按 0.6 递减预算最多再发 2 次
        """
        attempt = 0
        budget = INPUT_CHAR_BUDGET
        shrink = 0
        idle_retry = 0
        freq_retry = 0
        while True:
            state = StreamState()
            emitted = False
            verify_hit = False
            oversize_hit = False
            idle_hit = False
            freq_hit = False
            try:
                for chunk in self._stream_once(
                    text, model, conversation_id=conversation_id,
                    local_conversation_id=local_conversation_id,
                    effort=effort, history=history, state=state,
                    char_budget=budget,
                ):
                    if chunk.kind == "error":
                        e_txt = chunk.error or ""
                        if "710022004" in e_txt and not emitted:
                            verify_hit = True
                            break
                        if "710020202" in e_txt and not emitted \
                                and len(text) > 40_000 and shrink < 2:
                            oversize_hit = True
                            break
                        # 710022002「当前服务访问频繁」= 真的打太快，退避重发
                        if ("710022002" in e_txt or "访问频繁" in e_txt) \
                                and not emitted and freq_retry < 2:
                            freq_hit = True
                            break
                        if "未产出任何正文" in e_txt and not emitted \
                                and idle_retry < 2:
                            idle_hit = True
                            break
                        emitted = True
                        yield chunk
                        continue
                    if chunk.kind in ("text", "thinking"):
                        emitted = True
                    yield chunk
            except DoubaoError as e:
                msg = str(e)
                if "710022004" in msg and not emitted:
                    verify_hit = True
                elif "710020202" in msg and not emitted \
                        and len(text) > 40_000 and shrink < 2:
                    oversize_hit = True
                elif ("710022002" in msg or "访问频繁" in msg) \
                        and not emitted and freq_retry < 2:
                    freq_hit = True
                elif "未产出任何正文" in msg and not emitted and idle_retry < 2:
                    idle_hit = True
                elif not emitted:
                    raise

            if freq_hit and not emitted and freq_retry < 2:
                freq_retry += 1
                self.account.last_error = (
                    f"710022002 访问频繁，退避重发 #{freq_retry}"
                )
                time.sleep(2.0 * freq_retry)
                continue

            if idle_hit and not emitted and idle_retry < 2:
                idle_retry += 1
                self.account.last_error = (
                    f"上游卡死（无产出），空闲看门狗重发 #{idle_retry}"
                )
                continue

            if oversize_hit and not emitted and shrink < 2:
                shrink += 1
                budget = max(40_000, int(budget * 0.6))
                self.account.last_error = (
                    f"710020202 输入超限，降预算重发 #{shrink}（budget={budget}）"
                )
                continue

            if verify_hit and not emitted and retry_verify \
                    and attempt < VERIFY_MAX_RETRIES:
                delay = VERIFY_RETRY_DELAYS[attempt]
                attempt += 1
                self.account.last_error = (
                    f"710022004 风控拦截，自动重试 {attempt}/{VERIFY_MAX_RETRIES}"
                )
                time.sleep(delay)
                continue

            if verify_hit:
                # 重试次数用尽，如实上报。
                # 这里**不**自己加 failures —— 由上层 pool.note_failure 统一记账，
                # 它会按 classify_error 判成 verify 并只做短冷却（不会停用账号）。
                # 自己再加一次会让「重试 6 次」被记成 6 次失败，误触发停用。
                self.account.last_error = "710022004 风控拦截（重试后仍未通过）"
                raise DoubaoError(
                    "710022004 风控临时拦截，重试 "
                    f"{attempt} 次仍未通过；稍后重试即可，不影响账号",
                    code="verify",
                )
            return

    def _stream_once(
        self,
        text: str,
        model: str,
        *,
        conversation_id: str = "",
        local_conversation_id: str | None = None,
        effort: int | str = 0,
        history: list[dict[str, str]] | None = None,
        state: StreamState | None = None,
        char_budget: int = INPUT_CHAR_BUDGET,
    ) -> Iterator[Chunk]:
        payload = build_payload(
            text, model or "deepseek-v4-flash",
            identity=self.account.identity,
            conversation_id=conversation_id,
            local_conversation_id=local_conversation_id,
            effort=effort,
            workspace=self.account.workspace,
            history=history,
            char_budget=char_budget,
        )
        self.account.last_used = time.time()
        try:
            r = self.sess.post(self.url(), json=payload, stream=True,
                               timeout=(15, self.timeout))
        except requests.RequestException as e:
            self.account.failures += 1
            self.account.last_error = f"network: {e}"
            raise DoubaoError(f"上游连接失败: {e}") from e

        if r.status_code != 200:
            body = ""
            try:
                body = r.text[:500]
            except Exception:
                pass
            self.account.failures += 1
            self.account.last_error = f"HTTP {r.status_code}: {body}"
            if r.status_code in RETRYABLE:
                self.account.cooldown_until = time.time() + 30
            raise DoubaoError(
                f"上游 HTTP {r.status_code}: {body}", status=r.status_code
            )

        try:
            for chunk in parse_sse(r.iter_lines(decode_unicode=False), state):
                yield chunk
        finally:
            try:
                r.close()
            except Exception:
                pass
        if state is not None and state.errors:
            self.account.failures += 1
            self.account.last_error = "; ".join(state.errors)

    # ------------------------------------------------------------ 非流式

    def chat_once(
        self,
        text: str,
        model: str = "",
        *,
        conversation_id: str = "",
        effort: int | str = 0,
        history: list[dict[str, str]] | None = None,
    ) -> tuple[str, str, str, str]:
        """一次性收完，返回 (正文, 思考, conversation_id, section_id)。

        内部走 _collect()，因此同样享受风控自动重试。
        """
        return self._collect(text, model, conversation_id, effort, history)

    def _collect(self, text, model, conversation_id, effort, history):
        state = StreamState()
        attempt = 0
        while True:
            state = StreamState()
            verify_hit = False
            try:
                for chunk in self._stream_once(
                    text, model, conversation_id=conversation_id,
                    effort=effort, history=history, state=state,
                ):
                    if chunk.kind == "error" and "710022004" in (chunk.error or ""):
                        if not state.text_so_far():
                            verify_hit = True
            except DoubaoError:
                if not state.text_so_far() and attempt < VERIFY_MAX_RETRIES \
                        and "710022004" in (self.account.last_error or ""):
                    verify_hit = True
                else:
                    raise
            if verify_hit and not state.text_so_far() and attempt < VERIFY_MAX_RETRIES:
                time.sleep(VERIFY_RETRY_DELAYS[attempt])
                attempt += 1
                continue
            if state.errors and not state.text_so_far():
                self.account.failures += 1
                self.account.last_error = "; ".join(state.errors)
                raise DoubaoError("; ".join(state.errors), code="stream")
            self.account.failures = 0
            self.account.last_error = ""
            return (state.best_text(), state.thinking_so_far(),
                    state.conversation_id, state.section_id)
