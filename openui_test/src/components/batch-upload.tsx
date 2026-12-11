"use client";

import { useEffect, useRef, useState } from "react";
import { CheckCircle2, FileSpreadsheet, FolderOpen, Globe2, Loader2, Lock, Upload, X, XCircle } from "lucide-react";

import { ACCEPT, isDatasetFile } from "@/components/dataset-upload";
import { authFetch, errorMessage } from "@/lib/api";
import { track } from "@/lib/analytics";
import { notifyProjectsChanged } from "@/lib/project";

/**
 * Many files at once: several CSV/Excel files, a whole folder, or every
 * sheet of a workbook. Each file (and each sheet) is previewed with the same
 * API as the single upload (POST /api/catalog/preview), listed with its row
 * count and quality score, then imported one by one (POST /api/catalog/upload),
 * so one bad file never blocks the others.
 */

type Item = {
  key: string;
  file: File;
  path: string;
  sheet: string | null;
  sheetCount: number;
  name: string;
  rows: number;
  columns: number;
  score: number | null;
  exists: boolean;
  include: boolean;
  status: "ready" | "importing" | "done" | "failed" | "error";
  message?: string;
};

type PreviewBody = {
  suggested_name: string;
  exists: boolean;
  rows: number;
  columns: unknown[];
  sheets: string[];
  sheet: string | null;
  quality?: { score: number };
};

export type BatchResult = { name: string; label: string; rows: number };

function form(file: File, fields: Record<string, string | undefined>) {
  const body = new FormData();
  body.append("file", file);
  for (const [key, value] of Object.entries(fields)) if (value) body.append(key, value);
  return body;
}

async function preview(file: File, sheet?: string): Promise<PreviewBody> {
  const response = await authFetch("/api/catalog/preview", { method: "POST", body: form(file, { sheet }) });
  if (!response.ok) throw new Error(await errorMessage(response, "This file could not be read."));
  return (await response.json()) as PreviewBody;
}

function relativePath(file: File) {
  return (file as File & { webkitRelativePath?: string }).webkitRelativePath || file.name;
}

export function BatchUpload({
  initialFiles,
  onDone,
  onClose,
}: {
  initialFiles?: File[];
  onDone?: (results: BatchResult[]) => void;
  onClose?: () => void;
}) {
  const [items, setItems] = useState<Item[]>([]);
  const [scanning, setScanning] = useState(0);
  const [visibility, setVisibility] = useState<"private" | "everyone">("private");
  const [allowDuplicates, setAllowDuplicates] = useState(false);
  const [running, setRunning] = useState(false);
  const [finished, setFinished] = useState<BatchResult[] | null>(null);
  const [skipped, setSkipped] = useState<string[]>([]);
  const filesInput = useRef<HTMLInputElement>(null);
  const folderInput = useRef<HTMLInputElement>(null);
  const started = useRef(false);

  const add = async (files: File[]) => {
    const usable = files.filter(isDatasetFile);
    setSkipped((prev) => [...prev, ...files.filter((f) => !isDatasetFile(f)).map(relativePath)]);
    setFinished(null);
    setScanning((n) => n + usable.length);
    for (const file of usable) {
      const path = relativePath(file);
      try {
        const first = await preview(file);
        const sheets = first.sheets.length > 1 ? first.sheets : [first.sheet];
        const found: Item[] = [];
        for (const sheet of sheets) {
          const body = sheet === first.sheet ? first : await preview(file, sheet ?? undefined);
          found.push({
            key: `${path}#${sheet ?? ""}`,
            file, path, sheet: body.sheet, sheetCount: sheets.length,
            name: body.suggested_name, rows: body.rows, columns: body.columns.length,
            score: body.quality?.score ?? null, exists: body.exists,
            include: !body.exists && body.rows > 0, status: "ready",
            message: body.exists ? "A dataset with this name exists: rename it, or tick to replace it." : undefined,
          });
        }
        setItems((prev) => [...prev.filter((i) => !found.some((f) => f.key === i.key)), ...found]);
      } catch (failure) {
        setItems((prev) => [...prev, {
          key: `${path}#error`, file, path, sheet: null, sheetCount: 1, name: "", rows: 0, columns: 0, score: null,
          exists: false, include: false, status: "error",
          message: failure instanceof Error ? failure.message : "This file could not be read.",
        }]);
      } finally {
        setScanning((n) => n - 1);
      }
    }
  };

  useEffect(() => {
    if (initialFiles?.length && !started.current) {
      started.current = true;
      queueMicrotask(() => void add(initialFiles));
    }
    // add() is stable enough for a one-time start; re-running would duplicate files.
  }, [initialFiles]);

  const update = (key: string, patch: Partial<Item>) =>
    setItems((prev) => prev.map((item) => (item.key === key ? { ...item, ...patch } : item)));

  const chosen = items.filter((i) => i.include && i.status !== "error" && i.status !== "done");
  const names = chosen.map((i) => i.name);
  const duplicate = names.find((name, index) => names.indexOf(name) !== index);

  const importAll = async () => {
    setRunning(true);
    const results: BatchResult[] = [];
    for (const item of chosen) {
      update(item.key, { status: "importing", message: undefined });
      const format = (item.file.name.split(".").pop() ?? "").toLowerCase().slice(0, 8);
      track("file_upload_started", { format, size_kb: Math.round(item.file.size / 1024), batch: true });
      try {
        const response = await authFetch("/api/catalog/upload", {
          method: "POST",
          body: form(item.file, {
            name: item.name, sheet: item.sheet ?? undefined, visibility,
            mode: item.exists ? "replace" : "create",
            allow_duplicate: allowDuplicates ? "true" : undefined,
            description: `Imported from ${item.path}${item.sheet && item.sheetCount > 1 ? `, sheet "${item.sheet}"` : ""}`,
          }),
        });
        if (!response.ok) {
          track("file_upload_failed", { format, status: response.status, batch: true });
          throw new Error(await errorMessage(response, "The import failed."));
        }
        const body = (await response.json()) as { name: string; label: string; rows_imported: number };
        track("file_upload_success", { format, rows: body.rows_imported, batch: true });
        results.push({ name: body.name, label: body.label, rows: body.rows_imported });
        update(item.key, { status: "done", message: `${body.rows_imported.toLocaleString()} rows imported` });
      } catch (failure) {
        update(item.key, { status: "failed", message: failure instanceof Error ? failure.message : "The import failed." });
      }
    }
    setRunning(false);
    if (results.length) {
      notifyProjectsChanged();
      setFinished(results);
      onDone?.(results);
    }
  };

  const total = items.filter((i) => i.status !== "error").length;
  const done = items.filter((i) => i.status === "done").length;
  const progress = running || done ? Math.round((done / Math.max(1, chosen.length + done)) * 100) : 0;
  const nameOk = (name: string) => /^[a-z][a-z0-9_]{1,47}$/.test(name);

  return (
    <div className="qc-batch">
      <div
        className="qc-dropzone qc-batch__drop"
        role="group"
        aria-label="Add files or a folder"
        onDragOver={(event) => event.preventDefault()}
        onDrop={(event) => {
          event.preventDefault();
          void add(Array.from(event.dataTransfer.files ?? []));
        }}
      >
        <Upload size={22} />
        <strong>{scanning ? `Reading ${scanning} file${scanning === 1 ? "" : "s"}…` : "Drop files or a folder here"}</strong>
        <span>Every Excel sheet becomes its own dataset · CSV, TSV, TXT, Excel or JSON · up to 15 MB each</span>
        <div className="qc-batch__pickers">
          <button type="button" className="qc-ghost-button" onClick={() => filesInput.current?.click()}>
            <FileSpreadsheet size={14} /> Choose files
          </button>
          <button type="button" className="qc-ghost-button" onClick={() => folderInput.current?.click()}>
            <FolderOpen size={14} /> Choose a folder
          </button>
        </div>
        <input ref={filesInput} type="file" multiple accept={ACCEPT} hidden
               onChange={(e) => { void add(Array.from(e.target.files ?? [])); e.target.value = ""; }} />
        <input ref={folderInput} type="file" multiple hidden
               {...({ webkitdirectory: "", directory: "" } as Record<string, string>)}
               onChange={(e) => { void add(Array.from(e.target.files ?? [])); e.target.value = ""; }} />
      </div>

      {skipped.length > 0 && (
        <p className="qc-muted qc-batch__skipped">
          Skipped {skipped.length} file{skipped.length === 1 ? "" : "s"} that are not data files: {skipped.slice(0, 4).join(", ")}
          {skipped.length > 4 ? "…" : ""}
        </p>
      )}

      {items.length > 0 && (
        <>
          <div className="qc-batch__bar">
            <span className="qc-muted">
              {total} dataset{total === 1 ? "" : "s"} found · {chosen.length} selected
            </span>
            <div className="qc-segmented" role="radiogroup" aria-label="Who can see the new datasets">
              <button type="button" role="radio" aria-checked={visibility === "private"}
                      className={visibility === "private" ? "is-active" : ""} onClick={() => setVisibility("private")}>
                <Lock size={11} /> Only me
              </button>
              <button type="button" role="radio" aria-checked={visibility === "everyone"}
                      className={visibility === "everyone" ? "is-active" : ""} onClick={() => setVisibility("everyone")}>
                <Globe2 size={11} /> Everyone
              </button>
            </div>
            <label className="qc-batch__dup">
              <input type="checkbox" checked={allowDuplicates} onChange={(e) => setAllowDuplicates(e.target.checked)} />
              Import files that are already loaded anyway
            </label>
          </div>

          <div className="qc-batch__list" role="list">
            {items.map((item) => (
              <div key={item.key} role="listitem" className="qc-batch__item" data-status={item.status}>
                <input
                  type="checkbox"
                  aria-label={`Import ${item.path}${item.sheet ? ` sheet ${item.sheet}` : ""}`}
                  checked={item.include}
                  disabled={running || item.status === "error" || item.status === "done"}
                  onChange={(e) => update(item.key, { include: e.target.checked })}
                />
                <span className="qc-batch__source">
                  <strong title={item.path}>{item.path}</strong>
                  <span>
                    {item.sheet && item.sheetCount > 1 ? `Sheet "${item.sheet}" · ` : ""}
                    {item.status === "error" ? "" : `${item.rows.toLocaleString()} rows · ${item.columns} columns`}
                    {item.score != null && ` · quality ${item.score}/100`}
                  </span>
                </span>
                {item.status !== "error" && (
                  <input
                    className="qc-input qc-batch__name"
                    aria-label="Dataset name"
                    value={item.name}
                    aria-invalid={!nameOk(item.name)}
                    disabled={running || item.status === "done"}
                    onChange={(e) => {
                      const name = e.target.value.toLowerCase();
                      update(item.key, { name, exists: item.exists && name === item.name, include: true });
                    }}
                  />
                )}
                <span className="qc-batch__status">
                  {item.status === "importing" && <Loader2 size={15} className="qc-spin" aria-label="Importing" />}
                  {item.status === "done" && <CheckCircle2 size={15} aria-label="Imported" />}
                  {(item.status === "failed" || item.status === "error") && <XCircle size={15} aria-label="Failed" />}
                </span>
                {item.message && <span className="qc-batch__message" role={item.status === "failed" ? "alert" : undefined}>{item.message}</span>}
                {!running && item.status !== "done" && (
                  <button type="button" className="qc-icon-button" aria-label={`Remove ${item.path}`}
                          onClick={() => setItems((prev) => prev.filter((i) => i.key !== item.key))}>
                    <X size={13} />
                  </button>
                )}
              </div>
            ))}
          </div>

          {(running || done > 0) && (
            <div className="qc-progress" role="progressbar" aria-valuenow={progress} aria-valuemin={0} aria-valuemax={100}>
              <span style={{ width: `${progress}%` }} />
            </div>
          )}
          {duplicate && <p className="qc-upload__error" role="alert">Two selected datasets are both named “{duplicate}”. Rename one.</p>}

          <div className="qc-upload__actions">
            {onClose && <button type="button" className="qc-ghost-button" onClick={onClose}>{finished ? "Close" : "Cancel"}</button>}
            <button
              type="button"
              className="qc-primary-button"
              disabled={running || scanning > 0 || chosen.length === 0 || Boolean(duplicate) || chosen.some((i) => !nameOk(i.name))}
              onClick={() => void importAll()}
            >
              {running ? <Loader2 size={15} className="qc-spin" /> : <Upload size={15} />}
              {running ? `Importing ${done + 1} of ${chosen.length + done}…` : `Import ${chosen.length} dataset${chosen.length === 1 ? "" : "s"}`}
            </button>
          </div>
          {finished && (
            <p className="qc-batch__summary" role="status">
              <CheckCircle2 size={15} /> {finished.length} dataset{finished.length === 1 ? "" : "s"} ready ·{" "}
              {finished.reduce((sum, r) => sum + r.rows, 0).toLocaleString()} rows. They are queryable in chat now.
            </p>
          )}
        </>
      )}
    </div>
  );
}
