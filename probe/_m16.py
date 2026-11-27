import requests
j = requests.get("http://127.0.0.1:9090/v1/models", timeout=15).json()
ids = [m["id"] for m in j["data"] if not m["id"].endswith("-think")]
print(f"catalog={j.get('catalog')}")
print(f"共 {len(ids)} 个:")
for i in ids: print(f"  {i}")
