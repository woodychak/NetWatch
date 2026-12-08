import { useState } from "react";
import { api, qs } from "../api";
import { dt } from "../fmt";
import { Field, useData } from "../components/ui";

interface A { id: number; ts: string; user_email: string; action: string; target_type: string; target_id: string; detail: Record<string, unknown>; ip: string }

export default function Audit() {
  const [action, setAction] = useState("");
  const rows = useData(() => api<A[]>(`/api/audit${qs({ action, limit: 300 })}`), [action]);
  return (
    <>
      <div className="page-head"><div><h1>Audit log</h1><p>Who changed what, when</p></div></div>
      <div className="card">
        <div className="filters"><Field label="Action contains"><input value={action} onChange={(e) => setAction(e.target.value)} placeholder="login, smtp, device…" /></Field></div>
        <div className="table-wrap"><table>
          <thead><tr><th>Time</th><th>Actor</th><th>Action</th><th>Target</th><th>Details</th><th>IP</th></tr></thead>
          <tbody>{(rows.data || []).map((a) => (
            <tr key={a.id}>
              <td className="nowrap mono">{dt(a.ts)}</td><td>{a.user_email}</td><td><span className="chip">{a.action}</span></td>
              <td className="nowrap">{a.target_type}{a.target_id && ` #${a.target_id}`}</td>
              <td className="msg" style={{ minWidth: 200 }}>{Object.keys(a.detail || {}).length ? JSON.stringify(a.detail) : ""}</td>
              <td className="mono">{a.ip}</td>
            </tr>
          ))}</tbody>
        </table></div>
      </div>
    </>
  );
}
