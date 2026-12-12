import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import RecordingIncidentList from "./RecordingIncidentList";
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});
it("paginates complete counts and selects an incident", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url) => ({
      ok: true,
      json: async () => {
        const offset = Number(
          new URL(url, "http://test").searchParams.get("offset"),
        );
        return {
          analysis_id: "a",
          total_count: 21,
          returned_count: offset ? 1 : 20,
          next_offset: offset ? null : 20,
          incidents: [
            {
              incident_id: `i${offset}`,
              title: `Warning ${offset}`,
              topics: ["/camera"],
              start_s: 1,
              end_s: 2,
              member_count: 1,
              explanation_status: "unsupported",
            },
          ],
        };
      },
    })),
  );
  const select = vi.fn();
  render(
    <RecordingIncidentList
      datasetId="test"
      analysisId="a"
      apiUrl=""
      onSelect={select}
    />,
  );
  fireEvent.click(await screen.findByRole("button", { name: /Warning 0/ }));
  expect(select).toHaveBeenCalledWith("i0");
  fireEvent.click(screen.getByRole("button", { name: "Next incidents" }));
  expect(
    await screen.findByRole("button", { name: /Warning 20/ }),
  ).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Next incidents" })).toBeDisabled();
});
it("does not call an empty result healthy", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => ({
      ok: true,
      json: async () => ({ analysis_id: "a", total_count: 0, incidents: [] }),
    })),
  );
  render(
    <RecordingIncidentList
      datasetId="test"
      analysisId="a"
      apiUrl=""
      onSelect={() => {}}
    />,
  );
  expect(
    await screen.findByText(/Issues outside these checks may still be present/),
  ).toBeInTheDocument();
});

it("auto-selects the first incident once on page 0 when selectedId is empty", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url) => ({
      ok: true,
      json: async () => {
        const offset = Number(
          new URL(url, "http://test").searchParams.get("offset"),
        );
        return {
          analysis_id: "a",
          total_count: 21,
          returned_count: offset ? 1 : 20,
          next_offset: offset ? null : 20,
          incidents: [
            {
              incident_id: `i${offset}`,
              title: `Warning ${offset}`,
              topics: ["/camera"],
              start_s: 1,
              end_s: 2,
              member_count: 2,
              explanation_status: "supported",
            },
          ],
        };
      },
    })),
  );
  const onFirstIncident = vi.fn();
  render(
    <RecordingIncidentList
      datasetId="test"
      analysisId="a"
      apiUrl=""
      onSelect={() => {}}
      onFirstIncident={onFirstIncident}
    />,
  );
  await screen.findByRole("button", { name: /Warning 0/ });
  expect(onFirstIncident).toHaveBeenCalledTimes(1);
  expect(onFirstIncident).toHaveBeenCalledWith("i0");

  fireEvent.click(screen.getByRole("button", { name: "Next incidents" }));
  await screen.findByRole("button", { name: /Warning 20/ });
  fireEvent.click(screen.getByRole("button", { name: "Previous incidents" }));
  await screen.findByRole("button", { name: /Warning 0/ });
  expect(onFirstIncident).toHaveBeenCalledTimes(1);
});

it("does not auto-select when selectedId is already set", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => ({
      ok: true,
      json: async () => ({
        analysis_id: "a",
        total_count: 2,
        returned_count: 2,
        next_offset: null,
        incidents: [
          {
            incident_id: "i0",
            title: "First warning",
            topics: ["/cam0/image_raw", "/imu/data"],
            start_s: 1.25,
            end_s: 2.5,
            member_count: 1,
            explanation_status: "supported",
          },
          {
            incident_id: "i1",
            title: "Second warning",
            topics: ["/lidar/points"],
            start_s: 4,
            end_s: 5,
            member_count: 3,
            explanation_status: "insufficient_evidence",
          },
        ],
      }),
    })),
  );
  const onFirstIncident = vi.fn();
  const { container } = render(
    <RecordingIncidentList
      datasetId="test"
      analysisId="a"
      apiUrl=""
      selectedId="i1"
      onSelect={() => {}}
      onFirstIncident={onFirstIncident}
    />,
  );
  const firstBtn = await screen.findByRole("button", { name: /First warning/ });
  const secondBtn = screen.getByRole("button", { name: /Second warning/ });
  expect(onFirstIncident).not.toHaveBeenCalled();
  expect(secondBtn).toHaveClass("is-selected");
  expect(secondBtn).toHaveAttribute("aria-pressed", "true");
  expect(firstBtn).toHaveTextContent("1.250–2.500 s");
  expect(firstBtn).toHaveTextContent("1 warning");
  expect(firstBtn).toHaveTextContent("/cam0/image_raw · /imu/data");
  expect(secondBtn).toHaveTextContent("3 warnings");
  expect(
    container.querySelectorAll(".recording-incident-card-meta"),
  ).toHaveLength(2);
  expect(
    container.querySelectorAll(".recording-incident-warnings"),
  ).toHaveLength(2);
  expect(
    container.querySelectorAll(".recording-incident-topics"),
  ).toHaveLength(2);
});

it("resets offset to 0 when datasetId or analysisId changes", async () => {
  const fetchMock = vi.fn(async (url) => {
    const parsed = new URL(url, "http://test");
    const offset = Number(parsed.searchParams.get("offset"));
    const analysisId = parsed.searchParams.get("analysis_id");
    return {
      ok: true,
      json: async () => ({
        analysis_id: analysisId,
        total_count: 21,
        returned_count: offset ? 1 : 20,
        next_offset: offset ? null : 20,
        incidents: [
          {
            incident_id: `${analysisId}-i${offset}`,
            title: `Warning ${analysisId}-${offset}`,
            topics: ["/camera"],
            start_s: 1,
            end_s: 2,
            member_count: 1,
            explanation_status: "supported",
          },
        ],
      }),
    };
  });
  vi.stubGlobal("fetch", fetchMock);
  const { rerender } = render(
    <RecordingIncidentList
      datasetId="test"
      analysisId="a"
      apiUrl=""
      onSelect={() => {}}
    />,
  );
  await screen.findByRole("button", { name: /Warning a-0/ });
  fireEvent.click(screen.getByRole("button", { name: "Next incidents" }));
  await screen.findByRole("button", { name: /Warning a-20/ });

  rerender(
    <RecordingIncidentList
      datasetId="test"
      analysisId="b"
      apiUrl=""
      onSelect={() => {}}
    />,
  );
  await screen.findByRole("button", { name: /Warning b-0/ });
  await waitFor(() => {
    const lastUrl = fetchMock.mock.calls.at(-1)[0];
    expect(new URL(lastUrl, "http://test").searchParams.get("offset")).toBe(
      "0",
    );
    expect(
      new URL(lastUrl, "http://test").searchParams.get("analysis_id"),
    ).toBe("b");
  });
});
