"use client";

import { useMemo, useState } from "react";

import { fmt, series, Tip, type AnyFormat } from "@/components/lab/shared";

/**
 * Animated charts for the insight cards and the Analytics lab tiles
 * (backend/data_views.py and backend/auto_insights.py). One component per
 * chart type; every mark animates in once `visible` is true (the tile has
 * scrolled into view) and shows its exact number on hover. Animations are
 * CSS transitions, so prefers-reduced-motion turns them off (lab.css).
 */

type Row = { label: string; value: number };
type BoxRow = { label: string; min: number; q1: number; median: number; q3: number; max: number; n: number };

export type MiniChart =
  | { type: "bars"; rows: Row[]; format?: string; reference?: { label: string; value: number } }
  | { type: "columns"; rows: Row[]; x?: string; y?: string; markers?: { label: string; value: string }[] }
  | { type: "donut"; rows: Row[]; center?: string }
  | { type: "gauge"; value: number; label: string; rows?: Row[] }
  | { type: "box"; rows: BoxRow[]; measure?: string }
  | { type: "ranges"; rows: BoxRow[] }
  | { type: "trend"; rows: Row[]; forecast?: Row[] | null; highlight?: string }
  | { type: "heatmap"; rows: string[]; cols: string[]; cells: number[][]; x?: string; y?: string }
  | { type: "pareto"; rows: (Row & { cumulative: number })[]; threshold?: number }
  | { type: "scatter"; x: string; y: string; points: { x: number; y: number }[] };

const formatOf = (format?: string): AnyFormat => (format === "percent" ? "percent" : format === "currency" ? "currency" : "number");

/** Ranked horizontal bars that grow from zero, with an optional reference line. */
function Bars({ chart, visible }: { chart: Extract<MiniChart, { type: "bars" }>; visible: boolean }) {
  const format = formatOf(chart.format);
  const rows = chart.rows.slice(0, 10);
  const top = Math.max(...rows.map((r) => Math.abs(r.value)), chart.reference?.value ?? 0, 1e-9);
  return (
    <div className="mc-bars">
      {rows.map((row, i) => (
        <div key={`${row.label}-${i}`} className="mc-bars__row" title={`${row.label}: ${fmt(row.value, format, false)}`}>
          <span className="mc-bars__label">{row.label}</span>
          <span className="mc-bars__track">
            <span className="mc-bars__bar" style={{
              width: visible ? `${Math.max(1.5, (Math.abs(row.value) / top) * 100)}%` : 0,
              background: series(i), transitionDelay: `${i * 60}ms`,
            }} />
            {chart.reference && (
              <span className="mc-bars__ref" style={{ left: `${(chart.reference.value / top) * 100}%` }}
                    title={`${chart.reference.label}: ${fmt(chart.reference.value, format, false)}`} />
            )}
          </span>
          <span className="mc-bars__value">{fmt(row.value, format)}</span>
        </div>
      ))}
      {chart.reference && <p className="mc-note"><span className="mc-note__ref" /> {chart.reference.label}: {fmt(chart.reference.value, format)}</p>}
    </div>
  );
}

/** Vertical columns (histogram, weekday, month) rising from the baseline. */
function Columns({ chart, visible }: { chart: Extract<MiniChart, { type: "columns" }>; visible: boolean }) {
  const [tip, setTip] = useState<number | null>(null);
  const rows = chart.rows.slice(0, 24);
  const top = Math.max(...rows.map((r) => r.value), 1e-9);
  const W = 420, H = 170, P = { l: 6, r: 6, t: 10, b: 30 };
  const step = (W - P.l - P.r) / rows.length;
  const every = Math.ceil(rows.length / 8);
  return (
    <div className="mc-chart" onPointerLeave={() => setTip(null)}>
      <svg viewBox={`0 0 ${W} ${H}`} className="mc-svg" role="img" aria-label={`${chart.y ?? "records"} by ${chart.x ?? "value"}`}>
        <line x1={P.l} x2={W - P.r} y1={H - P.b} y2={H - P.b} className="mc-axis" />
        {rows.map((row, i) => {
          const h = (row.value / top) * (H - P.t - P.b);
          return (
            <g key={i} onPointerEnter={() => setTip(i)}>
              <rect x={P.l + i * step} y={P.t} width={step} height={H - P.t - P.b} fill="transparent" />
              <rect x={P.l + i * step + step * 0.12} width={step * 0.76} y={H - P.b - h} height={h} rx={3}
                    className={`mc-col ${tip === i ? "is-active" : ""}`}
                    style={{ transform: visible ? "scaleY(1)" : "scaleY(0)", transformOrigin: `0 ${H - P.b}px`, transitionDelay: `${i * 35}ms` }} />
              {i % every === 0 && (
                <text x={P.l + i * step + step / 2} y={H - P.b + 14} textAnchor="middle" className="mc-tick">
                  {row.label.length > 9 ? `${row.label.slice(0, 8)}…` : row.label}
                </text>
              )}
            </g>
          );
        })}
      </svg>
      {tip != null && (
        <Tip x={((P.l + tip * step + step / 2) / W) * 100} y={20}>
          <strong>{rows[tip].label}</strong>: {fmt(rows[tip].value, "number", false)} {chart.y ?? ""}
        </Tip>
      )}
      {chart.markers && <p className="mc-note">{chart.markers.map((m) => `${m.label} ${m.value}`).join(" · ")}</p>}
    </div>
  );
}

/** Part-to-whole ring whose slices sweep in one after another. */
function Donut({ chart, visible }: { chart: Extract<MiniChart, { type: "donut" }>; visible: boolean }) {
  const [active, setActive] = useState<number | null>(null);
  const rows = chart.rows.slice(0, 6);
  const total = rows.reduce((s, r) => s + r.value, 0) || 1;
  const R = 52, C = 2 * Math.PI * R;
  const starts = rows.map((_, i) => rows.slice(0, i).reduce((s, r) => s + (r.value / total) * C, 0));
  const focus = active != null ? rows[active] : null;
  return (
    <div className="mc-donut">
      <svg viewBox="0 0 140 140" className="mc-donut__svg" role="img"
           aria-label={rows.map((r) => `${r.label} ${((r.value / total) * 100).toFixed(0)}%`).join(", ")}>
        <circle cx="70" cy="70" r={R} className="mc-donut__track" />
        {rows.map((row, i) => {
          const length = (row.value / total) * C;
          const dash = Math.max(0.5, length - (rows.length > 1 ? 2 : 0));
          const start = starts[i];
          return (
            <circle key={row.label} cx="70" cy="70" r={R} className={`mc-donut__slice ${active === i ? "is-active" : ""}`}
                    stroke={series(i)} strokeDasharray={`${visible ? dash : 0} ${C}`} strokeDashoffset={-start}
                    style={{ transitionDelay: `${i * 120}ms` }}
                    onPointerEnter={() => setActive(i)} onPointerLeave={() => setActive(null)} />
          );
        })}
        <text x="70" y="67" textAnchor="middle" className="mc-donut__value">
          {focus ? `${((focus.value / total) * 100).toFixed(0)}%` : fmt(total, "number")}
        </text>
        <text x="70" y="84" textAnchor="middle" className="mc-donut__label">{(focus?.label ?? chart.center ?? "Total").slice(0, 14)}</text>
      </svg>
      <ul className="mc-legend">
        {rows.map((row, i) => (
          <li key={row.label} className={active === i ? "is-active" : ""}
              onPointerEnter={() => setActive(i)} onPointerLeave={() => setActive(null)}>
            <span className="mc-swatch" style={{ background: series(i) }} />
            <span className="mc-legend__label">{row.label}</span>
            <span className="mc-legend__value">{((row.value / total) * 100).toFixed(0)}%</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** Half-ring gauge for one share, with smaller bars for related shares. */
function Gauge({ chart, visible }: { chart: Extract<MiniChart, { type: "gauge" }>; visible: boolean }) {
  const value = Math.max(0, Math.min(1, chart.value));
  const arc = "M 20 90 A 70 70 0 0 1 160 90";
  return (
    <div className="mc-gauge">
      <svg viewBox="0 0 180 104" className="mc-gauge__svg" role="img" aria-label={`${fmt(value, "percent")} ${chart.label}`}>
        <path d={arc} className="mc-gauge__track" pathLength={1} />
        <path d={arc} className="mc-gauge__arc" pathLength={1} style={{ strokeDasharray: `${visible ? value : 0} 1` }} />
        <text x="90" y="80" textAnchor="middle" className="mc-gauge__value">{fmt(value, "percent")}</text>
        <text x="90" y="98" textAnchor="middle" className="mc-gauge__label">{chart.label.slice(0, 26)}</text>
      </svg>
      {chart.rows && chart.rows.length > 0 && <Bars chart={{ type: "bars", rows: chart.rows, format: "percent" }} visible={visible} />}
    </div>
  );
}

/** Box plot per group on one shared scale. */
function BoxPlot({ rows, visible, shared }: { rows: BoxRow[]; visible: boolean; shared: boolean }) {
  const [tip, setTip] = useState<number | null>(null);
  const lo = Math.min(...rows.map((r) => r.min)), hi = Math.max(...rows.map((r) => r.max));
  const W = 420, rowH = 26, P = { l: 112, r: 14, t: 6 };
  const H = P.t * 2 + rows.length * rowH + (shared ? 18 : 0);
  const sx = (v: number, r: BoxRow) => {
    const [a, b] = shared ? [lo, hi] : [r.min, r.max];
    return P.l + ((v - a) / (b - a || 1)) * (W - P.l - P.r);
  };
  return (
    <div className="mc-chart" onPointerLeave={() => setTip(null)}>
      <svg viewBox={`0 0 ${W} ${H}`} className="mc-svg" role="img" aria-label="Range of values per row">
        {rows.map((r, i) => {
          const y = P.t + i * rowH + rowH / 2;
          return (
            <g key={r.label} className={`mc-box ${visible ? "is-in" : ""}`} style={{ transitionDelay: `${i * 90}ms` }}
               onPointerEnter={() => setTip(i)}>
              <rect x={0} y={y - rowH / 2} width={W} height={rowH} fill="transparent" />
              <text x={P.l - 8} y={y + 4} textAnchor="end" className="mc-tick mc-tick--label">
                {r.label.length > 16 ? `${r.label.slice(0, 15)}…` : r.label}
              </text>
              <line x1={sx(r.min, r)} x2={sx(r.max, r)} y1={y} y2={y} className="mc-box__whisker" />
              <rect x={sx(r.q1, r)} width={Math.max(2, sx(r.q3, r) - sx(r.q1, r))} y={y - 8} height={16} rx={4}
                    fill={series(i)} className="mc-box__body" />
              <line x1={sx(r.median, r)} x2={sx(r.median, r)} y1={y - 10} y2={y + 10} className="mc-box__median" />
            </g>
          );
        })}
        {shared && (
          <>
            <text x={P.l} y={H - 4} className="mc-tick">{fmt(lo, "number")}</text>
            <text x={W - P.r} y={H - 4} textAnchor="end" className="mc-tick">{fmt(hi, "number")}</text>
          </>
        )}
      </svg>
      {tip != null && (
        <Tip x={60} y={((P.t + tip * rowH) / H) * 100}>
          <strong>{rows[tip].label}</strong> · median {fmt(rows[tip].median, "number", false)} · middle half {fmt(rows[tip].q1, "number")}–{fmt(rows[tip].q3, "number")} · range {fmt(rows[tip].min, "number")}–{fmt(rows[tip].max, "number")} · {rows[tip].n.toLocaleString()} records
        </Tip>
      )}
    </div>
  );
}

/** Line + area drawn from left to right, with an optional dashed projection. */
function Trend({ chart, visible }: { chart: Extract<MiniChart, { type: "trend" }>; visible: boolean }) {
  const [tip, setTip] = useState<number | null>(null);
  const rows = chart.rows;
  const all = [...rows, ...(chart.forecast ?? [])];
  const W = 420, H = 170, P = { l: 8, r: 8, t: 12, b: 24 };
  const lo = Math.min(0, ...all.map((r) => r.value)), hi = Math.max(...all.map((r) => r.value), 1e-9);
  const sx = (i: number) => P.l + (i / Math.max(1, all.length - 1)) * (W - P.l - P.r);
  const sy = (v: number) => H - P.b - ((v - lo) / (hi - lo || 1)) * (H - P.t - P.b);
  const path = rows.map((r, i) => `${i ? "L" : "M"}${sx(i).toFixed(1)},${sy(r.value).toFixed(1)}`).join("");
  const areaPath = `${path}L${sx(rows.length - 1)},${H - P.b}L${sx(0)},${H - P.b}Z`;
  const ahead = chart.forecast?.length
    ? [`M${sx(rows.length - 1)},${sy(rows[rows.length - 1].value)}`, ...chart.forecast.map((f, j) => `L${sx(rows.length + j)},${sy(f.value)}`)].join("")
    : "";
  const mark = chart.highlight ? rows.findIndex((r) => r.label === chart.highlight) : -1;
  return (
    <div className="mc-chart" onPointerLeave={() => setTip(null)}
         onPointerMove={(e) => {
           const box = e.currentTarget.getBoundingClientRect();
           const i = Math.round((((e.clientX - box.left) / box.width) * W - P.l) / ((W - P.l - P.r) / Math.max(1, all.length - 1)));
           setTip(Math.max(0, Math.min(all.length - 1, i)));
         }}>
      <svg viewBox={`0 0 ${W} ${H}`} className="mc-svg" role="img" aria-label={`Trend from ${rows[0]?.label} to ${rows[rows.length - 1]?.label}`}>
        <line x1={P.l} x2={W - P.r} y1={H - P.b} y2={H - P.b} className="mc-axis" />
        <path d={areaPath} className={`mc-trend__area ${visible ? "is-in" : ""}`} />
        <path d={path} className="mc-trend__line" pathLength={1} style={{ strokeDasharray: 1, strokeDashoffset: visible ? 0 : 1 }} />
        {ahead && <path d={ahead} className="mc-trend__forecast" />}
        {mark >= 0 && <circle cx={sx(mark)} cy={sy(rows[mark].value)} r={6} className="mc-trend__mark" />}
        {tip != null && <line x1={sx(tip)} x2={sx(tip)} y1={P.t} y2={H - P.b} className="mc-cross" />}
        {tip != null && <circle cx={sx(tip)} cy={sy(all[tip].value)} r={4} className="mc-trend__dot" />}
        <text x={P.l} y={H - 6} className="mc-tick">{rows[0]?.label}</text>
        <text x={W - P.r} y={H - 6} textAnchor="end" className="mc-tick">{all[all.length - 1]?.label}</text>
      </svg>
      {tip != null && (
        <Tip x={(sx(tip) / W) * 100} y={(sy(all[tip].value) / H) * 100}>
          <strong>{tip >= rows.length ? `Projection ${all[tip].label}` : all[tip].label}</strong>: {fmt(all[tip].value, "number", false)}
        </Tip>
      )}
    </div>
  );
}

/** Cross-tab heatmap: cells fade in diagonally, darker = more records. */
function Heatmap({ chart, visible }: { chart: Extract<MiniChart, { type: "heatmap" }>; visible: boolean }) {
  const [tip, setTip] = useState<[number, number] | null>(null);
  const top = Math.max(...chart.cells.flat(), 1);
  return (
    <div className="mc-heat" style={{ gridTemplateColumns: `minmax(70px, 120px) repeat(${chart.cols.length}, minmax(0, 1fr))` }}
         onPointerLeave={() => setTip(null)}>
      <span className="mc-heat__corner">{chart.y} \ {chart.x}</span>
      {chart.cols.map((c) => <span key={c} className="mc-heat__col" title={c}>{c}</span>)}
      {chart.rows.map((r, i) => (
        <div key={r} className="mc-heat__line">
          <span className="mc-heat__row" title={r}>{r}</span>
          {chart.cols.map((c, j) => {
            const v = chart.cells[i]?.[j] ?? 0;
            return (
              <span key={c} className={`mc-heat__cell ${tip?.[0] === i && tip?.[1] === j ? "is-active" : ""}`}
                    style={{ opacity: visible ? 0.12 + (v / top) * 0.88 : 0, transitionDelay: `${(i + j) * 45}ms` }}
                    title={`${r} × ${c}: ${v.toLocaleString()} records`} onPointerEnter={() => setTip([i, j])}>
                {v.toLocaleString()}
              </span>
            );
          })}
        </div>
      ))}
    </div>
  );
}

/** Pareto: columns for each group plus the cumulative share line and the 80% mark. */
function Pareto({ chart, visible }: { chart: Extract<MiniChart, { type: "pareto" }>; visible: boolean }) {
  const [tip, setTip] = useState<number | null>(null);
  const rows = chart.rows;
  const W = 420, H = 180, P = { l: 6, r: 34, t: 10, b: 28 };
  const top = Math.max(...rows.map((r) => r.value), 1e-9);
  const step = (W - P.l - P.r) / rows.length;
  const yc = (share: number) => H - P.b - share * (H - P.t - P.b);
  const line = rows.map((r, i) => `${i ? "L" : "M"}${P.l + i * step + step / 2},${yc(r.cumulative)}`).join("");
  const threshold = chart.threshold ?? 0.8;
  return (
    <div className="mc-chart" onPointerLeave={() => setTip(null)}>
      <svg viewBox={`0 0 ${W} ${H}`} className="mc-svg" role="img" aria-label="Pareto chart">
        <line x1={P.l} x2={W - P.r} y1={yc(threshold)} y2={yc(threshold)} className="mc-pareto__threshold" />
        <text x={W - P.r + 4} y={yc(threshold) + 4} className="mc-tick">{Math.round(threshold * 100)}%</text>
        {rows.map((r, i) => {
          const h = (r.value / top) * (H - P.t - P.b);
          return (
            <g key={i} onPointerEnter={() => setTip(i)}>
              <rect x={P.l + i * step} y={P.t} width={step} height={H - P.t - P.b} fill="transparent" />
              <rect x={P.l + i * step + step * 0.15} width={step * 0.7} y={H - P.b - h} height={h} rx={3}
                    fill={r.cumulative <= threshold || i === 0 ? series(0) : "var(--qc-line-strong)"} className="mc-col"
                    style={{ transform: visible ? "scaleY(1)" : "scaleY(0)", transformOrigin: `0 ${H - P.b}px`, transitionDelay: `${i * 50}ms` }} />
              <text x={P.l + i * step + step / 2} y={H - P.b + 13} textAnchor="middle" className="mc-tick">
                {r.label.length > 6 ? `${r.label.slice(0, 5)}…` : r.label}
              </text>
            </g>
          );
        })}
        <path d={line} className="mc-pareto__line" pathLength={1} style={{ strokeDasharray: 1, strokeDashoffset: visible ? 0 : 1 }} />
      </svg>
      {tip != null && (
        <Tip x={((P.l + tip * step + step / 2) / W) * 100} y={20}>
          <strong>{rows[tip].label}</strong>: {fmt(rows[tip].value, "number", false)} · running total {fmt(rows[tip].cumulative, "percent")}
        </Tip>
      )}
    </div>
  );
}

/** Scatter whose dots pop in one after another. */
function Scatter({ chart, visible }: { chart: Extract<MiniChart, { type: "scatter" }>; visible: boolean }) {
  const [tip, setTip] = useState<number | null>(null);
  const W = 420, H = 200, P = { l: 44, r: 10, t: 10, b: 28 };
  const bounds = useMemo(() => {
    const xs = chart.points.map((p) => p.x), ys = chart.points.map((p) => p.y);
    return [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)];
  }, [chart.points]);
  const [x0, x1, y0, y1] = bounds;
  const sx = (v: number) => P.l + ((v - x0) / (x1 - x0 || 1)) * (W - P.l - P.r);
  const sy = (v: number) => H - P.b - ((v - y0) / (y1 - y0 || 1)) * (H - P.t - P.b);
  return (
    <div className="mc-chart" onPointerLeave={() => setTip(null)}>
      <svg viewBox={`0 0 ${W} ${H}`} className="mc-svg" role="img" aria-label={`${chart.y} against ${chart.x}`}>
        <line x1={P.l} x2={W - P.r} y1={H - P.b} y2={H - P.b} className="mc-axis" />
        <line x1={P.l} x2={P.l} y1={P.t} y2={H - P.b} className="mc-axis" />
        <text x={P.l - 5} y={P.t + 8} textAnchor="end" className="mc-tick">{fmt(y1, "number")}</text>
        <text x={P.l - 5} y={H - P.b} textAnchor="end" className="mc-tick">{fmt(y0, "number")}</text>
        <text x={(P.l + W) / 2} y={H - 6} textAnchor="middle" className="mc-tick">{chart.x} →</text>
        {chart.points.map((p, i) => (
          <circle key={i} cx={sx(p.x)} cy={sy(p.y)} r={tip === i ? 6 : 3.6} className={`mc-dot ${visible ? "is-in" : ""}`}
                  style={{ transitionDelay: `${Math.min(i * 4, 900)}ms` }} onPointerEnter={() => setTip(i)} />
        ))}
      </svg>
      {tip != null && (
        <Tip x={(sx(chart.points[tip].x) / W) * 100} y={(sy(chart.points[tip].y) / H) * 100}>
          {chart.x}: {chart.points[tip].x.toLocaleString()} · {chart.y}: {chart.points[tip].y.toLocaleString()}
        </Tip>
      )}
    </div>
  );
}

export function MiniChartView({ chart, visible }: { chart: MiniChart; visible: boolean }) {
  switch (chart.type) {
    case "bars": return chart.rows.length ? <Bars chart={chart} visible={visible} /> : null;
    case "columns": return chart.rows.length ? <Columns chart={chart} visible={visible} /> : null;
    case "donut": return chart.rows.length ? <Donut chart={chart} visible={visible} /> : null;
    case "gauge": return <Gauge chart={chart} visible={visible} />;
    case "box": return chart.rows.length ? <BoxPlot rows={chart.rows} visible={visible} shared /> : null;
    case "ranges": return chart.rows.length ? <BoxPlot rows={chart.rows} visible={visible} shared={false} /> : null;
    case "trend": return chart.rows.length > 1 ? <Trend chart={chart} visible={visible} /> : null;
    case "heatmap": return chart.rows.length && chart.cols.length ? <Heatmap chart={chart} visible={visible} /> : null;
    case "pareto": return chart.rows.length ? <Pareto chart={chart} visible={visible} /> : null;
    case "scatter": return chart.points.length ? <Scatter chart={chart} visible={visible} /> : null;
    default: return null;
  }
}
