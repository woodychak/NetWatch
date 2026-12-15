import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { api, qs } from "../api";
import { useAuth } from "../auth";
import { ago } from "../fmt";
import { useLive } from "../live";
import { Empty, ErrorBox, Field, Modal, StatusBadge, useData } from "../components/ui";
import type { Device, Site } from "../types";

/** Device vendors = collector SNMP profiles. "auto" detects the profile from sysObjectID / sysDescr. */
export const VENDOR_LABELS: Record<string, string> = {
  auto: "Auto-detect (recommended)", dell: "Dell iDRAC / PowerEdge", hpe: "HPE iLO / ProLiant", lenovo: "Lenovo XCC / IMM",
  ibm: "IBM IMM (Lenovo)", supermicro: "Supermicro BMC", cisco: "Cisco", fortinet: "Fortinet FortiGate",
  aruba: "HPE Aruba / ProCurve", juniper: "Juniper", mikrotik: "MikroTik", ubiquiti: "Ubiquiti UniFi / EdgeOS",
  paloalto: "Palo Alto Networks", huawei: "Huawei", synology: "Synology NAS", qnap: "QNAP NAS", apc: "APC UPS",
  ups: "UPS (standard UPS-MIB)", printer: "Printer (Printer-MIB)", other: "Other / generic (HOST-RESOURCES)",
};

export default function Devices() {
  const { isAdmin } = useAuth();
  const [siteId, setSiteId] = useState("");
  const [status, setStatus] = useState("");
  const [q, setQ] = useState("");
  const sites = useData(() => api<Site[]>("/api/sites"));
  const devices = useData(() => api<Device[]>(`/api/devices${qs({ site_id: siteId, status })}`), [siteId, status]);
  const nav = useNavigate();
  const [edit, setEdit] = useState<Partial<Device> | null>(null);
  useLive("device_status", () => devices.reload());
  useLive("device_metrics", (d: { id: number; metrics: any; status: string; last_poll: string }) =>
    devices.setData((prev) => prev && prev.map((x) => (x.id === d.id ? { ...x, metrics: d.metrics, status: d.status, last_poll: d.last_poll } : x))));

  const rows = (devices.data || []).filter((d) => !q || `${d.name} ${d.ip} ${d.model} ${d.vendor}`.toLowerCase().includes(q.toLowerCase()));
  return (
    <>
      <div className="page-head">
        <div><h1>Devices</h1><p>Tenant → Site → Device inventory with live status</p></div>
        {isAdmin && <button onClick={() => setEdit({ site_id: sites.data?.[0]?.id, poll_snmp: true, snmp_version: "2c", snmp_port: 161, vendor: "auto", device_type: "switch" })}>Add device</button>}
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
              <tr key={d.id} className="click" onClick={() => nav(`/devices/${d.id}`)}>
                <td><b>{d.name}</b><div className="muted mono">{d.ip}</div></td>
                <td><StatusBadge status={d.status} title={d.status_reason} />{d.status_reason && <div className="muted" style={{ fontSize: 12, maxWidth: 220 }}>{d.status_reason}</div>}</td>
                <td>{d.tenant_name}<div className="muted">{d.site_name}</div></td>
                <td>{d.vendor === "auto" ? (d.metrics?.profile_label || "auto") : d.vendor} {d.device_type}<div className="muted">{d.model}</div></td>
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
  if (m.ups?.battery_pct !== undefined) parts.push(`battery ${m.ups.battery_pct}%${m.ups.on_battery ? " (on battery)" : ""}`);
  const faults = (d.component_faults || []).length;
  if (faults) parts.push(`${faults} hw fault${faults > 1 ? "s" : ""}`);
  return parts.join(" · ") || "—";
}

export function DeviceForm({ device, sites, onClose, onSaved }: { device: Partial<Device>; sites: Site[]; onClose: () => void; onSaved: (deleted?: boolean) => void }) {
  const [f, setF] = useState<any>({
    ...device, snmp_community: "", redfish_password: "", v3_user: device.snmp_v3_username || "", v3_auth: "", v3_priv: "",
    v3_auth_proto: device.snmp_v3_auth_protocol || "SHA", v3_priv_proto: device.snmp_v3_priv_protocol || "AES",
  });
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
      if (f.snmp_version === "3" && f.v3_user) {
        // keys are write-only: blank = keep the stored key
        body.snmp_v3 = { username: f.v3_user, auth_protocol: f.v3_auth_proto, auth_key: f.v3_auth || null,
          priv_protocol: f.v3_priv_proto, priv_key: f.v3_priv_proto === "NONE" ? null : f.v3_priv || null };
      }
      await api(device.id ? `/api/devices/${device.id}` : "/api/devices", { method: device.id ? "PUT" : "POST", body });
      onSaved();
    } catch (e) { setError(e); }
  };
  const del = async () => {
    if (!confirm(`Delete device ${device.name}?`)) return;
    try { await api(`/api/devices/${device.id}`, { method: "DELETE" }); onSaved(true); } catch (e) { setError(e); }
  };
  return (
    <Modal title={device.id ? `Edit ${device.name}` : "Add device"} onClose={onClose}>
      <div className="form-grid">
        <Field label="Site"><select value={f.site_id} onChange={set("site_id")}>{sites.map((s) => <option key={s.id} value={s.id}>{s.tenant_name} / {s.name}</option>)}</select></Field>
        <Field label="Name"><input value={f.name || ""} onChange={set("name")} /></Field>
        <Field label="IP address"><input value={f.ip || ""} onChange={set("ip")} placeholder="10.89.0.50" /></Field>
        <Field label="Model"><input value={f.model || ""} onChange={set("model")} /></Field>
        <Field label="Vendor / SNMP profile" hint={f.vendor === "auto" ? "Detected from sysObjectID on the first poll" : undefined}>
          <select value={f.vendor || "auto"} onChange={set("vendor")}>
            {Object.entries(VENDOR_LABELS).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
            {f.vendor && !VENDOR_LABELS[f.vendor] && <option value={f.vendor}>{f.vendor}</option>}
          </select></Field>
        <Field label="Type"><select value={f.device_type} onChange={set("device_type")}>{["switch", "router", "firewall", "server", "other"].map((v) => <option key={v}>{v}</option>)}</select></Field>
        <label className="field check full"><input type="checkbox" checked={!!f.poll_snmp} onChange={set("poll_snmp")} /> Poll via SNMP</label>
        {f.poll_snmp && <>
          <Field label="SNMP version"><select value={f.snmp_version} onChange={set("snmp_version")}><option value="2c">v2c</option><option value="3">v3</option></select></Field>
          <Field label="SNMP port"><input type="number" value={f.snmp_port} onChange={set("snmp_port")} /></Field>
          {f.snmp_version === "2c" ? (
            <Field label="Community" hint={device.snmp_community_set ? "Leave blank to keep current" : undefined}><input type="password" value={f.snmp_community} onChange={set("snmp_community")} /></Field>
          ) : <>
            <Field label="v3 username"><input value={f.v3_user} onChange={set("v3_user")} autoComplete="off" /></Field>
            <Field label="Auth protocol"><select value={f.v3_auth_proto} onChange={set("v3_auth_proto")}>
              <option value="SHA">SHA (SHA-1)</option><option value="SHA256">SHA-256</option><option value="MD5">MD5</option>
            </select></Field>
            <Field label="Auth key" hint={device.snmp_v3_auth_key_set ? "Leave blank to keep current" : "At least 8 characters"}>
              <input type="password" autoComplete="new-password" value={f.v3_auth} onChange={set("v3_auth")} /></Field>
            <Field label="Privacy protocol"><select value={f.v3_priv_proto} onChange={set("v3_priv_proto")}>
              <option value="AES">AES-128</option><option value="DES">DES</option><option value="NONE">None (authNoPriv)</option>
            </select></Field>
            {f.v3_priv_proto !== "NONE" && <Field label="Privacy key" hint={device.snmp_v3_priv_key_set ? "Leave blank to keep current" : "At least 8 characters"}>
              <input type="password" autoComplete="new-password" value={f.v3_priv} onChange={set("v3_priv")} /></Field>}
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
