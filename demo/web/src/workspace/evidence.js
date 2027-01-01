import { useEffect, useState } from "react";
import { API_URL } from "../workbenchConfig";

async function get(path, signal) {
  const res = await fetch(API_URL + "/api/" + path, { signal });
  if (!res.ok) throw new Error("Investigation unavailable");
  return res.json();
}

// The API returns a shared bucket grid. Only join single observations from the
// same bucket, and use the saved frame time where a verified preview exists.
export function cameraEvidence(detail, interval, study) {
  if (!detail.analysis_id || interval.analysis_id !== detail.analysis_id)
    return;
  const cameras = [0, 1].map((n) => {
    const topic = "/cam" + n + "/image_raw";
    const health = detail.topic_health.find((h) => h.topic === topic);
    if (
      !health ||
      health.gap_event_count !== 0 ||
      !Number.isFinite(health.max_inter_message_gap_s) ||
      !Number.isFinite(health.gap_threshold_s) ||
      health.gap_threshold_s <= 0
    )
      return;
    const [intensity, sharpness, gap] = [
      "mean_intensity",
      "sharpness_score",
      "inter_message_gap_ms",
    ].map(
      (field) =>
        interval.series.find((s) => s.topic === topic && s.field === field)
          ?.points,
    );
    if (!intensity || !sharpness || !gap) return;
    const frames = interval.previews.filter(
      (f) => f.topic === topic && f.verified && f.image,
    );
    const rows = [],
      samples = [];
    for (const [i, p] of intensity.entries()) {
      if (!p.count) continue;
      const points = [p, sharpness[i], gap[i]];
      if (
        !points.every(
          (v) => v?.count === 1 && v.t === p.t && Number.isFinite(v.value),
        )
      )
        return;
      const frame = frames.find((f) => f.t >= p.t && f.t < p.end_s);
      if (frame) samples.push({ src: frame.image, index: rows.length });
      rows.push([frame?.t ?? p.t, ...points.map((v) => v.value)]);
    }
    if (
      samples.length !== 3 ||
      Math.abs(rows[samples[1].index][0] - study.focus_s) > 0.1
    )
      return;
    return {
      rows,
      samples,
      expectedRate: health.expected_rate_hz,
      maxGap: health.max_inter_message_gap_s * 1000,
      threshold: health.gap_threshold_s * 1000,
    };
  });
  if (cameras.every(Boolean)) return { cameras, study };
}

async function loadCamera(id, signal) {
  const path = "investigations/" + encodeURIComponent(id);
  const detail = await get(path, signal);
  const study = detail.cases?.find((c) => c.id === "image-usefulness");
  if (!study || detail.dataset_id !== id || !detail.analysis_id) return;
  const query = new URLSearchParams({
    analysis_id: detail.analysis_id,
    start_s: study.start_s,
    end_s: study.end_s,
  });
  return cameraEvidence(
    detail,
    await get(path + "/interval?" + query, signal),
    study,
  );
}

const coordinates = (s) => [
  s.elapsed_ms / 1000,
  s.ground_truth_x,
  s.ground_truth_y,
  s.estimated_x,
  s.estimated_y,
];

// A detector alert may already be matched to another label in this run.
// Compare the published event intervals, not just the sample flags.
export function missedEvent(cases) {
  for (const item of cases) {
    if (item.outcome !== "missed") continue;
    const segment = cases.filter(
      (c) =>
        c.run_id === item.run_id &&
        c.source_file === item.source_file &&
        c.segment_id === item.segment_id,
    );
    const origin = item.start_timestamp_ns - item.start_ms * 1e6;
    const alerts = segment
      .filter((c) => c.observed_start_timestamp_ns != null)
      .map((c) => ({
        start: (c.observed_start_timestamp_ns - origin) / 1e9,
        end: (c.observed_end_timestamp_ns - origin) / 1e9,
        matched: c.expected_event_id,
      }));
    const labels = segment
      .filter((c) => c.expected_event_id)
      .map((c) => ({
        start: c.start_ms / 1000,
        end: c.end_ms / 1000,
        detected: c.detected,
        id: c.expected_event_id,
      }));
    const alert = alerts.find(
      (a) =>
        a.matched &&
        a.start <= item.start_ms / 1000 &&
        a.end >= item.end_ms / 1000,
    );
    if (!alert) continue;
    const overlap = labels.filter(
      (l) => l.end >= alert.start && l.start <= alert.end,
    );
    if (
      overlap.length === 3 &&
      overlap[0].id === alert.matched &&
      overlap[1].id === item.expected_event_id &&
      !overlap[2].detected
    )
      return {
        item,
        alerts,
        labels,
        alert,
        overlap,
        start: item.start_ms / 1000,
        end: item.end_ms / 1000,
      };
  }
}

async function loadMissed(id, signal) {
  const evaluation = await get(
    "localization/evaluation?dataset_id=" + encodeURIComponent(id),
    signal,
  );
  const meta = evaluation.investigation;
  if (
    !meta ||
    evaluation.dataset_id !== id ||
    "localization:" + meta.evaluation_id !== id ||
    evaluation.summary?.dataset_adapter !==
      "tuhh_robot_localization_failure_prediction_v1"
  )
    return;
  const event = missedEvent(meta.cases);
  if (!event) return;
  const { item } = event;
  const query = new URLSearchParams({
    case_id: item.case_id,
    evaluation_id: meta.evaluation_id,
  });
  const data = await get("localization/interval?" + query, signal);
  if (
    data.evaluation_id !== meta.evaluation_id ||
    data.case_id !== item.case_id ||
    data.run_id !== item.run_id
  )
    return;
  return localizationEvidence(event, data, evaluation.summary.thresholds);
}

export function localizationEvidence(event, data, thresholds) {
  const { item, alert, start, end } = event;
  if (
    ![thresholds?.particle_spread_warn_m, thresholds?.pose_jump_warn_m].every(
      (v) => Number.isFinite(v) && v > 0,
    ) ||
    !Number.isFinite(thresholds.event_merge_gap_ms) ||
    thresholds.event_merge_gap_ms < 0 ||
    data.samples.some(
      (s, i) =>
        s.segment_id !== item.segment_id ||
        s.source_file !== item.source_file ||
        (i && s.break_before),
    ) ||
    data.route.some(
      (p) => p.invalid || p.continuity !== data.route[0].continuity,
    )
  )
    return;
  const replay = data.samples.map((s) => [
    ...coordinates(s),
    s.position_error_m,
    s.particle_position_spread_m,
  ]);
  const route = data.route.map(coordinates);
  if (
    replay.length < 2 ||
    route.length < 2 ||
    replay[0][0] > alert.start ||
    replay.at(-1)[0] < alert.end ||
    replay.some((row) => !row.every(Number.isFinite)) ||
    route.some((row) => !row.every(Number.isFinite))
  )
    return;
  // Times can repeat. Keep the actual sample indices for the onset and peak.
  const [first, focus, third] = event.overlap.map((label) =>
    data.samples.findIndex(
      (s) => s.label_failure && s.elapsed_ms / 1000 === label.start,
    ),
  );
  const peak = replay.reduce(
    (best, row, i) =>
      row[0] >= start &&
      row[0] <= end &&
      (best === -1 || row[5] > replay[best][5])
        ? i
        : best,
    -1,
  );
  const lastAlert = data.samples.findLastIndex(
    (s) =>
      s.detector_failure && Math.abs(s.elapsed_ms / 1000 - alert.end) < 1e-6,
  );
  if ([first, focus, third, peak, lastAlert].some((i) => i < 0)) return;
  const quiet = data.samples.findIndex(
    (s, i) =>
      i < lastAlert &&
      s.elapsed_ms / 1000 >= alert.start &&
      !s.detector_failure,
  );
  const resumed =
    quiet < 0
      ? -1
      : data.samples.findIndex((s, i) => i > quiet && s.detector_failure);
  const pause = resumed < 0 ? 0 : replay[resumed][0] - replay[quiet][0];
  return {
    first,
    third,
    lastAlert,
    pause,
    ...event,
    replay,
    route,
    focus,
    peak,
    samples: data.samples,
    thresholds,
  };
}

function useEvidence(dataset, load) {
  const [result, setResult] = useState(null);
  const key = dataset && dataset.id + ":" + dataset.created_at;
  const id = dataset?.id;
  useEffect(() => {
    if (!id) return;
    const controller = new AbortController();
    load(id, controller.signal)
      .catch(() => null)
      .then((data) => {
        if (!controller.signal.aborted) setResult({ key, data });
      });
    return () => controller.abort();
  }, [key, id, load]);
  if (!dataset) return {};
  return result?.key === key ? result : { pending: true };
}

export function useRecommendations(catalog) {
  const room = catalog.find(
    (d) =>
      d.id === "tum_vi_room4_512" && d.capabilities?.recordings === "ready",
  );
  const evaluation = catalog.find(
    (d) => d.id.startsWith("localization:") && d.type === "Localization",
  );
  const camera = useEvidence(room, loadCamera);
  const missed = useEvidence(evaluation, loadMissed);
  const featured = [
    {
      id: "camera",
      name: "Camera image degradation",
      question: "Did frame delivery slow down when the image went dark?",
      dataset: room,
      ...camera,
    },
    {
      id: "missed",
      name: "Missed localization failure",
      question: "Why did this count as a miss even with an active alert?",
      dataset: evaluation,
      ...missed,
    },
  ].filter((f) => f.data || f.pending);
  return {
    featured: featured.filter((f) => f.data),
    searchable: featured,
    pending: camera.pending || missed.pending,
  };
}
