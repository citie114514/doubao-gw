"""一键启动：检查凭据 → 采集（如需）→ 起服务（含定时签到）。

环境变量：
  DOUBAO_HOST / DOUBAO_PORT        监听地址/端口
  DOUBAO_API_KEY                   Bearer / x-api-key；空=不鉴权，any=任意非空
  DOUBAO_PROMPT_MODE               passthrough（默认）/ append / custom / drop
  DOUBAO_PROMPT_FILE               自定义提示词文件（custom/append 用）
  DOUBAO_EPHEMERAL                 1=每轮删豆包侧会话（默认）0=服务端保上下文
  DOUBAO_CHECKIN                   1=启用定时签到（默认）0=关闭
  DOUBAO_CHECKIN_HOURS             签到时点，如 "9,21"
  DOUBAO_CHECKIN_SCENE             签到 scene
  DOUBAO_MIN_INTERVAL              每账号最小请求间隔（秒）
"""
import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)


def main() -> int:
    from doubao_gw.pool import Pool
    from doubao_gw.identity import collect, save
    from doubao_gw.client import Account
    from doubao_gw.models import CATALOG
    from doubao_gw.server import (
        build_server, HOST, PORT, API_KEY, PROMPT_CFG, EPHEMERAL,
        CHECKIN_ENABLED, CHECKIN_HOURS, CHECKIN_SCENE,
    )
    from doubao_gw.checkin import CheckinScheduler

    port = int(os.environ.get("DOUBAO_PORT", PORT))
    host = os.environ.get("DOUBAO_HOST", HOST)

    pool = Pool.load()
    if len(pool) == 0:
        print("[*] 号池为空，正在从豆包客户端采集凭据…")
        print("    （会自动重启豆包客户端并加调试端口）")
        try:
            ident = collect()
            pool.add(Account(name="default", identity=ident))
            save(ident)
            pool.save()
            print(f"[+] 采集成功  device_id={ident.device_id}  cookies={len(ident.cookies)}")
        except Exception as e:
            print(f"[!] 采集失败: {e}")
            print("[!] 手动方式：")
            print("    1) 关闭豆包，用以下命令重启：")
            print('       Doubao.exe --remote-debugging-port=30813 --remote-allow-origins=*')
            print("    2) 再跑 python -m doubao_gw.identity --save")
            print("[!] 服务仍会启动，但对话端点返回 503")
    else:
        print(f"[+] 已加载号池：{len(pool)} 个账号")

    srv = build_server(host, port, pool)

    sched = None
    if CHECKIN_ENABLED:
        sched = CheckinScheduler(pool, hours=CHECKIN_HOURS, scene=CHECKIN_SCENE)
        sched.start()
        srv.scheduler = sched  # type: ignore[attr-defined]

    # 模型目录：优先从客户端动态发现（与客户端里可选的工作模式模型一致）
    if "--no-refresh" not in sys.argv:
        print("[*] 从豆包客户端刷新工作模式模型目录…")
        ok, msg = CATALOG.refresh()
        print(f"    {'[+]' if ok else '[!]'} {msg}")
    else:
        CATALOG.load()

    url = f"http://{host}:{port}"
    print()
    print("=" * 70)
    print(f"  doubao-gw 已启动   {url}")
    print("-" * 70)
    print("  三协议端点（同一管道，选号/熔断/用量全部继承）：")
    print(f"    OpenAI Chat        {url}/v1/chat/completions")
    print(f"    OpenAI Responses   {url}/v1/responses         (Codex 直连)")
    print(f"    Anthropic Messages {url}/v1/messages          (Claude Code 直连)")
    print("-" * 70)
    print(f"  API key      {API_KEY or '(未设置，无需认证)'}")
    print(f"  提示词透传   {PROMPT_CFG.mode}")
    print(f"  临时会话     {'开启 — 豆包客户端内不留对话' if EPHEMERAL else '关闭 — 服务端保上下文'}")
    print(f"  定时签到     {'每天 ' + ','.join(map(str, CHECKIN_HOURS)) + ' 点（' + CHECKIN_SCENE + '）' if CHECKIN_ENABLED else '未启用'}")
    print("-" * 70)
    print(f"  工作模式模型 {len(CATALOG)} 个（来源 {CATALOG.source}，与客户端一致）")
    for e in CATALOG.entries:
        star = " *" if e.name == CATALOG.default().name else ""
        print(f"    {e.name:<24} {e.window//1000}k  {e.memory_profile or '-':<9}{star}")
    print("=" * 70)
    print()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n[*] 已停止")
    finally:
        if sched:
            sched.stop()
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
