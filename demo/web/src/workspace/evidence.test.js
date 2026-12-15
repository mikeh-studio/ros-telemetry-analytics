import { expect, it } from "vitest";
import { cameraEvidence, missedEvent } from "./evidence";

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
