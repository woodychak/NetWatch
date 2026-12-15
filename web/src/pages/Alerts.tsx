import { useState } from "react";
import { api } from "../api";
import { useAuth } from "../auth";
import { SEVERITIES, dt } from "../fmt";
import { useLive } from "../live";
import { Empty, ErrorBox, Field, Modal, StatusBadge, useData } from "../components/ui";
import type { AlertEvent, Site, Tenant } from "../types";

interface Rule { id: number; tenant_id: number | null; name: string; rule_type: string; keyword: string | null; max_severity: number | null; severity: string; cooldown_seconds: number; enabled: boolean }
interface Recipient { id: number; scope: "tenant" | "site" | "rule"; scope_id: number; scope_name: string | null; email: string }

const RULE_TYPES: Record<string, string> = {
  device_offline: "Device offline / recovered", keyword: "Log keyword", agent_offline: "Collector offline",
  website_down: "Website down / recovered", ssl_expiry: "SSL certificate expiry",
  component_health: "Hardware component failure / degraded",
};

export default function Alerts() {
  const { isAdmin } = useAuth();
  const [tab, setTab] = useState<"events" | "rules" | "recipients">("events");
  return (
    <>
      <div className="page-head"><div><h1>Alerts</h1><p>Alert history, rules and e-mail recipients</p></div></div>
      {isAdmin && (
        <div className="tabs">
          <button className={tab === "events" ? "on" : ""} onClick={() => setTab("events")}>Events</button>
          <button className={tab === "rules" ? "on" : ""} onClick={() => setTab("rules")}>Rules</button>
          <button className={tab === "recipients" ? "on" : ""} onClick={() => setTab("recipients")}>Recipients</button>
        </div>
      )}
      {tab === "events" && <Events />}
      {tab === "rules" && isAdmin && <Rules />}
      {tab === "recipients" && isAdmin && <Recipients />}
    </>
  );
}

function Events() {
  const { isAdmin } = useAuth();
  const [unacked, setUnacked] = useState(false);
  const events = useData(() => api<AlertEvent[]>(`/api/alerts?limit=200${unacked ? "&unacked=true" : ""}`), [unacked]);
  const [open, setOpen] = useState<AlertEvent | null>(null);
  useLive("alert", () => events.reload());
  const ack = async (id: number) => { await api(`/api/alerts/${id}/ack`, { method: "POST" }); events.reload(); };
  return (
    <div className="card">
      <div className="card-head">
        <h2>Alert events</h2>
        <label className="field check"><input type="checkbox" checked={unacked} onChange={(e) => setUnacked(e.target.checked)} /> Unacknowledged only</label>
      </div>
      <ErrorBox error={events.error} />
      <div className="table-wrap"><table>
        <thead><tr><th>Time</th><th>Severity</th><th>Alert</th><th>E-mailed to</th><th /></tr></thead>
        <tbody>
          {(events.data || []).map((e) => (
            <tr key={e.id} className="click" onClick={() => setOpen(e)}>
              <td className="nowrap mono">{dt(e.created_at)}</td>
              <td><StatusBadge status={e.severity} /></td>
              <td>{e.title}{e.origin === "collector" && <> <span className="badge muted" title="Keyword matched on the site collector (local-only site); the log line stays on site">matched on collector</span></>}</td>
              <td style={{ fontSize: 12.5 }}>{e.notified_to.length ? e.notified_to.join(", ") : <span className="muted">{e.notify_error || "pending"}</span>}</td>
              <td onClick={(x) => x.stopPropagation()} className="nowrap">
                {e.acknowledged ? <span className="muted">ack · {e.acknowledged_by}</span> : isAdmin && <button className="secondary small" onClick={() => ack(e.id)}>Acknowledge</button>}
              </td>
            </tr>
          ))}
        </tbody>
      </table></div>
      {events.data?.length === 0 && <Empty>No alerts</Empty>}
      {open && (
        <Modal title={open.title} onClose={() => setOpen(null)}>
          <dl className="kv">
            <dt>Time</dt><dd>{dt(open.created_at)}</dd>
            <dt>Severity</dt><dd><StatusBadge status={open.severity} /></dd>
            <dt>Evaluated</dt><dd>{open.origin === "collector" ? "On the site collector (local-only logs)" : "Central"}</dd>
            <dt>E-mailed to</dt><dd>{open.notified_to.join(", ") || "—"}</dd>
            {open.notify_error && <><dt>E-mail error</dt><dd>{open.notify_error}</dd></>}
          </dl>
          <pre className="note mono" style={{ whiteSpace: "pre-wrap", marginTop: 12 }}>{open.message}</pre>
        </Modal>
      )}
    </div>
  );
}

function Rules() {
  const rules = useData(() => api<Rule[]>("/api/alert-rules"));
  const tenants = useData(() => api<Tenant[]>("/api/tenants"));
  const [edit, setEdit] = useState<Partial<Rule> | null>(null);
  const tname = (id: number | null) => (id ? tenants.data?.find((t) => t.id === id)?.name : "All tenants");
  return (
    <div className="card">
      <div className="card-head"><h2>Alert rules</h2><button onClick={() => setEdit({ rule_type: "keyword", severity: "warning", cooldown_seconds: 300, enabled: true, tenant_id: null })}>Add rule</button></div>
      <div className="table-wrap"><table>
        <thead><tr><th>Name</th><th>Type</th><th>Condition</th><th>Scope</th><th>Severity</th><th>Cooldown</th><th>Enabled</th></tr></thead>
        <tbody>{(rules.data || []).map((r) => (
          <tr key={r.id} className="click" onClick={() => setEdit(r)}>
            <td><b>{r.name}</b></td><td>{RULE_TYPES[r.rule_type]}</td>
            <td>{r.rule_type === "keyword" ? <>message contains “{r.keyword}”{r.max_severity !== null && <> and severity ≤ {SEVERITIES[r.max_severity]}</>}</> : <span className="muted">—</span>}</td>
            <td>{tname(r.tenant_id)}</td><td><StatusBadge status={r.severity} /></td><td>{r.cooldown_seconds}s</td><td>{r.enabled ? "yes" : "no"}</td>
          </tr>
        ))}</tbody>
      </table></div>
      <p className="muted" style={{ fontSize: 12.5 }}>Website alerts use each URL's own down-duration threshold; SSL reminders use each URL's reminder window.</p>
      {edit && <RuleForm rule={edit} tenants={tenants.data || []} onClose={() => setEdit(null)} onSaved={() => { setEdit(null); rules.reload(); }} />}
    </div>
  );
}

function RuleForm({ rule, tenants, onClose, onSaved }: { rule: Partial<Rule>; tenants: Tenant[]; onClose: () => void; onSaved: () => void }) {
  const [f, setF] = useState<any>({ ...rule, keyword: rule.keyword || "", max_severity: rule.max_severity ?? "", tenant_id: rule.tenant_id ?? "" });
  const [error, setError] = useState<unknown>(null);
  const set = (k: string) => (e: any) => setF({ ...f, [k]: e.target.type === "checkbox" ? e.target.checked : e.target.value });
  const save = async () => {
    try {
      const body = { name: f.name, rule_type: f.rule_type, keyword: f.keyword || null, max_severity: f.max_severity === "" ? null : Number(f.max_severity),
        severity: f.severity, cooldown_seconds: Number(f.cooldown_seconds), enabled: !!f.enabled, tenant_id: f.tenant_id === "" ? null : Number(f.tenant_id) };
      await api(rule.id ? `/api/alert-rules/${rule.id}` : "/api/alert-rules", { method: rule.id ? "PUT" : "POST", body });
      onSaved();
    } catch (e) { setError(e); }
  };
  const del = async () => { if (confirm("Delete rule?")) { await api(`/api/alert-rules/${rule.id}`, { method: "DELETE" }); onSaved(); } };
  return (
    <Modal title={rule.id ? "Edit rule" : "New rule"} onClose={onClose}>
      <div className="form-grid">
        <div className="full"><Field label="Name"><input value={f.name || ""} onChange={set("name")} /></Field></div>
        <Field label="Type"><select value={f.rule_type} onChange={set("rule_type")}>{Object.entries(RULE_TYPES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></Field>
        <Field label="Applies to"><select value={f.tenant_id} onChange={set("tenant_id")}><option value="">All tenants</option>{tenants.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}</select></Field>
        {f.rule_type === "keyword" && <>
          <Field label="Keyword (case-insensitive)"><input value={f.keyword} onChange={set("keyword")} placeholder="PSU failure" /></Field>
          <Field label="Only at severity"><select value={f.max_severity} onChange={set("max_severity")}><option value="">Any</option>{SEVERITIES.map((s, i) => <option key={s} value={i}>{s} or worse</option>)}</select></Field>
        </>}
        <Field label="Alert severity"><select value={f.severity} onChange={set("severity")}>{["critical", "warning", "info"].map((s) => <option key={s}>{s}</option>)}</select></Field>
        <Field label="Cooldown (s)" hint="per device; suppresses repeats"><input type="number" value={f.cooldown_seconds} onChange={set("cooldown_seconds")} /></Field>
        <label className="field check"><input type="checkbox" checked={!!f.enabled} onChange={set("enabled")} /> Enabled</label>
      </div>
      <ErrorBox error={error} />
      <div className="actions">
        {rule.id && <button className="danger" style={{ marginRight: "auto" }} onClick={del}>Delete</button>}
        <button className="secondary" onClick={onClose}>Cancel</button><button onClick={save}>Save</button>
      </div>
    </Modal>
  );
}

function Recipients() {
  const recips = useData(() => api<Recipient[]>("/api/recipients"));
  const tenants = useData(() => api<Tenant[]>("/api/tenants"));
  const sites = useData(() => api<Site[]>("/api/sites"));
  const rules = useData(() => api<Rule[]>("/api/alert-rules"));
  const [scope, setScope] = useState<"tenant" | "site" | "rule">("tenant");
  const [scopeId, setScopeId] = useState("");
  const [email, setEmail] = useState("");
  const [error, setError] = useState<unknown>(null);
  const options = scope === "tenant" ? (tenants.data || []).map((t) => [t.id, t.name]) : scope === "site" ? (sites.data || []).map((s) => [s.id, `${s.tenant_name} / ${s.name}`]) : (rules.data || []).map((r) => [r.id, r.name]);
  const add = async () => {
    try {
      await api("/api/recipients", { body: { scope, scope_id: Number(scopeId || options[0]?.[0]), email } });
      setEmail(""); setError(null); recips.reload();
    } catch (e) { setError(e); }
  };
  const del = async (id: number) => { await api(`/api/recipients/${id}`, { method: "DELETE" }); recips.reload(); };
  const groups: ["tenant" | "site" | "rule", string][] = [["tenant", "Per tenant"], ["site", "Per site"], ["rule", "Per alert rule"]];
  return (
    <>
      <div className="card">
        <div className="card-head"><h2>Add recipient</h2></div>
        <p className="note">An alert is e-mailed to the union of its tenant's, site's and rule's recipients. In local development all mail goes to Mailpit (<a href="http://127.0.0.1:8025" target="_blank" rel="noreferrer">127.0.0.1:8025</a>) — nothing leaves your machine.</p>
        <div className="filters mt">
          <Field label="Level"><select value={scope} onChange={(e) => { setScope(e.target.value as any); setScopeId(""); }}><option value="tenant">Tenant</option><option value="site">Site</option><option value="rule">Alert rule</option></select></Field>
          <Field label={scope}><select value={scopeId} onChange={(e) => setScopeId(e.target.value)}>{options.map(([id, n]) => <option key={id} value={id}>{n}</option>)}</select></Field>
          <Field label="E-mail address"><input type="email" value={email} onChange={(e) => setEmail(e.target.value)} placeholder="noc@customer.example.com" style={{ minWidth: 240 }} /></Field>
          <button onClick={add} disabled={!email}>Add</button>
        </div>
        <ErrorBox error={error} />
      </div>
      <div className="grid-3 mt">
        {groups.map(([g, label]) => (
          <div className="card" key={g} style={{ marginTop: 0 }}>
            <h3>{label}</h3>
            {(recips.data || []).filter((r) => r.scope === g).map((r) => (
              <div key={r.id} className="toolbar" style={{ justifyContent: "space-between", padding: "5px 0", borderBottom: "1px solid var(--line)" }}>
                <div><div>{r.email}</div><div className="muted" style={{ fontSize: 12 }}>{r.scope_name}</div></div>
                <button className="ghost small" onClick={() => del(r.id)} aria-label={`Remove ${r.email}`}>✕</button>
              </div>
            ))}
            {!(recips.data || []).some((r) => r.scope === g) && <Empty>None</Empty>}
          </div>
        ))}
      </div>
    </>
  );
}
