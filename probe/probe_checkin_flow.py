# -*- coding: utf-8 -*-
"""签到完整流程：先 GetLandingPage 拿 campaignGroupCode，再 DailyCheckIn。

JS 实录（s2-ug-sidebar-popup-host.f9ab1df9bb.js）：
  a: async e => {
      let {campaignGroupCode: a} = e,
      n = await i.DailyCheckIn({scene: a || void 0});   // ← scene = campaignGroupCode
      ...
  }
  c: async ({targetCardGroupId, incentiveBadge} = {}) => GetLandingPage({...})
"""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from probe_protocol import sess

BASE = "https://www.doubao.com"
LANDING = BASE + "/alice/ug/campaign/landing/get"
CHECKIN = BASE + "/alice/ug/campaign/landing/checkin"


def show(label, obj, limit=3000):
    print(f"\n=== {label} ===")
    s = json.dumps(obj, ensure_ascii=False, indent=2)
    print(s[:limit])


def main():
    s = sess()

    # 1. 取 landing 页
    r = s.post(LANDING, json={}, timeout=20)
    print(f"landing/get HTTP {r.status_code}")
    try:
        j = r.json()
    except Exception:
        print(r.text[:800])
        return
    show("landing/get", j)

    if j.get("code") not in (0, "0", 200, "200", None):
        print(f"\n[!] landing 返回非 0: code={j.get('code')} msg={j.get('msg')}")
        return

    # 2. 从 data 里挖 campaign group code
    data = j.get("data") or {}
    codes = []

    def walk(o, path=""):
        if isinstance(o, dict):
            for k, v in o.items():
                if "code" in k.lower() and isinstance(v, str) and v:
                    codes.append((path + "/" + k, v))
                walk(v, path + "/" + k)
        elif isinstance(o, list):
            for i, v in enumerate(o):
                walk(v, f"{path}[{i}]")

    walk(data)
    print(f"\n=== 候选 code 字段 {len(codes)} 个 ===")
    for p, v in codes[:25]:
        print(f"  {p} = {v}")

    # 3. 逐个试签到
    tried = set()
    for path, code in codes:
        if "campaign" not in path.lower() and "group" not in path.lower():
            continue
        if code in tried:
            continue
        tried.add(code)
        r2 = s.post(CHECKIN, json={"scene": code}, timeout=20)
        try:
            j2 = r2.json()
        except Exception:
            j2 = {"raw": r2.text[:300]}
        print(f"\n--- 签到 scene={code} ({path}) ---")
        print(json.dumps(j2, ensure_ascii=False)[:900])
        if j2.get("code") in (0, "0", 200, "200"):
            print("[+] 签到成功！")
            with open(os.path.join(ROOT, "data", "checkin_ok.json"), "w",
                      encoding="utf-8") as f:
                json.dump({"scene": code, "resp": j2}, f, ensure_ascii=False, indent=2)
            return


if __name__ == "__main__":
    main()
