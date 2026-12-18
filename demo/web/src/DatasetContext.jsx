import RecordingPicker from "./RecordingPicker";
import { useState } from "react";
import { ArrowRightIcon } from "@phosphor-icons/react";

const SUPPORTED_RECORDING_STATES = new Set([
  "ready",
  "limited",
  "stale",
  "not_analyzed",
]);

export const WORKSPACE_VIEWS = new Set(["corpus", "compare"]);

const VIEW_LABELS = {
  recordings: "Recording",
  corpus: "Corpus",
  compare: "Compare",
  localization: "Localization",
  health: "Telemetry",
};

export function capability(dataset, view) {
  return (
    dataset?.capabilities?.[view] ||
    (view === "health"
      ? dataset?.selectable
        ? "ready"
        : "unavailable"
      : "not_prepared")
  );
}

export function datasetSupportsView(dataset, view, offlineMode = false) {
  if (WORKSPACE_VIEWS.has(view)) return true;
  if (!dataset) return false;
  const state = capability(dataset, view);
  if (state === "loading") return true;
  if (view === "recordings") return SUPPORTED_RECORDING_STATES.has(state);
  if (view === "localization") return state === "ready";
  if (view === "health") return !offlineMode && state === "ready";
  return false;
}

export function bestSupportedView(
  dataset,
  offlineMode = false,
  excludeView = null,
) {
  const candidates = offlineMode
    ? ["recordings", "localization"]
    : ["recordings", "localization", "health"];
  return (
    candidates.find(
      (v) => v !== excludeView && datasetSupportsView(dataset, v, offlineMode),
    ) || null
  );
}

export function AnalysisUnavailable({
  dataset,
  view,
  onSwitchView,
  offlineMode = false,
}) {
  const status = capability(dataset, view);
  if (status === "loading")
    return (
      <p className="analysis-unavailable" role="status">
        Loading selected dataset…
      </p>
    );
  const explanations = {
    localization:
      "No localization evaluation is attached to this dataset. Compatible estimates, reference data and evaluation inputs are required.",
    recordings:
      dataset?.source === "user_upload"
        ? offlineMode
          ? "Your upload is available for offline analysis. Sensor evidence has not been prepared yet."
          : "Your upload is available for replay. Sensor evidence has not been prepared yet."
        : "Prepared sensor evidence is not available for this dataset.",
    health: "This dataset does not contain an available replayable recording.",
  };
  const alternativeView = onSwitchView
    ? bestSupportedView(dataset, offlineMode, view)
    : null;
  return (
    <section className="analysis-unavailable" role="status">
      <h2>
        {status === "stale"
          ? "Evidence needs refreshing"
          : "Analysis unavailable"}
      </h2>
      <p>{explanations[view]}</p>
      <p>
        Status: {status.replaceAll("_", " ")}.{" "}
        {alternativeView
          ? `${VIEW_LABELS[alternativeView]} is available for this dataset, or choose another dataset above.`
          : "Choose a compatible dataset above."}
      </p>
      {alternativeView && (
        <div className="analysis-unavailable-actions">
          <button
            type="button"
            className="analysis-switch-button"
            onClick={() => onSwitchView(alternativeView)}
          >
            Open {VIEW_LABELS[alternativeView]}
          </button>
        </div>
      )}
    </section>
  );
}
export default function DatasetContext({
  datasets,
  selected,
  onSelect,
  onRefresh,
  notice,
  action,
  readOnly = false,
}) {
  const [aboutOpen, setAboutOpen] = useState(false);
  const coverage = selected?.coverage || [];
  const signalTypes = [
    ...new Set(
      coverage
        .map(
          (c) =>
            ({
              image: "Camera images",
              images: "Camera images",
              tf: "Transforms",
              imu: "IMU",
              lidar: "Lidar",
              scan: "Laser scans",
              laser_scan: "Laser scans",
              command: "Commands",
              odometry: "Odometry",
            })[c.domain] || c.domain?.replaceAll("_", " "),
        )
        .filter((d) => d && d !== "unclassified"),
    ),
  ];
  return (
    <section className="dataset-context" aria-label="Shared dataset context">
      <div className="dataset-toolbar">
        <RecordingPicker
          datasets={datasets}
          selected={selected}
          onSelect={onSelect}
        />
        <button
          className="text-action recording-about"
          aria-expanded={aboutOpen}
          aria-controls="recording-details"
          onClick={() => setAboutOpen(!aboutOpen)}
        >
          About this recording <ArrowRightIcon size={18} aria-hidden="true" />
        </button>
        {action}
      </div>
      {notice && <p role="status">{notice}</p>}
      <div className="dataset-overview">
        <p className="dataset-purpose">
          {selected?.purpose ||
            selected?.description ||
            "Choose a dataset to inspect its available evidence."}
        </p>
        <div className="dataset-facts">
          {(selected?.source === "user_upload" ||
            selected?.source === "local_filesystem" ||
            selected?.source === "built_in") && (
            <span>
              {selected.source === "user_upload"
                ? "User upload"
                : selected.source === "local_filesystem"
                  ? "Local recording"
                  : "Controlled synthetic demo"}
            </span>
          )}
          <span>
            {Number.isFinite(selected?.mission_duration_ms)
              ? `${(selected.mission_duration_ms / 1000).toLocaleString(undefined, { maximumFractionDigits: 2 })} s`
              : "Duration not measured"}
          </span>
          {(coverage.length > 0 || selected?.topic_count != null) && (
            <span>{coverage.length || selected.topic_count} topics</span>
          )}
          {selected?.runs && (
            <span>
              {selected.runs.length} prepared run(s) · independent run clocks
            </span>
          )}
        </div>
      </div>
      {signalTypes.length > 0 && (
        <p className="dataset-signals">
          <span>Signals</span> {signalTypes.join(" · ")}
        </p>
      )}
      <div
        id="recording-details"
        className="recording-details"
        hidden={!aboutOpen}
      >
        <h2>About this recording</h2>
        <p>
          {(selected?.source === "user_upload"
            ? "User upload"
            : selected?.source === "local_filesystem"
              ? "Local recording"
              : selected?.role || selected?.source || "Unknown origin"
          ).replaceAll("_", " ")}
          {selected?.size_bytes != null &&
            ` · ${(selected.size_bytes / 1048576).toFixed(1)} MB`}
        </p>
        {selected?.purpose && selected?.description !== selected.purpose && (
          <p>{selected?.description}</p>
        )}
        <p>
          {selected?.interpretation ||
            (selected?.source === "user_upload"
              ? "User-provided recording. Scene, origin and license have not been supplied."
              : selected?.source === "local_filesystem"
                ? "Local recording mounted for offline analysis."
                : "Availability and source checks do not establish that the robot is healthy.")}
        </p>
        <p>
          Format: {selected?.file_format || "unknown"} · License:{" "}
          {selected?.license || "not recorded"}
        </p>
        {selected?.source_url && /^https?:\/\//.test(selected.source_url) && (
          <p>
            <a href={selected.source_url} target="_blank" rel="noreferrer">
              Original dataset source
            </a>
          </p>
        )}
        <p>
          Evidence:{" "}
          {selected?.integrity?.replaceAll("_", " ") || "not verified"} ·
          Prepared: {selected?.created_at || "not recorded"}
        </p>
        {coverage.length > 0 && (
          <ul>
            {coverage.map((c, i) => (
              <li key={i}>
                {c.topic} ·{" "}
                {c.message_type || c.msgtype || c.domain || "sensor stream"} ·{" "}
                {c.analysis_status || c.status || "coverage unknown"}
              </li>
            ))}
          </ul>
        )}
        {selected?.recordings && (
          <p>Prepared files: {selected.recordings.join(" · ")}</p>
        )}
        {!!selected?.reference_topics?.length && (
          <p>Reference topics: {selected.reference_topics.join(", ")}</p>
        )}
        {!readOnly && (
          <button
            className="text-action"
            onClick={onRefresh}
            aria-label="Refresh dataset catalog"
          >
            Refresh catalog
          </button>
        )}
      </div>
    </section>
  );
}
