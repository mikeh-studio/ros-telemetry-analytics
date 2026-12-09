import { useCallback, useEffect, useRef, useState } from "react";
import { saved, remember } from "./workbenchConfig";

export default function useWorkspaceView(offlineMode = false) {
  const explicitUrlView = useRef(
    Boolean(new URLSearchParams(window.location.search).get("view")),
  );
  const userSelectedView = useRef(false);
  const [activeView, setActiveView] = useState(() => {
    const view =
      new URLSearchParams(window.location.search).get("view") ||
      saved("workbench.view", "health");
    return ["health", "recordings", "localization"].includes(view)
      ? view
      : "health";
  });
  const selectView = useCallback((next) => {
    userSelectedView.current = true;
    setActiveView(next);
  }, []);
  useEffect(() => {
    if (
      offlineMode &&
      !explicitUrlView.current &&
      !userSelectedView.current
    ) {
      setActiveView((current) =>
        current === "health" ? "recordings" : current,
      );
    }
  }, [offlineMode]);
  useEffect(() => {
    remember("workbench.view", activeView);
    const url = new URL(window.location.href);
    url.searchParams.set("view", activeView);
    window.history.replaceState(null, "", url);
  }, [activeView]);
  return [activeView, selectView];
}
