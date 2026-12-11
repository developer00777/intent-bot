"use client";

import { useState } from "react";
import { Bot, MessageSquarePlus, RefreshCw, Sparkles, TriangleAlert, Wand2 } from "lucide-react";

import { useApi, useAsk } from "@/components/tools/shared";

/**
 * AI briefing (GET /api/insights/briefing): a short summary, takeaways and
 * follow-up questions written by the model from the findings already on the
 * page. The model never sees a record; without a configured model the server
 * returns a summary computed from the same findings, labelled as such.
 */

type Briefing = { summary: string; takeaways: string[]; questions: string[]; source: "ai" | "computed"; model?: string };

export function AiBriefing({ collection, project, view }: { collection: string; project?: string; view: "insights" | "lab" }) {
  const ask = useAsk();
  const [requested, setRequested] = useState(false);
  const params = new URLSearchParams({ collection, view });
  if (project) params.set("project", project);
  const result = useApi<Briefing>(requested ? `/api/insights/briefing?${params}` : null);
  const data = result.data;

  return (
    <section className="aib" aria-label="AI briefing" data-state={data ? "ready" : result.loading ? "loading" : "idle"}>
      <div className="aib__glow" aria-hidden="true" />
      <header className="aib__head">
        <span className="aib__icon"><Bot size={17} /></span>
        <div>
          <p className="aib__eyebrow">AI briefing</p>
          <p className="aib__hint">
            {data?.source === "ai" ? `Written by ${data.model ?? "the AI model"} from the findings below; it never sees your records.`
              : data?.source === "computed" ? "Built from the findings below (no AI model is configured on this server)."
              : "A plain-English summary of the findings below, with what to do next."}
          </p>
        </div>
        {!requested ? (
          <button type="button" className="qc-primary-button aib__go" onClick={() => setRequested(true)}>
            <Wand2 size={14} /> Generate
          </button>
        ) : (
          <button type="button" className="qc-ghost-button" onClick={result.reload} disabled={result.loading}>
            <RefreshCw size={13} /> Regenerate
          </button>
        )}
      </header>
      {result.loading && (
        <div className="aib__loading" role="status"><span /><span /><span /> Reading the findings…</div>
      )}
      {result.error && <p className="qr-error"><TriangleAlert size={14} /> {result.error}</p>}
      {data && !result.loading && (
        <div className="aib__body">
          <p className="aib__summary">
            {data.summary.split(" ").map((word, i) => <span key={i} style={{ animationDelay: `${i * 22}ms` }}>{word} </span>)}
          </p>
          {data.takeaways.length > 0 && (
            <ol className="aib__takeaways">
              {data.takeaways.map((t, i) => <li key={i} style={{ animationDelay: `${300 + i * 120}ms` }}><Sparkles size={13} /> {t}</li>)}
            </ol>
          )}
          {data.questions.length > 0 && (
            <div className="aib__questions">
              {data.questions.map((q) => (
                <button key={q} type="button" className="aib__question" onClick={() => ask(q)}>
                  <MessageSquarePlus size={13} /> {q}
                </button>
              ))}
            </div>
          )}
        </div>
      )}
    </section>
  );
}
