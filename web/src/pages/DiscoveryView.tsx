import { useEffect, useState } from "react";
import { api, qs } from "../api";
import { ago, dt } from "../fmt";
import { Empty, ErrorBox, Field, Modal, useData } from "../components/ui";
import { TYPES } from "../assetTypes";
import { AssetForm } from "./Assets";
import type { Asset, AssetList, DiscoveredDevice, DiscoveryList, DiscoverySettings, Site, Tenant } from "../types";

const TYPE_LABEL = Object.fromEntries(TYPES);
const STATUS_TABS: [string, string][] = [["pending", "Pending"], ["added", "In assets"], ["ignored", "Ignored"], ["", "All"]];
const PAGE = 100;

/** Discovered devices (from the site collectors' LAN scans) → asset register. Admin actions; viewers read-only. */
export default function DiscoveryView({ isAdmin }: { isAdmin: boolean }) {
  const [f, setF] = useState({ tenant_id: "", site_id: "", status: "pending", type: "" });
  const [q, setQ] = useState("");
  const [qApplied, setQApplied] = useState("");
  const [offset, setOffset] = useState(0);
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [adding, setAdding] = useState<DiscoveredDevice | null>(null);
  const [linking, setLinking] = useState<DiscoveredDevice | null>(null);
  const [bulk, setBulk] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [stamp, setStamp] = useState(0);
  useEffect(() => { const t = setTimeout(() => { setQApplied(q); setOffset(0); }, 300); return () => clearTimeout(t); }, [q]);

  const tenants = useData(() => api<Tenant[]>("/api/tenants"));
  const sites = useData(() => api<Site[]>("/api/sites"));
  const list = useData(() => api<DiscoveryList>(`/api/discovery${qs({ ...f, q: qApplied, limit: PAGE, offset })}`),
    [JSON.stringify(f), qApplied, offset, stamp]);
  const reload = () => { setSelected(new Set()); setStamp((s) => s + 1); };
  const siteOptions = (sites.data || []).filter((s) => !f.tenant_id || String(s.tenant_id) === f.tenant_id);
  const set = (k: keyof typeof f) => (e: { target: { value: string } }) => {
    setF({ ...f, [k]: e.target.value, ...(k === "tenant_id" ? { site_id: "" } : {}) }); setOffset(0); setSelected(new Set());
  };
  const act = async (d: DiscoveredDevice, action: "ignore" | "restore" | "apply") => {
    setError(null);
    try { await api(`/api/discovery/${d.id}/${action}`, { method: "POST" }); reload(); } catch (e) { setError(e); }
  };
  const items = list.data?.items || [];
  const pendingIds = items.filter((d) => d.status === "pending").map((d) => d.id);
  const toggle = (id: number) => setSelected((s) => { const n = new Set(s); n.has(id) ? n.delete(id) : n.add(id); return n; });
  const total = list.data?.total ?? 0;
  const counts = list.data?.counts;

  return (
    <>
      <SiteScans sites={siteOptions.filter((s) => !f.site_id || String(s.id) === f.site_id)} isAdmin={isAdmin} onScanned={reload} />
      <div className="card">
        <div className="filters">
          <div className="seg" role="tablist" style={{ alignSelf: "flex-end" }}>
            {STATUS_TABS.map(([v, l]) => (
              <button key={v} type="button" role="tab" aria-selected={f.status === v} className={f.status === v ? "on" : ""}
                onClick={() => { setF({ ...f, status: v }); setOffset(0); setSelected(new Set()); }}>
                {l}{v && counts ? ` (${counts[v as keyof typeof counts]})` : ""}
              </button>
            ))}
          </div>
          <Field label="Search"><input value={q} onChange={(e) => setQ(e.target.value)} placeholder="IP, MAC, hostname, vendor" /></Field>
          {isAdmin && (
            <Field label="Tenant"><select value={f.tenant_id} onChange={set("tenant_id")}>
              <option value="">All tenants</option>{(tenants.data || []).map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
            </select></Field>
          )}
          <Field label="Site"><select value={f.site_id} onChange={set("site_id")}>
            <option value="">All sites</option>{siteOptions.map((s) => <option key={s.id} value={s.id}>{isAdmin ? `${s.tenant_name} / ` : ""}{s.name}</option>)}
          </select></Field>
          <Field label="Guessed type"><select value={f.type} onChange={set("type")}>
            <option value="">Any</option>{TYPES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select></Field>
          {isAdmin && selected.size > 0 && <button onClick={() => setBulk(true)}>Add {selected.size} to assets</button>}
        </div>
        <ErrorBox error={list.error || error} />
        <div className="table-wrap"><table>
          <thead><tr>
            {isAdmin && <th><input type="checkbox" aria-label="Select all pending" disabled={!pendingIds.length}
              checked={pendingIds.length > 0 && pendingIds.every((id) => selected.has(id))}
              onChange={(e) => setSelected(e.target.checked ? new Set(pendingIds) : new Set())} /></th>}
            <th>IP</th><th>MAC / vendor</th><th>Hostname</th><th>Guessed type</th><th>SNMP</th><th>Open ports</th><th>Site</th><th>Last seen</th><th>Asset</th>{isAdmin && <th />}
          </tr></thead>
          <tbody>
            {items.map((d) => (
              <tr key={d.id} className={d.status === "ignored" ? "muted-row" : ""}>
                {isAdmin && <td>{d.status === "pending" && <input type="checkbox" aria-label={`Select ${d.ip}`} checked={selected.has(d.id)} onChange={() => toggle(d.id)} />}</td>}
                <td className="mono nowrap"><b>{d.ip}</b><div className="muted small">{d.alive_via}</div></td>
                <td>{d.mac ? <span className="mono">{d.mac}</span> : <span className="muted" title="Routed / other VLAN: no layer-2 visibility">no MAC</span>}
                  {d.vendor && <div className="muted small">{d.vendor}</div>}</td>
                <td className="mono">{d.hostname || <span className="muted">—</span>}</td>
                <td title={d.guess_reason}>{TYPE_LABEL[d.guessed_type] || d.guessed_type}<div className="muted small">{d.guess_reason}</div></td>
                <td>{d.snmp ? <>{d.snmp.sys_name}<div className="muted small">{[d.snmp.model, d.snmp.serial].filter(Boolean).join(" · ")}</div></> : <span className="muted">—</span>}</td>
                <td className="mono small">{d.open_ports.join(", ") || <span className="muted">—</span>}</td>
                <td className="nowrap">{isAdmin && <span className="muted">{d.tenant_name} / </span>}{d.site_name}</td>
                <td className="nowrap" title={`first seen ${dt(d.first_seen)}`}>{ago(d.last_seen)}</td>
                <td>
                  {d.status === "added" && <span className="badge good">{d.asset_tag}</span>}
                  {d.status === "ignored" && <span className="badge muted">Ignored</span>}
                  {d.status === "pending" && <span className="badge info">New</span>}
                  {d.suggestion && <div className="small" style={{ marginTop: 4 }}>
                    <span className="badge warning" title="Discovery saw different values than the asset register">Changed</span>{" "}
                    {Object.entries(d.suggestion).map(([k, c]) => <div key={k} className="muted">{k}: {c.old || "—"} → <b>{c.new}</b></div>)}
                  </div>}
                </td>
                {isAdmin && (
                  <td className="nowrap">
                    {d.status === "pending" && <>
                      <button className="small" onClick={() => setAdding(d)}>Add</button>{" "}
                      <button className="secondary small" onClick={() => setLinking(d)}>Link</button>{" "}
                      <button className="ghost small" onClick={() => act(d, "ignore")}>Ignore</button>
                    </>}
                    {d.status === "added" && d.suggestion && <button className="secondary small" onClick={() => act(d, "apply")}>Apply changes</button>}
                    {d.status === "ignored" && <button className="ghost small" onClick={() => act(d, "restore")}>Restore</button>}
                  </td>
                )}
              </tr>
            ))}
          </tbody>
        </table></div>
        {!list.loading && total === 0 && <Empty>{f.status === "pending" ? "No new devices — run a scan or check the other tabs" : "Nothing here"}</Empty>}
        {total > PAGE && (
          <div className="actions">
            <span className="muted" style={{ alignSelf: "center", marginRight: "auto" }}>{offset + 1}–{Math.min(offset + PAGE, total)} of {total}</span>
            <button className="secondary" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>Previous</button>
            <button className="secondary" disabled={offset + PAGE >= total} onClick={() => setOffset(offset + PAGE)}>Next</button>
          </div>
        )}
      </div>

      {adding && <AssetForm a={prefill(adding)} tenants={tenants.data || []} sites={sites.data || []} onClose={() => setAdding(null)}
        onSaved={async (asset: Asset) => {
          try { await api(`/api/discovery/${adding.id}/link`, { body: { asset_id: asset.id } }); } catch (e) { setError(e); }
          setAdding(null); reload();
        }} />}
      {linking && <LinkDialog d={linking} onClose={() => setLinking(null)} onDone={() => { setLinking(null); reload(); }} />}
      {bulk && <BulkAdd ids={[...selected]} onClose={() => setBulk(false)} onDone={() => { setBulk(false); reload(); }} />}
    </>
  );
}

function prefill(d: DiscoveredDevice): Partial<Asset> {
  const s = d.snmp;
  return {
    tenant_id: d.tenant_id, site_id: d.site_id, asset_tag: "", name: d.hostname || s?.sys_name || d.ip,
    asset_type: d.guessed_type, brand: d.vendor.startsWith("(") ? "" : d.vendor, model: s?.model || "",
    serial_number: s?.serial || "", ip: d.ip, mac: d.mac || "", hostname: d.hostname, status: "in_use",
    notes: "Added from network discovery",
  };
}

/** Per-site discovery status with "Scan now". */
function SiteScans({ sites, isAdmin, onScanned }: { sites: Site[]; isAdmin: boolean; onScanned: () => void }) {
  return (
    <div className="card">
      <div className="card-head"><h2>Network discovery by site</h2>
        <span className="muted small">Configure subnets in Settings → Sites. Collectors scan on their schedule or on demand.</span></div>
      <div className="scan-grid">{sites.map((s) => <SiteScan key={s.id} site={s} isAdmin={isAdmin} onScanned={onScanned} />)}</div>
    </div>
  );
}

function SiteScan({ site, isAdmin, onScanned }: { site: Site; isAdmin: boolean; onScanned: () => void }) {
  const [tick, setTick] = useState(0);
  const st = useData(() => api<DiscoverySettings>(`/api/sites/${site.id}/discovery`), [site.id, tick]);
  const [error, setError] = useState<unknown>(null);
  const d = st.data;
  useEffect(() => {  // while a scan is pending, refresh until the collector reports
    if (!d?.scan_pending) return;
    const t = setInterval(() => { setTick((x) => x + 1); onScanned(); }, 5000);
    return () => clearInterval(t);
  }, [d?.scan_pending]); // eslint-disable-line react-hooks/exhaustive-deps
  const scan = async () => {
    setError(null);
    try { await api(`/api/sites/${site.id}/discovery/scan`, { method: "POST" }); setTick((x) => x + 1); } catch (e) { setError(e); }
  };
  const ls = d?.last_scan;
  return (
    <div className="scan-site">
      <div><b>{site.tenant_name} / {site.name}</b>{" "}
        {d && (d.enabled ? <span className="badge good">enabled</span> : <span className="badge muted">off</span>)}</div>
      {d?.enabled && <div className="muted small mono">{d.subnets.join(", ")}</div>}
      <div className="muted small">
        {d?.scan_pending ? "Scan requested — waiting for the collector…" : ls
          ? `Last scan ${ago(ls.at)}: ${ls.found} live of ${ls.hosts_scanned} (${ls.new} new, ${ls.with_mac} with MAC) in ${ls.duration_s}s`
          : d?.enabled ? "Not scanned yet" : ""}
      </div>
      {ls?.errors?.length ? <div className="small" style={{ color: "var(--warning)" }}>{ls.errors.join("; ")}</div> : null}
      <ErrorBox error={error} />
      {isAdmin && d?.enabled && <button className="secondary small" disabled={d.scan_pending} onClick={scan}>{d.scan_pending ? "Scanning…" : "Scan now"}</button>}
    </div>
  );
}

function LinkDialog({ d, onClose, onDone }: { d: DiscoveredDevice; onClose: () => void; onDone: () => void }) {
  const [q, setQ] = useState(d.hostname || d.ip);
  const res = useData(() => api<AssetList>(`/api/assets${qs({ tenant_id: d.tenant_id, q, limit: 20 })}`), [q]);
  const [error, setError] = useState<unknown>(null);
  const link = async (a: Asset) => {
    try { await api(`/api/discovery/${d.id}/link`, { body: { asset_id: a.id } }); onDone(); } catch (e) { setError(e); }
  };
  return (
    <Modal title={`Link ${d.ip} to an existing asset`} onClose={onClose}>
      <Field label="Search assets of this tenant"><input value={q} onChange={(e) => setQ(e.target.value)} autoFocus /></Field>
      <ErrorBox error={res.error || error} />
      <div className="table-wrap" style={{ marginTop: 8 }}><table>
        <thead><tr><th>Tag</th><th>Name</th><th>IP</th><th>MAC</th><th /></tr></thead>
        <tbody>{(res.data?.items || []).map((a) => (
          <tr key={a.id}><td className="mono">{a.asset_tag}</td><td>{a.name}</td><td className="mono">{a.ip}</td><td className="mono">{a.mac}</td>
            <td><button className="small" onClick={() => link(a)}>Link</button></td></tr>
        ))}</tbody>
      </table></div>
      {!res.loading && !res.data?.items.length && <Empty>No matching assets</Empty>}
      <p className="muted small">IP / hostname differences are shown as suggested changes you can apply.</p>
    </Modal>
  );
}

function BulkAdd({ ids, onClose, onDone }: { ids: number[]; onClose: () => void; onDone: () => void }) {
  const [prefix, setPrefix] = useState("DISC-");
  const [error, setError] = useState<unknown>(null);
  const run = async () => {
    try { await api("/api/discovery/bulk-add", { body: { ids, tag_prefix: prefix } }); onDone(); } catch (e) { setError(e); }
  };
  return (
    <Modal title={`Add ${ids.length} device${ids.length === 1 ? "" : "s"} to assets`} onClose={onClose}>
      <p className="muted" style={{ marginTop: 0 }}>
        One asset per device, prefilled from discovery (name from hostname / SNMP, type, vendor, model, serial, IP, MAC, site).
        Asset tags are generated as <span className="mono">{prefix}0001</span>, <span className="mono">{prefix}0002</span>, … (skipping tags already in use).
      </p>
      <Field label="Asset tag prefix"><input value={prefix} onChange={(e) => setPrefix(e.target.value)} /></Field>
      <ErrorBox error={error} />
      <div className="actions"><button className="secondary" onClick={onClose}>Cancel</button><button disabled={!prefix.trim()} onClick={run}>Add to assets</button></div>
    </Modal>
  );
}
