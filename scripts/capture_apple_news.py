#!/usr/bin/env python3
"""Proof-of-placement shots for Apple News line items (ad unit applenews.newsweek).

Apple News ads serve inside Apple's News app, which no web browser can open, so
the newsweek.com capture (capture_screenshots.py) has nothing to point at. This
builds the closest honest equivalent instead:

1. **The creative, exactly as GAM serves it.** Each creative's own GAM preview
   (`Creative.previewUrl`, the ad server rendering that creative and nothing
   else) is loaded at its Apple spec size — Apple sizes are iPhone/iPad pixels
   at 3x, so 1242x699 is a 414x233 pt slot — and shot pixel for pixel.
2. **In a Newsweek story laid out the way Apple News shows it.** A recent
   newsweek.com article in the campaign's vertical (same page tests as the web
   decks: vertical match + brand safe) supplies the headline, hero and body; the
   creative goes where Apple News places that size (in-article for banners and
   rectangles, full screen for interstitials).
3. **Framed on an iPhone**, like the mobile web shots.

The deck says plainly that these are renders, not captures from the app
(manifest `surface: apple_news`; screenshots_auto_spec.py words the slides).

Output contract is the same as capture_screenshots.py: --out-dir gets
`manifest.json` + `<li>_<creative>_<size>_mobile_context[_framed].png`, plus a
`_creative.png` of the bare creative.

Usage:
  python scripts/capture_apple_news.py --line-item 7477861158 [--article-url auto] [--out-dir /tmp/shots]
"""
from __future__ import annotations

import argparse
import base64
import html
import json
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import capture_screenshots as cs  # noqa: E402  (loads .env, GAM client, page tests)
from googleads import ad_manager  # noqa: E402

V = cs.V
VW, VH, DSF = 390, 844, 3  # the iPhone viewport the mobile web shots use

# Apple News ad sizes (pixels at 3x). iPad sizes fold into their iPhone twin:
# same creative idea, and one slide per placement is the deck rule.
PLACEMENTS = {
    (1242, 699): ("inline", "In-article banner"),
    (1242, 322): ("inline", "Banner"),
    (900, 750): ("inline", "Medium rectangle"),
    (300, 250): ("inline", "Medium rectangle"),
    (1242, 2208): ("fullscreen", "Full-screen interstitial"),
}
IPAD_TWIN = {(1536, 864): (1242, 699), (1536, 264): (1242, 322), (1536, 2048): (1242, 2208)}
NOT_SHOT = {(111, 111): "111x111 sponsor logo (shown inside Apple's own sponsorship unit)",
            (1, 1): "1x1 template (no fixed size to render)"}

ARTICLE_JS = """
() => {
  const meta = (p) => (document.querySelector(`meta[property="${p}"],meta[name="${p}"]`) || {}).content || '';
  const ps = [...document.querySelectorAll('article p, .article-body p, [class*="article"] p')]
    .map((p) => p.innerText.trim()).filter((t) => t.length > 80 && !/^(Newsweek|Update|Read more|Sign up)/i.test(t));
  return {title: (document.querySelector('h1') || {}).innerText || meta('og:title'),
          dek: meta('og:description') || meta('description'),
          image: meta('og:image'), author: meta('author'),
          date: meta('article:published_time'),
          paras: [...new Set(ps)].slice(0, 9)};
}
"""


def _template_asset(text: str) -> str | None:
    """The image URL in an Apple News ad template's JSON, if the preview is one."""
    t = (text or "").strip()
    if not t.startswith("{"):
        return None
    try:
        d = json.loads(t)
    except ValueError:
        import re
        hit = re.search(r'"PortraitFile"\s*:\s*"([^"]+)"', t)
        return hit.group(1) if hit else None
    for k in ("PortraitFile", "LandscapeFile", "ImageFile", "File"):
        if isinstance(d.get(k), str) and d[k].startswith("http"):
            return d[k]
    return next((v for k, v in d.items() if k.endswith("File") and isinstance(v, str) and v.startswith("http")), None)


def _template_vars(c) -> dict:
    """A TemplateCreative's variables: uniqueName -> string / url / asset url."""
    out = {}
    for v in getattr(c, "creativeTemplateVariableValues", None) or []:
        name = getattr(v, "uniqueName", "?")
        asset = getattr(v, "asset", None)
        if asset is not None:
            out[name] = getattr(asset, "assetUrl", None) or getattr(asset, "fileName", "") or "(asset)"
        else:
            out[name] = getattr(v, "value", "")
    return out


def _dt(d) -> str:
    """A SOAP DateTime as MM/DD/YYYY (the example decks' flight format)."""
    try:
        dd = d.date
        return f"{int(dd.month):02d}/{int(dd.day):02d}/{int(dd.year)}"
    except Exception:  # noqa: BLE001
        return ""


# Stories for the "More From Newsweek" feed around a native card: real
# headlines (a heading inside the link, never an image caption), and nothing
# hard-news or political beside a client's ad.
RELATED_JS = """
() => {
  // Newsweek cards link the same story twice: an image link and a headline link.
  const hard = /trump|biden|harris|vance|election|midterm|democrat|republican|gop|senate|congress|supreme court|conservative|liberal|abortion|immigra|deport|\\bice\\b|war\\b|ukrain|russia|israel|gaza|iran|shoot|killed|dead|death|murder|crime|police|arrest|lawsuit|attack|crash|outage/i;
  const here = location.href.split('?')[0], by = new Map();
  for (const a of document.querySelectorAll('a[href]')) {
    const href = a.href.split('?')[0];
    if (href === here || !/^https:\\/\\/www\\.newsweek\\.com\\/[a-z0-9-]+-\\d{6,}$/.test(href)) continue;
    const e = by.get(href) || {title: '', image: ''};
    const img = a.querySelector('img');
    if (img && !e.image && /^https?:/.test(img.currentSrc || img.src || '')) e.image = img.currentSrc || img.src;
    const t = (a.innerText || '').trim().split('\\n').map((x) => x.trim()).filter((x) => x.length > 25)[0] || '';
    if (t.length > e.title.length) e.title = t;
    by.set(href, e);
  }
  return [...by.values()].filter((e) => e.image && e.title.length >= 30 && !hard.test(e.title))
    .slice(0, 3).map((e) => ({title: e.title.slice(0, 110), image: e.image}));
}
"""


def _png_data(path: Path) -> str:
    return "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode()


def _date(iso: str) -> str:
    from datetime import datetime
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).strftime("%b %-d, %Y")
    except Exception:  # noqa: BLE001
        return ""


# The iPhone chrome Apple News shows while reading (matched to real in-app
# screenshots, docs/screenshots_document.md): the status bar over the text, no
# app header, two floating round buttons at the bottom, and the small blue "Ad"
# pill in the ad's corner (no "Advertisement" band).
_CHROME_CSS = """
 .sb{{position:fixed;top:0;left:0;right:0;height:47px;z-index:5;display:flex;align-items:center;
      justify-content:space-between;padding:0 30px 0 38px;font:600 17px Inter,-apple-system,sans-serif;color:#000}}
 .sb svg{{display:block}}
 .fab{{position:fixed;bottom:30px;width:46px;height:46px;border-radius:50%;background:rgba(255,255,255,.94);
       box-shadow:0 2px 14px rgba(0,0,0,.14);display:flex;align-items:center;justify-content:center;z-index:5}}
 .fab.l{{left:27px}} .fab.r{{right:27px}}
 .fade{{position:fixed;left:0;right:0;bottom:0;height:120px;z-index:4;
        background:linear-gradient(rgba(255,255,255,0),rgba(255,255,255,.92))}}
 .pill{{position:absolute;right:5px;bottom:5px;background:rgba(150,190,240,.92);color:#fff;
        font:500 12px Inter,-apple-system,sans-serif;padding:1px 6px;border-radius:5px}}
"""
_CHROME_HTML = """
<div class="sb"><span>9:41</span><span style="display:flex;gap:6px;align-items:center">
<svg width="18" height="12" viewBox="0 0 18 12"><rect x="0" y="8" width="3" height="4" rx="1"/><rect x="5" y="5.5" width="3" height="6.5" rx="1"/><rect x="10" y="3" width="3" height="9" rx="1"/><rect x="15" y="0" width="3" height="12" rx="1"/></svg>
<svg width="16" height="12" viewBox="0 0 16 12"><path d="M8 11.5 5.6 9a3.4 3.4 0 0 1 4.8 0zM3.5 6.9a6.4 6.4 0 0 1 9 0l-1.4 1.4a4.4 4.4 0 0 0-6.2 0zM1.3 4.7a9.5 9.5 0 0 1 13.4 0l-1.4 1.4a7.5 7.5 0 0 0-10.6 0z"/></svg>
<svg width="27" height="13" viewBox="0 0 27 13"><rect x=".5" y=".5" width="23" height="12" rx="3.5" fill="none" stroke="#000" opacity=".4"/><rect x="2" y="2" width="20" height="9" rx="2"/><rect x="25" y="4.5" width="1.5" height="4" rx=".7" opacity=".4"/></svg>
</span></div>
<div class="fade"></div>
<div class="fab l"><svg width="22" height="22" viewBox="0 0 22 22"><rect x="2" y="3" width="18" height="17" rx="4" fill="#f2384a"/><rect x="5" y="1" width="12" height="3" rx="1.5" fill="#f2384a" opacity=".7"/></svg></div>
<div class="fab r"><svg width="22" height="22" viewBox="0 0 22 22" fill="none" stroke="#000" stroke-width="2.4" stroke-linecap="round"><circle cx="9.5" cy="9.5" r="6.5"/><path d="m14.5 14.5 5 5"/></svg></div>
"""
# Banners run edge to edge; a medium rectangle sits centred at ~282pt with air.
_MREC = {(900, 750), (300, 250)}


def story_html(art: dict, creative_png: Path | None, w: int, h: int, where: str) -> str:
    """A Newsweek story in Apple News' article view, with the ad where Apple puts it."""
    paras = [html.escape(p) for p in art.get("paras") or []] or ["&nbsp;"]
    ad = ""
    if creative_png is not None and where == "inline":
        aw = 282 if (w, h) in _MREC or w / max(h, 1) < 1.5 else VW
        ah = round(aw * h / w)
        ad = (f'<div class="ad"><div class="box" style="width:{aw}px;height:{ah}px">'
              f'<img id="ad" src="{_png_data(creative_png)}" width="{aw}" height="{ah}">'
              f'<span class="pill">Ad</span></div></div>')
    body = "".join(f"<p>{p}</p>" + (ad if i == 2 else "") for i, p in enumerate(paras))
    if len(paras) < 3:
        body += ad
    byline = " · ".join(x for x in (html.escape(art.get("author") or ""), _date(art.get("date") or "")) if x)
    hero = f'<img class="hero" src="{html.escape(art["image"])}">' if art.get("image") else ""
    css = _CHROME_CSS.replace("{{", "{").replace("}}", "}")
    return f"""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width={VW}">
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&family=Source+Serif+4:opsz,wght@8..60,700&display=swap" rel="stylesheet">
<style>
 html,body{{margin:0;background:#fff;color:#000;font-family:Inter,-apple-system,Helvetica,Arial,sans-serif;-webkit-font-smoothing:antialiased}}
 .hero{{width:100%;display:block;aspect-ratio:3/2;object-fit:cover;margin-top:47px}}
 .wrap{{padding:18px 26px 140px}}
 .pub{{font:700 22px "Source Serif 4",Georgia,serif;color:#e01b22;margin-bottom:6px}}
 h1{{font-family:Inter,-apple-system,sans-serif;font-size:29px;line-height:1.15;margin:4px 0 10px;font-weight:700;letter-spacing:-.01em}}
 .dek{{font-size:19px;line-height:1.4;color:#3a3a3c;margin:0 0 12px}}
 .by{{font-size:14px;color:#8e8e93;margin-bottom:22px}}
 p{{font-size:18.5px;line-height:1.45;margin:0 0 20px;letter-spacing:-.005em}}
 .ad{{margin:58px -26px 64px;display:flex;justify-content:center}}
 .box{{position:relative}} .box img{{display:block}}
{css}</style></head><body>
{_CHROME_HTML}
{hero}<div class="wrap"><div class="pub">Newsweek</div><h1>{html.escape(art.get("title") or "")}</h1>
<div class="dek">{html.escape(art.get("dek") or "")}</div><div class="by">{byline}</div>{body}</div>
</body></html>"""


def feed_html(art: dict, creative_png: Path, v: dict, related: list, advertiser: str = "") -> str:
    """A native promoted article in the "More From Newsweek" feed under a story,
    as Apple News shows it (matched to a real in-app screenshot): a card headed
    by the blue "Ad" pill and "by <advertiser>", headline, square thumbnail."""
    adv = html.escape(v.get("ANAdvertiserName") or v.get("Advertiser") or v.get("Sponsor") or advertiser)
    head = html.escape(v.get("Headline") or "")
    def card(top: str, title: str, img: str, meta: str, ad: bool = False) -> str:
        return (f'<div class="card"><div class="top{" ad" if ad else ""}">{top}</div><div class="row">'
                f'<div class="t">{title}</div><img class="th" src="{img}"></div><div class="meta">{meta}</div></div>')
    cards = [card(f'<span class="pill2">Ad</span>{" by " + adv if adv else ""}', head,
                  _png_data(creative_png), "Sponsored", ad=True)]
    for r in related[:3]:
        cards.append(card('<span class="np">Newsweek</span>', html.escape(r["title"]), html.escape(r["image"]), ""))
    css = _CHROME_CSS.replace("{{", "{").replace("}}", "}")
    return f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width={VW}">
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&family=Source+Serif+4:opsz,wght@8..60,900&display=swap" rel="stylesheet">
<style>
 html,body{{margin:0;background:#f2f2f7;font-family:Inter,-apple-system,sans-serif;color:#000;-webkit-font-smoothing:antialiased}}
 .bar{{display:flex;justify-content:space-between;padding:56px 18px 0}}
 .circ{{width:44px;height:44px;border-radius:50%;background:#fff;display:flex;align-items:center;justify-content:center;font-size:24px}}
 .tools{{height:44px;border-radius:22px;background:#fff;display:flex;gap:26px;align-items:center;padding:0 20px;font-size:19px}}
 .more{{color:#8e8e93;font:600 15px Inter;margin:22px 16px 0}}
 .mark{{color:#d71920;font:900 40px/1 "Source Serif 4",Georgia,serif;letter-spacing:-.03em;margin:2px 16px 16px}}
 .card{{background:#fff;border-radius:18px;margin:0 16px 12px;overflow:hidden;padding-bottom:12px}}
 .top{{background:#eeeef2;padding:6px 14px;font:700 13px Inter;color:#e0245e}}
 .top.ad{{background:#e8f0fb;color:#7ea6dc}}
 .pill2{{background:#8fb5ea;color:#fff;border-radius:5px;padding:1px 5px;margin-right:4px;font-weight:500}}
 .np{{color:#d71920}}
 .row{{display:flex;gap:12px;padding:10px 14px 0}}
 .t{{flex:1;font:700 18px/1.17 Inter;letter-spacing:-.02em}}
 .th{{width:104px;height:104px;border-radius:10px;object-fit:cover;flex:none;background:#eee}}
 .meta{{color:#8e8e93;font-size:13px;padding:8px 14px 0;min-height:14px}}
{css}</style></head><body>
<div class="sb">{_CHROME_HTML.split('<div class="sb">', 1)[1].split('</div>', 1)[0]}</div>
<div class="bar"><div class="circ">&#x2039;</div><div class="tools"><svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="#000" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M7 11v9H4v-9zM7 11l4-7c1.5 0 2.5 1 2.2 2.6L12.6 10H19a2 2 0 0 1 2 2.3l-1.2 6A2 2 0 0 1 17.8 20H7"/></svg><svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="#000" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><g transform="rotate(180 12 12)"><path d="M7 11v9H4v-9zM7 11l4-7c1.5 0 2.5 1 2.2 2.6L12.6 10H19a2 2 0 0 1 2 2.3l-1.2 6A2 2 0 0 1 17.8 20H7"/></g></svg><svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="#000" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3v12M8 7l4-4 4 4M6 11H5v10h14V11h-1"/></svg><span style="font-size:22px;letter-spacing:2px">&#x2022;&#x2022;&#x2022;</span></div></div>
<div class="more">More From</div><div class="mark">Newsweek</div>
{"".join(cards)}
</body></html>"""


def fullscreen_html(creative_png: Path) -> str:
    css = _CHROME_CSS.replace("{{", "{").replace("}}", "}")
    return f"""<!doctype html><html><head><meta charset="utf-8">
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@500;600&display=swap" rel="stylesheet"><style>
 html,body{{margin:0;background:#000;height:100%}}
 img{{position:absolute;inset:0;width:{VW}px;height:{VH}px;object-fit:contain}}  /* 9:16 art on a taller screen: never crop it */
{css} .sb{{color:#fff}} .sb svg{{fill:#fff}} .sb rect[stroke]{{stroke:#fff}}
 .pill{{right:12px;bottom:auto;top:{round((VH + VW * 2208 / 1242) / 2) - 26}px}}
</style></head><body><div class="sb">{_CHROME_HTML.split('<div class="sb">', 1)[1].split('</div>', 1)[0]}</div>
<img src="{_png_data(creative_png)}"><span class="pill">Ad</span></body></html>"""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--line-item", default=os.environ.get("CAPTURE_LINE_ITEM"))
    ap.add_argument("--article-url", default=os.environ.get("CAPTURE_ARTICLE_URL") or "auto")
    ap.add_argument("--out-dir", default=os.environ.get("CAPTURE_OUT_DIR", "/tmp/shots"))
    args = ap.parse_args()
    if not args.line_item:
        ap.error("--line-item is required")
    from playwright.sync_api import sync_playwright

    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    client = cs.GAMClient()._get_soap_client()
    sb = lambda q, n=100: ad_manager.StatementBuilder(version=V).Where(q).Limit(n).ToStatement()  # noqa: E731

    li = (getattr(client.GetService("LineItemService", version=V).getLineItemsByStatement(
        sb(f"id = {int(args.line_item)}", 1)), "results", None) or [None])[0]
    if li is None:
        print(f"!! line item {args.line_item} not found", file=sys.stderr)
        return 1
    order_id = li.orderId
    orders = getattr(client.GetService("OrderService", version=V).getOrdersByStatement(
        sb(f"id = {int(order_id)}", 1)), "results", None) or []
    order_name = getattr(orders[0], "name", "") if orders else ""
    slugs = cs._vertical_slugs(order_name)

    licas = getattr(client.GetService("LineItemCreativeAssociationService", version=V)
                    .getLineItemCreativeAssociationsByStatement(sb(f"lineItemId = {int(args.line_item)}")),
                    "results", None) or []
    active = [la for la in licas if getattr(la, "status", "") == "ACTIVE"] or licas
    ids = [str(la.creativeId) for la in active]
    if not ids:
        print("  ABORTING — the line has no creatives", file=sys.stderr)
        return 1
    creatives = {}
    for c in getattr(client.GetService("CreativeService", version=V).getCreativesByStatement(
            sb(f"id IN ({', '.join(ids)})")), "results", None) or []:
        sz = getattr(c, "size", None)
        creatives[str(c.id)] = {"name": getattr(c, "name", ""), "w": int(getattr(sz, "width", 0) or 0),
                                "h": int(getattr(sz, "height", 0) or 0),
                                "preview": getattr(c, "previewUrl", None)}
        creatives[str(c.id)]["vars"] = _template_vars(c)
        print(f"  creative {c.id} {creatives[str(c.id)]['w']}x{creatives[str(c.id)]['h']} "
              f"{type(c).__name__} template={getattr(c, 'creativeTemplateId', '')} {getattr(c, 'name', '')}")
        for k, v in creatives[str(c.id)]["vars"].items():
            print(f"      {k} = {str(v)[:120]}")

    print(f"LI {args.line_item} on order {order_id}\n  order    : {order_name}\n  creatives: {len(creatives)}")
    # One creative per placement; an iPad size only when its iPhone twin is missing.
    # What each creative is, from its template variables: an Apple ImageAsset
    # (PortraitFile at an Apple size), a sponsorship image (AdImage on a 1x1
    # template: Billboard / Bottom Banner), or a native promoted article
    # (AdImage + Headline). One creative per placement; an iPad size only when
    # its iPhone twin is missing.
    todo, skipped = {}, []
    sizes = {(m["w"], m["h"]) for m in creatives.values()}
    for cid, m in sorted(creatives.items()):
        wh, v = (m["w"], m["h"]), m.get("vars") or {}
        img = next((v[k] for k in ("PortraitFile", "AdImage", "Image", "MainImage", "Logo")
                    if isinstance(v.get(k), str) and v[k].startswith("http")), None)
        if v.get("Headline") and img:
            todo.setdefault("Promoted article", (cid, {**m, "kind": "native", "img": img}))
            continue
        if wh in NOT_SHOT:
            if img and "logo" not in (m["name"] or "").lower():
                label = " ".join(w.capitalize() for w in (m["name"] or "Sponsorship image").split())
                todo.setdefault(label, (cid, {**m, "kind": "image", "img": img}))
            else:
                skipped.append(f"{m['name']}: " + ("sponsor logo (no example of where Apple News places it)"
                                                    if img else NOT_SHOT[wh]))
            continue
        if wh in IPAD_TWIN and IPAD_TWIN[wh] in sizes:
            skipped.append(f"{m['name']} ({wh[0]}x{wh[1]}): iPad size of the {IPAD_TWIN[wh][0]}x{IPAD_TWIN[wh][1]} shot")
            continue
        if not img and not m["preview"]:
            skipped.append(f"{m['name']}: GAM has no preview for it")
            continue
        key = PLACEMENTS.get(IPAD_TWIN.get(wh, wh), ("inline", "Ad"))[1]
        todo.setdefault(key, (cid, {**m, "kind": "apple", "img": img}))
    if not todo:
        print("  ABORTING — Apple News line with no creative that can be rendered ("
              + "; ".join(skipped) + ")", file=sys.stderr)
        return 1

    shots, rendered = [], {}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--disable-dev-shm-usage"])
        if args.article_url == "auto":
            found = cs.find_page(browser, slugs)
            if not found:
                print("  ABORTING — no recent article in the vertical passed both page tests; "
                      "pick one by hand", file=sys.stderr)
                return 2
            args.article_url = found
        ctx = browser.new_context(viewport={"width": VW, "height": VH}, device_scale_factor=DSF,
                                  user_agent=cs.MOBILE_UA, is_mobile=True)
        page = ctx.new_page()
        page.goto(args.article_url, wait_until="domcontentloaded", timeout=60_000)
        page.wait_for_timeout(2500)
        art = page.evaluate(ARTICLE_JS)
        print(f"  story    : {args.article_url}\n             {art.get('title', '')[:90]}")
        related = []
        if any(m.get("kind") == "native" for _, m in todo.values()):
            # "More From Newsweek" cards: real stories, read while the real pages are loaded.
            related = page.evaluate(RELATED_JS)
            neutral = ["/travel", "/personal-finance", "/business", "/culture"]
            for path in [cs.SECTION_PATHS[x] for x in slugs if x in cs.SECTION_PATHS] + neutral:
                if len(related) >= 3:
                    break
                try:
                    page.goto("https://www.newsweek.com" + path, wait_until="domcontentloaded", timeout=60_000)
                    page.wait_for_timeout(3000)
                    seen = {r["title"] for r in related}
                    related += [r for r in page.evaluate(RELATED_JS) if r["title"] not in seen]
                except Exception as e:  # noqa: BLE001
                    print(f"  related stories: {path} failed: {e}")
            print(f"  related  : {len(related)} stor{'y' if len(related) == 1 else 'ies'} for the feed")
        from PIL import Image, ImageStat
        import io

        for label, (cid, m) in todo.items():
            w, h = m["w"], m["h"]
            cre = out / f"_{cid}_creative.png"
            # 1. the artwork: the template's own image, else the GAM preview
            if m.get("img"):
                r = ctx.request.get(m["img"], timeout=60_000)
                if not r.ok:
                    skipped.append(f"{m['name']}: its image didn't download ({r.status})")
                    continue
                Image.open(io.BytesIO(r.body())).convert("RGB").save(cre)
            else:
                scale = 1 if (w, h) == (300, 250) else (2 if w == 1536 else 3)
                cpage = browser.new_page(viewport={"width": max(1, round(w / scale)), "height": max(1, round(h / scale))},
                                         device_scale_factor=scale)
                cpage.goto(m["preview"], wait_until="load", timeout=60_000)
                cpage.wait_for_timeout(4000)
                asset = _template_asset(cpage.evaluate("() => document.body ? document.body.innerText : ''"))
                if asset:
                    r = ctx.request.get(asset, timeout=60_000)
                    if not r.ok:
                        skipped.append(f"{m['name']} ({w}x{h}): its image asset didn't download ({r.status})")
                        cpage.close()
                        continue
                    Image.open(io.BytesIO(r.body())).convert("RGB").save(cre)
                else:
                    cpage.screenshot(path=str(cre))
                cpage.close()
            with Image.open(cre) as im:
                spread = max(hi - lo for lo, hi in ImageStat.Stat(im.convert("L")).extrema)
                iw, ih = im.size
            if spread < 8:
                skipped.append(f"{m['name']}: the creative rendered blank")
                print(f"  !! {m['name']}: rendered blank — not shot")
                continue
            if (w, h) in NOT_SHOT:  # 1x1 template: the artwork's own size is the slot
                w, h = iw, ih
            tag = f"{args.line_item}_{cid}_{w}x{h}_mobile"
            cre = cre.rename(out / f"{tag}_creative.png")
            # 2. in context
            if m["kind"] == "native":
                tok = order_name.split("_")
                html_ = feed_html(art, cre, m.get("vars") or {}, related,
                                  tok[7].replace("-", " ") if len(tok) > 8 else "")
            elif m["kind"] == "image" or PLACEMENTS.get(IPAD_TWIN.get((w, h), (w, h)), ("inline",))[0] == "inline":
                html_ = story_html(art, cre, w, h, "inline")
            else:
                html_ = fullscreen_html(cre)
            page.set_content(html_, wait_until="networkidle", timeout=60_000)
            page.evaluate("() => window.scrollTo(0, 0)")
            if m["kind"] != "native" and 'id="ad"' in html_:
                page.evaluate("() => document.getElementById('ad').scrollIntoView({block: 'center'})")
            page.wait_for_timeout(800)
            ctx_png = out / f"{tag}_context.png"
            page.screenshot(path=str(ctx_png))
            from frame_device_shot import frame
            frame(Image.open(ctx_png), "phone").save(out / f"{tag}_context_framed.png")
            shots.append(ctx_png.name)
            rendered[tag] = {"creative": cid, "placement": label}
            print(f"  shot {label}: {w}x{h} creative {cid} ({m['name']})")
        browser.close()

    from datetime import datetime
    from zoneinfo import ZoneInfo
    st = getattr(li, "stats", None)
    imp = int(getattr(st, "impressionsDelivered", 0) or 0) if st else 0
    clk = int(getattr(st, "clicksDelivered", 0) or 0) if st else 0
    delivery = {"start": _dt(getattr(li, "startDateTime", None)),
                "end": _dt(getattr(li, "endDateTime", None)), "impressions": imp, "clicks": clk}
    (out / "manifest.json").write_text(json.dumps({
        "surface": "apple_news", "delivery": delivery,
        "order_id": str(order_id), "order_name": order_name,
        "line_item_id": str(args.line_item), "line_item_name": getattr(li, "name", ""),
        "article_url": args.article_url,
        "captured": datetime.now(ZoneInfo("America/New_York")).strftime("%-d %b %Y, %-I:%M %p ET"),
        "shots": sorted(shots), "skipped": skipped, "rendered": rendered,
    }, indent=2))
    print(f"\n{len(shots)} shot(s) -> {out}")
    for s in skipped:
        print(f"  - not shot: {s}")
    if not shots:
        print("  ABORTING — none of the line's Apple News creatives rendered", file=sys.stderr)
    return 0 if shots else 1


if __name__ == "__main__":
    raise SystemExit(main())
