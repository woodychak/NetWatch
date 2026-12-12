import { useState } from "react";
import { api } from "../api";
import { useAuth } from "../auth";
import { ago, dt } from "../fmt";
import { useLive } from "../live";
import { Empty, ErrorBox, Field, LogModeBadge, Modal, StatusBadge, useData, useTick } from "../components/ui";
import type { Agent, Site } from "../types";

interface Token { id: number; site_name: string; token_prefix: string; description: string; expires_at: string; max_uses: number; uses: number; valid: boolean; created_by: string }

export default function Agents() {
  useTick(5000);
  const { isAdmin } = useAuth();
  const agents = useData(() => api<Agent[]>("/api/agents"));
  const tokens = useData(() => (isAdmin ? api<Token[]>("/api/enrollment-tokens") : Promise.resolve([])));
  const sites = useData(() => api<Site[]>("/api/sites"));
  const [newTok, setNewTok] = useState(false);
  useLive("agent", (a: Partial<Agent> & { id: number }) => agents.setData((prev) => prev && prev.map((x) => (x.id === a.id ? { ...x, ...a } : x))));
  const revoke = async (a: Agent) => { if (confirm(`Revoke ${a.name}? It will no longer be able to send data.`)) { await api(`/api/agents/${a.id}/revoke`, { method: "POST" }); agents.reload(); } };
  const remove = async (a: Agent) => { if (confirm(`Delete ${a.name}?`)) { await api(`/api/agents/${a.id}`, { method: "DELETE" }); agents.reload(); } };
  return (
    <>
      <div className="page-head">
        <div><h1>Collectors</h1><p>Site agents connect outbound to central over mutual TLS. Upload sites buffer logs locally while offline; local-only sites keep raw logs on the collector and send only status and alerts</p></div>
        {isAdmin && <button onClick={() => setNewTok(true)}>New enrolment token</button>}
      </div>
      <div className="card">
        <div className="table-wrap"><table>
          <thead><tr><th>Collector</th><th>Status</th><th>Tenant / Site</th><th>Version</th><th>Last heartbeat</th><th>Log mode</th><th>Buffered</th><th>Forwarded</th><th>Certificate</th>{isAdmin && <th />}</tr></thead>
          <tbody>{(agents.data || []).map((a) => (
            <tr key={a.id}>
              <td><b>{a.name}</b><div className="muted">{a.hostname}</div></td>
              <td><StatusBadge status={a.status} /></td>
              <td>{a.tenant_name}<div className="muted">{a.site_name}</div></td>
              <td>{a.version || "—"}<div className="muted">config v{a.config_version_applied}</div></td>
              <td className="nowrap">{ago(a.last_heartbeat)}</td>
              <td>
                <LogModeBadge upload={a.effective_upload_logs} />
                {a.info?.log_mode && (a.info.log_mode === "upload") !== a.effective_upload_logs
                  ? <div className="muted">applying on next heartbeat…</div>
                  : !a.effective_upload_logs && <div className="muted">{(a.info?.local_logs_stored ?? 0).toLocaleString()} logs on collector · {(a.info?.local_alerts_sent ?? 0).toLocaleString()} alerts sent</div>}
              </td>
              <td>{a.buffer_depth.toLocaleString()} rows</td>
              <td>{(a.info?.rows_forwarded ?? 0).toLocaleString()}</td>
              <td className="mono" style={{ fontSize: 12 }}>{a.cert_fingerprint ? `${a.cert_fingerprint.slice(0, 16)}…` : "—"}<div className="muted">expires {a.cert_expires_at ? new Date(a.cert_expires_at).toLocaleDateString() : "—"}</div></td>
              {isAdmin && <td className="nowrap">{a.status !== "revoked" ? <button className="danger small" onClick={() => revoke(a)}>Revoke</button> : <button className="secondary small" onClick={() => remove(a)}>Delete</button>}</td>}
            </tr>
          ))}</tbody>
        </table></div>
        {agents.data?.length === 0 && <Empty>No collectors enrolled</Empty>}
      </div>
      {isAdmin && (
        <div className="card">
          <div className="card-head"><h2>Enrolment tokens</h2></div>
          <div className="table-wrap"><table>
            <thead><tr><th>Token</th><th>Site</th><th>Description</th><th>Uses</th><th>Expires</th><th>Valid</th><th /></tr></thead>
            <tbody>{(tokens.data || []).map((t) => (
              <tr key={t.id}>
                <td className="mono">{t.token_prefix}…</td><td>{t.site_name}</td><td>{t.description}</td><td>{t.uses} / {t.max_uses}</td>
                <td className="nowrap">{dt(t.expires_at)}</td><td>{t.valid ? <StatusBadge status="up" /> : <StatusBadge status="revoked" />}</td>
                <td>{t.valid && <button className="ghost small" onClick={async () => { await api(`/api/enrollment-tokens/${t.id}`, { method: "DELETE" }); tokens.reload(); }}>Revoke</button>}</td>
              </tr>
            ))}</tbody>
          </table></div>
        </div>
      )}
      {newTok && <TokenModal sites={sites.data || []} onClose={() => { setNewTok(false); tokens.reload(); }} />}
    </>
  );
}

function TokenModal({ sites, onClose }: { sites: Site[]; onClose: () => void }) {
  const [siteId, setSiteId] = useState(String(sites[0]?.id || ""));
  const [desc, setDesc] = useState("");
  const [ttl, setTtl] = useState(24);
  const [token, setToken] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);
  const create = async () => {
    try {
      const r = await api<{ token: string }>(`/api/sites/${siteId}/enrollment-tokens`, { body: { description: desc, ttl_hours: ttl, max_uses: 1 } });
      setToken(r.token);
    } catch (e) { setError(e); }
  };
  return (
    <Modal title="New enrolment token" onClose={onClose}>
      {token ? (
        <>
          <p>Copy this token now — it is shown only once. It can enrol one collector within {ttl} h.</p>
          <pre className="note mono" style={{ wordBreak: "break-all", whiteSpace: "pre-wrap" }}>{token}</pre>
          <p className="muted">Start the collector with <code>ENROLLMENT_TOKEN={token}</code> and <code>CENTRAL_URL=https://&lt;central&gt;:8443</code>.</p>
          <div className="actions"><button className="secondary" onClick={() => navigator.clipboard?.writeText(token)}>Copy</button><button onClick={onClose}>Done</button></div>
        </>
      ) : (
        <>
          <div className="form-grid">
            <Field label="Site"><select value={siteId} onChange={(e) => setSiteId(e.target.value)}>{sites.map((s) => <option key={s.id} value={s.id}>{s.tenant_name} / {s.name}</option>)}</select></Field>
            <Field label="Valid for (hours)"><input type="number" min={1} value={ttl} onChange={(e) => setTtl(Number(e.target.value))} /></Field>
            <div className="full"><Field label="Description"><input value={desc} onChange={(e) => setDesc(e.target.value)} placeholder="New collector VM in DC2" /></Field></div>
          </div>
          <ErrorBox error={error} />
          <div className="actions"><button className="secondary" onClick={onClose}>Cancel</button><button onClick={create}>Create token</button></div>
        </>
      )}
    </Modal>
  );
}
