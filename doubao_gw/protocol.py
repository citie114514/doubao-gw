# -*- coding: utf-8 -*-
"""豆包工作模式逆向网关 —— 协议层。

逆向自豆包桌面客户端 2.38.8 的 /chat/completion（agent_mode=1 工作模式）。
关键结论（实测）：
  * 不需要 a_bogus / X-Bogus / msToken 签名 —— 纯 Cookie 直连即可通过。
  * 请求体是固定骨架 + 少量动态字段（uuid / 时间戳 / 模型 key / workspace 路径）。
  * 响应是 SSE，正文有**三条并行通道**，只有 `patch_object=111` 的
    `tts_content` 是完整的（见 parse_sse 上方注释）；`text_block.text`
    会大量丢字，`CHUNK_DELTA` 缺开头。
  * 思考链在工作模式下只有 `text_block.summary` 的**摘要**，
    `thinking_block` 只带 UI 标题，没有完整 CoT。
  * `SSE_REPLY_END end_type=1` 的 `msg_finish_attr.brief` 是去掉 markdown 的兜底全文。
  * 多轮靠 `client_meta.conversation_id` 续接，首轮 `need_create_conversation=true`。
  * `710022004` 不是限流，是风控人机验证（见下方错误分类）。
"""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Iterable

# ---------------------------------------------------------------- 常量

BASE = "https://www.doubao.com"
CHAT_PATH = "/chat/completion"

DEFAULT_BOT_ID = "7338286299411103781"
MODE_ID = "3"           # 工作任务
AGENT_MODE = 1          # 工作模式
CONVERSATION_MODE = 2

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/147.0.7727.149 Safari/537.36 SamanthaDoubao/2.38.8")

# 模型目录改为**动态发现**（见 models.py）：
#   优先从豆包客户端 _CHAT_APP_ 的 modeSelectConfig.menu_item_list 读取
#   （只取 default_mode == "3" 的工作模式项），缓存到 data/models.json，
#   客户端不可用时回落到内置兜底清单。
# 这样网关暴露的模型与客户端里能选的工作模式模型始终一致。
from .models import CATALOG, ModelEntry  # noqa: E402

def default_model() -> str:
    """默认模型名（跟随动态目录）。"""
    return CATALOG.default().name


DEFAULT_MODEL = "DeepSeek V4.1 Flash"   # 兼容旧引用；运行时用 default_model()

# 推理档位（实测）：reasoning_effort 是 0-5 整数（0=快速，5=深度思考，
# 客户端「高」= 5）；need_deep_think 恒 10001。三协议入参映射见 server._resolve_effort。
EFFORT_FAST = "0"
EFFORT_DEEP = "5"


# 输入字符预算（实测 2026-11-28）：豆包对单请求输入长度有硬上限，
# 超限报 710020202 "common invalid param" 而非友好的上下文超限错误。
# 10 万字符实测可用、24 万实测必炸，缺省给 18 万（留输出与 system 余量）。
DEFAULT_CHAR_BUDGET = 180_000
# 输入预算还要受**模型窗口**约束：不同模型窗口不同（300k / 256k），
# 按窗口比例取值再与固定预算取小。0.6 是实测出来的安全线：
# 300000 * 0.6 = 180000（正好是我们测到可用的字符数），
# 240000 字符（≈0.8 倍）会触发 710020202。256k 模型自动收紧到 ~153k。
INPUT_WINDOW_RATIO = 0.6

# 正文空闲看门狗：豆包 SSE 有 HEARTBEAT 心跳帧，上游"卡在思考不出正文"时
# 心跳会一直来，requests 的 read timeout 永不触发 → 无限等。改为在
# parse_sse 里按「自上次产出正文/思考以来的墙钟时间」掐流。
# 实测深度思考全程（含调度+思考+正文）< 100s，给 150s 余量。
STREAM_OUTPUT_IDLE_LIMIT = 150.0


def truncate_text(text: str, budget: int) -> tuple[str, bool]:
    """超预算时「保头保尾 + 中间省略」，返回 (文本, 是否截断过)。

    头部保留 30%（system 指令/早期约定），尾部保留 65%（最近的上下文
    对压缩/续写最重要），中间 5% 换成显式省略标记。
    """
    if budget <= 0 or len(text) <= budget:
        return text, False
    head = int(budget * 0.30)
    tail = int(budget * 0.65)
    omitted = len(text) - head - tail
    mark = (
        "\n\n[…中间约 " + str(omitted) + " 字符已因长度上限省略，保留开头与最近结尾…]\n\n"
    )
    return text[:head] + mark + text[-tail:], True


def clamp_effort_str(v, default=EFFORT_FAST):
    """收敛到 0-5 的字符串（协议里 conversation_init_ext 是 string）。"""
    try:
        n = int(v)
    except (TypeError, ValueError):
        n = {"minimal": 0, "low": 2, "medium": 3, "high": 5,
             "max": 5}.get(str(v).lower(), int(default))
    return str(max(0, min(5, n)))

# ---------------------------------------------------------------- 错误分类
#
# 实测上游错误码（STREAM_ERROR 帧 / 非 200 响应）：
#   710022004  "rate limited" —— 实际上**不是**普通限流，是字节风控系统的验证要求：
#              extra.decision = {"from":"shark_admin","type":"verify",
#                                "subtype":"semantic_reasoning",
#                                "verify_scene":"doubao_message_web", ...}
#              客户端 UI 会弹出图片点选验证码（"请选择所有符合上文描述的图片"）。
#              浏览器内 fetch 与纯 HTTP 请求同样触发 → 账号级风控，与请求指纹无关。
#              人工在客户端 UI 完成一次验证后即恢复（实测约 3 分钟）。
#              网关侧策略：视为"需要人工验证"，长冷却 + 明确提示，不当作账号失效。
#   710020202  common invalid param —— 请求体字段错误（开发期常见）
#
# 分类目的：verify 是"人要做一件事"，auth 是"要重新登录"，两者都不能靠重试解决。

ERR_RATE_LIMITED = "710022004"
# 710022002「当前服务访问频繁」= 访问频率限制（与 710022004 风控验证不同：
# 它确实是请求打太快/太密，冷却久一点、不要当风控重试，也不要停用账号）
ERR_FREQ_LIMITED = "710022002"
ERR_INVALID_PARAM = "710020202"
ERR_AUTH = ("710020101", "710020102", "710020103", "10001")


def classify_error(code: str, msg: str, detail: str = "") -> str:
    """返回 'verify' | 'invalid_param' | 'auth' | 'unknown'。

    'verify' = 风控临时拦截，不是账号失效。

    ⚠ 判定必须同时看 `code` 与**消息正文**里的错误码：
    客户端在「风控重试耗尽」后抛的是自己构造的文案
    （"710022004 风控临时拦截，重试 6 次仍未通过…"），此时 `code` 参数是空，
    只有正文里带 710022004。只看 code 会把它归成 unknown →
    连续 5 次后把账号 disabled，而它其实只是被临时拦了一下。
    """
    c = str(code or "")
    m = (msg or "").lower()
    d = (detail or "").lower()
    if c == ERR_FREQ_LIMITED or ERR_FREQ_LIMITED in (msg or "") or "访问频繁" in (msg or ""):
        return "freq"
    if c == ERR_RATE_LIMITED or ERR_RATE_LIMITED in (msg or "") or "rate limit" in m:
        # decision 里带 type=verify 时更明确，但该错误码本身就是风控验证
        return "verify"
    if c == ERR_INVALID_PARAM or "invalid param" in m:
        return "invalid_param"
    if c in ERR_AUTH or "login" in m or "auth" in m or "session" in m:
        return "auth"
    return "unknown"


def is_rate_limited(err: str) -> bool:
    return ERR_RATE_LIMITED in (err or "")


def extract_verify_scene(raw: str) -> str:
    """从错误 payload 里抠出 verify_scene，便于提示用户去哪里验证。"""
    import re
    m = re.search(r'\\?"verify_scene\\?":\s*\\?"([^"\\]+)', raw or "")
    return m.group(1) if m else ""

# ---------------------------------------------------------------- 会话凭据


@dataclass
class Identity:
    """从豆包客户端 CDP 采集的身份三元组，缺一不可。"""
    cookies: dict[str, str]
    device_id: str
    web_id: str
    pc_version: str = "2.38.8"
    runtime_version: str = "3.47.1"
    channel: str = "win"
    aid: str = "582478"

    def query(self) -> dict[str, str]:
        d = self.device_id
        return {
            "aid": self.aid, "channel": self.channel,
            "chromium_version": "147.0.7727.149",
            "client_platform": "pc_client", "device_id": d,
            "device_platform": "web", "doubao_device_platform": "desktop",
            "doubao_pc_version": self.pc_version, "fp": f"verify_{d}",
            "language": "zh", "os": "windows", "pc_version": self.pc_version,
            "pkg_type": "release_version", "real_aid": self.aid,
            "region": "CN", "runtime": "web", "runtime_version": self.runtime_version,
            "samantha_web": "1", "sys_region": "CN", "tea_uuid": d,
            "tz_name": "Asia/Shanghai", "use-olympus-account": "1",
            "version_code": "20800", "web_id": self.web_id,
        }

    def headers(self) -> dict[str, str]:
        return {
            "User-Agent": UA,
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "Accept-Language": "zh-CN,zh;q=0.9",
            "Origin": BASE,
            "Referer": f"{BASE}/chat/",
        }

    def cookie_header(self) -> str:
        return "; ".join(f"{k}={v}" for k, v in self.cookies.items())


# ---------------------------------------------------------------- 请求构造


def _uuid() -> str:
    return str(uuid.uuid4())


def _now_ms() -> int:
    return int(time.time() * 1000)


@dataclass
class Workspace:
    """工作模式的 agent 工作区参数。网关侧给固定占位值即可，
    服务端只把它当会话元数据回显（不需要真实存在）。"""
    device_name: str = "DESKTOP-DOUBAO"
    home_dir: str = "C:\\Users\\Public"
    workspace: str = "C:\\Users\\Public\\Doubao\\chats\\gw"
    agent_workspace: str = "C:\\Users\\Public\\Doubao\\agent_workspace"
    local_app_id: str = "582478"
    pwsh_version: str = "7.6.4"

    def agent_task_param(self, device_id: str) -> str:
        return json.dumps({
            "runtime_type": 2, "sandbox_auth_type": 2,
            "device_name": self.device_name, "folder_name": "",
            "local_app_id": self.local_app_id, "local_device_id": device_id,
            "workspace": self.workspace,
        }, ensure_ascii=False)

    def client_option(self, device_id: str) -> dict[str, Any]:
        return {
            "enable_sandbox": False,   # 网关侧不开本机 sandbox
            "os": "Windows",
            "agent_workspace": {
                "agent_workspace": self.agent_workspace,
                "local_skill_paths": [],
            },
            "workspace": self.workspace,
            "sandbox_auth_type": 2,
        }

    def task_input_json(self) -> str:
        return json.dumps({
            "agents_md": {"files": [], "state": 2},
            "schema_version": 1,
            "home_dir": self.home_dir,
            "project_context": {},
            "pwsh_version": self.pwsh_version,
            "localConnectors": [],
        }, ensure_ascii=False)


def build_payload(
    text: str,
    model: str = DEFAULT_MODEL,
    *,
    identity: Identity,
    conversation_id: str = "",
    local_conversation_id: str | None = None,
    effort: int | str = 0,
    char_budget: int = DEFAULT_CHAR_BUDGET,
    workspace: Workspace | None = None,
    history: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """构造 /chat/completion 请求体。

    首轮：conversation_id 为空、need_create_conversation=true。
    续轮：带 conversation_id、need_create_conversation=false。
    history 只在首轮生效（把上下文压进同一条 user 消息，避免服务端不认）。
    """
    ws = workspace or Workspace()
    ident = identity
    entry = CATALOG.resolve(model) or CATALOG.default()
    key = entry.key
    profile = entry.memory_profile or "300k_230"
    window = entry.window or 300000
    effort = clamp_effort_str(effort)

    local_conv = local_conversation_id or f"local_{_now_ms()}0015"
    lid, mid = _uuid(), _uuid()
    first = not conversation_id

    prompt = text
    if first and history:
        parts = []
        for m in history:
            role = m.get("role", "user")
            content = (m.get("content") or "").strip()
            if not content:
                continue
            label = {"system": "系统", "user": "用户", "assistant": "助手"}.get(role, role)
            parts.append(f"{label}：{content}")
        if parts:
            prompt = "\n\n".join(parts) + f"\n\n用户：{text}"

    # 固定预算与「窗口 × 比例」取小，两者都是上限
    budget = char_budget
    if window > 0:
        try:
            budget = min(budget, max(10_000, int(window * float(INPUT_WINDOW_RATIO))))
        except Exception:
            pass
    prompt, _trunc = truncate_text(prompt, budget)

    atp = ws.agent_task_param(ident.device_id)
    client_option = ws.client_option(ident.device_id)
    client_option["client_env_id"] = _uuid()
    if not first:
        client_option.pop("client_env_id", None)

    general_task_param = {
        "action": 0,
        "thread_local_message_id": [lid],
        "client_option": client_option,
        "runtime_type": 2,
        "agent_task_param": {
            "runtime_type": 2, "sandbox_auth_type": 2,
            "device_name": ws.device_name, "folder_name": "",
            "local_app_id": ws.local_app_id, "local_device_id": ident.device_id,
            "workspace": ws.workspace,
        },
        "server_do_compare": True,
        "task_input_json": ws.task_input_json(),
    }

    payload: dict[str, Any] = {
        "client_meta": {
            "local_conversation_id": local_conv,
            "conversation_id": conversation_id,
            "bot_id": DEFAULT_BOT_ID,
            "last_section_id": "",
            "last_message_index": None,
            "local_permissions": [
                {"permission_name": "ACCESS_COARSE_LOCATION", "status": 2},
                {"permission_name": "ACCESS_FINE_LOCATION", "status": 2},
                {"permission_name": "ACCESS_BACKGROUND_LOCATION", "status": 2},
            ],
        },
        "messages": [{
            "local_message_id": lid,
            "content_block": [{
                "block_type": 10000,
                "content": {
                    "text_block": {"text": prompt, "icon_url": "", "icon_url_dark": "",
                                   "summary": ""},
                    "pc_event_block": "",
                },
                "block_id": mid, "parent_id": "", "meta_info": [],
                "extra_info": {}, "append_fields": [],
            }],
            "message_status": 0,
        }],
        "option": {
            "send_message_scene": "",
            "create_time_ms": _now_ms(),
            "collect_id": "",
            "is_audio": False,
            "answer_with_suggest": False,
            "agent_mode": AGENT_MODE,
            "tts_switch": False,
            "need_deep_think": 10001,
            "click_clear_context": False,
            "from_suggest": False,
            "is_regen": False,
            "is_replace": False,
            "is_from_click_option": False,
            "is_from_click_softlink": False,
            "disable_sse_cache": False,
            "select_text_action": "",
            "is_select_text": False,
            "resend_for_regen": False,
            "scene_type": 0,
            "unique_key": mid,
            "start_seq": 0,
            "need_create_conversation": first,
            "conversation_init_option": {
                "project_id": "",
                "need_ack_conversation": first,
            },
            "conversation_init_ext": {
                "agent_task_param": atp,
                "model_item_key": key,
                "reasoning_effort": effort,
                "mode_id": MODE_ID,
            },
            "regen_query_id": [],
            "edit_query_id": [],
            "regen_instruction": "",
            "no_replace_for_regen": False,
            "message_from": 0,
            "shared_app_name": "",
            "shared_app_id": "",
            "sse_recv_event_options": {"support_chunk_delta": True},
            "support_lazy_fetch_stream": True,
            "is_ai_playground": False,
            "is_old_user": True,
            "general_task_param": general_task_param,
            "queue_client_state": {
                "queue_enabled": True, "queue_is_empty": True, "queue_submit_mode": 2,
            },
            "recovery_option": {
                "is_recovery": False,
                "req_create_time_sec": int(time.time()),
                "append_sse_event_scene": 0,
            },
            "message_storage_type": 0,
            "related_deleted_message_ids": {},
            "connector_info_list": [],
            "model_config": {
                "model_item_key": key,
                "model_extra_params": {
                    "memory_profile": profile,
                    "total_window_size": str(window),
                },
                "reasoning_effort": int(effort),
            },
            "aggregate_params": {
                "mention_skill_list": "[]",
                "mention_plugin_list": "[]",
                "mention_ext": "[{}]",
                "conversation_mode": str(CONVERSATION_MODE),
                "mode_id": MODE_ID,
                "model_item_key": key,
                "agent_mode": str(AGENT_MODE),
                "reasoning_effort": effort,
                "provider_id": "",
            },
            "conversation_mode": CONVERSATION_MODE,
        },
        "user_context": [],
        "ext": {
            "general_task_param": json.dumps({
                "action": 0,
                "thread_local_message_id": [lid],
                "client_option": client_option,
                "runtime_type": 2,
                "agent_task_param": {
                    "runtime_type": 2, "sandbox_auth_type": 2,
                    "device_name": ws.device_name, "folder_name": "",
                    "local_app_id": ws.local_app_id,
                    "local_device_id": ident.device_id,
                    "workspace": ws.workspace,
                },
                "server_do_compare": True,
                "task_input_json": ws.task_input_json(),
            }, ensure_ascii=False),
            "use_deep_think": "10001",
            "agent_mode": str(AGENT_MODE),
            "conversation_init_option": json.dumps({
                "project_id": "", "need_ack_conversation": first,
            }),
            "sub_conv_firstmet_type": "1",
            "collection_id": "",
            "is_finish": "1",
            "commerce_credit_config_enable": "0",
        },
    }
    return payload


def canonical(model: str) -> str:
    """把任意写法（id / slug / key / 别名）规范成目录里的对外 id。"""
    entry = CATALOG.resolve(model)
    return entry.name if entry else CATALOG.default().name


def resolve_model(model: str) -> str:
    """解析成上游 model_item_key。"""
    entry = CATALOG.resolve(model) or CATALOG.default()
    return entry.key


def model_entry(model: str):
    """拿到完整目录项（含 window / memory_profile）。"""
    return CATALOG.resolve(model) or CATALOG.default()


# ---------------------------------------------------------------- SSE 解析
#
# 实测（客户端 2.38.8，工作模式）三条并行的正文通道：
#   1) patch_object=111  patch_value.tts_content   ← 完整、逐帧增量，权威来源
#   2) event=CHUNK_DELTA patch_value.text          ← 只是 1) 的部分切片，会缺开头
#   3) block_type=10000  text_block.text           ← 零散片段，大量缺失
# 因此正文以 tts_content 为准，另两条仅在 1) 全程为空时兜底。
#
# 思考链：工作模式下 thinking_block 只带 UI 标题（finish_title/streaming_title），
# 真正的思考内容以 block_type=10000 + parent_id 的 text_block.summary 形式给出，
# 但它是**摘要**（"正在思考" / "整理Linux常用命令"），不是完整 CoT。


@dataclass
class Chunk:
    """一帧归一化后的产出。"""
    kind: str = ""            # text | thinking | end | error | conv
    text: str = ""
    conversation_id: str = ""
    section_id: str = ""
    finish_reason: str = ""
    error: str = ""
    raw_event: str = ""


@dataclass
class StreamState:
    conversation_id: str = ""
    section_id: str = ""
    # 正文：主通道 tts_content
    tts: list[str] = field(default_factory=list)
    # 备用通道（仅在主通道始终缺席时启用）
    deltas: list[str] = field(default_factory=list)
    blocks: list[str] = field(default_factory=list)
    # 思考摘要
    summaries: list[str] = field(default_factory=list)
    brief: str = ""
    finished: bool = False
    errors: list[str] = field(default_factory=list)
    _seen_summary: set[str] = field(default_factory=set)
    # 通道仲裁：unknown(未定) -> tts(主通道已接管) / delta(回退备用)
    mode: str = "unknown"
    # 看门狗：最后一次产出正文/思考的墙钟时间
    last_progress_at: float = field(default_factory=time.time)

    def text_so_far(self) -> str:
        """按优先级取正文：tts_content > CHUNK_DELTA > text_block > brief。"""
        for seq in (self.tts, self.deltas, self.blocks):
            s = "".join(seq)
            if s.strip():
                return s
        return self.brief

    def thinking_so_far(self) -> str:
        """思考摘要（去重、剔除占位文案），换行拼接。"""
        return "\n".join(self.summaries)

    def best_text(self) -> str:
        return self.text_so_far()

    def flush_fallback(self) -> list["Chunk"]:
        """流结束仍未见到主通道：把备用通道内容一次性补发。"""
        if self.mode != "unknown":
            return []
        seq = self.deltas or self.blocks
        if not seq:
            self.mode = "delta"
            return []
        self.mode = "delta"
        return [Chunk(kind="text", text="".join(seq))]


_PLACEHOLDER_SUMMARY = {"正在思考", "已思考", "思考中", "正在调度资源", ""}


def parse_sse(lines: Iterable[bytes | str], state: StreamState | None = None) -> Iterable[Chunk]:
    """把豆包 SSE 流转成归一化 Chunk 序列（生成器，边到边吐）。"""
    st = state or StreamState()
    ev: str | None = None
    data = ""
    for raw in lines:
        if raw is None:
            continue
        line = raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else raw
        if line.startswith("event:"):
            ev = line[6:].strip()
            continue
        if line.startswith("data:"):
            data += line[5:].strip()
            continue
        if line.strip() != "":
            continue
        # 空行 = 一帧结束
        if not ev:
            continue
        frame = _handle(ev, data, st)
        ev, data = None, ""
        for c in frame:
            yield c
        # 正文空闲看门狗：心跳/元数据帧不算产出，只有 text/thinking 会刷新
        if not st.finished and \
                time.time() - st.last_progress_at > STREAM_OUTPUT_IDLE_LIMIT:
            st.finished = True
            st.errors.append(f"stream output idle > {int(STREAM_OUTPUT_IDLE_LIMIT)}s")
            yield Chunk(kind="error",
                        error=f"上游 {int(STREAM_OUTPUT_IDLE_LIMIT)}s 未产出任何正文/思考（心跳仍活），"
                              "按空闲超时掐流；请重试或降低推理档位")
            return
        if st.finished:
            return


def _handle(ev: str, data: str, st: StreamState) -> list[Chunk]:
    out: list[Chunk] = []
    try:
        j = json.loads(data) if data else {}
    except Exception:
        j = {}

    if ev == "SSE_ACK":
        acm = j.get("ack_client_meta") or {}
        if acm.get("conversation_id"):
            st.conversation_id = acm["conversation_id"]
            out.append(Chunk(kind="conv", conversation_id=st.conversation_id))
        if acm.get("section_id"):
            st.section_id = acm["section_id"]
        return out

    # 备用通道 2：CHUNK_DELTA —— 先缓冲，主通道一旦接管就整段丢弃
    if ev == "CHUNK_DELTA":
        t = j.get("text") or ""
        if t and st.mode != "tts":
            st.deltas.append(t)
        return out

    if ev == "STREAM_CHUNK":
        for op in j.get("patch_op") or []:
            po = op.get("patch_object")
            pv = op.get("patch_value") or {}

            # 主通道：tts_content（完整、逐帧增量）
            if po == 111:
                t = pv.get("tts_content")
                if not t:
                    continue
                if st.mode != "tts":
                    st.mode = "tts"
                    # 主通道接管，之前缓冲的备用内容作废
                    st.deltas.clear()
                    st.blocks.clear()
                st.tts.append(t)
                st.last_progress_at = time.time()
                out.append(Chunk(kind="text", text=t))
                continue

            if po != 1:
                continue

            for cb in pv.get("content_block") or []:
                bt = cb.get("block_type")
                content = cb.get("content") or {}
                if bt == 10040:
                    # 只有 UI 标题，无实质内容
                    continue
                if bt != 10000:
                    continue
                tb = content.get("text_block") or {}
                summary = tb.get("summary")
                if summary and summary not in _PLACEHOLDER_SUMMARY \
                        and summary not in st._seen_summary:
                    st._seen_summary.add(summary)
                    st.summaries.append(summary)
                    st.last_progress_at = time.time()
                    out.append(Chunk(kind="thinking", text=summary))
                t = tb.get("text")
                if t and not cb.get("parent_id") and st.mode != "tts":
                    st.blocks.append(t)
        return out

    if ev == "SSE_REPLY_END":
        if j.get("end_type") == 1:
            mfa = j.get("msg_finish_attr") or {}
            st.brief = mfa.get("brief") or ""
            st.finished = True
            # 主通道始终没出现：把备用通道内容一次性补发
            out.extend(st.flush_fallback())
            out.append(Chunk(kind="end", finish_reason="stop"))
        return out

    if ev == "STREAM_ERROR":
        msg = j.get("error_msg") or data[:300]
        code = j.get("error_code")
        st.errors.append(f"{code}: {msg}")
        out.append(Chunk(kind="error", error=f"{code}: {msg}"))
        st.finished = True
        return out

    return out


# ---------------------------------------------------------------- OpenAI 映射


def to_openai_chunk(cid: str, model: str, delta: dict[str, str],
                    finish: str | None = None) -> dict[str, Any]:
    return {
        "id": cid,
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }


def to_openai_response(cid: str, model: str, content: str, reasoning: str,
                       conversation_id: str, usage: dict[str, int] | None = None) -> dict[str, Any]:
    msg: dict[str, Any] = {"role": "assistant", "content": content}
    if reasoning:
        msg["reasoning_content"] = reasoning
    return {
        "id": cid,
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "conversation_id": conversation_id,
        "choices": [{"index": 0, "message": msg, "finish_reason": "stop"}],
        "usage": usage or {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }
