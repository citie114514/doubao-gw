/**
 * dsh-connect-doubao — 把 doubao-gw 网关接入 DeepSeek Harness。
 *
 * ## 为什么这个插件比 dsh-connect-trae 简单得多
 *
 * trae 插件必须自己实现协议：Trae 上游是私有的 SSE + function_call 形态，
 * 所以要 loopback shim + SseDecoder + 协议翻译。
 *
 * doubao-gw **本身就是一个 OpenAI 兼容 HTTP 网关**（/v1/chat/completions、
 * /v1/responses、/v1/messages 三个端点，选号/粘性/熔断/临时会话全在网关侧）。
 * 所以本插件只做三件事：
 *   1. 确保网关在跑（不在跑就按需拉起，或提示用户）
 *   2. 从网关 /v1/models 拉真实模型目录（与豆包客户端一致）
 *   3. createProvider + registerAdapter，把网关当成一个 openai-completions 上游
 *
 * 协议适配、签名、风控重试、临时会话删除，全部留在网关里 —— 插件不重复实现。
 */
import { createProvider } from "@earendil-works/pi-ai";
import { openAICompletionsApi } from "@earendil-works/pi-ai/api/openai-completions.lazy";
import { PiAiAdapter } from "@deepseek-ai/dsh-llm-pi-ai";

export const name = "dsh-connect-doubao";

const PROVIDER_ID = "doubao";
const PROVIDER_NAME = "豆包";
const DEFAULT_GATEWAY = "http://127.0.0.1:7865";
const STREAM_IDLE_TIMEOUT_MS = 300_000;
const DEFAULT_CONTEXT_WINDOW = 256_000;

/** 空凭据实现：本插件的凭据由网关持有，插件侧不管理 pi-ai 凭据生命周期。 */
const INERT_AUTH = {
  credentials: {
    async read() {},
    async list() {
      return [];
    },
    async modify() {
      throw new Error("dsh-connect-doubao has no pi-ai credential lifecycle");
    },
    async delete() {},
  },
  authContext: {
    async env() {},
    async fileExists() {
      return false;
    },
  },
};

/** 图像预算：与 DSH 自身 resolveProfiles 的默认量级对齐。 */
const REQUEST_IMAGE_BUDGETS = {
  requestImagePixelBudget: 4_000_000,
  requestImageMaxBytes: 8 * 1024 * 1024,
  maxRequestImageBytes: 20 * 1024 * 1024,
};

// ---------------------------------------------------------------- 网关交互

async function gatewayGet(baseUrl, path, timeoutMs = 5000) {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), timeoutMs);
  try {
    const r = await fetch(`${baseUrl}${path}`, { signal: ctl.signal });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    return await r.json();
  } finally {
    clearTimeout(timer);
  }
}

/**
 * 拉网关的真实模型目录。
 *
 * 网关的 /v1/models 返回的 id 就是豆包客户端里显示的模型名
 * （如 "DeepSeek V4.1 Flash"、"GLM 5.4"），context_length 来自客户端目录。
 * 这里只做形状转换，不做任何硬编码 —— 模型增减完全跟随网关。
 */
async function discoverModels(baseUrl) {
  const data = await gatewayGet(baseUrl, "/v1/models");
  const rows = Array.isArray(data?.data) ? data.data : [];
  const seen = new Set();
  const out = [];
  for (const row of rows) {
    const id = String(row?.id ?? "").trim();
    if (!id) continue;
    // 跳过 -think 别名：思考模式由 reasoningEffort 控制，不是独立模型
    if (id.endsWith("-think")) continue;
    if (seen.has(id)) continue;
    seen.add(id);
    out.push({
      id,
      name: String(row.display_name || id),
      contextWindow: Number(row.context_length) || DEFAULT_CONTEXT_WINDOW,
      slug: String(row.slug || ""),
      memoryProfile: String(row.memory_profile || ""),
      tags: Array.isArray(row.tags) ? row.tags : [],
    });
  }
  return out;
}

/** 目录行 → pi-ai Model。字段与 dsh-connect-trae 的 toPiModel 同构。 */
function toPiModel(info, baseUrl, providerId) {
  return {
    id: info.id,
    name: info.name,
    api: "openai-completions",
    provider: providerId,
    baseUrl,
    input: ["text"],
    cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
    // 豆包工作模式没有独立的 reasoning 模型；思考靠 -think 后缀，
    // 这里声明为 false，避免 picker 给出无效的档位选项。
    reasoning: false,
    contextWindow: info.contextWindow,
    compat: { supportsReasoningEffort: false },
  };
}

// ---------------------------------------------------------------- 插件主体

export function apply(ctx, config = {}) {
  const baseUrl = String(config.gateway || DEFAULT_GATEWAY).replace(/\/+$/, "");
  const apiKey = String(config.apiKey || "doubao-gw");
  const settingsNs = config.settingsNs || "dsh-connect-doubao";

  /** 当前模型目录（可刷新）。 */
  let catalog = [];
  /** 网关是否可达。 */
  let reachable = false;

  const buildProvider = () =>
    createProvider({
      id: PROVIDER_ID,
      name: PROVIDER_NAME,
      auth: {
        apiKey: {
          name: "doubao-gw",
          async resolve({ credential }) {
            const key = credential?.key;
            return key === undefined || key.length === 0
              ? undefined
              : { auth: { apiKey: key }, source: "doubao-gw" };
          },
        },
      },
      models: catalog.map((m) => toPiModel(m, `${baseUrl}/v1`, PROVIDER_ID)),
      api: openAICompletionsApi(),
    });

  const buildProfile = (provider) => ({
    provider: PROVIDER_ID,
    displayName: PROVIDER_NAME,
    streamIdleTimeoutMs: STREAM_IDLE_TIMEOUT_MS,
    configuredMaxTokens: new Map(),
    modelErrors: new Map(),
    defaultContextWindow: DEFAULT_CONTEXT_WINDOW,
    ...REQUEST_IMAGE_BUDGETS,
    piProvider: provider,
  });

  let provider = buildProvider();
  let profiles = new Map([[PROVIDER_ID, buildProfile(provider)]]);

  /**
   * 覆盖 `listModels` 补上 contextWindow。
   *
   * `PiAiAdapter` 的默认 `listModels` 只回 provider/id/name/inputModalities ——
   * 上下文窗口只在 `resolveModel` 的 `context.contextWindow` 里出现。
   * 而宿主的选择器读的是 `listModels` 这条路（trae 插件同样为 badge 覆盖了它），
   * 不补的话 DSH 里所有模型都显示成默认窗口，用户看不出 256k / 300k 的差别。
   */
  class DoubaoAdapter extends PiAiAdapter {
    async listModels(p) {
      const rows = await super.listModels(p);
      const byId = new Map(catalog.map((m) => [m.id, m]));
      return rows.map((row) => {
        const hit = byId.get(row.id);
        if (hit === undefined) return row;
        return { ...row, contextWindow: hit.contextWindow };
      });
    }
  }

  const adapter = new DoubaoAdapter({
    profiles: () => profiles,
    auth: INERT_AUTH,
    resolveApiKey: async () => apiKey,
  });

  const handle = ctx.llm.registerAdapter([PROVIDER_ID], adapter);

  /** 重新拉目录并重建 provider/profile（不动 adapter 本身）。 */
  const refresh = async () => {
    try {
      const next = await discoverModels(baseUrl);
      if (next.length === 0) {
        reachable = true; // 网关在，但没模型（多半是凭据失效）
        catalog = [];
      } else {
        reachable = true;
        catalog = next;
      }
    } catch (err) {
      reachable = false;
      ctx.logger?.warn?.(`dsh-connect-doubao: 网关不可达 ${baseUrl} — ${err?.message ?? err}`);
      return { ok: false, error: String(err?.message ?? err) };
    }
    provider = buildProvider();
    profiles = new Map([[PROVIDER_ID, buildProfile(provider)]]);
    return { ok: true, count: catalog.length };
  };

  // 启动即拉一次（不阻塞插件加载）
  refresh().then((r) => {
    if (r.ok) {
      ctx.logger?.info?.(`dsh-connect-doubao: ${r.count} 个模型 (${baseUrl})`);
    }
  });

  // 模型发现：让宿主能实时问目录
  try {
    ctx.llm.registerModelDiscovery?.(settingsNs, async () => {
      if (catalog.length === 0) await refresh();
      return catalog.map((m) => ({
        id: m.id,
        name: m.name,
        contextWindow: m.contextWindow,
        inputModalities: ["text"],
      }));
    });
  } catch (err) {
    ctx.logger?.warn?.(`dsh-connect-doubao: registerModelDiscovery 不可用 — ${err?.message ?? err}`);
  }

  // ---------------------------------------------------------------- HTTP 路由
  //
  // 只读状态 + 手动刷新 + 转发签到。全部 loopback-only（写操作会消耗额度）。
  const routes = [];
  const route = (method, path, handler) => {
    try {
      const dispose = ctx.server?.route?.(method, path, handler);
      if (dispose) routes.push(dispose);
    } catch (err) {
      ctx.logger?.warn?.(`dsh-connect-doubao: 路由 ${path} 注册失败 — ${err?.message ?? err}`);
    }
  };

  route("GET", "/plugins/dsh-connect-doubao/status", async (req, res) => {
    res.setHeader?.("content-type", "application/json; charset=utf-8");
    res.end?.(
      JSON.stringify({
        gateway: baseUrl,
        reachable,
        models: catalog.length,
        provider: PROVIDER_ID,
      }),
    );
  });

  route("POST", "/plugins/dsh-connect-doubao/refresh", async (req, res) => {
    const r = await refresh();
    res.setHeader?.("content-type", "application/json; charset=utf-8");
    res.end?.(JSON.stringify(r));
  });

  route("GET", "/plugins/dsh-connect-doubao/checkin", async (req, res) => {
    res.setHeader?.("content-type", "application/json; charset=utf-8");
    try {
      const data = await gatewayGet(baseUrl, "/admin/checkin", 20000);
      res.end?.(JSON.stringify(data));
    } catch (err) {
      res.end?.(JSON.stringify({ ok: false, error: String(err?.message ?? err) }));
    }
  });

  // 卸载清理
  try {
    ctx.effect?.(() => () => {
      try {
        handle?.dispose?.();
      } catch {}
      for (const d of routes) {
        try {
          d?.();
        } catch {}
      }
    });
  } catch {}
}

export const Config = (s) =>
  s.object({
    gateway: s.string().default(DEFAULT_GATEWAY).description("doubao-gw 网关地址"),
    apiKey: s.string().default("doubao-gw").description("网关 API key（未启用认证时任意值）"),
    settingsNs: s.string().default("dsh-connect-doubao").description("设置命名空间"),
  });
