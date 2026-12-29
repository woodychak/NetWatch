export type Role = "admin" | "viewer";
export interface Me { id: number; email: string; full_name: string; role: Role; tenant_id: number | null; tenant_name: string | null }
export interface Tenant { id: number; name: string; retention_days: number; upload_logs: boolean }
export interface Site {
  id: number; tenant_id: number; tenant_name: string | null; name: string; location: string; config_version: number;
  /** null = inherit tenant */ upload_logs: boolean | null; tenant_upload_logs: boolean; effective_upload_logs: boolean;
  /** collector local-log retention; null = collector default */
  local_log_retention_days: number | null; local_log_max_rows: number | null;
  local_log_retention_reported: RetentionReport[];
  host_map_version: number; host_map_count: number | null; host_map_reported: HostMapReport[];
}
/** Host-mapping version a collector last reported applying (applied null = collector older than 0.4.0). */
export interface HostMapReport {
  agent_id: number; agent_name: string; status: string; version: string; last_heartbeat: string | null;
  host_map_version: number | null; host_map_count: number | null; applied: boolean | null;
}
/** What a site's collector last reported in its heartbeat (null fields = collector older than 0.3.0). */
export interface RetentionReport {
  agent_id: number; agent_name: string; status: string; version: string; last_heartbeat: string | null;
  retention_days: number | null; max_rows: number | null; source: "central" | "default" | null;
}
export interface Device {
  id: number; site_id: number; site_name: string | null; tenant_id: number | null; tenant_name: string | null;
  name: string; ip: string; vendor: string; device_type: string; model: string;
  poll_snmp: boolean; snmp_version: "2c" | "3"; snmp_port: number; snmp_community_set: boolean; snmp_v3_username: string | null;
  snmp_v3_auth_protocol: "SHA" | "MD5" | "SHA256" | null; snmp_v3_priv_protocol: "AES" | "DES" | "NONE" | null;
  snmp_v3_auth_key_set: boolean; snmp_v3_priv_key_set: boolean;
  component_faults: ComponentFault[];
  poll_redfish: boolean; redfish_url: string | null; redfish_username: string | null; redfish_password_set: boolean; redfish_verify_tls: boolean;
  status: string; status_reason: string; status_changed_at: string | null; last_seen: string | null; last_poll: string | null;
  metrics: Record<string, any>;
}
/** Open hardware fault from a vendor profile / Redfish poll (see central/app/components.py). */
export interface ComponentFault { key: string; source: string; label: string; health: string; detail: string | null; since: string | null }
/** One normalised hardware component: PSU, fan, sensor, disk, volume, DIMM … */
export interface Component { name: string; health?: string | null; state?: string; [k: string]: any }
export interface Agent {
  id: number; site_id: number; site_name: string | null; tenant_name: string | null; name: string; hostname: string; version: string;
  status: string; last_heartbeat: string | null; buffer_depth: number; cert_fingerprint: string | null; cert_expires_at: string | null;
  config_version_applied: number; enrolled_at: string; info: Record<string, any>; effective_upload_logs: boolean | null;
}
export interface LogRow {
  ts: string; tenant_id: number; site_id: number; site_name: string | null; device_id: number | null; device_name: string | null;
  source_ip: string; hostname: string; app_name: string; severity: number; severity_name: string; message: string;
}
/** Rows searched live on a local-only site's collector; never stored on central. */
export interface LocalLogRow {
  ts: string; source_ip: string; hostname: string | null; app_name: string | null; severity: number | null; severity_name: string;
  message: string | null; agent_name: string; device_name: string | null;
}
export interface LocalLogResult {
  site_id: number; site_name: string; tenant_name: string; effective_upload_logs: boolean; stored_centrally: false;
  items: LocalLogRow[]; count: number; total: number; total_capped: boolean; truncated: boolean; elapsed_ms: number; errors: string[];
  agents: { id: number; name: string; status: "ok" | "timeout" | "error"; error?: string; rows?: number; store_rows?: number | null; oldest?: string | null }[];
}
export interface AlertEvent {
  id: number; rule_id: number | null; tenant_id: number; site_id: number | null; device_id: number | null; title: string; message: string;
  severity: string; origin: "central" | "collector"; acknowledged: boolean; acknowledged_by: string | null; notified_to: string[]; notify_error: string | null;
  telegram_notified_to: string[]; telegram_error: string | null; created_at: string;
}
export interface Monitor {
  id: number; site_id: number; site_name: string | null; tenant_id: number | null; tenant_name: string | null; name: string; url: string;
  interval_seconds: number; timeout_seconds: number; expected_status: number; keyword: string | null; down_threshold_seconds: number;
  ssl_warn_days: number; verify_tls: boolean; enabled: boolean; status: string; down_since: string | null; down_alerted: boolean;
  last_check: string | null; last_status_code: number | null; last_response_ms: number | null; last_error: string;
  ssl_expires_at: string | null; ssl_issuer: string; uptime_24h?: number | null; uptime_7d?: number | null; avg_response_ms_24h?: number | null;
}
/** IT asset register entry (GET /api/assets). */
export interface Asset {
  id: number; tenant_id: number; tenant_name: string | null; site_id: number | null; site_name: string | null;
  device_id: number | null; device_name: string | null; asset_tag: string; name: string;
  asset_type: string; type_label: string; brand: string; model: string; serial_number: string; ip: string; mac: string;
  hostname: string; location: string; assigned_user: string; purchase_date: string | null; supplier: string; cost: number | null;
  warranty_expiry: string | null; warranty_state: "none" | "expired" | "expiring" | "ok"; warranty_days_left: number | null;
  status: string; status_label: string; notes: string; last_seen: string | null; created_at: string; updated_at: string;
}
export interface AssetList { total: number; items: Asset[]; limit: number; offset: number }
export interface LastScan {
  at: string; agent: string; reason: string; hosts_scanned: number; found: number; new: number; matched_assets: number;
  applied: number; suggested: number; duration_s: number; icmp: string | null; errors: string[]; with_mac: number;
}
/** Per-site discovery settings. The SNMP community is never returned (admins get a mask). */
export interface DiscoverySettings {
  site_id: number; enabled: boolean; subnets: string[]; interval_minutes: number; ports: number[]; default_ports: number[];
  max_prefix: number; auto_update_assets: boolean; snmp_community_set: boolean; snmp_community_masked?: string | null;
  scan_requested_at: string | null; scan_pending: boolean; last_scan_at: string | null; last_scan: LastScan | null;
}
export type Change = { old: string; new: string };
export interface DiscoveredDevice {
  id: number; tenant_id: number; tenant_name: string; site_id: number; site_name: string; ip: string; mac: string | null;
  hostname: string; vendor: string; guessed_type: string; guess_reason: string;
  snmp: { sys_name: string | null; sys_descr: string | null; sys_object_id: string | null; model: string | null; serial: string | null } | null;
  open_ports: number[]; alive_via: string; first_seen: string; last_seen: string; status: "pending" | "ignored" | "added";
  asset_id: number | null; asset_tag: string | null; asset_name: string | null; suggestion: Record<string, Change> | null;
}
export interface DiscoveryList { total: number; counts: { pending: number; ignored: number; added: number }; items: DiscoveredDevice[] }

