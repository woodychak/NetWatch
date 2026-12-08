import { useState } from "react";
import { api } from "../api";
import { useAuth } from "../auth";
import { ago, daysUntil, dt, duration } from "../fmt";
import { useLive } from "../live";
import { LineChart } from "../components/charts";
import { Empty, ErrorBox, Field, Modal, Stat, StatusBadge, useData, useTick } from "../components/ui";
import type { Monitor, Site } from "../types";

function SslCell({ m }: { m: Monitor }) {
  if (!m.url.startsWith("https")) return <span className="muted">—</span>;
  const d = daysUntil(m.ssl_expires_at);
  if (d === null) return <span className="muted">pending</span>;
  const status = d < 0 ? "down" : d <= m.ssl_warn_days ? "warning" : "up";
  return <><StatusBadge status={status === "up" ? "up" : status === "warning" ? "warning" : "down"} title={m.ssl_issuer} /> {d < 0 ? "expired" : `${Math.floor(d)} days`}</>;
}

function downFor(m: Monitor) {
  return m.down_since ? duration((Date.now() - new Date(m.down_since).getTime()) / 1000) : "";
}

export default function Websites() {
  useTick(5000);
  const { isAdmin } = useAuth();
  const monitors = useData(() => api<Monitor[]>("/api/monitors"));
  const sites = useData(() => api<Site[]>("/api/sites"));
  const [detail, setDetail] = useState<number | null>(null);
  const [edit, setEdit] = useState<Partial<Monitor> | null>(null);
  useLive("website", (m: Monitor) => monitors.setData((prev) => prev && prev.map((x) => (x.id === m.id ? { ...x, ...m } : x))));

  const list = monitors.data || [];
  const down = list.filter((m) => m.status === "down" || m.status === "failing").length;
  const expiring = list.filter((m) => { const d = daysUntil(m.ssl_expires_at); return d !== null && d <= m.ssl_warn_days; }).length;
  const avgUp = list.filter((m) => m.uptime_24h != null);
  return (
    <>
      <div className="page-head">
        <div><h1>Websites</h1><p>HTTP/HTTPS availability, checked from each customer site's collector</p></div>
        {isAdmin && <button onClick={() => setEdit({ site_id: sites.data?.[0]?.id, interval_seconds: 60, timeout_seconds: 10, expected_status: 200, down_threshold_seconds: 300, ssl_warn_days: 14, verify_tls: true, enabled: true, url: "https://" })}>Add URL</button>}
      </div>
      <div className="stats">
        <Stat label="Monitored URLs" value={list.length} />
        <Stat label="Down now" value={down} tone={down ? "critical" : "good"} />
        <Stat label="Average uptime 24h" value={avgUp.length ? `${(avgUp.reduce((a, m) => a + (m.uptime_24h || 0), 0) / avgUp.length).toFixed(2)}%` : "—"} />
        <Stat label="Certificates expiring" value={expiring} tone={expiring ? "critical" : undefined} sub="within reminder window" />
      </div>
      <div className="card">
        <ErrorBox error={monitors.error} />
        <div className="table-wrap"><table>
          <thead><tr><th>Website</th><th>Status</th><th>Site</th><th>Response</th><th>Uptime 24h</th><th>Uptime 7d</th><th>SSL expiry</th><th>Last check</th></tr></thead>
          <tbody>
            {list.map((m) => (
              <tr key={m.id} className="click" onClick={() => setDetail(m.id)}>
                <td><b>{m.name}</b>{!m.enabled && <span className="chip"> paused</span>}<div className="muted mono">{m.url}</div></td>
                <td>
                  <StatusBadge status={m.status} title={m.last_error} />
                  {m.down_since && <div className="muted" style={{ fontSize: 12 }}>for {downFor(m)}{m.status === "failing" && ` · alerts after ${duration(m.down_threshold_seconds)}`}</div>}
                  {m.last_error && m.status !== "up" && <div className="muted" style={{ fontSize: 12, maxWidth: 240 }}>{m.last_error}</div>}
                </td>
                <td>{m.tenant_name}<div className="muted">{m.site_name}</div></td>
                <td className="nowrap">{m.last_response_ms != null && m.status === "up" ? `${Math.round(m.last_response_ms)} ms` : "—"}{m.avg_response_ms_24h != null && <div className="muted">avg {Math.round(m.avg_response_ms_24h)} ms</div>}</td>
                <td>{m.uptime_24h != null ? `${m.uptime_24h.toFixed(2)}%` : "—"}</td>
                <td>{m.uptime_7d != null ? `${m.uptime_7d.toFixed(2)}%` : "—"}</td>
                <td className="nowrap"><SslCell m={m} /></td>
                <td className="nowrap">{ago(m.last_check)}</td>
              </tr>
            ))}
          </tbody>
        </table></div>
        {!monitors.loading && list.length === 0 && <Empty>No URLs monitored yet</Empty>}
      </div>
      <p className="muted" style={{ fontSize: 12.5 }}>A URL shows <b>down · alert pending</b> while it is failing but has not yet been down for its threshold; the e-mail alert is sent only after the threshold, and a “recovered” e-mail with the downtime follows when it comes back.</p>
      {detail !== null && <MonitorDetail id={detail} onClose={() => setDetail(null)} onEdit={isAdmin ? (m) => { setDetail(null); setEdit(m); } : undefined} />}
      {edit && <MonitorForm m={edit} sites={sites.data || []} onClose={() => setEdit(null)} onSaved={() => { setEdit(null); monitors.reload(); }} />}
    </>
  );
}

interface History { bucket_seconds: number; points: { t: string; avg_ms: number | null; max_ms: number | null; ok: number; total: number }[]; recent: { ts: string; ok: boolean; status_code: number | null; response_ms: number; error: string }[] }

function MonitorDetail({ id, onClose, onEdit }: { id: number; onClose: () => void; onEdit?: (m: Monitor) => void }) {
  const [hours, setHours] = useState(24);
  const [table, setTable] = useState(false);
  const m = useData(() => api<Monitor>(`/api/monitors/${id}`), [id]);
  const h = useData(() => api<History>(`/api/monitors/${id}/history?hours=${hours}`), [id, hours]);
  useLive("website", (x: Monitor) => { if (x.id === id) { m.reload(); h.reload(); } });
  const mon = m.data;
  if (!mon) return null;
  const points = (h.data?.points || []).map((p) => ({ t: p.t, v: p.ok ? p.avg_ms : null, note: `${p.ok}/${p.total} checks OK` }));
  return (
    <Modal title={mon.name} onClose={onClose} wide>
      <div className="stats">
        <Stat label="Status" value={<StatusBadge status={mon.status} />} sub={mon.down_since ? `failing for ${downFor(mon)}` : mon.last_check ? `checked ${ago(mon.last_check)}` : ""} />
        <Stat label="Uptime 24h" value={mon.uptime_24h != null ? `${mon.uptime_24h.toFixed(2)}%` : "—"} />
        <Stat label="Uptime 7d" value={mon.uptime_7d != null ? `${mon.uptime_7d.toFixed(2)}%` : "—"} />
        <Stat label="SSL certificate" value={<SslCell m={mon} />} sub={mon.ssl_expires_at ? `expires ${dt(mon.ssl_expires_at)}` : undefined} />
      </div>
      <div className="card">
        <div className="card-head">
          <h2>Response time (ms)</h2>
          <div className="toolbar">
            {[1, 24, 168].map((x) => <button key={x} className={hours === x ? "small" : "secondary small"} onClick={() => setHours(x)}>{x === 168 ? "7d" : `${x}h`}</button>)}
            <button className="ghost small" onClick={() => setTable(!table)}>{table ? "Chart" : "Table"}</button>
          </div>
        </div>
        {table ? (
          <div className="table-wrap" style={{ maxHeight: 240, overflow: "auto" }}><table>
            <thead><tr><th>Time</th><th>Avg ms</th><th>Max ms</th><th>OK / checks</th></tr></thead>
            <tbody>{(h.data?.points || []).map((p) => <tr key={p.t}><td>{dt(p.t)}</td><td>{p.avg_ms ?? "—"}</td><td>{p.max_ms ?? "—"}</td><td>{p.ok}/{p.total}</td></tr>)}</tbody>
          </table></div>
        ) : <LineChart points={points} unit="ms" label={`${mon.name} response time`} bucketSeconds={h.data?.bucket_seconds} />}
        <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>Shaded columns are periods with no successful check.</div>
      </div>
      <div className="grid-2 mt">
        <dl className="kv">
          <dt>URL</dt><dd className="mono">{mon.url}</dd>
          <dt>Site</dt><dd>{mon.tenant_name} / {mon.site_name}</dd>
          <dt>Interval</dt><dd>every {mon.interval_seconds}s, timeout {mon.timeout_seconds}s</dd>
          <dt>Expect</dt><dd>HTTP {mon.expected_status}{mon.keyword && <> containing “{mon.keyword}”</>}</dd>
          <dt>Alert after</dt><dd>{duration(mon.down_threshold_seconds)} continuously down</dd>
          <dt>SSL reminder</dt><dd>{mon.ssl_warn_days} days before expiry{mon.ssl_issuer && <div className="muted">{mon.ssl_issuer}</div>}</dd>
        </dl>
        <div>
          <h3>Recent checks</h3>
          <div className="table-wrap" style={{ maxHeight: 220, overflow: "auto" }}><table><tbody>
            {(h.data?.recent || []).map((r) => (
              <tr key={r.ts}><td className="nowrap mono">{new Date(r.ts).toLocaleTimeString(undefined, { hour12: false })}</td>
                <td><StatusBadge status={r.ok ? "up" : "down"} /></td>
                <td className="nowrap">{r.status_code ?? "—"} · {Math.round(r.response_ms)} ms</td>
                <td className="muted" style={{ fontSize: 12 }}>{r.error}</td></tr>
            ))}
          </tbody></table></div>
        </div>
      </div>
      {onEdit && <div className="actions"><button className="secondary" onClick={() => onEdit(mon)}>Edit settings</button></div>}
    </Modal>
  );
}

function MonitorForm({ m, sites, onClose, onSaved }: { m: Partial<Monitor>; sites: Site[]; onClose: () => void; onSaved: () => void }) {
  const [f, setF] = useState<any>({ ...m, keyword: m.keyword || "" });
  const [error, setError] = useState<unknown>(null);
  const set = (k: string) => (e: any) => setF({ ...f, [k]: e.target.type === "checkbox" ? e.target.checked : e.target.value });
  const save = async () => {
    try {
      const body = {
        site_id: Number(f.site_id), name: f.name, url: f.url, interval_seconds: Number(f.interval_seconds), timeout_seconds: Number(f.timeout_seconds),
        expected_status: Number(f.expected_status), keyword: f.keyword || null, down_threshold_seconds: Number(f.down_threshold_seconds),
        ssl_warn_days: Number(f.ssl_warn_days), verify_tls: !!f.verify_tls, enabled: !!f.enabled,
      };
      await api(m.id ? `/api/monitors/${m.id}` : "/api/monitors", { method: m.id ? "PUT" : "POST", body });
      onSaved();
    } catch (e) { setError(e); }
  };
  const del = async () => {
    if (!confirm(`Stop monitoring ${m.name}?`)) return;
    try { await api(`/api/monitors/${m.id}`, { method: "DELETE" }); onSaved(); } catch (e) { setError(e); }
  };
  return (
    <Modal title={m.id ? `Edit ${m.name}` : "Monitor a URL"} onClose={onClose}>
      <div className="form-grid">
        <Field label="Name"><input value={f.name || ""} onChange={set("name")} /></Field>
        <Field label="Checked from site" hint="The site's collector runs the check, so internal URLs work"><select value={f.site_id} onChange={set("site_id")}>{sites.map((s) => <option key={s.id} value={s.id}>{s.tenant_name} / {s.name}</option>)}</select></Field>
        <div className="full"><Field label="URL (http or https)"><input value={f.url || ""} onChange={set("url")} /></Field></div>
        <Field label="Check interval (s)"><input type="number" min={10} value={f.interval_seconds} onChange={set("interval_seconds")} /></Field>
        <Field label="Timeout (s)"><input type="number" min={1} value={f.timeout_seconds} onChange={set("timeout_seconds")} /></Field>
        <Field label="Expected HTTP status"><input type="number" value={f.expected_status} onChange={set("expected_status")} /></Field>
        <Field label="Response keyword (optional)"><input value={f.keyword} onChange={set("keyword")} placeholder="e.g. healthy" /></Field>
        <Field label="Alert after down for (s)" hint="Brief blips shorter than this never alert"><input type="number" min={0} value={f.down_threshold_seconds} onChange={set("down_threshold_seconds")} /></Field>
        <Field label="SSL reminder (days before expiry)"><input type="number" min={0} value={f.ssl_warn_days} onChange={set("ssl_warn_days")} /></Field>
        <label className="field check"><input type="checkbox" checked={!!f.verify_tls} onChange={set("verify_tls")} /> Verify TLS certificate</label>
        <label className="field check"><input type="checkbox" checked={!!f.enabled} onChange={set("enabled")} /> Enabled</label>
      </div>
      <ErrorBox error={error} />
      <div className="actions">
        {m.id && <button className="danger" onClick={del} style={{ marginRight: "auto" }}>Delete</button>}
        <button className="secondary" onClick={onClose}>Cancel</button>
        <button onClick={save}>Save</button>
      </div>
    </Modal>
  );
}
