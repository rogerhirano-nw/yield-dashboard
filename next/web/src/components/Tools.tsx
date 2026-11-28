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
  const [res, setRes] = useState<{ name: string; problems: string[] } | null>(null);
  useEffect(() => { fetch("/api/tools/name/options").then((r) => r.json()).then(setO); }, []);
  useEffect(() => { const t = setTimeout(() => post(`/api/tools/name?line_item=${li}`, v).then(setRes), 150); return () => clearTimeout(t); }, [v, li]);
  if (!o) return null;
  const direct = v.deal_type === "Direct" || v.deal_type === "House";
  const sel = (k: string, label: string, opts: string[]) => (
    <label className="fld"><span>{label}</span>
      <input list={`dl-${k}`} value={v[k] ?? ""} onChange={(e) => setV({ ...v, [k]: e.target.value })} />
      <datalist id={`dl-${k}`}>{opts.map((x) => <option key={x} value={x} />)}</datalist></label>);
  const txt = (k: string, label: string, ph = "") => (
    <label className="fld"><span>{label}</span><input value={v[k] ?? ""} placeholder={ph} onChange={(e) => setV({ ...v, [k]: e.target.value })} /></label>);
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
        {res.problems.length ? <div className="banner sev-amber"><b>Not to standard yet:</b><ul>{res.problems.map((p) => <li key={p}>{p}</li>)}</ul></div>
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
        : <><b>Campaigns that went live.</b> A deck is built automatically for each on-site line item once it starts (07:30 ET), on an article in the client's industry that passes the brand-safety check.</>} Pick older dates to find past ones, and build any that are missing.</p>
      <div className="toolbar"><div className="tb-left">
        <label className="sel inline"><span>Campaign {kind === "final" ? "end" : "start"} date</span><input type="date" value={s} onChange={(x) => setS(x.target.value)} /> → <input type="date" value={e} onChange={(x) => setE(x.target.value)} /></label>
        <button type="button" className="fbtn" onClick={() => go("auto", { kind, from: s, to: e }, `${what} build`)}>Build missing {what} for these dates</button>
      </div></div>
      <Notice msg={msg} />
      {rows && !rows.length && <div className="empty">No {what} stored for these dates yet.</div>}
      {rows?.map((r) => (
        <div key={r.id} className="run">
          <div><b>{[r.advertiser, r.campaign].filter(Boolean).join(" — ") || r.order_name}</b>
            <small> Order {r.order_id}{r.line_item_id ? ` · line item ${r.line_item_id}` : ""} · {[r.start_date, r.end_date].filter(Boolean).join(" – ")}</small>
            {kind === "deck" && r.note && <div className="muted">{r.note}</div>}</div>
          <div>{r.status === "ok" ? <span className="dot-Done">● </span> : <span className="dot-Failed">● Failed</span>}{r.status === "ok" && r.created_at ? new Date(r.created_at).toLocaleDateString("en-US", { day: "numeric", month: "short" }) : ""}</div>
          <div>{r.status === "ok" ? <a className="dl" href={`/api/tools/file/${r.id}`}>⬇ {r.file_name}</a>
            : <><small className="muted">{(r.note || "").slice(0, 160)}</small> <button type="button" className="fbtn" onClick={() =>
              go("auto", { kind, force: true, [kind === "final" ? "orders" : "line_items"]: kind === "final" ? r.order_id : r.line_item_id }, "rebuild")}>Try again</button></>}</div>
        </div>))}
    </div>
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
          <label className="fld"><span>End date (optional)</span><input value={String(f.end ?? "")} onChange={set("end")} placeholder="YYYY-MM-DD · blank = today" /></label>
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
  const plan = useDispatch(), cap = useDispatch();
  const [o, setO] = useState(""), [li, setLi] = useState(""), [li2, setLi2] = useState(""), [url, setUrl] = useState(""), [ng, setNg] = useState(false);
  return (
    <section className="tool">
      <Library kind="deck" />
      <h3>1 · What to shoot</h3>
      <form onSubmit={(e) => { e.preventDefault(); if (!/^\d+$/.test(o.trim()) && !/^\d+$/.test(li.trim())) { plan.setMsg(["red", "Give a GAM order id or a line item id (numbers)."]); return; } plan.go("plan", { order: o, line_item: li }, "shot list"); }}>
        <div className="fld-grid"><label className="fld"><span>GAM order id</span><input value={o} onChange={(e) => setO(e.target.value)} /></label>
          <label className="fld"><span>…or a line item id</span><input value={li} onChange={(e) => setLi(e.target.value)} /></label></div>
        <button type="submit" className="fbtn">List line items and sizes</button></form>
      <Notice msg={plan.msg} /><Runs wf="plan" tick={plan.tick} />
      <h3>2 · Shoot and build the deck</h3>
      <form onSubmit={(e) => { e.preventDefault(); if (!/^\d+$/.test(li2.trim())) { cap.setMsg(["red", "The line item id is a number."]); return; }
        if (url.trim() !== "auto" && !url.includes("newsweek.com/")) { cap.setMsg(["red", "Pick a newsweek.com article in the client's industry, or type auto."]); return; }
        cap.go("capture", { line_item: li2, article_url: url, no_gate: ng }, "screenshot run"); }}>
        <div className="fld-grid"><label className="fld"><span>Line item id</span><input value={li2} onChange={(e) => setLi2(e.target.value)} /></label>
          <label className="fld wide"><span>newsweek.com article (or "auto" to pick one)</span><input value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://www.newsweek.com/…" /></label></div>
        <label className="toggle"><input type="checkbox" checked={ng} onChange={(e) => setNg(e.target.checked)} /> Shoot even if the page fails the vertical / brand-safety check</label>
        <button type="submit" className="btn-primary">Shoot and build deck</button></form>
      <Notice msg={cap.msg} /><Runs wf="capture" tick={cap.tick} />
    </section>
  );
}

const TAG_COLS: [string, string, boolean][] = [["ga4_pageviews", "GA4 pageviews", false], ["dv_prebid", "DV pre-bid requests", false],
  ["sivt_display", "SIVT display %", true], ["sivt_video", "SIVT video %", true], ["sivt_overall", "SIVT overall % (opt.)", true],
  ["dv_display_imps", "DV display impr. (opt.)", false], ["dv_video_imps", "DV video impr. (opt.)", false]];

function Tag() {
  const [year, setYear] = useState<number | null>(null);
  const [d, setD] = useState<{ year: number; years: number[]; months: Record<string, number | string | null>[]; deck: Record<string, string> | null; gam: Record<string, string> | null } | null>(null);
  const [rows, setRows] = useState<Record<string, number | string | null>[]>([]);
  const { msg, setMsg, tick, go } = useDispatch();
  const load = useCallback(() => { fetch(`/api/tools/tag${year ? `?year=${year}` : ""}`).then((r) => r.json()).then((x) => { setD(x); setRows(x.months); }); }, [year]);
  useEffect(load, [load]);
  if (!d) return null;
  return (
    <section className="tool">
      <p>The <b>TAG IVT Monitoring Report</b> deck rebuilds itself on the <b>4th of each month</b>. <b>DV pre-bid fills itself</b> from DV's Drive folder; GA4 pageviews and DV's SIVT rates have no feed here, so type those below. Closed months still missing numbers are emailed to adops@.</p>
      <label className="sel inline"><span>Year</span><select value={d.year} onChange={(e) => setYear(Number(e.target.value))}>{d.years.map((y) => <option key={y}>{y}</option>)}</select></label>
      {d.deck ? <div className="run"><div><b>Latest deck</b><small> built {new Date(d.deck.created_at).toLocaleDateString("en-US", { day: "numeric", month: "short", year: "numeric" })}</small><div className="muted">{d.deck.note}</div></div><div /><div><a className="dl" href={`/api/tools/file/${d.deck.id}`}>⬇ {d.deck.file_name}</a></div></div>
        : <div className="banner sev-info">No {d.year} deck built yet. Press Rebuild deck below.</div>}
      {d.gam && <div className="run"><div><b>GAM columns for the DV-GAM workbook</b><small> {d.gam.note}</small></div><div /><div><a className="dl" href={`/api/tools/file/${d.gam.id}`}>⬇ {d.gam.file_name}</a></div></div>}
      <h3>Monthly numbers</h3>
      <div className="dt-wrap"><table className="dt edit"><thead><tr><th>Month</th>{TAG_COLS.map(([, l]) => <th key={l} className="r">{l}</th>)}</tr></thead>
        <tbody>{rows.map((r, i) => (<tr key={String(r.month)}><td>{r.label}</td>{TAG_COLS.map(([k, , isPct]) => (
          <td key={k} className="r"><input inputMode="decimal" value={r[k] ?? ""}
            onChange={(e) => { const n = [...rows]; n[i] = { ...r, [k]: e.target.value }; setRows(n); }} /></td>))}</tr>))}</tbody></table></div>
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
