import { useState, type ReactNode } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api, qs } from "../api";
import { useAuth } from "../auth";
import { ago, dt, duration } from "../fmt";
import { useLive } from "../live";
import { Empty, ErrorBox, SeverityTag, Stat, StatusBadge, useData } from "../components/ui";
import type { Component, Device, LogRow, Site } from "../types";
import { DeviceForm, VENDOR_LABELS } from "./Devices";

/** Normalised component health -> badge (icon + label, never colour alone). */
const HEALTH: Record<string, [string, string]> = {
  OK: ["good", "●"], Warning: ["warning", "▲"], Critical: ["critical", "■"], Unknown: ["muted", "○"],
};

export function HealthBadge({ health }: { health?: string | null }) {
  const [cls, icon] = HEALTH[health || "Unknown"] || HEALTH.Unknown;
  return <span className={`badge ${cls}`}><span aria-hidden>{icon}</span> {health || "Unknown"}</span>;
}

export function bytes(n?: number | null): string {
  if (n == null) return "—";
  const u = ["B", "KB", "MB", "GB", "TB", "PB"];
  let i = 0;
  let v = n;
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
  return `${v >= 100 || i === 0 ? Math.round(v) : v.toFixed(1)} ${u[i]}`;
}

function Meter({ pct, warn = 80, crit = 90, invert = false }: { pct?: number | null; warn?: number; crit?: number; invert?: boolean }) {
  if (pct == null) return <div className="meter" />;
  const p = Math.max(0, Math.min(100, pct));
  const tone = invert ? (p <= 100 - crit ? "critical" : p <= 100 - warn ? "warning" : "") : (p >= crit ? "critical" : p >= warn ? "warning" : "");
  return <div className={`meter ${tone}`} role="meter" aria-valuenow={p} aria-valuemin={0} aria-valuemax={100}><i style={{ width: `${p}%` }} /></div>;
}

const SECTION_TITLES: [string, string][] = [
  ["psus", "Power supplies"], ["fans", "Fans"], ["temperatures", "Temperatures"], ["voltages", "Voltages"],
  ["controllers", "RAID controllers"], ["disks", "Physical disks"], ["volumes", "Virtual disks / RAID"],
  ["dimms", "Memory modules"], ["cpus", "Processors"], ["ha_members", "HA cluster"], ["sensors", "Other sensors"],
];

/** Columns shown per section, besides name + health. */
const COLUMNS: Record<string, [string, string, (c: Component) => ReactNode][]> = {
  psus: [["state", "State", (c) => c.state || ""], ["watts", "Output", (c) => (c.watts != null ? `${c.watts} W` : "")]],
  fans: [["rpm", "Speed", (c) => (c.rpm != null ? `${c.rpm} RPM` : c.speed || (c.pct != null ? `${c.pct}%` : ""))]],
  temperatures: [["c", "Reading", (c) => (c.c != null ? `${c.c} °C` : "")]],
  voltages: [["volts", "Reading", (c) => (c.volts != null ? `${c.volts} V` : "")]],
  controllers: [["model", "Model", (c) => c.model || ""], ["firmware", "Firmware", (c) => c.firmware || ""]],
  disks: [["state", "State", (c) => c.state || ""], ["model", "Model", (c) => c.model || ""], ["serial", "Serial", (c) => <span className="mono">{c.serial || ""}</span>],
    ["size", "Size", (c) => (c.size_bytes ? bytes(c.size_bytes) : c.temp_c != null ? `${c.temp_c} °C` : "")]],
  volumes: [["raid", "Level", (c) => c.raid || ""], ["state", "State", (c) => c.state || ""], ["size", "Size", (c) => bytes(c.size_bytes)]],
  ha_members: [["state", "State", (c) => c.state || ""], ["serial", "Serial", (c) => <span className="mono">{c.serial || ""}</span>]],
};

function ComponentTable({ section, items }: { section: string; items: Component[] }) {
  const cols = (COLUMNS[section] || []).filter(([k]) => items.some((c) => c[k] != null || (k === "size" && (c.size_bytes != null || c.temp_c != null)) || (k === "rpm" && (c.speed || c.pct != null))));
  // long all-OK lists (DIMMs, CPUs) are summarised; anything not OK is always listed
  const compact = (section === "dimms" || section === "cpus") && items.length > 4;
  const shown = compact ? items.filter((c) => c.health && c.health !== "OK") : items;
  const ok = items.filter((c) => c.health === "OK").length;
  return (
    <>
      {compact && <p className="muted small" style={{ margin: "0 0 6px" }}>{items.length} installed · {ok} OK{shown.length ? ` · ${shown.length} need attention` : ""}</p>}
      {shown.length > 0 && (
        <div className="table-wrap"><table>
          <thead><tr><th>Name</th><th>Health</th>{cols.map(([k, l]) => <th key={k} className={k === "c" || k === "rpm" || k === "volts" || k === "watts" || k === "size" ? "num" : ""}>{l}</th>)}</tr></thead>
          <tbody>
            {shown.map((c, i) => (
              <tr key={`${c.name}-${i}`}>
                <td>{c.name}</td><td><HealthBadge health={c.health} /></td>
                {cols.map(([k, , f]) => <td key={k} className={k === "c" || k === "rpm" || k === "volts" || k === "watts" || k === "size" ? "num nowrap" : ""}>{f(c)}</td>)}
              </tr>
            ))}
          </tbody>
        </table></div>
      )}
    </>
  );
}

function Section({ title, health, children, wide }: { title: string; health?: string | null; children: ReactNode; wide?: boolean }) {
  return (
    <div className={`card${wide ? " wide" : ""}`}>
      <div className="card-head"><h2>{title}</h2>{health && <HealthBadge health={health} />}</div>
      {children}
    </div>
  );
}

function worst(items: Component[] | undefined): string | null {
  const rank: Record<string, number> = { OK: 1, Warning: 2, Critical: 3 };
  let w: string | null = null;
  for (const c of items || []) if (c.health && (rank[c.health] || 0) > (rank[w || ""] || 0)) w = c.health;
  return w;
}

function UpsCard({ u }: { u: Record<string, any> }) {
  return (
    <Section title="UPS" health={u.health}>
      <div className="meter-row"><span>Battery charge</span><Meter pct={u.battery_pct} invert warn={50} crit={75} /><span className="num">{u.battery_pct ?? "—"}%</span></div>
      <div className="meter-row"><span>Load</span><Meter pct={u.load_pct} /><span className="num">{u.load_pct ?? "—"}%</span></div>
      <dl className="kv" style={{ marginTop: 10 }}>
        <dt>Status</dt><dd>{u.on_battery ? <b>On battery</b> : u.output_status || u.output_source || "on line"}{u.replace_battery && <> · <b>replace battery</b></>}</dd>
        <dt>Runtime left</dt><dd>{u.runtime_minutes != null ? `${u.runtime_minutes} min` : "—"}</dd>
        <dt>Battery</dt><dd>{u.battery_status || "—"}{u.temp_c != null && ` · ${u.temp_c} °C`}</dd>
        <dt>Input / output</dt><dd>{u.input_v ?? "—"} V / {u.output_v ?? "—"} V</dd>
        {u.seconds_on_battery > 0 && <><dt>On battery for</dt><dd>{duration(u.seconds_on_battery)}</dd></>}
      </dl>
    </Section>
  );
}

function SuppliesCard({ items, status }: { items: Component[]; status?: string }) {
  return (
    <Section title={`Printer supplies${status ? ` · ${status}` : ""}`} health={worst(items)}>
      {items.map((s, i) => (
        <div className="meter-row" key={i}>
          <span>{s.name} {s.health !== "OK" && <HealthBadge health={s.health} />}</span>
          {s.kind === "waste" ? <Meter pct={s.level_pct} warn={90} crit={100} /> : <Meter pct={s.level_pct} invert warn={90} crit={100} />}
          <span className="num">{s.level_pct != null ? `${s.level_pct}%` : s.state || "—"}</span>
        </div>
      ))}
    </Section>
  );
}

function FsCard({ items }: { items: { name: string; size_bytes: number; used_bytes: number; pct: number | null }[] }) {
  return (
    <Section title="File systems / storage">
      {items.map((s, i) => (
        <div className="meter-row" key={i} title={`${bytes(s.used_bytes)} of ${bytes(s.size_bytes)}`}>
          <span className="mono" style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{s.name}</span>
          <Meter pct={s.pct} /><span className="num">{s.pct ?? "—"}%</span>
        </div>
      ))}
    </Section>
  );
}

export default function DeviceDetailPage() {
  const { id } = useParams();
  const nav = useNavigate();
  const { isAdmin } = useAuth();
  const dev = useData(() => api<Device>(`/api/devices/${id}`), [id]);
  const logs = useData(() => api<{ items: LogRow[] }>(`/api/logs${qs({ device_id: id, limit: 10 })}`), [id]);
  const [edit, setEdit] = useState(false);
  const sites = useData(() => (isAdmin ? api<Site[]>("/api/sites") : Promise.resolve([] as Site[])), [isAdmin]);
  useLive("device_metrics", (e: { id: number; metrics: any; status: string; last_poll: string }) => {
    if (String(e.id) === id) dev.setData((d) => d && { ...d, metrics: e.metrics, status: e.status, last_poll: e.last_poll });
  });
  useLive("device_status", (e: { id: number }) => { if (String(e.id) === id) dev.reload(); });
  const d = dev.data;
  if (!d) return <><Link to="/devices" className="back">← Devices</Link><ErrorBox error={dev.error} />{dev.loading && <Empty>Loading…</Empty>}</>;
  const m = d.metrics || {};
  const sources = Object.keys(m.sources || (m.source ? { [m.source]: m.ts } : {}));
  const vendor = d.vendor === "auto" ? `Auto${m.profile_label ? ` → ${m.profile_label}` : ""}` : `${VENDOR_LABELS[d.vendor] || d.vendor}${m.profile_label ? ` (${m.profile_label})` : ""}`;
  const sections = SECTION_TITLES.filter(([k]) => Array.isArray(m[k]) && m[k].length);
  const faults = d.component_faults || [];
  const psuW = (m.psus || []).reduce((a: number, p: Component) => a + (p.watts || 0), 0);
  return (
    <>
      <div className="page-head">
        <div>
          <Link to="/devices" className="back">← Devices</Link>
          <h1 style={{ display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap" }}>{d.name} <StatusBadge status={d.status} /></h1>
          <p>{d.tenant_name} / {d.site_name} · <span className="mono">{d.ip}</span> · {m.model || d.model || d.device_type}{d.status_reason && !faults.length && <> · {d.status_reason}</>}</p>
        </div>
        {isAdmin && <button className="secondary" onClick={() => setEdit(true)}>Edit device</button>}
      </div>
      <div className="stats">
        <Stat label="Overall health" value={<HealthBadge health={m.health || (d.status === "up" ? "OK" : null)} />} sub={m.power_state ? `power ${m.power_state}` : undefined} />
        {m.cpu_pct != null && <Stat label="CPU" value={`${m.cpu_pct}%`} sub={m.cpu_health ? <>processors <HealthBadge health={m.cpu_health} /></> : m.cpu_count ? `${m.cpu_count} sockets` : undefined} />}
        {m.cpu_pct == null && m.cpu_health && <Stat label="Processors" value={<HealthBadge health={m.cpu_health} />} sub={m.cpu_count ? `${m.cpu_count} × ${m.cpu_model || "CPU"}` : undefined} />}
        {m.mem_pct != null && <Stat label="Memory" value={`${m.mem_pct}%`} sub={m.mem_total_bytes ? `of ${bytes(m.mem_total_bytes)}` : undefined} />}
        {m.mem_pct == null && (m.memory_health || m.memory_gib) && <Stat label="Memory" value={m.memory_gib ? `${m.memory_gib} GiB` : <HealthBadge health={m.memory_health} />} sub={m.memory_health ? <>health <HealthBadge health={m.memory_health} /></> : undefined} />}
        {m.temp_c != null && <Stat label="Max temperature" value={`${m.temp_c} °C`} sub={`${(m.temperatures || []).length} sensors`} />}
        {(m.power_watts != null || psuW > 0) && <Stat label="Power draw" value={`${m.power_watts ?? psuW} W`} />}
        {m.ups?.battery_pct != null && <Stat label="UPS battery" value={`${m.ups.battery_pct}%`} sub={m.ups.on_battery ? "on battery" : "on line"} tone={m.ups.on_battery ? "critical" : undefined} />}
        {m.sessions != null && <Stat label="Sessions" value={Number(m.sessions).toLocaleString()} />}
        {m.uptime_seconds != null && <Stat label="Uptime" value={duration(m.uptime_seconds)} />}
      </div>
      <div className="grid-2">
        <div className="card">
          <div className="card-head"><h2>Device</h2></div>
          <dl className="kv">
            <dt>Vendor / profile</dt><dd>{vendor}</dd>
            {(m.manufacturer || m.model || d.model) && <><dt>Model</dt><dd>{[m.manufacturer, m.model || d.model].filter(Boolean).join(" ")}</dd></>}
            {m.service_tag && <><dt>Service tag</dt><dd className="mono">{m.service_tag}</dd></>}
            {m.serial && m.serial !== m.service_tag && <><dt>Serial</dt><dd className="mono">{m.serial}</dd></>}
            {m.firmware && <><dt>{m.bios_version ? "BMC firmware" : "Firmware"}</dt><dd>{m.firmware}</dd></>}
            {m.bios_version && <><dt>BIOS</dt><dd>{m.bios_version}</dd></>}
            {m.sys_name && <><dt>sysName</dt><dd>{m.sys_name}</dd></>}
            {m.sys_descr && <><dt>sysDescr</dt><dd className="muted small">{m.sys_descr}</dd></>}
            {m.ha_mode && <><dt>HA mode</dt><dd>{m.ha_mode}</dd></>}
            {m.if_total !== undefined && <><dt>Interfaces</dt><dd>{m.if_total - (m.if_down || 0)} up / {m.if_down || 0} down{m.if_down_names?.length ? `: ${m.if_down_names.join(", ")}` : ""}</dd></>}
            <dt>Polling</dt><dd>{[d.poll_snmp && `SNMP v${d.snmp_version}`, d.poll_redfish && "Redfish"].filter(Boolean).join(" + ") || "—"}{sources.length > 0 && <span className="muted"> · data from {sources.join(" + ")}</span>}</dd>
            <dt>Last poll</dt><dd>{d.last_poll ? `${dt(d.last_poll)} (${ago(d.last_poll)})` : "—"}</dd>
            <dt>Status since</dt><dd>{d.status_changed_at ? `${dt(d.status_changed_at)} (${ago(d.status_changed_at)})` : "—"}</dd>
          </dl>
        </div>
        <div className="card">
          <div className="card-head"><h2>Hardware faults</h2>{faults.length > 0 ? <span className="badge critical">{faults.length} open</span> : <span className="badge good">● none</span>}</div>
          {faults.length === 0 ? <p className="muted" style={{ margin: 0 }}>All reported components are OK{m.storage_health && <> · storage <HealthBadge health={m.storage_health} /></>}.</p> : (
            <ul className="fault-list">
              {faults.map((f) => (
                <li key={f.source + f.key}><HealthBadge health={f.health} /> <b>{f.label}</b>{f.detail && <span className="muted">{f.detail}</span>}
                  <span className="muted small">via {f.source}{f.since && ` · since ${ago(f.since)}`}</span></li>
              ))}
            </ul>
          )}
          {m.poll_warnings?.length > 0 && <p className="muted small" style={{ marginBottom: 0 }}>Partial poll: {m.poll_warnings.length} table(s) did not answer in time.</p>}
        </div>
      </div>
      <div className="hw-grid">
        {m.ups && <UpsCard u={m.ups} />}
        {Array.isArray(m.supplies) && m.supplies.length > 0 && <SuppliesCard items={m.supplies} status={m.printer_status} />}
        {sections.map(([k, title]) => (
          <Section key={k} wide={k === "disks"} title={title} health={k === "dimms" ? m.memory_health || worst(m[k]) : k === "cpus" ? m.cpu_health || worst(m[k]) : worst(m[k])}>
            <ComponentTable section={k} items={m[k]} />
          </Section>
        ))}
        {Array.isArray(m.storage) && m.storage.length > 0 && <FsCard items={m.storage} />}
      </div>
      {sections.length === 0 && !m.ups && !m.supplies && (
        <div className="card mt"><Empty>No hardware sensors reported yet{d.vendor !== "auto" ? " — try vendor “auto” or check the device's SNMP access" : ""}.</Empty></div>
      )}
      <div className="card mt">
        <div className="card-head"><h2>Recent logs</h2><Link to={`/logs?device_id=${d.id}`}>Search all →</Link></div>
        <div className="table-wrap"><table><tbody>
          {(logs.data?.items || []).map((l, i) => (
            <tr key={i}><td className="nowrap mono">{dt(l.ts)}</td><td><SeverityTag sev={l.severity} name={l.severity_name} /></td><td className="msg">{l.message}</td></tr>
          ))}
        </tbody></table></div>
        {logs.data?.items.length === 0 && <Empty>No logs in the last 24 h</Empty>}
      </div>
      {edit && <DeviceForm device={d} sites={sites.data || []} onClose={() => setEdit(false)}
        onSaved={(deleted) => { setEdit(false); if (deleted) nav("/devices"); else dev.reload(); }} />}
    </>
  );
}
