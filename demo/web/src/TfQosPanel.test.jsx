import {
  cleanup,
  fireEvent,
  render,
  screen,
  within,
} from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import TfQosPanel from "./TfQosPanel";

const ANALYSIS_ID = "a".repeat(32);

function okJson(body) {
  return { ok: true, status: 200, json: async () => body };
}

function makeBaseAudit(overrides = {}) {
  return {
    schema_version: 1,
    audit_schema_version: 1,
    dataset_id: "sample_rec",
    analysis_id: ANALYSIS_ID,
    bag_id: "bag_1",
    source_format: "rosbag1",
    tf_graph: {
      available: true,
      nodes: [
        {
          frame_id: "map",
          is_root: true,
          component_id: 0,
          in_degree: 0,
          out_degree: 1,
        },
        {
          frame_id: "odom",
          is_root: false,
          component_id: 0,
          in_degree: 1,
          out_degree: 1,
        },
        {
          frame_id: "base_link",
          is_root: false,
          component_id: 0,
          in_degree: 1,
          out_degree: 0,
        },
      ],
      edges: [
        {
          parent_frame: "map",
          child_frame: "odom",
          kind: "static",
          topics: ["/tf_static"],
          message_types: ["tf2_msgs/msg/TFMessage"],
          sample_count: 1,
          rate_hz: null,
          p95_gap_ms: null,
          max_gap_ms: null,
          header_skew_p95_ms: null,
          coverage_gap_count: 0,
          coverage_gaps: [],
          has_parent_conflict: false,
        },
        {
          parent_frame: "odom",
          child_frame: "base_link",
          kind: "dynamic",
          topics: ["/tf"],
          message_types: ["tf2_msgs/msg/TFMessage"],
          sample_count: 500,
          rate_hz: 50.0,
          p95_gap_ms: 21.2,
          max_gap_ms: 42.0,
          header_skew_p95_ms: 3.4,
          coverage_gap_count: 0,
          coverage_gaps: [],
          has_parent_conflict: false,
        },
      ],
      roots: ["map"],
      component_count: 1,
      cycle_count: 0,
      parent_conflicts: [],
      reference_transform_topics: ["/vrpn_client/raw_transform"],
      static_edge_count: 1,
      dynamic_edge_count: 1,
    },
    qos_audit: {
      applicability: "not_applicable",
      summary_label:
        "ROS 1 bag format records TCPROS latching rather than DDS QoS profiles.",
      topics: [
        {
          topic: "/tf_static",
          message_types: ["tf2_msgs/msg/TFMessage"],
          connection_count: 1,
          qos_parse_status: "not_applicable",
          profiles: [],
          latching: true,
          warning_count: 0,
        },
        {
          topic: "/tf",
          message_types: ["tf2_msgs/msg/TFMessage"],
          connection_count: 1,
          qos_parse_status: "not_applicable",
          profiles: [],
          latching: false,
          warning_count: 0,
        },
      ],
    },
    clock_audit: {
      has_clock_topic: false,
      clock_topic: null,
      sample_count: 0,
      epoch_count: 0,
      backward_jump_count: 0,
      rate_hz: null,
      mixed_header_stamp_topics: [],
    },
    findings: [],
    summary: {
      tf_frame_count: 3,
      tf_edge_count: 2,
      tf_component_count: 1,
      tf_warning_count: 0,
      qos_warning_count: 0,
      clock_warning_count: 0,
      total_warning_count: 0,
    },
    ...overrides,
  };
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("renders ROS 1 QoS as neutral not_applicable (never green pass), shows reference topics, and stays lazy when inactive", async () => {
  const fetchMock = vi.fn(async () => okJson(makeBaseAudit()));
  vi.stubGlobal("fetch", fetchMock);

  const { rerender } = render(
    <TfQosPanel
      apiUrl=""
      datasetId="sample_rec"
      analysisId={ANALYSIS_ID}
      active={false}
    />,
  );
  expect(fetchMock).not.toHaveBeenCalled();

  rerender(
    <TfQosPanel
      apiUrl=""
      datasetId="sample_rec"
      analysisId={ANALYSIS_ID}
      active
    />,
  );

  const qosPill = await screen.findByText("ROS 1 · DDS QoS not applicable");
  expect(qosPill).toBeVisible();
  expect(qosPill).toHaveClass("tfqos-pill--neutral");
  expect(qosPill).not.toHaveClass("tfqos-pill--ok");
  expect(screen.queryByText(/pass/i)).not.toBeInTheDocument();

  expect(screen.getByText("Wall/recorded clock only")).toBeVisible();
  expect(screen.getByText(/\/vrpn_client\/raw_transform/)).toBeVisible();

  // Switch to QoS & Clock tab and verify ROS 1 latching column.
  fireEvent.click(screen.getByRole("tab", { name: /QoS & Clock/ }));
  expect(screen.getByText("Latched")).toBeVisible();
  expect(screen.getByText("Not latched")).toBeVisible();
  expect(screen.queryByText(/pass/i)).not.toBeInTheDocument();
});

it("displays ROS 2 QoS warnings, clock backward jumps, and finding jump actions", async () => {
  const onJumpToInterval = vi.fn();
  const ros2Audit = makeBaseAudit({
    source_format: "mcap",
    qos_audit: {
      applicability: "applicable",
      summary_label: "2 ROS 2 QoS warnings observed across 2 topics.",
      topics: [
        {
          topic: "/tf_static",
          message_types: ["tf2_msgs/msg/TFMessage"],
          connection_count: 1,
          qos_parse_status: "parsed",
          profiles: [
            {
              reliability: "RELIABLE",
              durability: "VOLATILE",
              history: "KEEP_LAST",
              depth: 10,
              liveliness: "AUTOMATIC",
            },
          ],
          latching: null,
          warning_count: 1,
        },
        {
          topic: "/scan",
          message_types: ["sensor_msgs/msg/LaserScan"],
          connection_count: 2,
          qos_parse_status: "mixed",
          profiles: [
            {
              reliability: "RELIABLE",
              durability: "VOLATILE",
              history: "KEEP_LAST",
              depth: 5,
              liveliness: "AUTOMATIC",
            },
            {
              reliability: "BEST_EFFORT",
              durability: "VOLATILE",
              history: "KEEP_LAST",
              depth: 5,
              liveliness: "AUTOMATIC",
            },
          ],
          latching: null,
          warning_count: 1,
        },
      ],
    },
    clock_audit: {
      has_clock_topic: true,
      clock_topic: "/clock",
      sample_count: 1200,
      epoch_count: 2,
      backward_jump_count: 1,
      rate_hz: 100.0,
      mixed_header_stamp_topics: ["/scan"],
    },
    findings: [
      {
        rule_id: "qos_static_volatile",
        category: "qos",
        severity: "warn",
        applicability: "applicable",
        evidence_status: "observed",
        topic: "/tf_static",
        title: "/tf_static published with VOLATILE durability",
        detail:
          "Late-joining subscribers may miss static transforms when durability is VOLATILE.",
        observed_policy: "durability=VOLATILE",
        expected_policy: "durability=TRANSIENT_LOCAL",
        limitations: "Only publisher metadata recorded in bag was inspected.",
        recommended_check: "Verify static_transform_publisher QoS overrides.",
        start_s: null,
        end_s: null,
      },
      {
        rule_id: "clock_backward_jump",
        category: "clock",
        severity: "error",
        applicability: "applicable",
        evidence_status: "observed",
        topic: "/clock",
        title: "Simulated /clock jumped backward",
        detail: "Observed 1 backward jump across 2 clock epochs.",
        observed_policy: "backward_jump_count=1",
        expected_policy: "monotonic /clock",
        limitations: "Recorded arrival order used to detect resets.",
        recommended_check: "Check bag playback --loop or sim reset events.",
        start_s: 15.2,
        end_s: 16.0,
      },
    ],
    summary: {
      tf_frame_count: 3,
      tf_edge_count: 2,
      tf_component_count: 1,
      tf_warning_count: 0,
      qos_warning_count: 2,
      clock_warning_count: 1,
      total_warning_count: 3,
    },
  });

  vi.stubGlobal("fetch", vi.fn(async () => okJson(ros2Audit)));

  render(
    <TfQosPanel
      apiUrl=""
      datasetId="ros2_bag"
      analysisId={ANALYSIS_ID}
      active
      onJumpToInterval={onJumpToInterval}
    />,
  );

  expect(await screen.findByText("2 QoS warnings")).toBeVisible();
  expect(screen.getByText("Sim /clock · 2 epochs")).toBeVisible();

  // Check QoS & Clock tab.
  fireEvent.click(screen.getByRole("tab", { name: /QoS & Clock/ }));
  const clockCard = screen.getByLabelText("Clock audit");
  expect(within(clockCard).getByText("1")).toHaveClass("tfqos-text-bad");
  expect(within(clockCard).getByText("/scan")).toBeVisible();

  const qosCard = screen.getByLabelText("QoS topic audit");
  expect(within(qosCard).getByText("RELIABLE / BEST_EFFORT")).toBeVisible();
  expect(within(qosCard).getAllByText("VOLATILE").length).toBeGreaterThan(0);

  // Check Findings tab and jump button.
  fireEvent.click(screen.getByRole("tab", { name: /Findings/ }));
  expect(
    screen.getByText("/tf_static published with VOLATILE durability"),
  ).toBeVisible();
  expect(screen.getByText("durability=TRANSIENT_LOCAL")).toBeVisible();

  const jumpBtn = screen.getByRole("button", {
    name: /Jump to window \(15\.20s – 16\.00s\)/,
  });
  fireEvent.click(jumpBtn);
  expect(onJumpToInterval).toHaveBeenCalledWith({
    startS: 15.2,
    endS: 16.0,
    topic: "/clock",
  });
});

it("renders disconnected TF components, static vs dynamic edges, parent conflict highlight, search filter, and coverage gap jump", async () => {
  const onJumpToInterval = vi.fn();
  const multiAudit = makeBaseAudit({
    tf_graph: {
      available: true,
      nodes: [
        {
          frame_id: "map",
          is_root: true,
          component_id: 0,
          in_degree: 0,
          out_degree: 1,
        },
        {
          frame_id: "odom",
          is_root: true,
          component_id: 0,
          in_degree: 0,
          out_degree: 1,
        },
        {
          frame_id: "base_link",
          is_root: false,
          component_id: 0,
          in_degree: 2,
          out_degree: 0,
        },
        {
          frame_id: "world_aux",
          is_root: true,
          component_id: 1,
          in_degree: 0,
          out_degree: 1,
        },
        {
          frame_id: "lidar_frame",
          is_root: false,
          component_id: 1,
          in_degree: 1,
          out_degree: 0,
        },
      ],
      edges: [
        {
          parent_frame: "map",
          child_frame: "base_link",
          kind: "dynamic",
          topics: ["/tf"],
          message_types: ["tf2_msgs/msg/TFMessage"],
          sample_count: 300,
          rate_hz: 30.0,
          p95_gap_ms: 34.0,
          max_gap_ms: 1700.0,
          header_skew_p95_ms: 4.5,
          coverage_gap_count: 1,
          coverage_gaps: [{ start_s: 12.4, end_s: 14.1, gap_ms: 1700.0 }],
          has_parent_conflict: true,
        },
        {
          parent_frame: "odom",
          child_frame: "base_link",
          kind: "dynamic",
          topics: ["/tf"],
          message_types: ["tf2_msgs/msg/TFMessage"],
          sample_count: 500,
          rate_hz: 50.0,
          p95_gap_ms: 20.5,
          max_gap_ms: 25.0,
          header_skew_p95_ms: 1.2,
          coverage_gap_count: 0,
          coverage_gaps: [],
          has_parent_conflict: true,
        },
        {
          parent_frame: "world_aux",
          child_frame: "lidar_frame",
          kind: "static",
          topics: ["/tf_static"],
          message_types: ["tf2_msgs/msg/TFMessage"],
          sample_count: 1,
          rate_hz: null,
          p95_gap_ms: null,
          max_gap_ms: null,
          header_skew_p95_ms: null,
          coverage_gap_count: 0,
          coverage_gaps: [],
          has_parent_conflict: false,
        },
      ],
      roots: ["map", "odom", "world_aux"],
      component_count: 2,
      cycle_count: 0,
      parent_conflicts: [
        {
          child_frame: "base_link",
          parents: ["map", "odom"],
          temporally_overlapping: true,
          first_s: 1.0,
          last_s: 20.0,
        },
      ],
      reference_transform_topics: [],
      static_edge_count: 1,
      dynamic_edge_count: 2,
    },
    summary: {
      tf_frame_count: 5,
      tf_edge_count: 3,
      tf_component_count: 2,
      tf_warning_count: 2,
      qos_warning_count: 0,
      clock_warning_count: 0,
      total_warning_count: 2,
    },
  });

  vi.stubGlobal("fetch", vi.fn(async () => okJson(multiAudit)));

  render(
    <TfQosPanel
      apiUrl=""
      datasetId="multi_tf"
      analysisId={ANALYSIS_ID}
      active
      onJumpToInterval={onJumpToInterval}
    />,
  );

  expect(
    await screen.findByText("5 frames · 3 edges · 2 components"),
  ).toBeVisible();
  expect(screen.getByText("1 parent conflict")).toBeVisible();
  expect(screen.getByText(/Component 1/)).toBeInTheDocument();
  expect(screen.getByText(/Component 2/)).toBeInTheDocument();

  // Static edge has dashed stroke; dynamic conflict edge is highlighted.
  const staticEdgeGroup = screen.getByRole("button", {
    name: /Inspect TF edge world_aux to lidar_frame, static/,
  });
  expect(
    staticEdgeGroup.querySelector('path[stroke-dasharray="6 4"]'),
  ).not.toBeNull();

  const conflictEdgeGroup = screen.getByRole("button", {
    name: /Inspect TF edge map to base_link, dynamic, parent conflict, 1 coverage gaps/,
  });
  expect(conflictEdgeGroup).toHaveClass("is-conflict");

  // Click conflict edge to open Edge Inspector and jump to its coverage gap.
  fireEvent.click(conflictEdgeGroup);
  const inspector = screen.getByLabelText("TF edge inspector");
  expect(within(inspector).getByText("map → base_link")).toBeVisible();
  expect(
    within(inspector).getByText(/Multiple parents observed:/),
  ).toBeVisible();

  const gapButton = within(inspector).getByRole("button", {
    name: /Jump to 12\.40s – 14\.10s/,
  });
  fireEvent.click(gapButton);
  expect(onJumpToInterval).toHaveBeenCalledWith({
    startS: 12.4,
    endS: 14.1,
    topic: "/tf",
  });

  // Search filter narrows frames/edges and can be cleared.
  const searchInput = screen.getByRole("searchbox", {
    name: "Filter TF frames",
  });
  fireEvent.change(searchInput, { target: { value: "lidar" } });
  expect(
    screen.queryByRole("button", { name: /Inspect TF edge map to base_link/ }),
  ).not.toBeInTheDocument();
  expect(
    screen.getByRole("button", {
      name: /Inspect TF edge world_aux to lidar_frame/,
    }),
  ).toBeInTheDocument();

  fireEvent.change(searchInput, { target: { value: "nonexistent_frame" } });
  expect(screen.getByText(/No frames or transform edges match/)).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Clear filter" }));
  expect(
    screen.getByRole("button", { name: /Inspect TF edge map to base_link/ }),
  ).toBeInTheDocument();
});

it("automatically falls back to Table view when TF graph exceeds 40 nodes and handles 404 gracefully", async () => {
  const nodes = Array.from({ length: 42 }, (_, i) => ({
    frame_id: `frame_${i}`,
    is_root: i === 0,
    component_id: 0,
    in_degree: i === 0 ? 0 : 1,
    out_degree: i === 41 ? 0 : 1,
  }));
  const edges = Array.from({ length: 41 }, (_, i) => ({
    parent_frame: `frame_${i}`,
    child_frame: `frame_${i + 1}`,
    kind: "static",
    topics: ["/tf_static"],
    message_types: ["tf2_msgs/msg/TFMessage"],
    sample_count: 1,
    rate_hz: null,
    p95_gap_ms: null,
    max_gap_ms: null,
    header_skew_p95_ms: null,
    coverage_gap_count: 0,
    coverage_gaps: [],
    has_parent_conflict: false,
  }));

  const largeAudit = makeBaseAudit({
    tf_graph: {
      ...makeBaseAudit().tf_graph,
      nodes,
      edges,
      roots: ["frame_0"],
      static_edge_count: 41,
      dynamic_edge_count: 0,
    },
    summary: {
      tf_frame_count: 42,
      tf_edge_count: 41,
      tf_component_count: 1,
      tf_warning_count: 0,
      qos_warning_count: 0,
      clock_warning_count: 0,
      total_warning_count: 0,
    },
  });

  vi.stubGlobal("fetch", vi.fn(async () => okJson(largeAudit)));

  const { unmount } = render(
    <TfQosPanel
      apiUrl=""
      datasetId="large_tf"
      analysisId={ANALYSIS_ID}
      active
    />,
  );

  expect(
    await screen.findByText(/Showing Table view automatically/),
  ).toBeVisible();
  expect(screen.getByText("frame_0 → frame_1")).toBeVisible();
  expect(
    screen.queryByRole("group", { name: /TF transform graph/ }),
  ).not.toBeInTheDocument();

  // Can explicitly switch to Graph view.
  fireEvent.click(screen.getByRole("button", { name: "Graph view" }));
  expect(
    screen.getByRole("group", { name: /TF transform graph with 42 frames/ }),
  ).toBeVisible();

  unmount();

  // 404 renders graceful unavailable notice instead of an alert error.
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => ({
      ok: false,
      status: 404,
      json: async () => ({ detail: "Not prepared" }),
    })),
  );

  render(
    <TfQosPanel
      apiUrl=""
      datasetId="missing_tf"
      analysisId={ANALYSIS_ID}
      active
    />,
  );
  expect(
    await screen.findByText(
      "TF tree and QoS audit are not prepared for this recording.",
    ),
  ).toBeVisible();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

it("handles cyclic TF graphs without roots and renders unknown ROS 2 QoS metadata neutrally", async () => {
  const cyclicAudit = makeBaseAudit({
    source_format: "mcap",
    tf_graph: {
      available: true,
      nodes: [
        {
          frame_id: "frame_a",
          is_root: false,
          component_id: 0,
          in_degree: 1,
          out_degree: 1,
        },
        {
          frame_id: "frame_b",
          is_root: false,
          component_id: 0,
          in_degree: 1,
          out_degree: 1,
        },
      ],
      edges: [
        {
          parent_frame: "frame_a",
          child_frame: "frame_b",
          kind: "dynamic",
          topics: ["/tf"],
          message_types: ["tf2_msgs/msg/TFMessage"],
          sample_count: 50,
          rate_hz: 10.0,
          p95_gap_ms: 100.0,
          max_gap_ms: 110.0,
          header_skew_p95_ms: 1.0,
          coverage_gap_count: 0,
          coverage_gaps: [],
          has_parent_conflict: false,
        },
        {
          parent_frame: "frame_b",
          child_frame: "frame_a",
          kind: "dynamic",
          topics: ["/tf"],
          message_types: ["tf2_msgs/msg/TFMessage"],
          sample_count: 50,
          rate_hz: 10.0,
          p95_gap_ms: 100.0,
          max_gap_ms: 110.0,
          header_skew_p95_ms: 1.0,
          coverage_gap_count: 0,
          coverage_gaps: [],
          has_parent_conflict: false,
        },
      ],
      roots: [],
      component_count: 1,
      cycle_count: 1,
      parent_conflicts: [],
      reference_transform_topics: [],
      static_edge_count: 0,
      dynamic_edge_count: 2,
    },
    qos_audit: {
      applicability: "unknown",
      summary_label: "ROS 2 QoS metadata unavailable in bag header.",
      topics: [],
    },
    summary: {
      tf_frame_count: 2,
      tf_edge_count: 2,
      tf_component_count: 1,
      tf_warning_count: 1,
      qos_warning_count: 0,
      clock_warning_count: 0,
      total_warning_count: 1,
    },
  });

  vi.stubGlobal("fetch", vi.fn(async () => okJson(cyclicAudit)));

  render(
    <TfQosPanel
      apiUrl=""
      datasetId="cyclic_tf"
      analysisId={ANALYSIS_ID}
      active
    />,
  );

  const qosPill = await screen.findByText("ROS 2 · QoS metadata unavailable");
  expect(qosPill).toHaveClass("tfqos-pill--neutral");
  expect(screen.getByText("1 cycle")).toBeVisible();
  const backEdge = screen.getByRole("button", {
    name: /Inspect TF edge frame_b to frame_a/,
  });
  expect(backEdge).toBeInTheDocument();
  expect(backEdge).toHaveAttribute("aria-pressed", "false");
  const backLabel = backEdge.querySelector("text.tfqos-edge-label");
  expect(Number(backLabel.getAttribute("y"))).toBeGreaterThanOrEqual(16);

  fireEvent.click(backEdge);
  expect(backEdge).toHaveAttribute("aria-pressed", "true");
});

it("supports WAI-ARIA tablist keyboard navigation, table row aria-selected, and self-loop headroom below component headers", async () => {
  const multiCyclicAudit = makeBaseAudit({
    tf_graph: {
      available: true,
      nodes: [
        {
          frame_id: "self_frame",
          is_root: false,
          component_id: 0,
          in_degree: 1,
          out_degree: 1,
        },
        {
          frame_id: "aux_root",
          is_root: true,
          component_id: 1,
          in_degree: 0,
          out_degree: 0,
        },
      ],
      edges: [
        {
          parent_frame: "self_frame",
          child_frame: "self_frame",
          kind: "dynamic",
          topics: ["/tf"],
          message_types: ["tf2_msgs/msg/TFMessage"],
          sample_count: 20,
          rate_hz: 10.0,
          p95_gap_ms: 100.0,
          max_gap_ms: 110.0,
          header_skew_p95_ms: 1.0,
          coverage_gap_count: 0,
          coverage_gaps: [],
          has_parent_conflict: false,
        },
      ],
      roots: ["aux_root"],
      component_count: 2,
      cycle_count: 1,
      parent_conflicts: [],
      reference_transform_topics: [],
      static_edge_count: 0,
      dynamic_edge_count: 1,
    },
    summary: {
      tf_frame_count: 2,
      tf_edge_count: 1,
      tf_component_count: 2,
      tf_warning_count: 1,
      qos_warning_count: 0,
      clock_warning_count: 0,
      total_warning_count: 1,
    },
  });

  vi.stubGlobal("fetch", vi.fn(async () => okJson(multiCyclicAudit)));

  render(
    <TfQosPanel
      apiUrl=""
      datasetId="self_loop_tf"
      analysisId={ANALYSIS_ID}
      active
    />,
  );

  const graphTab = await screen.findByRole("tab", { name: "TF Graph" });
  const qosTab = screen.getByRole("tab", { name: /QoS & Clock/ });
  const findingsTab = screen.getByRole("tab", { name: /Findings/ });

  expect(graphTab).toHaveAttribute("id", "tfqos-tab-graph");
  expect(graphTab).toHaveAttribute("aria-controls", "tfqos-panel-graph");
  expect(graphTab).toHaveAttribute("tabindex", "0");
  expect(qosTab).toHaveAttribute("tabindex", "-1");
  expect(findingsTab).toHaveAttribute("tabindex", "-1");

  // Self-loop label sits below Component 1 header text, not overlapping or clipped.
  const compHeader = screen.getByText(/Component 1/);
  const selfEdge = screen.getByRole("button", {
    name: /Inspect TF edge self_frame to self_frame/,
  });
  const selfLabel = selfEdge.querySelector("text.tfqos-edge-label");
  expect(Number(selfLabel.getAttribute("y"))).toBeGreaterThan(
    Number(compHeader.getAttribute("y")) + 12,
  );

  // Switch to table view and verify aria-selected on interactive rows.
  fireEvent.click(screen.getByRole("button", { name: "Table view" }));
  const row = screen.getByText("self_frame → self_frame").closest("tr");
  expect(row).toHaveAttribute("aria-selected", "false");
  fireEvent.click(row);
  expect(row).toHaveAttribute("aria-selected", "true");

  // Keyboard navigation across inner tabs.
  graphTab.focus();
  fireEvent.keyDown(graphTab, { key: "ArrowRight" });
  expect(qosTab).toHaveFocus();
  expect(qosTab).toHaveAttribute("aria-selected", "true");
  expect(qosTab).toHaveAttribute("tabindex", "0");
  expect(graphTab).toHaveAttribute("tabindex", "-1");
  expect(
    screen.getByRole("tabpanel", { name: /QoS & Clock/ }),
  ).toHaveAttribute("id", "tfqos-panel-qos");

  fireEvent.keyDown(qosTab, { key: "End" });
  expect(findingsTab).toHaveFocus();
  expect(findingsTab).toHaveAttribute("aria-selected", "true");
  expect(
    screen.getByRole("tabpanel", { name: /Findings/ }),
  ).toHaveAttribute("id", "tfqos-panel-findings");

  fireEvent.keyDown(findingsTab, { key: "Home" });
  expect(graphTab).toHaveFocus();
  expect(graphTab).toHaveAttribute("aria-selected", "true");

  fireEvent.keyDown(graphTab, { key: "ArrowLeft" });
  expect(findingsTab).toHaveFocus();
  expect(findingsTab).toHaveAttribute("aria-selected", "true");
});
