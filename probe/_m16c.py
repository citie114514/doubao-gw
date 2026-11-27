import sys
sys.path.insert(0, ".")
from android import ch
print(ch("curl -s --max-time 15 http://127.0.0.1:7865/v1/models | python3 -c \"import json,sys;d=json.load(sys.stdin);ids=[m['id'] for m in d['data'] if not m['id'].endswith('-think')];print(len(ids));[print(' ',i) for i in ids]\""))
