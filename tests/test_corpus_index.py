from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import polars as pl
import pytest

from ros_telemetry_analytics import corpus_index, investigations
from ros_telemetry_analytics.analysis import TOPIC_HEALTH_SCHEMA
from ros_telemetry_analytics.corpus_index import (
    EVENTS_SCHEMA,
    INCIDENT_MEMBERS_SCHEMA,
    INCIDENTS_SCHEMA,
    METRICS_SCHEMA,
    RECORDINGS_SCHEMA,
    TOPICS_SCHEMA,
    CorpusIndex,
    CorpusSnapshot,
    build_snapshot_from_bundles,
    search_corpus,
)
from ros_telemetry_analytics.domain_analysis import METRIC_SCHEMA

REPO_ROOT = Path(__file__).resolve().parents[1]


def _make_bundle(
    bundle_dir: Path,
    *,
    dataset_id: str,
    name: str,
    analysis_id: str,
    bag_id: str = "bag_1",
    duration_s: float = 30.0,
    status: str = "ready",
    source_format: str = "rosbag2_mcap",
    topics: list[dict[str, Any]] | None = None,
    metrics: list[dict[str, Any]] | None = None,
    events_df: pl.DataFrame | None = None,
    incidents: list[dict[str, Any]] | None = None,
) -> tuple[str, dict[str, Any], Path, dict[str, Any]]:
    analysis_rel = f"analysis/bags/{bag_id}"
    analysis_dir = bundle_dir / analysis_rel
    analysis_dir.mkdir(parents=True, exist_ok=True)

    summary = {
        "schema_version": 1,
        "pipeline_status": "success",
        "bag_id": bag_id,
        "source_format": source_format,
        "source_path": f"/private/host/{bag_id}.mcap",
        "message_count": sum(int(t["message_count"]) for t in (topics or [])),
        "topic_count": len(topics or []),
    }
    (analysis_dir / "summary.json").write_text(json.dumps(summary), encoding="utf-8")

    topic_rows = [
        {
            "bag_id": bag_id,
            "topic": row["topic"],
            "message_count": row["message_count"],
            "first_timestamp_ns": 1_000_000_000,
            "last_timestamp_ns": 2_000_000_000,
            "duration_s": duration_s,
            "mean_rate_hz": row.get("mean_rate_hz", 10.0),
            "expected_rate_hz": None,
            "rate_ratio": None,
            "max_inter_message_gap_s": row.get("max_inter_message_gap_s", 0.1),
            "p95_inter_message_gap_s": row.get("max_inter_message_gap_s", 0.1),
            "gap_threshold_s": None,
            "gap_event_count": row.get("gap_event_count", 0),
            "estimated_dropped_messages": 0,
            "status": row.get("status", "ok"),
        }
        for row in (topics or [])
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
            "detail": "",
        }
        for row in (metrics or [])
    ]
    (
        pl.DataFrame(metric_rows, schema=METRIC_SCHEMA)
        if metric_rows
        else pl.DataFrame(schema=METRIC_SCHEMA)
    ).write_parquet(analysis_dir / "domain_metrics.parquet")

    if events_df is not None:
        events_df.write_parquet(bundle_dir / "events.parquet")

    (bundle_dir / "incidents.json").write_text(
        json.dumps({"schema_version": 1, "incidents": incidents or []}),
        encoding="utf-8",
    )

    spec = {"name": name, "role": "curated_example"}
    meta = {
        "schema_version": 1,
        "dataset_id": dataset_id,
        "name": name,
        "role": "curated_example",
        "analysis_id": analysis_id,
        "status": status,
        "analysis_path": analysis_rel,
        "duration_s": duration_s,
        "message_count": summary["message_count"],
        "incident_count": len(incidents or []),
    }
    (bundle_dir / "metadata.json").write_text(json.dumps(meta), encoding="utf-8")
    return (dataset_id, spec, bundle_dir, meta)


def test_corpus_index_handles_empty_events_with_missing_columns(tmp_path: Path) -> None:
    # Exact TUM Freiburg 1 empty events.parquet schema (missing domain, severity, bag_id, etc.)
    freiburg1_empty_events = pl.DataFrame(
        schema={
            "event_id": pl.Utf8,
            "event_key": pl.Utf8,
            "start_timestamp_ns": pl.Utf8,
            "end_timestamp_ns": pl.Utf8,
            "start_s": pl.Float64,
            "end_s": pl.Float64,
            "topic": pl.Utf8,
            "event_type": pl.Utf8,
        }
    )
    b1 = _make_bundle(
        tmp_path / "freiburg1",
        dataset_id="tum_rgbd_freiburg1_xyz",
        name="TUM Freiburg 1",
        analysis_id="1" * 32,
        bag_id="f1",
        source_format="rosbag1",
        duration_s=30.0,
        topics=[{"topic": "/camera/rgb/image_color", "message_count": 100}],
        metrics=[
            {
                "domain": "image",
                "topic": "/camera/rgb/image_color",
                "metric": "mean_intensity",
                "value": 120.5,
                "unit": "0-255",
            }
        ],
        events_df=freiburg1_empty_events,
        incidents=[],
    )
    b2 = _make_bundle(
        tmp_path / "sitting",
        dataset_id="tum_rgbd_sitting_xyz",
        name="TUM Sitting",
        analysis_id="2" * 32,
        bag_id="sit",
        source_format="rosbag1",
        duration_s=40.0,
        topics=[{"topic": "/camera/depth/camera_info", "message_count": 200}],
        events_df=pl.DataFrame(
            [
                {
                    "event_id": "e1",
                    "topic": "/camera/depth/camera_info",
                    "domain": "timing",
                    "severity": "warn",
                    "event_type": "recorded_gap",
                    "start_s": 1.5,
                    "end_s": 1.6,
                    "observed_value": 62.0,
                    "threshold": 50.0,
                    "unit": "ms",
                    "detail": "gap",
                }
            ]
        ),
        incidents=[
            {
                "incident_id": "inc_1",
                "family": "recorded_gap",
                "title": "Recorded delivery gap",
                "topics": ["/camera/depth/camera_info"],
                "severity": ["warn"],
                "start_s": 1.5,
                "end_s": 1.6,
                "member_count": 1,
                "member_event_ids": ["e1"],
            }
        ],
    )

    snapshot = build_snapshot_from_bundles([b1, b2])
    assert snapshot.recordings.schema == RECORDINGS_SCHEMA
    assert snapshot.topics.schema == TOPICS_SCHEMA
    assert snapshot.metrics.schema == METRICS_SCHEMA
    assert snapshot.events.schema == EVENTS_SCHEMA
    assert snapshot.incidents.schema == INCIDENTS_SCHEMA
    assert snapshot.incident_members.schema == INCIDENT_MEMBERS_SCHEMA
    assert snapshot.recordings.height == 2
    assert snapshot.events.height == 1
    assert snapshot.incidents.height == 1
    assert snapshot.incident_members.height == 1

    # ROS 1 derives qos_applicability == not_applicable
    assert set(snapshot.recordings["qos_applicability"].to_list()) == {"not_applicable"}

    # Unfiltered search returns all indexed recordings and is strictly path-free
    result = search_corpus(snapshot)
    assert result["summary"]["recording_count"] == 2
    assert result["summary"]["total_incidents"] == 1
    assert result["summary"]["matching_recording_count"] == 2
    assert result["summary"]["matching_incident_count"] == 1
    assert len(result["recordings"]) == 2
    serialized = json.dumps(result, allow_nan=False)
    assert str(tmp_path) not in serialized
    assert "/private/host/" not in serialized


def test_corpus_search_incident_members_join_prevents_cross_member_false_positives(
    tmp_path: Path,
) -> None:
    # Single incident combining two distinct member events on different topics/event_types
    events_df = pl.DataFrame(
        [
            {
                "event_id": "ev_foo",
                "topic": "/foo",
                "domain": "image",
                "severity": "warn",
                "event_type": "low_sharpness",
                "start_s": 10.0,
                "end_s": 10.5,
                "observed_value": 1.2,
                "threshold": 2.0,
                "unit": "score",
                "detail": "blur",
            },
            {
                "event_id": "ev_bar",
                "topic": "/bar",
                "domain": "image",
                "severity": "error",
                "event_type": "dark_frames",
                "start_s": 10.1,
                "end_s": 10.6,
                "observed_value": 5.0,
                "threshold": 20.0,
                "unit": "0-255",
                "detail": "dark",
            },
        ]
    )
    bundle = _make_bundle(
        tmp_path / "multi_member",
        dataset_id="multi_member",
        name="Multi Member",
        analysis_id="a" * 32,
        topics=[
            {"topic": "/foo", "message_count": 50},
            {"topic": "/bar", "message_count": 50},
        ],
        events_df=events_df,
        incidents=[
            {
                "incident_id": "inc_combined",
                "family": "image_content",
                "title": "Image content warning",
                "topics": ["/bar", "/foo"],
                "severity": ["error", "warn"],
                "start_s": 10.0,
                "end_s": 10.6,
                "member_count": 2,
                "member_event_ids": ["ev_foo", "ev_bar"],
            }
        ],
    )
    snapshot = build_snapshot_from_bundles([bundle])

    # Cross-member combination MUST NOT match!
    cross = search_corpus(snapshot, topic="/foo", event_type="dark_frames")
    assert cross["summary"]["matching_incident_count"] == 0
    assert cross["summary"]["matching_recording_count"] == 0
    assert cross["incidents"] == []
    assert cross["recordings"] == []

    # Same-member combinations MUST match accurately!
    exact_bar = search_corpus(snapshot, topic="/bar", event_type="dark_frames")
    assert exact_bar["summary"]["matching_incident_count"] == 1
    assert exact_bar["incidents"][0]["incident_id"] == "inc_combined"
    assert exact_bar["incidents"][0]["severity"] == "error"
    assert exact_bar["incidents"][0]["topic"] == "/bar"

    exact_foo = search_corpus(snapshot, topic="/foo", event_type="low_sharpness")
    assert exact_foo["summary"]["matching_incident_count"] == 1
    assert exact_foo["incidents"][0]["severity"] == "warn"
    assert exact_foo["incidents"][0]["topic"] == "/foo"


def test_corpus_search_literal_substring_no_regex_injection(tmp_path: Path) -> None:
    bundle = _make_bundle(
        tmp_path / "rec",
        dataset_id="rec_1",
        name="Warehouse [Run 1]",
        analysis_id="a" * 32,
        events_df=pl.DataFrame(
            [
                {
                    "event_id": "e1",
                    "topic": "/cam0/image_raw",
                    "domain": "image",
                    "severity": "warn",
                    "event_type": "low_sharpness",
                    "start_s": 2.0,
                    "end_s": 2.5,
                    "observed_value": 1.0,
                    "threshold": 2.0,
                    "unit": "score",
                    "detail": "",
                }
            ]
        ),
        incidents=[
            {
                "incident_id": "i1",
                "family": "image_content",
                "title": "Image content warning",
                "topics": ["/cam0/image_raw"],
                "severity": ["warn"],
                "start_s": 2.0,
                "end_s": 2.5,
                "member_event_ids": ["e1"],
            }
        ],
    )
    snapshot = build_snapshot_from_bundles([bundle])

    # Unbalanced regex syntax is treated literally and does not raise
    assert search_corpus(snapshot, q="[unclosed(regex")["summary"]["matching_incident_count"] == 0
    # Regex wildcard ".*" does NOT match everything
    assert search_corpus(snapshot, q=".*")["summary"]["matching_incident_count"] == 0
    # Literal bracket substring matches case-insensitively
    matched = search_corpus(snapshot, q="[run 1]")
    assert matched["summary"]["matching_incident_count"] == 1


def test_corpus_search_metric_threshold_ranking_and_validation(tmp_path: Path) -> None:
    b_low = _make_bundle(
        tmp_path / "b_low",
        dataset_id="rec_low",
        name="Low Sharpness Run",
        analysis_id="1" * 32,
        metrics=[
            {
                "domain": "image",
                "topic": "/cam",
                "metric": "min_sharpness",
                "value": 1.5,
                "unit": "score",
                "status": "warn",
            },
            {
                "domain": "image",
                "topic": "/cam_nan",
                "metric": "min_sharpness",
                "value": float("nan"),
                "unit": "score",
                "status": "ok",
            },
        ],
        events_df=pl.DataFrame(
            [
                {
                    "event_id": "e_warn",
                    "topic": "/cam",
                    "domain": "image",
                    "severity": "warn",
                    "event_type": "low_sharpness",
                    "start_s": 5.0,
                    "end_s": 5.5,
                    "observed_value": 1.5,
                    "threshold": 2.0,
                    "unit": "score",
                    "detail": "",
                },
                {
                    "event_id": "e_err",
                    "topic": "/cam",
                    "domain": "image",
                    "severity": "error",
                    "event_type": "dark_frames",
                    "start_s": 9.0,
                    "end_s": 9.5,
                    "observed_value": 2.0,
                    "threshold": 20.0,
                    "unit": "0-255",
                    "detail": "",
                },
            ]
        ),
        incidents=[
            {
                "incident_id": "inc_warn",
                "family": "image_content",
                "title": "Blur",
                "topics": ["/cam"],
                "severity": ["warn"],
                "start_s": 5.0,
                "end_s": 5.5,
                "member_event_ids": ["e_warn"],
            },
            {
                "incident_id": "inc_err",
                "family": "image_content",
                "title": "Dark",
                "topics": ["/cam"],
                "severity": ["error"],
                "start_s": 9.0,
                "end_s": 9.5,
                "member_event_ids": ["e_err"],
            },
        ],
    )
    b_high = _make_bundle(
        tmp_path / "b_high",
        dataset_id="rec_high",
        name="Sharp Run",
        analysis_id="2" * 32,
        metrics=[
            {
                "domain": "image",
                "topic": "/cam",
                "metric": "min_sharpness",
                "value": 12.0,
                "unit": "score",
                "status": "ok",
            }
        ],
        incidents=[],
    )
    snapshot = build_snapshot_from_bundles([b_low, b_high])

    # Metric threshold filter matches only rec_low and ignores NaN row
    res = search_corpus(snapshot, metric="min_sharpness", op="lt", threshold=2.0)
    assert [r["dataset_id"] for r in res["recordings"]] == ["rec_low"]
    assert len(res["recordings"][0]["matched_metrics"]) == 1
    assert res["recordings"][0]["matched_metrics"][0]["value"] == pytest.approx(1.5)
    # Deterministic ranking puts error above warn even though error has later start_s
    assert [i["incident_id"] for i in res["incidents"]] == ["inc_err", "inc_warn"]

    # Validation checks
    with pytest.raises(ValueError, match="together"):
        search_corpus(snapshot, metric="min_sharpness")
    with pytest.raises(ValueError, match="together"):
        search_corpus(snapshot, op="lt", threshold=2.0)
    with pytest.raises(ValueError, match="Invalid op"):
        search_corpus(snapshot, metric="min_sharpness", op="eq", threshold=2.0)
    with pytest.raises(ValueError, match="finite"):
        search_corpus(snapshot, metric="min_sharpness", op="lt", threshold=float("nan"))
    with pytest.raises(ValueError, match="finite"):
        search_corpus(snapshot, metric="min_sharpness", op="lt", threshold=float("inf"))
    with pytest.raises(ValueError, match="severity"):
        search_corpus(snapshot, severity="critical")
    with pytest.raises(ValueError, match="limit"):
        search_corpus(snapshot, limit=0)
    with pytest.raises(ValueError, match="limit"):
        search_corpus(snapshot, limit=101)


def test_corpus_index_cache_hit_and_invalidation_on_analysis_id_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    b_v1 = _make_bundle(
        tmp_path / "out" / "ds_a" / ("a" * 32),
        dataset_id="ds_a",
        name="Dataset A",
        analysis_id="a" * 32,
        topics=[{"topic": "/odom", "message_count": 10}],
    )
    b_v2 = _make_bundle(
        tmp_path / "out" / "ds_a" / ("b" * 32),
        dataset_id="ds_a",
        name="Dataset A",
        analysis_id="b" * 32,
        topics=[{"topic": "/odom", "message_count": 20}],
    )
    # Unregistered rogue directory in output MUST never enter index
    _make_bundle(
        tmp_path / "out" / "rogue_unregistered" / ("f" * 32),
        dataset_id="rogue_unregistered",
        name="Rogue",
        analysis_id="f" * 32,
    )

    active_bundle = {"ds_a": b_v1}
    monkeypatch.setattr(
        investigations,
        "resolve_specs",
        lambda *_args, **_kwargs: {
            "ds_a": {"name": "Dataset A", "role": "curated_example"},
            "ds_stale": {"name": "Stale", "role": "curated_example"},
        },
    )

    def fake_load_bundle(_root, _output, dataset_id, **_kwargs):
        if dataset_id == "ds_stale":
            raise ValueError("Evidence is stale")
        _, _, bundle_dir, meta = active_bundle[dataset_id]
        return bundle_dir, meta

    monkeypatch.setattr(investigations, "load_bundle", fake_load_bundle)

    build_calls = 0
    real_build = corpus_index.build_snapshot_from_bundles

    def counting_build(bundles):
        nonlocal build_calls
        build_calls += 1
        return real_build(bundles)

    monkeypatch.setattr(corpus_index, "build_snapshot_from_bundles", counting_build)

    index = CorpusIndex()
    snap1 = index.load_for_workspace(tmp_path, tmp_path / "out", allow_frozen_bundle=True)
    snap2 = index.load_for_workspace(tmp_path, tmp_path / "out", allow_frozen_bundle=True)

    assert build_calls == 1
    assert snap1 is snap2
    assert snap1.identity_key == (("ds_a", "a" * 32),)
    assert snap1.recordings["dataset_id"].to_list() == ["ds_a"]

    # Mutate analysis_id -> cache invalidates and rebuilds!
    active_bundle["ds_a"] = b_v2
    snap3 = index.load_for_workspace(tmp_path, tmp_path / "out", allow_frozen_bundle=True)
    assert build_calls == 2
    assert snap3 is not snap1
    assert snap3.identity_key == (("ds_a", "b" * 32),)


def test_corpus_index_invalidates_on_spec_name_or_role_change_and_rejects_stale_overwrite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    b_v1 = _make_bundle(
        tmp_path / "out" / "ds_a" / ("a" * 32),
        dataset_id="ds_a",
        name="Dataset A",
        analysis_id="a" * 32,
        topics=[{"topic": "/odom", "message_count": 10}],
    )
    b_v2 = _make_bundle(
        tmp_path / "out" / "ds_a" / ("b" * 32),
        dataset_id="ds_a",
        name="Dataset A",
        analysis_id="b" * 32,
        topics=[{"topic": "/odom", "message_count": 20}],
    )

    state: dict[str, Any] = {
        "spec": {"name": "Dataset A", "role": "curated_example"},
        "bundle": b_v1,
    }
    monkeypatch.setattr(
        investigations,
        "resolve_specs",
        lambda *_args, **_kwargs: {"ds_a": dict(state["spec"])},
    )
    monkeypatch.setattr(
        investigations,
        "load_bundle",
        lambda *_args, **_kwargs: (state["bundle"][2], state["bundle"][3]),
    )

    build_calls = 0
    real_build = corpus_index.build_snapshot_from_bundles

    def counting_build(bundles):
        nonlocal build_calls
        build_calls += 1
        return real_build(bundles)

    monkeypatch.setattr(corpus_index, "build_snapshot_from_bundles", counting_build)

    index = CorpusIndex()
    snap_initial = index.load_for_workspace(tmp_path, tmp_path / "out", allow_frozen_bundle=True)
    assert build_calls == 1
    assert snap_initial.recordings["name"].to_list() == ["Dataset A"]
    assert snap_initial.recordings["role"].to_list() == ["curated_example"]

    # Changing spec name/role without changing analysis_id must invalidate cache!
    state["spec"] = {"name": "Renamed Dataset A", "role": "regression_baseline"}
    snap_renamed = index.load_for_workspace(tmp_path, tmp_path / "out", allow_frozen_bundle=True)
    assert build_calls == 2
    assert snap_renamed is not snap_initial
    assert snap_renamed.recordings["name"].to_list() == ["Renamed Dataset A"]
    assert snap_renamed.recordings["role"].to_list() == ["regression_baseline"]

    # Verify stale concurrent build does NOT overwrite a newer committed snapshot,
    # and same-key concurrent misses coalesce via single-flight.
    slow_started = threading.Event()
    t2_loaded = threading.Event()
    release_slow = threading.Event()
    v1_loads = 0
    v1_builds = 0
    v2_builds = 0

    def tracked_load_bundle(*_args, **_kwargs):
        nonlocal v1_loads
        bundle = state["bundle"]
        if bundle[3]["analysis_id"] == "a" * 32:
            v1_loads += 1
            if v1_loads >= 2:
                t2_loaded.set()
        return bundle[2], bundle[3]

    def controlled_build(bundles):
        nonlocal v1_builds, v2_builds
        aid = bundles[0][3]["analysis_id"]
        if aid == "a" * 32:
            v1_builds += 1
            slow_started.set()
            assert release_slow.wait(timeout=5.0)
        else:
            v2_builds += 1
        return real_build(bundles)

    monkeypatch.setattr(investigations, "load_bundle", tracked_load_bundle)
    monkeypatch.setattr(corpus_index, "build_snapshot_from_bundles", controlled_build)
    fresh_index = CorpusIndex()
    state["spec"] = {"name": "Dataset A", "role": "curated_example"}
    state["bundle"] = b_v1

    results: dict[str, CorpusSnapshot] = {}

    def run_slow(label: str) -> None:
        results[label] = fresh_index.load_for_workspace(
            tmp_path, tmp_path / "out", allow_frozen_bundle=True
        )

    t1 = threading.Thread(target=run_slow, args=("t1",))
    t2 = threading.Thread(target=run_slow, args=("t2",))
    t1.start()
    assert slow_started.wait(timeout=5.0)
    # Second concurrent caller for the exact same key joins inflight instead of rebuilding.
    t2.start()
    assert t2_loaded.wait(timeout=5.0)

    # Meanwhile, workspace advances to b_v2 and completes while t1/t2 are still paused on b_v1.
    state["bundle"] = b_v2
    snap_newer = fresh_index.load_for_workspace(
        tmp_path, tmp_path / "out", allow_frozen_bundle=True
    )
    assert snap_newer.identity_key == (("ds_a", "b" * 32),)

    # Unblock the older b_v1 build and wait for t1/t2 to finish.
    release_slow.set()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)
    assert v1_builds == 1
    assert v2_builds == 1
    assert results["t1"] is results["t2"]
    assert results["t1"].identity_key == (("ds_a", "a" * 32),)

    # Cache MUST still hold the newer b_v2 snapshot without rebuilding!
    snap_after = fresh_index.load_for_workspace(
        tmp_path, tmp_path / "out", allow_frozen_bundle=True
    )
    assert snap_after is snap_newer
    assert v2_builds == 1


def test_corpus_search_q_matches_dataset_id_for_incidents(tmp_path: Path) -> None:
    bundle = _make_bundle(
        tmp_path / "tum_sitting",
        dataset_id="tum_rgbd_sitting_xyz",
        name="Indoor Office Desk Sequence",
        analysis_id="c" * 32,
        events_df=pl.DataFrame(
            [
                {
                    "event_id": "e_sit_1",
                    "topic": "/camera/depth/image",
                    "domain": "timing",
                    "severity": "warn",
                    "event_type": "recorded_gap",
                    "start_s": 3.0,
                    "end_s": 3.2,
                    "observed_value": 80.0,
                    "threshold": 50.0,
                    "unit": "ms",
                    "detail": "gap",
                }
            ]
        ),
        incidents=[
            {
                "incident_id": "inc_sit_1",
                "family": "recorded_gap",
                "title": "Depth frame gap",
                "topics": ["/camera/depth/image"],
                "severity": ["warn"],
                "start_s": 3.0,
                "end_s": 3.2,
                "member_event_ids": ["e_sit_1"],
            }
        ],
    )
    snapshot = build_snapshot_from_bundles([bundle])

    res = search_corpus(snapshot, q="tum_rgbd_sitting_xyz")
    assert res["summary"]["matching_recording_count"] == 1
    assert res["summary"]["matching_incident_count"] == 1
    assert len(res["incidents"]) == 1
    assert res["incidents"][0]["dataset_id"] == "tum_rgbd_sitting_xyz"
    assert res["incidents"][0]["incident_id"] == "inc_sit_1"


def test_empty_corpus_snapshot_search() -> None:
    snap = CorpusSnapshot.empty()
    result = search_corpus(snap)
    assert result["summary"]["recording_count"] == 0
    assert result["summary"]["total_incidents"] == 0
    assert result["recordings"] == []
    assert result["incidents"] == []


def test_corpus_index_on_real_investigation_bundles() -> None:
    inv_root = REPO_ROOT / "data" / "investigations"
    if not inv_root.is_dir():
        pytest.skip("Real investigation bundles directory not present")

    bundles = []
    for ds_dir in sorted(inv_root.iterdir()):
        latest = ds_dir / "latest.json"
        if not ds_dir.is_dir() or not latest.is_file():
            continue
        aid = json.loads(latest.read_text("utf-8"))["analysis_id"]
        b_dir = ds_dir / aid
        meta = json.loads((b_dir / "metadata.json").read_text("utf-8"))
        bundles.append((ds_dir.name, {"name": meta.get("name", ds_dir.name)}, b_dir, meta))

    if not bundles:
        pytest.skip("No prepared bundles under data/investigations")

    snapshot = build_snapshot_from_bundles(bundles)
    assert snapshot.recordings.height == len(bundles)

    result = search_corpus(snapshot)
    assert result["summary"]["recording_count"] == len(bundles)
    assert len(result["summary"]["available_topics"]) > 0
    serialized = json.dumps(result, allow_nan=False)
    assert str(REPO_ROOT) not in serialized


def test_available_topics_excludes_unsearchable_metric_only_labels(tmp_path: Path) -> None:
    bundle = _make_bundle(
        tmp_path / "metric_labels",
        dataset_id="metric_labels",
        name="Metric Labels",
        analysis_id="d" * 32,
        topics=[
            {"topic": "/odom", "message_count": 100},
            {"topic": "/tf", "message_count": 200},
        ],
        metrics=[
            {
                "domain": "tf",
                "topic": "*",
                "metric": "tf_component_count",
                "value": 1.0,
                "unit": "count",
            },
            {
                "domain": "tf",
                "topic": "odom->base_link",
                "metric": "tf_rate_hz",
                "value": 50.0,
                "unit": "Hz",
            },
        ],
        events_df=pl.DataFrame(
            [
                {
                    "event_id": "e_m1",
                    "topic": "/cmd_vel",
                    "domain": "command",
                    "severity": "warn",
                    "event_type": "command_without_motion",
                    "start_s": 2.0,
                    "end_s": 3.0,
                    "observed_value": 0.5,
                    "threshold": 0.1,
                    "unit": "m/s",
                    "detail": "cmd",
                }
            ]
        ),
        incidents=[
            {
                "incident_id": "inc_m1",
                "family": "motion_disagreement",
                "title": "Command without motion",
                "topics": ["/cmd_vel"],
                "severity": ["warn"],
                "start_s": 2.0,
                "end_s": 3.0,
                "member_event_ids": ["e_m1"],
            }
        ],
    )
    snapshot = build_snapshot_from_bundles([bundle])
    result = search_corpus(snapshot)
    available = result["summary"]["available_topics"]
    assert "*" not in available
    assert "odom->base_link" not in available
    assert available == ["/cmd_vel", "/odom", "/tf"]
    for topic in available:
        queried = search_corpus(snapshot, topic=topic)
        assert queried["summary"]["matching_recording_count"] >= 1
