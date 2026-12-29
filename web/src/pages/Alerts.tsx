import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api";
import { useAuth } from "../auth";
import { SEVERITIES, dt } from "../fmt";
import { useLive } from "../live";
import { Empty, ErrorBox, Field, Modal, StatusBadge, useData } from "../components/ui";
import type { AlertEvent, Site, Tenant } from "../types";

interface Rule { id: number; tenant_id: number | null; name: string; rule_type: string; keyword: string | null; max_severity: number | null; severity: string; cooldown_seconds: number; enabled: boolean }
interface Recipient { id: number; scope: "tenant" | "site" | "rule"; scope_id: number; scope_name: string | null; email: string }
interface TgRecipient extends Omit<Recipient, "email"> { chat_id: string }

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
      <div className="page-head"><div><h1>Alerts</h1><p>Alert history, rules and e-mail / Telegram recipients</p></div></div>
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

const SEVERITY_FILTERS: [string, string][] = [["", "All"], ["critical", "Critical"], ["warning", "Warning"], ["info", "Info"]];

/** Debounce a fast-changing value (the search box) so every keystroke does not hit the API. */
function useDebounced<T>(value: T, ms: number): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return v;
}

function Events() {
  const { isAdmin } = useAuth();
  const [q, setQ] = useState("");
  const [severity, setSeverity] = useState("");
  /** "" = everything; "t:<id>" = a whole tenant (admin); "s:<id>" = one site */
  const [scope, setScope] = useState("");
  const [unacked, setUnacked] = useState(false);
  const qDebounced = useDebounced(q.trim(), 300);
  const sites = useData(() => api<Site[]>("/api/sites"));
  const tenants = useData(() => (isAdmin ? api<Tenant[]>("/api/tenants") : Promise.resolve([] as Tenant[])), [isAdmin]);

  const query = useMemo(() => {
    const p = new URLSearchParams({ limit: "200" });
    if (qDebounced) p.set("q", qDebounced);
    if (severity) p.set("severity", severity);
    if (scope.startsWith("t:")) p.set("tenant_id", scope.slice(2));
    if (scope.startsWith("s:")) p.set("site_id", scope.slice(2));
    if (unacked) p.set("unacked", "true");
    return p.toString();
  }, [qDebounced, severity, scope, unacked]);
  const events = useData(() => api<AlertEvent[]>(`/api/alerts?${query}`), [query]);
  const [open, setOpen] = useState<AlertEvent | null>(null);
  useLive("alert", () => events.reload());

  // selection (admin only): reset whenever the filters change; drop rows that left the list (live reload)
  const [selected, setSelected] = useState<Set<number>>(new Set());
  useEffect(() => setSelected(new Set()), [query]);
  const rows = events.data || [];
  useEffect(() => {
    setSelected((cur) => {
      if (!cur.size) return cur;
      const visible = new Set(rows.map((e) => e.id));
      const next = new Set([...cur].filter((id) => visible.has(id)));
      return next.size === cur.size ? cur : next;
    });
  }, [events.data]); // eslint-disable-line react-hooks/exhaustive-deps
  const allSelected = rows.length > 0 && rows.every((e) => selected.has(e.id));
  const someSelected = selected.size > 0 && !allSelected;
  const headBox = useRef<HTMLInputElement>(null);
  useEffect(() => { if (headBox.current) headBox.current.indeterminate = someSelected; }, [someSelected]);
  const toggle = (id: number) => setSelected((cur) => {
    const next = new Set(cur);
    if (next.has(id)) next.delete(id); else next.add(id);
    return next;
  });
  const toggleAll = () => setSelected(allSelected ? new Set() : new Set(rows.map((e) => e.id)));

  const [confirmDelete, setConfirmDelete] = useState(false);
  const [busy, setBusy] = useState(false);
  const [bulkError, setBulkError] = useState<unknown>(null);
  const [notice, setNotice] = useState("");
  const bulk = async (action: "ack" | "delete") => {
    setBusy(true); setBulkError(null); setNotice("");
    try {
      const r = await api<{ acknowledged?: number; deleted?: number }>(`/api/alerts/${action}`, { body: { ids: [...selected] } });
      setNotice(action === "ack" ? `Acknowledged ${r.acknowledged ?? 0} alert(s)` : `Deleted ${r.deleted ?? 0} alert(s)`);
      setSelected(new Set());
      setConfirmDelete(false);
      events.reload();
    } catch (e) {
      setBulkError(e);
    } finally {
      setBusy(false);
    }
  };
  const ack = async (id: number) => { await api(`/api/alerts/${id}/ack`, { method: "POST" }); events.reload(); };

  const active = !!(q.trim() || severity || scope || unacked);
  const clear = () => { setQ(""); setSeverity(""); setScope(""); setUnacked(false); };
  const sitesOf = (tid: number) => (sites.data || []).filter((s) => s.tenant_id === tid);
  const cols = isAdmin ? 6 : 5;

  return (
    <div className="card">
      <div className="card-head">
        <h2>Alert events</h2>
        {isAdmin && selected.size > 0 && (
          <div className="toolbar">
            <span className="muted" style={{ fontSize: 12.5 }}>{selected.size} selected</span>
            <button className="secondary small" disabled={busy} onClick={() => bulk("ack")}>Acknowledge selected ({selected.size})</button>
            <button className="danger small" disabled={busy} onClick={() => setConfirmDelete(true)}>Delete selected ({selected.size})</button>
          </div>
        )}
      </div>
      <div className="filters alert-filters">
        <Field label="Search">
          <input type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search title / device / IP" aria-label="Search alerts" style={{ minWidth: 240 }} />
        </Field>
        <Field label="Severity">
          <select value={severity} onChange={(e) => setSeverity(e.target.value)} aria-label="Severity">
            {SEVERITY_FILTERS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
        </Field>
        {isAdmin ? (
          <Field label="Tenant / site">
            <select value={scope} onChange={(e) => setScope(e.target.value)} aria-label="Tenant or site">
              <option value="">All tenants</option>
              {(tenants.data || []).map((t) => (
                <optgroup key={t.id} label={t.name}>
                  <option value={`t:${t.id}`}>{t.name} — all sites</option>
                  {sitesOf(t.id).map((s) => <option key={s.id} value={`s:${s.id}`}>{t.name} / {s.name}</option>)}
                </optgroup>
              ))}
            </select>
          </Field>
        ) : (sites.data || []).length > 1 && (
          <Field label="Site">
            <select value={scope} onChange={(e) => setScope(e.target.value)} aria-label="Site">
              <option value="">All sites</option>
              {(sites.data || []).map((s) => <option key={s.id} value={`s:${s.id}`}>{s.name}</option>)}
            </select>
          </Field>
        )}
        <label className="field check" style={{ alignSelf: "center", marginTop: 18 }}>
          <input type="checkbox" checked={unacked} onChange={(e) => setUnacked(e.target.checked)} /> Unacknowledged only
        </label>
        {active && <button type="button" className="ghost small" style={{ alignSelf: "center", marginTop: 18 }} onClick={clear}>Clear filters</button>}
      </div>
      {notice && <div className="ok-msg">{notice}</div>}
      <ErrorBox error={events.error || bulkError} />
      <div className="table-wrap"><table>
        <thead><tr>
          {isAdmin && <th style={{ width: 28 }}><input ref={headBox} type="checkbox" checked={allSelected} onChange={toggleAll} disabled={!rows.length} aria-label="Select all visible alerts" /></th>}
          <th>Time</th><th>Severity</th><th>Alert</th><th>Notified</th><th />
        </tr></thead>
        <tbody>
          {rows.map((e) => (
            <tr key={e.id} className={`click${selected.has(e.id) ? " selected" : ""}`} onClick={() => setOpen(e)}>
              {isAdmin && <td onClick={(x) => x.stopPropagation()}><input type="checkbox" checked={selected.has(e.id)} onChange={() => toggle(e.id)} aria-label={`Select alert ${e.title}`} /></td>}
              <td className="nowrap mono">{dt(e.created_at)}</td>
              <td><StatusBadge status={e.severity} /></td>
              <td>{e.title}{e.origin === "collector" && <> <span className="badge muted" title="Keyword matched on the site collector (local-only site); the log line stays on site">matched on collector</span></>}</td>
              <td style={{ fontSize: 12.5 }}>
                {e.notified_to.length ? e.notified_to.join(", ") : <span className="muted">{e.notify_error || "pending"}</span>}
                {e.telegram_notified_to.length > 0 && <div>Telegram: {e.telegram_notified_to.join(", ")}</div>}
                {e.telegram_error && <div className="muted">Telegram failed: {e.telegram_error}</div>}
              </td>
              <td onClick={(x) => x.stopPropagation()} className="nowrap">
                {e.acknowledged ? <span className="muted">ack · {e.acknowledged_by}</span> : isAdmin && <button className="secondary small" onClick={() => ack(e.id)}>Acknowledge</button>}
              </td>
            </tr>
          ))}
          {events.data?.length === 0 && <tr><td colSpan={cols}><Empty>{active ? "No alerts match these filters" : "No alerts"}</Empty></td></tr>}
        </tbody>
      </table></div>
      {confirmDelete && (
        <Modal title={`Delete ${selected.size} alert${selected.size === 1 ? "" : "s"}?`} onClose={() => !busy && setConfirmDelete(false)}>
          <p>The selected alert events are permanently removed from the alert history. This cannot be undone; the deletion is recorded in the audit log.</p>
          <ErrorBox error={bulkError} />
          <div className="actions">
            <button className="secondary" disabled={busy} onClick={() => setConfirmDelete(false)}>Cancel</button>
            <button className="danger" disabled={busy} onClick={() => bulk("delete")}>{busy ? "Deleting…" : `Delete ${selected.size}`}</button>
          </div>
        </Modal>
      )}
      {open && (
        <Modal title={open.title} onClose={() => setOpen(null)}>
          <dl className="kv">
            <dt>Time</dt><dd>{dt(open.created_at)}</dd>
            <dt>Severity</dt><dd><StatusBadge status={open.severity} /></dd>
            <dt>Evaluated</dt><dd>{open.origin === "collector" ? "On the site collector (local-only logs)" : "Central"}</dd>
            <dt>E-mailed to</dt><dd>{open.notified_to.join(", ") || "—"}</dd>
            {open.notify_error && <><dt>E-mail error</dt><dd>{open.notify_error}</dd></>}
            {open.telegram_notified_to.length > 0 && <><dt>Telegram chats</dt><dd>{open.telegram_notified_to.join(", ")}</dd></>}
            {open.telegram_error && <><dt>Telegram error</dt><dd>{open.telegram_error}</dd></>}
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
  const chats = useData(() => api<TgRecipient[]>("/api/telegram-recipients"));
  const tenants = useData(() => api<Tenant[]>("/api/tenants"));
  const sites = useData(() => api<Site[]>("/api/sites"));
  const rules = useData(() => api<Rule[]>("/api/alert-rules"));
  const [scope, setScope] = useState<"tenant" | "site" | "rule">("tenant");
  const [scopeId, setScopeId] = useState("");
  const [channel, setChannel] = useState<"email" | "telegram">("email");
  const [address, setAddress] = useState("");
  const [error, setError] = useState<unknown>(null);
  const options = scope === "tenant" ? (tenants.data || []).map((t) => [t.id, t.name]) : scope === "site" ? (sites.data || []).map((s) => [s.id, `${s.tenant_name} / ${s.name}`]) : (rules.data || []).map((r) => [r.id, r.name]);
  const add = async () => {
    try {
      const target = { scope, scope_id: Number(scopeId || options[0]?.[0]) };
      if (channel === "email") { await api("/api/recipients", { body: { ...target, email: address } }); recips.reload(); }
      else { await api("/api/telegram-recipients", { body: { ...target, chat_id: address } }); chats.reload(); }
      setAddress(""); setError(null);
    } catch (e) { setError(e); }
  };
  const del = async (id: number) => { await api(`/api/recipients/${id}`, { method: "DELETE" }); recips.reload(); };
  const delChat = async (id: number) => { await api(`/api/telegram-recipients/${id}`, { method: "DELETE" }); chats.reload(); };
  const all = [
    ...(recips.data || []).map((r) => ({ key: `e${r.id}`, scope: r.scope, scope_name: r.scope_name, label: r.email, via: "e-mail", remove: () => del(r.id) })),
    ...(chats.data || []).map((r) => ({ key: `t${r.id}`, scope: r.scope, scope_name: r.scope_name, label: r.chat_id, via: "Telegram", remove: () => delChat(r.id) })),
  ];
  const groups: ["tenant" | "site" | "rule", string][] = [["tenant", "Per tenant"], ["site", "Per site"], ["rule", "Per alert rule"]];
  return (
    <>
      <div className="card">
        <div className="card-head"><h2>Add recipient</h2></div>
        <p className="note">An alert is sent to the union of its tenant's, site's and rule's recipients, by e-mail and (when enabled in Settings) Telegram. In local development all mail goes to Mailpit (<a href="http://127.0.0.1:8025" target="_blank" rel="noreferrer">127.0.0.1:8025</a>); Telegram messages go to the real Telegram service.</p>
        <div className="filters mt">
          <Field label="Level"><select value={scope} onChange={(e) => { setScope(e.target.value as any); setScopeId(""); }}><option value="tenant">Tenant</option><option value="site">Site</option><option value="rule">Alert rule</option></select></Field>
          <Field label={scope}><select value={scopeId} onChange={(e) => setScopeId(e.target.value)}>{options.map(([id, n]) => <option key={id} value={id}>{n}</option>)}</select></Field>
          <Field label="Channel"><select value={channel} onChange={(e) => { setChannel(e.target.value as any); setAddress(""); setError(null); }}><option value="email">E-mail</option><option value="telegram">Telegram</option></select></Field>
          {channel === "email"
            ? <Field label="E-mail address"><input type="email" value={address} onChange={(e) => setAddress(e.target.value)} placeholder="noc@customer.example.com" style={{ minWidth: 240 }} /></Field>
            : <Field label="Telegram chat ID" hint="User, group (negative) or channel ID, or @channelusername"><input value={address} onChange={(e) => setAddress(e.target.value)} placeholder="-1001234567890" spellCheck={false} style={{ minWidth: 240 }} /></Field>}
          <button onClick={add} disabled={!address.trim()}>Add</button>
        </div>
        <ErrorBox error={error} />
      </div>
      <div className="grid-3 mt">
        {groups.map(([g, label]) => (
          <div className="card" key={g} style={{ marginTop: 0 }}>
            <h3>{label}</h3>
            {all.filter((r) => r.scope === g).map((r) => (
              <div key={r.key} className="toolbar" style={{ justifyContent: "space-between", padding: "5px 0", borderBottom: "1px solid var(--line)" }}>
                <div><div>{r.label}</div><div className="muted" style={{ fontSize: 12 }}>{r.via} · {r.scope_name}</div></div>
                <button className="ghost small" onClick={r.remove} aria-label={`Remove ${r.label}`}>✕</button>
              </div>
            ))}
            {!all.some((r) => r.scope === g) && <Empty>None</Empty>}
          </div>
        ))}
      </div>
    </>
  );
}
