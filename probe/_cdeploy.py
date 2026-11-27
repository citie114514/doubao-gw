import sys
sys.path.insert(0, ".")
from android import ch

print("=== 重启容器内服务 ===")
print(ch("sh /home/citie/doubao-gw.sh restart", t=120))
print("\n=== 状态 ===")
print(ch("sh /home/citie/doubao-gw.sh status", t=60))
print("\n=== /login 页面（容器内）===")
print(ch("curl -s --max-time 10 http://127.0.0.1:7865/login | head -c 200"))
print("\n=== /login/qr ===")
print(ch("curl -s --max-time 30 -X POST http://127.0.0.1:7865/login/qr -H 'Content-Type: application/json' -d '{}' | head -c 300", t=60))
