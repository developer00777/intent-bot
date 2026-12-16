"use client";

import { useEffect, useState } from "react";
import { FileSpreadsheet, ShieldAlert } from "lucide-react";

import { BatchUpload } from "@/components/batch-upload";
import { isDatasetFile } from "@/components/dataset-upload";
import { QuickUpload } from "@/components/quick-upload";
import { DocumentPreview, isPreviewFile } from "@/components/document-preview";
import { useAsk } from "@/components/tools/shared";
import { can, roleLabel, type SessionUser } from "@/lib/api";

/**
 * Pages that need a permission (Admin console, Agent connections, Agent map,
 * Integrations). The sidebar hides them for people without it and the API
 * answers 403, so this only catches someone opening the route directly.
 */
export function Restricted({ user, permission, children }: { user: SessionUser | null; permission: string; children: React.ReactNode }) {
  if (user === null) return null; // still loading
  if (!can(user, permission)) {
    return (
      <div className="qc-tool-page">
        <div className="qc-tool-page__inner">
          <div className="qc-state" role="alert">
            <ShieldAlert size={18} />
            <span>Your role ({roleLabel(user.role)}) doesn&apos;t include this page. Ask an administrator if you need access.</span>
          </div>
        </div>
      </div>
    );
  }
  return <>{children}</>;
}

/**
 * Drop Excel/CSV files anywhere on the app to add them as datasets (anyone
 * who may upload, i.e. not viewers; uploads are private to them by default). One file opens
 * the preview-and-import flow; several files open the batch importer. A PDF
 * or an image opens a preview only (it is not uploaded); any other file type
 * gets a short message saying what is accepted.
 */
export function ChatFileDrop({ enabled }: { enabled: boolean }) {
  const ask = useAsk();
  const [dragging, setDragging] = useState(false);
  const [file, setFile] = useState<File | null>(null);
  const [batch, setBatch] = useState<File[] | null>(null);
  const [document, setDocument] = useState<File | null>(null);
  const [refused, setRefused] = useState("");

  useEffect(() => {
    if (!enabled) return;
    let depth = 0;
    const hasFiles = (event: DragEvent) => Array.from(event.dataTransfer?.types ?? []).includes("Files");
    const onEnter = (event: DragEvent) => {
      if (!hasFiles(event)) return;
      depth += 1;
      setDragging(true);
    };
    const onLeave = (event: DragEvent) => {
      if (!hasFiles(event)) return;
      depth = Math.max(0, depth - 1);
      if (depth === 0) setDragging(false);
    };
    const onOver = (event: DragEvent) => {
      if (hasFiles(event)) event.preventDefault();
    };
    const onDrop = (event: DragEvent) => {
      if (!hasFiles(event)) return;
      // A drop zone inside a page (Data catalog) handles its own drops.
      if ((event.target as HTMLElement | null)?.closest?.(".qc-dropzone")) {
        depth = 0;
        setDragging(false);
        return;
      }
      event.preventDefault();
      depth = 0;
      setDragging(false);
      const all = Array.from(event.dataTransfer?.files ?? []);
      const dropped = all.filter(isDatasetFile);
      if (dropped.length > 1) setBatch(dropped);
      else if (dropped[0]) setFile(dropped[0]);
      else if (all[0] && isPreviewFile(all[0])) setDocument(all[0]);
      else if (all[0]) {
        setRefused(`"${all[0].name}" is not a supported file. Datasets: CSV, TSV, TXT, Excel (.xlsx) or JSON. Preview only: PDF and images.`);
        window.setTimeout(() => setRefused(""), 7000);
      }
    };
    window.addEventListener("dragenter", onEnter);
    window.addEventListener("dragleave", onLeave);
    window.addEventListener("dragover", onOver);
    window.addEventListener("drop", onDrop);
    return () => {
      window.removeEventListener("dragenter", onEnter);
      window.removeEventListener("dragleave", onLeave);
      window.removeEventListener("dragover", onOver);
      window.removeEventListener("drop", onDrop);
    };
  }, [enabled]);

  useEffect(() => {
    if (!file && !batch) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      setFile(null);
      setBatch(null);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [file, batch]);

  if (!enabled) return null;
  return (
    <>
      {dragging && !file && !batch && (
        <div className="qc-drop-overlay" aria-hidden="true">
          <div>
            <FileSpreadsheet size={34} />
            <strong>Drop to add as datasets</strong>
            <span>CSV, TSV, TXT, Excel or JSON · save it or use it without saving · PDF and images open as a preview</span>
          </div>
        </div>
      )}
      {refused && <div className="qc-drop-refused" role="alert">{refused}</div>}
      {document && <DocumentPreview file={document} onClose={() => setDocument(null)} />}
      {batch && (
        <div className="qc-modal" role="dialog" aria-modal="true" aria-label="Add datasets" onClick={() => setBatch(null)}>
          <div className="qc-modal__card dx-upload-card" onClick={(event) => event.stopPropagation()}>
            <h2 className="qc-section-title"><FileSpreadsheet size={15} /> Add {batch.length} files</h2>
            <BatchUpload
              initialFiles={batch}
              onClose={() => setBatch(null)}
              onDone={(results) => {
                if (results.length === 1) ask(`Give me an overview of the ${results[0].name} collection with key statistics`);
              }}
            />
          </div>
        </div>
      )}
      {file && (
        <div className="qc-modal" role="dialog" aria-modal="true" aria-label="Add a dataset" onClick={() => setFile(null)}>
          <div className="qc-modal__card" onClick={(event) => event.stopPropagation()}>
            <h2 className="qc-section-title"><FileSpreadsheet size={15} /> Add a dataset</h2>
            <QuickUpload
              initialFile={file}
              onCancel={() => setFile(null)}
              onAsk={(result) => {
                setFile(null);
                ask(`Give me an overview of the ${result.name} collection with key statistics`);
              }}
            />
          </div>
        </div>
      )}
    </>
  );
}
