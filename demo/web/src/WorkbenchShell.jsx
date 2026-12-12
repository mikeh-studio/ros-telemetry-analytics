import {
  PulseIcon,
  RecordIcon,
  NavigationArrowIcon,
} from "@phosphor-icons/react";

export default function WorkbenchShell({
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
  return (
    <main className="workbench-theme">
      <header className="command-header">
        <div className="title-lockup">
          <svg
            className="brand-mark"
            viewBox="8 8 48 48"
            width="34"
            height="34"
            fill="none"
            aria-hidden="true"
            focusable="false"
          >
            <polygon points="32,12 50,22 32,32 14,22" fill="#17222A" />
            <polygon points="14,22 32,32 32,52 14,42" fill="#0F161C" />
            <polygon points="50,22 32,32 32,52 50,42" fill="#131C23" />
            <polygon
              points="32,12 50,22 50,42 32,52 14,42 14,22"
              stroke="#3B505C"
              strokeWidth="2"
              strokeLinejoin="round"
            />
            <path
              d="M32 32V16"
              stroke="#63C4BD"
              strokeWidth="2.8"
              strokeLinecap="round"
            />
            <path
              d="M32 32L46 40"
              stroke="#63C4BD"
              strokeWidth="2.8"
              strokeLinecap="round"
            />
            <path
              d="M32 32L18 40"
              stroke="#63C4BD"
              strokeWidth="2.4"
              strokeLinecap="round"
              strokeOpacity="0.65"
            />
            <circle
              cx="32"
              cy="32"
              r="3.4"
              fill="#E8F1F5"
              stroke="#090C0F"
              strokeWidth="1.2"
            />
            <circle cx="32" cy="14.5" r="5.5" fill="#D59644" fillOpacity="0.22" />
            <circle
              cx="32"
              cy="14.5"
              r="3.1"
              fill="#D59644"
              stroke="#090C0F"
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
}
