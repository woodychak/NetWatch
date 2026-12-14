import { Fragment, useState } from "react";
import { api } from "../api";
import { ErrorBox, useData } from "../components/ui";
import type { HostMapReport } from "../types";

interface HostEntry { id: number; hostname: string; ip: string; note: string }
interface HostList { site_id: number; version: number; count: number; max_entries: number; entries: HostEntry[]; reported: HostMapReport[] }
interface ImportResult {
  mode: "merge" | "replace"; dry_run: boolean; parsed: number; total_after: number; max_entries: number; version: number;
  added: { hostname: string; ip: string; note: string }[];
  updated: { hostname: string; ip: string; note: string; old: { ip: string; note: string } }[];
  unchanged: string[]; removed: string[]; problems: { line: number | null; text: string; error: string }[];
}

/** Whether each collector has applied the current host-mapping version (from its last heartbeat). */
export function HostMapStatus({ version, reported }: { version: number; reported: HostMapReport[] }) {
  if (!reported?.length) return <span className="muted small">no collector</span>;
  return (
    <>
      {reported.map((r) => (
        <div key={r.agent_id} className="muted small" title={`Collector ${r.version || "?"} · last heartbeat ${r.last_heartbeat ?? "never"}`}>
          {r.agent_name}:{" "}
          {r.applied == null ? "not reported (collector < 0.4.0)"
            : r.applied ? <span className="badge good">✓ applied v{version}</span>
            : <span className="badge warning">pending · has v{r.host_map_version}, current v{version}</span>}
        </div>
      ))}
    </>
  );
}

const EMPTY = { hostname: "", ip: "", note: "" };

export default function HostMappings({ siteId, onChanged }: { siteId: number; onChanged?: () => void }) {
  const list = useData(() => api<HostList>(`/api/sites/${siteId}/hosts`), [siteId]);
  const [edit, setEdit] = useState<{ id: number | null; hostname: string; ip: string; note: string } | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [paste, setPaste] = useState<{ text: string; mode: "merge" | "replace"; preview: ImportResult | null } | null>(null);
  const done = () => { setError(null); list.reload(); onChanged?.(); };

  const save = async () => {
    if (!edit) return;
    try {
      const body = { hostname: edit.hostname, ip: edit.ip, note: edit.note };
      if (edit.id == null) await api(`/api/sites/${siteId}/hosts`, { method: "POST", body });
      else await api(`/api/sites/${siteId}/hosts/${edit.id}`, { method: "PUT", body });
      setEdit(null);
      done();
    } catch (e) { setError(e); }
  };
  const remove = async (h: HostEntry) => {
    if (!confirm(`Delete the mapping ${h.hostname} → ${h.ip}?`)) return;
    try { await api(`/api/sites/${siteId}/hosts/${h.id}`, { method: "DELETE" }); done(); } catch (e) { setError(e); }
  };
  const runImport = async (dry_run: boolean) => {
    if (!paste) return;
    try {
      const r = await api<ImportResult>(`/api/sites/${siteId}/hosts/import`, { body: { text: paste.text, mode: paste.mode, dry_run } });
      if (dry_run) setPaste({ ...paste, preview: r });
      else { setPaste(null); done(); }
    } catch (e) { setError(e); }
  };

  const d = list.data;
  const editRow = (
    <tr>
      <td><input value={edit?.hostname ?? ""} placeholder="intranet.example.test" aria-label="Hostname" onChange={(e) => setEdit({ ...edit!, hostname: e.target.value })} /></td>
      <td><input value={edit?.ip ?? ""} placeholder="10.0.0.10 or 2001:db8::10" aria-label="IP address" onChange={(e) => setEdit({ ...edit!, ip: e.target.value })} /></td>
      <td><input value={edit?.note ?? ""} placeholder="optional" aria-label="Note" onChange={(e) => setEdit({ ...edit!, note: e.target.value })} /></td>
      <td className="nowrap"><button className="small" onClick={save}>Save</button> <button className="secondary small" onClick={() => setEdit(null)}>Cancel</button></td>
    </tr>
  );

  return (
    <div className="field full">
      <span>Host mappings {d && <span className="muted">· {d.count}/{d.max_entries} · version v{d.version}</span>}</span>
      <div className="seg-help">
        hostname → IP overrides used by this site's collector for its own checks (website monitors, SSL expiry, Redfish/SNMP device
        addresses). Applied in-process within ≈15 s; the collector host's /etc/hosts is not changed. HTTPS still uses the hostname for SNI,
        certificate validation and the Host header. Names without a mapping resolve normally (DNS, Docker extra_hosts).
      </div>
      {d && <div style={{ margin: "6px 0" }}><HostMapStatus version={d.version} reported={d.reported} /></div>}
      <ErrorBox error={list.error || error} />
      <div className="table-wrap"><table>
        <thead><tr><th>Hostname</th><th>IP address</th><th>Note</th><th /></tr></thead>
        <tbody>
          {(d?.entries || []).map((h) => edit?.id === h.id ? <Fragment key={h.id}>{editRow}</Fragment> : (
            <tr key={h.id}>
              <td className="mono">{h.hostname}</td><td className="mono">{h.ip}</td><td className="muted">{h.note}</td>
              <td className="nowrap">
                <button className="secondary small" onClick={() => { setError(null); setEdit({ ...h }); }}>Edit</button>{" "}
                <button className="secondary small" onClick={() => remove(h)}>Delete</button>
              </td>
            </tr>
          ))}
          {edit?.id === null && editRow}
          {!d?.entries.length && edit === null && <tr><td colSpan={4} className="muted">No host mappings — the collector uses normal DNS.</td></tr>}
        </tbody>
      </table></div>
      <div className="actions" style={{ justifyContent: "flex-start", marginTop: 8 }}>
        <button className="secondary small" disabled={edit !== null} onClick={() => { setError(null); setEdit({ id: null, ...EMPTY }); }}>Add mapping</button>
        <button className="secondary small" onClick={() => { setError(null); setPaste(paste ? null : { text: "", mode: "merge", preview: null }); }}>
          {paste ? "Close paste" : "Paste hosts file"}
        </button>
      </div>

      {paste && (
        <div className="card" style={{ marginTop: 8 }}>
          <textarea rows={8} style={{ width: "100%", fontFamily: "var(--mono, monospace)" }} aria-label="hosts file"
            placeholder={"# Windows hosts file format: IP, then one or more hostnames\n10.0.0.10   intranet.example.test   intranet   # comment becomes the note\n2001:db8::10  app.example.test"}
            value={paste.text} onChange={(e) => setPaste({ ...paste, text: e.target.value, preview: null })} />
          <div className="actions" style={{ justifyContent: "flex-start", alignItems: "center" }}>
            <label className="field check"><input type="radio" checked={paste.mode === "merge"} onChange={() => setPaste({ ...paste, mode: "merge", preview: null })} /> Merge (add / update)</label>
            <label className="field check"><input type="radio" checked={paste.mode === "replace"} onChange={() => setPaste({ ...paste, mode: "replace", preview: null })} /> Replace all</label>
            <button className="secondary small" disabled={!paste.text.trim()} onClick={() => runImport(true)}>Preview</button>
            <button className="small" disabled={!paste.preview || (!paste.preview.added.length && !paste.preview.updated.length && !paste.preview.removed.length)}
              onClick={() => runImport(false)}>Import</button>
          </div>
          {paste.preview && <ImportPreview r={paste.preview} />}
        </div>
      )}
    </div>
  );
}

function ImportPreview({ r }: { r: ImportResult }) {
  return (
    <div className="small" style={{ marginTop: 8 }}>
      <p style={{ margin: "4px 0" }}>
        {r.parsed} mapping{r.parsed === 1 ? "" : "s"} parsed · <b>{r.added.length}</b> to add · <b>{r.updated.length}</b> to update ·{" "}
        {r.unchanged.length} unchanged{r.mode === "replace" ? <> · <b>{r.removed.length}</b> to remove</> : null} · {r.total_after}/{r.max_entries} after import
      </p>
      <ul style={{ margin: 0, paddingLeft: 18 }}>
        {r.added.map((e) => <li key={`a-${e.hostname}`}>+ <span className="mono">{e.hostname} → {e.ip}</span>{e.note && <span className="muted"> · {e.note}</span>}</li>)}
        {r.updated.map((e) => <li key={`u-${e.hostname}`}>~ <span className="mono">{e.hostname}: {e.old.ip} → {e.ip}</span></li>)}
        {r.removed.map((h) => <li key={`r-${h}`}>− <span className="mono">{h}</span></li>)}
      </ul>
      {r.problems.length > 0 && (
        <div className="error" style={{ marginTop: 6 }}>
          {r.problems.length} line{r.problems.length === 1 ? "" : "s"} skipped:
          <ul style={{ margin: "4px 0 0", paddingLeft: 18 }}>
            {r.problems.slice(0, 20).map((p, i) => <li key={i}>{p.line != null ? `line ${p.line}: ` : ""}{p.error}</li>)}
          </ul>
        </div>
      )}
    </div>
  );
}
