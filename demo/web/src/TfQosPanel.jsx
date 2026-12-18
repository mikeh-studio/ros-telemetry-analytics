import { useEffect, useId, useMemo, useRef, useState } from "react";
import "./TfQosPanel.css";

const MAX_AUTO_GRAPH_NODES = 40;
const NODE_W = 176;
const NODE_H = 44;
const COL_GAP = 118;
const ROW_GAP = 22;
const COMP_GAP = 42;
const PAD_X = 24;
const PAD_Y = 28;
const COMP_HEADER_H = 22;
const INNER_TABS = [
  { key: "tf", tabId: "tfqos-tab-graph", panelId: "tfqos-panel-graph" },
  { key: "qos", tabId: "tfqos-tab-qos", panelId: "tfqos-panel-qos" },
  {
    key: "findings",
    tabId: "tfqos-tab-findings",
    panelId: "tfqos-panel-findings",
  },
];

function formatNumber(value, maxDecimals = 2) {
  if (value == null || !Number.isFinite(Number(value))) return "—";
  return Number(value).toLocaleString(undefined, {
    maximumFractionDigits: maxDecimals,
  });
}

function formatRate(rateHz) {
  if (rateHz == null || !Number.isFinite(Number(rateHz))) return "—";
  const value = Number(rateHz);
  return value >= 10 ? `${value.toFixed(1)} Hz` : `${value.toFixed(2)} Hz`;
}

function formatSeconds(value) {
  if (value == null || !Number.isFinite(Number(value))) return "—";
  return Number(value).toFixed(2);
}

function truncateLabel(text, maxChars = 22) {
  const str = String(text ?? "");
  if (str.length <= maxChars) return str;
  return `${str.slice(0, maxChars - 1)}…`;
}

function edgeKey(edge, fallbackIndex = 0) {
  const idx = edge._origIndex ?? fallbackIndex;
  return `${edge.parent_frame}\0${edge.child_frame}\0${edge.kind}\0${idx}`;
}

function edgeMatchesQuery(edge, normalized) {
  if (!normalized) return true;
  if (edge.parent_frame.toLowerCase().includes(normalized)) return true;
  if (edge.child_frame.toLowerCase().includes(normalized)) return true;
  if ((edge.topics || []).some((t) => t.toLowerCase().includes(normalized)))
    return true;
  return false;
}

function qosSummaryPill(qosAudit, summary) {
  const applicability = qosAudit?.applicability;
  if (applicability === "not_applicable") {
    return {
      label: "ROS 1 · DDS QoS not applicable",
      tone: "neutral",
    };
  }
  if (applicability === "unknown") {
    return {
      label: "ROS 2 · QoS metadata unavailable",
      tone: "neutral",
    };
  }
  const warningCount = summary?.qos_warning_count ?? 0;
  if (warningCount > 0) {
    return {
      label: `${warningCount} QoS ${warningCount === 1 ? "warning" : "warnings"}`,
      tone: "warn",
    };
  }
  return {
    label: "0 QoS warnings observed",
    tone: "ok",
  };
}

function clockSummaryPill(clockAudit, summary) {
  if (!clockAudit?.has_clock_topic) {
    return {
      label: "Wall/recorded clock only",
      tone: (summary?.clock_warning_count ?? 0) > 0 ? "warn" : "neutral",
    };
  }
  const topic = clockAudit.clock_topic || "/clock";
  const epochs = clockAudit.epoch_count ?? 0;
  const jumps = clockAudit.backward_jump_count ?? 0;
  const hasWarn = jumps > 0 || (summary?.clock_warning_count ?? 0) > 0;
  return {
    label: `Sim ${topic} · ${epochs} ${epochs === 1 ? "epoch" : "epochs"}`,
    tone: hasWarn ? "warn" : "neutral",
  };
}

function summarizeProfiles(profiles) {
  if (!profiles?.length) {
    return { reliability: "—", durability: "—", historyDepth: "—" };
  }
  const unique = (items) => [...new Set(items.filter(Boolean))];
  const reliability = unique(profiles.map((p) => p.reliability)).join(" / ");
  const durability = unique(profiles.map((p) => p.durability)).join(" / ");
  const historyDepth = unique(
    profiles.map((p) =>
      p.depth != null ? `${p.history} (${p.depth})` : p.history,
    ),
  ).join(" / ");
  return {
    reliability: reliability || "—",
    durability: durability || "—",
    historyDepth: historyDepth || "—",
  };
}

/**
 * Compute a deterministic layered graph layout grouped by component_id.
 * Supports multiple roots, disconnected components, multiple parents, and cycles.
 */
function computeGraphLayout(nodes, edges, showComponentHeaders) {
  if (!nodes.length) {
    return {
      minY: 0,
      width: 640,
      height: 160,
      positionedNodes: [],
      positionedEdges: [],
      componentBands: [],
    };
  }

  const nodeMap = new Map(nodes.map((n) => [n.frame_id, n]));
  const compGroups = new Map();
  for (const node of nodes) {
    const cid = Number.isInteger(node.component_id) ? node.component_id : 0;
    if (!compGroups.has(cid)) compGroups.set(cid, []);
    compGroups.get(cid).push(node);
  }

  const sortedCompIds = [...compGroups.keys()].sort((a, b) => a - b);
  const outgoing = new Map();
  const pairGroups = new Map();
  edges.forEach((edge, index) => {
    if (!outgoing.has(edge.parent_frame)) outgoing.set(edge.parent_frame, []);
    outgoing.get(edge.parent_frame).push(edge.child_frame);
    const pairKey = `${edge.parent_frame}\0${edge.child_frame}`;
    if (!pairGroups.has(pairKey)) pairGroups.set(pairKey, []);
    pairGroups.get(pairKey).push({ edge, index });
  });

  const nodePositions = new Map();
  const componentBands = [];
  let cursorY = PAD_Y;
  let maxDepthOverall = 0;

  for (let compIndex = 0; compIndex < sortedCompIds.length; compIndex += 1) {
    const cid = sortedCompIds[compIndex];
    const compNodes = [...compGroups.get(cid)].sort((a, b) =>
      a.frame_id.localeCompare(b.frame_id),
    );
    const compIds = new Set(compNodes.map((n) => n.frame_id));
    const depth = new Map();

    // Seed BFS with explicit roots (or in_degree === 0) inside this component.
    const roots = compNodes.filter((n) => n.is_root || n.in_degree === 0);
    const queue = [];
    for (const r of roots) {
      depth.set(r.frame_id, 0);
      queue.push(r.frame_id);
    }

    const runBfs = () => {
      while (queue.length > 0) {
        const current = queue.shift();
        const curDepth = depth.get(current) ?? 0;
        const children = [...new Set(outgoing.get(current) || [])]
          .filter((child) => compIds.has(child))
          .sort();
        for (const child of children) {
          if (!depth.has(child)) {
            depth.set(child, curDepth + 1);
            queue.push(child);
          }
        }
      }
    };

    runBfs();

    // Handle pure-cycle components or disconnected sub-clusters with no in-degree-0 root.
    for (const node of compNodes) {
      if (!depth.has(node.frame_id)) {
        depth.set(node.frame_id, 0);
        queue.push(node.frame_id);
        runBfs();
      }
    }

    const layers = new Map();
    let maxLayer = 0;
    for (const node of compNodes) {
      const d = depth.get(node.frame_id) ?? 0;
      if (d > maxLayer) maxLayer = d;
      if (!layers.has(d)) layers.set(d, []);
      layers.get(d).push(node);
    }
    if (maxLayer > maxDepthOverall) maxDepthOverall = maxLayer;

    let maxRowsInComp = 1;
    for (const list of layers.values()) {
      list.sort((a, b) => a.frame_id.localeCompare(b.frame_id));
      if (list.length > maxRowsInComp) maxRowsInComp = list.length;
    }

    // Reserve top headroom inside this component band for cyclic back-edges and self-loops
    // so edge arches and labels never clip at y <= 0 or collide with component headers.
    let extraArchHeadroom = 0;
    for (const group of pairGroups.values()) {
      const first = group[0]?.edge;
      if (!first) continue;
      if (!compIds.has(first.parent_frame) || !compIds.has(first.child_frame)) {
        continue;
      }
      const maxSlot = group.length - 1;
      const isSelfLoop = first.parent_frame === first.child_frame;
      const srcDepth = depth.get(first.parent_frame) ?? 0;
      const dstDepth = depth.get(first.child_frame) ?? 0;
      const isBackEdge = !isSelfLoop && srcDepth >= dstDepth;
      if (isSelfLoop) {
        extraArchHeadroom = Math.max(extraArchHeadroom, 28 + maxSlot * 14 + 22);
      } else if (isBackEdge) {
        extraArchHeadroom = Math.max(extraArchHeadroom, 24 + maxSlot * 16 + 22);
      }
    }

    const headerOffset =
      (showComponentHeaders ? COMP_HEADER_H : 0) + extraArchHeadroom;
    const compBodyHeight =
      maxRowsInComp * NODE_H + Math.max(0, maxRowsInComp - 1) * ROW_GAP;
    const bandTop = cursorY;

    for (const [layerIdx, layerNodes] of layers.entries()) {
      const layerHeight =
        layerNodes.length * NODE_H +
        Math.max(0, layerNodes.length - 1) * ROW_GAP;
      const startY =
        bandTop + headerOffset + Math.round((compBodyHeight - layerHeight) / 2);
      const x = PAD_X + layerIdx * (NODE_W + COL_GAP);

      layerNodes.forEach((node, rowIdx) => {
        const y = startY + rowIdx * (NODE_H + ROW_GAP);
        nodePositions.set(node.frame_id, {
          node,
          x,
          y,
          depth: layerIdx,
          componentId: cid,
          bandTop: bandTop + headerOffset,
        });
      });
    }

    componentBands.push({
      componentId: cid,
      displayIndex: compIndex + 1,
      top: bandTop,
      height: headerOffset + compBodyHeight,
      nodeCount: compNodes.length,
    });

    cursorY = bandTop + headerOffset + compBodyHeight + COMP_GAP;
  }

  const width = Math.max(
    640,
    PAD_X * 2 + (maxDepthOverall + 1) * NODE_W + maxDepthOverall * COL_GAP,
  );
  const rawHeight = Math.max(180, cursorY - COMP_GAP + PAD_Y);

  const positionedEdges = [];
  let minY = 0;
  for (const band of componentBands) {
    minY = Math.min(minY, band.top - 12);
  }
  for (const group of pairGroups.values()) {
    const count = group.length;
    group.forEach(({ edge, index }, slot) => {
      const src = nodePositions.get(edge.parent_frame);
      const dst = nodePositions.get(edge.child_frame);
      if (!src || !dst) return;

      const parallelOffset = (slot - (count - 1) / 2) * 24;
      const isSelfLoop = edge.parent_frame === edge.child_frame;
      const isBackEdge = !isSelfLoop && src.depth >= dst.depth;

      let path;
      let labelX;
      let labelY;

      if (isSelfLoop) {
        const sx = src.x + NODE_W * 0.35;
        const ex = src.x + NODE_W * 0.65;
        const topY = src.y - 28 - slot * 14;
        path = `M ${sx} ${src.y} C ${sx - 18} ${topY}, ${ex + 18} ${topY}, ${ex} ${src.y}`;
        labelX = src.x + NODE_W / 2;
        labelY = topY - 4;
        minY = Math.min(minY, labelY - 16);
      } else if (isBackEdge) {
        const sx = src.x + NODE_W / 2;
        const sy = src.y;
        const ex = dst.x + NODE_W / 2;
        const ey = dst.y;
        const archY = Math.min(src.bandTop, sy, ey) - 24 - slot * 16;
        path = `M ${sx} ${sy} C ${sx} ${archY}, ${ex} ${archY}, ${ex} ${ey}`;
        labelX = (sx + ex) / 2;
        labelY = archY - 4;
        minY = Math.min(minY, labelY - 16);
      } else {
        const x1 = src.x + NODE_W;
        const y1 = src.y + NODE_H / 2 + parallelOffset * 0.35;
        const x2 = dst.x;
        const y2 = dst.y + NODE_H / 2 + parallelOffset * 0.35;
        const dx = Math.max(40, (x2 - x1) * 0.45);
        const cy1 = y1 + parallelOffset * 0.65;
        const cy2 = y2 + parallelOffset * 0.65;
        path = `M ${x1} ${y1} C ${x1 + dx} ${cy1}, ${x2 - dx} ${cy2}, ${x2} ${y2}`;
        labelX = (x1 + x2) / 2;
        labelY = (cy1 + cy2) / 2 - 6;
        minY = Math.min(minY, labelY - 16);
      }

      positionedEdges.push({
        key: edgeKey(edge, index),
        edge,
        path,
        labelX,
        labelY,
        isBackEdge,
        isSelfLoop,
      });
    });
  }

  const viewBoxMinY = minY < 0 ? Math.floor(minY) : 0;
  const height = rawHeight - viewBoxMinY;

  return {
    minY: viewBoxMinY,
    width,
    height,
    positionedNodes: [...nodePositions.values()],
    positionedEdges,
    componentBands,
    nodeMap,
  };
}

export default function TfQosPanel({
  apiUrl,
  datasetId,
  analysisId,
  active,
  onJumpToInterval,
}) {
  const svgId = useId().replace(/[^a-zA-Z0-9_-]/g, "");
  const [audit, setAudit] = useState(null);
  const [loading, setLoading] = useState(false);
  const [unavailable, setUnavailable] = useState(false);
  const [error, setError] = useState("");
  const [innerTab, setInnerTab] = useState("tf");
  const [frameQuery, setFrameQuery] = useState("");
  const [userViewMode, setUserViewMode] = useState(null);
  const [selectedEdgeKey, setSelectedEdgeKey] = useState(null);
  const loadedKeyRef = useRef(null);
  const tabRefs = useRef({});

  const handleInnerTabKeyDown = (event, index) => {
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
    event.preventDefault();
    const next =
      event.key === "Home"
        ? INNER_TABS[0]
        : event.key === "End"
          ? INNER_TABS[INNER_TABS.length - 1]
          : INNER_TABS[
              (index + (event.key === "ArrowRight" ? 1 : INNER_TABS.length - 1)) %
                INNER_TABS.length
            ];
    setInnerTab(next.key);
    tabRefs.current[next.key]?.focus();
  };

  const requestKey =
    datasetId && analysisId ? `${apiUrl}:${datasetId}:${analysisId}` : null;

  useEffect(() => {
    setAudit(null);
    setUnavailable(false);
    setError("");
    setFrameQuery("");
    setUserViewMode(null);
    setSelectedEdgeKey(null);
    setInnerTab("tf");
    loadedKeyRef.current = null;
  }, [requestKey]);

  useEffect(() => {
    if (!active || !datasetId || !analysisId || !requestKey) return;
    if (loadedKeyRef.current === requestKey) return;

    const controller = new AbortController();
    setLoading(true);
    setError("");
    setUnavailable(false);

    const query = new URLSearchParams({ analysis_id: analysisId });
    fetch(
      `${apiUrl}/api/investigations/${encodeURIComponent(datasetId)}/tf-qos?${query}`,
      { signal: controller.signal },
    )
      .then(async (res) => {
        const body = await res.json().catch(() => ({}));
        if (!res.ok) {
          const err = new Error(
            body.detail || "TF tree and QoS audit are unavailable",
          );
          err.status = res.status;
          throw err;
        }
        return body;
      })
      .then((body) => {
        if (controller.signal.aborted) return;
        if (!body || !body.tf_graph || !body.qos_audit || !body.clock_audit) {
          setUnavailable(true);
          setLoading(false);
          return;
        }
        loadedKeyRef.current = requestKey;
        setAudit(body);
        setLoading(false);
      })
      .catch((reason) => {
        if (controller.signal.aborted) return;
        setLoading(false);
        if (reason.status === 404) {
          setUnavailable(true);
        } else {
          setError(reason.message || "Unable to load TF/QoS audit");
        }
      });

    return () => controller.abort();
  }, [active, apiUrl, datasetId, analysisId, requestKey]);

  const tfGraph = audit?.tf_graph;
  const qosAudit = audit?.qos_audit;
  const clockAudit = audit?.clock_audit;
  const findings = audit?.findings || [];
  const summary = audit?.summary;

  const normalizedQuery = frameQuery.trim().toLowerCase();

  const { indexedEdges, filteredNodes, filteredEdges, conflictChildFrames } =
    useMemo(() => {
      const allNodes = tfGraph?.nodes || [];
      const allEdges = (tfGraph?.edges || []).map((edge, idx) => ({
        ...edge,
        _origIndex: idx,
      }));
      const conflicts = new Set(
        (tfGraph?.parent_conflicts || []).map((c) => c.child_frame),
      );
      for (const edge of allEdges) {
        if (edge.has_parent_conflict) conflicts.add(edge.child_frame);
      }

      if (!normalizedQuery) {
        return {
          indexedEdges: allEdges,
          filteredNodes: allNodes,
          filteredEdges: allEdges,
          conflictChildFrames: conflicts,
        };
      }

      const matchedNodeIds = new Set(
        allNodes
          .filter((n) => n.frame_id.toLowerCase().includes(normalizedQuery))
          .map((n) => n.frame_id),
      );
      const keptEdges = allEdges.filter((edge) =>
        edgeMatchesQuery(edge, normalizedQuery),
      );
      for (const edge of keptEdges) {
        matchedNodeIds.add(edge.parent_frame);
        matchedNodeIds.add(edge.child_frame);
      }
      const keptNodes = allNodes.filter((n) => matchedNodeIds.has(n.frame_id));
      return {
        indexedEdges: allEdges,
        filteredNodes: keptNodes,
        filteredEdges: keptEdges,
        conflictChildFrames: conflicts,
      };
    }, [tfGraph, normalizedQuery]);

  const totalNodeCount = tfGraph?.nodes?.length ?? 0;
  const autoTableFallback = totalNodeCount > MAX_AUTO_GRAPH_NODES;
  const effectiveViewMode =
    userViewMode ?? (autoTableFallback ? "table" : "graph");

  const showComponentHeaders = (tfGraph?.component_count ?? 0) > 1;

  const layout = useMemo(() => {
    if (effectiveViewMode !== "graph") return null;
    return computeGraphLayout(
      filteredNodes,
      filteredEdges,
      showComponentHeaders,
    );
  }, [effectiveViewMode, filteredNodes, filteredEdges, showComponentHeaders]);

  const selectedEdgeEntry = useMemo(() => {
    if (!selectedEdgeKey) return null;
    for (const edge of indexedEdges) {
      if (edgeKey(edge) === selectedEdgeKey) {
        return { edge, key: selectedEdgeKey };
      }
    }
    return null;
  }, [selectedEdgeKey, indexedEdges]);

  const selectedConflictDetail = useMemo(() => {
    if (!selectedEdgeEntry?.edge?.has_parent_conflict) return null;
    return (
      (tfGraph?.parent_conflicts || []).find(
        (c) => c.child_frame === selectedEdgeEntry.edge.child_frame,
      ) || null
    );
  }, [selectedEdgeEntry, tfGraph]);

  if (!active) return null;

  if (loading && !audit) {
    return (
      <div className="tfqos-panel">
        <p role="status" className="tfqos-status">
          Loading TF tree, QoS, and /clock audit…
        </p>
      </div>
    );
  }

  if (unavailable) {
    return (
      <div className="tfqos-panel">
        <p className="tfqos-status">
          TF tree and QoS audit are not prepared for this recording.
        </p>
      </div>
    );
  }

  if (error) {
    return (
      <div className="tfqos-panel">
        <p role="alert" className="tfqos-error">
          {error}
        </p>
      </div>
    );
  }

  if (!audit) return null;

  const qosPill = qosSummaryPill(qosAudit, summary);
  const clockPill = clockSummaryPill(clockAudit, summary);
  const tfHasWarn =
    (summary?.tf_warning_count ?? 0) > 0 ||
    (tfGraph?.cycle_count ?? 0) > 0 ||
    (tfGraph?.parent_conflicts?.length ?? 0) > 0;

  return (
    <div className="tfqos-panel" aria-label="TF tree, QoS, and clock audit">
      <div className="tfqos-summary-strip" aria-label="Audit summary">
        <span
          className={`tfqos-pill ${tfHasWarn ? "tfqos-pill--warn" : "tfqos-pill--neutral"}`}
        >
          {summary.tf_frame_count}{" "}
          {summary.tf_frame_count === 1 ? "frame" : "frames"} ·{" "}
          {summary.tf_edge_count}{" "}
          {summary.tf_edge_count === 1 ? "edge" : "edges"} ·{" "}
          {summary.tf_component_count}{" "}
          {summary.tf_component_count === 1 ? "component" : "components"}
        </span>
        <span className={`tfqos-pill tfqos-pill--${qosPill.tone}`}>
          {qosPill.label}
        </span>
        <span className={`tfqos-pill tfqos-pill--${clockPill.tone}`}>
          {clockPill.label}
        </span>
        {tfGraph.cycle_count > 0 && (
          <span className="tfqos-pill tfqos-pill--bad">
            {tfGraph.cycle_count}{" "}
            {tfGraph.cycle_count === 1 ? "cycle" : "cycles"}
          </span>
        )}
        {tfGraph.parent_conflicts.length > 0 && (
          <span className="tfqos-pill tfqos-pill--bad">
            {tfGraph.parent_conflicts.length} parent{" "}
            {tfGraph.parent_conflicts.length === 1 ? "conflict" : "conflicts"}
          </span>
        )}
      </div>

      <div
        className="tfqos-tabs"
        role="tablist"
        aria-label="TF and QoS audit views"
      >
        <button
          ref={(el) => {
            tabRefs.current.tf = el;
          }}
          id="tfqos-tab-graph"
          type="button"
          role="tab"
          aria-selected={innerTab === "tf"}
          aria-controls="tfqos-panel-graph"
          tabIndex={innerTab === "tf" ? 0 : -1}
          className={`tfqos-tab${innerTab === "tf" ? " is-active" : ""}`}
          onClick={() => setInnerTab("tf")}
          onKeyDown={(event) => handleInnerTabKeyDown(event, 0)}
        >
          TF Graph
        </button>
        <button
          ref={(el) => {
            tabRefs.current.qos = el;
          }}
          id="tfqos-tab-qos"
          type="button"
          role="tab"
          aria-selected={innerTab === "qos"}
          aria-controls="tfqos-panel-qos"
          tabIndex={innerTab === "qos" ? 0 : -1}
          className={`tfqos-tab${innerTab === "qos" ? " is-active" : ""}`}
          onClick={() => setInnerTab("qos")}
          onKeyDown={(event) => handleInnerTabKeyDown(event, 1)}
        >
          QoS &amp; Clock
          {summary.qos_warning_count + summary.clock_warning_count > 0 && (
            <span className="tfqos-tab-badge is-warn">
              {summary.qos_warning_count + summary.clock_warning_count}
            </span>
          )}
        </button>
        <button
          ref={(el) => {
            tabRefs.current.findings = el;
          }}
          id="tfqos-tab-findings"
          type="button"
          role="tab"
          aria-selected={innerTab === "findings"}
          aria-controls="tfqos-panel-findings"
          tabIndex={innerTab === "findings" ? 0 : -1}
          className={`tfqos-tab${innerTab === "findings" ? " is-active" : ""}`}
          onClick={() => setInnerTab("findings")}
          onKeyDown={(event) => handleInnerTabKeyDown(event, 2)}
        >
          Findings
          <span
            className={`tfqos-tab-badge${summary.total_warning_count > 0 ? " is-warn" : ""}`}
          >
            {findings.length}
          </span>
        </button>
      </div>

      {innerTab === "tf" && (
        <div
          id="tfqos-panel-graph"
          role="tabpanel"
          aria-labelledby="tfqos-tab-graph"
          className="tfqos-tabpanel"
        >
          {!tfGraph.available ||
          (tfGraph.nodes.length === 0 && tfGraph.edges.length === 0) ? (
            <p className="tfqos-empty">
              No TF transform frames were observed in this recording.
            </p>
          ) : (
            <>
              <div className="tfqos-toolbar">
                <label className="tfqos-search">
                  <span className="tfqos-sr-only">Filter TF frames</span>
                  <input
                    type="search"
                    aria-label="Filter TF frames"
                    placeholder="Filter frames or TF topics…"
                    value={frameQuery}
                    onChange={(e) => setFrameQuery(e.target.value)}
                  />
                </label>
                <div
                  className="tfqos-view-toggle"
                  role="group"
                  aria-label="TF view mode"
                >
                  <button
                    type="button"
                    aria-pressed={effectiveViewMode === "graph"}
                    className={effectiveViewMode === "graph" ? "is-active" : ""}
                    onClick={() => setUserViewMode("graph")}
                  >
                    Graph view
                  </button>
                  <button
                    type="button"
                    aria-pressed={effectiveViewMode === "table"}
                    className={effectiveViewMode === "table" ? "is-active" : ""}
                    onClick={() => setUserViewMode("table")}
                  >
                    Table view
                  </button>
                </div>
              </div>

              {autoTableFallback && userViewMode === null && (
                <p className="tfqos-info-note" role="status">
                  Showing Table view automatically because this TF graph has{" "}
                  {totalNodeCount} frames (over {MAX_AUTO_GRAPH_NODES}). Filter
                  frames or switch to Graph view to inspect the diagram.
                </p>
              )}

              {filteredNodes.length === 0 && filteredEdges.length === 0 ? (
                <div className="tfqos-empty">
                  <p>No frames or transform edges match “{frameQuery}”.</p>
                  <button type="button" onClick={() => setFrameQuery("")}>
                    Clear filter
                  </button>
                </div>
              ) : effectiveViewMode === "graph" && layout ? (
                <>
                  <div className="tfqos-legend" aria-label="TF graph legend">
                    <span>
                      <i className="tfqos-swatch tfqos-swatch--dynamic" />
                      Dynamic transform ({tfGraph.dynamic_edge_count})
                    </span>
                    <span>
                      <i className="tfqos-swatch tfqos-swatch--static" />
                      Static transform ({tfGraph.static_edge_count})
                    </span>
                    <span>
                      <i className="tfqos-swatch tfqos-swatch--warn" />
                      Coverage gap
                    </span>
                    <span>
                      <i className="tfqos-swatch tfqos-swatch--conflict" />
                      Parent conflict
                    </span>
                  </div>
                  <div className="tfqos-graph-scroll">
                    <svg
                      className="tfqos-graph-svg"
                      viewBox={`0 ${layout.minY} ${layout.width} ${layout.height}`}
                      width={layout.width}
                      height={layout.height}
                      role="group"
                      aria-label={`TF transform graph with ${filteredNodes.length} frames and ${filteredEdges.length} edges`}
                    >
                      <defs>
                        <marker
                          id={`${svgId}-arrow-dynamic`}
                          viewBox="0 0 10 10"
                          refX="9"
                          refY="5"
                          markerWidth="6"
                          markerHeight="6"
                          orient="auto-start-reverse"
                        >
                          <path d="M 0 1 L 10 5 L 0 9 z" fill="#63c4bd" />
                        </marker>
                        <marker
                          id={`${svgId}-arrow-static`}
                          viewBox="0 0 10 10"
                          refX="9"
                          refY="5"
                          markerWidth="6"
                          markerHeight="6"
                          orient="auto-start-reverse"
                        >
                          <path d="M 0 1 L 10 5 L 0 9 z" fill="#9a9aa4" />
                        </marker>
                        <marker
                          id={`${svgId}-arrow-warn`}
                          viewBox="0 0 10 10"
                          refX="9"
                          refY="5"
                          markerWidth="6"
                          markerHeight="6"
                          orient="auto-start-reverse"
                        >
                          <path d="M 0 1 L 10 5 L 0 9 z" fill="#d3a94c" />
                        </marker>
                        <marker
                          id={`${svgId}-arrow-conflict`}
                          viewBox="0 0 10 10"
                          refX="9"
                          refY="5"
                          markerWidth="6"
                          markerHeight="6"
                          orient="auto-start-reverse"
                        >
                          <path d="M 0 1 L 10 5 L 0 9 z" fill="#ec625f" />
                        </marker>
                        <marker
                          id={`${svgId}-arrow-selected`}
                          viewBox="0 0 10 10"
                          refX="9"
                          refY="5"
                          markerWidth="6"
                          markerHeight="6"
                          orient="auto-start-reverse"
                        >
                          <path d="M 0 1 L 10 5 L 0 9 z" fill="#f0f0f5" />
                        </marker>
                      </defs>

                      {showComponentHeaders &&
                        layout.componentBands.map((band) => (
                          <g key={`band-${band.componentId}`}>
                            <rect
                              x={10}
                              y={band.top - 8}
                              width={layout.width - 20}
                              height={band.height + 16}
                              rx={4}
                              className="tfqos-component-band"
                            />
                            <text
                              x={20}
                              y={band.top + 8}
                              className="tfqos-component-label"
                            >
                              Component {band.displayIndex} ({band.nodeCount}{" "}
                              {band.nodeCount === 1 ? "frame" : "frames"})
                            </text>
                          </g>
                        ))}

                      {layout.positionedEdges.map((item) => {
                        const { edge, key, path, labelX, labelY } = item;
                        const isSelected = selectedEdgeKey === key;
                        const isConflict = Boolean(edge.has_parent_conflict);
                        const hasGaps = (edge.coverage_gap_count ?? 0) > 0;
                        const isStatic = edge.kind === "static";

                        let stroke = isStatic ? "#9a9aa4" : "#63c4bd";
                        let markerKind = isStatic ? "static" : "dynamic";
                        if (hasGaps) {
                          stroke = "#d3a94c";
                          markerKind = "warn";
                        }
                        if (isConflict) {
                          stroke = "#ec625f";
                          markerKind = "conflict";
                        }
                        if (isSelected) {
                          stroke = "#f0f0f5";
                          markerKind = "selected";
                        }

                        const rateText = isStatic
                          ? "static"
                          : formatRate(edge.rate_hz);
                        const labelParts = [rateText];
                        if (isConflict) labelParts.push("conflict");
                        else if (hasGaps)
                          labelParts.push(
                            `${edge.coverage_gap_count} ${edge.coverage_gap_count === 1 ? "gap" : "gaps"}`,
                          );

                        const edgeAria = `Inspect TF edge ${edge.parent_frame} to ${edge.child_frame}, ${edge.kind}${isConflict ? ", parent conflict" : ""}${hasGaps ? `, ${edge.coverage_gap_count} coverage gaps` : ""}`;

                        return (
                          <g
                            key={key}
                            className={`tfqos-edge${isSelected ? " is-selected" : ""}${isConflict ? " is-conflict" : ""}${hasGaps ? " has-gaps" : ""}`}
                            role="button"
                            tabIndex={0}
                            aria-pressed={isSelected}
                            aria-label={edgeAria}
                            onClick={() => setSelectedEdgeKey(key)}
                            onKeyDown={(event) => {
                              if (event.key === "Enter" || event.key === " ") {
                                event.preventDefault();
                                setSelectedEdgeKey(key);
                              }
                            }}
                          >
                            <path
                              className="tfqos-edge-hit"
                              d={path}
                              fill="none"
                              stroke="transparent"
                              strokeWidth="16"
                            />
                            <path
                              className="tfqos-edge-path"
                              d={path}
                              fill="none"
                              stroke={stroke}
                              strokeWidth={isSelected || isConflict ? 2.4 : 1.7}
                              strokeDasharray={isStatic ? "6 4" : undefined}
                              markerEnd={`url(#${svgId}-arrow-${markerKind})`}
                            />
                            <text
                              x={labelX}
                              y={labelY}
                              textAnchor="middle"
                              className={`tfqos-edge-label${isConflict ? " is-conflict" : hasGaps ? " is-warn" : ""}`}
                            >
                              {labelParts.join(" · ")}
                            </text>
                          </g>
                        );
                      })}

                      {layout.positionedNodes.map(({ node, x, y }) => {
                        const isConflictNode = conflictChildFrames.has(
                          node.frame_id,
                        );
                        return (
                          <g
                            key={node.frame_id}
                            className={`tfqos-node${node.is_root ? " is-root" : ""}${isConflictNode ? " is-conflict" : ""}`}
                            transform={`translate(${x}, ${y})`}
                          >
                            <title>
                              {`${node.frame_id} (in: ${node.in_degree}, out: ${node.out_degree}${node.is_root ? ", root" : ""}${isConflictNode ? ", parent conflict" : ""})`}
                            </title>
                            <rect
                              width={NODE_W}
                              height={NODE_H}
                              rx={4}
                              className="tfqos-node-rect"
                            />
                            <text
                              x={10}
                              y={19}
                              className="tfqos-node-name"
                            >
                              {truncateLabel(node.frame_id, 21)}
                            </text>
                            <text
                              x={10}
                              y={35}
                              className="tfqos-node-meta"
                            >
                              {node.is_root ? "root · " : ""}
                              {isConflictNode
                                ? `conflict (${node.in_degree} parents)`
                                : `in ${node.in_degree} · out ${node.out_degree}`}
                            </text>
                          </g>
                        );
                      })}
                    </svg>
                  </div>
                </>
              ) : (
                <div className="tfqos-table-wrap">
                  <table className="tfqos-table">
                    <thead>
                      <tr>
                        <th>Transform (Parent → Child)</th>
                        <th>Kind</th>
                        <th>Rate</th>
                        <th>p95 / Max gap</th>
                        <th>Header skew p95</th>
                        <th>Coverage gaps</th>
                        <th>Status</th>
                      </tr>
                    </thead>
                    <tbody>
                      {filteredEdges.map((edge, idx) => {
                        const key = edgeKey(edge, idx);
                        const isSelected = selectedEdgeKey === key;
                        return (
                          <tr
                            key={key}
                            className={`tfqos-edge-row${isSelected ? " is-selected" : ""}${edge.has_parent_conflict ? " is-conflict" : ""}`}
                            tabIndex={0}
                            aria-selected={isSelected}
                            onClick={() => setSelectedEdgeKey(key)}
                            onKeyDown={(event) => {
                              if (event.key === "Enter" || event.key === " ") {
                                event.preventDefault();
                                setSelectedEdgeKey(key);
                              }
                            }}
                          >
                            <td className="tfqos-mono">
                              {edge.parent_frame} → {edge.child_frame}
                            </td>
                            <td>
                              <span
                                className={`tfqos-badge tfqos-badge--${edge.kind}`}
                              >
                                {edge.kind}
                              </span>
                            </td>
                            <td className="tfqos-mono">
                              {edge.kind === "static"
                                ? "static"
                                : formatRate(edge.rate_hz)}
                            </td>
                            <td className="tfqos-mono">
                              {formatNumber(edge.p95_gap_ms)} /{" "}
                              {formatNumber(edge.max_gap_ms)} ms
                            </td>
                            <td className="tfqos-mono">
                              {edge.header_skew_p95_ms != null
                                ? `${formatNumber(edge.header_skew_p95_ms)} ms`
                                : "—"}
                            </td>
                            <td className="tfqos-mono">
                              {edge.coverage_gap_count}
                            </td>
                            <td>
                              {edge.has_parent_conflict ? (
                                <span className="tfqos-badge tfqos-badge--error">
                                  Parent conflict
                                </span>
                              ) : edge.coverage_gap_count > 0 ? (
                                <span className="tfqos-badge tfqos-badge--warn">
                                  Coverage gaps
                                </span>
                              ) : (
                                <span className="tfqos-muted">Observed</span>
                              )}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}

              {selectedEdgeEntry ? (
                <article
                  className="tfqos-inspector"
                  aria-label="TF edge inspector"
                >
                  <div className="tfqos-inspector-head">
                    <div>
                      <h4 className="tfqos-mono">
                        {selectedEdgeEntry.edge.parent_frame} →{" "}
                        {selectedEdgeEntry.edge.child_frame}
                      </h4>
                      <div className="tfqos-inspector-badges">
                        <span
                          className={`tfqos-badge tfqos-badge--${selectedEdgeEntry.edge.kind}`}
                        >
                          {selectedEdgeEntry.edge.kind}
                        </span>
                        {selectedEdgeEntry.edge.has_parent_conflict && (
                          <span className="tfqos-badge tfqos-badge--error">
                            Parent conflict
                          </span>
                        )}
                      </div>
                    </div>
                    <button
                      type="button"
                      className="tfqos-close-btn"
                      onClick={() => setSelectedEdgeKey(null)}
                    >
                      Close
                    </button>
                  </div>

                  <dl className="tfqos-metrics-grid">
                    <div>
                      <dt>Topics</dt>
                      <dd className="tfqos-mono">
                        {(selectedEdgeEntry.edge.topics || []).join(", ") || "—"}
                      </dd>
                    </div>
                    <div>
                      <dt>Message types</dt>
                      <dd className="tfqos-mono">
                        {(selectedEdgeEntry.edge.message_types || []).join(
                          ", ",
                        ) || "—"}
                      </dd>
                    </div>
                    <div>
                      <dt>Samples</dt>
                      <dd className="tfqos-mono">
                        {formatNumber(selectedEdgeEntry.edge.sample_count, 0)}
                      </dd>
                    </div>
                    <div>
                      <dt>Rate</dt>
                      <dd className="tfqos-mono">
                        {selectedEdgeEntry.edge.kind === "static"
                          ? "static"
                          : formatRate(selectedEdgeEntry.edge.rate_hz)}
                      </dd>
                    </div>
                    <div>
                      <dt>p95 gap</dt>
                      <dd className="tfqos-mono">
                        {selectedEdgeEntry.edge.p95_gap_ms != null
                          ? `${formatNumber(selectedEdgeEntry.edge.p95_gap_ms)} ms`
                          : "—"}
                      </dd>
                    </div>
                    <div>
                      <dt>Max gap</dt>
                      <dd className="tfqos-mono">
                        {selectedEdgeEntry.edge.max_gap_ms != null
                          ? `${formatNumber(selectedEdgeEntry.edge.max_gap_ms)} ms`
                          : "—"}
                      </dd>
                    </div>
                    <div>
                      <dt>Header skew p95</dt>
                      <dd className="tfqos-mono">
                        {selectedEdgeEntry.edge.header_skew_p95_ms != null
                          ? `${formatNumber(selectedEdgeEntry.edge.header_skew_p95_ms)} ms`
                          : "—"}
                      </dd>
                    </div>
                  </dl>

                  {selectedConflictDetail && (
                    <div className="tfqos-conflict-callout" role="note">
                      <strong>Multiple parents observed:</strong>{" "}
                      <code>{selectedConflictDetail.child_frame}</code> received
                      transforms from{" "}
                      <code>{selectedConflictDetail.parents.join(", ")}</code> (
                      {selectedConflictDetail.temporally_overlapping
                        ? "temporally overlapping"
                        : "non-overlapping"}
                      , {formatSeconds(selectedConflictDetail.first_s)}s –{" "}
                      {formatSeconds(selectedConflictDetail.last_s)}s).
                    </div>
                  )}

                  <div className="tfqos-gaps">
                    <h5>
                      Coverage gaps ({selectedEdgeEntry.edge.coverage_gap_count}
                      )
                    </h5>
                    {selectedEdgeEntry.edge.coverage_gaps?.length > 0 ? (
                      <div className="tfqos-gap-buttons">
                        {selectedEdgeEntry.edge.coverage_gaps.map(
                          (gap, index) => (
                            <button
                              key={`${gap.start_s}-${gap.end_s}-${index}`}
                              type="button"
                              className="tfqos-jump-btn"
                              onClick={() =>
                                onJumpToInterval?.({
                                  startS: gap.start_s,
                                  endS: gap.end_s,
                                  topic:
                                    selectedEdgeEntry.edge.topics?.[0] || null,
                                })
                              }
                            >
                              Jump to {formatSeconds(gap.start_s)}s –{" "}
                              {formatSeconds(gap.end_s)}s (
                              {formatNumber(gap.gap_ms, 0)} ms)
                            </button>
                          ),
                        )}
                      </div>
                    ) : (
                      <p className="tfqos-muted">
                        No coverage gaps recorded on this transform edge.
                      </p>
                    )}
                  </div>
                </article>
              ) : (
                <p className="tfqos-muted tfqos-hint">
                  Select any transform edge or table row to inspect topics, gap
                  statistics, and jump to coverage gaps on the timeline.
                </p>
              )}
            </>
          )}

          {tfGraph.reference_transform_topics?.length > 0 && (
            <p className="tfqos-info-note">
              Excluded reference transform topics (not part of the robot TF
              graph):{" "}
              <code>{tfGraph.reference_transform_topics.join(", ")}</code>
            </p>
          )}
        </div>
      )}

      {innerTab === "qos" && (
        <div
          id="tfqos-panel-qos"
          role="tabpanel"
          aria-labelledby="tfqos-tab-qos"
          className="tfqos-tabpanel"
        >
          <section className="tfqos-card" aria-label="Clock audit">
            <div className="tfqos-card-head">
              <h4>/clock &amp; timestamp audit</h4>
              <span className={`tfqos-pill tfqos-pill--${clockPill.tone}`}>
                {clockPill.label}
              </span>
            </div>
            <dl className="tfqos-metrics-grid">
              <div>
                <dt>Clock topic</dt>
                <dd className="tfqos-mono">
                  {clockAudit.has_clock_topic
                    ? clockAudit.clock_topic || "/clock"
                    : "None (wall/recorded clock only)"}
                </dd>
              </div>
              <div>
                <dt>Samples</dt>
                <dd className="tfqos-mono">
                  {formatNumber(clockAudit.sample_count, 0)}
                </dd>
              </div>
              <div>
                <dt>Epochs</dt>
                <dd className="tfqos-mono">
                  {formatNumber(clockAudit.epoch_count, 0)}
                </dd>
              </div>
              <div>
                <dt>Backward jumps</dt>
                <dd
                  className={`tfqos-mono${clockAudit.backward_jump_count > 0 ? " tfqos-text-bad" : ""}`}
                >
                  {formatNumber(clockAudit.backward_jump_count, 0)}
                </dd>
              </div>
              <div>
                <dt>Clock rate</dt>
                <dd className="tfqos-mono">
                  {formatRate(clockAudit.rate_hz)}
                </dd>
              </div>
              <div>
                <dt>Mixed header-stamp topics</dt>
                <dd className="tfqos-mono">
                  {clockAudit.mixed_header_stamp_topics?.length > 0
                    ? clockAudit.mixed_header_stamp_topics.join(", ")
                    : "None"}
                </dd>
              </div>
            </dl>
          </section>

          <section className="tfqos-card" aria-label="QoS topic audit">
            <div className="tfqos-card-head">
              <div>
                <h4>Topic QoS &amp; latching metadata</h4>
                {qosAudit.summary_label && (
                  <p className="tfqos-muted">{qosAudit.summary_label}</p>
                )}
              </div>
              <span className={`tfqos-pill tfqos-pill--${qosPill.tone}`}>
                {qosPill.label}
              </span>
            </div>

            {qosAudit.topics?.length > 0 ? (
              <div className="tfqos-table-wrap">
                <table className="tfqos-table">
                  <thead>
                    <tr>
                      <th>Topic</th>
                      <th>Conns</th>
                      <th>Durability</th>
                      <th>Reliability</th>
                      <th>History / Depth</th>
                      <th>Latching</th>
                      <th>Warnings</th>
                    </tr>
                  </thead>
                  <tbody>
                    {qosAudit.topics.map((row) => {
                      const prof = summarizeProfiles(row.profiles);
                      return (
                        <tr
                          key={row.topic}
                          className={
                            row.warning_count > 0 ? "tfqos-row-warn" : ""
                          }
                        >
                          <td>
                            <div className="tfqos-mono">{row.topic}</div>
                            {row.message_types?.length > 0 && (
                              <small className="tfqos-muted tfqos-mono">
                                {row.message_types.join(", ")}
                              </small>
                            )}
                          </td>
                          <td className="tfqos-mono">{row.connection_count}</td>
                          <td className="tfqos-mono">{prof.durability}</td>
                          <td className="tfqos-mono">{prof.reliability}</td>
                          <td className="tfqos-mono">{prof.historyDepth}</td>
                          <td className="tfqos-mono">
                            {row.latching === true
                              ? "Latched"
                              : row.latching === false
                                ? "Not latched"
                                : "—"}
                          </td>
                          <td className="tfqos-mono">
                            {row.warning_count > 0 ? (
                              <span className="tfqos-badge tfqos-badge--warn">
                                {row.warning_count}
                              </span>
                            ) : (
                              "0"
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            ) : (
              <p className="tfqos-muted">No topic QoS records available.</p>
            )}
          </section>
        </div>
      )}

      {innerTab === "findings" && (
        <div
          id="tfqos-panel-findings"
          role="tabpanel"
          aria-labelledby="tfqos-tab-findings"
          className="tfqos-tabpanel"
        >
          {findings.length === 0 ? (
            <p className="tfqos-empty">
              No TF, QoS, or clock findings recorded for this analysis.
            </p>
          ) : (
            <ul className="tfqos-findings-list">
              {findings.map((finding, index) => (
                <li
                  key={`${finding.rule_id}-${finding.topic || "all"}-${index}`}
                  className={`tfqos-finding tfqos-finding--${finding.severity}`}
                >
                  <div className="tfqos-finding-head">
                    <div className="tfqos-finding-badges">
                      <span
                        className={`tfqos-badge tfqos-badge--${finding.severity}`}
                      >
                        {finding.severity}
                      </span>
                      <span className="tfqos-badge tfqos-badge--category">
                        {finding.category.toUpperCase()}
                      </span>
                      {finding.topic && (
                        <code className="tfqos-finding-topic">
                          {finding.topic}
                        </code>
                      )}
                    </div>
                    {finding.start_s != null && finding.end_s != null && (
                      <button
                        type="button"
                        className="tfqos-jump-btn"
                        onClick={() =>
                          onJumpToInterval?.({
                            startS: finding.start_s,
                            endS: finding.end_s,
                            topic: finding.topic || null,
                          })
                        }
                      >
                        Jump to window ({formatSeconds(finding.start_s)}s –{" "}
                        {formatSeconds(finding.end_s)}s)
                      </button>
                    )}
                  </div>
                  <h4>{finding.title}</h4>
                  <p>{finding.detail}</p>
                  {(finding.observed_policy || finding.expected_policy) && (
                    <dl className="tfqos-policy-diff">
                      <div>
                        <dt>Observed</dt>
                        <dd className="tfqos-mono">
                          {finding.observed_policy || "—"}
                        </dd>
                      </div>
                      <div>
                        <dt>Expected</dt>
                        <dd className="tfqos-mono">
                          {finding.expected_policy || "—"}
                        </dd>
                      </div>
                    </dl>
                  )}
                  <div className="tfqos-finding-footer">
                    {finding.recommended_check && (
                      <p>
                        <strong>Recommended check:</strong>{" "}
                        {finding.recommended_check}
                      </p>
                    )}
                    {finding.limitations && (
                      <p className="tfqos-muted">
                        <strong>Limitations:</strong> {finding.limitations}
                      </p>
                    )}
                  </div>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}
