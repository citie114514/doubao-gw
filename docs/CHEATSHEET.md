# 快速参考

## 模型目录（最容易踩的坑）

**不要硬编码。** 权威来源是客户端预取目录：

```
_CHAT_APP_.PREFETCHED_DATA.chat_layout.actionBarBriefList
  .modeSelectData.modeSelectConfig.menu_item_list[]
```

只取 `default_mode == "3"` 的项（工作模式）。`"1"` 是对话模式的「快速」「专家」。

```bash
# 刷新（启动时自动跑一次）
curl -X POST http://127.0.0.1:7866/admin/models/refresh -d '{}'
python -c "from doubao_gw.models import CATALOG; print(CATALOG.refresh())"
```

三种写法都能调：

```python
model="DeepSeek V4.1 Flash"                  # 显示名（推荐）
model="deepseek-v4-1-flash"                  # slug
model="person-deepseek-v4-1-flash-261017"    # 上游 key
model="GLM 5.4-think"                        # + 后缀 = 深度思考
```

---

## 三条正文通道（最重要）

同一次回答服务端同时推三路，**只有 `tts_content` 完整**：

| 通道 | 位置 | 实测完整性（同一问题） |
|---|---|---|
| **A（主）** | `patch_object=111` → `patch_value.tts_content` | 269 chars ✅ 完整 |
| B（备） | `CHUNK_DELTA` → `patch_value.text` | 249 chars，缺开头 |
| C（备） | `block_type=10000` → `text_block.text` | 47 chars，大量缺失 ❌ |
| D（兜底） | `SSE_REPLY_END` → `msg_finish_attr.brief` | 238 chars，markdown 被剥离 |

仲裁逻辑：`tts` 出现即接管并清空 B/C 缓冲；全程无 A 才回退 B/C。

---

## 三个必须同时满足的字段

```
option.conversation_init_ext.model_item_key
option.model_config.model_item_key
option.aggregate_params.model_item_key
```

`reasoning_effort` 类型不一致：
- `model_config` → **int**（`0` / `5`）
- `conversation_init_ext` / `aggregate_params` → **string**（`"0"` / `"5"`）

`general_task_param`：
- `option.general_task_param` → **对象**
- `ext.general_task_param` → **同一对象的 JSON 字符串**

---

## 错误码

| 码 | 真相 | 处理 |
|---|---|---|
| `710022004` | 风控**临时拦截**（`shark_admin`/`type:verify`） | **重试即可**，下次通常就过。不停用、不换号 |
| `710020202` | 请求体字段错误 | 查 payload 骨架 |
| `710010702` | 签到场景 = **今日已签到**（不是故障） | 交叉验证 `/quota/records/` |
| `710010703` | `/alice/conversation/archive` 不可用 | 改用 `samantha/im/conversation/batch_delete` |
| `710010101` | `app/v1/detail` 无权限（需 App 端身份） | 不要用该接口 |
| auth 类 | Cookie 失效 | 重新采集凭据 |

---

## 会话删除（客户端内无对话）

```
POST /samantha/im/conversation/batch_delete
Header: Agw-Js-Conv: str
Body:   {"conversation_ids": ["<id>"], "delete_all": false}
->      {"code": 0}
```

`Agw-Js-Conv: str` 是所有 `/alice/ug/*`、`/alice/commerce/*` 请求的必需头。

---

## 常用命令

```bash
# 采集凭据（会自动带调试口重启客户端）
python -m doubao_gw.identity --save

# 起网关（启动时自动刷新模型目录）
python run.py

# 离线单测（无需网络/客户端）
python -m unittest discover -s tests -v

# 在线集成测试
python test_acceptance.py     # chat + 全模型
python test_protocols.py      # 三协议 + 透传 + 临时会话

# 签到
python -m doubao_gw.checkin status
python -m doubao_gw.checkin run

# 运维
curl http://127.0.0.1:7866/admin/status
curl -X POST http://127.0.0.1:7866/admin/models/refresh -d '{}'
curl -X POST http://127.0.0.1:7866/admin/limits/reset -d '{}'
```

---

## 部署

```bash
# Docker（amd64 / arm64 同镜像）
cp .env.example .env
docker compose up -d
./scripts/import-credentials.sh        # Linux/macOS
.\scripts\import-credentials.ps1       # Windows
```

```bash
# GHCR
docker run -d --name doubao-gw -p 127.0.0.1:7866:7866 \
  -e DOUBAO_ADMIN_LOOPBACK_ONLY=0 \
  -v ./data:/app/data \
  ghcr.io/citie114514/doubao-gw:latest
```

arm64 为什么天然可用：全部依赖纯 Python（`requests` + `websocket-client`），
无 C 扩展、无平台二进制。

---

## 探针脚本（复现逆向过程）

```
probe/cookie_dump3.py        磁盘读 Cookie —— 证明走不通（独占锁）
probe/cdp.py                 CDP 客户端
probe/golden.py              抓真实请求体（黄金样本）
probe/analyze_frames.py      逐帧分析 patch 语义
probe/probe_modellist3.py    从 _CHAT_APP_ 取模型目录 ★
probe/grep_js_api2.py        从 JS bundle 抠接口路径
probe/probe_checkin_flow.py  签到流程
probe/calibrate_rate.py      标定风控阈值
```
