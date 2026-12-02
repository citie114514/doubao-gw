# -*- coding: utf-8 -*-
"""网关运行时配置：持久化到 data/config.json，面板改完热生效。

设计（对齐 workbuddy2api 的「在线改配置热生效」）：
  * 环境变量仍是首启来源；`load()` 会把 env 值作为缺省，文件里显式写的值覆盖 env。
  * `apply()` 把配置写回各模块的运行时全局 —— server / pool / checkin 的
    可热改字段都在这里收敛，改完立即生效，**不需要重启**。
  * 装配期字段（host/port）保存后提示需重启，不做热改。
  * 写入用「临时文件 + os.replace」原子替换，保留未知键（深合并）。

推理档位（实测协议）：
  豆包工作模式的 `reasoning_effort` 是 0-5 整数档
  （0=快速，5=深度思考；客户端「高」对应 5）。三协议入参映射见 server。
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
CONFIG_FILE = DATA_DIR / "config.json"

# 读写锁：面板保存与请求线程并发
_LOCK = threading.RLock()

# 缺省值（env 优先于字面缺省，文件又优先于 env —— 见 load()）
_DEFAULTS: dict[str, Any] = {
    # ---- 可热改 ----
    "api_key": os.environ.get("DOUBAO_API_KEY", ""),
    "default_model": os.environ.get("DOUBAO_DEFAULT_MODEL", ""),
    "default_reasoning_effort": int(os.environ.get("DOUBAO_DEFAULT_EFFORT", "0")),
    "prompt_mode": os.environ.get("DOUBAO_PROMPT_MODE", "passthrough"),
    "prompt_file": os.environ.get("DOUBAO_PROMPT_FILE", ""),
    "ephemeral": os.environ.get("DOUBAO_EPHEMERAL", "1") != "0",
    "checkin_enabled": os.environ.get("DOUBAO_CHECKIN", "1") != "0",
    "checkin_hours": [int(x) for x in
                      os.environ.get("DOUBAO_CHECKIN_HOURS", "9").split(",") if x.strip()],
    "checkin_scene": os.environ.get("DOUBAO_CHECKIN_SCENE", "pc_incentive_task_mvp_v3"),
    "min_interval": float(os.environ.get("DOUBAO_MIN_INTERVAL", "1.0")),
    "admin_loopback_only": os.environ.get("DOUBAO_ADMIN_LOOPBACK_ONLY", "1") != "0",
    "verify_max_retries": int(os.environ.get("DOUBAO_VERIFY_RETRIES", "6")),
    "input_char_budget": int(os.environ.get("DOUBAO_INPUT_CHAR_BUDGET", "180000")),
    # 输入预算还会与「模型窗口 × 该比例」取小（0.6 实测安全线）
    "input_window_ratio": float(os.environ.get("DOUBAO_INPUT_WINDOW_RATIO", "0.6")),
    # 全池冷却时最多等多久再放弃（单账号体验：等 15s 比直接报错好；0 = 不等待）
    "cooldown_max_wait": float(os.environ.get("DOUBAO_COOLDOWN_MAX_WAIT", "60")),
    # device_mode: independent = 用稳定随机设备号（不依赖桌面客户端，实测快且稳）
    #              client      = 沿用客户端采集的 device_id（可支持本机 agent 执行）
    "device_mode": os.environ.get("DOUBAO_DEVICE_MODE", "independent"),
    # ---- 装配期（保存后提示重启）----
    "host": os.environ.get("DOUBAO_HOST", "127.0.0.1"),
    # ⚠ 不要用 9090：那是 mihomo external-controller 的默认端口（谁先起谁占）。
    #    7866 与容器家族对齐：wb2api 7863 / llm_gateway 7864 / doubao-gw(容器) 7865 / 本机 7866
    "port": int(os.environ.get("DOUBAO_PORT", "7866")),
}

# 热改白名单：面板只能改这些；其余视为装配期字段
HOT_KEYS = {
    "api_key", "default_model", "default_reasoning_effort", "prompt_mode",
    "prompt_file", "ephemeral", "checkin_enabled", "checkin_hours",
    "checkin_scene", "min_interval", "admin_loopback_only", "verify_max_retries",
    "input_char_budget", "input_window_ratio", "device_mode",
    "cooldown_max_wait",
}

EFFORT_MIN, EFFORT_MAX = 0, 5


class Config:
    """进程级单例配置。`cfg.values` 是当前生效值。"""

    def __init__(self) -> None:
        self._values: dict[str, Any] = dict(_DEFAULTS)
        self._file_loaded = False

    # -------------------------------------------------- 读取

    @property
    def values(self) -> dict[str, Any]:
        with _LOCK:
            return dict(self._values)

    def get(self, key: str, default: Any = None) -> Any:
        with _LOCK:
            return self._values.get(key, default)

    def __getitem__(self, key: str) -> Any:
        return self._values[key]

    @property
    def loaded_from_file(self) -> bool:
        return self._file_loaded

    # -------------------------------------------------- 加载

    def load(self) -> "Config":
        """env 缺省 → 文件覆盖。启动时调一次。"""
        with _LOCK:
            vals = dict(_DEFAULTS)
            if CONFIG_FILE.exists():
                try:
                    disk = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
                    if isinstance(disk, dict):
                        # 深合并（只对 checkin_hours 这类列表字段浅合并即可）
                        for k, v in disk.items():
                            if k in _DEFAULTS and v is not None:
                                vals[k] = v
                        self._file_loaded = True
                except Exception:
                    pass
            # 归一化
            vals["default_reasoning_effort"] = clamp_effort(vals.get("default_reasoning_effort"))
            vals["min_interval"] = max(0.0, float(vals.get("min_interval") or 0))
            if not isinstance(vals.get("checkin_hours"), list):
                vals["checkin_hours"] = list(_DEFAULTS["checkin_hours"])
            self._values = vals
        return self

    # -------------------------------------------------- 保存

    def save(self, updates: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
        """合并更新并落盘。返回 (生效值, 需重启的字段列表)。

        未知键保留（深合并语义）；非法值抛 ValueError。
        """
        with _LOCK:
            need_restart: list[str] = []
            for k, v in (updates or {}).items():
                if k not in _DEFAULTS:
                    continue  # 未知键静默保留语义：不写入
                if k in ("host", "port"):
                    # 装配期字段：落盘（下次启动生效）但不进热应用
                    need_restart.append(k)
                    self._values[k] = int(v) if k == "port" else str(v)
                    continue
                if k == "default_reasoning_effort":
                    v = clamp_effort(v)
                elif k == "min_interval":
                    v = max(0.0, float(v or 0))
                elif k == "checkin_hours":
                    hours = [int(x) for x in (v if isinstance(v, list) else str(v).split(","))
                             if str(x).strip()]
                    v = [h for h in hours if 0 <= h <= 23] or list(_DEFAULTS["checkin_hours"])
                elif k in ("ephemeral", "checkin_enabled", "admin_loopback_only"):
                    v = bool(v) if isinstance(v, bool) else str(v).lower() not in ("0", "false", "no")
                elif k == "verify_max_retries":
                    v = max(0, min(10, int(v or 0)))
                elif k == "input_char_budget":
                    v = max(1000, int(v or 180000))
                elif k == "device_mode":
                    v = "client" if str(v) == "client" else "independent"
                elif k == "input_window_ratio":
                    v = max(0.1, min(1.0, float(v or 0.6)))
                elif k == "cooldown_max_wait":
                    v = max(0.0, min(300.0, float(v or 60)))
                self._values[k] = v

            DATA_DIR.mkdir(parents=True, exist_ok=True)
            tmp = CONFIG_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._values, ensure_ascii=False, indent=2),
                           encoding="utf-8")
            os.replace(tmp, CONFIG_FILE)
            try:
                os.chmod(CONFIG_FILE, 0o600)
            except Exception:
                pass
            return self.values, need_restart

    # -------------------------------------------------- 应用到运行时

    def apply(self, pool=None, scheduler=None) -> None:
        """把当前值写回各模块运行时全局（热生效）。

        pool: doubao_gw.pool.Pool 实例（min_interval）
        scheduler: checkin.CheckinScheduler 实例（hours/scene/enabled）
        """
        # 延迟导入避免循环依赖
        from . import server as srv

        srv.API_KEY = str(self.get("api_key") or "")
        srv.DEFAULT_MODEL = str(self.get("default_model") or "")
        srv.PROMPT_CFG.mode = str(self.get("prompt_mode") or "passthrough")
        srv.PROMPT_CFG.custom_file = str(self.get("prompt_file") or "")
        srv.EPHEMERAL = bool(self.get("ephemeral", True))
        srv.CHECKIN_ENABLED = bool(self.get("checkin_enabled", True))
        srv.CHECKIN_HOURS = list(self.get("checkin_hours") or [9])
        srv.CHECKIN_SCENE = str(self.get("checkin_scene") or "pc_incentive_task_mvp_v3")
        srv.ADMIN_LOOPBACK_ONLY = bool(self.get("admin_loopback_only", True))
        srv.VERIFY_MAX_RETRIES = int(self.get("verify_max_retries", 6))

        # client 层的重试次数（模块级常量）
        try:
            from . import client as cl
            cl.VERIFY_MAX_RETRIES = srv.VERIFY_MAX_RETRIES
            cl.INPUT_CHAR_BUDGET = int(self.get("input_char_budget", 180000))
            from . import protocol as pr
            pr.INPUT_WINDOW_RATIO = float(self.get("input_window_ratio", 0.6))
        except Exception:
            pass

        if pool is not None:
            try:
                pool.min_interval = float(self.get("min_interval") or 0)
            except Exception:
                pass
        if scheduler is not None:
            try:
                scheduler.hours = srv.CHECKIN_HOURS
                scheduler.scene = srv.CHECKIN_SCENE
                scheduler.enabled = srv.CHECKIN_ENABLED
            except Exception:
                pass


def clamp_effort(v: Any) -> int:
    """把任意入参收敛到 0-5。"""
    try:
        n = int(v)
    except (TypeError, ValueError):
        # 文本档位
        m = {"minimal": 0, "off": 0, "low": 2, "medium": 3,
             "high": 5, "max": 5}.get(str(v).lower(), 0)
        return max(EFFORT_MIN, min(EFFORT_MAX, m))
    return max(EFFORT_MIN, min(EFFORT_MAX, n))


# 进程级单例
CFG = Config().load()
