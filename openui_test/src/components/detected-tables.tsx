"use client";

import { AlertTriangle, Info, Table2 } from "lucide-react";

/**
 * The independent tables found in one sheet (POST /api/catalog/preview ->
 * sections). They are stored together as ONE structured dataset: a long
 * table with the columns Type | Name | counts. Nothing here is a link: it is
 * a plain description, with the file's own row numbers and column letters
 * so it can be checked against the file.
 */

export type DetectedColumn = { name: string; original: string; type: string; filled: number; source_column?: string | null; derived_from?: string };
export type DetectedTable = {
  id: string;
  slug: string;
  title: string;
  range: string;
  header: string[];
  header_row: number;
  rows: number;
  separator_rows: number;
  padding_rows: number;
  embedded_headers: number[];
  columns: DetectedColumn[];
  dimensions: string[];
  measures: string[];
  quality: { score: number; completeness: number; missing_values?: number; duplicate_rows?: number };
  issues: { level: string; message: string }[];
  preview: Record<string, unknown>[];
  preview_row_numbers: (number | null)[];
};
export type LayoutNote = { code: string; message: string };

const TYPE_WORDS: Record<string, string> = { str: "text", int: "whole number", float: "number", bool: "yes/no", date: "date" };

function cell(value: unknown) {
  if (value === null || value === undefined) return "";
  return typeof value === "number" ? value.toLocaleString() : String(value);
}

export function DetectedTables({ tables, layout, name }: { tables: DetectedTable[]; layout: LayoutNote[]; name: string }) {
  return (
    <div className="iw-scroll">
      <section className="iw-panel" aria-label="How the file was read">
        <header className="iw-panel__head">
          <div>
            <h3>{tables.length} separate tables found in this sheet</h3>
            <p className="iw-muted">
              They are stored together as one structured dataset, <code>{name || "…"}</code>, with every row and column:
              <strong> Type</strong> (which table the row comes from, e.g. Country), <strong>Name</strong> (e.g. United States)
              and its counts. Counts of different types are never added together. Original values and file row numbers are kept.
            </p>
          </div>
        </header>
        {layout.length > 0 && (
          <ul className="qc-quality-list">
            {layout.map((note, i) => (
              <li key={i} data-level="info"><Info size={14} aria-label="Note" /><span>{note.message}</span></li>
            ))}
          </ul>
        )}
      </section>

      {tables.map((table) => {
        const fields = table.columns.filter((c) => !c.derived_from);
        const warnings = table.issues.filter((issue) => issue.level === "warning");
        return (
          <section key={table.id} className="iw-panel dt-table" aria-label={table.title}>
            <header className="iw-panel__head">
              <div>
                <h3><Table2 size={15} aria-hidden="true" /> {table.header[0] || table.title}</h3>
                <p className="iw-muted">
                  Columns {table.range} · header on row {table.header_row} · {table.rows.toLocaleString()} record(s)
                  {table.padding_rows ? ` · ${table.padding_rows} empty row(s) below are not records` : ""}
                  {table.separator_rows ? ` · ${table.separator_rows} empty separator row(s)` : ""}
                  {table.embedded_headers.length ? ` · ${table.embedded_headers.length} repeated header row(s) left out` : ""}
                </p>
              </div>
              <span className="dt-name">Type = <code>{table.header[0] || table.title}</code></span>
            </header>
            <dl className="dt-roles">
              <div><dt>Grouped by</dt><dd>{table.dimensions.length ? table.dimensions.join(", ") : "—"}</dd></div>
              <div><dt>Measures</dt><dd>{table.measures.length ? table.measures.join(", ") : "—"}</dd></div>
              <div><dt>Quality</dt><dd>{table.quality.score}/100 · {Math.round(table.quality.completeness * 100)}% filled</dd></div>
            </dl>
            <div className="iw-profile-scroll dt-preview">
              <table className="iw-profile">
                <thead>
                  <tr>
                    <th scope="col">Row</th>
                    {fields.map((c) => (
                      <th key={c.name} scope="col" title={`Original header "${c.original}" in column ${c.source_column ?? "?"}`}>
                        {c.original || c.name}
                        <span className="dt-sub">{c.name} · {TYPE_WORDS[c.type] ?? c.type}{c.source_column ? ` · ${c.source_column}` : ""}</span>
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {table.preview.map((row, i) => (
                    <tr key={i}>
                      <td className="dt-rownum">{table.preview_row_numbers[i] ?? ""}</td>
                      {fields.map((c) => <td key={c.name}>{cell(row[c.name])}</td>)}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {warnings.length > 0 && (
              <ul className="qc-quality-list">
                {warnings.map((w, i) => (
                  <li key={i} data-level="warning"><AlertTriangle size={14} aria-label="Warning" /><span>{w.message}</span></li>
                ))}
              </ul>
            )}
          </section>
        );
      })}
    </div>
  );
}
