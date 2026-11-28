import React, { useCallback, useEffect, useState } from "react";
import { filtersFromUrl, filtersToQuery, getCampaigns, type CampaignsResponse, type Filters } from "./api";
import { DirectTable, PAGE_SIZE } from "./components/DirectTable";
import { FilterBar } from "./components/FilterBar";
import { Flights } from "./components/Flights";
import { KpiStrip } from "./components/KpiStrip";
import { TRIAGE_LABEL, Triage } from "./components/Triage";
import { ago } from "./format";
import { TabView } from "./components/TabView";
import { Tools } from "./components/Tools";
import { Config } from "./components/Config";
import { PmpSection, pmpFromUrl, pmpToQuery, type PmpFilters, type PmpResponse } from "./components/Pmp";

// Views not ported yet open the current (Streamlit) dashboard.
const OLD = "https://adops.azurewebsites.net";
const PORTED = new Set(["campaigns", "site", "dsp", "magnite", "pubmatic", "opensincera", "tools", "configure"]);
const TITLES: Record<string, string> = { campaigns: "Overall performance", site: "By site / size", dsp: "By DSP",
  magnite: "Magnite deals", pubmatic: "Pubmatic deals", opensincera: "OpenSincera", tools: "Tools", configure: "Configure" };
const TABS: [string, string][] = [
  ["campaigns", "Campaigns"], ["site", "By site / size"], ["dsp", "By DSP"], ["magnite", "Magnite deals"],
  ["pubmatic", "Pubmatic deals"], ["opensincera", "OpenSincera"], ["tools", "Tools"], ["configure", "⚙ Configure"],
];

function Shell({ view, children }: { view: string; children: React.ReactNode }) {
  return (
    <div className="app">
      <header className="mast">
        <div className="eyebrow red">Yield &amp; pacing</div>
        <h1>{TITLES[view] ?? "Overall performance"}</h1>
        <div className="clock">{new Date().toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit", timeZone: "America/New_York" })} ET</div>
      </header>
      <nav className="tabs">
        {TABS.map(([k, l]) => (
          <a key={k} className={"tab" + (k === view ? " on" : "")} href={PORTED.has(k) ? (k === "campaigns" ? "?" : `?view=${k}`) : `${OLD}/?view=${k}`}>{l}</a>))}
      </nav>
      {children}
    </div>
  );
}

export default function App() {
  const view = new URLSearchParams(window.location.search).get("view") || "campaigns";
  if (view === "tools") return <Shell view="tools"><Tools /></Shell>;
  if (view === "configure") return <Shell view="configure"><Config /></Shell>;
  if (view !== "campaigns" && PORTED.has(view)) return <Shell view={view}><TabView name={view} /></Shell>;
  return <Shell view="campaigns"><Campaigns /></Shell>;
}

function Campaigns() {
  const [f, setF] = useState<Filters>(filtersFromUrl);
  const [data, setData] = useState<CampaignsResponse | null>(null);
  const [err, setErr] = useState("");
  const [loading, setLoading] = useState(true);
  const [pf, setPf] = useState<PmpFilters>(() => pmpFromUrl(new URLSearchParams(window.location.search)));
  const [pmp, setPmp] = useState<PmpResponse | null>(null);

  const writeUrl = useCallback((d: Filters, p: PmpFilters) => {
    const q = new URLSearchParams(filtersToQuery(d));
    pmpToQuery(p, q);
    const s = q.toString();
    window.history.replaceState(null, "", s ? `?${s}` : window.location.pathname);
  }, []);
  const update = useCallback((next: Filters) => { setF(next); writeUrl(next, pf); }, [pf, writeUrl]);
  const updatePmp = useCallback((next: PmpFilters) => { setPf(next); writeUrl(f, next); }, [f, writeUrl]);

  useEffect(() => {
    let live = true;
    const q = new URLSearchParams();
    if (f.seller !== "All") q.set("seller", f.seller);
    f.manager.forEach((m) => q.append("manager", m));
    f.advertiser.forEach((m) => q.append("advertiser", m));
    if (f.status !== null) { if (!f.status.length) q.append("status", ""); f.status.forEach((s) => q.append("status", s)); }
    pmpToQuery(pf, q, true);
    fetch(`/api/pmp?${q}`).then((r) => r.json()).then((d) => live && setPmp(d)).catch(() => {});
    return () => { live = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [f.seller, f.manager.join("|"), f.advertiser.join("|"), (f.status ?? ["<d>"]).join("|"),
      (pf.deal_type ?? ["<d>"]).join("|"), pf.ssp.join("|"), pf.dsp.join("|"), pf.format.join("|"), pf.source.join("|"), pf.team.join("|"), pf.low_rev]);

  useEffect(() => {
    let live = true;
    setLoading(true);
    getCampaigns(f).then((d) => { if (live) { setData(d); setErr(""); } })
      .catch((e) => live && setErr(String(e))).finally(() => live && setLoading(false));
    return () => { live = false; };
    // the page number never changes the data
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [f.seller, f.triage, f.advertiser.join("|"), f.format.join("|"), f.team.join("|"), f.manager.join("|"), (f.status ?? ["<default>"]).join("|")]);

  const rows = data?.rows ?? [];
  const pages = Math.max(1, Math.ceil(rows.length / PAGE_SIZE));
  return (
    <>
      {err && <div className="banner sev-red">Couldn't load campaigns: {err}</div>}
      {!data && !err && <div className="loading">Loading…</div>}
      {data && (
        <main className={loading ? "busy" : ""}>
          <div className="toolbar">
            <FilterBar f={f} options={data.options} appliedStatus={data.applied_status} onChange={update} />
            <span className="fresh">Updated {ago(data.pulled_at)} · {data.total.toLocaleString("en-US")} line items</span>
          </div>
          <Triage counts={data.triage} total={data.total} active={f.triage} onPick={(t) => update({ ...f, triage: t, page: 0 })} />
          <KpiStrip kpis={data.kpis} />
          <Flights flights={data.flights} />
          <section className="direct">
            <div className="eyebrow">All direct campaigns</div>
            <h2>Direct campaigns <small>
              · {f.triage ? `${TRIAGE_LABEL[f.triage]} · ${rows.length} of ${data.total}` : rows.length} line item{rows.length === 1 ? "" : "s"} · sorted A–Z
              {pages > 1 ? ` · page ${Math.min(f.page, pages - 1) + 1}/${pages}` : ""}</small></h2>
            <div className="legend"><span className="lg crit" />under <span className="lg warn" />off-target <span className="lg ok" />healthy <span>— = N/A</span></div>
            {rows.length ? <DirectTable rows={rows} page={f.page} onPage={(p) => update({ ...f, page: p })} target={data.pacing_target} networkId={data.gam_network_id} />
              : <div className="empty">No campaigns found for the selected filters.</div>}
          </section>
          {pmp && <PmpSection data={pmp} f={pf} onChange={updatePmp} />}
        </main>
      )}
    </>
  );
}
