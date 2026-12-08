import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { getToken } from "./api";

type Handler = (data: any) => void;
interface LiveCtx {
  connected: boolean;
  subscribe: (type: string, fn: Handler) => () => void;
}

const Ctx = createContext<LiveCtx>({ connected: false, subscribe: () => () => {} });

/** One WebSocket per session; pages subscribe to event types (logs, device_status, alert, website, agent...). */
export function LiveProvider({ children }: { children: ReactNode }) {
  const [connected, setConnected] = useState(false);
  const handlers = useRef(new Map<string, Set<Handler>>());

  useEffect(() => {
    let ws: WebSocket | null = null;
    let closed = false;
    let retry = 1000;
    let ping: number | undefined;
    const connect = () => {
      const proto = location.protocol === "https:" ? "wss" : "ws";
      ws = new WebSocket(`${proto}://${location.host}/api/ws?token=${encodeURIComponent(getToken() || "")}`);
      ws.onopen = () => {
        setConnected(true);
        retry = 1000;
        ping = window.setInterval(() => ws?.readyState === 1 && ws.send("ping"), 25000);
      };
      ws.onmessage = (e) => {
        try {
          const msg = JSON.parse(e.data);
          handlers.current.get(msg.type)?.forEach((fn) => fn(msg.data));
        } catch {
          /* ignore */
        }
      };
      ws.onclose = () => {
        setConnected(false);
        window.clearInterval(ping);
        if (!closed) setTimeout(connect, (retry = Math.min(retry * 2, 15000)));
      };
    };
    connect();
    return () => {
      closed = true;
      window.clearInterval(ping);
      ws?.close();
    };
  }, []);

  const subscribe = useCallback((type: string, fn: Handler) => {
    if (!handlers.current.has(type)) handlers.current.set(type, new Set());
    handlers.current.get(type)!.add(fn);
    return () => {
      handlers.current.get(type)?.delete(fn);
    };
  }, []);

  return <Ctx.Provider value={{ connected, subscribe }}>{children}</Ctx.Provider>;
}

export function useLive(type: string, fn: Handler) {
  const { subscribe } = useContext(Ctx);
  const ref = useRef(fn);
  ref.current = fn;
  useEffect(() => subscribe(type, (d) => ref.current(d)), [type, subscribe]);
}

export const useLiveStatus = () => useContext(Ctx).connected;
