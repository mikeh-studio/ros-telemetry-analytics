"""Run-to-run ROS bag telemetry regression diff."""

from __future__ import annotations

import html
import json
import math
import os
import re
import tempfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import polars as pl

from ros_telemetry_analytics.config import PACKAGED_CONFIG_PATH, load_pipeline_config
from ros_telemetry_analytics.discovery import BAG_SUFFIXES, discover_bags
from ros_telemetry_analytics.pipeline import run_pipeline

REQUIRED_ANALYZED_ARTIFACTS = (
    "summary.json",
    "topic_health.parquet",
    "domain_metrics.parquet",
    "anomaly_events.parquet",
)
COMPARISON_VERSION = 1
_STATUS_RANK = {"ok": 0, "warn": 1, "error": 2}
_SEVERITY_RANK = {"info": 0, "warn": 1, "error": 2}
_FAMILY_DOMAIN_MAP = {
    "image_content": "image",
    "recorded_gap": "timing",
    "reference_gap": "timing",
    "motion_disagreement": "command",
    "tf_qos": "tf_qos",
}
_INCIDENT_CHANGE_ORDER = {
    "new": 0,
    "increased": 1,
    "resolved": 2,
    "decreased": 3,
    "unchanged": 4,
}


@dataclass(frozen=True)
class _RecordingArtifacts:
    path: Path
    input_kind: str
    summary: dict[str, Any]
    topic_health: list[dict[str, Any]]
    domain_metrics: list[dict[str, Any]]
    anomaly_events: list[dict[str, Any]]


@dataclass(frozen=True)
class _CoreComparison:
    thresholds: dict[str, float]
    missing_in_candidate: list[str]
    missing_topic_details: list[dict[str, Any]]
    added_in_candidate: list[str]
    added_topic_details: list[dict[str, Any]]
    matched_topics: list[dict[str, Any]]
    regressed_topic_count: int
    total_unique_topics: int
    baseline_anomaly_total: int
    candidate_anomaly_total: int
    anomaly_deltas: list[dict[str, Any]]
    new_anomalies: list[dict[str, Any]]
    resolved_anomalies: list[dict[str, Any]]
    domain_metric_diffs: list[dict[str, Any]]
    degraded_metric_count: int
    reasons: list[str]
    has_regression: bool


def _finite_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _validate_threshold(value: float, name: str, *, allow_zero: bool) -> float:
    number = _finite_float(value)
    if number is None or (number < 0.0 if allow_zero else number <= 0.0):
        bound = ">= 0" if allow_zero else "> 0"
        raise ValueError(f"{name} must be a finite number {bound}")
    return number


def _status_degraded(baseline_status: str | None, candidate_status: str | None) -> bool:
    if baseline_status not in _STATUS_RANK or candidate_status not in _STATUS_RANK:
        return False
    return _STATUS_RANK[candidate_status] > _STATUS_RANK[baseline_status]


def _write_atomic_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}-",
            delete=False,
        ) as temp_file:
            temp_path = Path(temp_file.name)
            temp_file.write(content)
        os.replace(temp_path, path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def _read_parquet_rows(path: Path, required_columns: set[str], label: str) -> list[dict[str, Any]]:
    try:
        frame = pl.read_parquet(path)
    except Exception as exc:
        raise ValueError(f"Could not read {label}") from exc
    missing = required_columns.difference(frame.columns)
    if missing:
        raise ValueError(f"{label} is missing required columns: {sorted(missing)}")
    return frame.to_dicts()


def _load_analyzed_directory(directory: Path, role: str, input_kind: str) -> _RecordingArtifacts:
    missing = [name for name in REQUIRED_ANALYZED_ARTIFACTS if not (directory / name).is_file()]
    if missing:
        raise ValueError(
            f"{role} analyzed directory is missing required artifact(s): {', '.join(missing)}"
        )
    try:
        summary = json.loads((directory / "summary.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"{role} summary.json is unreadable or invalid JSON") from exc
    if not isinstance(summary, dict):
        raise ValueError(f"{role} summary.json must be a JSON object")
    pipeline_status = summary.get("pipeline_status")
    if pipeline_status != "success":
        raise ValueError(
            f"{role} summary.json reports non-success pipeline_status: {pipeline_status!r}"
        )

    bag_id = summary.get("bag_id")
    if not isinstance(bag_id, str) or not bag_id.strip():
        raise ValueError(f"{role} summary.json is missing a valid bag_id")

    topic_health = _read_parquet_rows(
        directory / "topic_health.parquet",
        {"topic", "message_count", "mean_rate_hz", "max_inter_message_gap_s", "status"},
        f"{role} topic_health.parquet",
    )
    domain_frame_path = directory / "domain_metrics.parquet"
    try:
        domain_frame = pl.read_parquet(domain_frame_path)
    except Exception as exc:
        raise ValueError(f"Could not read {role} domain_metrics.parquet") from exc
    metric_col = (
        "metric"
        if "metric" in domain_frame.columns
        else ("metric_name" if "metric_name" in domain_frame.columns else None)
    )
    required_domain = {"domain", "topic", "value", "status"}
    missing_domain = required_domain.difference(domain_frame.columns)
    if metric_col is None:
        missing_domain.add("metric")
    if missing_domain:
        raise ValueError(
            f"{role} domain_metrics.parquet is missing required columns: {sorted(missing_domain)}"
        )
    domain_metrics = domain_frame.to_dicts()

    anomaly_events = _read_parquet_rows(
        directory / "anomaly_events.parquet",
        {"topic", "event_type", "severity"},
        f"{role} anomaly_events.parquet",
    )

    for name, rows in (
        ("topic_health", topic_health),
        ("domain_metrics", domain_metrics),
        ("anomaly_events", anomaly_events),
    ):
        if any(row.get("bag_id") != bag_id for row in rows):
            raise ValueError(f"{role} {name}.parquet has inconsistent bag_id values")

    def check_count(field: str, expected: Any, actual: int) -> None:
        if isinstance(expected, bool) or not isinstance(expected, int) or expected < 0:
            raise ValueError(f"{role} summary.json has invalid {field}: {expected!r}")
        if expected != actual:
            raise ValueError(
                f"{role} summary.json {field} ({expected}) does not match artifact count ({actual})"
            )

    topic_counts: dict[str, int] = {}
    for row in topic_health:
        topic = row["topic"]
        if not isinstance(topic, str) or not topic or topic in topic_counts:
            raise ValueError(
                f"{role} topic_health.parquet has invalid or duplicate topic {topic!r}"
            )
        count = row["message_count"]
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ValueError(f"{role} invalid message_count for topic {topic!r}: {count!r}")
        topic_counts[topic] = count

    check_count("message_count", summary.get("message_count"), sum(topic_counts.values()))
    # A topic can have multiple message types. The scanner counts each pair
    # while topic_health aggregates all types with the same topic name.
    topic_count = len(topic_counts)
    manifest_path = directory / "topic_manifest.parquet"
    if summary.get("topic_count") != topic_count and manifest_path.is_file():
        manifest = _read_parquet_rows(
            manifest_path,
            {"bag_id", "topic", "message_type", "message_count"},
            f"{role} topic_manifest.parquet",
        )
        totals: Counter[str] = Counter()
        for row in manifest:
            if row["bag_id"] != bag_id:
                raise ValueError(f"{role} topic_manifest.parquet has inconsistent bag_id values")
            totals[row["topic"]] += row["message_count"]
        if dict(totals) != topic_counts:
            raise ValueError(f"{role} topic_manifest.parquet disagrees with topic health")
        topic_count = len(manifest)
    check_count("topic_count", summary.get("topic_count"), topic_count)

    domain = summary.get("domain_analysis")
    if isinstance(domain, dict):
        for field, table in (("metric_count", domain_metrics), ("event_count", anomaly_events)):
            if field in domain:
                check_count(field, domain[field], len(table))
    return _RecordingArtifacts(
        path=directory.resolve(),
        input_kind=input_kind,
        summary=summary,
        topic_health=topic_health,
        domain_metrics=domain_metrics,
        anomaly_events=anomaly_events,
    )


def _is_analyzed_candidate(path: Path) -> bool:
    if not path.is_dir() or (path / "metadata.yaml").exists():
        return False
    return any((path / name).exists() for name in REQUIRED_ANALYZED_ARTIFACTS)


def _load_recording(path: Path, role: str, config_path: Path | None) -> _RecordingArtifacts:
    resolved = path.expanduser()
    if not resolved.exists():
        raise ValueError(f"{role} path does not exist: {path}")
    resolved = resolved.resolve()

    if resolved.is_dir() and _is_analyzed_candidate(resolved):
        return _load_analyzed_directory(resolved, role, input_kind="analyzed_dir")

    if resolved.is_file() and resolved.suffix.lower() not in BAG_SUFFIXES:
        raise ValueError(f"{role} file is not a supported ROS recording: {path}")

    sources = discover_bags([resolved])
    if len(sources) != 1:
        raise ValueError(
            f"{role} path must resolve to exactly 1 ROS recording, found {len(sources)}: {path}"
        )
    source = sources[0]

    selected_config = config_path if config_path is not None else PACKAGED_CONFIG_PATH
    with tempfile.TemporaryDirectory(prefix=f"ros-telemetry-diff-{role}-") as temp_dir:
        pipeline_config = load_pipeline_config(
            selected_config,
            input_roots=[source.path],
            output_root=Path(temp_dir) / "output",
        )
        manifest = run_pipeline(pipeline_config, force=True, fail_fast=True)
        if manifest["failed_count"] or len(manifest["results"]) != 1:
            raise ValueError(f"Failed to analyze {role} recording {path}: {manifest['results']}")
        output_path = manifest["results"][0].get("output_path")
        if not output_path:
            raise ValueError(f"Analysis of {role} recording {path} produced no output directory")
        artifacts = _load_analyzed_directory(Path(output_path), role, input_kind="raw_recording")
        return _RecordingArtifacts(
            path=resolved,
            input_kind=artifacts.input_kind,
            summary=artifacts.summary,
            topic_health=artifacts.topic_health,
            domain_metrics=artifacts.domain_metrics,
            anomaly_events=artifacts.anomaly_events,
        )


def _recording_summary_block(artifacts: _RecordingArtifacts) -> dict[str, Any]:
    summary = artifacts.summary
    domain_analysis = summary.get("domain_analysis")
    domain_status = (
        domain_analysis.get("status")
        if isinstance(domain_analysis, dict) and isinstance(domain_analysis.get("status"), str)
        else None
    )
    bag_id = summary.get("bag_id")
    source_path = summary.get("source_path")
    health_status = summary.get("health_status")
    return {
        "path": str(artifacts.path),
        "input_kind": artifacts.input_kind,
        "bag_id": str(bag_id) if bag_id is not None else None,
        "source_path": str(source_path) if source_path is not None else None,
        "message_count": int(summary.get("message_count", 0) or 0),
        "topic_count": int(summary.get("topic_count", len(artifacts.topic_health)) or 0),
        "health_status": str(health_status) if isinstance(health_status, str) else None,
        "domain_status": domain_status,
    }


def _compare_artifacts_core(
    baseline_artifacts: _RecordingArtifacts,
    candidate_artifacts: _RecordingArtifacts,
    *,
    rate_drop_ratio_warn: float = 0.2,
    gap_increase_ratio_warn: float = 1.5,
    min_gap_increase_ms: float = 25.0,
) -> _CoreComparison:
    rate_drop_ratio_warn = _validate_threshold(
        rate_drop_ratio_warn, "rate_drop_ratio_warn", allow_zero=True
    )
    gap_increase_ratio_warn = _validate_threshold(
        gap_increase_ratio_warn, "gap_increase_ratio_warn", allow_zero=False
    )
    min_gap_increase_ms = _validate_threshold(
        min_gap_increase_ms, "min_gap_increase_ms", allow_zero=True
    )

    reasons: list[str] = []

    # 1. Compare topic health
    baseline_topics = {str(row["topic"]): row for row in baseline_artifacts.topic_health}
    candidate_topics = {str(row["topic"]): row for row in candidate_artifacts.topic_health}

    missing_in_candidate = sorted(
        topic
        for topic, row in baseline_topics.items()
        if int(row.get("message_count") or 0) > 0
        and (
            topic not in candidate_topics
            or int(candidate_topics[topic].get("message_count") or 0) == 0
        )
    )
    missing_set = set(missing_in_candidate)
    missing_topic_details: list[dict[str, Any]] = []
    for topic in missing_in_candidate:
        reasons.append(f"Topic {topic} is missing or has 0 messages in candidate")
        b_row = baseline_topics[topic]
        c_count = (
            int(candidate_topics[topic].get("message_count") or 0)
            if topic in candidate_topics
            else 0
        )
        missing_topic_details.append(
            {
                "topic": topic,
                "baseline_rate_hz": _finite_float(b_row.get("mean_rate_hz")),
                "baseline_message_count": int(b_row.get("message_count") or 0),
                "baseline_status": (
                    str(b_row.get("status")) if b_row.get("status") is not None else None
                ),
                "candidate_message_count": c_count,
            }
        )

    added_in_candidate = sorted(topic for topic in candidate_topics if topic not in baseline_topics)
    added_topic_details: list[dict[str, Any]] = []
    for topic in added_in_candidate:
        c_row = candidate_topics[topic]
        added_topic_details.append(
            {
                "topic": topic,
                "candidate_rate_hz": _finite_float(c_row.get("mean_rate_hz")),
                "candidate_message_count": int(c_row.get("message_count") or 0),
                "candidate_status": (
                    str(c_row.get("status")) if c_row.get("status") is not None else None
                ),
            }
        )

    matched_topics: list[dict[str, Any]] = []
    for topic in sorted(set(baseline_topics).intersection(candidate_topics) - missing_set):
        b_row = baseline_topics[topic]
        c_row = candidate_topics[topic]

        b_rate = _finite_float(b_row.get("mean_rate_hz"))
        c_rate = _finite_float(c_row.get("mean_rate_hz"))
        rate_delta_ratio = (
            _finite_float((c_rate - b_rate) / b_rate)
            if b_rate is not None and b_rate > 0.0 and c_rate is not None
            else None
        )

        b_gap_s = _finite_float(b_row.get("max_inter_message_gap_s"))
        c_gap_s = _finite_float(c_row.get("max_inter_message_gap_s"))
        b_gap_ms = _finite_float(b_gap_s * 1000.0) if b_gap_s is not None else None
        c_gap_ms = _finite_float(c_gap_s * 1000.0) if c_gap_s is not None else None
        gap_ratio = (
            _finite_float(c_gap_ms / b_gap_ms)
            if b_gap_ms is not None and b_gap_ms > 0.0 and c_gap_ms is not None
            else None
        )

        b_status = str(b_row.get("status")) if b_row.get("status") is not None else None
        c_status = str(c_row.get("status")) if c_row.get("status") is not None else None

        topic_reasons: list[str] = []
        if _status_degraded(b_status, c_status):
            topic_reasons.append(f"status degraded ({b_status} -> {c_status})")

        if b_rate is not None and b_rate > 0.0:
            if c_rate is None:
                candidate_count = int(c_row.get("message_count") or 0)
                topic_reasons.append(
                    f"rate became unmeasurable ({b_rate:.2f} Hz -> unavailable; "
                    f"candidate message_count={candidate_count})"
                )
            else:
                drop_ratio = (b_rate - c_rate) / b_rate
                if drop_ratio > rate_drop_ratio_warn:
                    topic_reasons.append(
                        f"rate dropped {drop_ratio * 100:.1f}% ({b_rate:.2f} -> {c_rate:.2f} Hz)"
                    )

        if (
            b_gap_ms is not None
            and c_gap_ms is not None
            and c_gap_ms > b_gap_ms * gap_increase_ratio_warn
            and (c_gap_ms - b_gap_ms) >= min_gap_increase_ms
        ):
            ratio_suffix = f" ({gap_ratio:.2f}x)" if gap_ratio is not None else ""
            topic_reasons.append(
                f"max gap increased {b_gap_ms:.1f} -> {c_gap_ms:.1f} ms{ratio_suffix}"
            )

        regressed = bool(topic_reasons)
        for detail in topic_reasons:
            reasons.append(f"Topic {topic}: {detail}")

        matched_topics.append(
            {
                "topic": topic,
                "baseline_rate_hz": b_rate,
                "candidate_rate_hz": c_rate,
                "rate_delta_ratio": rate_delta_ratio,
                "baseline_max_gap_ms": b_gap_ms,
                "candidate_max_gap_ms": c_gap_ms,
                "gap_ratio": gap_ratio,
                "baseline_status": b_status,
                "candidate_status": c_status,
                "regressed": regressed,
                "reasons": topic_reasons,
            }
        )

    # 2. Compare anomaly events grouped by (topic, event_type, severity)
    baseline_anomalies: Counter[tuple[str, str, str]] = Counter(
        (str(row["topic"]), str(row["event_type"]), str(row["severity"]))
        for row in baseline_artifacts.anomaly_events
    )
    candidate_anomalies: Counter[tuple[str, str, str]] = Counter(
        (str(row["topic"]), str(row["event_type"]), str(row["severity"]))
        for row in candidate_artifacts.anomaly_events
    )

    anomaly_deltas: list[dict[str, Any]] = []
    new_anomalies: list[dict[str, Any]] = []
    resolved_anomalies: list[dict[str, Any]] = []
    for key in sorted(set(baseline_anomalies) | set(candidate_anomalies)):
        topic, event_type, severity = key
        b_count = baseline_anomalies.get(key, 0)
        c_count = candidate_anomalies.get(key, 0)
        delta = c_count - b_count
        if delta == 0:
            continue
        entry = {
            "topic": topic,
            "event_type": event_type,
            "severity": severity,
            "baseline_count": b_count,
            "candidate_count": c_count,
            "delta": delta,
        }
        anomaly_deltas.append(entry)
        if delta > 0:
            new_anomalies.append(entry)
            reasons.append(
                f"Anomaly {event_type} ({severity}) on {topic} "
                f"increased from {b_count} to {c_count}"
            )
        else:
            resolved_anomalies.append(entry)

    baseline_anomaly_total = sum(baseline_anomalies.values())
    candidate_anomaly_total = sum(candidate_anomalies.values())

    # 3. Compare matched domain metrics by (domain, topic, metric_name)
    def _metric_map(rows: list[dict[str, Any]]) -> dict[tuple[str, str, str], dict[str, Any]]:
        mapped: dict[tuple[str, str, str], dict[str, Any]] = {}
        for row in rows:
            metric_name = row.get("metric")
            if metric_name is None:
                metric_name = row.get("metric_name")
            key = (str(row["domain"]), str(row["topic"]), str(metric_name))
            mapped[key] = row
        return mapped

    b_metrics = _metric_map(baseline_artifacts.domain_metrics)
    c_metrics = _metric_map(candidate_artifacts.domain_metrics)

    domain_metric_diffs: list[dict[str, Any]] = []
    for key in sorted(set(b_metrics).intersection(c_metrics)):
        domain, topic, metric_name = key
        b_row = b_metrics[key]
        c_row = c_metrics[key]
        b_val = _finite_float(b_row.get("value"))
        c_val = _finite_float(c_row.get("value"))
        delta = _finite_float(c_val - b_val) if b_val is not None and c_val is not None else None
        b_status = str(b_row.get("status")) if b_row.get("status") is not None else None
        c_status = str(c_row.get("status")) if c_row.get("status") is not None else None
        degraded = _status_degraded(b_status, c_status)
        if degraded:
            reasons.append(
                f"Domain metric {domain}.{metric_name} on {topic} degraded "
                f"({b_status} -> {c_status})"
            )
        unit = c_row.get("unit") if c_row.get("unit") is not None else b_row.get("unit")
        domain_metric_diffs.append(
            {
                "domain": domain,
                "topic": topic,
                "metric_name": metric_name,
                "unit": str(unit) if unit is not None else None,
                "baseline_value": b_val,
                "candidate_value": c_val,
                "delta": delta,
                "baseline_status": b_status,
                "candidate_status": c_status,
                "status_degraded": degraded,
            }
        )

    regressed_topic_count = sum(1 for item in matched_topics if item["regressed"])
    degraded_metric_count = sum(1 for item in domain_metric_diffs if item["status_degraded"])
    has_regression = bool(
        missing_in_candidate or regressed_topic_count or new_anomalies or degraded_metric_count
    )

    return _CoreComparison(
        thresholds={
            "rate_drop_ratio_warn": rate_drop_ratio_warn,
            "gap_increase_ratio_warn": gap_increase_ratio_warn,
            "min_gap_increase_ms": min_gap_increase_ms,
        },
        missing_in_candidate=missing_in_candidate,
        missing_topic_details=missing_topic_details,
        added_in_candidate=added_in_candidate,
        added_topic_details=added_topic_details,
        matched_topics=matched_topics,
        regressed_topic_count=regressed_topic_count,
        total_unique_topics=len(set(baseline_topics) | set(candidate_topics)),
        baseline_anomaly_total=baseline_anomaly_total,
        candidate_anomaly_total=candidate_anomaly_total,
        anomaly_deltas=anomaly_deltas,
        new_anomalies=new_anomalies,
        resolved_anomalies=resolved_anomalies,
        domain_metric_diffs=domain_metric_diffs,
        degraded_metric_count=degraded_metric_count,
        reasons=reasons,
        has_regression=has_regression,
    )


def compare_recordings(
    baseline: Path,
    candidate: Path,
    *,
    config_path: Path | None = None,
    output_dir: Path | None = None,
    rate_drop_ratio_warn: float = 0.2,
    gap_increase_ratio_warn: float = 1.5,
    min_gap_increase_ms: float = 25.0,
) -> dict[str, Any]:
    """Compare baseline and candidate ROS recordings or analyzed bag directories."""
    rate_drop_ratio_warn = _validate_threshold(
        rate_drop_ratio_warn, "rate_drop_ratio_warn", allow_zero=True
    )
    gap_increase_ratio_warn = _validate_threshold(
        gap_increase_ratio_warn, "gap_increase_ratio_warn", allow_zero=False
    )
    min_gap_increase_ms = _validate_threshold(
        min_gap_increase_ms, "min_gap_increase_ms", allow_zero=True
    )

    baseline_artifacts = _load_recording(Path(baseline), "baseline", config_path)
    candidate_artifacts = _load_recording(Path(candidate), "candidate", config_path)

    core = _compare_artifacts_core(
        baseline_artifacts,
        candidate_artifacts,
        rate_drop_ratio_warn=rate_drop_ratio_warn,
        gap_increase_ratio_warn=gap_increase_ratio_warn,
        min_gap_increase_ms=min_gap_increase_ms,
    )
    status = "REGRESSION" if core.has_regression else "PASS"

    diff: dict[str, Any] = {
        "schema_version": 1,
        "status": status,
        "reasons": core.reasons,
        "baseline": _recording_summary_block(baseline_artifacts),
        "candidate": _recording_summary_block(candidate_artifacts),
        "thresholds": core.thresholds,
        "counts": {
            "missing_topics": len(core.missing_in_candidate),
            "added_topics": len(core.added_in_candidate),
            "matched_topics": len(core.matched_topics),
            "regressed_topics": core.regressed_topic_count,
            "baseline_anomalies": core.baseline_anomaly_total,
            "candidate_anomalies": core.candidate_anomaly_total,
            "new_anomaly_groups": len(core.new_anomalies),
            "resolved_anomaly_groups": len(core.resolved_anomalies),
            "matched_domain_metrics": len(core.domain_metric_diffs),
            "degraded_domain_metrics": core.degraded_metric_count,
        },
        "topics": {
            "missing_in_candidate": core.missing_in_candidate,
            "added_in_candidate": core.added_in_candidate,
            "matched": core.matched_topics,
        },
        "anomalies": {
            "baseline_total": core.baseline_anomaly_total,
            "candidate_total": core.candidate_anomaly_total,
            "net_delta": core.candidate_anomaly_total - core.baseline_anomaly_total,
            "new_anomalies": core.new_anomalies,
            "resolved_anomalies": core.resolved_anomalies,
        },
        "domain_metrics": core.domain_metric_diffs,
    }

    if output_dir is not None:
        out = Path(output_dir).expanduser()
        out.mkdir(parents=True, exist_ok=True)
        serialized = json.dumps(diff, indent=2, sort_keys=True, allow_nan=False) + "\n"
        _write_atomic_text(out / "diff.json", serialized)
        _write_atomic_text(out / "diff_report.md", render_diff_markdown(diff))

    return diff


def _load_bundle_analysis_artifacts(
    bundle_dir: Path, meta: dict[str, Any], role: str
) -> _RecordingArtifacts:
    analysis_rel = meta.get("analysis_path")
    if not isinstance(analysis_rel, str) or not analysis_rel.strip():
        raise ValueError(f"{role} metadata is missing analysis_path")
    rel_path = Path(analysis_rel)
    if rel_path.is_absolute():
        raise ValueError(f"{role} analysis_path must be relative")
    bundle_root = Path(bundle_dir).resolve()
    analysis_dir = (bundle_root / rel_path).resolve()
    if not analysis_dir.is_relative_to(bundle_root) or analysis_dir == bundle_root:
        raise ValueError(f"{role} analysis_path escapes bundle directory")
    return _load_analyzed_directory(analysis_dir, role, input_kind="analyzed_dir")


def _load_bundle_incidents(
    bundle_dir: Path, provided: dict[str, Any] | None, role: str
) -> list[dict[str, Any]]:
    if provided is not None:
        if not isinstance(provided, dict):
            raise ValueError(f"{role} incidents payload must be a JSON object")
        incidents = provided.get("incidents", [])
        if not isinstance(incidents, list):
            raise ValueError(f"{role} incidents payload must contain an incidents list")
        return [item for item in incidents if isinstance(item, dict)]

    incidents_path = Path(bundle_dir).resolve() / "incidents.json"
    if not incidents_path.is_file():
        return []
    try:
        document = json.loads(incidents_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"{role} incidents.json is unreadable or invalid JSON") from exc
    if not isinstance(document, dict) or not isinstance(document.get("incidents", []), list):
        raise ValueError(f"{role} incidents.json must contain an incidents list")
    return [item for item in document.get("incidents", []) if isinstance(item, dict)]


def _load_bundle_event_lookup(bundle_dir: Path) -> dict[str, dict[str, Any]]:
    events_path = Path(bundle_dir).resolve() / "events.parquet"
    if not events_path.is_file():
        return {}
    try:
        frame = pl.read_parquet(events_path)
    except Exception:
        return {}
    if frame.height == 0 or "event_id" not in frame.columns:
        return {}
    lookup: dict[str, dict[str, Any]] = {}
    for row in frame.to_dicts():
        event_id = row.get("event_id")
        if event_id is not None:
            lookup[str(event_id)] = row
    return lookup


def _string_values(value: Any) -> list[str]:
    if isinstance(value, str):
        stripped = value.strip()
        return [stripped] if stripped else []
    if isinstance(value, (list, tuple, set)):
        return [str(item).strip() for item in value if item is not None and str(item).strip()]
    return []


def _highest_severity(values: list[str]) -> str:
    if not values:
        return "info"
    normalized = [val.lower() for val in values if val]
    if not normalized:
        return "info"
    return max(normalized, key=lambda item: (_SEVERITY_RANK.get(item, -1), item))


def _incident_semantic_key(
    incident: dict[str, Any], event_lookup: dict[str, dict[str, Any]]
) -> tuple[str, str, str, str, str]:
    family = str(incident.get("family") or "unknown").strip() or "unknown"
    member_ids = [str(eid) for eid in (incident.get("member_event_ids") or []) if eid is not None]
    members = [event_lookup[eid] for eid in member_ids if eid in event_lookup]

    member_topics = [
        str(m["topic"]).strip() for m in members if m.get("topic") and str(m["topic"]).strip()
    ]
    topics = (
        member_topics
        or _string_values(incident.get("topics"))
        or _string_values(incident.get("topic"))
    )
    sorted_topics = sorted(set(topics))
    primary_topic = sorted_topics[0] if sorted_topics else "(none)"

    event_types = _string_values(incident.get("event_types")) or _string_values(
        incident.get("event_type")
    )
    if not event_types:
        event_types = sorted(
            {
                str(m["event_type"]).strip()
                for m in members
                if m.get("event_type") and str(m["event_type"]).strip()
            }
        )
    if not event_types:
        obs_rules: list[str] = []
        for obs in incident.get("observations") or []:
            if isinstance(obs, dict):
                rule_id = obs.get("rule_id")
                if isinstance(rule_id, str) and rule_id.strip() and rule_id != "delivery_context":
                    obs_rules.append(rule_id.strip())
        event_types = sorted(set(obs_rules))
    primary_event_type = sorted(set(event_types))[0] if event_types else family

    domains = _string_values(incident.get("domains")) or _string_values(incident.get("domain"))
    if not domains:
        domains = sorted(
            {
                str(m["domain"]).strip()
                for m in members
                if m.get("domain") and str(m["domain"]).strip()
            }
        )
    primary_domain = (
        sorted(set(domains))[0] if domains else _FAMILY_DOMAIN_MAP.get(family, "unknown")
    )

    severities = _string_values(incident.get("severities")) or _string_values(
        incident.get("severity")
    )
    if not severities:
        severities = [str(m["severity"]).strip() for m in members if m.get("severity")]
    primary_severity = _highest_severity(severities)

    return (family, primary_event_type, primary_domain, primary_topic, primary_severity)


def _incident_sample(incidents: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not incidents:
        return None

    def _sort_key(item: dict[str, Any]) -> tuple[bool, float, str]:
        start_s = _finite_float(item.get("start_s"))
        return (
            start_s is None,
            start_s if start_s is not None else 0.0,
            str(item.get("incident_id") or ""),
        )

    first = min(incidents, key=_sort_key)
    return {
        "incident_id": str(first.get("incident_id") or ""),
        "title": str(first.get("title") or ""),
        "start_s": _finite_float(first.get("start_s")),
        "end_s": _finite_float(first.get("end_s")),
    }


def _compare_incident_groups(
    baseline_incidents: list[dict[str, Any]],
    baseline_events: dict[str, dict[str, Any]],
    baseline_duration_s: float | None,
    candidate_incidents: list[dict[str, Any]],
    candidate_events: dict[str, dict[str, Any]],
    candidate_duration_s: float | None,
) -> list[dict[str, Any]]:
    baseline_grouped: dict[tuple[str, str, str, str, str], list[dict[str, Any]]] = {}
    for inc in baseline_incidents:
        key = _incident_semantic_key(inc, baseline_events)
        baseline_grouped.setdefault(key, []).append(inc)

    candidate_grouped: dict[tuple[str, str, str, str, str], list[dict[str, Any]]] = {}
    for inc in candidate_incidents:
        key = _incident_semantic_key(inc, candidate_events)
        candidate_grouped.setdefault(key, []).append(inc)

    b_minutes = (
        baseline_duration_s / 60.0
        if baseline_duration_s is not None and baseline_duration_s > 0.0
        else None
    )
    c_minutes = (
        candidate_duration_s / 60.0
        if candidate_duration_s is not None and candidate_duration_s > 0.0
        else None
    )

    groups: list[dict[str, Any]] = []
    for key in set(baseline_grouped) | set(candidate_grouped):
        family, event_type, domain, topic, severity = key
        b_items = baseline_grouped.get(key, [])
        c_items = candidate_grouped.get(key, [])
        b_count = len(b_items)
        c_count = len(c_items)
        count_delta = c_count - b_count

        b_rate = _finite_float(b_count / b_minutes) if b_minutes is not None else None
        c_rate = _finite_float(c_count / c_minutes) if c_minutes is not None else None
        rate_delta = (
            _finite_float(c_rate - b_rate) if b_rate is not None and c_rate is not None else None
        )

        if b_count == 0 and c_count > 0:
            change = "new"
        elif b_count > 0 and c_count == 0:
            change = "resolved"
        elif c_count > b_count:
            change = "increased"
        elif c_count < b_count:
            change = "decreased"
        else:
            change = "unchanged"

        groups.append(
            {
                "family": family,
                "event_type": event_type,
                "domain": domain,
                "topic": topic,
                "severity": severity,
                "change": change,
                "baseline_count": b_count,
                "candidate_count": c_count,
                "count_delta": count_delta,
                "baseline_rate_per_min": b_rate,
                "candidate_rate_per_min": c_rate,
                "rate_delta_per_min": rate_delta,
                "baseline_sample": _incident_sample(b_items),
                "candidate_sample": _incident_sample(c_items),
            }
        )

    groups.sort(
        key=lambda item: (
            _INCIDENT_CHANGE_ORDER[item["change"]],
            -abs(item["count_delta"]),
            item["family"],
            item["event_type"],
            item["topic"],
            item["domain"],
            item["severity"],
        )
    )
    return groups


def _bundle_summary_block(
    meta: dict[str, Any], artifacts: _RecordingArtifacts, incident_count: int
) -> dict[str, Any]:
    raw_bag_id = meta.get("bag_id")
    if raw_bag_id is None:
        raw_bag_id = artifacts.summary.get("bag_id")
    raw_msg_count = meta.get("message_count")
    if raw_msg_count is None:
        raw_msg_count = artifacts.summary.get("message_count", 0)
    return {
        "dataset_id": str(meta.get("dataset_id") or ""),
        "name": str(meta.get("name") or meta.get("dataset_id") or ""),
        "analysis_id": str(meta.get("analysis_id") or ""),
        "bag_id": str(raw_bag_id) if raw_bag_id is not None else None,
        "status": str(meta.get("status") or "unknown"),
        "duration_s": _finite_float(meta.get("duration_s")),
        "message_count": int(raw_msg_count or 0),
        "topic_count": int(artifacts.summary.get("topic_count", len(artifacts.topic_health)) or 0),
        "anomaly_count": len(artifacts.anomaly_events),
        "incident_count": int(incident_count),
    }


def compare_bundles(
    baseline_dir: Path,
    baseline_meta: dict[str, Any],
    candidate_dir: Path,
    candidate_meta: dict[str, Any],
    *,
    baseline_incidents: dict[str, Any] | None = None,
    candidate_incidents: dict[str, Any] | None = None,
    rate_drop_ratio_warn: float = 0.2,
    gap_increase_ratio_warn: float = 1.5,
    min_gap_increase_ms: float = 25.0,
) -> dict[str, Any]:
    """Compare two prepared investigation bundles and return a path-free comparison payload."""
    rate_drop_ratio_warn = _validate_threshold(
        rate_drop_ratio_warn, "rate_drop_ratio_warn", allow_zero=True
    )
    gap_increase_ratio_warn = _validate_threshold(
        gap_increase_ratio_warn, "gap_increase_ratio_warn", allow_zero=False
    )
    min_gap_increase_ms = _validate_threshold(
        min_gap_increase_ms, "min_gap_increase_ms", allow_zero=True
    )

    baseline_artifacts = _load_bundle_analysis_artifacts(baseline_dir, baseline_meta, "baseline")
    candidate_artifacts = _load_bundle_analysis_artifacts(
        candidate_dir, candidate_meta, "candidate"
    )

    core = _compare_artifacts_core(
        baseline_artifacts,
        candidate_artifacts,
        rate_drop_ratio_warn=rate_drop_ratio_warn,
        gap_increase_ratio_warn=gap_increase_ratio_warn,
        min_gap_increase_ms=min_gap_increase_ms,
    )

    baseline_inc_list = _load_bundle_incidents(baseline_dir, baseline_incidents, "baseline")
    candidate_inc_list = _load_bundle_incidents(candidate_dir, candidate_incidents, "candidate")
    baseline_events = _load_bundle_event_lookup(baseline_dir)
    candidate_events = _load_bundle_event_lookup(candidate_dir)

    baseline_duration = _finite_float(baseline_meta.get("duration_s"))
    candidate_duration = _finite_float(candidate_meta.get("duration_s"))

    incident_groups = _compare_incident_groups(
        baseline_inc_list,
        baseline_events,
        baseline_duration,
        candidate_inc_list,
        candidate_events,
        candidate_duration,
    )

    duration_ratio = (
        _finite_float(candidate_duration / baseline_duration)
        if baseline_duration is not None
        and baseline_duration > 0.0
        and candidate_duration is not None
        and candidate_duration > 0.0
        else None
    )
    baseline_active_topics = {
        str(row["topic"])
        for row in baseline_artifacts.topic_health
        if int(row.get("message_count") or 0) > 0
    }
    candidate_active_topics = {
        str(row["topic"])
        for row in candidate_artifacts.topic_health
        if int(row.get("message_count") or 0) > 0
    }
    shared_active_topics = baseline_active_topics & candidate_active_topics
    union_active_topics = baseline_active_topics | candidate_active_topics
    shared_topic_ratio = (
        _finite_float(len(shared_active_topics) / len(union_active_topics))
        if union_active_topics
        else 0.0
    )
    comparable = bool(shared_active_topics)

    warnings: list[str] = []
    if not comparable:
        warnings.append(
            "No topics with recorded messages are shared between baseline and candidate; "
            "regression comparison is inconclusive."
        )
    if duration_ratio is not None and (duration_ratio < 0.5 or duration_ratio > 2.0):
        warnings.append(
            f"Recording durations differ significantly ({baseline_duration:.1f}s vs "
            f"{candidate_duration:.1f}s, ratio {duration_ratio:.2f}x); compare per-minute "
            "incident rates rather than raw incident counts."
        )
    if shared_topic_ratio is not None and 0.0 < shared_topic_ratio < 0.5:
        warnings.append(
            f"Only {len(shared_active_topics)} of {len(union_active_topics)} unique active topics "
            f"({shared_topic_ratio * 100:.0f}%) are shared between recordings."
        )
    if baseline_meta.get("status") == "limited":
        b_label = baseline_meta.get("name") or baseline_meta.get("dataset_id") or "baseline"
        warnings.append(f"Baseline recording ({b_label}) has limited analysis status.")
    if candidate_meta.get("status") == "limited":
        c_label = candidate_meta.get("name") or candidate_meta.get("dataset_id") or "candidate"
        warnings.append(f"Candidate recording ({c_label}) has limited analysis status.")

    reasons = list(core.reasons)
    if not comparable:
        status = "INCONCLUSIVE"
        reasons.insert(
            0,
            "No topics with recorded messages are shared between baseline and candidate; "
            "comparison is inconclusive.",
        )
    elif core.has_regression:
        status = "REGRESSION"
    else:
        status = "PASS"

    anomalies_new = [
        item
        for item in core.anomaly_deltas
        if item["baseline_count"] == 0 and item["candidate_count"] > 0
    ]
    anomalies_resolved = [
        item
        for item in core.anomaly_deltas
        if item["baseline_count"] > 0 and item["candidate_count"] == 0
    ]
    anomalies_changed = [
        item
        for item in core.anomaly_deltas
        if item["baseline_count"] > 0 and item["candidate_count"] > 0
    ]

    degraded_domain_metrics = [item for item in core.domain_metric_diffs if item["status_degraded"]]
    new_incident_group_count = sum(1 for item in incident_groups if item["change"] == "new")
    resolved_incident_group_count = sum(
        1 for item in incident_groups if item["change"] == "resolved"
    )

    return {
        "schema_version": 1,
        "comparison_version": COMPARISON_VERSION,
        "status": status,
        "reasons": reasons,
        "comparability": {
            "comparable": comparable,
            "duration_ratio": duration_ratio,
            "shared_topic_ratio": shared_topic_ratio,
            "warnings": warnings,
        },
        "baseline": _bundle_summary_block(
            baseline_meta, baseline_artifacts, len(baseline_inc_list)
        ),
        "candidate": _bundle_summary_block(
            candidate_meta, candidate_artifacts, len(candidate_inc_list)
        ),
        "thresholds": core.thresholds,
        "counts": {
            "missing_topics": len(core.missing_topic_details),
            "added_topics": len(core.added_topic_details),
            "matched_topics": len(core.matched_topics),
            "regressed_topics": core.regressed_topic_count,
            "baseline_anomalies": core.baseline_anomaly_total,
            "candidate_anomalies": core.candidate_anomaly_total,
            "new_anomaly_groups": len(anomalies_new),
            "resolved_anomaly_groups": len(anomalies_resolved),
            "baseline_incidents": len(baseline_inc_list),
            "candidate_incidents": len(candidate_inc_list),
            "incident_count_delta": len(candidate_inc_list) - len(baseline_inc_list),
            "new_incident_groups": new_incident_group_count,
            "resolved_incident_groups": resolved_incident_group_count,
            "matched_domain_metrics": len(core.domain_metric_diffs),
            "degraded_domain_metrics": core.degraded_metric_count,
        },
        "topics": {
            "missing": core.missing_topic_details,
            "added": core.added_topic_details,
            "matched": core.matched_topics,
        },
        "anomalies": {
            "new": anomalies_new,
            "resolved": anomalies_resolved,
            "changed": anomalies_changed,
        },
        "incidents": {
            "groups": incident_groups,
        },
        "domain_metrics": {
            "matched": core.domain_metric_diffs,
            "degraded": degraded_domain_metrics,
        },
    }


def _markdown_cell(value: Any) -> str:
    escaped = html.escape(str(value), quote=True)
    escaped = re.sub(r"[\r\n\t]+", " ", escaped)
    return re.sub(r"([\\`*_{}\[\]()!|])", r"\\\1", escaped)


def _markdown_code(value: Any, *, in_table: bool = False) -> str:
    text = re.sub(r"[\r\n\t]+", " ", str(value))
    if in_table:
        text = text.replace("|", "\\|")
    longest_run = max((len(match.group(0)) for match in re.finditer(r"`+", text)), default=0)
    fence = "`" * (longest_run + 1)
    if (
        text.startswith("`")
        or text.endswith("`")
        or (text.startswith(" ") and text.endswith(" ") and text.strip())
    ):
        return f"{fence} {text} {fence}"
    return f"{fence}{text}{fence}"


def _fmt_number(value: float | None, decimals: int = 2) -> str:
    if value is None or not math.isfinite(value):
        return "-"
    return f"{value:.{decimals}f}"


def render_diff_markdown(diff: dict[str, Any]) -> str:
    """Render a PR-comment-ready Markdown summary of a bag regression diff."""
    status = str(diff.get("status", "INVALID"))
    badge = f"**{status}**"
    counts = diff.get("counts", {})
    baseline = diff.get("baseline", {})
    candidate = diff.get("candidate", {})
    topics = diff.get("topics", {})
    anomalies = diff.get("anomalies", {})
    domain_metrics = diff.get("domain_metrics", [])
    reasons = diff.get("reasons", [])

    baseline_label = _markdown_code(baseline.get("bag_id") or baseline.get("path") or "-")
    candidate_label = _markdown_code(candidate.get("bag_id") or candidate.get("path") or "-")
    lines = [
        f"# ROS Telemetry Regression Diff — {badge}",
        "",
        f"- **Baseline:** {baseline_label}",
        f"- **Candidate:** {candidate_label}",
        "",
        "## Summary",
        "",
        "| Check | Count |",
        "| --- | ---: |",
        f"| Missing topics in candidate | {counts.get('missing_topics', 0)} |",
        f"| Added topics in candidate | {counts.get('added_topics', 0)} |",
        f"| Matched topics | {counts.get('matched_topics', 0)} |",
        f"| Regressed topics | {counts.get('regressed_topics', 0)} |",
        f"| Baseline anomalies | {counts.get('baseline_anomalies', 0)} |",
        f"| Candidate anomalies | {counts.get('candidate_anomalies', 0)} |",
        f"| New / increased anomaly groups | {counts.get('new_anomaly_groups', 0)} |",
        f"| Resolved anomaly groups | {counts.get('resolved_anomaly_groups', 0)} |",
        f"| Degraded domain metrics | {counts.get('degraded_domain_metrics', 0)} |",
    ]

    if reasons:
        lines.extend(["", "## Regression Triggers", ""])
        for reason in reasons:
            lines.append(f"- {_markdown_cell(reason)}")

    missing_topics = topics.get("missing_in_candidate", [])
    if missing_topics:
        lines.extend(["", "## Missing Topics", ""])
        for topic in missing_topics:
            lines.append(f"- {_markdown_code(topic)}")

    regressed_topics = [item for item in topics.get("matched", []) if item.get("regressed")]
    if regressed_topics:
        lines.extend(
            [
                "",
                "## Regressed Topics",
                "",
                "| Topic | Baseline Hz | Candidate Hz | Baseline Max Gap (ms) | "
                "Candidate Max Gap (ms) | Status | Reasons |",
                "| --- | ---: | ---: | ---: | ---: | --- | --- |",
            ]
        )
        for item in regressed_topics:
            status_text = (
                f"{item.get('baseline_status') or '-'} -> {item.get('candidate_status') or '-'}"
            )
            reason_text = "; ".join(item.get("reasons", []))
            lines.append(
                "| "
                + " | ".join(
                    [
                        _markdown_code(item["topic"], in_table=True),
                        _fmt_number(item.get("baseline_rate_hz")),
                        _fmt_number(item.get("candidate_rate_hz")),
                        _fmt_number(item.get("baseline_max_gap_ms"), 1),
                        _fmt_number(item.get("candidate_max_gap_ms"), 1),
                        _markdown_cell(status_text),
                        _markdown_cell(reason_text),
                    ]
                )
                + " |"
            )

    new_anomalies = anomalies.get("new_anomalies", [])
    if new_anomalies:
        lines.extend(
            [
                "",
                "## New or Increased Anomalies",
                "",
                "| Topic | Event Type | Severity | Baseline | Candidate | Delta |",
                "| --- | --- | --- | ---: | ---: | ---: |",
            ]
        )
        for item in new_anomalies:
            lines.append(
                "| "
                + " | ".join(
                    [
                        _markdown_code(item["topic"], in_table=True),
                        _markdown_cell(item["event_type"]),
                        _markdown_cell(item["severity"]),
                        str(item["baseline_count"]),
                        str(item["candidate_count"]),
                        f"+{item['delta']}",
                    ]
                )
                + " |"
            )

    degraded_metrics = [item for item in domain_metrics if item.get("status_degraded")]
    if degraded_metrics:
        lines.extend(
            [
                "",
                "## Degraded Domain Metrics",
                "",
                "| Domain | Topic | Metric | Baseline | Candidate | Status |",
                "| --- | --- | --- | ---: | ---: | --- |",
            ]
        )
        for item in degraded_metrics:
            status_text = (
                f"{item.get('baseline_status') or '-'} -> {item.get('candidate_status') or '-'}"
            )
            lines.append(
                "| "
                + " | ".join(
                    [
                        _markdown_cell(item["domain"]),
                        _markdown_code(item["topic"], in_table=True),
                        _markdown_cell(item["metric_name"]),
                        _fmt_number(item.get("baseline_value"), 3),
                        _fmt_number(item.get("candidate_value"), 3),
                        _markdown_cell(status_text),
                    ]
                )
                + " |"
            )

    return "\n".join(lines) + "\n"


def _fmt_signed_number(value: float | None, decimals: int = 2) -> str:
    if value is None or not math.isfinite(value):
        return "-"
    return f"{value:+.{decimals}f}"


def _fmt_signed_int(value: int | None) -> str:
    if value is None:
        return "-"
    return f"{value:+d}"


def render_comparison_markdown(comparison: dict[str, Any]) -> str:
    """Render a sanitized, path-free Markdown report for a bundle comparison."""
    status = str(comparison.get("status", "INCONCLUSIVE"))
    baseline = comparison.get("baseline", {})
    candidate = comparison.get("candidate", {})
    comparability = comparison.get("comparability", {})
    thresholds = comparison.get("thresholds", {})
    counts = comparison.get("counts", {})
    reasons = comparison.get("reasons", [])
    topics = comparison.get("topics", {})
    incidents = comparison.get("incidents", {})
    domain_metrics = comparison.get("domain_metrics", {})

    b_name = _markdown_cell(baseline.get("name") or baseline.get("dataset_id") or "-")
    b_id = _markdown_code(baseline.get("dataset_id") or "-")
    b_aid = _markdown_code(baseline.get("analysis_id") or "-")
    c_name = _markdown_cell(candidate.get("name") or candidate.get("dataset_id") or "-")
    c_id = _markdown_code(candidate.get("dataset_id") or "-")
    c_aid = _markdown_code(candidate.get("analysis_id") or "-")

    lines = [
        f"# ROS Investigation Comparison — **{status}**",
        "",
        f"- **Baseline:** {b_name} ({b_id}, analysis {b_aid}, "
        f"duration {_fmt_number(baseline.get('duration_s'), 1)} s, "
        f"incidents {baseline.get('incident_count', 0)})",
        f"- **Candidate:** {c_name} ({c_id}, analysis {c_aid}, "
        f"duration {_fmt_number(candidate.get('duration_s'), 1)} s, "
        f"incidents {candidate.get('incident_count', 0)})",
    ]

    warnings = comparability.get("warnings", [])
    if warnings:
        lines.extend(["", "## Comparability Warnings", ""])
        for warning in warnings:
            lines.append(f"- {_markdown_cell(warning)}")

    lines.extend(
        [
            "",
            "## Thresholds",
            "",
            f"- Rate drop warn ratio: `{_fmt_number(thresholds.get('rate_drop_ratio_warn'), 2)}`",
            "- Gap increase warn ratio: "
            f"`{_fmt_number(thresholds.get('gap_increase_ratio_warn'), 2)}x`",
            f"- Minimum gap increase: `{_fmt_number(thresholds.get('min_gap_increase_ms'), 1)} ms`",
            "",
            "## Summary",
            "",
            "| Metric | Count |",
            "| --- | ---: |",
            f"| Matched topics | {counts.get('matched_topics', 0)} |",
            f"| Missing topics | {counts.get('missing_topics', 0)} |",
            f"| Added topics | {counts.get('added_topics', 0)} |",
            f"| Regressed topics | {counts.get('regressed_topics', 0)} |",
            f"| Baseline incidents | {counts.get('baseline_incidents', 0)} |",
            f"| Candidate incidents | {counts.get('candidate_incidents', 0)} |",
            f"| Incident count delta | {_fmt_signed_int(counts.get('incident_count_delta'))} |",
            f"| New incident groups | {counts.get('new_incident_groups', 0)} |",
            f"| Resolved incident groups | {counts.get('resolved_incident_groups', 0)} |",
            f"| Degraded domain metrics | {counts.get('degraded_domain_metrics', 0)} |",
        ]
    )

    if reasons:
        lines.extend(["", "## Verdict Reasons", ""])
        for reason in reasons:
            lines.append(f"- {_markdown_cell(reason)}")

    groups = incidents.get("groups", [])
    if groups:
        lines.extend(
            [
                "",
                "## Semantic Incident Group Deltas",
                "",
                "| Family | Event Type | Topic | Severity | Change | Baseline | Candidate | "
                "Delta | Baseline (/min) | Candidate (/min) | Rate Delta (/min) |",
                "| --- | --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for group in groups:
            lines.append(
                "| "
                + " | ".join(
                    [
                        _markdown_cell(group.get("family", "")),
                        _markdown_cell(group.get("event_type", "")),
                        _markdown_code(group.get("topic", ""), in_table=True),
                        _markdown_cell(group.get("severity", "")),
                        _markdown_cell(group.get("change", "")),
                        str(group.get("baseline_count", 0)),
                        str(group.get("candidate_count", 0)),
                        _fmt_signed_int(group.get("count_delta")),
                        _fmt_number(group.get("baseline_rate_per_min"), 2),
                        _fmt_number(group.get("candidate_rate_per_min"), 2),
                        _fmt_signed_number(group.get("rate_delta_per_min"), 2),
                    ]
                )
                + " |"
            )

    missing_topics = topics.get("missing", [])
    if missing_topics:
        lines.extend(
            [
                "",
                "## Missing Topics",
                "",
                "| Topic | Baseline Rate (Hz) | Baseline Messages | Candidate Messages |",
                "| --- | ---: | ---: | ---: |",
            ]
        )
        for item in missing_topics:
            lines.append(
                "| "
                + " | ".join(
                    [
                        _markdown_code(item.get("topic", ""), in_table=True),
                        _fmt_number(item.get("baseline_rate_hz"), 2),
                        str(item.get("baseline_message_count", 0)),
                        str(item.get("candidate_message_count", 0)),
                    ]
                )
                + " |"
            )

    matched_topics = topics.get("matched", [])
    if matched_topics:
        lines.extend(
            [
                "",
                "## Topic Deltas",
                "",
                "| Topic | Baseline Hz | Candidate Hz | Baseline Max Gap (ms) | "
                "Candidate Max Gap (ms) | Status | Regressed | Reasons |",
                "| --- | ---: | ---: | ---: | ---: | --- | --- | --- |",
            ]
        )
        for item in matched_topics:
            status_text = (
                f"{item.get('baseline_status') or '-'} -> {item.get('candidate_status') or '-'}"
            )
            reason_text = "; ".join(item.get("reasons", [])) or "-"
            lines.append(
                "| "
                + " | ".join(
                    [
                        _markdown_code(item.get("topic", ""), in_table=True),
                        _fmt_number(item.get("baseline_rate_hz"), 2),
                        _fmt_number(item.get("candidate_rate_hz"), 2),
                        _fmt_number(item.get("baseline_max_gap_ms"), 1),
                        _fmt_number(item.get("candidate_max_gap_ms"), 1),
                        _markdown_cell(status_text),
                        "yes" if item.get("regressed") else "no",
                        _markdown_cell(reason_text),
                    ]
                )
                + " |"
            )

    degraded_metrics = domain_metrics.get("degraded", [])
    matched_metrics = domain_metrics.get("matched", [])
    metrics_to_show = (
        degraded_metrics
        if degraded_metrics
        else [item for item in matched_metrics if item.get("delta") not in (None, 0.0)][:20]
    )
    if metrics_to_show:
        section_title = (
            "## Degraded Domain Metrics" if degraded_metrics else "## Domain Metric Shifts"
        )
        lines.extend(
            [
                "",
                section_title,
                "",
                "| Domain | Topic | Metric | Baseline | Candidate | Delta | Status |",
                "| --- | --- | --- | ---: | ---: | ---: | --- |",
            ]
        )
        for item in metrics_to_show:
            status_text = (
                f"{item.get('baseline_status') or '-'} -> {item.get('candidate_status') or '-'}"
            )
            lines.append(
                "| "
                + " | ".join(
                    [
                        _markdown_cell(item.get("domain", "")),
                        _markdown_code(item.get("topic", ""), in_table=True),
                        _markdown_cell(item.get("metric_name", "")),
                        _fmt_number(item.get("baseline_value"), 3),
                        _fmt_number(item.get("candidate_value"), 3),
                        _fmt_signed_number(item.get("delta"), 3),
                        _markdown_cell(status_text),
                    ]
                )
                + " |"
            )

    return "\n".join(lines) + "\n"
