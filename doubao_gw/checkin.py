# -*- coding: utf-8 -*-
"""豆包签到 / 额度模块。

逆向结论（实测 2026-11-26）：
  * 签到状态查询：`POST /alice/ug/campaign/quota/records/`
      body: `{}`（可选 `{"has_more": true}` 翻页）
      -> data.records[].{amount, create_time_ms, task_code, task_name, unit, source_platform}
      `task_code == "daily_signin"` 即签到记录，`create_time_ms` 是签到时刻。
      这是**最可靠的签到状态判据** —— 比 landing 页可靠得多。

  * 签到动作：`POST /alice/ug/campaign/landing/checkin`
      body: `{"scene": "<campaignGroupCode>"}`
      **实测语义陷阱**：今日已签到时返回 `code: 710010702 "系统错误"`。
      它不是故障，是"今天已经签过了"。因此判定必须靠 quota/records 交叉验证，
      不能只看 checkin 的返回码。

  * `POST /alice/ug/campaign/landing/get` 与 `/alice/ug/campaign/v3/detail/`
      在当前账号上恒返回 710010702 / 1（invalid param），不要依赖它们。
      （JS 里 `DailyCheckIn({scene: campaignGroupCode})` 的 campaignGroupCode
       来自 landing 页；landing 不可用时用文档里的固定 scene 兜底。）

  * 额度：`POST /alice/commerce/sale/subscription/quota/summary/`
      -> data.incentive_quota_section.window_limit_groups[].window_limits[].used_percent
      `total_amount` 若存在是**带千分位的字符串**（如 "1,000"），解析前要去逗号。

  * 所有 `/alice/ug/*` 与 `/alice/commerce/*` 请求需要头 `Agw-Js-Conv: str`。
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import requests

BASE = "https://www.doubao.com"
QUOTA_RECORDS = BASE + "/alice/ug/campaign/quota/records/"
QUOTA_SUMMARY = BASE + "/alice/commerce/sale/subscription/quota/summary/"
CHECKIN = BASE + "/alice/ug/campaign/landing/checkin"
LANDING = BASE + "/alice/ug/campaign/landing/get"

# 文档 / 社区项目沿用的默认 scene
DEFAULT_SCENE = "pc_incentive_task_mvp_v3"

# 今日已签到信号（不是错误）
CODE_ALREADY_DONE = {710010702}
# 明确成功的业务码
CODE_OK = {0, "0", 200, "200"}

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
STATE_FILE = DATA_DIR / "checkin_state.json"


def _agw_headers() -> dict[str, str]:
    return {"Agw-Js-Conv": "str", "Content-Type": "application/json"}


def _to_int(v: Any) -> int:
    """`total_amount` 可能是带千分位的字符串。"""
    if v is None:
        return 0
    if isinstance(v, (int, float)):
        return int(v)
    s = str(v).replace(",", "").replace(" ", "").strip()
    try:
        return int(float(s))
    except Exception:
        return 0


@dataclass
class SigninRecord:
    amount: int = 0
    unit: str = "POINT"
    task_code: str = ""
    task_name: str = ""
    create_time_ms: int = 0
    source_platform: str = ""
    record_id: str = ""

    @property
    def when(self) -> _dt.datetime:
        return _dt.datetime.fromtimestamp(self.create_time_ms / 1000)

    def __str__(self) -> str:
        return (f"{self.when:%Y-%m-%d %H:%M:%S} {self.task_name} "
                f"+{self.amount} {self.unit}")


@dataclass
class QuotaInfo:
    """额度概览。"""
    incentive_used_percent: int = 0
    incentive_end_time_ms: int = 0
    groups: list[dict[str, Any]] = field(default_factory=list)
    subscription: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class CheckinResult:
    """一次签到尝试的结果。"""
    account: str = ""
    status: str = "unknown"   # already | success | failed | skipped
    message: str = ""
    reward: int = 0
    continuous_days: int = 0
    records_today: list[SigninRecord] = field(default_factory=list)
    code: Any = None

    @property
    def ok(self) -> bool:
        return self.status in ("already", "success")

    def to_dict(self) -> dict[str, Any]:
        return {
            "account": self.account,
            "status": self.status,
            "ok": self.ok,
            "message": self.message,
            "reward": self.reward,
            "continuous_days": self.continuous_days,
            "code": self.code,
            "records_today": [
                {"amount": r.amount, "unit": r.unit,
                 "when": r.when.strftime("%Y-%m-%d %H:%M:%S"),
                 "task_code": r.task_code}
                for r in self.records_today
            ],
        }


class CheckinClient:
    """单个账号的签到 / 额度客户端。"""

    def __init__(self, identity, timeout: float = 25.0):
        self.identity = identity
        self.timeout = timeout
        self._sess: requests.Session | None = None

    @property
    def sess(self) -> requests.Session:
        if self._sess is None:
            s = requests.Session()
            for k, v in self.identity.cookies.items():
                s.cookies.set(k, v, domain=".doubao.com")
            s.headers.update(self.identity.headers())
            s.headers.update(_agw_headers())
            # 签到接口不需要 SSE
            s.headers.pop("Accept", None)
            s.headers["Accept"] = "*/*"
            self._sess = s
        return self._sess

    # ---------------------------------------------------------- 记录

    def records(self, pages: int = 3) -> list[SigninRecord]:
        """拉取签到/奖励记录（自动翻页）。"""
        out: list[SigninRecord] = []
        body: dict[str, Any] = {}
        for _ in range(pages):
            try:
                r = self.sess.post(QUOTA_RECORDS, json=body, timeout=self.timeout)
                j = r.json()
            except Exception:
                break
            if j.get("code") not in CODE_OK:
                break
            data = j.get("data") or {}
            for rec in data.get("records") or []:
                out.append(SigninRecord(
                    amount=_to_int(rec.get("amount")),
                    unit=str(rec.get("unit") or ""),
                    task_code=str(rec.get("task_code") or ""),
                    task_name=str(rec.get("task_name") or ""),
                    create_time_ms=_to_int(rec.get("create_time_ms")),
                    source_platform=str(rec.get("source_platform") or ""),
                    record_id=str(rec.get("record_id") or ""),
                ))
            if not data.get("has_more"):
                break
            body = {"has_more": True}
        return out

    def records_today(self, now: _dt.date | None = None) -> list[SigninRecord]:
        today = now or _dt.date.today()
        return [r for r in self.records()
                if r.task_code == "daily_signin" and r.when.date() == today]

    # ---------------------------------------------------------- 额度

    def quota(self) -> QuotaInfo:
        try:
            r = self.sess.post(QUOTA_SUMMARY, json={}, timeout=self.timeout)
            j = r.json()
        except Exception:
            return QuotaInfo()
        data = j.get("data") or {}
        info = QuotaInfo(raw=data)
        sub = (data.get("current_subscription") or {}).get("display") or {}
        info.subscription = str(sub.get("short_name") or sub.get("product_name") or "")
        sec = data.get("incentive_quota_section") or {}
        for g in sec.get("window_limit_groups") or []:
            info.groups.append(g)
            for w in g.get("window_limits") or []:
                pct = _to_int(w.get("used_percent"))
                if pct >= info.incentive_used_percent:
                    info.incentive_used_percent = pct
                    info.incentive_end_time_ms = _to_int(w.get("end_time"))
        return info

    # ---------------------------------------------------------- 签到

    def checkin(self, scene: str = DEFAULT_SCENE, verify: bool = True) -> CheckinResult:
        """执行签到。

        verify=True 时先查记录：今日已签就直接返回 already，不发请求，
        避免每天多打一次必然失败的接口。
        """
        acct = getattr(self.identity, "device_id", "") or "default"
        res = CheckinResult(account=acct)

        # 1. 先看今天签过没
        if verify:
            try:
                today = self.records_today()
            except Exception:
                today = []
            res.records_today = today
            if today:
                res.status = "already"
                res.reward = sum(r.amount for r in today)
                res.message = f"今日已签到（{today[0].when:%H:%M:%S}，+{res.reward}）"
                return res

        # 2. 发签到
        try:
            r = self.sess.post(CHECKIN, json={"scene": scene}, timeout=self.timeout)
            j = r.json()
        except Exception as e:
            res.status = "failed"
            res.message = f"请求异常: {e}"
            return res

        code = j.get("code")
        res.code = code

        if code in CODE_OK:
            data = j.get("data") or {}
            res.status = "success"
            res.reward = _to_int(data.get("reward_amount"))
            res.continuous_days = _to_int(data.get("continuous_days"))
            res.message = str(j.get("msg") or "签到成功")
            if data.get("idempotent"):
                res.status = "already"
                res.message = "今日已签到（幂等）"
            return res

        if code in CODE_ALREADY_DONE:
            # 关键：这个码的真实语义是"今天已经签过了"。
            # 用记录交叉验证，避免把它误报成失败。
            try:
                today = self.records_today()
            except Exception:
                today = []
            if today:
                res.status = "already"
                res.reward = sum(x.amount for x in today)
                res.records_today = today
                res.message = (f"{j.get('msg') or '系统错误'} → 经记录校验："
                               f"今日已于 {today[0].when:%H:%M:%S} 签到并到账 "
                               f"+{res.reward}")
                return res
            res.status = "failed"
            res.message = (f"上游返回 {code}（{j.get('msg')}），且记录里查不到今日签到"
                           "—— 可能该活动对本账号未开放")
            return res

        res.status = "failed"
        res.message = f"code={code} msg={j.get('msg') or j.get('message') or ''}"
        return res


# ---------------------------------------------------------------- 状态持久化


def load_state() -> dict[str, Any]:
    if not STATE_FILE.exists():
        return {}
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_state(state: dict[str, Any]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, STATE_FILE)


def record_result(res: CheckinResult) -> None:
    state = load_state()
    today = _dt.date.today().isoformat()
    acct = state.setdefault(res.account, {})
    acct.setdefault("history", [])
    # 同一天只留最新一条
    acct["history"] = [h for h in acct["history"]
                       if h.get("date") != today]
    acct["history"].append({
        "date": today,
        "status": res.status,
        "reward": res.reward,
        "message": res.message[:200],
        "ts": int(time.time()),
    })
    acct["history"] = acct["history"][-60:]
    acct["last_status"] = res.status
    acct["last_ts"] = int(time.time())
    save_state(state)


# ---------------------------------------------------------------- 定时调度


class CheckinScheduler(threading.Thread):
    """每日本地时区定点签到。幂等：当天跑过就跳过。"""

    def __init__(self, pool, hours: list[int] | None = None,
                 scene: str = DEFAULT_SCENE, enabled: bool = True):
        super().__init__(daemon=True, name="doubao-checkin")
        self.pool = pool
        self.hours = hours if hours is not None else [9]
        self.scene = scene
        self.enabled = enabled
        self._stop = threading.Event()
        self.last_results: list[CheckinResult] = []

    def run(self) -> None:
        if not self.enabled:
            print("[checkin] 调度器未启用")
            return
        print(f"[checkin] 调度器启动，每天 {self.hours} 点执行")
        while not self._stop.is_set():
            try:
                now = _dt.datetime.now()
                if now.hour in self.hours:
                    state = load_state()
                    today = now.date().isoformat()
                    due = []
                    for acct in self.pool.accounts:
                        done = (state.get(acct.name, {}).get("history") or [{}])[-1]
                        if done.get("date") != today:
                            due.append(acct)
                    if due:
                        self.run_once([a.name for a in due])
                    # 本小时已处理完，睡到下一个整点之后
                    self._stop.wait(3600)
                    continue
            except Exception as e:
                print(f"[checkin] 调度异常: {e}")
            self._stop.wait(60)

    def run_once(self, names: list[str] | None = None) -> list[CheckinResult]:
        results: list[CheckinResult] = []
        for acct in self.pool.accounts:
            if names and acct.name not in names:
                continue
            try:
                c = CheckinClient(acct.identity)
                res = c.checkin(self.scene)
                res.account = acct.name
                record_result(res)
                results.append(res)
                mark = "OK " if res.ok else "ERR"
                print(f"[checkin] {mark} {acct.name}: {res.status} {res.message}")
            except Exception as e:
                res = CheckinResult(account=acct.name, status="failed",
                                    message=str(e)[:200])
                record_result(res)
                results.append(res)
                print(f"[checkin] ERR {acct.name}: {e}")
        self.last_results = results
        return results

    def stop(self) -> None:
        self._stop.set()


# ---------------------------------------------------------------- CLI


def main(argv: list[str]) -> int:
    from .pool import Pool

    pool = Pool.load()
    if len(pool) == 0:
        print("[!] 号池为空，先跑 python -m doubao_gw.identity --save")
        return 1

    mode = argv[0] if argv else "status"
    if mode == "status":
        for acct in pool.accounts:
            c = CheckinClient(acct.identity)
            recs = c.records()
            today = c.records_today()
            q = c.quota()
            print(f"\n=== {acct.name} ({acct.identity.device_id}) ===")
            print(f"  订阅      : {q.subscription}")
            print(f"  今日签到  : {'已签' if today else '未签'}"
                  f"{f' (+{sum(r.amount for r in today)})' if today else ''}")
            print(f"  活动额度用量: {q.incentive_used_percent}%")
            print(f"  记录条数  : {len(recs)}")
            for r in recs[:5]:
                print(f"    {r}")
        return 0

    if mode in ("run", "checkin"):
        scene = DEFAULT_SCENE
        if "--scene" in argv:
            scene = argv[argv.index("--scene") + 1]
        sched = CheckinScheduler(pool, scene=scene)
        results = sched.run_once()
        ok = sum(1 for r in results if r.ok)
        print(f"\n[+] {ok}/{len(results)} 账号签到成功或今日已签")
        return 0 if ok == len(results) else 1

    print("用法: python -m doubao_gw.checkin [status|run] [--scene SCENE]")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
