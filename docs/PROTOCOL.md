# 豆包工作模式协议逆向报告

逆向对象：**豆包桌面客户端 2.38.8（Chromium 147.0.7727.149）**
逆向目标：`POST https://www.doubao.com/chat/completion`，`agent_mode=1`（工作模式）
实测日期：2026-11-26

---

## 0. 一句话结论

**不需要 `a_bogus` / `X-Bogus` / `msToken` 签名。** 只要拿到一套登录 Cookie
（`sessionid` 等）加 `device_id`、`web_id`，纯 HTTP POST 就能跑通工作模式，
支持流式、多轮、10 个模型切换。这是本项目与市面上多数"豆包逆向"项目的
根本差异 —— 它们都还在无头浏览器里跑 `frontierSign`。

---

## 1. 凭据获取路径

### 1.1 磁盘路线走不通（实测）

| 尝试 | 结果 |
|---|---|
| `shutil.copy2` 复制 Cookies 库 | `PermissionError [WinError 32]` —— 文件被独占 |
| `CreateFileW(FILE_SHARE_READ\|WRITE\|DELETE)` | 仍失败，`err=32`（ERROR_SHARING_VIOLATION） |
| `sqlite3` `file:...?immutable=1` | `unable to open database file`（打开阶段就拒绝） |

Chromium 在运行期间对 `User Data/Default/Network/Cookies` 持有独占锁，
任何共享模式的 `CreateFile` 都会被拒。且新版 Chromium 的
**App-Bound Encryption（v20）** 即便读到密文，也需要 elevation 服务才能解。

### 1.2 CDP 路线（采用）

给客户端加调试端口启动：

```powershell
taskkill /IM Doubao.exe /F
# 必须用 WMI Create 脱离当前 Job Object，否则子进程会被一起收走
Invoke-CimMethod -ClassName Win32_Process -MethodName Create `
  -Arguments @{ CommandLine = '"C:\Users\<u>\AppData\Local\Doubao\Application\app\Doubao.exe" --remote-debugging-port=30813 --remote-allow-origins=*' }
```

然后：

```python
# Cookie：Network.getCookies 含 HttpOnly，比 document.cookie 全
cookies = cdp.call("Network.getCookies", {"urls": ["https://www.doubao.com"]})["cookies"]

# device_id / web_id：都在 localStorage
device_id = json.loads(localStorage["client_device_info"])["deviceId"]   # 例：1234567890123456
web_id    = json.loads(localStorage["samantha_web_web_id"])["web_id"]    # 例：1234567890123456789
```

注意：`document.cookie` 在 `chrome://` 自定义协议页里会抛
`SecurityError: Access is denied`，所以必须用 `Network.getCookies`。

### 1.3 页面 target 选择

客户端同时开着 5 个 target：

```
page    doubao://doubao-launcher/chat?viewId=101     <- 启动器，不是聊天页
other   doubao://doubao-chat/cross-site-support/
page    doubao://doubao-background
page    doubao://doubao-chat/chat                    <- 真正的聊天页
iframe  https://www.doubao.com/drive-iframe/...
```

选错 target 会导致 `fetch` 被自定义协议接管，URL 变成
`chrome://doubao-chat/chat/completion?...` 而请求根本不发出。
判据：`url.rstrip("/").endswith("doubao-chat/chat")`。

---

## 2. 请求协议

### 2.1 完整 URL 参数（顺序敏感，但纯 HTTP 下顺序不影响）

```
POST https://www.doubao.com/chat/completion
  ?aid=582478
  &channel=win
  &chromium_version=147.0.7727.149
  &client_platform=pc_client
  &device_id=<DEVICE_ID>
  &device_platform=web
  &doubao_device_platform=desktop
  &doubao_pc_version=2.38.8
  &fp=verify_<DEVICE_ID>
  &language=zh
  &os=windows
  &pc_version=2.38.8
  &pkg_type=release_version
  &real_aid=582478
  &region=CN
  &runtime=web
  &runtime_version=3.47.1
  &samantha_web=1
  &sys_region=CN
  &tea_uuid=<DEVICE_ID>
  &tz_name=Asia/Shanghai
  &use-olympus-account=1
  &version_code=20800
  &web_id=<WEB_ID>
```

`device_id` 出现三次（`device_id` / `fp=verify_<id>` / `tea_uuid`），必须一致。

### 2.2 请求体骨架

```jsonc
{
  "client_meta": {
    "local_conversation_id": "local_<ms>0015",   // 客户端自造
    "conversation_id": "",                        // 首轮空；续轮填
    "bot_id": "7338286299411103781",
    "last_section_id": "",
    "last_message_index": null,
    "local_permissions": [ /* 三个 LOCATION 权限，status=2 */ ]
  },
  "messages": [{
    "local_message_id": "<uuid>",
    "content_block": [{
      "block_type": 10000,
      "content": {
        "text_block": { "text": "用户输入", "icon_url": "", "icon_url_dark": "", "summary": "" },
        "pc_event_block": ""
      },
      "block_id": "<uuid>", "parent_id": "", "meta_info": [], "extra_info": {}, "append_fields": []
    }],
    "message_status": 0
  }],
  "option": {
    "agent_mode": 1,                    // 工作模式
    "conversation_mode": 2,
    "need_deep_think": 10001,
    "mode_id": "3",                     // 工作任务
    "need_create_conversation": true,    // 首轮 true
    "conversation_init_ext": {
      "agent_task_param": "<JSON 字符串>",
      "model_item_key": "person-deepseek-v4-1-flash-261017",
      "reasoning_effort": "0",          // "0" 快速 / "5" 深度
      "mode_id": "3"
    },
    "model_config": {
      "model_item_key": "...",
      "model_extra_params": { "memory_profile": "300k_230", "total_window_size": "300000" },
      "reasoning_effort": 0             // 注意这里是 int
    },
    "aggregate_params": {
      "conversation_mode": "2", "mode_id": "3",
      "model_item_key": "...", "agent_mode": "1",
      "reasoning_effort": "0"           // 注意这里是 string
    },
    "general_task_param": { /* 见下 */ },
    "sse_recv_event_options": { "support_chunk_delta": true },
    ...
  },
  "ext": {
    "general_task_param": "<同一个对象的 JSON 字符串>",
    "use_deep_think": "10001",
    "agent_mode": "1",
    ...
  }
}
```

**三个坑：**

1. `model_item_key` 必须出现在 **三处**：`conversation_init_ext` / `model_config` / `aggregate_params`。
2. `reasoning_effort` 类型不一致：`model_config` 里是 **int**，另两处是 **string**。
3. `general_task_param` 在 `option` 里是**对象**，在 `ext` 里是**同一对象的 JSON 字符串**。

### 2.3 agent 工作区参数

```jsonc
"general_task_param": {
  "action": 0,
  "thread_local_message_id": ["<uuid>"],     // 与 messages[].local_message_id 一致
  "client_option": {
    "enable_sandbox": false,                 // 网关侧必须关，否则触发本机 sandbox
    "os": "Windows",
    "agent_workspace": { "agent_workspace": "...", "local_skill_paths": [] },
    "workspace": "...",
    "sandbox_auth_type": 2
  },
  "runtime_type": 2,
  "agent_task_param": {
    "runtime_type": 2, "sandbox_auth_type": 2,
    "device_name": "DESKTOP-DOUBAO", "folder_name": "",
    "local_app_id": "582478", "local_device_id": "<device_id>",
    "workspace": "..."
  },
  "server_do_compare": true,
  "task_input_json": "{\"agents_md\":{\"files\":[],\"state\":2},\"schema_version\":1,...}"
}
```

`workspace` 路径**不需要真实存在**，服务端只当会话元数据回显。

---

## 3. 响应协议（SSE）

### 3.1 事件序列

```
SSE_HEARTBEAT {}                         心跳
SSE_ACK       conversation_id/section_id 建会话回执
FULL_MSG_NOTIFY                          用户消息入库回执（回声，须丢弃）
STREAM_TIMEOUT_CONTROL                   超时控制参数
STREAM_MSG_NOTIFY                        首帧壳（model_id / agent_name）
STREAM_CHUNK  patch_op[]                 正文/思考/UI 增量
CHUNK_DELTA   {"text": "..."}            正文增量（不完整，见下）
SSE_REPLY_END end_type=1/2/3             收尾，end_type=1 带完整 brief
STREAM_ERROR  error_code/error_msg       错误
```

### 3.2 三条正文通道 —— 本项目最关键的发现

同一次回答，服务端同时推三路内容，但**只有一路是完整的**：

| 通道 | 位置 | 完整性（实测同一问题） |
|---|---|---|
| **A. `patch_object=111`** | `patch_value.tts_content` | **269 chars，完整** ✅ |
| B. `CHUNK_DELTA` | `patch_value.text` | 249 chars，**缺开头** |
| C. `block_type=10000` | `text_block.text` | **47 chars，大量缺失** ❌ |
| D. `SSE_REPLY_END` | `msg_finish_attr.brief` | 238 chars，去掉了 markdown 标记 |

同一问题的三个通道实测对比：

```
tts_content : '1. **ls** — 列出当前目录下的文件和子目录，`ls -lh` 可显示更易读的详细信息。
               2. **cd** — ...（共 269 字符，完整）'
text_block  : '1. **ls** — 列出当前目录下的文件和子目录，`ls -lh` 可显示更易读的详细信息'
              （只有第一行，47 字符）
brief       : 'ls  — 列出当前目录下的文件和子目录， ls -lh  可显示更易读的详细信息。 cd  — ...'
              （238 字符，markdown 反引号被剥离）
```

**为什么 `text_block` 会缺？** 因为 `patch_type=1` 在豆包协议里是
"增量追加"，但服务端对 10000 块做了**合并推送**（一个 patch 里塞多个 token），
而 UI 侧是整块替换渲染，所以只发首块+末块就够它显示了。
`tts_content` 是给语音合成用的，必须逐字对齐，反而成了最可靠的正文源。

**结论：正文以 `patch_object=111` 的 `tts_content` 为准，其余三路只在 A 完全缺席时兜底。**

### 3.3 通道仲裁逻辑（本项目实现）

```
mode = "unknown"
收到 tts_content  -> mode = "tts"，清空之前缓冲的 delta/block
收到 CHUNK_DELTA  -> mode != "tts" 时缓冲（不立即吐）
收到 text_block   -> mode != "tts" 且无 parent_id 时缓冲
流结束仍在 unknown -> flush 缓冲内容
```

这样可以做到：主通道在就完美流式，主通道缺席（如某些模型/场景）自动降级。

### 3.4 思考链

**工作模式下拿不到完整 CoT。** 实测：

- `block_type=10040` 的 `thinking_block` 只含 UI 标题字段：
  `finish_title`（"已思考"）、`streaming_title`（"正在思考"/"正在调度资源"）、
  `unfold_streaming_title`、`icon_url`。**没有 `content`/`text` 字段。**
- 真正的思考内容以 `block_type=10000` + `parent_id` 指向 10040 块的形式给出，
  但字段是 `text_block.summary`，且内容是**摘要**：
  `"正在思考"` / `"整理Linux常用命令"` / `"获取根号2无理数证明"`。

所以本网关把 `summary`（去掉占位文案、去重）映射到 OpenAI 的
`reasoning_content`，语义上标注为"思考摘要"而非完整思维链。

### 3.5 多轮续接

- 首轮：`client_meta.conversation_id=""`、`option.need_create_conversation=true`
- `SSE_ACK.ack_client_meta.conversation_id` 返回会话 ID（如 `38456700976137986`）
- 续轮：`conversation_id` 填回，`need_create_conversation=false`，
  `conversation_init_option.need_ack_conversation=false`
- 实测续轮能正确回忆上一轮内容

---

## 3.6 风控：`710022004` 的真相

这是本项目踩得最深的一个坑。表面上它叫 `rate limited`，实际是字节风控系统
（`shark_admin`）的**临时拦截**：

```json
{
  "error_code": 710022004,
  "error_msg": "rate limited",
  "extra": {
    "ack": "1",
    "decision": "{\"code\":\"10000\",\"from\":\"shark_admin\",\"type\":\"verify\",
                   \"subtype\":\"semantic_reasoning\",\"region\":\"cn\",
                   \"verify_scene\":\"doubao_message_web\",
                   \"server_sdk_env\":\"{\\\"idc\\\":\\\"lf\\\",\\\"region\\\":\\\"CN\\\"}\",
                   \"log_id\":\"202611262132075DA7926B545EF15ECE9B\",
                   \"detail\":\"Vu05l1x9...\"}"
  }
}
```

关键字段：`from: shark_admin`（字节风控平台）、`type: verify`、
`subtype: semantic_reasoning`、`verify_scene: doubao_message_web`。

### 实测行为

| 观察 | 结论 |
|---|---|
| 偶发命中，**下一次请求通常就通过** | 是临时拦截，不是封禁 |
| 客户端收到后**立即重发**，第二条 200 正常出字 | 官方自己的处理方式就是重试 |
| 浏览器内 `fetch` 与纯 HTTP 同样可能命中 | 与签名/指纹无关 |
| 不会累计惩罚，不影响账号 | 不需要重新登录、不需要换号 |
| 客户端偶有弹图片点选验证码 | 极少见；正常重试即可绕过 |

### 网关的处理（关键）

**自动短间隔重试**，和客户端行为一致：

```python
# client.py
VERIFY_RETRY_DELAYS = (0.8, 1.5, 3.0, 5.0)
```

重试的安全前提：只在**尚未向下游吐出任何内容**时重试
（此时 state 里没有正文，重发不会造成重复输出）。
一旦已经流式输出过正文，就不再重试，如实上报。

```python
# pool.py
VERIFY_COOLDOWN = 3.0   # 只做极短冷却，避免同一瞬间连撞
```

- **不停用账号**、不做长冷却 —— 它自己会好
- 连续重试仍失败时返回 429 + `code: verification_required`，
  消息明确写"稍后重试即可，不影响账号"
- `POST /admin/limits/reset` 可手动清冷却

### 判断错误类型的实用方法

```python
import re
scene = re.search(r'\\?"verify_scene\\?":\s*\\?"([^"\\]+)', raw)
# -> "doubao_message_web"
```

看到 `shark_admin` + `type=verify` → 直接重试，不要浪费时间做退避分析。

---

## 4. 模型清单

### 4.1 权威来源：客户端预取目录

**不要硬编码模型列表。** 客户端全局对象里已经预取好完整目录：

```
_CHAT_APP_.PREFETCHED_DATA.chat_layout.actionBarBriefList
  .modeSelectData.modeSelectConfig.menu_item_list[]
```

每项字段：

| 字段 | 含义 | 示例 |
|---|---|---|
| `name` | 客户端显示名 | `DeepSeek V4.1 Flash` / `GLM 5.4` |
| `model_item_key` | 上游真实 key | `person-deepseek-v4-1-flash-261017` |
| `item_id` | 计费/档位 id | `9` / `5` / `10001` |
| `menu_type` | 同 item_id（部分项一致） | `10001` |
| `default_mode` | **`"3"` = 工作模式；`"1"` = 对话模式** | `"3"` |
| `model_extra_params.memory_profile` | 记忆档位 | `300k_230` / `256k` |
| `model_extra_params.total_window_size` | 上下文窗口 | `300000` / `256000` |
| `tag_list` | 标签 | `[{"type":6,"text":"小额免费"}]` |

**筛选规则**：只保留 `default_mode == "3"`。

`"1"` 的两项是「快速」(`model_item_key="0"`) 和「专家」(`="3"`) ——
它们属于**对话模式**的思考档位，不是工作模式模型，必须排除。

### 4.2 实测目录（2026-11-27，共 14 个）

| 客户端显示名 | slug | 上游 key | 窗口 | profile |
|---|---|---|---|---|
| 豆包 2.1 Auto | `豆包-2-1-auto` | `9` | 256k | — |
| 豆包 2.1 Lite | `豆包-2-1-lite` | `seed-lite-7b` | 256k | `256k` |
| 豆包 2.1 Pro | `豆包-2-1-pro` | `5` | 256k | — |
| DeepSeek V4.1 Flash | `deepseek-v4-1-flash` | `person-deepseek-v4-1-flash-261017` | 300k | `300k_230` |
| DeepSeek V4 Pro | `deepseek-v4-pro` | `person-deepseek-v4-pro-ga-260813` | 300k | `300k_230` |
| GLM 5.4 | `glm-5-4` | `person-glm-5-4` | 300k | `300k_230` |
| GLM 5.3 | `glm-5-3` | `person-glm-5-3-261111` | 300k | `300k_230` |
| GLM 5.3 Flash | `glm-5-3-flash` | `person-glm-5-3-flash-261111` | 300k | `300k_230` |
| Kimi K3 | `kimi-k3` | `person-kimi-k3-261111` | 300k | `300k_230` |
| Kimi K3.1 Pro | `kimi-k3-1-pro` | `person-kimi-k3-1-pro-261111` | 300k | `300k_230` |
| Kimi K3.1 Pro 高速 | `kimi-k3-1-pro-高速` | `person-kimi-k3-1-pro-highspeed-261111` | 300k | `300k_230` |
| Qwen 4 Max | `qwen-4-max` | `person-qwen4-max` | 300k | `300k_230` |
| Qwen 3.8 Max | `qwen-3-8-max` | `person-qwen3-8-max` | 300k | `300k_230` |
| Qwen 3.8 Flash | `qwen-3-8-flash` | `person-qwen3-8-flash` | 300k | `300k_230` |

**`GLM 5.4`、`Qwen 4 Max`、`Qwen 3.8 Max`、`Qwen 3.8 Flash` 只有动态发现才能拿到** ——
2026-11-26 手工探测的清单里完全没有它们。这就是为什么必须动态发现而不是硬编码。

### 4.3 读取方式（CDP）

```javascript
// 在客户端页面上下文执行
const app = globalThis._CHAT_APP_;
// 递归找 menu_item_list（路径可能随版本变，所以递归而不是写死路径）
```

递归而不用固定路径的原因：不同版本的路径层级会变（实测当前是
`PREFETCHED_DATA.chat_layout.actionBarBriefList.modeSelectData.modeSelectConfig`，
旧版本可能在 `chatInputStore.modeSelectConfigs`）。

### 4.4 目录来源优先级

```
客户端动态发现（启动时 / POST /admin/models/refresh）
  → data/models.json 缓存（跨重启复用）
    → 内置兜底清单（客户端不在线时）
```

`GET /admin/status` 的 `models.source` 显示当前来源：
`client` / `cache:client` / `fallback`。

---

## 5. 与主流开源项目的差异

| 项目 | 签名方案 | 本项目对比 |
|---|---|---|
| [wangchuxiaoji-oss/doubao2api](https://github.com/wangchuxiaoji-oss/doubao2api) | Playwright 页面内 fetch 让 hook 注入 `a_bogus` | 纯 HTTP，无浏览器 |
| [lzA6/doubao-2api](https://github.com/lzA6/doubao-2api) | Playwright 调 `frontierSign` | 同上 |
| [yyydsz/doubao2api](https://github.com/yyydsz/doubao2api) | 抓包 Cookie 直连 | 同为纯 HTTP，但它是 Go，无面板/单文件 |
| [marsma-101/dsh-doubao-connect](https://github.com/marsma-101/dsh-doubao-connect) | CDP 借 `bdms.frontierSign` 现算 | 本项目验证了**签名根本不需要** |

验证过程：`window.bdms.frontierSign('/chat/completion?...')` 确实返回
`{"X-Bogus": "fk6nM0vOhmPgV3Xc"}`，但**不签名的纯 HTTP 请求同样 200 并正常返回正文**。
签名只在客户端某些风控路径下被强制，工作模式端点不校验。

---

## 5.1 会话删除（客户端内无对话）

```
POST /samantha/im/conversation/batch_delete
Header: Agw-Js-Conv: str
Body:   {"conversation_ids": ["38456702139881730"], "delete_all": false}
->      {"data": null, "code": 0, "msg": "", "message": ""}
```

实测可用。对照：

| 端点 | 结果 |
|---|---|
| `/samantha/im/conversation/batch_delete` | **`code: 0` 成功** ✅ |
| `/alice/conversation/archive` | `code: 710010703 系统错误` ❌ |
| `/alice/conversation/clear` | 清空消息，不删会话 |

删完对 `/alice/conversation/list` 验证：连跑 30+ 次对话后返回 **0 个会话**。

JS 契约（`fl0.d0b7c4451e.js`）：

```js
AGWBatchDeleteConversation(e, t) {
  let i = e || {},
      r = this.genBaseURL("/samantha/im/conversation/batch_delete"),
      s = {conversation_ids: i.conversation_ids, delete_all: i.delete_all};
  return this.request({url: r, method: "POST", data: s}, t)
}
```

**注意**：删了会话服务端就不保留上下文。`ephemeral=true` 时网关必须把完整历史
压进请求 —— 这对 agent 客户端（Claude Code / Codex）天然吻合，它们本来每轮重发全量。

---

## 5.2 签到协议

### 签到状态（权威判据）

```
POST /alice/ug/campaign/quota/records/
Header: Agw-Js-Conv: str
Body:   {}                     （翻页用 {"has_more": true}）

-> {"code": 0, "data": {
      "has_more": false,
      "records": [{
        "amount": "200",              // 字符串，注意可能带千分位
        "create_time_ms": 1795697410000,
        "record_id": "7712461595800456446",
        "source_platform": "pc",
        "task_code": "daily_signin",  // ← 签到记录就是它
        "task_name": "活动奖励",
        "unit": "POINT"
      }]
    }}
```

**这是判断"今天签过没"最可靠的接口**，比 landing 页可靠得多（后者在部分账号上恒失败）。

### 签到动作

```
POST /alice/ug/campaign/landing/checkin
Header: Agw-Js-Conv: str
Body:   {"scene": "<campaignGroupCode>"}

成功: {"code": 0, "data": {"checked_in": true, "continuous_days": 2,
                           "idempotent": false, "reward_amount": 200,
                           "reward_code": "quota_grant"}}
已签: {"code": 710010702, "msg": "系统错误", "message": "system error"}
```

JS 契约（`s2-ug-sidebar-popup-host.f9ab1df9bb.js`）：

```js
a: async e => {
  let {campaignGroupCode: a} = e,
      n = await i.DailyCheckIn({scene: a || void 0});   // ← scene = campaignGroupCode
  s(n.code, n.msg),
  !(null == (t = n.data) ? void 0 : t.checked_in)
    && throw Error(n.msg || "daily check-in did not complete");
  return n.data
}
```

**`710010702` 的真实语义是「今日已签到」，不是故障。** 判定必须交叉验证 records：

```
1. 查 records，今日有 daily_signin  -> already（直接返回，不发签到请求）
2. 没有                              -> 发签到
3. 签到返回 710010702                -> 再查 records
     有记录 -> already（附到账时间/金额）
     无记录 -> failed（活动未对本账号开放）
```

只按返回码判断会把每天的正常幂等结果误报成失败。

### 额度

```
POST /alice/commerce/sale/subscription/quota/summary/
Header: Agw-Js-Conv: str
Body:   {}

-> data.incentive_quota_section.window_limit_groups[].window_limits[].used_percent
   data.current_subscription.display.short_name   ("免费体验" / 等)
```

### 踩过的坑

| 现象 | 原因 |
|---|---|
| `landing/get` 恒 `710010702` | 该页在当前账号不可用，**别依赖** |
| `v3/detail/` 恒 `code:1 invalid param` | 需要 landing 下发的 `campaign_group_code` |
| `/alice/ug/*` 全部 `710010702` | **缺 `Agw-Js-Conv: str` 头** |
| `app/v1/detail/` 返回 `710010101 no permission` | 需小程序/App 端身份 |
| `archive` 返回 `710010703` | 归档接口不可用，用 `batch_delete` |
| `total_amount` 解析出错 | 可能是 `"1,000"` 这种带千分位的字符串 |

---

## 5.3 三协议端点设计

三个端点共用同一条 chat 管道，只有「入站解析」和「出站翻译」不同：

```
/v1/chat/completions ─┐
/v1/responses        ─┼─> ChatRequest ─> 号池选号 ─> client.stream() ─┬─> OpenAI chunk
/v1/messages         ─┘                                             ├─> Responses event
                                                                     └─> Anthropic block
```

关键实现约束：

1. **SSE 负载必须带 `data: ` 前缀**。缺前缀时 eventsource 解析器会把事件当未知字段
   丢弃、以空 data 派发 —— curl 和子串断言都测不出，只有真实客户端会暴露。
2. **Anthropic 错误形状恒定** `{"type":"error","error":{...}}`，不因缺 `anthropic-version` 头而变。
3. **Anthropic 需要显式管理 content block index**：thinking 和 text 是两个 block，
   切块时必须先 `content_block_stop` 再 `content_block_start`。
4. **`/v1/models` 双形状**：按 `anthropic-version` 头决定返回 OpenAI 列表还是 Anthropic 列表，
   鉴权同时接受 `Authorization: Bearer` 和 `x-api-key`。
5. **`response.completed` 必须带 usage**，否则 Codex 这类客户端会计量失败。

---

## 6. 已知限制

1. **不支持 Function Calling / Tool Use** —— 豆包工作模式协议没有 tools 字段。
   不能当 coding agent 后端。
2. **思考链只有摘要**，不是完整 CoT（见 §3.4）。
3. **无 usage 统计** —— SSE 不返回 token 数，网关按字符 ÷1.7 粗估。
4. **Cookie 会过期** —— `sessionid` 有有效期，失效后需重新采集。
   网关的 `/admin/accounts/refresh` 可重新采集。
5. **图片/文件输入未实现** —— 本次只逆向文本对话。附件走
   `block_type=10052`（attachment_block）与独立的 TOS 上传流程。
6. **必须保持客户端登录** —— 凭据源头是客户端会话。

---

## 7. 复现步骤

```bash
# 1. 带调试口启动豆包（会自动 kill 现有进程）
python -m doubao_gw.identity --save

# 2. 起网关
python -m doubao_gw --port 7866

# 3. 调用
curl http://127.0.0.1:7866/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"deepseek-v4-flash","messages":[{"role":"user","content":"你好"}]}'
```

探针脚本保留在 `probe/` 目录，按 `cookie_dump3.py` → `probe_https.py` →
`golden.py` → `analyze_frames.py` 顺序可完整复现逆向过程。
