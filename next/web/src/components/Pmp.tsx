import React, { useEffect, useRef, useState } from "react";
import { isNum } from "../format";
import { Spark } from "./Spark";

// ── types (next/api/pmp.py) ──
type Band = "below" | "near" | "above" | null;
export interface PmpRow {
  SSP: string; Deal: string; "Deal Type": string | null; Format: string | null; DSP: string | null; Seller: string | null;
  "Deal Source": string | null; Team: string | null; "Paid Impressions": number | null; Revenue: number | null; eCPM: number | null;
  "Win Rate %": number | null; "Total Requests": number | null; "Bid Responses": number | null;
  floor: number | null; band: Band; name: string; sub: string; spark: number[] | null;
  attention: number | null; attention_prior: number | null; attention_band: string | null;
  sivt: number | null; sivt_prior: number | null; sivt_band: string | null;
  givt: number | null; givt_prior: number | null; givt_band: string | null;
}
interface Sig { momentum: { deal: string; name: string; prior: number; recent: number; delta: number; pct: number | null }[];
  momentum_counts: [number, number];
  no_delivery: { deal: string; name: string; seller: string; type: string | null; status: string; floor: number | null; idle: number; band: string; created: string }[];
  stale: { deal: string; name: string; ssp: string; last_bid: string | null; first_seen: string | null; idle: number; band: string | null }[] }
export interface PmpResponse {
  rows: PmpRow[]; count: number; hidden: number; has_data: boolean; applied_deal_type: string[];
  kpis: { revenue: number; impressions: number; ecpm: number | null; count: number; direct_rev: number | null; direct_ecpm: number | null; below_floor: number; mix: Record<string, number> };
  banner: { n: number; code: string; name: string; ecpm: number; floor: number; gap: number; impressions: number | null } | null;
  options: { deal_type: string[]; ssp: string[]; dsp: string[]; format: string[]; source: string[]; team: string[] };
  signals: Sig;
}
export interface PmpFilters { deal_type: string[] | null; ssp: string[]; dsp: string[]; format: string[]; source: string[]; team: string[]; low_rev: boolean; page: number }

export const PMP_KEYS = ["deal_type", "ssp", "dsp", "format", "source", "team"] as const;
export function pmpFromUrl(q: URLSearchParams): PmpFilters {
  const g = (k: string) => q.getAll(`pmp_${k}`).filter(Boolean);
  return { deal_type: q.has("pmp_deal_type") ? g("deal_type") : null, ssp: g("ssp"), dsp: g("dsp"), format: g("format"),
    source: g("source"), team: g("team"), low_rev: q.get("pmp_low") === "1", page: Number(q.get("pmp_page") || 0) };
}
export function pmpToQuery(p: PmpFilters, q: URLSearchParams, forApi = false) {
  const pre = forApi ? "" : "pmp_";
  for (const k of PMP_KEYS) {
    const v = p[k];
    if (k === "deal_type" && v !== null && (v as string[]).length === 0) q.append(`${pre}deal_type`, "");
    (v ?? []).forEach((x) => q.append(`${pre}${k}`, x));
  }
  if (p.low_rev) q.set(forApi ? "low_rev" : "pmp_low", forApi ? "true" : "1");
  if (!forApi && p.page) q.set("pmp_page", String(p.page));
}

// ── formatters (dashboard.py _pmp_fmt_*) ──
const money = (v: number | null) => !isNum(v) ? "—" : v >= 1e6 ? `$${(v / 1e6).toFixed(2)}M` : v >= 1e3 ? `$${(v / 1e3).toFixed(1)}K` : `$${v.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const cnt = (v: number | null) => !isNum(v) ? "—" : v === 0 ? "0" : v >= 1e6 ? `${(v / 1e6).toFixed(2)}M` : v >= 1e3 ? `${(v / 1e3).toFixed(1)}K` : Math.round(v).toLocaleString("en-US");
const DT: Record<string, string> = { "Programmatic Guaranteed": "pg", "Preferred Deal": "pd", "Private Auction": "pa", "Private Marketplace": "pmp" };
const CODE: Record<string, string> = { "Programmatic Guaranteed": "PG", "Preferred Deal": "PD", "Private Auction": "PA", "Private Marketplace": "PMP" };
function DtPill({ t }: { t: string | null }) {
  if (!t) return null;
  return <span className={`pill-dt pill-dt-${DT[t] ?? "pa"}`}>{CODE[t] ?? t.slice(0, 3).toUpperCase()}</span>;
}
function Ecpm({ r, gap = true }: { r: PmpRow; gap?: boolean }) {
  if (!isNum(r.eCPM)) return <span className="muted">—</span>;
  const t = `$${r.eCPM.toFixed(2)}`;
  if (!isNum(r.floor) || r.floor <= 0) return <span>{t}</span>;
  if (r.band === "above") return <span className="txt-green">{t}</span>;
  return (<><span className={r.band === "below" ? "pill pill-red" : "pill pill-amber"}>{t}</span>
    {gap && <div className={`gap ${r.band === "below" ? "crit" : "warn"}`}>${(r.floor - r.eCPM).toFixed(2)} below floor</div>}</>);
}
const shortSeller = (s: string | null) => { if (!s) return null; const w = s.split(/\s+/); return w.length >= 2 ? `${w[0][0]}. ${w[w.length - 1]}` : s; };
const band = (b: string | null) => (b === "red" ? "pill pill-red" : b === "amber" ? "pill pill-amber" : "");
const ivt = (v: number | null, b: string | null) => !isNum(v) ? "—" : b === "red" || b === "amber" ? `${v.toFixed(1)}%` : v === 0 ? "0%" : `${v.toFixed(2)}%`;

// ── filters popover ──
const LABELS: Record<string, string> = { deal_type: "Deal Type", ssp: "SSP", dsp: "DSP", format: "Format", source: "Deal Source", team: "Team" };
function PmpFilterBar({ f, opts, applied, onChange }: { f: PmpFilters; opts: PmpResponse["options"]; applied: string[]; onChange: (p: PmpFilters) => void }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => { const h = (e: MouseEvent) => { if (open && ref.current && !ref.current.contains(e.target as Node)) setOpen(false); };
    document.addEventListener("mousedown", h); return () => document.removeEventListener("mousedown", h); }, [open]);
  const val = (k: typeof PMP_KEYS[number]) => (k === "deal_type" ? f.deal_type ?? applied : f[k]);
  const active = PMP_KEYS.filter((k) => val(k).length);
  return (
    <div className="filterbar" ref={ref}>
      <button type="button" className="fbtn" aria-expanded={open} onClick={() => setOpen(!open)}>⚙ Filters{active.length ? ` · ${active.length}` : ""}</button>
      {active.map((k) => { const v = val(k); return (
        <button key={k} type="button" className="chip-x" onClick={() => onChange({ ...f, [k]: [], page: 0 })}>
          {LABELS[k]}: {v.length === 1 ? v[0] : `${v[0]} +${v.length - 1}`} ✕</button>); })}
      {open && (
        <div className="popover" role="dialog" aria-label="PMP filters">
          {PMP_KEYS.map((k) => (
            <fieldset key={k} className="ms"><legend>{LABELS[k]}</legend><div className="ms-opts">
              {(k === "ssp" ? opts.ssp : k === "deal_type" ? opts.deal_type : opts[k]).map((o) => {
                const cur = val(k); const on = cur.includes(o);
                return <label key={o} className={on ? "on" : ""}><input type="checkbox" checked={on}
                  onChange={() => onChange({ ...f, [k]: on ? cur.filter((x) => x !== o) : [...cur, o], page: 0 })} />{o}</label>;
              })}</div></fieldset>))}
          <label className="toggle"><input type="checkbox" checked={f.low_rev} onChange={(e) => onChange({ ...f, low_rev: e.target.checked, page: 0 })} /> Show deals under $100/day</label>
          {active.length > 0 && <button type="button" className="clear" onClick={() => onChange({ deal_type: [], ssp: [], dsp: [], format: [], source: [], team: [], low_rev: f.low_rev, page: 0 })}>Clear all filters</button>}
        </div>)}
    </div>
  );
}

// ── drawer ──
function Trend({ label, values, dates, isMoney }: { label: string; values: number[] | null; dates: string[] | null; isMoney?: boolean }) {
  if (!values || values.reduce((a, b) => a + b, 0) <= 0) return null;
  const tot = values.reduce((a, b) => a + b, 0), last = values[values.length - 1];
  const f = (v: number) => (isMoney ? "$" : "") + (v >= 1e6 ? `${(v / 1e6).toFixed(1)}M` : v >= 1e3 ? `${(v / 1e3).toFixed(1)}K` : v.toLocaleString("en-US", { maximumFractionDigits: 0 }));
  return (<div className="chart"><div className="chart-h">{label} <span>{f(tot)} total · {f(last)}/day latest</span></div>
    <Spark values={values} w={1000} h={112} />
    {dates && <div className="chart-dates">{dates.map((d) => <span key={d}>{new Date(d + "T12:00:00").toLocaleDateString("en-US", { weekday: "short", day: "numeric" })}</span>)}</div>}</div>);
}
function PmpDrawer({ r }: { r: PmpRow }) {
  const [d, setD] = useState<Record<string, { values: number[] | null; dates: string[] | null }> | null>(null);
  useEffect(() => { fetch(`/api/pmp/deal?ssp=${encodeURIComponent(r.SSP)}&deal=${encodeURIComponent(r.Deal)}`).then((x) => x.json()).then(setD).catch(() => setD({})); }, [r.SSP, r.Deal]);
  const e = r.eCPM, fl = r.floor;
  const banner = isNum(e) && isNum(fl) && fl > 0 ? (e < fl
    ? ["sev-amber", "⚠ eCPM below floor", `$${e.toFixed(2)} clearing vs $${fl.toFixed(2)} ${r["Deal Type"] ?? ""} floor — ${((1 - e / fl) * 100).toFixed(0)}% below committed rate.`]
    : e >= 2 * fl ? ["sev-ok", "✓ Strong yield", `$${e.toFixed(2)} clearing — ${((e / fl - 1) * 100).toFixed(0)}% above the $${fl.toFixed(2)} ${r["Deal Type"] ?? ""} floor.`] : null) : null;
  const bids = [r["Win Rate %"], r["Total Requests"], r["Bid Responses"]].some(isNum);
  return (
    <div className="drawer">
      <div className="li-full">{r.Deal}</div>
      {banner && <div className={`banner ${banner[0]}`}><b>{banner[1]}</b><div>{banner[2]}</div></div>}
      {d && <div className="charts">
        <Trend label="7-day revenue" values={d.revenue?.values ?? null} dates={d.revenue?.dates ?? null} isMoney />
        <div className="pmp-pair">
          <Trend label="7-day total requests" values={d.total_requests?.values ?? null} dates={d.revenue?.dates ?? null} />
          <Trend label="7-day bid responses" values={d.bid_responses?.values ?? null} dates={d.revenue?.dates ?? null} />
        </div></div>}
      {bids && <div className="li-hero">
        <div><span>Win rate</span><b>{isNum(r["Win Rate %"]) ? `${r["Win Rate %"].toFixed(1)}%` : "—"}</b></div>
        <div><span>Total requests</span><b>{cnt(r["Total Requests"])}</b></div>
        <div><span>Bid responses</span><b>{cnt(r["Bid Responses"])}</b></div>
        {isNum(r["Total Requests"]) && r["Total Requests"] > 0 && isNum(r["Bid Responses"]) &&
          <div><span>Response rate</span><b>{(r["Bid Responses"] / r["Total Requests"] * 100).toFixed(1)}%</b></div>}
      </div>}
      <dl className="li-grid li-card">
        {([["SSP", r.SSP], ["Deal type", r["Deal Type"]], ["DSP", r.DSP], ["Format", r.Format], ["Seller", r.Seller],
          ["Deal source", r["Deal Source"]], ["Team", r.Team], ["Configured floor", isNum(fl) ? `$${fl.toFixed(2)}` : null]] as [string, string | null][])
          .map(([k, v]) => <div key={k}><dt>{k}</dt><dd>{v || "—"}</dd></div>)}
      </dl>
    </div>
  );
}

/** <details> whose body only mounts once opened (no drawer fetches for closed rows). */
function LazyDetails({ className, body, children }: { className?: string; body: () => React.ReactNode; children: React.ReactNode }) {
  const [open, setOpen] = useState(false);
  return <details className={className} onToggle={(e) => setOpen((e.currentTarget as HTMLDetailsElement).open)}>{children}{open && body()}</details>;
}

// ── signals accordion ──
function Signals({ s, rows }: { s: Sig; rows: PmpRow[] }) {
  const byDeal = new Map(rows.map((r) => [r.Deal, r]));
  const groups = new Map<string, Sig["no_delivery"]>();
  s.no_delivery.forEach((x) => groups.set(x.seller, [...(groups.get(x.seller) || []), x]));
  const sellers = [...groups.entries()].sort((a, b) => b[1].length - a[1].length || a[0].localeCompare(b[0]));
  const nSig = [s.momentum.length, s.no_delivery.length, s.stale.length].filter(Boolean).length;
  if (!nSig) return null;
  const two = (name: string) => { const [a, b] = name.split(" — "); return <span className="sp-name"><b>{a}</b>{b && <span> — {b}</span>}</span>; };
  return (
    <details className="signals" open>
      <summary><b>PMP signals</b> <span className="muted">{nSig} signal{nSig > 1 ? "s" : ""}</span></summary>
      {s.momentum.length > 0 && <details className="sig sev-info"><summary><span className="sig-n">{s.momentum_counts[0] + s.momentum_counts[1]}</span> Spend momentum <small>{s.momentum_counts[0]} gaining · {s.momentum_counts[1]} losing</small></summary>
        {s.momentum.map((m) => { const r = byDeal.get(m.deal); const cls = m.delta > 0 ? "up" : m.delta < -0.5 ? "down" : "flat"; return (
          <LazyDetails key={m.deal} className="sp-row" body={() => r ? <PmpDrawer r={r} /> : <div className="drawer muted">No recent delivery — nothing to chart.</div>}><summary>{two(m.name)}<span className="sp-flow">${Math.round(m.prior).toLocaleString("en-US")} → ${Math.round(m.recent).toLocaleString("en-US")}</span>
            <span className={`dlt ${cls}`}>{m.delta > 0 ? "+" : "−"}${Math.abs(Math.round(m.delta)).toLocaleString("en-US")}{isNum(m.pct) ? ` (${m.pct > 0 ? "+" : ""}${m.pct.toFixed(0)}%)` : ""}</span></summary>
          </LazyDetails>); })}
      </details>}
      {s.no_delivery.length > 0 && <details className="sig sev-red"><summary><span className="sig-n">{s.no_delivery.length}</span> No delivery <small>{s.no_delivery.filter((x) => x.status.toUpperCase() === "ACTIVE").length} active</small></summary>
        {sellers.map(([seller, xs]) => (<details key={seller} className="nd-sg"><summary><span className="nd-av">{seller.split(/\s+/).length > 1 ? seller.split(/\s+/)[0][0] + seller.split(/\s+/).slice(-1)[0][0] : seller.slice(0, 2)}</span>
          <b>{seller}</b> <small>{xs.length} · worst {Math.max(...xs.map((x) => x.idle))}d</small></summary>
          {[...xs].sort((a, b) => b.idle - a.idle).map((x) => (<div key={x.deal} className={`nd-row band-${x.band}`}>
            <div>{two(x.name)}<small> {x.status.toUpperCase() === "ACTIVE" ? "Enabled" : x.status.toUpperCase() === "PENDING" ? "Pending" : x.status} · <span className={`idle-${x.band}`}>{x.idle}d no spend</span></small></div>
            <div><DtPill t={x.type} /> <small>{isNum(x.floor) ? `$${x.floor.toFixed(2)} floor` : "no floor"}</small></div></div>))}
        </details>))}</details>}
      {s.stale.length > 0 && <details className="sig sev-amber"><summary><span className="sig-n">{s.stale.length}</span> Stale deals <small>no bids 90+ days</small></summary>
        {s.stale.map((x) => (<div key={`${x.ssp}-${x.deal}`} className="nd-row"><div>{two(x.name)}<small> {x.ssp} · last bid {x.last_bid || "never"} · <span className={`idle-${x.band}`}>{x.idle}d idle</span></small></div></div>))}
      </details>}
    </details>
  );
}

export const PMP_PAGE = 25;

export function PmpSection({ data, f, onChange }: { data: PmpResponse; f: PmpFilters; onChange: (p: PmpFilters) => void }) {
  const [open, setOpen] = useState<string | null>(null);
  const k = data.kpis;
  const pages = Math.max(1, Math.ceil(data.rows.length / PMP_PAGE));
  const cur = Math.min(Math.max(f.page, 0), pages - 1);
  const slice = data.rows.slice(cur * PMP_PAGE, cur * PMP_PAGE + PMP_PAGE);
  const shown = data.rows.length;
  const pager = (top: boolean) => pages > 1 && (<div className="pager">
    <button type="button" disabled={cur === 0} onClick={() => onChange({ ...f, page: cur - 1 })} aria-label="Previous page">‹</button>
    <div><b>Page {cur + 1} of {pages}</b>{top && data.hidden > 0 && <small>{shown} of {data.count} deals shown</small>}</div>
    <button type="button" disabled={cur >= pages - 1} onClick={() => onChange({ ...f, page: cur + 1 })} aria-label="Next page">›</button></div>);
  const mix = Object.entries(k.mix).map(([c, n]) => `${c} ${n}`).join(" · ");
  return (
    <section className="pmp">
      <div className="eyebrow">Programmatic</div>
      <h2>PMP deals</h2>
      <PmpFilterBar f={f} opts={data.options} applied={data.applied_deal_type} onChange={onChange} />
      {!data.has_data ? <div className="empty">No PMP deal data found. Run a data refresh to populate.</div> : <>
        {data.banner && <div className="banner sev-amber"><b>⚠ {data.banner.n} {data.banner.code} deal{data.banner.n > 1 ? "s" : ""} below floor eCPM</b>
          <div>Worst: {data.banner.name} · ${data.banner.ecpm.toFixed(2)} vs ${data.banner.floor.toFixed(2)} floor{data.banner.gap > 0 && isNum(data.banner.impressions) ? ` — leaving ~$${data.banner.gap.toFixed(2)} CPM on the table across ${cnt(data.banner.impressions)} imps` : ""}</div></div>}
        <div className="kpi-row kpi-row--pmp">
          <div className="tile"><div className="tile-label">Revenue</div><div className="tile-value">{money(k.revenue)}</div>{k.direct_rev ? <div className="tile-sub">vs ${(k.direct_rev / 1000).toLocaleString("en-US", { maximumFractionDigits: 1, minimumFractionDigits: 1 })}K direct</div> : null}</div>
          <div className="tile"><div className="tile-label">Paid impressions</div><div className="tile-value">{cnt(k.impressions)}</div>{k.count > 0 && <div className="tile-sub">across {k.count.toLocaleString("en-US")} active deals</div>}</div>
          <div className="tile tile--lead"><div className="tile-label">Avg eCPM · yield</div><div className="tile-value">{isNum(k.ecpm) ? `$${k.ecpm.toFixed(2)}` : "—"}</div>
            <div className="tile-sub">{[isNum(k.direct_ecpm) ? `vs $${k.direct_ecpm.toFixed(2)} direct` : null, k.below_floor ? `${k.below_floor} below floor` : null].filter(Boolean).join(" · ")}</div></div>
          <div className="tile"><div className="tile-label">Active deals</div><div className="tile-value">{k.count.toLocaleString("en-US")}</div><div className="tile-sub">{mix}</div></div>
        </div>
        <Signals s={data.signals} rows={data.rows} />
        <h3 className="pmp-title">PMP deals <small>· {data.hidden ? `${shown} of ${data.count} shown · ${data.hidden} under $100/day hidden` : `${data.count} active`} · sorted by revenue{pages > 1 ? ` · page ${cur + 1}/${pages}` : ""}</small></h3>
        <div className="legend"><span className="pill-dt pill-dt-pg">PG</span> Programmatic guaranteed <span className="pill-dt pill-dt-pd">PD</span> Preferred deal <span className="pill-dt pill-dt-pa">PA</span> Private auction</div>
        {pager(true)}
        <div className="tbl tbl-pmp" role="table">
          <div className="tr th" role="row">{["Deal", "Type", "DSP", "SSP", "Format", "Revenue", "Impressions", "eCPM", "Attention", "SIVT", "GIVT", "Seller"].map((h) => <div key={h} role="columnheader">{h}</div>)}</div>
          {slice.map((r) => { const id = `${r.SSP}|${r.Deal}|${r["Deal Type"]}|${r.DSP}|${r.Format}|${r.Seller}`; const isOpen = open === id; return (
            <div key={id} className={"rowwrap" + (isOpen ? " open" : "")}>
              <div className="tr" role="row" tabIndex={0} aria-expanded={isOpen} onClick={() => setOpen(isOpen ? null : id)}
                onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); setOpen(isOpen ? null : id); } }}>
                <div className="c-name"><span className="chev">›</span><div><div className="li-name">{r.name}</div>{r.sub && <div className="li-sub">{r.sub}</div>}</div></div>
                <div><DtPill t={r["Deal Type"]} /></div><div>{r.DSP || "—"}</div><div>{r.SSP || "—"}</div><div>{r.Format || "—"}</div>
                <div className="num"><span className={isNum(r.Revenue) && r.Revenue > 10000 ? "bold-rev" : ""}>{isNum(r.Revenue) ? `$${Math.round(r.Revenue).toLocaleString("en-US")}` : "$0"}</span></div>
                <div className="num">{cnt(r["Paid Impressions"])}</div>
                <div className="num"><Ecpm r={r} /></div>
                <div className="num"><span className={band(r.attention_band)}>{isNum(r.attention) ? r.attention.toFixed(0) : "—"}</span></div>
                <div className="num"><span className={band(r.sivt_band)}>{ivt(r.sivt, r.sivt_band)}</span></div>
                <div className="num"><span className={band(r.givt_band)}>{ivt(r.givt, r.givt_band)}</span></div>
                <div className="seller">{shortSeller(r.Seller) || <span className="seller-prog">—</span>}</div>
                <div className="mcard">
                  <div className="m-name">{r.name}<div className="li-sub">{r.DSP || "—"} · {r.SSP || "—"} · {r.Format || "—"}</div>
                    {r.spark && r.spark.reduce((a, b) => a + b, 0) > 0 && <><Spark values={r.spark} /><span className="m-cap">revenue 7d</span></>}</div>
                  <div className="m-right"><DtPill t={r["Deal Type"]} /><div>{isNum(r.Revenue) ? `$${Math.round(r.Revenue).toLocaleString("en-US")}` : "$0"}</div>
                    <div><Ecpm r={r} gap={false} /> eCPM</div><div className="muted">{cnt(r["Paid Impressions"])} impr</div></div>
                </div>
              </div>
              {isOpen && <PmpDrawer r={r} />}
            </div>); })}
        </div>
        {pager(false)}
      </>}
    </section>
  );
}
