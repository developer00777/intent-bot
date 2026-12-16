"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  CalendarDays,
  ChevronLeft,
  ChevronRight,
  ChevronsLeft,
  ChevronsRight,
  Columns3,
  Database,
  Download,
  FileSpreadsheet,
  Filter,
  Globe2,
  Hash,
  History,
  Lock,
  MessageSquarePlus,
  Plus,
  RefreshCw,
  Search,
  Sigma,
  Table2,
  ToggleLeft,
  Trash2,
  TriangleAlert,
  Type,
  Undo2,
  Upload,
  X,
} from "lucide-react";

import { BatchUpload } from "@/components/batch-upload";
import { LoadState, ToolPage, useApi, useAsk } from "@/components/tools/shared";
import { authFetch, errorMessage } from "@/lib/api";
import { useExplorerLink, type ExplorerFilter } from "@/lib/explorer-link";
import { notifyProjectsChanged } from "@/lib/project";
import { useCan } from "@/lib/session";
import { useLocalStorage } from "@/lib/use-browser";

/**
 * Data explorer: every row and column of every dataset the user may read,
 * in a spreadsheet-style grid (server-side paging, search, filters, sort,
 * column picker), a per-column profile, and safe cell editing with undo for
 * the owner. Backed by backend/explorer.py; nothing here is sample data.
 */

type DatasetInfo = {
  name: string;
  label: string;
  rows: number;
  columns: number;
  source: "upload" | "sample";
  filename?: string | null;
  sheet?: string | null;
  owner?: string | null;
  visibility: "private" | "everyone";
  uploaded_at?: string | null;
  project?: string | null;
  tags: string[];
  can_edit: boolean;
  quality_score?: number | null;
  temporary?: boolean;
  expires_at?: string | null;
  /** A file with several count tables, stored as one table: its Type values. */
  types?: string[];
};

type Column = { name: string; type: string; pii: boolean; derived: boolean };
type Row = { _rid: string } & Record<string, unknown>;
type RowsBody = {
  dataset: string;
  label: string;
  columns: Column[];
  rows: Row[];
  total: number;
  total_unfiltered: number;
  page: number;
  size: number;
  pages: number;
  can_edit: boolean;
  masked: boolean;
  source: string;
};
type ColumnProfile = {
  name: string;
  type: string;
  pii: boolean;
  derived: boolean;
  filled: number;
  missing: number;
  fill_rate: number;
  distinct: number;
  unique: boolean;
  top: { value: string; count: number }[];
  stats?: {
    min: number; max: number; mean: number; median: number; q1: number; q3: number; std: number; sum: number;
    outliers: number; histogram: { from: number; to: number; count: number }[];
  };
};
type ProfileBody = {
  rows: number;
  profiled_rows: number;
  sampled: boolean;
  columns: ColumnProfile[];
  issues: { column: string; kind: string; message: string }[];
};
type Edit = { id: string; row_id: string; column: string; old: unknown; new: unknown; user: string; at: string; undone: boolean };

const PAGE_SIZES = [25, 50, 100, 250, 500];
const NUMERIC = new Set(["int", "float"]);
const OPS: { value: ExplorerFilter["op"]; label: string; types: "all" | "number" | "text" }[] = [
  { value: "eq", label: "is", types: "all" },
  { value: "ne", label: "is not", types: "all" },
  { value: "contains", label: "contains", types: "text" },
  { value: "not_contains", label: "does not contain", types: "text" },
  { value: "starts", label: "starts with", types: "text" },
  { value: "ends", label: "ends with", types: "text" },
  { value: "gt", label: ">", types: "number" },
  { value: "gte", label: "≥", types: "number" },
  { value: "lt", label: "<", types: "number" },
  { value: "lte", label: "≤", types: "number" },
  { value: "empty", label: "is empty", types: "all" },
  { value: "not_empty", label: "is not empty", types: "all" },
];
const OP_LABEL = Object.fromEntries(OPS.map((o) => [o.value, o.label])) as Record<string, string>;

function TypeIcon({ type }: { type: string }) {
  if (NUMERIC.has(type)) return <Hash size={12} aria-label="number" />;
  if (type === "bool") return <ToggleLeft size={12} aria-label="yes/no" />;
  if (type === "date" || type === "datetime") return <CalendarDays size={12} aria-label="date" />;
  return <Type size={12} aria-label="text" />;
}

function formatCell(value: unknown, type: string) {
  if (value === null || value === undefined || value === "") return null;
  if (typeof value === "number") {
    return Number.isInteger(value) ? value.toLocaleString() : value.toLocaleString(undefined, { maximumFractionDigits: 4 });
  }
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (typeof value === "object") return JSON.stringify(value);
  if (type === "date" && typeof value === "string" && value.length > 10 && value.endsWith("T00:00:00")) return value.slice(0, 10);
  return String(value);
}

function compact(n: number) {
  return n.toLocaleString(undefined, { notation: n >= 100_000 ? "compact" : "standard", maximumFractionDigits: 1 });
}

/** The dataset library, grouped: my uploads (workbooks as folders of sheets), shared, built-in. */
function DatasetLibrary({
  datasets,
  selected,
  username,
  onSelect,
  onUpload,
}: {
  datasets: DatasetInfo[];
  selected: string;
  username: string;
  onSelect: (name: string) => void;
  onUpload: () => void;
}) {
  const [query, setQuery] = useState("");
  const match = (d: DatasetInfo) =>
    !query || `${d.label} ${d.name} ${d.filename ?? ""} ${d.tags.join(" ")}`.toLowerCase().includes(query.toLowerCase());
  const visible = datasets.filter(match);
  const groups: { title: string; items: DatasetInfo[] }[] = [
    { title: "My uploads", items: visible.filter((d) => d.source === "upload" && d.owner === username) },
    { title: "Shared uploads", items: visible.filter((d) => d.source === "upload" && d.owner !== username) },
  ];

  const item = (d: DatasetInfo) => (
    <button
      key={d.name}
      type="button"
      className="dx-lib__item"
      aria-current={d.name === selected}
      onClick={() => onSelect(d.name)}
      title={d.filename ? `${d.filename}${d.sheet ? ` · ${d.sheet}` : ""}` : d.name}
    >
      {d.source === "upload" ? <FileSpreadsheet size={14} /> : <Database size={14} />}
      <span className="dx-lib__text">
        <strong>{d.label}</strong>
        <span>{compact(d.rows)} rows · {d.columns} cols</span>
      </span>
      {d.source === "upload" && (d.visibility === "private"
        ? <Lock size={12} aria-label="Private" className="dx-lib__vis" />
        : <Globe2 size={12} aria-label="Shared with everyone" className="dx-lib__vis" />)}
    </button>
  );

  return (
    <aside className="dx-lib" aria-label="Datasets">
      <div className="dx-lib__head">
        <label className="dx-search">
          <Search size={14} aria-hidden="true" />
          <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Find a dataset" aria-label="Find a dataset" />
        </label>
        <button type="button" className="qc-primary-button dx-lib__upload" onClick={onUpload}>
          <Upload size={14} /> Upload
        </button>
      </div>
      <div className="dx-lib__groups">
        {groups.map((group) => group.items.length > 0 && (
          <section key={group.title} className="dx-lib__group">
            <h3>{group.title} <small>{group.items.length}</small></h3>
            {group.items.map((d) => item(d))}
          </section>
        ))}
        {!visible.length && <p className="qc-muted dx-lib__empty">No datasets match “{query}”.</p>}
      </div>
    </aside>
  );
}

function FilterEditor({
  columns,
  filters,
  onChange,
  onClose,
}: {
  columns: Column[];
  filters: ExplorerFilter[];
  onChange: (filters: ExplorerFilter[]) => void;
  onClose: () => void;
}) {
  const [draft, setDraft] = useState<ExplorerFilter[]>(filters.length ? filters : [{ column: columns[0]?.name ?? "", op: "eq", value: "" }]);
  const typeOf = (name: string) => columns.find((c) => c.name === name)?.type ?? "str";
  const set = (index: number, patch: Partial<ExplorerFilter>) => setDraft((prev) => prev.map((f, i) => (i === index ? { ...f, ...patch } : f)));
  return (
    <div className="dx-pop dx-filters" role="dialog" aria-label="Filters">
      {draft.map((f, index) => {
        const numeric = NUMERIC.has(typeOf(f.column));
        const ops = OPS.filter((o) => o.types === "all" || (numeric ? o.types === "number" : o.types === "text"));
        return (
          <div key={index} className="dx-filters__row">
            <select className="qc-select" aria-label="Column" value={f.column} onChange={(e) => set(index, { column: e.target.value })}>
              {columns.map((c) => <option key={c.name} value={c.name}>{c.name}</option>)}
            </select>
            <select className="qc-select" aria-label="Condition" value={f.op} onChange={(e) => set(index, { op: e.target.value as ExplorerFilter["op"] })}>
              {ops.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
            </select>
            {f.op !== "empty" && f.op !== "not_empty" && (
              <input
                className="qc-input"
                aria-label="Value"
                inputMode={numeric ? "decimal" : undefined}
                value={f.value == null ? "" : String(f.value)}
                onChange={(e) => set(index, { value: e.target.value })}
                onKeyDown={(e) => e.key === "Enter" && onChange(draft.filter((d) => d.column))}
              />
            )}
            <button type="button" className="qc-icon-button" aria-label="Remove filter" onClick={() => setDraft((prev) => prev.filter((_, i) => i !== index))}>
              <X size={13} />
            </button>
          </div>
        );
      })}
      <div className="dx-pop__foot">
        <button type="button" className="qc-ghost-button" onClick={() => setDraft((prev) => [...prev, { column: columns[0]?.name ?? "", op: "eq", value: "" }])}>
          <Plus size={13} /> Add condition
        </button>
        <span className="dx-grow" />
        <button type="button" className="qc-ghost-button" onClick={() => { onChange([]); onClose(); }}>Clear all</button>
        <button type="button" className="qc-primary-button" onClick={() => { onChange(draft.filter((d) => d.column)); onClose(); }}>Apply</button>
      </div>
    </div>
  );
}

function ColumnPicker({
  columns,
  hidden,
  onChange,
}: {
  columns: Column[];
  hidden: Set<string>;
  onChange: (hidden: Set<string>) => void;
}) {
  return (
    <div className="dx-pop dx-columns" role="dialog" aria-label="Columns">
      <div className="dx-pop__foot">
        <button type="button" className="qc-ghost-button" onClick={() => onChange(new Set())}>Show all</button>
        <button type="button" className="qc-ghost-button" onClick={() => onChange(new Set(columns.filter((c) => c.derived).map((c) => c.name)))}>
          Hide derived
        </button>
      </div>
      <div className="dx-columns__list">
        {columns.map((c) => (
          <label key={c.name} className="dx-columns__item">
            <input
              type="checkbox"
              checked={!hidden.has(c.name)}
              onChange={(e) => {
                const next = new Set(hidden);
                if (e.target.checked) next.delete(c.name);
                else next.add(c.name);
                onChange(next);
              }}
            />
            <TypeIcon type={c.type} /> <span>{c.name}</span>
            {c.derived && <small className="dx-tag">derived</small>}
          </label>
        ))}
      </div>
    </div>
  );
}

function Histogram({ bins, onPick }: { bins: { from: number; to: number; count: number }[]; onPick: (from: number, to: number) => void }) {
  const max = Math.max(1, ...bins.map((b) => b.count));
  return (
    <svg className="dx-hist" viewBox={`0 0 ${bins.length * 10} 40`} preserveAspectRatio="none" role="img" aria-label="Distribution">
      {bins.map((b, i) => {
        const h = Math.max(b.count ? 2 : 0, (b.count / max) * 38);
        return (
          <rect
            key={i}
            x={i * 10 + 1}
            y={40 - h}
            width={8}
            height={h}
            rx={1.5}
            tabIndex={0}
            onClick={() => onPick(b.from, b.to)}
            onKeyDown={(e) => e.key === "Enter" && onPick(b.from, b.to)}
          >
            <title>{`${b.from.toLocaleString()} – ${b.to.toLocaleString()}: ${b.count.toLocaleString()} rows (click to filter)`}</title>
          </rect>
        );
      })}
    </svg>
  );
}

function ProfileView({ dataset, onDrill }: { dataset: string; onDrill: (filters: ExplorerFilter[]) => void }) {
  const { data, error, loading, reload } = useApi<ProfileBody>(`/api/explorer/${encodeURIComponent(dataset)}/profile`);
  if (!data) return <LoadState loading={loading} error={error} onRetry={reload} />;
  const avgFill = data.columns.length ? data.columns.reduce((s, c) => s + c.fill_rate, 0) / data.columns.length : 0;
  const numeric = data.columns.filter((c) => c.stats).length;
  return (
    <div className="dx-profile">
      <div className="dx-kpis">
        <div className="dx-kpi"><span>Rows</span><strong>{data.rows.toLocaleString()}</strong>
          {data.sampled && <small>profiled on {data.profiled_rows.toLocaleString()}</small>}</div>
        <div className="dx-kpi"><span>Columns</span><strong>{data.columns.length}</strong><small>{numeric} numeric</small></div>
        <div className="dx-kpi"><span>Average fill</span><strong>{Math.round(avgFill * 100)}%</strong>
          <small><span className="dx-bar"><span style={{ width: `${avgFill * 100}%` }} /></span></small></div>
        <div className="dx-kpi" data-level={data.issues.length ? "warn" : "ok"}><span>Data issues</span>
          <strong>{data.issues.length}</strong><small>{data.issues.length ? "see below" : "none found"}</small></div>
      </div>
      {data.issues.length > 0 && (
        <ul className="dx-issues" aria-label="Data issues">
          {data.issues.slice(0, 12).map((issue, i) => (
            <li key={i} data-kind={issue.kind}><TriangleAlert size={13} /> {issue.message}</li>
          ))}
        </ul>
      )}
      <div className="dx-profile__grid">
        {data.columns.map((c) => (
          <article key={c.name} className="dx-col" data-derived={c.derived}>
            <header>
              <span className="dx-col__type"><TypeIcon type={c.type} /></span>
              <h3 title={c.name}>{c.name}</h3>
              {c.derived && <small className="dx-tag">derived</small>}
              {c.pii && <small className="dx-tag dx-tag--pii"><Lock size={10} /> personal</small>}
            </header>
            <div className="dx-col__fill" title={`${c.filled.toLocaleString()} filled, ${c.missing.toLocaleString()} empty`}>
              <span className="dx-bar"><span style={{ width: `${c.fill_rate * 100}%` }} data-low={c.fill_rate < 0.5} /></span>
              <small>{Math.round(c.fill_rate * 100)}% filled · {c.distinct.toLocaleString()} distinct{c.unique ? " · unique" : ""}</small>
            </div>
            {c.stats ? (
              <>
                <Histogram bins={c.stats.histogram} onPick={(from, to) => onDrill([{ column: c.name, op: "gte", value: from }, { column: c.name, op: "lte", value: to }])} />
                <dl className="dx-col__stats">
                  <div><dt>min</dt><dd>{c.stats.min.toLocaleString()}</dd></div>
                  <div><dt>median</dt><dd>{c.stats.median.toLocaleString()}</dd></div>
                  <div><dt>mean</dt><dd>{c.stats.mean.toLocaleString(undefined, { maximumFractionDigits: 2 })}</dd></div>
                  <div><dt>max</dt><dd>{c.stats.max.toLocaleString()}</dd></div>
                </dl>
                {c.stats.outliers > 0 && <p className="dx-col__note"><TriangleAlert size={11} /> {c.stats.outliers} outliers (1.5×IQR)</p>}
              </>
            ) : (
              <ul className="dx-col__top">
                {c.top.map((t) => (
                  <li key={t.value}>
                    <button type="button" onClick={() => onDrill([{ column: c.name, op: "eq", value: t.value }])} title={`Show rows where ${c.name} is ${t.value}`}>
                      <span className="dx-col__top-label">{t.value}</span>
                      <span className="dx-col__top-bar"><span style={{ width: `${(t.count / Math.max(1, c.top[0]?.count ?? 1)) * 100}%` }} /></span>
                      <span className="dx-col__top-count">{t.count.toLocaleString()}</span>
                    </button>
                  </li>
                ))}
                {!c.top.length && <li className="qc-muted">{c.pii ? "Hidden: personal data" : "No values"}</li>}
              </ul>
            )}
          </article>
        ))}
      </div>
    </div>
  );
}

function HistoryView({ dataset, onUndone }: { dataset: string; onUndone: () => void }) {
  const { data, error, loading, reload } = useApi<{ edits: Edit[] }>(`/api/explorer/${encodeURIComponent(dataset)}/history`);
  const [busy, setBusy] = useState("");
  const [message, setMessage] = useState("");
  const undo = async (id: string) => {
    setBusy(id);
    setMessage("");
    const response = await authFetch(`/api/explorer/${encodeURIComponent(dataset)}/undo`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ edit_id: id }),
    });
    setBusy("");
    if (!response.ok) setMessage(await errorMessage(response, "Undo failed."));
    reload();
    onUndone();
  };
  if (!data) return <LoadState loading={loading} error={error} onRetry={reload} />;
  if (!data.edits.length) return <p className="qc-muted dx-empty">No cell edits yet. Double-click a cell in the Data tab to edit it; every change is recorded here and can be undone.</p>;
  return (
    <div className="dx-history">
      {message && <p className="qc-upload__error" role="alert">{message}</p>}
      <table className="dx-history__table">
        <thead><tr><th>When</th><th>Who</th><th>Column</th><th>Before</th><th>After</th><th /></tr></thead>
        <tbody>
          {data.edits.map((e) => (
            <tr key={e.id} data-undone={e.undone}>
              <td>{new Date(e.at).toLocaleString()}</td>
              <td>{e.user}</td>
              <td><code>{e.column}</code></td>
              <td>{formatCell(e.old, "str") ?? <em className="qc-muted">empty</em>}</td>
              <td>{formatCell(e.new, "str") ?? <em className="qc-muted">empty</em>}</td>
              <td>
                {e.undone ? <span className="qc-muted">undone</span> : (
                  <button type="button" className="qc-ghost-button" disabled={busy !== ""} onClick={() => void undo(e.id)}>
                    <Undo2 size={13} /> Undo
                  </button>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function EditableCell({
  value,
  column,
  editable,
  onSave,
}: {
  value: unknown;
  column: Column;
  editable: boolean;
  onSave: (value: string) => Promise<string | null>;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const shown = formatCell(value, column.type);
  const start = () => {
    if (!editable || column.derived) return;
    setDraft(value == null ? "" : typeof value === "boolean" ? (value ? "yes" : "no") : String(value));
    setError("");
    setEditing(true);
  };
  const commit = async () => {
    const original = value == null ? "" : typeof value === "boolean" ? (value ? "yes" : "no") : String(value);
    if (draft === original) {
      setEditing(false);
      return;
    }
    setSaving(true);
    const failure = await onSave(draft);
    setSaving(false);
    if (failure) setError(failure);
    else setEditing(false);
  };
  const numeric = NUMERIC.has(column.type);
  if (editing) {
    return (
      <td className="dx-cell dx-cell--editing" data-numeric={numeric}>
        <input
          autoFocus
          className="dx-cell__input"
          value={draft}
          disabled={saving}
          aria-label={`Edit ${column.name}`}
          aria-invalid={Boolean(error)}
          inputMode={numeric ? "decimal" : undefined}
          onChange={(e) => setDraft(e.target.value)}
          onBlur={() => void commit()}
          onKeyDown={(e) => {
            if (e.key === "Enter") void commit();
            if (e.key === "Escape") setEditing(false);
          }}
        />
        {error && <span className="dx-cell__error" role="alert">{error}</span>}
      </td>
    );
  }
  return (
    <td
      className="dx-cell"
      data-numeric={numeric}
      data-type={column.type}
      data-editable={editable && !column.derived}
      title={typeof shown === "string" && shown.length > 40 ? shown : editable && !column.derived ? "Double-click to edit" : undefined}
      onDoubleClick={start}
    >
      {shown === null ? <span className="dx-null">—</span> : column.type === "bool" ? <span className="dx-bool" data-on={value === true}>{shown}</span> : shown}
    </td>
  );
}

type SheetBlock = { type: string; range?: string | null; headers: string[]; kinds: string[]; rows: unknown[][] };

function sheetCell(value: unknown, kind: string) {
  if (value === null || value === undefined || value === "") return "";
  if (typeof value === "number" && NUMERIC.has(kind)) return value.toLocaleString();
  return String(value);
}

/**
 * A file with several count tables, shown as ONE structured sheet laid out
 * like the raw file: each table's columns side by side (GET /sheet).
 */
function SheetView({ dataset }: { dataset: string }) {
  const sheet = useApi<{ blocks: SheetBlock[]; rows: number }>(`/api/explorer/${encodeURIComponent(dataset)}/sheet`);
  const [q, setQ] = useState("");
  if (!sheet.data) return <LoadState loading={sheet.loading} error={sheet.error} onRetry={sheet.reload} />;
  const { blocks, rows } = sheet.data;
  const needle = q.trim().toLowerCase();
  const indexes = Array.from({ length: rows }, (_, i) => i).filter((i) =>
    !needle || blocks.some((b) => b.rows[i]?.some((v) => v != null && String(v).toLowerCase().includes(needle))));
  return (
    <>
      <div className="dx-toolbar">
        <label className="dx-search dx-search--grow">
          <Search size={14} aria-hidden="true" />
          <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search the sheet" aria-label="Search the sheet" />
          {q && <button type="button" aria-label="Clear search" onClick={() => setQ("")}><X size={12} /></button>}
        </label>
      </div>
      <div className="dx-grid">
        <table className="dx-table dx-sheet">
          <thead>
            <tr>
              <th className="dx-rownum" scope="col">#</th>
              {blocks.map((b, bi) => b.headers.map((h, hi) => (
                <th key={`${bi}-${hi}`} scope="col" data-numeric={NUMERIC.has(b.kinds[hi])} data-block-start={hi === 0 && bi > 0}>
                  <span className="dx-sheet__head">{h}</span>
                </th>
              )))}
            </tr>
          </thead>
          <tbody>
            {indexes.map((i) => (
              <tr key={i}>
                <th className="dx-rownum" scope="row">{i + 1}</th>
                {blocks.map((b, bi) => b.headers.map((_, hi) => (
                  <td key={`${bi}-${hi}`} className="dx-cell" data-numeric={NUMERIC.has(b.kinds[hi])} data-block-start={hi === 0 && bi > 0}>
                    {sheetCell(b.rows[i]?.[hi], b.kinds[hi])}
                  </td>
                )))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <footer className="dx-pager">
        <span className="qc-muted">
          {blocks.length} tables side by side · {blocks.map((b) => `${b.type} ${b.rows.length.toLocaleString()}`).join(" · ")}
          {needle ? ` · ${indexes.length.toLocaleString()} matching rows` : ""}
        </span>
      </footer>
    </>
  );
}

export function DataExplorerPage({ username }: { username: string }) {
  const ask = useAsk();
  const datasetsApi = useApi<{ datasets: DatasetInfo[] }>("/api/explorer/datasets");
  const datasets = useMemo(() => datasetsApi.data?.datasets ?? [], [datasetsApi.data]);
  const [stored, setStored] = useLocalStorage("qc-explorer-dataset");
  const [selected, setSelected] = useState("");
  const [tab, setTab] = useState<"sheet" | "data" | "profile" | "history">("data");
  const [page, setPage] = useState(1);
  const [size, setSize] = useState(50);
  const [sort, setSort] = useState<{ column: string; dir: "asc" | "desc" } | null>(null);
  const [search, setSearch] = useState("");
  const [q, setQ] = useState("");
  const [filters, setFilters] = useState<ExplorerFilter[]>([]);
  const [hidden, setHidden] = useState<Set<string>>(new Set());
  const [panel, setPanel] = useState<"" | "filters" | "columns">("");
  const [body, setBody] = useState<RowsBody | null>(null);
  const [rowsError, setRowsError] = useState("");
  const [loadingRows, setLoadingRows] = useState(false);
  const [nonce, setNonce] = useState(0);
  const [toast, setToast] = useState<{ text: string; undo?: boolean } | null>(null);
  const [uploading, setUploading] = useState(false);
  const [linkNote, setLinkNote] = useState("");
  const pending = useExplorerLink((s) => s.pending);
  const take = useExplorerLink((s) => s.take);
  const toolbar = useRef<HTMLDivElement>(null);
  const awaiting = useRef("");

  const resetView = useCallback((nextFilters: ExplorerFilter[] = []) => {
    setPage(1);
    setSort(null);
    setSearch("");
    setQ("");
    setFilters(nextFilters);
    setHidden(new Set());
    setPanel("");
  }, []);

  const choose = useCallback((name: string, nextFilters: ExplorerFilter[] = []) => {
    setSelected(name);
    setStored(name);
    setTab(nextFilters.length ? "data" : "sheet");
    setLinkNote("");
    resetView(nextFilters);
  }, [resetView, setStored]);

  // Pick the dataset: a hand-off from chat wins, then the last one opened, then the first.
  useEffect(() => {
    if (!datasets.length) return;
    queueMicrotask(() => {
      if (pending) {
        const link = take();
        if (link && datasets.some((d) => d.name === link.dataset)) {
          choose(link.dataset, link.filters);
          if (link.note) setLinkNote(link.note);
          return;
        }
      }
      // Just uploaded: wait for the refreshed list that includes the new dataset.
      if (awaiting.current && !datasets.some((d) => d.name === awaiting.current)) return;
      if (awaiting.current) {
        choose(awaiting.current);
        awaiting.current = "";
        return;
      }
      if (!selected || !datasets.some((d) => d.name === selected)) {
        choose(datasets.some((d) => d.name === stored) ? (stored as string) : datasets[0].name);
      }
    });
  }, [datasets, pending, take, choose, selected, stored]);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setQ(search.trim());
      setPage(1);
    }, 300);
    return () => window.clearTimeout(timer);
  }, [search]);

  const params = useMemo(() => {
    const p = new URLSearchParams({ page: String(page), size: String(size) });
    if (sort) {
      p.set("sort", sort.column);
      p.set("dir", sort.dir);
    }
    if (q) p.set("q", q);
    if (filters.length) p.set("filters", JSON.stringify(filters));
    return p;
  }, [page, size, sort, q, filters]);

  useEffect(() => {
    if (!selected) return;
    const controller = new AbortController();
    queueMicrotask(() => setLoadingRows(true));
    (async () => {
      try {
        const response = await authFetch(`/api/explorer/${encodeURIComponent(selected)}/rows?${params}`, { signal: controller.signal });
        if (!response.ok) throw new Error(await errorMessage(response, "The rows could not be loaded."));
        setBody((await response.json()) as RowsBody);
        setRowsError("");
      } catch (failure) {
        if (!controller.signal.aborted) setRowsError(failure instanceof Error ? failure.message : "The rows could not be loaded.");
      } finally {
        if (!controller.signal.aborted) setLoadingRows(false);
      }
    })();
    return () => controller.abort();
  }, [selected, params, nonce]);

  useEffect(() => {
    if (!panel) return;
    const close = (event: MouseEvent) => {
      if (!toolbar.current?.contains(event.target as Node)) setPanel("");
    };
    window.addEventListener("mousedown", close);
    return () => window.removeEventListener("mousedown", close);
  }, [panel]);

  useEffect(() => {
    if (!toast) return;
    const timer = window.setTimeout(() => setToast(null), 6000);
    return () => window.clearTimeout(timer);
  }, [toast]);

  const info = datasets.find((d) => d.name === selected);
  // A file with several count tables: shown first as one side-by-side sheet, like the raw file.
  const structured = Boolean(info?.types && info.types.length > 1);
  // A structured multi-table file has no long row list: the Sheet replaces it.
  const view = tab === "sheet" && !structured ? "data" : tab === "data" && structured ? "sheet" : tab;
  const current = body && body.dataset === selected ? body : null;
  const columns = current?.columns ?? [];
  const shown = columns.filter((c) => !hidden.has(c.name));

  const saveCell = async (row: Row, column: Column, value: string): Promise<string | null> => {
    const response = await authFetch(`/api/explorer/${encodeURIComponent(selected)}/rows/${row._rid}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ column: column.name, value }),
    });
    if (!response.ok) return errorMessage(response, "The change was not saved.");
    const result = (await response.json()) as { row: Row; changed: boolean };
    setBody((prev) => (prev ? { ...prev, rows: prev.rows.map((r) => (r._rid === row._rid ? result.row : r)) } : prev));
    if (result.changed) setToast({ text: `Saved ${column.name}`, undo: true });
    return null;
  };

  const undoLast = async () => {
    setToast(null);
    const response = await authFetch(`/api/explorer/${encodeURIComponent(selected)}/undo`, { method: "POST" });
    setToast({ text: response.ok ? "Change undone" : await errorMessage(response, "Undo failed.") });
    setNonce((n) => n + 1);
  };

  const setVisibility = async (visibility: "private" | "everyone") => {
    const response = await authFetch(`/api/catalog/${encodeURIComponent(selected)}`, {
      method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ visibility }),
    });
    setToast({ text: response.ok ? (visibility === "private" ? "Now private: only you and admins see it" : "Shared with everyone (read-only for them)") : await errorMessage(response, "Could not change sharing.") });
    datasetsApi.reload();
  };

  const keep = async () => {
    const response = await authFetch(`/api/catalog/${encodeURIComponent(selected)}/keep`, { method: "POST" });
    setToast({ text: response.ok ? "Saved: it will no longer be deleted automatically" : await errorMessage(response, "Could not keep it.") });
    datasetsApi.reload();
  };

  const remove = async () => {
    if (!info || !window.confirm(`Delete “${info.label}” (${info.rows.toLocaleString()} rows)? This cannot be undone.`)) return;
    const response = await authFetch(`/api/catalog/${encodeURIComponent(selected)}`, { method: "DELETE" });
    if (!response.ok) {
      setToast({ text: await errorMessage(response, "Delete failed.") });
      return;
    }
    setSelected("");
    setToast({ text: `Deleted ${info.label}` });
    datasetsApi.reload();
  };

  const canExport = useCan()("exports:create");
  const exportHref = (format: "csv" | "xlsx") => {
    const p = new URLSearchParams(params);
    p.delete("page");
    p.delete("size");
    p.set("format", format);
    if (hidden.size) p.set("columns", shown.map((c) => c.name).join(","));
    return `/api/explorer/${encodeURIComponent(selected)}/export?${p}`;
  };

  const toggleSort = (column: string) => {
    setPage(1);
    setSort((prev) => (!prev || prev.column !== column ? { column, dir: "asc" } : prev.dir === "asc" ? { column, dir: "desc" } : null));
  };

  const drill = (next: ExplorerFilter[]) => {
    setFilters((prev) => [...prev.filter((f) => !next.some((n) => n.column === f.column)), ...next]);
    setPage(1);
    setTab("data");
  };

  const firstRow = current ? (current.page - 1) * current.size + 1 : 0;
  const lastRow = current ? Math.min(current.total, current.page * current.size) : 0;

  return (
    <ToolPage
      wide
      icon={<Table2 size={14} />}
      eyebrow="Data explorer"
      title="Explore every row"
      actions={
        <button type="button" className="qc-ghost-button" onClick={() => { datasetsApi.reload(); setNonce((n) => n + 1); }}>
          <RefreshCw size={13} /> Refresh
        </button>
      }
    >
      {datasetsApi.error && !datasets.length && <LoadState loading={false} error={datasetsApi.error} onRetry={datasetsApi.reload} />}
      {!datasetsApi.data && datasetsApi.loading && <LoadState loading error={null} />}

      {datasetsApi.data && !datasets.length && (
        <div className="dx-onboard">
          <Database size={28} />
          <h2>No datasets yet</h2>
          <p>Upload a CSV or Excel file (or a whole folder) to explore it here and ask questions about it in chat.</p>
          <button type="button" className="qc-primary-button" onClick={() => setUploading(true)}><Upload size={15} /> Upload data</button>
        </div>
      )}

      {datasets.length > 0 && (
        <div className="dx-layout">
          <DatasetLibrary datasets={datasets} selected={selected} username={username} onSelect={(n) => choose(n)} onUpload={() => setUploading(true)} />

          <section className="dx-main" aria-label={info?.label ?? "Dataset"}>
            {info && (
              <header className="dx-head">
                <div className="dx-head__title">
                  <h2>{info.label}</h2>
                  <p>
                    <code>{info.name}</code>
                    {info.filename && <> · {info.filename}{info.sheet ? ` › ${info.sheet}` : ""}</>}
                    {info.owner && <> · by {info.owner === username ? "you" : info.owner}</>}
                    {info.quality_score != null && <> · quality {info.quality_score}/100</>}
                  </p>
                </div>
                <div className="dx-head__actions">
                  {info.temporary && (
                    <span className="dx-temp" title="Uploaded with Use without saving">
                      Temporary{info.expires_at ? ` · deleted ${new Date(info.expires_at).toLocaleString()}` : ""}
                      {info.can_edit && <button type="button" onClick={() => void keep()}>Keep</button>}
                    </span>
                  )}
                  {info.can_edit && info.source === "upload" && (
                    <div className="qc-segmented" role="radiogroup" aria-label="Sharing">
                      <button type="button" role="radio" aria-checked={info.visibility === "private"} className={info.visibility === "private" ? "is-active" : ""}
                              onClick={() => void setVisibility("private")}><Lock size={11} /> Private</button>
                      <button type="button" role="radio" aria-checked={info.visibility === "everyone"} className={info.visibility === "everyone" ? "is-active" : ""}
                              onClick={() => void setVisibility("everyone")}><Globe2 size={11} /> Everyone</button>
                    </div>
                  )}
                  <button type="button" className="qc-ghost-button" onClick={() => ask(`Give me an overview of the ${info.name} dataset with key statistics and the most important insights`)}>
                    <MessageSquarePlus size={13} /> Ask in chat
                  </button>
                  {info.can_edit && info.source === "upload" && (
                    <button type="button" className="qc-ghost-button qc-ghost-button--danger" onClick={() => void remove()} aria-label="Delete dataset" title="Delete dataset">
                      <Trash2 size={13} />
                    </button>
                  )}
                </div>
              </header>
            )}

            <div className="qc-tabs dx-tabs" role="tablist" aria-label="Dataset views">
              {([["sheet", "Sheet", FileSpreadsheet], ["data", "Data", Table2], ["profile", "Profile", Sigma], ["history", "Edit history", History]] as const).map(([id, label, Icon]) => (
                (id !== "history" || info?.can_edit) && (structured ? id !== "data" : id !== "sheet") && (
                  <button key={id} type="button" role="tab" className="qc-tab" aria-selected={view === id} onClick={() => setTab(id)}>
                    <Icon size={13} /> {label}
                    {id === "data" && current && <small>{current.total.toLocaleString()}</small>}
                  </button>
                )
              ))}
            </div>

            {view === "sheet" && selected && <SheetView key={`${selected}-${nonce}`} dataset={selected} />}
            {view === "profile" && selected && <ProfileView key={`${selected}-${nonce}`} dataset={selected} onDrill={drill} />}
            {view === "history" && selected && <HistoryView key={selected} dataset={selected} onUndone={() => setNonce((n) => n + 1)} />}

            {view === "data" && (
              <>
                <div className="dx-toolbar" ref={toolbar}>
                  <label className="dx-search dx-search--grow">
                    <Search size={14} aria-hidden="true" />
                    <input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search all columns" aria-label="Search all columns" />
                    {search && <button type="button" aria-label="Clear search" onClick={() => setSearch("")}><X size={12} /></button>}
                  </label>
                  <div className="dx-toolbar__pop">
                    <button type="button" className="qc-ghost-button" aria-expanded={panel === "filters"} onClick={() => setPanel(panel === "filters" ? "" : "filters")}>
                      <Filter size={13} /> Filters{filters.length ? ` · ${filters.length}` : ""}
                    </button>
                    {panel === "filters" && columns.length > 0 && (
                      <FilterEditor columns={columns} filters={filters} onChange={(f) => { setFilters(f); setPage(1); }} onClose={() => setPanel("")} />
                    )}
                  </div>
                  <div className="dx-toolbar__pop">
                    <button type="button" className="qc-ghost-button" aria-expanded={panel === "columns"} onClick={() => setPanel(panel === "columns" ? "" : "columns")}>
                      <Columns3 size={13} /> Columns {hidden.size ? `${shown.length}/${columns.length}` : ""}
                    </button>
                    {panel === "columns" && <ColumnPicker columns={columns} hidden={hidden} onChange={setHidden} />}
                  </div>
                  {canExport && <a className="qc-ghost-button" href={exportHref("csv")} download><Download size={13} /> CSV</a>}
                  {canExport && <a className="qc-ghost-button" href={exportHref("xlsx")} download><Download size={13} /> Excel</a>}
                </div>

                {(filters.length > 0 || linkNote) && (
                  <div className="dx-chips" aria-label="Active filters">
                    {linkNote && <span className="dx-chip dx-chip--note">{linkNote}</span>}
                    {filters.map((f, i) => (
                      <span key={i} className="dx-chip">
                        <strong>{f.column}</strong> {OP_LABEL[f.op] ?? f.op} {f.op === "empty" || f.op === "not_empty" ? "" : Array.isArray(f.value) ? f.value.join(", ") : String(f.value ?? "")}
                        <button type="button" aria-label={`Remove filter on ${f.column}`} onClick={() => { setFilters(filters.filter((_, j) => j !== i)); setPage(1); }}>
                          <X size={11} />
                        </button>
                      </span>
                    ))}
                    {filters.length > 1 && <button type="button" className="dx-chip dx-chip--clear" onClick={() => { setFilters([]); setLinkNote(""); }}>Clear all</button>}
                  </div>
                )}

                {current?.masked && columns.some((c) => c.pii) && (
                  <p className="dx-note"><Lock size={12} /> Personal data (e-mails, phones, names) is masked. Only the owner and administrators see it in full.</p>
                )}
                {rowsError && <LoadState loading={false} error={rowsError} onRetry={() => setNonce((n) => n + 1)} />}

                <div className="dx-grid" data-loading={loadingRows} aria-busy={loadingRows}>
                  {current ? (
                    <table className="dx-table">
                      <thead>
                        <tr>
                          <th className="dx-rownum" scope="col">#</th>
                          {shown.map((c) => {
                            const active = sort?.column === c.name;
                            return (
                              <th key={c.name} scope="col" aria-sort={active ? (sort?.dir === "asc" ? "ascending" : "descending") : "none"} data-numeric={NUMERIC.has(c.type)}>
                                <button type="button" onClick={() => toggleSort(c.name)} title={`${c.name} · ${c.type}${c.derived ? " · derived from text" : ""} · click to sort`}>
                                  <span className="dx-th__type"><TypeIcon type={c.type} /></span>
                                  <span className="dx-th__name">{c.name}</span>
                                  {c.derived && <small className="dx-tag">ƒ</small>}
                                  {c.pii && current.masked && <Lock size={10} aria-label="masked" />}
                                  <span className="dx-th__sort">{active ? (sort?.dir === "asc" ? <ArrowUp size={12} /> : <ArrowDown size={12} />) : <ArrowUpDown size={12} />}</span>
                                </button>
                              </th>
                            );
                          })}
                        </tr>
                      </thead>
                      <tbody>
                        {current.rows.map((row, index) => (
                          <tr key={row._rid}>
                            <th className="dx-rownum" scope="row">{(firstRow + index).toLocaleString()}</th>
                            {shown.map((c) => (
                              <EditableCell key={c.name} value={row[c.name]} column={c} editable={current.can_edit}
                                            onSave={(value) => saveCell(row, c, value)} />
                            ))}
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  ) : (
                    !rowsError && <LoadState loading error={null} />
                  )}
                  {current && current.rows.length === 0 && (
                    <div className="dx-empty">
                      <Search size={20} />
                      <p>No rows match {q ? `“${q}”` : ""}{q && filters.length ? " and " : ""}{filters.length ? "these filters" : ""}.</p>
                      <button type="button" className="qc-ghost-button" onClick={() => resetView()}>Clear search and filters</button>
                    </div>
                  )}
                </div>

                {current && (
                  <footer className="dx-pager">
                    <span className="qc-muted">
                      {current.total ? `${firstRow.toLocaleString()}–${lastRow.toLocaleString()} of ${current.total.toLocaleString()}` : "0 rows"}
                      {current.total !== current.total_unfiltered && ` (filtered from ${current.total_unfiltered.toLocaleString()})`}
                      {" · "}{shown.length} of {columns.length} columns
                      {current.can_edit && " · double-click a cell to edit"}
                    </span>
                    <span className="dx-grow" />
                    <label className="dx-pager__size">
                      Rows
                      <select className="qc-select qc-select--compact" value={size} onChange={(e) => { setSize(Number(e.target.value)); setPage(1); }}>
                        {PAGE_SIZES.map((s) => <option key={s} value={s}>{s}</option>)}
                      </select>
                    </label>
                    <button type="button" className="qc-icon-button" aria-label="First page" disabled={page <= 1} onClick={() => setPage(1)}><ChevronsLeft size={14} /></button>
                    <button type="button" className="qc-icon-button" aria-label="Previous page" disabled={page <= 1} onClick={() => setPage(page - 1)}><ChevronLeft size={14} /></button>
                    <label className="dx-pager__page">
                      Page
                      <input
                        key={page}
                        className="qc-input"
                        type="number"
                        min={1}
                        max={current.pages}
                        defaultValue={page}
                        aria-label="Page number"
                        onKeyDown={(e) => {
                          if (e.key !== "Enter") return;
                          const next = Math.min(current.pages, Math.max(1, Number((e.target as HTMLInputElement).value) || 1));
                          setPage(next);
                        }}
                      />
                      of {current.pages.toLocaleString()}
                    </label>
                    <button type="button" className="qc-icon-button" aria-label="Next page" disabled={page >= current.pages} onClick={() => setPage(page + 1)}><ChevronRight size={14} /></button>
                    <button type="button" className="qc-icon-button" aria-label="Last page" disabled={page >= current.pages} onClick={() => setPage(current.pages)}><ChevronsRight size={14} /></button>
                  </footer>
                )}
              </>
            )}
          </section>
        </div>
      )}

      {toast && (
        <div className="dx-toast" role="status">
          <span>{toast.text}</span>
          {toast.undo && <button type="button" onClick={() => void undoLast()}><Undo2 size={13} /> Undo</button>}
          <button type="button" aria-label="Dismiss" onClick={() => setToast(null)}><X size={13} /></button>
        </div>
      )}

      {uploading && (
        <div className="qc-modal" role="dialog" aria-modal="true" aria-label="Upload data" onClick={() => setUploading(false)}>
          <div className="qc-modal__card dx-upload-card" onClick={(e) => e.stopPropagation()}>
            <h2 className="qc-section-title"><Upload size={15} /> Upload data</h2>
            <p className="qc-muted">Files are private to you unless you choose Everyone. Every Excel sheet becomes its own dataset.</p>
            <BatchUpload
              onClose={() => setUploading(false)}
              onDone={(results) => {
                if (results[0]) awaiting.current = results[0].name;
                datasetsApi.reload();
                notifyProjectsChanged();
              }}
            />
          </div>
        </div>
      )}
    </ToolPage>
  );
}
