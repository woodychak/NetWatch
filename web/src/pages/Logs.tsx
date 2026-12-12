import { useEffect, useState, type FormEvent } from "react";
import { useSearchParams } from "react-router-dom";
import { api, download, qs } from "../api";
import { SEVERITIES, dt, toLocalInput } from "../fmt";
import { useLive } from "../live";
import { BarChart } from "../components/charts";
import { Empty, ErrorBox, Field, SeverityTag, useData } from "../components/ui";
import type { Device, LogRow, Site } from "../types";

const RANGES: [string, number][] = [["15m", 0.25], ["1h", 1], ["6h", 6], ["24h", 24], ["7d", 168]];
const PAGE = 100;

export default function Logs() {
  const [params] = useSearchParams();
  const [form, setForm] = useState({
    range: 24, from: "", to: "", ip: "", q: "", site_id: "", device_id: params.get("device_id") || "", max_severity: "",
  });
  const [applied, setApplied] = useState(form);
  const [offset, setOffset] = useState(0);
  const [tail, setTail] = useState(false);
  const sites = useData(() => api<Site[]>("/api/sites"));
  const devices = useData(() => api<Device[]>("/api/devices"));

  const filterParams = (f: typeof form) => {
    const custom = f.from || f.to;
    return {
      from: custom ? (f.from ? new Date(f.from).toISOString() : undefined) : new Date(Date.now() - f.range * 3600000).toISOString(),
      to: custom && f.to ? new Date(f.to).toISOString() : undefined,
      ip: f.ip, q: f.q, site_id: f.site_id, device_id: f.device_id, max_severity: f.max_severity,
    };
  };
  const [stamp, setStamp] = useState(0);
  const result = useData(() => api<{ total: number; items: LogRow[] }>(`/api/logs${qs({ ...filterParams(applied), limit: PAGE, offset })}`), [applied, offset, stamp]);
  const hist = useData(() => api<{ items: { t: string; total: number; errors: number }[] }>(`/api/logs/histogram${qs(filterParams(applied))}`), [applied, stamp]);

  useEffect(() => {
    if (!tail) return;
    const t = setInterval(() => setStamp((s) => s + 1), 5000);
    return () => clearInterval(t);
  }, [tail]);
  const [newCount, setNewCount] = useState(0);
  useLive("logs", (rows: LogRow[]) => { if (!tail) setNewCount((n) => n + rows.length); });

  const submit = (e?: FormEvent) => {
    e?.preventDefault();
    setOffset(0);
    setNewCount(0);
    setApplied({ ...form });
    setStamp((s) => s + 1);
  };
  const set = (k: keyof typeof form) => (e: any) => setForm({ ...form, [k]: e.target.value });
  const total = result.data?.total ?? 0;
  const deviceOptions = (devices.data || []).filter((d) => !form.site_id || String(d.site_id) === form.site_id);

  return (
    <>
      {(sites.data || []).some((s) => !s.effective_upload_logs) && (
        <p className="note" style={{ marginBottom: 12 }}>
          <b>Local-only sites:</b> {(sites.data || []).filter((s) => !s.effective_upload_logs).map((s) => `${s.tenant_name} / ${s.name}`).join(", ")} —
          raw logs stay on the site collector and are not searchable here. Keyword alerts from those sites still arrive under <i>Alerts</i>.
        </p>
      )}
      <div className="page-head">
        <div><h1>Log search</h1><p>Syslog from all collectors · filter by time, source IP, device, severity and keywords</p></div>
        <div className="toolbar">
          <label className="field check"><input type="checkbox" checked={tail} onChange={(e) => setTail(e.target.checked)} /> Auto-refresh</label>
          <button className="secondary" onClick={() => download(`/api/logs/export.csv${qs(filterParams(applied))}`, "netwatch-logs.csv").catch(alert)}>Export CSV</button>
        </div>
      </div>
      <form className="card" onSubmit={submit}>
        <div className="filters">
          <Field label="Range">
            <div className="toolbar">
              {RANGES.map(([l, h]) => (
                <button type="button" key={l} className={form.range === h && !form.from && !form.to ? "small" : "secondary small"}
                  onClick={() => { const f = { ...form, range: h, from: "", to: "" }; setForm(f); setApplied(f); setOffset(0); }}>{l}</button>
              ))}
            </div>
          </Field>
          <Field label="From"><input type="datetime-local" value={form.from} onChange={set("from")} max={toLocalInput(new Date())} /></Field>
          <Field label="To"><input type="datetime-local" value={form.to} onChange={set("to")} /></Field>
        </div>
        <div className="filters">
          <Field label="Keywords" hint="all words must match"><input value={form.q} onChange={set("q")} placeholder='e.g. "HA failover"' style={{ minWidth: 220 }} /></Field>
          <Field label="Source IP" hint="exact, prefix* or CIDR"><input value={form.ip} onChange={set("ip")} placeholder="10.89.0.0/24" /></Field>
          <Field label="Site"><select value={form.site_id} onChange={(e) => setForm({ ...form, site_id: e.target.value, device_id: "" })}>
            <option value="">All</option>{(sites.data || []).map((s) => <option key={s.id} value={s.id}>{s.tenant_name} / {s.name}</option>)}
          </select></Field>
          <Field label="Device"><select value={form.device_id} onChange={set("device_id")}>
            <option value="">All</option>{deviceOptions.map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
          </select></Field>
          <Field label="Severity"><select value={form.max_severity} onChange={set("max_severity")}>
            <option value="">Any</option>{SEVERITIES.map((s, i) => <option key={s} value={i}>{s} or worse</option>)}
          </select></Field>
          <button>Search</button>
        </div>
      </form>

      <div className="card">
        <div className="card-head">
          <h2>Volume</h2>
          <div className="legend"><span><i style={{ background: "var(--series-1)" }} />All logs</span><span><i style={{ background: "var(--series-2)" }} />err or worse</span></div>
        </div>
        <BarChart points={(hist.data?.items || []).map((p) => ({ t: p.t, v: p.total, hi: p.errors }))} unit="logs" label="Log volume over time" />
      </div>

      <div className="card">
        <div className="card-head">
          <h2>{total.toLocaleString()} matching logs</h2>
          {newCount > 0 && !tail && <button className="secondary small" onClick={submit}>{newCount} new — refresh</button>}
        </div>
        <ErrorBox error={result.error} />
        <div className="table-wrap"><table>
          <thead><tr><th>Time</th><th>Source</th><th>Site</th><th>Sev</th><th>App</th><th>Message</th></tr></thead>
          <tbody>
            {(result.data?.items || []).map((l, i) => (
              <tr key={`${l.ts}-${i}`}>
                <td className="nowrap mono">{dt(l.ts)}</td>
                <td className="nowrap">{l.device_name || l.hostname || "unknown"}<div className="muted mono">{l.source_ip}</div></td>
                <td className="nowrap">{l.site_name}</td>
                <td><SeverityTag sev={l.severity} name={l.severity_name} /></td>
                <td className="nowrap muted">{l.app_name}</td>
                <td className="msg">{l.message}</td>
              </tr>
            ))}
          </tbody>
        </table></div>
        {!result.loading && total === 0 && <Empty>No logs match these filters</Empty>}
        {total > PAGE && (
          <div className="actions">
            <span className="muted" style={{ alignSelf: "center" }}>{offset + 1}–{Math.min(offset + PAGE, total)} of {total.toLocaleString()}</span>
            <button className="secondary" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>Newer</button>
            <button className="secondary" disabled={offset + PAGE >= total} onClick={() => setOffset(offset + PAGE)}>Older</button>
          </div>
        )}
      </div>
    </>
  );
}
