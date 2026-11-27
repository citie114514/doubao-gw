import sys
sys.path.insert(0, ".")
from android import ch
print("=== 容器内账号状态（关键：不能是 disabled）===")
print(ch("curl -s --max-time 15 http://127.0.0.1:7865/admin/status | python3 -c \"import json,sys;d=json.load(sys.stdin);a=d['pool']['accounts'][0];print('state =',a['state']);print('failures =',a['failures']);print('limit_hits =',a['limit_hits']);print('last_error =',a['last_error'][:60])\""))
