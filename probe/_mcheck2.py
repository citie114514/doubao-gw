import json
d = json.load(open("data/models.json", encoding="utf-8"))
print(f"items: {len(d['items'])}")
for x in d["items"]:
    print(f"  {x.get('name')} | {x.get('key')}")
