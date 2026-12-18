"""Polars-first normalized cross-recording corpus index and search engine."""

from __future__ import annotations

import json
import math
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import polars as pl

from ros_telemetry_analytics import investigations

RECORDINGS_SCHEMA: dict[str, pl.DataType] = {
    "dataset_id": pl.Utf8,
    "name": pl.Utf8,
    "role": pl.Utf8,
    "status": pl.Utf8,
    "analysis_id": pl.Utf8,
    "duration_s": pl.Float64,
    "message_count": pl.Int64,
    "incident_count": pl.Int64,
    "source_format": pl.Utf8,
    "qos_applicability": pl.Utf8,
}

TOPICS_SCHEMA: dict[str, pl.DataType] = {
    "dataset_id": pl.Utf8,
    "analysis_id": pl.Utf8,
    "topic": pl.Utf8,
    "message_type": pl.Utf8,
    "message_count": pl.Int64,
    "observed_rate_hz": pl.Float64,
    "gap_event_count": pl.Int64,
    "max_inter_message_gap_s": pl.Float64,
    "status": pl.Utf8,
}

METRICS_SCHEMA: dict[str, pl.DataType] = {
    "dataset_id": pl.Utf8,
    "analysis_id": pl.Utf8,
    "domain": pl.Utf8,
    "topic": pl.Utf8,
    "metric": pl.Utf8,
    "value": pl.Float64,
    "unit": pl.Utf8,
    "status": pl.Utf8,
}

EVENTS_SCHEMA: dict[str, pl.DataType] = {
    "dataset_id": pl.Utf8,
    "analysis_id": pl.Utf8,
    "event_id": pl.Utf8,
    "bag_id": pl.Utf8,
    "domain": pl.Utf8,
    "topic": pl.Utf8,
    "severity": pl.Utf8,
    "event_type": pl.Utf8,
    "start_s": pl.Float64,
    "end_s": pl.Float64,
    "observed_value": pl.Float64,
    "threshold": pl.Float64,
    "unit": pl.Utf8,
    "detail": pl.Utf8,
}

INCIDENTS_SCHEMA: dict[str, pl.DataType] = {
    "dataset_id": pl.Utf8,
    "analysis_id": pl.Utf8,
    "incident_id": pl.Utf8,
    "family": pl.Utf8,
    "title": pl.Utf8,
    "severity": pl.Utf8,
    "start_s": pl.Float64,
    "end_s": pl.Float64,
    "event_count": pl.Int64,
    "topics_json": pl.Utf8,
    "event_types_json": pl.Utf8,
}

INCIDENT_MEMBERS_SCHEMA: dict[str, pl.DataType] = {
    "dataset_id": pl.Utf8,
    "analysis_id": pl.Utf8,
    "incident_id": pl.Utf8,
    "event_id": pl.Utf8,
    "topic": pl.Utf8,
    "domain": pl.Utf8,
    "event_type": pl.Utf8,
    "severity": pl.Utf8,
}

_VALID_SEVERITIES = frozenset({"info", "warn", "error"})
_VALID_OPS = frozenset({"lt", "le", "gt", "ge"})
_SEVERITY_RANK = {"info": 0, "warn": 1, "error": 2}
_FAMILY_DOMAIN_MAP = {
    "image_content": "image",
    "recorded_gap": "timing",
    "reference_gap": "timing",
    "motion_disagreement": "command",
    "tf_qos": "tf_qos",
}


@dataclass(frozen=True)
class CorpusSnapshot:
    """Immutable Polars-backed normalized tables across all indexed recordings."""

    identity_key: tuple[tuple[str, str], ...]
    recordings: pl.DataFrame
    topics: pl.DataFrame
    metrics: pl.DataFrame
    events: pl.DataFrame
    incidents: pl.DataFrame
    incident_members: pl.DataFrame

    @classmethod
    def empty(cls) -> CorpusSnapshot:
        return cls(
            identity_key=(),
            recordings=pl.DataFrame(schema=RECORDINGS_SCHEMA),
            topics=pl.DataFrame(schema=TOPICS_SCHEMA),
            metrics=pl.DataFrame(schema=METRICS_SCHEMA),
            events=pl.DataFrame(schema=EVENTS_SCHEMA),
            incidents=pl.DataFrame(schema=INCIDENTS_SCHEMA),
            incident_members=pl.DataFrame(schema=INCIDENT_MEMBERS_SCHEMA),
        )


def _finite_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _opt_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _opt_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text if text else None


def _clean_filter(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped if stripped else None


def _string_values(value: Any) -> list[str]:
    if isinstance(value, str):
        stripped = value.strip()
        return [stripped] if stripped else []
    if isinstance(value, (list, tuple, set)):
        return [str(item).strip() for item in value if item is not None and str(item).strip()]
    return []


def _highest_severity(values: Sequence[str]) -> str:
    normalized = [val.lower() for val in values if val]
    if not normalized:
        return "info"
    return max(normalized, key=lambda item: (_SEVERITY_RANK.get(item, -1), item))


def _resolve_analysis_dir(bundle_dir: Path, metadata: dict[str, Any]) -> Path | None:
    rel = metadata.get("analysis_path")
    if not isinstance(rel, str) or not rel.strip():
        return None
    rel_path = Path(rel)
    if rel_path.is_absolute():
        raise ValueError("Bundle analysis_path must be relative")
    bundle_root = bundle_dir.resolve()
    analysis_dir = (bundle_root / rel_path).resolve()
    if not analysis_dir.is_relative_to(bundle_root) or analysis_dir == bundle_root:
        raise ValueError("Bundle analysis_path escapes bundle directory")
    return analysis_dir


def _derive_qos_applicability(
    bundle_dir: Path, metadata: dict[str, Any], source_format: str | None
) -> str:
    audit_path = bundle_dir / "tf_qos_audit.json"
    if audit_path.is_file():
        try:
            audit = json.loads(audit_path.read_text(encoding="utf-8"))
            applicability = audit.get("qos_audit", {}).get("applicability")
            if isinstance(applicability, str) and applicability.strip():
                return applicability.strip()
        except (OSError, ValueError, AttributeError):
            pass
    explicit = _opt_str(metadata.get("qos_applicability"))
    if explicit is not None:
        return explicit
    if source_format == "rosbag1":
        return "not_applicable"
    if source_format and source_format.startswith("rosbag2"):
        return "applicable"
    return "unknown"


def _topic_types_map(analysis_dir: Path | None, metadata: dict[str, Any]) -> dict[str, str]:
    types_by_topic: dict[str, set[str]] = {}
    if analysis_dir is not None and (analysis_dir / "topic_manifest.parquet").is_file():
        try:
            manifest = pl.read_parquet(analysis_dir / "topic_manifest.parquet")
            if "topic" in manifest.columns and "message_type" in manifest.columns:
                for row in manifest.to_dicts():
                    topic = _opt_str(row.get("topic"))
                    msg_type = _opt_str(row.get("message_type"))
                    if topic and msg_type:
                        types_by_topic.setdefault(topic, set()).add(msg_type)
        except Exception:
            pass
    if not types_by_topic:
        for row in metadata.get("coverage", []) or []:
            if isinstance(row, dict):
                topic = _opt_str(row.get("topic"))
                msg_type = _opt_str(row.get("message_type"))
                if topic and msg_type:
                    types_by_topic.setdefault(topic, set()).add(msg_type)
    return {topic: ", ".join(sorted(types)) for topic, types in types_by_topic.items()}


def _build_frame(rows: list[dict[str, Any]], schema: dict[str, pl.DataType]) -> pl.DataFrame:
    if not rows:
        return pl.DataFrame(schema=schema)
    return pl.DataFrame(rows, schema=schema)


def build_snapshot_from_bundles(
    bundles: Sequence[tuple[str, dict[str, Any], Path, dict[str, Any]]],
) -> CorpusSnapshot:
    """Build an immutable normalized Polars snapshot from loaded investigation bundles.

    Each entry in ``bundles`` is ``(dataset_id, spec, bundle_dir, metadata)``.
    """
    recording_rows: list[dict[str, Any]] = []
    topic_rows: list[dict[str, Any]] = []
    metric_rows: list[dict[str, Any]] = []
    event_rows: list[dict[str, Any]] = []
    incident_rows: list[dict[str, Any]] = []
    member_rows: list[dict[str, Any]] = []
    identity_pairs: list[tuple[str, str]] = []

    for dataset_id, spec, bundle_dir, metadata in bundles:
        analysis_id = str(metadata.get("analysis_id") or "")
        identity_pairs.append((dataset_id, analysis_id))

        resolved_bundle = Path(bundle_dir).resolve()
        analysis_dir = _resolve_analysis_dir(resolved_bundle, metadata)

        summary: dict[str, Any] = {}
        if analysis_dir is not None and (analysis_dir / "summary.json").is_file():
            try:
                loaded_summary = json.loads((analysis_dir / "summary.json").read_text("utf-8"))
                if isinstance(loaded_summary, dict):
                    summary = loaded_summary
            except (OSError, ValueError):
                summary = {}

        source_format = _opt_str(summary.get("source_format") or metadata.get("source_format"))
        qos_applicability = _derive_qos_applicability(resolved_bundle, metadata, source_format)
        default_bag_id = _opt_str(metadata.get("bag_id") or summary.get("bag_id"))

        # Topics table
        msg_types = _topic_types_map(analysis_dir, metadata)
        raw_topics: list[dict[str, Any]] = []
        if analysis_dir is not None and (analysis_dir / "topic_health.parquet").is_file():
            try:
                raw_topics = pl.read_parquet(analysis_dir / "topic_health.parquet").to_dicts()
            except Exception:
                raw_topics = []
        if not raw_topics and isinstance(metadata.get("topic_health"), list):
            raw_topics = [row for row in metadata["topic_health"] if isinstance(row, dict)]

        for row in raw_topics:
            topic_name = _opt_str(row.get("topic"))
            if topic_name is None:
                continue
            topic_rows.append(
                {
                    "dataset_id": dataset_id,
                    "analysis_id": analysis_id,
                    "topic": topic_name,
                    "message_type": msg_types.get(topic_name),
                    "message_count": _opt_int(row.get("message_count")) or 0,
                    "observed_rate_hz": _finite_float(
                        row.get("mean_rate_hz")
                        if row.get("mean_rate_hz") is not None
                        else row.get("observed_rate_hz")
                    ),
                    "gap_event_count": _opt_int(row.get("gap_event_count")) or 0,
                    "max_inter_message_gap_s": _finite_float(row.get("max_inter_message_gap_s")),
                    "status": _opt_str(row.get("status")) or "unknown",
                }
            )

        # Metrics table
        if analysis_dir is not None and (analysis_dir / "domain_metrics.parquet").is_file():
            try:
                metrics_df = pl.read_parquet(analysis_dir / "domain_metrics.parquet")
                raw_metrics = metrics_df.to_dicts()
            except Exception:
                raw_metrics = []
            for row in raw_metrics:
                metric_name = _opt_str(row.get("metric") or row.get("metric_name"))
                if metric_name is None:
                    continue
                metric_rows.append(
                    {
                        "dataset_id": dataset_id,
                        "analysis_id": analysis_id,
                        "domain": _opt_str(row.get("domain")) or "unknown",
                        "topic": _opt_str(row.get("topic")) or "",
                        "metric": metric_name,
                        "value": _finite_float(row.get("value")),
                        "unit": _opt_str(row.get("unit")),
                        "status": _opt_str(row.get("status")) or "unknown",
                    }
                )

        # Events table (schema-resilient for legacy/empty events.parquet files)
        event_lookup: dict[str, dict[str, Any]] = {}
        events_path = resolved_bundle / "events.parquet"
        if events_path.is_file():
            try:
                events_df = pl.read_parquet(events_path)
                raw_events = events_df.to_dicts()
            except Exception:
                raw_events = []
            for row in raw_events:
                event_id = _opt_str(row.get("event_id"))
                normalized_event = {
                    "dataset_id": dataset_id,
                    "analysis_id": analysis_id,
                    "event_id": event_id,
                    "bag_id": _opt_str(row.get("bag_id")) or default_bag_id,
                    "domain": _opt_str(row.get("domain")),
                    "topic": _opt_str(row.get("topic")),
                    "severity": _opt_str(row.get("severity")),
                    "event_type": _opt_str(row.get("event_type")),
                    "start_s": _finite_float(row.get("start_s")),
                    "end_s": _finite_float(row.get("end_s")),
                    "observed_value": _finite_float(row.get("observed_value")),
                    "threshold": _finite_float(row.get("threshold")),
                    "unit": _opt_str(row.get("unit")),
                    "detail": _opt_str(row.get("detail")),
                }
                event_rows.append(normalized_event)
                if event_id is not None:
                    event_lookup[event_id] = normalized_event

        # Incidents & incident_members tables
        bundle_incidents: list[dict[str, Any]] = []
        incidents_path = resolved_bundle / "incidents.json"
        if incidents_path.is_file():
            try:
                doc = json.loads(incidents_path.read_text(encoding="utf-8"))
                if isinstance(doc, dict) and isinstance(doc.get("incidents"), list):
                    bundle_incidents = [item for item in doc["incidents"] if isinstance(item, dict)]
            except (OSError, ValueError):
                bundle_incidents = []

        for inc in bundle_incidents:
            incident_id = _opt_str(inc.get("incident_id"))
            if incident_id is None:
                continue
            family = _opt_str(inc.get("family")) or "unknown"
            title = _opt_str(inc.get("title")) or family
            inc_topics = _string_values(inc.get("topics")) or _string_values(inc.get("topic"))
            inc_severities = _string_values(inc.get("severities")) or _string_values(
                inc.get("severity")
            )
            inc_event_types = _string_values(inc.get("event_types")) or _string_values(
                inc.get("event_type")
            )
            if not inc_event_types:
                obs_rules = []
                for obs in inc.get("observations") or []:
                    if isinstance(obs, dict):
                        rule_id = _opt_str(obs.get("rule_id"))
                        if rule_id and rule_id != "delivery_context":
                            obs_rules.append(rule_id)
                inc_event_types = sorted(set(obs_rules))
            inc_domains = _string_values(inc.get("domains")) or _string_values(inc.get("domain"))

            fallback_topic = sorted(set(inc_topics))[0] if inc_topics else None
            fallback_event_type = sorted(set(inc_event_types))[0] if inc_event_types else family
            fallback_domain = (
                sorted(set(inc_domains))[0]
                if inc_domains
                else _FAMILY_DOMAIN_MAP.get(family, "unknown")
            )
            fallback_severity = _highest_severity(inc_severities)

            member_ids = [
                str(eid).strip()
                for eid in (inc.get("member_event_ids") or [])
                if eid is not None and str(eid).strip()
            ]
            member_topics: set[str] = set(inc_topics)
            member_event_types: set[str] = set(inc_event_types)
            member_severities: list[str] = list(inc_severities)

            if member_ids:
                for eid in member_ids:
                    ev = event_lookup.get(eid)
                    m_topic = (ev["topic"] if ev and ev["topic"] else None) or fallback_topic
                    m_domain = (ev["domain"] if ev and ev["domain"] else None) or fallback_domain
                    m_event_type = (
                        ev["event_type"] if ev and ev["event_type"] else None
                    ) or fallback_event_type
                    m_severity = (
                        ev["severity"].lower() if ev and ev["severity"] else None
                    ) or fallback_severity
                    if m_topic:
                        member_topics.add(m_topic)
                    if m_event_type:
                        member_event_types.add(m_event_type)
                    if m_severity:
                        member_severities.append(m_severity)
                    member_rows.append(
                        {
                            "dataset_id": dataset_id,
                            "analysis_id": analysis_id,
                            "incident_id": incident_id,
                            "event_id": eid,
                            "topic": m_topic,
                            "domain": m_domain,
                            "event_type": m_event_type,
                            "severity": m_severity,
                        }
                    )
            else:
                member_rows.append(
                    {
                        "dataset_id": dataset_id,
                        "analysis_id": analysis_id,
                        "incident_id": incident_id,
                        "event_id": None,
                        "topic": fallback_topic,
                        "domain": fallback_domain,
                        "event_type": fallback_event_type,
                        "severity": fallback_severity,
                    }
                )

            event_count = _opt_int(inc.get("member_count"))
            if event_count is None:
                event_count = len(member_ids) if member_ids else 1

            incident_rows.append(
                {
                    "dataset_id": dataset_id,
                    "analysis_id": analysis_id,
                    "incident_id": incident_id,
                    "family": family,
                    "title": title,
                    "severity": _highest_severity(member_severities),
                    "start_s": _finite_float(inc.get("start_s")),
                    "end_s": _finite_float(inc.get("end_s")),
                    "event_count": event_count,
                    "topics_json": json.dumps(sorted(member_topics)),
                    "event_types_json": json.dumps(sorted(member_event_types)),
                }
            )

        recording_rows.append(
            {
                "dataset_id": dataset_id,
                "name": _opt_str(spec.get("name") or metadata.get("name")) or dataset_id,
                "role": _opt_str(spec.get("role") or metadata.get("role")) or "recording",
                "status": _opt_str(metadata.get("status")) or "unknown",
                "analysis_id": analysis_id,
                "duration_s": _finite_float(metadata.get("duration_s")),
                "message_count": _opt_int(metadata.get("message_count"))
                or _opt_int(summary.get("message_count"))
                or 0,
                "incident_count": len(bundle_incidents),
                "source_format": source_format,
                "qos_applicability": qos_applicability,
            }
        )

    return CorpusSnapshot(
        identity_key=tuple(sorted(identity_pairs)),
        recordings=_build_frame(recording_rows, RECORDINGS_SCHEMA),
        topics=_build_frame(topic_rows, TOPICS_SCHEMA),
        metrics=_build_frame(metric_rows, METRICS_SCHEMA),
        events=_build_frame(event_rows, EVENTS_SCHEMA),
        incidents=_build_frame(incident_rows, INCIDENTS_SCHEMA),
        incident_members=_build_frame(member_rows, INCIDENT_MEMBERS_SCHEMA),
    )


def _apply_metric_op(expr: pl.Expr, op: str, threshold: float) -> pl.Expr:
    if op == "lt":
        return expr < threshold
    if op == "le":
        return expr <= threshold
    if op == "gt":
        return expr > threshold
    if op == "ge":
        return expr >= threshold
    raise ValueError(f"Unsupported metric op: {op!r}")


def search_corpus(
    snapshot: CorpusSnapshot,
    *,
    q: str | None = None,
    topic: str | None = None,
    event_type: str | None = None,
    family: str | None = None,
    severity: str | None = None,
    domain: str | None = None,
    metric: str | None = None,
    op: str | None = None,
    threshold: float | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Query the normalized corpus snapshot and return a strictly path-free payload."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("limit must be an integer between 1 and 100")

    q_clean = _clean_filter(q)
    topic_clean = _clean_filter(topic)
    event_type_clean = _clean_filter(event_type)
    family_clean = _clean_filter(family)
    severity_clean = _clean_filter(severity)
    domain_clean = _clean_filter(domain)
    metric_clean = _clean_filter(metric)
    op_clean = _clean_filter(op)

    if severity_clean is not None:
        severity_clean = severity_clean.lower()
        if severity_clean not in _VALID_SEVERITIES:
            raise ValueError(f"Invalid severity {severity!r}; expected one of: error, info, warn")

    metric_args_present = [
        metric_clean is not None,
        op_clean is not None,
        threshold is not None,
    ]
    if any(metric_args_present):
        if not all(metric_args_present):
            raise ValueError("metric, op, and threshold must all be provided together")
        assert op_clean is not None
        op_clean = op_clean.lower()
        if op_clean not in _VALID_OPS:
            raise ValueError(f"Invalid op {op!r}; expected one of: lt, le, gt, ge")
        threshold_val = _finite_float(threshold)
        if threshold_val is None:
            raise ValueError("threshold must be a finite number")
    else:
        threshold_val = None

    # 1. Corpus-wide rollup metadata (always computed over full indexed snapshot)
    recording_count = snapshot.recordings.height
    total_duration_s = (
        float(snapshot.recordings["duration_s"].drop_nulls().sum()) if recording_count else 0.0
    )
    total_incidents = snapshot.incidents.height

    top_event_types: list[dict[str, Any]] = []
    if snapshot.incident_members.height > 0:
        counts_df = (
            snapshot.incident_members.filter(pl.col("event_type").is_not_null())
            .group_by("event_type")
            .len()
            .sort(["len", "event_type"], descending=[True, False])
            .head(10)
        )
        top_event_types = [
            {"event_type": row["event_type"], "count": int(row["len"])}
            for row in counts_df.to_dicts()
        ]

    available_topics_set: set[str] = set()
    for frame in (snapshot.topics, snapshot.incident_members, snapshot.metrics):
        if frame.height > 0:
            available_topics_set.update(
                val for val in frame["topic"].drop_nulls().unique().to_list() if val
            )
    available_topics = sorted(available_topics_set)

    available_event_types_set: set[str] = set()
    for frame in (snapshot.incident_members, snapshot.events):
        if frame.height > 0:
            available_event_types_set.update(
                val for val in frame["event_type"].drop_nulls().unique().to_list() if val
            )
    available_event_types = sorted(available_event_types_set)

    available_metrics = (
        sorted(val for val in snapshot.metrics["metric"].drop_nulls().unique().to_list() if val)
        if snapshot.metrics.height > 0
        else []
    )

    # 2. Metric threshold filter (if active)
    metric_filter_active = metric_clean is not None
    metric_matched_keys: set[tuple[str, str]] | None = None
    matched_metrics_by_rec: dict[tuple[str, str], list[dict[str, Any]]] = {}
    if metric_filter_active:
        assert metric_clean is not None and op_clean is not None and threshold_val is not None
        metric_matched_keys = set()
        if snapshot.metrics.height > 0:
            metric_matches = snapshot.metrics.filter(
                (pl.col("metric").fill_null("").str.to_lowercase() == metric_clean.lower())
                & pl.col("value").is_not_null()
                & pl.col("value").is_finite()
                & _apply_metric_op(pl.col("value"), op_clean, threshold_val)
            ).sort(["dataset_id", "domain", "topic", "metric"])
            for row in metric_matches.to_dicts():
                rec_key = (row["dataset_id"], row["analysis_id"])
                metric_matched_keys.add(rec_key)
                matched_metrics_by_rec.setdefault(rec_key, []).append(
                    {
                        "domain": row["domain"],
                        "topic": row["topic"],
                        "metric": row["metric"],
                        "value": row["value"],
                        "unit": row["unit"],
                        "status": row["status"],
                    }
                )

    # 3. Incident/member join filter (enforcing exact single-member co-occurrence precision)
    has_strict_incident_filter = any(
        val is not None for val in (event_type_clean, family_clean, severity_clean, domain_clean)
    )
    has_any_filter = (
        has_strict_incident_filter
        or q_clean is not None
        or topic_clean is not None
        or metric_filter_active
    )

    matched_incidents_by_key: dict[tuple[str, str, str], dict[str, Any]] = {}
    if snapshot.incidents.height > 0 and snapshot.incident_members.height > 0:
        joined = snapshot.incident_members.join(
            snapshot.incidents.select(
                [
                    "dataset_id",
                    "analysis_id",
                    "incident_id",
                    "family",
                    "title",
                    "start_s",
                    "end_s",
                ]
            ),
            on=["dataset_id", "analysis_id", "incident_id"],
            how="inner",
        ).join(
            snapshot.recordings.select(["dataset_id", "analysis_id", "name"]),
            on=["dataset_id", "analysis_id"],
            how="inner",
        )

        if topic_clean is not None:
            joined = joined.filter(
                pl.col("topic")
                .fill_null("")
                .str.to_lowercase()
                .str.contains(topic_clean.lower(), literal=True)
            )
        if event_type_clean is not None:
            joined = joined.filter(
                pl.col("event_type").fill_null("").str.to_lowercase() == event_type_clean.lower()
            )
        if domain_clean is not None:
            joined = joined.filter(
                pl.col("domain").fill_null("").str.to_lowercase() == domain_clean.lower()
            )
        if severity_clean is not None:
            joined = joined.filter(
                pl.col("severity").fill_null("").str.to_lowercase() == severity_clean
            )
        if family_clean is not None:
            joined = joined.filter(
                pl.col("family").fill_null("").str.to_lowercase() == family_clean.lower()
            )
        if q_clean is not None:
            q_lower = q_clean.lower()
            joined = joined.filter(
                pl.col("title").fill_null("").str.to_lowercase().str.contains(q_lower, literal=True)
                | pl.col("topic")
                .fill_null("")
                .str.to_lowercase()
                .str.contains(q_lower, literal=True)
                | pl.col("event_type")
                .fill_null("")
                .str.to_lowercase()
                .str.contains(q_lower, literal=True)
                | pl.col("family")
                .fill_null("")
                .str.to_lowercase()
                .str.contains(q_lower, literal=True)
                | pl.col("name")
                .fill_null("")
                .str.to_lowercase()
                .str.contains(q_lower, literal=True)
                | pl.col("dataset_id")
                .fill_null("")
                .str.to_lowercase()
                .str.contains(q_lower, literal=True)
            )

        for row in joined.to_dicts():
            rec_key = (row["dataset_id"], row["analysis_id"])
            if metric_matched_keys is not None and rec_key not in metric_matched_keys:
                continue
            inc_key = (row["dataset_id"], row["analysis_id"], row["incident_id"])
            sev = (row["severity"] or "info").lower()
            candidate_item = {
                "dataset_id": row["dataset_id"],
                "dataset_name": row["name"],
                "analysis_id": row["analysis_id"],
                "incident_id": row["incident_id"],
                "title": row["title"],
                "family": row["family"],
                "severity": sev,
                "start_s": row["start_s"],
                "end_s": row["end_s"],
                "topic": row["topic"] or "(none)",
                "event_type": row["event_type"] or row["family"],
                "domain": row["domain"] or "unknown",
            }
            existing = matched_incidents_by_key.get(inc_key)
            if existing is None:
                matched_incidents_by_key[inc_key] = candidate_item
            else:
                new_rank = (
                    _SEVERITY_RANK.get(candidate_item["severity"], -1),
                    candidate_item["topic"],
                    candidate_item["event_type"],
                    candidate_item["domain"],
                )
                old_rank = (
                    _SEVERITY_RANK.get(existing["severity"], -1),
                    existing["topic"],
                    existing["event_type"],
                    existing["domain"],
                )
                if new_rank[0] > old_rank[0] or (
                    new_rank[0] == old_rank[0] and new_rank[1:] < old_rank[1:]
                ):
                    matched_incidents_by_key[inc_key] = candidate_item

    ranked_incidents = sorted(
        matched_incidents_by_key.values(),
        key=lambda item: (
            -_SEVERITY_RANK.get(item["severity"], -1),
            item["start_s"] if item["start_s"] is not None else float("inf"),
            item["dataset_id"],
            item["incident_id"],
        ),
    )

    incidents_by_rec: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for item in ranked_incidents:
        rec_key = (item["dataset_id"], item["analysis_id"])
        incidents_by_rec.setdefault(rec_key, []).append(item)

    # 4. Recording matching (intersecting with metric filter if active)
    topics_by_rec: dict[tuple[str, str], list[str]] = {}
    if snapshot.topics.height > 0:
        for row in snapshot.topics.select(["dataset_id", "analysis_id", "topic"]).to_dicts():
            topics_by_rec.setdefault((row["dataset_id"], row["analysis_id"]), []).append(
                row["topic"]
            )

    matched_recordings: list[tuple[tuple[int, int, int, str], dict[str, Any]]] = []
    for rec in snapshot.recordings.to_dicts():
        rec_key = (rec["dataset_id"], rec["analysis_id"])
        if metric_matched_keys is not None and rec_key not in metric_matched_keys:
            continue

        rec_incidents = incidents_by_rec.get(rec_key, [])
        if has_any_filter:
            if has_strict_incident_filter:
                if not rec_incidents:
                    continue
            elif q_clean is not None or topic_clean is not None:
                if not rec_incidents:
                    rec_topics = topics_by_rec.get(rec_key, [])
                    topic_ok = topic_clean is None or any(
                        topic_clean.lower() in t.lower() for t in rec_topics
                    )
                    q_ok = q_clean is None or (
                        q_clean.lower() in (rec["name"] or "").lower()
                        or q_clean.lower() in (rec["dataset_id"] or "").lower()
                        or any(q_clean.lower() in t.lower() for t in rec_topics)
                    )
                    if not (topic_ok and q_ok):
                        continue

        max_sev_rank = max(
            (_SEVERITY_RANK.get(item["severity"], -1) for item in rec_incidents),
            default=-1,
        )
        top_incidents = [
            {
                "incident_id": item["incident_id"],
                "title": item["title"],
                "family": item["family"],
                "severity": item["severity"],
                "start_s": item["start_s"],
                "end_s": item["end_s"],
                "topic": item["topic"],
                "event_type": item["event_type"],
            }
            for item in rec_incidents[:5]
        ]

        rec_payload = {
            "dataset_id": rec["dataset_id"],
            "name": rec["name"],
            "role": rec["role"],
            "status": rec["status"],
            "analysis_id": rec["analysis_id"],
            "duration_s": rec["duration_s"],
            "message_count": int(rec["message_count"] or 0),
            "total_incident_count": int(rec["incident_count"] or 0),
            "matching_incident_count": len(rec_incidents),
            "matched_metrics": matched_metrics_by_rec.get(rec_key, []),
            "top_incidents": top_incidents,
        }
        sort_key = (
            0 if len(rec_incidents) > 0 else 1,
            -max_sev_rank,
            -len(rec_incidents),
            rec["dataset_id"],
        )
        matched_recordings.append((sort_key, rec_payload))

    matched_recordings.sort(key=lambda pair: pair[0])
    recordings_out = [payload for _, payload in matched_recordings]

    return {
        "summary": {
            "recording_count": recording_count,
            "total_duration_s": total_duration_s,
            "total_incidents": total_incidents,
            "matching_recording_count": len(recordings_out),
            "matching_incident_count": len(ranked_incidents),
            "top_event_types": top_event_types,
            "available_topics": available_topics,
            "available_event_types": available_event_types,
            "available_metrics": available_metrics,
        },
        "recordings": recordings_out,
        "incidents": ranked_incidents[:limit],
    }


_CorpusCacheKey = tuple[str, str, tuple[tuple[str, str, str, str], ...]]


@dataclass
class _InflightBuild:
    event: threading.Event
    snapshot: CorpusSnapshot | None = None
    error: BaseException | None = None


class CorpusIndex:
    """Thread-safe cached corpus snapshot loader for a workbench workspace."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cache_key: _CorpusCacheKey | None = None
        self._snapshot: CorpusSnapshot | None = None
        self._generation: int = 0
        self._committed_generation: int = 0
        self._inflight: dict[_CorpusCacheKey, _InflightBuild] = {}

    def load_for_workspace(
        self,
        root: Path,
        output: Path,
        *,
        upload_dir: Path | None = None,
        local_roots: Sequence[Path] = (),
        allow_frozen_bundle: bool = False,
    ) -> CorpusSnapshot:
        resolved_root = Path(root).resolve()
        resolved_output = Path(output).resolve()
        specs = investigations.resolve_specs(
            resolved_root,
            upload_dir=upload_dir,
            local_roots=local_roots,
        )

        loaded: list[tuple[str, dict[str, Any], Path, dict[str, Any]]] = []
        for dataset_id in sorted(specs):
            spec = specs[dataset_id]
            try:
                bundle_dir, metadata = investigations.load_bundle(
                    resolved_root,
                    resolved_output,
                    dataset_id,
                    upload_dir=upload_dir,
                    local_roots=local_roots,
                    allow_frozen_bundle=allow_frozen_bundle,
                    spec=spec,
                )
            except (FileNotFoundError, OSError, ValueError, KeyError):
                continue
            loaded.append((dataset_id, spec, bundle_dir, metadata))

        entries_key = tuple(
            sorted(
                (
                    dataset_id,
                    str(metadata.get("analysis_id") or ""),
                    str(spec.get("name") or ""),
                    str(spec.get("role") or ""),
                )
                for dataset_id, spec, _, metadata in loaded
            )
        )
        full_cache_key: _CorpusCacheKey = (str(resolved_root), str(resolved_output), entries_key)

        with self._lock:
            if self._snapshot is not None and self._cache_key == full_cache_key:
                return self._snapshot
            existing_inflight = self._inflight.get(full_cache_key)
            if existing_inflight is None:
                self._generation += 1
                build_gen = self._generation
                inflight = _InflightBuild(event=threading.Event())
                self._inflight[full_cache_key] = inflight
                is_leader = True
            else:
                inflight = existing_inflight
                build_gen = -1
                is_leader = False

        if not is_leader:
            inflight.event.wait()
            if inflight.error is not None:
                raise inflight.error
            assert inflight.snapshot is not None
            return inflight.snapshot

        try:
            snapshot = build_snapshot_from_bundles(loaded)
        except BaseException as exc:
            with self._lock:
                inflight.error = exc
                if self._inflight.get(full_cache_key) is inflight:
                    del self._inflight[full_cache_key]
                inflight.event.set()
            raise

        with self._lock:
            inflight.snapshot = snapshot
            if self._inflight.get(full_cache_key) is inflight:
                del self._inflight[full_cache_key]
            if build_gen > self._committed_generation:
                self._cache_key = full_cache_key
                self._snapshot = snapshot
                self._committed_generation = build_gen
            inflight.event.set()
        return snapshot

    def search(self, snapshot: CorpusSnapshot, **kwargs: Any) -> dict[str, Any]:
        return search_corpus(snapshot, **kwargs)
