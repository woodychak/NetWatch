import { useEffect, useState } from "react";
import { api } from "../api";
import { ago } from "../fmt";
import { ErrorBox, useData } from "../components/ui";
import type { DiscoverySettings } from "../types";

const INTERVALS: [number, string][] = [[0, "Manual only (Scan now)"], [60, "Every hour"], [360, "Every 6 hours"],
  [720, "Every 12 hours"], [1440, "Daily"], [10080, "Weekly"]];

/** Site settings → Network discovery. The SNMP community is write-only: shown masked, can be replaced or cleared. */
export default function DiscoverySettingsPanel({ siteId }: { siteId: number }) {
  const st = useData(() => api<DiscoverySettings>(`/api/sites/${siteId}/discovery`), [siteId]);
  const [v, setV] = useState({ enabled: false, subnets: "", interval_minutes: 1440, ports: "", community: "", clear: false, auto_update_assets: false });
  const [error, setError] = useState<unknown>(null);
  const [saved, setSaved] = useState("");
  useEffect(() => {
    const d = st.data;
    if (d) setV({ enabled: d.enabled, subnets: d.subnets.join("\n"), interval_minutes: d.interval_minutes, ports: d.ports.join(", "),
      community: "", clear: false, auto_update_assets: d.auto_update_assets });
  }, [st.data]);
  const d = st.data;
  const save = async () => {
    setError(null); setSaved("");
    try {
      const ports = v.ports.split(/[\s,]+/).filter(Boolean).map(Number);
      if (ports.some((p) => !Number.isInteger(p))) throw new Error("Ports must be numbers, e.g. 8080, 5060");
      const body: Record<string, unknown> = {
        enabled: v.enabled, subnets: v.subnets.split(/[\s,]+/).filter(Boolean), interval_minutes: Number(v.interval_minutes),
        ports, auto_update_assets: v.auto_update_assets,
      };
      if (v.clear) body.snmp_community = "";
      else if (v.community) body.snmp_community = v.community;  // omitted = keep the stored one
      st.setData(await api<DiscoverySettings>(`/api/sites/${siteId}/discovery`, { method: "PUT", body }));
      setSaved("Saved — the collector applies it within ≈15 s");
    } catch (e) { setError(e); }
  };
  const scan = async () => {
    setError(null);
    try { st.setData(await api<DiscoverySettings>(`/api/sites/${siteId}/discovery/scan`, { method: "POST" })); setSaved("Scan requested"); }
    catch (e) { setError(e); }
  };
  if (!d) return <div className="field full"><span>Network discovery</span><ErrorBox error={st.error} /></div>;
  return (
    <div className="field full">
      <span>Network discovery</span>
      <div className="seg-help">
        The site collector scans these subnets (ping + ARP, MAC vendor, reverse DNS, a few TCP ports, SNMP if a community is set)
        and lists what it finds under <i>Assets → Discovery</i>. Each subnet at most /{d.max_prefix}; scans are rate-limited.
        MACs are only visible for subnets on the collector's own LAN segment (routed / other VLANs: IP only).
      </div>
      <label className="field check" style={{ marginTop: 6 }}><input type="checkbox" checked={v.enabled} onChange={(e) => setV({ ...v, enabled: e.target.checked })} /> Enabled</label>
      <div className="form-grid" style={{ marginTop: 6 }}>
        <label className="field"><span>Subnets (CIDR, one per line)</span>
          <textarea rows={3} className="mono" value={v.subnets} placeholder={"192.168.10.0/24\n10.20.0.0/22"} onChange={(e) => setV({ ...v, subnets: e.target.value })} /></label>
        <div>
          <label className="field"><span>Schedule</span>
            <select value={v.interval_minutes} onChange={(e) => setV({ ...v, interval_minutes: Number(e.target.value) })}>
              {INTERVALS.map(([m, l]) => <option key={m} value={m}>{l}</option>)}
              {!INTERVALS.some(([m]) => m === v.interval_minutes) && <option value={v.interval_minutes}>Every {v.interval_minutes} min</option>}
            </select></label>
          <label className="field" style={{ marginTop: 8 }}><span>Extra TCP ports</span>
            <input value={v.ports} placeholder="e.g. 8080, 5060" onChange={(e) => setV({ ...v, ports: e.target.value })} />
            <small>always probed: {d.default_ports.join(", ")}</small></label>
        </div>
        <label className="field"><span>SNMP v2c community (optional)</span>
          <input type="password" autoComplete="new-password" value={v.community} disabled={v.clear}
            placeholder={d.snmp_community_masked ? `${d.snmp_community_masked} (set — type to replace)` : "not set"}
            onChange={(e) => setV({ ...v, community: e.target.value })} />
          <small>stored encrypted; never shown again{d.snmp_community_set && <> · <label><input type="checkbox" checked={v.clear} onChange={(e) => setV({ ...v, clear: e.target.checked, community: "" })} /> clear it</label></>}</small>
        </label>
        <label className="field check" style={{ alignSelf: "end" }}><input type="checkbox" checked={v.auto_update_assets} onChange={(e) => setV({ ...v, auto_update_assets: e.target.checked })} />
          Update matched assets' IP / hostname automatically (otherwise suggested)</label>
      </div>
      <div className="seg-help">
        {d.scan_pending ? "Scan requested — waiting for the collector." : d.last_scan
          ? `Last scan ${ago(d.last_scan.at)} by ${d.last_scan.agent}: ${d.last_scan.found} live of ${d.last_scan.hosts_scanned} addresses, ${d.last_scan.new} new.`
          : "Not scanned yet."}
      </div>
      <ErrorBox error={error} />
      <div className="actions" style={{ justifyContent: "flex-start", marginTop: 8 }}>
        <button className="secondary small" onClick={save}>Save discovery settings</button>
        <button className="secondary small" disabled={!d.enabled || !d.subnets.length || d.scan_pending} onClick={scan}>Scan now</button>
        {saved && <span className="muted small" style={{ alignSelf: "center" }}>{saved}</span>}
      </div>
    </div>
  );
}
