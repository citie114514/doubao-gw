# -*- coding: utf-8 -*-
"""容器环境侦察：python / pip / 现有服务 / 端口 / 磁盘。"""
import sys
sys.path.insert(0, ".")
from android import ch, h


def sec(t):
    print("\n" + "=" * 62)
    print(" " + t)
    print("=" * 62)


sec("1. 架构与 Python")
print(ch("uname -m; echo '---'; python3 -V 2>&1; echo '---'; which python3 pip3 2>&1"))

sec("2. 关键依赖是否已有")
print(ch("python3 -c 'import requests,sys;print(\"requests\",requests.__version__)' 2>&1; "
         "python3 -c 'import websocket;print(\"websocket-client OK\")' 2>&1"))

sec("3. 磁盘与内存")
print(ch("df -h / | tail -2; echo '---'; free -m | head -3"))

sec("4. 现有 services.sh")
print(ch("ls -la /home/citie/services.sh 2>&1; echo '---'; "
         "head -40 /home/citie/services.sh 2>&1"))

sec("5. 已监听端口")
print(ch("ss -tlnp 2>/dev/null | head -25"))

sec("6. 容器 HOME")
print(ch("echo HOME=$HOME; echo '---'; ls -d /home/* 2>/dev/null"))
