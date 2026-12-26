from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import polars as pl
import pytest
from rosbags.rosbag2 import StoragePlugin
from rosbags.typesys import Stores, get_typestore

from ros_telemetry_analytics.analysis import TOPIC_HEALTH_SCHEMA, compute_topic_health
from ros_telemetry_analytics.config import PACKAGED_CONFIG_PATH, AnalyticsConfig
from ros_telemetry_analytics.diff import compare_recordings, render_diff_markdown
from ros_telemetry_analytics.domain_analysis import EVENT_SCHEMA, METRIC_SCHEMA

SCHEMA_PATH = Path(__file__).resolve().parents[1] / "schemas" / "bag-diff-v1.schema.json"


def _validator() -> jsonschema.Draft202012Validator:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(schema)
    return jsonschema.Draft202012Validator(schema)


def _write_analyzed_dir(
    directory: Path,
    *,
    bag_id: str,
    topics: list[dict],
    domain_metrics: list[dict] | None = None,
    anomalies: list[dict] | None = None,
    health_status: str = "ok",
    domain_status: str = "ok",
) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    summary = {
        "schema_version": 1,
        "pipeline_status": "success",
        "bag_id": bag_id,
        "source_path": f"/data/{bag_id}.mcap",
        "message_count": sum(int(row["message_count"]) for row in topics),
        "topic_count": len(topics),
        "health_status": health_status,
        "domain_analysis": {"status": domain_status, "event_count": len(anomalies or [])},
    }
    (directory / "summary.json").write_text(json.dumps(summary), encoding="utf-8")

    topic_rows = [
        {
            "bag_id": bag_id,
            "topic": row["topic"],
            "message_count": row["message_count"],
            "first_timestamp_ns": 1_000_000_000 if row["message_count"] else None,
            "last_timestamp_ns": 2_000_000_000 if row["message_count"] else None,
            "duration_s": 1.0 if row["message_count"] else None,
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
    ).write_parquet(directory / "topic_health.parquet")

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
    ).write_parquet(directory / "domain_metrics.parquet")

    event_rows = [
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
        pl.DataFrame(event_rows, schema=EVENT_SCHEMA)
        if event_rows
        else pl.DataFrame(schema=EVENT_SCHEMA)
    ).write_parquet(directory / "anomaly_events.parquet")
    return directory


def test_compare_identical_analyzed_dirs_passes_and_validates_schema(tmp_path: Path) -> None:
    topics = [
        {
            "topic": "/odom",
            "message_count": 50,
            "mean_rate_hz": 50.0,
            "max_inter_message_gap_s": 0.022,
            "status": "ok",
        },
        {
            "topic": "/imu",
            "message_count": 100,
            "mean_rate_hz": 100.0,
            "max_inter_message_gap_s": 0.012,
            "status": "ok",
        },
    ]
    metrics = [
        {
            "domain": "odometry",
            "topic": "/odom",
            "metric": "distance_traveled",
            "value": 12.5,
            "unit": "m",
            "status": "ok",
        }
    ]
    base = _write_analyzed_dir(
        tmp_path / "base", bag_id="base", topics=topics, domain_metrics=metrics
    )
    cand = _write_analyzed_dir(
        tmp_path / "cand",
        bag_id="cand",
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
    out = tmp_path / "diff_out"

    result = compare_recordings(base, cand, output_dir=out)

    assert result["schema_version"] == 1
    assert result["status"] == "PASS"
    assert result["reasons"] == []
    assert result["topics"]["missing_in_candidate"] == []
    assert result["topics"]["added_in_candidate"] == ["/diagnostics"]
    assert result["counts"]["regressed_topics"] == 0

    diff_json = json.loads((out / "diff.json").read_text(encoding="utf-8"))
    _validator().validate(diff_json)

    markdown = (out / "diff_report.md").read_text(encoding="utf-8")
    assert "**PASS**" in markdown
    assert "## Summary" in markdown


def test_compare_detects_missing_rate_gap_status_anomaly_and_metric_regressions(
    tmp_path: Path,
) -> None:
    base = _write_analyzed_dir(
        tmp_path / "base",
        bag_id="base",
        topics=[
            {
                "topic": "/camera",
                "message_count": 30,
                "mean_rate_hz": 30.0,
                "max_inter_message_gap_s": 0.035,
                "status": "ok",
            },
            {
                "topic": "/zeroed",
                "message_count": 20,
                "mean_rate_hz": 20.0,
                "max_inter_message_gap_s": 0.05,
                "status": "ok",
            },
            {
                "topic": "/lidar",
                "message_count": 40,
                "mean_rate_hz": 20.0,
                "max_inter_message_gap_s": 0.05,
                "status": "ok",
            },
            {
                "topic": "/odom",
                "message_count": 50,
                "mean_rate_hz": 50.0,
                "max_inter_message_gap_s": 0.02,
                "status": "warn",
            },
        ],
        domain_metrics=[
            {
                "domain": "odometry",
                "topic": "/odom",
                "metric": "max_pose_jump",
                "value": 0.2,
                "unit": "m",
                "status": "ok",
            },
            {
                "domain": "images",
                "topic": "/camera",
                "metric": "mean_depth",
                "value": float("nan"),
                "unit": "m",
                "status": "ok",
            },
        ],
        anomalies=[
            {"topic": "/odom", "event_type": "pose_jump", "severity": "warn"},
            {"topic": "/imu", "event_type": "accel_spike", "severity": "warn"},
        ],
    )
    cand = _write_analyzed_dir(
        tmp_path / "cand",
        bag_id="cand",
        topics=[
            # /camera completely absent -> missing_in_candidate
            {
                "topic": "/zeroed",
                "message_count": 0,
                "mean_rate_hz": None,
                "max_inter_message_gap_s": None,
                "status": "error",
            },
            {
                "topic": "/lidar",
                "message_count": 25,
                "mean_rate_hz": 12.0,  # 40% drop > 20%
                "max_inter_message_gap_s": 0.14,  # 140ms > 50ms * 1.5 and delta 90ms >= 25ms
                "status": "ok",
            },
            {
                "topic": "/odom",
                "message_count": 50,
                "mean_rate_hz": 50.0,
                "max_inter_message_gap_s": 0.02,
                "status": "error",  # degraded warn -> error
            },
        ],
        domain_metrics=[
            {
                "domain": "odometry",
                "topic": "/odom",
                "metric": "max_pose_jump",
                "value": 1.8,
                "unit": "m",
                "status": "warn",  # degraded ok -> warn
            },
            {
                "domain": "images",
                "topic": "/camera",
                "metric": "mean_depth",
                "value": None,
                "unit": "m",
                "status": "ok",
            },
        ],
        anomalies=[
            {"topic": "/odom", "event_type": "pose_jump", "severity": "warn"},
            {"topic": "/odom", "event_type": "pose_jump", "severity": "warn"},
            {"topic": "/lidar", "event_type": "empty_scan", "severity": "error"},
        ],
    )
    out = tmp_path / "diff_out"
    result = compare_recordings(base, cand, output_dir=out)

    assert result["status"] == "REGRESSION"
    assert result["topics"]["missing_in_candidate"] == ["/camera", "/zeroed"]

    matched_by_topic = {row["topic"]: row for row in result["topics"]["matched"]}
    assert matched_by_topic["/lidar"]["regressed"] is True
    assert matched_by_topic["/lidar"]["rate_delta_ratio"] == pytest.approx(-0.4)
    assert matched_by_topic["/lidar"]["gap_ratio"] == pytest.approx(2.8)
    assert matched_by_topic["/odom"]["regressed"] is True
    assert any("status degraded" in reason for reason in matched_by_topic["/odom"]["reasons"])

    assert result["anomalies"]["baseline_total"] == 2
    assert result["anomalies"]["candidate_total"] == 3
    assert result["anomalies"]["net_delta"] == 1
    assert len(result["anomalies"]["new_anomalies"]) == 2
    assert result["anomalies"]["resolved_anomalies"] == [
        {
            "topic": "/imu",
            "event_type": "accel_spike",
            "severity": "warn",
            "baseline_count": 1,
            "candidate_count": 0,
            "delta": -1,
        }
    ]

    metrics_by_key = {
        (row["domain"], row["topic"], row["metric_name"]): row for row in result["domain_metrics"]
    }
    assert metrics_by_key[("odometry", "/odom", "max_pose_jump")]["status_degraded"] is True
    assert metrics_by_key[("odometry", "/odom", "max_pose_jump")]["delta"] == pytest.approx(1.6)
    # NaN / None handled safely without NaN in JSON
    nan_metric = metrics_by_key[("images", "/camera", "mean_depth")]
    assert nan_metric["baseline_value"] is None
    assert nan_metric["candidate_value"] is None
    assert nan_metric["delta"] is None

    diff_text = (out / "diff.json").read_text(encoding="utf-8")
    assert "NaN" not in diff_text
    _validator().validate(json.loads(diff_text))

    md = render_diff_markdown(result)
    assert "**REGRESSION**" in md
    assert "## Missing Topics" in md
    assert "## Regressed Topics" in md
    assert "## New or Increased Anomalies" in md
    assert "## Degraded Domain Metrics" in md
    assert "/camera" in md
    assert "/lidar" in md


def test_compare_ignores_tiny_jitter_gap_below_min_gap_increase_ms(tmp_path: Path) -> None:
    base = _write_analyzed_dir(
        tmp_path / "base",
        bag_id="base",
        topics=[
            {
                "topic": "/imu",
                "message_count": 100,
                "mean_rate_hz": 500.0,
                "max_inter_message_gap_s": 0.002,  # 2 ms
                "status": "ok",
            }
        ],
    )
    cand = _write_analyzed_dir(
        tmp_path / "cand",
        bag_id="cand",
        topics=[
            {
                "topic": "/imu",
                "message_count": 100,
                "mean_rate_hz": 495.0,
                "max_inter_message_gap_s": 0.004,  # 4 ms -> 2.0x > 1.5x, but delta 2ms < 25ms
                "status": "ok",
            }
        ],
    )

    result = compare_recordings(base, cand)
    assert result["status"] == "PASS"
    assert result["topics"]["matched"][0]["gap_ratio"] == pytest.approx(2.0)
    assert result["topics"]["matched"][0]["regressed"] is False


def test_compare_raw_ros_recordings_end_to_end(tmp_path: Path, write_serialized_bag) -> None:
    typestore = get_typestore(Stores.ROS2_HUMBLE)
    StringMsg = typestore.types["std_msgs/msg/String"]

    base_bag = write_serialized_bag(
        tmp_path / "baseline_bag",
        [("/chatter", StringMsg(data=f"m{i}"), 1_000_000_000 + i * 50_000_000) for i in range(20)],
        storage_plugin=StoragePlugin.MCAP,
    )
    # Candidate bag has a big 200ms gap and lower rate -> REGRESSION
    cand_timestamps = [1_000_000_000 + i * 100_000_000 for i in range(10)]
    cand_timestamps[-1] += 250_000_000
    cand_bag = write_serialized_bag(
        tmp_path / "candidate_bag",
        [("/chatter", StringMsg(data=f"m{i}"), ts) for i, ts in enumerate(cand_timestamps)],
        storage_plugin=StoragePlugin.MCAP,
    )

    out = tmp_path / "raw_diff"
    result = compare_recordings(base_bag, cand_bag, output_dir=out)

    assert result["baseline"]["input_kind"] == "raw_recording"
    assert result["candidate"]["input_kind"] == "raw_recording"
    assert result["status"] == "REGRESSION"
    assert result["topics"]["matched"][0]["regressed"] is True
    _validator().validate(json.loads((out / "diff.json").read_text(encoding="utf-8")))


def test_compare_rejects_invalid_inputs_and_thresholds(tmp_path: Path, write_bag) -> None:
    valid = _write_analyzed_dir(tmp_path / "valid", bag_id="ok", topics=[])

    with pytest.raises(ValueError, match="does not exist"):
        compare_recordings(tmp_path / "missing", valid)

    incomplete = tmp_path / "incomplete"
    incomplete.mkdir()
    (incomplete / "summary.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="missing required artifact"):
        compare_recordings(incomplete, valid)

    empty_dir = tmp_path / "empty_dir"
    empty_dir.mkdir()
    with pytest.raises(ValueError, match="exactly 1 ROS recording"):
        compare_recordings(empty_dir, valid)

    multi_dir = tmp_path / "multi_dir"
    write_bag(multi_dir / "bag1", [("/a", "std_msgs/msg/String", 1_000_000_000)])
    write_bag(multi_dir / "bag2", [("/a", "std_msgs/msg/String", 1_000_000_000)])
    with pytest.raises(ValueError, match="exactly 1 ROS recording"):
        compare_recordings(multi_dir, valid)

    with pytest.raises(ValueError, match="rate_drop_ratio_warn"):
        compare_recordings(valid, valid, rate_drop_ratio_warn=-0.1)
    with pytest.raises(ValueError, match="gap_increase_ratio_warn"):
        compare_recordings(valid, valid, gap_increase_ratio_warn=0.0)
    with pytest.raises(ValueError, match="min_gap_increase_ms"):
        compare_recordings(valid, valid, min_gap_increase_ms=float("nan"))


def test_render_diff_markdown_keeps_code_spans_clean_and_escapes_table_pipes() -> None:
    diff = {
        "status": "REGRESSION",
        "baseline": {"bag_id": "warehouse_run_17__12345678"},
        "candidate": {"bag_id": "warehouse_run_18__abcdef01"},
        "counts": {
            "missing_topics": 1,
            "added_topics": 0,
            "matched_topics": 1,
            "regressed_topics": 1,
            "baseline_anomalies": 0,
            "candidate_anomalies": 1,
            "new_anomaly_groups": 1,
            "resolved_anomaly_groups": 0,
            "degraded_domain_metrics": 1,
        },
        "reasons": ["Topic /camera/image_raw: rate dropped"],
        "topics": {
            "missing_in_candidate": ["/camera/image_raw"],
            "matched": [
                {
                    "topic": "/sensor/scan_2d|pipe\nbreak",
                    "baseline_rate_hz": 20.0,
                    "candidate_rate_hz": 10.0,
                    "baseline_max_gap_ms": 50.0,
                    "candidate_max_gap_ms": 150.0,
                    "baseline_status": "ok",
                    "candidate_status": "warn",
                    "regressed": True,
                    "reasons": ["rate dropped 50%"],
                }
            ],
        },
        "anomalies": {
            "new_anomalies": [
                {
                    "topic": "/imu/data_raw`tick",
                    "event_type": "header_stamp_skew",
                    "severity": "warn",
                    "baseline_count": 0,
                    "candidate_count": 1,
                    "delta": 1,
                }
            ]
        },
        "domain_metrics": [
            {
                "domain": "odometry",
                "topic": "/odom_filtered",
                "metric_name": "max_pose_jump",
                "baseline_value": 0.1,
                "candidate_value": 1.2,
                "baseline_status": "ok",
                "candidate_status": "warn",
                "status_degraded": True,
            }
        ],
    }

    md = render_diff_markdown(diff)
    assert "`warehouse_run_17__12345678`" in md
    assert "`/camera/image_raw`" in md
    assert "`/odom_filtered`" in md
    assert r"\_" not in md.split("## Summary")[0]
    assert "`/sensor/scan_2d\\|pipe break`" in md
    assert "``/imu/data_raw`tick``" in md


def test_compare_rejects_inconsistent_analyzed_artifacts(tmp_path: Path) -> None:
    topics = [
        {
            "topic": "/odom",
            "message_count": 50,
            "mean_rate_hz": 50.0,
            "max_inter_message_gap_s": 0.02,
            "status": "ok",
        }
    ]
    valid = _write_analyzed_dir(tmp_path / "valid", bag_id="bag_ok", topics=topics)

    # 1. Failed pipeline_status
    failed_dir = _write_analyzed_dir(tmp_path / "failed", bag_id="bag_bad", topics=topics)
    summary = json.loads((failed_dir / "summary.json").read_text(encoding="utf-8"))
    summary["pipeline_status"] = "failed"
    (failed_dir / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    with pytest.raises(ValueError, match="pipeline_status"):
        compare_recordings(valid, failed_dir)

    # 2. Mismatched bag_id between summary.json and Parquet rows
    mismatch_bag_dir = _write_analyzed_dir(tmp_path / "mismatch_bag", bag_id="bag_a", topics=topics)
    summary = json.loads((mismatch_bag_dir / "summary.json").read_text(encoding="utf-8"))
    summary["bag_id"] = "bag_b"
    (mismatch_bag_dir / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    with pytest.raises(ValueError, match="bag_id"):
        compare_recordings(valid, mismatch_bag_dir)

    # 3. Mismatched message_count
    mismatch_msg_dir = _write_analyzed_dir(
        tmp_path / "mismatch_msg", bag_id="bag_msg", topics=topics
    )
    summary = json.loads((mismatch_msg_dir / "summary.json").read_text(encoding="utf-8"))
    summary["message_count"] = 999
    (mismatch_msg_dir / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    with pytest.raises(ValueError, match="message_count"):
        compare_recordings(valid, mismatch_msg_dir)

    # 4. Mismatched topic_count
    mismatch_topic_dir = _write_analyzed_dir(
        tmp_path / "mismatch_topic", bag_id="bag_topic", topics=topics
    )
    summary = json.loads((mismatch_topic_dir / "summary.json").read_text(encoding="utf-8"))
    summary["topic_count"] = 3
    (mismatch_topic_dir / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    with pytest.raises(ValueError, match="topic_count"):
        compare_recordings(valid, mismatch_topic_dir)

    # 5. Negative message_count in topic_health.parquet
    neg_dir = _write_analyzed_dir(
        tmp_path / "neg_msg",
        bag_id="bag_neg",
        topics=[
            {
                "topic": "/odom",
                "message_count": -1,
                "mean_rate_hz": None,
                "max_inter_message_gap_s": None,
                "status": "error",
            }
        ],
    )
    with pytest.raises(ValueError, match="invalid message_count"):
        compare_recordings(valid, neg_dir)


def test_compare_detects_loss_of_previously_measurable_topic_rate(tmp_path: Path) -> None:
    base = _write_analyzed_dir(
        tmp_path / "base_warn",
        bag_id="base",
        topics=[
            {
                "topic": "/odom",
                "message_count": 50,
                "mean_rate_hz": 10.0,
                "max_inter_message_gap_s": 0.12,
                "status": "warn",
            }
        ],
    )
    cand = _write_analyzed_dir(
        tmp_path / "cand_single",
        bag_id="cand",
        topics=[
            {
                "topic": "/odom",
                "message_count": 1,
                "mean_rate_hz": None,
                "max_inter_message_gap_s": None,
                "status": "warn",
            }
        ],
    )

    result = compare_recordings(base, cand)
    assert result["status"] == "REGRESSION"
    assert result["counts"]["regressed_topics"] == 1
    matched = result["topics"]["matched"][0]
    assert matched["topic"] == "/odom"
    assert matched["regressed"] is True
    assert matched["candidate_rate_hz"] is None
    assert any("rate became unmeasurable" in reason for reason in matched["reasons"])
    assert any("candidate message_count=1" in reason for reason in matched["reasons"])
    _validator().validate(result)


@pytest.mark.parametrize("field", ["pipeline_status", "bag_id", "topic_count", "message_count"])
def test_diff_requires_analysis_identity_and_counts(tmp_path: Path, field: str) -> None:
    directory = _write_analyzed_dir(tmp_path / "run", bag_id="run", topics=[])
    path = directory / "summary.json"
    summary = json.loads(path.read_text())
    del summary[field]
    path.write_text(json.dumps(summary))
    with pytest.raises(ValueError, match=field):
        compare_recordings(directory, directory)


def test_diff_rejects_truncated_anomaly_table(tmp_path: Path) -> None:
    base = _write_analyzed_dir(tmp_path / "base", bag_id="base", topics=[])
    candidate = _write_analyzed_dir(
        tmp_path / "candidate",
        bag_id="candidate",
        topics=[],
        anomalies=[{"topic": "/imu", "event_type": "accel_spike", "severity": "warn"}],
    )
    pl.DataFrame(schema=EVENT_SCHEMA).write_parquet(candidate / "anomaly_events.parquet")
    with pytest.raises(ValueError, match="event_count"):
        compare_recordings(base, candidate)


def test_diff_allows_multiple_message_types_per_topic(tmp_path: Path) -> None:
    directory = _write_analyzed_dir(
        tmp_path / "multi",
        bag_id="run",
        topics=[{"topic": "/data", "message_count": 5}],
    )
    path = directory / "summary.json"
    summary = json.loads(path.read_text())
    summary["topic_count"] = 2
    path.write_text(json.dumps(summary))
    pl.DataFrame(
        {
            "bag_id": ["run", "run"],
            "topic": ["/data", "/data"],
            "message_type": ["std_msgs/msg/String", "std_msgs/msg/Int32"],
            "message_count": [3, 2],
        }
    ).write_parquet(directory / "topic_manifest.parquet")
    assert compare_recordings(directory, directory)["status"] == "PASS"


def _write_run(
    directory: Path,
    bag_id: str,
    *,
    scan_end_s: float,
    scan_status: str = "ok",
    old: bool = False,
    end_silence_warn_s: float = 2.0,
) -> Path:
    """Write a 60 s analyzed run whose 10 Hz /scan ends at scan_end_s.

    old=True writes it the way versions without the end-of-recording check did.
    """
    ends = {"/imu": (60.0, 100), "/scan": (scan_end_s, 10)}
    index = pl.DataFrame(
        [
            {
                "bag_id": bag_id,
                "sequence": i,
                "topic": topic,
                "timestamp_ns": 1_000_000_000 + round(i * 1e9 / rate_hz),
            }
            for topic, (end_s, rate_hz) in ends.items()
            for i in range(round(end_s * rate_hz) + 1)
        ]
    )
    health = compute_topic_health(
        index, AnalyticsConfig(rate_rules=(), end_silence_warn_s=end_silence_warn_s)
    )
    _write_analyzed_dir(
        directory, bag_id=bag_id, topics=health.select("topic", "message_count").to_dicts()
    )
    if old or scan_status == "warn":
        health = health.with_columns(
            status=pl.when(pl.col("topic") == "/scan")
            .then(pl.lit(scan_status))
            .otherwise(pl.col("status"))
        )
    if old:
        health = health.drop("end_silence_s", "end_silence_threshold_s")
    health.write_parquet(directory / "topic_health.parquet")
    index.write_parquet(directory / "message_index.parquet")
    return directory


# "warn" on both sides hides the status change; the last case uses directories written
# before the end-silence columns existed; 0.5 s leaves too few messages to infer a cadence.
@pytest.mark.parametrize(
    ("scan_end_s", "status", "old"),
    [(20.0, "ok", False), (20.0, "warn", False), (0.5, "ok", False), (20.0, "ok", True)],
)
def test_diff_detects_topic_that_stops_mid_run(tmp_path: Path, scan_end_s, status, old) -> None:
    base = _write_run(tmp_path / "base", "base", scan_end_s=60, scan_status=status, old=old)
    cand = _write_run(tmp_path / "cand", "cand", scan_end_s=scan_end_s, scan_status=status, old=old)

    diff = compare_recordings(base, cand)

    assert diff["status"] == "REGRESSION"
    stopped = f"stopped {60 - scan_end_s:.1f} s before the candidate recording ended"
    assert f"Topic /scan: {stopped}" in diff["reasons"]
    assert stopped in render_diff_markdown(diff)
    _validator().validate(diff)


def test_diff_accepts_topic_that_also_stops_early_in_the_baseline(tmp_path: Path) -> None:
    base = _write_run(tmp_path / "base", "base", scan_end_s=30, scan_status="warn")
    cand = _write_run(tmp_path / "cand", "cand", scan_end_s=20, scan_status="warn")

    assert compare_recordings(base, cand)["status"] == "PASS"


@pytest.mark.parametrize(("base_old", "cand_old"), [(True, False), (False, True)])
def test_diff_accepts_same_recording_analyzed_before_and_after_the_check(
    tmp_path: Path, base_old, cand_old
) -> None:
    base = _write_run(tmp_path / "base", "base", scan_end_s=20, old=base_old)
    cand = _write_run(tmp_path / "cand", "cand", scan_end_s=20, old=cand_old)

    assert compare_recordings(base, cand)["status"] == "PASS"


def test_diff_accepts_old_directory_without_a_message_index(tmp_path: Path) -> None:
    base = _write_run(tmp_path / "base", "base", scan_end_s=60, old=True)
    (base / "message_index.parquet").unlink()
    cand = _write_run(tmp_path / "cand", "cand", scan_end_s=60)

    assert compare_recordings(base, cand)["status"] == "PASS"


@pytest.mark.parametrize("base_old", [True, False])
@pytest.mark.parametrize("cand_limit_s", [2.0, 10.0])
def test_diff_config_sets_the_silence_limit_for_analyzed_directories(
    tmp_path: Path, base_old, cand_limit_s
) -> None:
    base = _write_run(tmp_path / "base", "base", scan_end_s=60, old=base_old)
    cand = _write_run(tmp_path / "cand", "cand", scan_end_s=55, end_silence_warn_s=cand_limit_s)
    text = PACKAGED_CONFIG_PATH.read_text(encoding="utf-8")
    assert "end_silence_warn_s: 2.0" in text
    configs = {}
    for limit in (2, 10):
        configs[limit] = tmp_path / f"limit-{limit}.yaml"
        configs[limit].write_text(
            text.replace("end_silence_warn_s: 2.0", f"end_silence_warn_s: {limit}"),
            encoding="utf-8",
        )

    assert compare_recordings(base, cand, config_path=configs[10])["status"] == "PASS"
    assert compare_recordings(base, cand, config_path=configs[2])["status"] == "REGRESSION"


def test_diff_config_keeps_warnings_that_have_another_cause(tmp_path: Path) -> None:
    base = _write_run(tmp_path / "base", "base", scan_end_s=60)
    cand = _write_run(tmp_path / "cand", "cand", scan_end_s=55)
    path = cand / "topic_health.parquet"
    pl.read_parquet(path).with_columns(
        gap_event_count=pl.when(pl.col("topic") == "/scan").then(3).otherwise(0).cast(pl.Int64)
    ).write_parquet(path)
    config = tmp_path / "relaxed.yaml"
    config.write_text(
        PACKAGED_CONFIG_PATH.read_text(encoding="utf-8").replace(
            "end_silence_warn_s: 2.0", "end_silence_warn_s: 10"
        ),
        encoding="utf-8",
    )

    reasons = compare_recordings(base, cand, config_path=config)["reasons"]
    assert reasons == ["Topic /scan: status degraded (ok -> warn)"]


def _write_faulty_run(
    directory: Path, *, faults: int, run_s: float, imu_s: float | None = None
) -> Path:
    """Write an analyzed run with acceleration faults on /imu, active for imu_s of run_s."""
    active_s = {"/imu": run_s if imu_s is None else imu_s, "/odom": run_s}
    _write_analyzed_dir(
        directory,
        bag_id=directory.name,
        topics=[{"topic": topic, "message_count": 100} for topic in active_s],
        anomalies=[{"topic": "/imu", "event_type": "high_acceleration", "severity": "warn"}]
        * faults,
    )
    path = directory / "topic_health.parquet"
    rows = [
        row
        | {
            "last_timestamp_ns": 1_000_000_000 + round(active_s[row["topic"]] * 1e9),
            "duration_s": active_s[row["topic"]],
        }
        for row in pl.read_parquet(path).to_dicts()
    ]
    pl.DataFrame(rows, schema=TOPIC_HEALTH_SCHEMA).write_parquet(path)
    return directory


@pytest.mark.parametrize(
    ("base", "cand", "status"),
    [
        pytest.param((3, 60), (9, 179.9), "PASS", id="same-rate-longer-run"),
        pytest.param((3, 60), (10, 180), "REGRESSION", id="higher-rate-longer-run"),
        pytest.param((3, 60), (4, 60.3), "REGRESSION", id="same-length"),
        pytest.param((0, 60), (1, 600), "REGRESSION", id="fault-new-to-the-longer-run"),
        pytest.param((3, 180), (4, 60), "REGRESSION", id="more-faults-in-a-shorter-run"),
        pytest.param((3, 60, 1), (9, 60, 60), "REGRESSION", id="topic-briefly-active-in-baseline"),
        pytest.param((3, 60, 60), (9, 6000, 60), "REGRESSION", id="only-the-recording-is-longer"),
    ],
)
def test_diff_scales_anomaly_counts_to_run_length(tmp_path: Path, base, cand, status) -> None:
    runs = [
        _write_faulty_run(tmp_path / name, faults=run[0], run_s=run[1], imu_s=(*run, None)[2])
        for name, run in (("base", base), ("cand", cand))
    ]

    diff = compare_recordings(*runs)

    assert diff["status"] == status
    assert len(diff["anomalies"]["new_anomalies"]) == (status == "REGRESSION")
    assert len(diff["anomalies"]["length_adjusted_anomalies"]) == (status == "PASS")
    heading = "## Increases Explained by a Longer Run"
    assert (heading in render_diff_markdown(diff)) == (status == "PASS")
    _validator().validate(diff)


def test_diff_explains_how_many_faults_a_longer_run_should_have(tmp_path: Path) -> None:
    diff = compare_recordings(
        _write_faulty_run(tmp_path / "base", faults=3, run_s=60),
        _write_faulty_run(tmp_path / "cand", faults=20, run_s=180),
    )

    assert diff["reasons"] == [
        "Anomaly high_acceleration (warn) on /imu increased from 3 to 20 "
        "(about 9 expected for a 3.0x longer run)"
    ]
