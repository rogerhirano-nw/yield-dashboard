# Subsystems with their own docs

> Moved verbatim from CLAUDE.md on 2026-11-28 (CLAUDE.md is now a short index). Index of the longer runbooks.

## Subsystems with their own docs
- `docs/next_app.md` — **the dashboard is now FastAPI + React (`next/`)**,
  serving https://adops.azurewebsites.net since 2026-11-28 (every tab ported
  with parity checks; `adops-next` is the staging copy). `dashboard.py`
  (Streamlit) is no longer served — the Streamlit notes elsewhere in this file
  describe the retired app. In-memory tables
  refreshed from Postgres write counters, per-view data prepared once per
  refresh, ~25 ms per request. Each ported view must prove parity with the
  Streamlit one on prod data (`next/scripts/parity_*.py`). New dashboard work
  goes there, not into `dashboard.py`.
- **Automatic final reports + screenshot decks** (2026-11-28) —
  `campaign_reports.yml` → `scripts/campaign_reports_auto.py`, daily 07:30 ET
  (Logic App `la-sched-yield-campaign-reports`). **final**: every
  `Newsweek_Direct%` / `Newsweek_PG%` order (not the two test orders) whose GAM
  order `endDateTime` was yesterday gets the report + workbook. **deck**: every
  on-site line item (no Apple News / newsletter) that started in the last 3
  days gets a capture on an article picked by `capture_screenshots.py
  --article-url auto` (`find_page`: the vertical's section listing supplies
  candidates, each still gated on its own `cat`/`brandsafe` KVs) and the deck.
  Results go to Postgres **`campaign_reports`** (kind + order + line item
  unique, file as bytea, `status` ok/failed with a note); an `ok` row is never
  rebuilt unless `force`. The Tools tab lists them by end / start date with a
  date-range filter and a "build missing for these dates" button (dispatches the
  same workflow with `from`/`to`), so older campaigns can be backfilled. GAM is
  queried directly (the cache's `gam_campaigns` only holds lines ending since
  ~a month back). Human check still applies: look at a deck's shots before
  sending; the logo and the Docs report stay manual.
- **Tools tab** (`?view=tools`, `tools_tab.py`, 2026-11-28) — three jobs that
  used to live outside the dashboard, now behind the Newsweek login:
  **Name builder** (the SOP 1.3 14-field naming standard; logic is
  `dl.taxonomy_name`, tested — replaces typing names into the SharePoint
  Taxonomy Standard workbook), **Final report** (dispatches
  `final_campaign_report.yml`, returns the client `.xlsx`; see
  `docs/final_report.md`) and **Screenshots** (dispatches
  `pull_screenshots_source.yml` then `capture_screenshots.yml`, returns the
  `.pptx`; see `docs/screenshots_document.md`). Dispatch + artifact download go
  through `gh_actions.py` with app setting `GITHUB_DISPATCH_TOKEN`, a Key Vault
  reference to the scheduler's token (`docs/azure_dashboard.md`). The workflows
  are read-only against GAM; anyone who can sign in to the dashboard can start
  them. `st.tabs` renders all three tabs each rerun, so the run lists are
  cached 20s (`_recent_runs`) — keep it, or every keystroke in the name builder
  costs three GitHub calls. A fourth tab, **TAG IVT**, holds the monthly
  GA4 / DV numbers (`tag_ivt_months`, edited in a table) and serves the deck
  that `tag_ivt_monthly.yml` → `scripts/build_tag_ivt_deck.py` rebuilds on the
  4th of each month from `templates/tag_ivt_deck_template.pptx` (and emails
  adops@ about closed months still missing numbers; GA4 and DV have no API
  here). See `docs/tag_ivt_monitoring_report.md`.
- `docs/final_report.md` — **campaign final reports** (doc + client Excel
  workbook). The house format is the AppleTv Sky Program F3 report: fill
  `templates/final_report_template.xlsx` with `scripts/build_final_report_xlsx.py`
  from the `final_campaign_report.yml` artifact, and mirror the Sky doc's
  sections. Don't design a new layout. Display CTR target is 0.10% (Roger,
  2026-11-02). DV attention comes from the DV emails, because `dv_attention` only
  holds ~8 days. The client logo goes on a transparent background, top right of
  the Summary page.
- `docs/azure_scheduler.md` — **every timed job** (daily sweep, hourly GAM refresh,
  health check, seller-comms tracker/reports, apple-news reports) is started by
  an Azure Logic App per schedule (`la-sched-*`, `infra/scheduler/scheduler.json`)
  calling GitHub's workflow-dispatch API with a token from Key Vault
  `nw-adops-sched-kv`. Replaced cron-job.org 2026-11-27.
- `docs/azure_dashboard.md` — the dashboard on **Azure App Service** (URL, plan in East US 2
  because Central US has no App Service quota, Entra login, publish-profile deploys, rotation).
- `docs/azure_db_migration.md` — **moving the cache DB from Supabase to Azure
  Database for PostgreSQL** (handoff to Newsweek ownership, 2026-11). Switch is
  one `DATABASE_URL`; the one-off copy workflow was removed after the
  2026-11-27 cutover. **Supabase is gone (2026-11-28)**: its final export is
  `supabase/supabase_ltavpsikmmqmracvjtvk_2026-11-28.dump` in Azure storage
  account `nwadopsyieldarchive`, container `db-archive`.
- **Never add a plain `df.to_sql` to the sweep** — appends go through
  `refresh_cache._to_sql_append` (COPY). Multi-row INSERT batches bloated
  `pg_stat_statements` to 464 MB on the old Supabase DB (2026-10-21) and blew
  its disk-IO budget; COPY is one constant statement per table.
- `docs/confiant_blocklist.md` — **RETIRED 2026-11-27** (Roger: "Confiant jobs should be all
  canceled", ahead of his departure). The launchd jobs on Roger's laptop are unloaded and
  nothing else schedules them; the scripts stay as reference only — don't re-schedule
  them without an owner at Newsweek. Was: Confiant -> GAM Protection brand-safety
  pipeline. Two jobs that read/write the same `state.sqlite` (a third, the
  weekly email, is retired):
- `docs/tag_ivt_monitoring_report.md` — **monthly** refresh of the TAG CAF
  IVT Monitoring Report deck and its two workbooks (DV-GA pageview
  discrepancy, DV-GAM impressions + SIVT). Defines each workbook column by
  its GAM dimensions, metric and filters (not by saved report — Roger,
  2026-10-20), says where the DV / GA4 numbers come from, and fixes the
  quarter math (SIVT is impression-weighted, never averaged). The GAM columns
  have a scripted pull: `tag_ivt_gam_pull.yml` → `scripts/tag_ivt_gam_pull.py`
  queries those definitions via the API (Roger's saved `TAG:` UI reports are
  private to him, so the service account 404s on them by id). **The 2026 workbooks are the reference** (Roger, 2026-10-20): the script
  follows their conventions (video GAM total = Ad Exchange + PMP – PA + Ad
  server; Ad Exchange from the inventory-format split, **video always = In-stream
  video + In-stream video or audio**; discrepancy = `÷ pageviews`). It matches
  99 of 108 workbook cells; the 9 others are entry errors the doc lists
  (display Jan Ad Exchange, and video Ad Exchange/GAM total Jan + Jul–Sep
  missing the "or audio" format; all corrected 2026-10-21). Columns are referred to by name, never by letter.
  DV and GA4 numbers stay manual; DV's are read off the Inventory Quality UI
  tiles, no export. SIVT goal: under 1%. Reviewers: Michael (CTO) and Kelly Liu
  (SVP Yield & AdOps); it goes to Katrina Eddy at AAM; TAG's deadline is near year end, with
  AAM's review call in January (the runbook lists its evidence and questions). The `.pptx` walkthrough of this runbook is
  for people **without GitHub access**, so it covers the GAM UI path only.
    1. **Daily blocklist push** (`confiant_blocklist.py`, launchd 04:00 ET) —
       pulls Confiant API, pushes per-creative Security-flagged Google
       domains to GAM Protection 28044902 ("Everything") via Playwright.
       Post-run summary email goes to `revops@newsweek.com` via agentmail.
    2. ~~Weekly RevOps digest~~ **RETIRED** (Roger, 2026-11-24) — script and
       plist deleted. The installed launchd job on the Mac has to be removed
       by hand; commands in the doc.
    3. **HRAP seed + SSP forward**
       (`confiant_blocklist_seed_hraps.py` + `confiant_hrap_forward.py`,
       run manually when Confiant ships a periodic notice). HRAP list
       persisted at `data/confiant_hraps.json`; seeder pushes new entries
       to the same Protection in batches of 30; forwarder creates one
       Outlook draft per SSP partner via Microsoft Graph.
  The scripts auto-load `~/code/yield-dashboard/.env` via the same
  `_load_dotenv()` helper. **Plist EnvironmentVariables dict must NOT
  redeclare keys as empty `<string></string>`** — `os.environ.setdefault`
  treats them as "already set" and the script silently skips. The first
  ~10 daily blocklist runs lost their summary email to exactly that bug;
  see `docs/confiant_blocklist.md` for the full debrief.
- `docs/confiant_outreach.md` (lives next to it) — weekly per-SSP
  Confiant outreach emails. Microsoft Graph drafts via
  `confiant_outreach_drafts.py`. Subject `<SSP>//<Publisher> — N flagged
  creatives on <publisher>.com (past 7 days)`. CC always
  `revops@newsweek.com` (settings.json). Per-SSP enhancements:
  `ssp_publisher_ids` (surfaces our pub-id in the body); contacts accept
  RFC 5322 display names (`"Tristen Fabricant <tfabricant@zetaglobal.com>"`).
- `docs/article_sponsor_logo.md` — "Presented by <logo>" strip at the right
  of the article breadcrumb row, served from GAM through the out-of-page
  unit `oop1` (first paint; engineering ships the client-rendered container
  — replaced `oop2` 2026-06-11). Out-of-page CustomCreative (SafeFrame OFF
  — required for the parent-DOM injection) self-scopes to article pages,
  self-heals via a parent-document watcher, fires once-guarded agency
  pixels and an MRC viewability beacon, and keeps GAM Active View honest
  by gluing the carrier slot onto the strip (carrier-reposition). Live flight: Infiniti Newsmakers
  LI 7336465381. Setup script: `scripts/setup_article_sponsor_logo.py`
  (dry-run by default, lookup-first, `--apply` to create).
- `docs/gam_placement_injection.md` — the generalized technique behind the
  sponsor logo and the Apple FITO top banner: render any ad (incl. verbatim
  agency third-party tags) at an arbitrary article-DOM position with zero
  page changes. Carrier slot + priority-3 LI + SafeFrame-OFF wrapper
  creative that hides its slot, anchors on a DOM selector, and renders the
  payload in its own friendly iframe. Worked example:
  `scripts/setup_fito_top_banner.py` (970x250 between article title and
  video player). Covers the INACTIVE-until-order-reapproved, viewport/size
  eligibility, and ONE_OR_MORE roadblocking gotchas.
- `docs/insights_native_ad.md` — the **Insights** sponsored-content card as
  fixed-size banners (**970x250 / 728x90 / 300x250**). It is a GAM *native*
  creative (template `12412102` "Insights Premium Spotlight": TITLE / SUBTITLE
  / HASHTAG / IMAGE / LOGO / 2 tracking pixels), and its only native style
  (`989975`) is **fluid 1x1** on `homepage3` — so nothing could fill a standard
  slot. Three fixed-size styles on the same template now share **one markup +
  one stylesheet** (`docs/snippets/insights_native_style.{html,css}`); a native
  style renders in an iframe sized to the slot, so the creative's viewport *is*
  the creative size and plain **media queries** pick the layout exactly (no JS
  sizing). A native style is scoped to its creative template, so site-wide
  targeting only affects Insights creatives. Type/color/class names are lifted
  verbatim from `989975` so all four surfaces are one unit; the hero crops per
  size and the dek is 970-only, but the "Sponsored by <logo>" lockup and the
  "SPONSORED" tag run at **all three sizes** so disclosure never depends on the
  dek. Every size clamps its copy, so over-long TITLE/SUBTITLE fails as an
  ellipsis, not a broken box. **Measured spec: TITLE 100 chars / SUBTITLE 220 /
  HASHTAG 20** — 970x250 and 300x250 bind equally on the headline, the 728x90 is
  loosest (125), and the **dek renders only on the 970x250**, so the headline
  must stand alone at the other two. Every size carries a **READ MORE** CTA
  (bottom of the text column; on 728x90 it rides the meta row, absolute
  top-right, since 90px has no vertical room — which is why that size's caps are
  tighter). The card border is a firm warm rule + low shadow, because the live
  page wraps ads in its own cream ADVERTISING band that a faint hairline
  disappeared into. Limits track the type scale, so re-derive with
  `scripts/measure_insights_copy_limits.py` after any font-size/line-count
  change rather than trusting the doc's table. **The live styles are NOT the
  ones this repo created** — the `12412102` set is archived; what serves is
  `Native (WxH)` (ids **1014148 / 1014151 / 1014379**) on template **12552841**,
  gated `?nwdemocr=native`, running byte-identical copies of the repo's two
  files, so a CSS edit reaches production only via
  `setup_insights_native_styles.py --style-ids …` (or the
  `push_insights_native_style.yml` workflow).
  `scripts/preview_insights_native.py` renders a
  real creative's values at exact pixel size in headless Chromium and flags
  overflow before a flight ships, and `scripts/build_insights_test_pages.py`
  emits a self-contained test page (units in a mock article shell + isolated at
  1:1, each in an iframe sized to exactly its slot). Both **drop** the
  `3RDPARTYTRACKING1/2` pixels instead of substituting them — a QA render is
  not an impression. Setup: `scripts/setup_insights_native_styles.py`
  (dry-run by default, lookup-first, `--update` pushes CSS edits to live styles).
- `docs/prebid_viewability.md` — why some **Prebid wrapper bidders** read
  far below the site's Active View baseline (2026-09: smilewanted 40.4% and
  ogury 54.4% on banner, onetag 47.7% on video, vs 78.7%/86.5% for everyone
  else on the same slots). Covers the mix-vs-render split
  (`dl.viewability_mix_adjusted`, leave-one-out peer baselines — a bidder is
  never graded against its own bad impressions), the two diagnostics
  (`scripts/prebid_viewability_audit.py` for the GAM Active View cut by
  hb_bidder × unit × device × size, `scripts/prebid_render_forensics.py` for
  on-page DOM/GPT forensics on **article pages** — the homepage runs a
  different slot set and none of these bidders is configured on it), and the
  decision rules for when the Mobkoi iframe mirror actually applies (a
  breakout floors at ~0%, so 40–56% is a different animal). **Ogury,
  resolved:** on `dfp-ad-sticky` the GPT-served iframe is the slot's *only*
  iframe and is hidden at 0×0 `display:none` with nothing rendered in its
  place — an impression counted with no ad, which Active View reports
  non-viewable **correctly**. That is the opposite of Mobkoi (whose number
  was wrong because a real unit was measured in the wrong element), so
  **never mirror it** — a mirror there would manufacture viewability for an
  ad that was never shown. It is a delivery defect to raise with Ogury, and
  a reason to drop them from that slot meanwhile; their in-article renders
  are healthy and need nothing. **SmileWanted** is requested on every
  auction and never bids from a US datacenter IP (67/67 no-bid), so on-page
  forensics for it needs an EU/residential egress.
- `docs/video_click_tracking.md` — why **Innovid-tagged video reads 0
  clicks in GAM** (2026-09: zero across 4 advertisers / 184,686 impressions,
  while DCM 1.26% / Rubicon 0.61% / amazon 0.63% / adsrvr 0.18% click on
  the same `vid.newsweek` unit). GAM's served wrapper *does* carry a
  `<ClickTracking>` to `pubads.g.doubleclick.net` and the player fires the
  wrapper's other tracking events, and the creatives are plain MP4 linears
  (`apiFramework` omid only) — so it is neither "GAM can't count third-party
  VAST" nor VPAID swallowing the click. Don't grade an Innovid flight on GAM
  CTR. Diagnostic: `scripts/diagnose_video_clicks.py` /
  `.github/workflows/diagnose_video_clicks.yml`.
- `docs/betting_cpa.md` — Spinfinite betting/gambling CPA optimization
  (order 4068491190, IO1109). Covers the sub_id contract with Improvado,
  the macro-expansion learning (GAM doesn't expand `%`-prefixed macros in
  destinationUrl), the audience-segment picks, the test-LI batch plan,
  in-flight experiment state, and decision rules for the future engine.
  Companion scripts under `scripts/`: `betting_snapshot_source.py` (read-only
  diagnostic) and `betting_test_lis_batch.py` (the dry-run-by-default batch
  that creates the test LIs + creatives + LICAs and reduces the control goal).
- `docs/screenshots_document.md` — proof-of-placement Screenshots
  Documents for any Direct campaign. Dispatch
  `pull_screenshots_source.yml` with a GAM order id; it returns the raw
  facts as JSON **and** the doc body as markdown (lead, campaign table,
  per-size capture checklist, live blockers), all derived from the pull
  rather than a fixed template. Campaign-agnostic — an order id OR a line
  item id in (a line item resolves its own order), doc out. Capture is
  `capture_screenshots.yml` → `scripts/capture_screenshots.py`: desktop +
  mobile, per creative, and it **only shoots a creative on a viewport its
  width fits** — a 970x250 on a 390px mobile slot serves a Newsweek house
  ad instead of the client's creative (seen for real 2026-09-21). It hides
  the Ketch consent overlay rather than clicking it (hiding is not
  consenting). **In-context shots only — no close-up crops in the deck** (Roger,
  2026-09-23; the `_crop` file is kept only as a legibility check), each shot
  in its `_framed` iPhone / MacBook Pro copy (`scripts/frame_device_shot.py`).
  The client deck is cover → summary → one slide per framed shot → a seller
  slide, **one deck per advertiser**, **always delivered as a `.pptx`**
  (`scripts/build_screenshots_deck.py`). The end-to-end checklist (order id →
  `.pptx`) is the runbook's first section, with an example spec in
  `docs/snippets/screenshots_deck_spec.example.json`.
  `preview_mobkoi_dom.yml` stays a Mobkoi DOM-forensics tool
  and is mobile-only — don't use it for deliverables.
  **The page a shot is taken on has to clear two tests**, both enforced in
  code before anything is shot: in the client's industry (vertical = token
  2 of the order name → a `cat`/`sitecat` slug) AND brand safe. The
  brand-safety flag is **`brandsafe`** (`y` passes, `n` fails) with
  **`adexclusion`** a label list, not a verdict: only a label containing
  `brand_safety` (e.g. `generic_brand_safety`) fails the page; others such
  as `nopassfq` (DoubleVerify flagging the headless runner) are logged and
  don't block (#384) — verified live 2026-09-21/22; `ABS`/`CBS`/`BSC` and Proximic
  `vnd_prx_segments` are opaque segment-id lists, NOT a pass/fail.
  On-topic-but-grim (malpractice, outbreak, death) is the classic trap,
  and **the section listing lies** — an article under /health read
  `cat=nwus-family_parenting`, so only the page's own KV counts. A
  run-of-site line says outright that the page is a presentation choice,
  not contextual targeting that was bought.
