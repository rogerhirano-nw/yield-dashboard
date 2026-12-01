import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { ago, isNum } from "../format";

// Generic renderer for the SSP / reference tabs (next/api/tabs.py shape).
type Fmt = "" | "int" | "money" | "money2" | "pct1" | "num1" | "num2" | "num3" | "date" | "text" | "img";
interface Col { key: string; label: string; fmt: Fmt; help?: string }
interface Table { title?: string; columns: Col[]; rows: Record<string, unknown>[]; total: number; band?: string | null; hl?: string; note?: string; collapsed?: boolean }
interface Chart { title: string; kind: "line" | "hbar" | "bar"; points: [string, number][]; fmt: Fmt; highlight?: string[]; wide?: boolean; help?: string }
interface TabData {
  empty?: string; updated?: string | null; title?: string; note?: string; search?: string;
  date?: { min: string; max: string; start: string; end: string; preset: string; presets: string[] };
  filters: { key: string; label: string; options: string[]; selected: string[] }[];
  metrics: { label: string; value: number | string | null; fmt: Fmt; sub?: string; good?: boolean; help?: string }[];
  alerts: { sev: string; text: string; table?: Table }[];
  charts: Chart[]; tables: Table[]; side_tables?: Table[]; subtabs?: [string, string][]; sub?: string;
}

export function fmtVal(v: unknown, f: Fmt): string {
  if (v === null || v === undefined || (typeof v === "number" && !Number.isFinite(v))) return "—";
  if (typeof v !== "number") return f === "date" ? String(v).slice(0, 10) : String(v);
  switch (f) {
    case "int": return Math.round(v).toLocaleString("en-US");
    case "money": return v >= 1e6 ? `$${(v / 1e6).toFixed(1)}M` : v >= 1e3 ? `$${(v / 1e3).toFixed(1)}K` : `$${v.toFixed(0)}`;
    case "money2": return `$${v.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
    case "pct1": return `${v.toFixed(1)}%`;
    case "num1": return v.toFixed(1);
    case "num2": return v.toFixed(2);
    case "num3": return v.toFixed(3);
    default: return v.toLocaleString("en-US");
  }
}

// Hover text for acronyms / units: dotted underline + native tooltip.
function Help({ text, children }: { text?: string; children: ReactNode }) {
  return text ? <span className="has-help" title={text}>{children}</span> : <>{children}</>;
}

function ChartBox({ c }: { c: Chart }) {
  if (!c.points.length) return null;
  if (c.kind === "line") {
    const W = 1000, H = 200, P = 8;
    const vals = c.points.map((p) => p[1]);
    const hi = Math.max(...vals, 0) * 1.1 || 1;
    const x = (i: number) => P + (i / Math.max(vals.length - 1, 1)) * (W - 2 * P);
    const y = (v: number) => H - P - (v / hi) * (H - 2 * P);
    const d = vals.map((v, i) => `${i ? "L" : "M"}${x(i)} ${y(v)}`).join(" ");
    return (<div className={"chart" + (c.wide ? " wide" : "")}><div className="chart-h"><Help text={c.help}>{c.title}</Help> <span>max {fmtVal(Math.max(...vals), c.fmt)}</span></div>
      <svg viewBox={`0 0 ${W} ${H}`}><line x1={P} x2={W - P} y1={H - P} y2={H - P} stroke="var(--border)" />
        <path d={`${d} L${x(vals.length - 1)} ${H - P} L${x(0)} ${H - P} Z`} fill="var(--accent-info)" fillOpacity={0.08} />
        <path d={d} fill="none" stroke="var(--accent-info)" strokeWidth={2} vectorEffect="non-scaling-stroke" /></svg>
      <div className="chart-dates"><span>{c.points[0][0]}</span><span>{c.points[c.points.length - 1][0]}</span></div></div>);
  }
  const pts = c.kind === "hbar" ? [...c.points].reverse() : c.points;
  const max = Math.max(...pts.map((p) => p[1]), 0) || 1;
  const hl = new Set(c.highlight || []);
  return (<div className={"chart" + (c.wide ? " wide" : "")}><div className="chart-h"><Help text={c.help}>{c.title}</Help></div>
    <div className="bars">{pts.map(([k, v]) => (
      <div key={k} className={"bar-row" + (hl.has(k) ? " hl" : "")}><span className="bar-k" title={k}>{k}</span>
        <span className="bar-track"><span className="bar-fill" style={{ width: `${Math.max(0, v / max) * 100}%` }} /></span>
        <span className="bar-v">{fmtVal(v, c.fmt)}</span></div>))}</div></div>);
}

function DataTable({ t, csv }: { t: Table; csv?: string }) {
  const [sort, setSort] = useState<[string, number] | null>(null);
  const [page, setPage] = useState(0);
  const PER = 50;
  const rows = useMemo(() => {
    if (!sort) return t.rows;
    const [k, dir] = sort;
    return [...t.rows].sort((a, b) => {
      const x = a[k], y = b[k];
      if (x === y) return 0; if (x === null || x === undefined) return 1; if (y === null || y === undefined) return -1;
      return (typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y))) * dir;
    });
  }, [t.rows, sort]);
  useEffect(() => setPage(0), [t.rows, sort]);
  if (t.note && !t.rows.length) return <div className="banner sev-ok">{t.note}</div>;
  const pages = Math.max(1, Math.ceil(rows.length / PER));
  const slice = rows.slice(page * PER, page * PER + PER);
  const body = (
    <>
      {t.note && <p className="tv-note">{t.note}</p>}
      <div className="dt-wrap"><table className="dt">
        <thead><tr>{t.columns.map((c) => (
          <th key={c.key} className={["int", "money", "money2", "pct1", "num1", "num2", "num3"].includes(c.fmt) ? "r" : ""}
            onClick={() => setSort(sort && sort[0] === c.key ? [c.key, -sort[1]] : [c.key, -1])} aria-sort={sort?.[0] === c.key ? (sort[1] > 0 ? "ascending" : "descending") : "none"}>
            <Help text={c.help}>{c.label}</Help>{sort?.[0] === c.key ? (sort[1] > 0 ? " ▲" : " ▼") : ""}</th>))}</tr></thead>
        <tbody>{slice.map((r, i) => (<tr key={i} className={t.hl && r[t.hl] ? "row-hl" : undefined}>{t.columns.map((c) => {
          const band = t.band && c.key === "ecpm" ? (r[t.band] as string | null) : null;
          return (<td key={c.key} className={(["int", "money", "money2", "pct1", "num1", "num2", "num3"].includes(c.fmt) ? "r " : "") + (band === "below" ? "cell-crit" : band === "near" ? "cell-warn" : "")}>
            {c.fmt === "img" ? (r[c.key] ? <img src={String(r[c.key])} alt="" height={20} loading="lazy" /> : "") : fmtVal(r[c.key], c.fmt)}</td>);
        })}</tr>))}</tbody></table></div>
      <div className="dt-foot">
        <span>{t.total > t.rows.length ? `First ${t.rows.length.toLocaleString("en-US")} of ${t.total.toLocaleString("en-US")} rows` : `${t.total.toLocaleString("en-US")} rows`}
          {csv && <> · <a href={csv}>Download all as CSV</a></>}</span>
        {pages > 1 && <span className="mini-pager"><button type="button" disabled={page === 0} onClick={() => setPage(page - 1)}>‹</button> {page + 1}/{pages} <button type="button" disabled={page >= pages - 1} onClick={() => setPage(page + 1)}>›</button></span>}
      </div>
    </>);
  if (t.collapsed) return <details className="dt-box"><summary>{t.title}</summary>{body}</details>;
  return <div className="dt-box">{t.title && <h3>{t.title}</h3>}{body}</div>;
}

function Multi({ f, onChange }: { f: TabData["filters"][number]; onChange: (v: string[]) => void }) {
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState("");
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => { const h = (e: MouseEvent) => { if (open && ref.current && !ref.current.contains(e.target as Node)) setOpen(false); };
    document.addEventListener("mousedown", h); return () => document.removeEventListener("mousedown", h); }, [open]);
  const opts = f.options.filter((o) => o.toLowerCase().includes(q.toLowerCase()));
  return (
    <div className="filterbar" ref={ref}>
      <button type="button" className="fbtn" aria-expanded={open} onClick={() => setOpen(!open)}>{f.label}{f.selected.length ? ` · ${f.selected.length}` : ""} ▾</button>
      {open && <div className="popover">
        {f.options.length > 12 && <input className="pop-search" placeholder="Search…" value={q} onChange={(e) => setQ(e.target.value)} />}
        <div className="ms-opts">{opts.map((o) => { const on = f.selected.includes(o); return (
          <label key={o} className={on ? "on" : ""}><input type="checkbox" checked={on} onChange={() => onChange(on ? f.selected.filter((x) => x !== o) : [...f.selected, o])} />{o}</label>); })}</div>
        {f.selected.length > 0 && <button type="button" className="clear" onClick={() => onChange([])}>Clear</button>}
      </div>}
    </div>);
}

export function TabView({ name }: { name: string }) {
  const [params, setParams] = useState(() => {
    const q = new URLSearchParams(window.location.search); q.delete("view"); return q;
  });
  const [data, setData] = useState<TabData | null>(null);
  const [busy, setBusy] = useState(false);
  const [search, setSearch] = useState(params.get("q") || "");
  const qs = params.toString();
  useEffect(() => {
    const u = new URLSearchParams(qs); u.set("view", name);
    window.history.replaceState(null, "", `?${u}`);
    let live = true; setBusy(true);
    fetch(`/api/tab/${name}?${qs}`).then((r) => r.json()).then((d) => live && setData(d)).finally(() => live && setBusy(false));
    return () => { live = false; };
  }, [name, qs]);
  useEffect(() => { const t = setTimeout(() => set("q", search ? [search] : []), 300); return () => clearTimeout(t); }, [search]); // eslint-disable-line react-hooks/exhaustive-deps
  const set = (k: string, vals: string[]) => {
    const q = new URLSearchParams(params); q.delete(k); vals.forEach((v) => q.append(k, v));
    if (q.toString() !== params.toString()) setParams(q);
  };
  if (!data) return <div className="loading">Loading…</div>;
  if (data.empty) return <div className="empty">{data.empty}</div>;
  const csv = `/api/tab/${name}.csv?${qs}`;
  return (
    <main className={"tabview" + (busy ? " busy" : "")}>
      {data.subtabs && <nav className="subtabs">{data.subtabs.map(([k, l]) => (
        <button key={k} type="button" className={data.sub === k ? "on" : ""} onClick={() => {
          const q = new URLSearchParams(); q.set("sub", k);
          ["preset", "start", "end"].forEach((d) => params.getAll(d).forEach((x) => q.append(d, x)));  // keep the dates
          setSearch(""); setParams(q);
        }}>{l}</button>))}</nav>}
      <div className="toolbar">
        <div className="tb-left">
          {data.date && <label className="sel inline date-pill"><span>Date range</span>
            <select value={data.date.preset} onChange={(e) => set("preset", [e.target.value])}>{data.date.presets.map((p) => <option key={p}>{p}</option>)}</select></label>}
          {data.date?.preset === "Custom" && <>
            <input type="date" min={data.date.min} max={data.date.max} value={params.get("start") || data.date.start} onChange={(e) => set("start", [e.target.value])} />
            <input type="date" min={data.date.min} max={data.date.max} value={params.get("end") || data.date.end} onChange={(e) => set("end", [e.target.value])} /></>}
          {data.filters.map((f) => <Multi key={f.key} f={f} onChange={(v) => set(`f.${f.key}`, v)} />)}
          {data.search && <input className="search" type="search" placeholder={data.search} value={search} onChange={(e) => setSearch(e.target.value)} />}
        </div>
        <span className="fresh">{data.date ? `${data.date.start} → ${data.date.end} · ` : ""}Updated {ago(data.updated ?? null)}</span>
      </div>
      {data.title && <h2 className="tv-title">{data.title}</h2>}
      {data.metrics.length > 0 && <div className="kpi-row kpi-row--tab">{data.metrics.map((m) => (
        <div key={m.label} className="tile"><div className="tile-label"><Help text={m.help}>{m.label}</Help></div><div className="tile-value">{m.fmt === "text" ? (m.value ?? "—") : fmtVal(isNum(m.value) ? m.value : null, m.fmt)}</div>
          {m.sub && <div className={`tile-sub ${m.good === undefined ? "" : m.good ? "good" : "bad"}`}>{m.sub}</div>}</div>))}</div>}
      {data.note && <p className="tv-note">{data.note}</p>}
      {data.alerts.map((a, i) => (<div key={i} className={`banner sev-${a.sev}`}>{a.text}
        {a.table && <details className="alert-more"><summary>View deals</summary><DataTable t={a.table} /></details>}</div>))}
      {(data.charts.some((c) => !c.wide) || data.side_tables) && <div className="tv-charts">
        {data.charts.filter((c) => !c.wide).map((c) => <ChartBox key={c.title} c={c} />)}
        {data.side_tables?.map((t) => <div key={t.title} className="chart"><div className="chart-h">{t.title}</div><DataTable t={{ ...t, title: "" }} /></div>)}
      </div>}
      {data.charts.filter((c) => c.wide).map((c) => <ChartBox key={c.title} c={c} />)}
      {data.tables.map((t, i) => <DataTable key={t.title || i} t={t} csv={i === 0 && (!data.subtabs || name === "magnite") ? csv : undefined} />)}
    </main>
  );
}
