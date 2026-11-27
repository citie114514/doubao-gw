/**
 * 插件离线加载测试：不启动 DSH，直接 import 插件并模拟 ctx。
 *
 * 验证点：
 *   1. 模块能正常 import（依赖 @earendil-works/pi-ai / dsh-llm-pi-ai 可解析）
 *   2. apply() 不抛异常
 *   3. registerAdapter 被调用，且 provider 含真实模型
 *   4. 模型目录与网关 /v1/models 一致
 */
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);

const log = (...a) => console.log("[test]", ...a);
const warns = [];
const infos = [];

// 模拟 ctx
const registered = { adapters: [], discoveries: [] };
const ctx = {
  logger: {
    info: (m) => {
      infos.push(m);
      log("INFO", m);
    },
    warn: (m) => {
      warns.push(m);
      log("WARN", m);
    },
  },
  llm: {
    registerAdapter(providers, adapter) {
      registered.adapters.push({ providers, adapter });
      log("registerAdapter:", JSON.stringify(providers),
          "adapter:", adapter?.constructor?.name);
      return { dispose() {} };
    },
    registerModelDiscovery(ns, fn) {
      registered.discoveries.push({ ns, fn });
      log("registerModelDiscovery:", ns);
      return { dispose() {} };
    },
  },
  server: {
    route(method, path, handler) {
      log("route:", method, path);
      return () => {};
    },
  },
  effect(fn) {
    try {
      const d = fn();
      return d;
    } catch {
      return undefined;
    }
  },
};

async function main() {
  let mod;
  try {
    mod = await import("./lib/index.js");
  } catch (err) {
    console.error("IMPORT FAIL:", err.message);
    if (err.stack) console.error(err.stack.split("\n").slice(0, 6).join("\n"));
    process.exit(1);
  }
  log("import OK, exports:", Object.keys(mod).join(", "));

  if (typeof mod.apply !== "function") {
    console.error("FAIL: apply 不是函数");
    process.exit(1);
  }

  try {
    mod.apply(ctx, { gateway: process.env.GW || "http://127.0.0.1:9090" });
  } catch (err) {
    console.error("APPLY FAIL:", err.message);
    console.error(err.stack?.split("\n").slice(0, 8).join("\n"));
    process.exit(1);
  }
  log("apply OK");

  // 等 refresh 完成（它是异步 fire-and-forget）
  await new Promise((r) => setTimeout(r, 4000));

  if (registered.adapters.length === 0) {
    console.error("FAIL: registerAdapter 未被调用");
    process.exit(1);
  }

  // 检查 provider 里的模型
  const { adapter } = registered.adapters[0];
  let models = [];
  try {
    models = await adapter.listModels("doubao");
  } catch (err) {
    log("listModels 失败:", err.message);
  }
  log(`provider 模型数: ${models.length}`);
  for (const m of models.slice(0, 6)) {
    log(`  - ${m.id} | ${m.name} | ctx=${m.contextWindow} | api=${m.api}`);
  }

  // 与网关对照
  const gw = process.env.GW || "http://127.0.0.1:9090";
  const j = await (await fetch(`${gw}/v1/models`)).json();
  const gwIds = new Set((j.data || []).filter((x) => !x.id.endsWith("-think")).map((x) => x.id));
  const myIds = new Set(models.map((m) => m.id));
  const same = gwIds.size === myIds.size && [...gwIds].every((x) => myIds.has(x));
  log(`网关模型 ${gwIds.size} 个，插件 ${myIds.size} 个，一致: ${same}`);

  if (warns.length) log("警告:", warns);
  if (!same) {
    console.error("FAIL: 模型目录不一致");
    process.exit(1);
  }
  if (models.length === 0) {
    console.error("FAIL: 插件没有模型");
    process.exit(1);
  }

  log("=== ALL PASS ===");
}

main().catch((e) => {
  console.error("UNCAUGHT:", e);
  process.exit(1);
});
