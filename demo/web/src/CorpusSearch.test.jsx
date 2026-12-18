import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import CorpusSearch from "./CorpusSearch";

function sampleSearchResponse(overrides = {}) {
  return {
    summary: {
      recording_count: 4,
      total_duration_s: 365.5,
      total_incidents: 14,
      matching_recording_count: 2,
      matching_incident_count: 2,
      top_event_types: [
        { event_type: "frame_gap", count: 8 },
        { event_type: "rate_drop", count: 4 },
      ],
      available_topics: ["/camera/rgb/image_color", "/imu/data"],
      available_event_types: ["frame_gap", "rate_drop"],
      available_metrics: ["mean_intensity", "accel_rms"],
    },
    recordings: [
      {
        dataset_id: "tum_rgbd_walking_xyz",
        name: "TUM RGB-D · Walking XYZ",
        role: "benchmark",
        status: "ready",
        analysis_id: "b".repeat(32),
        duration_s: 50.0,
        message_count: 2400,
        total_incident_count: 6,
        matching_incident_count: 2,
        matched_metrics: [
          {
            domain: "image",
            topic: "/camera/rgb/image_color",
            metric: "mean_intensity",
            value: 45.2,
            unit: "0-255",
            status: "warn",
          },
        ],
        top_incidents: [],
      },
    ],
    incidents: [
      {
        dataset_id: "tum_rgbd_walking_xyz",
        dataset_name: "TUM RGB-D · Walking XYZ",
        analysis_id: "b".repeat(32),
        incident_id: "inc-walk-7",
        title: "Camera frame gap burst",
        family: "recorded_gap",
        severity: "error",
        start_s: 12.25,
        end_s: 15.75,
        topic: "/camera/rgb/image_color",
        event_type: "frame_gap",
        domain: "timing",
      },
    ],
    ...overrides,
  };
}

describe("CorpusSearch", () => {
  beforeEach(() => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: true,
        json: async () => sampleSearchResponse(),
      }),
    );
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("does not fetch when inactive", () => {
    render(<CorpusSearch apiUrl="http://localhost:8000" active={false} />);
    expect(fetch).not.toHaveBeenCalled();
  });

  it("renders rollup strip, toggles warning type chip, and invokes Open in Recording handoff", async () => {
    const onOpenRecording = vi.fn();
    render(
      <CorpusSearch
        apiUrl="http://localhost:8000"
        active
        onOpenRecording={onOpenRecording}
      />,
    );

    await waitFor(() => {
      expect(screen.getByText("Indexed recordings")).toBeVisible();
    });

    const rollup = screen.getByRole("region", {
      name: "Corpus summary rollup",
    });
    const indexedTile = within(rollup)
      .getByText("Indexed recordings")
      .closest(".corpus-stat-tile");
    expect(within(indexedTile).getByText("4")).toBeVisible();
    expect(within(rollup).getByText("6m 5.5s")).toBeVisible();
    expect(within(rollup).getByText("14")).toBeVisible();
    expect(within(rollup).getByText("2 rec · 2 inc")).toBeVisible();

    // Click top warning type chip -> sets event_type=frame_gap
    const chip = within(rollup).getByRole("button", { name: /frame_gap/i });
    expect(chip).toHaveAttribute("aria-pressed", "false");
    fireEvent.click(chip);
    expect(chip).toHaveAttribute("aria-pressed", "true");

    await waitFor(() => {
      expect(fetch).toHaveBeenCalledWith(
        expect.stringContaining(
          "/api/investigations/search?event_type=frame_gap&limit=50",
        ),
        expect.objectContaining({ signal: expect.any(AbortSignal) }),
      );
    });

    // Clicking active chip again clears event_type
    fireEvent.click(chip);
    expect(chip).toHaveAttribute("aria-pressed", "false");

    // Matched recording card & metric pill
    expect(screen.getByText(/45\.200 0-255/)).toBeVisible();

    // Open in Recording handoff from incident table
    fireEvent.click(
      screen.getByRole("button", { name: /Open in Recording/i }),
    );
    expect(onOpenRecording).toHaveBeenCalledWith({
      datasetId: "tum_rgbd_walking_xyz",
      analysisId: "b".repeat(32),
      incidentId: "inc-walk-7",
      startS: 12.25,
      endS: 15.75,
    });
  });

  it("sends metric, op, and threshold query parameters only when complete", async () => {
    render(<CorpusSearch apiUrl="http://localhost:8000" active />);

    await waitFor(() => {
      expect(screen.getByLabelText("Metric name")).toBeVisible();
    });

    fireEvent.change(screen.getByLabelText("Metric name"), {
      target: { value: "mean_intensity" },
    });
    expect(
      screen.getByText(
        /Select both a metric and a numeric threshold to apply the metric filter/i,
      ),
    ).toBeVisible();

    fireEvent.change(screen.getByLabelText("Metric operator"), {
      target: { value: "le" },
    });
    fireEvent.change(screen.getByLabelText("Metric threshold"), {
      target: { value: "60" },
    });

    await waitFor(() => {
      expect(fetch).toHaveBeenCalledWith(
        expect.stringContaining(
          "metric=mean_intensity&op=le&threshold=60&limit=50",
        ),
        expect.any(Object),
      );
    });
  });

  it("renders empty state and resets filters when Clear filters is clicked", async () => {
    fetch.mockResolvedValueOnce({
      ok: true,
      json: async () =>
        sampleSearchResponse({
          summary: {
            ...sampleSearchResponse().summary,
            matching_recording_count: 0,
            matching_incident_count: 0,
          },
          recordings: [],
          incidents: [],
        }),
    });

    render(<CorpusSearch apiUrl="http://localhost:8000" active />);

    await waitFor(() => {
      expect(
        screen.getByText(/No incidents match the current filters/i),
      ).toBeVisible();
    });

    fireEvent.change(screen.getByLabelText("Filter by severity"), {
      target: { value: "error" },
    });

    await waitFor(() => {
      expect(fetch).toHaveBeenCalledWith(
        expect.stringContaining("severity=error"),
        expect.any(Object),
      );
    });

    const clearButtons = screen.getAllByRole("button", {
      name: /Clear filters/i,
    });
    fireEvent.click(clearButtons[0]);
    expect(screen.getByLabelText("Filter by severity")).toHaveValue("");
  });

  it("normalizes FastAPI 422 array detail errors and enforces search maxLength", async () => {
    fetch.mockResolvedValueOnce({
      ok: false,
      status: 422,
      json: async () => ({
        detail: [
          { loc: ["query", "q"], msg: "String should have at most 256 characters" },
          { loc: ["query", "threshold"], msg: "Input should be a valid number" },
        ],
      }),
    });

    render(<CorpusSearch apiUrl="http://localhost:8000" active />);

    expect(screen.getByLabelText("Search corpus")).toHaveAttribute(
      "maxLength",
      "256",
    );

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(
      "String should have at most 256 characters; Input should be a valid number",
    );
    expect(alert).not.toHaveTextContent("[object Object]");
  });
});
