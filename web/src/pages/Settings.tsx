import { useEffect, useState } from "react";
import { api } from "../api";
import { ErrorBox, Field, Modal, useData } from "../components/ui";
import type { Site, Tenant } from "../types";

interface Smtp { host: string; port: number; security: string; username: string; password_set: boolean; from_addr: string; enabled: boolean; allowed_hosts: string[] }

export default function Settings() {
  const [tab, setTab] = useState<"smtp" | "tenants">("smtp");
  return (
    <>
      <div className="page-head"><div><h1>Settings</h1><p>E-mail delivery, tenants and sites</p></div></div>
      <div className="tabs">
        <button className={tab === "smtp" ? "on" : ""} onClick={() => setTab("smtp")}>SMTP / e-mail</button>
        <button className={tab === "tenants" ? "on" : ""} onClick={() => setTab("tenants")}>Tenants & sites</button>
      </div>
      {tab === "smtp" ? <SmtpSettings /> : <TenantsSites />}
    </>
  );
}

function SmtpSettings() {
  const smtp = useData(() => api<Smtp>("/api/settings/smtp"));
  const [f, setF] = useState<any>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [testTo, setTestTo] = useState("test-recipient@example.com");
  const [busy, setBusy] = useState(false);
  useEffect(() => { if (smtp.data) setF({ ...smtp.data, password: "" }); }, [smtp.data]);
  if (!f) return <ErrorBox error={smtp.error} />;
  const set = (k: string) => (e: any) => setF({ ...f, [k]: e.target.type === "checkbox" ? e.target.checked : e.target.value });
  const save = async () => {
    setMsg(null); setError(null);
    try {
      await api("/api/settings/smtp", { method: "PUT", body: { host: f.host, port: Number(f.port), security: f.security, username: f.username, password: f.password === "" ? null : f.password, from_addr: f.from_addr, enabled: !!f.enabled } });
      setMsg("SMTP settings saved"); smtp.reload();
    } catch (e) { setError(e); }
  };
  const test = async () => {
    setMsg(null); setError(null); setBusy(true);
    try { const r = await api<{ message: string }>("/api/settings/smtp/test", { body: { to: testTo } }); setMsg(r.message); }
    catch (e) { setError(e); } finally { setBusy(false); }
  };
  return (
    <div className="grid-2">
      <div className="card" style={{ marginTop: 0 }}>
        <div className="card-head"><h2>SMTP server</h2></div>
        <div className="form-grid">
          <Field label="Host"><input value={f.host} onChange={set("host")} /></Field>
          <Field label="Port"><input type="number" value={f.port} onChange={set("port")} /></Field>
          <Field label="TLS"><select value={f.security} onChange={set("security")}><option value="none">None</option><option value="starttls">STARTTLS</option><option value="ssl">SSL/TLS (implicit)</option></select></Field>
          <Field label="From address"><input value={f.from_addr} onChange={set("from_addr")} /></Field>
          <Field label="Username"><input value={f.username} onChange={set("username")} autoComplete="off" /></Field>
          <Field label="Password" hint={smtp.data?.password_set ? "Stored (encrypted). Leave blank to keep." : undefined}><input type="password" value={f.password} onChange={set("password")} autoComplete="new-password" /></Field>
          <label className="field check full"><input type="checkbox" checked={!!f.enabled} onChange={set("enabled")} /> Send e-mail notifications</label>
        </div>
        <div className="actions"><button onClick={save}>Save settings</button></div>
      </div>
      <div className="card" style={{ marginTop: 0 }}>
        <div className="card-head"><h2>Send test email</h2></div>
        <div className="filters">
          <Field label="Recipient"><input type="email" value={testTo} onChange={(e) => setTestTo(e.target.value)} style={{ minWidth: 240 }} /></Field>
          <button onClick={test} disabled={busy}>{busy ? "Sending…" : "Send test email"}</button>
        </div>
        {msg && <div className="ok-msg">{msg}</div>}
        <ErrorBox error={error} />
        <p className="note mt">
          Development safety lock: the backend only talks to these SMTP hosts: <b>{smtp.data?.allowed_hosts.join(", ") || "any"}</b>.
          Mailpit captures every message locally — open <a href="http://127.0.0.1:8025" target="_blank" rel="noreferrer">127.0.0.1:8025</a> to read them. No mail is relayed to real addresses.
        </p>
      </div>
    </div>
  );
}

function TenantsSites() {
  const tenants = useData(() => api<Tenant[]>("/api/tenants"));
  const sites = useData(() => api<Site[]>("/api/sites"));
  const [editT, setEditT] = useState<Partial<Tenant> | null>(null);
  const [editS, setEditS] = useState<Partial<Site> | null>(null);
  return (
    <>
      <div className="card">
        <div className="card-head"><h2>Tenants</h2><button onClick={() => setEditT({ retention_days: 30 })}>Add tenant</button></div>
        <div className="table-wrap"><table>
          <thead><tr><th>Tenant</th><th>Log retention</th><th>Sites</th></tr></thead>
          <tbody>{(tenants.data || []).map((t) => (
            <tr key={t.id} className="click" onClick={() => setEditT(t)}><td><b>{t.name}</b></td><td>{t.retention_days} days</td><td>{(sites.data || []).filter((s) => s.tenant_id === t.id).map((s) => s.name).join(", ")}</td></tr>
          ))}</tbody>
        </table></div>
      </div>
      <div className="card">
        <div className="card-head"><h2>Sites</h2><button onClick={() => setEditS({ tenant_id: tenants.data?.[0]?.id, location: "" })}>Add site</button></div>
        <div className="table-wrap"><table>
          <thead><tr><th>Site</th><th>Tenant</th><th>Location</th><th>Config version</th></tr></thead>
          <tbody>{(sites.data || []).map((s) => (
            <tr key={s.id} className="click" onClick={() => setEditS(s)}><td><b>{s.name}</b></td><td>{s.tenant_name}</td><td>{s.location}</td><td>v{s.config_version}</td></tr>
          ))}</tbody>
        </table></div>
      </div>
      {editT && <SimpleForm title={editT.id ? "Edit tenant" : "New tenant"} path={editT.id ? `/api/tenants/${editT.id}` : "/api/tenants"} method={editT.id ? "PUT" : "POST"}
        initial={{ name: editT.name || "", retention_days: editT.retention_days || 30 }}
        fields={[["name", "Name", "text"], ["retention_days", "Log retention (days)", "number"]]}
        onDelete={editT.id ? `/api/tenants/${editT.id}` : undefined}
        onClose={() => setEditT(null)} onSaved={() => { setEditT(null); tenants.reload(); sites.reload(); }} />}
      {editS && <SimpleForm title={editS.id ? "Edit site" : "New site"} path={editS.id ? `/api/sites/${editS.id}` : "/api/sites"} method={editS.id ? "PUT" : "POST"}
        initial={{ tenant_id: editS.tenant_id, name: editS.name || "", location: editS.location || "" }}
        fields={[["tenant_id", "Tenant", (tenants.data || []).map((t) => [t.id, t.name])], ["name", "Name", "text"], ["location", "Location", "text"]]}
        onDelete={editS.id ? `/api/sites/${editS.id}` : undefined}
        onClose={() => setEditS(null)} onSaved={() => { setEditS(null); sites.reload(); }} />}
    </>
  );
}

export function SimpleForm({ title, path, method, initial, fields, onClose, onSaved, onDelete }: {
  title: string; path: string; method: string; initial: Record<string, any>;
  fields: [string, string, string | (string | number)[][]][]; onClose: () => void; onSaved: () => void; onDelete?: string;
}) {
  const [f, setF] = useState<Record<string, any>>(initial);
  const [error, setError] = useState<unknown>(null);
  const save = async () => {
    try {
      const body: Record<string, any> = {};
      fields.forEach(([k, , t]) => { body[k] = t === "number" || Array.isArray(t) ? Number(f[k]) : f[k]; });
      await api(path, { method, body });
      onSaved();
    } catch (e) { setError(e); }
  };
  const del = async () => {
    if (!onDelete || !confirm("Delete? Everything below it (sites, devices, agents) is removed too.")) return;
    try { await api(onDelete, { method: "DELETE" }); onSaved(); } catch (e) { setError(e); }
  };
  return (
    <Modal title={title} onClose={onClose}>
      <div className="form-grid">
        {fields.map(([k, label, t]) => (
          <Field key={k} label={label}>
            {Array.isArray(t)
              ? <select value={f[k]} onChange={(e) => setF({ ...f, [k]: e.target.value })}>{t.map(([v, n]) => <option key={v} value={v}>{n}</option>)}</select>
              : <input type={t} value={f[k]} onChange={(e) => setF({ ...f, [k]: e.target.value })} />}
          </Field>
        ))}
      </div>
      <ErrorBox error={error} />
      <div className="actions">
        {onDelete && <button className="danger" style={{ marginRight: "auto" }} onClick={del}>Delete</button>}
        <button className="secondary" onClick={onClose}>Cancel</button><button onClick={save}>Save</button>
      </div>
    </Modal>
  );
}
