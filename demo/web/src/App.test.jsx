import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { resolveApiUrl } from "./workbenchConfig";

class FakeEventSource {
  static instances = [];
  constructor() {
    this.listeners = {};
    FakeEventSource.instances.push(this);
  }
  addEventListener(type, callback) {
    this.listeners[type] = callback;
  }
  emit(type, payload) {
    this.listeners[type]?.({ data: JSON.stringify(payload) });
  }
  close() {}
}

const DEFAULT_DATASET_FOR_TEST = {
  source: "public_dataset",
  file_format: "rosbag1",
  status: "ready",
  selectable: true,
  supports_camera_dropout: true,
};

describe("ROS Workbench", () => {
  beforeEach(() => {
    localStorage.clear();
    window.history.replaceState(null, "", "/");
    FakeEventSource.instances = [];
    vi.stubGlobal("EventSource", FakeEventSource);
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation((url) =>
        Promise.resolve({
          ok: true,
          json: async () =>
            url.includes("/api/health")
              ? {
                  status: "ready",
                  services: {
                    kafka: "ready",
                    flink: "ready",
                    flink_job: "ready",
                    projection_api: "ready",
                    replayer: "ready",
                  },
                }
              : {
                  topics: [],
                  anomalies: [],
                  incident_history: [],
                  completion: {},
                  consumer_offsets: [],
                  mission_progress_ms: 0,
                },
        }),
      ),
    );
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("switches workspace tabs with keyboard controls and pointer input", () => {
    render(<App />);
    const health = screen.getByRole("tab", { name: "Telemetry" });
    const recordings = screen.getByRole("tab", { name: "Recording" });
    const corpus = screen.getByRole("tab", { name: "Corpus" });
    const compare = screen.getByRole("tab", { name: "Compare" });
    const investigation = screen.getByRole("tab", {
      name: "Localization",
    });
    expect(health).toHaveAttribute("aria-selected", "true");
    fireEvent.keyDown(health, { key: "ArrowRight" });
    expect(recordings).toHaveFocus();
    fireEvent.keyDown(recordings, { key: "ArrowRight" });
    expect(corpus).toHaveFocus();
    fireEvent.keyDown(corpus, { key: "ArrowRight" });
    expect(compare).toHaveFocus();
    fireEvent.keyDown(compare, { key: "ArrowRight" });
    expect(investigation).toHaveFocus();
    expect(investigation).toHaveAttribute("aria-selected", "true");
    expect(window.location.search).toBe("?view=localization");
    expect(
      screen.getByRole("tabpanel", { name: "Localization" }),
    ).toBeVisible();
    expect(
      screen.queryByRole("region", { name: "Monitored Topics" }),
    ).not.toBeInTheDocument();
    fireEvent.keyDown(investigation, { key: "ArrowRight" });
    expect(health).toHaveFocus();
    fireEvent.keyDown(health, { key: "End" });
    expect(investigation).toHaveFocus();
    fireEvent.keyDown(investigation, { key: "Home" });
    expect(health).toHaveFocus();
    fireEvent.click(investigation);
    expect(investigation).toHaveAttribute("aria-selected", "true");
  });

  it.each(["url", "saved"])(
    "falls back from archived Navigation in %s",
    async (source) => {
      if (source === "url")
        window.history.replaceState(null, "", "/?view=navigation");
      else localStorage.setItem("workbench.view", "navigation");
      render(<App />);
      expect(screen.getAllByRole("tab")).toHaveLength(5);
      expect(screen.getByRole("tab", { name: "Telemetry" })).toHaveAttribute(
        "aria-selected",
        "true",
      );
      await waitFor(() => {
        expect(window.location.search).toBe("?view=health");
        expect(localStorage.getItem("workbench.view")).toBe("health");
      });
    },
  );

  it("offers prepared evidence without empty monitors or redundant scenario controls", async () => {
    const original = fetch.getMockImplementation();
    fetch.mockImplementation((url) =>
      url.includes("/api/datasets")
        ? Promise.resolve({
            ok: true,
            json: async () => ({
              default_dataset_id: "walking",
              datasets: [
                {
                  dataset_id: "walking",
                  name: "Walking XYZ",
                  selectable: true,
                  source: "public_dataset",
                  capabilities: {
                    health: "ready",
                    recordings: "ready",
                    localization: "unsupported",
                  },
                },
              ],
            }),
          })
        : url.includes("/api/health")
          ? Promise.resolve({
              ok: false,
              json: async () => ({
                status: "starting",
                services: { projection_api: "ready" },
              }),
            })
          : original(url),
    );
    render(<App />);
    const inspect = await screen.findByRole("button", {
      name: "Inspect sensor evidence",
    });
    expect(screen.queryByLabelText("Fault injection")).not.toBeInTheDocument();
    expect(
      screen.queryByRole("heading", { name: "Monitor" }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("tab", { name: "Telemetry" }),
    ).toHaveAccessibleDescription("Services not ready");
    expect(
      screen.getByRole("tab", { name: "Recording" }),
    ).toHaveAccessibleDescription("Ready");
    expect(
      screen.getByRole("tab", { name: "Localization" }),
    ).toHaveAccessibleDescription("Analysis not prepared");
    expect(screen.getAllByText("Replay services are not ready.")).toHaveLength(
      1,
    );
    expect(screen.getByRole("button", { name: "Start replay" })).toBeDisabled();
    const about = screen.getByRole("button", { name: "About this recording" });
    expect(about).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(about);
    expect(
      screen.getByRole("button", { name: "Refresh dataset catalog" }),
    ).toBeVisible();
    fireEvent.click(about);
    fireEvent.click(inspect);
    expect(screen.getByRole("tab", { name: "Recording" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(screen.getByLabelText("Dataset")).toHaveValue("walking");
    expect(
      screen.getByRole("button", { name: "Upload recording" }),
    ).toBeVisible();
  });

  it("retains unavailable topic evidence and clears the connection warning on reconnect", async () => {
    render(<App />);
    await waitFor(() =>
      expect(FakeEventSource.instances.length).toBeGreaterThan(0),
    );
    const source = FakeEventSource.instances.at(-1);
    act(() =>
      source.emit("snapshot", {
        run_id: "retained-run",
        dataset_id: "warehouse_run_17",
        robot_id: "r1",
        run: { payload: { status: "running" } },
        topics: [
          {
            topic: "/scan",
            robot_id: "r1",
            payload: { status: "healthy", mean_rate_hz: 10 },
          },
        ],
        anomalies: [],
        incident_history: [],
        completion: {},
        consumer_offsets: [],
        mission_progress_ms: 1000,
      }),
    );
    act(() => source.onerror());
    expect(
      screen.getByRole("button", { name: "Lidar", exact: true }),
    ).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Telemetry API unavailable",
    );
    expect(
      within(
        screen.getByRole("region", { name: "Monitored Topics" }),
      ).getByText("unavailable"),
    ).toBeInTheDocument();
    await waitFor(() => expect(FakeEventSource.instances.length).toBe(2));
    act(() => FakeEventSource.instances.at(-1).onopen());
    act(() => source.emit("snapshot", { run_id: "obsolete-connection" }));
    expect(
      within(
        screen.getByRole("region", { name: "Monitored Topics" }),
      ).getByText("unavailable"),
    ).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Telemetry API unavailable",
    );
    act(() =>
      FakeEventSource.instances.at(-1).emit("snapshot", {
        run_id: "retained-run",
        dataset_id: "warehouse_run_17",
        robot_id: "r1",
        run: { payload: { status: "running" } },
        topics: [
          {
            topic: "/scan",
            robot_id: "r1",
            payload: { status: "degraded", mean_rate_hz: 0 },
          },
        ],
        anomalies: [],
        incident_history: [],
        completion: {},
        consumer_offsets: [],
        mission_progress_ms: 2000,
      }),
    );
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(
      within(
        screen.getByRole("region", { name: "Monitored Topics" }),
      ).getByText("degraded"),
    ).toBeInTheDocument();
  });

  it("opens Import recording idempotently when clicked twice", () => {
    const { container } = render(<App />);
    const dialog = container.querySelector("dialog");
    dialog.showModal = vi.fn(() => {
      dialog.open = true;
    });
    const addData = screen.getByRole("button", { name: /upload recording/i });
    fireEvent.click(addData);
    fireEvent.click(addData);
    expect(dialog.showModal).toHaveBeenCalledTimes(1);
  });

  it("renders an unavailable catalog entry when status and source are missing", async () => {
    const originalFetch = fetch.getMockImplementation();
    fetch.mockImplementation((url) =>
      url.includes("/api/datasets")
        ? Promise.resolve({
            ok: true,
            json: async () => ({
              default_dataset_id: "missing",
              datasets: [
                {
                  dataset_id: "missing",
                  name: "Incomplete recording",
                  selectable: false,
                },
              ],
            }),
          })
        : originalFetch(url),
    );
    render(<App />);
    fireEvent.click(screen.getByLabelText("Dataset"));
    await waitFor(() =>
      expect(
        screen.getByRole("option", {
          name: "Incomplete recording — unavailable",
        }),
      ).toBeInTheDocument(),
    );
    expect(screen.getByRole("button", { name: "Start replay" })).toBeDisabled();
  });

  it("labels the source as recorded replay and exposes mission controls", async () => {
    render(<App />);
    expect(
      screen.getByRole("heading", { name: "Replay", exact: true }),
    ).toBeInTheDocument();
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "Start replay" }),
      ).toBeEnabled(),
    );
    expect(
      screen.getByRole("tab", { name: "Telemetry" }),
    ).toHaveAccessibleDescription("Ready");
    expect(screen.getByText("Camera dropout")).toBeInTheDocument();
    fireEvent.click(screen.getByText("Connection details"));
    expect(screen.getByText("Streaming job")).toBeInTheDocument();
    expect(
      within(
        screen.getByRole("region", { name: "Stack readiness" }),
      ).getAllByText("ready").length,
    ).toBe(5);
  });

  it("explains why camera fault injection is limited to real time", async () => {
    render(<App />);
    fireEvent.click(screen.getByRole("radio", { name: "5× accelerated" }));
    expect(screen.getByRole("radio", { name: "5× accelerated" })).toBeChecked();
    fireEvent.change(screen.getByLabelText("Fault injection"), {
      target: { value: "camera-dropout" },
    });
    expect(screen.getByRole("radio", { name: "1× real time" })).toBeChecked();
    expect(
      screen.getByText(/processing-time watchdog stays tied to real time/i),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("radio", { name: "5× accelerated" }),
    ).toBeDisabled();
  });

  it("shows a live robot and prevents replay actions on its session", async () => {
    render(<App />);
    await waitFor(() =>
      expect(FakeEventSource.instances.length).toBeGreaterThan(0),
    );
    act(() =>
      FakeEventSource.instances.at(-1).emit("snapshot", {
        run_id: "live-example",
        robot_id: "robot-live-1",
        dataset_id: "live-ros2",
        dataset_name: "Live ROS session",
        source_format: "live_ros2",
        source: "live_ros2",
        run: { payload: { status: "running" } },
        topic_count: 6,
        topics: [
          { topic: "/scan", payload: { status: "ok", mean_rate_hz: 10 } },
        ],
        anomalies: [],
        incident_history: [],
        completion: {},
        consumer_offsets: [],
        mission_progress_ms: 1000,
      }),
    );
    expect(screen.getByText("Live ROS 2")).toBeInTheDocument();
    expect(screen.getByText("robot-live-1")).toBeInTheDocument();
    expect(screen.getByText("/scan")).toBeInTheDocument();
    for (const name of ["Start replay", "Pause", "Resume", "Restart"]) {
      const action = screen.queryByRole("button", { name });
      if (action) expect(action).toBeDisabled();
    }
    act(() =>
      FakeEventSource.instances.at(-1).emit("completion_failed", {
        run_id: "older-run",
        detail: "Old run failed",
      }),
    );
    expect(screen.queryByText(/Old run failed/)).not.toBeInTheDocument();
  });

  it("switches to an installed public dataset and sends it to replay", async () => {
    fetch.mockImplementation((url, options = {}) =>
      Promise.resolve({
        ok: true,
        json: async () =>
          url.includes("/api/datasets")
            ? {
                default_dataset_id: "warehouse_run_17",
                datasets: [
                  {
                    dataset_id: "warehouse_run_17",
                    name: "Warehouse Run 17",
                    source: "built_in",
                    file_format: "rosbag2_mcap",
                    status: "ready",
                    selectable: true,
                    supports_camera_dropout: true,
                  },
                  {
                    dataset_id: "lilocbench_dynamics_0",
                    name: "LILocBench · Dynamics 0",
                    description: "Dynamic people mission",
                    source: "public_dataset",
                    file_format: "rosbag1",
                    status: "ready",
                    selectable: true,
                    supports_camera_dropout: false,
                    size_bytes: 38_063_988,
                  },
                  {
                    dataset_id: "large_archive_example",
                    name: "Large archive example",
                    status: "not_installed",
                    selectable: false,
                  },
                ],
              }
            : url.includes("/api/health")
              ? {
                  status: "ready",
                  services: {
                    kafka: "ready",
                    flink: "ready",
                    flink_job: "ready",
                    projection_api: "ready",
                    replayer: "ready",
                  },
                }
              : options.method === "POST"
                ? { status: "running" }
                : {
                    topics: [],
                    anomalies: [],
                    incident_history: [],
                    completion: {},
                    consumer_offsets: [],
                    mission_progress_ms: 0,
                  },
      }),
    );

    render(<App />);
    fireEvent.click(screen.getByLabelText("Dataset"));
    await waitFor(() =>
      expect(
        screen.getByRole("option", { name: /LILocBench/ }),
      ).toBeInTheDocument(),
    );
    expect(
      screen.getByRole("option", { name: /Large archive example/ }),
    ).not.toBeDisabled();
    fireEvent.click(screen.getByRole("option", { name: /LILocBench/ }));
    expect(screen.getByText("Dynamic people mission")).toBeInTheDocument();
    expect(
      screen.queryByRole("option", { name: "Camera dropout" }),
    ).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Start replay" }));

    await waitFor(() =>
      expect(fetch).toHaveBeenCalledWith(
        expect.stringContaining("/api/replay/start"),
        expect.objectContaining({
          body: expect.stringContaining('"dataset_id":"lilocbench_dynamics_0"'),
        }),
      ),
    );
  });

  it("restores the dataset for the current run after a page reload", async () => {
    fetch.mockImplementation((url) =>
      Promise.resolve({
        ok: true,
        json: async () =>
          url.includes("/api/datasets")
            ? {
                default_dataset_id: "warehouse_run_17",
                datasets: [
                  {
                    ...DEFAULT_DATASET_FOR_TEST,
                    dataset_id: "warehouse_run_17",
                    name: "Warehouse Run 17",
                  },
                  {
                    ...DEFAULT_DATASET_FOR_TEST,
                    dataset_id: "lilocbench_dynamics_0",
                    name: "LILocBench · Dynamics 0",
                    supports_camera_dropout: false,
                  },
                ],
              }
            : url.includes("/api/health")
              ? {
                  status: "ready",
                  services: {
                    kafka: "ready",
                    flink: "ready",
                    flink_job: "ready",
                    projection_api: "ready",
                    replayer: "ready",
                  },
                }
              : {
                  run_id: "run-liloc",
                  dataset_id: "lilocbench_dynamics_0",
                  dataset_name: "LILocBench · Dynamics 0",
                  mission_duration_ms: 159_978,
                  topic_count: 7,
                  run: { payload: { status: "summary_ready" } },
                  topics: [],
                  anomalies: [],
                  incident_history: [],
                  completion: { verified: true, summary_file_count: 7 },
                  consumer_offsets: [],
                  mission_progress_ms: 159_978,
                },
      }),
    );

    render(<App />);

    await waitFor(() =>
      expect(screen.getByLabelText("Dataset")).toHaveValue(
        "lilocbench_dynamics_0",
      ),
    );
    expect(screen.getByText("02:39 / 02:39")).toBeInTheDocument();
  });

  it("shows checkpoint freshness and authoritative event counters", async () => {
    fetch.mockImplementation((url) =>
      Promise.resolve({
        ok: true,
        json: async () =>
          url.includes("/api/health")
            ? {
                status: "ready",
                services: {
                  kafka: "ready",
                  flink: "ready",
                  flink_job: "ready",
                  projection_api: "ready",
                  replayer: "ready",
                },
              }
            : url.includes("/api/flink/summary")
              ? {
                  status: "available",
                  checkpoints: { id: 7, status: "COMPLETED", age_ms: 2_000 },
                  events_processed: 1_000,
                  accepted_late_events: 2,
                  duplicate_events: 1,
                  too_late_events: 0,
                }
              : {
                  run_id: "checkpoint-run",
                  dataset_id: "warehouse_run_17",
                  run: { payload: { status: "running" } },
                  topics: [],
                  anomalies: [],
                  incident_history: [],
                  completion: {},
                  consumer_offsets: [],
                  mission_progress_ms: 0,
                },
      }),
    );
    render(<App />);
    await waitFor(() =>
      expect(
        screen.getByText(/checkpoint completed #7 \(2.0 s old\)/i),
      ).toBeInTheDocument(),
    );
    expect(
      screen.getByText(
        /Processed 1000 · accepted late 2 · duplicate 1 · too late 0/i,
      ),
    ).toBeInTheDocument();
  });

  it.each([false, true])(
    "renders localization metrics with optional heading signal: %s",
    async (useHeading) => {
      fetch.mockImplementation((url) =>
        Promise.resolve({
          ok: true,
          json: async () =>
            url.includes("/api/datasets")
              ? {
                  default_dataset_id: "localization:test",
                  datasets: [
                    {
                      dataset_id: "localization:test",
                      name: "Test evaluation",
                      capabilities: { localization: "ready" },
                    },
                  ],
                }
              : url.includes("/api/health")
                ? {
                    status: "ready",
                    services: {
                      kafka: "ready",
                      flink: "ready",
                      flink_job: "ready",
                      projection_api: "ready",
                      replayer: "ready",
                    },
                  }
                : url.includes("/api/localization/evaluation")
                  ? {
                      status: "available",
                      dataset_id: "localization:test",
                      summary: {
                        detector_inputs: useHeading
                          ? [
                              "particle_position_spread_m",
                              "estimated_pose_jump_m",
                              "particle_heading_spread_rad",
                            ]
                          : undefined,
                        thresholds: useHeading
                          ? { recovery_hold_ms: 250 }
                          : undefined,
                        sample_metrics: {
                          precision: 0.856,
                          recall: 0.468,
                          f1: 0.605,
                        },
                        event_metrics: {
                          precision: 0.842,
                          recall: 0.667,
                          false_alarm_event_count: 3,
                        },
                      },
                      evaluation_start_timestamp_ns: 0,
                      trajectory: [
                        {
                          segment_id: 0,
                          elapsed_ms: 0,
                          ground_truth_x: 0,
                          ground_truth_y: 0,
                          estimated_x: 0,
                          estimated_y: 0,
                          label_failure: false,
                          detector_failure: false,
                        },
                        {
                          segment_id: 0,
                          elapsed_ms: 1000,
                          ground_truth_x: 1,
                          ground_truth_y: 0,
                          estimated_x: 1.2,
                          estimated_y: 0.2,
                          label_failure: true,
                          detector_failure: false,
                        },
                        {
                          segment_id: 1,
                          elapsed_ms: 2000,
                          ground_truth_x: 5,
                          ground_truth_y: 5,
                          estimated_x: 5,
                          estimated_y: 5,
                          label_failure: false,
                          detector_failure: false,
                        },
                        {
                          segment_id: 1,
                          elapsed_ms: 3000,
                          ground_truth_x: 6,
                          ground_truth_y: 5,
                          estimated_x: 6.1,
                          estimated_y: 5.1,
                          label_failure: false,
                          detector_failure: false,
                        },
                      ],
                      event_matches: [
                        {
                          expected_event_id: "expected-1",
                          expected_start_timestamp_ns: 1_000_000_000,
                          observed_start_timestamp_ns: 1_250_000_000,
                          observed_end_timestamp_ns: 1_750_000_000,
                          detected: true,
                          onset_lag_ms: 250,
                        },
                        {
                          expected_event_id: "expected-2",
                          expected_start_timestamp_ns: 2_000_000_000,
                          observed_start_timestamp_ns: null,
                          observed_end_timestamp_ns: null,
                          detected: false,
                          onset_lag_ms: null,
                        },
                      ],
                    }
                  : url.includes("/api/flink/summary")
                    ? { status: "available" }
                    : {
                        topics: [],
                        anomalies: [],
                        incident_history: [],
                        completion: {},
                        consumer_offsets: [],
                        mission_progress_ms: 0,
                      },
        }),
      );

      const { container } = render(<App />);

      await waitFor(() =>
        expect(screen.getByText("0.856")).toBeInTheDocument(),
      );
      fireEvent.click(screen.getByRole("tab", { name: "Localization" }));
      await waitFor(() =>
        expect(
          screen.getByRole("img", {
            name: /ground-truth and amcl estimated trajectories/i,
          }),
        ).toBeInTheDocument(),
      );
      expect(
        container.querySelectorAll(".trajectory-ground-truth"),
      ).toHaveLength(2);
      expect(container.querySelectorAll(".trajectory-estimated")).toHaveLength(
        2,
      );
      expect(screen.getByText("0.842")).toBeInTheDocument();
      expect(
        screen.getByText(/Detailed investigation evidence is unavailable/),
      ).toBeInTheDocument();
      if (useHeading)
        expect(
          screen.getByText(/particle_heading_spread_rad/),
        ).toBeInTheDocument();
      expect(
        screen.getByText(/ground truth and published labels are scoring-only/i),
      ).toBeInTheDocument();
    },
  );

  it("replaces stale health with an actionable unavailable state", async () => {
    fetch.mockImplementation((url) =>
      Promise.resolve({
        ok: true,
        json: async () =>
          url.includes("/api/health")
            ? {
                status: "ready",
                services: {
                  kafka: "ready",
                  flink: "ready",
                  flink_job: "ready",
                  projection_api: "ready",
                  replayer: "ready",
                },
              }
            : url.includes("flink")
              ? { status: "available" }
              : {
                  run_id: "run-1",
                  run: { payload: { status: "running" } },
                  robot_health: { payload: { status: "healthy" } },
                  topics: [],
                  anomalies: [],
                  incident_history: [],
                  completion: {},
                  consumer_offsets: [],
                  mission_progress_ms: 0,
                },
      }),
    );
    render(<App />);
    await waitFor(() =>
      expect(FakeEventSource.instances.length).toBeGreaterThan(0),
    );
    FakeEventSource.instances[0].onopen();
    await waitFor(() =>
      expect(screen.getByText("healthy")).toBeInTheDocument(),
    );
    FakeEventSource.instances[0].onerror();
    await waitFor(() =>
      expect(screen.getAllByText("unavailable").length).toBeGreaterThan(0),
    );
    expect(screen.getByRole("alert")).toHaveTextContent(
      "reconnect automatically",
    );
  });

  it("waits for initial readiness before opening SSE and keeps a healthy pipeline collapsed while connection is pending", async () => {
    let resolveHealth;
    fetch.mockImplementation((url) =>
      url.includes("/api/health")
        ? new Promise((resolve) => {
            resolveHealth = resolve;
          })
        : new Promise(() => {}),
    );
    const { container } = render(<App />);
    expect(FakeEventSource.instances).toHaveLength(0);
    const healthy = {
      run_id: "startup-run",
      run: { payload: { status: "running" } },
      robot_health: { payload: { status: "healthy" } },
      topics: [
        {
          topic: "/_telemetry/gateway_health",
          payload: { health_status: "healthy" },
        },
      ],
      anomalies: [],
      incident_history: [],
      completion: {},
      consumer_offsets: [],
      mission_progress_ms: 0,
    };
    await act(async () => {
      resolveHealth({
        ok: true,
        json: async () => ({
          status: "ready",
          services: {
            kafka: "ready",
            flink: "ready",
            flink_job: "ready",
            projection_api: "ready",
            replayer: "ready",
          },
        }),
      });
    });
    expect(FakeEventSource.instances).toHaveLength(1);
    const events = FakeEventSource.instances[0];
    await act(async () => {
      events.emit("snapshot", healthy);
    });
    const panel = container.querySelector(".telemetry-pipeline");
    expect(panel).not.toHaveAttribute("open");
    expect(
      within(panel).getByText("Checking connection"),
    ).toBeInTheDocument();
    expect(
      within(
        screen.getByRole("region", { name: "Operations status" }),
      ).queryByText("healthy"),
    ).not.toBeInTheDocument();
    await act(async () => {
      events.onopen();
    });
    expect(within(panel).getByText("Monitoring")).toBeInTheDocument();
    expect(panel).not.toHaveAttribute("open");
    await act(async () => events.onerror());
    expect(panel).toHaveAttribute("open");
    expect(
      within(panel.querySelector("summary")).getByText("Unavailable"),
    ).toBeInTheDocument();
  });

  it.each(["response", "network"])(
    "opens the pipeline for an initial readiness %s failure",
    async (failure) => {
      let settleHealth;
      fetch.mockImplementation((url) =>
        url.includes("/api/health")
          ? new Promise((resolve, reject) => {
              settleHealth = () =>
                failure === "network"
                  ? reject(new Error("offline"))
                  : resolve({
                      ok: true,
                      json: async () => ({ status: "starting", services: {} }),
                    });
            })
          : new Promise(() => {}),
      );
      const { container } = render(<App />);
      expect(FakeEventSource.instances).toHaveLength(0);
      await act(async () => settleHealth());
      expect(FakeEventSource.instances).toHaveLength(1);
      const events = FakeEventSource.instances[0];
      await act(async () => {
        events.onopen();
        events.emit("snapshot", {
          run_id: "startup-failed",
          run: { payload: { status: "running" } },
          robot_health: { payload: { status: "healthy" } },
          topics: [],
          anomalies: [],
          incident_history: [],
          completion: {},
          consumer_offsets: [],
          mission_progress_ms: 0,
        });
      });
      const panel = container.querySelector(".telemetry-pipeline");
      expect(panel).toHaveAttribute("open");
      expect(
        within(panel.querySelector("summary")).getByText("Unavailable"),
      ).toBeInTheDocument();
    },
  );

  it("does not preserve healthy state when a streaming authority is unavailable", async () => {
    fetch.mockImplementation((url) =>
      Promise.resolve({
        ok: true,
        json: async () =>
          url.includes("/api/health")
            ? {
                status: "starting",
                services: {
                  kafka: "unknown",
                  flink: "ready",
                  flink_job: "ready",
                  projection_api: "ready",
                  replayer: "ready",
                },
              }
            : url.includes("flink")
              ? { status: "available" }
              : {
                  run_id: "run-1",
                  run: { payload: { status: "running" } },
                  robot_health: { payload: { status: "healthy" } },
                  topics: [
                    {
                      topic: "/camera/image_raw",
                      payload: { status: "healthy" },
                    },
                  ],
                  anomalies: [],
                  incident_history: [],
                  completion: {},
                  consumer_offsets: [],
                  mission_progress_ms: 30_000,
                },
      }),
    );
    render(<App />);
    await waitFor(() =>
      expect(FakeEventSource.instances.length).toBeGreaterThan(0),
    );
    FakeEventSource.instances[0].onopen();

    await waitFor(() =>
      expect(screen.getAllByText("unavailable").length).toBeGreaterThan(0),
    );
    expect(screen.queryByText("healthy")).not.toBeInTheDocument();
    fireEvent.click(screen.getByText("Connection details"));
    expect(screen.getByText(/docker compose ps/)).toBeInTheDocument();
  });

  it("surfaces durable summary verification failures", async () => {
    render(<App />);
    await waitFor(() =>
      expect(FakeEventSource.instances.length).toBeGreaterThan(0),
    );
    FakeEventSource.instances[0].emit("completion_failed", {
      detail:
        "Summary files did not satisfy the durable four-topic contract within 60 seconds",
    });

    await waitFor(() =>
      expect(screen.getByRole("alert")).toHaveTextContent(
        "four-topic contract",
      ),
    );
    expect(screen.getByRole("alert")).toHaveTextContent("Flink checkpoint");
  });

  it("renders healthy, incident, recovered, and completed mission states", async () => {
    fetch.mockImplementation((url) =>
      url.includes("/api/health")
        ? Promise.resolve({
            ok: true,
            json: async () => ({
              status: "ready",
              services: {
                kafka: "ready",
                flink: "ready",
                flink_job: "ready",
                projection_api: "ready",
                replayer: "ready",
              },
            }),
          })
        : new Promise(() => {}),
    );
    render(<App />);
    await waitFor(() =>
      expect(FakeEventSource.instances.length).toBeGreaterThan(0),
    );
    const events = FakeEventSource.instances[0];
    await act(async () => events.onopen());
    const base = {
      run_id: "run-1",
      run: { payload: { status: "running" } },
      robot_health: { payload: { status: "healthy" } },
      topics: [
        {
          topic: "/camera/image_raw",
          payload: {
            status: "healthy",
            mean_rate_hz: 30,
            expected_rate_hz: 30,
            message_count: 300,
          },
        },
      ],
      anomalies: [],
      incident_history: [],
      completion: {},
      consumer_offsets: [],
      mission_progress_ms: 30_000,
    };
    await act(async () => events.emit("snapshot", base));
    await waitFor(() =>
      expect(screen.getAllByText("healthy").length).toBeGreaterThan(0),
    );

    const active = {
      anomaly_id: "incident-1",
      revision: 0,
      condition_type: "GAP",
      status: "active",
      topic: "/camera/image_raw",
    };
    await act(async () =>
      events.emit("snapshot", {
        ...base,
        robot_health: {
          payload: {
            status: "degraded",
            primary_anomaly: {
              condition_type: "GAP",
              topic: "/camera/image_raw",
            },
          },
        },
        anomalies: [active],
        incident_history: [active],
      }),
    );
    await waitFor(() => expect(screen.getAllByText("GAP").length).toBe(2));
    expect(screen.getByText("degraded")).toBeInTheDocument();
    expect(document.querySelector(".primary-anomaly")).toHaveTextContent(
      "/camera/image_raw",
    );

    const recovered = { ...active, revision: 1, status: "recovered" };
    await act(async () =>
      events.emit("snapshot", {
        ...base,
        anomalies: [recovered],
        incident_history: [active, recovered],
      }),
    );
    await waitFor(() =>
      expect(screen.getByText("recovered")).toBeInTheDocument(),
    );

    await act(async () =>
      events.emit("snapshot", {
        ...base,
        run: { payload: { status: "summary_ready" } },
        completion: { verified: true, summary_file_count: 4 },
        mission_progress_ms: 90_000,
      }),
    );
    await waitFor(() =>
      expect(screen.getByText("completed")).toBeInTheDocument(),
    );
    expect(screen.getByText("Verified")).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Open Localization" }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText(
        "Review localization evidence attached to the selected dataset.",
      ),
    ).not.toBeInTheDocument();
  });
  it("keeps one dataset and upload action across all tabs without loading unrelated localization", async () => {
    const original = fetch.getMockImplementation();
    fetch.mockImplementation((url) =>
      url.includes("/api/datasets")
        ? Promise.resolve({
            ok: true,
            json: async () => ({
              default_dataset_id: "recording-a",
              datasets: [
                {
                  dataset_id: "recording-a",
                  name: "Recording A",
                  selectable: true,
                  description: "Camera recording",
                  capabilities: {
                    health: "ready",
                    recordings: "not_prepared",
                    localization: "unsupported",
                  },
                },
              ],
            }),
          })
        : original(url),
    );
    render(<App />);
    await waitFor(() =>
      expect(screen.getByLabelText("Dataset")).toHaveValue("recording-a"),
    );
    for (const name of ["Recording", "Localization", "Telemetry"]) {
      fireEvent.click(screen.getByRole("tab", { name }));
      expect(screen.getByLabelText("Dataset")).toHaveValue("recording-a");
      expect(
        screen.getByRole("button", { name: "Upload recording" }),
      ).toBeVisible();
    }
    expect(
      fetch.mock.calls.some(([url]) =>
        url.includes("/api/localization/evaluation"),
      ),
    ).toBe(false);
    expect(localStorage.getItem("workbench.view")).toBe("health");
    const tabs = screen.getByRole("tablist");
    const context = screen.getByRole("region", {
      name: "Shared dataset context",
    });
    expect(
      tabs.compareDocumentPosition(context) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    expect(screen.getByRole("tablist")).toBe(tabs);
  });

  it("keeps replay A isolated while browsing B, including disconnected runtime authority", async () => {
    const original = fetch.getMockImplementation();
    fetch.mockImplementation((url) =>
      url.includes("/api/datasets")
        ? Promise.resolve({
            ok: true,
            json: async () => ({
              default_dataset_id: "a",
              datasets: ["a", "b"].map((id) => ({
                dataset_id: id,
                name: `Recording ${id}`,
                selectable: true,
              })),
            }),
          })
        : original(url),
    );
    render(<App />);
    fireEvent.click(screen.getByLabelText("Dataset"));
    await screen.findByRole("option", { name: "Recording b" });
    act(() =>
      FakeEventSource.instances.at(-1).emit("snapshot", {
        run_id: "run-a",
        dataset_id: "a",
        dataset_name: "Recording a",
        run: { payload: { status: "running" } },
        topics: [],
        anomalies: [],
        incident_history: [],
        completion: {},
        consumer_offsets: [],
        mission_progress_ms: 1,
      }),
    );
    fireEvent.click(screen.getByRole("option", { name: "Recording b" }));
    expect(screen.getByLabelText("Dataset")).toBeEnabled();
    expect(screen.getByRole("button", { name: "Start replay" })).toBeDisabled();
    expect(
      screen.queryByRole("button", { name: "Pause", exact: true }),
    ).not.toBeInTheDocument();
    expect(screen.getByText(/No replay results yet/)).toBeVisible();
    fireEvent.click(
      screen.getByRole("button", { name: "Return to active replay" }),
    );
    expect(screen.getByLabelText("Dataset")).toHaveValue("a");
  });

  it("restores a saved selection and explains removal without retaining old context", async () => {
    localStorage.setItem("workbench.dataset", "removed");
    localStorage.setItem("workbench.view", "recordings");
    const original = fetch.getMockImplementation();
    fetch.mockImplementation((url) =>
      url.includes("/api/datasets")
        ? Promise.resolve({
            ok: true,
            json: async () => ({
              default_dataset_id: "a",
              datasets: [
                { dataset_id: "a", name: "Recording A", selectable: true },
              ],
            }),
          })
        : original(url),
    );
    render(<App />);
    await waitFor(() =>
      expect(screen.getByLabelText("Dataset")).toHaveValue("a"),
    );
    expect(screen.getByRole("tab", { name: "Recording" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(
      screen.getByText(/previous dataset is no longer available/),
    ).toBeVisible();
    expect(localStorage.getItem("workbench.dataset")).toBe("a");
  });

  it("selects a successful upload globally without starting replay or promising sensor evidence", async () => {
    const original = fetch.getMockImplementation();
    let uploaded = false;
    fetch.mockImplementation((url, options) => {
      if (url.includes("/api/datasets/upload")) {
        uploaded = true;
        return Promise.resolve({
          ok: true,
          json: async () => ({ dataset_id: "upload:mine.bag" }),
        });
      }
      if (url.endsWith("/api/datasets"))
        return Promise.resolve({
          ok: true,
          json: async () => ({
            default_dataset_id: "a",
            datasets: [
              { dataset_id: "a", name: "A", selectable: true },
              ...(uploaded
                ? [
                    {
                      dataset_id: "upload:mine.bag",
                      name: "Mine",
                      source: "user_upload",
                      selectable: true,
                    },
                  ]
                : []),
            ],
          }),
        });
      return original(url, options);
    });
    const { container } = render(<App />);
    await waitFor(() =>
      expect(screen.getByLabelText("Dataset")).toHaveValue("a"),
    );
    fireEvent.click(screen.getByRole("tab", { name: "Recording" }));
    const dialog = container.querySelector("dialog");
    dialog.showModal = () => {
      dialog.open = true;
    };
    dialog.close = () => {
      dialog.open = false;
    };
    fireEvent.click(screen.getByRole("button", { name: "Upload recording" }));
    fireEvent.change(container.querySelector('input[type="file"]'), {
      target: { files: [new File(["bag"], "mine.bag")] },
    });
    await waitFor(() =>
      expect(screen.getByLabelText("Dataset")).toHaveValue("upload:mine.bag"),
    );
    expect(
      screen.getByText(/Your upload is available for replay/),
    ).toBeVisible();
    expect(
      fetch.mock.calls.some(([url]) => url.includes("/api/replay/start")),
    ).toBe(false);
  });

  it("preserves the selected recording after an upload fails", async () => {
    const original = fetch.getMockImplementation();
    fetch.mockImplementation((url, options) =>
      url.includes("/api/datasets/upload")
        ? Promise.resolve({
            ok: false,
            json: async () => ({ detail: "Recording is invalid" }),
          })
        : original(url, options),
    );
    const { container } = render(<App />);
    const before = screen.getByLabelText("Dataset").value;
    const dialog = container.querySelector("dialog");
    dialog.showModal = () => {
      dialog.open = true;
    };
    fireEvent.click(screen.getByRole("button", { name: "Upload recording" }));
    fireEvent.change(container.querySelector('input[type="file"]'), {
      target: { files: [new File(["bad"], "bad.bag")] },
    });
    await waitFor(() =>
      expect(within(dialog).getByRole("alert")).toHaveTextContent(
        "Recording is invalid",
      ),
    );
    expect(screen.getByLabelText("Dataset")).toHaveValue(before);
    expect(dialog.open).toBe(true);
  });

  it("defaults to Recording view in offline mode with zero SSE or background polling", async () => {
    vi.useFakeTimers();
    try {
      fetch.mockImplementation((url) => {
        if (url.includes("/api/health")) {
          return Promise.resolve({
            ok: true,
            json: async () => ({
              status: "ready",
              mode: "offline",
              services: { projection_api: "ready" },
              source: "offline_recordings",
            }),
          });
        }
        if (url.endsWith("/api/datasets")) {
          return Promise.resolve({
            ok: true,
            json: async () => ({
              default_dataset_id: "local:field_run.mcap",
              datasets: [
                {
                  dataset_id: "local:field_run.mcap",
                  name: "Field Run",
                  source: "local_filesystem",
                  file_format: "rosbag2_mcap",
                  status: "ready",
                  selectable: false,
                  capabilities: {
                    health: "unsupported",
                    recordings: "not_analyzed",
                    localization: "unsupported",
                  },
                },
              ],
            }),
          });
        }
        if (url.endsWith("/preparation")) {
          return Promise.resolve({
            ok: true,
            json: async () => ({ status: "idle" }),
          });
        }
        return Promise.resolve({
          ok: false,
          status: 404,
          json: async () => ({ detail: "Not found" }),
        });
      });

      const { container } = render(<App />);
      await act(async () => {
        await Promise.resolve();
        await Promise.resolve();
      });

      const tabs = screen.getAllByRole("tab");
      expect(tabs.map((tab) => tab.getAttribute("aria-label"))).toEqual([
        "Recording",
        "Localization",
      ]);
      expect(
        screen.queryByRole("tab", { name: "Telemetry" }),
      ).not.toBeInTheDocument();
      expect(
        screen.queryByRole("button", { name: "Start replay" }),
      ).not.toBeInTheDocument();
      expect(screen.getByRole("tab", { name: "Recording" })).toHaveAttribute(
        "aria-selected",
        "true",
      );
      expect(window.location.search).toBe("?view=recordings");
      expect(localStorage.getItem("workbench.view")).toBe("recordings");
      expect(container.querySelector(".offline-badge")).toHaveTextContent(
        "Offline mode",
      );
      expect(
        within(container.querySelector(".dataset-facts")).getByText(
          "Local recording",
        ),
      ).toBeInTheDocument();
      expect(
        screen.getByRole("button", { name: "Analyze recording" }),
      ).toBeVisible();
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();

      // Keyboard navigation cycles strictly across the 2 offline tabs
      const recordingTab = screen.getByRole("tab", { name: "Recording" });
      const localizationTab = screen.getByRole("tab", { name: "Localization" });
      fireEvent.keyDown(recordingTab, { key: "ArrowRight" });
      expect(localizationTab).toHaveFocus();
      expect(localizationTab).toHaveAttribute("aria-selected", "true");
      fireEvent.keyDown(localizationTab, { key: "ArrowRight" });
      expect(recordingTab).toHaveFocus();
      expect(recordingTab).toHaveAttribute("aria-selected", "true");
      fireEvent.keyDown(recordingTab, { key: "End" });
      expect(localizationTab).toHaveFocus();
      fireEvent.keyDown(localizationTab, { key: "Home" });
      expect(recordingTab).toHaveFocus();

      await act(async () => {
        await vi.advanceTimersByTimeAsync(12_000);
      });

      const urls = fetch.mock.calls.map(([url]) => url);
      expect(FakeEventSource.instances).toHaveLength(0);
      expect(urls.filter((u) => u.includes("/api/health"))).toHaveLength(1);
      expect(urls.some((u) => u.includes("/api/flink/summary"))).toBe(false);
      expect(urls.some((u) => u.includes("/api/runs/current/snapshot"))).toBe(
        false,
      );
    } finally {
      vi.useRealTimers();
    }
  });

  it("switches to Recording view after uploading a bag in offline mode and analyzes it cleanly", async () => {
    window.history.replaceState(null, "", "/?view=health");
    let uploaded = false;
    let analyzed = false;
    fetch.mockImplementation((url, options = {}) => {
      if (url.includes("/api/health")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            status: "ready",
            mode: "offline",
            services: { projection_api: "ready" },
            source: "offline_recordings",
          }),
        });
      }
      if (url.includes("/api/datasets/upload")) {
        uploaded = true;
        return Promise.resolve({
          ok: true,
          json: async () => ({ dataset_id: "upload:drone.mcap" }),
        });
      }
      if (url.endsWith("/api/datasets")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            default_dataset_id: "local:existing.mcap",
            datasets: [
              {
                dataset_id: "local:existing.mcap",
                name: "Existing",
                source: "local_filesystem",
                capabilities: {
                  health: "unsupported",
                  recordings: "not_analyzed",
                  localization: "unsupported",
                },
              },
              ...(uploaded
                ? [
                    {
                      dataset_id: "upload:drone.mcap",
                      name: "Drone",
                      source: "user_upload",
                      capabilities: {
                        health: "unsupported",
                        recordings: analyzed ? "ready" : "not_analyzed",
                        localization: "unsupported",
                      },
                    },
                  ]
                : []),
            ],
          }),
        });
      }
      if (url.endsWith("/preparation")) {
        if (options.method === "POST") {
          analyzed = true;
          return Promise.resolve({
            ok: true,
            json: async () => ({
              status: "completed",
              analysis_id: "a".repeat(32),
            }),
          });
        }
        return Promise.resolve({
          ok: true,
          json: async () => ({ status: "idle" }),
        });
      }
      if (url.includes("/interval?")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            analysis_id: "a".repeat(32),
            previews: [],
            events: [],
            event_count: 0,
            series: [
              {
                topic: "/cam",
                domain: "images",
                field: "mean_intensity",
                frame: "cam",
                unit: "0–255",
                points: [{ t: 0, min: 10, max: 20, value: 15, count: 1 }],
              },
            ],
          }),
        });
      }
      if (url.includes("/api/investigations/upload%3Adrone.mcap") && analyzed) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            dataset_id: "upload:drone.mcap",
            analysis_id: "a".repeat(32),
            name: "Drone",
            duration_s: 10,
            message_count: 50,
            cases: [],
            reference_topics: [],
            coverage: [],
            integrity: "local_digest_only",
            source_sha256: "abc",
            event_count: 0,
            events: [],
          }),
        });
      }
      return Promise.resolve({
        ok: false,
        status: 404,
        json: async () => ({ detail: "Not analyzed yet" }),
      });
    });

    const { container } = render(<App />);
    await waitFor(() => {
      expect(
        screen.queryByRole("tab", { name: "Telemetry" }),
      ).not.toBeInTheDocument();
      expect(screen.getByRole("tab", { name: "Recording" })).toHaveAttribute(
        "aria-selected",
        "true",
      );
    });
    // Coerced away from ?view=health cleanly on offline load
    expect(window.location.search).toBe("?view=recordings");
    expect(localStorage.getItem("workbench.view")).toBe("recordings");

    // Explicitly switch to Localization before uploading so upload switches back to Recording
    fireEvent.click(screen.getByRole("tab", { name: "Localization" }));
    expect(screen.getByRole("tab", { name: "Localization" })).toHaveAttribute(
      "aria-selected",
      "true",
    );

    const dialog = container.querySelector("dialog");
    dialog.showModal = () => {
      dialog.open = true;
    };
    dialog.close = () => {
      dialog.open = false;
    };
    fireEvent.click(screen.getByRole("button", { name: "Upload recording" }));
    expect(
      within(dialog).getByText(
        "After validation, your recording will open for offline analysis.",
      ),
    ).toBeInTheDocument();
    fireEvent.change(container.querySelector('input[type="file"]'), {
      target: { files: [new File(["mcap"], "drone.mcap")] },
    });

    await waitFor(() =>
      expect(screen.getByRole("tab", { name: "Recording" })).toHaveAttribute(
        "aria-selected",
        "true",
      ),
    );
    expect(screen.getByLabelText("Dataset")).toHaveValue("upload:drone.mcap");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    const analyzeButton = await screen.findByRole("button", {
      name: "Analyze recording",
    });
    fireEvent.click(analyzeButton);
    expect(
      await screen.findByRole("slider", { name: "Recorded time cursor" }),
    ).toBeVisible();
  });

  it("avoids writing ?view=health before readiness resolves and coerces saved health in offline mode", async () => {
    localStorage.setItem("workbench.view", "health");
    let resolveHealth;
    fetch.mockImplementation((url) => {
      if (url.includes("/api/health")) {
        return new Promise((resolve) => {
          resolveHealth = resolve;
        });
      }
      if (url.endsWith("/api/datasets")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            default_dataset_id: "local:run1.bag",
            datasets: [
              {
                dataset_id: "local:run1.bag",
                name: "Run 1",
                source: "local_filesystem",
                capabilities: {
                  health: "unsupported",
                  recordings: "not_analyzed",
                  localization: "unsupported",
                },
              },
            ],
          }),
        });
      }
      if (url.endsWith("/preparation")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({ status: "idle" }),
        });
      }
      return Promise.resolve({ ok: false, status: 404, json: async () => ({}) });
    });

    render(<App />);
    // Before /api/health resolves, URL must not be polluted with ?view=health
    expect(window.location.search).toBe("");

    await act(async () => {
      resolveHealth({
        ok: true,
        json: async () => ({
          status: "ready",
          mode: "offline",
          services: { projection_api: "ready" },
        }),
      });
    });

    await waitFor(() => {
      expect(screen.getByRole("tab", { name: "Recording" })).toHaveAttribute(
        "aria-selected",
        "true",
      );
      expect(window.location.search).toBe("?view=recordings");
      expect(localStorage.getItem("workbench.view")).toBe("recordings");
    });
    expect(
      screen.queryByRole("tab", { name: "Telemetry" }),
    ).not.toBeInTheDocument();
  });

  it("auto-switches views on dataset selection and offers 1-click view switch in AnalysisUnavailable", async () => {
    fetch.mockImplementation((url) => {
      if (url.includes("/api/health")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            status: "ready",
            mode: "offline",
            services: { projection_api: "ready" },
          }),
        });
      }
      if (url.endsWith("/api/datasets")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            default_dataset_id: "local:bag.mcap",
            datasets: [
              {
                dataset_id: "local:bag.mcap",
                name: "Warehouse Bag",
                source: "local_filesystem",
                capabilities: {
                  health: "unsupported",
                  recordings: "not_analyzed",
                  localization: "unsupported",
                },
              },
              {
                dataset_id: "localization:tuhh",
                name: "TUHH · Saved localization evaluation",
                source: "public_dataset",
                capabilities: {
                  health: "unsupported",
                  recordings: "unsupported",
                  localization: "ready",
                },
              },
            ],
          }),
        });
      }
      if (url.includes("/api/localization/evaluation")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            status: "available",
            dataset_id: "localization:tuhh",
            summary: {
              sample_metrics: { precision: 0.9, recall: 0.8, f1: 0.85 },
              event_metrics: {
                precision: 0.88,
                recall: 0.75,
                false_alarm_event_count: 1,
              },
            },
            trajectory: [],
            event_matches: [],
          }),
        });
      }
      if (url.endsWith("/preparation")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({ status: "idle" }),
        });
      }
      return Promise.resolve({ ok: false, status: 404, json: async () => ({}) });
    });

    render(<App />);
    await waitFor(() => {
      expect(screen.getByLabelText("Dataset")).toHaveValue("local:bag.mcap");
      expect(screen.getByRole("tab", { name: "Recording" })).toHaveAttribute(
        "aria-selected",
        "true",
      );
    });

    // Selecting a localization dataset while on Recording auto-switches to Localization
    fireEvent.click(screen.getByLabelText("Dataset"));
    fireEvent.click(
      screen.getByRole("option", { name: /TUHH · Saved localization evaluation/ }),
    );
    await waitFor(() =>
      expect(screen.getByRole("tab", { name: "Localization" })).toHaveAttribute(
        "aria-selected",
        "true",
      ),
    );

    // Clicking Recording tab explicitly does NOT auto-switch; shows 1-click "Open Localization"
    fireEvent.click(screen.getByRole("tab", { name: "Recording" }));
    expect(screen.getByRole("tab", { name: "Recording" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    const openLoc = screen.getByRole("button", { name: "Open Localization" });
    expect(openLoc).toBeVisible();
    fireEvent.click(openLoc);
    expect(screen.getByRole("tab", { name: "Localization" })).toHaveAttribute(
      "aria-selected",
      "true",
    );

    // Selecting a bag recording while on Localization auto-switches back to Recording
    fireEvent.click(screen.getByLabelText("Dataset"));
    fireEvent.click(screen.getByRole("option", { name: /Warehouse Bag/ }));
    await waitFor(() =>
      expect(screen.getByRole("tab", { name: "Recording" })).toHaveAttribute(
        "aria-selected",
        "true",
      ),
    );

    // Clicking Localization tab explicitly on bag shows 1-click "Open Recording"
    fireEvent.click(screen.getByRole("tab", { name: "Localization" }));
    const openRec = screen.getByRole("button", { name: "Open Recording" });
    expect(openRec).toBeVisible();
    fireEvent.click(openRec);
    expect(screen.getByRole("tab", { name: "Recording" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
  });

  it("lands directly on Localization on initial offline catalog load when default dataset is a localization evaluation", async () => {
    fetch.mockImplementation((url) => {
      if (url.includes("/api/health")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            status: "ready",
            mode: "offline",
            services: { projection_api: "ready" },
          }),
        });
      }
      if (url.endsWith("/api/datasets")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            default_dataset_id: "localization:tuhh",
            datasets: [
              {
                dataset_id: "localization:tuhh",
                name: "TUHH · Saved localization evaluation",
                source: "public_dataset",
                capabilities: {
                  health: "unsupported",
                  recordings: "unsupported",
                  localization: "ready",
                },
              },
            ],
          }),
        });
      }
      if (url.includes("/api/localization/evaluation")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            status: "available",
            dataset_id: "localization:tuhh",
            summary: {
              sample_metrics: { precision: 0.9, recall: 0.8, f1: 0.85 },
              event_metrics: {
                precision: 0.88,
                recall: 0.75,
                false_alarm_event_count: 1,
              },
            },
            trajectory: [],
            event_matches: [],
          }),
        });
      }
      return Promise.resolve({ ok: false, status: 404, json: async () => ({}) });
    });

    render(<App />);
    await waitFor(() =>
      expect(screen.getByRole("tab", { name: "Localization" })).toHaveAttribute(
        "aria-selected",
        "true",
      ),
    );
    expect(window.location.search).toBe("?view=localization");
  });

  it("coalesces burst metric SSE events while refreshing completed immediately", async () => {
    render(<App />);
    await waitFor(() =>
      expect(FakeEventSource.instances.length).toBeGreaterThan(0),
    );
    const snapshotCalls = () =>
      fetch.mock.calls.filter(([url]) =>
        String(url).includes("/api/runs/current/snapshot"),
      ).length;
    await waitFor(() => expect(snapshotCalls()).toBe(1));

    const source = FakeEventSource.instances.at(-1);
    vi.useFakeTimers();
    try {
      act(() => {
        for (let i = 0; i < 5; i += 1) {
          source.emit("metric", { seq: i });
        }
      });
      expect(snapshotCalls()).toBe(1);

      await act(async () => {
        vi.advanceTimersByTime(250);
      });
      expect(snapshotCalls()).toBe(2);

      await act(async () => {
        source.emit("anomaly", { id: "a-1" });
        source.emit("completed", { run_id: "run-1" });
      });
      expect(snapshotCalls()).toBe(3);

      await act(async () => {
        vi.advanceTimersByTime(300);
      });
      expect(snapshotCalls()).toBe(3);
    } finally {
      vi.useRealTimers();
    }
  });

  it("resolves same-origin API URL when served directly by FastAPI", () => {
    expect(
      resolveApiUrl({ VITE_API_URL: "https://api.example.com" }, { port: "8000" }),
    ).toBe("https://api.example.com");
    expect(resolveApiUrl({ MODE: "test" }, { port: "8000" })).toBe(
      "http://localhost:8000",
    );
    expect(resolveApiUrl({ DEV: true }, { port: "8000" })).toBe(
      "http://localhost:8000",
    );
    expect(resolveApiUrl({ MODE: "development" }, { port: "3000" })).toBe(
      "http://localhost:8000",
    );
    expect(resolveApiUrl({ MODE: "development" }, { port: "5173" })).toBe(
      "http://localhost:8000",
    );
    expect(resolveApiUrl({ MODE: "production" }, { port: "3000" })).toBe("");
    expect(resolveApiUrl({ MODE: "production" }, { port: "5173" })).toBe("");
    expect(resolveApiUrl({ MODE: "production" }, { port: "8000" })).toBe("");
    expect(resolveApiUrl({ MODE: "production" }, { port: "9090" })).toBe("");
    expect(resolveApiUrl({ MODE: "production" }, { port: "" })).toBe("");
  });

  it("hides write controls, Telemetry, and dead Localization tab in public read-only demo mode", async () => {
    fetch.mockImplementation((url) => {
      if (url.includes("/api/health")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            status: "ready",
            mode: "offline",
            read_only: true,
            public_demo: true,
            services: { projection_api: "ready" },
            source: "offline_recordings",
          }),
        });
      }
      if (url.endsWith("/api/datasets")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            default_dataset_id: "demo_bag",
            datasets: [
              {
                dataset_id: "demo_bag",
                name: "Demo Field Run",
                source: "public_dataset",
                file_format: "rosbag2_mcap",
                license: "CC-BY-4.0",
                selectable: false,
                capabilities: {
                  health: "unsupported",
                  recordings: "ready",
                  localization: "unsupported",
                },
              },
            ],
          }),
        });
      }
      if (url.includes("/api/investigations/demo_bag/interval?")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            analysis_id: "d".repeat(32),
            previews: [],
            events: [],
            event_count: 0,
            series: [
              {
                topic: "/cam",
                domain: "images",
                field: "mean_intensity",
                frame: "cam",
                unit: "0–255",
                points: [{ t: 1, min: 10, max: 30, value: 20, count: 2 }],
              },
            ],
          }),
        });
      }
      if (url.endsWith("/api/investigations/demo_bag")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            dataset_id: "demo_bag",
            analysis_id: "d".repeat(32),
            origin_ns: "1700000000000000000",
            duration_s: 10,
            message_count: 100,
            preview_count: 0,
            verified_previews: 0,
            extraction_errors: 0,
            incident_count: 0,
            cases: [],
            reference_topics: [],
            coverage: [],
            topic_health: [],
            integrity: "local_digest_only",
            source_sha256: "abc",
            clip_export_available: false,
          }),
        });
      }
      return Promise.resolve({ ok: false, status: 404, json: async () => ({}) });
    });

    const { container } = render(<App />);

    await waitFor(() => {
      expect(screen.getByText("Read-only demo")).toBeVisible();
      expect(screen.getByRole("tab", { name: "Recording" })).toHaveAttribute(
        "aria-selected",
        "true",
      );
    });

    expect(screen.queryByText("Offline mode")).not.toBeInTheDocument();
    expect(
      screen.queryByRole("tab", { name: "Telemetry" }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("tab", { name: "Localization" }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("tab", { name: "Compare" }),
    ).not.toBeInTheDocument();
    expect(screen.getAllByRole("tab")).toHaveLength(2);
    expect(
      screen.getByRole("tab", { name: "Corpus" }),
    ).toHaveAccessibleDescription("1 recording");
    expect(
      screen.queryByRole("button", { name: /upload recording/i }),
    ).not.toBeInTheDocument();
    expect(container.querySelector("dialog")).not.toBeInTheDocument();

    // Recording evidence renders cleanly without any rebuild/analyze controls
    expect(
      await screen.findByRole("slider", { name: "Recorded time cursor" }),
    ).toBeVisible();
    expect(
      screen.queryByRole("button", { name: /rebuild evidence/i }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /analyze recording/i }),
    ).not.toBeInTheDocument();

    // About drawer keeps provenance/license visible while hiding Refresh catalog
    fireEvent.click(
      screen.getByRole("button", { name: "About this recording" }),
    );
    expect(screen.getByText(/CC-BY-4\.0/)).toBeVisible();
    expect(
      screen.queryByRole("button", { name: /refresh.*catalog/i }),
    ).not.toBeInTheDocument();

    // Zero /preparation or /upload requests ever issued
    expect(
      fetch.mock.calls.some(([url]) => String(url).includes("/preparation")),
    ).toBe(false);
    expect(
      fetch.mock.calls.some(([url]) => String(url).includes("/upload")),
    ).toBe(false);
    expect(FakeEventSource.instances).toHaveLength(0);
  });

  it("keeps the Localization tab visible in public demo mode when a localization evaluation is available", async () => {
    fetch.mockImplementation((url) => {
      if (url.includes("/api/health")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            status: "ready",
            mode: "offline",
            read_only: true,
            public_demo: true,
            services: { projection_api: "ready" },
            source: "offline_recordings",
          }),
        });
      }
      if (url.endsWith("/api/datasets")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            default_dataset_id: "demo_bag",
            datasets: [
              {
                dataset_id: "demo_bag",
                name: "Demo Field Run",
                source: "public_dataset",
                capabilities: {
                  health: "unsupported",
                  recordings: "ready",
                  localization: "unsupported",
                },
              },
              {
                dataset_id: "localization:tuhh",
                name: "TUHH Localization",
                source: "public_dataset",
                capabilities: {
                  health: "unsupported",
                  recordings: "unsupported",
                  localization: "ready",
                },
              },
            ],
          }),
        });
      }
      if (url.includes("/interval?")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            analysis_id: "d".repeat(32),
            previews: [],
            events: [],
            event_count: 0,
            series: [],
          }),
        });
      }
      if (url.endsWith("/api/investigations/demo_bag")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            dataset_id: "demo_bag",
            analysis_id: "d".repeat(32),
            origin_ns: "1700000000000000000",
            duration_s: 10,
            message_count: 100,
            preview_count: 0,
            verified_previews: 0,
            extraction_errors: 0,
            incident_count: 0,
            cases: [],
            reference_topics: [],
            coverage: [],
            topic_health: [],
            integrity: "local_digest_only",
            source_sha256: "abc",
          }),
        });
      }
      return Promise.resolve({ ok: false, status: 404, json: async () => ({}) });
    });

    render(<App />);
    await waitFor(() => {
      expect(screen.getByText("Read-only demo")).toBeVisible();
      expect(screen.getByRole("tab", { name: "Recording" })).toBeVisible();
      expect(screen.getByRole("tab", { name: "Localization" })).toBeVisible();
    });
    expect(
      screen.queryByRole("tab", { name: "Telemetry" }),
    ).not.toBeInTheDocument();
  });

  it("preserves ?view=localization in public demo mode when /api/health resolves before /api/datasets", async () => {
    window.history.replaceState(null, "", "/?view=localization");
    let resolveDatasets;
    fetch.mockImplementation((url) => {
      if (url.includes("/api/health")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            status: "ready",
            mode: "offline",
            read_only: true,
            public_demo: true,
            services: { projection_api: "ready" },
          }),
        });
      }
      if (url.endsWith("/api/datasets")) {
        return new Promise((resolve) => {
          resolveDatasets = resolve;
        });
      }
      if (url.includes("/api/localization/evaluation")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            status: "available",
            dataset_id: "localization:tuhh",
            summary: {
              sample_metrics: { precision: 0.9, recall: 0.8, f1: 0.85 },
              event_metrics: {
                precision: 0.88,
                recall: 0.75,
                false_alarm_event_count: 1,
              },
            },
            trajectory: [],
            event_matches: [],
          }),
        });
      }
      return Promise.resolve({ ok: false, status: 404, json: async () => ({}) });
    });

    render(<App />);
    await waitFor(() =>
      expect(screen.getByText("Read-only demo")).toBeVisible(),
    );
    // While /api/datasets is still in flight, Localization tab must stay visible and selected.
    expect(screen.getByRole("tab", { name: "Localization" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(window.location.search).toBe("?view=localization");

    await act(async () => {
      resolveDatasets({
        ok: true,
        json: async () => ({
          default_dataset_id: "localization:tuhh",
          datasets: [
            {
              dataset_id: "localization:tuhh",
              name: "TUHH Localization",
              source: "public_dataset",
              capabilities: {
                health: "unsupported",
                recordings: "unsupported",
                localization: "ready",
              },
            },
          ],
        }),
      });
    });

    await waitFor(() =>
      expect(screen.getByRole("tab", { name: "Localization" })).toHaveAttribute(
        "aria-selected",
        "true",
      ),
    );
    expect(window.location.search).toBe("?view=localization");
  });

  it("defers initial offline view handoff until /api/datasets resolves even when /api/health resolves first", async () => {
    let resolveDatasets;
    fetch.mockImplementation((url) => {
      if (url.includes("/api/health")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            status: "ready",
            mode: "offline",
            services: { projection_api: "ready" },
          }),
        });
      }
      if (url.endsWith("/api/datasets")) {
        return new Promise((resolve) => {
          resolveDatasets = resolve;
        });
      }
      if (url.includes("/api/localization/evaluation")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            status: "available",
            dataset_id: "localization:tuhh",
            summary: {
              sample_metrics: { precision: 0.9, recall: 0.8, f1: 0.85 },
              event_metrics: {
                precision: 0.88,
                recall: 0.75,
                false_alarm_event_count: 1,
              },
            },
            trajectory: [],
            event_matches: [],
          }),
        });
      }
      return Promise.resolve({ ok: false, status: 404, json: async () => ({}) });
    });

    render(<App />);
    await waitFor(() =>
      expect(screen.getByText("Offline mode")).toBeVisible(),
    );

    await act(async () => {
      resolveDatasets({
        ok: true,
        json: async () => ({
          default_dataset_id: "localization:tuhh",
          datasets: [
            {
              dataset_id: "localization:tuhh",
              name: "TUHH · Saved localization evaluation",
              source: "public_dataset",
              capabilities: {
                health: "unsupported",
                recordings: "unsupported",
                localization: "ready",
              },
            },
          ],
        }),
      });
    });

    await waitFor(() =>
      expect(screen.getByRole("tab", { name: "Localization" })).toHaveAttribute(
        "aria-selected",
        "true",
      ),
    );
    expect(window.location.search).toBe("?view=localization");
  });

  it("shows Corpus and Compare workspace tabs, hides single-dataset context on workspace views, and hands off into Recording", async () => {
    fetch.mockImplementation((url) => {
      if (url.endsWith("/api/health")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            status: "ready",
            mode: "offline",
            services: { projection_api: "ready" },
          }),
        });
      }
      if (url.endsWith("/api/datasets")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            default_dataset_id: "run_a",
            datasets: [
              {
                dataset_id: "run_a",
                name: "Run A",
                source: "public_dataset",
                capabilities: {
                  health: "unsupported",
                  recordings: "ready",
                  localization: "unsupported",
                },
              },
              {
                dataset_id: "run_b",
                name: "Run B",
                source: "public_dataset",
                capabilities: {
                  health: "unsupported",
                  recordings: "ready",
                  localization: "unsupported",
                },
              },
            ],
          }),
        });
      }
      if (url.includes("/api/investigations/search?")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            summary: {
              recording_count: 2,
              total_duration_s: 90,
              total_incidents: 1,
              matching_recording_count: 1,
              matching_incident_count: 1,
              top_event_types: [{ event_type: "frame_gap", count: 1 }],
              available_topics: ["/cam"],
              available_event_types: ["frame_gap"],
              available_metrics: [],
            },
            recordings: [
              {
                dataset_id: "run_b",
                name: "Run B",
                role: "benchmark",
                status: "ready",
                analysis_id: "b".repeat(32),
                duration_s: 45,
                message_count: 900,
                total_incident_count: 1,
                matching_incident_count: 1,
                matched_metrics: [],
                top_incidents: [],
              },
            ],
            incidents: [
              {
                dataset_id: "run_b",
                dataset_name: "Run B",
                analysis_id: "b".repeat(32),
                incident_id: "inc-b-1",
                title: "Camera frame gap",
                family: "recorded_gap",
                severity: "warn",
                start_s: 10.0,
                end_s: 12.0,
                topic: "/cam",
                event_type: "frame_gap",
                domain: "timing",
              },
            ],
          }),
        });
      }
      if (url.includes("/api/investigations/compare?")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            schema_version: 1,
            comparison_version: 1,
            status: "PASS",
            reasons: [],
            comparability: {
              comparable: true,
              duration_ratio: 1.0,
              shared_topic_ratio: 1.0,
              warnings: [],
            },
            baseline: {
              dataset_id: "run_a",
              name: "Run A",
              analysis_id: "a".repeat(32),
              bag_id: "run_a",
              status: "ready",
              duration_s: 45,
              message_count: 900,
              topic_count: 1,
              anomaly_count: 0,
              incident_count: 0,
            },
            candidate: {
              dataset_id: "run_b",
              name: "Run B",
              analysis_id: "b".repeat(32),
              bag_id: "run_b",
              status: "ready",
              duration_s: 45,
              message_count: 900,
              topic_count: 1,
              anomaly_count: 0,
              incident_count: 0,
            },
            thresholds: {
              rate_drop_ratio_warn: 0.2,
              gap_increase_ratio_warn: 1.5,
              min_gap_increase_ms: 25,
            },
            counts: {
              missing_topics: 0,
              added_topics: 0,
              matched_topics: 1,
              regressed_topics: 0,
              baseline_anomalies: 0,
              candidate_anomalies: 0,
              new_anomaly_groups: 0,
              resolved_anomaly_groups: 0,
              baseline_incidents: 0,
              candidate_incidents: 0,
              incident_count_delta: 0,
              new_incident_groups: 0,
              resolved_incident_groups: 0,
              matched_domain_metrics: 0,
              degraded_domain_metrics: 0,
            },
            topics: { missing: [], added: [], matched: [] },
            anomalies: { new: [], resolved: [], changed: [] },
            incidents: { groups: [] },
            domain_metrics: { matched: [], degraded: [] },
          }),
        });
      }
      if (
        url.endsWith("/api/investigations/run_a") ||
        url.endsWith("/api/investigations/run_b")
      ) {
        const isB = url.endsWith("run_b");
        return Promise.resolve({
          ok: true,
          json: async () => ({
            dataset_id: isB ? "run_b" : "run_a",
            analysis_id: (isB ? "b" : "a").repeat(32),
            origin_ns: "1700000000000000000",
            duration_s: 45,
            message_count: 900,
            preview_count: 0,
            verified_previews: 0,
            extraction_errors: 0,
            incident_count: 0,
            cases: [],
            reference_topics: [],
            coverage: [],
            topic_health: [],
            integrity: "local_digest_only",
            source_sha256: "abc",
          }),
        });
      }
      if (url.includes("/interval?")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            analysis_id: "b".repeat(32),
            previews: [],
            events: [],
            event_count: 0,
            series: [],
          }),
        });
      }
      return Promise.resolve({ ok: false, status: 404, json: async () => ({}) });
    });

    render(<App />);

    await waitFor(() => {
      expect(
        screen.getByRole("tab", { name: "Corpus" }),
      ).toHaveAccessibleDescription("2 recordings");
      expect(
        screen.getByRole("tab", { name: "Compare" }),
      ).toHaveAccessibleDescription("Side-by-side");
    });

    // Recording view shows shared dataset context
    expect(
      screen.getByRole("region", { name: "Shared dataset context" }),
    ).toBeVisible();

    // Switching to Compare hides single-recording DatasetContext bar
    fireEvent.click(screen.getByRole("tab", { name: "Compare" }));
    await waitFor(() => {
      expect(screen.getByText("PASS")).toBeVisible();
    });
    expect(
      screen.queryByRole("region", { name: "Shared dataset context" }),
    ).not.toBeInTheDocument();

    // Switching to Corpus keeps DatasetContext hidden and renders matching incident
    fireEvent.click(screen.getByRole("tab", { name: "Corpus" }));
    const openBtn = await screen.findByRole("button", {
      name: /Open in Recording/i,
    });
    expect(
      screen.queryByRole("region", { name: "Shared dataset context" }),
    ).not.toBeInTheDocument();

    // Handoff from Corpus switches to Recording and selects run_b
    fireEvent.click(openBtn);
    await waitFor(() => {
      expect(screen.getByRole("tab", { name: "Recording" })).toHaveAttribute(
        "aria-selected",
        "true",
      );
      expect(screen.getByLabelText("Dataset")).toHaveValue("run_b");
    });
  });

  it("keeps ?view=compare intact on offline load and parses initial recording deep-link URL params", async () => {
    window.history.replaceState(null, "", "/?view=compare");
    fetch.mockImplementation((url) => {
      if (url.endsWith("/api/health")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            status: "ready",
            mode: "offline",
            services: { projection_api: "ready" },
          }),
        });
      }
      if (url.endsWith("/api/datasets")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            default_dataset_id: "localization:only",
            datasets: [
              {
                dataset_id: "localization:only",
                name: "Localization Only",
                source: "public_dataset",
                capabilities: {
                  health: "unsupported",
                  recordings: "unsupported",
                  localization: "ready",
                },
              },
              {
                dataset_id: "run_a",
                name: "Run A",
                source: "public_dataset",
                capabilities: {
                  health: "unsupported",
                  recordings: "ready",
                  localization: "unsupported",
                },
              },
              {
                dataset_id: "run_b",
                name: "Run B",
                source: "public_dataset",
                capabilities: {
                  health: "unsupported",
                  recordings: "ready",
                  localization: "unsupported",
                },
              },
            ],
          }),
        });
      }
      if (url.includes("/api/investigations/compare?")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            schema_version: 1,
            comparison_version: 1,
            status: "PASS",
            reasons: [],
            comparability: {
              comparable: true,
              duration_ratio: 1,
              shared_topic_ratio: 1,
              warnings: [],
            },
            baseline: {
              dataset_id: "run_a",
              name: "Run A",
              analysis_id: "a".repeat(32),
              bag_id: "a",
              status: "ready",
              duration_s: 10,
              message_count: 100,
              topic_count: 1,
              anomaly_count: 0,
              incident_count: 0,
            },
            candidate: {
              dataset_id: "run_b",
              name: "Run B",
              analysis_id: "b".repeat(32),
              bag_id: "b",
              status: "ready",
              duration_s: 10,
              message_count: 100,
              topic_count: 1,
              anomaly_count: 0,
              incident_count: 0,
            },
            thresholds: {
              rate_drop_ratio_warn: 0.2,
              gap_increase_ratio_warn: 1.5,
              min_gap_increase_ms: 25,
            },
            counts: {
              missing_topics: 0,
              added_topics: 0,
              matched_topics: 1,
              regressed_topics: 0,
              baseline_anomalies: 0,
              candidate_anomalies: 0,
              new_anomaly_groups: 0,
              resolved_anomaly_groups: 0,
              baseline_incidents: 0,
              candidate_incidents: 0,
              incident_count_delta: 0,
              new_incident_groups: 0,
              resolved_incident_groups: 0,
              matched_domain_metrics: 0,
              degraded_domain_metrics: 0,
            },
            topics: { missing: [], added: [], matched: [] },
            anomalies: { new: [], resolved: [], changed: [] },
            incidents: { groups: [] },
            domain_metrics: { matched: [], degraded: [] },
          }),
        });
      }
      return Promise.resolve({ ok: false, status: 404, json: async () => ({}) });
    });

    const firstRender = render(<App />);
    await waitFor(() => {
      expect(screen.getByRole("tab", { name: "Compare" })).toHaveAttribute(
        "aria-selected",
        "true",
      );
      expect(screen.getByText("PASS")).toBeVisible();
    });
    expect(window.location.search).toBe("?view=compare");
    firstRender.unmount();

    // Now test initial deep-link URL params for recordings
    localStorage.clear();
    window.history.replaceState(
      null,
      "",
      "/?view=recordings&dataset=run_b&incident=inc-42&t=12.5",
    );
    render(<App />);
    await waitFor(() => {
      expect(screen.getByRole("tab", { name: "Recording" })).toHaveAttribute(
        "aria-selected",
        "true",
      );
      expect(screen.getByLabelText("Dataset")).toHaveValue("run_b");
    });
  });

  it("shows loading state on cold /?view=compare load and redirects cleanly to Recording on a 1-recording workspace", async () => {
    window.history.replaceState(null, "", "/?view=compare");
    let resolveDatasets;
    fetch.mockImplementation((url) => {
      if (url.endsWith("/api/health")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            status: "ready",
            mode: "offline",
            services: { projection_api: "ready" },
          }),
        });
      }
      if (url.endsWith("/api/datasets")) {
        return new Promise((resolve) => {
          resolveDatasets = () =>
            resolve({
              ok: true,
              json: async () => ({
                default_dataset_id: "only_run",
                datasets: [
                  {
                    dataset_id: "only_run",
                    name: "Only Run",
                    source: "public_dataset",
                    capabilities: {
                      health: "unsupported",
                      recordings: "ready",
                      localization: "unsupported",
                    },
                  },
                ],
              }),
            });
        });
      }
      if (url.endsWith("/api/investigations/only_run")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            dataset_id: "only_run",
            analysis_id: "a".repeat(32),
            origin_ns: "1700000000000000000",
            duration_s: 30,
            message_count: 500,
            preview_count: 0,
            verified_previews: 0,
            extraction_errors: 0,
            incident_count: 0,
            cases: [],
            reference_topics: [],
            coverage: [],
            topic_health: [],
            integrity: "local_digest_only",
            source_sha256: "abc",
          }),
        });
      }
      if (url.includes("/interval?")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            analysis_id: "a".repeat(32),
            previews: [],
            events: [],
            event_count: 0,
            series: [],
          }),
        });
      }
      return Promise.resolve({ ok: false, status: 404, json: async () => ({}) });
    });

    render(<App />);

    // Before /api/datasets resolves, Compare shows a loading state instead of flashing "0 prepared recordings are available".
    expect(await screen.findByText("Loading prepared recordings…")).toBeVisible();
    expect(
      screen.queryByText(/0 prepared recordings are available/i),
    ).not.toBeInTheDocument();

    // Once datasets resolve with only 1 recording, Compare tab hides and activeView redirects to Recording.
    await act(async () => {
      resolveDatasets();
    });

    await waitFor(() => {
      expect(
        screen.queryByRole("tab", { name: "Compare" }),
      ).not.toBeInTheDocument();
      const recordingTab = screen.getByRole("tab", { name: "Recording" });
      expect(recordingTab).toHaveAttribute("aria-selected", "true");
      expect(recordingTab).toHaveAttribute("tabindex", "0");
    });
  });

  it("clears stale recording deep-link URL params when switching datasets or after deep-link navigation settles", async () => {
    window.history.replaceState(
      null,
      "",
      "/?view=recordings&dataset=ds_a&incident=inc_1&t=5.5&end=7.5",
    );
    fetch.mockImplementation((url) => {
      if (url.endsWith("/api/health")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            status: "ready",
            mode: "offline",
            services: { projection_api: "ready" },
          }),
        });
      }
      if (url.endsWith("/api/datasets")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            default_dataset_id: "ds_a",
            datasets: [
              {
                dataset_id: "ds_a",
                name: "Dataset A",
                source: "public_dataset",
                selectable: true,
                capabilities: {
                  health: "unsupported",
                  recordings: "ready",
                  localization: "unsupported",
                },
              },
              {
                dataset_id: "ds_b",
                name: "Dataset B",
                source: "public_dataset",
                selectable: true,
                capabilities: {
                  health: "unsupported",
                  recordings: "ready",
                  localization: "unsupported",
                },
              },
            ],
          }),
        });
      }
      if (url.endsWith("/api/investigations/ds_a") || url.endsWith("/api/investigations/ds_b")) {
        const isB = url.endsWith("/ds_b");
        return Promise.resolve({
          ok: true,
          json: async () => ({
            dataset_id: isB ? "ds_b" : "ds_a",
            analysis_id: (isB ? "b" : "a").repeat(32),
            origin_ns: "1700000000000000000",
            duration_s: 30,
            message_count: 500,
            preview_count: 0,
            verified_previews: 0,
            extraction_errors: 0,
            incident_count: isB ? 0 : 1,
            cases: [],
            reference_topics: [],
            coverage: [],
            topic_health: [],
            integrity: "local_digest_only",
            source_sha256: "abc",
          }),
        });
      }
      if (url.includes("/incidents/inc_1?")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            incident_id: "inc_1",
            analysis_id: "a".repeat(32),
            title: "Deep-linked incident",
            topics: ["/cam"],
            start_s: 5.5,
            end_s: 7.5,
            display_start_s: 4,
            display_end_s: 9,
            focus_s: 5.5,
            member_count: 1,
            explanation_status: "supported",
            plot_hints: [],
            observations: [],
            evidence: [],
            possibilities: [],
            limits: [],
            next_checks: [],
            member_events: [],
            member_offset: 0,
          }),
        });
      }
      if (url.includes("/incidents?")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            analysis_id: "a".repeat(32),
            total_count: 1,
            incidents: [
              {
                incident_id: "inc_1",
                title: "Deep-linked incident",
                topics: ["/cam"],
                start_s: 5.5,
                end_s: 7.5,
                member_count: 1,
                explanation_status: "supported",
              },
            ],
          }),
        });
      }
      if (url.includes("/interval?")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            analysis_id: url.includes("/ds_b/") ? "b".repeat(32) : "a".repeat(32),
            previews: [],
            events: [],
            event_count: 0,
            series: [],
          }),
        });
      }
      if (url.endsWith("/preparation")) {
        return Promise.resolve({ ok: true, json: async () => ({ status: "idle" }) });
      }
      return Promise.resolve({ ok: false, status: 404, json: async () => ({}) });
    });

    // Pre-seed localStorage with ds_b so we verify the deep-linked ds_a is persisted
    // before URL deep-link parameters are cleared.
    localStorage.setItem("workbench.dataset", "ds_b");

    const first = render(<App />);

    await waitFor(() => {
      expect(screen.getByLabelText("Dataset")).toHaveValue("ds_a");
      expect(window.location.search).toBe("?view=recordings");
      expect(localStorage.getItem("workbench.dataset")).toBe("ds_a");
    });

    // Immediate refresh right after deep-link navigation keeps ds_a (does not revert to ds_b).
    first.unmount();
    const afterDeepLinkRefresh = render(<App />);
    await waitFor(() => {
      expect(screen.getByLabelText("Dataset")).toHaveValue("ds_a");
    });

    // Also verify switching datasets clears stale URL params even if they were still present.
    window.history.replaceState(
      null,
      "",
      "/?view=recordings&dataset=ds_a&incident=inc_1&t=5.5&end=7.5",
    );
    fireEvent.click(screen.getByLabelText("Dataset"));
    fireEvent.click(await screen.findByRole("option", { name: /Dataset B/ }));

    await waitFor(() => {
      expect(screen.getByLabelText("Dataset")).toHaveValue("ds_b");
    });
    const params = new URLSearchParams(window.location.search);
    expect(params.get("dataset")).toBeNull();
    expect(params.get("incident")).toBeNull();
    expect(params.get("t")).toBeNull();
    expect(params.get("end")).toBeNull();
    expect(params.get("view")).toBe("recordings");
    expect(localStorage.getItem("workbench.dataset")).toBe("ds_b");

    // Simulated refresh after switching keeps ds_b instead of restoring ds_a.
    afterDeepLinkRefresh.unmount();
    render(<App />);
    await waitFor(() => {
      expect(screen.getByLabelText("Dataset")).toHaveValue("ds_b");
    });
  });

  it("does not persist automatic placeholder dataset selection on a fresh visit", async () => {
    localStorage.clear();
    window.history.replaceState(null, "", "/?view=recordings");

    fetch.mockImplementation((url) => {
      if (url.includes("/api/health")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({ status: "ready", mode: "offline" }),
        });
      }
      if (url.includes("/api/datasets")) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            default_dataset_id: "server_default",
            datasets: [
              {
                dataset_id: "warehouse_run_17",
                name: "Warehouse 17",
                catalog_visible: false,
                capabilities: { recordings: "ready", localization: "not_prepared" },
              },
              {
                dataset_id: "server_default",
                name: "Server Default",
                capabilities: { recordings: "ready", localization: "not_prepared" },
              },
            ],
          }),
        });
      }
      if (url.includes("/api/investigations/")) {
        return Promise.resolve({ ok: false, status: 404, json: async () => ({}) });
      }
      return Promise.resolve({ ok: false, status: 404, json: async () => ({}) });
    });

    render(<App />);
    await waitFor(() => {
      expect(screen.getByLabelText("Dataset")).toHaveValue("server_default");
    });
    expect(localStorage.getItem("workbench.dataset")).toBeNull();
  });
});
