import { useCallback, useEffect, useState } from "react";

// Tools tab — next/api/tools.py. Writes send X-Requested-With (CSRF guard).
const post = (url: string, body: unknown, method = "POST") =>
  fetch(url, { method, headers: { "Content-Type": "application/json", "X-Requested-With": "adops" }, body: JSON.stringify(body) })
    .then(async (r) => { if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || `HTTP ${r.status}`); return r.json(); });
const when = (iso: string) => new Date(iso).toLocaleString("en-US", { day: "numeric", month: "short", hour: "numeric", minute: "2-digit", timeZone: "America/New_York" }) + " ET";

function Notice({ msg }: { msg: [string, string] | null }) {
  return msg ? <div className={`banner sev-${msg[0]}`}>{msg[1]}</div> : null;
}

/** Recent runs of one workflow, with their files. */
function Runs({ wf, tick }: { wf: string; tick: number }) {
  const [d, setD] = useState<{ configured: boolean; runs: { id: number; title: string; label: string; created_at: string; url: string }[]; error?: string } | null>(null);
  const [files, setFiles] = useState<Record<number, { name: string; artifact: number; path: string; text: string | null }[]>>({});
  const load = useCallback(() => { fetch(`/api/tools/runs/${wf}`).then((r) => r.json()).then(setD); }, [wf]);
  useEffect(load, [load, tick]);
  if (!d) return null;
  if (!d.configured) return <div className="banner sev-amber">This needs the GitHub token (app setting GITHUB_DISPATCH_TOKEN).</div>;
  return (
    <div className="runs">
      <div className="runs-h"><b>Recent runs</b><button type="button" className="fbtn" onClick={load}>Refresh</button></div>
      {d.error && <div className="muted">{d.error}</div>}
      {d.runs.map((r) => (
        <div key={r.id} className="run">
          <div><span className={`dot-${r.label}`}>●</span> {r.title}<small> {when(r.created_at)} · <a href={r.url} target="_blank" rel="noreferrer">log</a></small></div>
          <div>{r.label}</div>
          <div>{r.label === "Done" && !files[r.id] && <button type="button" className="fbtn" onClick={() =>
            fetch(`/api/tools/runs/${wf}/${r.id}/files`).then((x) => x.json()).then((x) => setFiles({ ...files, [r.id]: x.files }))}>Get files</button>}
            {files[r.id]?.length === 0 && <small className="muted">No files (expired after 90 days, or none made).</small>}
            {files[r.id]?.map((f) => <div key={f.path}><a className="dl" href={`/api/tools/artifact/${f.artifact}?path=${encodeURIComponent(f.path)}`}>⬇ {f.name}</a>
              {f.text && <details open><summary>Read {f.name}</summary><pre className="md">{f.text}</pre></details>}</div>)}
          </div>
        </div>))}
    </div>
  );
}

function useDispatch() {
  const [msg, setMsg] = useState<[string, string] | null>(null);
  const [tick, setTick] = useState(0);
  const go = (wf: string, inputs: Record<string, unknown>, what: string) =>
    post(`/api/tools/dispatch/${wf}`, inputs)
      .then(() => { setMsg(["ok", `Started the ${what}. It shows under Recent runs in a few seconds; most finish in 2–5 minutes.`]); setTimeout(() => setTick((t) => t + 1), 4000); })
      .catch((e) => setMsg(["red", `Couldn't start the ${what}: ${e.message}`]));
  return { msg, setMsg, tick, go };
}

// ── name builder ──
function NameBuilder() {
  const [o, setO] = useState<Record<string, string[]> | null>(null);
  const [v, setV] = useState<Record<string, string>>({ site: "Newsweek", deal_type: "Direct", vertical: "Auto", ssp: "NA", dsp: "NA", geo: "US", media_type: "Display", team: "Team-USA" });
  const [li, setLi] = useState(false);
  const [touched, setTouched] = useState(false);  // no "not to standard" list before anything is typed
  const [res, setRes] = useState<{ name: string; problems: string[] } | null>(null);
  useEffect(() => { fetch("/api/tools/name/options").then((r) => r.json()).then(setO); }, []);
  useEffect(() => { const t = setTimeout(() => post(`/api/tools/name?line_item=${li}`, v).then(setRes), 150); return () => clearTimeout(t); }, [v, li]);
  if (!o) return null;
  const direct = v.deal_type === "Direct" || v.deal_type === "House";
  const sel = (k: string, label: string, opts: string[]) => (
    <label className="fld"><span>{label}</span>
      <input list={`dl-${k}`} value={v[k] ?? ""} onChange={(e) => { setTouched(true); setV({ ...v, [k]: e.target.value }); }} />
      <datalist id={`dl-${k}`}>{opts.map((x) => <option key={x} value={x} />)}</datalist></label>);
  const txt = (k: string, label: string, ph = "") => (
    <label className="fld"><span>{label}</span><input value={v[k] ?? ""} placeholder={ph} onChange={(e) => { setTouched(true); setV({ ...v, [k]: e.target.value }); }} /></label>);
  return (
    <section className="tool">
      <p>Builds a campaign or deal name to the <b>naming standard</b> (SOP 1.3): 14 fields, in order, joined by underscores. The dashboard reads the advertiser, campaign and floor back out of these positions.</p>
      <div className="fld-grid">
        {sel("site", "1 · Site", o.sites)}{sel("deal_type", "2 · Deal type", o.deal_types)}{sel("vertical", "3 · Vertical (IAB)", o.verticals)}
        {sel("ssp", "4 · SSP", o.ssps)}{sel("dsp", "5 · DSP", o.dsps)}{txt("holding", "6 · Holding company", "NA if none")}
        {txt("agency", "7 · Agency", "NA if client-direct")}{txt("client", "8 · Client / advertiser", "e.g. CITI")}{txt("campaign", "9 · Campaign", "e.g. FY24 or Holiday")}
        {txt("geo", "10 · Geo", "US · US-UK-CA · EMEA")}{sel("media_type", "11 · Media type", o.media_types)}
        {txt("cpm_or_io", direct ? "12 · NetSuite IO" : "12 · CPM floor", direct ? (li ? "SO00687-3" : "SO00687") : "$16")}
        {sel("team", "13 · Team", o.teams)}{sel("seller", "14 · Seller", o.sellers)}
      </div>
      {direct && <label className="toggle"><input type="checkbox" checked={li} onChange={(e) => setLi(e.target.checked)} /> This is a line item (IO#-row#)</label>}
      {res && <>
        <div className="name-out"><code>{res.name}</code><button type="button" className="fbtn" onClick={() => navigator.clipboard.writeText(res.name)}>Copy</button></div>
        {!touched ? <p className="muted">Fill in the fields; anything not to standard is listed here.</p>
          : res.problems.length ? <div className="banner sev-amber"><b>Not to standard yet:</b><ul>{res.problems.map((p) => <li key={p}>{p}</li>)}</ul></div>
          : <div className="banner sev-ok">Follows the standard.</div>}
      </>}
      <p className="muted">Files: Newsweek_Advertiser_Client_Campaign_ReportType_Date · New GAM advertisers: [nw] Billing Entity (the billed party in NetSuite).</p>
    </section>
  );
}

// ── library (final reports / decks) ──
function Library({ kind }: { kind: "final" | "deck" }) {
  const today = new Date().toISOString().slice(0, 10);
  const ago30 = new Date(Date.now() - 30 * 864e5).toISOString().slice(0, 10);
  const [s, setS] = useState(ago30), [e, setE] = useState(today);
  const [rows, setRows] = useState<Record<string, string | null>[] | null>(null);
  const { msg, go } = useDispatch();
  useEffect(() => { fetch(`/api/tools/library?kind=${kind}&start=${s}&end=${e}`).then((r) => r.json()).then((d) => setRows(d.rows)); }, [kind, s, e]);
  const what = kind === "final" ? "final reports" : "screenshot decks";
  return (
    <div className="lib">
      <p>{kind === "final" ? <><b>Campaigns that ended.</b> A final report is built automatically the morning after a Direct or PG campaign's last day (07:30 ET).</>
        : <><b>Campaigns that went live.</b> One deck per campaign is built automatically once its lines start (07:30 ET), on an article in the client's industry that passes the brand-safety check. Any deck can be re-shot on an article you choose.</>} Pick older dates to find past ones, and build any that are missing.</p>
      <div className="toolbar"><div className="tb-left">
        <label className="sel inline"><span>Campaign {kind === "final" ? "end" : "start"} date</span><input type="date" value={s} onChange={(x) => setS(x.target.value)} /> → <input type="date" value={e} onChange={(x) => setE(x.target.value)} /></label>
        <button type="button" className="fbtn" onClick={() => go("auto", { kind, from: s, to: e }, `${what} build`)}>Build missing {what} for these dates</button>
      </div></div>
      <Notice msg={msg} />
      {rows && !rows.length && <div className="empty">No {what} stored for these dates yet.</div>}
      {rows?.map((r) => {
        const lines = (r.line_item_id || "").split(",").filter(Boolean);
        return (
          <div key={r.id} className="run">
            <div><b>{[r.advertiser, r.campaign].filter(Boolean).join(" — ") || r.order_name}</b>
              <small> Order {r.order_id}{lines.length ? ` · line item${lines.length > 1 ? "s" : ""} ${lines.join(", ")}` : ""} · {[r.start_date, r.end_date].filter(Boolean).join(" – ")}</small>
              {kind === "deck" && r.status === "ok" && r.note && <div className="muted">{r.note}</div>}
              {r.status !== "ok" && <div className="fail-note">{r.note || "Failed."}</div>}</div>
            <div>{r.status === "ok"
              ? <small className="muted">Built {r.created_at ? new Date(r.created_at).toLocaleDateString("en-US", { day: "numeric", month: "short" }) : ""}</small>
              : <span className="dot-Failed">● Failed</span>}</div>
            <div>{r.status === "ok" && <a className="dl" href={`/api/tools/file/${r.id}`}>⬇ {r.file_name}</a>}
              {r.status !== "ok" && <button type="button" className="fbtn" onClick={() =>
                go("auto", { kind, force: true, [kind === "final" ? "orders" : "line_items"]: kind === "final" ? r.order_id : r.line_item_id }, "rebuild")}>Try again</button>}
              {kind === "deck" && <ArticlePick open={r.status !== "ok"} onGo={(url) =>
                go("auto", { kind: "deck", force: true, line_items: r.line_item_id, article_url: url }, "deck on that article")} />}</div>
          </div>);
      })}
    </div>
  );
}

/** Pick the article for a deck by hand (when the automatic choice failed or isn't right). */
function ArticlePick({ open, onGo }: { open: boolean; onGo: (url: string) => void }) {
  const [url, setUrl] = useState("");
  const ok = /^https:\/\/www\.newsweek\.com\/\S+/.test(url.trim());
  return (
    <details className="pick" open={open}>
      <summary>{open ? "Use an article you choose" : "Re-shoot on another article"}</summary>
      <div className="pick-row">
        <input value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://www.newsweek.com/…" aria-label="newsweek.com article URL" />
        <button type="button" className="fbtn" disabled={!ok} onClick={() => onGo(url.trim())}>Build with this article</button>
      </div>
    </details>
  );
}

function FinalReports() {
  const { msg, setMsg, tick, go } = useDispatch();
  const [f, setF] = useState<Record<string, string | boolean>>({});
  const set = (k: string) => (e: React.ChangeEvent<HTMLInputElement>) => setF({ ...f, [k]: e.target.type === "checkbox" ? e.target.checked : e.target.value });
  return (
    <section className="tool">
      <Library kind="final" />
      <h3>Build one by hand</h3>
      <form onSubmit={(e) => { e.preventDefault(); if (!/^\d+$/.test(String(f.order || "").trim())) { setMsg(["red", "The GAM order id is a number, e.g. 4194246183."]); return; }
        go("final", { order: f.order, end_date: f.end, advertiser: f.adv, campaign: f.camp, seller: f.seller, flight: f.flight, line_label: f.label, ctr_target: f.ctr, omit_measurement: !!f.omit, revenue: !!f.rev }, "final report"); }}>
        <div className="fld-grid">
          <label className="fld"><span>GAM order id</span><input value={String(f.order ?? "")} onChange={set("order")} placeholder="e.g. 4194246183" /></label>
          <label className="fld"><span>End date (optional · blank = today)</span><input type="date" value={String(f.end ?? "")} onChange={set("end")} /></label>
        </div>
        <details><summary>Workbook wording (optional — blank = from the order name)</summary><div className="fld-grid">
          {[["adv", "Advertiser"], ["camp", "Campaign"], ["seller", "Seller (full name)"], ["flight", "Flight"], ["label", "Line label"], ["ctr", "CTR target %"]].map(([k, l]) =>
            <label key={k} className="fld"><span>{l}</span><input value={String(f[k] ?? "")} onChange={set(k)} /></label>)}
        </div>
          <label className="toggle"><input type="checkbox" checked={!!f.omit} onChange={set("omit")} /> Leave viewability and attention out (interstitials reading ~0%)</label>
          <label className="toggle"><input type="checkbox" checked={!!f.rev} onChange={set("rev")} /> Add GAM revenue (leave off for $0-rate lines)</label></details>
        <button type="submit" className="btn-primary">Build final report</button>
      </form>
      <Notice msg={msg} />
      <Runs wf="final" tick={tick} />
    </section>
  );
}

function Screenshots() {
  const { msg, setMsg, tick, go } = useDispatch();
  const [ids, setIds] = useState(""), [byOrder, setByOrder] = useState(false), [url, setUrl] = useState("");
  return (
    <section className="tool">
      <Library kind="deck" />
      <h3>Build a deck by hand</h3>
      <form onSubmit={(e) => {
        e.preventDefault();
        const list = ids.split(/[\s,]+/).filter(Boolean);
        if (!list.length || !list.every((x) => /^\d+$/.test(x))) { setMsg(["red", `Give ${byOrder ? "a GAM order id" : "one or more line item ids"} (numbers).`]); return; }
        if (url.trim() && !/^https:\/\/www\.newsweek\.com\/\S+/.test(url.trim())) { setMsg(["red", "The article has to be a newsweek.com page, or leave it blank to pick one automatically."]); return; }
        go("auto", { kind: "deck", force: true, [byOrder ? "orders" : "line_items"]: list.join(","), article_url: url.trim() }, "deck");
      }}>
        <div className="fld-grid">
          <label className="fld wide"><span>{byOrder ? "GAM order id" : "Line item id(s), comma separated"}</span><input value={ids} onChange={(e) => setIds(e.target.value)} /></label>
          <label className="fld wide"><span>newsweek.com article (blank = pick one in the client's industry)</span><input value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://www.newsweek.com/…" /></label>
        </div>
        <label className="toggle"><input type="checkbox" checked={byOrder} onChange={(e) => setByOrder(e.target.checked)} /> Every on-site line of an order</label>
        <p className="muted">An article you choose is used even if its page tags don't match the vertical; the run log still reports the checks.</p>
        <button type="submit" className="btn-primary">Build deck</button>
      </form>
      <Notice msg={msg} />
      <Runs wf="auto" tick={tick} />
    </section>
  );
}

const TAG_COLS: [string, string, boolean][] = [["ga4_pageviews", "GA4 pageviews", false], ["dv_prebid", "DV pre-bid requests", false],
  ["sivt_display", "SIVT display %", true], ["sivt_video", "SIVT video %", true], ["sivt_overall", "SIVT overall % (opt.)", true],
  ["dv_display_imps", "DV display impr. (opt.)", false], ["dv_video_imps", "DV video impr. (opt.)", false]];

/** A number cell: thousands separators while you read, the plain number while you type. */
function NumInput({ value, pct, onChange }: { value: number | string | null; pct: boolean; onChange: (v: string) => void }) {
  const [focus, setFocus] = useState(false);
  const n = value === null || value === "" ? null : Number(String(value).replace(/,/g, ""));
  const shown = focus || n === null || isNaN(n) ? (value ?? "") : pct ? String(n) : n.toLocaleString("en-US");
  return <input inputMode="decimal" value={shown} onFocus={() => setFocus(true)} onBlur={() => setFocus(false)}
    onChange={(e) => onChange(e.target.value)} />;
}

const thisYear = new Date().getFullYear(), thisMonth = new Date().getMonth() + 1;

function Tag() {
  const [year, setYear] = useState<number | null>(null);
  const [d, setD] = useState<{ year: number; years: number[]; months: Record<string, number | string | null>[]; deck: Record<string, string> | null; gam: Record<string, string> | null; books?: Record<string, string>[] } | null>(null);
  const [rows, setRows] = useState<Record<string, number | string | null>[]>([]);
  const { msg, setMsg, tick, go } = useDispatch();
  const load = useCallback(() => { fetch(`/api/tools/tag${year ? `?year=${year}` : ""}`).then((r) => r.json()).then((x) => { setD(x); setRows(x.months); }); }, [year]);
  useEffect(load, [load]);
  if (!d) return null;
  return (
    <section className="tool">
      <p>The <b>TAG IVT Monitoring Report</b> deck rebuilds itself on the <b>4th of each month</b>. Each closed month needs GA4 pageviews and DV's display and video SIVT rates, typed below; DV pre-bid requests arrive on their own from DV's Drive folder. SIVT = Fraud/SIVT ÷ Monitored from DV Inventory Quality, typed as a percent (0.57, not 0.057). <b>Highlighted cells</b> are missing for a closed month; closed months still missing numbers are emailed to adops@.</p>
      <label className="sel inline"><span>Year</span><select value={d.year} onChange={(e) => setYear(Number(e.target.value))}>{d.years.map((y) => <option key={y}>{y}</option>)}</select></label>
      {d.deck ? <div className="run"><div><b>Latest deck</b><small> built {new Date(d.deck.created_at).toLocaleDateString("en-US", { day: "numeric", month: "short", year: "numeric" })}</small><div className="muted">{d.deck.note}</div></div><div /><div><a className="dl" href={`/api/tools/file/${d.deck.id}`}>⬇ {d.deck.file_name}</a></div></div>
        : <div className="banner sev-info">No {d.year} deck built yet. Press Rebuild deck below.</div>}
      {(d.books || []).map((b) => <div key={b.id} className="run"><div><b>{b.kind === "tag_ga" ? "DV-GA workbook (pre-bid)" : "DV-GAM workbook (post-bid + SIVT)"}</b><small> {b.note}</small></div><div /><div><a className="dl" href={`/api/tools/file/${b.id}`}>⬇ {b.file_name}</a></div></div>)}
      <h3>Monthly numbers</h3>
      <div className="dt-wrap"><table className="dt edit"><thead><tr><th>Month</th>{TAG_COLS.map(([, l]) => <th key={l} className="r">{l}</th>)}</tr></thead>
        <tbody>{rows.map((r, i) => {
          const closed = d.year < thisYear || Number(r.month) < thisMonth;
          return (<tr key={String(r.month)}><td>{r.label}</td>{TAG_COLS.map(([k], j) => {
            const missing = closed && j < 4 && (r[k] === null || r[k] === "");
            return (<td key={k} className={"r" + (missing ? " missing" : "")}><NumInput value={r[k]} pct={TAG_COLS[j][2]}
              onChange={(v) => { const n = [...rows]; n[i] = { ...r, [k]: v }; setRows(n); }} /></td>);
          })}</tr>);
        })}</tbody></table></div>
      <div className="tb-left">
        <button type="button" className="btn-primary" onClick={() => post(`/api/tools/tag/${d.year}`, rows, "PUT").then((x) => { setMsg(["ok", `Saved ${x.saved} month(s). Press Rebuild deck to update the deck.`]); load(); }).catch((e) => setMsg(["red", e.message]))}>Save numbers</button>
        <button type="button" className="fbtn" onClick={() => go("tag_deck", { year: d.year, remind: false }, "deck rebuild")}>Rebuild deck</button>
      </div>
      <Notice msg={msg} />
      <Runs wf="tag_deck" tick={tick} />
    </section>
  );
}

const SUBS: [string, string][] = [["name", "Name builder"], ["final", "Final reports"], ["shots", "Screenshots"], ["tag", "TAG IVT"]];

export function Tools() {
  const [sub, setSub] = useState(() => new URLSearchParams(window.location.search).get("sub") || "name");
  useEffect(() => { const q = new URLSearchParams(window.location.search); q.set("view", "tools"); q.set("sub", sub); window.history.replaceState(null, "", `?${q}`); }, [sub]);
  return (
    <main className="tabview">
      <nav className="subtabs">{SUBS.map(([k, l]) => <button key={k} type="button" className={sub === k ? "on" : ""} onClick={() => setSub(k)}>{l}</button>)}</nav>
      {sub === "name" && <NameBuilder />}{sub === "final" && <FinalReports />}{sub === "shots" && <Screenshots />}{sub === "tag" && <Tag />}
    </main>
  );
}
