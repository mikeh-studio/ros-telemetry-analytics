from __future__ import annotations

from dataclasses import replace

import polars as pl
import pytest

from ros_telemetry_analytics.analysis import (
    build_analysis_summary,
    compute_relationship_health,
    compute_topic_health,
    compute_vslam_quality,
    pair_timestamps,
    stopped_early,
)
from ros_telemetry_analytics.config import TopicRelationshipRule


def _index(rows: list[tuple[str, int]]) -> pl.DataFrame:
    return pl.DataFrame(
        [
            {
                "bag_id": "bag",
                "sequence": sequence,
                "topic": topic,
                "timestamp_ns": timestamp,
            }
            for sequence, (topic, timestamp) in enumerate(rows)
        ]
    )


def test_topic_health_reports_rate_gaps_and_drops(analytics_config) -> None:
    topic = "/camera/left/image_raw"
    frame = _index([(topic, 0), (topic, 33_000_000), (topic, 100_000_000)])

    row = compute_topic_health(frame, analytics_config).row(0, named=True)

    assert row["expected_rate_hz"] == 30.0
    assert row["gap_event_count"] == 1
    assert row["estimated_dropped_messages"] == 1
    assert row["status"] == "warn"


def test_stereo_pairing_recovers_after_middle_frame_drop(analytics_config) -> None:
    millisecond = 1_000_000
    rows = [
        *(("/stereo/left/image_raw", value * millisecond) for value in (0, 33, 66, 99)),
        *(("/stereo/right/image_raw", value * millisecond) for value in (1, 67, 100)),
    ]

    quality = compute_vslam_quality(_index(rows), analytics_config)
    row = quality.filter(pl.col("check_type") == "stereo_sync").row(0, named=True)

    assert row["paired_message_count"] == 3
    assert row["unmatched_left_count"] == 1
    assert row["unmatched_right_count"] == 0
    assert row["max_abs_sync_skew_ns"] == millisecond
    assert row["status"] == "warn"


def test_configured_stereo_relationship_supports_nonstandard_topic_names(
    analytics_config,
) -> None:
    config = replace(
        analytics_config,
        topic_relationships=(
            TopicRelationshipRule(
                name="tum_vi_stereo",
                relationship_type="stereo_sync",
                topic_a="/cam0/image_raw",
                topic_b="/cam1/image_raw",
            ),
        ),
    )
    frame = _index(
        [
            ("/cam0/image_raw", 0),
            ("/cam1/image_raw", 1_000_000),
            ("/cam0/image_raw", 50_000_000),
            ("/cam1/image_raw", 51_000_000),
        ]
    )

    relationship = compute_relationship_health(frame, config).row(0, named=True)
    vslam = compute_vslam_quality(frame, config)

    assert relationship["relationship_name"] == "tum_vi_stereo"
    assert relationship["source"] == "configured"
    assert relationship["paired_message_count"] == 2
    assert relationship["p95_abs_skew_ns"] == 1_000_000
    assert relationship["status"] == "ok"
    assert vslam.row(0, named=True)["check_type"] == "stereo_sync"


def test_configured_relationship_reports_missing_required_counterpart(analytics_config) -> None:
    config = replace(
        analytics_config,
        topic_relationships=(
            TopicRelationshipRule(
                name="camera_imu",
                relationship_type="timestamp_pair",
                topic_a="/camera/image_raw",
                topic_b="/imu",
            ),
        ),
    )

    row = compute_relationship_health(
        _index([("/camera/image_raw", 0)]),
        config,
    ).row(0, named=True)

    assert row["topic_b_message_count"] == 0
    assert row["status"] == "error"
    assert "/imu" in row["detail"]


def test_optional_relationship_warns_for_missing_counterpart(analytics_config) -> None:
    config = replace(
        analytics_config,
        topic_relationships=(
            TopicRelationshipRule(
                name="optional_camera_imu",
                relationship_type="timestamp_pair",
                topic_a="/camera/image_raw",
                topic_b="/imu",
                required=False,
            ),
        ),
    )

    row = compute_relationship_health(
        _index([("/camera/image_raw", 0)]),
        config,
    ).row(0, named=True)

    assert row["status"] == "warn"


def test_relationship_rules_override_global_pairing_and_skew_thresholds(
    analytics_config,
) -> None:
    millisecond = 1_000_000
    config = replace(
        analytics_config,
        topic_relationships=(
            TopicRelationshipRule(
                name="narrow_pairing_window",
                relationship_type="timestamp_pair",
                topic_a="/camera/a",
                topic_b="/camera/b",
                pairing_window_ns=millisecond,
            ),
            TopicRelationshipRule(
                name="tight_skew_warning",
                relationship_type="timestamp_pair",
                topic_a="/camera/c",
                topic_b="/camera/d",
                pairing_window_ns=3 * millisecond,
                skew_warn_ns=millisecond,
            ),
        ),
    )
    frame = _index(
        [
            ("/camera/a", 0),
            ("/camera/b", 2 * millisecond),
            ("/camera/c", 0),
            ("/camera/d", 2 * millisecond),
        ]
    )

    rows = {
        row["relationship_name"]: row
        for row in compute_relationship_health(frame, config).iter_rows(named=True)
    }

    assert rows["narrow_pairing_window"]["paired_message_count"] == 0
    assert rows["narrow_pairing_window"]["status"] == "warn"
    assert rows["tight_skew_warning"]["paired_message_count"] == 1
    assert rows["tight_skew_warning"]["max_abs_skew_ns"] == 2 * millisecond
    assert rows["tight_skew_warning"]["status"] == "warn"


def test_relationship_status_is_counted_once_in_summary(analytics_config) -> None:
    frame = _index([("/left/image_raw", 0)])
    relationships = compute_relationship_health(frame, analytics_config)
    quality = compute_vslam_quality(
        frame,
        analytics_config,
        relationship_health=relationships,
    )

    summary = build_analysis_summary(
        pl.DataFrame(schema={"status": pl.Utf8}),
        quality,
        relationships,
    )

    assert summary["error_count"] == 1
    assert summary["quality_check_counts"] == {}
    assert summary["relationship_check_counts"] == {"error": 1}


def test_pair_timestamps_uses_closest_unused_neighbor() -> None:
    skews, unmatched_left, unmatched_right = pair_timestamps(
        [10_000_000],
        [1_000_000, 11_000_000],
        20_000_000,
    )
    assert skews == [1_000_000]
    assert unmatched_left == 0
    assert unmatched_right == 1

    burst_skews, _, burst_unmatched_right = pair_timestamps(
        [100_000_000],
        [81_000_000, 82_000_000, 100_000_000],
        20_000_000,
    )
    assert burst_skews == [0]
    assert burst_unmatched_right == 2


def test_missing_right_camera_and_root_left_topic_are_errors(analytics_config) -> None:
    frame = _index([("/left/image_raw", 0), ("/left/image_raw", 33_000_000)])
    row = compute_vslam_quality(frame, analytics_config).row(0, named=True)

    assert row["topic_right"] == "/right/image_raw"
    assert row["right_message_count"] == 0
    assert row["status"] == "error"


def test_empty_frozen_and_single_message_topics_are_not_healthy(analytics_config) -> None:
    frozen = compute_topic_health(
        _index([("/camera/image_raw", 10), ("/camera/image_raw", 10)]),
        analytics_config,
    ).row(0, named=True)
    single = compute_topic_health(_index([("/camera/image_raw", 10)]), analytics_config).row(
        0, named=True
    )
    empty_summary = build_analysis_summary(
        pl.DataFrame(schema={"status": pl.Utf8}),
        pl.DataFrame(schema={"status": pl.Utf8}),
    )

    assert frozen["status"] == "error"
    assert single["status"] == "warn"
    assert empty_summary["health_status"] == "error"


def test_rate_far_above_expected_is_a_warning(analytics_config) -> None:
    topic = "/camera/image_raw"
    row = compute_topic_health(
        _index([(topic, 0), (topic, 10_000_000), (topic, 20_000_000)]),
        analytics_config,
    ).row(0, named=True)

    assert row["rate_ratio"] > analytics_config.maximum_rate_ratio
    assert row["status"] == "warn"


def test_continuity_and_summary_surface_warning(analytics_config) -> None:
    frame = _index([("/tf", 0), ("/tf", 1), ("/tf", 2), ("/tf", 3), ("/tf", 100)])
    quality = compute_vslam_quality(frame, analytics_config)
    summary = build_analysis_summary(compute_topic_health(frame, analytics_config), quality)

    assert quality.row(0, named=True)["status"] == "warn"
    assert summary["health_status"] == "warn"
    assert summary["warning_count"] == 1
    assert summary["health_findings"] == [
        {
            "source": "vslam_quality",
            "check": "timestamp_continuity",
            "topic": "/tf",
            "status": "warn",
            "detail": "max gap is 3.88x mean interval",
        }
    ]


def test_empty_analysis_has_stable_schema(analytics_config) -> None:
    empty = pl.DataFrame(
        schema={
            "bag_id": pl.Utf8,
            "sequence": pl.Int64,
            "topic": pl.Utf8,
            "timestamp_ns": pl.Int64,
        }
    )
    assert compute_topic_health(empty, analytics_config).is_empty()
    assert compute_relationship_health(empty, analytics_config).is_empty()
    assert compute_vslam_quality(empty, analytics_config).is_empty()


def test_analysis_rejects_missing_columns(analytics_config) -> None:
    try:
        compute_topic_health(pl.DataFrame({"topic": ["/tf"]}), analytics_config)
    except ValueError as exc:
        assert "required columns" in str(exc)
    else:
        raise AssertionError("missing message-index columns were accepted")


def _every(topic: str, interval_s: float, start_s: float, end_s: float) -> list[tuple[str, int]]:
    count = round((end_s - start_s) / interval_s)
    return [(topic, round((start_s + i * interval_s) * 1e9)) for i in range(count)]


def _health_by_topic(rows: list[tuple[str, int]], config) -> dict[str, dict]:
    health = compute_topic_health(_index(rows), config)
    return {row["topic"]: row for row in health.iter_rows(named=True)}


@pytest.mark.parametrize("topic", ["/scan", "/camera/left/image_raw"])
def test_topic_that_stops_mid_recording_is_a_warning(analytics_config, topic) -> None:
    # /scan has no configured rate; the camera topic is configured at 30 Hz.
    frame = _index(_every("/imu", 0.01, 0, 60) + _every(topic, 1 / 30, 0, 20))

    health = compute_topic_health(frame, analytics_config)
    rows = {row["topic"]: row for row in health.iter_rows(named=True)}

    assert rows[topic]["gap_event_count"] == 0
    assert rows[topic]["end_silence_s"] == pytest.approx(40, abs=0.1)
    assert rows[topic]["status"] == "warn"
    assert rows["/imu"]["status"] == "ok"
    quality = compute_vslam_quality(frame, analytics_config)
    findings = [
        finding
        for finding in build_analysis_summary(health, quality)["health_findings"]
        if finding["source"] == "topic_health"
    ]
    assert [finding["topic"] for finding in findings] == [topic]
    assert "stopped 40.0 s before the recording ended" in findings[0]["detail"]


def test_configured_topic_that_dies_after_one_message_is_reported(analytics_config) -> None:
    rows = _health_by_topic(
        _every("/imu", 0.01, 0, 20) + [("/camera/left/image_raw", 0)], analytics_config
    )

    assert rows["/camera/left/image_raw"]["end_silence_s"] > 19
    assert rows["/camera/left/image_raw"]["end_silence_threshold_s"] == 2.0


@pytest.mark.parametrize(
    "quiet_topic",
    [
        pytest.param([("/tf_static", i * 1_000_000) for i in range(20)], id="startup-burst"),
        pytest.param([("/map", 0)], id="latched"),
        pytest.param(_every("/cmd_vel", 0.05, 0, 20), id="finished-command"),
        pytest.param(_every("/scan", 0.1, 0, 58.5), id="shutdown-order"),
        pytest.param(_every("/events", 15, 0, 180)[:3], id="sparse-events"),
        pytest.param(_every("/slow_status", 5, 0, 50), id="slow-periodic"),
    ],
)
def test_topics_that_normally_go_quiet_are_not_reported_as_stopped(
    analytics_config, quiet_topic
) -> None:
    rows = _health_by_topic(_every("/imu", 0.01, 0, 60) + quiet_topic, analytics_config)
    row = rows[quiet_topic[0][0]]

    assert not stopped_early(row["end_silence_s"], row["end_silence_threshold_s"])


def test_stray_late_message_does_not_make_every_topic_look_stopped(analytics_config) -> None:
    rows = _health_by_topic(
        _every("/imu", 0.01, 0, 60) + _every("/rosout", 0.1, 0, 2) + [("/rosout", 90 * 10**9)],
        analytics_config,
    )

    assert rows["/imu"]["status"] == "ok"
    assert rows["/imu"]["end_silence_s"] == 0


def test_end_silence_limit_is_configurable(analytics_config) -> None:
    samples = _every("/imu", 0.01, 0, 60) + _every("/scan", 0.1, 0, 50)

    assert _health_by_topic(samples, analytics_config)["/scan"]["status"] == "warn"
    relaxed = replace(analytics_config, end_silence_warn_s=15.0)
    assert _health_by_topic(samples, relaxed)["/scan"]["status"] == "ok"


@pytest.mark.parametrize(
    "imu",
    [
        pytest.param([(0, 5), (8, 60)], id="recovered-pause"),
        pytest.param([(0, 56), (59, 60)], id="pause-just-before-the-end"),
    ],
)
def test_stopped_topic_is_found_when_the_surviving_stream_once_paused(
    analytics_config, imu
) -> None:
    samples = [sample for start, end in imu for sample in _every("/imu", 0.01, start, end)]
    rows = _health_by_topic(samples + _every("/scan", 0.1, 0, 20), analytics_config)

    assert rows["/scan"]["end_silence_s"] > 35
    assert rows["/scan"]["status"] == "warn"
    assert rows["/imu"]["status"] == "ok"


@pytest.mark.parametrize("earlier", [[], [1, 14, 30, 50]], ids=["quiet", "sporadic"])
def test_late_log_burst_does_not_make_every_topic_look_stopped(analytics_config, earlier) -> None:
    logs = [("/rosout", second * 10**9) for second in earlier]
    logs += [("/rosout", 63 * 10**9 + i * 1_000_000) for i in range(10)]
    rows = _health_by_topic(
        _every("/imu", 0.01, 0, 60) + _every("/scan", 0.1, 0, 60) + logs, analytics_config
    )

    assert rows["/imu"]["status"] == rows["/scan"]["status"] == "ok"


def test_stopped_topic_is_found_in_a_recording_shorter_than_the_cadence_span(
    analytics_config,
) -> None:
    rows = _health_by_topic(
        _every("/imu", 0.01, 0, 4.5) + _every("/camera/left/image_raw", 1 / 30, 0, 1),
        analytics_config,
    )

    assert rows["/camera/left/image_raw"]["status"] == "warn"
