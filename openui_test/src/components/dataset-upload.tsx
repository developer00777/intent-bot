"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { AlertTriangle, CheckCircle2, Clock, Info, Maximize2, MessageSquarePlus, Save, Search, ShieldCheck } from "lucide-react";

import { FileCard, FileDropzone, fileProblem } from "@/components/file-dropzone";
import { DetectedTables, type DetectedTable, type LayoutNote } from "@/components/detected-tables";
import { FileViewer } from "@/components/file-viewer";
import { ImportPatchbay } from "@/components/import-patchbay";
import { ColumnProfile, SpreadsheetPreview, StatCard, StepNav, WorkspaceShell, type StepId } from "@/components/import-workspace";
import { SemanticMapping } from "@/components/semantic-mapping";
import { authFetch, errorMessage } from "@/lib/api";
import { track } from "@/lib/analytics";
import { checkMapping, initialMapping, type Mapping, type TargetField } from "@/lib/column-mapping";
import { notifyProjectsChanged, type QualityReport } from "@/lib/project";
import { reviewState, semanticMapForUpload, type SemanticChoice, type SemanticChoices, type SemanticSuggestion } from "@/lib/semantic";
import { postWithProgress } from "@/lib/upload";

/**
 * Excel / CSV -> dataset in a full-screen import workspace:
 * Upload (type and size checked first) -> Preview (spreadsheet with the
 * file's own row numbers, POST /api/catalog/preview) -> Profile (quality and
 * column statistics) -> Map fields (meanings to review, and field names in
 * the Import Patchbay) -> Validate -> Publish (POST /api/catalog/upload with
 * column_map and semantic_map, with upload progress). Used by the Data catalog page and by the
 * drag-and-drop overlay on the chat. Any signed-in user; uploads are private
 * to the uploader unless "Everyone" is chosen (the API enforces ownership).
 */

type Column = { name: string; original: string; type: string; filled: number; derived_from?: string };
type Preview = {
  filename: string;
  suggested_name: string;
  exists: boolean;
  rows: number;
  columns: Column[];
  sheets: string[];
  sheet: string | null;
  suggested_tags?: string[];
  quality?: QualityReport & { duplicate_rows?: number; missing_values?: number };
  preview: Record<string, unknown>[];
  workspace_rows?: Record<string, unknown>[];
  workspace_row_numbers?: (number | null)[];
  row_kind?: string | null;
  header_row?: number | null;
  semantic?: SemanticSuggestion;
  semantic_fields?: SemanticChoice[];
  /** Several independent tables in the sheet, shown one by one; stored as ONE dataset (Type | Name | counts). */
  sections?: DetectedTable[] | null;
  layout?: LayoutNote[];
};
export type UploadResult = {
  name: string;
  label: string;
  rows_imported: number;
  rows_total: number;
  mode: string;
  project?: string | null;
  quality?: QualityReport;
  temporary?: boolean;
  expires_hours?: number | null;
  visibility?: "private" | "everyone";
};

/** The data-quality report shown before (and after) an import. Nothing in it changes the data. */
export function QualityPanel({ quality }: { quality: QualityReport }) {
  const level = quality.score >= 80 ? "good" : quality.score >= 60 ? "warning" : "critical";
  return (
    <section className="qc-tile" aria-label="Data quality">
      <header className="qc-tile__head">
        <h3 className="qc-tile__title"><ShieldCheck size={15} /> Data quality</h3>
        <span className="qc-quality" data-level={level}>
          {level === "good" ? <CheckCircle2 size={13} /> : <AlertTriangle size={13} />}
          {quality.score}/100 · {Math.round(quality.completeness * 100)}% filled
        </span>
      </header>
      {quality.issues.length === 0 ? (
        <p className="qc-muted">No issues found.</p>
      ) : (
        <ul className="qc-quality-list">
          {quality.issues.map((issue, i) => (
            <li key={i} data-level={issue.level}>
              {issue.level === "warning" ? <AlertTriangle size={14} aria-label="Warning" /> : <Info size={14} aria-label="Note" />}
              <span>{issue.message}</span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

export const ACCEPT = ".csv,.tsv,.txt,.xlsx,.xlsm,.json,.jsonl,.ndjson";

export function isDatasetFile(file: File) {
  return /\.(csv|tsv|txt|xlsx|xlsm|json|jsonl|ndjson)$/i.test(file.name);
}

/** Fields of an existing dataset, for mapping an append or replace onto it (null when unknown). */
async function datasetFields(name: string): Promise<TargetField[] | null> {
  try {
    const response = await authFetch(`/api/explorer/${encodeURIComponent(name)}/profile`);
    if (!response.ok) return null;
    const body = (await response.json()) as { columns?: { name: string; type?: string; derived?: boolean }[] };
    const fields = (body.columns ?? []).filter((c) => c.name && c.name !== "_id" && !c.derived);
    return fields.length ? fields.map((c) => ({ name: c.name, type: c.type })) : null;
  } catch {
    return null;
  }
}

function form(file: File, fields: Record<string, string | undefined>) {
  const body = new FormData();
  body.append("file", file);
  for (const [key, value] of Object.entries(fields)) if (value) body.append(key, value);
  return body;
}

export function DatasetUpload({
  initialFile,
  onDone,
  onAsk,
  onCancel,
  project: initialProject = "",
  projects = [],
  defaultVisibility,
}: {
  initialFile?: File | null;
  onDone?: (result: UploadResult) => void;
  onAsk?: (result: UploadResult) => void;
  onCancel?: () => void;
  /** Project the dataset goes into ("" = unassigned). */
  project?: string;
  projects?: { id: string; name: string }[];
  /** Who sees the new dataset. Always private unless the uploader chooses to share: every person starts with an empty workspace. */
  defaultVisibility?: "private" | "everyone";
}) {
  const [project, setProject] = useState(initialProject);
  const [visibility, setVisibility] = useState<"private" | "everyone">(defaultVisibility ?? "private");
  const [tags, setTags] = useState("");
  const [file, setFile] = useState<File | null>(initialFile ?? null);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [name, setName] = useState("");
  const [label, setLabel] = useState("");
  const [description, setDescription] = useState("");
  const [sheet, setSheet] = useState("");
  const [mode, setMode] = useState<"create" | "replace" | "append">("create");
  const [busy, setBusy] = useState<"" | "preview" | "upload">("");
  const [error, setError] = useState("");
  // Set when the server says this exact file is already loaded (409 duplicate_import).
  const [duplicate, setDuplicate] = useState<{ temporary: boolean } | null>(null);
  const [done, setDone] = useState<UploadResult | null>(null);
  const [viewing, setViewing] = useState(false);
  const [progress, setProgress] = useState<number | null>(null);
  // Column mapping (Import Patchbay): detected column -> field, confirmed before import.
  const [mapping, setMapping] = useState<Mapping>({});
  const [targets, setTargets] = useState<TargetField[] | null>(null);
  const [confirmed, setConfirmed] = useState(false);
  // Workspace step, and the meanings the person changed or accepted.
  const [step, setStep] = useState<StepId>("preview");
  const [choices, setChoices] = useState<SemanticChoices>({});
  const [accepted, setAccepted] = useState<Set<string>>(new Set());
  const [meaningFilter, setMeaningFilter] = useState("");
  // Multi-table sheet: show the tables as found, or the one structured result.
  const [previewView, setPreviewView] = useState<"tables" | "result">("tables");

  const loadPreview = useCallback(async (next: File, nextSheet?: string) => {
    setBusy("preview");
    setError("");
    setProgress(0);
    try {
      const response = await postWithProgress("/api/catalog/preview", form(next, { sheet: nextSheet }), setProgress);
      if (!response.ok) throw new Error(await errorMessage(response, "The file could not be read."));
      const data = (await response.json()) as Preview;
      setPreview(data);
      setMapping(initialMapping(data.columns, null));
      setTargets(null);
      setConfirmed(false);
      setChoices({});
      setAccepted(new Set());
      setStep("preview");
      setPreviewView("tables");
      setSheet(data.sheet ?? "");
      setName(data.suggested_name);
      setTags((data.suggested_tags ?? []).join(", "));
      setMode(data.exists ? "replace" : "create");
    } catch (failure) {
      setPreview(null);
      setError(failure instanceof Error ? failure.message : "The file could not be read.");
    } finally {
      setBusy("");
      setProgress(null);
    }
  }, []);

  // Appending to or replacing an existing dataset: map the columns onto its fields.
  const mapsOntoExisting = Boolean(preview?.exists) && mode !== "create";
  const targetName = mapsOntoExisting ? name : "";
  useEffect(() => {
    if (!preview) return;
    let cancelled = false;
    const columns = preview.columns;
    const load = async () => {
      const fields = targetName ? await datasetFields(targetName) : null;
      if (cancelled) return;
      setTargets(fields);
      setMapping(initialMapping(columns, fields));
      setConfirmed(false);
    };
    void load();
    return () => {
      cancelled = true;
    };
    // Only when the file, the target dataset or the mode changes. The name matters only when
    // mapping onto an existing dataset, so typing a new name does not undo a confirmed mapping.
  }, [preview, mapsOntoExisting, targetName]);

  const mappingCheck = preview ? checkMapping(preview.columns, mapping, targets) : null;
  const mappingReady = Boolean(mappingCheck && mappingCheck.errors.length === 0 && confirmed);
  const skippedSet = useMemo(() => new Set(mappingCheck?.skipped ?? []), [mappingCheck?.skipped]);
  const review = useMemo(() => {
    const state = reviewState(preview?.semantic?.columns ?? [], choices, accepted, skippedSet);
    return { ...state, skippedCount: skippedSet.size };
  }, [preview?.semantic?.columns, choices, accepted, skippedSet]);
  const reviewPending = review.pending.length;
  // A sheet with several tables: they become one structured dataset (Type | Name | counts).
  const multi = (preview?.sections?.length ?? 0) > 1;
  const ready = mappingReady && reviewPending === 0;

  useEffect(() => {
    // Start the preview after the effect, so its state updates are not synchronous.
    if (initialFile) queueMicrotask(() => void loadPreview(initialFile));
  }, [initialFile, loadPreview]);

  const choose = (next: File | undefined | null) => {
    if (!next) return;
    const problem = fileProblem(next);
    if (problem) {
      setError(problem);
      return;
    }
    setFile(next);
    setDone(null);
    void loadPreview(next);
  };

  /** temporary = "Use without saving": queryable now, deleted automatically after 24 hours. */
  const upload = async (temporary: boolean, allowDuplicate = false) => {
    if (!file || !ready || !mappingCheck) return;
    setBusy("upload");
    setError("");
    setDuplicate(null);
    setProgress(0);
    const columnMap = Object.keys(mappingCheck.columnMap).length ? JSON.stringify(mappingCheck.columnMap) : undefined;
    // The person confirmed the meanings on the Validate step: send them so they are stored as confirmed.
    const semanticMap = preview?.semantic ? JSON.stringify(semanticMapForUpload(preview.semantic.columns, choices, skippedSet)) : undefined;
    const format = (file.name.split(".").pop() ?? "").toLowerCase().slice(0, 8);
    const started = performance.now();
    track("file_upload_started", { format, size_kb: Math.round(file.size / 1024), mode, temporary });
    try {
      const response = await postWithProgress("/api/catalog/upload", form(file, {
        name, label, description, sheet, mode, project, tags, visibility: project ? undefined : visibility,
        temporary: temporary ? "true" : undefined, allow_duplicate: allowDuplicate ? "true" : undefined,
        column_map: columnMap, semantic_map: semanticMap,
      }), setProgress);
      if (response.status === 409) {
        const body = await response.clone().json().catch(() => null);
        if (body?.detail?.code === "duplicate_import") setDuplicate({ temporary });
      }
      if (!response.ok) {
        track("file_upload_failed", { format, status: response.status, duration_ms: Math.round(performance.now() - started) });
        throw new Error(await errorMessage(response, "The import failed."));
      }
      const result = (await response.json()) as UploadResult;
      track("file_upload_success", {
        format, rows: result.rows_imported, mode: result.mode, temporary: Boolean(result.temporary),
        duration_ms: Math.round(performance.now() - started),
      });
      setDone(result);
      notifyProjectsChanged();
      onDone?.(result);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "The import failed.");
    } finally {
      setBusy("");
      setProgress(null);
    }
  };

  const reset = () => {
    setFile(null);
    setPreview(null);
    setDone(null);
    setError("");
    setMapping({});
    setTargets(null);
    setConfirmed(false);
    setChoices({});
    setAccepted(new Set());
    setStep("preview");
    setLabel("");
    setDescription("");
  };

  if (done) {
    return (
      <div className="qc-upload qc-upload--done" role="status">
        <CheckCircle2 size={28} className="qc-upload__ok" />
        <div>
          <h3>{done.label} is ready</h3>
          <p>
            {done.rows_imported.toLocaleString()} rows {done.mode === "append" ? "appended to" : "imported into"}{" "}
            <code>{done.name}</code>
            {done.project ? ` in project ${projects.find((p) => p.id === done.project)?.name ?? done.project}` : ""}. The chatbot can
            answer questions about it now.
            {done.visibility === "private" && " Only you (and admins) can see it."}
            {done.temporary && ` Not saved: it is deleted automatically after ${done.expires_hours ?? 24} hours unless you press Keep in the Data explorer.`}
          </p>
        </div>
        <div className="qc-upload__actions">
          <button type="button" className="qc-ghost-button" onClick={() => setViewing(true)}>
            <Maximize2 size={15} /> Open file
          </button>
          {onAsk && (
            <button type="button" className="qc-primary-button" onClick={() => onAsk(done)}>
              <MessageSquarePlus size={15} /> Ask about it
            </button>
          )}
          <button type="button" className="qc-ghost-button" onClick={onCancel ?? reset}>
            {onCancel ? "Close" : "Add another"}
          </button>
        </div>
        {viewing && <FileViewer name={done.name} label={done.label} onClose={() => setViewing(false)} />}
      </div>
    );
  }

  const close = () => {
    if (busy === "upload") return;
    reset();
    onCancel?.();
  };

  const blocked: Partial<Record<StepId, string>> = {};
  if (!preview) for (const id of ["preview", "profile", "map", "validate", "publish"] as StepId[]) blocked[id] = "Upload a file first";
  else if (!mappingReady || reviewPending > 0) blocked.publish = reviewPending > 0
    ? `Review ${reviewPending} column meaning(s) first`
    : "Confirm the mapping on the Validate step first";

  const onStep = (next: StepId) => {
    if (next === "upload") {
      if (busy === "") reset();
      return;
    }
    setStep(next);
  };

  const warnings = (preview?.quality?.issues ?? []).filter((issue) => issue.level === "warning");
  const nameOk = /^[a-z][a-z0-9_]{1,47}$/.test(name);

  return (
    <div className="qc-upload">
      {!preview && (busy === "preview" && file ? (
        <FileCard file={file} progress={progress} label="Reading the file" />
      ) : (
        <FileDropzone accept={ACCEPT} onFile={choose} disabled={busy !== ""} />
      ))}

      {error && !preview && <p className="qc-upload__error" role="alert">{error}</p>}

      {preview && file && (
        <WorkspaceShell
          title={`Import ${preview.filename}`}
          subtitle={`${preview.rows.toLocaleString()} rows · ${preview.columns.length} columns${multi ? ` · ${preview.sections!.length} tables structured into one dataset` : ""}${preview.sheet ? ` · worksheet "${preview.sheet}"` : ""}`}
          step={step}
          onStep={onStep}
          blocked={blocked}
          onClose={close}
          footer={
            <StepNav step={step} onStep={onStep} blocked={blocked}>
              {step === "publish" && (
                <>
                  <button type="button" className="qc-ghost-button" disabled={busy !== "" || !nameOk || mode === "append" || !ready}
                          onClick={() => void upload(true)} title="Ask questions about it now; it is deleted automatically after 24 hours">
                    <Clock size={15} /> Use without saving
                  </button>
                  <button type="button" className="qc-primary-button" disabled={busy !== "" || !nameOk || !ready}
                          onClick={() => void upload(false)}>
                    <Save size={15} />
                    {busy === "upload"
                      ? `Importing… ${progress !== null ? Math.round(progress * 100) + "%" : ""}`
                      : `${mode === "append" ? "Append" : mode === "replace" ? "Publish, replacing" : "Publish"} ${preview.rows.toLocaleString()} rows`}
                  </button>
                </>
              )}
            </StepNav>
          }
        >
          {error && (
            <p className="qc-upload__error iw-error" role="alert">
              {error}
              {duplicate && (
                <>
                  {" "}
                  <button type="button" className="qc-ghost-button" disabled={busy !== ""}
                          onClick={() => void upload(duplicate.temporary, true)}>
                    Import anyway
                  </button>
                </>
              )}
            </p>
          )}

          {step === "preview" && multi && (
            <div className="dt-switch" role="tablist" aria-label="What to show">
              <button type="button" role="tab" aria-selected={previewView === "tables"} onClick={() => setPreviewView("tables")}>
                {preview.sections!.length} tables found in the file
              </button>
              <button type="button" role="tab" aria-selected={previewView === "result"} onClick={() => setPreviewView("result")}>
                Structured result (one dataset)
              </button>
            </div>
          )}

          {step === "preview" && multi && previewView === "tables" && (
            <DetectedTables tables={preview.sections!} layout={preview.layout ?? []} name={name} />
          )}

          {step === "preview" && (!multi || previewView === "result") && (
            <SpreadsheetPreview
              columns={preview.columns}
              rows={preview.workspace_rows ?? preview.preview}
              rowNumbers={preview.workspace_row_numbers ?? []}
              rowKind={preview.row_kind}
              totalRows={preview.rows}
              sheets={preview.sheets}
              sheet={preview.sheet}
              onSheet={(next) => {
                setSheet(next);
                void loadPreview(file, next);
              }}
              semantic={preview.semantic ?? null}
              choices={choices}
              skipped={skippedSet}
            />
          )}

          {step === "profile" && (
            <div className="iw-scroll">
              <div className="iw-stats">
                <StatCard label="Rows" value={preview.rows.toLocaleString()} hint={preview.header_row ? `header found on ${preview.row_kind === "line" ? "line" : "row"} ${preview.header_row}` : undefined} />
                <StatCard label="Columns" value={preview.columns.length.toLocaleString()} />
                {preview.quality && (
                  <>
                    <StatCard label="Completeness" value={`${Math.round(preview.quality.completeness * 100)}%`} hint="filled cells in used columns" />
                    <StatCard label="Quality score" value={`${preview.quality.score}/100`}
                              tone={preview.quality.score >= 80 ? "good" : preview.quality.score >= 60 ? "warning" : "critical"} />
                    <StatCard label="Duplicate rows" value={(preview.quality.duplicate_rows ?? 0).toLocaleString()}
                              tone={preview.quality.duplicate_rows ? "warning" : "good"} />
                    <StatCard label="Missing values" value={(preview.quality.missing_values ?? 0).toLocaleString()} />
                  </>
                )}
                {preview.semantic && (
                  <StatCard label="Meanings to review" value={String(reviewPending)} tone={reviewPending ? "warning" : "good"}
                            hint={`of ${preview.semantic.summary.columns} columns`} />
                )}
              </div>
              {preview.quality && <QualityPanel quality={preview.quality} />}
              {preview.semantic && <ColumnProfile semantic={preview.semantic} />}
            </div>
          )}

          {step === "map" && (
            <div className="iw-map">
              <section className="iw-panel iw-map__meanings" aria-label="Field meanings">
                <header className="iw-panel__head">
                  <div>
                    <h3>What each column means</h3>
                    <p className="iw-muted">
                      Suggested from the values and names; low-confidence columns are marked <strong>Review</strong>.
                      Correct a meaning with its menu, or press Accept.
                    </p>
                  </div>
                  <label className="iw-search">
                    <Search size={14} aria-hidden="true" />
                    <input value={meaningFilter} onChange={(e) => setMeaningFilter(e.target.value)} placeholder="Search columns" aria-label="Search meanings" />
                  </label>
                </header>
                {preview.semantic ? (
                  <SemanticMapping
                    columns={preview.semantic.columns}
                    fields={preview.semantic_fields ?? []}
                    choices={choices}
                    onChoose={(field, meaning) => {
                      setConfirmed(false);
                      setChoices((current) => ({ ...current, [field]: meaning }));
                    }}
                    accepted={accepted}
                    onAccept={(field) => setAccepted((current) => new Set(current).add(field))}
                    skipped={skippedSet}
                    filter={meaningFilter}
                  />
                ) : (
                  <p className="iw-muted">No meanings were suggested for this file.</p>
                )}
              </section>
              <div className="iw-map__fields">
                <ImportPatchbay
                  columns={preview.columns}
                  rows={preview.preview}
                  targets={mapsOntoExisting ? targets : null}
                  mapping={mapping}
                  onChange={setMapping}
                  confirmed={confirmed}
                  onConfirm={setConfirmed}
                  hideConfirm
                />
              </div>
            </div>
          )}

          {step === "validate" && mappingCheck && (
            <div className="iw-scroll iw-validate">
              <ul className="iw-checks">
                <li data-ok={mappingCheck.errors.length === 0}>
                  {mappingCheck.errors.length === 0 ? <CheckCircle2 size={16} /> : <AlertTriangle size={16} />}
                  <div>
                    <strong>Field names</strong>
                    {mappingCheck.errors.length === 0
                      ? <span>Every imported column has a valid, unique field name.</span>
                      : <ul>{mappingCheck.errors.map((e) => <li key={e}>{e}</li>)}</ul>}
                  </div>
                </li>
                <li data-ok={reviewPending === 0}>
                  {reviewPending === 0 ? <CheckCircle2 size={16} /> : <AlertTriangle size={16} />}
                  <div>
                    <strong>Column meanings</strong>
                    {reviewPending === 0
                      ? <span>Every low-confidence meaning was reviewed.{review.corrected.length ? ` ${review.corrected.length} corrected.` : ""}</span>
                      : <span>Still to review: {review.pending.join(", ")}. <button type="button" className="iw-link" onClick={() => setStep("map")}>Review them</button></span>}
                  </div>
                </li>
                <li data-ok={warnings.length === 0}>
                  {warnings.length === 0 ? <CheckCircle2 size={16} /> : <Info size={16} />}
                  <div>
                    <strong>Data quality</strong>
                    {warnings.length === 0
                      ? <span>No warnings.</span>
                      : <ul>{warnings.map((w, i) => <li key={i}>{w.message}</li>)}</ul>}
                    <span className="iw-muted">Warnings are reported, not fixed: the stored data matches the file.</span>
                  </div>
                </li>
                {mappingCheck.missing.length > 0 && (
                  <li data-ok={false}>
                    <Info size={16} />
                    <div><strong>Missing fields</strong><span>{mappingCheck.missing.join(", ")} stay empty for the new rows.</span></div>
                  </li>
                )}
              </ul>
              <label className="iw-confirm">
                <input type="checkbox" checked={confirmed} disabled={mappingCheck.errors.length > 0 || reviewPending > 0}
                       onChange={(event) => setConfirmed(event.target.checked)} />
                <CheckCircle2 size={16} aria-hidden="true" />
                The field names and meanings are correct
              </label>
            </div>
          )}

          {step === "publish" && (
            <div className="iw-scroll iw-publish">
              <div className="qc-upload__grid">
                <label className="qc-upload__field">
                  Collection name
                  <input value={name} onChange={(e) => setName(e.target.value.toLowerCase())} pattern="[a-z][a-z0-9_]{1,47}" required
                         aria-invalid={!nameOk || undefined} />
                </label>
                <label className="qc-upload__field">
                  Display name
                  <input value={label} onChange={(e) => setLabel(e.target.value)} placeholder={name.replace(/_/g, " ")} maxLength={80} />
                </label>
                {preview.exists && (
                  <label className="qc-upload__field">
                    Already exists
                    <select value={mode} onChange={(e) => setMode(e.target.value as typeof mode)}>
                      <option value="replace">Replace its rows</option>
                      <option value="append">Append rows</option>
                    </select>
                  </label>
                )}
                {projects.length > 0 && (
                  <label className="qc-upload__field">
                    Project
                    <select value={project} onChange={(e) => setProject(e.target.value)}>
                      <option value="">Unassigned</option>
                      {projects.map((p) => (
                        <option key={p.id} value={p.id}>{p.name}</option>
                      ))}
                    </select>
                  </label>
                )}
                {!project && (
                  <label className="qc-upload__field">
                    Who can see it
                    <select value={visibility} onChange={(e) => setVisibility(e.target.value as typeof visibility)}>
                      <option value="private">Only me (and admins)</option>
                      <option value="everyone">Everyone (read-only)</option>
                    </select>
                  </label>
                )}
                <label className="qc-upload__field">
                  Tags <span className="qc-muted">(comma separated)</span>
                  <input value={tags} onChange={(e) => setTags(e.target.value)} placeholder="e.g. finance, 2024, customers" maxLength={200} />
                </label>
                <label className="qc-upload__field qc-upload__field--wide">
                  Description <span className="qc-muted">(helps the chatbot and other admins)</span>
                  <textarea value={description} onChange={(e) => setDescription(e.target.value)} rows={3} maxLength={500}
                            placeholder="What is in this data, and where does it come from?" />
                </label>
              </div>
              <FileCard
                file={file}
                progress={busy === "upload" ? progress : null}
                label={`${preview.rows.toLocaleString()} rows · ${preview.columns.length - review.skippedCount} columns imported${busy === "upload" ? " · uploading" : ""}`}
              />
              <p className="iw-muted">
                The original file is kept unchanged. Each stored row remembers its {preview.row_kind === "line" ? "line" : preview.row_kind === "record" ? "record number" : "worksheet row"} in
                the file, so answers can point back to it. The confirmed meanings are saved with the dataset as mapping version 1.
              </p>
            </div>
          )}
        </WorkspaceShell>
      )}
    </div>
  );
}
