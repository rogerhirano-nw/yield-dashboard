"""Read-only: check publisher lookup by id, and tech_stack across the watch-list."""
import json, os
import requests

H = {"Authorization": f"Bearer {os.environ['OPENSINCERA_TOKEN']}"}
B = "https://open.sincera.io/api"
for pid in (75, 72177, 31176):
    for params in ({"id": pid}, {"publisher_id": pid}):
        r = requests.get(f"{B}/publishers", headers=H, params=params, timeout=30)
        d = r.json() if r.ok else r.text[:200]
        d = d[0] if isinstance(d, list) and d else d
        print(params, r.status_code, (d.get("domain"), d.get("name")) if isinstance(d, dict) else d)
vals = {}
for dom in ("businessinsider.com", "forbes.com", "nytimes.com", "washingtonpost.com", "usatoday.com", "time.com"):
    r = requests.get(f"{B}/publishers", headers=H, params={"domain": dom}, timeout=30)
    ts = (r.json()[0] if isinstance(r.json(), list) else r.json()).get("tech_stack") or {}
    for k, v in ts.items():
        vals.setdefault(k, set()).update(v)
for k, v in vals.items():
    print(k, sorted(v))
