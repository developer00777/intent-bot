"use client";

import { useEffect, useState } from "react";
import { AgentInterface, useNav } from "@openuidev/react-ui";
import {
  CalendarClock,
  ChevronDown,
  Database,
  Lightbulb,
  LogOut,
  Moon,
  Network,
  Orbit,
  Plug,
  Search,
  Settings,
  ShieldCheck,
  Sun,
  Table2,
  Workflow,
} from "lucide-react";

import { ZoomMeetingsDialog } from "@/components/zoom-meetings";
import { can, logout, ROLE_LABELS, roleLabel, type SessionUser } from "@/lib/api";
import { useLocalStorage } from "@/lib/use-browser";

/** Tool pages, each rendered by an <AgentInterface.Route> in cloud-chat.tsx.
 * "auto-insights", "monitors" and "geo" used to be sidebar items of their own;
 * they are now tabs of Insights, and their keys still open the matching tab. */
export const TOOL_ROUTES = {
  search: "search",
  explorer: "explorer",
  lab: "lab",
  insights: "insights",
  autoInsights: "auto-insights",
  monitors: "monitors",
  geo: "geo",
  catalog: "catalog",
  settings: "settings",
  admin: "admin",
  agents: "agents",
  integrations: "integrations",
  connections: "connections",
} as const;

/** The data itself: what exists (and uploading more), and its rows. */
const DATA_TOOLS = [
  { path: TOOL_ROUTES.catalog, label: "My datasets", adminLabel: "Data catalog", icon: <Database size={16} /> },
  { path: TOOL_ROUTES.explorer, label: "Data explorer", adminLabel: "Data explorer", icon: <Table2 size={16} /> },
];

/** What the data says. Insights holds Overview, Automated insights, KPI monitors and Maps as tabs. */
const ANALYTICS_TOOLS = [
  { path: TOOL_ROUTES.insights, label: "Insights", icon: <Lightbulb size={16} /> },
  { path: TOOL_ROUTES.lab, label: "Analytics lab", icon: <Orbit size={16} /> },
];

/** The permission each restricted page needs. The backend enforces the same
 * rules (a refused call answers 403); hiding a page here is only a convenience.
 * Every other page is part of the user workspace. */
export const ROUTE_PERMISSIONS: Partial<Record<string, string>> = {
  [TOOL_ROUTES.admin]: "users:read",
  [TOOL_ROUTES.connections]: "integrations:manage",
  [TOOL_ROUTES.agents]: "agents:read",
  [TOOL_ROUTES.integrations]: "integrations:read",
};

/** Running the workspace: people, usage, and how the agents are connected. */
const ADMIN_TOOLS: { path: string; label: string; icon: React.ReactNode }[] = [
  { path: TOOL_ROUTES.admin, label: "Admin console", icon: <ShieldCheck size={16} /> },
  { path: TOOL_ROUTES.connections, label: "Agent connections", icon: <Workflow size={16} /> },
  { path: TOOL_ROUTES.agents, label: "Agent map", icon: <Network size={16} /> },
  { path: TOOL_ROUTES.integrations, label: "Integrations", icon: <Plug size={16} /> },
];

/** Gear button that opens Settings (sidebar footer and mobile header). */
export function SettingsButton({ className = "qc-icon-button" }: { className?: string }) {
  const { navigate } = useNav();
  return (
    <button
      type="button"
      className={className}
      onClick={(event) => {
        event.stopPropagation();
        navigate(TOOL_ROUTES.settings);
      }}
      aria-label="Settings"
      title="Settings"
    >
      <Settings size={15} />
    </button>
  );
}

/**
 * A labelled sidebar group whose items can be folded away; the open/closed
 * state is remembered per browser. In the collapsed (icon-only) sidebar the
 * label is hidden and the items always show.
 */
function SideSection({ id, label, children }: { id: string; label: string; children: React.ReactNode }) {
  const [stored, setStored] = useLocalStorage(`queryable-side-${id}`);
  const open = stored !== "closed";
  return (
    <nav className="qc-side-section" aria-label={label} data-open={open}>
      <button
        type="button"
        className="qc-side-label qc-side-label--toggle"
        aria-expanded={open}
        onClick={(event) => {
          event.stopPropagation();
          setStored(open ? "closed" : "open");
        }}
      >
        {label}
        <ChevronDown size={12} aria-hidden="true" />
      </button>
      <div className="qc-side-section__items">{children}</div>
    </nav>
  );
}

function SearchShortcut() {
  const { navigate } = useNav();
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        navigate(TOOL_ROUTES.search);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [navigate]);
  return null;
}

/**
 * Team Zoom account (managers only): connect the Zoom account that hosts meetings booked from the
 * chat (backend/meeting_booking.py). Everyone else books a meeting only inside the chat, when they ask.
 */
function TeamZoomItem() {
  // Back from Zoom's consent page (/?zoom=connected|cancelled|invalid_state|error):
  // reopen Meetings with the result, then drop the parameter from the address.
  const [returned] = useState<string | null>(() =>
    typeof window === "undefined" ? null : new URLSearchParams(window.location.search).get("zoom"));
  const [open, setOpen] = useState(Boolean(returned));
  useEffect(() => {
    if (!returned) return;
    const url = new URL(window.location.href);
    url.searchParams.delete("zoom");
    window.history.replaceState(null, "", url.pathname + url.search + url.hash);
  }, [returned]);
  return (
    <>
      <AgentInterface.SidebarItem
        icon={<CalendarClock size={16} />}
        aria-label="Team Zoom account: connect the account that hosts meetings booked in the chat"
        onClick={(event) => {
          event.stopPropagation();
          setOpen(true);
        }}
      >
        Team Zoom account
      </AgentInterface.SidebarItem>
      {open && <ZoomMeetingsDialog result={returned} onClose={() => setOpen(false)} />}
    </>
  );
}

/**
 * Sidebar: brand header, New chat + Search, Data, Analytics,
 * Artifacts, the Admin section (administrators; managers see the console only), recent
 * conversations, and the signed-in user at the bottom.
 * Built from OpenUI's own sidebar parts, so collapse, mobile drawer and
 * tooltips keep working. Called as a function (not <AppSidebar/>) because
 * AgentInterface finds its slots by the type of its direct children.
 */
export function renderSidebar({
  user,
  mode,
  onToggleTheme,
}: {
  user: SessionUser | null;
  mode: "light" | "dark";
  onToggleTheme: () => void;
}) {
  return (
    <AgentInterface.Sidebar>
      <SearchShortcut />
      <div className="openui-agent-sidebar-actions">
        <AgentInterface.SidebarHeader />
        <div className="openui-agent-sidebar-primary-actions qc-side-primary">
          <AgentInterface.NewChatButton />
          <AgentInterface.SidebarItem
            icon={<Search size={16} />}
            path={TOOL_ROUTES.search}
            trailing={<kbd className="qc-kbd">Ctrl K</kbd>}
          >
            Search chats
          </AgentInterface.SidebarItem>
        </div>
      </div>

      <SideSection id="data" label="Data">
        {DATA_TOOLS.map((tool) => (
          <AgentInterface.SidebarItem key={tool.path} icon={tool.icon} path={tool.path}>
            {can(user, "projects:manage") ? tool.adminLabel : tool.label}
          </AgentInterface.SidebarItem>
        ))}
      </SideSection>

      <SideSection id="analytics" label="Analytics">
        {ANALYTICS_TOOLS.map((tool) => (
          <AgentInterface.SidebarItem key={tool.path} icon={tool.icon} path={tool.path}>
            {tool.label}
          </AgentInterface.SidebarItem>
        ))}
      </SideSection>

      {/* Saved charts, maps and queries from every answer (lib/artifact-storage.ts). */}
      <SideSection id="artifacts" label="Artifacts">
        <AgentInterface.ArtifactNav className="qc-side-artifacts" />
      </SideSection>

      {/* Users never see this section; admins and managers do. */}
      {user && ADMIN_TOOLS.some((tool) => can(user, ROUTE_PERMISSIONS[tool.path] ?? "system:manage")) && (
        <SideSection id="admin" label="Admin">
          {ADMIN_TOOLS.filter((tool) => can(user, ROUTE_PERMISSIONS[tool.path] ?? "system:manage")).map((tool) => (
            <AgentInterface.SidebarItem
              key={tool.path}
              icon={tool.icon}
              path={tool.path}
            >
              {tool.label}
            </AgentInterface.SidebarItem>
          ))}
          {user.role === "manager" && <TeamZoomItem />}
        </SideSection>
      )}

      <AgentInterface.SidebarContent className="qc-side-recents">
        <AgentInterface.ThreadList />
      </AgentInterface.SidebarContent>

      {user && (
        <div className="qc-side-user">
          <span className="qc-side-user__avatar" aria-hidden="true">
            {user.display_name.slice(0, 1).toUpperCase()}
          </span>
          <span className="qc-side-user__text">
            <strong title={user.email ?? user.display_name}>{user.display_name}</strong>
            {/* The role comes from the server (Better Auth); this badge only shows it. */}
            <span
              className={`qc-role-badge qc-role-badge--${ROLE_LABELS[user.role] ? user.role : "user"}`}
              title="Your role is set by an administrator"
            >
              {user.role_label ?? roleLabel(user.role)}
            </span>
          </span>
          <SettingsButton className="qc-side-user__action" />
          <button
            type="button"
            className="qc-side-user__action"
            onClick={(event) => {
              event.stopPropagation();
              onToggleTheme();
            }}
            aria-label={`Switch to ${mode === "dark" ? "light" : "dark"} mode`}
            title={`Switch to ${mode === "dark" ? "light" : "dark"} mode`}
          >
            {mode === "dark" ? <Sun size={15} /> : <Moon size={15} />}
          </button>
          <button
            type="button"
            className="qc-side-user__action"
            onClick={(event) => {
              event.stopPropagation();
              void logout();
            }}
            aria-label="Sign out"
            title="Sign out"
          >
            <LogOut size={15} />
          </button>
        </div>
      )}
    </AgentInterface.Sidebar>
  );
}
