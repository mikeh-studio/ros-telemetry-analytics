import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import RecordingIncidentExplanation from "./RecordingIncidentExplanation";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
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

it("renders incident clip download URL and copies formatted time range with status feedback", async () => {
  const writeText = vi.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, "clipboard", {
    configurable: true,
    value: { writeText },
  });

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

  const link = screen.getByRole("link", { name: "Download clip (.mcap)" });
  expect(link).toHaveAttribute(
    "href",
    "http://localhost:8000/api/investigations/local%3Arun%201.mcap/incidents/inc-001/clip?analysis_id=abc123&pad_s=2",
  );
  expect(link).toHaveAttribute("download");

  fireEvent.click(screen.getByRole("button", { name: "Copy time range" }));
  await waitFor(() =>
    expect(screen.getByRole("status")).toHaveTextContent("Copied time range"),
  );
  expect(writeText).toHaveBeenCalledWith(
    "1.000s–2.000s (1000000001000000000–1000000002000000000 ns)",
  );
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
