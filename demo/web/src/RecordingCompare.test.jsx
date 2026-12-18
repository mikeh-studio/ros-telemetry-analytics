import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import RecordingCompare from "./RecordingCompare";

const DATASETS = [
  {
    dataset_id: "tum_rgbd_sitting_xyz",
    name: "TUM RGB-D · Sitting XYZ",
    capabilities: { recordings: "ready" },
  },
  {
    dataset_id: "tum_rgbd_walking_xyz",
    name: "TUM RGB-D · Walking XYZ",
    capabilities: { recordings: "ready" },
  },
  {
    dataset_id: "lilocbench_static_0",
    name: "LILocBench · Static 0",
    capabilities: { recordings: "ready" },
  },
  {
    dataset_id: "lilocbench_dynamics_0",
    name: "LILocBench · Dynamics 0",
    capabilities: { recordings: "limited" },
  },
  {
    dataset_id: "unprepared_run",
    name: "Unprepared Run",
    capabilities: { recordings: "not_analyzed" },
  },
];

function sampleComparison(overrides = {}) {
  return {
    schema_version: 1,
    comparison_version: 1,
    status: "REGRESSION",
    reasons: [
      "Topic /camera/rgb/image_color: rate dropped 33.3% (30.00 -> 20.00 Hz)",
      "Topic /camera/depth/image is missing or has 0 messages in candidate",
    ],
    comparability: {
      comparable: true,
      duration_ratio: 2.5,
      shared_topic_ratio: 0.67,
      warnings: [
        "Recording durations differ significantly (20.0s vs 50.0s, ratio 2.50x); compare per-minute incident rates rather than raw incident counts.",
      ],
    },
    baseline: {
      dataset_id: "tum_rgbd_sitting_xyz",
      name: "TUM RGB-D · Sitting XYZ",
      analysis_id: "a".repeat(32),
      bag_id: "sitting",
      status: "ready",
      duration_s: 20.0,
      message_count: 1200,
      topic_count: 3,
      anomaly_count: 2,
      incident_count: 1,
    },
    candidate: {
      dataset_id: "tum_rgbd_walking_xyz",
      name: "TUM RGB-D · Walking XYZ",
      analysis_id: "b".repeat(32),
      bag_id: "walking",
      status: "ready",
      duration_s: 50.0,
      message_count: 2400,
      topic_count: 3,
      anomaly_count: 5,
      incident_count: 4,
    },
    thresholds: {
      rate_drop_ratio_warn: 0.2,
      gap_increase_ratio_warn: 1.5,
      min_gap_increase_ms: 25.0,
    },
    counts: {
      missing_topics: 1,
      added_topics: 1,
      matched_topics: 1,
      regressed_topics: 1,
      baseline_anomalies: 2,
      candidate_anomalies: 5,
      new_anomaly_groups: 1,
      resolved_anomaly_groups: 0,
      baseline_incidents: 1,
      candidate_incidents: 4,
      incident_count_delta: 3,
      new_incident_groups: 1,
      resolved_incident_groups: 0,
      matched_domain_metrics: 2,
      degraded_domain_metrics: 1,
    },
    topics: {
      missing: [
        {
          topic: "/camera/depth/image",
          baseline_rate_hz: 30.0,
          baseline_message_count: 600,
          baseline_status: "ok",
          candidate_message_count: 0,
        },
      ],
      added: [
        {
          topic: "/diagnostics",
          candidate_rate_hz: 1.0,
          candidate_message_count: 50,
          candidate_status: "ok",
        },
      ],
      matched: [
        {
          topic: "/camera/rgb/image_color",
          baseline_rate_hz: 30.0,
          candidate_rate_hz: 20.0,
          rate_delta_ratio: -0.3333,
          baseline_max_gap_ms: 40.0,
          candidate_max_gap_ms: 140.0,
          gap_ratio: 3.5,
          baseline_status: "ok",
          candidate_status: "warn",
          regressed: true,
          reasons: [
            "rate dropped 33.3% (30.00 -> 20.00 Hz)",
            "max gap increased 40.0 -> 140.0 ms (3.50x)",
          ],
        },
      ],
    },
    anomalies: { new: [], resolved: [], changed: [] },
    incidents: {
      groups: [
        {
          family: "recorded_gap",
          event_type: "frame_gap",
          domain: "timing",
          topic: "/camera/rgb/image_color",
          severity: "warn",
          change: "increased",
          baseline_count: 1,
          candidate_count: 4,
          count_delta: 3,
          baseline_rate_per_min: 3.0,
          candidate_rate_per_min: 4.8,
          rate_delta_per_min: 1.8,
          baseline_sample: {
            incident_id: "inc-base-1",
            title: "RGB frame gap",
            start_s: 4.2,
            end_s: 4.6,
          },
          candidate_sample: {
            incident_id: "inc-cand-9",
            title: "RGB frame gap burst",
            start_s: 12.5,
            end_s: 14.0,
          },
        },
      ],
    },
    domain_metrics: {
      degraded: [
        {
          domain: "image",
          topic: "/camera/rgb/image_color",
          metric_name: "mean_intensity",
          unit: "0-255",
          baseline_value: 120.5,
          candidate_value: 45.2,
          delta: -75.3,
          baseline_status: "ok",
          candidate_status: "warn",
          status_degraded: true,
        },
      ],
      matched: [
        {
          domain: "image",
          topic: "/camera/rgb/image_color",
          metric_name: "mean_intensity",
          unit: "0-255",
          baseline_value: 120.5,
          candidate_value: 45.2,
          delta: -75.3,
          baseline_status: "ok",
          candidate_status: "warn",
          status_degraded: true,
        },
        {
          domain: "imu",
          topic: "/imu/data",
          metric_name: "accel_rms",
          unit: "m/s^2",
          baseline_value: 9.81,
          candidate_value: 9.84,
          delta: 0.03,
          baseline_status: "ok",
          candidate_status: "ok",
          status_degraded: false,
        },
      ],
    },
    ...overrides,
  };
}

describe("RecordingCompare", () => {
  beforeEach(() => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation((url) => {
        if (url.includes("/api/investigations/compare/markdown?")) {
          return Promise.resolve({
            ok: true,
            text: async () => "# Comparison Report\n\nStatus: **REGRESSION**\n",
          });
        }
        return Promise.resolve({
          ok: true,
          json: async () => sampleComparison(),
        });
      }),
    );
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("does not fetch while inactive", () => {
    render(
      <RecordingCompare
        apiUrl="http://localhost:8000"
        datasets={DATASETS}
        active={false}
      />,
    );
    expect(fetch).not.toHaveBeenCalled();
  });

  it("renders empty state when fewer than two prepared recordings exist", () => {
    render(
      <RecordingCompare
        apiUrl="http://localhost:8000"
        datasets={[DATASETS[0], DATASETS[4]]}
        active
      />,
    );
    expect(
      screen.getByText(/At least two prepared recordings are required/i),
    ).toBeVisible();
    expect(fetch).not.toHaveBeenCalled();
  });

  it("auto-selects curated preset, renders verdict/comparability/tables, and triggers handoff", async () => {
    const onOpenRecording = vi.fn();
    render(
      <RecordingCompare
        apiUrl="http://localhost:8000"
        datasets={DATASETS}
        active
        onOpenRecording={onOpenRecording}
      />,
    );

    // Only presets where both dataset IDs exist in readyDatasets are shown
    expect(
      screen.getByRole("button", { name: "TUM RGB-D Sitting → Walking" }),
    ).toHaveAttribute("aria-pressed", "true");
    expect(
      screen.getByRole("button", { name: "LILocBench Static → Dynamics" }),
    ).toBeVisible();
    expect(
      screen.queryByRole("button", { name: "LILocBench Static → Changed" }),
    ).not.toBeInTheDocument();

    await waitFor(() => {
      expect(screen.getByText("REGRESSION")).toBeVisible();
    });

    expect(fetch).toHaveBeenCalledWith(
      expect.stringContaining(
        "/api/investigations/compare?baseline=tum_rgbd_sitting_xyz&candidate=tum_rgbd_walking_xyz",
      ),
      expect.objectContaining({ signal: expect.any(AbortSignal) }),
    );

    // Comparability callout
    expect(screen.getByText(/Comparability context/i)).toBeVisible();
    expect(screen.getByText(/Duration ratio: 2\.50×/i)).toBeVisible();
    expect(screen.getByText(/Shared topics: 67%/i)).toBeVisible();

    // Topic Rate & Gap Deltas table
    const topicsSection = screen
      .getByRole("heading", { name: "Topic Rate & Gap Deltas" })
      .closest("section");
    expect(within(topicsSection).getByText("/camera/depth/image")).toBeVisible();
    expect(within(topicsSection).getByText("Missing")).toBeVisible();
    expect(within(topicsSection).getByText("/diagnostics")).toBeVisible();
    expect(within(topicsSection).getByText("Added")).toBeVisible();
    expect(within(topicsSection).getByText("-33.3%")).toBeVisible();
    expect(within(topicsSection).getByText("3.50×")).toBeVisible();

    // Semantic Incident Group Deltas with per-minute rates and Open candidate callback
    const incidentsSection = screen
      .getByRole("heading", { name: "Semantic Incident Group Deltas" })
      .closest("section");
    expect(within(incidentsSection).getByText("frame_gap")).toBeVisible();
    expect(within(incidentsSection).getByText("3.00/min")).toBeVisible();
    expect(within(incidentsSection).getByText("4.80/min")).toBeVisible();

    fireEvent.click(
      within(incidentsSection).getByRole("button", { name: /Open candidate/i }),
    );
    expect(onOpenRecording).toHaveBeenCalledWith({
      datasetId: "tum_rgbd_walking_xyz",
      analysisId: "b".repeat(32),
      incidentId: "inc-cand-9",
      startS: 12.5,
      endS: 14.0,
    });

    // Domain Metric Shifts (degraded + collapsible matched)
    const metricsSection = screen
      .getByRole("heading", { name: "Domain Metric Shifts" })
      .closest("section");
    expect(
      within(metricsSection).getAllByText("mean_intensity").length,
    ).toBeGreaterThanOrEqual(1);
    expect(
      within(metricsSection).getByText(/Show all 2 matched domain metrics/i),
    ).toBeVisible();
  });

  it("swaps baseline and candidate recordings and switches presets", async () => {
    render(
      <RecordingCompare
        apiUrl="http://localhost:8000"
        datasets={DATASETS}
        active
      />,
    );

    await waitFor(() => {
      expect(screen.getByText("REGRESSION")).toBeVisible();
    });

    fireEvent.click(
      screen.getByRole("button", { name: "Swap baseline and candidate" }),
    );
    await waitFor(() => {
      expect(fetch).toHaveBeenCalledWith(
        expect.stringContaining(
          "baseline=tum_rgbd_walking_xyz&candidate=tum_rgbd_sitting_xyz",
        ),
        expect.any(Object),
      );
    });

    fireEvent.click(
      screen.getByRole("button", { name: "LILocBench Static → Dynamics" }),
    );
    await waitFor(() => {
      expect(fetch).toHaveBeenCalledWith(
        expect.stringContaining(
          "baseline=lilocbench_static_0&candidate=lilocbench_dynamics_0",
        ),
        expect.any(Object),
      );
    });
  });

  it("copies Markdown report via clipboard and falls back to preview when clipboard fails", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText },
      configurable: true,
    });

    render(
      <RecordingCompare
        apiUrl="http://localhost:8000"
        datasets={DATASETS}
        active
      />,
    );

    await waitFor(() => {
      expect(screen.getByText("REGRESSION")).toBeVisible();
    });

    fireEvent.click(
      screen.getByRole("button", { name: /Copy Markdown report/i }),
    );
    await waitFor(() => {
      expect(writeText).toHaveBeenCalledWith(
        "# Comparison Report\n\nStatus: **REGRESSION**\n",
      );
      expect(
        screen.getByText(/Markdown report copied to clipboard/i),
      ).toBeVisible();
    });

    // Now simulate clipboard failure -> fallback textarea & Download button appear
    writeText.mockRejectedValueOnce(new Error("Clipboard denied"));
    fireEvent.click(
      screen.getByRole("button", { name: /Copy Markdown report/i }),
    );
    await waitFor(() => {
      expect(
        screen.getByRole("textbox", { name: "Comparison Markdown report" }),
      ).toHaveValue("# Comparison Report\n\nStatus: **REGRESSION**\n");
      expect(
        screen.getByRole("button", { name: "Download .md" }),
      ).toBeVisible();
    });

    // Swapping recordings clears copyStatus & markdown fallback.
    fireEvent.click(
      screen.getByRole("button", { name: "Swap baseline and candidate" }),
    );
    await waitFor(() => {
      expect(
        screen.queryByRole("textbox", { name: "Comparison Markdown report" }),
      ).not.toBeInTheDocument();
      expect(
        screen.queryByText(/Clipboard access unavailable/i),
      ).not.toBeInTheDocument();
    });
  });

  it("renders loading state when datasetsLoaded is false, normalizes 422 array details, and disables Copy Markdown on error", async () => {
    const { rerender } = render(
      <RecordingCompare
        apiUrl="http://localhost:8000"
        datasets={[]}
        datasetsLoaded={false}
        active
      />,
    );
    expect(screen.getByText("Loading prepared recordings…")).toBeVisible();
    expect(
      screen.queryByText(/At least two prepared recordings are required/i),
    ).not.toBeInTheDocument();

    fetch.mockImplementationOnce(() =>
      Promise.resolve({
        ok: false,
        status: 422,
        json: async () => ({
          detail: [{ loc: ["query", "rate_drop_ratio"], msg: "Input should be <= 1" }],
        }),
      }),
    );

    rerender(
      <RecordingCompare
        apiUrl="http://localhost:8000"
        datasets={DATASETS}
        datasetsLoaded
        active
      />,
    );

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Input should be <= 1");
    expect(alert).not.toHaveTextContent("[object Object]");
    expect(
      screen.getByRole("button", { name: /Copy Markdown report/i }),
    ).toBeDisabled();
  });

  it("aborts in-flight Markdown requests when comparison pair changes and sanitizes/defers revoke on download", async () => {
    let markdownSignal;
    let resolveMarkdown;
    const originalFetch = fetch.getMockImplementation();
    fetch.mockImplementation((url, options = {}) => {
      if (url.includes("/api/investigations/compare/markdown?")) {
        markdownSignal = options.signal;
        return new Promise((resolve) => {
          resolveMarkdown = () =>
            resolve({
              ok: true,
              text: async () => "# Stale Report\n",
            });
        });
      }
      return originalFetch(url, options);
    });

    render(
      <RecordingCompare
        apiUrl="http://localhost:8000"
        datasets={DATASETS}
        active
      />,
    );

    await waitFor(() => {
      expect(screen.getByText("REGRESSION")).toBeVisible();
    });

    fireEvent.click(
      screen.getByRole("button", { name: /Copy Markdown report/i }),
    );
    await waitFor(() => expect(markdownSignal).toBeDefined());
    expect(markdownSignal.aborted).toBe(false);

    // Swap recordings mid-flight -> aborts the in-flight Markdown fetch.
    fireEvent.click(
      screen.getByRole("button", { name: "Swap baseline and candidate" }),
    );
    expect(markdownSignal.aborted).toBe(true);
    resolveMarkdown?.();

    // Now test sanitized download filename and deferred URL.revokeObjectURL.
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText: vi.fn().mockRejectedValue(new Error("denied")) },
      configurable: true,
    });
    fetch.mockImplementation(originalFetch);
    await waitFor(() => {
      expect(
        screen.getByRole("button", { name: /Copy Markdown report/i }),
      ).toBeEnabled();
    });

    fireEvent.click(
      screen.getByRole("button", { name: /Copy Markdown report/i }),
    );
    const downloadBtn = await screen.findByRole("button", {
      name: "Download .md",
    });

    const createObjectURL = vi.fn(() => "blob:test-url");
    const revokeObjectURL = vi.fn();
    vi.stubGlobal("URL", {
      ...URL,
      createObjectURL,
      revokeObjectURL,
    });
    const clickSpy = vi
      .spyOn(HTMLAnchorElement.prototype, "click")
      .mockImplementation(() => {});

    fireEvent.click(downloadBtn);
    expect(createObjectURL).toHaveBeenCalledTimes(1);
    expect(clickSpy).toHaveBeenCalledTimes(1);
    // Deferred revoke for Safari: not called synchronously.
    expect(revokeObjectURL).not.toHaveBeenCalled();

    clickSpy.mockRestore();
  });

  it("pins Markdown export to displayed comparison analysis_ids and handles 409 rebuild conflicts cleanly", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText },
      configurable: true,
    });

    render(
      <RecordingCompare
        apiUrl="http://localhost:8000"
        datasets={DATASETS}
        active
      />,
    );

    await waitFor(() => {
      expect(screen.getByText("REGRESSION")).toBeVisible();
    });

    fireEvent.click(
      screen.getByRole("button", { name: /Copy Markdown report/i }),
    );

    await waitFor(() => {
      expect(writeText).toHaveBeenCalledTimes(1);
    });

    const markdownCall = fetch.mock.calls.find(([url]) =>
      url.includes("/api/investigations/compare/markdown?"),
    );
    expect(markdownCall).toBeDefined();
    const markdownParams = new URL(markdownCall[0]).searchParams;
    expect(markdownParams.get("baseline_analysis_id")).toBe("a".repeat(32));
    expect(markdownParams.get("candidate_analysis_id")).toBe("b".repeat(32));

    // Simulate a 409 analysis_changed conflict when a recording was rebuilt since the comparison loaded.
    const originalFetch = fetch.getMockImplementation();
    fetch.mockImplementation((url, options = {}) => {
      if (url.includes("/api/investigations/compare/markdown?")) {
        return Promise.resolve({
          ok: false,
          status: 409,
          headers: new Headers({ "x-error-code": "analysis_changed" }),
          text: async () =>
            JSON.stringify({
              detail:
                "Analysis changed for this recording; reload the comparison before exporting.",
            }),
        });
      }
      return originalFetch(url, options);
    });

    fireEvent.click(
      screen.getByRole("button", { name: /Copy Markdown report/i }),
    );

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/rebuilt since this comparison loaded/i);
    expect(alert).toHaveTextContent(/reload/i);

    const compareCountBeforeReload = fetch.mock.calls.filter(
      ([url]) =>
        url.includes("/api/investigations/compare?") &&
        !url.includes("/markdown?"),
    ).length;

    fireEvent.click(
      screen.getByRole("button", { name: /Reload comparison/i }),
    );

    await waitFor(() => {
      const compareCountAfterReload = fetch.mock.calls.filter(
        ([url]) =>
          url.includes("/api/investigations/compare?") &&
          !url.includes("/markdown?"),
      ).length;
      expect(compareCountAfterReload).toBe(compareCountBeforeReload + 1);
    });

    // Unrelated 409 conflict preserves sanitized detail without misdiagnosing a rebuild.
    fetch.mockImplementation((url, options = {}) => {
      if (url.includes("/api/investigations/compare/markdown?")) {
        return Promise.resolve({
          ok: false,
          status: 409,
          headers: new Headers(),
          text: async () =>
            JSON.stringify({
              detail:
                "Recording evidence for tum_rgbd_walking_xyz is not prepared or is stale",
            }),
        });
      }
      return originalFetch(url, options);
    });

    fireEvent.click(
      screen.getByRole("button", { name: /Copy Markdown report/i }),
    );
    const conflictAlert = await screen.findByRole("alert");
    expect(conflictAlert).toHaveTextContent(
      /Recording evidence for tum_rgbd_walking_xyz is not prepared or is stale/i,
    );
    expect(
      screen.queryByRole("button", { name: /Reload comparison/i }),
    ).not.toBeInTheDocument();
  });

  it("rejects invalid comparison thresholds instead of substituting defaults and disables Copy Markdown until valid", async () => {
    render(
      <RecordingCompare
        apiUrl="http://localhost:8000"
        datasets={DATASETS}
        active
      />,
    );

    await waitFor(() => {
      expect(screen.getByText("REGRESSION")).toBeVisible();
    });

    const initialCompareCalls = fetch.mock.calls.filter(
      ([url]) =>
        url.includes("/api/investigations/compare?") &&
        !url.includes("/markdown?"),
    ).length;
    expect(initialCompareCalls).toBe(1);

    fireEvent.click(screen.getByRole("button", { name: /Thresholds/i }));

    const rateInput = screen.getByLabelText(/Rate drop warn/i);
    fireEvent.change(rateInput, { target: { value: "2" } });

    expect(rateInput).toHaveAttribute("aria-invalid", "true");
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/Rate drop warn must be at most 1/i);
    expect(
      screen.getByRole("button", { name: /Copy Markdown report/i }),
    ).toBeDisabled();

    // No comparison fetch fired with silently substituted rate_drop_ratio=0.2.
    const compareCallsWhileInvalid = fetch.mock.calls.filter(
      ([url]) =>
        url.includes("/api/investigations/compare?") &&
        !url.includes("/markdown?"),
    );
    expect(compareCallsWhileInvalid).toHaveLength(initialCompareCalls);

    // Entering a valid threshold clears the validation error, fetches with the new value, and re-enables Copy Markdown.
    fireEvent.change(rateInput, { target: { value: "0.35" } });

    await waitFor(() => {
      expect(fetch).toHaveBeenCalledWith(
        expect.stringContaining("rate_drop_ratio=0.35"),
        expect.any(Object),
      );
      expect(
        screen.getByRole("button", { name: /Copy Markdown report/i }),
      ).toBeEnabled();
    });
    expect(rateInput).toHaveAttribute("aria-invalid", "false");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});
