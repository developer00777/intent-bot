"use client";

import { useState } from "react";
import { Bell, Globe2, Lightbulb, Sparkles } from "lucide-react";

import { AutoInsightsPage } from "@/components/tools/auto-insights-page";
import { GeoExplorerPage } from "@/components/tools/geo-explorer-page";
import { MonitorsPage } from "@/components/tools/monitors-page";
import { InsightsPage } from "@/components/tools/project-dashboard";
import { trackPage } from "@/lib/analytics";
import { useLocalStorage } from "@/lib/use-browser";

/**
 * Insights: one sidebar destination for the four "what does my data say"
 * pages, which used to be four separate sidebar items. Each tab is the same
 * page as before (same API calls and permissions); only the navigation moved.
 */

export type InsightsTab = "overview" | "automated" | "monitors" | "maps";

const TABS: { id: InsightsTab; label: string; icon: React.ReactNode }[] = [
  { id: "overview", label: "Overview", icon: <Lightbulb size={15} /> },
  { id: "automated", label: "Automated insights", icon: <Sparkles size={15} /> },
  { id: "monitors", label: "KPI monitors", icon: <Bell size={15} /> },
  { id: "maps", label: "Maps", icon: <Globe2 size={15} /> },
];

export function InsightsHub({ initialTab }: { initialTab?: InsightsTab }) {
  const [saved, setSaved] = useLocalStorage("queryable-insights-tab");
  const [chosen, setChosen] = useState<InsightsTab | null>(initialTab ?? null);
  const tab = chosen ?? (TABS.some((item) => item.id === saved) ? (saved as InsightsTab) : "overview");
  const choose = (next: InsightsTab) => {
    setChosen(next);
    setSaved(next);
    trackPage("insights", next);
  };
  return (
    <div className="qc-hub">
      <div className="qc-hub__tabs" role="tablist" aria-label="Insights sections">
        {TABS.map((item) => (
          <button key={item.id} type="button" role="tab" id={`insights-tab-${item.id}`}
                  aria-selected={tab === item.id} aria-controls="insights-panel"
                  tabIndex={tab === item.id ? 0 : -1}
                  onClick={() => choose(item.id)}
                  onKeyDown={(event) => {
                    if (event.key !== "ArrowRight" && event.key !== "ArrowLeft") return;
                    const index = TABS.findIndex((t) => t.id === tab);
                    const next = TABS[(index + (event.key === "ArrowRight" ? 1 : TABS.length - 1)) % TABS.length];
                    choose(next.id);
                    document.getElementById(`insights-tab-${next.id}`)?.focus();
                  }}>
            {item.icon} {item.label}
          </button>
        ))}
      </div>
      <div className="qc-hub__panel" role="tabpanel" id="insights-panel" aria-labelledby={`insights-tab-${tab}`}>
        {tab === "overview" && <InsightsPage />}
        {tab === "automated" && <AutoInsightsPage />}
        {tab === "monitors" && <MonitorsPage />}
        {tab === "maps" && <GeoExplorerPage />}
      </div>
    </div>
  );
}
