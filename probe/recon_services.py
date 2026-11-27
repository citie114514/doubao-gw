# -*- coding: utf-8 -*-
"""侦察 services.sh 结构：SERVICES 列表 / get_script case / svc_line / guard.sh / 端口。"""
import sys
sys.path.insert(0, ".")
from android import ch


def sec(t):
    print("\n" + "=" * 62)
    print(" " + t)
    print("=" * 62)


sec("1. SERVICES / MANUAL_SERVICES 定义")
print(ch("grep -n '^SERVICES=\\|^MANUAL_SERVICES=\\|^MANUAL_DISABLE' /home/citie/services.sh"))

sec("2. get_script case 分支")
print(ch("grep -n -A30 'get_script()' /home/citie/services.sh | head -40"))

sec("3. svc_line / get_short")
print(ch("grep -n -A25 'svc_line()' /home/citie/services.sh | head -35"))

sec("4. guard.sh 守护列表")
print(ch("ls -la /home/citie/guard.sh 2>&1; echo '---'; cat /home/citie/guard.sh 2>&1 | head -40"))

sec("5. 已监听端口")
print(ch("ss -tln 2>/dev/null | awk 'NR>1{print $4}' | sort -u"))

sec("6. 现有 web 服务脚本样例（看写法规范）")
print(ch("ls /home/citie/*.sh 2>&1"))
