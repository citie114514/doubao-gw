import sys
sys.path.insert(0, ".")
from android import ch
print("=== 容器内 models.json ===")
print(ch("python3 -c \"import json;d=json.load(open('/home/citie/doubao-gw/data/models.json'));print('items:',len(d['items']));[print(' ',x.get('name'),'|',x.get('key')) for x in d['items']]\""))
