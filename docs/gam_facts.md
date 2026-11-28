# GAM facts (network 22541732127)

> Moved verbatim from CLAUDE.md on 2026-11-28 (CLAUDE.md is now a short index). Hard-won API and trafficking facts; read before touching GAM code or orders.

## GAM facts (network 22541732127)
- **`ad_server_cpm_and_cpc_revenue` is NET of a ~10% Google fee on AdX
  programmatic deals (Preferred Deal + Programmatic Guaranteed), not gross.**
  Every PD/PG line's realized eCPM is exactly **0.90× the booked CPM** —
  verified network-wide 2026-06-22 (123 `PREFERRED_DEAL` + 24 AdX-`STANDARD`/PG
  lines all at 0.90; the Luckyland/Chumba `$6` PG deals report `$5.40`). The
  metric maps from GAM's `AD_SERVER_GROSS_REVENUE`, but for AdX-transacted
  demand Google's rev-share is already removed, so the stored figure
  (`gam_campaigns.lifetime_revenue` / `revenue_*d`, and `gam_pmp_deals`) is
  effectively **net**. **Direct sold at rate card (`PRICE_PRIORITY` and Direct
  `STANDARD`) reports `1.00×` — already gross** (2,189 + 12 lines at 1.00). To
  report **gross** booked revenue for PD/PG (Roger's ask 2026-06-22), use
  `revenue ÷ 0.90` = delivered impressions × booked CPM (the `$<floor>`/rate
  token). The dashboard's Direct + PMP revenue columns currently surface the
  **net** figure.
- **Line-item `start_time`/`end_time` are instants in the network tz
  (America/New_York), not UTC.** GAM ends a line at 23:59 ET on the flight's
  last day, so `end_time` for a 6/30 flight is `2026-07-01T03:59Z` — reading the
  date in UTC rolls it to 7/1 (and the date-derived Completed/Delivering status
  lags a day). `gam_client._ts_to_date` converts to `_GAM_TZ` before `.date()`;
  keep any new timestamp→date conversion on that path. (Starts are 00:00 ET, same
  UTC day, so only ends rolled; PMP/proposal dates use the SOAP `_soap_date_to_iso`
  path, which reads y/m/d directly and was never affected.)
- The network has exactly **two yield groups**: `display` (id 680328) and
  `video` (id 680331). Both are **100% Open Bidding** — every ad source has
  `yieldIntegrationType: OPEN_BIDDING`. There is no Mediation traffic, so any
  per-buyer `YIELD_GROUP_*` reporting filtered to these groups is OB-only by
  construction.
- `YIELD_GROUP_CALLOUTS` is what the GAM UI calls "Ad requests" for a yield
  partner. Bid funnel goes: `YIELD_GROUP_CALLOUTS` → `YIELD_GROUP_BIDS` →
  `YIELD_GROUP_AUCTIONS_WON` → `YIELD_GROUP_IMPRESSIONS`.
- `HEADER_BIDDER_INTEGRATION_TYPE_NAME` is **incompatible with every
  `YIELD_GROUP_*` metric** in the v1 REST reporting API — adding it returns
  `REPORT_ERROR_CONSTRAINTS_INCOMPATIBILITY`. To distinguish OB from
  Mediation you have to inspect yield-group definitions via the SOAP
  `YieldGroupService` (not REST). In `v202605` the entity fields are
  `yieldGroupId` / `yieldGroupName` — not `id` / `name`.
- The service account **cannot create ad units** (`PERMISSION_DENIED` on
  `InventoryService.createAdUnits`) but can create native styles, line
  items, creatives, and LICAs. Out-of-page units forecast ~no inventory,
  so LIs targeting them need both `skipInventoryCheck` AND `allowOverbook`
  at create. Native-style macros are `[%Var%]` — bare `[Var]` is not
  substituted.
- **Third-party creatives must declare their ad technology** (GAM UI:
  "Ad technology providers"; API: `thirdPartyDataDeclaration` =
  `{declarationType: DECLARED, thirdPartyCompanyIds: [...]}`). The ids are
  Google's global ATP list, not network Companies, so `CompanyService` can't
  resolve them — look ids up in Google's dictionary
  (`https://storage.googleapis.com/adx-rtb-dictionaries/providers.csv`):
  **209 = "Innovid"** (Flashtalking's parent; its entry covers
  `servedby.flashtalking.com` / `cdn.flashtalking.com`), **62 = comScore**. `scripts/setup_demo_creative.py`
  copies the template creative's declaration and refuses to create an
  undeclared tag (Roger, 2026-09-23 — the first Matchbox demo creative shipped
  without one). Gated demos: `scripts/setup_demo_creative.py` clones a demo LI
  on Newsweek_Test-2 and attaches a tag behind `?nwdemocr=<value>` — **the
  value is always the tag sheet's `Placement_ID`** (Roger, 2026-09-23; the
  script refuses any other value);
  `scripts/inspect_line_item.py` dumps any LI's full setup + creative tags.
- **Interstitial creatives on production orders always carry the
  `interstitial` creative label** (Roger, 2026-09-23). `scripts/attach_tag_to_order.py`
  (traffics a declared tag onto a real order's LIs) adds it automatically when
  the order/LI name says Interstitial or the LI targets the `interstitial` ad
  unit, and labels an already-existing creative it reuses.
- **Every interstitial campaign carries the Comscore pixel** (Roger,
  2026-09-23) — `scripts/orders/pixels/comscore_interstitial.txt`, kept
  verbatim (c2=6972086; its `%e…!` / `%%…%%` macros are GAM's). It goes on
  the creative as a **third-party impression tracker**
  (`thirdPartyImpressionTrackingUrls`), never spliced into the agency tag;
  `attach_tag_to_order.py` adds it with the Interstitial label. **Adding the
  pixel means declaring Comscore (ATP 62)** alongside the tag's vendor —
  every vendor that fires on the creative is declared.
- **Out-of-page slots need "Out of page"-size creatives, not 1x1** — a
  plain 1x1 CustomCreative created via API will not serve an OOP slot.
  LI placeholder: `creativeSizeType: INTERSTITIAL`; create the creative
  itself from the LI in the UI (size "Out of page"). The site's `?nwdemocr=`
  URL param sets a same-named GPT key-value for demo-gating test campaigns.
- One-off Actions-driven GAM pulls: `.github/workflows/pull_index_ob_requests.yml`
  is a template — it uses `secrets.GAM_SERVICE_ACCOUNT_JSON` /
  `secrets.GAM_NETWORK_ID` and posts the script's stdout as a PR comment.
  Copy it when you need to run a one-off pull from a cloud session that
  doesn't have GAM creds locally.
- **Avails / inventory-opportunity pulls** (`scripts/gam_intl_avails.py`,
  `.github/workflows/gam_intl_avails.yml`). An avail has to count inventory
  we did *not* fill, so the pull needs `UNFILLED_IMPRESSIONS` — and GAM
  rejects that metric alongside `INVENTORY_FORMAT_NAME`,
  `LINE_ITEM_ENVIRONMENT_TYPE_NAME` and `AD_REQUEST_SIZES` with
  `REPORT_ERROR_CONSTRAINTS_INCOMPATIBILITY`. It **is** compatible with
  `AD_UNIT_NAME_TOP_LEVEL` and `REQUESTED_AD_SIZES`, which is how the
  format/size split is done instead. Three facts that follow:
  - **The top-level ad unit is the format split.** `newsweek` is the site
    display book, `vid.newsweek` is 100% of video ("In-stream video" /
    "In-stream video or audio"); every other unit is 100% "Banner".
    `applenews.newsweek`, `newsletter.newsweek` and `Default` are separate
    top-level units and are *not* part of the site book — note that
    `AD_UNIT_NAME` is the **leaf** name, so filtering it to `newsweek` gets
    you the bare parent (~173 impr/mo), not the site. Use
    `AD_UNIT_NAME_TOP_LEVEL`.
  - **`REQUESTED_AD_SIZES` is a size *set* per request**, not one size per
    row ("1x1, 300x250", "300x50, 320x50"). So per-size avails **overlap and
    must never be summed** — an opportunity eligible for both 300x250 and
    970x250 is counted under each. The script emits a de-duplicated
    "eligible for at least one" column for when one number is needed.
  - **`AD_REQUESTS` > impressions + unfilled.** Requests that dropped out
    before an ad could be returned are counted in the first and neither of
    the others, so `avails = impressions + unfilled` is the defensible
    sellable pool and ad requests is the upper bound. On 2026 Q3 non-US
    traffic the gap runs ~4-7%.
  - `MONTH_YEAR` comes back as an int code = `(year - 1900) * 12 +
    (month - 1)` (1519 = 2026-08); the script asserts the decode against the
    requested window rather than trusting it.
- **Forecasting a month that hasn't happened** is a different API:
  `scripts/gam_avails_forecast.py` (SOAP `ForecastService` v202605). The REST
  v1 surface has **no forecast service at all**, so this is the one path that
  still needs the legacy `googleads` library; the historical pull stays REST.
  `getAvailabilityForecast` returns **`matchedUnits`** (gross pool matching the
  targeting) and **`availableUnits`** (what is still unreserved after other
  line items) — quote *available*. Gotchas:
  - A **VIDEO_PLAYER line item needs three fields set together** or the call
    fails: `environmentType=VIDEO_PLAYER`, `targeting.requestPlatformTargeting`
    (else `NotNullError.NULL @ targeting.requestPlatformTargeting`), and
    `videoMaxDuration` (else `INVALID_MAX_VIDEO_CREATIVE_DURATION`,
    trigger `'0'`). The fault message names **`maxVideoCreativeDuration`**, but
    that field **does not exist** in the v202605 WSDL — zeep rejects it as an
    unknown key. The real field is `videoMaxDuration`. Don't chase the name in
    the error.
  - **One line item with several creative placeholders forecasts the UNION**
    of those sizes — which is exactly the de-duplicated "eligible for at least
    one of the four" figure, in a single call. Per-size calls still overlap.
  - **`ForecastingError.EXCEEDED_QUOTA` is the throttle**, and it is easy to
    burn: ~1400 calls at 5 workers tripped it. Retry on that exact string
    (not "QuotaExceeded", which never matches), keep workers ≤3, and treat a
    dropped call as **missing, never zero** — a failed cut rendered as 0
    reads as "no inventory in France", which is a very different claim. The
    script keeps gaps as NaN, reports the count, and takes `--resume-from` to
    fill them on a second pass.
  - Countries join to `Geo_Target` by **ISO country code, not name** — the
    reporting API and Geo_Target disagree on wording ("The Netherlands" vs
    "Netherlands", "Türkiye", "Czechia").
  - Sanity-check any forecast against the trailing-28d run-rate before
    quoting it. On 2026-09, GAM's Oct forecast came in at 82% of run-rate for
    display and 77% for video, against a 0.88× Sep→Oct seasonal factor
    observed in 2025 — i.e. GAM is modestly conservative, which is the
    expected shape and a signal the call was built right.
- **Active View reads ~0% viewable on any creative that renders in the
  parent DOM instead of the GPT slot iframe** — Mobkoi interscroller/
  uniscroller, the `addImageToHomepage`-style takeover customs, the Kia
  Homepage-Insight template. AV measures the iframe the tag hides (100%
  measurable / ~0% viewable) and DV instruments the same element, so
  `dv_attention` agrees and is equally meaningless there. The tell it's an
  artifact: healthy CTR, even more clicks than "viewable" impressions.
  In-frame renders measure organically on the same slots (ClipCentric
  Center Stage takeovers 58–67%, fluid native template 61.6%, site display
  baseline 75.4%) — **rendering in the measured iframe is the only way to
  move AV; there is no declare-viewable macro/API.** `%%VIEW_URL_UNESC%%`
  counts *impressions* for out-of-page creatives (delayed impression
  counting), NOT viewability — tested live 2026-06-11/12 (in-view watcher
  pinging it on LI 7310815861 creative 138562143597): viewable% unchanged,
  null result. GAM-report-native proxy if ever needed: in-view watcher →
  $0 tracking-LI pixel (watcher must live in the parent document — the
  breakout destroys the iframe realm and its observers/timers — and use
  AV's 30% threshold for elements >242,500 px²). Publisher-side fix that
  **works, proven in production 2026-06-12**: Mobkoi *hides* the GPT iframe
  (display:none, not detached) and its unit's box == the slot div, so an
  **iframe mirror** (absolute transparent fill of the slot div, applied via
  `apply_mobkoi_iframe_mirror.py` after the breakout signature) makes AV
  score real geometry — `docs/snippets/mobkoi_iframe_mirror_creative.html`.
  Live on all three Mobkoi LIs, first full mirrored day read **34–57%
  viewable vs ~0.4%** the prior month; same-LI A/B (retired control
  creative vs mirror) = 0.51% → 56.81%, ~100% measurable. Mirror ONLY the
  iframe, never the GPT container (it props the well height; absolutizing
  it collapses the well to 0). Mobkoi creatives are Celtra-built with
  advertiser-side DV `sid=mobkoi`.
  On-site preview + DOM forensics for any creative: dispatch
  `preview_mobkoi_dom.yml` (SOAP `getPreviewUrl` + headless Chromium;
  screenshots in artifacts). Debrief: `docs/mobkoi_viewability.md`.
  Per-LI AV pulls: dispatch `diagnose_mobkoi_viewability.yml` with any
  `line_item_ids`. Never set vCPM goals on breakout formats. **Wrapper
  demand is a separate question** — a Prebid bidder reading 40–56% is not
  a breakout (those floor at ~0%); see `docs/prebid_viewability.md`.
