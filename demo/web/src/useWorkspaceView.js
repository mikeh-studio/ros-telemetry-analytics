import { useCallback, useEffect, useEffectEvent, useState } from "react";
import { saved, remember } from "./workbenchConfig";

const ANALYSIS = ["health", "recordings", "localization"];
export const isWorkspace = (view) =>
  ["home", "catalog", "favorites", "camera", "missed"].includes(view) ||
  view.startsWith("collection/");

function locationView() {
  const view = new URLSearchParams(window.location.search).get("view");
  return view && (ANALYSIS.includes(view) || isWorkspace(view)) ? view : null;
}

export default function useWorkspaceView(
  offlineMode = false,
  readinessLoaded = true,
  publicHome = false,
  { datasetId, handoff, restoreAnalysis } = {},
) {
  // Capture the original preference before readiness and the catalog resolve.
  const [initial] = useState(() => {
    const savedView = saved("workbench.view", "health");
    return {
      explicit: locationView(),
      fallback: ANALYSIS.includes(savedView) ? savedView : "health",
    };
  });
  const [requested, setRequested] = useState(null);
  const selected =
    requested ?? initial.explicit ?? (publicHome ? "home" : initial.fallback);
  const activeView =
    offlineMode && selected === "health" ? "recordings" : selected;
  const selectView = useCallback(
    (next) => {
      if (
        next !== activeView &&
        (isWorkspace(next) || isWorkspace(activeView))
      ) {
        const url = new URL(window.location.href);
        url.searchParams.set("view", next);
        window.history.pushState(null, "", url);
      }
      setRequested(next);
    },
    [activeView],
  );
  const restoreEntry = useEffectEvent((state) => {
    const view = locationView();
    if (view && !isWorkspace(view) && state?.datasetId) {
      restoreAnalysis?.(state.datasetId, state.handoff);
    }
    setRequested(view);
  });
  useEffect(() => {
    const restore = (event) => restoreEntry(event.state);
    window.addEventListener("popstate", restore);
    return () => window.removeEventListener("popstate", restore);
  }, []);
  useEffect(() => {
    if (!readinessLoaded && !requested) return;
    if (!isWorkspace(activeView)) remember("workbench.view", activeView);
    const url = new URL(window.location.href);
    url.searchParams.set("view", activeView);
    // Store local dataset IDs on the history entry, outside shareable URLs.
    const context = isWorkspace(activeView) ? null : { datasetId, handoff };
    window.history.replaceState(context, "", url);
  }, [activeView, readinessLoaded, requested, datasetId, handoff]);
  return [activeView, selectView];
}
