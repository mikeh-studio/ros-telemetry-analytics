from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema
import polars as pl
import pytest

from ros_telemetry_analytics.analysis import TOPIC_HEALTH_SCHEMA
from ros_telemetry_analytics.diff import (
    COMPARISON_VERSION,
    compare_bundles,
    render_comparison_markdown,
)
from ros_telemetry_analytics.domain_analysis import EVENT_SCHEMA, METRIC_SCHEMA

REPO_ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = REPO_ROOT / "schemas" / "investigation-comparison-v1.schema.json"
FORBIDDEN_PATH_KEYS = frozenset({"path", "source_path", "analysis_path", "source_input"})


def _validator() -> jsonschema.Draft202012Validator:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(schema)
    return jsonschema.Draft202012Validator(schema)


def _assert_no_forbidden_keys(obj: Any) -> None:
    if isinstance(obj, dict):
        overlap = FORBIDDEN_PATH_KEYS.intersection(obj.keys())
        assert not overlap, f"Found forbidden path-bearing keys: {overlap}"
        for value in obj.values():
            _assert_no_forbidden_keys(value)
    elif isinstance(obj, list):
        for item in obj:
            _assert_no_forbidden_keys(item)


def _write_bundle(
    bundle_dir: Path,
    *,
    dataset_id: str,
    name: str,
    analysis_id: str,
    bag_id: str,
    duration_s: float = 60.0,
    status: str = "ready",
    topics: list[dict[str, Any]],
    domain_metrics: list[dict[str, Any]] | None = None,
    anomalies: list[dict[str, Any]] | None = None,
    events: list[dict[str, Any]] | None = None,
    incidents: list[dict[str, Any]] | None = None,
) -> tuple[Path, dict[str, Any]]:
    analysis_rel = f"analysis/bags/{bag_id}"
    analysis_dir = bundle_dir / analysis_rel
    analysis_dir.mkdir(parents=True, exist_ok=True)

    summary = {
        "schema_version": 1,
        "pipeline_status": "success",
        "bag_id": bag_id,
        "source_path": f"/secret/host/path/{bag_id}.mcap",
        "message_count": sum(int(row["message_count"]) for row in topics),
        "topic_count": len(topics),
        "health_status": "ok",
        "domain_analysis": {"status": "ok", "event_count": len(anomalies or [])},
    }
    (analysis_dir / "summary.json").write_text(json.dumps(summary), encoding="utf-8")

    topic_rows = [
        {
            "bag_id": bag_id,
            "topic": row["topic"],
            "message_count": row["message_count"],
            "first_timestamp_ns": 1_000_000_000 if row["message_count"] else None,
            "last_timestamp_ns": 2_000_000_000 if row["message_count"] else None,
            "duration_s": duration_s if row["message_count"] else None,
            "mean_rate_hz": row.get("mean_rate_hz"),
            "expected_rate_hz": row.get("expected_rate_hz"),
            "rate_ratio": row.get("rate_ratio"),
            "max_inter_message_gap_s": row.get("max_inter_message_gap_s"),
            "p95_inter_message_gap_s": row.get("max_inter_message_gap_s"),
            "gap_threshold_s": None,
            "gap_event_count": 0,
            "estimated_dropped_messages": 0,
            "status": row.get("status", "ok"),
        }
        for row in topics
    ]
    (
        pl.DataFrame(topic_rows, schema=TOPIC_HEALTH_SCHEMA)
        if topic_rows
        else pl.DataFrame(schema=TOPIC_HEALTH_SCHEMA)
    ).write_parquet(analysis_dir / "topic_health.parquet")

    metric_rows = [
        {
            "bag_id": bag_id,
            "domain": row["domain"],
            "topic": row["topic"],
            "metric": row["metric"],
            "value": row["value"],
            "unit": row.get("unit", ""),
            "status": row.get("status", "ok"),
            "detail": row.get("detail", ""),
        }
        for row in (domain_metrics or [])
    ]
    (
        pl.DataFrame(metric_rows, schema=METRIC_SCHEMA)
        if metric_rows
        else pl.DataFrame(schema=METRIC_SCHEMA)
    ).write_parquet(analysis_dir / "domain_metrics.parquet")

    anomaly_rows = [
        {
            "bag_id": bag_id,
            "domain": row.get("domain", "odometry"),
            "topic": row["topic"],
            "start_timestamp_ns": row.get("start_timestamp_ns", 1_000_000_000),
            "end_timestamp_ns": row.get("end_timestamp_ns", 1_100_000_000),
            "severity": row["severity"],
            "event_type": row["event_type"],
            "observed_value": row.get("observed_value", 1.0),
            "threshold": row.get("threshold", 0.5),
            "unit": row.get("unit", "m"),
            "detail": row.get("detail", ""),
        }
        for row in (anomalies or [])
    ]
    (
        pl.DataFrame(anomaly_rows, schema=EVENT_SCHEMA)
        if anomaly_rows
        else pl.DataFrame(schema=EVENT_SCHEMA)
    ).write_parquet(analysis_dir / "anomaly_events.parquet")

    if events is not None:
        if events:
            pl.DataFrame(events).write_parquet(bundle_dir / "events.parquet")
        else:
            pl.DataFrame(
                schema={
                    "event_id": pl.Utf8,
                    "topic": pl.Utf8,
                    "event_type": pl.Utf8,
                    "domain": pl.Utf8,
                    "severity": pl.Utf8,
                }
            ).write_parquet(bundle_dir / "events.parquet")

    inc_doc = {"schema_version": 1, "incidents": incidents or []}
    (bundle_dir / "incidents.json").write_text(json.dumps(inc_doc), encoding="utf-8")

    meta = {
        "schema_version": 1,
        "dataset_id": dataset_id,
        "name": name,
        "analysis_id": analysis_id,
        "status": status,
        "analysis_path": analysis_rel,
        "source_input": f"/secret/input/{bag_id}.bag",
        "duration_s": duration_s,
        "message_count": summary["message_count"],
        "incident_count": len(incidents or []),
    }
    (bundle_dir / "metadata.json").write_text(json.dumps(meta), encoding="utf-8")
    return bundle_dir, meta


def test_compare_bundles_validates_schema_and_is_strictly_path_free(tmp_path: Path) -> None:
    topics = [
        {
            "topic": "/odom",
            "message_count": 100,
            "mean_rate_hz": 50.0,
            "max_inter_message_gap_s": 0.02,
            "status": "ok",
        },
        {
            "topic": "/imu",
            "message_count": 200,
            "mean_rate_hz": 100.0,
            "max_inter_message_gap_s": 0.01,
            "status": "ok",
        },
    ]
    metrics = [
        {
            "domain": "odometry",
            "topic": "/odom",
            "metric": "distance_traveled",
            "value": 10.0,
            "unit": "m",
            "status": "ok",
        }
    ]
    b_dir, b_meta = _write_bundle(
        tmp_path / "base_bundle",
        dataset_id="run_base",
        name="Baseline Run",
        analysis_id="a" * 32,
        bag_id="bag_base",
        topics=topics,
        domain_metrics=metrics,
    )
    c_dir, c_meta = _write_bundle(
        tmp_path / "cand_bundle",
        dataset_id="run_cand",
        name="Candidate Run",
        analysis_id="b" * 32,
        bag_id="bag_cand",
        topics=[
            *topics,
            {
                "topic": "/diagnostics",
                "message_count": 10,
                "mean_rate_hz": 10.0,
                "max_inter_message_gap_s": 0.1,
                "status": "ok",
            },
        ],
        domain_metrics=metrics,
    )

    result = compare_bundles(b_dir, b_meta, c_dir, c_meta)
    _validator().validate(result)
    _assert_no_forbidden_keys(result)

    serialized = json.dumps(result, allow_nan=False)
    assert str(tmp_path) not in serialized
    assert "/secret/" not in serialized
    assert "analysis/bags" not in serialized

    assert result["comparison_version"] == COMPARISON_VERSION
    assert result["status"] == "PASS"
    assert result["comparability"]["comparable"] is True
    assert result["baseline"]["bag_id"] == "bag_base"
    assert result["candidate"]["bag_id"] == "bag_cand"
    assert len(result["topics"]["added"]) == 1
    assert result["topics"]["added"][0]["topic"] == "/diagnostics"

    md = render_comparison_markdown(result)
    assert str(tmp_path) not in md
    assert "/secret/" not in md
    assert "**PASS**" in md
    assert "Baseline Run" in md
    assert "Candidate Run" in md


def test_compare_bundles_semantic_incident_grouping_and_rate_normalization(tmp_path: Path) -> None:
    topics = [
        {
            "topic": "/camera/depth",
            "message_count": 100,
            "mean_rate_hz": 30.0,
            "max_inter_message_gap_s": 0.035,
            "status": "ok",
        }
    ]
    base_events = [
        {
            "event_id": "eb1",
            "topic": "/camera/depth",
            "domain": "timing",
            "event_type": "recorded_gap",
            "severity": "warn",
        },
        {
            "event_id": "eb2",
            "topic": "/camera/depth",
            "domain": "timing",
            "event_type": "recorded_gap",
            "severity": "warn",
        },
        {
            "event_id": "eb3",
            "topic": "/camera/depth",
            "domain": "image",
            "event_type": "dark_frames",
            "severity": "warn",
        },
    ]
    base_incidents = [
        {
            "incident_id": "inc_base_2",
            "family": "recorded_gap",
            "title": "Recorded delivery gap",
            "topics": ["/camera/depth"],
            "severity": ["warn"],
            "start_s": 25.0,
            "end_s": 25.2,
            "member_event_ids": ["eb2"],
        },
        {
            "incident_id": "inc_base_1",
            "family": "recorded_gap",
            "title": "Recorded delivery gap",
            "topics": ["/camera/depth"],
            "severity": ["warn"],
            "start_s": 5.0,
            "end_s": 5.2,
            "member_event_ids": ["eb1"],
        },
        {
            "incident_id": "inc_base_dark",
            "family": "image_content",
            "title": "Image content warning",
            "topics": ["/camera/depth"],
            "severity": ["warn"],
            "start_s": 12.0,
            "end_s": 12.5,
            "member_event_ids": ["eb3"],
        },
    ]

    cand_events = [
        {
            "event_id": f"ec{i}",
            "topic": "/camera/depth",
            "domain": "timing",
            "event_type": "recorded_gap",
            "severity": "warn",
        }
        for i in range(4)
    ] + [
        {
            "event_id": "ec_new",
            "topic": "/camera/depth",
            "domain": "image",
            "event_type": "low_sharpness",
            "severity": "error",
        }
    ]
    cand_incidents = [
        {
            "incident_id": f"inc_cand_{i}",
            "family": "recorded_gap",
            "title": "Recorded delivery gap",
            "topics": ["/camera/depth"],
            "severity": ["warn"],
            "start_s": 10.0 * (i + 1),
            "end_s": 10.0 * (i + 1) + 0.1,
            "member_event_ids": [f"ec{i}"],
        }
        for i in range(4)
    ] + [
        {
            "incident_id": "inc_cand_blur",
            "family": "image_content",
            "title": "Image content warning",
            "topics": ["/camera/depth"],
            "severity": ["warn", "error"],
            "start_s": 42.0,
            "end_s": 43.0,
            "member_event_ids": ["ec_new"],
        }
    ]

    # Candidate is 2x longer (120s vs 60s) with 2x raw gap incidents -> identical 2.0/min rate!
    b_dir, b_meta = _write_bundle(
        tmp_path / "base",
        dataset_id="base_60s",
        name="Base 60s",
        analysis_id="1" * 32,
        bag_id="base_bag",
        duration_s=60.0,
        topics=topics,
        events=base_events,
        incidents=base_incidents,
    )
    c_dir, c_meta = _write_bundle(
        tmp_path / "cand",
        dataset_id="cand_120s",
        name="Cand 120s",
        analysis_id="2" * 32,
        bag_id="cand_bag",
        duration_s=120.0,
        topics=topics,
        events=cand_events,
        incidents=cand_incidents,
    )

    result = compare_bundles(b_dir, b_meta, c_dir, c_meta)
    _validator().validate(result)

    groups = result["incidents"]["groups"]
    # Order: new -> increased -> resolved
    assert [g["change"] for g in groups] == ["new", "increased", "resolved"]

    new_group = groups[0]
    assert new_group["event_type"] == "low_sharpness"
    assert new_group["severity"] == "error"
    assert new_group["baseline_sample"] is None
    assert new_group["candidate_sample"]["incident_id"] == "inc_cand_blur"

    gap_group = groups[1]
    assert gap_group["family"] == "recorded_gap"
    assert gap_group["baseline_count"] == 2
    assert gap_group["candidate_count"] == 4
    assert gap_group["count_delta"] == 2
    assert gap_group["baseline_rate_per_min"] == pytest.approx(2.0)
    assert gap_group["candidate_rate_per_min"] == pytest.approx(2.0)
    assert gap_group["rate_delta_per_min"] == pytest.approx(0.0)
    # Earliest incident selected deterministically as sample
    assert gap_group["baseline_sample"]["incident_id"] == "inc_base_1"
    assert gap_group["candidate_sample"]["incident_id"] == "inc_cand_0"

    resolved_group = groups[2]
    assert resolved_group["event_type"] == "dark_frames"
    assert resolved_group["baseline_count"] == 1
    assert resolved_group["candidate_count"] == 0
    assert resolved_group["candidate_sample"] is None

    assert result["counts"]["baseline_incidents"] == 3
    assert result["counts"]["candidate_incidents"] == 5
    assert result["counts"]["incident_count_delta"] == 2
    assert result["counts"]["new_incident_groups"] == 1
    assert result["counts"]["resolved_incident_groups"] == 1

    # Duration ratio outside [0.5, 2.0] triggers explicit comparability warning
    c_meta_long = dict(c_meta, duration_s=180.0)
    long_result = compare_bundles(b_dir, b_meta, c_dir, c_meta_long)
    _validator().validate(long_result)
    assert long_result["comparability"]["duration_ratio"] == pytest.approx(3.0)
    assert any("per-minute" in w for w in long_result["comparability"]["warnings"])


def test_compare_bundles_inconclusive_when_no_matched_topics(tmp_path: Path) -> None:
    b_dir, b_meta = _write_bundle(
        tmp_path / "robot_a",
        dataset_id="robot_a",
        name="Camera Robot",
        analysis_id="a" * 32,
        bag_id="bag_a",
        topics=[
            {
                "topic": "/camera/rgb/image_raw",
                "message_count": 30,
                "mean_rate_hz": 30.0,
                "max_inter_message_gap_s": 0.035,
                "status": "ok",
            }
        ],
    )
    c_dir, c_meta = _write_bundle(
        tmp_path / "robot_b",
        dataset_id="robot_b",
        name="Lidar Robot",
        analysis_id="b" * 32,
        bag_id="bag_b",
        topics=[
            {
                "topic": "/lidar/scan",
                "message_count": 20,
                "mean_rate_hz": 10.0,
                "max_inter_message_gap_s": 0.1,
                "status": "ok",
            }
        ],
    )

    result = compare_bundles(b_dir, b_meta, c_dir, c_meta)
    _validator().validate(result)
    assert result["status"] == "INCONCLUSIVE"
    assert result["comparability"]["comparable"] is False
    assert result["comparability"]["shared_topic_ratio"] == pytest.approx(0.0)
    assert any("inconclusive" in r.lower() for r in result["reasons"])
    assert any("inconclusive" in w.lower() for w in result["comparability"]["warnings"])


def test_compare_bundles_detects_regressions_and_sanitizes_markdown(tmp_path: Path) -> None:
    b_dir, b_meta = _write_bundle(
        tmp_path / "base",
        dataset_id="base_run",
        name="Run | A `baseline`",
        analysis_id="a" * 32,
        bag_id="bag_a",
        status="limited",
        topics=[
            {
                "topic": "/odom",
                "message_count": 50,
                "mean_rate_hz": 50.0,
                "max_inter_message_gap_s": 0.02,
                "status": "ok",
            },
            {
                "topic": "/camera",
                "message_count": 30,
                "mean_rate_hz": 30.0,
                "max_inter_message_gap_s": 0.033,
                "status": "ok",
            },
        ],
        domain_metrics=[
            {
                "domain": "odometry",
                "topic": "/odom",
                "metric": "max_pose_jump",
                "value": 0.1,
                "unit": "m",
                "status": "ok",
            }
        ],
        anomalies=[
            {"topic": "/odom", "event_type": "pose_jump", "severity": "warn"},
            {"topic": "/imu", "event_type": "accel_spike", "severity": "warn"},
        ],
    )
    c_dir, c_meta = _write_bundle(
        tmp_path / "cand",
        dataset_id="cand_run",
        name="Run | B\ncandidate",
        analysis_id="b" * 32,
        bag_id="bag_b",
        topics=[
            {
                "topic": "/odom",
                "message_count": 20,
                "mean_rate_hz": 20.0,
                "max_inter_message_gap_s": 0.12,
                "status": "warn",
            }
        ],
        domain_metrics=[
            {
                "domain": "odometry",
                "topic": "/odom",
                "metric": "max_pose_jump",
                "value": 1.5,
                "unit": "m",
                "status": "error",
            }
        ],
        anomalies=[
            {"topic": "/odom", "event_type": "pose_jump", "severity": "warn"},
            {"topic": "/odom", "event_type": "pose_jump", "severity": "warn"},
            {"topic": "/lidar", "event_type": "empty_scan", "severity": "error"},
        ],
    )

    result = compare_bundles(b_dir, b_meta, c_dir, c_meta)
    _validator().validate(result)
    _assert_no_forbidden_keys(result)

    assert result["status"] == "REGRESSION"
    assert len(result["topics"]["missing"]) == 1
    assert result["topics"]["missing"][0]["topic"] == "/camera"
    assert len(result["anomalies"]["new"]) == 1
    assert len(result["anomalies"]["resolved"]) == 1
    assert len(result["anomalies"]["changed"]) == 1
    assert len(result["domain_metrics"]["degraded"]) == 1
    assert any("limited" in w for w in result["comparability"]["warnings"])

    md = render_comparison_markdown(result)
    assert "**REGRESSION**" in md
    assert "## Comparability Warnings" in md
    assert "## Missing Topics" in md
    assert "## Topic Deltas" in md
    assert "## Degraded Domain Metrics" in md
    assert str(tmp_path) not in md
    assert r"\|" in md


def test_compare_bundles_rejects_path_traversal(tmp_path: Path) -> None:
    b_dir, b_meta = _write_bundle(
        tmp_path / "base",
        dataset_id="base",
        name="Base",
        analysis_id="a" * 32,
        bag_id="bag_a",
        topics=[],
    )
    bad_rel = dict(b_meta, analysis_path="../../outside")
    with pytest.raises(ValueError, match="escapes bundle directory"):
        compare_bundles(b_dir, bad_rel, b_dir, b_meta)

    bad_abs = dict(b_meta, analysis_path="/tmp/outside")
    with pytest.raises(ValueError, match="must be relative"):
        compare_bundles(b_dir, bad_abs, b_dir, b_meta)


def test_compare_bundles_errors_do_not_expose_filesystem_paths(tmp_path: Path) -> None:
    b_dir, b_meta = _write_bundle(
        tmp_path / "base",
        dataset_id="base",
        name="Base",
        analysis_id="a" * 32,
        bag_id="bag_a",
        topics=[{"topic": "/odom", "message_count": 10, "mean_rate_hz": 10.0}],
    )
    c_dir, c_meta = _write_bundle(
        tmp_path / "cand",
        dataset_id="cand",
        name="Cand",
        analysis_id="b" * 32,
        bag_id="bag_b",
        topics=[{"topic": "/odom", "message_count": 10, "mean_rate_hz": 10.0}],
    )
    (c_dir / c_meta["analysis_path"] / "topic_health.parquet").write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="candidate topic_health.parquet") as exc_info:
        compare_bundles(b_dir, b_meta, c_dir, c_meta)
    assert str(tmp_path) not in str(exc_info.value)

    (c_dir / c_meta["analysis_path"] / "domain_metrics.parquet").write_bytes(b"corrupt")
    (c_dir / c_meta["analysis_path"] / "topic_health.parquet").write_bytes(
        (b_dir / b_meta["analysis_path"] / "topic_health.parquet").read_bytes()
    )
    # Restore matching bag_id on topic_health by rewriting valid parquet for cand
    pl.read_parquet(b_dir / b_meta["analysis_path"] / "topic_health.parquet").with_columns(
        pl.lit("bag_b").alias("bag_id")
    ).write_parquet(c_dir / c_meta["analysis_path"] / "topic_health.parquet")
    with pytest.raises(ValueError, match="candidate domain_metrics.parquet") as exc_info2:
        compare_bundles(b_dir, b_meta, c_dir, c_meta)
    assert str(tmp_path) not in str(exc_info2.value)


def test_compare_bundles_on_real_tum_rgbd_bundles() -> None:
    inv_root = REPO_ROOT / "data" / "investigations"
    sitting_latest = inv_root / "tum_rgbd_sitting_xyz" / "latest.json"
    walking_latest = inv_root / "tum_rgbd_walking_xyz" / "latest.json"
    if not (sitting_latest.is_file() and walking_latest.is_file()):
        pytest.skip("Real TUM RGB-D investigation bundles not present")

    b_aid = json.loads(sitting_latest.read_text("utf-8"))["analysis_id"]
    c_aid = json.loads(walking_latest.read_text("utf-8"))["analysis_id"]
    b_dir = inv_root / "tum_rgbd_sitting_xyz" / b_aid
    c_dir = inv_root / "tum_rgbd_walking_xyz" / c_aid
    b_meta = json.loads((b_dir / "metadata.json").read_text("utf-8"))
    c_meta = json.loads((c_dir / "metadata.json").read_text("utf-8"))

    result = compare_bundles(b_dir, b_meta, c_dir, c_meta)
    _validator().validate(result)
    _assert_no_forbidden_keys(result)

    serialized = json.dumps(result, allow_nan=False)
    assert str(REPO_ROOT) not in serialized
    assert result["comparability"]["comparable"] is True
    assert result["counts"]["matched_topics"] > 0
    assert len(result["incidents"]["groups"]) > 0

    md = render_comparison_markdown(result)
    assert str(REPO_ROOT) not in md
    assert "## Semantic Incident Group Deltas" in md


def test_compare_bundles_inconclusive_when_only_zero_message_topic_is_shared(
    tmp_path: Path,
) -> None:
    b_dir, b_meta = _write_bundle(
        tmp_path / "base_zero_common",
        dataset_id="base_zero_common",
        name="Base Robot",
        analysis_id="a" * 32,
        bag_id="bag_a",
        topics=[
            {
                "topic": "/camera/rgb",
                "message_count": 30,
                "mean_rate_hz": 30.0,
                "max_inter_message_gap_s": 0.035,
                "status": "ok",
            },
            {
                "topic": "/common",
                "message_count": 0,
                "mean_rate_hz": None,
                "max_inter_message_gap_s": None,
                "status": "empty",
            },
        ],
    )
    c_dir, c_meta = _write_bundle(
        tmp_path / "cand_zero_common",
        dataset_id="cand_zero_common",
        name="Candidate Robot",
        analysis_id="b" * 32,
        bag_id="bag_b",
        topics=[
            {
                "topic": "/lidar/scan",
                "message_count": 20,
                "mean_rate_hz": 10.0,
                "max_inter_message_gap_s": 0.1,
                "status": "ok",
            },
            {
                "topic": "/common",
                "message_count": 0,
                "mean_rate_hz": None,
                "max_inter_message_gap_s": None,
                "status": "empty",
            },
        ],
    )

    result = compare_bundles(b_dir, b_meta, c_dir, c_meta)
    _validator().validate(result)
    assert result["comparability"]["comparable"] is False
    assert result["comparability"]["shared_topic_ratio"] == pytest.approx(0.0)
    assert result["status"] == "INCONCLUSIVE"
    assert any("inconclusive" in r.lower() for r in result["reasons"])


def test_compare_bundles_incident_semantic_key_prefers_detector_member_topic(
    tmp_path: Path,
) -> None:
    topics = [
        {
            "topic": "/odom",
            "message_count": 100,
            "mean_rate_hz": 50.0,
            "max_inter_message_gap_s": 0.02,
            "status": "ok",
        },
        {
            "topic": "/robot/cmd_vel",
            "message_count": 100,
            "mean_rate_hz": 50.0,
            "max_inter_message_gap_s": 0.02,
            "status": "ok",
        },
    ]
    b_dir, b_meta = _write_bundle(
        tmp_path / "base_cmd",
        dataset_id="base_cmd",
        name="Base Command",
        analysis_id="1" * 32,
        bag_id="bag_1",
        topics=topics,
        events=[],
        incidents=[],
    )
    c_dir, c_meta = _write_bundle(
        tmp_path / "cand_cmd",
        dataset_id="cand_cmd",
        name="Candidate Command",
        analysis_id="2" * 32,
        bag_id="bag_2",
        topics=topics,
        events=[
            {
                "event_id": "ev_cmd_1",
                "topic": "/robot/cmd_vel",
                "domain": "command",
                "event_type": "command_without_motion",
                "severity": "warn",
            }
        ],
        incidents=[
            {
                "incident_id": "inc_cmd_1",
                "family": "motion_disagreement",
                "title": "Velocity command without observed motion",
                "topics": ["/odom", "/robot/cmd_vel"],
                "severity": ["warn"],
                "start_s": 4.0,
                "end_s": 6.0,
                "member_event_ids": ["ev_cmd_1"],
            }
        ],
    )

    result = compare_bundles(b_dir, b_meta, c_dir, c_meta)
    _validator().validate(result)
    assert len(result["incidents"]["groups"]) == 1
    group = result["incidents"]["groups"][0]
    assert group["event_type"] == "command_without_motion"
    assert group["topic"] == "/robot/cmd_vel"
