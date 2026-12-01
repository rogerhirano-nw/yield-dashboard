"""Read-only: print the shape of OpenSincera publisher records (no secrets)."""
import json, os, sys
import requests

H = {"Authorization": f"Bearer {os.environ['OPENSINCERA_TOKEN']}"}
B = "https://open.sincera.io/api"


def show(label, v, n=6000):
    s = json.dumps(v, indent=1, default=str)
    print(f"\n===== {label} ({len(s)} chars) =====\n{s[:n]}")


for dom in ("newsweek.com", "cnn.com"):
    r = requests.get(f"{B}/publishers", headers=H, params={"domain": dom}, timeout=30)
    print(dom, r.status_code)
    if not r.ok:
        continue
    d = r.json()
    d = d[0] if isinstance(d, list) else d
    print("keys:", sorted(d))
    for k in ("tech_stack", "similar_publishers", "device_level_metrics", "categories"):
        show(f"{dom} {k}", d.get(k), 8000 if k == "tech_stack" else 1500)
    pid = d.get("publisher_id") or d.get("id")
    for path in (f"publishers/{pid}", f"publishers/{pid}/adsystems", f"publishers/{pid}/supply_chain",
                 f"publishers/{pid}/tech_stack", f"publishers/{pid}/modules", f"publishers/{pid}/sellers"):
        rr = requests.get(f"{B}/{path}", headers=H, timeout=30)
        print("probe", path, rr.status_code, rr.text[:300].replace("\n", " ") if rr.ok else "")
    if dom != "newsweek.com":
        break

for path in ("adsystems", "mapping_modules", "ecosystem"):
    rr = requests.get(f"{B}/{path}", headers=H, timeout=30)
    d = rr.json()
    sample = d[:2] if isinstance(d, list) else {k: (v if len(json.dumps(v, default=str)) < 400 else "…") for k, v in d.items()}
    show(f"{path} sample", sample, 3000)
    if isinstance(d, list):
        print("count", len(d))
        if path == "mapping_modules":
            cats = {}
            for m in d:
                cats[m.get("module_category")] = cats.get(m.get("module_category"), 0) + 1
            print("categories", cats)
