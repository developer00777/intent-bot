"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { ExternalLink, FileText, Image as ImageIcon, Maximize2, Minimize2, X, ZoomIn, ZoomOut } from "lucide-react";

import { track } from "@/lib/analytics";

/**
 * Preview of a PDF or an image picked on this computer.
 *
 * These files are not tables, so they cannot become datasets and nothing is
 * uploaded: the file is shown straight from the browser (a blob: URL) and is
 * gone when the preview closes. PDFs use the browser's own PDF viewer (pages,
 * zoom, search, print); images get fit-to-screen and zoom controls and keep
 * their quality and aspect ratio. No text is extracted (no OCR).
 */

export const PREVIEW_ACCEPT = ".pdf,.png,.jpg,.jpeg,.gif,.webp";
export const MAX_PREVIEW_BYTES = 50 * 1024 * 1024;

export function isPreviewFile(file: File) {
  return /\.(pdf|png|jpe?g|gif|webp)$/i.test(file.name);
}

const ZOOMS = [0.25, 0.5, 0.75, 1, 1.5, 2, 3, 4];

export function DocumentPreview({ file, onClose }: { file: File; onClose: () => void }) {
  const isPdf = /\.pdf$/i.test(file.name);
  const tooLarge = file.size > MAX_PREVIEW_BYTES;
  const url = useMemo(() => (tooLarge ? "" : URL.createObjectURL(isPdf && file.type !== "application/pdf"
    ? new Blob([file], { type: "application/pdf" }) : file)), [file, isPdf, tooLarge]);
  const [zoom, setZoom] = useState<number | "fit">("fit");
  const [fullscreen, setFullscreen] = useState(false);
  const [broken, setBroken] = useState(false);
  const shell = useRef<HTMLDivElement>(null);
  const closeButton = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    track("file_preview_opened", { format: isPdf ? "pdf" : "image", mode: "local" });
    closeButton.current?.focus();
    return () => {
      if (url) URL.revokeObjectURL(url);
    };
  }, [url, isPdf]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !document.fullscreenElement) onClose();
    };
    const onFullscreen = () => setFullscreen(Boolean(document.fullscreenElement));
    window.addEventListener("keydown", onKey);
    document.addEventListener("fullscreenchange", onFullscreen);
    return () => {
      window.removeEventListener("keydown", onKey);
      document.removeEventListener("fullscreenchange", onFullscreen);
    };
  }, [onClose]);

  const step = (direction: 1 | -1) => {
    const current = zoom === "fit" ? 1 : zoom;
    const index = ZOOMS.findIndex((value) => value >= current);
    setZoom(ZOOMS[Math.max(0, Math.min(ZOOMS.length - 1, (index < 0 ? ZOOMS.length - 1 : index) + direction))]);
  };
  const size = file.size < 1024 * 1024 ? `${(file.size / 1024).toFixed(1)} KB` : `${(file.size / 1024 / 1024).toFixed(1)} MB`;

  // Rendered on <body>: inside a panel with a transform or backdrop filter a
  // fixed overlay is confined to that panel (it showed at half the screen).
  if (typeof document === "undefined") return null;
  return createPortal(
    <div className="fv-backdrop" role="presentation" onMouseDown={(event) => {
      if (event.target === event.currentTarget) onClose();
    }}>
      <div ref={shell} className="fv" role="dialog" aria-modal="true" aria-label={`Preview: ${file.name}`}
           data-fullscreen={fullscreen ? "true" : undefined}>
        <header className="fv-bar">
          <div className="fv-title">
            {isPdf ? <FileText size={18} aria-hidden="true" /> : <ImageIcon size={18} aria-hidden="true" />}
            <div>
              <strong>{file.name}</strong>
              <span>{isPdf ? "PDF" : "Image"} · {size} · preview only, not uploaded</span>
            </div>
          </div>
          <div className="fv-tools">
            {!isPdf && !tooLarge && (
              <div className="fv-zoom" role="group" aria-label="Zoom">
                <button type="button" aria-label="Zoom out" onClick={() => step(-1)}><ZoomOut size={15} /></button>
                <button type="button" className="fv-zoom__value" aria-pressed={zoom === "fit"} onClick={() => setZoom("fit")}
                        title="Fit to screen">{zoom === "fit" ? "Fit" : `${Math.round(zoom * 100)}%`}</button>
                <button type="button" aria-label="Zoom in" onClick={() => step(1)}><ZoomIn size={15} /></button>
              </div>
            )}
            {url && (
              <a className="fv-icon" href={url} target="_blank" rel="noreferrer" title="Open in a new tab"
                 aria-label="Open in a new tab"><ExternalLink size={16} /></a>
            )}
            <button type="button" className="fv-icon" title={fullscreen ? "Exit full screen" : "Full screen"}
                    onClick={() => {
                      if (document.fullscreenElement) void document.exitFullscreen();
                      else void shell.current?.requestFullscreen?.().catch(() => undefined);
                    }}>
              {fullscreen ? <Minimize2 size={16} /> : <Maximize2 size={16} />}
            </button>
            <button ref={closeButton} type="button" className="fv-icon" title="Close" aria-label="Close preview"
                    onClick={onClose}><X size={17} /></button>
          </div>
        </header>
        <p className="fv-note">
          {isPdf ? "PDFs" : "Images"} are shown for viewing only: they are not tables, so they are not uploaded and the
          chatbot cannot query them. To analyse the data, upload it as CSV, Excel or JSON.
        </p>
        <div className="fv-body">
          {tooLarge && <div className="fv-message" role="alert">This file is larger than 50 MB and cannot be previewed here.</div>}
          {!tooLarge && broken && <div className="fv-message" role="alert">This file could not be displayed. It may be damaged.</div>}
          {!tooLarge && isPdf && (
            <iframe className="fv-doc" src={url} title={file.name} />
          )}
          {!tooLarge && !isPdf && !broken && (
            <div className="fv-image" data-fit={zoom === "fit" ? "true" : undefined}>
              <img src={url} alt={file.name} onError={() => setBroken(true)}
                   style={zoom === "fit" ? undefined : { width: `${zoom * 100}%`, maxWidth: "none" }} />
            </div>
          )}
        </div>
      </div>
    </div>,
    document.body,
  );
}
