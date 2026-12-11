"use client";

import { useState } from "react";
import { CheckCircle2, CircleDashed, Download, History, RotateCcw, XCircle } from "lucide-react";

import { LoadState, useApi } from "@/components/tools/shared";
import { authFetch, errorMessage } from "@/lib/api";

/**
 * Data-card processing views (backend/data_pipeline.py, backend/data_catalog.py):
 * the original file next to the standardized rows the chatbot queries, a
 * download of the untouched original, and the import history with retry.
 * The server checks every permission again; these views only hide controls.
 */

type Row = Record<string, unknown>;

type Comparison = {
  name: string;
  version: number | null;
  appended: boolean;
  original: {
    columns: string[];
    rows: Row[];
    row_count: number;
    filename: string | null;
    sheet: string | null;
    format: string | null;
  } | null;
  standardized: { columns: { name: string; type?: string }[]; rows: Row[]; row_count: number | null };
};

export type ImportJob = {
  id: string;
  owner: string | null;
  dataset: string | null;
  filename: string | null;
  format: string | null;
  size: number | null;
  mode: string;
  status: string;
  status_label: string;
  stages: { name: string; label: string; ms: number | null }[];
  error: { stage: string | null; stage_label: string | null; code: string | null; message: string | null } | null;
  rows: number | null;
  attempt: number;
  retry_of: string | null;
  has_original: boolean;
  created_at: string | null;
  finished_at: string | null;
  duration_ms: number | null;
  retryable: boolean;
};

function cell(value: unknown) {
  if (value == null || value === "") return "—";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

function Grid({ columns, rows, caption }: { columns: string[]; rows: Row[]; caption: string }) {
  if (!columns.length) return <p className="qc-muted">No columns.</p>;
  return (
    <div className="qc-compare__scroll">
      <table className="qc-compare__table">
        <caption className="qc-visually-hidden">{caption}</caption>
        <thead>
          <tr>{columns.map((c) => <th key={c} scope="col">{c}</th>)}</tr>
        </thead>
        <tbody>
          {rows.map((row, i) => (
            <tr key={i}>{columns.map((c) => <td key={c}>{cell(row[c])}</td>)}</tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function originalHref(name: string, version?: number) {
  const base = `/api/catalog/${encodeURIComponent(name)}/original`;
  return version ? `${base}?version=${version}` : base;
}

/** The first rows of the uploaded file beside the same rows as stored. */
export function CompareView({ name, canDownload }: { name: string; canDownload: boolean }) {
  const { data, error, loading, reload } = useApi<Comparison>(`/api/catalog/${encodeURIComponent(name)}/compare?rows=8`);
  const [side, setSide] = useState<"original" | "standardized">("original");
  if (!data) return <LoadState loading={loading} error={error} onRetry={reload} />;
  const original = data.original;
  return (
    <div className="qc-compare">
      <div className="qc-compare__bar">
        <div className="qc-segmented" role="tablist" aria-label="Which version of the data">
          <button type="button" role="tab" aria-selected={side === "original"} className={side === "original" ? "is-active" : ""}
                  onClick={() => setSide("original")}>Original</button>
          <button type="button" role="tab" aria-selected={side === "standardized"} className={side === "standardized" ? "is-active" : ""}
                  onClick={() => setSide("standardized")}>Standardized</button>
        </div>
        {canDownload && original && (
          <a className="qc-ghost-button" href={originalHref(name)} download>
            <Download size={13} /> Download original
          </a>
        )}
      </div>
      {side === "original" ? (
        original ? (
          <>
            <p className="qc-muted">
              {original.filename ?? "Uploaded file"}{original.sheet ? ` · sheet ${original.sheet}` : ""}
              {original.format ? ` · ${original.format.toUpperCase()}` : ""} · {original.row_count.toLocaleString()} rows, exactly as written in the file.
            </p>
            <Grid columns={original.columns} rows={original.rows} caption="Original file rows" />
          </>
        ) : (
          <p className="qc-muted">
            The original file is not stored for this dataset: it was imported before originals were kept, or it is sample data.
          </p>
        )
      ) : (
        <>
          <p className="qc-muted">
            What the chatbot queries: cleaned column names and typed values · {(data.standardized.row_count ?? 0).toLocaleString()} rows.
            {data.appended ? " Rows were appended from other files, so the first rows may come from a different file." : ""}
          </p>
          <Grid columns={data.standardized.columns.map((c) => c.name)} rows={data.standardized.rows} caption="Standardized rows" />
        </>
      )}
      <p className="qc-muted qc-compare__note">Personal data (emails, phone numbers) is masked on both sides.</p>
    </div>
  );
}

function StatusIcon({ status }: { status: string }) {
  if (status === "completed") return <CheckCircle2 size={14} className="qc-job__icon qc-job__icon--ok" aria-hidden />;
  if (status === "failed") return <XCircle size={14} className="qc-job__icon qc-job__icon--failed" aria-hidden />;
  return <CircleDashed size={14} className="qc-job__icon" aria-hidden />;
}

function when(value: string | null) {
  return value ? new Date(value).toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "";
}

/** Recent imports (one dataset's, or all of the user's) with the stage each failure stopped at. */
export function ImportHistory({ dataset, onRetried, limit = 10 }: { dataset?: string; onRetried?: () => void; limit?: number }) {
  const query = new URLSearchParams({ limit: String(limit) });
  if (dataset) query.set("dataset", dataset);
  const { data, error, loading, reload } = useApi<{ jobs: ImportJob[] }>(`/api/catalog/jobs?${query}`);
  const [busy, setBusy] = useState("");
  const [problem, setProblem] = useState("");

  const retry = async (job: ImportJob) => {
    setBusy(job.id);
    setProblem("");
    try {
      const response = await authFetch(`/api/catalog/jobs/${encodeURIComponent(job.id)}/retry`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      if (!response.ok) throw new Error(await errorMessage(response, "The import could not be retried."));
      reload();
      onRetried?.();
    } catch (failure) {
      setProblem(failure instanceof Error ? failure.message : "The import could not be retried.");
      reload();
    } finally {
      setBusy("");
    }
  };

  if (!data) return <LoadState loading={loading} error={error} onRetry={reload} />;
  if (!data.jobs.length) return <p className="qc-muted">No imports recorded yet.</p>;
  return (
    <div className="qc-jobs">
      {problem && <p className="qc-upload__error" role="alert">{problem}</p>}
      <ul className="qc-jobs__list">
        {data.jobs.map((job) => (
          <li key={job.id} className="qc-job" data-status={job.status}>
            <div className="qc-job__head">
              <StatusIcon status={job.status} />
              <strong>{job.filename ?? "Upload"}</strong>
              <span className="qc-pill">{job.status_label}</span>
              {job.format && <span className="qc-tag">{job.format.toUpperCase()}</span>}
              {job.attempt > 1 && <span className="qc-tag">Attempt {job.attempt}</span>}
              <span className="qc-muted qc-job__when">{when(job.created_at)}</span>
            </div>
            <div className="qc-job__body">
              {job.status === "completed" && (
                <span className="qc-muted">
                  {job.rows != null ? `${job.rows.toLocaleString()} rows ${job.mode === "append" ? "appended" : "imported"}` : "Imported"}
                  {job.dataset && !dataset ? ` into ${job.dataset}` : ""}
                  {job.duration_ms != null ? ` in ${(job.duration_ms / 1000).toFixed(1)} s` : ""}
                </span>
              )}
              {job.error && (
                <span className="qc-job__error">
                  Stopped at <b>{job.error.stage_label ?? "an unknown step"}</b>: {job.error.message}
                </span>
              )}
              {job.stages.length > 0 && (
                <ol className="qc-job__stages" aria-label="Processing steps">
                  {job.stages.map((s) => <li key={s.name}>{s.label}{s.ms != null ? ` · ${s.ms} ms` : ""}</li>)}
                </ol>
              )}
            </div>
            {job.retryable && (
              <button type="button" className="qc-ghost-button" disabled={busy === job.id} onClick={() => void retry(job)}>
                <RotateCcw size={13} /> {busy === job.id ? "Retrying…" : "Retry"}
              </button>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}

export function ImportHistoryTitle() {
  return <><History size={15} /> Recent imports</>;
}
