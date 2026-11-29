#!/usr/bin/env python3
"""Capture proof-of-placement screenshots of a line item's creatives, live on a
newsweek.com article page.

For every creative on the line item, and every viewport the creative can
actually fill, this mints a GAM on-site preview URL
(`LineItemCreativeAssociationService.getPreviewUrl` — which forces GAM to serve
THAT creative on THAT page, bypassing targeting), loads it in Playwright,
scrolls the lazy content slot into view, and takes two shots: the ad in
context, and a close crop.

Three things it does that a generic screenshot does not:

1. **Gates the page.** The article must pass both tests from
   `docs/screenshots_document.md` before anything is shot — `cat`/`sitecat`
   matching the campaign's vertical, `brandsafe` = `y`, and no brand-safety
   label in `adexclusion`. Any other `adexclusion` label is reported and does
   not block — it is inventory hygiene, not a verdict on the content. A
   failing page aborts with the reason; `--no-gate` overrides for a
   deliberate off-vertical shot.
2. **Skips impossible combinations.** A 970x250 cannot fill a 390px mobile
   slot; GAM falls through to house inventory and you get a screenshot of a
   Newsweek membership ad instead of the client's creative (seen for real,
   2026-09-21). Each creative is only shot where its width fits.
3. **Hides the consent overlay** rather than clicking it. The Ketch "Your
   Privacy Choices" panel covers the lower half of every shot. This sets
   `display:none` on it — it does not accept, decline or otherwise answer the
   banner, so no consent is given on anyone's behalf.
4. **Frames the shots.** Each context shot also gets a `_framed` copy in a
   device frame — an iPhone on mobile, a MacBook Pro on desktop
   (`frame_device_shot.py`) — and that is the one the deck uses. The raw
   capture is kept untouched beside it, and the frame covers none of it.

Shots land in --out-dir, named
`<lineitem>_<creative>_<size>_<viewport>_<context|crop>.png`.

Usage:
  python scripts/capture_screenshots.py --line-item 7431083515 \
      --article-url https://www.newsweek.com/... [--out-dir /tmp/shots]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

_env = REPO_ROOT / ".env"
if _env.exists():
    for _line in _env.read_text().splitlines():
        _line = _line.strip()
        if not _line or _line.startswith("#") or "=" not in _line:
            continue
        _k, _v = _line.split("=", 1)
        os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))

from gam_client import GAMClient  # noqa: E402
from googleads import ad_manager  # noqa: E402

V = "v202605"

# (name, width, height, is_mobile). A creative is shot on a viewport only when
# it fits inside it with room for the page's own margins.
VIEWPORTS = [
    ("desktop", 1600, 1000, False),
    ("mobile", 390, 844, True),
]

MOBILE_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
             "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 "
             "Mobile/15E148 Safari/604.1")

# Sizes that only serve in the fixed footer slot `dfp-ad-sticky`, per viewport.
# No in-article slot accepts them (desktop inarticle = 300x250/970x250, mobile
# = 300x250/336x280), so the generic "first google_ads_iframe" fallback shoots a
# house ad in an in-article well instead (seen 2026-11-13, NewDayUSA). Mobile's
# sticky takes 300x50/320x50, desktop's takes 728x90; a sticky size on the other
# viewport has no slot at all and is skipped.
STICKY_SIZES = {
    "mobile": {(320, 50), (300, 50)},
    "desktop": {(728, 90)},
}

STICKY_STATE_JS = """
() => {
  const d = document.getElementById('dfp-ad-sticky');
  if (!d) return {present: false};
  return {present: true,
          iframes: [...d.querySelectorAll('iframe')].map(f => {
            const r = f.getBoundingClientRect();
            return {w: f.width, h: f.height, rw: Math.round(r.width),
                    rh: Math.round(r.height), top: Math.round(r.top)};
          })};
}
"""

STICKY_REFRESH_JS = """
() => {
  try {
    const s = googletag.pubads().getSlots()
      .find(x => x.getSlotElementId() === 'dfp-ad-sticky');
    if (!s) return false;
    googletag.pubads().refresh([s]);
    return true;
  } catch (e) { return String(e); }
}
"""


def _wait_for_sticky(page, cw: int, ch: int, timeout_ms: int = 20_000):
    """Poll the sticky slot for an iframe of the creative's size.

    Returns (element_or_None, last_state). Refreshes the sticky slot once,
    halfway through, in case the slot was requested before the scroll walk
    made it eligible — the preview cookie rides along on the refresh.
    """
    sel = f'#dfp-ad-sticky iframe[width="{cw}"][height="{ch}"]'
    waited, refreshed, state = 0, False, None
    while waited < timeout_ms:
        el = page.query_selector(sel)
        if el:
            box = el.bounding_box()
            if box and box["height"] > 0:
                return el, page.evaluate(STICKY_STATE_JS)
        if not refreshed and waited >= timeout_ms // 2:
            page.evaluate(STICKY_REFRESH_JS)
            refreshed = True
        page.wait_for_timeout(1000)
        waited += 1000
    state = page.evaluate(STICKY_STATE_JS)
    return None, state

# The consent overlay, and anything else that sits over the page. Hidden, never
# clicked — hiding is not consenting.
HIDE_OVERLAYS_JS = """
() => {
  const sels = ['#ketch-consent-banner', '[class*="ketch"]', '[id*="ketch"]',
                '[class*="consent"]', '[id*="onetrust"]', '[class*="onetrust"]',
                '[aria-label*="Privacy"]', '[class*="privacy-choices"]',
                // the "Membership · Upgrade today" paywall drawer
                '[class*="paywallDrawer"]',
                // Google One Tap ("Sign in to newsweek.com with Google") —
                // shows on a phone UA and sits right over the sticky footer.
                '#credential_picker_container',
                'iframe[src*="accounts.google.com/gsi"]'];
  let n = 0;
  // Ketch's "Your Privacy Choices" panel shows up under several markups;
  // catch it by what it says, not only by class.
  for (const el of document.querySelectorAll('div, section, aside')) {
    const cs = getComputedStyle(el);
    if ((cs.position === 'fixed' || cs.position === 'sticky') && /Your Privacy Choices|Manage Preferences/i.test(el.innerText || '')
        && el.getBoundingClientRect().height > 40 && el.getBoundingClientRect().width < innerWidth * 0.9) {
      el.style.setProperty('display', 'none', 'important'); n++;
    }
  }
  for (const s of sels) {
    for (const el of document.querySelectorAll(s)) {
      const r = el.getBoundingClientRect();
      // only kill things that actually overlay the page
      const cs = getComputedStyle(el);
      if ((cs.position === 'fixed' || cs.position === 'sticky') && r.height > 40) {
        el.style.setProperty('display', 'none', 'important');
        n++;
      }
    }
  }
  return n;
}
"""

# What's on screen that could be Newsweek's custom interstitial: the GPT
# `interstitial` slot iframe (visible = rendered in-frame), and any large
# fixed/absolute layer covering most of the viewport (a creative that breaks
# out of its iframe into the page, like the Mobkoi formats).
INTERSTITIAL_PROBE_JS = """
() => {
  const vw = innerWidth, vh = innerHeight;
  const vis = (e) => { const cs = getComputedStyle(e), r = e.getBoundingClientRect();
    return cs.display !== 'none' && cs.visibility !== 'hidden' && +cs.opacity > 0.2 && r.width > 0 && r.height > 0; };
  const ifr = [...document.querySelectorAll('iframe[id^="google_ads_iframe"]')].map((f) => {
    const r = f.getBoundingClientRect();
    return {id: f.id.replace('google_ads_iframe_', '').slice(-60), w: Math.round(r.width), h: Math.round(r.height), vis: vis(f)};
  });
  const slot = ifr.filter((f) => /interstitial/i.test(f.id));
  const layers = [...document.querySelectorAll('body *')].filter((e) => {
    const cs = getComputedStyle(e);
    if (cs.position !== 'fixed' && cs.position !== 'absolute') return false;
    const r = e.getBoundingClientRect();
    return vis(e) && r.width >= vw * 0.6 && r.height >= vh * 0.5 && r.top < vh && r.bottom > 0
      && !/header|nav|menu|ketch|consent|privacy|paywall/i.test((e.id || '') + ' ' + String(e.className));
  }).slice(0, 4).map((e) => ({tag: e.tagName.toLowerCase(), id: e.id, cls: String(e.className).slice(0, 50),
      z: getComputedStyle(e).zIndex, w: Math.round(e.getBoundingClientRect().width), h: Math.round(e.getBoundingClientRect().height)}));
  return {slot, layers, ad_iframes: ifr.length,
          slot_seen: slot.some((f) => f.vis && f.w > 50 && f.h > 50)};
}
"""

# Every GPT slot on the page and what it rendered (line item + creative ids,
# from the ad server's own response). This is how a shot is verified: the
# slot we photograph is the one GPT says served THIS line's creative, never
# just "the first iframe of the right width".
GPT_SLOTS_JS = """
() => {
  try {
    if (!window.googletag || !googletag.pubads || !googletag.apiReady) return null;
    return googletag.pubads().getSlots().map((s) => {
      const r = s.getResponseInformation();
      return {div: s.getSlotElementId(), path: s.getAdUnitPath(),
              li: r && r.lineItemId != null ? String(r.lineItemId) : null,
              cr: r && r.creativeId != null ? String(r.creativeId) : null};
    });
  } catch (e) { return null; }
}
"""

CLIP_MARKS: dict = {}   # shot base name -> time the ad appeared (for the video clip)
VERIFIED: dict = {}     # shot tag -> what GPT said about the slot we shot


def _served(page, line_item: str, cid: str) -> dict | None:
    for sl in page.evaluate(GPT_SLOTS_JS) or []:
        if sl.get("li") == str(line_item) or sl.get("cr") == str(cid):
            return sl
    return None


EXACT_SLOT_JS = """
([w, h]) => {
  const slots = (window.googletag && googletag.pubads) ? googletag.pubads().getSlots() : [];
  for (const fr of document.querySelectorAll('iframe[id^="google_ads_iframe"]')) {
    if (fr.getAttribute('width') != String(w) || fr.getAttribute('height') != String(h)) continue;
    const r = fr.getBoundingClientRect();
    if (r.width < 2) continue;
    let div = fr.closest('[id]'); while (div && !slots.some(s => s.getSlotElementId() === div.id)) div = div.parentElement && div.parentElement.closest('[id]');
    const sl = div ? slots.find(s => s.getSlotElementId() === div.id) : null;
    const ri = sl ? sl.getResponseInformation() : null;
    return {div: div ? div.id : null, frame: fr.id, path: sl ? sl.getAdUnitPath() : null,
            li: ri && ri.lineItemId != null ? String(ri.lineItemId) : null,
            cr: ri && ri.creativeId != null ? String(ri.creativeId) : null};
  }
  return null;
}
"""


def _exact_size_slot(page, line_item: str, w: int, h: int):
    """The old rule, as a fallback: the ad iframe with the creative's exact size.
    Rejected when GPT says that slot served a different line (a house ad)."""
    hit = page.evaluate(EXACT_SLOT_JS, [w, h])
    if not hit or (hit.get("li") and hit["li"] != str(line_item)):
        return None, hit
    el = page.query_selector(f'[id="{hit["frame"]}"]')
    return el, hit


def _find_served_slot(page, line_item: str, cid: str, sticky: bool, budget_ms: int = 24_000):
    """Scroll until GPT reports a slot that rendered this line item's creative,
    then bring that slot on screen and wait for its iframe to have a size.
    Returns (element, slot_info) or (None, last_slots)."""
    waited, refreshed = 0, False
    while waited < budget_ms:
        sl = _served(page, line_item, cid)
        if sl:
            el = page.query_selector(f'[id="{sl["div"]}"]')
            if el and not sticky:
                try:
                    el.scroll_into_view_if_needed(timeout=8000)
                except Exception:  # noqa: BLE001
                    return None, page.evaluate(GPT_SLOTS_JS)
            for _ in range(24):  # the iframe gets its size a beat after the response
                fr = el.query_selector("iframe") if el else None
                box = fr.bounding_box() if fr else None
                if box and box["height"] > 0:
                    break
                page.wait_for_timeout(250)
            page.wait_for_timeout(700)
            return el, sl
        if sticky:
            if not refreshed and waited >= budget_ms // 2:
                page.evaluate(STICKY_REFRESH_JS)
                refreshed = True
            page.wait_for_timeout(800)
            waited += 800
        else:
            page.mouse.wheel(0, 650)  # lazy slots load as the reader scrolls
            page.wait_for_timeout(550)
            waited += 550
    return None, page.evaluate(GPT_SLOTS_JS)


def _blank(path) -> bool:
    """An ad area that's one flat colour hasn't rendered yet."""
    try:
        from PIL import Image, ImageStat
        with Image.open(path) as im:
            return max(ImageStat.Stat(im.convert("L")).stddev) < 3.0
    except Exception:  # noqa: BLE001
        return False


def _wait_ready(page, budget_ms: int = 6000) -> None:
    """Instead of a fixed 5 s: go as soon as GPT is up and the page's own
    key-values (cat, brandsafe) are readable."""
    waited = 0
    while waited < budget_ms:
        kv = page.evaluate(PAGE_KVS_JS)
        if kv and (kv.get("cat") or kv.get("brandsafe")):
            return
        page.wait_for_timeout(250)
        waited += 250


def _clip(video_path, out_mp4, start: float, seconds: float = 6.0) -> bool:
    """Trim the context's recording to the seconds after the ad appeared, as MP4."""
    if not video_path or not shutil.which("ffmpeg"):
        return False
    r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{max(0.0, start):.2f}", "-i", str(video_path),
                        "-t", f"{seconds:.1f}", "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                        "-movflags", "+faststart", str(out_mp4)], capture_output=True, text=True)
    return r.returncode == 0 and pathlib_exists(out_mp4)


def pathlib_exists(p) -> bool:
    return Path(str(p)).exists() and Path(str(p)).stat().st_size > 0


PAGE_KVS_JS = """
() => {
  const out = {cat: [], brandsafe: [], adexclusion: [], slots: 0};
  try {
    const p = window.googletag && window.googletag.pubads && window.googletag.pubads();
    if (p) {
      out.cat = p.getTargeting('cat') || [];
      out.brandsafe = p.getTargeting('brandsafe') || [];
      out.adexclusion = p.getTargeting('adexclusion') || [];
      out.slots = (p.getSlots() || []).length;
    }
  } catch (e) { out.err = String(e); }
  return out;
}
"""


def _vertical_slugs(order_name: str) -> list[str]:
    """Reuse the pull script's vertical map so the two stay in step."""
    from pull_screenshots_source import _vertical  # noqa: E402
    _v, slugs = _vertical(order_name)
    return slugs


# Page `cat` values that count as each vertical. The site doesn't tag every
# section the way its URL reads: all 12 recent articles in the /tech listing
# (checked 2026-11-28) were cat=nwus-news, nwus-business or nwus-ai, never
# nwus-technology, so the Tech vertical could never pass and every Apple /
# BitDefender deck failed. Brand safety is still checked on every page.
ACCEPTED_CATS = {
    "technology": ["technology", "tech", "ai", "science", "business", "news"],
}


def accepted_cats(slugs: list[str]) -> list[str]:
    out = []
    for s in slugs:
        for c in [s, *ACCEPTED_CATS.get(s, [])]:
            if f"nwus-{c}" not in out:
                out.append(f"nwus-{c}")
    return out


def gate_page(page, slugs: list[str], no_gate: bool) -> tuple[bool, str]:
    kvs = page.evaluate(PAGE_KVS_JS)
    cat = (kvs.get("cat") or [None])[0]
    bs = (kvs.get("brandsafe") or [None])[0]
    ax = kvs.get("adexclusion") or []
    detail = f"cat={cat} brandsafe={bs} adexclusion={ax}"

    # `adexclusion` is a general label list, not a brand-safety verdict: only a
    # brand-safety label fails the page. Proven live 2026-09-22 — three health
    # articles reading brandsafe=y all carried `nopassfq`, while the one real
    # brand-safety failure carried brandsafe=n AND generic_brand_safety
    # together. Failing on any label at all blocked every usable page that day.
    unsafe_ax = [x for x in ax if "brand_safety" in str(x).lower()]
    other_ax = [x for x in ax if x not in unsafe_ax]

    problems = []
    if slugs and cat not in accepted_cats(slugs):
        problems.append(
            f"wrong vertical: cat is {cat}, expected one of "
            + ", ".join(accepted_cats(slugs))
            + " (the section listing is cross-posted — only the page's KV counts)"
        )
    if bs != "y":
        problems.append(f"not brand safe: brandsafe={bs}")
    if unsafe_ax:
        problems.append(f"brand-safety ad exclusion set: {unsafe_ax}")
    if other_ax:
        detail += (f"  [non-brand-safety exclusion(s) {other_ax}: reported, "
                   f"not blocking]")

    if problems and not no_gate:
        return False, detail + "\n     " + "\n     ".join("! " + p for p in problems)
    if problems:
        return True, detail + "  [GATE OVERRIDDEN] " + "; ".join(problems)
    return True, detail + "  [passes both tests]"


VIDEO_STATE_JS = """
() => {
  const pl = document.querySelector('mux-player, #nw-video-player, video');
  const ima = [...document.querySelectorAll('iframe')]
    .filter(f => /imasdk|googlesyndication|doubleclick/.test(f.src || '')).length;
  const v = document.querySelector('video');
  return {player: !!pl, ima_iframes: ima,
          playing: v ? !v.paused : null, t: v ? Math.round(v.currentTime) : null};
}
"""


def _frame_and_record(out: Path, tag: str, page, is_mobile: bool, shots: list):
    ctx_path = out / f"{tag}_context.png"
    page.screenshot(path=str(ctx_path), full_page=False)
    shots.append(ctx_path.name)
    try:
        from frame_device_shot import frame as _device_frame
        from PIL import Image as _Image
        framed = out / f"{tag}_context_framed.png"
        _device_frame(_Image.open(ctx_path),
                      "phone" if is_mobile else "laptop").save(framed)
        shots.append(framed.name)
    except Exception as e:
        print(f"     device frame skipped: {e}")


def vw_of(page) -> int:
    return page.viewport_size["width"] if page.viewport_size else 1200


def _special_shots(page, args, out: Path, cid, meta, vname, is_mobile, shots):
    """Takeover and video modes: no slot to find, so shoot by time instead.

    A homepage takeover (Centerstage) renders in the parent document at the
    top of the page as it loads and hands back to the page on scroll, so the
    article mode's scroll walk walks straight past it. A pre-roll plays in the
    article's video player, which is not a GPT slot at all. Both get two
    frames a few seconds apart, since either can animate in.
    """
    base = f"{args.line_item}_{cid}_{meta['w']}x{meta['h']}_{vname}"
    if args.mode == "interstitial":
        # Newsweek's custom interstitial is a lazy slot: it asks for its ad on
        # the reader's first scroll (docs/article_sponsor_logo.md), then covers
        # the page. Scroll with real wheel events, watch for it, and only shoot
        # once it's on screen — a deck of pages without the ad proves nothing.
        # How it shows up varies by load (all seen 2026-11-28 on 7496324356):
        # in the GPT slot iframe; as a Flashtalking layer the creative injects
        # into the page (ftdiv…, z-index max) while the slot stays 0x0; or in
        # Newsweek's own interstitial wrapper (…_container / …_drawer). So:
        # the slot showing, or any large layer that wasn't there before the
        # first scroll. It also closes again (on further scrolling or a timer),
        # so stop scrolling the moment it's there and shoot promptly.
        page.evaluate("window.scrollTo(0, 0)")
        page.wait_for_timeout(2500)
        sig = lambda l: (l["tag"], l["id"], l["cls"])  # noqa: E731
        baseline = {sig(l) for l in page.evaluate(INTERSTITIAL_PROBE_JS)["layers"]}
        seen = None
        for step in range(10):
            page.mouse.move(vw_of(page) // 2, 300)
            page.mouse.wheel(0, 300)
            for _ in range(4):  # check often: it can come and go within seconds
                page.wait_for_timeout(500)
                info = page.evaluate(INTERSTITIAL_PROBE_JS)
                new = [l for l in info["layers"] if sig(l) not in baseline]
                if info["slot_seen"] or new:
                    seen = "slot" if info["slot_seen"] else f"layer {new[0]['id'] or new[0]['cls']}"
                    ours = _served(page, args.line_item, cid)
                    seen += f" · GPT: {'line ' + ours['li'] if ours else 'line not reported'}"
                    if ours:
                        VERIFIED[base] = {"slot": ours["div"], "ad_unit": ours.get("path"),
                                          "line_item": ours["li"], "creative": ours.get("cr")}
                    CLIP_MARKS[base] = time.time()
                    break
            print(f"     interstitial probe {step}: seen={seen} slot={info['slot']} "
                  f"new_layers={new[:2]} baseline={len(baseline)}")
            if seen:
                break
        if not seen:
            print(f"  !! {base}: the interstitial never appeared after scrolling")
            return
        for i, wait in enumerate((2000, 3500)):
            page.wait_for_timeout(wait)
            page.evaluate(HIDE_OVERLAYS_JS)
            tag = base + ("" if i == 0 else "_t2")
            _frame_and_record(out, tag, page, is_mobile, shots)
            print(f"  shot {tag}: interstitial mode")
        return
    if args.mode == "video":
        pl = page.query_selector('mux-player, #nw-video-player, video')
        if not pl:
            for y in range(0, 8000, 500):
                page.evaluate(f"window.scrollTo(0, {y})")
                page.wait_for_timeout(300)
                pl = page.query_selector('mux-player, #nw-video-player, video')
                if pl:
                    break
        if not pl:
            print(f"  !! {base}: no video player on the page")
            return
        pl.scroll_into_view_if_needed()
        # Start it muted the way a reader's tap would, without clicking the
        # player (a click could land on the ad and count as a click-through).
        page.evaluate("() => { const p = document.querySelector('mux-player') "
                      "|| document.querySelector('video'); if (p) { p.muted = true; "
                      "const r = p.play && p.play(); if (r && r.catch) r.catch(() => {}); } }")
        page.wait_for_timeout(6000)
    else:
        page.evaluate("window.scrollTo(0, 0)")
        page.wait_for_timeout(1500)
    CLIP_MARKS[base] = time.time()
    for i, wait in enumerate((0, 6000)):
        page.wait_for_timeout(wait)
        page.evaluate(HIDE_OVERLAYS_JS)
        tag = base + ("" if i == 0 else "_t2")
        _frame_and_record(out, tag, page, is_mobile, shots)
        state = page.evaluate(VIDEO_STATE_JS) if args.mode == "video" else ""
        print(f"  shot {tag}: {args.mode} mode {state}")


# Section listing per category slug (pull_screenshots_source._VERTICAL_SLUGS).
# The listing only supplies candidates: each page is still gated on its own
# `cat` / `brandsafe` KVs, because the listing is cross-posted.
SECTION_PATHS = {
    "health": "/health", "autos": "/autos", "technology": "/tech",
    "personal_finance": "/personal-finance", "business": "/business",
    "travel": "/travel", "sports": "/sports", "culture": "/culture",
    "entertainment": "/entertainment", "politics": "/politics",
    "education": "/education",
}
ARTICLE_RE = re.compile(r"^https://www\.newsweek\.com/[a-z0-9-]+-\d{6,}$")


def find_page(browser, slugs: list[str], tries: int = 25) -> str | None:
    """First recent article that passes both page tests (`--article-url auto`,
    used by the go-live decks in scripts/campaign_reports_auto.py)."""
    ctx = browser.new_context(viewport={"width": 1600, "height": 1000})
    page = ctx.new_page()
    cands: list[str] = []
    try:
        # No vertical in the order name: a neutral section, never the homepage
        # (it led a PepsiCo Foundation deck onto a Trump approval-rating story).
        neutral = ["/travel", "/personal-finance", "/business", "/culture"]
        for path in [SECTION_PATHS[x] for x in slugs if x in SECTION_PATHS] or neutral:
            try:
                page.goto("https://www.newsweek.com" + path,
                          wait_until="domcontentloaded", timeout=60_000)
                page.wait_for_timeout(3000)
                for h in page.eval_on_selector_all("a[href]", "els => els.map(e => e.href)"):
                    h = h.split("?")[0].split("#")[0]
                    if ARTICLE_RE.match(h) and h not in cands:
                        cands.append(h)
            except Exception as e:  # noqa: BLE001
                print(f"  page finder: {path} failed: {e}")
        for u in cands[:tries]:
            try:
                page.goto(u, wait_until="domcontentloaded", timeout=60_000)
                _wait_ready(page)
                ok, detail = gate_page(page, slugs, False)
            except Exception as e:  # noqa: BLE001
                print(f"  page finder: {u}: {e}")
                continue
            if ok and not slugs:
                cat = (page.evaluate(PAGE_KVS_JS).get("cat") or [""])[0] or ""
                if re.search(r"news|politic|world|crime", cat):
                    ok, detail = False, detail + f"  [no vertical: {cat} is too newsy]"
            print(f"  page finder: {u}\n     {detail.splitlines()[0]}{'' if ok else '  -> no'}")
            if ok:
                return u
    finally:
        ctx.close()
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--line-item", default=os.environ.get("CAPTURE_LINE_ITEM"))
    ap.add_argument("--article-url", default=os.environ.get("CAPTURE_ARTICLE_URL"))
    ap.add_argument("--out-dir", default=os.environ.get("CAPTURE_OUT_DIR", "/tmp/shots"))
    ap.add_argument("--no-gate", action="store_true",
                    default=os.environ.get("CAPTURE_NO_GATE") == "1",
                    help="shoot even if the page fails the vertical/brand-safety tests")
    ap.add_argument("--mode", choices=("article", "takeover", "video", "interstitial"),
                    default=os.environ.get("CAPTURE_MODE") or "article",
                    help="article: scroll to the slot (default). takeover: shoot "
                         "the page as it loads, no scrolling, for homepage "
                         "takeovers that render at the top and break out of "
                         "their iframe. video: scroll to the article's video "
                         "player and shoot the pre-roll.")
    args = ap.parse_args()
    if not args.line_item or not args.article_url:
        ap.error("--line-item and --article-url are required (--article-url auto "
                 "picks a recent article that passes the page tests)")

    from playwright.sync_api import sync_playwright  # noqa: E402

    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)

    gam = GAMClient()
    client = gam._get_soap_client()

    # --- the line item, its order (for the vertical), and its creatives ---
    li_svc = client.GetService("LineItemService", version=V)
    sb = ad_manager.StatementBuilder(version=V).Where(
        f"id = {int(args.line_item)}").Limit(1)
    lis = list(getattr(li_svc.getLineItemsByStatement(sb.ToStatement()),
                       "results", []) or [])
    if not lis:
        print(f"!! line item {args.line_item} not found", file=sys.stderr)
        return 1
    li = lis[0]
    order_id = getattr(li, "orderId", None)

    o_svc = client.GetService("OrderService", version=V)
    sbo = ad_manager.StatementBuilder(version=V).Where(
        f"id = {int(order_id)}").Limit(1)
    orders = list(getattr(o_svc.getOrdersByStatement(sbo.ToStatement()),
                          "results", []) or [])
    order_name = getattr(orders[0], "name", "") if orders else ""
    slugs = _vertical_slugs(order_name)

    lica_svc = client.GetService("LineItemCreativeAssociationService", version=V)
    sbl = ad_manager.StatementBuilder(version=V).Where(
        f"lineItemId = {int(args.line_item)}").Limit(100)
    licas = list(getattr(lica_svc.getLineItemCreativeAssociationsByStatement(
        sbl.ToStatement()), "results", []) or [])
    cre_ids = [getattr(la, "creativeId", None) for la in licas]
    cre_ids = [c for c in cre_ids if c is not None]
    if not cre_ids:
        print(f"!! line item {args.line_item} has no creatives — nothing to shoot",
              file=sys.stderr)
        return 1

    cr_svc = client.GetService("CreativeService", version=V)
    sbc = ad_manager.StatementBuilder(version=V).Where(
        "id IN (" + ", ".join(str(int(c)) for c in cre_ids) + ")").Limit(100)
    creatives = {}
    for c in (getattr(cr_svc.getCreativesByStatement(sbc.ToStatement()),
                      "results", []) or []):
        sz = getattr(c, "size", None)
        creatives[str(getattr(c, "id"))] = {
            "name": getattr(c, "name", ""),
            "w": getattr(sz, "width", 0) if sz else 0,
            "h": getattr(sz, "height", 0) if sz else 0,
        }

    # Apple News sizes run in the Apple News app, not in a newsweek.com slot.
    apple = {c: m for c, m in creatives.items() if (m["w"], m["h"]) in {(1242, 699), (111, 111)}}
    if apple:
        an_sizes = ", ".join(sorted({"%dx%d" % (m["w"], m["h"]) for m in apple.values()}))
        print(f"  not shot: {len(apple)} Apple News creative(s) ({an_sizes}) — "
              "they run in the Apple News app, not on newsweek.com")
        creatives = {c: m for c, m in creatives.items() if c not in apple}
        if not creatives:
            print("  ABORTING — Apple News line: its creatives run in the Apple News app, "
                  "not on newsweek.com, so there's no web page to shoot", file=sys.stderr)
            return 1

    print(f"LI {args.line_item} on order {order_id}")
    print(f"  order    : {order_name}")
    print(f"  vertical : {slugs or '(none derivable)'}")
    print(f"  article  : {args.article_url}")
    print(f"  creatives: {len(creatives)}")

    shots, skipped = [], []
    native: set = set()
    programmatic: set = set()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--disable-dev-shm-usage",
                                              "--autoplay-policy=no-user-gesture-required"])
        gated_ok = None
        if args.article_url == "auto":
            found = find_page(browser, slugs)
            if not found:
                print("  ABORTING — no recent article in the vertical passed both "
                      "page tests; pick one by hand", file=sys.stderr)
                browser.close()
                return 2
            args.article_url = found
            print(f"  article  : {found} (picked automatically)")

        if os.environ.get("CAPTURE_ONE_PER_SIZE") == "1":
            by_size: dict = {}
            for cid_, meta_ in creatives.items():
                by_size.setdefault((meta_["w"], meta_["h"]), (cid_, meta_))
            if len(by_size) < len(creatives):
                print(f"  one creative per size: {len(by_size)} of {len(creatives)}")
            creatives = {c: m for c, m in by_size.values()}
        for cid, meta in creatives.items():
            cw = meta["w"]
            for vname, vw, vh, is_mobile in VIEWPORTS:
                # A creative wider than the viewport cannot fill the slot; GAM
                # serves house inventory instead. Don't waste a shot on it.
                if args.mode != "video" and cw and cw > vw - 48:
                    skipped.append(
                        f"{meta['name']} ({cw}x{meta['h']}) on {vname} "
                        f"({vw}px) — too wide, would serve a house ad")
                    continue
                size = (cw, meta["h"])
                sticky = size in STICKY_SIZES.get(vname, set())
                if not sticky and any(size in s for s in STICKY_SIZES.values()):
                    skipped.append(
                        f"{meta['name']} ({cw}x{meta['h']}) on {vname} — only "
                        f"the other viewport's sticky footer takes this size")
                    continue

                try:
                    url = lica_svc.getPreviewUrl(
                        int(args.line_item), int(cid), args.article_url)
                except Exception as e:
                    if "NATIVE_CREATIVES" in str(e):
                        native.add(cid)
                    if "PREVIEW_PROGRAMM" in str(e):
                        programmatic.add(cid)
                    print(f"  !! getPreviewUrl({args.line_item},{cid}): {e}")
                    continue

                ctx = browser.new_context(
                    viewport={"width": vw, "height": vh},
                    device_scale_factor=2,
                    is_mobile=is_mobile, has_touch=is_mobile,
                    # The site picks its slot config by UA, not viewport: with
                    # headless Chrome's desktop UA the 390px "phone" never
                    # requests the mobile sticky (300x50/320x50), so a
                    # sticky-only creative has nowhere to serve.
                    **({"user_agent": MOBILE_UA} if is_mobile else {}),
                    **({"record_video_dir": str(out / "_video"), "record_video_size": {"width": vw, "height": vh}}
                       if args.mode in ("interstitial", "video") else {}),
                )
                t0 = time.time()
                page = ctx.new_page()
                base = f"{args.line_item}_{cid}_{cw}x{meta['h']}_{vname}"
                try:
                    page.goto(url, wait_until="domcontentloaded", timeout=90_000)
                    _wait_ready(page)

                    if gated_ok is None:
                        gated_ok, detail = gate_page(page, slugs, args.no_gate)
                        print(f"  page gate: {detail}")
                        if not gated_ok:
                            print("  ABORTING — pick a page that passes, or "
                                  "pass --no-gate deliberately", file=sys.stderr)
                            ctx.close(); browser.close()
                            return 2

                    hidden = page.evaluate(HIDE_OVERLAYS_JS)

                    if args.mode in ("takeover", "video", "interstitial"):
                        _special_shots(page, args, out, cid, meta, vname,
                                       is_mobile, shots)
                        continue

                    # Find the slot GPT says served THIS line's creative and shoot
                    # that one; if none did, say what the page served instead.
                    frame, sl = _find_served_slot(page, args.line_item, cid, sticky)
                    confirmed = frame is not None
                    if frame is None:  # GPT didn't name our line: exact-size iframe, unconfirmed
                        others = sl
                        frame, hit = _exact_size_slot(page, args.line_item, cw, meta["h"])
                        if frame is not None:
                            try:
                                frame.scroll_into_view_if_needed(timeout=8000)
                            except Exception:  # noqa: BLE001
                                pass
                            page.wait_for_timeout(700)
                            sl = {"div": hit.get("div"), "path": hit.get("path"), "li": hit.get("li"), "cr": hit.get("cr")}
                            print(f"     {cw}x{meta['h']}: GPT didn't report this line; shooting the exact-size "
                                  f"slot {hit.get('div')} (unconfirmed)")
                        else:
                            sl = others
                    page.evaluate(HIDE_OVERLAYS_JS)
                    if frame is None:
                        others = [f"{x['path'].split('/')[-1]}: line {x['li']}" for x in (sl or []) if x.get("li")][:5]
                        print(f"  !! {cw}x{meta['h']} on {vname}: no slot served line {args.line_item} / creative "
                              f"{cid}; the page served {others or 'nothing it reported'} — not shot")
                        continue
                    tag = base
                    crop_path = out / f"{tag}_crop.png"
                    for attempt in (1, 2):
                        try:
                            frame.screenshot(path=str(crop_path))
                        except Exception as e:  # noqa: BLE001
                            print(f"     crop failed: {e}")
                            break
                        if not _blank(crop_path):
                            break
                        print(f"     ad area still blank (attempt {attempt}); waiting")
                        page.wait_for_timeout(2500)
                        page.evaluate(HIDE_OVERLAYS_JS)
                    if crop_path.exists() and _blank(crop_path):
                        print(f"  !! {tag}: the ad never painted (blank) — not shot")
                        crop_path.unlink()
                        continue
                    ctx_path = out / f"{tag}_context.png"
                    page.screenshot(path=str(ctx_path), full_page=False)
                    shots.append(ctx_path.name)
                    if crop_path.exists():
                        shots.append(crop_path.name)
                    if confirmed:
                        VERIFIED[tag] = {"slot": sl["div"], "ad_unit": sl.get("path"), "line_item": sl["li"], "creative": sl.get("cr")}
                    exact, hidden = True, page.evaluate(HIDE_OVERLAYS_JS)

                    # A bare screenshot reads as a cropped page. The framed
                    # copy — phone on mobile, MacBook on desktop — sits
                    # alongside the raw one, never replacing it, since the raw
                    # capture is the evidence. The framed one goes in the deck.
                    try:
                        from frame_device_shot import frame as _device_frame
                        from PIL import Image as _Image
                        framed_path = out / f"{tag}_context_framed.png"
                        _device_frame(_Image.open(ctx_path),
                                      "phone" if is_mobile else "laptop"
                                      ).save(framed_path)
                        shots.append(framed_path.name)
                    except Exception as e:
                        print(f"     device frame skipped: {e}")

                    print(f"  shot {tag}: " + (f"verified — GPT slot {sl['div']} served line {sl['li']} creative {sl.get('cr')}"
                                                 if confirmed else f"exact-size slot {sl.get('div')}, not confirmed by GPT"))
                except Exception as e:
                    print(f"  !! {cid}/{vname}: {e}")
                finally:
                    vid = page.video if args.mode in ("interstitial", "video") else None
                    ctx.close()
                    if vid and base in CLIP_MARKS:
                        mp4 = out / f"{base}_clip.mp4"
                        if _clip(vid.path(), mp4, CLIP_MARKS[base] - t0 - 0.5):
                            shots.append(mp4.name)
                            print(f"     clip {mp4.name}")

        browser.close()

    # What the deck builder needs to title the slides without anyone typing it
    # (scripts/screenshots_auto_spec.py; the dashboard's Tools tab).
    from datetime import datetime
    from zoneinfo import ZoneInfo
    (out / "manifest.json").write_text(json.dumps({
        "order_id": str(order_id), "order_name": order_name,
        "line_item_id": str(args.line_item), "line_item_name": getattr(li, "name", ""),
        "article_url": args.article_url,
        "captured": datetime.now(ZoneInfo("America/New_York")).strftime("%-d %b %Y, %-I:%M %p ET"),
        "shots": sorted(shots), "skipped": skipped, "verified": VERIFIED,
    }, indent=2))

    print(f"\n{len(shots)} shot(s) -> {out}")
    for s in sorted(shots):
        print(f"  {s}")
    if skipped:
        print("\nskipped (would not have served the client's creative):")
        for s in skipped:
            print(f"  - {s}")
    if not shots and args.mode == "interstitial":
        print("  ABORTING — interstitial: it didn't appear after scrolling the page, so there's "
              "nothing to show; shoot it by hand", file=sys.stderr)
    if not shots and programmatic:
        print("  ABORTING — programmatic line: GAM can't make preview links for programmatic "
              "(PG / PD) line items, so this line has to be shot by hand", file=sys.stderr)
    if not shots and native:
        print("  ABORTING — native creative: GAM can't make preview links for native "
              "creatives, so this line has to be shot by hand", file=sys.stderr)
    return 0 if shots else 1


if __name__ == "__main__":
    raise SystemExit(main())
