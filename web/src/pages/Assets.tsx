import { useEffect, useState, type ReactNode } from "react";
import { useSearchParams } from "react-router-dom";
import { api, ApiError, download, getToken, qs } from "../api";
import { useAuth } from "../auth";
import { dt } from "../fmt";
import { Empty, ErrorBox, Field, Modal, useData } from "../components/ui";
import type { Asset, AssetList, Device, Site, Tenant } from "../types";
import DiscoveryView from "./DiscoveryView";

export const TYPES: [string, string][] = [["server", "Server"], ["switch", "Switch"], ["firewall", "Firewall"], ["ap", "Access point"],
  ["nas", "NAS"], ["pc", "PC / laptop"], ["printer", "Printer"], ["ups", "UPS"], ["phone", "Phone"], ["other", "Other"]];
const STATUSES: [string, string][] = [["in_use", "In use"], ["spare", "Spare"], ["repair", "Repair"], ["retired", "Retired"]];
const WARRANTY: [string, string][] = [["expired", "Expired"], ["expiring", "Expiring ≤ 90 days"], ["ok", "Covered"], ["none", "No warranty date"]];
const PAGE = 50;

type FilterState = { q: string; tenant_id: string; site_id: string; type: string; status: string; warranty: string };
const EMPTY_FILTERS: FilterState = { q: "", tenant_id: "", site_id: "", type: "", status: "", warranty: "" };

/** Warranty badge: expired (critical) and expiring within 90 days (warning) are highlighted. */
export function WarrantyBadge({ a }: { a: Pick<Asset, "warranty_expiry" | "warranty_state" | "warranty_days_left"> }) {
  if (!a.warranty_expiry) return <span className="muted">—</span>;
  const days = a.warranty_days_left ?? 0;
  if (a.warranty_state === "expired")
    return <span className="badge critical" title={`Warranty / support expired ${a.warranty_expiry}`}>Expired {-days}d ago</span>;
  if (a.warranty_state === "expiring")
    return <span className="badge warning" title={`Warranty / support expires ${a.warranty_expiry}`}>{days === 0 ? "Expires today" : `Expires in ${days}d`}</span>;
  return <span className="nowrap">{a.warranty_expiry}</span>;
}

function StatusChip({ a }: { a: Asset }) {
  const cls = a.status === "in_use" ? "good" : a.status === "repair" ? "warning" : a.status === "retired" ? "muted" : "info";
  return <span className={`badge ${cls}`}>{a.status_label}</span>;
}

/** Assets page: the register, and the Discovery tab (devices found by the site collectors). */
export default function Assets() {
  const { isAdmin } = useAuth();
  const [params, setParams] = useSearchParams();
  const tab = params.get("tab") === "discovery" ? "discovery" : "register";
  const tabs = (
    <div className="seg page-tabs" role="tablist">
      {([["register", "Register"], ["discovery", "Discovery"]] as const).map(([k, l]) => (
        <button key={k} type="button" role="tab" aria-selected={tab === k} className={tab === k ? "on" : ""}
          onClick={() => setParams(k === "register" ? {} : { tab: k })}>{l}</button>
      ))}
    </div>
  );
  if (tab === "discovery") {
    return (
      <>
        <div className="page-head">
          <div><h1>Assets</h1><p>Devices found on customer LANs by the site collectors · add them to the register, link or ignore</p></div>
        </div>
        {tabs}
        <DiscoveryView isAdmin={isAdmin} />
      </>
    );
  }
  return <Register isAdmin={isAdmin} tabs={tabs} />;
}

function Register({ isAdmin, tabs }: { isAdmin: boolean; tabs: ReactNode }) {
  const [f, setF] = useState<FilterState>(EMPTY_FILTERS);
  const [q, setQ] = useState("");  // search box, debounced into f.q
  const [sort, setSort] = useState<{ key: string; order: "asc" | "desc" }>({ key: "asset_tag", order: "asc" });
  const [offset, setOffset] = useState(0);
  const [detail, setDetail] = useState<Asset | null>(null);
  const [edit, setEdit] = useState<Partial<Asset> | null>(null);
  const [importing, setImporting] = useState(false);
  const [exportErr, setExportErr] = useState<unknown>(null);

  useEffect(() => { const t = setTimeout(() => { setF((x) => ({ ...x, q })); setOffset(0); }, 300); return () => clearTimeout(t); }, [q]);
  const tenants = useData(() => api<Tenant[]>("/api/tenants"));
  const sites = useData(() => api<Site[]>("/api/sites"));
  const params = { ...f, sort: sort.key, order: sort.order };
  const list = useData(() => api<AssetList>(`/api/assets${qs({ ...params, limit: PAGE, offset })}`), [JSON.stringify(params), offset]);

  const set = (k: keyof FilterState) => (e: { target: { value: string } }) => {
    setF({ ...f, [k]: e.target.value, ...(k === "tenant_id" ? { site_id: "" } : {}) });
    setOffset(0);
  };
  const siteOptions = (sites.data || []).filter((s) => !f.tenant_id || String(s.tenant_id) === f.tenant_id);
  const exportFile = (ext: "csv" | "xlsx") => {
    setExportErr(null);
    download(`/api/assets/export.${ext}${qs(params)}`, `netwatch-assets-${new Date().toISOString().slice(0, 10)}.${ext}`).catch(setExportErr);
  };
  const header = (key: string, label: string) => (
    <th className="sortable" aria-sort={sort.key === key ? (sort.order === "asc" ? "ascending" : "descending") : "none"}
      onClick={() => { setSort(sort.key === key ? { key, order: sort.order === "asc" ? "desc" : "asc" } : { key, order: "asc" }); setOffset(0); }}>
      {label}{sort.key === key ? (sort.order === "asc" ? " ▲" : " ▼") : ""}
    </th>
  );
  const total = list.data?.total ?? 0;
  const filtered = Object.values(f).some(Boolean);

  return (
    <>
      <div className="page-head">
        <div><h1>Assets</h1><p>IT asset register · hardware, warranty and assignment per tenant and site</p></div>
        <div className="toolbar">
          <button className="secondary" onClick={() => exportFile("csv")}>Export CSV</button>
          <button className="secondary" onClick={() => exportFile("xlsx")}>Export Excel</button>
          {isAdmin && <button className="secondary" onClick={() => setImporting(true)}>Import</button>}
          {isAdmin && <button onClick={() => setEdit({ tenant_id: Number(f.tenant_id) || tenants.data?.[0]?.id, asset_type: "server", status: "in_use" })}>Add asset</button>}
        </div>
      </div>
      {tabs}
      <ErrorBox error={exportErr} />
      <div className="card">
        <div className="filters">
          <Field label="Search"><input value={q} onChange={(e) => setQ(e.target.value)} placeholder="tag, name, serial, IP, MAC, user…" style={{ minWidth: 220 }} /></Field>
          {isAdmin && (
            <Field label="Tenant"><select value={f.tenant_id} onChange={set("tenant_id")}>
              <option value="">All tenants</option>{(tenants.data || []).map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
            </select></Field>
          )}
          <Field label="Site"><select value={f.site_id} onChange={set("site_id")}>
            <option value="">All sites</option>{siteOptions.map((s) => <option key={s.id} value={s.id}>{isAdmin ? `${s.tenant_name} / ` : ""}{s.name}</option>)}
          </select></Field>
          <Field label="Type"><select value={f.type} onChange={set("type")}>
            <option value="">Any</option>{TYPES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select></Field>
          <Field label="Status"><select value={f.status} onChange={set("status")}>
            <option value="">Any</option>{STATUSES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select></Field>
          <Field label="Warranty"><select value={f.warranty} onChange={set("warranty")}>
            <option value="">Any</option>{WARRANTY.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select></Field>
          {filtered && <button className="ghost small" onClick={() => { setF(EMPTY_FILTERS); setQ(""); setOffset(0); }}>Clear</button>}
        </div>
        <ErrorBox error={list.error} />
        <div className="table-wrap"><table>
          <thead><tr>
            {header("asset_tag", "Tag")}{header("name", "Name")}{header("asset_type", "Type")}{header("status", "Status")}
            {isAdmin && header("tenant", "Tenant")}{header("site", "Site")}{header("brand", "Brand / model")}
            {header("ip", "IP")}{header("assigned_user", "Assigned to")}{header("warranty_expiry", "Warranty")}
          </tr></thead>
          <tbody>
            {(list.data?.items || []).map((a) => (
              <tr key={a.id} className={`click ${a.warranty_state === "expired" ? "row-critical" : a.warranty_state === "expiring" ? "row-warning" : ""}`} onClick={() => setDetail(a)}>
                <td className="mono nowrap"><b>{a.asset_tag}</b></td>
                <td>{a.name}{a.hostname && <div className="muted mono">{a.hostname}</div>}</td>
                <td className="nowrap">{a.type_label}</td>
                <td><StatusChip a={a} /></td>
                {isAdmin && <td className="nowrap">{a.tenant_name}</td>}
                <td className="nowrap">{a.site_name || <span className="muted">—</span>}</td>
                <td>{a.brand}<div className="muted">{a.model}</div></td>
                <td className="mono nowrap">{a.ip}</td>
                <td>{a.assigned_user}</td>
                <td><WarrantyBadge a={a} /></td>
              </tr>
            ))}
          </tbody>
        </table></div>
        {!list.loading && total === 0 && <Empty>{filtered ? "No assets match these filters" : "No assets yet"}</Empty>}
        {total > 0 && (
          <div className="actions">
            <span className="muted" style={{ alignSelf: "center", marginRight: "auto" }}>{offset + 1}–{Math.min(offset + PAGE, total)} of {total.toLocaleString()}</span>
            <button className="secondary" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>Previous</button>
            <button className="secondary" disabled={offset + PAGE >= total} onClick={() => setOffset(offset + PAGE)}>Next</button>
          </div>
        )}
      </div>

      {detail && <AssetDetail a={detail} isAdmin={isAdmin} onClose={() => setDetail(null)}
        onEdit={() => { setEdit(detail); setDetail(null); }}
        onDeleted={() => { setDetail(null); list.reload(); }} />}
      {edit && <AssetForm a={edit} tenants={tenants.data || []} sites={sites.data || []} onClose={() => setEdit(null)}
        onSaved={(saved) => { setEdit(null); list.reload(); setDetail(saved); }} />}
      {importing && <ImportDialog tenants={tenants.data || []} defaultTenant={f.tenant_id} onClose={() => setImporting(false)} onDone={() => list.reload()} />}
    </>
  );
}

function Row({ label, children }: { label: string; children: ReactNode }) {
  return <><dt>{label}</dt><dd>{children || <span className="muted">—</span>}</dd></>;
}

function AssetDetail({ a, isAdmin, onClose, onEdit, onDeleted }: { a: Asset; isAdmin: boolean; onClose: () => void; onEdit: () => void; onDeleted: () => void }) {
  const [error, setError] = useState<unknown>(null);
  const remove = async () => {
    if (!confirm(`Delete asset ${a.asset_tag} (${a.name})?`)) return;
    try { await api(`/api/assets/${a.id}`, { method: "DELETE" }); onDeleted(); } catch (e) { setError(e); }
  };
  return (
    <Modal title={`${a.asset_tag} · ${a.name}`} onClose={onClose} wide>
      <div className="grid-2">
        <dl className="kv">
          <Row label="Type">{a.type_label}</Row>
          <Row label="Status"><StatusChip a={a} /></Row>
          <Row label="Tenant">{a.tenant_name}</Row>
          <Row label="Site">{a.site_name}</Row>
          <Row label="Location">{a.location}</Row>
          <Row label="Assigned to">{a.assigned_user}</Row>
          <Row label="Linked device">{a.device_name}</Row>
          <Row label="Brand / model">{[a.brand, a.model].filter(Boolean).join(" ")}</Row>
          <Row label="Serial number"><span className="mono">{a.serial_number}</span></Row>
        </dl>
        <dl className="kv">
          <Row label="IP address"><span className="mono">{a.ip}</span></Row>
          <Row label="MAC address"><span className="mono">{a.mac}</span></Row>
          <Row label="Hostname"><span className="mono">{a.hostname}</span></Row>
          <Row label="Purchase date">{a.purchase_date}</Row>
          <Row label="Supplier">{a.supplier}</Row>
          <Row label="Cost">{a.cost != null ? a.cost.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 }) : ""}</Row>
          <Row label="Warranty / support"><WarrantyBadge a={a} />{a.warranty_state !== "ok" && a.warranty_expiry && <span className="muted"> · {a.warranty_expiry}</span>}</Row>
          <Row label="Updated">{dt(a.updated_at)}</Row>
        </dl>
      </div>
      {a.notes && <><h3 style={{ margin: "12px 0 4px" }}>Notes</h3><p style={{ whiteSpace: "pre-wrap", margin: 0 }}>{a.notes}</p></>}
      <ErrorBox error={error} />
      {isAdmin && (
        <div className="actions">
          <button className="danger" style={{ marginRight: "auto" }} onClick={remove}>Delete</button>
          <button onClick={onEdit}>Edit</button>
        </div>
      )}
    </Modal>
  );
}

const TEXT_FIELDS: [keyof Asset, string, string?][] = [
  ["brand", "Brand"], ["model", "Model"], ["serial_number", "Serial number"], ["ip", "IP address", "10.0.0.10 or 2001:db8::10"],
  ["mac", "MAC address", "AA:BB:CC:DD:EE:FF"], ["hostname", "Hostname"], ["location", "Location", "e.g. Rack A3, 2/F office"],
  ["assigned_user", "Assigned user"], ["supplier", "Supplier"],
];

export function AssetForm({ a, tenants, sites, onClose, onSaved }: { a: Partial<Asset>; tenants: Tenant[]; sites: Site[]; onClose: () => void; onSaved: (a: Asset) => void }) {
  const [v, setV] = useState<Record<string, any>>({
    tenant_id: a.tenant_id ?? tenants[0]?.id, site_id: a.site_id ?? "", device_id: a.device_id ?? "", asset_tag: a.asset_tag ?? "",
    name: a.name ?? "", asset_type: a.asset_type ?? "other", status: a.status ?? "in_use", brand: a.brand ?? "", model: a.model ?? "",
    serial_number: a.serial_number ?? "", ip: a.ip ?? "", mac: a.mac ?? "", hostname: a.hostname ?? "", location: a.location ?? "",
    assigned_user: a.assigned_user ?? "", purchase_date: a.purchase_date ?? "", supplier: a.supplier ?? "",
    cost: a.cost ?? "", warranty_expiry: a.warranty_expiry ?? "", notes: a.notes ?? "",
  });
  const [error, setError] = useState<unknown>(null);
  const devices = useData(() => api<Device[]>("/api/devices"));
  const tenantSites = sites.filter((s) => s.tenant_id === Number(v.tenant_id));
  const tenantDevices = (devices.data || []).filter((d) => d.tenant_id === Number(v.tenant_id));
  const set = (k: string) => (e: { target: { value: string } }) => setV({ ...v, [k]: e.target.value });
  const save = async () => {
    try {
      const body = { ...v, tenant_id: Number(v.tenant_id), site_id: v.site_id === "" ? null : Number(v.site_id),
        device_id: v.device_id === "" ? null : Number(v.device_id), cost: v.cost === "" ? null : String(v.cost),
        purchase_date: v.purchase_date || null, warranty_expiry: v.warranty_expiry || null };
      const saved = await api<Asset>(a.id ? `/api/assets/${a.id}` : "/api/assets", { method: a.id ? "PUT" : "POST", body });
      onSaved(saved);
    } catch (e) { setError(e); }
  };
  return (
    <Modal title={a.id ? `Edit asset ${a.asset_tag}` : "New asset"} onClose={onClose} wide>
      <div className="form-grid">
        <Field label="Tenant" hint={a.id ? "An asset cannot be moved to another tenant" : undefined}>
          <select value={v.tenant_id} disabled={!!a.id} onChange={(e) => setV({ ...v, tenant_id: e.target.value, site_id: "", device_id: "" })}>
            {tenants.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
          </select>
        </Field>
        <Field label="Site"><select value={v.site_id} onChange={set("site_id")}>
          <option value="">— none —</option>{tenantSites.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
        </select></Field>
        <Field label="Asset tag" hint="unique per tenant"><input value={v.asset_tag} onChange={set("asset_tag")} required /></Field>
        <Field label="Name"><input value={v.name} onChange={set("name")} required /></Field>
        <Field label="Type"><select value={v.asset_type} onChange={set("asset_type")}>{TYPES.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></Field>
        <Field label="Status"><select value={v.status} onChange={set("status")}>{STATUSES.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></Field>
        {TEXT_FIELDS.map(([k, label, ph]) => <Field key={k} label={label}><input value={v[k]} placeholder={ph} onChange={set(k)} /></Field>)}
        <Field label="Purchase date"><input type="date" value={v.purchase_date} onChange={set("purchase_date")} /></Field>
        <Field label="Cost" hint="optional"><input type="number" min={0} step="0.01" value={v.cost} onChange={set("cost")} /></Field>
        <Field label="Warranty / support expiry"><input type="date" value={v.warranty_expiry} onChange={set("warranty_expiry")} /></Field>
        <Field label="Linked monitored device" hint="optional"><select value={v.device_id} onChange={set("device_id")}>
          <option value="">— none —</option>{tenantDevices.map((d) => <option key={d.id} value={d.id}>{d.name} ({d.ip})</option>)}
        </select></Field>
        <label className="field full"><span>Notes</span><textarea rows={3} value={v.notes} onChange={set("notes")} /></label>
      </div>
      <ErrorBox error={error} />
      <div className="actions"><button className="secondary" onClick={onClose}>Cancel</button><button onClick={save}>Save</button></div>
    </Modal>
  );
}

interface ImportResult { dry_run: boolean; rows: number; created: string[]; updated: string[]; unchanged: string[]; errors: { row: number; error: string }[]; imported: boolean; detail?: string }

function ImportDialog({ tenants, defaultTenant, onClose, onDone }: { tenants: Tenant[]; defaultTenant: string; onClose: () => void; onDone: () => void }) {
  const [file, setFile] = useState<{ name: string; format: "csv" | "xlsx"; content: string } | null>(null);
  const [tenantId, setTenantId] = useState(defaultTenant);
  const [res, setRes] = useState<ImportResult | null>(null);
  const [error, setError] = useState<unknown>(null);
  const pick = async (fl: File | undefined) => {
    setRes(null); setError(null);
    if (!fl) return setFile(null);
    const xlsx = /\.xlsx$/i.test(fl.name);
    const content = xlsx
      ? btoa(Array.from(new Uint8Array(await fl.arrayBuffer()), (b) => String.fromCharCode(b)).join(""))
      : await fl.text();
    setFile({ name: fl.name, format: xlsx ? "xlsx" : "csv", content });
  };
  const run = async (dry_run: boolean) => {
    if (!file) return;
    setError(null);
    try {
      const r = await fetchImport({ format: file.format, content: file.content, tenant_id: tenantId ? Number(tenantId) : null, dry_run });
      setRes(r);
      if (!dry_run && r.imported) onDone();
    } catch (e) { setError(e); }
  };
  return (
    <Modal title="Import assets" onClose={onClose}>
      <p className="muted" style={{ marginTop: 0 }}>
        CSV or Excel (.xlsx) with a header row — the same columns as <i>Export</i>. Rows are matched by <b>Tenant + Asset tag</b>:
        new tags are created, existing ones updated (only the columns present). If any row is invalid nothing is imported.
      </p>
      <div className="form-grid">
        <Field label="File"><input type="file" accept=".csv,.xlsx,text/csv" onChange={(e) => pick(e.target.files?.[0])} /></Field>
        <Field label="Default tenant" hint="for rows without a Tenant value"><select value={tenantId} onChange={(e) => { setTenantId(e.target.value); setRes(null); }}>
          <option value="">— none —</option>{tenants.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
        </select></Field>
      </div>
      <ErrorBox error={error} />
      {res && (
        <div style={{ marginTop: 10 }}>
          <p style={{ margin: "4px 0" }}>
            {res.imported ? <b>Imported. </b> : res.dry_run ? <b>Preview: </b> : null}
            {res.rows} row{res.rows === 1 ? "" : "s"} · <b>{res.created.length}</b> new · <b>{res.updated.length}</b> updated · {res.unchanged.length} unchanged
          </p>
          {res.errors.length > 0 && (
            <div className="error">{res.detail || `${res.errors.length} row(s) have errors`}
              <ul style={{ margin: "4px 0 0", paddingLeft: 18 }}>{res.errors.slice(0, 30).map((e) => <li key={e.row}>row {e.row}: {e.error}</li>)}</ul>
            </div>
          )}
        </div>
      )}
      <div className="actions">
        <button className="secondary" onClick={onClose}>{res?.imported ? "Close" : "Cancel"}</button>
        <button className="secondary" disabled={!file} onClick={() => run(true)}>Preview</button>
        <button disabled={!file || !res || !res.dry_run || res.errors.length > 0 || (!res.created.length && !res.updated.length)} onClick={() => run(false)}>Import</button>
      </div>
    </Modal>
  );
}

/** The import endpoint answers 400 with per-row errors in the body; keep them (api() keeps only the message). */
async function fetchImport(body: unknown): Promise<ImportResult> {
  const res = await fetch("/api/assets/import", {
    method: "POST", headers: { "Content-Type": "application/json", Authorization: `Bearer ${getToken()}` }, body: JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (res.ok || (res.status === 400 && Array.isArray(data.errors))) return data as ImportResult;
  throw new ApiError(res.status, typeof data.detail === "string" ? data.detail : res.statusText);
}
