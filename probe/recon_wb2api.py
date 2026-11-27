# -*- coding: utf-8 -*-
"""看 wb2api.sh 范本 + svc_line 结构，作为 doubao-gw 服务脚本的写法依据。"""
import sys
sys.path.insert(0, ".")
from android import ch


def sec(t):
    print("\n" + "=" * 62)
    print(" " + t)
    print("=" * 62)


sec("1. wb2api.sh 全文（最接近的反代网关范本）")
print(ch("cat /home/citie/wb2api.sh"))

sec("2. svc_line 片段")
print(ch("sed -n '/^svc_line()/,/^}/p' /home/citie/services.sh | head -45"))
