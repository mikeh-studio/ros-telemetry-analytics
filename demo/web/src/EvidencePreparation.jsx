import { useEffect, useEffectEvent, useRef, useState } from "react";

export default function EvidencePreparation({
  apiUrl,
  datasetId,
  onComplete,
  needsInitialAnalysis = false,
  allowCompletedRecovery = true,
  variant = "header",
  label = "",
}) {
  const [attempt, setAttempt] = useState(0);
  const [job, setJob] = useState({ status: "checking" });
  const initialCompletionNotifiedRef = useRef(null);
  const notifyComplete = useEffectEvent(() => onComplete());
  const notifyInitialComplete = useEffectEvent(() => {
    if (
      allowCompletedRecovery &&
      (needsInitialAnalysis || label === "Refresh analysis") &&
      initialCompletionNotifiedRef.current !== datasetId
    ) {
      initialCompletionNotifiedRef.current = datasetId;
      onComplete();
    }
  });

  useEffect(() => {
    const controller = new AbortController();
    let timer;
    let watching = attempt > 0;
    const url = `${apiUrl}/api/investigations/${encodeURIComponent(datasetId)}/preparation`;
    async function check(start = false) {
      try {
        const response = await fetch(url, {
          method: start ? "POST" : "GET",
          ...(start
            ? { headers: { "X-Requested-With": "ROS-Workbench" } }
            : {}),
          signal: controller.signal,
        });
        const body = await response.json();
        if (controller.signal.aborted) return;
        if (!response.ok)
          throw new Error(body.detail || "Could not check evidence rebuild");
        setJob(body);
        if (body.status === "running") {
          watching = true;
          timer = setTimeout(() => check(), 1000);
        } else if (body.status === "completed") {
          if (watching) {
            notifyComplete();
          } else {
            notifyInitialComplete();
          }
        }
      } catch (reason) {
        if (!controller.signal.aborted)
          setJob({ status: "failed", error: reason.message });
      }
    }
    check(attempt > 0);
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [apiUrl, datasetId, attempt]);

  const busy = job.status === "running" || job.status === "checking";
  const idleLabel =
    label || (needsInitialAnalysis ? "Analyze recording" : "Rebuild evidence");
  return (
    <div
      className={`evidence-preparation${variant === "inline" ? " evidence-preparation-inline" : ""}`}
    >
      <button
        disabled={busy}
        onClick={() => {
          setJob({
            status: "running",
            stage: needsInitialAnalysis
              ? "Starting analysis"
              : "Starting rebuild",
          });
          setAttempt((n) => n + 1);
        }}
      >
        {busy
          ? job.status === "checking"
            ? "Checking evidence…"
            : needsInitialAnalysis
              ? "Analyzing recording…"
              : "Rebuilding evidence…"
          : idleLabel}
      </button>
      {job.status === "running" && (
        <p role="status">
          {job.stage}… This may take a few minutes. Results will load
          automatically.
        </p>
      )}
      {job.status === "completed" && (
        <p role="status">
          {job.warning ||
            (needsInitialAnalysis
              ? "Analysis completed."
              : "Last rebuild completed.")}
        </p>
      )}
      {job.status === "failed" && <p role="alert">{job.error}</p>}
    </div>
  );
}
