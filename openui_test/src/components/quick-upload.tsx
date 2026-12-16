"use client";

import { useEffect, useRef, useState } from "react";
import { useNav } from "@openuidev/react-ui";
import { CheckCircle2, FileSpreadsheet, MessageSquarePlus, Table2 } from "lucide-react";

import { DATASET_EXTENSIONS, FileDropzone } from "@/components/file-dropzone";
import { authFetch, errorMessage } from "@/lib/api";
import { useExplorerLink } from "@/lib/explorer-link";
import { notifyProjectsChanged } from "@/lib/project";
import { track } from "@/lib/analytics";

type Saved = {
  name: string;
  label: string;
  rows_imported: number;
  columns: { name: string; original?: string; derived_from?: string }[];
  report?: { operations?: { code: string; message: string }[] };
};

/**
 * One-step upload: pick a file and it is structured and saved straight away
 * (POST /api/catalog/upload), with no review steps. A raw sheet with several
 * tables, generated headers or helper columns is turned into ONE clean
 * structured dataset by the backend (backend/table_structure.py,
 * data_catalog._long_table); a plain table keeps all its rows and columns.
 */
export function QuickUpload({
  initialFile,
  project,
  onDone,
  onAsk,
  onCancel,
}: {
  /** A file dropped elsewhere (the chat): uploaded at once. */
  initialFile?: File | null;
  project?: string;
  onDone?: (saved: Saved) => void;
  onAsk?: (saved: Saved) => void;
  onCancel?: () => void;
}) {
  const { navigate } = useNav();
  const openInExplorer = useExplorerLink((s) => s.open);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<{ text: string; retry?: File } | null>(null);
  const [saved, setSaved] = useState<Saved | null>(null);
  const started = useRef(false);

  const send = async (file: File, replace = false) => {
    setBusy(true);
    setError(null);
    const body = new FormData();
    body.append("file", file);
    body.append("visibility", "private");
    if (project) body.append("project", project);
    if (replace) body.append("mode", "replace");
    const format = (file.name.split(".").pop() ?? "").toLowerCase().slice(0, 8);
    track("file_upload_started", { format, size_kb: Math.round(file.size / 1024), quick: true });
    try {
      const response = await authFetch("/api/catalog/upload", { method: "POST", body });
      if (!response.ok) {
        const text = await errorMessage(response, "The upload failed.");
        const taken = response.status === 409 && /already exists/.test(text);
        setError({ text: taken ? text.replace(" Choose Replace or Append.", "") : text, retry: taken ? file : undefined });
        track("file_upload_failed", { format, status: response.status, quick: true });
        return;
      }
      const result = (await response.json()) as Saved;
      track("file_upload_success", { format, rows: result.rows_imported, quick: true });
      setSaved(result);
      notifyProjectsChanged();
      onDone?.(result);
    } catch {
      setError({ text: "The upload failed. Check your connection and try again." });
    } finally {
      setBusy(false);
    }
  };

  useEffect(() => {
    if (!initialFile || started.current) return;
    started.current = true;
    queueMicrotask(() => void send(initialFile));
    // send() is stable enough for this one-time start.
  }, [initialFile]); // eslint-disable-line react-hooks/exhaustive-deps

  if (saved) {
    const columns = saved.columns.filter((c) => !c.derived_from && !(c.original ?? "").startsWith("derived"));
    const combined = saved.report?.operations?.find((o) => o.code === "combined");
    return (
      <div className="qc-upload qc-upload--done" role="status">
        <CheckCircle2 size={28} className="qc-upload__ok" />
        <div>
          <h3>{saved.label} is ready</h3>
          <p>
            Structured into one sheet: {saved.rows_imported.toLocaleString()} rows · {columns.length} columns
            ({columns.map((c) => c.original || c.name).join(", ")}).
          </p>
          {combined && <p className="qc-muted">{combined.message}</p>}
        </div>
        <div className="qc-upload__actions">
          <button type="button" className="qc-primary-button" onClick={() => { openInExplorer({ dataset: saved.name, filters: [] }); navigate("explorer"); }}>
            <Table2 size={15} /> Open in Data explorer
          </button>
          {onAsk && (
            <button type="button" className="qc-ghost-button" onClick={() => onAsk(saved)}>
              <MessageSquarePlus size={15} /> Ask about it
            </button>
          )}
          <button type="button" className="qc-ghost-button" onClick={() => setSaved(null)}>Upload another</button>
          {onCancel && <button type="button" className="qc-ghost-button" onClick={onCancel}>Close</button>}
        </div>
      </div>
    );
  }

  return (
    <div className="qc-upload">
      <FileDropzone
        accept={DATASET_EXTENSIONS.map((e) => `.${e}`).join(",")}
        onFile={(file) => void send(file)}
        busyText={busy ? "Structuring and saving…" : undefined}
        disabled={busy}
      />
      <p className="qc-muted">
        <FileSpreadsheet size={13} aria-hidden="true" /> The file is cleaned and saved as one structured sheet right away. Private to you.
      </p>
      {error && (
        <div className="qc-upload__error" role="alert">
          {error.text}
          {error.retry && (
            <button type="button" className="qc-ghost-button" disabled={busy} onClick={() => void send(error.retry!, true)}>
              Replace it with this file
            </button>
          )}
        </div>
      )}
      {onCancel && (
        <div className="qc-upload__actions">
          <button type="button" className="qc-ghost-button" onClick={onCancel}>Cancel</button>
        </div>
      )}
    </div>
  );
}
