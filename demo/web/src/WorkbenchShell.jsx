import {
  HouseIcon,
  LockSimpleIcon,
  PulseIcon,
  RecordIcon,
  NavigationArrowIcon,
} from "@phosphor-icons/react";

export default function WorkbenchShell({
  workspace,
  activeView,
  setActiveView,
  tabAvailability,
  offlineMode = false,
  publicDemo = false,
  hasLocalization = true,
  dialog,
  children,
}) {
  const hideHealth = offlineMode || publicDemo;
  const showLocalization = !(publicDemo && hasLocalization === false);
  const visibleTabs = [
    ...(!hideHealth ? [["health", "Telemetry", PulseIcon]] : []),
    ["recordings", "Recording", RecordIcon],
    ...(showLocalization
      ? [["localization", "Localization", NavigationArrowIcon]]
      : []),
  ];
  const analysis = (
    <main className="workbench-theme" hidden={Boolean(workspace)}>
      <header className="command-header">
        <div className="title-lockup">
          <button
            className="home-link"
            aria-label="Workspace home"
            title="Workspace home"
            onClick={() => setActiveView("home")}
          >
            <HouseIcon size={20} />
          </button>
          <img className="brand-mark" src="./favicon.svg" alt="" />
          <h1>ROS Workbench</h1>
        </div>
        <div
          className="workspace-tabs"
          role="tablist"
          aria-label="ROS Workbench views"
          style={{ "--workspace-columns": visibleTabs.length }}
        >
          {visibleTabs.map(([id, label, Icon], index) => (
            <button
              key={id}
              id={`view-${id}`}
              role="tab"
              aria-label={label}
              aria-describedby={`availability-${id}`}
              aria-selected={activeView === id}
              aria-controls={`panel-${id}`}
              tabIndex={activeView === id ? 0 : -1}
              onClick={() => setActiveView(id)}
              onKeyDown={(event) => {
                if (
                  !["ArrowLeft", "ArrowRight", "Home", "End"].includes(
                    event.key,
                  )
                )
                  return;
                event.preventDefault();
                const tabs = visibleTabs.map(([tabId]) => tabId);
                const next =
                  event.key === "Home"
                    ? tabs[0]
                    : event.key === "End"
                      ? tabs[tabs.length - 1]
                      : tabs[
                          (index +
                            (event.key === "ArrowRight"
                              ? 1
                              : tabs.length - 1)) %
                            tabs.length
                        ];
                setActiveView(next);
                document.getElementById(`view-${next}`)?.focus();
              }}
            >
              <span className="tab-label">
                <Icon
                  className="tab-icon"
                  size={20}
                  weight="regular"
                  aria-hidden="true"
                  focusable="false"
                />
                {label}
              </span>
              <span className="tab-availability" id={`availability-${id}`}>
                {tabAvailability(id)}
              </span>
            </button>
          ))}
        </div>

        <div className="header-meta">
          {publicDemo ? (
            <span className="demo-badge">
              <LockSimpleIcon size={15} /> Read-only demo
            </span>
          ) : (
            offlineMode && <span className="offline-badge">Offline mode</span>
          )}
        </div>
      </header>
      {dialog}
      {children}
    </main>
  );
  return (
    <>
      {workspace}
      {analysis}
    </>
  );
}
