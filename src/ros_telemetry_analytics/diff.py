"""Run-to-run ROS bag telemetry regression diff."""

from __future__ import annotations

import html
import json
import math
import os
import re
import tempfile
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import polars as pl

from ros_telemetry_analytics.analysis import (
    NS_PER_SECOND,
    measure_end_silence,
    set_end_silence_thresholds,
    stopped_early,
    timing_status,
    topic_timestamps,
    warn_stopped_topics,
)
from ros_telemetry_analytics.config import (
    PACKAGED_CONFIG_PATH,
    AnalyticsConfig,
    load_pipeline_config,
)
from ros_telemetry_analytics.discovery import BAG_SUFFIXES, discover_bags
from ros_telemetry_analytics.pipeline import run_pipeline

REQUIRED_ANALYZED_ARTIFACTS = (
    "summary.json",
    "topic_health.parquet",
    "domain_metrics.parquet",
    "anomaly_events.parquet",
)
_STATUS_RANK = {"ok": 0, "warn": 1, "error": 2}


@dataclass(frozen=True)
class _RecordingArtifacts:
    path: Path
    input_kind: str
    summary: dict[str, Any]
    topic_health: list[dict[str, Any]]
    domain_metrics: list[dict[str, Any]]
    anomaly_events: list[dict[str, Any]]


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
        raise ValueError(f"Could not read {label} at {path}: {exc}") from exc
    missing = required_columns.difference(frame.columns)
    if missing:
        raise ValueError(f"{label} at {path} is missing required columns: {sorted(missing)}")
    return frame.to_dicts()


def _judge_end_silence(
    directory: Path, role: str, rows: list[dict[str, Any]], config: AnalyticsConfig | None
) -> None:
    """Bring an analyzed directory's end-of-recording check in line with this comparison.

    Directories written before the check existed are measured from their message index. An
    explicit config replaces the silence limits that were stored with either recording.
    """
    if not rows:
        return
    if "end_silence_s" not in rows[0]:
        index_path = directory / "message_index.parquet"
        if not index_path.is_file():
            for row in rows:
                row["end_silence_s"] = row["end_silence_threshold_s"] = None
            return
        try:
            index = pl.read_parquet(index_path, columns=["topic", "timestamp_ns"])
        except Exception as exc:
            raise ValueError(
                f"Could not read {role} message_index.parquet at {index_path}: {exc}"
            ) from exc
        if config is None:
            config = load_pipeline_config(PACKAGED_CONFIG_PATH).analytics
        measure_end_silence(rows, topic_timestamps(index), config)
    elif config is not None:
        for row in rows:
            # Withdraw a warning that came only from the stored silence limit.
            if row["status"] == "warn" and stopped_early(
                row["end_silence_s"], row["end_silence_threshold_s"]
            ):
                row["status"] = timing_status(row, config)
        set_end_silence_thresholds(rows, config)
    warn_stopped_topics(rows)


def _load_analyzed_directory(
    directory: Path, role: str, input_kind: str, config: AnalyticsConfig | None = None
) -> _RecordingArtifacts:
    missing = [name for name in REQUIRED_ANALYZED_ARTIFACTS if not (directory / name).is_file()]
    if missing:
        raise ValueError(
            f"{role} analyzed directory is missing required artifact(s): {', '.join(missing)}"
        )
    try:
        summary = json.loads((directory / "summary.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"{role} summary.json is unreadable or invalid JSON: {exc}") from exc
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
        raise ValueError(
            f"Could not read {role} domain_metrics.parquet at {domain_frame_path}: {exc}"
        ) from exc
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
            f"{role} domain_metrics.parquet at {domain_frame_path} is missing required columns: "
            f"{sorted(missing_domain)}"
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
    _judge_end_silence(directory, role, topic_health, config)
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
        config = load_pipeline_config(config_path).analytics if config_path is not None else None
        return _load_analyzed_directory(resolved, role, input_kind="analyzed_dir", config=config)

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


def _recording_span_s(rows: Iterable[dict[str, Any]]) -> float | None:
    observed = [row for row in rows if row.get("first_timestamp_ns") is not None]
    if not observed:
        return None
    first = min(row["first_timestamp_ns"] for row in observed)
    return (max(row["last_timestamp_ns"] for row in observed) - first) / NS_PER_SECOND


def _length_ratio(
    topic: str, baseline: dict[str, dict[str, Any]], candidate: dict[str, dict[str, Any]]
) -> float:
    """Return how many times longer the candidate observed a topic, and never less than 1.

    The topic's own span is limited by the span of the whole recording, so neither a topic
    that was only briefly active in the baseline nor one stray timestamp can excuse faults.
    """
    spans = (
        (
            _finite_float(baseline.get(topic, {}).get("duration_s")),
            _finite_float(candidate.get(topic, {}).get("duration_s")),
        ),
        (_recording_span_s(baseline.values()), _recording_span_s(candidate.values())),
    )
    if any(not b_span or not c_span for b_span, c_span in spans):
        return 1.0
    return max(1.0, min(c_span / b_span for b_span, c_span in spans))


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
    for topic in missing_in_candidate:
        reasons.append(f"Topic {topic} is missing or has 0 messages in candidate")

    added_in_candidate = sorted(topic for topic in candidate_topics if topic not in baseline_topics)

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

        # Judge the candidate by the baseline's cadence: a topic that ran to the end of the
        # baseline is expected to do the same, however few messages the candidate has.
        silence_limit_s = b_row["end_silence_threshold_s"]
        if (
            silence_limit_s is not None
            and not stopped_early(b_row["end_silence_s"], silence_limit_s)
            and stopped_early(c_row["end_silence_s"], silence_limit_s)
        ):
            topic_reasons.append(
                f"stopped {c_row['end_silence_s']:.1f} s before the candidate recording ended"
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

    new_anomalies: list[dict[str, Any]] = []
    length_adjusted_anomalies: list[dict[str, Any]] = []
    resolved_anomalies: list[dict[str, Any]] = []
    for key in sorted(set(baseline_anomalies) | set(candidate_anomalies)):
        topic, event_type, severity = key
        b_count = baseline_anomalies.get(key, 0)
        c_count = candidate_anomalies.get(key, 0)
        delta = c_count - b_count
        group = {
            "topic": topic,
            "event_type": event_type,
            "severity": severity,
            "baseline_count": b_count,
            "candidate_count": c_count,
            "delta": delta,
        }
        # A longer run is allowed proportionally more of a fault the baseline already had.
        # A fault the baseline never had scales to zero, so it is always reported.
        length_ratio = _length_ratio(topic, baseline_topics, candidate_topics)
        expected_count = math.floor(b_count * length_ratio + 0.5)
        if c_count > expected_count:
            new_anomalies.append(group)
            expectation = (
                f" (about {expected_count} expected for a {length_ratio:.1f}x longer run)"
                if expected_count > b_count
                else ""
            )
            reasons.append(
                f"Anomaly {event_type} ({severity}) on {topic} "
                f"increased from {b_count} to {c_count}{expectation}"
            )
        elif delta > 0:
            length_adjusted_anomalies.append(group)
        elif delta < 0:
            resolved_anomalies.append(group)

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
    status = "REGRESSION" if has_regression else "PASS"

    diff: dict[str, Any] = {
        "schema_version": 1,
        "status": status,
        "reasons": reasons,
        "baseline": _recording_summary_block(baseline_artifacts),
        "candidate": _recording_summary_block(candidate_artifacts),
        "thresholds": {
            "rate_drop_ratio_warn": rate_drop_ratio_warn,
            "gap_increase_ratio_warn": gap_increase_ratio_warn,
            "min_gap_increase_ms": min_gap_increase_ms,
        },
        "counts": {
            "missing_topics": len(missing_in_candidate),
            "added_topics": len(added_in_candidate),
            "matched_topics": len(matched_topics),
            "regressed_topics": regressed_topic_count,
            "baseline_anomalies": baseline_anomaly_total,
            "candidate_anomalies": candidate_anomaly_total,
            "new_anomaly_groups": len(new_anomalies),
            "resolved_anomaly_groups": len(resolved_anomalies),
            "matched_domain_metrics": len(domain_metric_diffs),
            "degraded_domain_metrics": degraded_metric_count,
        },
        "topics": {
            "missing_in_candidate": missing_in_candidate,
            "added_in_candidate": added_in_candidate,
            "matched": matched_topics,
        },
        "anomalies": {
            "baseline_total": baseline_anomaly_total,
            "candidate_total": candidate_anomaly_total,
            "net_delta": candidate_anomaly_total - baseline_anomaly_total,
            "new_anomalies": new_anomalies,
            "length_adjusted_anomalies": length_adjusted_anomalies,
            "resolved_anomalies": resolved_anomalies,
        },
        "domain_metrics": domain_metric_diffs,
    }

    if output_dir is not None:
        out = Path(output_dir).expanduser()
        out.mkdir(parents=True, exist_ok=True)
        serialized = json.dumps(diff, indent=2, sort_keys=True, allow_nan=False) + "\n"
        _write_atomic_text(out / "diff.json", serialized)
        _write_atomic_text(out / "diff_report.md", render_diff_markdown(diff))

    return diff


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

    for heading, groups in (
        ("New or Increased Anomalies", anomalies.get("new_anomalies", [])),
        ("Increases Explained by a Longer Run", anomalies.get("length_adjusted_anomalies", [])),
    ):
        if not groups:
            continue
        lines.extend(
            [
                "",
                f"## {heading}",
                "",
                "| Topic | Event Type | Severity | Baseline | Candidate | Delta |",
                "| --- | --- | --- | ---: | ---: | ---: |",
            ]
        )
        for item in groups:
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
