import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import RecordingIncidentExplanation from "./RecordingIncidentExplanation";

const originalCreateObjectURL = URL.createObjectURL;
const originalRevokeObjectURL = URL.revokeObjectURL;

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  URL.createObjectURL = originalCreateObjectURL;
  URL.revokeObjectURL = originalRevokeObjectURL;
});
const incident = {
  incident_id: "inc-001",
  title: "Image content warning",
  start_s: 1,
  end_s: 2,
  explanation_status: "supported",
  observations: [
    {
      rule_id: "dark_frames",
      text: "2 frames crossed the threshold.",
      evidence_refs: ["e"],
    },
  ],
  evidence: [
    {
      id: "e",
      topic: "/cam0/image_raw",
      field: "mean_intensity",
      availability: "available",
      start_timestamp_ns: "1000000000",
      end_timestamp_ns: "2000000000",
      clock: "recorded_receive",
      parameters: { count: 2 },
    },
  ],
  possibilities: [{ text: "Lighting changes", status: "untested" }],
  limits: ["Camera malfunction is not established."],
  next_checks: [
    {
      text: "Collect exposure data.",
      reason: "Not recorded",
      evidence_refs: [],
    },
  ],
  member_events: [
    {
      event_id: "e",
      topic: "/cam0/image_raw",
      event_type: "dark_frames",
      start_s: 1,
      end_s: 2,
    },
  ],
  member_count: 60,
  member_offset: 0,
  next_member_offset: 50,
};
it("keeps hypotheses untested and makes real evidence navigable", () => {
  const inspect = vi.fn(),
    members = vi.fn();
  render(
    <RecordingIncidentExplanation
      incident={incident}
      onInspect={inspect}
      onMembers={members}
    />,
  );
  expect(screen.getByText(/untested/)).toBeInTheDocument();
  expect(
    screen.getByText("Camera malfunction is not established."),
  ).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: /Inspect \/cam0/ }));
  expect(inspect).toHaveBeenCalledWith(incident.evidence[0]);
  fireEvent.click(screen.getByRole("button", { name: "Next warnings" }));
  expect(members).toHaveBeenCalledWith(50);
  expect(
    screen.queryByRole("button", { name: /exposure/ }),
  ).not.toBeInTheDocument();
});

it("downloads incident clip as a blob with deferred revocation and copies formatted time range with status feedback", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const writeText = vi.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, "clipboard", {
    configurable: true,
    value: { writeText },
  });

  const clipBlob = new Blob(["mcap-bytes"], { type: "application/octet-stream" });
  const fetchMock = vi.fn().mockResolvedValue({
    ok: true,
    status: 200,
    headers: new Headers({
      "Content-Disposition": 'attachment; filename="run1_inc-001.mcap"',
    }),
    blob: async () => clipBlob,
  });
  vi.stubGlobal("fetch", fetchMock);

  const createObjectURL = vi.fn().mockReturnValue("blob:clip-object-url");
  const revokeObjectURL = vi.fn();
  URL.createObjectURL = createObjectURL;
  URL.revokeObjectURL = revokeObjectURL;

  const clickedAnchors = [];
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function () {
    clickedAnchors.push({ href: this.href, download: this.download });
  });

  try {
    render(
      <RecordingIncidentExplanation
        incident={incident}
        apiUrl="http://localhost:8000"
        datasetId="local:run 1.mcap"
        analysisId="abc123"
        originNs="1000000000000000000"
        onInspect={() => {}}
        onMembers={() => {}}
      />,
    );

    fireEvent.click(
      screen.getByRole("button", { name: "Download clip (.mcap)" }),
    );
    await waitFor(() => expect(clickedAnchors).toHaveLength(1));
    expect(fetchMock).toHaveBeenCalledWith(
      "http://localhost:8000/api/investigations/local%3Arun%201.mcap/incidents/inc-001/clip?analysis_id=abc123&pad_s=2",
      expect.objectContaining({ signal: expect.any(AbortSignal) }),
    );
    expect(createObjectURL).toHaveBeenCalledWith(clipBlob);
    expect(clickedAnchors).toEqual([
      { href: "blob:clip-object-url", download: "run1_inc-001.mcap" },
    ]);
    // Revocation is deferred so Safari can read the blob before cleanup.
    expect(revokeObjectURL).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1000);
    expect(revokeObjectURL).toHaveBeenCalledTimes(1);
    expect(revokeObjectURL).toHaveBeenCalledWith("blob:clip-object-url");

    fireEvent.click(screen.getByRole("button", { name: "Copy time range" }));
    await waitFor(() =>
      expect(screen.getByRole("status")).toHaveTextContent("Copied time range"),
    );
    expect(writeText).toHaveBeenCalledWith(
      "1.000s–2.000s (1000000001000000000–1000000002000000000 ns)",
    );
  } finally {
    vi.useRealTimers();
  }
});

it("renders inline alert on 413/404 clip errors and clears error when incident changes", async () => {
  const fetchMock = vi
    .fn()
    .mockResolvedValueOnce({
      ok: false,
      status: 413,
      json: async () => ({ detail: "Clip exceeds 100 MB limit" }),
    })
    .mockResolvedValueOnce({
      ok: false,
      status: 404,
      json: async () => {
        throw new Error("invalid json");
      },
    });
  vi.stubGlobal("fetch", fetchMock);

  const { rerender } = render(
    <RecordingIncidentExplanation
      incident={incident}
      apiUrl="http://localhost:8000"
      datasetId="local:run.mcap"
      analysisId="abc123"
      onInspect={() => {}}
      onMembers={() => {}}
    />,
  );

  fireEvent.click(
    screen.getByRole("button", { name: "Download clip (.mcap)" }),
  );
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Clip exceeds 100 MB limit",
  );
  expect(
    screen.getByRole("button", { name: "Download clip (.mcap)" }),
  ).not.toBeDisabled();

  fireEvent.click(
    screen.getByRole("button", { name: "Download clip (.mcap)" }),
  );
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Clip download failed (HTTP 404)",
  );

  rerender(
    <RecordingIncidentExplanation
      incident={{ ...incident, incident_id: "inc-002" }}
      apiUrl="http://localhost:8000"
      datasetId="local:run.mcap"
      analysisId="abc123"
      onInspect={() => {}}
      onMembers={() => {}}
    />,
  );
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

it("hides clip download button and shows unavailable note when clipExportAvailable is false", () => {
  render(
    <RecordingIncidentExplanation
      incident={incident}
      apiUrl="http://localhost:8000"
      datasetId="local:run.mcap"
      analysisId="abc123"
      clipExportAvailable={false}
      onInspect={() => {}}
      onMembers={() => {}}
    />,
  );

  expect(
    screen.queryByRole("button", { name: "Download clip (.mcap)" }),
  ).not.toBeInTheDocument();
  expect(
    screen.getByText("Source bag unavailable for clip export"),
  ).toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Copy time range" }),
  ).toBeInTheDocument();
});

it("copies relative time range when originNs is omitted", async () => {
  const writeText = vi.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, "clipboard", {
    configurable: true,
    value: { writeText },
  });

  render(
    <RecordingIncidentExplanation
      incident={incident}
      apiUrl=""
      datasetId="upload:bag.mcap"
      analysisId="def456"
      onInspect={() => {}}
      onMembers={() => {}}
    />,
  );

  fireEvent.click(screen.getByRole("button", { name: "Copy time range" }));
  await waitFor(() =>
    expect(screen.getByRole("status")).toHaveTextContent("Copied time range"),
  );
  expect(writeText).toHaveBeenCalledWith("1.000s–2.000s");
});

it("aborts in-flight clip download on incident change or unmount without triggering download or alert", async () => {
  let capturedSignal;
  const fetchMock = vi.fn(
    (_url, options) =>
      new Promise((_resolve, reject) => {
        capturedSignal = options.signal;
        options.signal.addEventListener("abort", () => {
          const err = new Error("Aborted");
          err.name = "AbortError";
          reject(err);
        });
      }),
  );
  vi.stubGlobal("fetch", fetchMock);
  const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, "click");

  const { rerender, unmount } = render(
    <RecordingIncidentExplanation
      incident={incident}
      apiUrl="http://localhost:8000"
      datasetId="local:run.mcap"
      analysisId="abc123"
      onInspect={() => {}}
      onMembers={() => {}}
    />,
  );

  fireEvent.click(
    screen.getByRole("button", { name: "Download clip (.mcap)" }),
  );
  expect(capturedSignal.aborted).toBe(false);

  rerender(
    <RecordingIncidentExplanation
      incident={{ ...incident, incident_id: "inc-002" }}
      apiUrl="http://localhost:8000"
      datasetId="local:run.mcap"
      analysisId="abc123"
      onInspect={() => {}}
      onMembers={() => {}}
    />,
  );
  expect(capturedSignal.aborted).toBe(true);
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(clickSpy).not.toHaveBeenCalled();

  fireEvent.click(
    screen.getByRole("button", { name: "Download clip (.mcap)" }),
  );
  const unmountSignal = capturedSignal;
  expect(unmountSignal.aborted).toBe(false);
  unmount();
  expect(unmountSignal.aborted).toBe(true);
});

it("reports an unavailable clipboard status when navigator.clipboard is missing", async () => {
  Object.defineProperty(navigator, "clipboard", {
    configurable: true,
    value: undefined,
  });

  render(
    <RecordingIncidentExplanation
      incident={incident}
      apiUrl=""
      datasetId="upload:bag.mcap"
      analysisId="def456"
      onInspect={() => {}}
      onMembers={() => {}}
    />,
  );

  fireEvent.click(screen.getByRole("button", { name: "Copy time range" }));
  expect(await screen.findByRole("status")).toHaveTextContent(
    "Clipboard unavailable in this browser context",
  );
  expect(screen.queryByText("Copied time range")).not.toBeInTheDocument();
});
