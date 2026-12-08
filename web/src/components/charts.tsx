import { useEffect, useRef, useState } from "react";

/**
 * Single-series charts (no legend box; the card title names the series).
 * 2px line, recessive grid, crosshair + tooltip on hover, table view toggle in the parent.
 */
export interface Point { t: string; v: number | null; note?: string }

/** Width of the chart container in CSS px, so text and strokes stay at their real size. */
function useWidth(): [React.RefObject<HTMLDivElement>, number] {
  const ref = useRef<HTMLDivElement>(null);
  const [w, setW] = useState(720);
  useEffect(() => {
    if (!ref.current) return;
    const ro = new ResizeObserver(([e]) => setW(Math.max(280, Math.round(e.contentRect.width))));
    ro.observe(ref.current);
    return () => ro.disconnect();
  }, []);
  return [ref, w];
}
const PAD = { l: 44, r: 12, t: 10, b: 24 };

function niceMax(v: number) {
  if (v <= 0) return 1;
  const p = Math.pow(10, Math.floor(Math.log10(v)));
  const n = v / p;
  return (n <= 1 ? 1 : n <= 2 ? 2 : n <= 5 ? 5 : 10) * p;
}

/** keep the tooltip inside the chart near the edges */
function tipStyle(f: number): React.CSSProperties {
  return { left: `${f * 100}%`, transform: `translateX(${f < 0.2 ? "0" : f > 0.8 ? "-100%" : "-50%"})` };
}

function timeLabel(iso: string, spanH: number) {
  const d = new Date(iso);
  return spanH > 48
    ? d.toLocaleDateString(undefined, { month: "short", day: "numeric" })
    : d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", hour12: false });
}

export function LineChart({ points, unit, height = 180, label, bucketSeconds }: { points: Point[]; unit: string; height?: number; label: string; bucketSeconds?: number }) {
  const [hover, setHover] = useState<number | null>(null);
  const svg = useRef<SVGSVGElement>(null);
  const [box, W] = useWidth();
  if (!points.length) return <div ref={box} className="empty small">No data yet</div>;
  const H = height;
  const vals = points.map((p) => p.v).filter((v): v is number => v !== null);
  const max = niceMax(Math.max(1, ...vals));
  const t0 = new Date(points[0].t).getTime();
  const t1 = new Date(points[points.length - 1].t).getTime();
  const span = Math.max(1, t1 - t0);
  const x = (t: string) => PAD.l + ((new Date(t).getTime() - t0) / span) * (W - PAD.l - PAD.r);
  const y = (v: number) => PAD.t + (1 - v / max) * (H - PAD.t - PAD.b);
  // break the line where there is no value (failed checks)
  const segs: string[] = [];
  const lone: Point[] = []; // isolated values get a marker, otherwise they would be invisible
  let cur = "";
  let run: Point[] = [];
  const close = () => {
    if (run.length === 1) lone.push(run[0]);
    if (cur) segs.push(cur);
    cur = "";
    run = [];
  };
  points.forEach((p) => {
    if (p.v === null) close();
    else {
      cur += `${cur ? "L" : "M"}${x(p.t).toFixed(1)},${y(p.v).toFixed(1)}`;
      run.push(p);
    }
  });
  close();
  const ticks = [0, 0.5, 1].map((f) => f * max);
  const bucketW = bucketSeconds ? (bucketSeconds * 1000 / span) * (W - PAD.l - PAD.r) : 3;
  const spanH = span / 3600000;
  const xt = (W < 500 ? [0, 0.5, 1] : [0, 0.25, 0.5, 0.75, 1]).map((f) => new Date(t0 + f * span).toISOString());

  const onMove = (e: React.MouseEvent) => {
    const r = svg.current!.getBoundingClientRect();
    const px = ((e.clientX - r.left) / r.width) * W;
    let best = 0, bd = Infinity;
    points.forEach((p, i) => {
      const d = Math.abs(x(p.t) - px);
      if (d < bd) { bd = d; best = i; }
    });
    setHover(best);
  };
  const hp = hover !== null ? points[hover] : null;
  return (
    <div className="chart" ref={box}>
      <svg ref={svg} viewBox={`0 0 ${W} ${H}`} role="img" aria-label={label} onMouseMove={onMove} onMouseLeave={() => setHover(null)}>
        {ticks.map((v) => (
          <g key={v}>
            <line x1={PAD.l} x2={W - PAD.r} y1={y(v)} y2={y(v)} className="grid" />
            <text x={PAD.l - 6} y={y(v) + 4} textAnchor="end" className="axis">{Math.round(v)}</text>
          </g>
        ))}
        {xt.map((t, i) => (
          <text key={i} x={x(t)} y={H - 6} textAnchor={i === 0 ? "start" : i === xt.length - 1 ? "end" : "middle"} className="axis">{timeLabel(t, spanH)}</text>
        ))}
        {points.map((p, i) => p.v === null && (
          <rect key={i} x={x(p.t)} y={PAD.t} width={Math.max(3, bucketW)} height={H - PAD.t - PAD.b} className="gap" />
        ))}
        {segs.map((d, i) => <path key={i} d={d} className="line" />)}
        {lone.map((p) => <circle key={p.t} cx={x(p.t)} cy={y(p.v!)} r={4} className="dot" />)}
        {hp && (
          <g>
            <line x1={x(hp.t)} x2={x(hp.t)} y1={PAD.t} y2={H - PAD.b} className="crosshair" />
            {hp.v !== null && <circle cx={x(hp.t)} cy={y(hp.v)} r={4} className="dot" />}
          </g>
        )}
      </svg>
      {hp && (
        <div className="tooltip" style={tipStyle(x(hp.t) / W)}>
          <div className="tt-time">{new Date(hp.t).toLocaleString(undefined, { hour12: false })}</div>
          <div className="tt-val">{hp.v === null ? "no successful check" : `${hp.v.toFixed(0)} ${unit}`}</div>
          {hp.note && <div className="tt-note">{hp.note}</div>}
        </div>
      )}
    </div>
  );
}

export function BarChart({ points, label, height = 120, unit }: { points: { t: string; v: number; hi?: number }[]; label: string; height?: number; unit: string }) {
  const [hover, setHover] = useState<number | null>(null);
  const [box, W] = useWidth();
  if (!points.length) return <div ref={box} className="empty small">No data in range</div>;
  const H = height;
  const max = niceMax(Math.max(1, ...points.map((p) => p.v)));
  const n = points.length;
  const bw = (W - PAD.l - PAD.r) / n;
  const y = (v: number) => PAD.t + (1 - v / max) * (H - PAD.t - PAD.b);
  const t0 = new Date(points[0].t).getTime(), t1 = new Date(points[n - 1].t).getTime();
  const spanH = (t1 - t0) / 3600000;
  const hp = hover !== null ? points[hover] : null;
  return (
    <div className="chart" ref={box}>
      <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={label} onMouseLeave={() => setHover(null)}>
        {[0, max].map((v) => (
          <g key={v}>
            <line x1={PAD.l} x2={W - PAD.r} y1={y(v)} y2={y(v)} className="grid" />
            <text x={PAD.l - 6} y={y(v) + 4} textAnchor="end" className="axis">{v}</text>
          </g>
        ))}
        {points.map((p, i) => {
          const h = Math.max(p.v ? 2 : 0, y(0) - y(p.v));
          return (
            <g key={i} onMouseEnter={() => setHover(i)}>
              <rect x={PAD.l + i * bw} y={PAD.t} width={bw} height={H - PAD.t - PAD.b} fill="transparent" />
              <rect x={PAD.l + i * bw + 1} y={y(0) - h} width={Math.max(1, bw - 2)} height={h} rx={Math.min(2, bw / 4)} className={hover === i ? "bar on" : "bar"} />
              {!!p.hi && <rect x={PAD.l + i * bw + 1} y={y(0) - Math.max(2, y(0) - y(p.hi))} width={Math.max(1, bw - 2)} height={Math.max(2, y(0) - y(p.hi))} rx={Math.min(2, bw / 4)} className="bar hi" />}
            </g>
          );
        })}
        {[0, Math.floor(n / 2), n - 1].map((i) => (
          <text key={i} x={PAD.l + i * bw + bw / 2} y={H - 6} textAnchor={i === 0 ? "start" : i === n - 1 ? "end" : "middle"} className="axis">{timeLabel(points[i].t, spanH)}</text>
        ))}
      </svg>
      {hp && (
        <div className="tooltip" style={tipStyle((PAD.l + (hover! + 0.5) * bw) / W)}>
          <div className="tt-time">{new Date(hp.t).toLocaleString(undefined, { hour12: false })}</div>
          <div className="tt-val">{hp.v} {unit}</div>
          {hp.hi !== undefined && <div className="tt-note">{hp.hi} errors (sev ≤ err)</div>}
        </div>
      )}
    </div>
  );
}
