import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import { ago, dt } from "../fmt";
import { useLive } from "../live";
import { Empty, SeverityTag, Stat, StatusBadge, useData, useTick } from "../components/ui";
import type { AlertEvent, Device, LogRow, Monitor } from "../types";
import { DeviceDetail } from "./Devices";

interface Summary {
  devices: Record<string, number>; agents: Record<string, number>; websites: Record<string, number>;
  open_alerts: number; logs_last_hour: number | null; errors_last_hour: number | null;
}

export default function Dashboard() {
  useTick(10000);
  const summary = useData(() => api<Summary>("/api/dashboard/summary"));
  const devices = useData(() => api<Device[]>("/api/devices"));
  const monitors = useData(() => api<Monitor[]>("/api/monitors"));
  const alerts = useData(() => api<AlertEvent[]>("/api/alerts?limit=8"));
  const [logs, setLogs] = useState<(LogRow & { _k: string })[]>([]);
  const [selected, setSelected] = useState<Device | null>(null);

  useData(async () => {
    const r = await api<{ items: LogRow[] }>("/api/logs?limit=25");
    setLogs(r.items.map((l, i) => ({ ...l, _k: `init-${i}` })));
    return null;
  });

  useLive("logs", (rows: LogRow[]) => {
    setLogs((prev) => [...rows.slice().reverse().map((l, i) => ({ ...l, _k: `${l.ts}-${i}-${Math.random()}` })), ...prev].slice(0, 25));
  });
  useLive("device_status", () => { devices.reload(); summary.reload(); });
  useLive("device_metrics", (d: { id: number; metrics: any; status: string; last_poll: string }) => {
    devices.setData((prev) => prev && prev.map((x) => (x.id === d.id ? { ...x, metrics: d.metrics, status: d.status, last_poll: d.last_poll } : x)));
  });
  useLive("alert", () => { alerts.reload(); summary.reload(); });
  useLive("website", (m: Monitor) => {
    monitors.setData((prev) => prev && prev.map((x) => (x.id === m.id ? { ...x, ...m } : x)));
  });
  useLive("agent", () => summary.reload());

  const s = summary.data;
  const devTotal = s ? Object.values(s.devices).reduce((a, b) => a + b, 0) : 0;
  const webDown = s ? (s.websites.down || 0) + (s.websites.failing || 0) : 0;
  const bySite = new Map<string, Device[]>();
  (devices.data || []).forEach((d) => {
    const k = `${d.tenant_name} / ${d.site_name}`;
    bySite.set(k, [...(bySite.get(k) || []), d]);
  });

  return (
    <>
      <div className="page-head">
        <div><h1>Dashboard</h1><p>Real-time status across {devTotal} devices</p></div>
      </div>
      {s && (
        <div className="stats">
          <Stat label="Devices up" value={`${s.devices.up || 0} / ${devTotal}`} tone={s.devices.down ? undefined : "good"}
            sub={<>{s.devices.down ? <StatusBadge status="down" title="devices down" /> : null} {s.devices.degraded ? <StatusBadge status="degraded" /> : null}</>} />
          <Stat label="Devices down" value={s.devices.down || 0} tone={s.devices.down ? "critical" : undefined} sub={`${s.devices.unknown || 0} unknown`} />
          <Stat label="Websites down" value={webDown} tone={webDown ? "critical" : undefined} sub={`${s.websites.up || 0} up`} />
          <Stat label="Open alerts (7d)" value={s.open_alerts} tone={s.open_alerts ? "critical" : undefined} />
          <Stat label="Logs last hour" value={s.logs_last_hour ?? "—"} sub={`${s.errors_last_hour ?? 0} at severity err or worse`} />
          <Stat label="Collectors online" value={`${s.agents.online || 0} / ${Object.values(s.agents).reduce((a, b) => a + b, 0)}`} />
        </div>
      )}

      <div className="card">
        <div className="card-head"><h2>Devices</h2><Link to="/devices">All devices →</Link></div>
        {[...bySite.entries()].map(([site, list]) => (
          <div key={site} style={{ marginBottom: 14 }}>
            <h3>{site}</h3>
            <div className="tiles">
              {list.map((d) => (
                <div key={d.id} className={`tile ${d.status}`} onClick={() => setSelected(d)}>
                  <div className="tile-top"><span className="tile-name">{d.name}</span><StatusBadge status={d.status} title={d.status_reason} /></div>
                  <div className="tile-meta">{d.ip} · {d.model || d.vendor}</div>
                  <div className="tile-meta">
                    {d.metrics.cpu_pct !== undefined && <>CPU {d.metrics.cpu_pct}% · </>}
                    {d.metrics.temp_c !== undefined && <>{d.metrics.temp_c}°C · </>}
                    {d.metrics.power_watts !== undefined && <>{d.metrics.power_watts} W · </>}
                    polled {ago(d.last_poll)}
                  </div>
                  {d.status_reason && d.status !== "up" && <div className="tile-meta" style={{ color: "var(--fg-2)" }}>{d.status_reason}</div>}
                </div>
              ))}
            </div>
          </div>
        ))}
        {devices.data?.length === 0 && <Empty>No devices yet</Empty>}
      </div>

      <div className="grid-2 mt">
        <div className="card">
          <div className="card-head"><h2>Websites</h2><Link to="/websites">Details →</Link></div>
          <div className="table-wrap"><table>
            <thead><tr><th>Site</th><th>Status</th><th>Response</th><th>Uptime 24h</th></tr></thead>
            <tbody>
              {(monitors.data || []).map((m) => (
                <tr key={m.id}>
                  <td><b>{m.name}</b><div className="muted">{m.site_name}</div></td>
                  <td><StatusBadge status={m.status} title={m.last_error} /></td>
                  <td className="nowrap">{m.last_response_ms != null && m.status === "up" ? `${Math.round(m.last_response_ms)} ms` : "—"}</td>
                  <td>{m.uptime_24h != null ? `${m.uptime_24h.toFixed(2)}%` : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table></div>
        </div>
        <div className="card">
          <div className="card-head"><h2>Recent alerts</h2><Link to="/alerts">All alerts →</Link></div>
          {(alerts.data || []).length === 0 && <Empty>No alerts</Empty>}
          <div className="table-wrap"><table><tbody>
            {(alerts.data || []).map((a) => (
              <tr key={a.id}>
                <td className="nowrap"><StatusBadge status={a.severity} /></td>
                <td>{a.title}<div className="muted">{dt(a.created_at)}</div></td>
              </tr>
            ))}
          </tbody></table></div>
        </div>
      </div>

      <div className="card mt">
        <div className="card-head"><h2>Latest logs</h2><Link to="/logs">Search logs →</Link></div>
        <div className="table-wrap"><table>
          <thead><tr><th>Time</th><th>Device</th><th>Sev</th><th>Message</th></tr></thead>
          <tbody>
            {logs.map((l) => (
              <tr key={l._k} className={l._k.startsWith("init") ? "" : "flash"}>
                <td className="nowrap mono">{new Date(l.ts).toLocaleTimeString(undefined, { hour12: false })}</td>
                <td className="nowrap">{l.device_name || l.source_ip}<div className="muted">{l.site_name}</div></td>
                <td><SeverityTag sev={l.severity} name={l.severity_name} /></td>
                <td className="msg">{l.message}</td>
              </tr>
            ))}
          </tbody>
        </table></div>
      </div>
      {selected && <DeviceDetail device={(devices.data || []).find((d) => d.id === selected.id) || selected} onClose={() => setSelected(null)} />}
    </>
  );
}
