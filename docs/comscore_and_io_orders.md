# Comscore CCR forms and creating Direct orders from IOs

> Moved verbatim from CLAUDE.md on 2026-11-28 (CLAUDE.md is now a short index). Scripts: `scripts/build_ccr_form.py`, `scripts/setup_io_order.py`.

## Comscore CCR setup forms
Comscore (Kristie Chesebro) needs a **CCR setup form** for every Direct
campaign carrying Comscore tags, and chases any campaign ID whose tag activity
starts before its form arrives (4 times Aug–Sep 2026). Dispatch
`build_ccr_form.yml` with the order id(s) — commas make one combined form,
spaces make one form per order; it runs `scripts/build_ccr_form.py`
(read-only against GAM) to fill `templates/comscore_ccr_template.xlsx` and
uploads the form as the `ccr-form` artifact — review, then attach. Filled:
campaign name (order name, ≤150 chars), flight, "End of campaign report"
period(s) (≤92 days each), advertiser/brand/product/category from name tokens
7/7/8/2 (overridable — the tokens are shorthand like `AppleTv-Slow-Horses-S6`),
**Category is always the order name's vertical (token 2)** (Roger, 2026-09-25) —
don't derive it from the creative or from past forms for the same advertiser.
**Advertiser / brand / product follow the creative, not the order name** when
they disagree: the run prints each included LI's creatives and the landing
pages found in their tags (`landing_pages`, fetched one script level deep), so
check them before sending. Order 4203010941 was named `AppleTv-Sky-Program`
but its creative landed on apple.com/iphone-18-pro, so it went out as
Apple / iPhone / iPhone 18 Pro via the workflow's override inputs.
**Email subject** for sending the form (Roger, 2026-09-25):
`ComScore//Newsweek - CCR Form New Campaign - <campaign name on the form>`, e.g.
`ComScore//Newsweek - CCR Form New Campaign - Newsweek_PG_Tech_ADX_DV360_Omnicom_OMD_AppleTv-Sky-Program_FY26-Flight3_US_Interstitial_$16_Team-USA_ILee`.
The subject always carries the **same** campaign name as the form. When the
advertiser is corrected from the creative, correct that name too with the
workflow's `campaign_name` input (4203010941 went out as
`…_Omnicom_OMD_Apple-Sky-Program_FY26-Flight3_…`, not `AppleTv-…`).
The run prints the subject (`email_subject`).
**Every CCR form is delivered with its Comscore email** (Roger, 2026-09-25):
To (Kristie Chesebro), the subject above, a short body (campaign name, campaign
ID + ad server, flight, KPIs) and the attachment's filename — never the
spreadsheet alone.
**Browser version: the "Comscore CCR Builder" artifact**
(https://claude.ai/artifact/FDYM3mFkGrJNpyLVifFiWE, 2026-09-25). Input is just
the order name or ID; it reads `gam_campaigns` through the viewer's Supabase
connector, fills the same template in the browser (JSZip cell edits, so logos
and validations survive — ExcelJS crashes on this template's drawings), and
shows the email elements with copy buttons. Same rules as the script. Two
limits: a new order only appears after the next daily refresh (a by-hand entry
covers that), and it can't read creatives, so the creative check stays a
manual step there.
KPIs (CTR or VCR + Viewability), campaign ID + ad server. **The Media Details
Digital/CTV partner impression breakdown is left blank** (Roger, 2026-09-23).
**Apple News
and newsletter lines are excluded** (not Comscore-tagged, Kael 2026-08-28), as
are canceled/archived ones. **The template must carry no hidden sheets except "Data
Validation"** — the original had a hidden "Q4 2024 - $128k" Verizon media plan
(another client's pricing) that went to Comscore with every form; it was
removed, the script refuses to write if one reappears, and a test pins it.
Keep Pillow installed wherever the script runs, or openpyxl silently drops the
Comscore logos.

**Checking a Comscore CCR invoice against GAM**: transcribe the invoice into
`scripts/invoices/<invoice#>.json` and run `reconcile_comscore_invoice.yml`
(push to the branch or dispatch). It compares Comscore's billed impressions per
campaign ID (= GAM order id; the pixel's `c3=%ebuy!` macro) with GAM
`AD_SERVER_IMPRESSIONS` for the month, both on all lines and excluding the
Apple News / newsletter lines Comscore doesn't tag; the tagged figure is the
fair comparison. **Match on the ID, not the campaign name**: on CINV-CUS-143077
(Aug 2026) Comscore's names for two IDs belonged to other campaigns.
`scripts/probe_order_delivery.py` shows an order's flight and monthly delivery
when an ID bills for a month GAM shows nothing.

## Creating a Direct order from a signed IO
`scripts/setup_io_order.py` + one spec per IO under `scripts/orders/<IO#>.json`
(first used for **SO01190**, OMD / Apple TV+ "Way of the Warrior Kid", 2026-09-23
→ order **4204198540**, LIs 7437342360 Pre-Avail / 7440393028 Avail). Transcribe
the PDF into the spec — the script checks `qty × CPM == amount` per line before
touching GAM — then run `.github/workflows/setup_io_order.yml` (repo GAM secrets;
no session has local creds). **A push to the branch is always a dry run**; to
write, flip `APPLY_ON_PUSH` to `"true"` in its own commit, read the run, then flip
it back in the next commit. The script is lookup-first (never duplicates an order
or LI) and corrects a still-DRAFT LI's type/priority/goal in place; it refuses to
retype a non-DRAFT line. Rules learned on SO01190:
- **The IO drives line type and goal.** A CPM buy with a quantity is **STANDARD,
  priority 8** (Roger, 2026-09-23), with a **LIFETIME impression goal = the IO
  qty**. Targeting, placeholders and roadblocking are cloned from a *template* LI
  of a prior flight of the same product — but **not** its line type. The first
  SO01190 apply copied the Cape Fear template's **SPONSORSHIP p4, 100% daily**
  setup, which drops the IO quantity entirely (GAM rejects a LIFETIME goal on
  Sponsorship); Roger caught it and it was corrected. Mirroring a template's type
  is now opt-in only (`"line_item_type": "TEMPLATE"`) — ask before using it.
- **Apple TV+ / OMD** runs under advertiser **`[nw] Omnicom` (5744377675)**, no
  agency company, salesperson "Newsweek - Sales - Ivy Lee" (255224230). Template:
  Cape Fear SO01090 paid line **7330684240** — ad unit 23295929518 + descendants,
  3 custom KVs, **2x1 PIXEL** placeholder (the custom interstitial), BROWSER,
  ONLY_ONE roadblocking. Prefer the paid template line over its $0 "AV" sibling.
- **Names mirror the advertiser's own precedent**:
  `Newsweek_Direct_Tech_NA_NA_Omnicom_OMD_AppleTv_'<Title>'-FY27-Q1_Display-<Pre-Avail|Avail>_US_Interstitial_<SO#>_Team-USA_ILee`
  (order name uses plain `Display` in that slot). Format sits at token 11 here, not
  10 — `derive_format` still finds "Interstitial" by keyword.
- **PO field = the SO number** (as on SO01090); the client's PO goes in the order
  notes along with the IO campaign string and totals.
- New LIs land **DRAFT, no creatives**; the service account can't approve, so
  creatives + order approval happen in the GAM UI.
