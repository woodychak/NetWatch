import { useState } from "react";
import { Link } from "react-router-dom";
import { api, qs } from "../api";
import { useAuth } from "../auth";
import { ago, dt, duration } from "../fmt";
import { useLive } from "../live";
import { Empty, ErrorBox, Field, Modal, SeverityTag, StatusBadge, useData } from "../components/ui";
import type { Device, LogRow, Site } from "../types";

export default function Devices() {
  const { isAdmin } = useAuth();
  const [siteId, setSiteId] = useState("");
  const [status, setStatus] = useState("");
  const [q, setQ] = useState("");
  const sites = useData(() => api<Site[]>("/api/sites"));
  const devices = useData(() => api<Device[]>(`/api/devices${qs({ site_id: siteId, status })}`), [siteId, status]);
  const [detail, setDetail] = useState<Device | null>(null);
  const [edit, setEdit] = useState<Partial<Device> | null>(null);
  useLive("device_status", () => devices.reload());
  useLive("device_metrics", (d: { id: number; metrics: any; status: string; last_poll: string }) =>
    devices.setData((prev) => prev && prev.map((x) => (x.id === d.id ? { ...x, metrics: d.metrics, status: d.status, last_poll: d.last_poll } : x))));

  const rows = (devices.data || []).filter((d) => !q || `${d.name} ${d.ip} ${d.model} ${d.vendor}`.toLowerCase().includes(q.toLowerCase()));
  return (
    <>
      <div className="page-head">
        <div><h1>Devices</h1><p>Tenant → Site → Device inventory with live status</p></div>
        {isAdmin && <button onClick={() => setEdit({ site_id: sites.data?.[0]?.id, poll_snmp: true, snmp_version: "2c", snmp_port: 161, vendor: "cisco", device_type: "switch" })}>Add device</button>}
      </div>
      <div className="card">
        <div className="filters">
          <Field label="Site"><select value={siteId} onChange={(e) => setSiteId(e.target.value)}>
            <option value="">All sites</option>
            {(sites.data || []).map((s) => <option key={s.id} value={s.id}>{s.tenant_name} / {s.name}</option>)}
          </select></Field>
          <Field label="Status"><select value={status} onChange={(e) => setStatus(e.target.value)}>
            <option value="">Any</option>{["up", "degraded", "down", "unknown"].map((s) => <option key={s}>{s}</option>)}
          </select></Field>
          <Field label="Search"><input value={q} onChange={(e) => setQ(e.target.value)} placeholder="name, IP, model" /></Field>
        </div>
        <ErrorBox error={devices.error} />
        <div className="table-wrap"><table>
          <thead><tr><th>Device</th><th>Status</th><th>Tenant / Site</th><th>Type</th><th>Polling</th><th>Key metrics</th><th>Last poll</th>{isAdmin && <th />}</tr></thead>
          <tbody>
            {rows.map((d) => (
              <tr key={d.id} className="click" onClick={() => setDetail(d)}>
                <td><b>{d.name}</b><div className="muted mono">{d.ip}</div></td>
                <td><StatusBadge status={d.status} title={d.status_reason} />{d.status_reason && <div className="muted" style={{ fontSize: 12, maxWidth: 220 }}>{d.status_reason}</div>}</td>
                <td>{d.tenant_name}<div className="muted">{d.site_name}</div></td>
                <td>{d.vendor} {d.device_type}<div className="muted">{d.model}</div></td>
                <td>{d.poll_snmp && <span className="chip">SNMP v{d.snmp_version}</span>} {d.poll_redfish && <span className="chip">Redfish</span>}</td>
                <td className="nowrap">{metricSummary(d)}</td>
                <td className="nowrap">{ago(d.last_poll)}</td>
                {isAdmin && <td onClick={(e) => e.stopPropagation()}><button className="secondary small" onClick={() => setEdit(d)}>Edit</button></td>}
              </tr>
            ))}
          </tbody>
        </table></div>
        {!devices.loading && rows.length === 0 && <Empty>No devices match</Empty>}
      </div>
      {detail && <DeviceDetail device={(devices.data || []).find((d) => d.id === detail.id) || detail} onClose={() => setDetail(null)} />}
      {edit && <DeviceForm device={edit} sites={sites.data || []} onClose={() => setEdit(null)} onSaved={() => { setEdit(null); devices.reload(); }} />}
    </>
  );
}

function metricSummary(d: Device) {
  const m = d.metrics || {};
  const parts: string[] = [];
  if (m.cpu_pct !== undefined) parts.push(`CPU ${m.cpu_pct}%`);
  if (m.temp_c !== undefined) parts.push(`${m.temp_c}°C`);
  if (m.if_total) parts.push(`${m.if_total - (m.if_down || 0)}/${m.if_total} if up`);
  if (m.power_watts !== undefined) parts.push(`${m.power_watts} W`);
  if (m.sessions !== undefined) parts.push(`${m.sessions} sess`);
  return parts.join(" · ") || "—";
}

export function DeviceDetail({ device: d, onClose }: { device: Device; onClose: () => void }) {
  const logs = useData(() => api<{ items: LogRow[] }>(`/api/logs${qs({ device_id: d.id, limit: 15 })}`), [d.id]);
  const m = d.metrics || {};
  return (
    <Modal title={d.name} onClose={onClose} wide>
      <div className="grid-2">
        <dl className="kv">
          <dt>Status</dt><dd><StatusBadge status={d.status} /> {d.status_reason}</dd>
          <dt>Since</dt><dd>{d.status_changed_at ? `${dt(d.status_changed_at)} (${ago(d.status_changed_at)})` : "—"}</dd>
          <dt>IP</dt><dd className="mono">{d.ip}</dd>
          <dt>Tenant / site</dt><dd>{d.tenant_name} / {d.site_name}</dd>
          <dt>Vendor / model</dt><dd>{d.vendor} · {d.model}</dd>
          <dt>Last poll</dt><dd>{dt(d.last_poll)}</dd>
          <dt>Last seen</dt><dd>{dt(d.last_seen)}</dd>
        </dl>
        <dl className="kv">
          {m.sys_descr && <><dt>sysDescr</dt><dd>{m.sys_descr}</dd></>}
          {m.uptime_seconds !== undefined && <><dt>Uptime</dt><dd>{duration(m.uptime_seconds)}</dd></>}
          {m.cpu_pct !== undefined && <><dt>CPU</dt><dd>{m.cpu_pct}%</dd></>}
          {m.mem_pct !== undefined && <><dt>Memory</dt><dd>{m.mem_pct}%</dd></>}
          {m.temp_c !== undefined && <><dt>Temperature</dt><dd>{m.temp_c} °C</dd></>}
          {m.sessions !== undefined && <><dt>Sessions</dt><dd>{m.sessions}</dd></>}
          {m.ha_mode && <><dt>HA mode</dt><dd>{m.ha_mode}</dd></>}
          {m.if_total !== undefined && <><dt>Interfaces</dt><dd>{m.if_total - m.if_down} up / {m.if_down} down{m.if_down_names?.length ? `: ${m.if_down_names.join(", ")}` : ""}</dd></>}
          {m.health && <><dt>Health</dt><dd>{m.health} · power {m.power_state}</dd></>}
          {m.serial && <><dt>Serial</dt><dd className="mono">{m.serial}</dd></>}
          {m.power_watts !== undefined && <><dt>Power draw</dt><dd>{m.power_watts} W</dd></>}
          {m.psus && <><dt>PSUs</dt><dd>{m.psus.map((p: any) => <div key={p.name}>{p.name}: <StatusBadge status={p.health === "OK" ? "up" : "down"} title={p.state} /> {p.health}</div>)}</dd></>}
          {m.temperatures && <><dt>Sensors</dt><dd>{m.temperatures.map((t: any) => `${t.name} ${t.c}°C`).join(" · ")}</dd></>}
        </dl>
      </div>
      <div className="card-head mt"><h2>Recent logs</h2><Link to={`/logs?device_id=${d.id}`} onClick={onClose}>Search all →</Link></div>
      <div className="table-wrap"><table><tbody>
        {(logs.data?.items || []).map((l, i) => (
          <tr key={i}><td className="nowrap mono">{dt(l.ts)}</td><td><SeverityTag sev={l.severity} name={l.severity_name} /></td><td className="msg">{l.message}</td></tr>
        ))}
      </tbody></table></div>
      {logs.data?.items.length === 0 && <Empty>No logs in the last 24 h</Empty>}
    </Modal>
  );
}

function DeviceForm({ device, sites, onClose, onSaved }: { device: Partial<Device>; sites: Site[]; onClose: () => void; onSaved: () => void }) {
  const [f, setF] = useState<any>({ ...device, snmp_community: "", redfish_password: "", v3_user: device.snmp_v3_username || "", v3_auth: "", v3_priv: "" });
  const [error, setError] = useState<unknown>(null);
  const set = (k: string) => (e: any) => setF({ ...f, [k]: e.target.type === "checkbox" ? e.target.checked : e.target.value });
  const save = async () => {
    try {
      const body: any = {
        site_id: Number(f.site_id), name: f.name, ip: f.ip, vendor: f.vendor, device_type: f.device_type, model: f.model || "",
        poll_snmp: !!f.poll_snmp, snmp_version: f.snmp_version || "2c", snmp_port: Number(f.snmp_port || 161),
        snmp_community: f.snmp_community ? f.snmp_community : device.id ? null : "public",
        poll_redfish: !!f.poll_redfish, redfish_url: f.redfish_url || null, redfish_username: f.redfish_username || null,
        redfish_password: f.redfish_password ? f.redfish_password : null, redfish_verify_tls: !!f.redfish_verify_tls,
      };
      if (f.snmp_version === "3" && f.v3_user) body.snmp_v3 = { username: f.v3_user, auth_key: f.v3_auth || null, priv_key: f.v3_priv || null };
      await api(device.id ? `/api/devices/${device.id}` : "/api/devices", { method: device.id ? "PUT" : "POST", body });
      onSaved();
    } catch (e) { setError(e); }
  };
  const del = async () => {
    if (!confirm(`Delete device ${device.name}?`)) return;
    try { await api(`/api/devices/${device.id}`, { method: "DELETE" }); onSaved(); } catch (e) { setError(e); }
  };
  return (
    <Modal title={device.id ? `Edit ${device.name}` : "Add device"} onClose={onClose}>
      <div className="form-grid">
        <Field label="Site"><select value={f.site_id} onChange={set("site_id")}>{sites.map((s) => <option key={s.id} value={s.id}>{s.tenant_name} / {s.name}</option>)}</select></Field>
        <Field label="Name"><input value={f.name || ""} onChange={set("name")} /></Field>
        <Field label="IP address"><input value={f.ip || ""} onChange={set("ip")} placeholder="10.89.0.50" /></Field>
        <Field label="Model"><input value={f.model || ""} onChange={set("model")} /></Field>
        <Field label="Vendor"><select value={f.vendor} onChange={set("vendor")}>{["cisco", "fortinet", "dell", "hpe", "lenovo", "ibm", "other"].map((v) => <option key={v}>{v}</option>)}</select></Field>
        <Field label="Type"><select value={f.device_type} onChange={set("device_type")}>{["switch", "router", "firewall", "server", "other"].map((v) => <option key={v}>{v}</option>)}</select></Field>
        <label className="field check full"><input type="checkbox" checked={!!f.poll_snmp} onChange={set("poll_snmp")} /> Poll via SNMP</label>
        {f.poll_snmp && <>
          <Field label="SNMP version"><select value={f.snmp_version} onChange={set("snmp_version")}><option value="2c">v2c</option><option value="3">v3</option></select></Field>
          <Field label="SNMP port"><input type="number" value={f.snmp_port} onChange={set("snmp_port")} /></Field>
          {f.snmp_version === "2c" ? (
            <Field label="Community" hint={device.snmp_community_set ? "Leave blank to keep current" : undefined}><input type="password" value={f.snmp_community} onChange={set("snmp_community")} /></Field>
          ) : <>
            <Field label="v3 username"><input value={f.v3_user} onChange={set("v3_user")} /></Field>
            <Field label="Auth key (SHA)"><input type="password" value={f.v3_auth} onChange={set("v3_auth")} /></Field>
            <Field label="Priv key (AES)"><input type="password" value={f.v3_priv} onChange={set("v3_priv")} /></Field>
          </>}
        </>}
        <label className="field check full"><input type="checkbox" checked={!!f.poll_redfish} onChange={set("poll_redfish")} /> Redfish health checks (iDRAC / iLO / XCC)</label>
        {f.poll_redfish && <>
          <Field label="Redfish base URL"><input value={f.redfish_url || ""} onChange={set("redfish_url")} placeholder="https://10.0.0.5" /></Field>
          <Field label="Username"><input value={f.redfish_username || ""} onChange={set("redfish_username")} /></Field>
          <Field label="Password" hint={device.redfish_password_set ? "Leave blank to keep current" : undefined}><input type="password" value={f.redfish_password} onChange={set("redfish_password")} /></Field>
          <label className="field check"><input type="checkbox" checked={!!f.redfish_verify_tls} onChange={set("redfish_verify_tls")} /> Verify TLS</label>
        </>}
      </div>
      <ErrorBox error={error} />
      <div className="actions">
        {device.id && <button className="danger" onClick={del} style={{ marginRight: "auto" }}>Delete</button>}
        <button className="secondary" onClick={onClose}>Cancel</button>
        <button onClick={save}>Save</button>
      </div>
    </Modal>
  );
}
