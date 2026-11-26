# -*- coding: utf-8 -*-
"""探测豆包签到 / 额度接口。

已从社区项目确认的路径（yyydsz/doubao2api）：
  POST https://www.doubao.com/alice/ug/campaign/landing/checkin
       body: {"scene": "pc_incentive_task_mvp_v3"}
       -> {"data":{"checked_in":true,"continuous_days":2,"idempotent":false,
                   "reward_amount":200,"reward_code":"quota_grant"}}
  POST https://www.doubao.com/alice/commerce/sale/subscription/quota/summary/
       -> data.*.window_limits[].{total_amount, used_amount, used_percent}
"""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from probe_protocol import sess


def show(label, r):
    print(f"\n=== {label} ===")
    print(f"HTTP {r.status_code}  {r.headers.get('content-type')}")
    txt = r.text
    try:
        print(json.dumps(json.loads(txt), ensure_ascii=False, indent=2)[:2500])
    except Exception:
        print(txt[:1200])


def main():
    s = sess()

    # 1. 额度查询
    for url in [
        "https://www.doubao.com/alice/commerce/sale/subscription/quota/summary/",
        "https://www.doubao.com/alice/commerce/sale/subscription/quota/summary",
    ]:
        try:
            r = s.post(url, json={}, timeout=20)
            show(f"额度 POST {url}", r)
            if r.status_code == 200:
                break
        except Exception as e:
            print(f"额度 {url} ERR {e}")

    # 2. 签到状态探测（先 GET，看是否只读）
    for url in [
        "https://www.doubao.com/alice/ug/campaign/landing/checkin",
        "https://www.doubao.com/alice/ug/campaign/landing/checkin/status",
        "https://www.doubao.com/alice/ug/campaign/landing/info",
    ]:
        try:
            r = s.get(url, timeout=20)
            show(f"GET {url}", r)
        except Exception as e:
            print(f"GET {url} ERR {e}")

    # 3. 签到（POST）
    for scene in ["pc_incentive_task_mvp_v3", "pc_incentive_task_mvp"]:
        try:
            r = s.post(
                "https://www.doubao.com/alice/ug/campaign/landing/checkin",
                json={"scene": scene}, timeout=20,
            )
            show(f"签到 POST scene={scene}", r)
            if r.status_code == 200:
                break
        except Exception as e:
            print(f"签到 scene={scene} ERR {e}")


if __name__ == "__main__":
    main()
