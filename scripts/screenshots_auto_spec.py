#!/usr/bin/env python3
"""Write the proof-of-placement deck spec from a capture run, untouched by hand.

`capture_screenshots.py` leaves `manifest.json` + `*_context_framed.png` in its
output folder. This turns that into the spec `build_screenshots_deck.py`
reads: advertiser + campaign from the order name (SOP 1.3 tokens 7 / 8), the
seller from the AE token through settings.json `ae_names`, and one slide per
framed in-context shot (desktop first, then mobile; no close-up crops —
docs/screenshots_document.md).

Usage: python scripts/screenshots_auto_spec.py SHOTS_DIR spec.json
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SHOT = re.compile(r"(?P<li>\d+)_(?P<cid>\d+)_(?P<size>\d+x\d+)_(?P<dev>[a-z]+)_context_framed\.png$")
PLACEMENT = {"970x250": "Billboard", "728x90": "Leaderboard", "300x250": "Medium rectangle",
             "300x600": "Half page", "320x50": "Mobile banner", "300x50": "Mobile banner",
             "160x600": "Skyscraper", "1x1": "Interstitial", "2x1": "Interstitial"}
# Apple News sizes (3x iPhone / 2x iPad pixels): capture_apple_news.py
AN_PLACEMENT = {"1242x699": "In-article banner", "1536x864": "In-article banner",
                "1242x322": "Banner", "1536x264": "Banner", "900x750": "Medium rectangle",
                "300x250": "Medium rectangle", "1242x2208": "Full-screen interstitial",
                "1536x2048": "Full-screen interstitial"}


GEOS = {"US", "INTL", "UK", "CA", "AU", "EU", "NA", "GLOBAL", "WW"}


def find_seller(names: list[str], ae_names: dict) -> str:
    """The seller for the deck's closing slide: the AE code that follows the
    Team-USA / Team-INTL token, else a name's last token, looked up in
    settings.json `ae_names`. Never keyed on the name having exactly 14 parts:
    some real orders have 13 (Newsweek_PG_Entertainment_..._AppleTv-12-12-12-Q127_
    US_Interstitial_$16_Team-USA_ILee merges advertiser and campaign into one
    token), and the old `len(tok) >= 14` rule dropped their seller slide."""
    for n in names:
        tok = (n or "").split("_")
        for i, t in enumerate(tok[:-1]):
            if t.lower().startswith("team-") and tok[i + 1] in ae_names:
                return ae_names[tok[i + 1]]
        if len(tok) > 1 and tok[-1] in ae_names:
            return ae_names[tok[-1]]
    return ""


def build_spec(shots_dir: Path, ae_names: dict) -> dict:
    m = json.loads((shots_dir / "manifest.json").read_text())
    conv = next((n for n in (m.get("order_name") or "", m.get("line_item_name") or "")
                 if len(n.split("_")) >= 14), m.get("order_name") or "")
    tok = conv.split("_")
    words = lambda t: " ".join(t.replace("-", " ").split())  # noqa: E731
    adv_t, camp_t = (tok[7], tok[8]) if len(tok) > 8 else ("", "")
    if camp_t in GEOS and "-" in adv_t:
        # 13-part name: advertiser and campaign share token 7 and the geo slid
        # into the campaign slot (…_OMD_AppleTv-12-12-12-Q127_US_Interstitial_…).
        # Split at the first hyphen so the deck doesn't read "AppleTv 12 12 12 Q127 - US".
        adv_t, camp_t = adv_t.split("-", 1)
    adv = words(adv_t) if adv_t else m.get("order_name", "")
    camp = words(camp_t) if camp_t else (m.get("line_item_name") or "")
    seller = find_seller([m.get("order_name") or "", m.get("line_item_name") or ""], ae_names)
    page = re.sub(r"^https?://(www\.)?", "", m.get("article_url", "")).split("?")[0]
    shots = []
    apple = m.get("surface") == "apple_news"
    placed = m.get("surface") == "placed"  # place_creatives.py: programmatic lines, placed not served

    def order(p):  # desktop first; names the pattern doesn't know (e.g. a second "_t2" frame) last
        m = SHOT.match(p.name)
        return (m is None, bool(m) and m["dev"] != "desktop", p.name)

    for f in sorted(shots_dir.glob("*_context_framed.png"), key=order):
        g = SHOT.match(f.name)
        if not g:
            continue
        device = "Apple News" if apple else g["dev"].capitalize()
        kind = (AN_PLACEMENT if apple else PLACEMENT).get(g["size"], "Ad")
        sh = {"size": g["size"], "device": device,
              "title": f"{kind} on {'Apple News (iPhone)' if apple else device.lower()}",
              "file": f.name,
              "alt": (f"{adv} {g['size']} {kind.lower()} rendered in a Newsweek story as Apple News shows it, iPhone"
                      if apple else f"{adv} {g['size']} {kind.lower()} on a Newsweek article, {device.lower()}")}
        base = f.name[:-len("_context_framed.png")]
        if (shots_dir / f"{base}_clip.mp4").exists() and (shots_dir / f"{base}_context.png").exists():
            sh["clip"], sh["poster"] = f"{base}_clip.mp4", f"{base}_context.png"
        r = (m.get("rendered") or {}).get(base)
        if r and r.get("placement") and apple:  # the renderer knows the placement (native cards, 1x1 sponsorship art)
            sh["title"] = f"{r['placement']} on Apple News (iPhone)"
            sh["alt"] = f"{adv} {r['placement'].lower()} rendered as Apple News shows it, iPhone"
        if r and r.get("note"):  # placed creatives: say exactly what this is
            sh["verified"] = r["note"]
        elif r:  # Apple News: say exactly what this is
            sh["verified"] = f"rendered from GAM creative {r.get('creative') or g['cid']} · not an in-app capture"
        v = (m.get("verified") or {}).get(base)
        if v:  # what GAM's own ad tag said this slot served: the slide's evidence
            sh["verified"] = f"GAM line {v.get('line_item')} · creative {v.get('creative') or g['cid']}"
        shots.append(sh)
    spec = {"advertiser": adv, "campaign": camp, "captured": m.get("captured", ""),
            "page_url": page,
            "summary_note": ("Apple News ads serve inside Apple's News app, which can't be captured from the web. "
                             "Each slide is the line's creative exactly as GAM serves it, rendered into a Newsweek "
                             "story laid out the way Apple News shows it on iPhone." if apple else
                             "This is a programmatic line: its ads were served by the buyer's DSP, so GAM can't "
                             "put them on a page for a screenshot. Each slide is the buyer's creative exactly as "
                             f"{m.get('source') or 'GAM Creative review'} shows it, placed into a matching ad slot "
                             "on a live newsweek.com article." if placed else
                             "Every creative on the line, shot in context on a live newsweek.com article."),
            "facts": [["Advertiser", adv], ["Campaign", camp], ["GAM order", m.get("order_id", "")],
                      ["Line item", m.get("line_item_id", "")], ["Page", page]],
            "shots": shots}
    if apple:
        spec["cover_footer"] = f"Rendered {m.get('captured', '')} · Apple News"
        spec["summary_title"] = "What ran, and how it appears in Apple News"
        spec["facts"] = [["Story", page] if f[0] == "Page" else f for f in spec["facts"]]
    if placed:
        spec["cover_footer"] = f"Placed {m.get('captured', '')} · newsweek.com"
        spec["summary_title"] = "What ran, and where it appears"
    dv = m.get("delivery") or {}
    if (apple or placed) and dv:  # Apple News decks carry delivery beside the shots, as the AE decks do
        flight = " To ".join(x for x in (dv.get("start"), dv.get("end")) if x)
        imp, clk = int(dv.get("impressions") or 0), int(dv.get("clicks") or 0)
        spec["facts"] += ([["Flight", flight]] if flight else []) + [
            ["Impressions", f"{imp:,}"], ["Clicks", f"{clk:,}"],
            ["CTR", f"{clk / imp:.2%}" if imp else "—"]]
    if seller:
        spec["seller"] = seller
    return spec


def main() -> int:
    shots_dir, out = Path(sys.argv[1]), Path(sys.argv[2])
    ae = json.loads((REPO / "settings.json").read_text()).get("ae_names", {})
    spec = build_spec(shots_dir, ae)
    if not spec["shots"]:
        print("no framed in-context shots — nothing to put in a deck", file=sys.stderr)
        return 1
    out.write_text(json.dumps(spec, indent=2, ensure_ascii=False))
    print(f"{len(spec['shots'])} slide(s) for {spec['advertiser']} -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
