"use client";

import { Fragment, useEffect, useState, type FormEvent } from "react";
import {
  Activity,
  Ban,
  BarChart3,
  Boxes,
  CheckCircle2,
  ChevronDown,
  CircleDot,
  Coins,
  Copy,
  KeyRound,
  LayoutDashboard,
  Link2,
  ListChecks,
  LogOut,
  MailCheck,
  MessageSquare,
  MonitorSmartphone,
  RefreshCw,
  ScrollText,
  Search,
  ServerCog,
  ShieldCheck,
  SlidersHorizontal,
  ThumbsDown,
  ThumbsUp,
  UserPlus,
  Users,
  XCircle,
} from "lucide-react";

import { BarList, Donut, TrendChart } from "@/components/charts";
import {
  AnalyticsTab,
  AuditTab,
  describeDetails,
  Kpi,
  Notice,
  percent,
  relative,
  RolesTab,
  seconds,
  send,
  shortDay,
  type AuditEvent,
  type RoleMatrix,
} from "@/components/tools/admin-insights";
import { LoadState, ToolPage, useApi } from "@/components/tools/shared";
import { fetchAuthOptions, roleLabel, type AuthOptions } from "@/lib/api";
import { formatValue } from "@/lib/geo";
import { useCan } from "@/lib/session";

/* ------------------------------------------------------------------ types */

type Overview = {
  kpis: {
    users: number;
    disabled_users: number;
    admins: number;
    active_today: number;
    active_7d: number;
    questions_today: number;
    questions_14d: number;
    tokens_14d: number;
    cost_14d_usd: number;
    conversations: number;
    artifacts: number;
    satisfaction: number | null;
    ratings: number;
  };
  days: { day: string; messages: number; tokens: number; cost_usd: number; active_users: number }[];
  plans: { id: string; name: string; users: number }[];
  roles: Record<string, number>;
  top_users: { username: string; display_name: string; messages: number }[];
  artifact_types: Record<string, number>;
  system: {
    mongodb: boolean;
    openrouter_configured: boolean;
    default_model: string;
    jev_enabled: boolean;
    graphiti_enabled: boolean;
    langfuse_enabled: boolean;
    plan_limits_enforced: boolean;
    auth_provider?: string;
  };
  live: {
    requests: number;
    errors: number;
    fallbacks: number;
    latency_p50_s: number | null;
    latency_p95_s: number | null;
    total_tokens: number;
    total_cost_usd: number;
    by_route: Record<string, number>;
  };
};

type AdminUser = {
  username: string;
  display_name: string;
  role: string;
  role_label: string;
  plan: string;
  disabled: boolean;
  status: "active" | "suspended";
  email_verified: boolean;
  created_at: string | null;
  last_login: string | null;
  last_active: string | null;
  active_sessions: number | null;
  signed_in: boolean;
  messages_14d: number;
  conversations: number;
  artifacts: number;
  api_keys: number;
  passkeys?: number | null;
  perm_grants: string[];
  perm_denies: string[];
  /** May the signed-in administrator change this account? (The server checks again.) */
  manageable: boolean;
};

type Capabilities = {
  invite: boolean;
  update: boolean;
  suspend: boolean;
  reset: boolean;
  sessions: boolean;
  permissions: boolean;
  audit: boolean;
};

type UserList = {
  users: AdminUser[];
  plans: { id: string; name: string }[];
  roles: { id: string; label: string; description: string }[];
  /** Roles the signed-in administrator may hand out. */
  assignable_roles: string[];
  me: string;
  capabilities: Capabilities;
};

type Invite = {
  id: string;
  name: string;
  role: string;
  email?: string | null;
  created_by: string;
  created_at: string | null;
  expires_at: string | null;
  accepted_email: string | null;
  status: "pending" | "accepted" | "expired" | "revoked";
};

type Session = { id: string; created_at: string | null; expires_at: string | null; ip: string | null; user_agent: string | null };

type Feedback = {
  up: number;
  down: number;
  satisfaction: number | null;
  by_route: { route: string; up: number; down: number }[];
  reasons: Record<string, number>;
  recent_down: {
    at: string;
    username: string;
    question: string;
    reasons: string[];
    comment: string;
    route: string | null;
    query: unknown;
    trace_id: string | null;
  }[];
};

const TABS = [
  { id: "overview", label: "Overview", icon: <LayoutDashboard size={15} />, permission: "admin_analytics:read" },
  { id: "users", label: "People", icon: <Users size={15} />, permission: "users:read" },
  { id: "roles", label: "Roles", icon: <ListChecks size={15} />, permission: "roles:read" },
  { id: "analytics", label: "Analytics", icon: <BarChart3 size={15} />, permission: "admin_analytics:read" },
  { id: "feedback", label: "Feedback", icon: <ThumbsUp size={15} />, permission: "feedback:read" },
  { id: "audit", label: "Audit log", icon: <ScrollText size={15} />, permission: "audit_logs:read" },
  { id: "system", label: "System", icon: <ServerCog size={15} />, permission: "system:read" },
] as const;

type TabId = (typeof TABS)[number]["id"];

const ROUTES: Record<string, string> = {
  database_query: "Database questions",
  general_chat: "General questions",
  browser_task: "Browser tasks",
  blocked: "Blocked by guardrails",
  unknown: "Unknown",
};

const ARTIFACT_TYPES: Record<string, string> = {
  qc_visual_analysis: "Charts",
  qc_data_insights: "Insight cards",
  qc_geo_map: "Maps",
  qc_mongodb_query: "Queries",
};

/* --------------------------------------------------------------- overview */

function OverviewTab({ data }: { data: Overview }) {
  const k = data.kpis;
  const tiles = [
    { label: "People", value: formatValue(k.users), hint: `${k.admins} administrator${k.admins === 1 ? "" : "s"} · ${k.disabled_users} suspended`, icon: <Users size={16} /> },
    { label: "Active today", value: formatValue(k.active_today), hint: `${k.active_7d} in the last 7 days`, icon: <CircleDot size={16} />, tone: "success" },
    { label: "Questions today", value: formatValue(k.questions_today), hint: `${formatValue(k.questions_14d)} in 14 days`, icon: <MessageSquare size={16} /> },
    { label: "Satisfaction", value: percent(k.satisfaction), hint: `${k.ratings} rating${k.ratings === 1 ? "" : "s"}`, icon: <ThumbsUp size={16} />, tone: "warm" },
    { label: "Model cost", value: `$${k.cost_14d_usd.toFixed(2)}`, hint: `${formatValue(k.tokens_14d)} tokens · 14 days`, icon: <Coins size={16} /> },
    { label: "Artifacts saved", value: formatValue(k.artifacts), hint: `${formatValue(k.conversations)} conversations`, icon: <Boxes size={16} /> },
  ];
  const questions = data.days.map((d) => ({ label: shortDay(d.day), value: d.messages }));
  const active = data.days.map((d) => ({ label: shortDay(d.day), value: d.active_users }));
  const artifacts = Object.entries(data.artifact_types).map(([type, value]) => ({ label: ARTIFACT_TYPES[type] ?? type, value }));
  const plans = data.plans.filter((p) => p.users > 0).map((p) => ({ label: p.name, value: p.users }));

  return (
    <>
      <section className="qc-kpi-row qc-admin-kpis" aria-label="Workspace metrics">
        {tiles.map((tile) => <Kpi key={tile.label} {...tile} />)}
      </section>

      <section className="qc-panel-grid qc-admin-grid">
        <article className="qc-tile qc-tile--wide">
          <header className="qc-tile__head">
            <h2 className="qc-tile__title"><MessageSquare size={15} /> Questions per day</h2>
            <span className="qc-muted">last 14 days, all users</span>
          </header>
          <TrendChart rows={questions} />
        </article>
        <article className="qc-tile">
          <header className="qc-tile__head">
            <h2 className="qc-tile__title"><CircleDot size={15} /> Active users per day</h2>
          </header>
          <TrendChart rows={active} height={180} />
        </article>
        <article className="qc-tile">
          <header className="qc-tile__head">
            <h2 className="qc-tile__title"><Users size={15} /> Plan mix</h2>
          </header>
          {plans.length ? <Donut rows={plans} centerLabel="users" /> : <p className="qc-muted">No users yet.</p>}
        </article>
        <article className="qc-tile">
          <header className="qc-tile__head">
            <h2 className="qc-tile__title"><Activity size={15} /> Most active users</h2>
            <span className="qc-muted">questions · 14 days</span>
          </header>
          {data.top_users.length ? (
            <BarList rows={data.top_users.map((u) => ({ label: u.display_name, value: u.messages }))} max={6} />
          ) : (
            <p className="qc-muted">Nobody has asked anything in the last 14 days.</p>
          )}
        </article>
        <article className="qc-tile">
          <header className="qc-tile__head">
            <h2 className="qc-tile__title"><Boxes size={15} /> Artifacts by type</h2>
          </header>
          {artifacts.length ? <BarList rows={artifacts} /> : <p className="qc-muted">Artifacts appear here once people ask data questions.</p>}
        </article>
      </section>
    </>
  );
}

/* ------------------------------------------------------------------ users */

function LinkBox({ label, url, expires }: { label: string; url: string; expires?: string | null }) {
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(url);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      setCopied(false);
    }
  };
  return (
    <div className="qc-set-card qc-admin-link" role="status">
      <p><Link2 size={14} /> {label}</p>
      <div className="qc-admin-link__row">
        <input className="qc-input" readOnly value={url} onFocus={(e) => e.target.select()} aria-label={label} />
        <button type="button" className="qc-primary-button" onClick={() => void copy()}>
          <Copy size={14} /> {copied ? "Copied" : "Copy link"}
        </button>
      </div>
      <p className="qc-muted">
        Send it to the person directly (chat or in person). It works once{expires ? ` and expires ${new Date(expires).toLocaleString()}` : ""}.
        It is shown only now.
      </p>
    </div>
  );
}

function InviteForm({ roles, assignable, onCreated }: { roles: UserList["roles"]; assignable: string[]; onCreated: () => void }) {
  const offered = roles.filter((role) => assignable.includes(role.id));
  const [form, setForm] = useState({ name: "", email: "", role: assignable.includes("user") ? "user" : offered[0]?.id ?? "user" });
  const [state, setState] = useState({ error: "", ok: "" });
  const [link, setLink] = useState<{ url: string; expires_at: string; name: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const chosen = offered.find((role) => role.id === form.role);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    try {
      const body = await send("/api/admin/invites", "POST", { name: form.name, role: form.role, email: form.email.trim() || undefined });
      setLink({ url: body.url, expires_at: body.expires_at, name: body.name });
      setState({ error: "", ok: body.emailed ? `The invitation was emailed to ${body.email}.` : "" });
      setForm((f) => ({ name: "", email: "", role: f.role }));
      onCreated();
    } catch (err) {
      setState({ error: (err as Error).message, ok: "" });
    } finally {
      setBusy(false);
    }
  };

  return (
    <form className="qc-set-card qc-admin-add" onSubmit={submit}>
      <h3 className="qc-set-card__title"><UserPlus size={15} /> Invite a person</h3>
      <p className="qc-muted">
        They open the link and choose their own password. Add their email address to send the invitation to them and to make sure only that address can accept it.
      </p>
      <div className="qc-admin-add__grid">
        <label>
          <span>Name</span>
          <input className="qc-input" value={form.name} onChange={(e) => setForm((f) => ({ ...f, name: e.target.value }))} placeholder="Full name" required maxLength={80} autoComplete="off" />
        </label>
        <label>
          <span>Email <small className="qc-muted">optional</small></span>
          <input className="qc-input" type="email" value={form.email} onChange={(e) => setForm((f) => ({ ...f, email: e.target.value }))} placeholder="name@company.com" maxLength={254} autoComplete="off" />
        </label>
        <label>
          <span>Role</span>
          <select className="qc-select" value={form.role} onChange={(e) => setForm((f) => ({ ...f, role: e.target.value }))}>
            {offered.map((role) => <option key={role.id} value={role.id}>{role.label}</option>)}
          </select>
        </label>
        <div className="qc-admin-add__submit">
          <button className="qc-primary-button" type="submit" disabled={busy || !form.name.trim()}>
            <Link2 size={14} /> Create invite link
          </button>
        </div>
      </div>
      {chosen && <p className="qc-muted">{chosen.label}: {chosen.description}</p>}
      <Notice {...state} />
      {link && <LinkBox label={`Invite link for ${link.name}`} url={link.url} expires={link.expires_at} />}
    </form>
  );
}

function InvitesList({ canManage, nonce }: { canManage: boolean; nonce: number }) {
  const { data, error, loading, reload } = useApi<{ invites: Invite[] }>(`/api/admin/invites?n=${nonce}`);
  const [state, setState] = useState({ error: "", ok: "" });
  const open = (data?.invites ?? []).filter((invite) => invite.status === "pending");

  const revoke = async (invite: Invite) => {
    if (!window.confirm(`Revoke the invite for ${invite.name}? The link stops working.`)) return;
    try {
      await send(`/api/admin/invites/${invite.id}`, "DELETE");
      setState({ error: "", ok: `Invite for ${invite.name} revoked.` });
      reload();
    } catch (err) {
      setState({ error: (err as Error).message, ok: "" });
    }
  };

  if (loading && !data) return null;
  if (error) return <LoadState loading={false} error={error} onRetry={reload} />;
  if (!open.length) return state.ok ? <Notice {...state} /> : null;
  return (
    <section className="qc-set-card">
      <h3 className="qc-set-card__title"><Link2 size={15} /> Open invitations</h3>
      <Notice {...state} />
      <ul className="qc-admin-invites">
        {open.map((invite) => (
          <li key={invite.id}>
            <strong>{invite.name}</strong>
            <span className={`qc-role-badge qc-role-badge--${invite.role}`}>{roleLabel(invite.role)}</span>
            <span className="qc-muted">
              {invite.email ? `${invite.email} · ` : ""}expires {invite.expires_at ? new Date(invite.expires_at).toLocaleString() : "—"} · by {invite.created_by}
            </span>
            {canManage && (
              <button type="button" className="qc-ghost-button" onClick={() => void revoke(invite)}>
                <XCircle size={13} /> Revoke
              </button>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}

function deviceName(agent: string | null) {
  if (!agent) return "Unknown device";
  const browser = /Edg\//.test(agent) ? "Edge" : /Chrome\//.test(agent) ? "Chrome" : /Firefox\//.test(agent) ? "Firefox" : /Safari\//.test(agent) ? "Safari" : "Browser";
  const system = /Windows/.test(agent) ? "Windows" : /Android/.test(agent) ? "Android" : /iPhone|iPad/.test(agent) ? "iOS" : /Mac OS X/.test(agent) ? "macOS" : /Linux/.test(agent) ? "Linux" : "";
  return system ? `${browser} on ${system}` : browser;
}

/** Grant or deny single permissions for one person, on top of their role (managers only). */
function OverridesEditor({ user, onSaved }: { user: AdminUser; onSaved: () => void }) {
  const matrix = useApi<RoleMatrix>("/api/admin/roles");
  const [grants, setGrants] = useState<string[]>(user.perm_grants);
  const [denies, setDenies] = useState<string[]>(user.perm_denies);
  const [state, setState] = useState({ error: "", ok: "" });
  const [busy, setBusy] = useState(false);

  const fromRole = new Set(matrix.data?.roles.find((role) => role.id === user.role)?.permissions ?? []);
  const all = (matrix.data?.resources ?? []).flatMap((resource) => resource.actions);
  const grantable = all.filter((a) => !a.role_only && !fromRole.has(a.permission) && !grants.includes(a.permission));
  const deniable = all.filter((a) => (fromRole.has(a.permission) || grants.includes(a.permission)) && !denies.includes(a.permission));
  const changed = grants.join() !== user.perm_grants.join() || denies.join() !== user.perm_denies.join();
  const text = (permission: string) => all.find((a) => a.permission === permission)?.description ?? permission;

  const save = async () => {
    setBusy(true);
    try {
      await send(`/api/admin/users/${encodeURIComponent(user.username)}/permissions`, "PUT", { grants, denies });
      setState({ error: "", ok: "Saved. It applies from this person's next request." });
      onSaved();
    } catch (err) {
      setState({ error: (err as Error).message, ok: "" });
    } finally {
      setBusy(false);
    }
  };

  const chips = (values: string[], remove: (permission: string) => void, kind: "grant" | "deny") => (
    values.length === 0 ? <span className="qc-muted">None</span> : (
      <ul className="qc-admin-chips">
        {values.map((permission) => (
          <li key={permission} className={`is-${kind}`} title={permission}>
            {text(permission)}
            <button type="button" aria-label={`Remove ${permission}`} onClick={() => remove(permission)}><XCircle size={12} /></button>
          </li>
        ))}
      </ul>
    )
  );

  return (
    <div className="qc-admin-detail__block">
      <h4><SlidersHorizontal size={14} /> Permission overrides</h4>
      <p className="qc-muted">On top of the {user.role_label} role. A denied permission always wins. Managing roles and permissions can only come from the Manager role.</p>
      <LoadState loading={matrix.loading && !matrix.data} error={matrix.error} onRetry={matrix.reload} />
      {matrix.data && (
        <>
          <div className="qc-admin-override">
            <span>Also allowed</span>
            {chips(grants, (permission) => setGrants((list) => list.filter((item) => item !== permission)), "grant")}
            <select className="qc-select qc-select--compact" value="" aria-label="Allow another permission"
              onChange={(e) => { const value = e.target.value; if (value) setGrants((list) => [...list, value].sort()); }}>
              <option value="">Allow…</option>
              {grantable.map((a) => <option key={a.permission} value={a.permission}>{a.description}</option>)}
            </select>
          </div>
          <div className="qc-admin-override">
            <span>Not allowed</span>
            {chips(denies, (permission) => setDenies((list) => list.filter((item) => item !== permission)), "deny")}
            <select className="qc-select qc-select--compact" value="" aria-label="Deny another permission"
              onChange={(e) => { const value = e.target.value; if (value) setDenies((list) => [...list, value].sort()); }}>
              <option value="">Deny…</option>
              {deniable.map((a) => <option key={a.permission} value={a.permission}>{a.description}</option>)}
            </select>
          </div>
          <div className="qc-admin-override__actions">
            <button type="button" className="qc-primary-button" disabled={!changed || busy} onClick={() => void save()}>Save overrides</button>
            <Notice {...state} />
          </div>
        </>
      )}
    </div>
  );
}

function UserDetails({ user, capabilities, onChanged }: { user: AdminUser; capabilities: Capabilities; onChanged: () => void }) {
  const name = encodeURIComponent(user.username);
  const showSessions = capabilities.sessions && user.manageable;
  const sessions = useApi<{ sessions: Session[] }>(showSessions ? `/api/admin/users/${name}/sessions` : null);
  const activity = useApi<{ events: AuditEvent[] }>(capabilities.audit ? `/api/admin/users/${name}/activity?limit=15` : null);

  return (
    <div className="qc-admin-detail">
      <div className="qc-admin-detail__block">
        <h4><Users size={14} /> Account</h4>
        <dl className="qc-admin-facts">
          <div><dt>Email</dt><dd>{user.username}{user.email_verified ? " (confirmed)" : " (not confirmed)"}</dd></div>
          <div><dt>Joined</dt><dd>{relative(user.created_at)}</dd></div>
          <div><dt>Last sign-in</dt><dd>{relative(user.last_login)}</dd></div>
          <div><dt>Last active</dt><dd>{relative(user.last_active)}</dd></div>
          <div><dt>Conversations</dt><dd>{formatValue(user.conversations)}</dd></div>
          <div><dt>Artifacts</dt><dd>{formatValue(user.artifacts)}</dd></div>
          <div><dt>API keys</dt><dd>{formatValue(user.api_keys)}</dd></div>
          {Boolean(user.passkeys) && <div><dt>Passkeys</dt><dd>{user.passkeys}</dd></div>}
        </dl>
      </div>

      {showSessions && (
        <div className="qc-admin-detail__block">
          <h4><MonitorSmartphone size={14} /> Signed-in devices</h4>
          <LoadState loading={sessions.loading && !sessions.data} error={sessions.error} onRetry={sessions.reload} />
          {sessions.data && sessions.data.sessions.length === 0 && <p className="qc-muted">Not signed in anywhere.</p>}
          {sessions.data && sessions.data.sessions.length > 0 && (
            <ul className="qc-admin-list">
              {sessions.data.sessions.map((session) => (
                <li key={session.id}>
                  <strong>{deviceName(session.user_agent)}</strong>
                  <span className="qc-muted">{session.ip ?? "unknown address"} · signed in {relative(session.created_at)} · expires {session.expires_at ? new Date(session.expires_at).toLocaleString() : "—"}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {capabilities.audit && (
        <div className="qc-admin-detail__block">
          <h4><Activity size={14} /> Recent activity</h4>
          <LoadState loading={activity.loading && !activity.data} error={activity.error} onRetry={activity.reload} />
          {activity.data && activity.data.events.length === 0 && <p className="qc-muted">Nothing recorded for this person yet.</p>}
          {activity.data && activity.data.events.length > 0 && (
            <ol className="qc-admin-timeline">
              {activity.data.events.map((event) => (
                <li key={event.id}>
                  <span className="qc-admin-timeline__dot" aria-hidden="true" />
                  <div>
                    <p>
                      <b>{event.actor === user.username ? user.display_name : event.actor ?? "Unknown"}</b> <code>{event.action}</code>
                      {event.target && event.target !== event.actor ? <> on <b>{event.target}</b></> : null}
                      {event.outcome !== "success" && <span className={`qc-admin-outcome is-${event.outcome}`}>{event.outcome}</span>}
                    </p>
                    <span className="qc-muted">{relative(event.at)}{Object.keys(event.details).length ? ` · ${describeDetails(event.details)}` : ""}</span>
                  </div>
                </li>
              ))}
            </ol>
          )}
        </div>
      )}

      {capabilities.permissions && user.manageable && <OverridesEditor user={user} onSaved={onChanged} />}
    </div>
  );
}

function UsersTab() {
  const [q, setQ] = useState("");
  const [role, setRole] = useState("");
  const [status, setStatus] = useState("");
  const [adding, setAdding] = useState(false);
  const [openUser, setOpenUser] = useState<string | null>(null);
  const [state, setState] = useState({ error: "", ok: "" });
  const params = new URLSearchParams();
  if (q.trim()) params.set("q", q.trim());
  if (role) params.set("role", role);
  if (status) params.set("status", status);
  const query = params.toString();
  const { data, error, loading, reload } = useApi<UserList>(`/api/admin/users${query ? `?${query}` : ""}`);
  const [inviteNonce, setInviteNonce] = useState(0);
  const [resetLink, setResetLink] = useState<{ user: string; url: string; expires_at: string } | null>(null);
  const caps = data?.capabilities;

  const patch = async (user: AdminUser, change: Partial<AdminUser>, message: string) => {
    try {
      await send(`/api/admin/users/${encodeURIComponent(user.username)}`, "PATCH", change);
      setState({ error: "", ok: message });
    } catch (err) {
      setState({ error: (err as Error).message, ok: "" });
    } finally {
      reload(); // also after a refusal, so the row shows what is really stored
    }
  };

  const changeRole = (user: AdminUser, next: string) => {
    const order = data?.roles.map((r) => r.id) ?? [];
    const lower = order.indexOf(next) < order.indexOf(user.role);
    const question = `Change ${user.display_name} from ${user.role_label} to ${roleLabel(next)}?${lower ? " They lose access to what only the higher role allows." : ""}`;
    if (!window.confirm(question)) {
      reload();
      return;
    }
    void patch(user, { role: next }, `${user.display_name} is now ${roleLabel(next)}.`);
  };

  const toggleSuspended = (user: AdminUser) => {
    if (!user.disabled && !window.confirm(`Suspend ${user.username}? They are signed out at once, their API keys stop working, and they can't sign in until reactivated.`)) return;
    void patch(user, { disabled: !user.disabled }, user.disabled ? `${user.username} can sign in again.` : `${user.username} is suspended and signed out.`);
  };

  const act = async (run: () => Promise<string>) => {
    try {
      setState({ error: "", ok: await run() });
      reload();
    } catch (err) {
      setState({ error: (err as Error).message, ok: "" });
    }
  };

  const signOut = (user: AdminUser) => {
    if (!window.confirm(`Sign ${user.username} out of every device?`)) return;
    void act(async () => {
      await send(`/api/admin/users/${encodeURIComponent(user.username)}/sessions/revoke`, "POST");
      return `Signed ${user.username} out of every device.`;
    });
  };

  const makeResetLink = (user: AdminUser) => {
    if (!window.confirm(`Create a one-time password link for ${user.username}? Their API keys stop working now.`)) return;
    void act(async () => {
      const body = await send(`/api/admin/users/${encodeURIComponent(user.username)}/reset-link`, "POST");
      setResetLink({ user: user.display_name, url: body.url, expires_at: body.expires_at });
      return "";
    });
  };

  const whyLocked = (user: AdminUser, isMe: boolean) =>
    isMe ? "You can't change your own account here" : !user.manageable ? "Only a manager can change an admin's or a manager's account" : undefined;

  return (
    <>
      <div className="qc-admin-toolbar">
        <label className="qc-admin-search">
          <Search size={14} aria-hidden="true" />
          <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search name or email" aria-label="Search people" />
        </label>
        <select className="qc-select" value={role} onChange={(e) => setRole(e.target.value)} aria-label="Filter by role">
          <option value="">All roles</option>
          {(data?.roles ?? []).map((r) => <option key={r.id} value={r.id}>{r.label}</option>)}
        </select>
        <select className="qc-select" value={status} onChange={(e) => setStatus(e.target.value)} aria-label="Filter by status">
          <option value="">Any status</option>
          <option value="active">Active</option>
          <option value="suspended">Suspended</option>
        </select>
        {data && <span className="qc-muted">{data.users.length} {data.users.length === 1 ? "person" : "people"}</span>}
        {caps?.invite && (
          <button type="button" className="qc-primary-button" onClick={() => setAdding((v) => !v)} aria-expanded={adding}>
            <UserPlus size={14} /> Invite person
          </button>
        )}
      </div>

      {caps?.invite && adding && data && <InviteForm roles={data.roles} assignable={data.assignable_roles} onCreated={() => setInviteNonce((n) => n + 1)} />}
      <InvitesList canManage={Boolean(caps?.invite)} nonce={inviteNonce} />
      <Notice {...state} />
      {resetLink && <LinkBox label={`Password link for ${resetLink.user}`} url={resetLink.url} expires={resetLink.expires_at} />}

      <section className="qc-set-card qc-set-card--flush">
        <LoadState loading={loading && !data} error={error} onRetry={reload} />
        {data && data.users.length === 0 && (
          <p className="qc-muted qc-set-empty">{q || role || status ? "Nobody matches these filters." : "No accounts yet. Invite the first person."}</p>
        )}
        {data && caps && data.users.length > 0 && (
          <div className="qc-table-wrap">
            <table className="qc-keys qc-admin-table">
              <thead>
                <tr>
                  <th>Person</th>
                  <th>Role</th>
                  <th>Plan</th>
                  <th>Status</th>
                  <th className="is-num">Questions <small>14d</small></th>
                  <th>Last sign-in</th>
                  <th className="is-num">Devices</th>
                  <th aria-label="Actions" />
                </tr>
              </thead>
              <tbody>
                {data.users.map((user) => {
                  const isMe = user.username === data.me;
                  const locked = isMe || !user.manageable;
                  const expanded = openUser === user.username;
                  const privileged = user.role === "admin" || user.role === "manager";
                  return (
                    <Fragment key={user.username}>
                      <tr className={user.disabled ? "is-disabled" : ""}>
                        <td>
                          <span className="qc-admin-user">
                            <span className={`qc-admin-user__avatar ${privileged ? "is-admin" : ""}`} aria-hidden="true">
                              {user.display_name.slice(0, 1).toUpperCase()}
                              {user.signed_in && !user.disabled && <i className="qc-admin-user__online" title="Signed in" />}
                            </span>
                            <span className="qc-admin-user__text">
                              <strong>{user.display_name} {isMe && <span className="qc-pill qc-admin-you">You</span>}</strong>
                              <span>
                                {user.username}
                                {user.email_verified && <MailCheck size={12} className="qc-admin-verified" aria-label="Email confirmed" />}
                              </span>
                            </span>
                          </span>
                        </td>
                        <td>
                          {caps.update && !locked ? (
                            <select
                              className="qc-select qc-select--compact"
                              value={user.role}
                              onChange={(e) => changeRole(user, e.target.value)}
                              aria-label={`Role of ${user.username}`}
                            >
                              {data.roles.map((r) => (
                                <option key={r.id} value={r.id} disabled={!data.assignable_roles.includes(r.id) && r.id !== user.role}>{r.label}</option>
                              ))}
                            </select>
                          ) : (
                            <span className={`qc-role-badge qc-role-badge--${user.role}`} title={caps.update ? whyLocked(user, isMe) : undefined}>{user.role_label}</span>
                          )}
                        </td>
                        <td>
                          {caps.update && (isMe || user.manageable) ? (
                            <select
                              className="qc-select qc-select--compact"
                              value={user.plan}
                              onChange={(e) => void patch(user, { plan: e.target.value }, `${user.username} moved to the ${e.target.value} plan.`)}
                              aria-label={`Plan of ${user.username}`}
                            >
                              {data.plans.map((plan) => <option key={plan.id} value={plan.id}>{plan.name}</option>)}
                            </select>
                          ) : (data.plans.find((plan) => plan.id === user.plan)?.name ?? user.plan)}
                        </td>
                        <td>
                          <span className={`qc-admin-status ${user.disabled ? "is-off" : "is-on"}`}>
                            {user.disabled ? <XCircle size={12} /> : <CheckCircle2 size={12} />}
                            {user.disabled ? "Suspended" : "Active"}
                          </span>
                        </td>
                        <td className="is-num">{formatValue(user.messages_14d)}</td>
                        <td>{relative(user.last_login)}</td>
                        <td className="is-num">{user.active_sessions ?? "—"}</td>
                        <td>
                          <span className="qc-admin-actions">
                            {caps.reset && (
                              <button type="button" className="qc-icon-button" title={whyLocked(user, isMe) ?? "Create a password link"} aria-label={`Create a password link for ${user.username}`} disabled={locked} onClick={() => makeResetLink(user)}>
                                <KeyRound size={15} />
                              </button>
                            )}
                            {caps.sessions && (
                              <button type="button" className="qc-icon-button" title={whyLocked(user, isMe) ?? "Sign out everywhere"} aria-label={`Sign ${user.username} out everywhere`} disabled={locked} onClick={() => signOut(user)}>
                                <LogOut size={15} />
                              </button>
                            )}
                            {caps.suspend && (
                              <button
                                type="button"
                                className={`qc-icon-button ${user.disabled ? "" : "qc-icon-button--danger"}`}
                                title={whyLocked(user, isMe) ?? (user.disabled ? "Reactivate account" : "Suspend account")}
                                aria-label={`${user.disabled ? "Reactivate" : "Suspend"} ${user.username}`}
                                disabled={locked}
                                onClick={() => toggleSuspended(user)}
                              >
                                {user.disabled ? <CheckCircle2 size={15} /> : <Ban size={15} />}
                              </button>
                            )}
                            <button type="button" className={`qc-icon-button ${expanded ? "is-open" : ""}`} title="Details" aria-label={`Details of ${user.username}`} aria-expanded={expanded} onClick={() => setOpenUser(expanded ? null : user.username)}>
                              <ChevronDown size={15} />
                            </button>
                          </span>
                        </td>
                      </tr>
                      {expanded && (
                        <tr className="qc-admin-table__expand">
                          <td colSpan={8}><UserDetails user={user} capabilities={caps} onChanged={reload} /></td>
                        </tr>
                      )}
                    </Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </>
  );
}

/* --------------------------------------------------------------- feedback */

function FeedbackTab() {
  const { data, error, loading, reload } = useApi<Feedback>("/api/feedback/summary");
  return (
    <>
      <LoadState loading={loading && !data} error={error} onRetry={reload} />
      {data && (
        <>
          <section className="qc-kpi-row qc-admin-kpis">
            <Kpi label="Satisfaction" value={percent(data.satisfaction)} hint="thumbs up ÷ all ratings" icon={<ShieldCheck size={16} />} tone="warm" />
            <Kpi label="Thumbs up" value={formatValue(data.up)} hint="helpful answers" icon={<ThumbsUp size={16} />} tone="success" />
            <Kpi label="Thumbs down" value={formatValue(data.down)} hint="answers to review" icon={<ThumbsDown size={16} />} tone="danger" />
          </section>
          <section className="qc-panel-grid qc-admin-grid">
            <article className="qc-tile">
              <header className="qc-tile__head"><h2 className="qc-tile__title"><ThumbsDown size={15} /> Why answers missed</h2></header>
              {Object.keys(data.reasons).length ? (
                <BarList rows={Object.entries(data.reasons).map(([label, value]) => ({ label, value }))} />
              ) : (
                <p className="qc-muted">No thumbs-down reasons yet.</p>
              )}
            </article>
            <article className="qc-tile">
              <header className="qc-tile__head"><h2 className="qc-tile__title"><Activity size={15} /> Ratings by route</h2></header>
              {data.by_route.length ? (
                <ul className="qc-admin-routes">
                  {data.by_route.map((row) => {
                    const total = row.up + row.down || 1;
                    return (
                      <li key={row.route}>
                        <span>{ROUTES[row.route] ?? row.route}</span>
                        <span className="qc-admin-routes__bar" aria-hidden="true">
                          <i className="is-up" style={{ width: `${(row.up / total) * 100}%` }} />
                          <i className="is-down" style={{ width: `${(row.down / total) * 100}%` }} />
                        </span>
                        <span className="qc-muted">{row.up} 👍 · {row.down} 👎</span>
                      </li>
                    );
                  })}
                </ul>
              ) : (
                <p className="qc-muted">No ratings yet.</p>
              )}
            </article>
          </section>
          <section className="qc-set-card">
            <h3 className="qc-set-card__title">Recent thumbs-down</h3>
            {data.recent_down.length === 0 && <p className="qc-muted">Nothing to review. 🎉</p>}
            <ul className="qc-admin-feed">
              {data.recent_down.map((item) => (
                <li key={`${item.at}-${item.username}`}>
                  <header>
                    <strong>{item.question || "(no question)"}</strong>
                    <span className="qc-muted">@{item.username} · {relative(item.at)}{item.route ? ` · ${ROUTES[item.route] ?? item.route}` : ""}</span>
                  </header>
                  {(item.reasons.length > 0 || item.comment) && (
                    <p>
                      {item.reasons.map((reason) => <span key={reason} className="qc-pill qc-admin-reason">{reason.replace(/_/g, " ")}</span>)}
                      {item.comment && <q>{item.comment}</q>}
                    </p>
                  )}
                  {item.query != null && (
                    <details>
                      <summary>Query that ran{item.trace_id ? ` · trace ${item.trace_id.slice(0, 8)}` : ""}</summary>
                      <pre className="qc-code">{JSON.stringify(item.query, null, 2)}</pre>
                    </details>
                  )}
                </li>
              ))}
            </ul>
          </section>
        </>
      )}
    </>
  );
}

/* ----------------------------------------------------------------- system */

function SystemTab({ data }: { data: Overview }) {
  const s = data.system;
  // Sign-in settings come from the auth service itself (what the sign-in page is offered).
  const [auth, setAuth] = useState<AuthOptions | null | "down">(null);
  useEffect(() => {
    let live = true;
    fetchAuthOptions().then((options) => { if (live) setAuth(options); }).catch(() => { if (live) setAuth("down"); });
    return () => { live = false; };
  }, []);
  const authOk = auth !== null && auth !== "down";
  const sso = authOk ? auth.providers.map((p) => p.charAt(0).toUpperCase() + p.slice(1)).join(", ") : "";
  const checks: { label: string; ok: boolean; detail: string; optional?: boolean }[] = [
    { label: "MongoDB", ok: s.mongodb, detail: s.mongodb ? "Connected" : "Not reachable" },
    { label: "OpenRouter key", ok: s.openrouter_configured, detail: s.openrouter_configured ? `Default model ${s.default_model}` : "OPENROUTER_API_KEY is missing" },
    {
      label: "Sign-in service (Better Auth)",
      ok: authOk,
      detail: auth === null ? "Checking…" : auth === "down" ? "Not reachable: nobody can sign in" : "Reachable",
    },
    ...(authOk ? [
      { label: "Email verification", ok: auth.email_verification, detail: auth.email_verification ? "New addresses must be confirmed before the first password sign-in" : "Off (turn on with EMAIL_VERIFICATION and SMTP)", optional: true },
      { label: "Forgot password by email", ok: auth.password_reset, detail: auth.password_reset ? "People can reset their own password" : "Off: needs SMTP; administrators issue password links", optional: true },
      { label: "Single sign-on", ok: auth.providers.length > 0, detail: sso || "No provider configured (GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET)", optional: true },
      { label: "Self-service sign-up", ok: auth.self_signup, detail: auth.self_signup ? "Anyone can create an account (as User)" : "Invite links only", optional: true },
    ] : []),
    { label: "Jev routing", ok: s.jev_enabled, detail: s.jev_enabled ? "Enabled" : "LangChain classifier only", optional: true },
    { label: "Graphiti knowledge graph", ok: s.graphiti_enabled, detail: s.graphiti_enabled ? "Enabled" : "Off", optional: true },
    { label: "Langfuse tracing", ok: s.langfuse_enabled, detail: s.langfuse_enabled ? "Sending traces" : "Off", optional: true },
    { label: "Plan limits", ok: s.plan_limits_enforced, detail: s.plan_limits_enforced ? "Daily limits enforced" : "Unlimited for everyone", optional: true },
  ];
  const live = data.live;
  return (
    <>
      <section className="qc-kpi-row qc-admin-kpis">
        <Kpi label="Requests" value={formatValue(live.requests)} hint="since the server started" icon={<Activity size={16} />} />
        <Kpi label="Median latency" value={seconds(live.latency_p50_s)} hint={`p95 ${seconds(live.latency_p95_s)}`} icon={<RefreshCw size={16} />} />
        <Kpi
          label="Success rate"
          value={live.requests ? `${Math.round(((live.requests - live.errors) / live.requests) * 100)}%` : "—"}
          hint={`${live.errors} errors · ${live.fallbacks} fallbacks`}
          icon={<CheckCircle2 size={16} />}
          tone="success"
        />
        <Kpi label="Accounts" value={formatValue(data.kpis.users)} hint={`${data.kpis.disabled_users} suspended`} icon={<CircleDot size={16} />} />
      </section>
      <section className="qc-set-card">
        <h3 className="qc-set-card__title">Service health</h3>
        <ul className="qc-admin-checks">
          {checks.map((check) => (
            <li key={check.label} className={check.ok ? "is-ok" : check.optional ? "is-off" : "is-bad"}>
              {check.ok ? <CheckCircle2 size={16} /> : check.optional ? <CircleDot size={16} /> : <XCircle size={16} />}
              <strong>{check.label}</strong>
              <span>{check.detail}</span>
            </li>
          ))}
        </ul>
      </section>
      {Object.keys(live.by_route).length > 0 && (
        <section className="qc-tile">
          <h2 className="qc-tile__title">Recent questions by route</h2>
          <BarList rows={Object.entries(live.by_route).map(([route, value]) => ({ label: ROUTES[route] ?? route, value }))} />
        </section>
      )}
    </>
  );
}

/* ------------------------------------------------------------------- page */

export function AdminPage() {
  const can = useCan();
  const tabs = TABS.filter((item) => can(item.permission));
  const [chosen, setChosen] = useState<TabId>("overview");
  const tab = tabs.some((item) => item.id === chosen) ? chosen : tabs[0]?.id;
  const needsOverview = tab === "overview" || tab === "system";
  const overview = useApi<Overview>(needsOverview ? "/api/admin/overview" : null);
  const fullControl = can("users:update");

  return (
    <ToolPage
      icon={<ShieldCheck size={13} />}
      eyebrow="Admin console"
      title="Workspace administration"
      description={fullControl
        ? "People and roles, usage, answer quality, the audit log and service health for the whole workspace."
        : "Read-only view: people and roles, usage, answer quality and the audit log."}
      actions={needsOverview ? (
        <button type="button" className="qc-ghost-button" onClick={overview.reload}>
          <RefreshCw size={13} /> Refresh
        </button>
      ) : undefined}
    >
      <div className="qc-settings qc-admin">
        <nav className="qc-settings__tabs" aria-label="Admin sections" role="tablist">
          {tabs.map((item) => (
            <button
              key={item.id}
              type="button"
              role="tab"
              aria-selected={tab === item.id}
              className={tab === item.id ? "is-active" : ""}
              onClick={() => setChosen(item.id)}
            >
              {item.icon} {item.label}
            </button>
          ))}
        </nav>
        <div className="qc-settings__panel" role="tabpanel">
          {needsOverview && (
            <LoadState loading={overview.loading && !overview.data} error={overview.error} onRetry={overview.reload} />
          )}
          {tab === "overview" && overview.data && <OverviewTab data={overview.data} />}
          {tab === "system" && overview.data && <SystemTab data={overview.data} />}
          {tab === "users" && <UsersTab />}
          {tab === "roles" && <RolesTab />}
          {tab === "analytics" && <AnalyticsTab />}
          {tab === "feedback" && <FeedbackTab />}
          {tab === "audit" && <AuditTab />}
        </div>
      </div>
    </ToolPage>
  );
}
