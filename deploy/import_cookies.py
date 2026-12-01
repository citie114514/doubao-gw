# -*- coding: utf-8 -*-
"""Windows 侧桥：把豆包客户端磁盘里的 Cookie 解密后推给网关。

## 为什么需要这一层

网关跑在 Linux 容器里，解不了 Windows 的 DPAPI；而 Cookie 就锁在 Windows
本机的客户端配置目录里。所以分工是：

    Windows（本脚本）   解密 Cookie  →  POST /admin/accounts
    容器（网关）        收到后立即热加载，不需要重启

跑一次即可。之后豆包客户端可以完全关闭——除非 Cookie 真正过期
（网页登录态一般 30 天级别），才需要重跑一次。

## 用法

    python deploy/import_cookies.py                     # 用 config 里的网关与 key
    python deploy/import_cookies.py --gateway http://192.168.31.78:7865 --key 1
    python deploy/import_cookies.py --dry-run           # 只解密、只报告，不推送
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

DEFAULT_GATEWAY = "http://192.168.31.78:7865"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gateway", default=None, help="网关地址（缺省读 data/config.json 的 port）")
    ap.add_argument("--key", default=None, help="网关 API key")
    ap.add_argument("--name", default="default", help="账号名")
    ap.add_argument("--dry-run", action="store_true", help="只解密不推送")
    args = ap.parse_args()

    from doubao_gw.cookie_store import collect, find_user_data, read_cookies

    ud = find_user_data()
    if ud is None:
        print("[!] 找不到豆包客户端的 User Data 目录（客户端从没登录过？）", file=sys.stderr)
        return 1
    print(f"[*] 客户端数据目录：{ud}")

    try:
        cookies = read_cookies(ud)
    except Exception as e:
        print(f"[!] 解密失败：{e}", file=sys.stderr)
        return 1
    print(f"[+] 解密到 {len(cookies)} 条 Cookie"
          f"（sessionid {'有' if cookies.get('sessionid') else '缺'}）")

    ident = collect()
    device_id = ident.device_id if ident else ""
    web_id = ident.web_id if ident else ""
    print(f"[*] device_id={device_id or '(空)'}  web_id={web_id or '(空)'}")

    if args.dry_run:
        print("[=] --dry-run：不推送")
        return 0

    # 网关地址与 key：命令行优先，其次本仓库 data/config.json
    gw = args.gateway
    key = args.key
    cfg_path = Path(__file__).resolve().parent.parent / "data" / "config.json"
    if cfg_path.exists():
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            if gw is None:
                gw = f"http://127.0.0.1:{cfg.get('port', 7865)}"
            if key is None:
                key = str(cfg.get("api_key") or "")
        except Exception:
            pass
    gw = (gw or DEFAULT_GATEWAY).rstrip("/")

    import requests

    payload = {
        "name": args.name,
        "cookies": cookies,
        "device_id": device_id,
        "web_id": web_id,
    }
    headers = {"content-type": "application/json"}
    if key:
        headers["authorization"] = f"Bearer {key}"
    try:
        r = requests.post(f"{gw}/admin/accounts", json=payload, headers=headers, timeout=30)
    except Exception as e:
        print(f"[!] 连不上网关 {gw}：{e}", file=sys.stderr)
        return 1
    print(f"[{'+' if r.ok else '!'}] {gw}/admin/accounts → HTTP {r.status_code} {r.text[:200]}")
    return 0 if r.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
