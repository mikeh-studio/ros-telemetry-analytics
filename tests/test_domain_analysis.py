from __future__ import annotations

from pathlib import Path

import polars as pl
import pyarrow as pa
import pyarrow.parquet as pq

from ros_telemetry_analytics.config import DomainAnalyticsConfig
from ros_telemetry_analytics.domain import DOMAIN_RECORD_DIRECTORY, DOMAIN_SCHEMAS
from ros_telemetry_analytics.domain_analysis import (
    EVENT_SCHEMA,
    METRIC_SCHEMA,
    build_domain_summary,
    render_bag_report,
    run_domain_analysis,
)


def _write_records(output_dir: Path, records: dict[str, list[dict]]) -> None:
    record_dir = output_dir / DOMAIN_RECORD_DIRECTORY
    record_dir.mkdir(parents=True)
    for name, schema in DOMAIN_SCHEMAS.items():
        pq.write_table(
            pa.Table.from_pylist(records.get(name, []), schema=schema),
            record_dir / f"{name}.parquet",
        )


def test_domain_analyzers_emit_metrics_events_and_report(tmp_path: Path) -> None:
    bag_id = "bag"
    records = {
        "odometry": [
            {
                "bag_id": bag_id,
                "sequence": index,
                "topic": "/odom",
                "timestamp_ns": index * 1_000_000_000,
                "position_x": position,
                "position_y": 0.0,
                "position_z": 0.0,
                "linear_x": 0.0,
                "linear_y": 0.0,
                "linear_z": 0.0,
            }
            for index, position in enumerate((0.0, 0.2, 2.0))
        ],
        "imu": [
            {
                "bag_id": bag_id,
                "sequence": 10 + index,
                "topic": "/imu",
                "timestamp_ns": index * 100_000_000,
                "angular_velocity_x": angular,
                "angular_velocity_y": 0.0,
                "angular_velocity_z": 0.0,
                "linear_acceleration_x": acceleration,
                "linear_acceleration_y": 0.0,
                "linear_acceleration_z": 0.0,
            }
            for index, (acceleration, angular) in enumerate(((9.8, 0.1), (35.0, 11.0)))
        ],
        "commands": [
            {
                "bag_id": bag_id,
                "sequence": 20,
                "topic": "/cmd_vel",
                "timestamp_ns": 0,
                "linear_x": 1.0,
                "linear_y": 0.0,
                "linear_z": 0.0,
                "angular_x": 0.0,
                "angular_y": 0.0,
                "angular_z": 0.0,
            }
        ],
        "transforms": [
            {
                "bag_id": bag_id,
                "sequence": 30,
                "topic": "/tf",
                "timestamp_ns": 0,
                "frame_id": "map",
                "child_frame_id": "base",
                "translation_x": 0.0,
                "translation_y": 0.0,
                "translation_z": 0.0,
            },
            {
                "bag_id": bag_id,
                "sequence": 31,
                "topic": "/tf",
                "timestamp_ns": 1_000_000_000,
                "frame_id": "map",
                "child_frame_id": "base",
                "translation_x": 2.0,
                "translation_y": 0.0,
                "translation_z": 0.0,
            },
            {
                "bag_id": bag_id,
                "sequence": 32,
                "topic": "/tf",
                "timestamp_ns": 1_000_000_000,
                "frame_id": "base",
                "child_frame_id": "map",
                "translation_x": 0.0,
                "translation_y": 0.0,
                "translation_z": 0.0,
            },
        ],
        "diagnostics": [
            {
                "bag_id": bag_id,
                "sequence": 40,
                "topic": "/diagnostics",
                "timestamp_ns": 0,
                "level": 1,
                "name": "motor",
                "message": "warm",
                "hardware_id": "motor-1",
                "values_json": "{}",
            }
        ],
        "images": [
            {
                "bag_id": bag_id,
                "sequence": 50 + index,
                "topic": "/camera/image_raw",
                "timestamp_ns": index * 100_000_000,
                "height": 2,
                "width": 2,
                "encoding": "mono8",
                "step": 2,
                "data_bytes": 4,
                "mean_intensity": 10.0,
                "sharpness_score": 1.0,
                "content_hash": "same-hash",
            }
            for index in range(2)
        ],
        "extraction_errors": [
            {
                "bag_id": bag_id,
                "sequence": 60,
                "topic": "/broken",
                "message_type": "sensor_msgs/msg/Imu",
                "timestamp_ns": 0,
                "error_type": "ValueError",
                "error_message": "bad payload",
            }
        ],
    }
    _write_records(tmp_path, records)

    metrics, events, domain_summary = run_domain_analysis(tmp_path, DomainAnalyticsConfig())

    assert set(domain_summary["domains_present"]) == {
        "command",
        "diagnostics",
        "extraction",
        "image",
        "imu",
        "odometry",
        "tf",
    }
    assert domain_summary["status"] == "error"
    assert domain_summary["record_counts"] == {
        "odometry": 3,
        "imu": 2,
        "commands": 1,
        "transforms": 3,
        "diagnostics": 1,
        "images": 2,
        "laser_scans": 0,
        "point_clouds": 0,
    }
    assert domain_summary["payload_extraction_error_count"] == 1
    assert domain_summary["metric_error_count"] == 1
    assert {
        "command_without_motion",
        "dark_frames",
        "diagnostic_status",
        "duplicate_frames",
        "frame_cycle",
        "high_acceleration",
        "high_angular_velocity",
        "low_sharpness",
        "payload_deserialization_failed",
        "pose_jump",
        "translation_jump",
    }.issubset(set(events.get_column("event_type")))
    distance = metrics.filter(
        (metrics["domain"] == "odometry") & (metrics["metric"] == "distance_traveled")
    ).item(0, "value")
    assert distance == 2.0

    bag_summary = {
        "bag_id": bag_id,
        "analyzed_at": "2026-07-15T00:00:00+00:00",
        "message_count": 12,
        "topic_count": 7,
        "health_status": "warn",
        "health_findings": [
            {
                "source": "vslam_quality",
                "check": "timestamp_continuity",
                "topic": "/tf",
                "status": "warn",
                "detail": "max gap exceeded the continuity threshold",
            }
        ],
        "domain_analysis": domain_summary,
    }
    report = render_bag_report(bag_summary, metrics, events)
    assert "# Robot Bag Analysis" in report
    assert "## Analysis Coverage" in report
    assert "max gap exceeded the continuity threshold" in report
    assert "distance_traveled" in report
    assert "command_without_motion" in report


def test_disabled_domain_analysis_publishes_empty_contract(tmp_path: Path) -> None:
    _write_records(tmp_path, {})

    metrics, events, summary = run_domain_analysis(
        tmp_path,
        DomainAnalyticsConfig(enabled=False),
    )

    assert metrics.is_empty()
    assert events.is_empty()
    assert summary["status"] == "disabled"
    assert summary["record_counts"] == {
        "odometry": 0,
        "imu": 0,
        "commands": 0,
        "transforms": 0,
        "diagnostics": 0,
        "images": 0,
        "laser_scans": 0,
        "point_clouds": 0,
    }
    assert (tmp_path / "domain_metrics.parquet").exists()
    assert (tmp_path / "anomaly_events.parquet").exists()
    assert (tmp_path / "domain_summary.json").exists()


def test_summary_and_report_prioritize_severe_findings_before_caps() -> None:
    metrics = pl.DataFrame(
        [
            {
                "bag_id": "bag",
                "domain": "image",
                "topic": f"/camera/{index:02d}",
                "metric": "mean_intensity",
                "value": float(index),
                "unit": "level",
                "status": "ok",
                "detail": "",
            }
            for index in range(45)
        ]
        + [
            {
                "bag_id": "bag",
                "domain": "tf",
                "topic": "zz-warning",
                "metric": "empty_frame_count",
                "value": 1.0,
                "unit": "transforms",
                "status": "warn",
                "detail": "warning must survive truncation",
            },
            {
                "bag_id": "bag",
                "domain": "tf",
                "topic": "zz-error",
                "metric": "frame_cycle_count",
                "value": 1.0,
                "unit": "cycles",
                "status": "error",
                "detail": "error must survive truncation",
            },
        ],
        schema=METRIC_SCHEMA,
    )
    events = pl.DataFrame(
        [
            {
                "bag_id": "bag",
                "domain": "image",
                "topic": "/camera",
                "start_timestamp_ns": index,
                "end_timestamp_ns": index,
                "severity": "warn",
                "event_type": "early_warning",
                "observed_value": 1.0,
                "threshold": 0.0,
                "unit": "frames",
                "detail": f"early warning {index}",
            }
            for index in range(55)
        ]
        + [
            {
                "bag_id": "bag",
                "domain": "tf",
                "topic": "/tf",
                "start_timestamp_ns": 10_000,
                "end_timestamp_ns": 10_000,
                "severity": "error",
                "event_type": "late_error",
                "observed_value": 1.0,
                "threshold": 0.0,
                "unit": "cycles",
                "detail": "late error must survive truncation",
            }
        ],
        schema=EVENT_SCHEMA,
    )
    record_counts = {name: 0 for name in DOMAIN_SCHEMAS}

    domain_summary = build_domain_summary(True, metrics, events, record_counts)

    assert [row["status"] for row in domain_summary["key_metrics"][:2]] == [
        "error",
        "warn",
    ]
    bag_summary = {
        "bag_id": "bag",
        "analyzed_at": "2026-07-15T00:00:00+00:00",
        "message_count": 101,
        "topic_count": 47,
        "health_status": "ok",
        "health_findings": [],
        "domain_analysis": domain_summary,
    }
    report = render_bag_report(bag_summary, metrics, events)
    assert "zz-error" in report
    assert "zz-warning" in report
    assert "late_error" in report
    assert report.index("late_error") < report.index("early_warning")


def test_header_receive_skew_ignores_zero_or_missing_and_warns_above_threshold(
    tmp_path: Path,
) -> None:
    import pytest

    from ros_telemetry_analytics.config import load_pipeline_config

    # Verify config parsing and validation of header_skew_warn_ms.
    cfg_file = tmp_path / "pipeline.yaml"
    cfg_file.write_text(
        "analytics:\n  domain_analyzers:\n    header_skew_warn_ms: 250.0\n",
        encoding="utf-8",
    )
    loaded = load_pipeline_config(cfg_file)
    assert loaded.analytics.domain.header_skew_warn_ms == 250.0
    cfg_file.write_text(
        "analytics:\n  domain_analyzers:\n    header_skew_warn_ms: 0\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="header_skew_warn_ms"):
        load_pipeline_config(cfg_file)

    bag_id = "skew-bag"
    run_dir = tmp_path / "run"
    records = {
        "odometry": [
            # Missing / zero stamps must be ignored completely.
            {
                "bag_id": bag_id,
                "sequence": 1,
                "topic": "/odom_zero",
                "timestamp_ns": 10_000_000_000,
                "source_timestamp_ns": 0,
                "position_x": 0.0,
                "position_y": 0.0,
                "position_z": 0.0,
                "linear_x": 0.0,
                "linear_y": 0.0,
                "linear_z": 0.0,
            },
            {
                "bag_id": bag_id,
                "sequence": 2,
                "topic": "/odom_zero",
                "timestamp_ns": 11_000_000_000,
                "source_timestamp_ns": None,
                "position_x": 0.0,
                "position_y": 0.0,
                "position_z": 0.0,
                "linear_x": 0.0,
                "linear_y": 0.0,
                "linear_z": 0.0,
            },
            # Nominal topic well within 500ms threshold (10ms skew).
            {
                "bag_id": bag_id,
                "sequence": 3,
                "topic": "/odom_ok",
                "timestamp_ns": 1_010_000_000,
                "source_timestamp_ns": 1_000_000_000,
                "position_x": 0.0,
                "position_y": 0.0,
                "position_z": 0.0,
                "linear_x": 0.0,
                "linear_y": 0.0,
                "linear_z": 0.0,
            },
        ],
        "imu": [
            # Negative skew (-750 ms) and positive skew (+900 ms) exceed 500 ms.
            {
                "bag_id": bag_id,
                "sequence": 10,
                "topic": "/imu_skewed",
                "timestamp_ns": 2_000_000_000,
                "source_timestamp_ns": 2_750_000_000,
                "angular_velocity_x": 0.0,
                "angular_velocity_y": 0.0,
                "angular_velocity_z": 0.0,
                "linear_acceleration_x": 0.0,
                "linear_acceleration_y": 0.0,
                "linear_acceleration_z": 9.8,
            },
            {
                "bag_id": bag_id,
                "sequence": 11,
                "topic": "/imu_skewed",
                "timestamp_ns": 2_100_000_000,
                "source_timestamp_ns": 1_200_000_000,
                "angular_velocity_x": 0.0,
                "angular_velocity_y": 0.0,
                "angular_velocity_z": 0.0,
                "linear_acceleration_x": 0.0,
                "linear_acceleration_y": 0.0,
                "linear_acceleration_z": 9.8,
            },
        ],
    }
    _write_records(run_dir, records)

    metrics, events, _summary = run_domain_analysis(
        run_dir, DomainAnalyticsConfig(header_skew_warn_ms=500.0)
    )

    skew_metrics = metrics.filter(pl.col("metric").str.starts_with("header_receive_skew_"))
    assert "/odom_zero" not in set(skew_metrics.get_column("topic"))

    odom_ok_max = skew_metrics.filter(
        (pl.col("topic") == "/odom_ok") & (pl.col("metric") == "header_receive_skew_max_abs_ms")
    ).row(0, named=True)
    assert odom_ok_max["value"] == pytest.approx(10.0)
    assert odom_ok_max["status"] == "ok"

    imu_max = skew_metrics.filter(
        (pl.col("topic") == "/imu_skewed") & (pl.col("metric") == "header_receive_skew_max_abs_ms")
    ).row(0, named=True)
    assert imu_max["value"] == pytest.approx(900.0)
    assert imu_max["status"] == "warn"

    imu_p95 = skew_metrics.filter(
        (pl.col("topic") == "/imu_skewed") & (pl.col("metric") == "header_receive_skew_p95_ms")
    ).row(0, named=True)
    assert imu_p95["value"] == pytest.approx(900.0)
    assert imu_p95["status"] == "warn"

    skew_events = events.filter(pl.col("event_type") == "header_stamp_skew")
    assert skew_events.height == 1
    row = skew_events.row(0, named=True)
    assert row["domain"] == "imu"
    assert row["topic"] == "/imu_skewed"
    assert row["severity"] == "warn"
    assert row["observed_value"] == pytest.approx(900.0)
    assert row["threshold"] == pytest.approx(500.0)
    assert row["unit"] == "ms"
    assert row["start_timestamp_ns"] == 2_000_000_000
    assert row["end_timestamp_ns"] == 2_100_000_000


def test_header_receive_skew_excludes_tf_static_latched_transforms(tmp_path: Path) -> None:
    bag_id = "tf-static-bag"
    run_dir = tmp_path / "run_tf_static"
    records = {
        "transforms": [
            {
                "bag_id": bag_id,
                "sequence": 1,
                "topic": "/tf_static",
                "timestamp_ns": 10_000_000_000_000,
                "source_timestamp_ns": 1_000_000_000,  # multi-hour latched startup transform
                "frame_id": "base_link",
                "child_frame_id": "laser_frame",
                "translation_x": 0.1,
                "translation_y": 0.0,
                "translation_z": 0.2,
            },
            {
                "bag_id": bag_id,
                "sequence": 2,
                "topic": "/robot1/tf_static",
                "timestamp_ns": 10_000_000_000_000,
                "source_timestamp_ns": 1_000_000_000,
                "frame_id": "base_link",
                "child_frame_id": "camera_frame",
                "translation_x": 0.2,
                "translation_y": 0.0,
                "translation_z": 0.3,
            },
            {
                "bag_id": bag_id,
                "sequence": 3,
                "topic": "/tf",
                "timestamp_ns": 5_000_000_000,
                "source_timestamp_ns": 4_000_000_000,  # 1000 ms skew on dynamic /tf
                "frame_id": "odom",
                "child_frame_id": "base_link",
                "translation_x": 0.0,
                "translation_y": 0.0,
                "translation_z": 0.0,
            },
        ]
    }
    _write_records(run_dir, records)

    metrics, events, _summary = run_domain_analysis(
        run_dir, DomainAnalyticsConfig(header_skew_warn_ms=500.0)
    )

    skew_metrics = metrics.filter(pl.col("metric").str.starts_with("header_receive_skew_"))
    skew_topics = set(skew_metrics.get_column("topic"))
    assert "/tf_static" not in skew_topics
    assert "/robot1/tf_static" not in skew_topics
    assert "/tf" in skew_topics

    skew_events = events.filter(pl.col("event_type") == "header_stamp_skew")
    assert skew_events.height == 1
    assert skew_events.item(0, "topic") == "/tf"


def test_header_receive_skew_counts_tf_messages_not_individual_transforms(tmp_path: Path) -> None:
    import pytest

    bag_id = "tf-multi-transform-bag"
    run_dir = tmp_path / "run_tf_multi"
    records = {
        "transforms": [
            {
                "bag_id": bag_id,
                "sequence": 1,
                "topic": "/tf",
                "timestamp_ns": 5_000_000_000,
                "source_timestamp_ns": 4_000_000_000 - idx * 50_000_000,
                "frame_id": "odom",
                "child_frame_id": f"link_{idx}",
                "translation_x": float(idx),
                "translation_y": 0.0,
                "translation_z": 0.0,
            }
            for idx in range(4)
        ]
    }
    _write_records(run_dir, records)

    metrics, events, _summary = run_domain_analysis(
        run_dir, DomainAnalyticsConfig(header_skew_warn_ms=500.0)
    )

    skew_events = events.filter(pl.col("event_type") == "header_stamp_skew")
    assert skew_events.height == 1
    row = skew_events.row(0, named=True)
    assert row["topic"] == "/tf"
    assert row["observed_value"] == pytest.approx(1150.0)
    assert row["detail"].startswith("1 message had header-to-receive timestamp skew exceeding")

    max_metric = metrics.filter(
        (pl.col("topic") == "/tf") & (pl.col("metric") == "header_receive_skew_max_abs_ms")
    ).row(0, named=True)
    assert max_metric["value"] == pytest.approx(1150.0)
    p95_metric = metrics.filter(
        (pl.col("topic") == "/tf") & (pl.col("metric") == "header_receive_skew_p95_ms")
    ).row(0, named=True)
    assert p95_metric["value"] == pytest.approx(1150.0)
