"use client";

import { useMemo, useState } from "react";
import {
  Activity, BadgeCheck, Gauge, Layers, Lightbulb, MessageSquarePlus, RefreshCw, ShieldCheck, Sparkles, TriangleAlert,
} from "lucide-react";

import { AiBriefing } from "@/components/lab/ai-briefing";
import { MiniChartView, type MiniChart } from "@/components/lab/mini-charts";
import { CountUp, useReveal } from "@/components/lab/shared";
import { ToolPage, useApi, useAsk } from "@/components/tools/shared";
import { useLocalStorage } from "@/lib/use-browser";

/**
 * Automated insights (backend/auto_insights.py + backend/data_views.py):
 * patterns found in every record of one dataset (trends, anomalies,
 * correlations, segment gaps) plus what the data looks like (distributions,
 * composition, rankings, timelines, quality). One card per kind, so every
 * card is a different type of insight, each with an animated chart, the
 * supporting numbers, why it matters, evidence, confidence and limitations.
 */

type Dataset = { name: string; label: string; rows: number };
type Insight = {
  id: string;
  rank: number;
  kind: string;
  category: string;
  title: string;
  finding: string;
  numbers: { label: string; value: string }[];
  why_it_matters: string;
  evidence: { dataset: string; columns: string[]; method: string; pipeline?: unknown[] };
  recommendation: string;
  confidence: "high" | "medium" | "low";
  confidence_reason: string;
  limitations: string;
  priority: number;
  tags?: string[];
  chart?: MiniChart | null;
  ask?: string | null;
};
type Result = {
  dataset: string; rows_analyzed: number; total_rows: number; sampled: boolean; metric: string | null;
  columns?: Record<string, { role: string; missing: number }>; insights: Insight[]; note?: string;
};

/** Accent colour per category, so the grid reads at a glance. */
const CATEGORY_HUE: Record<string, number> = {
  "trend": 1, "timeline": 1, "anomaly": 6, "correlation": 3, "segment comparison": 4, "top and bottom performers": 2,
  "ranking": 2, "concentration": 5, "composition": 7, "distribution": 3, "data quality": 6, "overview": 8, "text": 5,
};

function InsightCard({ insight, index, onAsk }: { insight: Insight; index: number; onAsk: (q: string) => void }) {
  const [open, setOpen] = useState(false);
  const { ref, visible } = useReveal<HTMLElement>();
  const hue = CATEGORY_HUE[insight.category] ?? ((index % 8) + 1);
  const question = insight.ask
    || `In ${insight.evidence.dataset}, ${insight.title.toLowerCase()}. Show the supporting data for ${insight.evidence.columns.join(" and ")}.`;
  return (
    <article ref={ref} className={`ai-card ai-card--${insight.confidence} ${visible ? "is-visible" : ""}`}
             style={{ ["--ai-hue" as string]: `var(--qc-series-${hue})`, transitionDelay: `${(index % 3) * 80}ms` }}>
      <header className="ai-card__head">
        <span className="ai-rank">#{insight.rank}</span>
        <span className="ai-cat">{insight.category}</span>
        {(insight.tags ?? []).filter((t) => t !== "data quality").map((t) => <span key={t} className={`ai-tag ai-tag--${t}`}>{t}</span>)}
        <span className={`ai-conf ai-conf--${insight.confidence}`} title={insight.confidence_reason}>
          <Gauge size={12} /> {insight.confidence}
        </span>
      </header>
      <h3>{insight.title}</h3>
      <p>{insight.finding}</p>
      {insight.chart && <div className="ai-chart"><MiniChartView chart={insight.chart} visible={visible} /></div>}
      <dl className="ai-numbers">
        {insight.numbers.map((n, i) => (
          <div key={`${n.label}-${i}`} style={{ transitionDelay: `${200 + i * 70}ms` }}><dt>{n.label}</dt><dd>{n.value}</dd></div>
        ))}
      </dl>
      <p className="ai-why"><strong>Why it matters:</strong> {insight.why_it_matters}</p>
      <p className="ai-rec"><Lightbulb size={13} /> <strong>Recommended:</strong> {insight.recommendation}</p>
      <div className="ai-card__actions">
        <button type="button" className="qc-ghost-button" onClick={() => setOpen((v) => !v)} aria-expanded={open}>
          {open ? "Hide evidence" : "Evidence & limitations"}
        </button>
        <button type="button" className="qc-ghost-button" onClick={() => onAsk(question)}>
          <MessageSquarePlus size={13} /> Ask AI
        </button>
      </div>
      {open && (
        <div className="ai-evidence">
          <p><BadgeCheck size={13} /> Dataset <code>{insight.evidence.dataset}</code> · columns {insight.evidence.columns.map((c) => <code key={c}>{c}</code>)}</p>
          <p><strong>Method:</strong> {insight.evidence.method}</p>
          <p><strong>Confidence:</strong> {insight.confidence} — {insight.confidence_reason}</p>
          <p><strong>Limitations:</strong> {insight.limitations}</p>
          {insight.evidence.pipeline && <pre className="qi-code">{JSON.stringify(insight.evidence.pipeline, null, 2)}</pre>}
        </div>
      )}
    </article>
  );
}

function Stat({ icon, label, value, format = "number", index }: {
  icon: React.ReactNode; label: string; value: number; format?: "number" | "percent"; index: number;
}) {
  const { ref, visible } = useReveal<HTMLDivElement>();
  return (
    <div ref={ref} className={`ai-stat ${visible ? "is-visible" : ""}`} style={{ animationDelay: `${index * 80}ms` }}>
      <span className="ai-stat__icon">{icon}</span>
      <span className="ai-stat__value"><CountUp value={value} format={format} start={visible} /></span>
      <span className="ai-stat__label">{label}</span>
    </div>
  );
}

export function AutoInsightsPage() {
  const ask = useAsk();
  const datasets = useApi<{ datasets: Dataset[] }>("/api/explorer/datasets");
  const list = useMemo(() => datasets.data?.datasets ?? [], [datasets.data]);
  const [stored, setStored] = useLocalStorage("qc-auto-insights-dataset");
  const selected = stored && list.some((d) => d.name === stored) ? stored : list[0]?.name ?? "";
  const result = useApi<Result>(selected ? `/api/insights/auto?collection=${encodeURIComponent(selected)}&views=1` : null);
  const [filter, setFilter] = useState("all");
  const data = result.data && result.data.dataset === selected ? result.data : null;
  const insights = useMemo(() => data?.insights ?? [], [data]);
  const filters = useMemo(() => ["all", ...Array.from(new Set(insights.flatMap((i) => [i.category, ...(i.tags ?? [])])))], [insights]);
  const active = filters.includes(filter) ? filter : "all";
  const shown = insights.filter((i) => active === "all" || i.category === active || (i.tags ?? []).includes(active));
  const columns = data?.columns ? Object.values(data.columns) : [];
  const cells = data ? columns.length * data.rows_analyzed : 0;
  const filled = cells ? 1 - columns.reduce((s, c) => s + c.missing, 0) / cells : 0;

  return (
    <ToolPage
      icon={<Sparkles size={14} />}
      eyebrow="Insights"
      title="Automated insights"
      description="Every record of a dataset, analysed: trends, anomalies, correlations, segment gaps, distributions, rankings and data quality. One card per kind of insight, each with its evidence and confidence."
      actions={
        <div className="ai-actions">
          <select className="qc-select" value={selected} onChange={(e) => setStored(e.target.value)} aria-label="Dataset">
            {list.map((d) => <option key={d.name} value={d.name}>{d.label} ({d.rows.toLocaleString()} rows)</option>)}
          </select>
          <button type="button" className="qc-ghost-button" onClick={result.reload} disabled={result.loading}>
            <RefreshCw size={13} /> Re-run
          </button>
        </div>
      }
    >
      {datasets.error && <p className="qr-error"><TriangleAlert size={14} /> {datasets.error}</p>}
      {!datasets.loading && !list.length && !datasets.error && (
        <div className="ai-empty">No datasets are available to you yet. Upload a CSV or Excel file in the Data explorer.</div>
      )}
      {result.loading && (
        <div className="ai-loading" role="status">
          <span className="ai-scan" aria-hidden="true"><span /><span /><span /><span /></span> Analysing every record…
        </div>
      )}
      {result.error && <p className="qr-error"><TriangleAlert size={14} /> {result.error}</p>}
      {data && !result.loading && (
        <>
          <section className="ai-hero" aria-label="Summary">
            <Stat index={0} icon={<Layers size={16} />} label={data.sampled ? "records analysed (sample)" : "records analysed"} value={data.rows_analyzed} />
            <Stat index={1} icon={<Sparkles size={16} />} label="different insights" value={insights.length} />
            <Stat index={2} icon={<Activity size={16} />} label="columns profiled" value={columns.length} />
            <Stat index={3} icon={<ShieldCheck size={16} />} label="cells filled" value={filled} format="percent" />
          </section>
          <AiBriefing key={selected} collection={selected} view="insights" />
          {data.metric && <p className="ai-summary">Main measure: <code>{data.metric}</code> · ranked by impact × confidence · <span className="qr-badge qr-badge--verified">Verified from the data</span></p>}
          <div className="ai-filters" role="tablist" aria-label="Filter insights">
            {filters.map((f) => (
              <button key={f} type="button" role="tab" aria-selected={active === f}
                      className={`ai-filter ${active === f ? "is-active" : ""}`} onClick={() => setFilter(f)}>
                {f} {f !== "all" && <span className="ai-filter__n">{insights.filter((i) => i.category === f || (i.tags ?? []).includes(f)).length}</span>}
              </button>
            ))}
          </div>
          {shown.length === 0 ? (
            <div className="ai-empty">
              {insights.length ? "No insights in this category." : "This dataset has no rows to analyse yet."}
            </div>
          ) : (
            <div className="ai-grid">{shown.map((i, n) => <InsightCard key={i.id} insight={i} index={n} onAsk={ask} />)}</div>
          )}
          {insights.length > 0 && insights.length < 10 && (
            <p className="ai-summary">
              This dataset has {columns.length} column(s), so {insights.length} different kinds of insight apply. Files with
              more columns (numbers, categories, dates) get more.
            </p>
          )}
        </>
      )}
    </ToolPage>
  );
}
