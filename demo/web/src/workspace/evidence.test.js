import { expect, it } from "vitest";
import { timeIndex } from "./Plots";
import {
  cameraMetrics,
  imageFinding,
  localizationMetrics,
  reading,
} from "./metrics";
import { cameraEvidence, localizationEvidence, missedEvent } from "./evidence";

function recording() {
  const topics = ["/cam0/image_raw", "/cam1/image_raw"];
  const detail = {
    analysis_id: "a",
    topic_health: topics.map((topic) => ({
      topic,
      gap_event_count: 0,
      max_inter_message_gap_s: 0.05,
      gap_threshold_s: 0.075,
    })),
  };
  const interval = {
    analysis_id: "a",
    series: topics.flatMap((topic) =>
      ["mean_intensity", "sharpness_score", "inter_message_gap_ms"].map(
        (field, n) => ({
          topic,
          field,
          points: [1, 2, 3].map((t) => ({
            t,
            end_s: t + 0.02,
            count: 1,
            value: t + n,
          })),
        }),
      ),
    ),
    previews: topics.flatMap((topic) =>
      [1, 2, 3].map((t) => ({
        t: t + 0.01,
        topic,
        image: "data:image/png;base64,AA==",
        verified: true,
      })),
    ),
  };
  return { detail, interval, study: { focus_s: 2.01 } };
}

it("aligns verified frames to single measurements on the same camera and bucket", () => {
  const { detail, interval, study } = recording();
  const result = cameraEvidence(detail, interval, study);
  expect(result.cameras[1].rows[1]).toEqual([2.01, 2, 3, 4]);
  expect(result.cameras[0].threshold).toBe(75);
});

it.each([
  ["a changed analysis", (d) => (d.interval.analysis_id = "b")],
  ["a missing frame", (d) => d.interval.previews.pop()],
  ["an unverified frame", (d) => (d.interval.previews[1].verified = false)],
  [
    "a bucket with multiple measurements",
    (d) => (d.interval.series[0].points[1].count = 2),
  ],
  [
    "a frame delivery warning",
    (d) => (d.detail.topic_health[1].gap_event_count = 1),
  ],
])("does not recommend camera evidence with %s", (_, change) => {
  const data = recording();
  change(data);
  expect(
    cameraEvidence(data.detail, data.interval, data.study),
  ).toBeUndefined();
});

it("requires a shared alert matched to a different label in the same run and segment", () => {
  const labels = [1, 2, 3].map((n) => ({
    expected_event_id: String(n),
    run_id: "run",
    segment_id: 1,
    start_ms: n * 1000,
    end_ms: n * 1000 + 100,
    start_timestamp_ns: n * 1e9,
    detected: n === 1,
    outcome: n === 1 ? "detected" : "missed",
  }));
  Object.assign(labels[0], {
    observed_start_timestamp_ns: 1e9,
    observed_end_timestamp_ns: 4e9,
  });
  expect(missedEvent(labels).item).toBe(labels[1]);
  expect(
    missedEvent([labels[0], { ...labels[1], run_id: "other" }, labels[2]]),
  ).toBeUndefined();
  expect(
    missedEvent([labels[0], { ...labels[1], segment_id: 2 }, labels[2]]),
  ).toBeUndefined();
  expect(
    missedEvent([
      { ...labels[0], observed_end_timestamp_ns: 1.5e9 },
      ...labels.slice(1),
    ]),
  ).toBeUndefined();
});

const thresholds = {
  particle_spread_warn_m: 0.4,
  pose_jump_warn_m: 0.5,
  event_merge_gap_ms: 500,
  event_tolerance_ms: 100,
};

it("keeps the actual onset, previous sample and peak distinct on repeated timestamps", () => {
  const item = { start_ms: 2000, segment_id: 1, source_file: "one" };
  const event = {
    item,
    start: 2,
    end: 2.5,
    alert: { start: 1, end: 4 },
    overlap: [{ start: 1 }, { start: 2 }, { start: 3 }],
  };
  const samples = [1, 2, 2, 2.5, 3, 4, 4].map((t, i) => ({
    elapsed_ms: t * 1000,
    segment_id: 1,
    source_file: "one",
    estimated_x: 0,
    estimated_y: 0,
    ground_truth_x: 0,
    ground_truth_y: 0,
    position_error_m: i === 3 ? 0.51 : 0.39,
    particle_position_spread_m: 0.42,
    label_failure: [0, 2, 3, 4].includes(i),
    detector_failure: i !== 3 && i !== 6,
  }));
  const data = { samples, route: samples };
  expect(localizationEvidence(event, data, thresholds)).toMatchObject({
    first: 0,
    focus: 2,
    peak: 3,
    third: 4,
    lastAlert: 5,
    pause: 0.5,
  });
  samples[2].label_failure = false;
  expect(localizationEvidence(event, data, thresholds)).toBeUndefined();
});

it("keeps the TUHH label limits separate from the saved alert settings", () => {
  const baseline = localizationMetrics(thresholds);
  expect(baseline.spread.rules[0]).toContain("study");
  expect(baseline.spread.rules[0][2]).toContain("47%");
  expect(JSON.stringify(baseline.detector)).not.toContain("47%");
  expect(baseline.detector.rules[1]).toContain("setting");
  const changed = localizationMetrics({
    ...thresholds,
    particle_spread_warn_m: 0.32,
    pose_jump_warn_m: 0.7,
    event_merge_gap_ms: 250,
  });
  expect(changed.position.limit).toBe(0.4);
  expect(changed.label).toEqual(baseline.label);
  expect(changed.spread.limit).toBe(0.32);
  expect(changed.spread.rules[0]).toContain("setting");
  expect(changed.detector.rules[1][0]).toContain("0.700 m");
  expect(changed.scoring.rules[0][0]).toContain("0.25 s");
  expect(JSON.stringify(changed)).not.toContain("47%");
});

it("preserves threshold direction when rounding would hide a crossing", () => {
  expect(reading(0.3997, 0.4)).toBe("0.39970");
  expect(reading(0.4001, 0.4)).toBe("0.40010");
  expect(reading(0.4, 0.4)).toBe("0.400");
  expect(imageFinding([0, 20, 2])).toMatch(/within/);
  expect(imageFinding([0, 19.9999, 1.9999])).toMatch(
    /Brightness and edge detail are low/,
  );
});

it("explains frame gaps from each camera’s own timing settings", () => {
  const interval = cameraMetrics({ threshold: 80, expectedRate: 25 })[2];
  expect(interval.limit).toBe(80);
  expect(interval.rules[0][2]).toContain("40 ms");
  expect(interval.rules[0][2]).toContain("2 times");
});

it("selects by elapsed time with irregular and duplicate timestamps", () => {
  const rows = [[0], [0.1], [0.1], [0.16], [0.17], [1]];
  expect(timeIndex(rows, 0.169, 300)).toBe(4);
  expect(timeIndex(rows, 0.1, 300)).toBe(1);
  expect(timeIndex(rows, 0, 300)).toBe(0);
  expect(timeIndex(rows, 1, 300)).toBe(5);
});

it("snaps to the exact event sample within two pixels of a marked time", () => {
  const rows = [
    [0],
    [0.1],
    [0.1],
    [0.105],
    [0.11],
    [0.25],
    [0.5],
    [0.75],
    [0.8],
    [1],
  ];
  const event = { first: 2, focus: 5, peak: 6, third: 7, lastAlert: 8 };
  expect(timeIndex(rows, 0.105, 300, event)).toBe(2);
  expect(timeIndex(rows, 0.11, 300, event)).toBe(4);
  expect(timeIndex(rows, 0.105, 800, event)).toBe(3);
});
