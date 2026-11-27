# doubao-gw

<div align="center">

[![Build](https://github.com/citie114514/doubao-gw/actions/workflows/build.yml/badge.svg)](https://github.com/citie114514/doubao-gw/actions/workflows/build.yml)
[![GHCR](https://img.shields.io/badge/ghcr.io-doubao--gw-blue?logo=docker)](https://github.com/citie114514/doubao-gw/pkgs/container/doubao-gw)
[![amd64](https://img.shields.io/badge/arch-amd64%20%7C%20arm64-green)](https://github.com/citie114514/doubao-gw)
[![Python](https://img.shields.io/badge/python-3.10--3.13-3776ab?logo=python&logoColor=white)](https://github.com/citie114514/doubao-gw)
[![License](https://img.shields.io/badge/license-MIT-yellow)](./LICENSE)

</div>

把**豆包桌面客户端「工作模式」**包装成三协议兼容网关：`/v1/chat/completions`、`/v1/responses`、`/v1/messages`。

> **核心结论：不需要 `a_bogus` / `X-Bogus` / `msToken` 签名。**
> 只要一套登录 Cookie + `device_id` + `web_id`，纯 HTTP 直连即可。
> 市面上几乎所有的豆包逆向项目都还在无头浏览器里跑 `frontierSign` —— 实测那是多余的。

---

## 特性

| 项 | 说明 |
|---|---|
| **模型与客户端一致** | 从客户端 `_CHAT_APP_` 动态发现工作模式模型目录，**不硬编码** |
| **管理面板** | `/panel`：概览 / 账号 / 登录 / 签到 / 模型 / 日志 / 测试台 / 设置（热生效） |
| **推理档位 0-5** | OpenAI `reasoning_effort` / Anthropic `thinking.effort` / 面板默认档，全链路映射 |
| **三协议端点** | OpenAI Chat / OpenAI Responses（Codex 直连）/ Anthropic Messages（Claude Code 直连），共用同一管道 |
| **零签名** | 纯 HTTP POST，无 Playwright / 无浏览器 / 无 JS 引擎 |
| **零原生依赖** | 只有 requests + websocket-client（纯 Python）→ **amd64 / arm64 同一份镜像** |
| **零 Web 框架** | 只用 Python 标准库 `http.server` |
| **客户端内无对话** | 每轮用完即删豆包侧会话（`batch_delete`），会话列表恒为空 |
| **提示词透传** | agent 客户端（Claude Code / Codex）的 system 原文逐字保留 |
| **自动签到** | 每日定点签到 + 记录校验，`710010702` 不误判为失败 |
| **号池** | 多账号轮询 + 粘性会话 + 分级冷却 + 节流 |
| **凭据自动采集** | 从豆包客户端 CDP 调试口读 Cookie 与设备标识 |
| **多架构部署** | Docker（`linux/amd64` + `linux/arm64`）+ compose + GHCR |

---

## 管理面板

浏览器打开 `http://127.0.0.1:9090/panel`（容器部署为 `http://<设备IP>:7865/panel`）。

八个视图，对齐 workbuddy2api 面板并按豆包差异裁剪：

| 视图 | 功能 |
|---|---|
| **概览** | 账号/模型/请求数/成功率/字符数/平均耗时 KPI，按模型与协议分布，今日签到状态 |
| **账号** | 号池表格（状态/失败/风控计数/冷却倒计时），停用/启用/移除，CDP 刷新凭据，清冷却 |
| **登录** | 方式 A CDP 导入（轮询进度）；方式 B 二维码（纯 HTTP 可取码，确认环节需浏览器 SDK） |
| **签到** | 各账号今日签到状态、活动额度条、手动签到、签到历史 |
| **模型** | 动态目录（显示名/slug/窗口/profile/标签），一键从客户端刷新 |
| **日志** | 最近 200 条请求（协议/模型/状态/字符/耗时/账号/会话），临时会话删除记录 |
| **测试台** | 模型下拉 + **推理档位下拉（0-5）** + 流式逐字渲染 + 可中断 + 首字延迟统计 |
| **设置** | 提示词模式/默认模型/**默认推理档**/临时会话/签到时点/节流/API Key —— 保存热生效，无需重启 |

网关设置了 API Key 时，面板会先要求输入（存浏览器 localStorage）。

## 推理档位（reasoning_effort 0-5）

豆包工作模式的 `reasoning_effort` 是 **0-5 整数档**（客户端「高」= 5）。
网关把三协议的推理入参统一收敛到这个档位：

| 入口 | 写法 | 映射 |
|---|---|---|
| OpenAI Chat | `reasoning_effort: 5` 或 `"high"` | 数字直用；`minimal/low/medium/high` → 0/2/3/5 |
| OpenAI Responses | `reasoning.effort: "high"` | 同上 |
| Anthropic | `thinking: {type:"enabled", effort: 3}` | enabled 且未给 effort → 5 |
| 模型名后缀 | `-think` → 5、`-expert` → 4 | 向后兼容 |
| 面板默认档 | 设置页 `default_reasoning_effort` | 以上都未指定时生效 |

优先级：body 显式参数 > 模型名后缀 > 面板默认档。

## 模型目录：与客户端保持一致

**不硬编码模型列表。** 每次启动从客户端读取真实目录：

```
_CHAT_APP_.PREFETCHED_DATA.chat_layout.actionBarBriefList
  .modeSelectData.modeSelectConfig.menu_item_list[]
```

筛选规则：**只保留 `default_mode == "3"` 的项** —— 这就是工作模式里能选的模型
（`"1"` 的「快速」「专家」属于对话模式，不是工作模式模型）。

实测（2026-11-27）发现的 14 个：

| 客户端显示名（= 对外 id） | slug | 上游 key | 窗口 |
|---|---|---|---|
| 豆包 2.1 Auto | `豆包-2-1-auto` | `9` | 256k |
| 豆包 2.1 Lite | `豆包-2-1-lite` | `seed-lite-7b` | 256k |
| 豆包 2.1 Pro | `豆包-2-1-pro` | `5` | 256k |
| DeepSeek V4.1 Flash | `deepseek-v4-1-flash` | `person-deepseek-v4-1-flash-261017` | 300k |
| DeepSeek V4 Pro | `deepseek-v4-pro` | `person-deepseek-v4-pro-ga-260813` | 300k |
| GLM 5.4 | `glm-5-4` | `person-glm-5-4` | 300k |
| GLM 5.3 | `glm-5-3` | `person-glm-5-3-261111` | 300k |
| GLM 5.3 Flash | `glm-5-3-flash` | `person-glm-5-3-flash-261111` | 300k |
| Kimi K3 | `kimi-k3` | `person-kimi-k3-261111` | 300k |
| Kimi K3.1 Pro | `kimi-k3-1-pro` | `person-kimi-k3-1-pro-261111` | 300k |
| Kimi K3.1 Pro 高速 | `kimi-k3-1-pro-高速` | `person-kimi-k3-1-pro-highspeed-261111` | 300k |
| Qwen 4 Max | `qwen-4-max` | `person-qwen4-max` | 300k |
| Qwen 3.8 Max | `qwen-3-8-max` | `person-qwen3-8-max` | 300k |
| Qwen 3.8 Flash | `qwen-3-8-flash` | `person-qwen3-8-flash` | 300k |

> 注意 `GLM 5.4` / `Qwen 4 Max` / `Qwen 3.8 Max` / `Qwen 3.8 Flash` 是**动态发现才拿到的** ——
> 硬编码清单会漏掉它们。豆包随时上下模型，这就是为什么必须动态发现。

### 三种写法都能调

```python
model="DeepSeek V4.1 Flash"                    # 客户端显示名（推荐）
model="deepseek-v4-1-flash"                    # slug
model="person-deepseek-v4-1-flash-261017"      # 上游原始 key
```

还支持别名（`doubao` / `deepseek` / `auto` / `deepseek-v4-flash` 等）与
`-think` / `-expert` 后缀（同一模型，启用深度思考）。

### 目录来源优先级

```
客户端动态发现（启动时）  →  data/models.json 缓存  →  内置兜底清单
```

`GET /admin/status` 的 `models.source` 会显示当前用的是哪个（`client` / `cache:client` / `fallback`）。

手动刷新：

```bash
curl -X POST http://127.0.0.1:9090/admin/models/refresh
python -c "from doubao_gw.models import CATALOG; print(CATALOG.refresh())"
```

---

## 部署

### 方式一：Docker（推荐，amd64 + arm64 同一份镜像）

```bash
cp .env.example .env          # 按需改 API key 等
docker compose up -d
curl http://127.0.0.1:9090/health
```

**首次必须导入凭据**（容器里没有豆包客户端，CDP 采集只能在宿主机跑）：

```bash
# Linux / macOS
./scripts/import-credentials.sh

# Windows
.\scripts\import-credentials.ps1
```

脚本会：采集凭据 → 刷新模型目录 → 重启容器。

### 方式二：GHCR 镜像（免克隆免构建）

```bash
mkdir -p data config
docker run -d --name doubao-gw \
  -p 127.0.0.1:9090:9090 \
  -e TZ=Asia/Shanghai \
  -e DOUBAO_ADMIN_LOOPBACK_ONLY=0 \
  -v ./data:/app/data -v ./config:/app/config \
  ghcr.io/citie114514/doubao-gw:latest
```

镜像 tag 规则：`main` 分支推 `latest` / `main` / `sha-xxxxxxx`；
打 `v*` tag 额外发 `1.2.3` / `1.2` / `1`。

### 方式三：源码（开发调试）

```bash
pip install -r requirements.txt
python run.py                 # 启动时自动刷新模型目录
python run.py --no-refresh    # 跳过动态发现，用缓存
```

### 架构支持

| 平台 | 状态 | 说明 |
|---|---|---|
| `linux/amd64` | ✅ | CI 构建 |
| `linux/arm64` | ✅ | CI 构建（QEMU 模拟，纯 Python 无需交叉编译） |
| Windows x64/arm64 | ✅ | 源码直接跑 |
| macOS Intel / Apple Silicon | ✅ | 源码直接跑 |

**为什么 arm64 天然可用**：全部依赖是纯 Python（`requests` + `websocket-client`），
没有任何 C 扩展或平台二进制。CI 里用 `docker/setup-qemu-action` 即可出 arm64 镜像，
不需要 `build-essential`、不需要交叉编译工具链。

验证 arm64 清单：

```bash
docker buildx imagetools inspect ghcr.io/citie114514/doubao-gw:latest
# 应看到 linux/amd64 与 linux/arm64 两个 manifest
```

---

## 快速开始（源码）

### 1. 采集凭据

需要豆包桌面客户端处于**登录状态**。脚本会自动以调试端口重启它：

```bash
python -m doubao_gw.identity --save
```

> 为什么走 CDP：Chromium 运行期对 `User Data/Default/Network/Cookies` 持有**独占锁**，
> `CreateFile(FILE_SHARE_ALL)` 也会被拒（err=32）。客户端自己的 DevTools 口是唯一稳定来源。

### 2. 启动

```bash
python run.py
```

```
======================================================================
  doubao-gw 已启动   http://127.0.0.1:9090
----------------------------------------------------------------------
  三协议端点（同一管道，选号/熔断/用量全部继承）：
    OpenAI Chat        http://127.0.0.1:9090/v1/chat/completions
    OpenAI Responses   http://127.0.0.1:9090/v1/responses         (Codex 直连)
    Anthropic Messages http://127.0.0.1:9090/v1/messages          (Claude Code 直连)
----------------------------------------------------------------------
  API key      (未设置，无需认证)
  提示词透传   passthrough
  临时会话     开启 — 豆包客户端内不留对话
  定时签到     每天 9 点（pc_incentive_task_mvp_v3）
----------------------------------------------------------------------
  工作模式模型 14 个（来源 client，与客户端一致）
    豆包 2.1 Auto              256k  -
    豆包 2.1 Lite              256k  256k
    豆包 2.1 Pro               256k  -
    DeepSeek V4.1 Flash      300k  300k_230  *
    GLM 5.4                  300k  300k_230
    Qwen 4 Max               300k  300k_230
    ...
======================================================================
```

### 3. 客户端接入

**OpenAI SDK**

```python
from openai import OpenAI
c = OpenAI(base_url="http://127.0.0.1:9090/v1", api_key="any")
r = c.chat.completions.create(model="DeepSeek V4.1 Flash",
                              messages=[{"role": "user", "content": "你好"}])
print(r.choices[0].message.content)
```

**Codex（Responses wire API）**

```toml
# config.toml
model_provider = "doubao"
model = "DeepSeek V4.1 Flash"
wire_api = "responses"

[model_providers.doubao]
base_url = "http://127.0.0.1:9090/v1"
env_key = "DOUBAO_API_KEY"
```

**Claude Code（Anthropic）**

```bash
export ANTHROPIC_BASE_URL=http://127.0.0.1:9090
export ANTHROPIC_AUTH_TOKEN=any          # 或 ANTHROPIC_API_KEY 走 x-api-key
export ANTHROPIC_MODEL="DeepSeek V4.1 Flash"
claude
```

---

## 三协议端点

| 维度 | `/v1/chat/completions` | `/v1/responses` | `/v1/messages` |
|---|---|---|---|
| 输入 | `messages[]`（支持 `content` 数组） | `instructions` + `input`（字符串或 item 数组） | `system` + `messages[]`（容忍 `role:"system"`） |
| 工具回放 | — | `function_call` / `function_call_output` | `tool_use` / `tool_result` |
| 推理 | `reasoning_effort` | `reasoning.effort` | `thinking.type` |
| 流式 | `chat.completion.chunk` → `[DONE]` | `response.created` → `output_text.delta` → `response.completed` | `message_start` → `content_block_delta` → `message_stop` |
| 思维链 | `reasoning_content` | `reasoning` 输出项 | `thinking` block |
| 计量 | `usage` | `usage.output_tokens_details.reasoning_tokens` | `usage.output_tokens` |
| 鉴权 | `Authorization: Bearer` | 同左 | `x-api-key` 或 Bearer |
| 错误形状 | OpenAI `{"error":{...}}` | 同左 | 恒 Anthropic `{"type":"error","error":{...}}` |

`/v1/models` 按 `anthropic-version` 头切形状（Anthropic SDK 调用时返回 Anthropic 列表形状），并同时接受 `x-api-key`。

**所有 SSE 负载都带规范 `data:` 前缀。** 缺前缀时 eventsource 解析器会把事件当未知字段丢弃、以空 data 派发 —— curl 和子串断言都测不出，只有真实客户端会暴露。

---

## 客户端内无对话

每轮请求结束后调 `POST /samantha/im/conversation/batch_delete` 把豆包侧会话删掉：

```json
{"conversation_ids": ["<id>"], "delete_all": false}
```

实测结果：跑了 30+ 次请求后，服务端 `/alice/conversation/list` 返回 **0 个会话**。

**代价与取舍**：删了会话，服务端就不再保留上下文，所以 `ephemeral=true` 时
网关必须把完整历史压进请求。这对 agent 客户端（Claude Code / Codex）是**天然吻合**的
——它们本来每轮就重发完整历史。

想用服务端原生多轮（保留上下文但会在客户端留对话）：

```bash
DOUBAO_EPHEMERAL=0 python run.py
```

---

## 提示词透传

豆包工作模式协议里**没有 system 角色**（`messages[].content_block` 只有 `block_type=10000`），
所以「透传」的落地方式是明确分段前置，原文一字不改：

```
=== 系统提示词（来自调用方，原样透传） ===
<客户端 system 原文，逐字不改>
=== 系统提示词结束 ===

<用户输入>
```

| 模式 | 行为 |
|---|---|
| `passthrough`（默认） | 客户端 system 原文逐字保留，不裁剪不改写 |
| `append` | 客户端 system + 网关自有提示词，两者都保留 |
| `custom` | 用网关自有提示词替换客户端 system |
| `drop` | 丢弃 system（调试用） |

```bash
DOUBAO_PROMPT_MODE=passthrough python run.py            # 默认
DOUBAO_PROMPT_MODE=append DOUBAO_PROMPT_FILE=my.txt python run.py
```

实测：把 `"回答必须以【TEST】开头"` 作为 system 传入，
三个端点返回的正文都以 `【TEST】` 开头 —— 透传链路完整。

---

## 自动签到

```bash
# 查状态（不写）
python -m doubao_gw.checkin status

# 立刻签
python -m doubao_gw.checkin run

# 或走 HTTP
curl http://127.0.0.1:9090/admin/checkin
curl -X POST http://127.0.0.1:9090/admin/checkin -d '{}'
```

服务启动时自动挂每日定点签到（`DOUBAO_CHECKIN_HOURS`，默认 9 点），
当天跑过就跳过，结果落盘 `data/checkin_state.json`。

### `710010702` 的语义陷阱

签到接口 `POST /alice/ug/campaign/landing/checkin` 在**今日已签到**时返回：

```json
{"code": 710010702, "msg": "系统错误", "message": "system error"}
```

它**不是故障**，是"今天已经签过了"。只看这个码会误报成失败。
正确判据是交叉验证记录接口：

```bash
POST /alice/ug/campaign/quota/records/
-> data.records[].{task_code: "daily_signin", amount: "200",
                    create_time_ms: ..., task_name: "活动奖励"}
```

网关的做法：
1. 先查记录，今日已有 `daily_signin` → 直接返回 `already`，**不发签到请求**
2. 没有 → 发签到
3. 若签到返回 `710010702` → 再查记录确认；有记录判 `already`（附到账时间与金额），
   无记录才判 `failed`

### 其他实测坑

- `/alice/ug/campaign/landing/get` 与 `/alice/ug/campaign/v3/detail/`
  在当前账号恒返回 `710010702` / `code:1 invalid param`，**不要依赖**
- 所有 `/alice/ug/*`、`/alice/commerce/*` 需要头 `Agw-Js-Conv: str`
- `/alice/conversation/archive` 返回 `710010703`，删除要用 `samantha/im/conversation/batch_delete`
- `total_amount` 若是字符串可能带千分位（`"1,000"`），解析前要去逗号

---

## 模型

见上文 [模型目录](#模型目录与客户端保持一致)。要点：

- **动态发现**，与客户端工作模式里可选的模型完全一致
- 三种写法都能调：显示名 / slug / 上游 key
- `-think` / `-expert` 后缀启用深度思考（`reasoning_effort=5`）
- 目录来源：`client`（启动时发现）→ `cache:client`（缓存）→ `fallback`（兜底）

## 配置（环境变量）

| 变量 | 默认 | 说明 |
|---|---|---|
| `DOUBAO_HOST` | `127.0.0.1` | 监听地址 |
| `DOUBAO_PORT` | `9090` | 监听端口 |
| `DOUBAO_API_KEY` | 空 | Bearer / x-api-key。空=不鉴权，`any`=接受任意非空 |
| `DOUBAO_DEFAULT_MODEL` | 空（跟随目录默认） | 未指定 model 时用；可填显示名/slug/key |
| `DOUBAO_PROMPT_MODE` | `passthrough` | `passthrough` / `append` / `custom` / `drop` |
| `DOUBAO_PROMPT_FILE` | 空 | 自定义提示词文件 |
| `DOUBAO_EPHEMERAL` | `1` | `1`=每轮删豆包侧会话；`0`=服务端保上下文 |
| `DOUBAO_CHECKIN` | `1` | 启用定时签到 |
| `DOUBAO_CHECKIN_HOURS` | `9` | 签到时点，逗号分隔 |
| `DOUBAO_CHECKIN_SCENE` | `pc_incentive_task_mvp_v3` | 签到 scene |
| `DOUBAO_MIN_INTERVAL` | `1.0` | 每账号最小请求间隔（秒） |
| `DOUBAO_DEFAULT_EFFORT` | `0` | 默认推理档位（0-5） |
| `DOUBAO_VERIFY_RETRIES` | `6` | 风控自动重试次数（0-10） |
| `DOUBAO_ADMIN_LOOPBACK_ONLY` | `1` | admin 仅回环 |

---

## 端点总表

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/health` | 健康检查（含 prompt_mode / ephemeral / checkin 状态） |
| GET | `/v1/models` | 模型清单（按 `anthropic-version` 头切形状） |
| POST | `/v1/chat/completions` | OpenAI Chat |
| POST | `/v1/responses` | OpenAI Responses |
| POST | `/v1/messages` | Anthropic Messages |
| POST | `/v1/messages/count_tokens` | Anthropic token 估算 |
| GET | `/panel` | **管理面板**（API Key 鉴权） |
| GET/POST | `/admin/settings` | 配置读取 / 保存（热生效） |
| GET | `/admin/stats` | 用量统计聚合 |
| GET | `/admin/status` | 号池 + 配置 + 签到状态 |
| GET | `/admin/logs` | 请求日志 + 临时会话删除记录 |
| GET/POST | `/admin/checkin` | 签到状态 / 手动签到 |
| POST | `/admin/accounts/refresh` | 从客户端重新采集凭据 |
| POST | `/admin/accounts` | 手动注入 Cookie + device_id |
| DELETE | `/admin/accounts?name=` | 移除账号 |
| POST | `/admin/limits/reset` | 清冷却 |
| POST | `/admin/models/refresh` | 从客户端重新发现模型目录 |

---

## 项目结构

```
doubao_gw/
├── models.py     模型目录：动态发现 + 缓存 + 兜底（与客户端一致）
├── protocol.py   协议层：请求体构造、SSE 解析、三通道仲裁（无 IO）
├── adapters.py   三协议适配：入站解析 + 出站翻译
├── client.py     单账号 HTTP 客户端 + 风控自动重试
├── pool.py       号池：轮询 + 粘性 + 节流 + 分级冷却
├── identity.py   凭据采集：CDP 拿 Cookie / device_id / web_id
├── config.py     运行时配置：data/config.json 持久化 + 热加载
├── panel.html    管理面板前端（单文件，零外部依赖）
├── ephemeral.py  临时会话（用完即删）+ 提示词透传
├── checkin.py    签到 + 额度查询 + 定时调度
└── server.py     HTTP 服务（标准库）+ 三协议路由
tests/test_unit.py  44 项离线单测（无网络、无需客户端）
probe/              逆向探针（可复现整个逆向过程）
docs/PROTOCOL.md    完整协议逆向报告
docs/CHEATSHEET.md  快速参考
scripts/            凭据导入脚本（bash + PowerShell）
Dockerfile          多架构镜像（amd64 + arm64）
docker-compose.yml  一键部署
.github/workflows/  多架构 CI（test → buildx → GHCR）
```

**分层原则**：`models.py` 只管目录；`protocol.py` 纯函数无 IO；
`adapters.py` 只做协议翻译；`client.py` 管单账号；`pool.py` 管调度；
`server.py` 只管 HTTP。

---

## 验收

```bash
# 离线单测（无需网络、无需客户端，CI 里跑的就是这个）
python -m unittest discover -s tests -v

# 在线集成测试（需要已采集凭据）
python test_acceptance.py    # chat 端点 + 全模型
python test_protocols.py     # 三协议端点 + 透传 + 临时会话
```

| 套件 | 项数 | 覆盖 |
|---|---|---|
| `tests/test_unit.py` | 44 | 模型解析、三协议入站、SSE 仲裁、提示词透传、签到 |
| `test_acceptance.py` | 23 | chat 端点、流式、思考、多轮、错误路径 |
| `test_protocols.py` | 32 | 三协议流式+非流式、透传、临时会话删除 |

当前状态：**44/44 + 23/23 + 32/32 全通过**。

---

## 已知限制

1. **不支持 Function Calling** —— 豆包工作模式协议无 tools 字段。
   三端点都会解析并保留工具回放到历史里，但上游不会产出结构化 `tool_calls`。
   不能当 coding agent 后端做真正的工具执行。
2. **思考链只有摘要** —— `thinking_block` 只带 UI 标题，实质内容是 `text_block.summary` 的短摘要。
3. **无 usage** —— SSE 不返回 token 数，按字符 ÷1.7 粗估。
4. **Cookie 会过期** —— 失效后 `/admin/accounts/refresh` 重采。
5. **图片/文件输入未实现** —— 只支持文本（图片会以 `[图片]` 占位）。
6. **`ephemeral=true` 时多轮靠网关压历史** —— 长对话会显著增加每次请求的 token。

---

## 风控说明

`710022004` 不是限流也不是封号，是字节风控（`shark_admin`）的**临时拦截**：

- payload 里 `from: shark_admin` / `type: verify`
- 偶发命中，**下一次请求通常就通过**
- 豆包客户端自己收到后也是**立即重发**，第二条就正常
- 不影响账号，不需要重新登录、不需要换号

网关已内置同款处理：未吐出内容前自动重试 4 次（0.8s / 1.5s / 3s / 5s）。

---

## 免责声明

仅供个人学习与协议研究，驱动的是**使用者自己的**豆包账号。
因使用本项目导致的账号限制、额度清空等后果由使用者自行承担。
与豆包、字节跳动无任何关联。

---

## 参考

架构参考了 [workbuddy2api-panel](https://github.com/citie114514/workbuddy2api-panel)
的多协议端点与号池设计，以及 [dsh-connect-trae](https://github.com/dingminhua/dsh-connect-trae)
的 loopback shim 分层思路。协议细节见 [docs/PROTOCOL.md](docs/PROTOCOL.md)。
