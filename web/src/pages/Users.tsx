import { useState } from "react";
import { api } from "../api";
import { ago } from "../fmt";
import { ErrorBox, Field, Modal, useData } from "../components/ui";
import type { Tenant } from "../types";

interface U { id: number; email: string; full_name: string; role: "admin" | "viewer"; tenant_id: number | null; active: boolean; last_login: string | null }

export default function Users() {
  const users = useData(() => api<U[]>("/api/users"));
  const tenants = useData(() => api<Tenant[]>("/api/tenants"));
  const [edit, setEdit] = useState<Partial<U> | null>(null);
  const tname = (id: number | null) => tenants.data?.find((t) => t.id === id)?.name;
  return (
    <>
      <div className="page-head"><div><h1>Users</h1><p>Zen IT admins see every tenant; customer viewers have read-only access to one tenant</p></div>
        <button onClick={() => setEdit({ role: "viewer", active: true, tenant_id: tenants.data?.[0]?.id })}>Add user</button></div>
      <div className="card">
        <div className="table-wrap"><table>
          <thead><tr><th>User</th><th>Role</th><th>Tenant</th><th>Status</th><th>Last login</th></tr></thead>
          <tbody>{(users.data || []).map((u) => (
            <tr key={u.id} className="click" onClick={() => setEdit(u)}>
              <td><b>{u.email}</b><div className="muted">{u.full_name}</div></td>
              <td>{u.role === "admin" ? "Zen IT admin" : "Customer read-only"}</td>
              <td>{u.role === "admin" ? <span className="muted">all</span> : tname(u.tenant_id)}</td>
              <td>{u.active ? "active" : "disabled"}</td><td>{ago(u.last_login)}</td>
            </tr>
          ))}</tbody>
        </table></div>
      </div>
      {edit && <UserForm u={edit} tenants={tenants.data || []} onClose={() => setEdit(null)} onSaved={() => { setEdit(null); users.reload(); }} />}
    </>
  );
}

function UserForm({ u, tenants, onClose, onSaved }: { u: Partial<U>; tenants: Tenant[]; onClose: () => void; onSaved: () => void }) {
  const [f, setF] = useState<any>({ ...u, password: "" });
  const [error, setError] = useState<unknown>(null);
  const set = (k: string) => (e: any) => setF({ ...f, [k]: e.target.type === "checkbox" ? e.target.checked : e.target.value });
  const save = async () => {
    try {
      const body = { email: f.email, full_name: f.full_name || "", role: f.role, tenant_id: f.role === "viewer" ? Number(f.tenant_id) : null, active: !!f.active, password: f.password || null };
      await api(u.id ? `/api/users/${u.id}` : "/api/users", { method: u.id ? "PUT" : "POST", body });
      onSaved();
    } catch (e) { setError(e); }
  };
  const del = async () => { if (confirm(`Delete ${u.email}?`)) { try { await api(`/api/users/${u.id}`, { method: "DELETE" }); onSaved(); } catch (e) { setError(e); } } };
  return (
    <Modal title={u.id ? `Edit ${u.email}` : "New user"} onClose={onClose}>
      <div className="form-grid">
        <Field label="E-mail"><input type="email" value={f.email || ""} onChange={set("email")} /></Field>
        <Field label="Full name"><input value={f.full_name || ""} onChange={set("full_name")} /></Field>
        <Field label="Role"><select value={f.role} onChange={set("role")}><option value="viewer">Customer read-only</option><option value="admin">Zen IT admin</option></select></Field>
        {f.role === "viewer" && <Field label="Tenant"><select value={f.tenant_id || ""} onChange={set("tenant_id")}>{tenants.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}</select></Field>}
        <Field label={u.id ? "New password (optional)" : "Password"} hint="at least 8 characters"><input type="password" value={f.password} onChange={set("password")} autoComplete="new-password" /></Field>
        <label className="field check"><input type="checkbox" checked={!!f.active} onChange={set("active")} /> Active</label>
      </div>
      <ErrorBox error={error} />
      <div className="actions">
        {u.id && <button className="danger" style={{ marginRight: "auto" }} onClick={del}>Delete</button>}
        <button className="secondary" onClick={onClose}>Cancel</button><button onClick={save}>Save</button>
      </div>
    </Modal>
  );
}
