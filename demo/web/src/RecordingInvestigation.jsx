import usePlotWidth from "./usePlotWidth";
import RecordingIncidentList from "./RecordingIncidentList";
import RecordingIncidentExplanation from "./RecordingIncidentExplanation";
import { useCallback, useEffect, useRef, useState } from "react";
import EvidencePreparation from "./EvidencePreparation";
import "./RecordingInvestigation.css";

async function get(url, signal) {
  const response = await fetch(url, { signal });
  const body = await response.json();
  if (!response.ok) {
    const error = new Error(body.detail || "Recorded evidence is unavailable");
    error.status = response.status;
    throw error;
  }
  return body;
}
const number = (value) =>
  value == null
    ? "—"
    : Number(value).toLocaleString(undefined, { maximumFractionDigits: 3 });

function Plot({ series, start, end, cursor, events, topicHealth, onCursor }) {
  const [hoverTime, setHoverTime] = useState(null);
  const draggingRef = useRef(false);
  const points = series.points.filter((p) => p.count);
  const kinds = {
    mean_intensity: ["dark_frames", "bright_frames"],
    sharpness_score: ["low_sharpness"],
    inter_message_gap_ms: ["reference_gap", "recorded_gap"],
    valid_range_fraction: ["low_valid_range_fraction"],
  };
  // Use the bucket containing the cursor. Never infer a reading across a gap.
  const bucket = points.find(
    (p) => p.t <= cursor && (cursor < p.end_s || p.t === cursor),
  );
  const relevant = events.filter(
    (e) =>
      e.topic === series.topic &&
      kinds[series.field]?.includes(e.event_type) &&
      Number.isFinite(e.threshold),
  );
  if (series.field === "inter_message_gap_ms") {
    const health = topicHealth?.find((row) => row.topic === series.topic);
    if (health?.gap_threshold_s != null && !relevant.length)
      relevant.push({ threshold: health.gap_threshold_s * 1000 });
  }
  const values = points
    .flatMap((p) => [p.min, p.max])
    .concat(relevant.map((e) => e.threshold));
  let low = values.length ? Math.min(...values) : 0;
  let high = values.length ? Math.max(...values) : 1;
  if (high === low) {
    high += 0.5;
    low -= 0.5;
  }
  const span = end - start || 1;
  const [plot, width] = usePlotWidth();
  const left = Math.max(
    45,
    6 + 7 * Math.max(number(high).length, number(low).length),
  );
  const right = width - 12;
  const plotWidth = Math.max(1, right - left);
  const x = (t) => left + ((t - start) / span) * plotWidth;
  const y = (v) => 105 - ((v - low) / (high - low)) * 90;
  const timeFromClientX = (svgEl, clientX) => {
    if (
      !Number.isFinite(clientX) ||
      !Number.isFinite(start) ||
      !Number.isFinite(end)
    )
      return start;
    const bounds = svgEl.getBoundingClientRect();
    if (!bounds.width) return start;
    const ratio = Math.max(
      0,
      Math.min(
        1,
        (((clientX - bounds.left) / bounds.width) * width - left) / plotWidth,
      ),
    );
    return start + ratio * (end - start);
  };
  return (
    <figure className="recording-plot">
      <figcaption>
        <strong>
          {series.field.replaceAll("_", " ")}
          <span className="signal-reading">
            {bucket && Number.isFinite(bucket.value)
              ? (bucket.count > 1 ? "Mean " : "") +
                number(bucket.value) +
                (series.unit ? " " + series.unit : "")
              : "No sample"}
          </span>
        </strong>
        <span>
          {series.topic} · {series.frame || "frame unspecified"}
        </span>
      </figcaption>
      <svg
        ref={plot}
        viewBox={`0 0 ${width} 135`}
        role="img"
        aria-label={`${series.field} for ${series.topic}`}
        onPointerDown={(event) => {
          if (event.pointerType === "mouse" && event.button !== 0) return;
          draggingRef.current = true;
          try {
            event.currentTarget.setPointerCapture?.(event.pointerId);
          } catch {
            // Ignore synthetic or unsupported pointer capture errors.
          }
          const nextTime = timeFromClientX(event.currentTarget, event.clientX);
          setHoverTime(nextTime);
          onCursor(nextTime);
        }}
        onPointerMove={(event) => {
          if (
            draggingRef.current &&
            event.pointerType === "mouse" &&
            !(event.buttons & 1)
          ) {
            draggingRef.current = false;
          }
          const nextTime = timeFromClientX(event.currentTarget, event.clientX);
          setHoverTime(nextTime);
          if (draggingRef.current) onCursor(nextTime);
        }}
        onPointerUp={(event) => {
          draggingRef.current = false;
          try {
            if (event.currentTarget.hasPointerCapture?.(event.pointerId)) {
              event.currentTarget.releasePointerCapture?.(event.pointerId);
            }
          } catch {
            // Ignore release errors when capture was already lost.
          }
          const bounds = event.currentTarget.getBoundingClientRect();
          if (
            !bounds.width ||
            !bounds.height ||
            event.clientX < bounds.left ||
            event.clientX > bounds.right ||
            event.clientY < bounds.top ||
            event.clientY > bounds.bottom
          ) {
            setHoverTime(null);
          }
        }}
        onLostPointerCapture={() => {
          draggingRef.current = false;
          setHoverTime(null);
        }}
        onPointerCancel={() => {
          draggingRef.current = false;
          setHoverTime(null);
        }}
        onPointerLeave={() => {
          draggingRef.current = false;
          setHoverTime(null);
        }}
        onClick={(event) => {
          onCursor(timeFromClientX(event.currentTarget, event.clientX));
        }}
      >
        {events
          .filter(
            (e) =>
              e.topic === series.topic && e.end_s >= start && e.start_s <= end,
          )
          .map((e, i) => (
            <rect
              key={i}
              x={x(Math.max(start, e.start_s))}
              y="10"
              width={Math.max(
                2,
                x(Math.min(end, e.end_s)) - x(Math.max(start, e.start_s)),
              )}
              height="100"
              fill="#d5964430"
            />
          ))}
        <text x="1" y="19">
          {number(high)}
        </text>
        <text x="1" y="106">
          {number(low)}
        </text>
        {relevant.map((e, i) => (
          <line
            key={i}
            x1={left}
            x2={right}
            y1={y(e.threshold)}
            y2={y(e.threshold)}
            stroke="#d3a94c"
            strokeDasharray="4 3"
          >
            <title>
              Configured threshold {number(e.threshold)} {e.unit}
            </title>
          </line>
        ))}
        {points.map((p, i) => (
          <g key={i}>
            <line
              x1={x(p.t)}
              x2={x(p.t)}
              y1={y(p.min)}
              y2={y(p.max)}
              stroke="#63c4bd"
              strokeWidth="2"
            />
            <circle cx={x(p.t)} cy={y(p.value)} r="1.5" fill="#63c4bd">
              <title>
                {number(p.t)}s: {number(p.min)}–{number(p.max)}, n={p.count}
              </title>
            </circle>
          </g>
        ))}
        {hoverTime != null && (
          <g className="recording-plot-hover" pointerEvents="none">
            <line
              x1={x(hoverTime)}
              x2={x(hoverTime)}
              y1="10"
              y2="110"
              stroke="#9eafb3"
              strokeDasharray="2 2"
              strokeOpacity="0.85"
            />
            <text
              x={Math.min(width - 70, Math.max(left, x(hoverTime) + 4))}
              y="20"
              className="recording-plot-hover-label"
            >
              {number(hoverTime)}s
            </text>
          </g>
        )}
        <line x1={x(cursor)} x2={x(cursor)} y1="10" y2="110" stroke="#ff8c93" />
        <text x={left} y="130">
          {number(start)}s
        </text>
        <text x={right} y="130" textAnchor="end">
          {number(end)}s
        </text>
      </svg>
    </figure>
  );
}

function Preview({ item, incident, isClosest = false, onSelectTime }) {
  const extent = Math.max(
    1,
    ...(item.points || []).flatMap((p) => p.map(Math.abs)),
  );
  const scaleLabel =
    item.preview_scale ||
    (item.sample_stride != null
      ? `Every ${item.sample_stride} beam(s); invalid returns omitted`
      : "");
  const frameLabel = item.frame_id ? `frame: ${item.frame_id}` : "";
  const compactMeta = [scaleLabel, frameLabel].filter(Boolean).join(" · ");
  return (
    <figure
      className={`recording-preview${isClosest ? " is-closest" : ""}`}
      role="button"
      tabIndex={0}
      aria-label={`Jump to sample ${item.topic} at ${number(item.t)} seconds`}
      title={item.timestamp_ns != null ? `${item.timestamp_ns} ns` : undefined}
      data-timestamp-ns={item.timestamp_ns ?? undefined}
      onClick={() => onSelectTime?.(item.t)}
      onKeyDown={(event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          onSelectTime?.(item.t);
        }
      }}
    >
      {item.image ? (
        <img
          src={item.image}
          alt={`${item.topic} at ${number(item.t)} seconds`}
        />
      ) : item.points ? (
        <svg
          viewBox="-110 -110 220 220"
          role="img"
          aria-label={`Laser scan ${item.topic} at ${number(item.t)} seconds`}
        >
          <circle r="100" fill="none" stroke="#45595f" />
          <path d="M-100 0H100M0-100V100" stroke="#45595f" />
          {item.points.map(([x, y], i) => (
            <circle
              key={i}
              cx={(x / extent) * 95}
              cy={(-y / extent) * 95}
              r="1.2"
              fill="#63c4bd"
            />
          ))}
          <circle r="3" fill="#ff8c93" />
          <text x="-100" y="108">
            ±{number(extent)} m · sensor frame
          </text>
        </svg>
      ) : (
        <p>{item.detail || "No supported visual preview"}</p>
      )}
      <figcaption>
        <div className="recording-preview-header">
          <strong>
            {number(item.t)} s ·{" "}
            {item.verified ? "source checked" : "unverified"}
          </strong>
          {isClosest && (
            <span className="recording-preview-closest">Closest</span>
          )}
        </div>
        <span>{item.topic}</span>
        {compactMeta && <span className="recording-muted">{compactMeta}</span>}
        {incident && (
          <span className="recording-preview-context">
            {item.t >= incident.start_s && item.t <= incident.end_s
              ? "Inside incident interval"
              : "Context outside incident interval"}
          </span>
        )}
      </figcaption>
    </figure>
  );
}

// Shared empty value so clearing hints does not change effect dependencies.
const NO_PLOT_HINTS = [];

export default function RecordingInvestigation({
  apiUrl,
  active,
  datasetId,
  recordingStatus,
  initialCaseId,
  onEvidenceRebuilt,
  readOnly = false,
}) {
  const selected = datasetId;
  const [hasActivated, setHasActivated] = useState(active);
  const [detail, setDetail] = useState(null);
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [notAnalyzed, setNotAnalyzed] = useState(
    recordingStatus === "not_analyzed",
  );
  const [window, setWindow] = useState(null);
  const [draft, setDraft] = useState([0, 10]);
  const [cursor, setCursor] = useState(0);
  const [caseId, setCaseId] = useState("");
  const [plots, setPlots] = useState([]);
  const [refresh, setRefresh] = useState(0);
  const evidenceRebuilt = useCallback(() => {
    setRefresh((n) => n + 1);
    onEvidenceRebuilt?.();
  }, [onEvidenceRebuilt]);
  const [incidentId, setIncidentId] = useState("");
  const [incident, setIncident] = useState(null);
  const [memberOffset, setMemberOffset] = useState(0);
  const [evidenceTarget, setEvidenceTarget] = useState(null);
  const [incidentPlotHints, setIncidentPlotHints] = useState(NO_PLOT_HINTS);
  const loadedAnalysis = useRef(null);
  const focusedIncident = useRef(null);
  const userDismissedIncident = useRef(false);
  const signalsSectionRef = useRef(null);

  function clearIncident(dismissed = false) {
    userDismissedIncident.current = dismissed;
    focusedIncident.current = null;
    setIncidentPlotHints(NO_PLOT_HINTS);
    setIncidentId("");
    setIncident(null);
    setMemberOffset(0);
    setEvidenceTarget(null);
  }
  function selectIncident(id) {
    userDismissedIncident.current = false;
    if (id === incidentId) {
      setError("");
      setEvidenceTarget(null);
      if (memberOffset !== 0) setMemberOffset(0);
      return;
    }
    focusedIncident.current = null;
    setIncidentPlotHints(NO_PLOT_HINTS);
    setError("");
    setCaseId("");
    setIncident(null);
    setIncidentId(id);
    setMemberOffset(0);
    setEvidenceTarget(null);
  }
  function handleFirstIncident(id) {
    if (!id || userDismissedIncident.current || incidentId || caseId) return;
    selectIncident(id);
  }

  function resetEvidence() {
    loadedAnalysis.current = null;
    setDetail(null);
    setData(null);
    setWindow(null);
    setDraft([0, 10]);
    setCursor(0);
    setPlots([]);
    setError("");
    setNotAnalyzed(false);
    setCaseId("");
    clearIncident(false);
  }

  useEffect(() => {
    if (active) setHasActivated(true);
  }, [active]);

  useEffect(() => {
    resetEvidence();
  }, [selected, apiUrl, refresh]);

  useEffect(() => {
    if (!active || !selected) return;
    if (recordingStatus === "not_analyzed" && refresh === 0) {
      resetEvidence();
      setNotAnalyzed(true);
      return;
    }
    if (recordingStatus === "stale" && refresh === 0) {
      resetEvidence();
      return;
    }
    const controller = new AbortController();
    get(
      `${apiUrl}/api/investigations/${encodeURIComponent(selected)}`,
      controller.signal,
    )
      .then((body) => {
        if (controller.signal.aborted) return;
        if (body.dataset_id !== selected)
          throw new Error(
            "Recording evidence does not match the selected dataset",
          );
        // Revalidate on return without replacing the user's inspection context.
        const identity = `${selected}:${body.analysis_id}`;
        if (loadedAnalysis.current === identity) return;
        resetEvidence();
        loadedAnalysis.current = identity;
        setNotAnalyzed(false);
        setDetail(body);
        const initial =
          initialCaseId && body.cases?.find((c) => c.id === initialCaseId);
        const bounds = initial
          ? [initial.start_s, initial.end_s]
          : [0, body.duration_s];
        if (initial) setCaseId(initial.id);
        setDraft(bounds);
        setWindow(bounds);
        setCursor(initial?.focus_s ?? 0);
      })
      .catch((reason) => {
        if (!controller.signal.aborted) {
          resetEvidence();
          if (reason.status === 404) {
            setNotAnalyzed(true);
          } else {
            setError(reason.message);
          }
        }
      });
    return () => controller.abort();
  }, [selected, apiUrl, active, refresh, recordingStatus, initialCaseId]);

  useEffect(() => {
    if (!incidentId || !detail || detail.dataset_id !== selected) return;
    const controller = new AbortController();
    const query = new URLSearchParams({
      analysis_id: detail.analysis_id,
      member_offset: memberOffset,
    });
    const identity = `${detail.analysis_id}:${incidentId}`;
    // If the incident never opened, drop the selection so the signals effect
    // loads the current window again and clicking the incident retries.
    // A failed warnings page keeps the incident that is already open.
    const abandon = (message) => {
      setError(message);
      if (focusedIncident.current !== identity) setIncidentId("");
    };
    get(
      `${apiUrl}/api/investigations/${encodeURIComponent(selected)}/incidents/${encodeURIComponent(incidentId)}?${query}`,
      controller.signal,
    )
      .then((body) => {
        if (controller.signal.aborted) return;
        if (
          body.analysis_id !== detail.analysis_id ||
          body.incident_id !== incidentId
        ) {
          abandon("Analysis changed; refresh the recording");
          return;
        }
        setIncident(body);
        // Warning pages change the explanation, not the selected time or plots.
        if (focusedIncident.current !== identity) {
          focusedIncident.current = identity;
          // The outgoing plots stay up while the incident loads, but never
          // render them against the new incident's window and cursor.
          setData(null);
          setIncidentPlotHints(body.plot_hints || NO_PLOT_HINTS);
          setWindow([body.display_start_s, body.display_end_s]);
          // Render computed offsets at ROS timestamp precision, without floating point tails.
          setDraft(
            [body.display_start_s, body.display_end_s].map((seconds) =>
              Math.min(detail.duration_s, Number(seconds.toFixed(9))),
            ),
          );
          setCursor(body.focus_s);
        }
      })
      .catch((reason) => {
        if (!controller.signal.aborted) abandon(reason.message);
      });
    return () => controller.abort();
  }, [incidentId, memberOffset, detail, selected, apiUrl]);

  const targetSignalKey = evidenceTarget?.field
    ? `${evidenceTarget.topic}\0${evidenceTarget.field}`
    : "";

  useEffect(() => {
    if (!detail || detail.dataset_id !== selected || !window) {
      setData(null);
      return;
    }
    // A newly selected incident replaces the window once its detail loads.
    // Keep the current plots on screen until then instead of refetching them.
    if (
      incidentId &&
      focusedIncident.current !== `${detail.analysis_id}:${incidentId}`
    )
      return;
    setData(null);
    const controller = new AbortController();
    const [targetTopic, targetField] = targetSignalKey
      ? targetSignalKey.split("\0")
      : ["", ""];
    const query = new URLSearchParams({
      analysis_id: detail.analysis_id,
      start_s: window[0],
      end_s: Math.max(window[1], window[0] + 1e-3),
    });
    if (targetField) {
      query.set("topic", targetTopic);
      query.set("field", targetField);
    }
    const intervalUrl = `${apiUrl}/api/investigations/${encodeURIComponent(selected)}/interval`;
    const loadInterval = async () => {
      const requests = [get(`${intervalUrl}?${query}`, controller.signal)];
      if (!targetField) {
        for (const hint of incidentPlotHints.slice(0, 3)) {
          const specific = new URLSearchParams(query);
          specific.set("topic", hint.topic);
          specific.set("field", hint.field);
          requests.push(get(`${intervalUrl}?${specific}`, controller.signal));
        }
      }
      const [body, ...targeted] = await Promise.all(requests);
      if (targeted.some((item) => item.analysis_id !== detail.analysis_id)) {
        throw new Error("Analysis changed; refresh the recording");
      }
      const key = (s) => JSON.stringify([s.topic, s.field, s.frame]);
      const series = new Map(body.series.map((s) => [key(s), s]));
      targeted
        .flatMap((item) => item.series)
        .forEach((s) => series.set(key(s), s));
      return { ...body, series: [...series.values()] };
    };
    loadInterval()
      .then((body) => {
        if (
          controller.signal.aborted ||
          body.analysis_id !== detail.analysis_id
        )
          return;
        setData(body);
        const study = detail.cases.find((c) => c.id === caseId);
        const desired =
          study?.plots ||
          (selected.startsWith("liloc")
            ? ["valid_range_fraction", "linear_x", "inter_message_gap_ms"]
            : ["mean_intensity", "sharpness_score", "inter_message_gap_ms"]);
        if (targetField) {
          setPlots(body.series.length ? [0] : []);
          return;
        }
        if (incidentPlotHints.length) {
          const selectedPlots = incidentPlotHints
            .map((hint) =>
              body.series.findIndex(
                (s) => s.topic === hint.topic && s.field === hint.field,
              ),
            )
            .filter((i) => i >= 0);
          setPlots(selectedPlots.slice(0, 3));
          return;
        }
        setPlots(
          desired.map((field, i) => {
            const topic = study?.topics?.[i];
            const index = body.series.findIndex(
              (s) => s.field === field && (!topic || s.topic === topic),
            );
            return index >= 0 ? index : 0;
          }),
        );
      })
      .catch((reason) => {
        if (!controller.signal.aborted) setError(reason.message);
      });
    return () => controller.abort();
  }, [
    detail,
    window,
    selected,
    apiUrl,
    caseId,
    incidentId,
    incidentPlotHints,
    targetSignalKey,
  ]);

  const study = detail?.cases.find((c) => c.id === caseId);
  function chooseCase(id) {
    clearIncident();
    setError("");
    setCaseId(id);
    const item = detail.cases.find((c) => c.id === id);
    const bounds = item ? [item.start_s, item.end_s] : [0, detail.duration_s];
    setWindow(bounds);
    setDraft(bounds);
    setCursor(item?.focus_s ?? bounds[0]);
  }
  const nearest = data
    ? [...data.previews]
        .sort((a, b) => Math.abs(a.t - cursor) - Math.abs(b.t - cursor))
        .slice(0, 6)
        .sort((a, b) => a.t - b.t)
    : [];
  const closestPreviewId = nearest.length
    ? nearest.reduce(
        (best, item) =>
          Math.abs(item.t - cursor) < Math.abs(best.t - cursor) ? item : best,
        nearest[0],
      ).id
    : null;
  const needsInitialAnalysis =
    !detail &&
    (notAnalyzed || (recordingStatus === "not_analyzed" && refresh === 0));
  const isStale =
    !detail &&
    ((recordingStatus === "stale" && refresh === 0) || /stale/i.test(error));
  const mountPrep = Boolean((active || hasActivated) && selected && !readOnly);
  const showInlinePrep = Boolean(
    mountPrep && (needsInitialAnalysis || isStale),
  );
  const showHeaderPrep = Boolean(mountPrep && !showInlinePrep);
  const isZoomed = Boolean(
    detail &&
      window &&
      (window[0] > 0.001 || window[1] < detail.duration_s - 0.001),
  );
  function resetFullRecording() {
    if (!detail) return;
    setError("");
    setCaseId("");
    clearIncident(true);
    const bounds = [0, detail.duration_s];
    setWindow(bounds);
    setDraft(bounds);
    setCursor(0);
  }
  return (
    <div className="recording-investigation">
      <div className="recording-heading">
        <div>
          <h2>Recording analysis</h2>
        </div>
        {showHeaderPrep && (
          <EvidencePreparation
            key={`${apiUrl}:${selected}`}
            apiUrl={apiUrl}
            datasetId={selected}
            needsInitialAnalysis={needsInitialAnalysis}
            onComplete={evidenceRebuilt}
          />
        )}
      </div>
      {error && !isStale && (
        <p role="alert" className="recording-error">
          {error}.
          {!readOnly &&
            /evidence|analysis changed|source|not prepared/i.test(error) &&
            " Use Rebuild evidence to analyze this recording again."}
        </p>
      )}
      {selected && isStale && (
        <section className="recording-stale" role="alert">
          <div className="recording-callout-copy">
            <h3>
              {readOnly ? "Evidence unavailable" : "Evidence needs refreshing"}
            </h3>
            <p>
              {error && /stale/i.test(error)
                ? `${error}.`
                : "Evidence is stale because the analysis recipe or source recording changed."}{" "}
              {readOnly
                ? "Prepared evidence for this recording is not currently available in this read-only demo."
                : "Refresh the analysis to inspect current incidents, signals, and source samples."}
            </p>
          </div>
          {showInlinePrep && (
            <EvidencePreparation
              key={`${apiUrl}:${selected}:inline`}
              apiUrl={apiUrl}
              datasetId={selected}
              allowCompletedRecovery={refresh === 0}
              variant="inline"
              label="Refresh analysis"
              onComplete={evidenceRebuilt}
            />
          )}
        </section>
      )}
      {selected && needsInitialAnalysis && !isStale && !error && (
        <section className="recording-empty" role="status">
          <div className="recording-callout-copy">
            <h3>Recording not analyzed yet</h3>
            <p>
              {readOnly
                ? "Prepared evidence is not available for this recording in this read-only demo."
                : "Run offline analysis to extract topic signals, detect sensor and timing incidents, and inspect recorded samples."}
            </p>
          </div>
          {showInlinePrep && (
            <EvidencePreparation
              key={`${apiUrl}:${selected}:inline`}
              apiUrl={apiUrl}
              datasetId={selected}
              needsInitialAnalysis
              allowCompletedRecovery={refresh === 0}
              variant="inline"
              onComplete={evidenceRebuilt}
            />
          )}
        </section>
      )}
      {selected && !detail && !error && !needsInitialAnalysis && !isStale && (
        <p role="status">Loading recording evidence…</p>
      )}
      {!selected && !error && (
        <p>
          Select a recording above to inspect its signals and detected
          incidents.
        </p>
      )}
      {detail && detail.dataset_id === selected && (
        <>
          <div className="recording-summary">
            <span>{number(detail.message_count)} messages</span>
            {detail.preview_count > 0 && (
              <span>
                {detail.verified_previews}/{detail.preview_count} previews
                verified
              </span>
            )}
            {detail.extraction_errors > 0 && (
              <span className="recording-error">
                {detail.extraction_errors} extraction errors
              </span>
            )}
          </div>
          {typeof detail.incident_count === "number" && (
            <div
              className={`recording-triage-split${detail.incident_count === 0 ? " recording-triage-split--empty" : ""}`}
            >
              <RecordingIncidentList
                key={`${selected}:${detail.analysis_id}`}
                apiUrl={apiUrl}
                datasetId={selected}
                analysisId={detail.analysis_id}
                selectedId={incidentId}
                onSelect={selectIncident}
                onFirstIncident={handleFirstIncident}
              />
              {detail.incident_count > 0 && (
                <div className="recording-triage-detail">
                  {incidentId && !incident && !error && (
                    <p role="status" className="recording-triage-placeholder">
                      Loading incident explanation…
                    </p>
                  )}
                  {!incidentId && !error && (
                    <p className="recording-triage-placeholder">
                      Select an incident to inspect its measurements.
                    </p>
                  )}
                  <RecordingIncidentExplanation
                    incident={incident}
                    apiUrl={apiUrl}
                    datasetId={selected}
                    analysisId={detail.analysis_id}
                    originNs={detail.origin_ns}
                    clipExportAvailable={detail.clip_export_available !== false}
                    onMembers={setMemberOffset}
                    onInspect={(ref) => {
                      setEvidenceTarget(ref);
                      if (
                        ref?.start_timestamp_ns != null &&
                        detail?.origin_ns != null &&
                        window
                      ) {
                        try {
                          const time =
                            Number(
                              BigInt(ref.start_timestamp_ns) -
                                BigInt(detail.origin_ns),
                            ) / 1e9;
                          if (Number.isFinite(time)) {
                            setCursor(
                              Math.max(window[0], Math.min(window[1], time)),
                            );
                          }
                        } catch {
                          // Leave cursor unchanged if timestamps cannot be parsed.
                        }
                      }
                      signalsSectionRef.current?.scrollIntoView?.({
                        behavior: "smooth",
                        block: "start",
                      });
                    }}
                  />
                  {evidenceTarget && (
                    <div className="recording-evidence-focus" role="status">
                      Inspecting {evidenceTarget.topic} ·{" "}
                      {evidenceTarget.field || "original event"}
                      <button onClick={() => setEvidenceTarget(null)}>
                        Show incident signals
                      </button>
                      {!evidenceTarget.field && (
                        <pre>
                          {JSON.stringify(evidenceTarget.parameters, null, 2)}
                        </pre>
                      )}
                    </div>
                  )}
                </div>
              )}
            </div>
          )}
          <section
            ref={signalsSectionRef}
            className="recording-signals-section"
          >
            <div className="recording-signals-header">
              <div>
                <h3>Signals and samples</h3>
              </div>
              {detail.cases.length > 0 && (
                <label className="recording-select">
                  Reviewed examples
                  <select
                    value={caseId}
                    onChange={(e) => chooseCase(e.target.value)}
                  >
                    <option value="">Choose an example</option>
                    {detail.cases.map((c) => (
                      <option key={c.id} value={c.id}>
                        {c.question}
                      </option>
                    ))}
                  </select>
                </label>
              )}
            </div>
            {study && (
              <article className="recording-case">
                <h3>{study.question}</h3>
                <p>
                  <strong>Observation:</strong> {study.observation}
                </p>
                <p>
                  <strong>Conclusion:</strong> {study.conclusion}
                </p>
                <p>
                  <strong>Next check:</strong> {study.next_check}
                </p>
                <p className="recording-muted">{study.limits}</p>
              </article>
            )}
            <form
              className="recording-window"
              onSubmit={(e) => {
                e.preventDefault();
                if (
                  draft[0] >= 0 &&
                  draft[0] < draft[1] &&
                  draft[1] <= detail.duration_s
                ) {
                  setError("");
                  setCaseId("");
                  clearIncident(true);
                  setWindow([...draft]);
                  setCursor(draft[0]);
                } else setError("Choose an interval inside the recording");
              }}
            >
              <label>
                From (s)
                <input
                  aria-label="Interval start seconds"
                  type="number"
                  step="any"
                  min="0"
                  max={detail.duration_s}
                  value={draft[0]}
                  onChange={(e) => setDraft([Number(e.target.value), draft[1]])}
                />
              </label>
              <label>
                To (s)
                <input
                  aria-label="Interval end seconds"
                  type="number"
                  step="any"
                  min="0"
                  max={detail.duration_s}
                  value={draft[1]}
                  onChange={(e) => setDraft([draft[0], Number(e.target.value)])}
                />
              </label>
              <button type="submit">Inspect interval</button>
              {isZoomed && (
                <button
                  type="button"
                  className="recording-reset-zoom"
                  onClick={resetFullRecording}
                >
                  Reset to full recording
                </button>
              )}
            </form>
            {data && window ? (
              <>
                <div className="recording-scrubber-bar">
                  <label className="recording-cursor">
                    <span className="recording-cursor-meta">
                      <span>Selected time · {number(cursor)} s</span>
                      <span className="recording-muted">
                        Window {number(window[0])}–{number(window[1])} s
                      </span>
                    </span>
                    <input
                      aria-label="Recorded time cursor"
                      aria-valuetext={number(cursor) + " seconds"}
                      type="range"
                      min={window[0]}
                      max={window[1]}
                      step="0.001"
                      value={cursor}
                      onChange={(e) => setCursor(Number(e.target.value))}
                    />
                  </label>
                  <div
                    className="recording-plot-legend"
                    aria-label="Plot legend"
                  >
                    <span>
                      <i className="legend-swatch legend-signal" />
                      Min–max &amp; mean
                    </span>
                    <span>
                      <i className="legend-swatch legend-event" />
                      Event interval
                    </span>
                    <span>
                      <i className="legend-swatch legend-threshold" />
                      Threshold
                    </span>
                    <span>
                      <i className="legend-swatch legend-cursor" />
                      Selected time
                    </span>
                  </div>
                </div>
                <details className="recording-availability">
                  <summary>Topic availability</summary>
                  {data.series
                    .filter((s) => s.domain === "timing")
                    .map((s) => (
                      <div key={s.topic}>
                        <span>
                          {s.topic}
                          {detail.reference_topics.includes(s.topic)
                            ? " · reference"
                            : ""}
                        </span>
                        <svg
                          viewBox="0 0 720 10"
                          role="img"
                          aria-label={`${s.topic} recorded interval availability`}
                        >
                          {s.points.map((p, i) => (
                            <rect
                              key={i}
                              x={i * 3}
                              y="0"
                              width="3"
                              height="10"
                              fill={p.count ? "#63c4bd" : "#222c31"}
                            />
                          ))}
                        </svg>
                      </div>
                    ))}
                  <p>
                    Colored buckets contain inter-message interval samples. Gray
                    buckets contain none; this is not a packet-loss measurement.
                  </p>
                </details>
                {evidenceTarget?.field && !data.series.length && (
                  <p>
                    No finite samples for this signal in the selected interval.
                  </p>
                )}
                <div className="recording-signals-grid">
                  <div className="recording-plots">
                    {plots.map(
                      (index, slot) =>
                        data.series[index] && (
                          <div key={slot}>
                            <label>
                              Signal {slot + 1}
                              <select
                                aria-label={`Signal ${slot + 1}`}
                                value={index}
                                onChange={(e) =>
                                  setPlots(
                                    plots.map((v, i) =>
                                      i === slot ? Number(e.target.value) : v,
                                    ),
                                  )
                                }
                              >
                                {data.series.map((s, i) => (
                                  <option key={i} value={i}>
                                    {s.topic} · {s.field}
                                  </option>
                                ))}
                              </select>
                            </label>
                            <Plot
                              series={data.series[index]}
                              start={window[0]}
                              end={window[1]}
                              cursor={cursor}
                              events={data.events}
                              topicHealth={detail.topic_health}
                              onCursor={setCursor}
                            />
                          </div>
                        ),
                    )}
                  </div>
                  <aside
                    className="recording-previews-rail"
                    aria-label="Samples near the selected time"
                  >
                    <h3>Samples near the selected time</h3>

                    <div className="recording-previews">
                      {nearest.map((item) => (
                        <Preview
                          key={item.id}
                          item={item}
                          incident={incident}
                          isClosest={item.id === closestPreviewId}
                          onSelectTime={setCursor}
                        />
                      ))}
                    </div>
                    {!nearest.length && (
                      <p className="recording-muted">
                        No saved image or scan samples match this view. Choose
                        another signal or a wider time range.
                      </p>
                    )}
                  </aside>
                </div>
                <details>
                  <summary>
                    Events · {data.event_count} in interval
                    {data.events_truncated ? " (first 200 shown)" : ""}
                  </summary>
                  <div className="recording-table">
                    <table>
                      <thead>
                        <tr>
                          <th>Time (s)</th>
                          <th>Topic</th>
                          <th>Observation</th>
                          <th>Value / threshold</th>
                        </tr>
                      </thead>
                      <tbody>
                        {data.events
                          .filter(
                            (e) =>
                              e.end_s >= window[0] && e.start_s <= window[1],
                          )
                          .map((e, i) => (
                            <tr key={i}>
                              <td>
                                {number(e.start_s)}–{number(e.end_s)}
                              </td>
                              <td>{e.topic}</td>
                              <td>
                                {e.event_type}
                                <br />
                                {e.detail}
                              </td>
                              <td>
                                {number(e.observed_value)} /{" "}
                                {number(e.threshold)} {e.unit}
                              </td>
                            </tr>
                          ))}
                      </tbody>
                    </table>
                  </div>
                </details>
              </>
            ) : (
              !error && <p role="status">Loading recorded signals…</p>
            )}
          </section>
          <details>
            <summary>Analysis coverage and source details</summary>
            <p>{detail.interpretation}</p>
            {data?.preview_policy && (
              <p>Preview sampling: {data.preview_policy}</p>
            )}
            <p>
              <a href={detail.source} target="_blank" rel="noreferrer">
                Original dataset source
              </a>{" "}
              · {detail.license} · {detail.integrity.replaceAll("_", " ")}{" "}
              (local identity; not an upstream checksum certification)
            </p>
            <p>
              Analysis: <code>{detail.analysis_id}</code> · {detail.created_at}
            </p>
            <p className="recording-digest">
              Source SHA-256: <code>{detail.source_sha256}</code>
            </p>
            <div className="recording-table">
              <table>
                <thead>
                  <tr>
                    <th>Topic</th>
                    <th>Coverage</th>
                    <th>Analyzed / source messages</th>
                    <th>Errors</th>
                  </tr>
                </thead>
                <tbody>
                  {detail.coverage.map((row) => (
                    <tr key={`${row.topic}:${row.message_type}`}>
                      <td>
                        {row.topic}
                        {detail.reference_topics.includes(row.topic)
                          ? " (reference context)"
                          : ""}
                        {row.message_type && (
                          <>
                            <br />
                            <small className="recording-muted">
                              {row.message_type}
                            </small>
                          </>
                        )}
                      </td>
                      <td>
                        {row.analysis_status}
                        <br />
                        {row.detail}
                      </td>
                      <td>
                        {row.analyzed_message_count} / {row.message_count}
                      </td>
                      <td>{row.extraction_error_count}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {detail.continuity_checks?.length > 0 && (
              <div className="recording-table">
                <h3>Continuity and synchronization checks</h3>
                <table>
                  <thead>
                    <tr>
                      <th>Topic / pair</th>
                      <th>Check</th>
                      <th>Status</th>
                      <th>Evidence</th>
                    </tr>
                  </thead>
                  <tbody>
                    {detail.continuity_checks.map((check, index) => (
                      <tr key={index}>
                        <td>
                          {check.topic ||
                            `${check.topic_left} / ${check.topic_right}`}
                        </td>
                        <td>{check.check_type}</td>
                        <td>{check.status}</td>
                        <td>{check.detail}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                <p>
                  These checks include non-periodic and mixed TF traffic. A gap
                  ratio alone does not establish missing transforms or
                  localization failure.
                </p>
              </div>
            )}
            <p>
              Header time and recorded arrival time are distinct. Unstamped
              commands do not establish source-clock faults. Cross-recording
              differences do not establish causality.
            </p>
          </details>
        </>
      )}
    </div>
  );
}
