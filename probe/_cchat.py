import sys, time
sys.path.insert(0, ".")
from android import ch

# 先清冷却
ch("curl -s --max-time 10 -X POST http://127.0.0.1:7865/admin/limits/reset -H 'Content-Type: application/json' -d '{}' >/dev/null 2>&1")
time.sleep(3)

print("=== 容器内真实对话（含新模型 MiMo）===")
for mdl in ["MiMo V2.6 Pro", "DeepSeek V4.1 Flash"]:
    cmd = (
      "curl -s --max-time 150 -X POST http://127.0.0.1:7865/v1/chat/completions "
      "-H 'Content-Type: application/json' "
      "-d '{\"model\":\"" + mdl + "\",\"messages\":[{\"role\":\"user\",\"content\":\"只回复两个字：收到\"}]}'"
    )
    out = ch(cmd, t=200)
    if '"content"' in out:
        import json, re
        m = re.search(r'"content":\s*"([^"]*)"', out)
        print(f"  PASS {mdl:22} 正文={m.group(1) if m else '?'!r}")
        break
    else:
        short = out[:120].replace("\n", " ")
        print(f"  FAIL {mdl:22} {short}")
        ch("curl -s --max-time 10 -X POST http://127.0.0.1:7865/admin/limits/reset -H 'Content-Type: application/json' -d '{}' >/dev/null 2>&1")
        time.sleep(15)
