"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useThread, type PromptTemplate } from "@openuidev/react-ui";
import { ArrowUp, Database, Layers, Mic, MicOff, Search, ShieldCheck, Square, X } from "lucide-react";

import { ZoomHelpLink } from "@/components/zoom-help-link";
import { authFetch } from "@/lib/api";
import { getSpeechRecognition, type SpeechRecognitionLike } from "@/lib/speech";
import { useBrowserCheck } from "@/lib/use-browser";

/**
 * AI Search Hero (welcome screen) and AI Prompt Box (Phase 1).
 *
 * Replaces the library welcome: a single centred hero (no overlapping
 * layers), live dataset counts, a prompt box (Enter sends, Shift+Enter is a
 * new line, loading and stop, clear, voice input where the browser supports
 * it, character limit) and suggestion chips built from the user's own
 * datasets. Messages go through the same thread as the normal composer.
 */

const MAX_CHARS = 4000;

type Starter = { displayText: string; prompt: string };

export function AiPromptBox({ autoFocus = false, placeholder }: { autoFocus?: boolean; placeholder?: string }) {
  const processMessage = useThread((s) => s.processMessage);
  const cancelMessage = useThread((s) => s.cancelMessage);
  const running = useThread((s) => s.isRunning);
  const [text, setText] = useState("");
  const [listening, setListening] = useState(false);
  const [voiceError, setVoiceError] = useState<string | null>(null);
  const voice = useBrowserCheck(() => getSpeechRecognition() !== null);
  const inputRef = useRef<HTMLTextAreaElement | null>(null);
  const recognition = useRef<SpeechRecognitionLike | null>(null);

  useEffect(() => {
    if (autoFocus) inputRef.current?.focus();
  }, [autoFocus]);

  // Grow with the text, up to a limit.
  useEffect(() => {
    const el = inputRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 220)}px`;
  }, [text]);

  useEffect(() => () => recognition.current?.abort(), []);

  const send = useCallback(() => {
    const prompt = text.trim();
    if (!prompt || running || prompt.length > MAX_CHARS) return;
    recognition.current?.stop();
    setText("");
    void processMessage({ role: "user", content: prompt });
  }, [text, running, processMessage]);

  const toggleVoice = () => {
    if (listening) {
      recognition.current?.stop();
      return;
    }
    const Recognition = getSpeechRecognition();
    if (!Recognition) return;
    const rec = new Recognition();
    rec.lang = navigator.language || "en-US";
    rec.continuous = false;
    rec.interimResults = true;
    const start = text ? `${text.trimEnd()} ` : "";
    rec.onresult = (event) => {
      let heard = "";
      for (let i = 0; i < event.results.length; i += 1) heard += event.results[i][0].transcript;
      setText((start + heard).slice(0, MAX_CHARS));
    };
    rec.onerror = (event) => setVoiceError(event.error === "not-allowed" ? "Microphone access was blocked." : "Voice input stopped.");
    rec.onend = () => setListening(false);
    recognition.current = rec;
    setVoiceError(null);
    setListening(true);
    rec.start();
  };

  const over = text.length > MAX_CHARS;
  return (
    <div className={`apb ${running ? "is-running" : ""} ${listening ? "is-listening" : ""}`}>
      <label htmlFor="apb-input" className="qc-visually-hidden">Ask a question about your data</label>
      <Search size={18} className="apb__icon" aria-hidden="true" />
      <textarea
        id="apb-input"
        ref={inputRef}
        className="apb__input"
        rows={1}
        value={text}
        placeholder={placeholder ?? "Ask anything about your data, e.g. Show companies using AWS"}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            send();
          }
          if (e.key === "Escape" && text) setText("");
        }}
        aria-invalid={over}
        aria-describedby="apb-hint"
      />
      <div className="apb__actions">
        {text && !running && (
          <button type="button" className="apb__btn" onClick={() => { setText(""); inputRef.current?.focus(); }} aria-label="Clear" title="Clear (Esc)">
            <X size={16} />
          </button>
        )}
        {voice && (
          <button type="button" className={`apb__btn ${listening ? "is-on" : ""}`} onClick={toggleVoice}
                  aria-pressed={listening} aria-label={listening ? "Stop voice input" : "Speak your question"}
                  title={listening ? "Stop voice input" : "Speak your question"}>
            {listening ? <MicOff size={16} /> : <Mic size={16} />}
          </button>
        )}
        {running ? (
          <button type="button" className="apb__send apb__send--stop" onClick={() => cancelMessage()} aria-label="Stop answer" title="Stop">
            <Square size={14} />
          </button>
        ) : (
          <button type="button" className="apb__send" onClick={send} disabled={!text.trim() || over} aria-label="Send" title="Send (Enter)">
            <ArrowUp size={17} />
          </button>
        )}
      </div>
      <p id="apb-hint" className="apb__hint" aria-live="polite">
        {voiceError ?? (over ? `Too long: ${text.length.toLocaleString()} / ${MAX_CHARS.toLocaleString()} characters.`
          : running ? "Answering… press stop to cancel." : "Enter to send · Shift + Enter for a new line")}
      </p>
    </div>
  );
}

export function AiSearchHero({ name, starters, templates }: {
  name?: string;
  starters: Starter[];
  templates: PromptTemplate[];
}) {
  const processMessage = useThread((s) => s.processMessage);
  const running = useThread((s) => s.isRunning);
  const [stats, setStats] = useState<{ datasets: number; rows: number } | null>(null);
  const [group, setGroup] = useState<number | null>(null);

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const response = await authFetch("/api/explorer/datasets");
        if (!response.ok) return;
        const data = (await response.json()) as { datasets: { rows: number }[] };
        if (!cancelled) setStats({ datasets: data.datasets.length, rows: data.datasets.reduce((s, d) => s + (d.rows || 0), 0) });
      } catch {
        // Counts are decoration; the hero works without them.
      }
    })();
    return () => { cancelled = true; };
  }, []);

  const ask = (prompt: string) => {
    if (!running && prompt.trim()) void processMessage({ role: "user", content: prompt });
  };
  const picked = group != null ? templates[group] : null;
  const chips = picked ? (picked.completions ?? []).map((c) => ({ displayText: c.displayText, prompt: c.prompt })) : starters;

  return (
    <section className="ash" aria-label="Ask your data">
      <div className="ash__glow" aria-hidden="true" />
      <h1 className="ash__title">{name ? `Good to see you, ${name}.` : "Ask your data anything."}</h1>
      <p className="ash__lead">
        Every internal number comes from your data and can be traced to its source rows. Web research is shown separately, with citations.
      </p>
      <AiPromptBox autoFocus />
      {stats && (
        <ul className="ash__stats" aria-label="Your data">
          <li><Database size={13} /> {stats.datasets.toLocaleString()} dataset{stats.datasets === 1 ? "" : "s"}</li>
          <li><Layers size={13} /> {stats.rows.toLocaleString()} records</li>
          <li><ShieldCheck size={13} /> Read-only, validated queries</li>
        </ul>
      )}
      {templates.length > 0 && (
        <div className="ash__groups" role="tablist" aria-label="Suggestions by dataset">
          <button type="button" role="tab" aria-selected={group == null} className={`ash__group ${group == null ? "is-active" : ""}`} onClick={() => setGroup(null)}>
            Suggested
          </button>
          {templates.map((t, i) => (
            <button key={`${t.displayText}-${i}`} type="button" role="tab" aria-selected={group === i}
                    className={`ash__group ${group === i ? "is-active" : ""}`} onClick={() => setGroup(i)}>
              {t.displayText}
            </button>
          ))}
        </div>
      )}
      {chips.length > 0 && (
        <ul className="ash__chips">
          {chips.slice(0, 8).map((c, i) => (
            <li key={`${c.prompt}-${i}`}>
              <button type="button" className="ash__chip" disabled={running} onClick={() => ask(c.prompt)}>{c.displayText}</button>
            </li>
          ))}
        </ul>
      )}
      <ZoomHelpLink />
    </section>
  );
}
