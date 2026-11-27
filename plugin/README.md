# dsh-connect-doubao

把 **doubao-gw**（豆包工作模式三协议网关）接入 DeepSeek Harness。

## 为什么这个插件比 dsh-connect-trae 简单得多

| | dsh-connect-trae | dsh-connect-doubao |
|---|---|---|
| 上游形态 | Trae 私有 SSE + function_call | **已经是 OpenAI 兼容 HTTP** |
| 需要 loopback shim | 是（协议翻译 + 签名） | **否** |
| 需要 SSE 解码器 | 是 | **否**（网关吐标准 OpenAI SSE） |
| 需要 token 刷新 | 是 | **否**（网关侧管 Cookie） |
| 插件职责 | 实现整个协议栈 | **只注册 provider + 拉模型目录** |

所有重活都在网关里：签名、风控重试、号池、粘性会话、临时会话删除、
提示词透传、三协议翻译。插件只做三件事：

1. 确保网关可达（默认 `http://127.0.0.1:7865`）
2. 从网关 `/v1/models` 拉**真实**模型目录（与豆包客户端一致）
3. `createProvider` + `registerAdapter`，把网关当成 `openai-completions` 上游

## 安装

```bash
# 1. 先确保网关在跑
sh /home/citie/doubao-gw.sh start        # Android chroot
# 或
python run.py                            # 源码

# 2. 装插件
dsh plugin add dsh-connect-doubao
```

桌面端只接受 npm 已发布的包，需走「侧栏 → 插件 → 添加插件」。装完重启 DSH。

## 配置

| 键 | 默认 | 说明 |
|---|---|---|
| `gateway` | `http://127.0.0.1:7865` | 网关地址 |
| `apiKey` | `doubao-gw` | 网关 API key（未启用认证时任意值） |
| `settingsNs` | `dsh-connect-doubao` | 设置命名空间 |

## 模型

**不硬编码。** 每次插件加载从网关 `/v1/models` 拉取，网关的目录又来自
豆包客户端 `_CHAT_APP_` 的 `modeSelectConfig.menu_item_list`（只取
`default_mode == "3"` 的工作模式项）。所以：

- 客户端里能选的模型 = 网关暴露的模型 = DSH 里能选的模型
- 豆包上下模型时，重启插件（或 `POST /plugins/dsh-connect-doubao/refresh`）即可跟随
- 上下文窗口（256k / 300k）从网关的 `context_length` 透出，选择器里可见

模型 id 就是客户端显示名（`DeepSeek V4.1 Flash` / `GLM 5.4` / `Qwen 4 Max`…）。

## HTTP 路由

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/plugins/dsh-connect-doubao/status` | 网关可达性 + 模型数 |
| POST | `/plugins/dsh-connect-doubao/refresh` | 重新拉模型目录 |
| GET | `/plugins/dsh-connect-doubao/checkin` | 转发网关签到状态 |

## 实现要点（踩过的坑）

### 1. `stream()` 的 options 必须带 `provider` + `model`

`PiAiAdapter.prepareCall()` 返回 `{ model, stream }`，但 `stream(options)` 内部要
`profileOf(snapshot, options.provider)`。只传 `messages` 会报：

```
pi-ai adapter does not own provider "undefined"
```

正确调用：

```js
call.stream({
  provider: "doubao",
  model: "GLM 5.4",
  messages: [{ role: "user", content: [{ type: "text", text: "hi" }] }],
});
```

注意 `content` 是**数组**（block 形态），不是字符串。

### 2. `listModels` 默认不带 `contextWindow`

`PiAiAdapter` 的 `listModels()` 只回 `provider/id/name/inputModalities`，
上下文窗口只在 `resolveModel()` 的 `context.contextWindow` 里。

宿主的选择器读 `listModels` 这条路，所以插件覆盖了它来补 `contextWindow`，
否则 DSH 里所有模型都显示成默认窗口，看不出 256k / 300k 的差别。

### 3. `profile.piProvider` 是请求发往哪里的唯一来源

`baseUrl` 不在 `prepareCall` 返回的 model 上，而是在
`profile.piProvider`（`createProvider()` 的结果）的 models 数组里。
所以每次刷新目录都要**重建 provider 和 profile**，不能只改 catalog 数组。

## 离线自测

```bash
cd plugin
node test-offline.mjs          # 模拟 ctx，验证 import / registerAdapter / 目录一致性
```

`test-offline.mjs` 不需要启动 DSH，它会：
1. import 插件（验证 peer 依赖可解析）
2. 用假 ctx 调 `apply()`
3. 断言 `registerAdapter` 被调用、provider 含模型
4. 与网关 `/v1/models` 逐项对照

## 已知限制

- **不支持工具调用** —— 豆包工作模式协议没有 tools 字段，网关也不产出结构化 `tool_calls`
- **思考链只有摘要** —— 网关把 `text_block.summary` 映射到 `reasoning_content`
- 模型 `reasoning: false` —— 豆包没有独立的 reasoning 模型，思考靠 `-think` 后缀
