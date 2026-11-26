# -*- coding: utf-8 -*-
"""工作模式模型目录：**动态发现**，与客户端里可选的模型保持一致。

## 数据源（实测）

客户端全局对象 `_CHAT_APP_` 里有预取好的完整目录：

```
_CHAT_APP_.PREFETCHED_DATA.chat_layout.actionBarBriefList
  .modeSelectData.modeSelectConfig.menu_item_list[]
```

每项字段：

| 字段 | 含义 |
|---|---|
| `name` | 客户端里显示的名字（`DeepSeek V4.1 Flash` / `GLM 5.4` / `Qwen 4 Max`…） |
| `model_item_key` | 上游真实 key（`person-glm-5-4` / `9` / `5` / `seed-lite-7b`…） |
| `item_id` | 计费/档位 id（`9` / `5` / `10001`） |
| `menu_type` | 同 item_id，部分项一致 |
| `default_mode` | **`"3"` = 工作模式模型；`"1"` = 对话模式（快速/专家）** |
| `model_extra_params.memory_profile` | 记忆档位（`300k_230` / `256k`） |
| `model_extra_params.total_window_size` | 上下文窗口（`300000` / `256000`） |
| `tag_list` | 标签（`小额免费` 等） |

**筛选规则：只保留 `default_mode == "3"` 的项**，这就是工作模式里能选的模型集合
（实测 14 个）。`"1"` 的「快速」「专家」属于对话模式，不是工作模式模型。

## 为什么不硬编码

实测 2026-11-27 的目录里有 `GLM 5.4`、`Qwen 4 Max`、`Qwen 3.8 Max/Flash` ——
这些在 2026-11-26 的硬编码清单里完全没有。豆包随时上下模型，
硬编码必然漂移。所以：**优先动态发现，缓存到 data/models.json，硬编码只作兜底**。
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
CACHE_FILE = DATA_DIR / "models.json"

WORK_MODE = "3"          # default_mode == "3" 即工作模式模型
CACHE_TTL = 6 * 3600     # 缓存 6 小时


@dataclass
class ModelEntry:
    """一个工作模式模型。"""
    name: str = ""                     # 客户端显示名（作为对外 id）
    key: str = ""                      # model_item_key
    item_id: str = ""
    menu_type: str = ""
    window: int = 0                    # total_window_size
    memory_profile: str = ""           # 300k_230 / 256k
    tags: list[str] = field(default_factory=list)

    @property
    def slug(self) -> str:
        """稳定短名：小写、空格与点号转连字符。"""
        s = self.name.lower()
        s = s.replace(" ", "-").replace(".", "-").replace("_", "-")
        s = re.sub(r"-+", "-", s).strip("-")
        return s

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.name,
            "slug": self.slug,
            "key": self.key,
            "item_id": self.item_id,
            "window": self.window,
            "memory_profile": self.memory_profile,
            "tags": self.tags,
        }

    def to_public(self) -> dict[str, Any]:
        """`/v1/models` 用的对外形状。"""
        return {
            "id": self.name,
            "object": "model",
            "created": 0,
            "owned_by": "doubao",
            "context_length": self.window,
            "display_name": self.name,
            "slug": self.slug,
            "memory_profile": self.memory_profile,
            "tags": self.tags,
        }


# ---------------------------------------------------------------- 兜底目录
#
# 仅在「客户端不在线 + 无缓存」时使用。字段与动态发现一致。
# 注意：这份清单会随豆包更新而过时，正常路径永远是动态发现。

FALLBACK: list[dict[str, Any]] = [
    {"name": "豆包 2.1 Auto", "key": "9", "item_id": "9", "window": 256000,
     "memory_profile": "", "tags": []},
    {"name": "豆包 2.1 Lite", "key": "seed-lite-7b", "item_id": "10001",
     "window": 256000, "memory_profile": "256k", "tags": []},
    {"name": "豆包 2.1 Pro", "key": "5", "item_id": "5", "window": 256000,
     "memory_profile": "", "tags": []},
    {"name": "DeepSeek V4.1 Flash", "key": "person-deepseek-v4-1-flash-261017",
     "item_id": "10001", "window": 300000, "memory_profile": "300k_230", "tags": []},
    {"name": "DeepSeek V4 Pro", "key": "person-deepseek-v4-pro-ga-260813",
     "item_id": "10001", "window": 300000, "memory_profile": "300k_230", "tags": []},
    {"name": "GLM 5.4", "key": "person-glm-5-4", "item_id": "10001",
     "window": 300000, "memory_profile": "300k_230", "tags": []},
    {"name": "GLM 5.3", "key": "person-glm-5-3-261111", "item_id": "10001",
     "window": 300000, "memory_profile": "300k_230", "tags": []},
    {"name": "GLM 5.3 Flash", "key": "person-glm-5-3-flash-261111", "item_id": "10001",
     "window": 300000, "memory_profile": "300k_230", "tags": []},
    {"name": "Kimi K3", "key": "person-kimi-k3-261111", "item_id": "10001",
     "window": 300000, "memory_profile": "300k_230", "tags": []},
    {"name": "Kimi K3.1 Pro", "key": "person-kimi-k3-1-pro-261111", "item_id": "10001",
     "window": 300000, "memory_profile": "300k_230", "tags": []},
    {"name": "Kimi K3.1 Pro 高速", "key": "person-kimi-k3-1-pro-highspeed-261111",
     "item_id": "10001", "window": 300000, "memory_profile": "300k_230", "tags": []},
    {"name": "Qwen 4 Max", "key": "person-qwen4-max", "item_id": "10001",
     "window": 300000, "memory_profile": "300k_230", "tags": []},
    {"name": "Qwen 3.8 Max", "key": "person-qwen3-8-max", "item_id": "10001",
     "window": 300000, "memory_profile": "300k_230", "tags": []},
    {"name": "Qwen 3.8 Flash", "key": "person-qwen3-8-flash", "item_id": "10001",
     "window": 300000, "memory_profile": "300k_230", "tags": []},
]

# 兼容别名（旧调用方 / 习惯写法）
ALIASES: dict[str, str] = {
    "doubao": "deepseek-v4-1-flash",
    "deepseek": "deepseek-v4-1-flash",
    "auto": "doubao-2-1-auto",
    "doubao-auto": "doubao-2-1-auto",
    "doubao-pro": "doubao-2-1-pro",
    "doubao-2.1-pro": "doubao-2-1-pro",
    "doubao-lite": "doubao-2-1-lite",
    "doubao-2.1-lite": "doubao-2-1-lite",
    "deepseek-v4-flash": "deepseek-v4-1-flash",
    "deepseek-v4-1-flash": "deepseek-v4-1-flash",
    "glm-5.3": "glm-5-3",
    "glm-5.4": "glm-5-4",
    "glm-5.3-flash": "glm-5-3-flash",
    "kimi-k3.1-pro": "kimi-k3-1-pro",
    "kimi-k3.1-pro-fast": "kimi-k3-1-pro-高速",
    "qwen4-max": "qwen-4-max",
    "qwen3-8-max": "qwen-3-8-max",
    "qwen3-8-flash": "qwen-3-8-flash",
}


# ---------------------------------------------------------------- 目录


class ModelCatalog:
    """模型目录：动态发现 + 缓存 + 兜底。"""

    def __init__(self) -> None:
        self._entries: list[ModelEntry] = []
        self._by_id: dict[str, ModelEntry] = {}
        self._by_slug: dict[str, ModelEntry] = {}
        self._by_key: dict[str, ModelEntry] = {}
        self.source = "unloaded"
        self.updated_at = 0.0

    # ---------------------------------------------------------- 构建

    def load(self, force: bool = False) -> "ModelCatalog":
        """按优先级装目录：缓存 → 兜底。动态发现由 refresh() 单独触发。"""
        if not force and self._entries:
            return self
        cached = self._read_cache()
        if cached and not force:
            self._install(cached["items"], source=f"cache:{cached.get('from','?')}")
        else:
            self._install(FALLBACK, source="fallback")
        return self

    def refresh(self, port: int = 30813) -> tuple[bool, str]:
        """从豆包客户端动态发现。成功则写缓存。返回 (ok, message)。"""
        try:
            from .identity import _Conn, _pick_page, cdp_alive, launch
        except Exception as e:  # pragma: no cover
            return False, f"import identity 失败: {e}"

        if not cdp_alive(port):
            if not launch(port):
                return False, f"CDP 端口 {port} 不可用，且无法启动客户端"
        try:
            page = _pick_page(port)
            conn = _Conn(page["webSocketDebuggerUrl"])
        except Exception as e:
            return False, f"连接客户端失败: {e}"

        js = r"""
(() => {
  const app = globalThis._CHAT_APP_;
  if (!app) return {err: 'no _CHAT_APP_'};
  const seen = new WeakSet();
  let found = null, where = '';
  function walk(o, path, depth) {
    if (found || !o || typeof o !== 'object' || depth > 14) return;
    if (seen.has(o)) return;
    seen.add(o);
    if (Array.isArray(o.menu_item_list) && o.menu_item_list.length) {
      found = o.menu_item_list; where = path + '.menu_item_list'; return;
    }
    for (const k of Object.keys(o)) {
      try { walk(o[k], path + '.' + k, depth + 1); } catch(e) {}
    }
  }
  walk(app, '_CHAT_APP_', 0);
  if (!found) return {err: 'menu_item_list not found'};
  // 只留工作模式项，并剥掉 icon 等大字段
  const items = found
    .filter(it => String(it.default_mode) === '3')
    .map(it => ({
      name: String(it.name || '').trim(),
      key: String(it.model_item_key || '').trim(),
      item_id: String(it.item_id ?? ''),
      menu_type: String(it.menu_type ?? ''),
      window: Number((it.model_extra_params || {}).total_window_size || 0),
      memory_profile: String((it.model_extra_params || {}).memory_profile || ''),
      tags: (it.tag_list || []).map(t => String(t.text || '')).filter(Boolean),
    }))
    .filter(it => it.name && it.key);
  return {where, total: found.length, items};
})()
"""
        try:
            r = conn.eval(js) or {}
        except Exception as e:
            conn.close()
            return False, f"读取目录失败: {e}"
        conn.close()

        if r.get("err"):
            return False, f"客户端未暴露目录: {r['err']}"
        items = r.get("items") or []
        if not items:
            return False, "目录为空（工作模式可能未初始化，先在客户端打开一次工作模式）"

        self._install(items, source="client")
        self._write_cache(items, where=r.get("where", ""))
        return True, f"从客户端发现 {len(items)} 个工作模式模型（{r.get('where','')}）"

    def _install(self, raw: list[dict[str, Any]], source: str) -> None:
        entries: list[ModelEntry] = []
        seen_keys: set[str] = set()
        for it in raw:
            name = str(it.get("name") or "").strip()
            key = str(it.get("key") or it.get("model_item_key") or "").strip()
            if not name or not key:
                continue
            # 同名同 key 去重
            sig = f"{name}|{key}"
            if sig in seen_keys:
                continue
            seen_keys.add(sig)
            entries.append(ModelEntry(
                name=name, key=key,
                item_id=str(it.get("item_id") or ""),
                menu_type=str(it.get("menu_type") or ""),
                window=int(it.get("window") or it.get("total_window_size") or 0),
                memory_profile=str(it.get("memory_profile") or ""),
                tags=list(it.get("tags") or []),
            ))
        self._entries = entries
        self._by_id = {e.name: e for e in entries}
        self._by_slug = {e.slug: e for e in entries}
        self._by_key = {e.key: e for e in entries}
        self.source = source
        self.updated_at = time.time()

    # ---------------------------------------------------------- 缓存

    def _read_cache(self) -> dict[str, Any] | None:
        if not CACHE_FILE.exists():
            return None
        try:
            d = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
        except Exception:
            return None
        if not d.get("items"):
            return None
        # 过期也仍然可用（比兜底准），只是标记 stale
        return d

    def _write_cache(self, items: list[dict[str, Any]], where: str = "") -> None:
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            tmp = CACHE_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps({
                "from": "client",
                "where": where,
                "ts": int(time.time()),
                "items": items,
            }, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, CACHE_FILE)
        except Exception:
            pass

    @property
    def stale(self) -> bool:
        return (time.time() - self.updated_at) > CACHE_TTL

    # ---------------------------------------------------------- 查询

    def __len__(self) -> int:
        return len(self._entries)

    @property
    def entries(self) -> list[ModelEntry]:
        return list(self._entries)

    def resolve(self, model: str) -> ModelEntry | None:
        """按 id / slug / key / 别名 解析。"""
        m = (model or "").strip()
        if not m:
            return None
        # 去掉 -think / -expert 后缀（思考模式由参数控制，不是独立模型）
        base = re.sub(r"-(think|expert|reasoning)$", "", m, flags=re.I)
        for cand in (m, base):
            if cand in self._by_id:
                return self._by_id[cand]
            if cand in self._by_slug:
                return self._by_slug[cand]
            if cand in self._by_key:
                return self._by_key[cand]
            low = cand.lower()
            if low in self._by_slug:
                return self._by_slug[low]
            alias = ALIASES.get(low)
            if alias:
                if alias in self._by_slug:
                    return self._by_slug[alias]
                if alias in self._by_id:
                    return self._by_id[alias]
        # 宽松匹配：忽略大小写与标点
        norm = re.sub(r"[^a-z0-9]", "", m.lower())
        if norm:
            for e in self._entries:
                if re.sub(r"[^a-z0-9]", "", e.slug) == norm:
                    return e
                if re.sub(r"[^a-z0-9]", "", e.name.lower()) == norm:
                    return e
        return None

    def default(self) -> ModelEntry:
        """默认模型：优先 DeepSeek V4.1 Flash，其次第一个。"""
        for e in self._entries:
            if "deepseek" in e.key.lower() and "flash" in e.key.lower():
                return e
        return self._entries[0]

    def public_list(self) -> list[dict[str, Any]]:
        return [e.to_public() for e in self._entries]

    def status(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "count": len(self._entries),
            "stale": self.stale,
            "updated_at": int(self.updated_at),
            "models": [e.to_dict() for e in self._entries],
        }


# 进程级单例
CATALOG = ModelCatalog().load()
