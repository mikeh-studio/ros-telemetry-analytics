import { cleanup, render, screen, fireEvent, within } from "@testing-library/react";
import { afterEach, describe, it, expect, vi } from "vitest";
import RecordingPicker from "./RecordingPicker";

const datasets = [
  { dataset_id: "a", name: "Camera recording" },
  { dataset_id: "b", name: "TUM VI Room 4" },
];
describe("Recording picker", () => {
  afterEach(() => {
    cleanup();
  });
  it("supports keyboard selection, escape, and outside dismissal", () => {
    const onSelect = vi.fn();
    render(
      <RecordingPicker
        datasets={datasets}
        selected={datasets[0]}
        onSelect={onSelect}
      />,
    );
    const picker = screen.getByRole("combobox");
    fireEvent.keyDown(picker, { key: "ArrowDown" });
    fireEvent.keyDown(picker, { key: "ArrowDown" });
    expect(picker).toHaveAttribute(
      "aria-activedescendant",
      "recording-option-1",
    );
    fireEvent.keyDown(picker, { key: "Enter" });
    expect(onSelect).toHaveBeenCalledWith("b");
    expect(picker).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(picker);
    fireEvent.keyDown(picker, { key: "Escape" });
    expect(picker).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(picker);
    fireEvent.pointerDown(document.body);
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
  });

  it("displays capability status badges and preserves typeahead selection", () => {
    const onSelect = vi.fn();
    const catalog = [
      {
        dataset_id: "ready-bag",
        name: "Alpha Warehouse",
        capabilities: { recordings: "ready", localization: "unsupported" },
      },
      {
        dataset_id: "limited-bag",
        name: "Beta Corridor",
        capabilities: { recordings: "limited", localization: "unsupported" },
      },
      {
        dataset_id: "stale-bag",
        name: "Gamma Yard",
        capabilities: { recordings: "stale", localization: "unsupported" },
      },
      {
        dataset_id: "raw-bag",
        name: "Delta Dock",
        capabilities: { recordings: "not_analyzed", localization: "unsupported" },
      },
      {
        dataset_id: "missing-bag",
        name: "Epsilon Archive",
        capabilities: { recordings: "not_installed", localization: "unsupported" },
      },
      {
        dataset_id: "localization:tuhh",
        name: "TUHH · Saved localization evaluation",
        capabilities: { recordings: "unsupported", localization: "ready" },
      },
      {
        dataset_id: "replay-only",
        name: "Zeta Replay",
        capabilities: { health: "ready", recordings: "unsupported", localization: "unsupported" },
      },
    ];
    render(
      <RecordingPicker
        datasets={catalog}
        selected={catalog[0]}
        onSelect={onSelect}
      />,
    );
    const picker = screen.getByRole("combobox");
    fireEvent.click(picker);

    const options = screen.getAllByRole("option");
    expect(options).toHaveLength(7);
    expect(options[0]).toHaveAttribute("aria-selected", "true");
    expect(within(options[0]).getByText("Ready")).toHaveClass(
      "recording-option-status-ok",
    );
    expect(within(options[1]).getByText("Limited")).toHaveClass(
      "recording-option-status-warn",
    );
    expect(within(options[2]).getByText("Needs refresh")).toHaveClass(
      "recording-option-status-warn",
    );
    expect(within(options[3]).getByText("Not analyzed")).toHaveClass(
      "recording-option-status-muted",
    );
    expect(within(options[4]).getByText("Not installed")).toHaveClass(
      "recording-option-status-muted",
    );
    expect(within(options[5]).getByText("Localization")).toHaveClass(
      "recording-option-status-accent",
    );
    expect(within(options[6]).getByText("Replay only")).toHaveClass(
      "recording-option-status-muted",
    );

    // Typeahead matches dataset name cleanly
    fireEvent.keyDown(picker, { key: "t" });
    expect(picker).toHaveAttribute(
      "aria-activedescendant",
      "recording-option-5",
    );
    fireEvent.keyDown(picker, { key: "Enter" });
    expect(onSelect).toHaveBeenCalledWith("localization:tuhh");
  });
});
