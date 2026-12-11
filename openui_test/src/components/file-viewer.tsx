"use client";

import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties, type KeyboardEvent } from "react";
import { createPortal } from "react-dom";
import {
  ArrowDown, ArrowUp, ChevronFirst, ChevronLast, ChevronLeft, ChevronRight, Download, FileSpreadsheet,
  Info, Maximize2, Minimize2, Search, X, ZoomIn, ZoomOut,
} from "lucide-react";

import { authFetch, errorMessage } from "@/lib/api";
import { track } from "@/lib/analytics";

/**
 * Full-screen viewer for an uploaded file (GET /api/catalog/{name}/view).
 *
 * The server sends the original file as a grid: one page of one sheet, cells
 * in their original rows and columns, with the workbook's number formats,
 * formulas, merged cells, widths and basic styles. This component draws it
 * like a spreadsheet: sheet tabs, column letters and row numbers, a sticky
 * header row, column resizing, sort, search, zoom and paging. Nothing is
 * edited here; the stored original is never changed.
 */

type Cell = string | { v: string; t?: string; f?: string; s?: number };
type GridRow = { n: number; cells: Cell[]; h?: number };
type CellStyle = { b?: 1; i?: 1; u?: 1; fg?: string; bg?: string; al?: "left" | "center" | "right"; wr?: 1; bd?: 1 };
type Merge = { r: number; c: number; rs: number; cs: number };

type Report = {
  rows: number;
  columns: number;
  sheets: number | null;
  missing_values: number;
  duplicate_rows: number;
  types: Record<string, number>;
  operations: { code: string; message: string }[];
  warnings: string[];
};

export type FileView = {
  name: string;
  label: string | null;
  filename: string | null;
  format: string | null;
  sheets: { name: string; rows: number; columns: number }[];
  sheet: string;
  dataset_sheet: string | null;
  mode: "full" | "streamed" | "text";
  delimiter: string | null;
  bytes: number | null;
  columns: { letter: string; width: number | null }[];
  header_row: number | null;
  top: GridRow[];
  rows: GridRow[];
  styles: CellStyle[];
  merges: Merge[];
  page: number;
  pages: number;
  size: number;
  total_rows: number;
  sheet_rows: number;
  limitations: string[];
  can_download: boolean;
  report: Report | null;
};

const PAGE_SIZES = [50, 100, 250, 500];
const ZOOMS = [0.6, 0.75, 0.9, 1, 1.15, 1.3, 1.5];
const DEFAULT_WIDTH = 120;
const MIN_WIDTH = 44;
const TYPE_WORDS: Record<string, string> = {
  int: "whole number", float: "decimal", bool: "yes/no", date: "date", str: "text",
};

function textOf(cell: Cell | undefined): string {
  if (cell == null) return "";
  return typeof cell === "string" ? cell : cell.v;
}

function formatBytes(bytes: number | null) {
  if (!bytes) return "";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

/** Which cells a merge covers (to skip) and which cell starts it (to span). */
function mergeMaps(merges: Merge[]) {
  const start = new Map<string, Merge>();
  const hidden = new Set<string>();
  for (const merge of merges) {
    start.set(`${merge.r}:${merge.c}`, merge);
    for (let r = merge.r; r < merge.r + merge.rs; r += 1) {
      for (let c = merge.c; c < merge.c + merge.cs; c += 1) {
        if (r !== merge.r || c !== merge.c) hidden.add(`${r}:${c}`);
      }
    }
  }
  return { start, hidden };
}

export function FileViewer({ name, label, onClose }: { name: string; label?: string; onClose: () => void }) {
  const [sheet, setSheet] = useState<string | null>(null);
  const [page, setPage] = useState(1);
  const [size, setSize] = useState(100);
  const [sort, setSort] = useState<{ column: number; desc: boolean } | null>(null);
  const [query, setQuery] = useState("");
  const [search, setSearch] = useState("");
  const [zoom, setZoom] = useState(1);
  const [widths, setWidths] = useState<Record<string, number[]>>({});
  const [data, setData] = useState<FileView | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [fullscreen, setFullscreen] = useState(false);
  // Open by default: the preprocessing and standardization steps are part of what the viewer shows.
  const [showReport, setShowReport] = useState(true);
  const shell = useRef<HTMLDivElement>(null);
  const closeButton = useRef<HTMLButtonElement>(null);
  const opened = useRef(false);

  const url = useMemo(() => {
    const params = new URLSearchParams({ page: String(page), size: String(size) });
    if (sheet) params.set("sheet", sheet);
    if (sort) {
      params.set("sort", String(sort.column));
      if (sort.desc) params.set("desc", "true");
    }
    if (search) params.set("q", search);
    return `/api/catalog/${encodeURIComponent(name)}/view?${params}`;
  }, [name, sheet, page, size, sort, search]);

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();
    void (async () => {
      setLoading(true);
      try {
        const response = await authFetch(url, { signal: controller.signal });
        if (!response.ok) throw new Error(await errorMessage(response, "The file could not be opened."));
        const body = (await response.json()) as FileView;
        if (cancelled) return;
        setData(body);
        setError("");
        if (!opened.current) {
          opened.current = true;
          track("file_preview_opened", {
            format: body.format, sheets: body.sheets.length, rows: body.sheet_rows, mode: body.mode,
          });
        }
      } catch (failure) {
        if (cancelled || (failure instanceof DOMException && failure.name === "AbortError")) return;
        setError(failure instanceof Error ? failure.message : "The file could not be opened.");
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [url]);

  // Debounced search box.
  useEffect(() => {
    const timer = window.setTimeout(() => {
      setSearch(query.trim());
      setPage(1);
    }, 300);
    return () => window.clearTimeout(timer);
  }, [query]);

  // Escape closes (or leaves full screen first); focus starts on the close button.
  useEffect(() => {
    closeButton.current?.focus();
    const onKey = (event: globalThis.KeyboardEvent) => {
      if (event.key !== "Escape") return;
      if (document.fullscreenElement) return; // the browser leaves full screen itself
      onClose();
    };
    const onFullscreen = () => setFullscreen(Boolean(document.fullscreenElement));
    window.addEventListener("keydown", onKey);
    document.addEventListener("fullscreenchange", onFullscreen);
    return () => {
      window.removeEventListener("keydown", onKey);
      document.removeEventListener("fullscreenchange", onFullscreen);
    };
  }, [onClose]);

  const toggleFullscreen = useCallback(() => {
    if (document.fullscreenElement) void document.exitFullscreen();
    else void shell.current?.requestFullscreen?.().catch(() => undefined);
  }, []);

  const current = data?.sheet ?? sheet ?? "";
  const columnWidths = useMemo(() => {
    const saved = widths[current];
    return (data?.columns ?? []).map((column, index) => saved?.[index] ?? column.width ?? DEFAULT_WIDTH);
  }, [data, widths, current]);

  const startResize = (index: number, startX: number) => {
    const start = columnWidths[index];
    const move = (event: PointerEvent) => {
      const next = Math.max(MIN_WIDTH, Math.round(start + (event.clientX - startX) / zoom));
      setWidths((all) => {
        const list = [...(all[current] ?? columnWidths)];
        list[index] = next;
        return { ...all, [current]: list };
      });
    };
    const up = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
  };

  const resizeWithKeys = (index: number, event: KeyboardEvent) => {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    const next = Math.max(MIN_WIDTH, columnWidths[index] + (event.key === "ArrowRight" ? 16 : -16));
    setWidths((all) => {
      const list = [...(all[current] ?? columnWidths)];
      list[index] = next;
      return { ...all, [current]: list };
    });
  };

  const sortBy = (column: number) => {
    setPage(1);
    setSort((now) => (now?.column !== column ? { column, desc: false } : now.desc ? null : { column, desc: true }));
  };

  const chooseSheet = (next: string) => {
    setSheet(next);
    setPage(1);
    setSort(null);
  };

  const { start: mergeStart, hidden } = useMemo(() => mergeMaps(data?.merges ?? []), [data]);
  const headerRow = data?.header_row ?? null;
  const title = label || data?.label || name;
  const download = () => {
    track("file_downloaded", { format: data?.format ?? null, source: "viewer" });
    window.location.assign(`/api/catalog/${encodeURIComponent(name)}/original`);
  };

  const renderRow = (row: GridRow, sticky: boolean) => {
    const isHeader = row.n === headerRow;
    return (
      <tr key={row.n} className={isHeader ? "fv-row fv-row--header" : "fv-row"}
          style={row.h ? { height: row.h } : undefined}>
        <th scope="row" className="fv-rownum">{row.n}</th>
        {row.cells.map((cell, index) => {
          const key = `${row.n}:${index}`;
          if (hidden.has(key)) return null;
          const merge = mergeStart.get(key);
          const value = textOf(cell);
          const kind = typeof cell === "string" ? (value ? "s" : "e") : cell.t;
          const style = typeof cell === "string" || cell.s == null ? undefined : data?.styles[cell.s];
          const css: CSSProperties = {};
          if (style?.b) css.fontWeight = 700;
          if (style?.i) css.fontStyle = "italic";
          if (style?.u) css.textDecoration = "underline";
          if (style?.fg) css.color = style.fg;
          if (style?.bg) css.background = style.bg;
          if (style?.al) css.textAlign = style.al;
          const formula = typeof cell === "string" ? undefined : cell.f;
          const Tag = isHeader ? "th" : "td";
          return (
            <Tag key={index} {...(isHeader ? { scope: "col" } : {})}
                 className="fv-cell" data-kind={kind} data-wrap={style?.wr ? "true" : undefined}
                 data-border={style?.bd ? "true" : undefined} data-sticky={sticky ? "true" : undefined}
                 colSpan={merge?.cs} rowSpan={merge?.rs} style={css}
                 title={formula ? `${formula}${value ? ` → ${value}` : ""}` : value.length > 40 ? value : undefined}>
              {value === "" && formula ? <span className="fv-formula">{formula}</span> : value}
            </Tag>
          );
        })}
      </tr>
    );
  };

  // Rendered on <body>: inside a panel with a transform or backdrop filter a
  // fixed overlay is confined to that panel (it showed at half the screen).
  if (typeof document === "undefined") return null;
  return createPortal(
    <div className="fv-backdrop" role="presentation" onMouseDown={(event) => {
      if (event.target === event.currentTarget) onClose();
    }}>
      <div ref={shell} className="fv" role="dialog" aria-modal="true" aria-label={`File viewer: ${title}`}
           data-fullscreen={fullscreen ? "true" : undefined}>
        <header className="fv-bar">
          <div className="fv-title">
            <FileSpreadsheet size={18} aria-hidden="true" />
            <div>
              <strong>{data?.filename || title}</strong>
              <span>
                {[data?.format?.toUpperCase(), data && `${data.sheet_rows.toLocaleString()} rows`,
                  data && `${data.columns.length} columns`, data?.delimiter && `${data.delimiter}-separated`,
                  formatBytes(data?.bytes ?? null)].filter(Boolean).join(" · ")}
              </span>
            </div>
          </div>
          <div className="fv-tools">
            <label className="fv-search">
              <Search size={14} aria-hidden="true" />
              <input type="search" placeholder="Find in sheet" aria-label="Find in sheet" value={query}
                     onChange={(event) => setQuery(event.target.value)} />
            </label>
            <div className="fv-zoom" role="group" aria-label="Zoom">
              <button type="button" aria-label="Zoom out" disabled={zoom <= ZOOMS[0]}
                      onClick={() => setZoom(ZOOMS[Math.max(0, ZOOMS.indexOf(zoom) - 1)])}><ZoomOut size={15} /></button>
              <button type="button" className="fv-zoom__value" onClick={() => setZoom(1)} title="Reset zoom">
                {Math.round(zoom * 100)}%
              </button>
              <button type="button" aria-label="Zoom in" disabled={zoom >= ZOOMS[ZOOMS.length - 1]}
                      onClick={() => setZoom(ZOOMS[Math.min(ZOOMS.length - 1, ZOOMS.indexOf(zoom) + 1)])}><ZoomIn size={15} /></button>
            </div>
            {data?.report && (
              <button type="button" className="fv-icon" aria-pressed={showReport} title="Processing report"
                      onClick={() => setShowReport((v) => !v)}><Info size={16} /></button>
            )}
            {data?.can_download && (
              <button type="button" className="fv-icon" title="Download the original file" onClick={download}>
                <Download size={16} />
              </button>
            )}
            <button type="button" className="fv-icon" title={fullscreen ? "Exit full screen" : "Full screen"}
                    onClick={toggleFullscreen}>
              {fullscreen ? <Minimize2 size={16} /> : <Maximize2 size={16} />}
            </button>
            <button ref={closeButton} type="button" className="fv-icon" title="Close" aria-label="Close viewer"
                    onClick={onClose}><X size={17} /></button>
          </div>
        </header>

        {data && data.sheets.length > 1 && (
          <nav className="fv-tabs" aria-label="Sheets">
            {data.sheets.map((item) => (
              <button key={item.name} type="button" aria-current={item.name === data.sheet ? "true" : undefined}
                      onClick={() => chooseSheet(item.name)}>
                {item.name}
                {item.name === data.dataset_sheet && <span className="fv-tabs__mark" title="Imported as the dataset">●</span>}
              </button>
            ))}
          </nav>
        )}

        {showReport && data?.report && <ProcessingReport report={data.report} />}
        {data && data.limitations.length > 0 && (
          <p className="fv-note"><Info size={13} aria-hidden="true" /> {data.limitations.join(" ")}</p>
        )}

        <div className="fv-body" data-loading={loading ? "true" : undefined}>
          {error && <div className="fv-message" role="alert">{error}</div>}
          {!error && !data && <div className="fv-message">Opening the file…</div>}
          {!error && data && data.columns.length === 0 && <div className="fv-message">This sheet is empty.</div>}
          {!error && data && data.columns.length > 0 && (
            <div className="fv-scroll" tabIndex={0} aria-label="Sheet contents">
              <table className="fv-table" style={{ zoom } as CSSProperties}
                     aria-rowcount={data.sheet_rows} aria-colcount={data.columns.length}>
                <colgroup>
                  <col style={{ width: 52 }} />
                  {columnWidths.map((width, index) => <col key={index} style={{ width }} />)}
                </colgroup>
                <thead>
                  <tr className="fv-letters">
                    <th className="fv-rownum fv-corner" aria-label="Row" />
                    {data.columns.map((column, index) => {
                      const active = sort?.column === index;
                      return (
                        <th key={column.letter} scope="col"
                            aria-sort={active ? (sort.desc ? "descending" : "ascending") : "none"}>
                          <button type="button" onClick={() => sortBy(index)}
                                  title={`Sort by column ${column.letter} (rows below the header)`}>
                            {column.letter}
                            {active && (sort.desc ? <ArrowDown size={11} /> : <ArrowUp size={11} />)}
                          </button>
                          <span className="fv-resize" role="separator" aria-orientation="vertical" tabIndex={0}
                                aria-label={`Resize column ${column.letter}`} aria-valuenow={columnWidths[index]}
                                onKeyDown={(event) => resizeWithKeys(index, event)}
                                onPointerDown={(event) => {
                                  event.preventDefault();
                                  startResize(index, event.clientX);
                                }} />
                        </th>
                      );
                    })}
                  </tr>
                </thead>
                <tbody className="fv-top">{data.top.map((row) => renderRow(row, true))}</tbody>
                <tbody>
                  {data.rows.map((row) => renderRow(row, false))}
                  {data.rows.length === 0 && (
                    <tr><td className="fv-empty" colSpan={data.columns.length + 1}>
                      {search ? `No rows contain "${search}".` : "No rows below the header."}
                    </td></tr>
                  )}
                </tbody>
              </table>
            </div>
          )}
        </div>

        {data && (
          <footer className="fv-foot">
            <span>
              {data.total_rows === 0 ? "0 rows" :
                `Rows ${((data.page - 1) * data.size + 1).toLocaleString()}–${Math.min(data.page * data.size, data.total_rows).toLocaleString()} of ${data.total_rows.toLocaleString()}`}
              {search ? ` matching "${search}"` : ""}{sort ? " · sorted" : ""}
            </span>
            <div className="fv-pager">
              <label>
                Rows per page
                <select value={size} onChange={(event) => { setSize(Number(event.target.value)); setPage(1); }}>
                  {PAGE_SIZES.map((option) => <option key={option} value={option}>{option}</option>)}
                </select>
              </label>
              <button type="button" aria-label="First page" disabled={data.page <= 1} onClick={() => setPage(1)}><ChevronFirst size={15} /></button>
              <button type="button" aria-label="Previous page" disabled={data.page <= 1} onClick={() => setPage(data.page - 1)}><ChevronLeft size={15} /></button>
              <span>Page {data.page} of {data.pages}</span>
              <button type="button" aria-label="Next page" disabled={data.page >= data.pages} onClick={() => setPage(data.page + 1)}><ChevronRight size={15} /></button>
              <button type="button" aria-label="Last page" disabled={data.page >= data.pages} onClick={() => setPage(data.pages)}><ChevronLast size={15} /></button>
            </div>
          </footer>
        )}
      </div>
    </div>,
    document.body,
  );
}

/** What was read from the file and every change made to it, as data cards (numbers come from the server). */
export function ProcessingReport({ report }: { report: Report }) {
  const cards: { label: string; value: string; tone?: "warn" }[] = [
    { label: "Rows", value: report.rows.toLocaleString() },
    { label: "Columns", value: String(report.columns) },
    ...(report.sheets != null ? [{ label: "Sheets in file", value: String(report.sheets) }] : []),
    { label: "Missing values", value: report.missing_values.toLocaleString(), tone: report.missing_values ? "warn" as const : undefined },
    { label: "Duplicate rows", value: report.duplicate_rows.toLocaleString(), tone: report.duplicate_rows ? "warn" as const : undefined },
  ];
  return (
    <section className="fv-report" aria-label="Processing report">
      <div className="fv-report__cards">
        {cards.map((card, i) => (
          <div key={card.label} className="fv-report__card" data-tone={card.tone} style={{ animationDelay: `${i * 60}ms` }}>
            <span>{card.label}</span><strong>{card.value}</strong>
          </div>
        ))}
      </div>
      <div className="fv-report__types" aria-label="Detected column types">
        {Object.entries(report.types).map(([kind, count]) => (
          <span key={kind} className="fv-report__type"><strong>{count}</strong> {TYPE_WORDS[kind] ?? kind}</span>
        ))}
      </div>
      <div className="fv-report__steps">
        <div className="fv-report__step-card">
          <h4>Preprocessing and standardization</h4>
          {report.operations.length > 0 ? (
            <ol>{report.operations.map((op) => <li key={op.code}>{op.message}</li>)}</ol>
          ) : (
            <p className="fv-report__none">No changes were needed: the file was already clean and consistent.</p>
          )}
        </div>
        {report.warnings.length > 0 && (
          <div className="fv-report__step-card" data-tone="warn">
            <h4>Warnings</h4>
            <ul className="fv-report__warnings">{report.warnings.map((w) => <li key={w}>{w}</li>)}</ul>
          </div>
        )}
      </div>
      <p>The original file is kept unchanged; the sheet below shows it as uploaded.</p>
    </section>
  );
}
