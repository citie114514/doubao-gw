# -*- coding: utf-8 -*-
"""实测豆包扫码登录流程（网页授权）。

从 JS 挖出的协议（f9.5135086fd0.js / 5k.6defaab22b.js）：

  GET_QRCODE      GET/POST /passport/web/get_qrcode/
  CHECK_QRCONNECT POST     /passport/web/check_qrconnect/   body: {token}
  SCAN_QRCODE     POST     /passport/web/scan_qrcode/
  CONFIRM_QRCODE  POST     /passport/web/confirm_qrcode/
  CHECK_LOGIN     GET      /passport/account/info/v2/

流程（与字节 passport SDK 一致）：
  1. get_qrcode 拿 {qrcode, token, ...}
  2. 用户用豆包 App 扫码
  3. 轮询 check_qrconnect 直到 status 变化
  4. 成功后 Cookie（sessionid 等）由响应 Set-Cookie 下发
"""
import json
import sys
import time

import requests

BASE = "https://www.doubao.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/147.0.7727.149 Safari/537.36")


def new_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({
        "User-Agent": UA,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Origin": BASE,
        "Referer": BASE + "/",
    })
    return s


def show(label: str, r: requests.Response, limit: int = 1200) -> None:
    print(f"\n=== {label} ===")
    print(f"HTTP {r.status_code}  ct={r.headers.get('content-type')}")
    print(f"Set-Cookie: {[c.name for c in r.cookies]}")
    try:
        print(json.dumps(r.json(), ensure_ascii=False, indent=2)[:limit])
    except Exception:
        print(r.text[:limit])


def main() -> int:
    s = new_session()

    # 0. 先访问首页拿基础 Cookie（ttwid 等）
    r0 = s.get(BASE + "/", timeout=20)
    print(f"[0] 首页 HTTP {r0.status_code}，cookie: {sorted(s.cookies.keys())}")

    # 1. 取二维码
    print("\n[1] 取二维码")
    got = None
    for path, method in [("/passport/web/get_qrcode/", "POST"),
                         ("/passport/web/get_qrcode/", "GET")]:
        try:
            if method == "POST":
                r = s.post(BASE + path, json={}, timeout=20)
            else:
                r = s.get(BASE + path, timeout=20)
            show(f"{method} {path}", r)
            if r.status_code == 200:
                try:
                    j = r.json()
                    if j.get("data") or j.get("qrcode"):
                        got = j
                        print("[+] 拿到二维码数据")
                        break
                except Exception:
                    pass
        except Exception as e:
            print(f"  {method} {path} ERR {e}")

    if not got:
        print("\n[!] 没拿到二维码")
        return 1

    data = got.get("data") or got
    print(f"\n[+] 二维码字段: {list(data.keys())}")
    token = data.get("token") or data.get("qrcode_token") or ""
    qrcode = data.get("qrcode") or data.get("qrcode_url") or ""
    print(f"    token  = {str(token)[:60]}")
    print(f"    qrcode = {str(qrcode)[:80]}")

    if not token:
        print("[!] 没有 token，无法轮询")
        return 1

    # 2. 轮询扫码状态
    print("\n[2] 轮询 check_qrconnect（最多 30s，请用豆包 App 扫码）")
    for i in range(10):
        try:
            r = s.post(BASE + "/passport/web/check_qrconnect/",
                       json={"token": token}, timeout=20)
            try:
                j = r.json()
            except Exception:
                j = {"raw": r.text[:200]}
            status = (j.get("data") or {}).get("status") if isinstance(j.get("data"), dict) else None
            print(f"  [{i}] HTTP {r.status_code} code={j.get('code')} status={status} msg={j.get('message') or j.get('msg')}")
            if j.get("code") not in (0, "0", None):
                print(f"       {json.dumps(j, ensure_ascii=False)[:300]}")
            # 成功标志
            if status in ("2", "3", "confirmed", "success") or j.get("code") == 0 and status:
                print("[+] 扫码状态变化，检查 Cookie")
                print(f"    cookies: {sorted(s.cookies.keys())}")
                if "sessionid" in s.cookies:
                    print("[+] 拿到 sessionid！")
                break
        except Exception as e:
            print(f"  [{i}] ERR {e}")
        time.sleep(3)

    print("\n[3] 最终 Cookie")
    print(f"    {sorted(s.cookies.keys())}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
