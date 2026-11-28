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


def _png_data(path: Path) -> str:
    return "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode()


def _date(iso: str) -> str:
    from datetime import datetime
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).strftime("%b %-d, %Y")
    except Exception:  # noqa: BLE001
        return ""


def story_html(art: dict, creative_png: Path | None, w: int, h: int, where: str) -> str:
    """A Newsweek story in Apple News' article view, with the ad where Apple puts it."""
    paras = [html.escape(p) for p in art.get("paras") or []] or ["&nbsp;"]
    ad = ""
    if creative_png is not None and where == "inline":
        ad_h = round(VW * h / w)
        ad = (f'<div class="ad"><div class="adl">Advertisement</div>'
              f'<img id="ad" src="{_png_data(creative_png)}" width="{VW}" height="{ad_h}"></div>')
    body = "".join(f"<p>{p}</p>" + (ad if i == 2 else "") for i, p in enumerate(paras))
    if len(paras) < 3:
        body += ad
    byline = " · ".join(x for x in (html.escape(art.get("author") or ""), _date(art.get("date") or "")) if x)
    hero = f'<img class="hero" src="{html.escape(art["image"])}">' if art.get("image") else ""
    return f"""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width={VW}">
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;600;700&family=Source+Serif+4:opsz,wght@8..60,700&display=swap" rel="stylesheet">
<style>
 html,body{{margin:0;background:#fff;color:#1c1c1e;font-family:Inter,-apple-system,Helvetica,Arial,sans-serif;-webkit-font-smoothing:antialiased}}
 .status{{height:47px}}
 .nav{{position:sticky;top:0;z-index:2;background:#fff;height:44px;display:flex;align-items:center;
       justify-content:space-between;padding:0 14px;border-bottom:.5px solid #d8d8dc}}
 .nav .back{{color:#e8303a;font-size:17px;display:flex;align-items:center;gap:4px}}
 .nav .mark{{font-weight:800;letter-spacing:.08em;font-size:15px;color:#e01b22}}
 .nav .tools{{color:#e8303a;font-size:17px;letter-spacing:12px}}
 .hero{{width:100%;display:block;aspect-ratio:3/2;object-fit:cover}}
 .wrap{{padding:16px 20px 40px}}
 .pub{{font-size:12px;font-weight:700;letter-spacing:.12em;color:#e01b22;text-transform:uppercase}}
 h1{{font-family:"Source Serif 4",Georgia,serif;font-size:28px;line-height:1.14;margin:8px 0 10px;font-weight:700}}
 .dek{{font-size:17px;line-height:1.4;color:#3a3a3c;margin:0 0 12px}}
 .by{{font-size:13px;color:#8e8e93;margin-bottom:18px}}
 p{{font-size:17px;line-height:1.5;margin:0 0 16px}}
 .ad{{margin:8px -20px 22px;background:#f2f2f7;padding:8px 0 0}}
 .adl{{font-size:10px;letter-spacing:.08em;text-transform:uppercase;color:#8e8e93;text-align:center;margin-bottom:6px}}
 .ad img{{display:block}}
</style></head><body>
<div class="status"></div>
<div class="nav"><span class="back">&#x2039; Today</span><span class="mark">NEWSWEEK</span><span class="tools">aA &#x2934;</span></div>
{hero}<div class="wrap"><div class="pub">Newsweek</div><h1>{html.escape(art.get("title") or "")}</h1>
<div class="dek">{html.escape(art.get("dek") or "")}</div><div class="by">{byline}</div>{body}</div>
</body></html>"""


def fullscreen_html(creative_png: Path) -> str:
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
 html,body{{margin:0;background:#000;height:100%}}
 img{{position:absolute;inset:0;width:{VW}px;height:{VH}px;object-fit:contain}}  /* 9:16 art on a taller screen: never crop it */
 .adl{{position:absolute;top:54px;left:16px;font:600 11px Inter,Helvetica,sans-serif;letter-spacing:.08em;
       text-transform:uppercase;color:#fff;background:rgba(0,0,0,.45);padding:4px 8px;border-radius:6px}}
</style></head><body><img src="{_png_data(creative_png)}"><div class="adl">Advertisement</div></body></html>"""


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

    print(f"LI {args.line_item} on order {order_id}\n  order    : {order_name}\n  creatives: {len(creatives)}")
    # One creative per placement; an iPad size only when its iPhone twin is missing.
    todo, skipped = {}, []
    sizes = {(m["w"], m["h"]) for m in creatives.values()}
    for cid, m in sorted(creatives.items()):
        wh = (m["w"], m["h"])
        if wh in NOT_SHOT:
            skipped.append(f"{m['name']}: {NOT_SHOT[wh]}")
            continue
        if wh in IPAD_TWIN and IPAD_TWIN[wh] in sizes:
            skipped.append(f"{m['name']} ({wh[0]}x{wh[1]}): iPad size of the {IPAD_TWIN[wh][0]}x{IPAD_TWIN[wh][1]} shot")
            continue
        key = PLACEMENTS.get(IPAD_TWIN.get(wh, wh), ("inline", "Ad"))[1]
        if not m["preview"]:
            skipped.append(f"{m['name']}: GAM has no preview for it")
            continue
        todo.setdefault(key, (cid, m))
    if not todo:
        print("  ABORTING — Apple News line with no creative a preview can render ("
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

        for label, (cid, m) in todo.items():
            w, h = m["w"], m["h"]
            tw, th = IPAD_TWIN.get((w, h), (w, h))
            where = PLACEMENTS.get((tw, th), ("inline", ""))[0]
            # Apple sizes are 3x iPhone / 2x iPad pixels; 300x250 is a plain 1x MREC.
            scale = 1 if (w, h) == (300, 250) else (2 if w == 1536 else 3)
            # 1. the creative alone, at its spec pixels
            cpage = browser.new_page(viewport={"width": max(1, round(w / scale)), "height": max(1, round(h / scale))},
                                     device_scale_factor=scale)
            cpage.goto(m["preview"], wait_until="load", timeout=60_000)
            cpage.wait_for_timeout(4000)
            tag = f"{args.line_item}_{cid}_{w}x{h}_mobile"
            cre = out / f"{tag}_creative.png"
            from PIL import Image, ImageStat
            # Apple News templates preview as their ad JSON ({"TemplateType": "ImageAsset",
            # "PortraitFile": <image url>, ...}): the artwork is that image, not the page.
            asset = _template_asset(cpage.evaluate("() => document.body ? document.body.innerText : ''"))
            if asset:
                r = ctx.request.get(asset, timeout=60_000)
                if not r.ok:
                    skipped.append(f"{m['name']} ({w}x{h}): its image asset didn't download ({r.status})")
                    cpage.close()
                    continue
                import io
                Image.open(io.BytesIO(r.body())).convert("RGB").save(cre)
            else:
                cpage.screenshot(path=str(cre))
            cpage.close()
            with Image.open(cre) as im:
                spread = max(hi - lo for lo, hi in ImageStat.Stat(im.convert("L")).extrema)
            if spread < 8:
                skipped.append(f"{m['name']} ({w}x{h}): the GAM preview rendered blank")
                print(f"  !! {w}x{h}: preview rendered blank — not shot")
                continue
            # 2. in the story
            page.set_content(story_html(art, cre, w, h, where) if where == "inline" else fullscreen_html(cre),
                             wait_until="networkidle", timeout=60_000)
            if where == "inline":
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
    (out / "manifest.json").write_text(json.dumps({
        "surface": "apple_news",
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
