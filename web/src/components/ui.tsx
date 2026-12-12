import { useCallback, useEffect, useState, type ReactNode } from "react";

/** Status always ships with an icon + label, never colour alone. */
const STATUS: Record<string, { cls: string; icon: string; label?: string }> = {
  up: { cls: "good", icon: "●" },
  online: { cls: "good", icon: "●" },
  degraded: { cls: "warning", icon: "▲" },
  failing: { cls: "serious", icon: "◆", label: "down · alert pending" },
  down: { cls: "critical", icon: "■" },
  offline: { cls: "critical", icon: "■" },
  revoked: { cls: "muted", icon: "✕" },
  unknown: { cls: "muted", icon: "○" },
  critical: { cls: "critical", icon: "■" },
  warning: { cls: "warning", icon: "▲" },
  info: { cls: "info", icon: "●" },
};

export function StatusBadge({ status, title }: { status: string; title?: string }) {
  const s = STATUS[status] || STATUS.unknown;
  return (
    <span className={`badge ${s.cls}`} title={title}>
      <span aria-hidden>{s.icon}</span> {s.label || status}
    </span>
  );
}

/** Effective log mode of a site: raw logs uploaded to central, or kept on the site collector. */
export function LogModeBadge({ upload, inherited }: { upload: boolean | null | undefined; inherited?: boolean }) {
  if (upload == null) return <span className="badge muted">—</span>;
  return (
    <span className={`badge ${upload ? "info" : "good"}`}
      title={upload ? "Raw logs are forwarded to central and searchable here" : "Raw logs stay on the site collector; central only receives status and alerts"}>
      <span aria-hidden>{upload ? "↑" : "⌂"}</span> {upload ? "Upload logs" : "Local-only"}
      {inherited !== undefined && <span style={{ fontWeight: 400, opacity: 0.8 }}>· {inherited ? "inherited" : "override"}</span>}
    </span>
  );
}

export function SeverityTag({ sev, name }: { sev: number; name: string }) {
  const cls = sev <= 2 ? "critical" : sev === 3 ? "serious" : sev === 4 ? "warning" : "muted";
  return <span className={`sev ${cls}`}>{name}</span>;
}

export function Modal({ title, onClose, children, wide }: { title: string; onClose: () => void; children: ReactNode; wide?: boolean }) {
  useEffect(() => {
    const h = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", h);
    return () => window.removeEventListener("keydown", h);
  }, [onClose]);
  return (
    <div className="modal-bg" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className={`modal ${wide ? "wide" : ""}`} role="dialog" aria-label={title}>
        <div className="modal-head">
          <h2>{title}</h2>
          <button className="ghost" onClick={onClose} aria-label="Close">✕</button>
        </div>
        {children}
      </div>
    </div>
  );
}

export function Field({ label, children, hint }: { label: string; children: ReactNode; hint?: string }) {
  return (
    <label className="field">
      <span>{label}</span>
      {children}
      {hint && <small>{hint}</small>}
    </label>
  );
}

export function ErrorBox({ error }: { error: unknown }) {
  if (!error) return null;
  return <div className="error">{error instanceof Error ? error.message : String(error)}</div>;
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="empty">{children}</div>;
}

export function Stat({ label, value, sub, tone }: { label: string; value: ReactNode; sub?: ReactNode; tone?: string }) {
  return (
    <div className="stat">
      <div className="stat-label">{label}</div>
      <div className={`stat-value ${tone || ""}`}>{value}</div>
      {sub && <div className="stat-sub">{sub}</div>}
    </div>
  );
}

/** Small data-loading hook with manual reload. */
export function useData<T>(loader: () => Promise<T>, deps: unknown[] = []) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(true);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const load = useCallback(loader, deps);
  const reload = useCallback(async () => {
    try {
      setData(await load());
      setError(null);
    } catch (e) {
      setError(e);
    } finally {
      setLoading(false);
    }
  }, [load]);
  useEffect(() => {
    setLoading(true);
    reload();
  }, [reload]);
  return { data, setData, error, loading, reload };
}

export function useTick(ms: number) {
  const [, set] = useState(0);
  useEffect(() => {
    const t = setInterval(() => set((x) => x + 1), ms);
    return () => clearInterval(t);
  }, [ms]);
}
