import {
  HouseIcon,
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
          <svg
            className="brand-mark"
            viewBox="8 8 48 48"
            width="34"
            height="34"
            fill="none"
            aria-hidden="true"
            focusable="false"
          >
            <polygon points="32,12 50,22 32,32 14,22" fill="#F0F0F5" fillOpacity="0.14" />
            <polygon points="14,22 32,32 32,52 14,42" fill="#F0F0F5" fillOpacity="0.05" />
            <polygon points="50,22 32,32 32,52 50,42" fill="#F0F0F5" fillOpacity="0.09" />
            <polygon
              points="32,12 50,22 50,42 32,52 14,42 14,22"
              stroke="#F0F0F5"
              strokeOpacity="0.78"
              strokeWidth="2"
              strokeLinejoin="round"
            />
            <path
              d="M32 32V16"
              stroke="#F0F0F5"
              strokeWidth="2.8"
              strokeLinecap="round"
            />
            <path
              d="M32 32L46 40"
              stroke="#F0F0F5"
              strokeWidth="2.8"
              strokeLinecap="round"
            />
            <path
              d="M32 32L18 40"
              stroke="#F0F0F5"
              strokeWidth="2.4"
              strokeLinecap="round"
              strokeOpacity="0.72"
            />
            <circle
              cx="32"
              cy="32"
              r="3.4"
              fill="#F0F0F5"
              stroke="#000000"
              strokeWidth="1.2"
            />
            <circle cx="32" cy="14.5" r="5.5" fill="#F0F0F5" fillOpacity="0.2" />
            <circle
              cx="32"
              cy="14.5"
              r="3.1"
              fill="#F0F0F5"
              stroke="#000000"
              strokeWidth="1.2"
            />
          </svg>
          <h1>ROS Workbench</h1>
        </div>
        <div className="header-meta">
          {publicDemo ? (
            <span className="status-pill demo-badge">Read-only demo</span>
          ) : (
            offlineMode && (
              <span className="status-pill offline-badge">Offline mode</span>
            )
          )}
          <span className="workbench-subtitle">
            Robotics evidence & analysis
          </span>
        </div>
      </header>
      {dialog}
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
                !["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)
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
                          (event.key === "ArrowRight" ? 1 : tabs.length - 1)) %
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
