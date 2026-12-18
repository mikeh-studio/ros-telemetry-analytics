import { useEffect, useMemo, useState } from "react";
import {
  ArrowSquareOutIcon,
  FunnelIcon,
  MagnifyingGlassIcon,
  XIcon,
} from "@phosphor-icons/react";
import "./CorpusSearch.css";

const METRIC_OPS = [
  { value: "lt", label: "<" },
  { value: "le", label: "<=" },
  { value: "gt", label: ">" },
  { value: "ge", label: ">=" },
];

function formatDuration(seconds) {
  if (!Number.isFinite(seconds)) return "—";
  if (seconds < 60) return `${seconds.toFixed(1)} s`;
  const mins = Math.floor(seconds / 60);
  const rem = seconds - mins * 60;
  return `${mins}m ${rem.toFixed(1)}s`;
}

function formatWindow(startS, endS) {
  const hasStart = Number.isFinite(startS);
  const hasEnd = Number.isFinite(endS);
  if (hasStart && hasEnd) {
    return `${startS.toFixed(2)}s – ${endS.toFixed(2)}s`;
  }
  if (hasStart) return `${startS.toFixed(2)}s`;
  if (hasEnd) return `${endS.toFixed(2)}s`;
  return "—";
}

function formatMetricValue(value, unit) {
  if (!Number.isFinite(value)) return "—";
  const formatted =
    Math.abs(value) >= 100 ? value.toFixed(1) : value.toFixed(3);
  return unit ? `${formatted} ${unit}` : formatted;
}

function formatErrorDetail(detail, fallback) {
  if (typeof detail === "string" && detail.trim()) return detail;
  if (Array.isArray(detail) && detail.length > 0) {
    const messages = detail
      .map((item) => {
        if (typeof item === "string") return item;
        if (item && typeof item === "object") {
          return item.msg || JSON.stringify(item);
        }
        return String(item);
      })
      .filter(Boolean);
    if (messages.length > 0) return messages.join("; ");
  }
  if (detail && typeof detail === "object") {
    return detail.msg || JSON.stringify(detail);
  }
  return fallback;
}

function severityTone(severity) {
  const normalized = String(severity || "").toLowerCase();
  if (normalized === "error") return "bad";
  if (normalized === "warn") return "warn";
  return "";
}

export default function CorpusSearch({
  apiUrl,
  active = false,
  onOpenRecording,
}) {
  const [queryText, setQueryText] = useState("");
  const [debouncedQueryText, setDebouncedQueryText] = useState("");
  const [topic, setTopic] = useState("");
  const [eventType, setEventType] = useState("");
  const [severity, setSeverity] = useState("");
  const [metric, setMetric] = useState("");
  const [metricOp, setMetricOp] = useState("gt");
  const [thresholdInput, setThresholdInput] = useState("");
  const [debouncedThreshold, setDebouncedThreshold] = useState("");

  const [payload, setPayload] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    const timer = window.setTimeout(
      () => setDebouncedQueryText(queryText.trim()),
      180,
    );
    return () => window.clearTimeout(timer);
  }, [queryText]);

  useEffect(() => {
    const timer = window.setTimeout(
      () => setDebouncedThreshold(thresholdInput.trim()),
      180,
    );
    return () => window.clearTimeout(timer);
  }, [thresholdInput]);

  const parsedThreshold = useMemo(() => {
    if (!debouncedThreshold) return null;
    const num = Number(debouncedThreshold);
    return Number.isFinite(num) ? num : null;
  }, [debouncedThreshold]);

  const metricFilterIncomplete =
    (Boolean(metric) && parsedThreshold === null) ||
    (!metric && Boolean(thresholdInput.trim()));

  const hasActiveFilters = Boolean(
    queryText.trim() ||
      topic ||
      eventType ||
      severity ||
      metric ||
      thresholdInput.trim(),
  );

  const searchQueryString = useMemo(() => {
    const params = new URLSearchParams();
    if (debouncedQueryText) params.set("q", debouncedQueryText);
    if (topic) params.set("topic", topic);
    if (eventType) params.set("event_type", eventType);
    if (severity) params.set("severity", severity);
    if (metric && parsedThreshold !== null) {
      params.set("metric", metric);
      params.set("op", metricOp);
      params.set("threshold", String(parsedThreshold));
    }
    params.set("limit", "50");
    return params.toString();
  }, [
    debouncedQueryText,
    topic,
    eventType,
    severity,
    metric,
    metricOp,
    parsedThreshold,
  ]);

  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    setLoading(true);
    setError("");

    fetch(`${apiUrl}/api/investigations/search?${searchQueryString}`, {
      signal: controller.signal,
    })
      .then(async (response) => {
        const body = await response.json().catch(() => ({}));
        if (!response.ok) {
          throw new Error(
            formatErrorDetail(
              body.detail,
              `Corpus search failed (HTTP ${response.status})`,
            ),
          );
        }
        return body;
      })
      .then((result) => {
        if (!controller.signal.aborted) {
          setPayload(result);
          setLoading(false);
        }
      })
      .catch((reason) => {
        if (controller.signal.aborted) return;
        setError(reason.message || "Could not query recording corpus.");
        setLoading(false);
      });

    return () => controller.abort();
  }, [active, apiUrl, searchQueryString]);

  const handleClearFilters = () => {
    setQueryText("");
    setDebouncedQueryText("");
    setTopic("");
    setEventType("");
    setSeverity("");
    setMetric("");
    setMetricOp("gt");
    setThresholdInput("");
    setDebouncedThreshold("");
  };

  const handleSubmit = (event) => {
    event.preventDefault();
    setDebouncedQueryText(queryText.trim());
    setDebouncedThreshold(thresholdInput.trim());
  };

  const summary = payload?.summary || null;
  const recordings = payload?.recordings || [];
  const incidents = payload?.incidents || [];
  const availableTopics = summary?.available_topics || [];
  const availableEventTypes = summary?.available_event_types || [];
  const availableMetrics = summary?.available_metrics || [];
  const topEventTypes = summary?.top_event_types || [];

  return (
    <section
      className="corpus-search"
      aria-label="Cross-recording corpus search"
    >
      <div className="corpus-heading">
        <div>
          <h2>Corpus Search</h2>
          <p className="corpus-subtitle">
            Search incidents, warning types, topics, and domain metric
            thresholds across all prepared recordings.
          </p>
        </div>
      </div>

      {summary && (
        <section
          className="corpus-rollup"
          aria-label="Corpus summary rollup"
        >
          <div className="corpus-stats-grid">
            <div className="corpus-stat-tile">
              <span>Indexed recordings</span>
              <strong>{summary.recording_count}</strong>
            </div>
            <div className="corpus-stat-tile">
              <span>Total duration</span>
              <strong>{formatDuration(summary.total_duration_s)}</strong>
            </div>
            <div className="corpus-stat-tile">
              <span>Total incidents</span>
              <strong>{summary.total_incidents}</strong>
            </div>
            <div className="corpus-stat-tile">
              <span>Matching results</span>
              <strong>
                {summary.matching_recording_count} rec ·{" "}
                {summary.matching_incident_count} inc
              </strong>
            </div>
          </div>

          {topEventTypes.length > 0 && (
            <div
              className="corpus-warning-chips"
              role="group"
              aria-label="Top warning types"
            >
              <span className="corpus-chips-label">Top warning types</span>
              <div className="corpus-chip-list">
                {topEventTypes.map((item) => {
                  const pressed = eventType === item.event_type;
                  return (
                    <button
                      key={item.event_type}
                      type="button"
                      className="corpus-warning-chip"
                      aria-pressed={pressed}
                      onClick={() =>
                        setEventType((current) =>
                          current === item.event_type ? "" : item.event_type,
                        )
                      }
                    >
                      <code>{item.event_type}</code>
                      <span>{item.count}</span>
                    </button>
                  );
                })}
              </div>
            </div>
          )}
        </section>
      )}

      <form
        className="corpus-filters-card"
        onSubmit={handleSubmit}
        aria-label="Corpus search filters"
      >
        <div className="corpus-filter-row">
          <label className="corpus-field corpus-search-field">
            <span>Search</span>
            <div className="corpus-search-input-wrap">
              <MagnifyingGlassIcon
                size={16}
                className="corpus-search-icon"
                aria-hidden="true"
                focusable="false"
              />
              <input
                type="search"
                aria-label="Search corpus"
                placeholder="Search incidents, topics, warnings, or recordings…"
                maxLength={256}
                value={queryText}
                onChange={(event) => setQueryText(event.target.value)}
              />
            </div>
          </label>

          <label className="corpus-field">
            <span>Topic</span>
            <select
              aria-label="Filter by topic"
              value={topic}
              onChange={(event) => setTopic(event.target.value)}
            >
              <option value="">All topics</option>
              {availableTopics.map((item) => (
                <option key={item} value={item}>
                  {item}
                </option>
              ))}
            </select>
          </label>

          <label className="corpus-field">
            <span>Warning type</span>
            <select
              aria-label="Filter by warning type"
              value={eventType}
              onChange={(event) => setEventType(event.target.value)}
            >
              <option value="">All warning types</option>
              {availableEventTypes.map((item) => (
                <option key={item} value={item}>
                  {item}
                </option>
              ))}
            </select>
          </label>

          <label className="corpus-field">
            <span>Severity</span>
            <select
              aria-label="Filter by severity"
              value={severity}
              onChange={(event) => setSeverity(event.target.value)}
            >
              <option value="">All severities</option>
              <option value="error">Error</option>
              <option value="warn">Warn</option>
              <option value="info">Info</option>
            </select>
          </label>
        </div>

        <div className="corpus-metric-row">
          <div className="corpus-metric-label-tag">
            <FunnelIcon size={15} aria-hidden="true" focusable="false" />
            <span>Metric threshold</span>
          </div>

          <label className="corpus-field">
            <span>Metric</span>
            <select
              aria-label="Metric name"
              value={metric}
              onChange={(event) => setMetric(event.target.value)}
            >
              <option value="">Any metric</option>
              {availableMetrics.map((item) => (
                <option key={item} value={item}>
                  {item}
                </option>
              ))}
            </select>
          </label>

          <label className="corpus-field corpus-op-field">
            <span>Operator</span>
            <select
              aria-label="Metric operator"
              value={metricOp}
              onChange={(event) => setMetricOp(event.target.value)}
            >
              {METRIC_OPS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>

          <label className="corpus-field corpus-threshold-field">
            <span>Threshold</span>
            <input
              type="number"
              step="any"
              aria-label="Metric threshold"
              placeholder="e.g. 50"
              value={thresholdInput}
              onChange={(event) => setThresholdInput(event.target.value)}
            />
          </label>

          <div className="corpus-filter-actions">
            <button
              type="button"
              className="corpus-clear-btn"
              onClick={handleClearFilters}
              disabled={!hasActiveFilters}
            >
              <XIcon size={14} aria-hidden="true" focusable="false" />
              Clear filters
            </button>
          </div>
        </div>

        {metricFilterIncomplete && (
          <p className="corpus-filter-hint" role="status">
            Select both a metric and a numeric threshold to apply the metric
            filter.
          </p>
        )}
      </form>

      {error && (
        <div className="corpus-error" role="alert">
          <p>{error}</p>
        </div>
      )}

      {loading && !payload && (
        <p className="corpus-loading" role="status">
          Indexing and searching prepared recordings…
        </p>
      )}

      {payload && !error && (
        <div className="corpus-results">
          <section
            className="corpus-section"
            aria-labelledby="corpus-recordings-heading"
          >
            <div className="corpus-section-head">
              <h3 id="corpus-recordings-heading">Matching Recordings</h3>
              <span className="corpus-section-meta">
                {loading
                  ? "Updating…"
                  : `${recordings.length} of ${summary?.recording_count ?? recordings.length}`}
              </span>
            </div>

            {recordings.length === 0 ? (
              <div className="corpus-empty" role="status">
                <p>
                  {summary?.recording_count === 0
                    ? "No prepared recordings are indexed yet."
                    : "No recordings match the active filters."}
                </p>
                {hasActiveFilters && (
                  <button
                    type="button"
                    className="corpus-clear-btn"
                    onClick={handleClearFilters}
                  >
                    Clear filters
                  </button>
                )}
              </div>
            ) : (
              <div className="corpus-recordings-grid">
                {recordings.map((rec) => (
                  <article
                    key={`${rec.dataset_id}:${rec.analysis_id}`}
                    className="corpus-recording-card"
                  >
                    <div className="corpus-recording-head">
                      <div>
                        <h4>{rec.name || rec.dataset_id}</h4>
                        <span className="corpus-recording-id">
                          {rec.dataset_id}
                        </span>
                      </div>
                      {rec.status === "limited" && (
                        <span className="status-pill warn">Limited</span>
                      )}
                    </div>

                    <div className="corpus-recording-meta">
                      <span>Duration: {formatDuration(rec.duration_s)}</span>
                      <span>
                        Incidents:{" "}
                        <strong>
                          {rec.matching_incident_count} /{" "}
                          {rec.total_incident_count}
                        </strong>
                      </span>
                      <span>
                        Messages: {(rec.message_count ?? 0).toLocaleString()}
                      </span>
                    </div>

                    {rec.matched_metrics && rec.matched_metrics.length > 0 && (
                      <div
                        className="corpus-matched-metrics"
                        aria-label="Matched metrics"
                      >
                        {rec.matched_metrics.map((m, idx) => (
                          <span
                            key={`${m.domain}:${m.topic}:${m.metric}:${idx}`}
                            className="corpus-metric-pill"
                          >
                            <code>{m.metric}</code> ={" "}
                            <strong>
                              {formatMetricValue(m.value, m.unit)}
                            </strong>
                            {m.topic ? ` (${m.topic})` : ""}
                          </span>
                        ))}
                      </div>
                    )}

                    <div className="corpus-recording-actions">
                      <button
                        type="button"
                        className="corpus-open-btn"
                        onClick={() =>
                          onOpenRecording?.({
                            datasetId: rec.dataset_id,
                            analysisId: rec.analysis_id,
                          })
                        }
                      >
                        Open recording
                        <ArrowSquareOutIcon
                          size={14}
                          aria-hidden="true"
                          focusable="false"
                        />
                      </button>
                    </div>
                  </article>
                ))}
              </div>
            )}
          </section>

          <section
            className="corpus-section"
            aria-labelledby="corpus-incidents-heading"
          >
            <div className="corpus-section-head">
              <h3 id="corpus-incidents-heading">Ranked Matching Incidents</h3>
              <span className="corpus-section-meta">
                Showing {incidents.length} of{" "}
                {summary?.matching_incident_count ?? incidents.length}
              </span>
            </div>

            {incidents.length === 0 ? (
              <div className="corpus-empty" role="status">
                <p>No incidents match the current filters.</p>
                {hasActiveFilters && (
                  <button
                    type="button"
                    className="corpus-clear-btn"
                    onClick={handleClearFilters}
                  >
                    Clear filters
                  </button>
                )}
              </div>
            ) : (
              <div className="corpus-table-wrap">
                <table className="corpus-table">
                  <thead>
                    <tr>
                      <th scope="col">Recording</th>
                      <th scope="col">Severity</th>
                      <th scope="col">Warning / Family</th>
                      <th scope="col">Topic</th>
                      <th scope="col">Time window</th>
                      <th scope="col">Inspect</th>
                    </tr>
                  </thead>
                  <tbody>
                    {incidents.map((item) => (
                      <tr
                        key={`${item.dataset_id}:${item.analysis_id}:${item.incident_id}`}
                      >
                        <td className="corpus-rec-cell">
                          <strong>{item.dataset_name || item.dataset_id}</strong>
                        </td>
                        <td>
                          <span
                            className={`status-pill ${severityTone(item.severity)}`}
                          >
                            {item.severity}
                          </span>
                        </td>
                        <td>
                          <div className="corpus-incident-desc">
                            <strong>{item.title || item.event_type}</strong>
                            <span>
                              <code>{item.event_type}</code> · {item.family}
                            </span>
                          </div>
                        </td>
                        <td>
                          <code>{item.topic}</code>
                        </td>
                        <td className="corpus-window-cell">
                          {formatWindow(item.start_s, item.end_s)}
                        </td>
                        <td>
                          <button
                            type="button"
                            className="corpus-open-btn"
                            onClick={() =>
                              onOpenRecording?.({
                                datasetId: item.dataset_id,
                                analysisId: item.analysis_id,
                                incidentId: item.incident_id,
                                startS: item.start_s,
                                endS: item.end_s,
                              })
                            }
                          >
                            Open in Recording
                            <ArrowSquareOutIcon
                              size={14}
                              aria-hidden="true"
                              focusable="false"
                            />
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </div>
      )}
    </section>
  );
}
