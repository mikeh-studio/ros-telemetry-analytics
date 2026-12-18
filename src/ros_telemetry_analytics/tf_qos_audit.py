"""TF graph, ROS 2 QoS, and /clock diagnostic audit for investigation bundles."""

from __future__ import annotations

import json
import math
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import polars as pl

from ros_telemetry_analytics.domain_analysis import _graph_component_count, _graph_cycle_count
from ros_telemetry_analytics.reader import parse_qos_profiles

AUDIT_SCHEMA_VERSION = 1
MAX_COVERAGE_GAPS_PER_EDGE = 10

_STATIC_QOS_TOPIC_SUFFIXES = ("/tf_static", "/map", "/robot_description")
_SENSOR_TOPIC_TOKENS = ("/scan", "/image", "/points", "/imu", "/odom")


def _finite_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _quantile(values: list[float], percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, math.ceil(percentile * len(ordered)) - 1)
    return _finite_float(ordered[index])


def _median(values: list[int]) -> float:
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2 == 1:
        return float(ordered[mid])
    return (ordered[mid - 1] + ordered[mid]) / 2.0


def _is_static_tf_topic(topic: str) -> bool:
    return topic in {"/tf_static", "tf_static"} or topic.endswith("/tf_static")


def _is_static_qos_topic(topic: str) -> bool:
    lowered = topic.lower()
    if lowered == "tf_static":
        return True
    return any(
        lowered == suffix or lowered.endswith(suffix) for suffix in _STATIC_QOS_TOPIC_SUFFIXES
    )


def _is_all_unknown_profile(profile: dict[str, Any]) -> bool:
    return (
        profile["reliability"] == "UNKNOWN"
        and profile["durability"] == "UNKNOWN"
        and profile["history"] == "UNKNOWN"
        and profile["liveliness"] == "UNKNOWN"
        and profile["depth"] is None
    )


def _is_sensor_topic(topic: str, observed_rate_hz: float | None) -> bool:
    lowered = topic.lower()
    if any(token in lowered for token in _SENSOR_TOPIC_TOKENS):
        return True
    return (
        observed_rate_hz is not None
        and math.isfinite(observed_rate_hz)
        and observed_rate_hz >= 10.0
    )


def _format_qos_profile(profile: dict[str, Any]) -> str:
    depth = profile.get("depth")
    depth_part = f"depth={depth}" if depth is not None else "depth=none"
    return (
        f"reliability={profile['reliability']}, "
        f"durability={profile['durability']}, "
        f"history={profile['history']}({depth_part}), "
        f"liveliness={profile['liveliness']}"
    )


def _profile_sort_key(profile: dict[str, Any]) -> tuple[str, str, str, int, str]:
    depth = profile.get("depth")
    return (
        str(profile["reliability"]),
        str(profile["durability"]),
        str(profile["history"]),
        int(depth) if isinstance(depth, int) else -1,
        str(profile["liveliness"]),
    )


def _finding(
    *,
    rule_id: str,
    category: str,
    severity: str,
    applicability: str,
    evidence_status: str,
    topic: str | None,
    title: str,
    detail: str,
    observed_policy: str | None,
    expected_policy: str | None,
    limitations: str,
    recommended_check: str,
    start_s: float | None = None,
    end_s: float | None = None,
) -> dict[str, Any]:
    return {
        "rule_id": rule_id,
        "category": category,
        "severity": severity,
        "applicability": applicability,
        "evidence_status": evidence_status,
        "topic": topic,
        "title": title,
        "detail": detail,
        "observed_policy": observed_policy,
        "expected_policy": expected_policy,
        "limitations": limitations,
        "recommended_check": recommended_check,
        "start_s": _finite_float(start_s),
        "end_s": _finite_float(end_s),
    }


def _topic_message_types(analysis_dir: Path) -> dict[str, set[str]]:
    manifest_path = analysis_dir / "topic_manifest.parquet"
    mapping: dict[str, set[str]] = defaultdict(set)
    if not manifest_path.is_file():
        return mapping
    frame = pl.read_parquet(manifest_path)
    for row in frame.iter_rows(named=True):
        topic = row.get("topic")
        message_type = row.get("message_type")
        if topic and message_type:
            mapping[str(topic)].add(str(message_type))
    return mapping


def _component_assignments(edges: set[tuple[str, str]]) -> dict[str, int]:
    adjacency: dict[str, set[str]] = defaultdict(set)
    for parent, child in edges:
        adjacency[parent].add(child)
        adjacency[child].add(parent)
    remaining = set(adjacency)
    components: list[set[str]] = []
    while remaining:
        seed = min(remaining)
        remaining.remove(seed)
        component = {seed}
        stack = [seed]
        while stack:
            node = stack.pop()
            neighbors = adjacency[node].intersection(remaining)
            remaining.difference_update(neighbors)
            component.update(neighbors)
            stack.extend(neighbors)
        components.append(component)
    components.sort(key=lambda comp: (-len(comp), min(comp)))
    assignments: dict[str, int] = {}
    for component_id, comp in enumerate(components):
        for node in comp:
            assignments[node] = component_id
    return assignments


def _audit_tf_graph(
    analysis_dir: Path,
    origin_ns: int,
    reference_topics: Sequence[str],
    topic_types: dict[str, set[str]],
) -> tuple[dict[str, Any], list[dict[str, Any]], int]:
    transforms_path = analysis_dir / "domain_records" / "transforms.parquet"
    reference_set = set(reference_topics)
    if not transforms_path.is_file():
        empty_graph = {
            "available": False,
            "nodes": [],
            "edges": [],
            "roots": [],
            "component_count": 0,
            "cycle_count": 0,
            "parent_conflicts": [],
            "reference_transform_topics": [],
            "static_edge_count": 0,
            "dynamic_edge_count": 0,
        }
        return empty_graph, [], 0

    frame = pl.read_parquet(transforms_path)
    if frame.height == 0:
        empty_graph = {
            "available": False,
            "nodes": [],
            "edges": [],
            "roots": [],
            "component_count": 0,
            "cycle_count": 0,
            "parent_conflicts": [],
            "reference_transform_topics": [],
            "static_edge_count": 0,
            "dynamic_edge_count": 0,
        }
        return empty_graph, [], 0

    reference_found: set[str] = set()
    edge_groups: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    pair_rows: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in frame.iter_rows(named=True):
        topic = str(row.get("topic") or "")
        if topic in reference_set:
            reference_found.add(topic)
            continue
        parent = str(row.get("frame_id") or "")
        child = str(row.get("child_frame_id") or "")
        if not parent or not child:
            continue
        kind = "static" if _is_static_tf_topic(topic) else "dynamic"
        edge_groups[(parent, child, kind)].append(row)
        pair_rows[(parent, child)].append(row)

    edge_pairs = set(pair_rows.keys())
    if not edge_pairs:
        empty_graph = {
            "available": False,
            "nodes": [],
            "edges": [],
            "roots": [],
            "component_count": 0,
            "cycle_count": 0,
            "parent_conflicts": [],
            "reference_transform_topics": sorted(reference_found),
            "static_edge_count": 0,
            "dynamic_edge_count": 0,
        }
        return empty_graph, [], 0

    component_count = _graph_component_count(edge_pairs)
    cycle_count = _graph_cycle_count(edge_pairs)
    component_map = _component_assignments(edge_pairs)

    in_parents: dict[str, set[str]] = defaultdict(set)
    out_children: dict[str, set[str]] = defaultdict(set)
    all_frames: set[str] = set()
    for parent, child in edge_pairs:
        all_frames.add(parent)
        all_frames.add(child)
        in_parents[child].add(parent)
        out_children[parent].add(child)

    roots = sorted(frame_id for frame_id in all_frames if not in_parents[frame_id])
    nodes = [
        {
            "frame_id": frame_id,
            "is_root": not in_parents[frame_id],
            "component_id": component_map[frame_id],
            "in_degree": len(in_parents[frame_id]),
            "out_degree": len(out_children[frame_id]),
        }
        for frame_id in all_frames
    ]
    nodes.sort(key=lambda item: (item["component_id"], not item["is_root"], item["frame_id"]))

    # Detect multi-parent conflicts per child frame
    child_parent_spans: dict[str, list[tuple[str, int, int, str | None]]] = defaultdict(list)
    for (parent, child), group_rows in pair_rows.items():
        stamps = [int(row["timestamp_ns"]) for row in group_rows]
        primary_topic = sorted({str(row["topic"]) for row in group_rows if row.get("topic")})
        child_parent_spans[child].append(
            (parent, min(stamps), max(stamps), primary_topic[0] if primary_topic else None)
        )

    parent_conflicts: list[dict[str, Any]] = []
    conflict_children: set[str] = set()
    conflict_topics: dict[str, str | None] = {}
    for child in sorted(child_parent_spans):
        entries = child_parent_spans[child]
        if len(entries) <= 1:
            continue
        conflict_children.add(child)
        overlapping = False
        for i in range(len(entries)):
            _, lo_i, hi_i, _ = entries[i]
            for j in range(i + 1, len(entries)):
                _, lo_j, hi_j, _ = entries[j]
                if max(lo_i, lo_j) <= min(hi_i, hi_j):
                    overlapping = True
                    break
            if overlapping:
                break
        first_ns = min(lo for _, lo, _, _ in entries)
        last_ns = max(hi for _, _, hi, _ in entries)
        parents = sorted(parent for parent, _, _, _ in entries)
        topics_for_child = sorted({t for _, _, _, t in entries if t})
        conflict_topics[child] = topics_for_child[0] if topics_for_child else None
        parent_conflicts.append(
            {
                "child_frame": child,
                "parents": parents,
                "temporally_overlapping": overlapping,
                "first_s": (first_ns - origin_ns) / 1e9,
                "last_s": (last_ns - origin_ns) / 1e9,
            }
        )

    edges: list[dict[str, Any]] = []
    static_edge_count = 0
    dynamic_edge_count = 0
    all_tf_topics: set[str] = set()
    findings: list[dict[str, Any]] = []

    for parent, child, kind in sorted(edge_groups):
        group_rows = edge_groups[(parent, child, kind)]
        topics = sorted({str(row["topic"]) for row in group_rows if row.get("topic")})
        all_tf_topics.update(topics)
        message_types = sorted({msg_type for topic in topics for msg_type in topic_types[topic]})
        is_static = kind == "static"
        if is_static:
            static_edge_count += 1
        else:
            dynamic_edge_count += 1

        timestamps = sorted(int(row["timestamp_ns"]) for row in group_rows)
        sample_count = len(timestamps)
        rate_hz: float | None = None
        p95_gap_ms: float | None = None
        max_gap_ms: float | None = None
        header_skew_p95_ms: float | None = None
        coverage_gap_count = 0
        coverage_gaps: list[dict[str, Any]] = []

        if not is_static:
            if sample_count >= 2:
                span_ns = timestamps[-1] - timestamps[0]
                if span_ns > 0:
                    rate_hz = _finite_float((sample_count - 1) / (span_ns / 1e9))
                diffs_ns = [
                    b - a for a, b in zip(timestamps, timestamps[1:], strict=False) if b >= a
                ]
                diffs_ms = [diff / 1e6 for diff in diffs_ns]
                p95_gap_ms = _quantile(diffs_ms, 0.95)
                max_gap_ms = _finite_float(max(diffs_ms)) if diffs_ms else None
                positive_diffs = [diff for diff in diffs_ns if diff > 0]
                if positive_diffs:
                    median_gap_ns = _median(positive_diffs)
                    threshold_ns = max(500_000_000, int(3.0 * median_gap_ns))
                    raw_gaps = [
                        (a, b, b - a)
                        for a, b in zip(timestamps, timestamps[1:], strict=False)
                        if (b - a) > threshold_ns
                    ]
                    coverage_gap_count = len(raw_gaps)
                    raw_gaps.sort(key=lambda item: (-item[2], item[0]))
                    coverage_gaps = [
                        {
                            "start_s": (a - origin_ns) / 1e9,
                            "end_s": (b - origin_ns) / 1e9,
                            "gap_ms": diff / 1e6,
                        }
                        for a, b, diff in raw_gaps[:MAX_COVERAGE_GAPS_PER_EDGE]
                    ]

            skew_ms = [
                abs(int(row["timestamp_ns"]) - int(row["source_timestamp_ns"])) / 1e6
                for row in group_rows
                if row.get("source_timestamp_ns") is not None
                and int(row["source_timestamp_ns"]) > 0
            ]
            header_skew_p95_ms = _quantile(skew_ms, 0.95)

        edge_entry = {
            "parent_frame": parent,
            "child_frame": child,
            "kind": kind,
            "topics": topics,
            "message_types": message_types,
            "sample_count": sample_count,
            "rate_hz": rate_hz,
            "p95_gap_ms": p95_gap_ms,
            "max_gap_ms": max_gap_ms,
            "header_skew_p95_ms": header_skew_p95_ms,
            "coverage_gap_count": coverage_gap_count,
            "coverage_gaps": coverage_gaps,
            "has_parent_conflict": child in conflict_children,
        }
        edges.append(edge_entry)

        if coverage_gap_count > 0 and coverage_gaps:
            top_gap = coverage_gaps[0]
            findings.append(
                _finding(
                    rule_id="tf_coverage_gap",
                    category="tf",
                    severity="warn",
                    applicability="applicable",
                    evidence_status="observed",
                    topic=topics[0] if topics else None,
                    title=f"TF coverage gap on {parent} -> {child}",
                    detail=(
                        f"Dynamic TF edge {parent} -> {child} had {coverage_gap_count} coverage "
                        f"gap(s); largest recorded gap was {top_gap['gap_ms']:.1f} ms "
                        f"({top_gap['start_s']:.3f}s to {top_gap['end_s']:.3f}s)."
                    ),
                    observed_policy=(
                        f"max_gap_ms={max_gap_ms:.1f} ({coverage_gap_count} gaps)"
                        if max_gap_ms is not None
                        else f"{coverage_gap_count} gaps"
                    ),
                    expected_policy=(
                        "Continuous dynamic transform updates without multi-period gaps"
                    ),
                    limitations=(
                        "Gaps are measured in recorded bag receive time; recorder backpressure "
                        "cannot be distinguished from publisher pauses using bag timestamps alone."
                    ),
                    recommended_check=(
                        f"Inspect the publisher of {parent} -> {child} around "
                        f"{top_gap['start_s']:.3f}s–{top_gap['end_s']:.3f}s."
                    ),
                    start_s=top_gap["start_s"],
                    end_s=top_gap["end_s"],
                )
            )

    primary_tf_topic = sorted(all_tf_topics)[0] if all_tf_topics else None
    if component_count > 1:
        findings.append(
            _finding(
                rule_id="tf_disconnected_components",
                category="tf",
                severity="warn",
                applicability="applicable",
                evidence_status="observed",
                topic=primary_tf_topic,
                title="TF graph has disconnected frame components",
                detail=(
                    f"Observed {component_count} disconnected TF frame components across "
                    f"{len(edges)} transform edges (roots: {', '.join(roots[:6])}). "
                    "This can reflect missing static/dynamic transforms, multi-robot namespaces, "
                    "or publishers not captured in the recording."
                ),
                observed_policy=f"{component_count} connected components",
                expected_policy="1 connected TF tree per robot namespace",
                limitations=(
                    "Static transforms published before recording began or latched outside the "
                    "recording window may be absent from the bag."
                ),
                recommended_check=(
                    "Check robot_state_publisher, /tf_static recording coverage, and "
                    "multi-robot frame prefixes."
                ),
            )
        )

    if cycle_count > 0:
        findings.append(
            _finding(
                rule_id="tf_cycle",
                category="tf",
                severity="error",
                applicability="applicable",
                evidence_status="observed",
                topic=primary_tf_topic,
                title="Directed cycle detected in TF graph",
                detail=f"Observed {cycle_count} directed cycle(s) in the recorded TF frame graph.",
                observed_policy=f"{cycle_count} directed cycle(s)",
                expected_policy="Acyclic TF tree",
                limitations=(
                    "Cycles are detected over the aggregate set of recorded parent->child edges "
                    "across the recording duration."
                ),
                recommended_check=(
                    "Inspect TF broadcasters emitting inverted or cyclic parent/child frame pairs."
                ),
            )
        )

    for conflict in parent_conflicts:
        child = conflict["child_frame"]
        parents = conflict["parents"]
        first_s = conflict["first_s"]
        last_s = conflict["last_s"]
        if conflict["temporally_overlapping"]:
            findings.append(
                _finding(
                    rule_id="tf_parent_conflict",
                    category="tf",
                    severity="warn",
                    applicability="applicable",
                    evidence_status="observed",
                    topic=conflict_topics.get(child),
                    title=f"Overlapping multiple parents for TF frame '{child}'",
                    detail=(
                        f"Frame '{child}' was published under multiple parent frames "
                        f"({', '.join(parents)}) with overlapping recorded time spans "
                        f"({first_s:.3f}s to {last_s:.3f}s)."
                    ),
                    observed_policy=f"parents={', '.join(parents)} (overlapping)",
                    expected_policy="Single unique parent frame per child frame",
                    limitations=(
                        "Recorded TF messages do not identify publisher node names directly; "
                        "verify whether multiple broadcasters ran concurrently."
                    ),
                    recommended_check=(
                        f"Inspect TF broadcasters publishing child frame '{child}'."
                    ),
                    start_s=first_s,
                    end_s=last_s,
                )
            )
        else:
            findings.append(
                _finding(
                    rule_id="tf_parent_change",
                    category="tf",
                    severity="info",
                    applicability="applicable",
                    evidence_status="observed",
                    topic=conflict_topics.get(child),
                    title=f"Parent frame changed for TF frame '{child}'",
                    detail=(
                        f"Frame '{child}' changed parent frames ({', '.join(parents)}) across "
                        f"non-overlapping recorded time spans ({first_s:.3f}s to {last_s:.3f}s)."
                    ),
                    observed_policy=f"parents={', '.join(parents)} (non-overlapping)",
                    expected_policy="Consistent parent frame across a recording",
                    limitations=(
                        "Non-overlapping parent changes can be intentional (for example, "
                        "reparenting or handoff) and are reported for visibility."
                    ),
                    recommended_check=(
                        f"Confirm whether reparenting of '{child}' was expected during the run."
                    ),
                    start_s=first_s,
                    end_s=last_s,
                )
            )

    tf_graph = {
        "available": True,
        "nodes": nodes,
        "edges": edges,
        "roots": roots,
        "component_count": component_count,
        "cycle_count": cycle_count,
        "parent_conflicts": parent_conflicts,
        "reference_transform_topics": sorted(reference_found),
        "static_edge_count": static_edge_count,
        "dynamic_edge_count": dynamic_edge_count,
    }
    return tf_graph, findings, len(all_frames)


def _audit_qos(
    analysis_dir: Path,
    metadata: dict[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]], str]:
    connections_path = analysis_dir / "connections.parquet"
    topic_health_path = analysis_dir / "topic_health.parquet"

    health_by_topic: dict[str, dict[str, Any]] = {}
    if topic_health_path.is_file():
        health_frame = pl.read_parquet(topic_health_path)
        for row in health_frame.iter_rows(named=True):
            topic = str(row.get("topic") or "")
            if topic:
                health_by_topic[topic] = row

    connection_rows: list[dict[str, Any]] = []
    if connections_path.is_file():
        connection_rows = pl.read_parquet(connections_path).to_dicts()

    source_format = str(metadata.get("source_format") or "unknown").strip() or "unknown"
    for row in connection_rows:
        fmt = row.get("source_format")
        if fmt:
            source_format = str(fmt).strip() or "unknown"
            break
    if source_format == "unknown":
        summary_path = analysis_dir / "summary.json"
        if summary_path.is_file():
            try:
                summary_doc = json.loads(summary_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                summary_doc = None
            if isinstance(summary_doc, dict):
                summary_fmt = summary_doc.get("source_format")
                if isinstance(summary_fmt, str) and summary_fmt.strip():
                    source_format = summary_fmt.strip()

    by_topic: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in connection_rows:
        by_topic[str(row["topic"])].append(row)

    findings: list[dict[str, Any]] = []
    topic_entries: list[dict[str, Any]] = []
    any_parsed = False

    for topic in sorted(by_topic):
        rows = by_topic[topic]
        message_types = sorted({str(r["message_type"]) for r in rows if r.get("message_type")})
        statuses: set[str] = set()
        profile_by_key: dict[tuple[str, str, str, int, str], dict[str, Any]] = {}
        latching_values: list[bool] = []

        for row in rows:
            status = str(row.get("qos_parse_status") or "unknown")
            statuses.add(status)
            if row.get("latching") is not None:
                latching_values.append(bool(row["latching"]))
            if status == "unknown":
                continue
            raw_json = row.get("offered_qos_profiles_json")
            if raw_json:
                try:
                    decoded = json.loads(raw_json)
                except ValueError:
                    statuses.add("parse_error")
                    decoded = []
                if isinstance(decoded, list):
                    for item in decoded:
                        if isinstance(item, dict):
                            profile = {
                                "reliability": str(item.get("reliability", "UNKNOWN")),
                                "durability": str(item.get("durability", "UNKNOWN")),
                                "history": str(item.get("history", "UNKNOWN")),
                                "depth": item.get("depth")
                                if isinstance(item.get("depth"), int)
                                and not isinstance(item.get("depth"), bool)
                                else None,
                                "liveliness": str(item.get("liveliness", "UNKNOWN")),
                            }
                            if not _is_all_unknown_profile(profile):
                                profile_by_key[_profile_sort_key(profile)] = profile

        if len(statuses) == 1:
            topic_status = next(iter(statuses))
        elif len(statuses) > 1:
            topic_status = "mixed"
        else:
            topic_status = "unknown"

        profiles = [profile_by_key[key] for key in sorted(profile_by_key)]
        if topic_status in {"parsed", "mixed"} and profiles:
            any_parsed = True

        latching: bool | None
        if any(latching_values):
            latching = True
        elif latching_values:
            latching = False
        else:
            latching = None

        topic_warnings = 0
        if source_format != "rosbag1" and profiles:
            if _is_static_qos_topic(topic):
                volatile_profiles = [p for p in profiles if p["durability"] == "VOLATILE"]
                if volatile_profiles:
                    topic_warnings += 1
                    findings.append(
                        _finding(
                            rule_id="qos_volatile_static_topic",
                            category="qos",
                            severity="warn",
                            applicability="applicable",
                            evidence_status="observed",
                            topic=topic,
                            title=f"VOLATILE durability offered on static/latched topic {topic}",
                            detail=(
                                f"Recorded publisher QoS for {topic} offers VOLATILE durability. "
                                "Late-joining subscribers on static topics typically require "
                                "TRANSIENT_LOCAL durability to receive previously published state."
                            ),
                            observed_policy=_format_qos_profile(volatile_profiles[0]),
                            expected_policy="durability=TRANSIENT_LOCAL",
                            limitations=(
                                "Bag recordings store offered publisher QoS metadata only; "
                                "subscriber-side QoS policies are absent from recordings."
                            ),
                            recommended_check=(
                                f"Verify publishers and subscribers on {topic} use "
                                "TRANSIENT_LOCAL durability."
                            ),
                        )
                    )

            if len(profiles) > 1:
                topic_warnings += 1
                findings.append(
                    _finding(
                        rule_id="qos_mixed_profiles",
                        category="qos",
                        severity="warn",
                        applicability="applicable",
                        evidence_status="observed",
                        topic=topic,
                        title=f"Mixed offered QoS profiles on {topic}",
                        detail=(
                            f"Observed {len(profiles)} distinct offered QoS profiles across "
                            f"{len(rows)} recorded connection(s) on {topic}."
                        ),
                        observed_policy="; ".join(_format_qos_profile(p) for p in profiles[:4]),
                        expected_policy="Consistent offered QoS profile across publishers on topic",
                        limitations=(
                            "Bag recordings store offered publisher QoS metadata only; "
                            "subscriber-side QoS policies and DDS matching outcomes are not "
                            "recorded."
                        ),
                        recommended_check=(
                            f"Run 'ros2 topic info -v {topic}' on the live system to confirm "
                            "mixed publisher QoS profiles are intentional and compatible."
                        ),
                    )
                )

            health = health_by_topic.get(topic, {})
            observed_rate_hz = _finite_float(health.get("mean_rate_hz"))
            if observed_rate_hz is None:
                observed_rate_hz = _finite_float(health.get("observed_rate_hz"))
            gap_event_count = int(health.get("gap_event_count") or 0)
            shallow_reliable = [
                p
                for p in profiles
                if p["reliability"] == "RELIABLE"
                and p["history"] == "KEEP_LAST"
                and p["depth"] == 1
            ]
            if (
                shallow_reliable
                and gap_event_count > 0
                and _is_sensor_topic(topic, observed_rate_hz)
            ):
                topic_warnings += 1
                rate_str = (
                    f"{observed_rate_hz:.1f} Hz"
                    if isinstance(observed_rate_hz, (int, float))
                    and math.isfinite(observed_rate_hz)
                    else "sensor topic"
                )
                findings.append(
                    _finding(
                        rule_id="qos_reliable_shallow_sensor_gaps",
                        category="qos",
                        severity="warn",
                        applicability="applicable",
                        evidence_status="observed",
                        topic=topic,
                        title=f"RELIABLE KEEP_LAST(1) sensor topic {topic} with timing gaps",
                        detail=(
                            f"High-rate sensor topic {topic} ({rate_str}) offers RELIABLE + "
                            f"KEEP_LAST(depth=1) and exhibited {gap_event_count} recorded timing "
                            "gap event(s). Shallow reliable queues can drop or stall under load."
                        ),
                        observed_policy=_format_qos_profile(shallow_reliable[0]),
                        expected_policy=(
                            "BEST_EFFORT sensor QoS or deeper KEEP_LAST queue (depth >= 5) "
                            "when RELIABLE"
                        ),
                        limitations=(
                            "Bag recordings store offered publisher QoS and recorded receive "
                            "timestamps only; subscriber-side QoS, DDS transport retransmits, "
                            "and recorder backpressure are not directly observed."
                        ),
                        recommended_check=(
                            f"Review QoS depth/reliability on {topic} alongside recorder and "
                            f"subscriber load during the {gap_event_count} observed gap event(s)."
                        ),
                    )
                )

        topic_entries.append(
            {
                "topic": topic,
                "message_types": message_types,
                "connection_count": len(rows),
                "qos_parse_status": topic_status,
                "profiles": profiles,
                "latching": latching,
                "warning_count": topic_warnings,
            }
        )

    if source_format == "rosbag1":
        applicability = "not_applicable"
        summary_label = "ROS 1 · DDS QoS not applicable"
    elif source_format == "unknown" and not any_parsed:
        applicability = "unknown"
        summary_label = "Source format unknown · QoS metadata unavailable"
    elif not any_parsed:
        applicability = "unknown"
        summary_label = "ROS 2 · QoS metadata unavailable or unparsed"
    else:
        applicability = "applicable"
        if findings:
            summary_label = f"ROS 2 · {len(findings)} QoS diagnostic warning(s)"
        else:
            summary_label = "ROS 2 · Publisher QoS metadata recorded (no flagged rules)"

    qos_audit = {
        "applicability": applicability,
        "summary_label": summary_label,
        "topics": topic_entries,
    }
    return qos_audit, findings, source_format


def _audit_clock(
    analysis_dir: Path,
    metadata: dict[str, Any],
    origin_ns: int,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    clock_path = analysis_dir / "domain_records" / "clock.parquet"
    findings: list[dict[str, Any]] = []

    has_clock_topic = False
    clock_topic: str | None = None
    sample_count = 0
    epoch_count = 0
    backward_jump_count = 0
    rate_hz: float | None = None

    if clock_path.is_file():
        clock_frame = pl.read_parquet(clock_path)
        if clock_frame.height > 0:
            has_clock_topic = True
            ordered = clock_frame.sort("sequence")
            rows_by_topic: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for row in ordered.to_dicts():
                topic = str(row.get("topic") or "/clock")
                rows_by_topic[topic].append(row)

            clock_topic = min(
                rows_by_topic.keys(),
                key=lambda topic: (-len(rows_by_topic[topic]), topic),
            )

            per_topic_stats: dict[str, dict[str, Any]] = {}
            for topic in sorted(rows_by_topic):
                topic_rows = rows_by_topic[topic]
                t_sample_count = len(topic_rows)
                t_timestamps = [int(row["timestamp_ns"]) for row in topic_rows]
                t_rate_hz: float | None = None
                if t_sample_count >= 2:
                    span_ns = max(t_timestamps) - min(t_timestamps)
                    if span_ns > 0:
                        t_rate_hz = _finite_float((t_sample_count - 1) / (span_ns / 1e9))

                t_backward_jumps = 0
                t_first_jump_bounds: tuple[int, int] | None = None
                t_epochs: set[int] = set()
                prev_pair: tuple[int, int] | None = None
                for row in topic_rows:
                    c_ns = int(row["clock_ns"])
                    t_ns = int(row["timestamp_ns"])
                    t_epochs.add(int(row["clock_epoch"]))
                    if prev_pair is not None:
                        prev_clock_ns, prev_t_ns = prev_pair
                        if c_ns < prev_clock_ns:
                            t_backward_jumps += 1
                            if t_first_jump_bounds is None:
                                t_first_jump_bounds = (min(prev_t_ns, t_ns), max(prev_t_ns, t_ns))
                    prev_pair = (c_ns, t_ns)
                t_epoch_count = max(len(t_epochs), t_backward_jumps + 1)
                per_topic_stats[topic] = {
                    "sample_count": t_sample_count,
                    "epoch_count": t_epoch_count,
                    "backward_jump_count": t_backward_jumps,
                    "rate_hz": t_rate_hz,
                    "first_jump_bounds": t_first_jump_bounds,
                }

            primary = per_topic_stats[clock_topic]
            sample_count = primary["sample_count"]
            epoch_count = primary["epoch_count"]
            backward_jump_count = primary["backward_jump_count"]
            rate_hz = primary["rate_hz"]

            for topic, stats in per_topic_stats.items():
                t_jumps = stats["backward_jump_count"]
                if t_jumps > 0:
                    t_epochs_count = stats["epoch_count"]
                    bounds = stats["first_jump_bounds"]
                    start_s = (bounds[0] - origin_ns) / 1e9 if bounds else None
                    end_s = (bounds[1] - origin_ns) / 1e9 if bounds else None
                    findings.append(
                        _finding(
                            rule_id="clock_backward_jump",
                            category="clock",
                            severity="warn",
                            applicability="applicable",
                            evidence_status="observed",
                            topic=topic,
                            title=f"Clock moved backward on {topic}",
                            detail=(
                                f"Observed {t_jumps} backward jump(s) across {t_epochs_count} "
                                f"clock epoch(s) on {topic}. Backward jumps can reflect "
                                "legitimate simulator resets or replay loops, or clock "
                                "synchronization issues."
                            ),
                            observed_policy=(
                                f"{t_jumps} backward jump(s) ({t_epochs_count} epochs)"
                            ),
                            expected_policy=(
                                "Monotonically non-decreasing /clock within a single run"
                            ),
                            limitations=(
                                "Recorded /clock messages alone cannot distinguish an intentional "
                                "simulation reset from an unintended clock rewind."
                            ),
                            recommended_check=(
                                "Confirm whether simulation resets occurred during recording and "
                                "ensure downstream nodes handle /clock resets cleanly."
                            ),
                            start_s=start_s,
                            end_s=end_s,
                        )
                    )

    header_totals: dict[str, list[int]] = {}
    for entry in metadata.get("header_profile", []):
        topic = entry.get("topic")
        if not topic:
            continue
        records = int(entry.get("records") or 0)
        zero = int(entry.get("zero") or 0)
        missing = int(entry.get("missing") or 0)
        non_zero = max(0, records - zero - missing)
        acc = header_totals.setdefault(str(topic), [0, 0])
        acc[0] += zero
        acc[1] += non_zero

    mixed_header_stamp_topics = sorted(
        topic for topic, (zero, non_zero) in header_totals.items() if zero > 0 and non_zero > 0
    )
    for topic in mixed_header_stamp_topics:
        zero_count, non_zero_count = header_totals[topic]
        findings.append(
            _finding(
                rule_id="clock_mixed_header_stamps",
                category="clock",
                severity="warn",
                applicability="applicable",
                evidence_status="observed",
                topic=topic,
                title=f"Mixed zero and non-zero header stamps on {topic}",
                detail=(
                    f"Topic {topic} contained both zero ({zero_count}) and non-zero "
                    f"({non_zero_count}) message header stamps."
                ),
                observed_policy=f"zero={zero_count}, non_zero={non_zero_count}",
                expected_policy="Consistent non-zero header.stamp populated across messages",
                limitations="Header stamp inspection covers decoded domain topics only.",
                recommended_check=(
                    f"Check publisher time-source initialization and use_sim_time on {topic}."
                ),
            )
        )

    clock_audit = {
        "has_clock_topic": has_clock_topic,
        "clock_topic": clock_topic,
        "sample_count": sample_count,
        "epoch_count": epoch_count,
        "backward_jump_count": backward_jump_count,
        "rate_hz": rate_hz,
        "mixed_header_stamp_topics": mixed_header_stamp_topics,
    }
    return clock_audit, findings


def run_tf_qos_audit(
    analysis_dir: Path,
    metadata: dict[str, Any],
    *,
    reference_topics: Sequence[str] = (),
) -> dict[str, Any]:
    """Run TF tree, ROS 2 QoS, and /clock audits on a prepared bag analysis directory."""
    origin_raw = metadata.get("origin_ns")
    if origin_raw is not None:
        origin_ns = int(origin_raw)
    else:
        origin_ns = 0
        index_path = analysis_dir / "message_index.parquet"
        if index_path.is_file():
            min_ts = pl.read_parquet(index_path, columns=["timestamp_ns"])["timestamp_ns"].min()
            if min_ts is not None:
                origin_ns = int(min_ts)

    topic_types = _topic_message_types(analysis_dir)
    tf_graph, tf_findings, tf_frame_count = _audit_tf_graph(
        analysis_dir, origin_ns, reference_topics, topic_types
    )
    qos_audit, qos_findings, source_format = _audit_qos(analysis_dir, metadata)
    clock_audit, clock_findings = _audit_clock(analysis_dir, metadata, origin_ns)

    findings = [*tf_findings, *qos_findings, *clock_findings]
    tf_warning_count = sum(1 for f in tf_findings if f["severity"] in {"warn", "error"})
    qos_warning_count = sum(1 for f in qos_findings if f["severity"] in {"warn", "error"})
    clock_warning_count = sum(1 for f in clock_findings if f["severity"] in {"warn", "error"})

    bag_id = metadata.get("bag_id")
    if not bag_id:
        manifest_path = analysis_dir / "topic_manifest.parquet"
        if manifest_path.is_file():
            manifest = pl.read_parquet(manifest_path, columns=["bag_id"])
            if manifest.height > 0:
                bag_id = manifest["bag_id"][0]
    bag_id_str = str(bag_id or analysis_dir.name or "unknown")

    return {
        "schema_version": 1,
        "audit_schema_version": AUDIT_SCHEMA_VERSION,
        "dataset_id": str(metadata.get("dataset_id") or "unknown"),
        "analysis_id": str(metadata.get("analysis_id") or "unknown"),
        "bag_id": bag_id_str,
        "source_format": source_format or "unknown",
        "tf_graph": tf_graph,
        "qos_audit": qos_audit,
        "clock_audit": clock_audit,
        "findings": findings,
        "summary": {
            "tf_frame_count": tf_frame_count,
            "tf_edge_count": len(tf_graph["edges"]),
            "tf_component_count": tf_graph["component_count"],
            "tf_warning_count": tf_warning_count,
            "qos_warning_count": qos_warning_count,
            "clock_warning_count": clock_warning_count,
            "total_warning_count": tf_warning_count + qos_warning_count + clock_warning_count,
        },
    }


__all__ = [
    "AUDIT_SCHEMA_VERSION",
    "parse_qos_profiles",
    "run_tf_qos_audit",
]
