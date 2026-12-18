import RecordingIncidentList from "./RecordingIncidentList";
import RecordingIncidentExplanation from "./RecordingIncidentExplanation";
import { useCallback, useEffect, useRef, useState } from "react";
import EvidencePreparation from "./EvidencePreparation";
import TfQosPanel from "./TfQosPanel";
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
  const x = (t) => 45 + ((t - start) / span) * 625;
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
      Math.min(1, (((clientX - bounds.left) / bounds.width) * 700 - 45) / 625),
    );
    return start + ratio * (end - start);
  };
  return (
    <figure className="recording-plot">
      <figcaption>
        <strong>{series.field.replaceAll("_", " ")}</strong>
        <span>
          {series.unit} · {series.topic} · {series.frame || "frame unspecified"}
        </span>
      </figcaption>
      <svg
        viewBox="0 0 700 135"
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
            x1="45"
            x2="670"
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
              x={Math.min(620, Math.max(48, x(hoverTime) + 4))}
              y="20"
              className="recording-plot-hover-label"
            >
              {number(hoverTime)}s
            </text>
          </g>
        )}
        <line x1={x(cursor)} x2={x(cursor)} y1="10" y2="110" stroke="#ff8c93" />
        <text x="45" y="130">
          {number(start)}s
        </text>
        <text x="625" y="130">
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

export default function RecordingInvestigation({
  apiUrl,
  active,
  datasetId,
  recordingStatus,
  onEvidenceRebuilt,
  readOnly = false,
  navigationTarget = null,
  onNavigationHandled = null,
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
  const [incidentPlotHints, setIncidentPlotHints] = useState([]);
  const [tfQosOpen, setTfQosOpen] = useState(false);
  const [navigationNotice, setNavigationNotice] = useState("");
  const [activationPending, setActivationPending] = useState(false);
  const activationPendingRef = useRef(false);
  const loadedAnalysis = useRef(null);
  const focusedIncident = useRef(null);
  const userDismissedIncident = useRef(false);
  const selectedIncidentIdRef = useRef("");
  const handledNavigationTokenRef = useRef(null);
  const pendingJumpTopicRef = useRef(null);
  const navigationFallbackIntervalRef = useRef(null);
  const signalsSectionRef = useRef(null);

  const isPendingNavigationForDataset = Boolean(
    navigationTarget &&
      (!navigationTarget.datasetId || navigationTarget.datasetId === selected) &&
      navigationTarget.token !== handledNavigationTokenRef.current,
  );
  const pendingNavigationRef = useRef(isPendingNavigationForDataset);
  pendingNavigationRef.current = isPendingNavigationForDataset;

  function clearIncident(dismissed = false) {
    userDismissedIncident.current = dismissed;
    selectedIncidentIdRef.current = "";
    focusedIncident.current = null;
    setIncidentPlotHints([]);
    setIncidentId("");
    setIncident(null);
    setMemberOffset(0);
    setEvidenceTarget(null);
  }
  function selectIncident(id) {
    userDismissedIncident.current = false;
    selectedIncidentIdRef.current = id;
    if (id === incidentId) {
      setError("");
      setEvidenceTarget(null);
      if (memberOffset !== 0) setMemberOffset(0);
      return;
    }
    focusedIncident.current = null;
    setIncidentPlotHints([]);
    setError("");
    setCaseId("");
    setIncident(null);
    setIncidentId(id);
    setMemberOffset(0);
    setEvidenceTarget(null);
  }
  function handleFirstIncident(id) {
    if (
      !id ||
      userDismissedIncident.current ||
      pendingNavigationRef.current ||
      selectedIncidentIdRef.current ||
      incidentId ||
      caseId
    )
      return;
    selectIncident(id);
  }

  function jumpToInterval({ startS, endS, topic = null, scroll = false }) {
    if (!detail || !Number.isFinite(Number(startS))) return;
    const maxDur = Number.isFinite(detail.duration_s) ? detail.duration_s : 0;
    const rawStart = Math.max(0, Math.min(maxDur, Number(startS)));
    const rawEnd =
      endS != null && Number.isFinite(Number(endS))
        ? Math.max(rawStart, Math.min(maxDur, Number(endS)))
        : rawStart;
    const span = rawEnd - rawStart;
    const pad = maxDur <= 0 ? 0 : Math.min(10, Math.max(1, span * 0.5));
    let winStart = Math.max(0, rawStart - pad);
    let winEnd = Math.min(maxDur, rawEnd + pad);
    if (maxDur > 0 && winEnd <= winStart) {
      winStart = Math.max(0, rawStart - 0.5);
      winEnd = Math.min(maxDur, Math.max(winStart + 0.001, rawEnd + 0.5));
    }
    winStart = Math.round(winStart * 1000) / 1000;
    winEnd = Math.round(winEnd * 1000) / 1000;
    const nextCursor = Math.max(winStart, Math.min(winEnd, rawStart));

    setError("");
    setCaseId("");
    clearIncident(true);
    pendingJumpTopicRef.current = topic || null;
    setWindow([winStart, winEnd]);
    setDraft([winStart, winEnd]);
    setCursor(nextCursor);
    if (scroll) {
      signalsSectionRef.current?.scrollIntoView?.({
        behavior: "smooth",
        block: "start",
      });
    }
  }

  function resetEvidence() {
    loadedAnalysis.current = null;
    pendingJumpTopicRef.current = null;
    navigationFallbackIntervalRef.current = null;
    setDetail(null);
    setData(null);
    setWindow(null);
    setDraft([0, 10]);
    setCursor(0);
    setPlots([]);
    setError("");
    setNavigationNotice("");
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
    if (!active || !selected) {
      activationPendingRef.current = false;
      setActivationPending(false);
      return;
    }
    if (recordingStatus === "not_analyzed" && refresh === 0) {
      resetEvidence();
      setNotAnalyzed(true);
      activationPendingRef.current = false;
      setActivationPending(false);
      return;
    }
    if (recordingStatus === "stale" && refresh === 0) {
      resetEvidence();
      activationPendingRef.current = false;
      setActivationPending(false);
      return;
    }
    const controller = new AbortController();
    activationPendingRef.current = true;
    setActivationPending(true);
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
        if (loadedAnalysis.current === identity) {
          activationPendingRef.current = false;
          setActivationPending(false);
          return;
        }
        resetEvidence();
        loadedAnalysis.current = identity;
        setNotAnalyzed(false);
        setDetail(body);
        const bounds = [0, body.duration_s];
        setDraft(bounds);
        setWindow(bounds);
        setCursor(0);
        activationPendingRef.current = false;
        setActivationPending(false);
      })
      .catch((reason) => {
        if (!controller.signal.aborted) {
          resetEvidence();
          if (reason.status === 404) {
            setNotAnalyzed(true);
          } else {
            setError(reason.message);
          }
          activationPendingRef.current = false;
          setActivationPending(false);
        }
      });
    return () => controller.abort();
  }, [selected, apiUrl, active, refresh, recordingStatus]);

  useEffect(() => {
    if (!incidentId || !detail || detail.dataset_id !== selected) return;
    const controller = new AbortController();
    const query = new URLSearchParams({
      analysis_id: detail.analysis_id,
      member_offset: memberOffset,
    });
    get(
      `${apiUrl}/api/investigations/${encodeURIComponent(selected)}/incidents/${encodeURIComponent(incidentId)}?${query}`,
      controller.signal,
    )
      .then((body) => {
        if (
          controller.signal.aborted ||
          body.analysis_id !== detail.analysis_id ||
          body.incident_id !== incidentId
        )
          return;
        navigationFallbackIntervalRef.current = null;
        setIncident(body);
        const identity = `${detail.analysis_id}:${incidentId}`;
        // Warning pages change the explanation, not the selected time or plots.
        if (focusedIncident.current !== identity) {
          focusedIncident.current = identity;
          setIncidentPlotHints(body.plot_hints || []);
          const nextStart = body.display_start_s ?? body.start_s ?? 0;
          const nextEnd =
            body.display_end_s ?? body.end_s ?? detail.duration_s;
          setWindow([nextStart, nextEnd]);
          setDraft([nextStart, nextEnd]);
          setCursor(body.focus_s ?? nextStart);
        }
      })
      .catch((reason) => {
        if (controller.signal.aborted) return;
        if (reason.status === 404 && navigationFallbackIntervalRef.current) {
          const fallback = navigationFallbackIntervalRef.current;
          navigationFallbackIntervalRef.current = null;
          setNavigationNotice(
            "The linked incident is no longer present in this analysis. Showing its time window instead.",
          );
          jumpToInterval({ ...fallback, scroll: false });
          return;
        }
        setError(reason.message);
      });
    return () => controller.abort();
  }, [incidentId, memberOffset, detail, selected, apiUrl]);

  useEffect(() => {
    if (
      !active ||
      !detail ||
      detail.dataset_id !== selected ||
      activationPending ||
      activationPendingRef.current
    )
      return;
    if (
      !navigationTarget ||
      (navigationTarget.datasetId && navigationTarget.datasetId !== selected) ||
      navigationTarget.token === handledNavigationTokenRef.current
    ) {
      return;
    }

    handledNavigationTokenRef.current = navigationTarget.token;
    pendingNavigationRef.current = false;

    const analysisMismatch = Boolean(
      navigationTarget.analysisId &&
        detail.analysis_id &&
        navigationTarget.analysisId !== detail.analysis_id,
    );

    if (analysisMismatch) {
      setNavigationNotice(
        "This recording was re-analyzed since the link was created. Showing best-effort location.",
      );
      if (navigationTarget.startS != null) {
        jumpToInterval({
          startS: navigationTarget.startS,
          endS: navigationTarget.endS,
          topic: navigationTarget.topic || null,
          scroll: false,
        });
      } else if (navigationTarget.incidentId) {
        navigationFallbackIntervalRef.current = null;
        selectIncident(navigationTarget.incidentId);
      }
    } else {
      setNavigationNotice("");
      if (navigationTarget.incidentId) {
        navigationFallbackIntervalRef.current =
          navigationTarget.startS != null
            ? {
                startS: navigationTarget.startS,
                endS: navigationTarget.endS,
                topic: navigationTarget.topic || null,
              }
            : null;
        if (navigationTarget.incidentId === incidentId && incident) {
          setError("");
          setEvidenceTarget(null);
          setMemberOffset(0);
          const nextStart = incident.display_start_s ?? incident.start_s ?? 0;
          const nextEnd =
            incident.display_end_s ?? incident.end_s ?? detail.duration_s;
          setWindow([nextStart, nextEnd]);
          setDraft([nextStart, nextEnd]);
          setCursor(incident.focus_s ?? nextStart);
        } else {
          selectIncident(navigationTarget.incidentId);
        }
      } else if (navigationTarget.startS != null) {
        jumpToInterval({
          startS: navigationTarget.startS,
          endS: navigationTarget.endS,
          topic: navigationTarget.topic || null,
          scroll: false,
        });
      }
    }

    onNavigationHandled?.(navigationTarget.token);
  }, [
    navigationTarget,
    detail,
    selected,
    active,
    activationPending,
    incidentId,
    incident,
    onNavigationHandled,
  ]);

  const targetSignalKey = evidenceTarget?.field
    ? `${evidenceTarget.topic}\0${evidenceTarget.field}`
    : "";

  useEffect(() => {
    setData(null);
    if (!detail || detail.dataset_id !== selected || !window) return;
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
        const jumpTopic = pendingJumpTopicRef.current;
        if (jumpTopic) {
          pendingJumpTopicRef.current = null;
          const matching = body.series
            .map((s, idx) => (s.topic === jumpTopic ? idx : -1))
            .filter((idx) => idx >= 0);
          if (matching.length > 0) {
            const fallback = desired
              .map((field, i) => {
                const topic = study?.topics?.[i];
                const index = body.series.findIndex(
                  (s) => s.field === field && (!topic || s.topic === topic),
                );
                return index >= 0 ? index : 0;
              })
              .filter((idx) => !matching.includes(idx));
            setPlots([...matching, ...fallback].slice(0, 3));
            return;
          }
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
    !detail && (notAnalyzed || (recordingStatus === "not_analyzed" && refresh === 0));
  const isStale =
    !detail &&
    ((recordingStatus === "stale" && refresh === 0) || /stale/i.test(error));
  const mountPrep = Boolean((active || hasActivated) && selected && !readOnly);
  const showInlinePrep = Boolean(mountPrep && (needsInitialAnalysis || isStale));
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
          <p>
            Select an incident or choose a time range to inspect signals and
            source samples.
          </p>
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
          {navigationNotice && (
            <div className="recording-nav-notice" role="status">
              <span>{navigationNotice}</span>
              <button
                type="button"
                className="recording-nav-dismiss"
                onClick={() => setNavigationNotice("")}
              >
                Dismiss
              </button>
            </div>
          )}
          <div className="recording-summary">
            <span>Duration · {number(detail.duration_s)} s</span>
            <span>{number(detail.message_count)} messages</span>
            <span>
              {detail.verified_previews}/{detail.preview_count} previews
              verified
            </span>
            <span>{detail.extraction_errors} extraction errors</span>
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
                      Select an incident on the left to review its measurements,
                      possible explanations, and next checks.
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
                <p className="recording-muted">
                  {incidentId
                    ? "The time range includes the selected incident and surrounding context."
                    : "Choose a time range to compare signals and inspect saved samples."}
                </p>
              </div>
              {detail.cases.length > 0 && (
                <label className="recording-select">
                  Reviewed examples
                  <select
                    value={caseId}
                    onChange={(e) => chooseCase(e.target.value)}
                  >
                    <option value="">
                      Choose a reviewed example (optional)
                    </option>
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
                        Window {number(window[0])}–{number(window[1])} s · Click
                        or drag a plot to scrub
                      </span>
                    </span>
                    <input
                      aria-label="Recorded time cursor"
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
                      Min–max &amp; mean (240 buckets)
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
                    <p className="recording-muted">
                      Up to six saved samples closest to {number(cursor)} s.
                      Click any sample to snap the cursor.
                    </p>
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
          <section
            className="recording-tfqos-section"
            aria-label="TF tree, ROS 2 QoS, and clock audit"
          >
            <button
              type="button"
              className="recording-tfqos-toggle"
              aria-expanded={tfQosOpen}
              aria-controls="recording-tfqos-body"
              onClick={() => setTfQosOpen((open) => !open)}
            >
              <span className="recording-tfqos-title">
                <span aria-hidden="true">{tfQosOpen ? "▾" : "▸"}</span> TF tree,
                ROS 2 QoS &amp; /clock audit
              </span>
              {detail.tf_qos_summary && (
                <span className="recording-tfqos-pills">
                  <span className="recording-tfqos-pill">
                    {detail.tf_qos_summary.tf_frame_count} frames ·{" "}
                    {detail.tf_qos_summary.tf_edge_count} edges
                  </span>
                  {detail.qos_applicability === "not_applicable" ? (
                    <span className="recording-tfqos-pill">
                      ROS 1 · DDS QoS not applicable
                    </span>
                  ) : detail.qos_applicability === "unknown" ? (
                    <span className="recording-tfqos-pill">
                      ROS 2 · QoS metadata unavailable
                    </span>
                  ) : detail.qos_applicability === "applicable" ? (
                    <span
                      className={`recording-tfqos-pill${detail.tf_qos_summary.qos_warning_count > 0 ? " is-warn" : ""}`}
                    >
                      {detail.tf_qos_summary.qos_warning_count > 0
                        ? `${detail.tf_qos_summary.qos_warning_count} QoS ${detail.tf_qos_summary.qos_warning_count === 1 ? "warning" : "warnings"}`
                        : "0 QoS warnings observed"}
                    </span>
                  ) : null}
                  {detail.tf_qos_summary.total_warning_count > 0 && (
                    <span className="recording-tfqos-pill is-warn">
                      {detail.tf_qos_summary.total_warning_count}{" "}
                      {detail.tf_qos_summary.total_warning_count === 1
                        ? "warning"
                        : "warnings"}
                    </span>
                  )}
                </span>
              )}
            </button>
            {tfQosOpen && (
              <div id="recording-tfqos-body" className="recording-tfqos-body">
                <TfQosPanel
                  apiUrl={apiUrl}
                  datasetId={selected}
                  analysisId={detail.analysis_id}
                  active={Boolean(active && tfQosOpen)}
                  onJumpToInterval={(target) =>
                    jumpToInterval({ ...target, scroll: true })
                  }
                />
              </div>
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
