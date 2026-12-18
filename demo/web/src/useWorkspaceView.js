import { useCallback, useEffect, useRef, useState } from "react";
import { saved, remember } from "./workbenchConfig";

const VALID_VIEWS = ["health", "recordings", "corpus", "compare", "localization"];

export default function useWorkspaceView(
  offlineMode = false,
  readinessLoaded = true,
) {
  const userSelectedView = useRef(false);
  const [activeView, setActiveView] = useState(() => {
    const params = new URLSearchParams(window.location.search);
    const hasRecordingDeepLink = Boolean(
      params.get("incident") || params.get("t"),
    );
    const view =
      params.get("view") ||
      (hasRecordingDeepLink ? "recordings" : saved("workbench.view", "health"));
    const resolved = VALID_VIEWS.includes(view) ? view : "health";
    return offlineMode && resolved === "health" ? "recordings" : resolved;
  });
  const selectView = useCallback(
    (next) => {
      userSelectedView.current = true;
      setActiveView(offlineMode && next === "health" ? "recordings" : next);
    },
    [offlineMode],
  );
  useEffect(() => {
    if (offlineMode && activeView === "health") {
      setActiveView("recordings");
    }
  }, [offlineMode, activeView]);
  useEffect(() => {
    if (!readinessLoaded && !userSelectedView.current) return;
    if (offlineMode && activeView === "health") return;
    remember("workbench.view", activeView);
    const url = new URL(window.location.href);
    url.searchParams.set("view", activeView);
    window.history.replaceState(null, "", url);
  }, [activeView, offlineMode, readinessLoaded]);
  return [activeView, selectView];
}
