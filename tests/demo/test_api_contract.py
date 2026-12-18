from __future__ import annotations

import asyncio
import json
import os
from types import SimpleNamespace

import polars as pl
import pytest
from fastapi import FastAPI, HTTPException

from demo.api import app as api_module
from demo.api.app import app


def test_public_api_matches_the_workbench_contract() -> None:
    routes = {
        (method.upper(), path)
        for path, methods in app.openapi()["paths"].items()
        for method in methods
    }
    expected = {
        ("GET", "/api/health"),
        ("GET", "/api/runs/current"),
        ("GET", "/api/runs/current/snapshot"),
        ("GET", "/api/runs/current/events"),
        ("POST", "/api/replay/start"),
        ("POST", "/api/replay/pause"),
        ("POST", "/api/replay/resume"),
        ("POST", "/api/replay/restart"),
        ("POST", "/api/scenarios/camera-dropout"),
        ("GET", "/api/datasets"),
        ("GET", "/api/investigations"),
        ("GET", "/api/investigations/{dataset_id}"),
        ("GET", "/api/investigations/{dataset_id}/interval"),
        ("POST", "/api/datasets/upload"),
        ("GET", "/api/flink/summary"),
        ("GET", "/api/localization/evaluation"),
    }
    assert expected <= routes
    legacy_aliases = {
        ("GET", "/api/snapshot"),
        ("POST", "/api/runs/start"),
        ("POST", "/api/runs/pause"),
        ("POST", "/api/runs/resume"),
        ("POST", "/api/runs/restart"),
    }
    assert routes.isdisjoint(legacy_aliases)


def test_localization_evaluation_serves_bounded_trajectory(tmp_path, monkeypatch) -> None:
    evaluation = tmp_path / "evaluation"
    evaluation.mkdir()
    (evaluation / "localization_eval.json").write_text(
        json.dumps(
            {
                "sample_count": 2,
                "input_files": ["/private/path/run.processed.parquet"],
                "sample_metrics": {"precision": 0.8, "recall": 0.5, "f1": 0.6},
                "event_metrics": {"precision": 0.75, "recall": 0.7},
            }
        )
    )
    pl.DataFrame(
        {
            "timestamp_ns": [1_000_000_000, 2_000_000_000],
            "segment_id": [0, 0],
            "ground_truth_x": [0.0, 1.0],
            "ground_truth_y": [0.0, 0.0],
            "estimated_x": [0.0, 1.2],
            "estimated_y": [0.0, 0.1],
            "position_error_m": [0.0, 0.22],
            "label_failure": [False, True],
            "detector_failure": [False, True],
        }
    ).write_parquet(evaluation / "localization_samples.parquet")
    pl.DataFrame(
        {
            "expected_event_id": ["expected-1"],
            "observed_event_id": ["observed-1"],
            "detected": [True],
        }
    ).write_parquet(evaluation / "localization_event_matches.parquet")
    monkeypatch.setattr(api_module, "LOCALIZATION_EVAL_DIR", evaluation)

    payload = asyncio.run(api_module.localization_evaluation())

    assert payload["status"] == "available"
    assert payload["summary"]["input_files"] == ["run.processed.parquet"]
    assert payload["evaluation_start_timestamp_ns"] == 1_000_000_000
    assert payload["trajectory"][1]["elapsed_ms"] == 1_000
    assert payload["event_matches"][0]["detected"] is True


def test_localization_evaluation_reports_missing_artifacts(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(api_module, "LOCALIZATION_EVAL_DIR", tmp_path)

    payload = asyncio.run(api_module.localization_evaluation())

    assert payload["status"] == "unavailable"
    assert "evaluate-localization" in payload["detail"]


def test_localization_trajectory_sampling_preserves_short_failures(tmp_path, monkeypatch) -> None:
    evaluation = tmp_path / "evaluation"
    evaluation.mkdir()
    sample_count = 1_200
    (evaluation / "localization_eval.json").write_text(
        json.dumps(
            {
                "sample_count": sample_count,
                "sample_metrics": {"precision": 1.0, "recall": 1.0, "f1": 1.0},
                "event_metrics": {"precision": 1.0, "recall": 1.0},
            }
        )
    )
    failure = [False] * sample_count
    failure[1] = True
    pl.DataFrame(
        {
            "timestamp_ns": list(range(sample_count)),
            "segment_id": [0] * sample_count,
            "ground_truth_x": [float(index) for index in range(sample_count)],
            "ground_truth_y": [0.0] * sample_count,
            "estimated_x": [float(index) for index in range(sample_count)],
            "estimated_y": [0.0] * sample_count,
            "position_error_m": [0.0] * sample_count,
            "label_failure": failure,
            "detector_failure": failure,
        }
    ).write_parquet(evaluation / "localization_samples.parquet")
    pl.DataFrame(
        {
            "expected_event_id": ["expected-1"],
            "observed_event_id": ["observed-1"],
            "detected": [True],
        }
    ).write_parquet(evaluation / "localization_event_matches.parquet")
    monkeypatch.setattr(api_module, "LOCALIZATION_EVAL_DIR", evaluation)

    payload = asyncio.run(api_module.localization_evaluation())

    assert payload["status"] == "available"
    assert payload["trajectory_sample_count"] <= 600
    assert any(row["label_failure"] for row in payload["trajectory"])


def test_camera_dropout_endpoint_uses_the_running_mission_injector(monkeypatch) -> None:
    calls: list[tuple[str, dict | None]] = []

    async def fake_replayer_post(path: str, query: dict | None = None) -> dict:
        calls.append((path, query))
        return {"status": "running", "scenario": "camera-dropout"}

    monkeypatch.setattr(api_module, "_replayer_post", fake_replayer_post)

    result = asyncio.run(api_module.camera_dropout())

    assert result["scenario"] == "camera-dropout"
    assert calls == [("/scenarios/camera-dropout", None)]


def test_start_forwards_the_selected_dataset(monkeypatch) -> None:
    calls: list[tuple[str, dict | None]] = []

    async def fake_replayer_post(path: str, query: dict | None = None) -> dict:
        calls.append((path, query))
        return {"status": "running", "dataset_id": "lilocbench_dynamics_0"}

    monkeypatch.setattr(api_module, "_replayer_post", fake_replayer_post)

    request = api_module.StartRequest(rate=5, dataset_id="lilocbench_dynamics_0")
    result = asyncio.run(api_module.start_run(request))

    assert result["dataset_id"] == "lilocbench_dynamics_0"
    assert calls == [
        (
            "/start",
            {"rate": 5, "dataset_id": "lilocbench_dynamics_0"},
        )
    ]


def test_upload_validates_and_publishes_a_recording(tmp_path, monkeypatch, write_bag) -> None:
    bag_directory = write_bag(
        tmp_path / "source",
        [("/imu/data", "sensor_msgs/msg/Imu", 1_000_000)],
    )
    source = next(bag_directory.glob("*.db3"))
    monkeypatch.setattr(api_module, "MAX_UPLOAD_BYTES", source.stat().st_size)
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    monkeypatch.setattr(api_module, "UPLOAD_DIR", upload_dir)

    class UploadRequest:
        headers: dict[str, str] = {}

        async def stream(self):
            yield source.read_bytes()

    result = asyncio.run(api_module.upload_dataset(UploadRequest(), "my mission.db3"))

    assert result["dataset_id"] == "upload:my_mission.db3"
    assert result["selectable"] is True
    assert result["capabilities"]["recordings"] == "not_analyzed"
    assert (upload_dir / "my_mission.db3").is_file()


def test_upload_handles_missing_catalog_match_without_stop_iteration(
    tmp_path, monkeypatch, write_bag
) -> None:
    bag_directory = write_bag(
        tmp_path / "source",
        [("/imu/data", "sensor_msgs/msg/Imu", 1_000_000)],
    )
    source = next(bag_directory.glob("*.db3"))
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    monkeypatch.setattr(api_module, "UPLOAD_DIR", upload_dir)
    monkeypatch.setattr(api_module, "MAX_UPLOAD_BYTES", source.stat().st_size)
    monkeypatch.setattr(api_module, "dataset_catalog", lambda **_kwargs: [])

    class UploadRequest:
        headers: dict[str, str] = {}

        async def stream(self):
            yield source.read_bytes()

    with pytest.raises(HTTPException) as raised:
        asyncio.run(api_module.upload_dataset(UploadRequest(), "missing_index.db3"))

    assert raised.value.status_code == 500
    assert "could not be indexed" in raised.value.detail


@pytest.mark.parametrize("content_length", ["", "abc", "-1", "+1", "1.5", " 1", "1,1", "１２"])
def test_upload_rejects_invalid_content_length_before_reading(
    content_length, tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(api_module, "UPLOAD_DIR", tmp_path)

    class UploadRequest:
        headers = {"content-length": content_length}

        async def stream(self):
            pytest.fail("Invalid headers must be rejected before reading the body")
            yield b""

    with pytest.raises(HTTPException) as raised:
        asyncio.run(api_module.upload_dataset(UploadRequest(), "mission.db3"))

    assert raised.value.status_code == 400
    assert not list(tmp_path.iterdir())


def test_upload_rejects_declared_oversize_before_reading(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(api_module, "UPLOAD_DIR", tmp_path)
    monkeypatch.setattr(api_module, "MAX_UPLOAD_BYTES", 4)

    class UploadRequest:
        headers = {"content-length": "5"}

        async def stream(self):
            pytest.fail("Oversized headers must be rejected before reading the body")
            yield b""

    with pytest.raises(HTTPException) as raised:
        asyncio.run(api_module.upload_dataset(UploadRequest(), "mission.db3"))

    assert raised.value.status_code == 413
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("headers", [{}, {"content-length": "1"}])
def test_upload_enforces_stream_limit_and_removes_partial_file(
    headers, tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(api_module, "UPLOAD_DIR", tmp_path)
    monkeypatch.setattr(api_module, "MAX_UPLOAD_BYTES", 4)

    class UploadRequest:
        async def stream(self):
            yield b"1234"
            assert len(list(tmp_path.glob(".upload-*"))) == 1
            yield b"5"
            pytest.fail("Stream must stop at the first byte beyond the limit")

    request = UploadRequest()
    request.headers = headers
    with pytest.raises(HTTPException) as raised:
        asyncio.run(api_module.upload_dataset(request, "mission.db3"))

    assert raised.value.status_code == 413
    assert not list(tmp_path.iterdir())


def test_cancelled_upload_removes_partial_file(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(api_module, "UPLOAD_DIR", tmp_path)

    class UploadRequest:
        headers = {}

        async def stream(self):
            yield b"partial"
            raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(api_module.upload_dataset(UploadRequest(), "mission.db3"))

    assert not list(tmp_path.iterdir())


def test_upload_rejects_unsupported_extensions(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(api_module, "UPLOAD_DIR", tmp_path)

    class UploadRequest:
        headers: dict[str, str] = {}

        async def stream(self):
            yield b"not-a-bag"

    with pytest.raises(HTTPException, match="supported ROS recording"):
        asyncio.run(api_module.upload_dataset(UploadRequest(), "archive.zip"))


@pytest.mark.parametrize("suffix", [".bag", ".db3", ".mcap"])
def test_upload_rejects_malformed_recordings_without_leaving_temporary_files(
    suffix, tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(api_module, "UPLOAD_DIR", tmp_path)

    class UploadRequest:
        headers: dict[str, str] = {}

        async def stream(self):
            yield b"not-a-ros-bag"

    with pytest.raises(HTTPException) as raised:
        asyncio.run(api_module.upload_dataset(UploadRequest(), f"broken{suffix}"))

    assert raised.value.status_code == 422
    assert not list(tmp_path.iterdir())


def test_api_restart_resumes_pending_summary_verification(monkeypatch) -> None:
    scheduled: list[str] = []

    monkeypatch.setattr(
        api_module.STORE,
        "snapshot",
        lambda: {
            "run_id": "restored-run",
            "run": {"payload": {"status": "summary_ready"}},
            "completion": {"verified": False},
        },
    )
    monkeypatch.setattr(api_module, "_schedule_summary_verification", scheduled.append)

    asyncio.run(api_module._resume_pending_summary_verification())

    assert scheduled == ["restored-run"]


def test_health_reports_each_runtime_authority(monkeypatch) -> None:
    class FakeTask:
        @staticmethod
        def done() -> bool:
            return False

    class FakeResponse:
        status = 200

        def __init__(self, payload: dict | None = None) -> None:
            self.payload = payload

        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            return None

        def read(self) -> bytes:
            return json.dumps(self.payload or {}).encode()

    def urlopen(url: str, timeout: int):
        del timeout
        if url.endswith("/jobs/overview"):
            return FakeResponse({"jobs": [{"state": "RUNNING"}]})
        return FakeResponse()

    monkeypatch.setattr(api_module.CONSUMER, "_task", FakeTask())
    monkeypatch.setattr(api_module.CONSUMER, "consumer", object())
    monkeypatch.setattr(api_module.urllib.request, "urlopen", urlopen)

    response = asyncio.run(api_module.health())
    payload = json.loads(response.body)
    assert response.status_code == 200
    assert payload["status"] == "ready"
    assert payload["mode"] == "streaming"
    assert payload["services"] == {
        "kafka": "ready",
        "flink": "ready",
        "flink_job": "ready",
        "projection_api": "ready",
        "replayer": "ready",
    }


def test_offline_mode_health_lifespan_and_replay_guards(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("WORKBENCH_MODE", "offline")
    upload_dir = tmp_path / "offline_uploads"
    monkeypatch.setattr(api_module, "UPLOAD_DIR", upload_dir)

    def fail_probe(*_args, **_kwargs):
        pytest.fail("Offline health check must not probe replayer or Flink")

    monkeypatch.setattr(api_module.urllib.request, "urlopen", fail_probe)

    response = asyncio.run(api_module.health())
    assert response.status_code == 200
    assert json.loads(response.body) == {
        "status": "ready",
        "mode": "offline",
        "read_only": False,
        "public_demo": False,
        "services": {"projection_api": "ready"},
        "source": "offline_recordings",
    }

    async def fail_async(*_args, **_kwargs):
        pytest.fail("Offline lifespan must not touch ProjectionConsumer or streaming verification")

    monkeypatch.setattr(api_module.CONSUMER, "start", fail_async)
    monkeypatch.setattr(api_module.CONSUMER, "stop", fail_async)
    monkeypatch.setattr(api_module, "_resume_pending_summary_verification", fail_async)

    async def run_lifespan() -> None:
        async with api_module.lifespan(app):
            assert upload_dir.is_dir()

    asyncio.run(run_lifespan())

    for call in (
        lambda: api_module.start_run(api_module.StartRequest()),
        api_module.pause_run,
        api_module.resume_run,
        api_module.restart_run,
        api_module.camera_dropout,
    ):
        with pytest.raises(HTTPException) as raised:
            asyncio.run(call())
        assert raised.value.status_code == 409
        assert raised.value.detail == "Replay streaming is disabled in offline mode."


def test_workbench_mode_rejects_unknown_value(monkeypatch) -> None:
    monkeypatch.setenv("WORKBENCH_MODE", "invalid_mode")
    with pytest.raises(ValueError, match="Unsupported WORKBENCH_MODE"):
        api_module.workbench_mode()


def test_flink_summary_exposes_curated_runtime_authorities(monkeypatch) -> None:
    class FakeResponse:
        status = 200

        def __init__(self, payload):
            self.payload = payload

        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            return None

        def read(self) -> bytes:
            return json.dumps(self.payload).encode()

    calls: list[str] = []

    def urlopen(url: str, timeout: int):
        del timeout
        path = url.split("http://flink-jobmanager:8081", 1)[-1]
        calls.append(path)
        if path == "/jobs/overview":
            return FakeResponse({"jobs": [{"jid": "job-1", "state": "RUNNING"}]})
        if path == "/jobs/job-1/checkpoints":
            return FakeResponse(
                {
                    "latest": {
                        "completed": {
                            "id": 7,
                            "status": "COMPLETED",
                            "latest_ack_timestamp": 98_000,
                            "end_to_end_duration": 125,
                        }
                    }
                }
            )
        if path == "/jobs/job-1":
            return FakeResponse(
                {
                    "vertices": [
                        {
                            "id": "source",
                            "name": "Source: telemetry-kafka-source",
                            "metrics": {"read-records": 20, "write-records": 20},
                        },
                        {
                            "id": "topic-health",
                            "name": "stateful-topic-health -> metrics",
                            "metrics": {"read-records": 20, "write-records": 10},
                        },
                    ]
                }
            )
        available = {
            "/jobs/job-1/vertices/source/subtasks/metrics": [
                {"id": "KafkaSourceReader.records-lag-max"}
            ],
            "/jobs/job-1/vertices/topic-health/subtasks/metrics": [
                {"id": "currentInputWatermark"},
                {"id": "robot_telemetry.events_processed"},
                {"id": "robot_telemetry.accepted_late_events"},
                {"id": "robot_telemetry.duplicate_events"},
                {"id": "robot_telemetry.too_late_events"},
            ],
            "/jobs/job-1/metrics": [{"id": "numRestarts"}],
        }
        if path in available:
            return FakeResponse(available[path])
        metric_values = {
            "KafkaSourceReader.records-lag-max": 3,
            "currentInputWatermark": 67_010,
            "robot_telemetry.events_processed": 1_000,
            "robot_telemetry.accepted_late_events": 2,
            "robot_telemetry.duplicate_events": 1,
            "robot_telemetry.too_late_events": 0,
            "numRestarts": 4,
        }
        if "?get=" in path:
            metric_ids = path.split("?get=", 1)[1].split("&", 1)[0].split(",")
            aggregate = path.split("&agg=", 1)[1]
            return FakeResponse(
                [
                    {"id": metric_id, aggregate: str(metric_values[metric_id])}
                    for metric_id in metric_ids
                ]
            )
        raise AssertionError(f"Unexpected Flink URL: {url}")

    monkeypatch.setattr(api_module.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(api_module.time, "time", lambda: 100.0)

    payload = asyncio.run(api_module.flink_summary())

    assert payload["status"] == "available"
    assert payload["consumer_lag"] == 3
    assert payload["watermark_ms"] == 67_010
    assert payload["checkpoints"] == {
        "id": 7,
        "status": "COMPLETED",
        "completed_at_ms": 98_000,
        "age_ms": 2_000,
        "duration_ms": 125,
    }
    assert payload["restarts"] == 4
    assert payload["records_in"] == 40
    assert payload["records_out"] == 30
    assert payload["events_processed"] == 1_000
    assert payload["accepted_late_events"] == 2
    assert payload["duplicate_events"] == 1
    assert payload["too_late_events"] == 0
    assert payload["projection_lag"] is None

    topic_metrics_prefix = "/jobs/job-1/vertices/topic-health/subtasks/metrics"
    topic_list_calls = [call for call in calls if call == topic_metrics_prefix]
    topic_metric_calls = [call for call in calls if call.startswith(topic_metrics_prefix)]
    assert len(topic_list_calls) == 1
    assert len(topic_metric_calls) == 3
    assert len(calls) == 10
    assert any(
        call.startswith("/jobs/job-1/vertices/topic-health/subtasks/metrics?get=")
        and call.endswith("&agg=sum")
        and "robot_telemetry.events_processed" in call
        and "robot_telemetry.accepted_late_events" in call
        and "robot_telemetry.duplicate_events" in call
        and "robot_telemetry.too_late_events" in call
        for call in topic_metric_calls
    )


def test_flink_summary_offline_mode_skips_flink_probes(monkeypatch) -> None:
    monkeypatch.setenv("WORKBENCH_MODE", "offline")

    def fail_urlopen(*_args, **_kwargs):
        pytest.fail("Offline flink_summary must not probe FLINK_URL")

    monkeypatch.setattr(api_module.urllib.request, "urlopen", fail_urlopen)

    payload = asyncio.run(api_module.flink_summary())

    assert payload == {
        "status": "unknown",
        "job": None,
        "consumer_lag": None,
        "watermark_ms": None,
        "checkpoints": None,
        "restarts": None,
        "records_in": None,
        "records_out": None,
        "events_processed": None,
        "accepted_late_events": None,
        "duplicate_events": None,
        "too_late_events": None,
        "projection_lag": None,
    }


def test_workbench_catalog_separates_evaluation_from_replay(tmp_path, monkeypatch):
    from demo.common.datasets import ReplayDataset

    monkeypatch.setattr(api_module, "ROOT", tmp_path)
    monkeypatch.setattr(
        api_module.localization_investigation,
        "metadata",
        lambda _: {
            "status": "available",
            "evaluation_id": "version1",
            "dataset": "tuhh_robot_localization_failure_prediction_v1",
            "runs": [{"run_id": "one"}],
            "recordings": ["one.parquet"],
            "duration_ms": 123,
        },
    )
    upload = ReplayDataset(
        "upload:a.bag",
        "A",
        "Uploaded",
        "user_upload",
        "rosbag1",
        tmp_path / "a.bag",
        "ready",
        uploaded=True,
        role="user_upload",
    )
    demo = ReplayDataset(
        "warehouse_run_17",
        "Warehouse Run 17",
        "Synthetic",
        "built_in",
        "rosbag2_mcap",
        tmp_path / "demo.mcap",
        "ready",
        role="controlled_demo",
    )
    result = api_module.workbench_catalog([demo, upload], [])
    assert result[0]["capabilities"] == {
        "health": "ready",
        "recordings": "unsupported",
        "localization": "unsupported",
    }
    assert result[1]["capabilities"] == {
        "health": "ready",
        "recordings": "not_analyzed",
        "localization": "unsupported",
    }
    assert result[2]["dataset_id"] == "localization:version1"
    assert result[2]["selectable"] is False
    assert result[2]["capabilities"]["localization"] == "ready"
    assert len(result[2]["runs"]) == 1
    assert "path" not in result[1]


def test_datasets_endpoint_loads_each_bundle_at_most_once_and_exposes_dynamic_states(
    tmp_path, monkeypatch
) -> None:
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    upload_bag = upload_dir / "sample.mcap"
    upload_bag.write_bytes(b"upload-bag")

    local_dir = tmp_path / "local_bags"
    local_dir.mkdir()
    local_bag = local_dir / "field_run.mcap"
    local_bag.write_bytes(b"local-bag")

    monkeypatch.setenv("WORKBENCH_MODE", "offline")
    monkeypatch.setenv("LOCAL_BAG_ROOTS", str(local_dir))
    monkeypatch.setenv("INVESTIGATIONS_DIR", str(tmp_path / "investigations"))
    monkeypatch.setattr(api_module, "ROOT", tmp_path)
    monkeypatch.setattr(api_module, "FIXTURE", tmp_path / "missing_fixture.mcap")
    monkeypatch.setattr(api_module, "UPLOAD_DIR", upload_dir)
    monkeypatch.setattr(
        api_module.localization_investigation,
        "metadata",
        lambda _: {"status": "unavailable"},
    )

    from ros_telemetry_analytics.discovery import discover_bags

    local_source = discover_bags([local_dir])[0]
    local_id = f"local:{local_source.bag_id}"
    upload_id = "upload:sample.mcap"

    def fake_resolve_specs(root, *, upload_dir=None, local_roots=()):
        assert upload_dir == tmp_path / "uploads"
        assert tuple(local_roots) == (local_dir.resolve(),)
        return {
            upload_id: {
                "name": "Sample",
                "input": str(upload_bag),
                "profile": None,
                "role": "user_upload",
                "purpose": "Uploaded recording",
                "source": "user_upload",
                "license": "not recorded",
                "reference_topics": [],
            },
            local_id: {
                "name": "Field Run",
                "input": str(local_bag),
                "profile": None,
                "role": "local_recording",
                "purpose": "Local recording",
                "source": "local_filesystem",
                "license": "not recorded",
                "reference_topics": [],
            },
        }

    built: set[str] = set()
    load_counts: dict[str, int] = {}

    def fake_load_bundle(
        root, output, dataset_id, analysis_id=None, *, upload_dir=None, local_roots=(), spec=None
    ):
        load_counts[dataset_id] = load_counts.get(dataset_id, 0) + 1
        if dataset_id not in built:
            raise FileNotFoundError(dataset_id)
        return tmp_path / "bundle", {
            "status": "ready",
            "analysis_id": "a" * 32,
            "duration_s": 12.5,
            "integrity": {"verified": True},
            "preview_count": 2,
            "coverage": [{"topic": "/imu/data"}],
            "created_at": "2026-01-01T00:00:00Z",
            "interpretation": "Observed timing and sensor metrics.",
        }

    monkeypatch.setattr(
        api_module.recording_investigation.evidence,
        "resolve_specs",
        fake_resolve_specs,
        raising=False,
    )
    monkeypatch.setattr(
        api_module.recording_investigation.evidence, "load_bundle", fake_load_bundle
    )

    before = asyncio.run(api_module.datasets())
    by_id_before = {row["dataset_id"]: row for row in before["datasets"]}
    assert by_id_before[upload_id]["capabilities"]["recordings"] == "not_analyzed"
    assert by_id_before[local_id]["capabilities"]["recordings"] == "not_analyzed"
    assert by_id_before[local_id]["capabilities"]["health"] == "unsupported"
    assert by_id_before[local_id]["selectable"] is False
    assert by_id_before["warehouse_run_17"]["capabilities"]["recordings"] == "unsupported"
    assert load_counts == {upload_id: 1, local_id: 1}

    built.update({upload_id, local_id})
    load_counts.clear()
    after = asyncio.run(api_module.datasets())
    by_id_after = {row["dataset_id"]: row for row in after["datasets"]}
    assert by_id_after[upload_id]["capabilities"]["recordings"] == "ready"
    assert by_id_after[local_id]["capabilities"]["recordings"] == "ready"
    assert by_id_after[local_id]["coverage"] == [{"topic": "/imu/data"}]
    assert by_id_after[local_id]["mission_duration_ms"] == 12_500
    assert load_counts == {upload_id: 1, local_id: 1}


def test_static_ui_mount_serves_spa_without_shadowing_api(tmp_path) -> None:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html><body>Workbench UI</body></html>", encoding="utf-8")
    (dist / "assets" / "app.js").write_text("console.log('ok');", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("do-not-leak", encoding="utf-8")

    test_app = FastAPI()

    @test_app.get("/healthz")
    async def healthz():
        return {"status": "ready"}

    @test_app.get("/api/health")
    async def api_health():
        return {"status": "ready", "mode": "offline"}

    assert api_module.mount_static_ui(test_app, dist) is True

    def get(path: str) -> SimpleNamespace:
        async def call():
            messages = []

            received = False
            disconnected = asyncio.Event()

            async def receive():
                nonlocal received
                if not received:
                    received = True
                    return {"type": "http.request", "body": b"", "more_body": False}
                await disconnected.wait()
                return {"type": "http.disconnect"}

            async def send(message):
                messages.append(message)

            await test_app(
                {
                    "type": "http",
                    "http_version": "1.1",
                    "method": "GET",
                    "scheme": "http",
                    "path": path,
                    "raw_path": path.encode(),
                    "query_string": b"",
                    "headers": [],
                    "client": ("test", 123),
                    "server": ("test", 80),
                    "root_path": "",
                },
                receive,
                send,
            )
            return SimpleNamespace(
                status_code=messages[0]["status"],
                body=b"".join(m.get("body", b"") for m in messages).decode("utf-8"),
            )

        return asyncio.run(call())

    assert get("/healthz").status_code == 200
    assert json.loads(get("/api/health").body)["mode"] == "offline"
    assert get("/api/nonexistent").status_code == 404
    assert "Workbench UI" in get("/").body
    assert "Workbench UI" in get("/recordings/local:bag").body
    assert "console.log('ok');" in get("/assets/app.js").body
    traversal = get("/../secret.txt")
    assert "do-not-leak" not in traversal.body


def test_local_bag_roots_parses_pathsep_and_deduplicates(tmp_path, monkeypatch) -> None:
    dir_a = tmp_path / "a"
    dir_b = tmp_path / "b"
    monkeypatch.setenv(
        "LOCAL_BAG_ROOTS",
        os.pathsep.join([str(dir_a), "", str(dir_b), str(dir_a)]),
    )
    assert api_module.local_bag_roots() == (dir_a.resolve(), dir_b.resolve())


def test_selected_localization_rejects_other_dataset_and_obsolete_version(monkeypatch):
    monkeypatch.setattr(
        api_module.localization_investigation,
        "metadata",
        lambda _: {
            "status": "available",
            "evaluation_id": "current",
        },
    )
    for dataset_id in ("tum_vi_room4_512", "localization:old"):
        with pytest.raises(HTTPException) as error:
            asyncio.run(api_module.localization_evaluation(dataset_id))
        assert error.value.status_code == 409


def test_offline_datasets_hides_synthetic_fixture_and_prioritizes_defaults(
    tmp_path, monkeypatch
) -> None:
    from demo.common.datasets import ReplayDataset

    monkeypatch.setenv("WORKBENCH_MODE", "offline")
    monkeypatch.setenv("LOCAL_BAG_ROOTS", "")
    monkeypatch.setenv("INVESTIGATIONS_DIR", str(tmp_path / "investigations"))
    monkeypatch.setattr(api_module, "ROOT", tmp_path)
    monkeypatch.setattr(api_module, "UPLOAD_DIR", tmp_path / "uploads")

    demo_fixture = ReplayDataset(
        "warehouse_run_17",
        "Warehouse Run 17 · Controlled demo",
        "Synthetic",
        "built_in",
        "rosbag2_mcap",
        tmp_path / "demo.mcap",
        "ready",
        role="controlled_demo",
    )

    def make_recording(
        dataset_id: str, *, catalog_visible: bool = True, selectable: bool = True
    ) -> ReplayDataset:
        return ReplayDataset(
            dataset_id,
            dataset_id,
            "Recording",
            "public_dataset",
            "rosbag1",
            (tmp_path / f"{dataset_id}.bag") if selectable else None,
            "ready" if selectable else "not_installed",
            role="real_recording",
            catalog_visible=catalog_visible,
        )

    def run_datasets(
        catalog_items: list[ReplayDataset],
        prepared_rows: list[dict],
        *,
        localization_available: bool = False,
    ) -> dict:
        monkeypatch.setattr(api_module, "dataset_catalog", lambda **_kwargs: catalog_items)
        monkeypatch.setattr(
            api_module,
            "_prepared_catalog",
            lambda *_args, **_kwargs: (
                [{**row, "_bundle_loaded": True} for row in prepared_rows],
                {},
            ),
        )
        monkeypatch.setattr(
            api_module.localization_investigation,
            "metadata",
            lambda _: (
                {
                    "status": "available",
                    "evaluation_id": "eval_v1",
                    "dataset": "tuhh_robot_localization_failure_prediction_v1",
                    "runs": [{"run_id": "r1"}],
                    "recordings": ["r1.parquet"],
                    "duration_ms": 500,
                }
                if localization_available
                else {"status": "unavailable"}
            ),
        )
        return asyncio.run(api_module.datasets())

    # 1. ready beats limited, not_analyzed, stale, localization; synthetic demo is hidden
    payload = run_datasets(
        [
            demo_fixture,
            make_recording("hidden_ready", catalog_visible=False),
            make_recording("stale_rec"),
            make_recording("not_analyzed_rec"),
            make_recording("limited_rec"),
            make_recording("ready_rec"),
        ],
        [
            {"dataset_id": "hidden_ready", "status": "ready"},
            {"dataset_id": "stale_rec", "status": "stale"},
            {"dataset_id": "not_analyzed_rec", "status": "not_analyzed"},
            {"dataset_id": "limited_rec", "status": "limited"},
            {"dataset_id": "ready_rec", "status": "ready"},
        ],
        localization_available=True,
    )
    by_id = {row["dataset_id"]: row for row in payload["datasets"]}
    assert by_id["warehouse_run_17"]["catalog_visible"] is False
    assert payload["default_dataset_id"] == "ready_rec"

    # 2. limited beats not_analyzed, stale, localization
    payload = run_datasets(
        [
            demo_fixture,
            make_recording("stale_rec"),
            make_recording("not_analyzed_rec"),
            make_recording("limited_rec"),
        ],
        [
            {"dataset_id": "stale_rec", "status": "stale"},
            {"dataset_id": "not_analyzed_rec", "status": "not_analyzed"},
            {"dataset_id": "limited_rec", "status": "limited"},
        ],
        localization_available=True,
    )
    assert payload["default_dataset_id"] == "limited_rec"

    # 3. not_analyzed beats stale, localization
    payload = run_datasets(
        [
            demo_fixture,
            make_recording("stale_rec"),
            make_recording("not_analyzed_rec"),
        ],
        [
            {"dataset_id": "stale_rec", "status": "stale"},
            {"dataset_id": "not_analyzed_rec", "status": "not_analyzed"},
        ],
        localization_available=True,
    )
    assert payload["default_dataset_id"] == "not_analyzed_rec"

    # 4. stale beats localization
    payload = run_datasets(
        [demo_fixture, make_recording("stale_rec")],
        [{"dataset_id": "stale_rec", "status": "stale"}],
        localization_available=True,
    )
    assert payload["default_dataset_id"] == "stale_rec"

    # 5. localization beats fallback DEFAULT_DATASET_ID when no visible recording exists
    payload = run_datasets(
        [demo_fixture, make_recording("uninstalled_rec", catalog_visible=False, selectable=False)],
        [{"dataset_id": "uninstalled_rec", "status": "not_installed"}],
        localization_available=True,
    )
    assert payload["default_dataset_id"] == "localization:eval_v1"

    # 6. fallback to DEFAULT_DATASET_ID only when nothing else exists
    payload = run_datasets([demo_fixture], [], localization_available=False)
    assert payload["default_dataset_id"] == "warehouse_run_17"


def test_streaming_datasets_keeps_synthetic_fixture_visible(tmp_path, monkeypatch) -> None:
    from demo.common.datasets import ReplayDataset

    monkeypatch.setenv("WORKBENCH_MODE", "streaming")
    monkeypatch.setenv("LOCAL_BAG_ROOTS", "")
    monkeypatch.setenv("INVESTIGATIONS_DIR", str(tmp_path / "investigations"))
    monkeypatch.setattr(api_module, "ROOT", tmp_path)
    monkeypatch.setattr(api_module, "UPLOAD_DIR", tmp_path / "uploads")

    demo_fixture = ReplayDataset(
        "warehouse_run_17",
        "Warehouse Run 17 · Controlled demo",
        "Synthetic",
        "built_in",
        "rosbag2_mcap",
        tmp_path / "demo.mcap",
        "ready",
        role="controlled_demo",
    )
    monkeypatch.setattr(api_module, "dataset_catalog", lambda **_kwargs: [demo_fixture])
    monkeypatch.setattr(api_module, "_prepared_catalog", lambda *_args, **_kwargs: ([], {}))
    monkeypatch.setattr(
        api_module.localization_investigation,
        "metadata",
        lambda _: {"status": "unavailable"},
    )

    payload = asyncio.run(api_module.datasets())
    by_id = {row["dataset_id"]: row for row in payload["datasets"]}
    assert by_id["warehouse_run_17"]["catalog_visible"] is not False
    assert payload["default_dataset_id"] == "warehouse_run_17"


def test_public_demo_mode_enforces_read_only_catalog_defaults_and_security_headers(
    tmp_path, monkeypatch
) -> None:
    from demo.common.datasets import ReplayDataset

    monkeypatch.setenv("WORKBENCH_MODE", "streaming")
    monkeypatch.setenv("WORKBENCH_PUBLIC_DEMO", "1")
    monkeypatch.delenv("WEB_ORIGIN", raising=False)
    monkeypatch.delenv("WORKBENCH_DEFAULT_DATASET", raising=False)

    assert api_module.public_demo_mode() is True
    assert api_module.workbench_mode() == "offline"
    assert api_module._cors_config() == {"allow_origins": []}

    # /api/health reports offline + read_only + public_demo and attaches security headers.
    async def get_health() -> tuple[int, dict[str, str], dict]:
        messages = []

        received = False
        disconnected = asyncio.Event()

        async def receive():
            nonlocal received
            if not received:
                received = True
                return {"type": "http.request", "body": b"", "more_body": False}
            await disconnected.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            messages.append(message)

        await app(
            {
                "type": "http",
                "http_version": "1.1",
                "method": "GET",
                "scheme": "http",
                "path": "/api/health",
                "raw_path": b"/api/health",
                "query_string": b"",
                "headers": [],
                "client": ("test", 123),
                "server": ("test", 80),
                "root_path": "",
            },
            receive,
            send,
        )
        headers = {
            key.decode("latin1").lower(): value.decode("latin1")
            for key, value in messages[0].get("headers", [])
        }
        body = json.loads(b"".join(m.get("body", b"") for m in messages))
        return messages[0]["status"], headers, body

    status, headers, health_body = asyncio.run(get_health())
    assert status == 200
    assert health_body == {
        "status": "ready",
        "mode": "offline",
        "read_only": True,
        "public_demo": True,
        "services": {"projection_api": "ready"},
        "source": "offline_recordings",
    }
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["x-frame-options"] == "DENY"
    assert headers["referrer-policy"] == "no-referrer"
    assert headers["permissions-policy"] == "camera=(), microphone=(), geolocation=()"
    assert "default-src 'self'" in headers["content-security-policy"]
    assert "img-src 'self' data:" in headers["content-security-policy"]
    assert "frame-ancestors 'none'" in headers["content-security-policy"]

    # POST /api/datasets/upload is blocked with 403 before reading body or touching disk.
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    monkeypatch.setattr(api_module, "UPLOAD_DIR", upload_dir)

    class FailStreamRequest:
        headers: dict[str, str] = {}

        async def stream(self):
            pytest.fail("Public demo mode must reject uploads before reading body")
            yield b""

    with pytest.raises(HTTPException) as raised:
        asyncio.run(api_module.upload_dataset(FailStreamRequest(), "mission.mcap"))
    assert raised.value.status_code == 403
    assert "public demo mode" in raised.value.detail.lower()
    assert not list(upload_dir.iterdir())

    # Catalog hides unready/not_analyzed/not_installed/synthetic, excludes uploads/local,
    # exposes frozen ready/limited bundles, and honors WORKBENCH_DEFAULT_DATASET.
    monkeypatch.setattr(api_module, "ROOT", tmp_path)
    monkeypatch.setenv("INVESTIGATIONS_DIR", str(tmp_path / "investigations"))
    monkeypatch.setenv("LOCAL_BAG_ROOTS", str(tmp_path / "local"))

    catalog_items = [
        ReplayDataset(
            "warehouse_run_17",
            "Warehouse Run 17",
            "Synthetic",
            "built_in",
            "rosbag2_mcap",
            None,
            "not_installed",
            role="controlled_demo",
        ),
        ReplayDataset(
            "upload:secret.mcap",
            "Secret",
            "Upload",
            "user_upload",
            "rosbag2_mcap",
            upload_dir / "secret.mcap",
            "ready",
            uploaded=True,
            role="user_upload",
        ),
        ReplayDataset(
            "local:private_run",
            "Private Run",
            "Local",
            "local_filesystem",
            "rosbag2_mcap",
            tmp_path / "private.mcap",
            "ready",
            role="local_recording",
        ),
        ReplayDataset(
            "frozen_ready_a",
            "Frozen Ready A",
            "Prepared frozen bundle",
            "public_dataset",
            "rosbag1",
            None,
            "not_installed",
            role="real_recording",
            catalog_visible=False,
        ),
        ReplayDataset(
            "frozen_ready_b",
            "Frozen Ready B",
            "Preferred frozen bundle",
            "public_dataset",
            "rosbag1",
            None,
            "not_installed",
            role="real_recording",
            catalog_visible=False,
        ),
        ReplayDataset(
            "not_analyzed_rec",
            "Not Analyzed",
            "Unprepared",
            "public_dataset",
            "rosbag1",
            tmp_path / "unprepared.bag",
            "ready",
            role="real_recording",
            catalog_visible=True,
        ),
        ReplayDataset(
            "not_installed_rec",
            "Not Installed",
            "Missing",
            "public_dataset",
            "rosbag1",
            None,
            "not_installed",
            role="real_recording",
            catalog_visible=False,
        ),
    ]
    prepared_calls: list[dict] = []

    def fake_prepared(
        _root, _output, *, upload_dir=None, local_roots=(), allow_frozen_bundle=False
    ):
        prepared_calls.append(
            {
                "upload_dir": upload_dir,
                "local_roots": tuple(local_roots),
                "allow_frozen_bundle": allow_frozen_bundle,
            }
        )
        return (
            [
                {"dataset_id": "frozen_ready_a", "status": "ready", "_bundle_loaded": True},
                {"dataset_id": "frozen_ready_b", "status": "limited", "_bundle_loaded": True},
                {
                    "dataset_id": "not_analyzed_rec",
                    "status": "not_analyzed",
                    "_bundle_loaded": True,
                },
                {
                    "dataset_id": "not_installed_rec",
                    "status": "not_installed",
                    "_bundle_loaded": True,
                },
            ],
            {},
        )

    monkeypatch.setattr(api_module, "dataset_catalog", lambda **_kwargs: catalog_items)
    monkeypatch.setattr(api_module, "_prepared_catalog", fake_prepared)
    monkeypatch.setattr(
        api_module.localization_investigation,
        "metadata",
        lambda _: {
            "status": "available",
            "evaluation_id": "eval_demo",
            "dataset": "tuhh_robot_localization_failure_prediction_v1",
            "runs": [{"run_id": "r1"}],
            "recordings": ["r1.parquet"],
            "duration_ms": 500,
        },
    )

    monkeypatch.setenv("WORKBENCH_DEFAULT_DATASET", "frozen_ready_b")
    payload = asyncio.run(api_module.datasets())
    assert prepared_calls == [{"upload_dir": None, "local_roots": (), "allow_frozen_bundle": True}]
    by_id = {row["dataset_id"]: row for row in payload["datasets"]}
    assert "upload:secret.mcap" not in by_id
    assert "local:private_run" not in by_id
    assert by_id["warehouse_run_17"]["catalog_visible"] is False
    assert by_id["not_analyzed_rec"]["catalog_visible"] is False
    assert by_id["not_installed_rec"]["catalog_visible"] is False
    assert by_id["frozen_ready_a"]["catalog_visible"] is True
    assert by_id["frozen_ready_a"]["status"] == "ready"
    assert by_id["frozen_ready_b"]["catalog_visible"] is True
    assert by_id["frozen_ready_b"]["status"] == "limited"
    assert by_id["localization:eval_demo"]["catalog_visible"] is True
    assert payload["default_dataset_id"] == "frozen_ready_b"

    # Unready WORKBENCH_DEFAULT_DATASET falls back to existing priority order.
    monkeypatch.setenv("WORKBENCH_DEFAULT_DATASET", "not_analyzed_rec")
    fallback_payload = asyncio.run(api_module.datasets())
    assert fallback_payload["default_dataset_id"] == "frozen_ready_a"


def test_offline_sse_returns_409_projection_store_is_lazy_and_cors_exposes_clip_headers(
    tmp_path, monkeypatch
) -> None:
    from starlette.middleware.cors import CORSMiddleware

    from demo.api.store import ProjectionStore

    # 1. ProjectionStore does not create directories or SQLite files on construction.
    db_path = tmp_path / "never_created" / "projection.db"
    lazy_store = ProjectionStore(db_path, tmp_path / "demo_out")
    assert not db_path.parent.exists()
    assert not db_path.exists()

    # 2. Offline snapshot / current_run return empty structures without touching SQLite.
    monkeypatch.setenv("WORKBENCH_MODE", "offline")
    monkeypatch.setattr(api_module, "STORE", lazy_store)
    snap = asyncio.run(api_module.snapshot())
    assert snap["run_id"] is None
    assert snap["topics"] == []
    current = asyncio.run(api_module.current_run())
    assert current["run_id"] is None
    assert not db_path.parent.exists()
    assert not db_path.exists()

    # 3. SSE endpoints return 409 in offline and public demo modes.
    dummy_request = SimpleNamespace(is_disconnected=lambda: False)
    with pytest.raises(HTTPException) as offline_sse:
        asyncio.run(api_module.events(dummy_request))
    assert offline_sse.value.status_code == 409

    monkeypatch.setenv("WORKBENCH_MODE", "streaming")
    monkeypatch.setenv("WORKBENCH_PUBLIC_DEMO", "1")
    with pytest.raises(HTTPException) as public_sse:
        asyncio.run(api_module.events(dummy_request))
    assert public_sse.value.status_code == 409

    # 4. CORSMiddleware exposes clip download headers for cross-origin browsers.
    cors_mw = next(mw for mw in app.user_middleware if mw.cls is CORSMiddleware)
    exposed = set(cors_mw.kwargs.get("expose_headers", ()))
    assert {
        "Content-Disposition",
        "X-Clip-Start-Ns",
        "X-Clip-End-Ns",
        "X-Clip-Message-Count",
    } <= exposed


def test_public_demo_isolates_replay_reads_from_persisted_sqlite_store(
    tmp_path, monkeypatch
) -> None:
    from demo.api.store import ProjectionStore

    db_path = tmp_path / "projection.db"
    populated_store = ProjectionStore(db_path, tmp_path / "demo_out")
    populated_store.project(
        stream_kind="metric",
        payload={
            "metric_id": "run-status-1",
            "revision": 1,
            "run_id": "private-run-1",
            "metric_type": "run_status",
            "stream_timestamp_ms": 1_000,
            "payload": {"status": "running", "dataset_id": "upload:private.mcap"},
        },
        kafka_topic="telemetry.metrics.v1",
        kafka_partition=0,
        kafka_offset=0,
    )
    assert db_path.exists()
    assert populated_store.snapshot()["run_id"] == "private-run-1"

    monkeypatch.setattr(api_module, "STORE", populated_store)
    monkeypatch.setenv("WORKBENCH_PUBLIC_DEMO", "1")
    monkeypatch.setenv("WORKBENCH_MODE", "streaming")

    snap = asyncio.run(api_module.snapshot(run_id=None))
    assert snap == populated_store.empty_snapshot()
    assert snap["run_id"] is None

    current = asyncio.run(api_module.current_run())
    assert current["run_id"] is None
    assert current["run"] is None

    # Non-public offline mode continues to read an existing persisted DB.
    monkeypatch.setenv("WORKBENCH_PUBLIC_DEMO", "0")
    monkeypatch.setenv("WORKBENCH_MODE", "offline")
    assert asyncio.run(api_module.snapshot(run_id=None))["run_id"] == "private-run-1"
    assert asyncio.run(api_module.current_run())["run_id"] == "private-run-1"


def test_security_headers_allow_docs_csp_on_docs_routes_and_keep_strict_csp_elsewhere() -> None:
    async def get_headers(path: str) -> tuple[int, dict[str, str]]:
        messages = []
        received = False
        disconnected = asyncio.Event()

        async def receive():
            nonlocal received
            if not received:
                received = True
                return {"type": "http.request", "body": b"", "more_body": False}
            await disconnected.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            messages.append(message)

        await app(
            {
                "type": "http",
                "http_version": "1.1",
                "method": "GET",
                "scheme": "http",
                "path": path,
                "raw_path": path.encode(),
                "query_string": b"",
                "headers": [],
                "client": ("test", 123),
                "server": ("test", 80),
                "root_path": "",
            },
            receive,
            send,
        )
        headers = {
            key.decode("latin1").lower(): value.decode("latin1")
            for key, value in messages[0].get("headers", [])
        }
        return messages[0]["status"], headers

    docs_status, docs_headers = asyncio.run(get_headers("/docs"))
    assert docs_status == 200
    assert "https://cdn.jsdelivr.net" in docs_headers["content-security-policy"]
    assert (
        "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net"
        in docs_headers["content-security-policy"]
    )
    assert "https://fastapi.tiangolo.com" in docs_headers["content-security-policy"]

    health_status, health_headers = asyncio.run(get_headers("/api/health"))
    assert health_status in {200, 503}
    assert "script-src 'self';" in health_headers["content-security-policy"]
    assert "https://cdn.jsdelivr.net" not in health_headers["content-security-policy"]

    root_status, root_headers = asyncio.run(get_headers("/"))
    assert root_status in {200, 404}
    assert "script-src 'self';" in root_headers["content-security-policy"]
    assert "https://cdn.jsdelivr.net" not in root_headers["content-security-policy"]


def test_prepared_catalog_resolves_specs_once_across_multiple_local_bags(
    tmp_path, monkeypatch
) -> None:
    local_dir = tmp_path / "local_bags"
    local_dir.mkdir()
    for name in ("a.mcap", "b.mcap", "c.mcap"):
        (local_dir / name).write_bytes(b"placeholder")

    resolve_calls = 0
    original_resolve_specs = api_module.recording_investigation.evidence.resolve_specs

    def counting_resolve_specs(*args, **kwargs):
        nonlocal resolve_calls
        resolve_calls += 1
        return original_resolve_specs(*args, **kwargs)

    monkeypatch.setattr(
        api_module.recording_investigation.evidence, "resolve_specs", counting_resolve_specs
    )

    records, specs = api_module._prepared_catalog(
        tmp_path, tmp_path / "investigations", local_roots=(local_dir,)
    )
    assert len(records) == 3
    assert len(specs) == 3
    assert resolve_calls == 1


def _asgi_get(
    target_app: FastAPI,
    path: str,
    headers: dict[str, str] | None = None,
    *,
    root_path: str = "",
) -> tuple[int, dict[str, str], bytes]:
    async def call() -> list[dict]:
        messages: list[dict] = []
        received = False
        disconnected = asyncio.Event()

        async def receive():
            nonlocal received
            if not received:
                received = True
                return {"type": "http.request", "body": b"", "more_body": False}
            await disconnected.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            messages.append(message)

        await target_app(
            {
                "type": "http",
                "http_version": "1.1",
                "method": "GET",
                "scheme": "http",
                "path": path,
                "raw_path": path.encode(),
                "query_string": b"",
                "headers": [
                    (key.lower().encode("latin1"), value.encode("latin1"))
                    for key, value in (headers or {}).items()
                ],
                "client": ("test", 123),
                "server": ("test", 80),
                "root_path": root_path,
            },
            receive,
            send,
        )
        return messages

    messages = asyncio.run(call())
    start = next(m for m in messages if m["type"] == "http.response.start")
    response_headers = {
        key.decode("latin1").lower(): value.decode("latin1")
        for key, value in start.get("headers", [])
    }
    body = b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")
    return start["status"], response_headers, body


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"])
def test_public_demo_hides_interactive_api_docs(monkeypatch, path) -> None:
    monkeypatch.setenv("WORKBENCH_PUBLIC_DEMO", "1")
    status, headers, _ = _asgi_get(app, path)
    assert status == 404
    assert "script-src 'self';" in headers["content-security-policy"]
    assert headers["x-frame-options"] == "DENY"

    monkeypatch.setenv("WORKBENCH_PUBLIC_DEMO", "0")
    status, _, _ = _asgi_get(app, path)
    assert status == 200


@pytest.mark.parametrize("path", ["/docs/", "/openapi.json/", "/redoc/"])
def test_public_demo_docs_gate_ignores_trailing_slashes(monkeypatch, path) -> None:
    monkeypatch.setenv("WORKBENCH_PUBLIC_DEMO", "1")
    status, _, body = _asgi_get(app, path)
    assert status == 404
    assert b"swagger" not in body.lower() and b"openapi" not in body.lower()


def test_public_demo_docs_gate_applies_under_a_root_path(monkeypatch) -> None:
    monkeypatch.setenv("WORKBENCH_PUBLIC_DEMO", "1")
    for path in ("/workbench/docs", "/workbench/openapi.json"):
        status, _, _ = _asgi_get(app, path, root_path="/workbench")
        assert status == 404

    monkeypatch.setenv("WORKBENCH_PUBLIC_DEMO", "0")
    status, headers, _ = _asgi_get(app, "/workbench/docs", root_path="/workbench")
    assert status == 200
    assert "https://cdn.jsdelivr.net" in headers["content-security-policy"]


def test_api_compresses_large_json_when_client_accepts_gzip(monkeypatch) -> None:
    import gzip

    monkeypatch.setenv("WORKBENCH_PUBLIC_DEMO", "0")
    status, headers, body = _asgi_get(app, "/openapi.json", {"Accept-Encoding": "gzip"})
    assert status == 200
    assert headers["content-encoding"] == "gzip"
    assert json.loads(gzip.decompress(body))["info"]["title"] == "ROS Workbench API"

    status, headers, body = _asgi_get(app, "/openapi.json")
    assert "content-encoding" not in headers
    assert json.loads(body)["info"]["title"] == "ROS Workbench API"


def test_static_ui_marks_fingerprinted_assets_immutable_and_revalidates_shell(tmp_path) -> None:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html><body>Workbench UI</body></html>", encoding="utf-8")
    (dist / "assets" / "index-abc123.js").write_text("console.log('ok');", encoding="utf-8")
    (dist / "favicon.svg").write_text("<svg/>", encoding="utf-8")
    test_app = FastAPI()
    assert api_module.mount_static_ui(test_app, dist) is True

    _, asset_headers, _ = _asgi_get(test_app, "/assets/index-abc123.js")
    assert asset_headers["cache-control"] == "public, max-age=31536000, immutable"
    _, favicon_headers, _ = _asgi_get(test_app, "/favicon.svg")
    assert favicon_headers["cache-control"] == "public, max-age=3600"
    for shell_path in ("/", "/index.html", "/recordings/deep-link", "/assets/missing.js"):
        _, shell_headers, body = _asgi_get(test_app, shell_path)
        assert shell_headers["cache-control"] == "no-cache"
        assert b"Workbench UI" in body


def test_gzip_leaves_binary_clip_downloads_uncompressed() -> None:
    from fastapi.middleware.gzip import GZipMiddleware
    from fastapi.responses import Response

    # Guard the production registration, then exercise the same settings.
    (registered,) = [m for m in app.user_middleware if m.cls is GZipMiddleware]
    assert "application/octet-stream" in registered.kwargs["exclude_content_types"]
    assert "text/event-stream" in registered.kwargs["exclude_content_types"]
    assert registered.kwargs["compresslevel"] == 6

    test_app = FastAPI()
    test_app.add_middleware(GZipMiddleware, *registered.args, **registered.kwargs)
    payload = b"\x89MCAP0\r\n" + bytes(64 * 1024)

    @test_app.get("/clip")
    async def clip():
        return Response(
            content=payload,
            media_type="application/octet-stream",
            headers={"X-Clip-Message-Count": "3"},
        )

    @test_app.get("/json")
    async def large_json():
        return {"values": list(range(2000))}

    status, headers, body = _asgi_get(test_app, "/clip", {"Accept-Encoding": "gzip"})
    assert status == 200
    assert "content-encoding" not in headers
    assert headers["x-clip-message-count"] == "3"
    assert body == payload

    _, headers, _ = _asgi_get(test_app, "/json", {"Accept-Encoding": "gzip"})
    assert headers["content-encoding"] == "gzip"
    assert "Accept-Encoding" in headers["vary"]


def test_analytics_csp_only_for_hosted_public_shell(tmp_path, monkeypatch) -> None:
    (tmp_path / "index.html").write_text("Workbench", encoding="utf-8")
    (tmp_path / "main.js").write_text("/* js */", encoding="utf-8")
    test_app = FastAPI()
    test_app.add_middleware(api_module.SecurityHeadersMiddleware)
    assert api_module.mount_static_ui(test_app, tmp_path)

    def policy(path, host="ros.mikeyh.com"):
        _, headers, _ = _asgi_get(test_app, path, {"host": host})
        return headers["content-security-policy"]

    monkeypatch.setenv("WORKBENCH_PUBLIC_DEMO", "0")
    strict = policy("/")
    assert "google" not in strict
    monkeypatch.setenv("WORKBENCH_PUBLIC_DEMO", "1")
    for path in ("/", "/index.html", "/recordings/deep-link"):
        csp = policy(path)
        assert "script-src 'self' https://www.googletagmanager.com;" in csp
        assert (
            "connect-src 'self' https://www.googletagmanager.com https://*.google-analytics.com;"
            in csp
        )
        assert "frame-ancestors 'none'" in csp
    assert policy("/", "localhost") == strict
    assert policy("/", "preview.run.app") == strict
    assert policy("/main.js") == strict
    assert policy("/api/unknown") == strict
