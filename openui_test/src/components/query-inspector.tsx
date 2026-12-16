"use client";

import { useState } from "react";
import { defineArtifactRenderer, useNav } from "@openuidev/react-ui";
import { BadgeCheck, ChevronDown, Database, FileSpreadsheet, ShieldCheck, Table2, TriangleAlert, UserRoundSearch, Wand2 } from "lucide-react";

import { TOOL_ROUTES } from "@/components/app-sidebar";
import { PeopleSampleSheet } from "@/components/people-sample-sheet";
import { downloadRowsCsv, FollowUpSuggestions, KpiStatCards, ResultsTable, type FollowUp, type KpiCard } from "@/components/query-results";
import { describeQuery } from "@/lib/query-describe";
import { mongoToExplorerFilters, queryFilter, useExplorerLink } from "@/lib/explorer-link";

/**
 * Branded renderers for the backend's tool calls, registered with OpenUI's
 * official artifact-renderer API. The backend emits `query_mongodb` and
 * `route_question` as AG-UI tool calls; these renderers show them as a
 * compact inline card plus a full "query inspector" side panel.
 */

type QueryArgs = {
  collection?: string;
  operation?: string;
  filters?: unknown;
  pipeline?: unknown[];
  fields?: string[];
  field?: string;
};

type QueryResult = {
  ok?: boolean;
  rows_returned?: number;
  truncated?: boolean;
  latency_ms?: number;
  preview?: Record<string, unknown>[];
  error?: string;
  field_fixes?: Record<string, string>;
  provenance?: Provenance;
  kpis?: KpiCard[];
  follow_ups?: FollowUp[];
  /** Individual names were asked for but the data holds only summary counts. */
  limitation?: string;
  /** Set only when the person asked for a sample (backend chat_service.sample_offer). */
  sample?: { offer: boolean; reason?: string };
};

type ProvenanceDataset = {
  name: string;
  label: string;
  version: number | null;
  source: string;
  filename?: string | null;
  sheet?: string | null;
  imported_by?: string | null;
  imported_at?: string | null;
  rows?: number | null;
  row_kind?: string | null;
  mapping?: { mapping_version: number; status: string } | null;
  original_columns?: Record<string, string>;
};

type SourceRows = {
  available: boolean;
  reason?: string;
  filename?: string | null;
  sheet?: string | null;
  row_word?: string;
  matching_records?: number;
  rows?: number[];
  shown?: number;
  exact?: boolean;
  scope?: string;
};

type Provenance = {
  trust: string;
  trust_label: string;
  datasets: ProvenanceDataset[];
  columns: string[];
  filters: unknown[];
  calculation: string;
  note: string;
  explanation?: string;
  source_rows?: SourceRows;
  query_id?: string;
  rows_returned?: number | null;
};

/** Real file rows behind the result, or the reason they cannot be listed (never invented). */
function SourceRowsPanel({ rows }: { rows: SourceRows }) {
  if (!rows.available) {
    return <p className="qi-columns"><span>Source rows</span><em className="qi-muted">{rows.reason}</em></p>;
  }
  const word = rows.row_word ?? "row";
  const list = rows.rows ?? [];
  return (
    <div className="pv-rows">
      <p className="qi-columns">
        <span>Source rows</span>
        <em className="qi-muted">
          {(rows.matching_records ?? 0).toLocaleString()} {rows.scope}
          {rows.sheet ? ` · worksheet ${rows.sheet}` : ""}
          {list.length < (rows.matching_records ?? 0) ? ` · first ${list.length} shown` : ""}
        </em>
      </p>
      {list.length > 0 && (
        <div className="pv-rows__list" aria-label={`${word} numbers in the original file`}>
          {list.map((n) => <span key={n} title={`${word} ${n} of ${rows.filename ?? "the file"}`}>{word} {n}</span>)}
        </div>
      )}
    </div>
  );
}

/** Where an internal answer's numbers came from: dataset, version, file, columns, filters. */
function ProvenancePanel({ data }: { data: Provenance }) {
  return (
    <section className="qi-prov" aria-label="Data sources">
      <h3 className="qi-panel__subtitle">
        <BadgeCheck size={14} /> Sources <span className="qr-badge qr-badge--verified">{data.trust_label}</span>
      </h3>
      <ul className="qi-prov__datasets">
        {data.datasets.map((d) => (
          <li key={d.name}>
            <FileSpreadsheet size={14} />
            <div>
              <strong>{d.label}</strong> <code>{d.name}</code>
              {d.version != null && <span className="qi-prov__ver">v{d.version}</span>}
              <span className="qi-muted">
                {" · "}
                {d.source === "upload"
                  ? [d.filename, d.sheet ? `sheet ${d.sheet}` : null, d.imported_by ? `imported by ${d.imported_by}` : null,
                     d.imported_at ? new Date(d.imported_at).toLocaleString() : null].filter(Boolean).join(" · ")
                  : "shared collection"}
                {typeof d.rows === "number" ? ` · ${d.rows.toLocaleString()} rows` : ""}
              </span>
            </div>
          </li>
        ))}
      </ul>
      {data.explanation && <p className="qi-prov__calc"><strong>Where this came from:</strong> {data.explanation}</p>}
      {data.calculation && <p className="qi-prov__calc"><strong>Calculation:</strong> {data.calculation}</p>}
      {data.columns.length > 0 && (
        <p className="qi-columns">
          <span>Columns</span>
          {data.columns.map((c) => {
            const original = data.datasets[0]?.original_columns?.[c];
            return <code key={c} title={original ? `Column "${original}" in the file` : undefined}>{original ? `${original} → ${c}` : c}</code>;
          })}
        </p>
      )}
      {data.datasets[0]?.mapping && (
        <p className="qi-columns">
          <span>Field meanings</span>
          <em className="qi-muted">mapping v{data.datasets[0].mapping.mapping_version} · {data.datasets[0].mapping.status === "confirmed" ? "confirmed by a person" : "suggested, not yet confirmed"}</em>
        </p>
      )}
      {data.source_rows && <SourceRowsPanel rows={data.source_rows} />}
      {data.query_id && <p className="qi-columns"><span>Query ID</span><code>{data.query_id}</code></p>}
      <p className="qi-columns">
        <span>Filters</span>
        {data.filters.length ? data.filters.map((f, i) => <code key={i}>{JSON.stringify(f)}</code>) : <em className="qi-muted">none (all records)</em>}
      </p>
      <p className="qi-prov__note">
        <span className="qr-badge qr-badge--verified">Verified</span> numbers from this query ·{" "}
        <span className="qr-badge qr-badge--ai">AI-written</span> wording around them. {data.note}
      </p>
    </section>
  );
}

type QueryProps = { args: QueryArgs; result: QueryResult | null; streaming: boolean; id: string };

function parseJSON<T>(value: unknown): T | null {
  if (value == null) return null;
  if (typeof value === "object") return value as T;
  try {
    return JSON.parse(String(value)) as T;
  } catch {
    return null;
  }
}

function cell(value: unknown): string {
  if (value == null) return "";
  if (typeof value === "number") return Number.isInteger(value) ? value.toLocaleString() : value.toLocaleString(undefined, { maximumFractionDigits: 2 });
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

function PreviewTable({ rows }: { rows: Record<string, unknown>[] }) {
  const columns = Array.from(new Set(rows.flatMap((row) => Object.keys(row)))).slice(0, 8);
  if (!rows.length) return <p className="qi-muted">No rows returned.</p>;
  return (
    <div className="qi-table-wrap">
      <table className="qi-table">
        <thead>
          <tr>{columns.map((column) => <th key={column} scope="col">{column}</th>)}</tr>
        </thead>
        <tbody>
          {rows.map((row, index) => (
            <tr key={index}>{columns.map((column) => <td key={column}>{cell(row[column])}</td>)}</tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** "Show me the rows behind this answer": opens the Data explorer with the query's filters. */
function OpenInExplorer({ args }: { args: QueryArgs }) {
  const { navigate } = useNav();
  const open = useExplorerLink((s) => s.open);
  if (!args.collection) return null;
  const filters = mongoToExplorerFilters(queryFilter(args));
  const joins = (args.pipeline ?? []).some((stage) => stage && typeof stage === "object" && ("$lookup" in stage || "$unionWith" in stage));
  const note = filters === null
    ? "The answer's filter is too complex to replay here, so all rows are shown."
    : joins
      ? "This answer also used joined data; only the main dataset is shown."
      : "Rows behind the chat answer";
  return (
    <button
      type="button"
      className="qi-open"
      onClick={() => {
        open({ dataset: args.collection as string, filters: filters ?? [], note });
        navigate(TOOL_ROUTES.explorer);
      }}
    >
      <Table2 size={14} /> Open these rows in Data explorer
    </button>
  );
}

/**
 * The result workspace under the query chip: KPI cards, next-step
 * suggestions, the results table (folded until opened) and the five-person
 * people sample. Only shown for a successful query with rows.
 */
function ResultWorkspace({ args, result }: { args: QueryArgs; result: QueryResult }) {
  const [tableOpen, setTableOpen] = useState(false);
  const [sampleOpen, setSampleOpen] = useState(false);
  const rows = result.preview ?? [];
  const filename = `${args.collection ?? "results"}.csv`;
  const source = result.provenance?.datasets?.[0]?.label ?? args.collection;
  return (
    <div className="qr-workspace">
      {result.limitation && (
        <p className="qr-note" role="note"><TriangleAlert size={14} aria-hidden="true" /> {result.limitation}</p>
      )}
      <KpiStatCards cards={result.kpis ?? []} />
      <FollowUpSuggestions items={result.follow_ups ?? []} onExport={rows.length ? () => downloadRowsCsv(rows, filename) : undefined} />
      <div className="qr-workspace__actions">
        <button type="button" className="qr-action" aria-expanded={tableOpen} onClick={() => setTableOpen((open) => !open)}>
          <Table2 size={14} aria-hidden="true" />
          {tableOpen ? "Hide results table" : `Results table (${rows.length.toLocaleString()} row${rows.length === 1 ? "" : "s"})`}
          <ChevronDown size={14} aria-hidden="true" className="qr-action__chevron" data-open={tableOpen} />
        </button>
        {result.sample?.offer && (
          <button type="button" className="qr-action" onClick={() => setSampleOpen(true)}>
            <UserRoundSearch size={14} aria-hidden="true" /> Five-person sample
          </button>
        )}
      </div>
      {result.sample && !result.sample.offer && result.sample.reason && (
        <p className="qr-note" role="note">{result.sample.reason}</p>
      )}
      {tableOpen && (
        <ResultsTable rows={rows} totalRows={result.rows_returned} truncated={result.truncated} filename={filename} />
      )}
      {sampleOpen && <PeopleSampleSheet query={args} source={source} onClose={() => setSampleOpen(false)} />}
    </div>
  );
}

export const queryInspectorRenderer = defineArtifactRenderer<QueryProps>({
  type: "qc_mongodb_query",
  toolName: "query_mongodb",
  parser: ({ args, response }, { isStreaming }) => {
    const stored = parseJSON<QueryResult & { query?: QueryArgs }>(response);
    // A saved artifact (Artifacts library) has no tool-call args: the backend
    // keeps the executed query in its content instead (backend/artifacts.py).
    const parsedArgs = parseJSON<QueryArgs>(args) ?? stored?.query ?? {};
    const { query: _query, ...result } = stored ?? {};
    void _query;
    const id = `${parsedArgs.collection ?? "query"}-${JSON.stringify(parsedArgs).length}`;
    return {
      props: { args: parsedArgs, result: stored ? result : null, streaming: isStreaming, id },
      meta: null,
    };
  },
  preview: ({ args, result, streaming }, controls) => {
    const failed = result && result.ok === false;
    const chip = (
      <button type="button" className={`qi-chip ${failed ? "qi-chip--error" : ""}`} onClick={controls.toggle}>
        {failed ? <TriangleAlert size={15} /> : <Database size={15} />}
        <span className="qi-chip__title">
          {streaming || !result
            ? "Running validated query…"
            : failed
              ? "Query did not pass validation"
              : `${args.operation ?? "query"} · ${args.collection ?? ""}`}
        </span>
        {result?.ok && (
          <span className="qi-chip__meta">
            {result.rows_returned} row{result.rows_returned === 1 ? "" : "s"}
            {typeof result.latency_ms === "number" ? ` · ${(result.latency_ms / 1000).toFixed(1)}s` : ""}
          </span>
        )}
        <span className="qi-chip__badge">
          <ShieldCheck size={13} /> read-only
        </span>
      </button>
    );
    if (streaming || !result?.ok || !(result.preview?.length || result.kpis?.length)) return chip;
    return (
      <div className="qr-result">
        {chip}
        <ResultWorkspace args={args} result={result} />
      </div>
    );
  },
  actual: ({ args, result }) => (
    <div className="qi-panel">
      <h2 className="qi-panel__title">
        <Database size={18} /> Query inspector
      </h2>
      <dl className="qi-facts">
        <div><dt>Collection</dt><dd>{args.collection ?? "—"}</dd></div>
        <div><dt>Operation</dt><dd>{args.operation ?? "—"}</dd></div>
        <div><dt>Rows</dt><dd>{result?.rows_returned ?? "—"}{result?.truncated ? " (limit reached)" : ""}</dd></div>
        <div><dt>Validation</dt><dd>{result?.ok === false ? "Rejected" : "Passed allowlist validator"}</dd></div>
      </dl>
      <h3 className="qi-panel__subtitle">What was calculated</h3>
      <ol className="qi-steps">
        {describeQuery(args).steps.map((step, index) => <li key={index}>{step}</li>)}
      </ol>
      {describeQuery(args).columns.length > 0 && (
        <p className="qi-columns">
          <span>Columns used</span>
          {describeQuery(args).columns.map((column) => <code key={column}>{column}</code>)}
        </p>
      )}
      {result?.field_fixes && Object.keys(result.field_fixes).length > 0 && (
        <p className="qi-fixes">
          <Wand2 size={13} /> Field names matched automatically:{" "}
          {Object.entries(result.field_fixes).map(([from, to]) => <span key={from}><code>{from}</code> → <code>{to}</code></span>)}
        </p>
      )}
      {result?.provenance && <ProvenancePanel data={result.provenance} />}
      <OpenInExplorer args={args} />
      <h3 className="qi-panel__subtitle">Executed query</h3>
      <pre className="qi-code">{JSON.stringify(args, null, 2)}</pre>
      {result?.preview && (
        <>
          <h3 className="qi-panel__subtitle">Result preview</h3>
          <PreviewTable rows={result.preview} />
        </>
      )}
      {result?.error && <p className="qi-error">{result.error}</p>}
    </div>
  ),
  label: "MongoDB query",
  icon: <Database size={16} />,
});

type RouteResult = { route?: string; confidence?: number; source?: string; lane?: string; lane_reason?: string };

const LANE_LABELS: Record<string, string> = {
  internal: "internal data",
  external: "web research",
  hybrid: "internal data + web research",
  general: "no data lane",
};

const ROUTE_LABELS: Record<string, string> = {
  database_query: "Database question",
  general_chat: "General question",
  browser_task: "Browser task",
};

export const routeRenderer = defineArtifactRenderer<{ result: RouteResult | null }>({
  type: "qc_route",
  toolName: "route_question",
  parser: ({ response }) => ({ props: { result: parseJSON<RouteResult>(response) }, meta: null }),
  preview: ({ result }) => (
    <div className="qi-route" aria-label="Routing decision">
      <span className="qi-route__dot" />
      {result ? (
        <>
          Routed as <strong>{ROUTE_LABELS[result.route ?? ""] ?? result.route}</strong>
          <span className="qi-muted">
            {" "}by {result.source === "jev" ? "Jev" : result.source}
            {typeof result.confidence === "number" ? ` · ${(result.confidence * 100).toFixed(0)}%` : ""}
          </span>
          {result.lane && result.lane !== "general" && (
            <span className={`qr-badge qr-badge--${result.lane === "internal" ? "verified" : "external"}`} title={result.lane_reason}>
              {LANE_LABELS[result.lane] ?? result.lane}
            </span>
          )}
        </>
      ) : (
        "Routing…"
      )}
    </div>
  ),
  actual: ({ result }) => <pre className="qi-code">{JSON.stringify(result, null, 2)}</pre>,
  label: "Routing",
});

export const artifactRenderers = [queryInspectorRenderer, routeRenderer];
