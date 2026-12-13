import { useEffect, useState, type FormEvent } from "react";
import { useSearchParams } from "react-router-dom";
import { api, download, qs } from "../api";
import { SEVERITIES, dt, toLocalInput } from "../fmt";
import { useLive } from "../live";
import { BarChart } from "../components/charts";
import { Empty, ErrorBox, Field, SeverityTag, useData } from "../components/ui";
import type { Device, LocalLogResult, LogRow, Site } from "../types";

const RANGES: [string, number][] = [["15m", 0.25], ["1h", 1], ["6h", 6], ["24h", 24], ["7d", 168]];
const PAGE = 100;

export default function Logs() {
  const [params] = useSearchParams();
  const [form, setForm] = useState({
    range: 24, from: "", to: "", ip: "", q: "", site_id: "", device_id: params.get("device_id") || "", max_severity: "",
  });
  const [applied, setApplied] = useState(form);
  // live search on a local-only site's collector (raw logs never reach central storage)
  const [remote, setRemote] = useState(false);
  const [remoteApplied, setRemoteApplied] = useState(false);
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
  const EMPTY = Promise.resolve({ total: 0, items: [] as never[] });
  const result = useData(() => remoteApplied ? EMPTY : api<{ total: number; items: LogRow[] }>(`/api/logs${qs({ ...filterParams(applied), limit: PAGE, offset })}`), [applied, offset, stamp, remoteApplied]);
  const hist = useData(() => remoteApplied ? EMPTY : api<{ items: { t: string; total: number; errors: number }[] }>(`/api/logs/histogram${qs(filterParams(applied))}`), [applied, stamp, remoteApplied]);
  const siteById = (id: string) => (sites.data || []).find((s) => String(s.id) === id);
  const localOnlySites = (sites.data || []).filter((s) => !s.effective_upload_logs);
  const chooseSite = (site_id: string) => {
    setForm({ ...form, site_id, device_id: "" });
    setRemote(!!site_id && siteById(site_id)?.effective_upload_logs === false); // local-only site: default to the collector
  };

  useEffect(() => {
    if (!tail || remoteApplied) return;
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
    setRemoteApplied(remote && !!form.site_id);
    setStamp((s) => s + 1);
  };
  const set = (k: keyof typeof form) => (e: any) => setForm({ ...form, [k]: e.target.value });
  const total = result.data?.total ?? 0;
  const deviceOptions = (devices.data || []).filter((d) => !form.site_id || String(d.site_id) === form.site_id);

  return (
    <>
      {localOnlySites.length > 0 && (
        <p className="note" style={{ marginBottom: 12 }}>
          <b>Local-only sites:</b> {localOnlySites.map((s) => `${s.tenant_name} / ${s.name}`).join(", ")} —
          raw logs stay on the site collector and are not stored centrally. Choose the site below to search its collector live
          (results are shown here only and discarded afterwards). Keyword alerts from those sites still arrive under <i>Alerts</i>.
        </p>
      )}
      <div className="page-head">
        <div><h1>Log search</h1><p>Syslog from all collectors · filter by time, source IP, device, severity and keywords</p></div>
        <div className="toolbar">
          {!remoteApplied && <label className="field check"><input type="checkbox" checked={tail} onChange={(e) => setTail(e.target.checked)} /> Auto-refresh</label>}
          {!remoteApplied && <button className="secondary" onClick={() => download(`/api/logs/export.csv${qs(filterParams(applied))}`, "netwatch-logs.csv").catch(alert)}>Export CSV</button>}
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
          <Field label="Site"><select value={form.site_id} onChange={(e) => chooseSite(e.target.value)}>
            <option value="">All</option>{(sites.data || []).map((s) => <option key={s.id} value={s.id}>{s.tenant_name} / {s.name}{s.effective_upload_logs ? "" : " (local-only)"}</option>)}
          </select></Field>
          <Field label="Device"><select value={form.device_id} onChange={set("device_id")}>
            <option value="">All</option>{deviceOptions.map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
          </select></Field>
          <Field label="Severity"><select value={form.max_severity} onChange={set("max_severity")}>
            <option value="">Any</option>{SEVERITIES.map((s, i) => <option key={s} value={i}>{s} or worse</option>)}
          </select></Field>
          <button>Search</button>
        </div>
        {form.site_id && (
          <label className="field check" style={{ marginTop: 8 }}
            title="Ask the site's collector to search the logs it keeps locally. Results travel over the collector's mTLS link and are not stored centrally.">
            <input type="checkbox" checked={remote} onChange={(e) => setRemote(e.target.checked)} />
            Search on collector (Local-only){siteById(form.site_id)?.effective_upload_logs === false ? "" : " — this site uploads logs; the collector only has rows from local-only periods"}
          </label>
        )}
      </form>

      {remoteApplied && <RemoteLogs siteId={Number(applied.site_id)} filters={{
        ...remoteFilters(applied),
        ip: applied.ip || (devices.data || []).find((d) => String(d.id) === applied.device_id)?.ip || "",
      }} stamp={stamp} />}

      {!remoteApplied && <>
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
      </>}
    </>
  );
}

type FormState = { range: number; from: string; to: string; ip: string; q: string; site_id: string; device_id: string; max_severity: string };

function remoteFilters(f: FormState) {
  const custom = f.from || f.to;
  return {
    q: f.q, ip: f.ip,
    since_minutes: custom ? undefined : Math.round(f.range * 60),
    from: custom && f.from ? new Date(f.from).toISOString() : undefined,
    to: custom && f.to ? new Date(f.to).toISOString() : undefined,
    max_severity: f.max_severity === "" ? undefined : Number(f.max_severity),
    limit: 500,
  };
}

function csvCell(v: unknown) {
  const s = v == null ? "" : String(v);
  return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
}

/** Export rows already in the browser; nothing is requested from or stored on the server. */
function exportCsv(r: LocalLogResult) {
  const head = ["timestamp", "source_ip", "device", "hostname", "app_name", "severity", "message", "collector"];
  const lines = [head.join(","), ...r.items.map((l) => [l.ts, l.source_ip, l.device_name, l.hostname, l.app_name, l.severity_name, l.message, l.agent_name].map(csvCell).join(","))];
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([lines.join("\r\n") + "\r\n"], { type: "text/csv;charset=utf-8" }));
  a.download = `netwatch-local-${r.site_name}-${new Date().toISOString().slice(0, 19).replace(/:/g, "")}.csv`;
  a.click();
  URL.revokeObjectURL(a.href);
}

function RemoteLogs({ siteId, filters, stamp }: { siteId: number; filters: Record<string, unknown>; stamp: number }) {
  const [res, setRes] = useState<LocalLogResult | null>(null);
  const [err, setErr] = useState<unknown>(null);
  const [loading, setLoading] = useState(false);
  const key = JSON.stringify(filters);
  useEffect(() => {
    let live = true;
    setLoading(true);
    setErr(null);
    api<LocalLogResult>(`/api/sites/${siteId}/local-logs/query`, { body: filters })
      .then((r) => { if (live) setRes(r); })
      .catch((e) => { if (live) { setErr(e); setRes(null); } })
      .finally(() => { if (live) setLoading(false); });
    return () => { live = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [siteId, key, stamp]);

  return (
    <div className="card">
      <div className="card-head">
        <h2>
          {loading ? "Asking the collector…" : res ? `${res.count.toLocaleString()} log${res.count === 1 ? "" : "s"} from ${res.tenant_name} / ${res.site_name}` : "Collector search"}
          {" "}<span className="badge good" title="Rows were fetched from the site collector for this view only. Central does not store them.">⌂ Live from collector — not stored centrally</span>
        </h2>
        {res && res.items.length > 0 && <button className="secondary small" onClick={() => exportCsv(res)}>Export CSV</button>}
      </div>
      {loading && <p className="muted">Waiting for the site collector to search its local store (up to ~15 s)…</p>}
      {err != null && <ErrorBox error={err} />}
      {res && (
        <>
          <p className="muted" style={{ marginTop: 0 }}>
            {res.truncated ? `Newest ${res.count} of ${res.total_capped ? "more than " : ""}${res.total.toLocaleString()} matching rows — narrow the filters to see older ones. ` : ""}
            Answered in {(res.elapsed_ms / 1000).toFixed(1)} s by {res.agents.filter((a) => a.status === "ok").map((a) => `${a.name}${a.store_rows != null ? ` (${a.store_rows.toLocaleString()} rows kept${a.oldest ? ` since ${dt(a.oldest)}` : ""})` : ""}`).join(", ")}.
          </p>
          {res.errors.length > 0 && <div className="error">{res.errors.join("; ")}</div>}
          <div className="table-wrap"><table>
            <thead><tr><th>Time</th><th>Source</th><th>Collector</th><th>Sev</th><th>App</th><th>Message</th></tr></thead>
            <tbody>
              {res.items.map((l, i) => (
                <tr key={`${l.ts}-${i}`}>
                  <td className="nowrap mono">{dt(l.ts)}</td>
                  <td className="nowrap">{l.device_name || l.hostname || "unknown"}<div className="muted mono">{l.source_ip}</div></td>
                  <td className="nowrap">{l.agent_name}</td>
                  <td>{l.severity != null ? <SeverityTag sev={l.severity} name={l.severity_name} /> : null}</td>
                  <td className="nowrap muted">{l.app_name}</td>
                  <td className="msg">{l.message}</td>
                </tr>
              ))}
            </tbody>
          </table></div>
          {res.items.length === 0 && <Empty>No logs on the collector match these filters</Empty>}
        </>
      )}
    </div>
  );
}
