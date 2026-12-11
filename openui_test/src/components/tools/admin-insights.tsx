"use client";

import { Fragment, useState } from "react";
import {
  Activity,
  AlertTriangle,
  Check,
  CheckCircle2,
  CircleDot,
  Database,
  Download,
  FileCog,
  Gauge,
  KeyRound,
  Lightbulb,
  MessageSquare,
  Minus,
  Plug,
  Search,
  ShieldAlert,
  ShieldCheck,
  Users,
} from "lucide-react";

import { BarList, Donut, TrendChart } from "@/components/charts";
import { LoadState, useApi } from "@/components/tools/shared";
import { authFetch, errorMessage } from "@/lib/api";
import { formatValue } from "@/lib/geo";

/**
 * Admin console: workspace analytics, the role and permission matrix, and the
 * audit log. Every number comes from an aggregation on the server
 * (backend/admin_analytics.py, backend/audit.py); when nothing has been
 * recorded yet the panel says so instead of showing a made-up figure.
 */

/* ---------------------------------------------------------------- helpers */

export async function send(url: string, method: string, body?: unknown) {
  const response = await authFetch(url, {
    method,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) throw new Error(await errorMessage(response, "Something went wrong. Please try again."));
  return response.json();
}

export function relative(iso: string | null | undefined) {
  if (!iso) return "Never";
  const diff = Date.now() - new Date(iso).getTime();
  const minutes = Math.round(diff / 60000);
  if (minutes < 2) return "Just now";
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours} h ago`;
  const days = Math.round(hours / 24);
  if (days < 30) return `${days} d ago`;
  return new Date(iso).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
}

export const percent = (value: number | null | undefined) => (value == null ? "—" : `${Math.round(value * 100)}%`);
export const seconds = (value: number | null | undefined) => (value == null ? "—" : `${value.toFixed(1)}s`);
export const shortDay = (day: string) =>
  new Date(`${day}T00:00:00Z`).toLocaleDateString(undefined, { day: "numeric", month: "short", timeZone: "UTC" });
const millis = (value: number | null | undefined) =>
  value == null ? "—" : value >= 1000 ? `${(value / 1000).toFixed(1)}s` : `${Math.round(value)} ms`;
const dateTime = (iso: string | null | undefined) =>
  iso ? new Date(iso).toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "—";

export function Kpi({ label, value, hint, icon, tone }: { label: string; value: string; hint: string; icon: React.ReactNode; tone?: string }) {
  return (
    <article className={`qc-kpi qc-admin-kpi ${tone ? `qc-admin-kpi--${tone}` : ""}`}>
      <span className="qc-admin-kpi__icon" aria-hidden="true">{icon}</span>
      <span className="qc-kpi__label">{label}</span>
      <span className="qc-kpi__value">{value}</span>
      <span className="qc-kpi__hint">{hint}</span>
    </article>
  );
}

export function Notice({ error, ok }: { error: string; ok: string }) {
  if (error) return <p className="qc-set-status qc-set-status--error" role="alert">{error}</p>;
  if (ok) return <p className="qc-set-status" role="status"><CheckCircle2 size={13} /> {ok}</p>;
  return null;
}

/** What a panel shows when there is nothing to chart yet. */
function Empty({ children }: { children: React.ReactNode }) {
  return <p className="qc-muted qc-admin-empty">{children}</p>;
}

function Tile({ title, icon, note, wide, children }: { title: string; icon: React.ReactNode; note?: string; wide?: boolean; children: React.ReactNode }) {
  return (
    <article className={`qc-tile ${wide ? "qc-tile--wide" : ""}`}>
      <header className="qc-tile__head">
        <h2 className="qc-tile__title">{icon} {title}</h2>
        {note && <span className="qc-muted">{note}</span>}
      </header>
      {children}
    </article>
  );
}

/* -------------------------------------------------------------- analytics */

type DaySeries<T extends string> = ({ day: string } & Record<T, number>)[];

type Analytics = {
  days: number;
  from: string;
  to: string;
  generated_at: string;
  can_export: boolean;
  usage: {
    series: DaySeries<"questions" | "tokens" | "cost_usd" | "active_users">;
    questions: number;
    questions_previous_period: number;
    questions_change_pct: number | null;
    tokens: number;
    cost_usd: number;
    active_users: number;
    top_users: { username: string; questions: number; active_days: number; last_day: string }[];
  };
  users: { total: number; suspended: number; active_accounts: number; roles: { role: string; label: string; users: number }[] };
  auth: {
    available: boolean;
    success?: number;
    failed?: number;
    lockouts?: number;
    signups?: number;
    resets?: number;
    verified?: number;
    distinct_sign_ins?: number;
    series?: DaySeries<"success" | "failed" | "lockouts" | "signups">;
  };
  queries: {
    recorded: boolean;
    recorded_since?: string | null;
    series: DaySeries<"total" | "ok" | "blocked" | "failed">;
    total: number;
    ok?: number;
    blocked?: number;
    failed?: number;
    success_rate?: number | null;
    fallbacks?: number;
    repaired?: number;
    latency_p50_s?: number | null;
    latency_p95_s?: number | null;
    statuses?: { status: string; count: number }[];
    routes?: { route: string; count: number }[];
    most_used_datasets?: { dataset: string; queries: number; users: number; last_queried: string | null }[];
    note?: string;
  };
  data: {
    datasets: number;
    rows: number;
    shared: number;
    temporary: number;
    average_quality: number | null;
    uploads: DaySeries<"uploads" | "rows">;
    uploads_total: number;
    quality_bands: { band: string; datasets: number }[];
    weakest: { dataset: string; label: string; score: number | null; issues: number; top_issue: string | null }[];
    processing: {
      recorded: boolean;
      completed: number;
      failed: number;
      in_progress: number;
      success_rate: number | null;
      average_ms: number | null;
      slowest_ms: number | null;
      failures: { stage: string | null; code: string | null; count: number }[];
      stages: { stage: string; average_ms: number; slowest_ms: number | null }[];
      formats: { format: string; count: number }[];
    };
    activity: { action: string; count: number }[];
  };
  integrations: {
    series: DaySeries<"calls">;
    calls: number;
    channels: { channel: string; calls: number; agents: number; average_ms: number }[];
    statuses: { status: string; count: number }[];
  };
  security: { series: DaySeries<"refused">; events: number; denied: number; failures: number };
  insights: { kind: string; level: "info" | "warning" | "good"; title: string; detail: string }[];
};

const PERIODS = [7, 30, 90] as const;

const ROUTE_LABELS: Record<string, string> = {
  database_query: "Database questions",
  general_chat: "General questions",
  browser_task: "Browser tasks",
  blocked: "Blocked by guardrails",
  unknown: "Unknown",
};

function trend(series: { day: string }[], pick: (row: never) => number) {
  return series.map((row) => ({ label: shortDay(row.day), value: pick(row as never) }));
}

function changeText(change: number | null, previous: number) {
  if (change == null) return previous ? "no change" : "no earlier period to compare";
  return `${change > 0 ? "+" : ""}${Math.round(change)}% vs the period before`;
}

export function AnalyticsTab() {
  const [days, setDays] = useState<(typeof PERIODS)[number]>(30);
  const { data, error, loading, reload } = useApi<Analytics>(`/api/admin/analytics?days=${days}`);

  const sum = (series: { day: string }[], pick: (row: never) => number) =>
    series.reduce((total, row) => total + pick(row as never), 0);

  return (
    <>
      <div className="qc-admin-toolbar">
        <div className="qc-segmented" role="tablist" aria-label="Period">
          {PERIODS.map((value) => (
            <button key={value} type="button" role="tab" aria-selected={days === value} className={days === value ? "is-active" : ""} onClick={() => setDays(value)}>
              Last {value} days
            </button>
          ))}
        </div>
        {data && <span className="qc-muted">{shortDay(data.from)} – {shortDay(data.to)} (UTC)</span>}
        {data?.can_export && (
          <a className="qc-ghost-button qc-admin-toolbar__end" href={`/api/admin/analytics/export?days=${days}`} download>
            <Download size={13} /> Export CSV
          </a>
        )}
      </div>

      <LoadState loading={loading && !data} error={error} onRetry={reload} />

      {data && (
        <>
          {data.insights.length > 0 && (
            <section className="qc-set-card qc-admin-insights" aria-label="What stands out">
              <h3 className="qc-set-card__title"><Lightbulb size={15} /> What stands out</h3>
              <ul>
                {data.insights.map((insight) => (
                  <li key={insight.title} className={`is-${insight.level}`}>
                    {insight.level === "warning" ? <AlertTriangle size={15} /> : insight.level === "good" ? <CheckCircle2 size={15} /> : <CircleDot size={15} />}
                    <div>
                      <strong>{insight.title}</strong>
                      <span>{insight.detail}</span>
                    </div>
                  </li>
                ))}
              </ul>
            </section>
          )}

          <section className="qc-kpi-row qc-admin-kpis" aria-label="Period summary">
            <Kpi label="Questions" value={formatValue(data.usage.questions)} hint={changeText(data.usage.questions_change_pct, data.usage.questions_previous_period)} icon={<MessageSquare size={16} />} />
            <Kpi label="Active people" value={formatValue(data.usage.active_users)} hint={`of ${data.users.active_accounts} active account${data.users.active_accounts === 1 ? "" : "s"}`} icon={<Users size={16} />} tone="success" />
            <Kpi
              label="Answer success"
              value={data.queries.recorded ? percent(data.queries.success_rate) : "—"}
              hint={data.queries.recorded ? `${formatValue(data.queries.failed ?? 0)} failed · ${formatValue(data.queries.blocked ?? 0)} blocked` : "no answers recorded in this period"}
              icon={<Gauge size={16} />}
            />
            <Kpi
              label="Sign-ins"
              value={data.auth.available ? formatValue(data.auth.success ?? 0) : "—"}
              hint={data.auth.available ? `${formatValue(data.auth.failed ?? 0)} failed · ${formatValue(data.auth.lockouts ?? 0)} lockouts` : "auth service did not answer"}
              icon={<KeyRound size={16} />}
            />
            <Kpi label="Datasets" value={formatValue(data.data.datasets)} hint={`${formatValue(data.data.uploads_total)} import${data.data.uploads_total === 1 ? "" : "s"} in this period`} icon={<Database size={16} />} />
            <Kpi label="Refused actions" value={formatValue(data.security.denied)} hint={`${formatValue(data.security.events)} audit events`} icon={<ShieldAlert size={16} />} tone={data.security.denied ? "warm" : undefined} />
          </section>

          <section className="qc-panel-grid qc-admin-grid">
            <Tile title="Questions per day" icon={<MessageSquare size={15} />} note="all people" wide>
              {data.usage.questions ? <TrendChart rows={trend(data.usage.series, (r: { questions: number }) => r.questions)} /> : <Empty>Nobody asked a question in this period.</Empty>}
            </Tile>

            <Tile title="Active people per day" icon={<Users size={15} />}>
              {data.usage.questions ? <TrendChart rows={trend(data.usage.series, (r: { active_users: number }) => r.active_users)} height={180} /> : <Empty>No activity in this period.</Empty>}
            </Tile>

            <Tile title="People by role" icon={<ShieldCheck size={15} />}>
              {data.users.total
                ? <Donut rows={data.users.roles.filter((r) => r.users > 0).map((r) => ({ label: r.label, value: r.users }))} centerLabel="people" />
                : <Empty>No accounts have signed in yet.</Empty>}
            </Tile>

            <Tile title="Most active people" icon={<Activity size={15} />} note="questions">
              {data.usage.top_users.length
                ? <BarList rows={data.usage.top_users.map((u) => ({ label: u.username, value: u.questions }))} max={8} />
                : <Empty>Nobody asked a question in this period.</Empty>}
            </Tile>

            <Tile title="Sign-ins per day" icon={<KeyRound size={15} />} note="successful" wide>
              {!data.auth.available ? <Empty>The auth service did not answer, so sign-in figures are unavailable right now.</Empty>
                : (data.auth.success ?? 0) + (data.auth.failed ?? 0) === 0 ? <Empty>No sign-ins were recorded in this period.</Empty>
                  : (
                    <>
                      <TrendChart rows={trend(data.auth.series ?? [], (r: { success: number }) => r.success)} height={180} />
                      <dl className="qc-admin-facts">
                        <div><dt>People who signed in</dt><dd>{formatValue(data.auth.distinct_sign_ins ?? 0)}</dd></div>
                        <div><dt>Failed attempts</dt><dd>{formatValue(data.auth.failed ?? 0)}</dd></div>
                        <div><dt>Lockouts</dt><dd>{formatValue(data.auth.lockouts ?? 0)}</dd></div>
                        <div><dt>New accounts</dt><dd>{formatValue(data.auth.signups ?? 0)}</dd></div>
                        <div><dt>Password resets</dt><dd>{formatValue(data.auth.resets ?? 0)}</dd></div>
                        <div><dt>Emails confirmed</dt><dd>{formatValue(data.auth.verified ?? 0)}</dd></div>
                      </dl>
                    </>
                  )}
            </Tile>

            <Tile title="Answers" icon={<Gauge size={15} />} note={data.queries.recorded_since ? `recorded since ${dateTime(data.queries.recorded_since)}` : undefined} wide>
              {!data.queries.recorded ? <Empty>No answers were recorded in this period. Figures appear here as people ask questions.</Empty> : (
                <>
                  <TrendChart rows={trend(data.queries.series, (r: { total: number }) => r.total)} height={180} />
                  <dl className="qc-admin-facts">
                    <div><dt>Answered</dt><dd>{formatValue(data.queries.ok ?? 0)}</dd></div>
                    <div><dt>Failed</dt><dd>{formatValue(data.queries.failed ?? 0)}</dd></div>
                    <div><dt>Blocked by guardrails</dt><dd>{formatValue(data.queries.blocked ?? 0)}</dd></div>
                    <div><dt>Median time</dt><dd>{seconds(data.queries.latency_p50_s)}</dd></div>
                    <div><dt>95th percentile</dt><dd>{seconds(data.queries.latency_p95_s)}</dd></div>
                    <div><dt>Fallback model used</dt><dd>{formatValue(data.queries.fallbacks ?? 0)}</dd></div>
                  </dl>
                  {data.queries.note && <p className="qc-muted">{data.queries.note}</p>}
                </>
              )}
            </Tile>

            <Tile title="Questions by kind" icon={<MessageSquare size={15} />}>
              {data.queries.routes?.length
                ? <BarList rows={data.queries.routes.map((r) => ({ label: ROUTE_LABELS[r.route] ?? r.route, value: r.count }))} />
                : <Empty>Nothing recorded in this period.</Empty>}
            </Tile>

            <Tile title="Most queried datasets" icon={<Database size={15} />}>
              {data.queries.most_used_datasets?.length
                ? <BarList rows={data.queries.most_used_datasets.map((d) => ({ label: d.dataset, value: d.queries }))} max={8} />
                : <Empty>No dataset was queried in this period.</Empty>}
            </Tile>

            <Tile title="Data card imports per day" icon={<FileCog size={15} />} wide>
              {data.data.uploads_total ? <TrendChart rows={trend(data.data.uploads, (r: { uploads: number }) => r.uploads)} height={180} /> : <Empty>No data cards were imported in this period.</Empty>}
              {data.data.processing.recorded ? (
                <dl className="qc-admin-facts">
                  <div><dt>Processing success</dt><dd>{percent(data.data.processing.success_rate)}</dd></div>
                  <div><dt>Completed</dt><dd>{formatValue(data.data.processing.completed)}</dd></div>
                  <div><dt>Failed</dt><dd>{formatValue(data.data.processing.failed)}</dd></div>
                  <div><dt>In progress</dt><dd>{formatValue(data.data.processing.in_progress)}</dd></div>
                  <div><dt>Average time</dt><dd>{millis(data.data.processing.average_ms)}</dd></div>
                  <div><dt>Slowest</dt><dd>{millis(data.data.processing.slowest_ms)}</dd></div>
                </dl>
              ) : <p className="qc-muted">No processing jobs were recorded in this period.</p>}
            </Tile>

            <Tile title="Time per processing stage" icon={<FileCog size={15} />} note="average, ms">
              {data.data.processing.stages.length
                ? <BarList rows={data.data.processing.stages.map((s) => ({ label: s.stage, value: s.average_ms }))} />
                : <Empty>No completed imports in this period.</Empty>}
            </Tile>

            <Tile title="Import failures" icon={<AlertTriangle size={15} />} note="by stage">
              {data.data.processing.failures.length
                ? <BarList rows={data.data.processing.failures.map((f) => ({ label: `${f.stage ?? "unknown"}: ${f.code ?? "error"}`, value: f.count }))} />
                : <Empty>{data.data.processing.recorded ? "No import failed in this period." : "Nothing recorded in this period."}</Empty>}
            </Tile>

            <Tile title="Data quality" icon={<Gauge size={15} />} note={data.data.average_quality == null ? undefined : `average ${data.data.average_quality}/100`}>
              {data.data.quality_bands.some((b) => b.datasets > 0)
                ? <BarList rows={data.data.quality_bands.map((b) => ({ label: `Score ${b.band}`, value: b.datasets }))} />
                : <Empty>No dataset has a quality score yet.</Empty>}
            </Tile>

            <Tile title="Datasets needing attention" icon={<AlertTriangle size={15} />} note="lowest quality scores">
              {data.data.weakest.length ? (
                <ul className="qc-admin-list">
                  {data.data.weakest.map((d) => (
                    <li key={d.dataset}>
                      <strong>{d.label}</strong>
                      <span className="qc-pill">{d.score ?? "—"}/100</span>
                      <span className="qc-muted">{d.top_issue ?? `${d.issues} note${d.issues === 1 ? "" : "s"}`}</span>
                    </li>
                  ))}
                </ul>
              ) : <Empty>No dataset has a quality score yet.</Empty>}
            </Tile>

            <Tile title="Agent and API calls" icon={<Plug size={15} />} note="per channel">
              {data.integrations.calls
                ? <BarList rows={data.integrations.channels.map((c) => ({ label: c.channel.toUpperCase(), value: c.calls }))} />
                : <Empty>No agent or API-key calls in this period.</Empty>}
            </Tile>

            <Tile title="Refused or failed actions per day" icon={<ShieldAlert size={15} />}>
              {data.security.denied + data.security.failures
                ? <TrendChart rows={trend(data.security.series, (r: { refused: number }) => r.refused)} height={180} />
                : <Empty>Nothing was refused in this period.</Empty>}
            </Tile>
          </section>

          <p className="qc-muted qc-admin-footnote">
            Figures are counted on the server from stored events ({formatValue(sum(data.usage.series, (r: { tokens: number }) => r.tokens))} model tokens,
            ${data.usage.cost_usd.toFixed(2)} model cost in this period). Updated {dateTime(data.generated_at)}.
          </p>
        </>
      )}
    </>
  );
}

/* ------------------------------------------------------------------ roles */

export type RoleMatrix = {
  roles: { id: string; label: string; description: string; rank: number; permissions: string[] }[];
  resources: { id: string; actions: { id: string; permission: string; description: string; role_only: boolean }[] }[];
  default_role: string;
  assignable_roles: string[];
  can_override: boolean;
};

const resourceName = (id: string) => id.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());

export function RolesTab() {
  const { data, error, loading, reload } = useApi<RoleMatrix>("/api/admin/roles");
  return (
    <>
      <LoadState loading={loading && !data} error={error} onRetry={reload} />
      {data && (
        <>
          <section className="qc-admin-roles" aria-label="Roles">
            {data.roles.map((role) => (
              <article key={role.id} className="qc-set-card">
                <h3 className="qc-set-card__title">
                  <span className={`qc-role-badge qc-role-badge--${role.id}`}>{role.label}</span>
                  {role.id === data.default_role && <span className="qc-pill">default for new accounts</span>}
                </h3>
                <p className="qc-muted">{role.description}</p>
                <p className="qc-muted">{role.permissions.length} permissions{data.assignable_roles.includes(role.id) ? "" : " · you can't assign this role"}</p>
              </article>
            ))}
          </section>

          <section className="qc-set-card qc-set-card--flush">
            <div className="qc-table-wrap">
              <table className="qc-keys qc-admin-table qc-admin-matrix">
                <caption className="qc-sr-only">What each role may do</caption>
                <thead>
                  <tr>
                    <th scope="col">Permission</th>
                    {data.roles.map((role) => <th key={role.id} scope="col" className="is-center">{role.label}</th>)}
                  </tr>
                </thead>
                <tbody>
                  {data.resources.map((resource) => (
                    <Fragment key={resource.id}>
                      <tr className="qc-admin-matrix__group"><th colSpan={data.roles.length + 1} scope="colgroup">{resourceName(resource.id)}</th></tr>
                      {resource.actions.map((action) => (
                        <tr key={action.permission}>
                          <th scope="row">
                            <span>{action.description}</span>
                            <code>{action.permission}</code>
                          </th>
                          {data.roles.map((role) => {
                            const allowed = role.permissions.includes(action.permission);
                            return (
                              <td key={role.id} className="is-center">
                                {allowed
                                  ? <Check size={15} className="qc-admin-matrix__yes" aria-label="Allowed" />
                                  : <Minus size={13} className="qc-admin-matrix__no" aria-label="Not allowed" />}
                              </td>
                            );
                          })}
                        </tr>
                      ))}
                    </Fragment>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
          <p className="qc-muted qc-admin-footnote">
            Each role includes everything the role to its left has. The server checks these on every request; this page only shows them.
            {data.can_override ? " As a manager you can also grant or deny single permissions for one person (People → Details)." : ""}
          </p>
        </>
      )}
    </>
  );
}

/* ------------------------------------------------------------------ audit */

export type AuditEvent = {
  id: string;
  at: string;
  actor: string | null;
  actor_role: string | null;
  action: string;
  category: string;
  resource_type: string | null;
  target: string | null;
  outcome: "success" | "failure" | "denied";
  ip: string | null;
  user_agent: string | null;
  auth: string | null;
  details: Record<string, unknown>;
};

type AuditPage = {
  events: AuditEvent[];
  total: number;
  page: number;
  page_size: number;
  pages: number;
  facets: { actions: string[]; categories: string[]; outcomes: string[] };
  can_export: boolean;
};

type SignInPage = {
  events: { id: string; at: string | null; action: string; email: string | null; actor: string | null; ip: string | null; details: Record<string, unknown> }[];
  total: number;
  page: number;
  pages: number;
  actions: string[];
};

export function describeDetails(details: Record<string, unknown>) {
  return Object.entries(details)
    .map(([key, value]) => `${key.replace(/_/g, " ")}: ${
      typeof value === "boolean" ? (value ? "yes" : "no") : Array.isArray(value) ? (value.length ? value.join(", ") : "none") : String(value)}`)
    .join(" · ");
}

function Pager({ page, pages, total, onPage }: { page: number; pages: number; total: number; onPage: (page: number) => void }) {
  return (
    <div className="qc-admin-pager">
      <span className="qc-muted">{formatValue(total)} event{total === 1 ? "" : "s"}</span>
      <button type="button" className="qc-ghost-button" disabled={page <= 1} onClick={() => onPage(page - 1)}>Previous</button>
      <span className="qc-muted">Page {page} of {pages}</span>
      <button type="button" className="qc-ghost-button" disabled={page >= pages} onClick={() => onPage(page + 1)}>Next</button>
    </div>
  );
}

type Filters = { q: string; category: string; outcome: string; action: string; date_from: string; date_to: string };
const NO_FILTERS: Filters = { q: "", category: "", outcome: "", action: "", date_from: "", date_to: "" };

function queryString(values: Record<string, string | number>) {
  const params = new URLSearchParams();
  Object.entries(values).forEach(([key, value]) => { if (value !== "" && value != null) params.set(key, String(value)); });
  return params.toString();
}

function AuditLog() {
  const [filters, setFilters] = useState<Filters>(NO_FILTERS);
  const [page, setPage] = useState(1);
  const query = queryString({ ...filters, page, page_size: 50 });
  const { data, error, loading, reload } = useApi<AuditPage>(`/api/admin/audit?${query}`);
  const set = (patch: Partial<Filters>) => { setFilters((current) => ({ ...current, ...patch })); setPage(1); };
  const filtered = Object.values(filters).some(Boolean);

  return (
    <>
      <div className="qc-admin-toolbar qc-admin-filters">
        <label className="qc-admin-search">
          <Search size={14} aria-hidden="true" />
          <input value={filters.q} onChange={(e) => set({ q: e.target.value })} placeholder="Search person, action or target" aria-label="Search the audit log" />
        </label>
        <select className="qc-select" value={filters.category} onChange={(e) => set({ category: e.target.value })} aria-label="Category">
          <option value="">All categories</option>
          {(data?.facets.categories ?? []).map((c) => <option key={c} value={c}>{resourceName(c)}</option>)}
        </select>
        <select className="qc-select" value={filters.action} onChange={(e) => set({ action: e.target.value })} aria-label="Action">
          <option value="">All actions</option>
          {(data?.facets.actions ?? []).map((a) => <option key={a} value={a}>{a}</option>)}
        </select>
        <select className="qc-select" value={filters.outcome} onChange={(e) => set({ outcome: e.target.value })} aria-label="Outcome">
          <option value="">Any outcome</option>
          {(data?.facets.outcomes ?? []).map((o) => <option key={o} value={o}>{resourceName(o)}</option>)}
        </select>
        <label className="qc-admin-date"><span>From</span><input type="date" className="qc-input" value={filters.date_from} max={filters.date_to || undefined} onChange={(e) => set({ date_from: e.target.value })} /></label>
        <label className="qc-admin-date"><span>To</span><input type="date" className="qc-input" value={filters.date_to} min={filters.date_from || undefined} onChange={(e) => set({ date_to: e.target.value })} /></label>
        {filtered && <button type="button" className="qc-ghost-button" onClick={() => { setFilters(NO_FILTERS); setPage(1); }}>Clear</button>}
        {data?.can_export && (
          <a className="qc-ghost-button qc-admin-toolbar__end" href={`/api/admin/audit/export?${queryString(filters)}`} download>
            <Download size={13} /> Export CSV
          </a>
        )}
      </div>

      <section className="qc-set-card qc-set-card--flush">
        <LoadState loading={loading && !data} error={error} onRetry={reload} />
        {data && data.events.length === 0 && (
          <p className="qc-muted qc-set-empty">{filtered ? "No events match these filters." : "Nothing has been recorded yet. Sign-ins, role changes, uploads and exports appear here."}</p>
        )}
        {data && data.events.length > 0 && (
          <div className="qc-table-wrap">
            <table className="qc-keys qc-admin-table qc-admin-audit">
              <thead>
                <tr><th>When</th><th>Who</th><th>Action</th><th>Target</th><th>Outcome</th><th>From</th></tr>
              </thead>
              <tbody>
                {data.events.map((event) => (
                  <tr key={event.id}>
                    <td title={new Date(event.at).toLocaleString()}>{relative(event.at)}</td>
                    <td>
                      <strong>{event.actor ?? "Unknown"}</strong>
                      {event.actor_role && <span className="qc-muted"> · {resourceName(event.actor_role)}</span>}
                    </td>
                    <td>
                      <code>{event.action}</code>
                      {Object.keys(event.details).length > 0 && <span className="qc-muted qc-admin-audit__details">{describeDetails(event.details)}</span>}
                    </td>
                    <td>{event.target ?? "—"}</td>
                    <td><span className={`qc-admin-outcome is-${event.outcome}`}>{resourceName(event.outcome)}</span></td>
                    <td className="qc-muted">{event.ip ?? "—"}{event.auth === "api_key" ? " · API key" : ""}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {data && data.total > 0 && <Pager page={data.page} pages={data.pages} total={data.total} onPage={setPage} />}
      </section>
    </>
  );
}

const SIGN_IN_ACTIONS: Record<string, string> = {
  "login.success": "Signed in",
  "login.mfa_success": "Signed in with a second step",
  "login.sso": "Signed in with single sign-on",
  "login.passkey": "Signed in with a passkey",
  "login.failed": "Failed sign-in",
  "login.lockout": "Locked out after repeated failures",
  "login.unverified": "Sign-in stopped: email not confirmed",
  "invite.create": "Invite created",
  "invite.accept": "Invite accepted",
  "invite.revoke": "Invite revoked",
  "signup": "Account created",
  "email.verified": "Email confirmed",
  "password.reset_requested": "Password reset requested",
  "password.reset": "Password reset by email",
  "password_link.create": "Password link created",
  "password_link.use": "Password set from an admin link",
  "user.role": "Role changed",
  "user.ban": "Account suspended",
  "user.unban": "Account reactivated",
  "user.sessions_revoked": "Signed out everywhere",
  "user.mfa_reset": "Two-step verification reset",
  "user.password_set": "Password added",
};

function SignInLog() {
  const [email, setEmail] = useState("");
  const [action, setAction] = useState("");
  const [page, setPage] = useState(1);
  const { data, error, loading, reload } = useApi<SignInPage>(`/api/admin/auth-events?${queryString({ email: email.trim(), action, page, page_size: 50 })}`);
  return (
    <>
      <div className="qc-admin-toolbar qc-admin-filters">
        <label className="qc-admin-search">
          <Search size={14} aria-hidden="true" />
          <input value={email} onChange={(e) => { setEmail(e.target.value); setPage(1); }} placeholder="Exact email address" aria-label="Filter by email address" />
        </label>
        <select className="qc-select" value={action} onChange={(e) => { setAction(e.target.value); setPage(1); }} aria-label="Event">
          <option value="">All events</option>
          <option value="login.">All sign-in events</option>
          {(data?.actions ?? []).map((a) => <option key={a} value={a}>{SIGN_IN_ACTIONS[a] ?? a}</option>)}
        </select>
      </div>
      <section className="qc-set-card qc-set-card--flush">
        <LoadState loading={loading && !data} error={error} onRetry={reload} />
        {data && data.events.length === 0 && <p className="qc-muted qc-set-empty">No sign-in activity matches.</p>}
        {data && data.events.length > 0 && (
          <div className="qc-table-wrap">
            <table className="qc-keys qc-admin-table qc-admin-audit">
              <thead><tr><th>When</th><th>Account</th><th>Event</th><th>By</th><th>From</th></tr></thead>
              <tbody>
                {data.events.map((event) => (
                  <tr key={event.id}>
                    <td title={event.at ? new Date(event.at).toLocaleString() : undefined}>{relative(event.at)}</td>
                    <td>{event.email ?? "—"}</td>
                    <td>
                      {SIGN_IN_ACTIONS[event.action] ?? event.action}
                      {Object.keys(event.details).length > 0 && <span className="qc-muted qc-admin-audit__details">{describeDetails(event.details)}</span>}
                    </td>
                    <td className="qc-muted">{event.actor ?? "—"}</td>
                    <td className="qc-muted">{event.ip ?? "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {data && data.total > 0 && <Pager page={data.page} pages={data.pages} total={data.total} onPage={setPage} />}
      </section>
    </>
  );
}

export function AuditTab() {
  const [view, setView] = useState<"audit" | "signins">("audit");
  return (
    <>
      <div className="qc-segmented qc-admin-subtabs" role="tablist" aria-label="Log">
        <button type="button" role="tab" aria-selected={view === "audit"} className={view === "audit" ? "is-active" : ""} onClick={() => setView("audit")}>Audit log</button>
        <button type="button" role="tab" aria-selected={view === "signins"} className={view === "signins" ? "is-active" : ""} onClick={() => setView("signins")}>Sign-in activity</button>
      </div>
      {view === "audit" ? <AuditLog /> : <SignInLog />}
    </>
  );
}
