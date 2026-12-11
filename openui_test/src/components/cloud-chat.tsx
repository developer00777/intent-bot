"use client";

import dynamic from "next/dynamic";
import { useEffect, useMemo, useState } from "react";
import { BarChart3, Database, FileBarChart, Globe, Globe2, LogOut, Moon, Sun } from "lucide-react";
import {
  AgentInterface,
  agUIAdapter,
  fetchLLM,
  identityMessageFormat,
  restStorage,
  useNav,
  useSystemThemeMode,
  type ModelOption,
  type PromptTemplate,
} from "@openuidev/react-ui";
import type { ArtifactCategory } from "@openuidev/react-headless";
import { openuiChatLibrary } from "@openuidev/react-ui/genui-lib";

import { dataInsightsRenderer, geoMapRenderer, opportunitiesRenderer, visualAnalysisRenderer } from "@/components/analysis-renderers";
import { reportRenderer } from "@/components/report-artifact";
import { webResearchRenderer } from "@/components/research-card";
import { QueryableAssistantMessage } from "@/components/assistant-message";
import { renderSidebar, SettingsButton, TOOL_ROUTES } from "@/components/app-sidebar";
import { artifactRenderers as queryRenderers } from "@/components/query-inspector";
import { ChatFileDrop, Restricted } from "@/components/admin-only";
import { Backdrop } from "@/components/backdrop";
import { VoiceDock } from "@/components/voice-dock";
import { useLocalStorage } from "@/lib/use-browser";
import { authFetch, can, fetchCurrentUser, logout, type SessionUser } from "@/lib/api";
import { identify, track, trackPage } from "@/lib/analytics";
import { SessionProvider } from "@/lib/session";
import { artifactStorage } from "@/lib/artifact-storage";
import { queryableDarkTheme, queryableLightTheme } from "@/lib/theme";
import { LIST_EVENT } from "@/lib/project";
import { BRAND_LOGOS, PROMPT_TEMPLATES, STARTERS } from "@/lib/starters";

// Each tool page is its own download, fetched when it is first opened, so the
// chat appears without waiting for the lab, admin console, maps and the rest.
const pageLoading = () => <div className="qc-page-loading" role="status">Loading…</div>;
const InsightsHub = dynamic(() => import("@/components/tools/insights-hub").then((m) => m.InsightsHub), { ssr: false, loading: pageLoading });
const AdminPage = dynamic(() => import("@/components/tools/admin-page").then((m) => m.AdminPage), { ssr: false, loading: pageLoading });
const AgentMapPage = dynamic(() => import("@/components/tools/agent-map-page").then((m) => m.AgentMapPage), { ssr: false, loading: pageLoading });
const IntegrationsPage = dynamic(() => import("@/components/tools/integrations-page").then((m) => m.IntegrationsPage), { ssr: false, loading: pageLoading });
const AgentConnectionsPage = dynamic(() => import("@/components/tools/agent-connections-page").then((m) => m.AgentConnectionsPage), { ssr: false, loading: pageLoading });
const AnalyticsLabPage = dynamic(() => import("@/components/tools/analytics-lab-page").then((m) => m.AnalyticsLabPage), { ssr: false, loading: pageLoading });
const CatalogPage = dynamic(() => import("@/components/tools/catalog-page").then((m) => m.CatalogPage), { ssr: false, loading: pageLoading });
const DataExplorerPage = dynamic(() => import("@/components/tools/data-explorer-page").then((m) => m.DataExplorerPage), { ssr: false, loading: pageLoading });
const SearchPage = dynamic(() => import("@/components/tools/search-page").then((m) => m.SearchPage), { ssr: false, loading: pageLoading });
const SettingsPage = dynamic(() => import("@/components/tools/settings-page").then((m) => m.SettingsPage), { ssr: false, loading: pageLoading });

const MODEL_STORAGE_KEY = "queryable-chat-model";

// Captured once at mount by ChatProvider, so it must be a stable module constant.
const artifactRenderers = [reportRenderer, ...queryRenderers, geoMapRenderer, visualAnalysisRenderer, dataInsightsRenderer, opportunitiesRenderer, webResearchRenderer];
// Sidebar "Artifacts" library: each category is one nav item and one section
// of the per-conversation workspace rail. Types match the renderers above and
// backend/artifacts.py TOOL_TYPES.
const artifactCategories: ArtifactCategory[] = [
  { name: "Reports", filter: { type: ["qc_report"] }, icon: <FileBarChart size={16} /> },
  { name: "Charts & insights", filter: { type: ["qc_visual_analysis", "qc_data_insights"] }, icon: <BarChart3 size={16} /> },
  { name: "Maps", filter: { type: ["qc_geo_map"] }, icon: <Globe2 size={16} /> },
  { name: "Web research", filter: { type: ["qc_web_research"] }, icon: <Globe size={16} /> },
  { name: "Queries", filter: { type: ["qc_mongodb_query"] }, icon: <Database size={16} /> },
];
const labels = { defaultCategory: "Artifacts", workspaceToggle: "Artifacts in this chat" };
// Answers with a thumbs up / down bar (see assistant-message.tsx).
const components = { AssistantMessage: QueryableAssistantMessage };

const PROVIDER_GROUPS: Record<string, string> = {
  google: "Google",
  openai: "OpenAI",
  anthropic: "Anthropic",
};

function toModelOptions(ids: string[]): ModelOption[] {
  return ids.map((id) => {
    const [provider, name] = id.split("/");
    const group = PROVIDER_GROUPS[provider] ?? provider;
    const logo =
      provider in PROVIDER_GROUPS
        ? {
            light: <img src={`/logos/${provider}-light.svg`} alt="" />,
            dark: <img src={`/logos/${provider}-dark.svg`} alt="" />,
          }
        : undefined;
    return { id, name: name ?? id, group, logo };
  });
}

/** Sends one analytics event per page change (pages are not in the URL). */
function NavTracker() {
  const { path } = useNav();
  useEffect(() => {
    trackPage(path);
  }, [path]);
  return null;
}

/**
 * fetch for the chat stream that also reports, without reading the question
 * or the answer: a question was sent, how long the answer took, or that it failed.
 */
const chatFetch: typeof fetch = async (input, init) => {
  const started = performance.now();
  track("chatbot_question_sent", { source: "chat" });
  let response: Response;
  try {
    response = await authFetch(input, init);
  } catch (failure) {
    track("chatbot_error", { error_kind: "network" });
    throw failure;
  }
  if (!response.ok || !response.body) {
    track("chatbot_error", { error_kind: "http", status: response.status });
    return response;
  }
  let failed = false;
  const decoder = new TextDecoder();
  const watched = response.body.pipeThrough(new TransformStream<Uint8Array, Uint8Array>({
    transform(chunk, controller) {
      if (!failed && decoder.decode(chunk, { stream: true }).includes("RUN_ERROR")) failed = true;
      controller.enqueue(chunk);
    },
    flush() {
      const duration_ms = Math.round(performance.now() - started);
      if (failed) track("chatbot_error", { error_kind: "run_error", duration_ms });
      else track("chatbot_response_received", { duration_ms });
    },
  }));
  return new Response(watched, { status: response.status, statusText: response.statusText, headers: response.headers });
};

/**
 * The one Queryable Chatbot interface: OpenUI's AgentInterface inside the
 * Queryable shell. Messages go to FastAPI (/api/chat, AG-UI stream), threads
 * are stored per user in MongoDB (/api/threads), and assistant messages are
 * OpenUI Lang rendered with the official openuiChatLibrary.
 */
export default function CloudChat() {
  const systemMode = useSystemThemeMode();
  const [savedTheme, setSavedTheme] = useLocalStorage("queryable-chat-theme");
  const mode = savedTheme === "dark" || savedTheme === "light" ? savedTheme : systemMode;

  const [user, setUser] = useState<SessionUser | null>(null);
  const [models, setModels] = useState<ModelOption[]>([]);
  const [defaultModel, setDefaultModel] = useState<string>("");
  const [savedModel, setSavedModel] = useLocalStorage(MODEL_STORAGE_KEY);
  const modelIds = models.map((model) => model.id);
  const selectedModel = savedModel && modelIds.includes(savedModel) ? savedModel : defaultModel;

  useEffect(() => {
    let cancelled = false;
    (async () => {
      const current = await fetchCurrentUser();
      if (!current) {
        window.location.assign("/login?expired=1");
        return;
      }
      if (cancelled) return;
      setUser(current);
      void identify(current.username, String(current.role));

      const response = await authFetch("/api/models");
      if (!response.ok || cancelled) return;
      const data = (await response.json()) as { default: string; models: string[] };
      setModels(toModelOptions(data.models));
      setDefaultModel(data.default);
    })();

    // Re-check the session when the tab regains focus (idle expiry, logout elsewhere).
    const onFocus = () => {
      void fetchCurrentUser().then((current) => {
        if (!current) window.location.assign("/login?expired=1");
      });
    };
    window.addEventListener("focus", onFocus);
    return () => {
      cancelled = true;
      window.removeEventListener("focus", onFocus);
    };
  }, []);

  // Welcome-screen questions built from the columns of the datasets this user
  // can read. A fresh workspace shows nothing under the chat box; the
  // suggestions fill in as soon as a datacard is uploaded (the upload fires
  // LIST_EVENT) and disappear again if every dataset is removed.
  const [templates, setTemplates] = useState<PromptTemplate[]>(PROMPT_TEMPLATES);
  const [starters, setStarters] = useState(STARTERS);
  useEffect(() => {
    if (!user) return;
    let cancelled = false;
    const refresh = async () => {
      const response = await authFetch("/api/suggestions");
      if (!response.ok || cancelled) return;
      const data = (await response.json()) as { groups: { dataset: string; label: string; questions: string[] }[] };
      if (cancelled) return;
      if (!data.groups.length) {
        setStarters(STARTERS);
        setTemplates(PROMPT_TEMPLATES);
        return;
      }
      setStarters(data.groups.slice(0, 4).map((group) => {
        const q = group.questions[1] ?? group.questions[0];
        return { displayText: q, prompt: q, icon: <BarChart3 size={14} /> };
      }));
      setTemplates(data.groups.slice(0, 6).map((group) => ({
        displayText: group.label,
        prompt: "",
        icon: <Database size={16} />,
        completions: group.questions.map((q) => ({ displayText: q, prompt: q, icon: <></> })),
      })));
    };
    const onChange = () => void refresh();
    void refresh();
    window.addEventListener(LIST_EVENT, onChange);
    return () => {
      cancelled = true;
      window.removeEventListener(LIST_EVENT, onChange);
    };
  }, [user]);

  const chooseModel = (model: string) => setSavedModel(model);

  const llm = useMemo(
    () =>
      fetchLLM({
        url: "/api/chat",
        streamAdapter: agUIAdapter(),
        messageFormat: identityMessageFormat,
        fetch: chatFetch,
        // No project on the chat: answers read every active dataset the
        // user may use (the backend applies projects' on/off and access).
        body: selectedModel ? { model: selectedModel } : {},
      }),
    [selectedModel],
  );

  const storage = useMemo(
    () => ({ ...restStorage({ baseUrl: "/api/threads", fetch: authFetch }), artifact: artifactStorage() }),
    [],
  );

  const logoPath = mode === "dark" ? BRAND_LOGOS.DARK : BRAND_LOGOS.LIGHT;

  const nextMode = mode === "dark" ? "light" : "dark";
  const themeToggle = (
    <button
      className="qc-icon-button"
      type="button"
      aria-label={`Switch to ${nextMode} mode`}
      title={`Switch to ${nextMode} mode`}
      onClick={() => setSavedTheme(nextMode)}
    >
      {mode === "dark" ? <Sun size={17} /> : <Moon size={17} />}
    </button>
  );

  const userMenu = user ? (
    <div className="qc-user">
      <span className="qc-user__avatar" aria-hidden="true">
        {user.display_name.slice(0, 1).toUpperCase()}
      </span>
      <span className="qc-user__name">{user.display_name}</span>
      <button type="button" className="qc-user__logout" onClick={() => void logout()} aria-label="Sign out" title="Sign out">
        <LogOut size={15} />
      </button>
    </div>
  ) : null;

  // Desktop shows the user in the sidebar footer; mobile keeps it in the header.
  const headerTools = <div className="qc-header-tools">{themeToggle}</div>;
  const mobileTools = (
    <div className="qc-header-tools">
      {themeToggle}
      <SettingsButton />
      {userMenu}
    </div>
  );

  return (
    <SessionProvider value={user}>
    <div className="qc-app" data-theme={mode}>
      <Backdrop />
      <div className="qc-interface">
        <AgentInterface
          storage={storage}
          llm={llm}
          componentLibrary={openuiChatLibrary}
          components={components}
          artifactRenderers={artifactRenderers}
          artifactCategories={artifactCategories}
          labels={labels}
          logoUrl={logoPath}
          agentName="Queryable Chatbot"
          theme={{ mode, darkTheme: queryableDarkTheme, lightTheme: queryableLightTheme }}
          starters={starters}
          scrollVariant="always"
        >
          {renderSidebar({ user, mode, onToggleTheme: () => setSavedTheme(nextMode) })}

          <AgentInterface.Route path={TOOL_ROUTES.search}>
            <SearchPage />
          </AgentInterface.Route>
          <AgentInterface.Route path={TOOL_ROUTES.explorer}>
            <DataExplorerPage username={user?.username ?? ""} />
          </AgentInterface.Route>
          <AgentInterface.Route path={TOOL_ROUTES.lab}>
            <AnalyticsLabPage />
          </AgentInterface.Route>
          <AgentInterface.Route path={TOOL_ROUTES.insights}>
            <InsightsHub />
          </AgentInterface.Route>
          {/* Former sidebar pages: their keys still open the matching Insights tab. */}
          <AgentInterface.Route path={TOOL_ROUTES.autoInsights}>
            <InsightsHub initialTab="automated" />
          </AgentInterface.Route>
          <AgentInterface.Route path={TOOL_ROUTES.monitors}>
            <InsightsHub initialTab="monitors" />
          </AgentInterface.Route>
          <AgentInterface.Route path={TOOL_ROUTES.geo}>
            <InsightsHub initialTab="maps" />
          </AgentInterface.Route>
          <AgentInterface.Route path={TOOL_ROUTES.catalog}>
            <CatalogPage isAdmin={can(user, "projects:manage")} />
          </AgentInterface.Route>
          <AgentInterface.Route path={TOOL_ROUTES.agents}>
            <Restricted user={user} permission="agents:read"><AgentMapPage /></Restricted>
          </AgentInterface.Route>
          <AgentInterface.Route path={TOOL_ROUTES.connections}>
            <Restricted user={user} permission="integrations:manage"><AgentConnectionsPage /></Restricted>
          </AgentInterface.Route>
          <AgentInterface.Route path={TOOL_ROUTES.integrations}>
            <Restricted user={user} permission="integrations:read"><IntegrationsPage /></Restricted>
          </AgentInterface.Route>
          <AgentInterface.Route path={TOOL_ROUTES.admin}>
            <Restricted user={user} permission="users:read"><AdminPage /></Restricted>
          </AgentInterface.Route>
          <AgentInterface.Route path={TOOL_ROUTES.settings}>
            <SettingsPage
              theme={savedTheme === "dark" || savedTheme === "light" ? savedTheme : "system"}
              onTheme={setSavedTheme}
              models={models.map(({ id, name, group }) => ({ id, name, group: group ?? "" }))}
              model={selectedModel}
              onModel={chooseModel}
              onUserChange={(patch) => setUser((current) => (current ? { ...current, ...patch } : current))}
            />
          </AgentInterface.Route>

          <AgentInterface.MobileHeader
            agentName="Queryable Chatbot"
            actions={
              <>
                {mobileTools}
              </>
            }
          />

          <AgentInterface.ThreadHeader className="qc-thread-header">
            {headerTools}
          </AgentInterface.ThreadHeader>

          <AgentInterface.Welcome
            title={user ? `Good to see you, ${user.display_name.split(" ")[0]}` : "Queryable Chatbot"}
            description="Ask about any dataset you can use. Every internal number comes from your data and can be traced to its source; web research is shown separately with citations."
            promptTemplates={templates}
          />

          <NavTracker />
          <VoiceDock />
          <ChatFileDrop enabled={can(user, "datasets:create")} />
        </AgentInterface>
      </div>
    </div>
    </SessionProvider>
  );
}
