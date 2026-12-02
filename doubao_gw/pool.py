# -*- coding: utf-8 -*-
"""号池：多账号轮询 + 粘性会话 + 分级冷却 + 自动恢复 + 持久化。

冷却策略（实测依据）：
  * `710022004` 是**风控临时拦截**，不是限流、更不是封号。
    上游 payload：`extra.decision = {"from":"shark_admin","type":"verify",
    "subtype":"semantic_reasoning","verify_scene":"doubao_message_web"}`。
    行为特征（实测）：
      - 偶发命中，通常**下一次请求就通过** —— 客户端自己就是这么做的
        （收到 710022004 后立即重发，第二条 200 正常出字）。
      - 不需要人工点验证码，不需要等很久，不会累计惩罚。
      - 浏览器内 fetch 与纯 HTTP 同样可能命中 → 与签名/指纹无关。
    网关策略：**短退避自动重试**（见 client.py 的 retry），不做长冷却、不停用。
  * Cookie 失效 / auth 错误：直接停用，需要人工重新采集。
  * 其他错误：短冷却 15s，连续 5 次才停用。

粘性规则：同一个 conversation_id 始终落到同一账号，否则多轮上下文会丢。
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

from .client import Account, DoubaoClient, DoubaoError
from .identity import Identity
from .protocol import Workspace, classify_error

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
ACCOUNTS_FILE = DATA_DIR / "accounts.json"
DEVICES_FILE = DATA_DIR / "devices.json"


def independent_device(name: str) -> str:
    """独立模式下每个账号绑定的**稳定**设备号（19 位数字，与客户端同形）。

    为什么要独立设备号（2026-12-01 实测）：
      沿用客户端采集的 device_id 时，后端会认为该设备在线/可下发 agent 任务，
      于是部分请求走「等工作端」路径 —— 客户端不在线就干等到 ~60s 超时，
      表现为首字 63s（3 次抽样 6.7s / 64.5s / 6.3s 的双峰）。
      换成不绑定任何客户端的设备号后，3 次抽样 3.6s / 3.3s / 2.5s，稳定快路径。
    代价：该账号不再具备「在本机执行 agent 命令」的通道（这正是独立模式的目的）。
    """
    import random
    m: dict[str, str] = {}
    if DEVICES_FILE.exists():
        try:
            m = json.loads(DEVICES_FILE.read_text(encoding="utf-8")) or {}
        except Exception:
            m = {}
    got = str(m.get(name) or "")
    if not (got.isdigit() and len(got) == 19):
        got = "".join([str(random.randint(1, 9))] +
                      [str(random.randint(0, 9)) for _ in range(18)])
        m[name] = got
        try:
            DEVICES_FILE.parent.mkdir(parents=True, exist_ok=True)
            DEVICES_FILE.write_text(json.dumps(m, ensure_ascii=False, indent=2),
                                    encoding="utf-8")
            os.chmod(DEVICES_FILE, 0o600)
        except Exception:
            pass
    return got

MAX_FAILURES = 5
COOLDOWN_GENERIC = 15.0
# 风控命中后的冷却：很短，只是避免同一瞬间连撞
VERIFY_COOLDOWN = 3.0
# 访问频繁（710022002）冷却：比风控长，避免越打越限
FREQ_COOLDOWN = 15.0


class Pool:
    def __init__(self, accounts: list[Account] | None = None):
        self._accounts: list[Account] = accounts or []
        self._clients: dict[str, DoubaoClient] = {}
        self._lock = threading.RLock()
        self._rr = 0
        # conversation_id -> account name
        self._sticky: dict[str, str] = {}
        self._sticky_lock = threading.Lock()
        # 限流命中计数（用于指数退避）
        self._limit_hits: dict[str, int] = {}
        # 最小请求间隔（秒）。实测连发 8 次即触发 710022004，
        # 因此默认对每个账号做串行节流，避免自己把自己打限流。
        self.min_interval = float(os.environ.get("DOUBAO_MIN_INTERVAL", "1.0"))
        self._next_slot: dict[str, float] = {}
        self._slot_lock = threading.Lock()

    # ---------------------------------------------------------- 节流

    def wait_slot(self, account: Account) -> None:
        """为该账号占一个发送时隙；间隔不足则阻塞等待。"""
        if self.min_interval <= 0:
            return
        with self._slot_lock:
            now = time.time()
            slot = max(now, self._next_slot.get(account.name, 0.0))
            self._next_slot[account.name] = slot + self.min_interval
        delay = slot - time.time()
        if delay > 0:
            time.sleep(delay)

    # ---------------------------------------------------------- 账号管理

    def __len__(self) -> int:
        return len(self._accounts)

    @property
    def accounts(self) -> list[Account]:
        return list(self._accounts)

    def add(self, account: Account) -> None:
        with self._lock:
            self._accounts = [a for a in self._accounts if a.name != account.name]
            self._accounts.append(account)
            self._clients.pop(account.name, None)
            self._limit_hits.pop(account.name, None)

    def remove(self, name: str) -> bool:
        with self._lock:
            before = len(self._accounts)
            self._accounts = [a for a in self._accounts if a.name != name]
            self._clients.pop(name, None)
            self._limit_hits.pop(name, None)
            return len(self._accounts) < before

    def get(self, name: str) -> Account | None:
        for a in self._accounts:
            if a.name == name:
                return a
        return None

    # ---------------------------------------------------------- 选取

    def pick(self, conversation_id: str = "") -> Account:
        """粘性优先，其次轮询可用账号。"""
        with self._lock:
            if conversation_id:
                with self._sticky_lock:
                    name = self._sticky.get(conversation_id)
                if name:
                    a = self.get(name)
                    if a and a.available():
                        return a
            n = len(self._accounts)
            if n == 0:
                raise DoubaoError("号池为空，请先 add 账号")
            for i in range(n):
                a = self._accounts[(self._rr + i) % n]
                if a.available():
                    self._rr = (self._rr + i + 1) % n
                    return a
            # 全部冷却：挑冷却最早结束的（并允许它试一次，避免饿死）
            best = min(self._accounts, key=lambda x: x.cooldown_until)
            if not best.disabled:
                return best
            raise DoubaoError(
                "所有账号均不可用（限流或已停用）。"
                f"最早恢复：{int(best.cooldown_until - time.time())}s 后"
            )

    def pick_wait(self, conversation_id: str = "",
                  max_wait: float = 60.0) -> Account:
        """pick 的等待版：全池冷却时等到最早恢复再返回。

        为什么需要（单账号场景最明显）：
          pick 在全部账号冷却时会返回「冷却最早结束」的那个并允许试一次，
          但试了照样被上游拒 —— 客户端看到的就是失败。
          唯一账号进 15 秒冷却时，等 15 秒再发几乎无感（只是慢一点），
          比直接报错好得多。

        max_wait 是上限：等不起就如实抛，让调用方回 503（附恢复时间）。
        """
        deadline = time.time() + max(0.0, float(max_wait))
        while True:
            acct = self.pick(conversation_id)   # 全 disabled 时在这里抛
            if acct.available():
                return acct
            wait = acct.cooldown_until - time.time()
            if wait <= 0:
                return acct
            if time.time() + wait > deadline:
                raise DoubaoError(
                    "所有账号均在冷却中。"
                    f"最早恢复：{int(wait)}s 后（超过本次等待上限 {int(max_wait)}s）"
                )
            # 分段睡，便于以后加取消信号
            time.sleep(min(wait, 2.0))

    def bind(self, conversation_id: str, name: str) -> None:
        if not conversation_id:
            return
        with self._sticky_lock:
            self._sticky[conversation_id] = name
            if len(self._sticky) > 5000:
                for k in list(self._sticky)[:1000]:
                    self._sticky.pop(k, None)

    def client(self, account: Account) -> DoubaoClient:
        with self._lock:
            c = self._clients.get(account.name)
            if c is None:
                c = DoubaoClient(account)
                self._clients[account.name] = c
            return c

    # ---------------------------------------------------------- 失败处理

    def note_failure(self, account: Account, err: str) -> str:
        """按错误类型分级处理。返回分类名，供调用方决定 HTTP 状态码。"""
        kind = classify_error("", err, err)

        now = time.time()
        account.failures += 1
        account.last_error = err[:300]

        if kind == "freq":
            # 访问频繁：只做冷却，不累计惩罚也不停用；冷却期内请求会换号/等冷却
            self._limit_hits[account.name] = self._limit_hits.get(account.name, 0) + 1
            account.cooldown_until = now + FREQ_COOLDOWN
            account.failures = min(account.failures, MAX_FAILURES - 1)
            return "freq"

        if kind == "verify":
            # 风控临时拦截：短冷却，不累计惩罚，不停用
            self._limit_hits[account.name] = self._limit_hits.get(account.name, 0) + 1
            account.cooldown_until = now + VERIFY_COOLDOWN
            account.failures = min(account.failures, MAX_FAILURES - 1)
            return "verify"

        if kind == "auth":
            # 凭据失效：直接停用，需人工重新采集
            account.disabled = True
            account.cooldown_until = 0.0
            return "auth"

        if kind == "invalid_param":
            # 请求体问题，不是账号问题
            account.cooldown_until = now + COOLDOWN_GENERIC
            return "invalid_param"

        account.cooldown_until = now + COOLDOWN_GENERIC
        if account.failures >= MAX_FAILURES:
            account.disabled = True
        return "unknown"

    def note_success(self, account: Account) -> None:
        account.failures = 0
        account.last_error = ""
        account.cooldown_until = 0.0
        # 成功后衰减限流计数（不是清零，避免限流恢复瞬间又被打爆）
        hits = self._limit_hits.get(account.name, 0)
        if hits > 0:
            self._limit_hits[account.name] = max(0, hits - 1)

    def reset_limits(self, name: str = "") -> int:
        """手动清除限流状态（用于运维强制恢复）。"""
        n = 0
        with self._lock:
            for a in self._accounts:
                if name and a.name != name:
                    continue
                self._limit_hits.pop(a.name, None)
                if not a.disabled:
                    a.cooldown_until = 0.0
                    a.failures = 0
                    n += 1
        return n

    # ---------------------------------------------------------- 状态

    def status(self) -> dict:
        now = time.time()
        out = []
        for a in self._accounts:
            if a.disabled:
                st = "disabled"
            elif a.cooldown_until > now:
                st = "cooldown"
            else:
                st = "online"
            out.append({
                "name": a.name,
                "state": st,
                "failures": a.failures,
                "limit_hits": self._limit_hits.get(a.name, 0),
                "last_error": a.last_error,
                "device_id": a.identity.device_id,
                "cookies": len(a.identity.cookies),
                "cooldown_left": max(0, int(a.cooldown_until - now)),
                "last_used": int(a.last_used) if a.last_used else 0,
            })
        return {
            "count": len(self._accounts),
            "min_interval": self.min_interval,
            "accounts": out,
        }

    # ---------------------------------------------------------- 持久化

    def save(self, path: Path | None = None) -> Path:
        p = path or ACCOUNTS_FILE
        p.parent.mkdir(parents=True, exist_ok=True)
        data = {"accounts": [{
            "name": a.name,
            "cookies": a.identity.cookies,
            "device_id": a.identity.device_id,
            "web_id": a.identity.web_id,
            "pc_version": a.identity.pc_version,
            "runtime_version": a.identity.runtime_version,
            "channel": a.identity.channel,
            "aid": a.identity.aid,
            "disabled": a.disabled,
            "workspace": {
                "device_name": a.workspace.device_name,
                "home_dir": a.workspace.home_dir,
                "workspace": a.workspace.workspace,
                "agent_workspace": a.workspace.agent_workspace,
            },
        } for a in self._accounts]}
        p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            os.chmod(p, 0o600)
        except Exception:
            pass
        return p

    @classmethod
    def load(cls, path: Path | None = None) -> "Pool":
        p = path or ACCOUNTS_FILE
        pool = cls()
        if not p.exists():
            return pool
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return pool
        for d in data.get("accounts", []):
            ident = Identity(
                cookies=d.get("cookies", {}),
                device_id=d.get("device_id", ""),
                web_id=d.get("web_id", ""),
                pc_version=d.get("pc_version", "2.38.8"),
                runtime_version=d.get("runtime_version", "3.47.1"),
                channel=d.get("channel", "win"),
                aid=d.get("aid", "582478"),
            )
            if not ident.device_id or not ident.cookies:
                continue
            try:
                from .config import CFG
                if str(CFG.get("device_mode", "independent")) == "independent":
                    ident.device_id = independent_device(d.get("name", "default"))
            except Exception:
                pass
            wsd = d.get("workspace") or {}
            ws = Workspace(
                device_name=wsd.get("device_name", "DESKTOP-DOUBAO"),
                home_dir=wsd.get("home_dir", "C:\\Users\\Public"),
                workspace=wsd.get("workspace", "C:\\Users\\Public\\Doubao\\chats\\gw"),
                agent_workspace=wsd.get("agent_workspace",
                                        "C:\\Users\\Public\\Doubao\\agent_workspace"),
            )
            pool.add(Account(
                name=d.get("name", "default"),
                identity=ident,
                workspace=ws,
                disabled=bool(d.get("disabled")),
            ))
        return pool
