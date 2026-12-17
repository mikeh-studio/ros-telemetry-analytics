import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import RecordingInvestigation from "./RecordingInvestigation";
const metadata = (id) => ({
  dataset_id: id,
  analysis_id: id.repeat(32),
  name: id,
  duration_s: 10,
  message_count: 10,
  cases: [],
  reference_topics: [],
  coverage: [],
  integrity: "local_digest_only",
  source_sha256: "abc",
  event_count: 0,
  events: [],
});
const interval = (id) => ({
  analysis_id: id.repeat(32),
  previews: [],
  events: [],
  event_count: 0,
  series: [
    {
      topic: `/${id}`,
      domain: "images",
      field: "mean_intensity",
      frame: "camera",
      unit: "0–255",
      points: [{ t: 0, min: 1, max: 99, value: 50, count: 2 }],
    },
  ],
});
const response = (body) => ({ ok: true, json: async () => body });
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("opens offline evidence and moves a shared cursor without replay or another request", async () => {
  const fetch = vi.fn(async (url) =>
    response(
      url.endsWith("/investigations")
        ? {
            datasets: [
              { dataset_id: "a", name: "Recording A", status: "ready" },
            ],
          }
        : url.includes("/interval?")
          ? interval("a")
          : metadata("a"),
    ),
  );
  vi.stubGlobal("fetch", fetch);
  render(<RecordingInvestigation apiUrl="" active datasetId="a" />);
  const cursor = await screen.findByRole("slider", {
    name: "Recorded time cursor",
  });
  const count = fetch.mock.calls.length;
  fireEvent.change(cursor, { target: { value: "5" } });
  expect(cursor).toHaveValue("5");
  expect(fetch).toHaveBeenCalledTimes(count);
  expect(
    screen.getAllByRole("img", { name: "mean_intensity for /a" }),
  ).toHaveLength(3);
  expect(fetch.mock.calls.some(([url]) => url.includes("replay"))).toBe(false);
  fireEvent.change(screen.getByLabelText("Interval end seconds"), {
    target: { value: "99" },
  });
  fireEvent.submit(
    screen.getByRole("button", { name: "Inspect interval" }).closest("form"),
  );
  expect(screen.getByRole("alert")).toHaveTextContent("inside the recording");
});

it("ignores a slow old dataset response after switching recordings", async () => {
  let finishOld;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url) => {
      if (url.endsWith("/investigations"))
        return response({
          datasets: ["a", "b"].map((id) => ({
            dataset_id: id,
            name: `Recording ${id}`,
            status: "ready",
          })),
        });
      if (url.includes("/a/interval"))
        return new Promise((resolve) => {
          finishOld = resolve;
        });
      if (url.includes("/b/interval")) return response(interval("b"));
      return response(metadata(url.endsWith("/a") ? "a" : "b"));
    }),
  );
  const { rerender } = render(
    <RecordingInvestigation apiUrl="" active datasetId="a" />,
  );
  await waitFor(() => expect(finishOld).toBeDefined());
  rerender(<RecordingInvestigation apiUrl="" active datasetId="b" />);
  await screen.findByRole("slider");
  await act(async () => finishOld(response(interval("a"))));
  expect(
    screen.queryAllByRole("img", { name: "mean_intensity for /a" }),
  ).toHaveLength(0);
  expect(
    screen.getAllByRole("img", { name: "mean_intensity for /b" }),
  ).toHaveLength(3);
});

it("shows stale evidence and does not render an earlier recording", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url) =>
      url.endsWith("/preparation")
        ? response({ status: "idle" })
        : url.endsWith("/investigations")
          ? response({
              datasets: [{ dataset_id: "a", name: "A", status: "stale" }],
            })
          : { ok: false, json: async () => ({ detail: "Evidence is stale" }) },
    ),
  );
  render(<RecordingInvestigation apiUrl="" active datasetId="a" />);

  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Evidence is stale",
  );
  expect(screen.queryByRole("slider")).not.toBeInTheDocument();
});

it("opens generated evidence without curated cases, targets a signal, and clears on manual interval changes", async () => {
  const m = {
    ...metadata("a"),
    origin_ns: "1000000000000000000",
    incident_count: 1,
  };
  const entry = {
    incident_id: "generated",
    title: "Image content warning",
    topics: ["/a"],
    start_s: 1,
    end_s: 2,
    member_count: 1,
    explanation_status: "supported",
  };
  const detail = {
    ...entry,
    analysis_id: m.analysis_id,
    display_start_s: 0,
    display_end_s: 4,
    focus_s: 1,
    plot_hints: [{ topic: "/a", field: "mean_intensity" }],
    observations: [
      {
        rule_id: "dark_frames",
        text: "Measured darkness",
        evidence_refs: ["event"],
      },
    ],
    evidence: [
      {
        id: "event",
        topic: "/a",
        field: "mean_intensity",
        start_timestamp_ns: "1000000001000000000",
        parameters: {},
      },
    ],
    possibilities: [],
    limits: ["Cause unknown"],
    next_checks: [],
    member_events: [],
    member_offset: 0,
  };
  const fetch = vi.fn(async (url) =>
    response(
      url.includes("/incidents/generated?")
        ? detail
        : url.includes("/incidents?")
          ? { analysis_id: m.analysis_id, total_count: 1, incidents: [entry] }
          : url.includes("/interval?")
            ? interval("a")
            : m,
    ),
  );
  vi.stubGlobal("fetch", fetch);
  render(<RecordingInvestigation apiUrl="" active datasetId="a" />);
  fireEvent.click(
    await screen.findByRole("button", { name: /Image content warning/ }),
  );
  expect(await screen.findByText("Measured darkness")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: /Inspect \/a/ }));
  await waitFor(() =>
    expect(
      fetch.mock.calls.some(
        ([url]) =>
          url.includes("field=mean_intensity") && url.includes("topic=%2Fa"),
      ),
    ).toBe(true),
  );
  expect(
    screen.getByRole("slider", { name: "Recorded time cursor" }),
  ).toHaveValue("1");
  fireEvent.submit(
    screen.getByRole("button", { name: "Inspect interval" }).closest("form"),
  );
  expect(screen.queryByText("Measured darkness")).not.toBeInTheDocument();
  expect(fetch.mock.calls.some(([url]) => url.includes("replay"))).toBe(false);
});

it("keeps coverage for different message types on one topic distinct", async () => {
  const error = vi.spyOn(console, "error").mockImplementation(() => {});
  const m = {
    ...metadata("a"),
    coverage: ["tf/msg/tfMessage", "tf2_msgs/msg/TFMessage"].map(
      (message_type) => ({
        topic: "/tf",
        message_type,
        analyzed_message_count: 2,
        message_count: 2,
        extraction_error_count: 0,
        analysis_status: "full",
      }),
    ),
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url) =>
      response(url.includes("/interval?") ? interval("a") : m),
    ),
  );
  try {
    render(<RecordingInvestigation apiUrl="" active datasetId="a" />);
    expect(await screen.findByText("tf/msg/tfMessage")).toBeInTheDocument();
    expect(screen.getByText("tf2_msgs/msg/TFMessage")).toBeInTheDocument();
    expect(error).not.toHaveBeenCalled();
  } finally {
    error.mockRestore();
  }
});

it("recovers stale evidence through a rebuild and loads the new analysis automatically", async () => {
  let rebuilt = false;
  const fetch = vi.fn(async (url, options = {}) => {
    if (url.endsWith("/preparation")) {
      if (options.method === "POST") {
        rebuilt = true;
        return response({ status: "completed", analysis_id: "a".repeat(32) });
      }
      return response({ status: "idle" });
    }
    if (!rebuilt)
      return { ok: false, json: async () => ({ detail: "Evidence is stale" }) };
    return response(url.includes("/interval?") ? interval("a") : metadata("a"));
  });
  vi.stubGlobal("fetch", fetch);
  render(<RecordingInvestigation apiUrl="" active datasetId="a" />);
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Evidence is stale",
  );
  const refreshButton = await screen.findByRole("button", {
    name: "Refresh analysis",
  });
  expect(
    screen.getAllByRole("button", { name: "Refresh analysis" }),
  ).toHaveLength(1);
  expect(
    screen.queryByRole("button", { name: "Rebuild evidence" }),
  ).not.toBeInTheDocument();
  fireEvent.click(refreshButton);
  expect(
    await screen.findByRole("slider", { name: "Recorded time cursor" }),
  ).toBeVisible();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(
    screen.queryByText(/prepare_investigations.py/),
  ).not.toBeInTheDocument();
});

function pagedIncident(analysisId, offset = 0) {
  return {
    incident_id: "paged",
    analysis_id: analysisId,
    title: "Paged image warning",
    topics: ["/a"],
    start_s: 1,
    end_s: 2,
    member_count: 51,
    explanation_status: "supported",
    display_start_s: 0,
    display_end_s: 4,
    focus_s: 1,
    plot_hints: [{ topic: "/a", field: "mean_intensity" }],
    observations: [],
    evidence: [],
    possibilities: [],
    limits: [],
    next_checks: [],
    member_events: [],
    member_offset: offset,
    next_member_offset: offset === 0 ? 50 : null,
  };
}

function mockPagedRecording() {
  const m = { ...metadata("a"), incident_count: 1 };
  const fetch = vi.fn(async (url) => {
    if (url.includes("/incidents/paged?")) {
      const offset = Number(
        new URL(url, "http://test").searchParams.get("member_offset"),
      );
      return response(pagedIncident(m.analysis_id, offset));
    }
    if (url.includes("/incidents?"))
      return response({
        analysis_id: m.analysis_id,
        total_count: m.incident_count,
        incidents: m.incident_count ? [pagedIncident(m.analysis_id)] : [],
      });
    if (url.includes("/interval?"))
      return response({
        ...interval("a"),
        analysis_id: m.analysis_id,
        series: [
          ...interval("a").series,
          { ...interval("a").series[0], field: "sharpness_score" },
        ],
      });
    if (url.endsWith("/preparation")) return response({ status: "idle" });
    return response({ ...m });
  });
  vi.stubGlobal("fetch", fetch);
  return { m, fetch };
}

it("preserves incident, cursor, draft and signal across warning pages and tab switches", async () => {
  const { fetch } = mockPagedRecording();
  const { rerender } = render(
    <RecordingInvestigation apiUrl="" active datasetId="a" />,
  );
  fireEvent.click(
    await screen.findByRole("button", { name: /Paged image warning/ }),
  );
  await waitFor(() =>
    expect(
      screen.getByRole("slider", { name: "Recorded time cursor" }),
    ).toHaveAttribute("max", "4"),
  );
  fireEvent.change(screen.getByRole("slider"), { target: { value: "3" } });
  fireEvent.change(screen.getByLabelText("Interval end seconds"), {
    target: { value: "3.5" },
  });
  fireEvent.change(screen.getByLabelText("Signal 1"), {
    target: { value: "1" },
  });
  fireEvent.click(screen.getByText("Original warnings · 51"));
  const intervalRequests = () =>
    fetch.mock.calls.filter(([url]) => url.includes("/interval?")).length;
  const before = intervalRequests();
  const explanation = screen.getByRole("article", {
    name: "Incident explanation",
  });
  const warnings = screen
    .getByText("Original warnings · 51")
    .closest("details");
  const originalFetch = fetch.getMockImplementation();
  let finishPage;
  fetch.mockImplementation((url, ...args) =>
    url.includes("member_offset=50")
      ? new Promise((resolve) => {
          finishPage = () => resolve(originalFetch(url, ...args));
        })
      : originalFetch(url, ...args),
  );
  fireEvent.click(screen.getByRole("button", { name: "Next warnings" }));
  await waitFor(() => expect(finishPage).toBeDefined());
  expect(screen.getByRole("article", { name: "Incident explanation" })).toBe(
    explanation,
  );
  expect(warnings).toHaveAttribute("open");
  await act(async () => finishPage());
  await waitFor(() =>
    expect(
      screen.getByRole("button", { name: "Previous warnings" }),
    ).toBeEnabled(),
  );
  expect(screen.getByRole("slider")).toHaveValue("3");
  expect(screen.getByRole("slider")).toHaveAttribute("max", "4");
  expect(screen.getByLabelText("Interval end seconds")).toHaveValue(3.5);
  expect(screen.getByLabelText("Signal 1")).toHaveValue("1");
  expect(intervalRequests()).toBe(before);
  expect(warnings).toHaveAttribute("open");

  const metadataRequests = () =>
    fetch.mock.calls.filter(([url]) => url.endsWith("/investigations/a"))
      .length;
  const beforeReturn = metadataRequests();
  rerender(<RecordingInvestigation apiUrl="" active={false} datasetId="a" />);
  rerender(<RecordingInvestigation apiUrl="" active datasetId="a" />);
  await waitFor(() => expect(metadataRequests()).toBe(beforeReturn + 1));
  expect(screen.getByRole("slider")).toHaveValue("3");
  expect(screen.getByLabelText("Interval end seconds")).toHaveValue(3.5);
  expect(screen.getByLabelText("Signal 1")).toHaveValue("1");
  expect(
    screen.getByRole("button", { name: "Previous warnings" }),
  ).toBeEnabled();
  expect(intervalRequests()).toBe(before);
});

it("does not refetch the outgoing window while the first incident loads", async () => {
  const { fetch } = mockPagedRecording();
  render(<RecordingInvestigation apiUrl="" active datasetId="a" />);
  await waitFor(() =>
    expect(
      screen.getByRole("slider", { name: "Recorded time cursor" }),
    ).toHaveAttribute("max", "4"),
  );
  const windows = fetch.mock.calls
    .map(([url]) => url)
    .filter((url) => url.includes("/interval?"))
    .map((url) => {
      const query = new URL(url, "http://test").searchParams;
      const signal = query.get("field")
        ? ` ${query.get("topic")}:${query.get("field")}`
        : "";
      return `${query.get("start_s")}-${query.get("end_s")}${signal}`;
    });
  // One request for the full recording before the incident is chosen, then
  // the incident window (unfiltered plus its plot hint) and nothing else.
  expect(windows.sort()).toEqual(["0-10", "0-4", "0-4 /a:mean_intensity"]);
});

it("recovers when the first incident fails to load and retries on click", async () => {
  const { fetch } = mockPagedRecording();
  const succeed = fetch.getMockImplementation();
  let failures = 1;
  fetch.mockImplementation(async (url, ...args) => {
    if (url.includes("/incidents/paged?") && failures > 0) {
      failures -= 1;
      return { ok: false, status: 503, json: async () => ({ detail: "Busy" }) };
    }
    return succeed(url, ...args);
  });
  const fullWindowRequests = () =>
    fetch.mock.calls.filter(
      ([url]) =>
        url.includes("/interval?") &&
        url.includes("start_s=0&") &&
        url.includes("end_s=10"),
    ).length;
  render(<RecordingInvestigation apiUrl="" active datasetId="a" />);
  expect(await screen.findByRole("alert")).toHaveTextContent("Busy.");
  // Signals for the current window load again instead of waiting on the incident.
  await waitFor(() => expect(fullWindowRequests()).toBe(2));
  // The full recording's plot comes back before any retry.
  await waitFor(() =>
    expect(
      screen.getByRole("slider", { name: "Recorded time cursor" }),
    ).toHaveAttribute("max", "10"),
  );
  fireEvent.click(
    await screen.findByRole("button", { name: /Paged image warning/ }),
  );
  await waitFor(() =>
    expect(
      screen.getByRole("slider", { name: "Recorded time cursor" }),
    ).toHaveAttribute("max", "4"),
  );
  expect(screen.queryByText(/Busy/)).not.toBeInTheDocument();
  expect(
    screen.getByRole("article", { name: "Incident explanation" }),
  ).toBeInTheDocument();
});

it("resets retained context when the analysis changes while away", async () => {
  const { m } = mockPagedRecording();
  const { rerender } = render(
    <RecordingInvestigation apiUrl="" active datasetId="a" />,
  );
  fireEvent.click(
    await screen.findByRole("button", { name: /Paged image warning/ }),
  );
  await waitFor(() =>
    expect(screen.getByRole("slider")).toHaveAttribute("max", "4"),
  );
  fireEvent.change(screen.getByRole("slider"), { target: { value: "3" } });
  rerender(<RecordingInvestigation apiUrl="" active={false} datasetId="a" />);
  m.analysis_id = "new-analysis";
  m.incident_count = 0;
  rerender(<RecordingInvestigation apiUrl="" active datasetId="a" />);
  await screen.findByText(/No incidents found by the current checks/);
  await waitFor(() =>
    expect(screen.getByRole("slider")).toHaveAttribute("max", "10"),
  );
  expect(screen.getByRole("slider")).toHaveValue("0");
  expect(
    screen.queryByRole("article", { name: "Incident explanation" }),
  ).not.toBeInTheDocument();
});

it("removes retained evidence if revalidation reports it stale", async () => {
  const { fetch } = mockPagedRecording();
  const { rerender } = render(
    <RecordingInvestigation apiUrl="" active datasetId="a" />,
  );
  await screen.findByRole("slider");
  rerender(<RecordingInvestigation apiUrl="" active={false} datasetId="a" />);
  const original = fetch.getMockImplementation();
  fetch.mockImplementation(async (url) =>
    url.endsWith("/investigations/a")
      ? { ok: false, json: async () => ({ detail: "Evidence is stale" }) }
      : original(url),
  );
  rerender(<RecordingInvestigation apiUrl="" active datasetId="a" />);
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Evidence is stale",
  );
  expect(screen.queryByRole("slider")).not.toBeInTheDocument();
});

it("clears displayed evidence and shows the stale callout when recordingStatus becomes stale", async () => {
  mockPagedRecording();
  const { rerender } = render(
    <RecordingInvestigation
      apiUrl=""
      active
      datasetId="a"
      recordingStatus="ready"
    />,
  );
  // Wait for the auto-selected incident's window, not the full recording's.
  await waitFor(() =>
    expect(
      screen.getByRole("slider", { name: "Recorded time cursor" }),
    ).toHaveAttribute("max", "4"),
  );
  expect(
    await screen.findByRole("article", { name: "Incident explanation" }),
  ).toBeVisible();
  expect(
    screen.getByRole("button", { name: /Paged image warning/ }),
  ).toBeVisible();

  rerender(
    <RecordingInvestigation
      apiUrl=""
      active
      datasetId="a"
      recordingStatus="stale"
    />,
  );

  expect(
    await screen.findByRole("button", { name: "Refresh analysis" }),
  ).toBeVisible();
  expect(screen.getByRole("alert")).toHaveTextContent(
    "Evidence needs refreshing",
  );
  expect(screen.queryByRole("slider")).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: /Paged image warning/ }),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("article", { name: "Incident explanation" }),
  ).not.toBeInTheDocument();
});

it("clears displayed evidence and shows Analyze recording CTA when recordingStatus becomes not_analyzed", async () => {
  mockPagedRecording();
  const { rerender } = render(
    <RecordingInvestigation
      apiUrl=""
      active
      datasetId="a"
      recordingStatus="ready"
    />,
  );
  // Wait for the auto-selected incident's window, not the full recording's.
  await waitFor(() =>
    expect(
      screen.getByRole("slider", { name: "Recorded time cursor" }),
    ).toHaveAttribute("max", "4"),
  );
  expect(
    await screen.findByRole("article", { name: "Incident explanation" }),
  ).toBeVisible();
  expect(
    screen.getByRole("button", { name: /Paged image warning/ }),
  ).toBeVisible();

  rerender(
    <RecordingInvestigation
      apiUrl=""
      active
      datasetId="a"
      recordingStatus="not_analyzed"
    />,
  );

  expect(
    await screen.findByRole("button", { name: "Analyze recording" }),
  ).toBeVisible();
  expect(screen.getByText("Recording not analyzed yet")).toBeVisible();
  expect(screen.queryByRole("slider")).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: /Paged image warning/ }),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("article", { name: "Incident explanation" }),
  ).not.toBeInTheDocument();
});

it("shows a clean Analyze recording CTA for a not_analyzed dataset and loads evidence on completion", async () => {
  let analyzed = false;
  const fetch = vi.fn(async (url, options = {}) => {
    if (url.endsWith("/preparation")) {
      if (options.method === "POST") {
        analyzed = true;
        return response({ status: "completed", analysis_id: "a".repeat(32) });
      }
      return response({ status: "idle" });
    }
    if (!analyzed) {
      return {
        ok: false,
        status: 404,
        json: async () => ({ detail: "Recording has not been analyzed yet" }),
      };
    }
    return response(
      url.includes("/interval?")
        ? {
            ...interval("local:bag.mcap"),
            analysis_id: "a".repeat(32),
          }
        : {
            ...metadata("local:bag.mcap"),
            analysis_id: "a".repeat(32),
          },
    );
  });
  vi.stubGlobal("fetch", fetch);
  const onRebuilt = vi.fn();
  render(
    <RecordingInvestigation
      apiUrl=""
      active
      datasetId="local:bag.mcap"
      recordingStatus="not_analyzed"
      onEvidenceRebuilt={onRebuilt}
    />,
  );

  expect(
    await screen.findByRole("button", { name: "Analyze recording" }),
  ).toBeEnabled();
  expect(screen.getByText("Recording not analyzed yet")).toBeVisible();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "Analyze recording" }));

  expect(
    await screen.findByRole("slider", { name: "Recorded time cursor" }),
  ).toBeVisible();
  expect(onRebuilt).toHaveBeenCalledTimes(1);
  expect(
    fetch.mock.calls.some(
      ([url, options]) =>
        url.includes("/api/investigations/local%3Abag.mcap/preparation") &&
        options?.method === "POST",
    ),
  ).toBe(true);
});

it("treats a 404 investigation response as not analyzed instead of an error alert", async () => {
  const fetch = vi.fn(async (url) => {
    if (url.endsWith("/preparation")) return response({ status: "idle" });
    return {
      ok: false,
      status: 404,
      json: async () => ({ detail: "No prepared evidence" }),
    };
  });
  vi.stubGlobal("fetch", fetch);
  render(
    <RecordingInvestigation apiUrl="" active datasetId="upload:new.bag" />,
  );

  expect(await screen.findByText("Recording not analyzed yet")).toBeVisible();
  expect(
    await screen.findByRole("button", { name: "Analyze recording" }),
  ).toBeVisible();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

it("auto-selects the first incident, propagates clip_export_available, resets zoom, and snaps cursor on preview click", async () => {
  const m = {
    ...metadata("a"),
    origin_ns: "1000000000000000000",
    incident_count: 1,
    clip_export_available: false,
  };
  const entry = {
    incident_id: "first-inc",
    title: "Dark camera frames",
    topics: ["/cam"],
    start_s: 2,
    end_s: 4,
    member_count: 3,
    explanation_status: "supported",
  };
  const incDetail = {
    ...entry,
    analysis_id: m.analysis_id,
    display_start_s: 1,
    display_end_s: 5,
    focus_s: 2,
    plot_hints: [{ topic: "/a", field: "mean_intensity" }],
    observations: [
      { rule_id: "dark_frames", text: "Auto-selected observation", evidence_refs: [] },
    ],
    evidence: [],
    possibilities: [],
    limits: ["Hardware status not established"],
    next_checks: [],
    member_events: [],
    member_offset: 0,
  };
  const intervalWithPreviews = {
    ...interval("a"),
    previews: [
      {
        id: "p1",
        t: 2.0,
        topic: "/cam",
        frame_id: "camera_optical",
        timestamp_ns: "1000000002000000000",
        verified: true,
        preview_scale: "640x480",
        image: "data:image/png;base64,iVBORw0KGgo=",
      },
      {
        id: "p2",
        t: 3.5,
        topic: "/cam",
        frame_id: "camera_optical",
        timestamp_ns: "1000000003500000000",
        verified: true,
        preview_scale: "640x480",
        image: "data:image/png;base64,iVBORw0KGgo=",
      },
    ],
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url) => {
      if (url.endsWith("/preparation")) return response({ status: "idle" });
      if (url.includes("/incidents/first-inc?")) return response(incDetail);
      if (url.includes("/incidents?"))
        return response({
          analysis_id: m.analysis_id,
          total_count: 1,
          incidents: [entry],
        });
      if (url.includes("/interval?")) return response(intervalWithPreviews);
      return response(m);
    }),
  );

  render(<RecordingInvestigation apiUrl="" active datasetId="a" />);

  // Auto-selects the first incident without requiring a click.
  expect(
    await screen.findByText("Auto-selected observation"),
  ).toBeInTheDocument();
  expect(
    screen.getByText("Source bag unavailable for clip export"),
  ).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Download clip (.mcap)" }),
  ).not.toBeInTheDocument();

  // Clicking a preview card snaps the cursor to its timestamp.
  const secondPreview = await screen.findByRole("button", {
    name: /Jump to sample \/cam at 3\.5 seconds/,
  });
  fireEvent.click(secondPreview);
  expect(
    screen.getByRole("slider", { name: "Recorded time cursor" }),
  ).toHaveValue("3.5");

  // Zoomed to incident window [1, 5], so Reset to full recording restores [0, 10].
  const resetButton = screen.getByRole("button", {
    name: "Reset to full recording",
  });
  fireEvent.click(resetButton);
  await waitFor(() =>
    expect(
      screen.getByRole("slider", { name: "Recorded time cursor" }),
    ).toHaveAttribute("max", "10"),
  );
  expect(
    screen.getByRole("slider", { name: "Recorded time cursor" }),
  ).toHaveValue("0");
});

it("renders incidents, plots, and previews in readOnly mode without mounting EvidencePreparation or fetching /preparation", async () => {
  const m = {
    ...metadata("a"),
    origin_ns: "1000000000000000000",
    incident_count: 1,
    clip_export_available: false,
  };
  const entry = {
    incident_id: "ro-inc",
    title: "Dark camera frames",
    topics: ["/a"],
    start_s: 2,
    end_s: 4,
    member_count: 2,
    explanation_status: "supported",
  };
  const incDetail = {
    ...entry,
    analysis_id: m.analysis_id,
    display_start_s: 1,
    display_end_s: 5,
    focus_s: 2,
    plot_hints: [{ topic: "/a", field: "mean_intensity" }],
    observations: [
      { rule_id: "dark_frames", text: "Read-only observation", evidence_refs: [] },
    ],
    evidence: [],
    possibilities: [],
    limits: ["Hardware status not established"],
    next_checks: [],
    member_events: [],
    member_offset: 0,
  };
  const intervalWithPreview = {
    ...interval("a"),
    previews: [
      {
        id: "p1",
        t: 2.5,
        topic: "/a",
        frame_id: "camera_optical",
        timestamp_ns: "1000000002500000000",
        verified: true,
        preview_scale: "640x480",
        image: "data:image/png;base64,iVBORw0KGgo=",
      },
    ],
  };
  const fetch = vi.fn(async (url) => {
    if (url.includes("/incidents/ro-inc?")) return response(incDetail);
    if (url.includes("/incidents?"))
      return response({
        analysis_id: m.analysis_id,
        total_count: 1,
        incidents: [entry],
      });
    if (url.includes("/interval?")) return response(intervalWithPreview);
    return response(m);
  });
  vi.stubGlobal("fetch", fetch);

  render(<RecordingInvestigation apiUrl="" active datasetId="a" readOnly />);

  expect(await screen.findByText("Read-only observation")).toBeInTheDocument();
  expect(
    await screen.findByRole("img", { name: "mean_intensity for /a" }),
  ).toBeVisible();
  expect(
    await screen.findByRole("button", {
      name: /Jump to sample \/a at 2\.5 seconds/,
    }),
  ).toBeVisible();
  expect(
    screen.getByText("Source bag unavailable for clip export"),
  ).toBeVisible();

  // Never mounts Rebuild evidence / Analyze recording or calls /preparation
  expect(
    screen.queryByRole("button", { name: /rebuild evidence/i }),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: /analyze recording/i }),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: /checking evidence/i }),
  ).not.toBeInTheDocument();
  expect(
    fetch.mock.calls.some(([url]) => String(url).includes("/preparation")),
  ).toBe(false);
});

it("omits Rebuild evidence guidance from errors in readOnly mode", async () => {
  const fetch = vi.fn(async () => ({
    ok: false,
    status: 500,
    json: async () => ({ detail: "Recorded evidence is not prepared" }),
  }));
  vi.stubGlobal("fetch", fetch);

  render(<RecordingInvestigation apiUrl="" active datasetId="a" readOnly />);

  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent("Recorded evidence is not prepared.");
  expect(alert).not.toHaveTextContent(/Rebuild evidence/i);
  expect(
    fetch.mock.calls.some(([url]) => String(url).includes("/preparation")),
  ).toBe(false);
});

it("keeps EvidencePreparation mounted across tab switches so analysis completion still loads evidence", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  let pollCount = 0;
  let analyzed = false;
  const fetch = vi.fn(async (url, options = {}) => {
    if (url.endsWith("/preparation")) {
      if (options.method === "POST") {
        return response({ status: "running", stage: "Extracting topics" });
      }
      pollCount += 1;
      if (pollCount >= 2) {
        analyzed = true;
        return response({ status: "completed", analysis_id: "a".repeat(32) });
      }
      return response({ status: "idle" });
    }
    if (!analyzed) {
      return {
        ok: false,
        status: 404,
        json: async () => ({ detail: "Not analyzed" }),
      };
    }
    return response(url.includes("/interval?") ? interval("a") : metadata("a"));
  });
  vi.stubGlobal("fetch", fetch);

  try {
    const onRebuilt = vi.fn();
    const { rerender } = render(
      <RecordingInvestigation
        apiUrl=""
        active
        datasetId="a"
        recordingStatus="not_analyzed"
        onEvidenceRebuilt={onRebuilt}
      />,
    );

    const analyzeBtn = await screen.findByRole("button", {
      name: "Analyze recording",
    });
    fireEvent.click(analyzeBtn);
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "Analyzing recording…" }),
      ).toBeDisabled(),
    );

    // Switch away to another tab while the preparation job is still running.
    rerender(
      <RecordingInvestigation
        apiUrl=""
        active={false}
        datasetId="a"
        recordingStatus="not_analyzed"
        onEvidenceRebuilt={onRebuilt}
      />,
    );

    // Advance timer so the background poll observes completion while inactive.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });
    expect(onRebuilt).toHaveBeenCalledTimes(1);

    // Return to Recording tab: evidence loads instead of staying stuck on "not analyzed".
    rerender(
      <RecordingInvestigation
        apiUrl=""
        active
        datasetId="a"
        recordingStatus="ready"
        onEvidenceRebuilt={onRebuilt}
      />,
    );
    expect(
      await screen.findByRole("slider", { name: "Recorded time cursor" }),
    ).toBeVisible();
  } finally {
    vi.useRealTimers();
  }
});

it("clamps zero-duration recordings to positive end_s, avoids refetching on original event inspect, and guards Plot pointer dragging", async () => {
  const m = {
    ...metadata("a"),
    duration_s: 0,
    origin_ns: null,
    incident_count: 1,
  };
  const entry = {
    incident_id: "zero-inc",
    title: "Single-message event",
    topics: ["/a"],
    start_s: 0,
    end_s: 0,
    member_count: 1,
    explanation_status: "supported",
  };
  const incDetail = {
    ...entry,
    analysis_id: m.analysis_id,
    display_start_s: 0,
    display_end_s: 0,
    focus_s: 0,
    plot_hints: [{ topic: "/a", field: "mean_intensity" }],
    observations: [
      {
        rule_id: "single_msg",
        text: "Original event observation",
        evidence_refs: ["orig-ev"],
      },
    ],
    evidence: [
      {
        id: "orig-ev",
        topic: "/a",
        field: null,
        start_timestamp_ns: null,
        parameters: { count: 1 },
      },
    ],
    possibilities: [],
    limits: [],
    next_checks: [],
    member_events: [],
    member_offset: 0,
  };
  const fetch = vi.fn(async (url) => {
    if (url.endsWith("/preparation")) return response({ status: "idle" });
    if (url.includes("/incidents/zero-inc?")) return response(incDetail);
    if (url.includes("/incidents?"))
      return response({
        analysis_id: m.analysis_id,
        total_count: 1,
        incidents: [entry],
      });
    if (url.includes("/interval?")) return response(interval("a"));
    return response(m);
  });
  vi.stubGlobal("fetch", fetch);

  render(<RecordingInvestigation apiUrl="" active datasetId="a" />);

  expect(
    await screen.findByText("Original event observation"),
  ).toBeInTheDocument();
  await waitFor(() =>
    expect(
      fetch.mock.calls.some(([url]) => url.includes("/interval?")),
    ).toBe(true),
  );
  // Every /interval request must clamp end_s > 0 even when duration_s === 0.
  const intervalUrls = fetch.mock.calls
    .map(([url]) => url)
    .filter((url) => url.includes("/interval?"));
  for (const url of intervalUrls) {
    const params = new URL(url, "http://test").searchParams;
    expect(Number(params.get("end_s"))).toBeGreaterThan(0);
  }

  // Clicking "Inspect /a · original event" with null timestamps must not throw or refetch /interval.
  const intervalCountBefore = intervalUrls.length;
  fireEvent.click(
    screen.getByRole("button", { name: /Inspect \/a · original event/ }),
  );
  expect(
    screen.getByText(/Inspecting \/a · original event/),
  ).toBeInTheDocument();
  const intervalCountAfter = fetch.mock.calls.filter(([url]) =>
    url.includes("/interval?"),
  ).length;
  expect(intervalCountAfter).toBe(intervalCountBefore);

  // Plot pointer guards: right-click does not scrub; mouse move without primary button stops dragging.
  const plotSvg = screen.getByRole("img", { name: "mean_intensity for /a" });
  plotSvg.getBoundingClientRect = () => ({
    left: 0,
    top: 0,
    right: 700,
    bottom: 135,
    width: 700,
    height: 135,
  });
  plotSvg.setPointerCapture = () => {
    throw new Error("capture unsupported");
  };
  fireEvent.pointerDown(plotSvg, {
    pointerType: "mouse",
    button: 2,
    clientX: 350,
    pointerId: 1,
  });
  fireEvent.pointerDown(plotSvg, {
    pointerType: "mouse",
    button: 0,
    buttons: 1,
    clientX: 350,
    pointerId: 1,
  });
  fireEvent.pointerMove(plotSvg, {
    pointerType: "mouse",
    buttons: 0,
    clientX: 500,
    pointerId: 1,
  });
  fireEvent.lostPointerCapture(plotSvg, { pointerId: 1 });
});
