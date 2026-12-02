import json
from pathlib import Path
import requests

URL = "https://persianagroup.com/api/v1/home"
r = requests.get(URL, headers={"User-Agent":"Mozilla/5.0","Accept":"application/json"}, timeout=45)
r.raise_for_status()
data = r.json()
Path("home.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
summary = {"top_level": list(data) if isinstance(data, dict) else type(data).__name__}
if isinstance(data, dict):
    for k, v in data.items():
        if isinstance(v, list):
            summary[k] = {"type":"list","count":len(v),"first_item":v[0] if v else None}
        elif isinstance(v, dict):
            summary[k] = {"type":"dict","keys":list(v)[:80]}
        else:
            summary[k] = {"type":type(v).__name__,"value":v}
Path("home-summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(summary, ensure_ascii=False)[:12000])
