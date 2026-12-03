#!/usr/bin/env python3
"""Proof-of-placement shots for lines GAM can't preview on-site: programmatic
(PG / PD) lines, whose creatives come from the buyer's DSP.

GAM's API holds only placeholder records for those creatives (no artwork, no
tag, `PREVIEW_PROGRAMMATIC` on getPreviewUrl). The real ads are visible in the
GAM UI: the line's **Creative review** tab shows every buyer creative it served,
at full size. Save each one there as `<W>x<H>.png` (2x is fine) into a folder,
then this places each image into an ad slot of that size on a live newsweek.com
article that passes the same page tests as every other deck (vertical match +
brand safe), shoots it in context, and frames it.

The slot is a real GPT slot on the page: one already showing an iframe of that
exact size, else one whose GPT size list includes it. Its contents are replaced
with the creative image, nothing else on the page is touched. The deck says
plainly that the ad was placed, not served (manifest `surface: placed`).

Output contract matches capture_screenshots.py, so screenshots_auto_spec.py and
build_screenshots_deck.py build the deck unchanged.

Usage:
  python scripts/place_creatives.py --images DIR --line-item 7429053992 \\
      --order-name "Newsweek_PG_Tech_..." [--article-url auto] [--out-dir /tmp/shots] \\
      [--flight "11/01/2026 To 11/10/2026" --impressions 310144 --clicks 258]
"""
from __future__ import annotations

import argparse
import base64
import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import capture_screenshots as cs  # noqa: E402  (page tests, overlays, framing)

# Where each size can go. A size that doesn't fit a viewport is never shot there.
DEVICES = {"desktop": (1600, 1000, False), "mobile": (390, 844, True)}

FIND_SLOT_JS = """
([w, h]) => {
  const slots = (window.googletag && googletag.pubads) ? googletag.pubads().getSlots() : [];
  const fits = (s) => { try { return s.getSizes().some((z) => z && z.getWidth && z.getWidth() === w && z.getHeight() === h); } catch (e) { return false; } };
  const vis = (el) => { const r = el.getBoundingClientRect(); const cs = getComputedStyle(el);
    return r.width > 0 && cs.display !== 'none' && cs.visibility !== 'hidden'; };
  // 1. a slot already showing an iframe of exactly this size
  for (const fr of document.querySelectorAll('iframe[id^="google_ads_iframe"]')) {
    if (fr.getAttribute('width') != String(w) || fr.getAttribute('height') != String(h) || !vis(fr)) continue;
    const s = slots.find((x) => { const d = document.getElementById(x.getSlotElementId()); return d && d.contains(fr); });
    if (s) return {div: s.getSlotElementId(), how: 'exact-size iframe'};
  }
  // 2. a visible slot whose GPT size list takes this size (not the sticky footer unless it's a footer size)
  for (const s of slots) {
    const d = document.getElementById(s.getSlotElementId());
    if (d && fits(s) && vis(d.parentElement || d)) return {div: s.getSlotElementId(), how: 'slot accepts the size'};
  }
  return null;
}
"""

PLACE_JS = """
([id, w, h, src]) => {
  const d = document.getElementById(id);
  if (!d) return false;
  try {  // GAM must not render (or refresh) its own ad over the placed one
    const s = googletag.pubads().getSlots().find((x) => x.getSlotElementId() === id);
    if (s) googletag.destroySlots([s]);
  } catch (e) {}
  d.innerHTML = '';
  const img = new Image(w, h);
  img.src = src; img.id = 'nw-placed';
  img.style.cssText = `display:block;width:${w}px;height:${h}px;margin:0 auto`;
  d.style.minHeight = h + 'px'; d.style.display = 'block'; d.style.visibility = 'visible';
  for (let p = d.parentElement, i = 0; p && i < 3; p = p.parentElement, i++) {
    if (getComputedStyle(p).display === 'none') p.style.display = 'block';
  }
  d.appendChild(img);
  return true;
}
"""

PLACEMENT = {"970x250": "Billboard", "728x90": "Leaderboard", "300x250": "Medium rectangle",
             "300x600": "Half page", "320x50": "Mobile banner", "300x50": "Mobile banner"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--images", required=True, type=Path, help="folder of <W>x<H>.png creatives")
    ap.add_argument("--line-item", required=True)
    ap.add_argument("--order-id", default="")
    ap.add_argument("--order-name", required=True)
    ap.add_argument("--line-item-name", default="")
    ap.add_argument("--article-url", default="auto")
    ap.add_argument("--out-dir", default="/tmp/shots", type=Path)
    ap.add_argument("--flight", default="")
    ap.add_argument("--impressions", type=int, default=0)
    ap.add_argument("--clicks", type=int, default=0)
    ap.add_argument("--source", default="GAM Creative review",
                    help="where the creative images came from (printed on every slide)")
    a = ap.parse_args()
    from playwright.sync_api import sync_playwright

    out = a.out_dir
    out.mkdir(parents=True, exist_ok=True)
    imgs = {}
    for f in sorted(a.images.glob("*.png")):
        m = re.fullmatch(r"(\d+)x(\d+)", f.stem)
        if m:
            imgs[(int(m[1]), int(m[2]))] = f
    if not imgs:
        print(f"  ABORTING — no <W>x<H>.png creatives in {a.images}", file=sys.stderr)
        return 1
    slugs = cs._vertical_slugs(a.order_name)
    shots, skipped, rendered = [], [], {}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--disable-dev-shm-usage"])
        if a.article_url == "auto":
            a.article_url = cs.find_page(browser, slugs) or ""
            if not a.article_url:
                print("  ABORTING — no recent article in the vertical passed both page tests", file=sys.stderr)
                return 2
        print(f"  article  : {a.article_url}")
        for dev, (vw, vh, mobile) in DEVICES.items():
            todo = [(w, h) for (w, h) in imgs if w <= vw - (20 if mobile else 48)]
            phone = lambda w, h: w <= 336 and h <= 100  # noqa: E731  (320x50, 300x50: phone banners)
            if mobile:  # phones get the phone sizes and the rectangle, not a scaled leaderboard
                todo = [(w, h) for (w, h) in todo if w <= 336]
            else:
                todo = [(w, h) for (w, h) in todo if not phone(w, h)]
            if not todo:
                continue
            kw = dict(viewport={"width": vw, "height": vh}, device_scale_factor=2)
            if mobile:
                kw.update(user_agent=cs.MOBILE_UA, is_mobile=True, has_touch=True)
            ctx = browser.new_context(**kw)
            for (w, h) in sorted(todo, key=lambda x: -x[0] * x[1]):
                page = ctx.new_page()
                page.goto(a.article_url, wait_until="domcontentloaded", timeout=60_000)
                cs._wait_ready(page)
                # Walk the page so lazy slots define and render, then back to the top.
                for y in range(0, 9000, 700):
                    page.evaluate(f"window.scrollTo(0, {y})")
                    page.wait_for_timeout(350)
                page.evaluate("window.scrollTo(0, 0)")
                page.wait_for_timeout(1500)
                hit = page.evaluate(FIND_SLOT_JS, [w, h])
                size = f"{w}x{h}"
                if not hit:
                    skipped.append(f"{size} on {dev}: no ad slot of that size on the page")
                    print(f"  !! {size} on {dev}: no slot takes that size — not shot")
                    page.close()
                    continue
                src = "data:image/png;base64," + base64.b64encode(imgs[(w, h)].read_bytes()).decode()
                page.evaluate(PLACE_JS, [hit["div"], w, h, src])
                page.wait_for_timeout(400)
                page.evaluate(cs.HIDE_OVERLAYS_JS)
                page.evaluate("() => document.getElementById('nw-placed').scrollIntoView({block: 'center'})")
                page.wait_for_timeout(700)
                tag = f"{a.line_item}_0_{size}_{dev}"
                before = len(shots)
                cs._frame_and_record(out, tag, page, mobile, shots)
                if len(shots) > before:
                    rendered[tag] = {"placement": PLACEMENT.get(size, "Ad"),
                                     "note": f"creative from {a.source} · placed in slot {hit['div']}, not served"}
                    print(f"  shot {size} on {dev}: slot {hit['div']} ({hit['how']})")
                page.close()
            ctx.close()
        browser.close()

    from datetime import datetime
    from zoneinfo import ZoneInfo
    start, _, end = a.flight.partition(" To ")
    (out / "manifest.json").write_text(json.dumps({
        "surface": "placed", "source": a.source,
        "order_id": a.order_id, "order_name": a.order_name,
        "line_item_id": str(a.line_item), "line_item_name": a.line_item_name,
        "article_url": a.article_url,
        "captured": datetime.now(ZoneInfo("America/New_York")).strftime("%-d %b %Y, %-I:%M %p ET"),
        "delivery": {"start": start, "end": end, "impressions": a.impressions, "clicks": a.clicks}
        if a.flight or a.impressions else {},
        "shots": sorted(shots), "skipped": skipped, "rendered": rendered,
    }, indent=2))
    print(f"\n{len(shots)} shot(s) -> {out}")
    for s in skipped:
        print(f"  - not shot: {s}")
    return 0 if shots else 1


if __name__ == "__main__":
    raise SystemExit(main())
