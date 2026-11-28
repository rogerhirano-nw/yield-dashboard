import { useCallback, useEffect, useState } from "react";

// Configure — generic settings editor (next/api/config.py). Edits are kept
// locally until "Save changes"; only changed keys are sent.
type Kind = "map" | "list" | "json" | "bool" | "number" | "text";
interface Item { key: string; label: string; help: string; kind: Kind; value: unknown; saved: boolean }
interface Data { sections: { title: string; items: Item[] }[]; updated_at: string | null; history: string[] }

const send = (url: string, method: string, body?: unknown) =>
  fetch(url, { method, headers: { "Content-Type": "application/json", "X-Requested-With": "adops" }, body: body === undefined ? undefined : JSON.stringify(body) })
    .then(async (r) => { if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || `HTTP ${r.status}`); return r.json(); });

function MapEditor({ value, onChange }: { value: Record<string, unknown>; onChange: (v: Record<string, unknown>) => void }) {
  const [rows, setRows] = useState<[string, string][]>(() => Object.entries(value).map(([k, v]) => [k, v === null ? "" : String(v)]));
  const numeric = Object.values(value).every((v) => typeof v === "number");
  const push = (r: [string, string][]) => {
    setRows(r);
    onChange(Object.fromEntries(r.filter(([k]) => k.trim()).map(([k, v]) => [k.trim(), numeric && v !== "" && !isNaN(Number(v)) ? Number(v) : v])));
  };
  return (
    <div className="kv">
      {rows.map(([k, v], i) => (
        <div key={i} className="kv-row">
          <input value={k} onChange={(e) => { const n = [...rows]; n[i] = [e.target.value, v]; push(n); }} aria-label="Key" />
          <span>→</span>
          <input value={v} onChange={(e) => { const n = [...rows]; n[i] = [k, e.target.value]; push(n); }} aria-label="Value" />
          <button type="button" className="x" aria-label="Remove" onClick={() => push(rows.filter((_, j) => j !== i))}>✕</button>
        </div>))}
      <button type="button" className="fbtn" onClick={() => setRows([...rows, ["", ""]])}>+ Add</button>
    </div>
  );
}

function JsonEditor({ value, onChange }: { value: unknown; onChange: (v: unknown, ok: boolean) => void }) {
  const [txt, setTxt] = useState(() => JSON.stringify(value, null, 2));
  const [err, setErr] = useState("");
  return (<>
    <textarea className="json" spellCheck={false} value={txt} rows={Math.min(24, txt.split("\n").length + 1)}
      onChange={(e) => { setTxt(e.target.value); try { const v = JSON.parse(e.target.value); setErr(""); onChange(v, true); } catch (x) { setErr(String(x)); onChange(null, false); } }} />
    {err && <div className="gap crit">Not valid JSON — {err}</div>}
  </>);
}

function Field({ it, onChange }: { it: Item; onChange: (v: unknown, ok?: boolean) => void }) {
  switch (it.kind) {
    case "map": return <MapEditor value={it.value as Record<string, unknown>} onChange={onChange} />;
    case "list": return <textarea className="json" rows={Math.max(3, (it.value as unknown[]).length + 1)} defaultValue={(it.value as unknown[]).join("\n")}
      onChange={(e) => onChange(e.target.value.split("\n").map((s) => s.trim()).filter(Boolean))} aria-label="One per line" />;
    case "bool": return <input type="checkbox" defaultChecked={Boolean(it.value)} onChange={(e) => onChange(e.target.checked)} />;
    case "number": return <input className="num-in" type="number" step="any" defaultValue={String(it.value ?? "")} onChange={(e) => onChange(e.target.value === "" ? null : Number(e.target.value))} />;
    case "text": return <input className="txt-in" defaultValue={String(it.value ?? "")} onChange={(e) => onChange(e.target.value)} />;
    default: return <JsonEditor value={it.value} onChange={onChange} />;
  }
}

export function Config() {
  const [d, setD] = useState<Data | null>(null);
  const [changes, setChanges] = useState<Record<string, unknown>>({});
  const [bad, setBad] = useState<Set<string>>(new Set());
  const [msg, setMsg] = useState<[string, string] | null>(null);
  const [gen, setGen] = useState(0);
  const load = useCallback(() => { fetch("/api/settings").then((r) => r.json()).then((x) => { setD(x); setChanges({}); setBad(new Set()); setGen((g) => g + 1); }); }, []);
  useEffect(load, [load]);
  if (!d) return <div className="loading">Loading…</div>;
  const n = Object.keys(changes).length;
  const save = () => send("/api/settings", "PUT", changes).then((r) => { setMsg(["ok", `Saved ${r.saved.join(", ")}. Every view has re-prepared with the new settings.`]); load(); })
    .catch((e) => setMsg(["red", `Couldn't save: ${e.message}`]));
  return (
    <main className="tabview config">
      <p>Settings are shared with the old dashboard (Postgres <code>dashboard_settings</code>). Changes are kept here until you press <b>Save changes</b>; the previous version is kept as a backup.
        {d.updated_at && <> Last saved {new Date(d.updated_at).toLocaleString("en-US", { timeZone: "America/New_York" })} ET.</>}</p>
      <div className="savebar">
        <button type="button" className="btn-primary" disabled={!n || bad.size > 0} onClick={save}>Save changes{n ? ` (${n})` : ""}</button>
        {n > 0 && <button type="button" className="fbtn" onClick={load}>Discard</button>}
        <button type="button" className="fbtn" onClick={() => send("/api/reload", "POST").then((r) => setMsg(["ok", `Reloaded ${r.reloaded.length} table(s) from the database.`])).catch((e) => setMsg(["red", e.message]))}>Reload data now</button>
        {d.history.length > 0 && <select defaultValue="" onChange={(e) => { const k = e.target.value; if (k && confirm(`Restore settings saved before ${k.slice(10)}? The current version is kept as a backup.`))
          send(`/api/settings/restore/${k}`, "POST").then(() => { setMsg(["ok", "Restored."]); load(); }).catch((x) => setMsg(["red", x.message])); }}>
          <option value="">Restore a previous version…</option>{d.history.map((h) => <option key={h} value={h}>{h.slice(10).replace("T", " ")} UTC</option>)}</select>}
      </div>
      {msg && <div className={`banner sev-${msg[0]}`}>{msg[1]}</div>}
      {d.sections.map((s) => (
        <details key={`${s.title}-${gen}`} className="cfg-sec" open={s.title === "Direct campaigns"}>
          <summary>{s.title}</summary>
          {s.items.map((it) => (
            <div key={it.key} className={"cfg-item" + (it.key in changes ? " changed" : "")}>
              <div className="cfg-h"><b>{it.label}</b> <code>{it.key}</code>{!it.saved && <small className="muted"> · default</small>}
                {it.help && <div className="muted">{it.help}</div>}</div>
              <Field it={it} onChange={(v, ok = true) => {
                setBad((b) => { const n2 = new Set(b); if (ok) n2.delete(it.key); else n2.add(it.key); return n2; });
                if (ok) setChanges((c) => ({ ...c, [it.key]: v }));
              }} />
            </div>))}
        </details>))}
    </main>
  );
}
