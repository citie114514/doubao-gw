# -*- coding: utf-8 -*-
"""临时会话（客户端内无对话痕迹）+ 系统提示词透传。

## 「无对话实现」

逆向结论（实测）：
  * 建会话：`POST /chat/completion` 首轮回包 `SSE_ACK.ack_client_meta.conversation_id`
  * 删会话：`POST /samantha/im/conversation/batch_delete`
      body: `{"conversation_ids": ["<id>"], "delete_all": false}`  -> `code: 0` 即成功
      **实测可用**；`/alice/conversation/archive` 返回 710010703（不可用，别用）。
  * batch_delete 需要头 `Agw-Js-Conv: str`

所以「客户端里不留对话」= 每轮用完就删。代价是服务端不再保留上下文，
因此 `ephemeral=true` 时网关必须把完整历史压进请求（agent 客户端本来就是这么发的）。

## 系统提示词透传

豆包工作模式协议里没有 system 角色 —— `messages[].content_block` 只有
`block_type=10000` 的 text_block。所以「透传」的落地方式是：

  * `passthrough`（默认）：客户端 system 原文逐字保留，作为独立段前置，
    不做任何改写/裁剪/替换。这满足 agent 客户端（Claude Code / Codex）
    要求提示词原文到上游的场景。
  * `append`：网关自有提示词追加在客户端 system 之后（两者都保留）。
  * `custom`：用网关自有提示词替换客户端 system。
  * `drop`：丢弃 system（调试用）。

分隔用明确的标记行，便于上游区分「这是客户端系统提示词」而不是用户提问。
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .protocol import BASE, AGENT_MODE

DELETE_PATH = "/samantha/im/conversation/batch_delete"

PROMPT_MODES = ("passthrough", "append", "custom", "drop")

# 网关自有提示词（append / custom 模式用）
DEFAULT_PROMPT = (
    "你是一个严谨、直接的助手。回答要准确、可执行，不要堆砌客套话。"
    "遇到不确定的信息要明确说明不确定，不要编造。"
)

SYSTEM_MARK = "=== 系统提示词（来自调用方，原样透传） ==="
SYSTEM_END = "=== 系统提示词结束 ==="


@dataclass
class PromptConfig:
    mode: str = "passthrough"
    custom_file: str = ""

    def own_prompt(self) -> str:
        if self.custom_file:
            p = Path(self.custom_file)
            if p.exists():
                try:
                    return p.read_text(encoding="utf-8").strip()
                except Exception:
                    pass
        return DEFAULT_PROMPT


def compose_prompt(user_text: str, system: str, cfg: PromptConfig) -> str:
    """按模式把 system 与用户输入合成最终送入 protocol 的 text。"""
    mode = cfg.mode if cfg.mode in PROMPT_MODES else "passthrough"
    sys_txt = (system or "").strip()

    if mode == "drop":
        return user_text

    if mode == "custom":
        body = cfg.own_prompt()
        return f"{SYSTEM_MARK}\n{body}\n{SYSTEM_END}\n\n{user_text}"

    if mode == "append":
        parts = []
        if sys_txt:
            parts.append(f"{SYSTEM_MARK}\n{sys_txt}\n{SYSTEM_END}")
        parts.append(f"{SYSTEM_MARK}\n{cfg.own_prompt()}\n{SYSTEM_END}")
        return "\n\n".join(parts) + f"\n\n{user_text}"

    # passthrough（默认）：客户端提示词一字不改
    if sys_txt:
        return f"{SYSTEM_MARK}\n{sys_txt}\n{SYSTEM_END}\n\n{user_text}"
    return user_text


def compose_history(history: list[dict[str, str]]) -> str:
    """把服务端不保留的多轮历史压成前缀（ephemeral 模式下用）。"""
    if not history:
        return ""
    labels = {"user": "用户", "assistant": "助手", "tool": "工具结果"}
    out = []
    for m in history:
        role = m.get("role", "user")
        content = (m.get("content") or "").strip()
        if not content:
            continue
        out.append(f"{labels.get(role, role)}：{content}")
    if not out:
        return ""
    return "以下是我们之前的对话：\n" + "\n\n".join(out) + "\n\n"


def build_text(req, cfg: PromptConfig, ephemeral: bool) -> str:
    """把 ChatRequest + PromptConfig 变成最终 text。

    ephemeral=False 时上下文由服务端 conversation_id 承载，历史不进 text；
    ephemeral=True  时历史必须压进 text，否则多轮会丢。
    """
    hist_prefix = compose_history(req.history) if ephemeral else ""
    return hist_prefix + compose_prompt(req.text, req.system, cfg)


class EphemeralCleaner:
    """用完即删：把本轮产生的 conversation_id 从豆包侧删掉。"""

    def __init__(self, session_getter, enabled: bool = True, timeout: float = 15.0):
        self._sess = session_getter
        self.enabled = enabled
        self.timeout = timeout
        self._log: list[dict[str, Any]] = []

    def delete(self, conversation_id: str) -> bool:
        if not self.enabled or not conversation_id:
            return False
        try:
            s = self._sess()
            url = BASE + DELETE_PATH
            r = s.post(
                url,
                json={"conversation_ids": [conversation_id], "delete_all": False},
                headers={"Agw-Js-Conv": "str", "Content-Type": "application/json"},
                timeout=self.timeout,
            )
            try:
                j = r.json()
            except Exception:
                j = {}
            ok = j.get("code") in (0, "0", 200, "200")
            self._log.append({
                "ts": int(time.time()),
                "conversation_id": conversation_id,
                "ok": ok,
                "code": j.get("code"),
                "msg": j.get("msg"),
            })
            self._log = self._log[-200:]
            return ok
        except Exception as e:
            self._log.append({
                "ts": int(time.time()), "conversation_id": conversation_id,
                "ok": False, "err": str(e)[:160],
            })
            self._log = self._log[-200:]
            return False

    @property
    def log(self) -> list[dict[str, Any]]:
        return list(self._log)
