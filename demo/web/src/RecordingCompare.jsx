import { useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowsLeftRightIcon,
  ArrowSquareOutIcon,
  CheckCircleIcon,
  CheckIcon,
  CopyIcon,
  QuestionIcon,
  SlidersHorizontalIcon,
  WarningIcon,
} from "@phosphor-icons/react";
import { capability } from "./DatasetContext";
import "./RecordingCompare.css";

const CURATED_PRESETS = [
  {
    id: "tum-sitting-walking",
    label: "TUM RGB-D Sitting → Walking",
    baseline: "tum_rgbd_sitting_xyz",
    candidate: "tum_rgbd_walking_xyz",
  },
  {
    id: "lilocbench-static-dynamics",
    label: "LILocBench Static → Dynamics",
    baseline: "lilocbench_static_0",
    candidate: "lilocbench_dynamics_0",
  },
  {
    id: "lilocbench-static-changed",
    label: "LILocBench Static → Changed",
    baseline: "lilocbench_static_0",
    candidate: "lilocbench_lt_changes_0",
  },
];

const DEFAULT_THRESHOLDS = {
  rateDropRatio: "0.2",
  gapIncreaseRatio: "1.5",
  minGapIncreaseMs: "25",
};

function validateThreshold(
  raw,
  { label, min = 0, max = Infinity, exclusiveMin = false },
) {
  const trimmed = String(raw ?? "").trim();
  if (trimmed === "") {
    return {
      value: null,
      error: `${label} is required (${exclusiveMin ? `> ${min}` : min} to ${max}).`,
    };
  }
  const num = Number(trimmed);
  if (!Number.isFinite(num)) {
    return {
      value: null,
      error: `${label} must be a valid number.`,
    };
  }
  if (exclusiveMin ? num <= min : num < min) {
    return {
      value: null,
      error: exclusiveMin
        ? `${label} must be greater than ${min}.`
        : `${label} must be at least ${min}.`,
    };
  }
  if (num > max) {
    return {
      value: null,
      error: `${label} must be at most ${max}.`,
    };
  }
  return { value: num, error: "" };
}

function formatDuration(seconds) {
  if (!Number.isFinite(seconds)) return "—";
  if (seconds < 60) return `${seconds.toFixed(1)} s`;
  const mins = Math.floor(seconds / 60);
  const rem = seconds - mins * 60;
  return `${mins}m ${rem.toFixed(1)}s`;
}

function formatNumber(value, decimals = 2) {
  if (!Number.isFinite(value)) return "—";
  return value.toFixed(decimals);
}

function formatRate(value) {
  return Number.isFinite(value) ? `${value.toFixed(2)} Hz` : "—";
}

function formatGapMs(value) {
  return Number.isFinite(value) ? `${value.toFixed(1)} ms` : "—";
}

function formatSignedPercent(ratio) {
  if (!Number.isFinite(ratio)) return "—";
  const pct = ratio * 100;
  const sign = pct > 0 ? "+" : "";
  return `${sign}${pct.toFixed(1)}%`;
}

function formatPerMin(value) {
  return Number.isFinite(value) ? `${value.toFixed(2)}/min` : "—";
}

function formatSignedCount(value) {
  if (!Number.isFinite(value)) return "—";
  return value > 0 ? `+${value}` : `${value}`;
}

function formatSignedRate(value) {
  if (!Number.isFinite(value)) return "—";
  const sign = value > 0 ? "+" : "";
  return `${sign}${value.toFixed(2)}/min`;
}

function formatMetricValue(value, unit) {
  if (!Number.isFinite(value)) return "—";
  const formatted = Math.abs(value) >= 100 ? value.toFixed(1) : value.toFixed(3);
  return unit ? `${formatted} ${unit}` : formatted;
}

function statusPillTone(status) {
  const normalized = String(status || "").toUpperCase();
  if (normalized === "PASS" || normalized === "OK") return "ok";
  if (normalized === "REGRESSION" || normalized === "ERROR") return "bad";
  if (normalized === "INCONCLUSIVE" || normalized === "WARN") return "warn";
  return "";
}

function severityTone(severity) {
  const normalized = String(severity || "").toLowerCase();
  if (normalized === "error") return "bad";
  if (normalized === "warn") return "warn";
  return "";
}

function changeTone(change) {
  if (change === "new" || change === "increased") return "bad";
  if (change === "resolved" || change === "decreased") return "ok";
  return "";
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

function VerdictIcon({ status }) {
  if (status === "PASS") {
    return <CheckCircleIcon size={16} aria-hidden="true" focusable="false" />;
  }
  if (status === "REGRESSION") {
    return <WarningIcon size={16} aria-hidden="true" focusable="false" />;
  }
  return <QuestionIcon size={16} aria-hidden="true" focusable="false" />;
}

export default function RecordingCompare({
  apiUrl,
  datasets = [],
  datasetsLoaded = true,
  active = false,
  onOpenRecording,
}) {
  const readyDatasets = useMemo(
    () =>
      (datasets || []).filter((dataset) =>
        ["ready", "limited"].includes(capability(dataset, "recordings")),
      ),
    [datasets],
  );

  const availablePresets = useMemo(() => {
    const idSet = new Set(readyDatasets.map((d) => d.dataset_id));
    return CURATED_PRESETS.filter(
      (preset) => idSet.has(preset.baseline) && idSet.has(preset.candidate),
    );
  }, [readyDatasets]);

  const [baseline, setBaseline] = useState("");
  const [candidate, setCandidate] = useState("");
  const [thresholdsOpen, setThresholdsOpen] = useState(false);
  const [rateDropRatio, setRateDropRatio] = useState(
    DEFAULT_THRESHOLDS.rateDropRatio,
  );
  const [gapIncreaseRatio, setGapIncreaseRatio] = useState(
    DEFAULT_THRESHOLDS.gapIncreaseRatio,
  );
  const [minGapIncreaseMs, setMinGapIncreaseMs] = useState(
    DEFAULT_THRESHOLDS.minGapIncreaseMs,
  );

  const [comparison, setComparison] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [reloadNonce, setReloadNonce] = useState(0);

  const [copyBusy, setCopyBusy] = useState(false);
  const [copyStatus, setCopyStatus] = useState("");
  const [copyIsError, setCopyIsError] = useState(false);
  const [copyStale, setCopyStale] = useState(false);
  const [markdownFallback, setMarkdownFallback] = useState("");
  const copyTimerRef = useRef(null);
  const markdownAbortRef = useRef(null);

  useEffect(() => {
    return () => {
      if (copyTimerRef.current) window.clearTimeout(copyTimerRef.current);
      markdownAbortRef.current?.abort();
    };
  }, []);

  // Ensure baseline & candidate default cleanly to distinct ready datasets (preferring a curated preset).
  useEffect(() => {
    if (readyDatasets.length < 2) {
      setBaseline("");
      setCandidate("");
      setComparison(null);
      return;
    }
    const idSet = new Set(readyDatasets.map((d) => d.dataset_id));
    const hasValidPair =
      idSet.has(baseline) && idSet.has(candidate) && baseline !== candidate;
    if (hasValidPair) return;

    if (availablePresets.length > 0) {
      setBaseline(availablePresets[0].baseline);
      setCandidate(availablePresets[0].candidate);
      return;
    }
    setBaseline(readyDatasets[0].dataset_id);
    setCandidate(readyDatasets[1].dataset_id);
  }, [readyDatasets, availablePresets, baseline, candidate]);

  const thresholdValidation = useMemo(() => {
    const rate = validateThreshold(rateDropRatio, {
      label: "Rate drop warn",
      min: 0,
      max: 1,
    });
    const gapRatio = validateThreshold(gapIncreaseRatio, {
      label: "Gap ratio warn",
      min: 0,
      max: 100,
      exclusiveMin: true,
    });
    const minGapMs = validateThreshold(minGapIncreaseMs, {
      label: "Min gap increase ms",
      min: 0,
      max: 60000,
    });
    return {
      rate,
      gapRatio,
      minGapMs,
      hasError: Boolean(rate.error || gapRatio.error || minGapMs.error),
    };
  }, [rateDropRatio, gapIncreaseRatio, minGapIncreaseMs]);

  const hasThresholdError = thresholdValidation.hasError;

  const queryParams = useMemo(() => {
    if (!baseline || !candidate || baseline === candidate || hasThresholdError) {
      return "";
    }
    const params = new URLSearchParams({
      baseline,
      candidate,
      rate_drop_ratio: String(thresholdValidation.rate.value),
      gap_increase_ratio: String(thresholdValidation.gapRatio.value),
      min_gap_increase_ms: String(thresholdValidation.minGapMs.value),
    });
    return params.toString();
  }, [baseline, candidate, hasThresholdError, thresholdValidation]);

  useEffect(() => {
    markdownAbortRef.current?.abort();
    markdownAbortRef.current = null;
    if (copyTimerRef.current) {
      window.clearTimeout(copyTimerRef.current);
      copyTimerRef.current = null;
    }
    setCopyBusy(false);
    setCopyStatus("");
    setCopyIsError(false);
    setCopyStale(false);
    setMarkdownFallback("");
  }, [queryParams]);

  useEffect(() => {
    if (!active || !queryParams || readyDatasets.length < 2) {
      setLoading(false);
      if (hasThresholdError) {
        setComparison(null);
        setError("");
      }
      return;
    }
    const controller = new AbortController();
    setLoading(true);
    setError("");
    setCopyStatus("");
    setCopyIsError(false);
    setCopyStale(false);
    setMarkdownFallback("");

    fetch(`${apiUrl}/api/investigations/compare?${queryParams}`, {
      signal: controller.signal,
    })
      .then(async (response) => {
        const body = await response.json().catch(() => ({}));
        if (!response.ok) {
          throw new Error(
            formatErrorDetail(
              body.detail,
              `Comparison failed (HTTP ${response.status})`,
            ),
          );
        }
        return body;
      })
      .then((payload) => {
        if (!controller.signal.aborted) {
          setComparison(payload);
          setLoading(false);
        }
      })
      .catch((reason) => {
        if (controller.signal.aborted) return;
        setComparison(null);
        setError(reason.message || "Could not load recording comparison.");
        setLoading(false);
      });

    return () => controller.abort();
  }, [
    active,
    apiUrl,
    queryParams,
    readyDatasets.length,
    hasThresholdError,
    reloadNonce,
  ]);

  const handleBaselineChange = (nextBaseline) => {
    setBaseline(nextBaseline);
    if (nextBaseline === candidate) {
      const replacement = readyDatasets.find(
        (d) => d.dataset_id !== nextBaseline,
      );
      if (replacement) setCandidate(replacement.dataset_id);
    }
  };

  const handleCandidateChange = (nextCandidate) => {
    setCandidate(nextCandidate);
    if (nextCandidate === baseline) {
      const replacement = readyDatasets.find(
        (d) => d.dataset_id !== nextCandidate,
      );
      if (replacement) setBaseline(replacement.dataset_id);
    }
  };

  const handleSwap = () => {
    if (!baseline || !candidate) return;
    setBaseline(candidate);
    setCandidate(baseline);
  };

  const handleResetThresholds = () => {
    setRateDropRatio(DEFAULT_THRESHOLDS.rateDropRatio);
    setGapIncreaseRatio(DEFAULT_THRESHOLDS.gapIncreaseRatio);
    setMinGapIncreaseMs(DEFAULT_THRESHOLDS.minGapIncreaseMs);
  };

  const handleCopyMarkdown = async () => {
    if (hasThresholdError || !queryParams || !comparison || error || loading)
      return;
    markdownAbortRef.current?.abort();
    const controller = new AbortController();
    markdownAbortRef.current = controller;
    if (copyTimerRef.current) {
      window.clearTimeout(copyTimerRef.current);
      copyTimerRef.current = null;
    }
    setCopyBusy(true);
    setCopyStatus("");
    setCopyIsError(false);
    setCopyStale(false);
    setMarkdownFallback("");
    try {
      const markdownParams = new URLSearchParams(queryParams);
      if (comparison.baseline?.analysis_id) {
        markdownParams.set(
          "baseline_analysis_id",
          comparison.baseline.analysis_id,
        );
      }
      if (comparison.candidate?.analysis_id) {
        markdownParams.set(
          "candidate_analysis_id",
          comparison.candidate.analysis_id,
        );
      }
      const response = await fetch(
        `${apiUrl}/api/investigations/compare/markdown?${markdownParams.toString()}`,
        { signal: controller.signal },
      );
      const text = await response.text();
      if (controller.signal.aborted) return;
      if (!response.ok) {
        let detail = `Could not generate Markdown report (HTTP ${response.status})`;
        try {
          const parsed = JSON.parse(text);
          if (parsed?.detail != null) {
            detail = formatErrorDetail(parsed.detail, detail);
          }
        } catch {
          /* plain text error */
        }
        const errorCode = response.headers?.get?.("x-error-code") || "";
        const isAnalysisChanged =
          response.status === 409 &&
          (errorCode === "analysis_changed" ||
            /analysis changed/i.test(detail));
        if (isAnalysisChanged) {
          setCopyStale(true);
          throw new Error(
            "A recording was rebuilt since this comparison loaded. Reload the comparison before exporting Markdown.",
          );
        }
        throw new Error(detail);
      }

      if (navigator?.clipboard?.writeText) {
        try {
          await navigator.clipboard.writeText(text);
          if (controller.signal.aborted) return;
          setCopyIsError(false);
          setCopyStatus("Markdown report copied to clipboard.");
          if (copyTimerRef.current) window.clearTimeout(copyTimerRef.current);
          copyTimerRef.current = window.setTimeout(
            () => setCopyStatus(""),
            4000,
          );
          return;
        } catch {
          if (controller.signal.aborted) return;
          /* Fall back to manual preview/download below */
        }
      }
      setCopyIsError(false);
      setMarkdownFallback(text);
      setCopyStatus(
        "Clipboard access unavailable. Copy or download the Markdown report below.",
      );
    } catch (reason) {
      if (controller.signal.aborted || reason?.name === "AbortError") return;
      setCopyIsError(true);
      setCopyStatus(reason.message || "Could not export Markdown report.");
    } finally {
      if (markdownAbortRef.current === controller) {
        markdownAbortRef.current = null;
        setCopyBusy(false);
      }
    }
  };

  const handleDownloadMarkdown = () => {
    if (!markdownFallback) return;
    const safeBaseline = String(baseline || "baseline").replace(
      /[^A-Za-z0-9._-]+/g,
      "_",
    );
    const safeCandidate = String(candidate || "candidate").replace(
      /[^A-Za-z0-9._-]+/g,
      "_",
    );
    const blob = new Blob([markdownFallback], {
      type: "text/markdown;charset=utf-8",
    });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    try {
      link.href = url;
      link.download = `comparison-${safeBaseline}-vs-${safeCandidate}.md`;
      document.body.appendChild(link);
      link.click();
      link.remove();
    } finally {
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    }
  };

  const topicRows = useMemo(() => {
    if (!comparison?.topics) return [];
    const missing = (comparison.topics.missing || []).map((item) => ({
      kind: "missing",
      topic: item.topic,
      baselineRate: item.baseline_rate_hz,
      candidateRate: null,
      rateDeltaRatio: -1,
      baselineGapMs: null,
      candidateGapMs: null,
      gapRatio: null,
      regressed: true,
      reasons: [
        `Missing in candidate (baseline had ${item.baseline_message_count ?? 0} messages)`,
      ],
    }));
    const matched = (comparison.topics.matched || []).map((item) => ({
      kind: item.regressed ? "regressed" : "matched",
      topic: item.topic,
      baselineRate: item.baseline_rate_hz,
      candidateRate: item.candidate_rate_hz,
      rateDeltaRatio: item.rate_delta_ratio,
      baselineGapMs: item.baseline_max_gap_ms,
      candidateGapMs: item.candidate_max_gap_ms,
      gapRatio: item.gap_ratio,
      regressed: Boolean(item.regressed),
      reasons: item.reasons || [],
    }));
    const added = (comparison.topics.added || []).map((item) => ({
      kind: "added",
      topic: item.topic,
      baselineRate: null,
      candidateRate: item.candidate_rate_hz,
      rateDeltaRatio: null,
      baselineGapMs: null,
      candidateGapMs: null,
      gapRatio: null,
      regressed: false,
      reasons: [
        `Added in candidate (${item.candidate_message_count ?? 0} messages)`,
      ],
    }));
    const sortedMatched = [
      ...matched.filter((row) => row.regressed),
      ...matched.filter((row) => !row.regressed),
    ];
    return [...missing, ...sortedMatched, ...added];
  }, [comparison]);

  if (readyDatasets.length < 2) {
    return (
      <section
        className="recording-compare"
        aria-label="Side-by-side recording comparison"
      >
        <div className="compare-heading">
          <div>
            <h2>Compare Recordings</h2>
            <p className="compare-subtitle">
              Side-by-side topic timing, semantic incident rates, and domain
              metric shifts between two prepared recordings.
            </p>
          </div>
        </div>
        {!datasetsLoaded ? (
          <p className="compare-loading" role="status">
            Loading prepared recordings…
          </p>
        ) : (
          <div className="compare-empty" role="status">
            <p>
              At least two prepared recordings are required for side-by-side
              comparison. Currently {readyDatasets.length} prepared recording
              {readyDatasets.length === 1 ? " is" : "s are"} available.
            </p>
          </div>
        )}
      </section>
    );
  }

  const incidentGroups = comparison?.incidents?.groups || [];
  const degradedMetrics = comparison?.domain_metrics?.degraded || [];
  const matchedMetrics = comparison?.domain_metrics?.matched || [];
  const comparability = comparison?.comparability || null;
  const counts = comparison?.counts || null;

  return (
    <section
      className="recording-compare"
      aria-label="Side-by-side recording comparison"
    >
      <div className="compare-heading">
        <div>
          <h2>Compare Recordings</h2>
          <p className="compare-subtitle">
            Diff topic rates, inter-message gaps, semantic incident groups, and
            domain metrics across two prepared recordings.
          </p>
        </div>
        <div className="compare-heading-actions">
          <button
            type="button"
            className="compare-action-btn"
            onClick={handleCopyMarkdown}
            disabled={
              copyBusy ||
              hasThresholdError ||
              !queryParams ||
              !comparison ||
              Boolean(error) ||
              loading
            }
          >
            {copyStatus.includes("copied") ? (
              <CheckIcon size={16} aria-hidden="true" focusable="false" />
            ) : (
              <CopyIcon size={16} aria-hidden="true" focusable="false" />
            )}
            {copyBusy ? "Generating…" : "Copy Markdown report"}
          </button>
        </div>
      </div>

      {availablePresets.length > 0 && (
        <div className="compare-presets" role="group" aria-label="Curated comparison presets">
          <span className="compare-presets-label">Presets</span>
          <div className="compare-preset-chips">
            {availablePresets.map((preset) => {
              const isSelected =
                baseline === preset.baseline && candidate === preset.candidate;
              return (
                <button
                  key={preset.id}
                  type="button"
                  className="compare-preset-chip"
                  aria-pressed={isSelected}
                  onClick={() => {
                    setBaseline(preset.baseline);
                    setCandidate(preset.candidate);
                  }}
                >
                  {preset.label}
                </button>
              );
            })}
          </div>
        </div>
      )}

      <div className="compare-controls-card">
        <div className="compare-pickers">
          <label className="compare-field">
            <span>Baseline recording</span>
            <select
              aria-label="Baseline recording"
              value={baseline}
              onChange={(event) => handleBaselineChange(event.target.value)}
            >
              {readyDatasets.map((dataset) => (
                <option key={dataset.dataset_id} value={dataset.dataset_id}>
                  {dataset.name || dataset.dataset_id}
                </option>
              ))}
            </select>
          </label>

          <button
            type="button"
            className="compare-swap-btn"
            aria-label="Swap baseline and candidate"
            onClick={handleSwap}
            title="Swap baseline and candidate"
          >
            <ArrowsLeftRightIcon size={18} aria-hidden="true" focusable="false" />
            <span>Swap</span>
          </button>

          <label className="compare-field">
            <span>Candidate recording</span>
            <select
              aria-label="Candidate recording"
              value={candidate}
              onChange={(event) => handleCandidateChange(event.target.value)}
            >
              {readyDatasets.map((dataset) => (
                <option key={dataset.dataset_id} value={dataset.dataset_id}>
                  {dataset.name || dataset.dataset_id}
                </option>
              ))}
            </select>
          </label>

          <button
            type="button"
            className="compare-thresholds-toggle"
            aria-expanded={thresholdsOpen}
            aria-controls="compare-thresholds-panel"
            onClick={() => setThresholdsOpen((open) => !open)}
          >
            <SlidersHorizontalIcon size={16} aria-hidden="true" focusable="false" />
            <span>Thresholds</span>
          </button>
        </div>

        <div
          id="compare-thresholds-panel"
          className="compare-thresholds"
          hidden={!thresholdsOpen}
        >
          <label className="compare-threshold-field">
            <span>Rate drop warn</span>
            <input
              type="number"
              min="0"
              max="1"
              step="0.05"
              value={rateDropRatio}
              aria-invalid={Boolean(thresholdValidation.rate.error)}
              aria-describedby={
                thresholdValidation.rate.error
                  ? "compare-rate-drop-error"
                  : undefined
              }
              onChange={(event) => setRateDropRatio(event.target.value)}
            />
            <small>Fraction (0.2 = 20% drop)</small>
            {thresholdValidation.rate.error && (
              <small
                id="compare-rate-drop-error"
                className="compare-threshold-error"
                role="alert"
              >
                {thresholdValidation.rate.error}
              </small>
            )}
          </label>
          <label className="compare-threshold-field">
            <span>Gap ratio warn</span>
            <input
              type="number"
              min="0.1"
              max="100"
              step="0.1"
              value={gapIncreaseRatio}
              aria-invalid={Boolean(thresholdValidation.gapRatio.error)}
              aria-describedby={
                thresholdValidation.gapRatio.error
                  ? "compare-gap-ratio-error"
                  : undefined
              }
              onChange={(event) => setGapIncreaseRatio(event.target.value)}
            />
            <small>Multiplier (1.5 = 1.5× max gap)</small>
            {thresholdValidation.gapRatio.error && (
              <small
                id="compare-gap-ratio-error"
                className="compare-threshold-error"
                role="alert"
              >
                {thresholdValidation.gapRatio.error}
              </small>
            )}
          </label>
          <label className="compare-threshold-field">
            <span>Min gap increase ms</span>
            <input
              type="number"
              min="0"
              max="60000"
              step="5"
              value={minGapIncreaseMs}
              aria-invalid={Boolean(thresholdValidation.minGapMs.error)}
              aria-describedby={
                thresholdValidation.minGapMs.error
                  ? "compare-min-gap-error"
                  : undefined
              }
              onChange={(event) => setMinGapIncreaseMs(event.target.value)}
            />
            <small>Minimum delta to flag (ms)</small>
            {thresholdValidation.minGapMs.error && (
              <small
                id="compare-min-gap-error"
                className="compare-threshold-error"
                role="alert"
              >
                {thresholdValidation.minGapMs.error}
              </small>
            )}
          </label>
          <div className="compare-threshold-actions">
            <button
              type="button"
              className="compare-reset-btn"
              onClick={handleResetThresholds}
            >
              Reset defaults
            </button>
          </div>
        </div>
      </div>

      {hasThresholdError && !thresholdsOpen && (
        <div className="compare-error" role="alert">
          <p>
            One or more comparison thresholds are invalid. Open Thresholds to
            fix them.
          </p>
        </div>
      )}

      {copyStatus && (
        <div
          className={`compare-copy-status${copyIsError ? " is-error" : ""}`}
          role={copyIsError ? "alert" : "status"}
        >
          <p>{copyStatus}</p>
          {copyStale && (
            <div className="compare-markdown-fallback-actions">
              <button
                type="button"
                className="compare-action-btn"
                onClick={() => setReloadNonce((n) => n + 1)}
              >
                Reload comparison
              </button>
            </div>
          )}
          {markdownFallback && (
            <div className="compare-markdown-fallback">
              <div className="compare-markdown-fallback-actions">
                <button
                  type="button"
                  className="compare-action-btn"
                  onClick={handleDownloadMarkdown}
                >
                  Download .md
                </button>
                <button
                  type="button"
                  className="compare-reset-btn"
                  onClick={() => {
                    setMarkdownFallback("");
                    setCopyStatus("");
                    setCopyIsError(false);
                    setCopyStale(false);
                  }}
                >
                  Dismiss
                </button>
              </div>
              <textarea
                aria-label="Comparison Markdown report"
                readOnly
                rows={8}
                value={markdownFallback}
              />
            </div>
          )}
        </div>
      )}

      {loading && (
        <p className="compare-loading" role="status">
          Comparing prepared recordings…
        </p>
      )}

      {error && (
        <div className="compare-error" role="alert">
          <p>{error}</p>
        </div>
      )}

      {!loading && !error && !hasThresholdError && comparison && (
        <div className="compare-results">
          <section
            className="compare-verdict-banner"
            aria-label="Comparison verdict and comparability"
          >
            <div className="compare-verdict-header">
              <div className="compare-verdict-title">
                <span
                  className={`status-pill compare-verdict-pill ${statusPillTone(comparison.status)}`}
                >
                  <VerdictIcon status={comparison.status} />
                  {comparison.status}
                </span>
                <h3>
                  {comparison.baseline?.name || comparison.baseline?.dataset_id}{" "}
                  →{" "}
                  {comparison.candidate?.name ||
                    comparison.candidate?.dataset_id}
                </h3>
              </div>
              {counts && (
                <div className="compare-kpi-strip">
                  <span>
                    Matched topics: <strong>{counts.matched_topics}</strong>
                  </span>
                  <span>
                    Regressed topics: <strong>{counts.regressed_topics}</strong>
                  </span>
                  <span>
                    Missing / Added:{" "}
                    <strong>
                      {counts.missing_topics} / {counts.added_topics}
                    </strong>
                  </span>
                  <span>
                    Incidents:{" "}
                    <strong>
                      {counts.baseline_incidents} → {counts.candidate_incidents}{" "}
                      ({formatSignedCount(counts.incident_count_delta)})
                    </strong>
                  </span>
                  <span>
                    Degraded metrics:{" "}
                    <strong>{counts.degraded_domain_metrics}</strong>
                  </span>
                </div>
              )}
            </div>

            <div className="compare-run-cards">
              {[
                ["Baseline", comparison.baseline],
                ["Candidate", comparison.candidate],
              ].map(([roleLabel, run]) => (
                <article key={roleLabel} className="compare-run-card">
                  <div className="compare-run-card-head">
                    <span className="compare-run-role">{roleLabel}</span>
                    {run?.status === "limited" && (
                      <span className="status-pill warn">Limited</span>
                    )}
                  </div>
                  <strong>{run?.name || run?.dataset_id}</strong>
                  <dl className="compare-run-stats">
                    <div>
                      <dt>Duration</dt>
                      <dd>{formatDuration(run?.duration_s)}</dd>
                    </div>
                    <div>
                      <dt>Messages</dt>
                      <dd>
                        {Number.isFinite(run?.message_count)
                          ? run.message_count.toLocaleString()
                          : "—"}
                      </dd>
                    </div>
                    <div>
                      <dt>Topics</dt>
                      <dd>{run?.topic_count ?? "—"}</dd>
                    </div>
                    <div>
                      <dt>Incidents</dt>
                      <dd>{run?.incident_count ?? "—"}</dd>
                    </div>
                  </dl>
                </article>
              ))}
            </div>

            {comparability &&
              (!comparability.comparable ||
                (comparability.warnings &&
                  comparability.warnings.length > 0)) && (
                <div
                  className="compare-comparability-callout"
                  role="note"
                  aria-label="Comparability notes"
                >
                  <div className="compare-comparability-head">
                    <WarningIcon size={16} aria-hidden="true" focusable="false" />
                    <strong>Comparability context</strong>
                    {Number.isFinite(comparability.duration_ratio) && (
                      <span>
                        Duration ratio: {comparability.duration_ratio.toFixed(2)}×
                      </span>
                    )}
                    {Number.isFinite(comparability.shared_topic_ratio) && (
                      <span>
                        Shared topics:{" "}
                        {Math.round(comparability.shared_topic_ratio * 100)}%
                      </span>
                    )}
                  </div>
                  <ul>
                    {(comparability.warnings || []).map((warning, index) => (
                      <li key={index}>{warning}</li>
                    ))}
                  </ul>
                  <p className="compare-comparability-disclaimer">
                    Differences between runs with unequal durations, topic sets,
                    or environments may reflect scene or mission changes rather
                    than a software regression.
                  </p>
                </div>
              )}

            {comparison.reasons && comparison.reasons.length > 0 && (
              <div className="compare-reasons">
                <h4>Key findings ({comparison.reasons.length})</h4>
                <ul>
                  {comparison.reasons.map((reason, index) => (
                    <li key={index}>{reason}</li>
                  ))}
                </ul>
              </div>
            )}
          </section>

          <section
            className="compare-section"
            aria-labelledby="compare-topics-heading"
          >
            <div className="compare-section-head">
              <h3 id="compare-topics-heading">Topic Rate &amp; Gap Deltas</h3>
              <span className="compare-section-meta">
                {counts?.matched_topics ?? 0} matched ·{" "}
                {counts?.missing_topics ?? 0} missing ·{" "}
                {counts?.added_topics ?? 0} added
              </span>
            </div>
            {topicRows.length === 0 ? (
              <p className="compare-table-empty">No topics to compare.</p>
            ) : (
              <div className="compare-table-wrap">
                <table className="compare-table">
                  <thead>
                    <tr>
                      <th scope="col">Topic</th>
                      <th scope="col">State</th>
                      <th scope="col">Baseline rate</th>
                      <th scope="col">Candidate rate</th>
                      <th scope="col">Rate delta</th>
                      <th scope="col">Baseline max gap</th>
                      <th scope="col">Candidate max gap</th>
                      <th scope="col">Gap ratio</th>
                      <th scope="col">Details</th>
                    </tr>
                  </thead>
                  <tbody>
                    {topicRows.map((row) => (
                      <tr
                        key={`${row.kind}:${row.topic}`}
                        className={
                          row.regressed ? "compare-row-regressed" : undefined
                        }
                      >
                        <td>
                          <code>{row.topic}</code>
                        </td>
                        <td>
                          <span
                            className={`status-pill ${
                              row.kind === "missing" || row.kind === "regressed"
                                ? "bad"
                                : row.kind === "added"
                                  ? "warn"
                                  : "ok"
                            }`}
                          >
                            {row.kind === "missing"
                              ? "Missing"
                              : row.kind === "added"
                                ? "Added"
                                : row.kind === "regressed"
                                  ? "Regressed"
                                  : "OK"}
                          </span>
                        </td>
                        <td className="compare-num">
                          {formatRate(row.baselineRate)}
                        </td>
                        <td className="compare-num">
                          {formatRate(row.candidateRate)}
                        </td>
                        <td className="compare-num">
                          {formatSignedPercent(row.rateDeltaRatio)}
                        </td>
                        <td className="compare-num">
                          {formatGapMs(row.baselineGapMs)}
                        </td>
                        <td className="compare-num">
                          {formatGapMs(row.candidateGapMs)}
                        </td>
                        <td className="compare-num">
                          {Number.isFinite(row.gapRatio)
                            ? `${row.gapRatio.toFixed(2)}×`
                            : "—"}
                        </td>
                        <td className="compare-detail-cell">
                          {row.reasons.length > 0 ? row.reasons.join("; ") : "—"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section
            className="compare-section"
            aria-labelledby="compare-incidents-heading"
          >
            <div className="compare-section-head">
              <h3 id="compare-incidents-heading">
                Semantic Incident Group Deltas
              </h3>
              <span className="compare-section-meta">
                {incidentGroups.length} group
                {incidentGroups.length === 1 ? "" : "s"} ·{" "}
                {counts?.new_incident_groups ?? 0} new ·{" "}
                {counts?.resolved_incident_groups ?? 0} resolved
              </span>
            </div>
            {incidentGroups.length === 0 ? (
              <p className="compare-table-empty">
                No semantic incident groups recorded across these runs.
              </p>
            ) : (
              <div className="compare-table-wrap">
                <table className="compare-table">
                  <thead>
                    <tr>
                      <th scope="col">Change</th>
                      <th scope="col">Family / Warning</th>
                      <th scope="col">Topic</th>
                      <th scope="col">Severity</th>
                      <th scope="col">Baseline</th>
                      <th scope="col">Candidate</th>
                      <th scope="col">Delta</th>
                      <th scope="col">Inspect</th>
                    </tr>
                  </thead>
                  <tbody>
                    {incidentGroups.map((group) => (
                      <tr
                        key={`${group.family}:${group.event_type}:${group.domain}:${group.topic}:${group.severity}`}
                      >
                        <td>
                          <span
                            className={`status-pill ${changeTone(group.change)}`}
                          >
                            {group.change}
                          </span>
                        </td>
                        <td>
                          <div className="compare-incident-label">
                            <strong>{group.event_type}</strong>
                            <span>
                              {group.family} · {group.domain}
                            </span>
                          </div>
                        </td>
                        <td>
                          <code>{group.topic}</code>
                        </td>
                        <td>
                          <span
                            className={`status-pill ${severityTone(group.severity)}`}
                          >
                            {group.severity}
                          </span>
                        </td>
                        <td className="compare-num">
                          <div>{group.baseline_count}</div>
                          <small className="compare-rate-sub">
                            {formatPerMin(group.baseline_rate_per_min)}
                          </small>
                        </td>
                        <td className="compare-num">
                          <div>{group.candidate_count}</div>
                          <small className="compare-rate-sub">
                            {formatPerMin(group.candidate_rate_per_min)}
                          </small>
                        </td>
                        <td className="compare-num">
                          <div>{formatSignedCount(group.count_delta)}</div>
                          <small className="compare-rate-sub">
                            {formatSignedRate(group.rate_delta_per_min)}
                          </small>
                        </td>
                        <td>
                          <div className="compare-inspect-actions">
                            {group.baseline_sample && (
                              <button
                                type="button"
                                className="compare-open-btn"
                                onClick={() =>
                                  onOpenRecording?.({
                                    datasetId: comparison.baseline.dataset_id,
                                    analysisId: comparison.baseline.analysis_id,
                                    incidentId:
                                      group.baseline_sample.incident_id,
                                    startS: group.baseline_sample.start_s,
                                    endS: group.baseline_sample.end_s,
                                  })
                                }
                              >
                                Open baseline
                                <ArrowSquareOutIcon
                                  size={14}
                                  aria-hidden="true"
                                  focusable="false"
                                />
                              </button>
                            )}
                            {group.candidate_sample && (
                              <button
                                type="button"
                                className="compare-open-btn"
                                onClick={() =>
                                  onOpenRecording?.({
                                    datasetId: comparison.candidate.dataset_id,
                                    analysisId:
                                      comparison.candidate.analysis_id,
                                    incidentId:
                                      group.candidate_sample.incident_id,
                                    startS: group.candidate_sample.start_s,
                                    endS: group.candidate_sample.end_s,
                                  })
                                }
                              >
                                Open candidate
                                <ArrowSquareOutIcon
                                  size={14}
                                  aria-hidden="true"
                                  focusable="false"
                                />
                              </button>
                            )}
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section
            className="compare-section"
            aria-labelledby="compare-metrics-heading"
          >
            <div className="compare-section-head">
              <h3 id="compare-metrics-heading">Domain Metric Shifts</h3>
              <span className="compare-section-meta">
                {degradedMetrics.length} degraded · {matchedMetrics.length}{" "}
                matched
              </span>
            </div>
            {degradedMetrics.length === 0 ? (
              <p className="compare-table-empty">
                No degraded domain metrics detected between these runs.
              </p>
            ) : (
              <div className="compare-table-wrap">
                <table className="compare-table">
                  <thead>
                    <tr>
                      <th scope="col">Domain</th>
                      <th scope="col">Metric</th>
                      <th scope="col">Topic</th>
                      <th scope="col">Baseline</th>
                      <th scope="col">Candidate</th>
                      <th scope="col">Delta</th>
                      <th scope="col">Status</th>
                    </tr>
                  </thead>
                  <tbody>
                    {degradedMetrics.map((metric) => (
                      <tr
                        key={`deg:${metric.domain}:${metric.topic}:${metric.metric_name}`}
                        className="compare-row-regressed"
                      >
                        <td>{metric.domain}</td>
                        <td>
                          <code>{metric.metric_name}</code>
                        </td>
                        <td>
                          <code>{metric.topic || "—"}</code>
                        </td>
                        <td className="compare-num">
                          {formatMetricValue(metric.baseline_value, metric.unit)}
                        </td>
                        <td className="compare-num">
                          {formatMetricValue(
                            metric.candidate_value,
                            metric.unit,
                          )}
                        </td>
                        <td className="compare-num">
                          {Number.isFinite(metric.delta)
                            ? `${metric.delta > 0 ? "+" : ""}${formatNumber(metric.delta, 3)}`
                            : "—"}
                        </td>
                        <td>
                          <span className="status-pill bad">
                            {metric.baseline_status || "—"} →{" "}
                            {metric.candidate_status || "—"}
                          </span>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}

            {matchedMetrics.length > 0 && (
              <details className="compare-matched-metrics">
                <summary>
                  Show all {matchedMetrics.length} matched domain metric
                  {matchedMetrics.length === 1 ? "" : "s"}
                </summary>
                <div className="compare-table-wrap">
                  <table className="compare-table">
                    <thead>
                      <tr>
                        <th scope="col">Domain</th>
                        <th scope="col">Metric</th>
                        <th scope="col">Topic</th>
                        <th scope="col">Baseline</th>
                        <th scope="col">Candidate</th>
                        <th scope="col">Delta</th>
                        <th scope="col">Status</th>
                      </tr>
                    </thead>
                    <tbody>
                      {matchedMetrics.map((metric) => (
                        <tr
                          key={`all:${metric.domain}:${metric.topic}:${metric.metric_name}`}
                          className={
                            metric.status_degraded
                              ? "compare-row-regressed"
                              : undefined
                          }
                        >
                          <td>{metric.domain}</td>
                          <td>
                            <code>{metric.metric_name}</code>
                          </td>
                          <td>
                            <code>{metric.topic || "—"}</code>
                          </td>
                          <td className="compare-num">
                            {formatMetricValue(
                              metric.baseline_value,
                              metric.unit,
                            )}
                          </td>
                          <td className="compare-num">
                            {formatMetricValue(
                              metric.candidate_value,
                              metric.unit,
                            )}
                          </td>
                          <td className="compare-num">
                            {Number.isFinite(metric.delta)
                              ? `${metric.delta > 0 ? "+" : ""}${formatNumber(metric.delta, 3)}`
                              : "—"}
                          </td>
                          <td>
                            <span
                              className={`status-pill ${
                                metric.status_degraded
                                  ? "bad"
                                  : statusPillTone(metric.candidate_status)
                              }`}
                            >
                              {metric.baseline_status || "—"} →{" "}
                              {metric.candidate_status || "—"}
                            </span>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </details>
            )}
          </section>
        </div>
      )}
    </section>
  );
}
