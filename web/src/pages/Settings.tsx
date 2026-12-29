import { type ReactNode, useEffect, useState } from "react";
import { api } from "../api";
import { ErrorBox, Field, LogModeBadge, Modal, useData } from "../components/ui";
import HostMappings, { HostMapStatus } from "./HostMappings";
import DiscoverySettingsPanel from "./DiscoverySettings";
import type { Site, Tenant } from "../types";

interface Smtp { host: string; port: number; security: string; username: string; password_set: boolean; from_addr: string; enabled: boolean; allowed_hosts: string[] }
interface Telegram { enabled: boolean; token_set: boolean }

export default function Settings() {
  const [tab, setTab] = useState<"smtp" | "tenants">("smtp");
  return (
    <>
      <div className="page-head"><div><h1>Settings</h1><p>E-mail and Telegram delivery, tenants and sites</p></div></div>
      <div className="tabs">
        <button className={tab === "smtp" ? "on" : ""} onClick={() => setTab("smtp")}>E-mail & Telegram</button>
        <button className={tab === "tenants" ? "on" : ""} onClick={() => setTab("tenants")}>Tenants & sites</button>
      </div>
      {tab === "smtp" ? <><SmtpSettings /><TelegramSettings /></> : <TenantsSites />}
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

function TelegramSettings() {
  const cfg = useData(() => api<Telegram>("/api/settings/telegram"));
  const [enabled, setEnabled] = useState(false);
  const [token, setToken] = useState("");
  const [clear, setClear] = useState(false);
  const [chatId, setChatId] = useState("");
  const [msg, setMsg] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => { if (cfg.data) setEnabled(cfg.data.enabled); }, [cfg.data]);
  if (!cfg.data) return <ErrorBox error={cfg.error} />;
  const save = async () => {
    setMsg(null); setError(null);
    try {
      await api("/api/settings/telegram", { method: "PUT", body: { enabled, bot_token: token.trim() || null, clear_token: clear } });
      setToken(""); setClear(false); setMsg("Telegram settings saved"); cfg.reload();
    } catch (e) { setError(e); }
  };
  const test = async () => {
    setMsg(null); setError(null); setBusy(true);
    try { const r = await api<{ message: string }>("/api/settings/telegram/test", { body: { chat_id: chatId } }); setMsg(r.message); }
    catch (e) { setError(e); } finally { setBusy(false); }
  };
  return (
    <div className="grid-2 mt">
      <div className="card" style={{ marginTop: 0 }}>
        <div className="card-head"><h2>Telegram bot</h2></div>
        <div className="form-grid">
          <div className="full"><Field label="Bot token" hint={cfg.data.token_set ? "Stored (encrypted). Leave blank to keep." : "From @BotFather, like 123456789:AA…; stored encrypted and never shown again."}>
            <input type="password" value={token} onChange={(e) => setToken(e.target.value)} disabled={clear} autoComplete="new-password" spellCheck={false} />
          </Field></div>
          {cfg.data.token_set && <label className="field check full"><input type="checkbox" checked={clear} onChange={(e) => { setClear(e.target.checked); if (e.target.checked) { setToken(""); setEnabled(false); } }} /> Remove the stored token</label>}
          <label className="field check full"><input type="checkbox" checked={enabled} disabled={clear} onChange={(e) => setEnabled(e.target.checked)} /> Send Telegram notifications</label>
        </div>
        <div className="actions"><button onClick={save}>Save settings</button></div>
      </div>
      <div className="card" style={{ marginTop: 0 }}>
        <div className="card-head"><h2>Send test Telegram message</h2></div>
        <div className="filters">
          <Field label="Chat ID"><input value={chatId} onChange={(e) => setChatId(e.target.value)} placeholder="-1001234567890 or @channel" spellCheck={false} style={{ minWidth: 240 }} /></Field>
          <button onClick={test} disabled={busy || !chatId.trim() || !cfg.data.token_set}>{busy ? "Sending…" : "Send test Telegram message"}</button>
        </div>
        {msg && <div className="ok-msg">{msg}</div>}
        <ErrorBox error={error} />
        <p className="note mt">
          The test uses the saved token. Add the bot to the group or channel first (a user must press Start in the bot's chat).
          Choose which chats receive alerts per tenant, site or rule in <b>Alerts → Recipients</b>. Alert text is sent to Telegram's servers.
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
  const reload = () => { tenants.reload(); sites.reload(); };
  return (
    <>
      <div className="card">
        <div className="card-head"><h2>Tenants</h2><button onClick={() => setEditT({ retention_days: 30, upload_logs: false })}>Add tenant</button></div>
        <div className="table-wrap"><table>
          <thead><tr><th>Tenant</th><th>Log mode (default for sites)</th><th>Central log retention</th><th>Sites</th></tr></thead>
          <tbody>{(tenants.data || []).map((t) => (
            <tr key={t.id} className="click" onClick={() => setEditT(t)}>
              <td><b>{t.name}</b></td><td><LogModeBadge upload={t.upload_logs} /></td>
              <td>{t.upload_logs ? `${t.retention_days} days` : <span className="muted">{t.retention_days} days (unused while local-only)</span>}</td>
              <td>{(sites.data || []).filter((s) => s.tenant_id === t.id).map((s) => s.name).join(", ")}</td>
            </tr>
          ))}</tbody>
        </table></div>
      </div>
      <div className="card">
        <div className="card-head"><h2>Sites</h2><button onClick={() => setEditS({ tenant_id: tenants.data?.[0]?.id, location: "", upload_logs: null })}>Add site</button></div>
        <div className="table-wrap"><table>
          <thead><tr><th>Site</th><th>Tenant</th><th>Effective log mode</th><th>Local log retention</th><th>Host mappings</th><th>Location</th><th>Config version</th></tr></thead>
          <tbody>{(sites.data || []).map((s) => (
            <tr key={s.id} className="click" onClick={() => setEditS(s)}>
              <td><b>{s.name}</b></td><td>{s.tenant_name}</td>
              <td><LogModeBadge upload={s.effective_upload_logs} inherited={s.upload_logs === null} /></td>
              <td><RetentionCell s={s} /></td>
              <td><div>{s.host_map_count ? `${s.host_map_count} · v${s.host_map_version}` : <span className="muted">none</span>}</div>
                {(s.host_map_count || s.host_map_version > 0) ? <HostMapStatus version={s.host_map_version} reported={s.host_map_reported} /> : null}</td>
              <td>{s.location}</td><td>v{s.config_version}</td>
            </tr>
          ))}</tbody>
        </table></div>
        <p className="note mt">
          <b>Local-only</b>: raw syslog stays on the site collector (local SQLite with retention). Central still receives device health,
          website checks, heartbeats and keyword alerts matched on the collector — never the log lines. <b>Upload logs</b>: logs are
          forwarded to central and searchable under <i>Logs</i>. Changes reach the collector on its next heartbeat (≈15 s).
        </p>
      </div>
      {editT && <TenantForm t={editT} onClose={() => setEditT(null)} onSaved={() => { setEditT(null); reload(); }} />}
      {editS && <SiteForm s={editS} tenants={tenants.data || []} onClose={() => setEditS(null)} onSaved={() => { setEditS(null); reload(); }} onChanged={reload} />}
    </>
  );
}

const fmtRows = (n: number) => n.toLocaleString();

/** Configured value (or "collector default") plus what each collector last reported. */
function RetentionCell({ s }: { s: Site }) {
  const configured = s.local_log_retention_days == null && s.local_log_max_rows == null
    ? <span className="muted">Collector default</span>
    : <>{s.local_log_retention_days != null ? `${s.local_log_retention_days} d` : "default d"} · {s.local_log_max_rows != null ? `${fmtRows(s.local_log_max_rows)} rows` : "default rows"}</>;
  return (
    <div>
      <div>{configured}</div>
      <ReportedRetention reported={s.local_log_retention_reported} />
    </div>
  );
}

function ReportedRetention({ reported }: { reported: Site["local_log_retention_reported"] }) {
  if (!reported?.length) return <div className="muted small">no collector</div>;
  return (
    <>
      {reported.map((r) => (
        <div key={r.agent_id} className="muted small" title={`Last heartbeat ${r.last_heartbeat ?? "never"} · collector ${r.version || "?"}`}>
          {r.agent_name}: {r.retention_days != null && r.max_rows != null
            ? `${r.retention_days} d · ${fmtRows(r.max_rows)} rows (${r.source === "central" ? "from central" : "collector default"})`
            : "not reported (collector < 0.3.0)"}
        </div>
      ))}
    </>
  );
}

function Seg<T extends string | number | boolean | null>({ value, options, onChange }: { value: T; options: [T, string][]; onChange: (v: T) => void }) {
  return (
    <div className="seg" role="radiogroup">
      {options.map(([v, label]) => (
        <button key={String(v)} type="button" role="radio" aria-checked={value === v} className={value === v ? "on" : ""} onClick={() => onChange(v)}>{label}</button>
      ))}
    </div>
  );
}

function FormShell({ title, error, onClose, onSave, onDelete, children, wide }: {
  title: string; error: unknown; onClose: () => void; onSave: () => void; onDelete?: () => void; children: ReactNode; wide?: boolean;
}) {
  return (
    <Modal title={title} onClose={onClose} wide={wide}>
      <div className="form-grid">{children}</div>
      <ErrorBox error={error} />
      <div className="actions">
        {onDelete && <button className="danger" style={{ marginRight: "auto" }} onClick={onDelete}>Delete</button>}
        <button className="secondary" onClick={onClose}>Cancel</button><button onClick={onSave}>Save</button>
      </div>
    </Modal>
  );
}

async function confirmDelete(path: string, onSaved: () => void, setError: (e: unknown) => void) {
  if (!confirm("Delete? Everything below it (sites, devices, agents) is removed too.")) return;
  try { await api(path, { method: "DELETE" }); onSaved(); } catch (e) { setError(e); }
}

function TenantForm({ t, onClose, onSaved }: { t: Partial<Tenant>; onClose: () => void; onSaved: () => void }) {
  const [f, setF] = useState({ name: t.name || "", retention_days: t.retention_days || 30, upload_logs: !!t.upload_logs });
  const [error, setError] = useState<unknown>(null);
  const save = async () => {
    try {
      await api(t.id ? `/api/tenants/${t.id}` : "/api/tenants", { method: t.id ? "PUT" : "POST", body: { ...f, retention_days: Number(f.retention_days) } });
      onSaved();
    } catch (e) { setError(e); }
  };
  return (
    <FormShell title={t.id ? "Edit tenant" : "New tenant"} error={error} onClose={onClose} onSave={save}
      onDelete={t.id ? () => confirmDelete(`/api/tenants/${t.id}`, onSaved, setError) : undefined}>
      <Field label="Name"><input value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></Field>
      <Field label="Central log retention (days)"><input type="number" value={f.retention_days} onChange={(e) => setF({ ...f, retention_days: Number(e.target.value) })} /></Field>
      <div className="field full">
        <span>Log mode (default for this tenant's sites)</span>
        <Seg value={f.upload_logs} options={[[false, "⌂ Local-only"], [true, "↑ Upload logs"]]} onChange={(v) => setF({ ...f, upload_logs: v })} />
        <div className="seg-help">{f.upload_logs
          ? "Raw logs are forwarded to central (ClickHouse) and searchable in NetWatch."
          : "Raw logs stay on each site collector. Central only receives device/website status and alerts."}
          {" "}Sites can override this.</div>
      </div>
    </FormShell>
  );
}

function SiteForm({ s, tenants, onClose, onSaved, onChanged }: { s: Partial<Site>; tenants: Tenant[]; onClose: () => void; onSaved: () => void; onChanged?: () => void }) {
  const [f, setF] = useState({ tenant_id: s.tenant_id ?? tenants[0]?.id, name: s.name || "", location: s.location || "", upload_logs: s.upload_logs ?? null });
  // empty = use the collector's default (LOCAL_LOG_RETENTION_DAYS / LOCAL_LOG_MAX_ROWS)
  const [ret, setRet] = useState({ days: s.local_log_retention_days?.toString() ?? "", rows: s.local_log_max_rows?.toString() ?? "" });
  const num = (v: string) => (v.trim() === "" ? null : Number(v));
  const [error, setError] = useState<unknown>(null);
  const tenant = tenants.find((t) => t.id === Number(f.tenant_id));
  const effective = f.upload_logs ?? !!tenant?.upload_logs;
  const save = async () => {
    try {
      await api(s.id ? `/api/sites/${s.id}` : "/api/sites", { method: s.id ? "PUT" : "POST", body: {
        ...f, tenant_id: Number(f.tenant_id), local_log_retention_days: num(ret.days), local_log_max_rows: num(ret.rows),
      } });
      onSaved();
    } catch (e) { setError(e); }
  };
  return (
    <FormShell title={s.id ? "Edit site" : "New site"} error={error} onClose={onClose} onSave={save} wide={!!s.id}
      onDelete={s.id ? () => confirmDelete(`/api/sites/${s.id}`, onSaved, setError) : undefined}>
      <Field label="Tenant" hint={s.id ? "A site cannot be moved to another tenant" : undefined}>
        <select value={f.tenant_id} disabled={!!s.id} onChange={(e) => setF({ ...f, tenant_id: Number(e.target.value) })}>
          {tenants.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
        </select>
      </Field>
      <Field label="Name"><input value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></Field>
      <Field label="Location"><input value={f.location} onChange={(e) => setF({ ...f, location: e.target.value })} /></Field>
      <div className="field full">
        <span>Log mode</span>
        <Seg value={f.upload_logs} onChange={(v) => setF({ ...f, upload_logs: v })}
          options={[[null, `Inherit tenant (${tenant?.upload_logs ? "upload" : "local-only"})`], [true, "↑ Upload logs"], [false, "⌂ Local-only"]]} />
        <div className="seg-help">Effective: <LogModeBadge upload={effective} inherited={f.upload_logs === null} /></div>
      </div>
      <Field label="Local log retention (days)" hint="1–3650 · empty = use collector default">
        <input type="number" min={1} max={3650} step={1} value={ret.days} placeholder="Collector default"
          onChange={(e) => setRet({ ...ret, days: e.target.value })} />
      </Field>
      <Field label="Max local log rows" hint="10,000–100,000,000 · empty = use collector default">
        <input type="number" min={10000} max={100000000} step={1000} value={ret.rows} placeholder="Collector default"
          onChange={(e) => setRet({ ...ret, rows: e.target.value })} />
      </Field>
      {s.id && (
        <div className="field full">
          <span>Collector reports (effective, last heartbeat)</span>
          <ReportedRetention reported={s.local_log_retention_reported || []} />
          <div className="seg-help">Applies to logs the collector keeps locally (Local-only). Changes reach the collector within ≈15 s; the next prune (every 5 min) uses them.</div>
        </div>
      )}
      {s.id && <HostMappings siteId={s.id} onChanged={onChanged} />}
      {s.id && <DiscoverySettingsPanel siteId={s.id} />}
      {!s.id && <div className="field full seg-help">Host mappings can be added after the site is created.</div>}
    </FormShell>
  );
}
