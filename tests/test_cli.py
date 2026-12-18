from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from ros_telemetry_analytics import cli
from ros_telemetry_analytics.config import AnalyticsConfig, PipelineConfig


def _config(tmp_path: Path) -> PipelineConfig:
    return PipelineConfig(
        input_roots=(tmp_path,),
        output_root=tmp_path / "output",
        excluded_directory_names=frozenset(),
        parquet_batch_size=10,
        analytics=AnalyticsConfig(rate_rules=()),
    )


def test_cli_discover_prints_json(tmp_path: Path, monkeypatch, capsys) -> None:
    bag = tmp_path / "sample.mcap"
    bag.write_bytes(b"placeholder")
    monkeypatch.setattr(cli, "load_pipeline_config", lambda *_args, **_kwargs: _config(tmp_path))

    assert cli.main(["discover"]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload[0]["format"] == "rosbag2_mcap"


def test_cli_analyze_returns_nonzero_for_failures(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli, "load_pipeline_config", lambda *_args, **_kwargs: _config(tmp_path))
    monkeypatch.setattr(
        cli,
        "run_pipeline",
        lambda *_args, **_kwargs: {"failed_count": 1, "results": []},
    )

    assert cli.main(["--verbose", "analyze", "--force", "--fail-fast"]) == 1
    assert json.loads(capsys.readouterr().out)["failed_count"] == 1

    monkeypatch.setattr(
        cli,
        "run_pipeline",
        lambda *_args, **_kwargs: {"failed_count": 0, "discovered_count": 0},
    )
    assert cli.main(["analyze"]) == 1


def test_cli_download_selects_assets(tmp_path: Path, monkeypatch, capsys) -> None:
    downloaded = []
    monkeypatch.setattr(cli, "load_asset_config", lambda: {"one": {}, "two": {}})
    monkeypatch.setattr(
        cli,
        "download_asset",
        lambda name, _specification: downloaded.append(name) or tmp_path / name,
    )

    assert cli.main(["download", "--all"]) == 0
    assert downloaded == ["one", "two"]
    assert "one:" in capsys.readouterr().out

    with pytest.raises(SystemExit, match="Unknown asset"):
        cli.main(["download", "--asset", "missing"])


def test_cli_evaluates_localization_data(tmp_path: Path, monkeypatch, capsys) -> None:
    captured = {}

    def evaluate(inputs, output, config):
        captured.update({"inputs": inputs, "output": output, "config": config})
        return {"sample_count": 10}

    monkeypatch.setattr(cli, "evaluate_localization_files", evaluate)

    assert (
        cli.main(
            [
                "evaluate-localization",
                "--input",
                "run.parquet",
                "--output",
                str(tmp_path),
                "--particle-spread-threshold-m",
                "0.35",
                "--recovery-hold-ms",
                "250",
            ]
        )
        == 0
    )
    assert captured["inputs"] == [Path("run.parquet")]
    assert captured["config"].particle_spread_warn_m == 0.35
    assert captured["config"].recovery_hold_ms == 250
    assert json.loads(capsys.readouterr().out)["sample_count"] == 10


def test_cli_study_localization_uses_explicit_split(tmp_path, monkeypatch, capsys):
    captured = {}

    def study(inputs, output, manifest):
        captured.update(inputs=inputs, output=output, manifest=manifest)
        return {"aggregates": {"evaluation": {"run_count": 6}}}

    monkeypatch.setattr(cli, "run_localization_study", study)
    assert (
        cli.main(
            [
                "study-localization",
                "--input-dir",
                "processed",
                "--output",
                str(tmp_path),
                "--manifest",
                "split.json",
            ]
        )
        == 0
    )
    assert captured == {
        "inputs": Path("processed"),
        "output": tmp_path,
        "manifest": Path("split.json"),
    }
    assert json.loads(capsys.readouterr().out)["evaluation"]["run_count"] == 6


def test_cli_serve_defaults_and_wiring(tmp_path: Path, monkeypatch) -> None:
    bag_a = tmp_path / "bags_a"
    bag_b = tmp_path / "bags_b"
    bag_a.mkdir()
    bag_b.mkdir()
    output_dir = tmp_path / "investigations"
    upload_dir = tmp_path / "uploads"
    static_dir = tmp_path / "dist"
    static_dir.mkdir()
    (static_dir / "index.html").write_text("<html></html>", encoding="utf-8")

    uvicorn_calls: list[tuple[str, str, int]] = []
    fake_uvicorn = SimpleNamespace(
        run=lambda app_target, host, port: uvicorn_calls.append((app_target, host, port))
    )
    monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)
    monkeypatch.setitem(sys.modules, "fastapi", SimpleNamespace())
    monkeypatch.setattr(os, "environ", dict(os.environ))
    for var in (
        "WORKBENCH_MODE",
        "LOCAL_BAG_ROOTS",
        "INVESTIGATIONS_DIR",
        "DATASET_UPLOAD_DIR",
        "WORKBENCH_STATIC_DIR",
    ):
        os.environ.pop(var, None)

    exit_code = cli.main(
        [
            "serve",
            str(bag_a),
            "--input",
            str(bag_b),
            "--output",
            str(output_dir),
            "--upload-dir",
            str(upload_dir),
            "--static-dir",
            str(static_dir),
        ]
    )

    assert exit_code == 0
    assert uvicorn_calls == [("demo.api.app:app", "127.0.0.1", 8000)]
    assert os.environ["WORKBENCH_MODE"] == "offline"
    assert os.environ["LOCAL_BAG_ROOTS"] == os.pathsep.join(
        [str(bag_a.resolve()), str(bag_b.resolve())]
    )
    assert os.environ["INVESTIGATIONS_DIR"] == str(output_dir.resolve())
    assert os.environ["DATASET_UPLOAD_DIR"] == str(upload_dir.resolve())
    assert os.environ["WORKBENCH_STATIC_DIR"] == str(static_dir.resolve())


def test_cli_serve_auto_detects_static_dir_and_custom_host_port(
    tmp_path: Path, monkeypatch
) -> None:
    uvicorn_calls: list[tuple[str, str, int]] = []
    fake_uvicorn = SimpleNamespace(
        run=lambda app_target, host, port: uvicorn_calls.append((app_target, host, port))
    )
    monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)
    monkeypatch.setitem(sys.modules, "fastapi", SimpleNamespace())
    monkeypatch.setattr(os, "environ", dict(os.environ))
    os.environ.pop("WORKBENCH_STATIC_DIR", None)
    os.environ.pop("LOCAL_BAG_ROOTS", None)

    exit_code = cli.main(
        [
            "serve",
            "--host",
            "0.0.0.0",
            "--port",
            "8123",
            "--output",
            str(tmp_path / "out"),
        ]
    )

    assert exit_code == 0
    assert uvicorn_calls == [("demo.api.app:app", "0.0.0.0", 8123)]
    assert os.environ["WORKBENCH_MODE"] == "offline"
    repo_dist = Path(cli.__file__).resolve().parents[2] / "demo/web/dist"
    if (repo_dist / "index.html").is_file():
        assert os.environ["WORKBENCH_STATIC_DIR"] == str(repo_dist.resolve())
    else:
        assert "WORKBENCH_STATIC_DIR" not in os.environ

    # When demo/web/dist is absent in both repo_root and cwd, stale WORKBENCH_STATIC_DIR is cleared.
    os.environ["WORKBENCH_STATIC_DIR"] = "/stale/dist"
    fake_cli_path = tmp_path / "src" / "ros_telemetry_analytics" / "cli.py"
    fake_cli_path.parent.mkdir(parents=True)
    fake_cli_path.write_text("", encoding="utf-8")
    monkeypatch.setattr(cli, "__file__", str(fake_cli_path))
    monkeypatch.chdir(tmp_path)
    assert cli.main(["serve", "--output", str(tmp_path / "out")]) == 0
    assert "WORKBENCH_STATIC_DIR" not in os.environ


def test_cli_serve_cwd_fallback_and_unimportable_demo_error(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    import importlib.util

    fake_cli_path = tmp_path / "site_packages" / "ros_telemetry_analytics" / "cli.py"
    fake_cli_path.parent.mkdir(parents=True)
    fake_cli_path.write_text("", encoding="utf-8")
    monkeypatch.setattr(cli, "__file__", str(fake_cli_path))

    # Build a fake cwd containing demo/ and demo/web/dist/index.html.
    cwd_repo = tmp_path / "checkout"
    dist = cwd_repo / "demo" / "web" / "dist"
    dist.mkdir(parents=True)
    (dist / "index.html").write_text("<html></html>", encoding="utf-8")

    uvicorn_calls: list[tuple[str, str, int]] = []
    fake_uvicorn = SimpleNamespace(
        run=lambda app_target, host, port: uvicorn_calls.append((app_target, host, port))
    )
    monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)
    monkeypatch.setitem(sys.modules, "fastapi", SimpleNamespace())
    monkeypatch.setattr(os, "environ", dict(os.environ))
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.chdir(cwd_repo)

    assert cli.main(["serve", "--output", str(tmp_path / "out")]) == 0
    assert os.environ["WORKBENCH_STATIC_DIR"] == str(dist.resolve())
    assert str(cwd_repo.resolve()) in sys.path
    assert uvicorn_calls == [("demo.api.app:app", "127.0.0.1", 8000)]

    # When demo.api.app cannot be imported, emit a clear error and return 2.
    monkeypatch.setattr(importlib.util, "find_spec", lambda _name: None)
    assert cli.main(["serve", "--output", str(tmp_path / "out")]) == 2
    assert "demo.api.app" in capsys.readouterr().err


def test_cli_serve_public_demo_sets_env_var(tmp_path: Path, monkeypatch) -> None:
    uvicorn_calls: list[tuple[str, str, int]] = []
    fake_uvicorn = SimpleNamespace(
        run=lambda app_target, host, port: uvicorn_calls.append((app_target, host, port))
    )
    monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)
    monkeypatch.setitem(sys.modules, "fastapi", SimpleNamespace())
    monkeypatch.setattr(os, "environ", dict(os.environ))
    os.environ.pop("WORKBENCH_PUBLIC_DEMO", None)

    assert cli.main(["serve", "--output", str(tmp_path / "out")]) == 0
    assert "WORKBENCH_PUBLIC_DEMO" not in os.environ

    assert cli.main(["serve", "--public-demo", "--output", str(tmp_path / "out")]) == 0
    assert os.environ["WORKBENCH_PUBLIC_DEMO"] == "1"
    assert os.environ["WORKBENCH_MODE"] == "offline"
    assert len(uvicorn_calls) == 2

    # Without --public-demo, an existing WORKBENCH_PUBLIC_DEMO=1 is preserved.
    assert cli.main(["serve", "--output", str(tmp_path / "out")]) == 0
    assert os.environ["WORKBENCH_PUBLIC_DEMO"] == "1"


def test_cli_serve_rejects_invalid_port_and_missing_static_index(tmp_path: Path) -> None:
    assert cli.main(["serve", "--port", "0"]) == 2
    assert cli.main(["serve", "--port", "70000"]) == 2
    assert cli.main(["serve", "--static-dir", str(tmp_path)]) == 2


def test_cli_serve_reports_missing_demo_dependencies(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setitem(sys.modules, "uvicorn", None)
    monkeypatch.delenv("WORKBENCH_STATIC_DIR", raising=False)
    # Point cli.__file__ to a temp location without demo/web/dist to cover the no-dist branch too.
    fake_cli_path = tmp_path / "src" / "ros_telemetry_analytics" / "cli.py"
    fake_cli_path.parent.mkdir(parents=True)
    fake_cli_path.write_text("", encoding="utf-8")
    monkeypatch.setattr(cli, "__file__", str(fake_cli_path))

    assert cli.main(["serve"]) == 2
    assert "pip install 'ros-telemetry-analytics[demo]'" in capsys.readouterr().err


def test_cli_diff_exit_codes_and_flag_forwarding(tmp_path: Path, monkeypatch, capsys) -> None:
    import yaml

    captured: dict = {}

    def fake_compare(
        baseline: Path,
        candidate: Path,
        *,
        config_path: Path | None = None,
        output_dir: Path | None = None,
        rate_drop_ratio_warn: float = 0.2,
        gap_increase_ratio_warn: float = 1.5,
        min_gap_increase_ms: float = 25.0,
    ) -> dict:
        captured.update(
            {
                "baseline": baseline,
                "candidate": candidate,
                "config_path": config_path,
                "output_dir": output_dir,
                "rate_drop_ratio_warn": rate_drop_ratio_warn,
                "gap_increase_ratio_warn": gap_increase_ratio_warn,
                "min_gap_increase_ms": min_gap_increase_ms,
            }
        )
        return {
            "status": "PASS",
            "reasons": [],
            "counts": {"regressed_topics": 0},
        }

    monkeypatch.setattr(cli, "compare_recordings", fake_compare)
    code = cli.main(
        [
            "diff",
            "--baseline",
            str(tmp_path / "base"),
            "--candidate",
            str(tmp_path / "cand"),
            "--output",
            str(tmp_path / "out"),
            "--config",
            str(tmp_path / "cfg.yaml"),
            "--rate-drop-ratio",
            "0.15",
            "--gap-increase-ratio",
            "2.0",
            "--min-gap-increase-ms",
            "12.5",
        ]
    )
    assert code == 0
    assert captured == {
        "baseline": tmp_path / "base",
        "candidate": tmp_path / "cand",
        "config_path": tmp_path / "cfg.yaml",
        "output_dir": tmp_path / "out",
        "rate_drop_ratio_warn": 0.15,
        "gap_increase_ratio_warn": 2.0,
        "min_gap_increase_ms": 12.5,
    }
    payload = json.loads(capsys.readouterr().out)
    assert payload == {"status": "PASS", "reasons": [], "counts": {"regressed_topics": 0}}

    monkeypatch.setattr(
        cli,
        "compare_recordings",
        lambda *_args, **_kwargs: {
            "status": "REGRESSION",
            "reasons": ["Topic /odom: rate dropped 40.0%"],
            "counts": {"regressed_topics": 1},
        },
    )
    assert cli.main(["diff", "--baseline", "a", "--candidate", "b"]) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "REGRESSION"

    def fail_compare(*_args, **_kwargs):
        raise ValueError("baseline path does not exist")

    monkeypatch.setattr(cli, "compare_recordings", fail_compare)
    assert cli.main(["diff", "--baseline", "missing", "--candidate", "b"]) == 2
    invalid_payload = json.loads(capsys.readouterr().out)
    assert invalid_payload["status"] == "INVALID"
    assert "does not exist" in invalid_payload["reasons"][0]

    def fail_yaml(*_args, **_kwargs):
        raise yaml.YAMLError("malformed config yaml")

    monkeypatch.setattr(cli, "compare_recordings", fail_yaml)
    assert cli.main(["diff", "--baseline", "a", "--candidate", "b"]) == 2
    yaml_payload = json.loads(capsys.readouterr().out)
    assert yaml_payload["status"] == "INVALID"
    assert "malformed config yaml" in yaml_payload["reasons"][0]


def test_cli_diff_returns_invalid_for_malformed_config_files(
    tmp_path: Path, write_serialized_bag, capsys
) -> None:
    from rosbags.rosbag2 import StoragePlugin
    from rosbags.typesys import Stores, get_typestore

    typestore = get_typestore(Stores.ROS2_HUMBLE)
    StringMsg = typestore.types["std_msgs/msg/String"]
    bag_a = write_serialized_bag(
        tmp_path / "bag_a",
        [("/chatter", StringMsg(data="hi"), 1_000_000_000)],
        storage_plugin=StoragePlugin.MCAP,
    )
    bag_b = write_serialized_bag(
        tmp_path / "bag_b",
        [("/chatter", StringMsg(data="hi"), 1_000_000_000)],
        storage_plugin=StoragePlugin.MCAP,
    )

    missing_rate_cfg = tmp_path / "missing_rate.yaml"
    missing_rate_cfg.write_text(
        "analytics:\n  expected_rates:\n    - pattern: ^/chatter$\n",
        encoding="utf-8",
    )
    assert (
        cli.main(
            [
                "diff",
                "--baseline",
                str(bag_a),
                "--candidate",
                str(bag_b),
                "--config",
                str(missing_rate_cfg),
            ]
        )
        == 2
    )
    payload_missing = json.loads(capsys.readouterr().out)
    assert payload_missing["status"] == "INVALID"
    assert "expected_rate_hz" in payload_missing["reasons"][0]

    bad_regex_cfg = tmp_path / "bad_regex.yaml"
    bad_regex_cfg.write_text(
        "analytics:\n  expected_rates:\n    - pattern: '[unclosed'\n      expected_rate_hz: 10\n",
        encoding="utf-8",
    )
    assert (
        cli.main(
            [
                "diff",
                "--baseline",
                str(bag_a),
                "--candidate",
                str(bag_b),
                "--config",
                str(bad_regex_cfg),
            ]
        )
        == 2
    )
    payload_regex = json.loads(capsys.readouterr().out)
    assert payload_regex["status"] == "INVALID"
    assert "expected_rates pattern" in payload_regex["reasons"][0]

    null_threshold_cfg = tmp_path / "null_threshold.yaml"
    null_threshold_cfg.write_text(
        "analytics:\n  gap_threshold_multiplier: null\n",
        encoding="utf-8",
    )
    assert (
        cli.main(
            [
                "diff",
                "--baseline",
                str(bag_a),
                "--candidate",
                str(bag_b),
                "--config",
                str(null_threshold_cfg),
            ]
        )
        == 2
    )
    payload_null = json.loads(capsys.readouterr().out)
    assert payload_null["status"] == "INVALID"
    assert "gap_threshold_multiplier" in payload_null["reasons"][0]


def test_cli_search_flag_forwarding_json_and_table_output(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    from ros_telemetry_analytics.corpus_index import CorpusSnapshot

    captured: dict = {}

    def fake_load(self, root, output, *, allow_frozen_bundle=False, **_kwargs):
        captured["root"] = root
        captured["output"] = output
        captured["allow_frozen_bundle"] = allow_frozen_bundle
        return CorpusSnapshot.empty()

    def fake_search(snapshot, **kwargs):
        captured["query"] = kwargs
        return {
            "summary": {
                "recording_count": 2,
                "total_duration_s": 90.0,
                "total_incidents": 3,
                "matching_recording_count": 1,
                "matching_incident_count": 1,
                "top_event_types": [{"event_type": "recorded_gap", "count": 3}],
                "available_topics": ["/camera/depth"],
                "available_event_types": ["recorded_gap"],
                "available_metrics": ["min_sharpness"],
            },
            "recordings": [
                {
                    "dataset_id": "tum_rgbd_sitting_xyz",
                    "name": "TUM Sitting",
                    "role": "curated_example",
                    "status": "ready",
                    "analysis_id": "a" * 32,
                    "duration_s": 40.0,
                    "message_count": 1000,
                    "total_incident_count": 3,
                    "matching_incident_count": 1,
                    "matched_metrics": [],
                    "top_incidents": [],
                }
            ],
            "incidents": [
                {
                    "dataset_id": "tum_rgbd_sitting_xyz",
                    "dataset_name": "TUM Sitting",
                    "analysis_id": "a" * 32,
                    "incident_id": "inc_1",
                    "title": "Recorded delivery gap",
                    "family": "recorded_gap",
                    "severity": "warn",
                    "start_s": 1.25,
                    "end_s": 1.35,
                    "topic": "/camera/depth",
                    "event_type": "recorded_gap",
                    "domain": "timing",
                }
            ],
        }

    monkeypatch.setattr(cli.CorpusIndex, "load_for_workspace", fake_load)
    monkeypatch.setattr(cli, "search_corpus", fake_search)

    code = cli.main(
        [
            "search",
            "--investigations",
            str(tmp_path / "inv"),
            "--root",
            str(tmp_path),
            "--q",
            "gap",
            "--topic",
            "/camera",
            "--event-type",
            "recorded_gap",
            "--family",
            "recorded_gap",
            "--severity",
            "warn",
            "--domain",
            "timing",
            "--metric",
            "min_sharpness",
            "--op",
            "lt",
            "--threshold",
            "2.5",
            "--limit",
            "10",
            "--allow-frozen",
            "--json",
        ]
    )
    assert code == 0
    assert captured["root"] == tmp_path.resolve()
    assert captured["output"] == tmp_path / "inv"
    assert captured["allow_frozen_bundle"] is True
    assert captured["query"] == {
        "q": "gap",
        "topic": "/camera",
        "event_type": "recorded_gap",
        "family": "recorded_gap",
        "severity": "warn",
        "domain": "timing",
        "metric": "min_sharpness",
        "op": "lt",
        "threshold": 2.5,
        "limit": 10,
    }
    payload = json.loads(capsys.readouterr().out)
    assert payload["summary"]["matching_incident_count"] == 1
    assert payload["incidents"][0]["incident_id"] == "inc_1"

    # Human-readable summary table mode (without --json)
    code_table = cli.main(["search", "--output", str(tmp_path / "inv"), "--root", str(tmp_path)])
    assert code_table == 0
    table_out = capsys.readouterr().out
    assert "Indexed recordings: 2" in table_out
    assert "tum_rgbd_sitting_xyz" in table_out
    assert "recorded_gap" in table_out


def test_cli_search_returns_nonzero_on_invalid_filter(tmp_path: Path, monkeypatch, capsys) -> None:
    from ros_telemetry_analytics.corpus_index import CorpusSnapshot

    monkeypatch.setattr(
        cli.CorpusIndex,
        "load_for_workspace",
        lambda *_args, **_kwargs: CorpusSnapshot.empty(),
    )

    assert (
        cli.main(
            ["search", "--root", str(tmp_path), "--metric", "x", "--op", "eq", "--threshold", "1"]
        )
        == 2
    )
    assert "Invalid op" in capsys.readouterr().err

    assert (
        cli.main(
            [
                "search",
                "--root",
                str(tmp_path),
                "--severity",
                "bogus",
                "--json",
            ]
        )
        == 2
    )
    err_payload = json.loads(capsys.readouterr().out)
    assert "Invalid severity" in err_payload["error"]


def test_cli_search_includes_local_and_uploaded_recordings(
    tmp_path: Path, write_serialized_bag, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    import numpy as np
    from rosbags.rosbag2 import StoragePlugin
    from rosbags.typesys import Stores, get_typestore

    from ros_telemetry_analytics import investigations as evidence

    types = get_typestore(Stores.ROS2_HUMBLE).types

    def make_image(stamp: int):
        return types["sensor_msgs/msg/Image"](
            types["std_msgs/msg/Header"](types["builtin_interfaces/msg/Time"](stamp, 0), "camera"),
            2,
            2,
            "mono8",
            0,
            2,
            np.array([10, 20, 30, 40], dtype=np.uint8),
        )

    local_dir = tmp_path / "local_bags"
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    output_dir = tmp_path / "investigations"

    local_bag_dir = write_serialized_bag(
        local_dir / "field_run",
        [("/local/camera", make_image(i), i * 1_000_000_000) for i in range(4)],
        storage_plugin=StoragePlugin.MCAP,
    )
    local_mcap = next(local_bag_dir.glob("*.mcap"))

    upload_bag_dir = write_serialized_bag(
        tmp_path / "upload_staging",
        [("/upload/camera", make_image(i), i * 1_000_000_000) for i in range(4)],
        storage_plugin=StoragePlugin.MCAP,
    )
    upload_mcap = upload_dir / "uploaded_mission.mcap"
    upload_mcap.write_bytes(next(upload_bag_dir.glob("*.mcap")).read_bytes())

    resolved = evidence.resolve_specs(tmp_path, upload_dir=upload_dir, local_roots=(local_mcap,))
    local_id = next(key for key in resolved if key.startswith("local:"))
    upload_id = "upload:uploaded_mission.mcap"
    assert upload_id in resolved

    evidence.build_bundle(
        tmp_path, local_id, output_dir, upload_dir=upload_dir, local_roots=(local_mcap,)
    )
    evidence.build_bundle(
        tmp_path, upload_id, output_dir, upload_dir=upload_dir, local_roots=(local_mcap,)
    )

    monkeypatch.delenv("LOCAL_BAG_ROOTS", raising=False)
    monkeypatch.delenv("DATASET_UPLOAD_DIR", raising=False)

    # 1. Explicit CLI flags (--input and --upload-dir)
    code_flags = cli.main(
        [
            "search",
            "--root",
            str(tmp_path),
            "--output",
            str(output_dir),
            "--input",
            str(local_mcap),
            "--upload-dir",
            str(upload_dir),
            "--json",
        ]
    )
    assert code_flags == 0
    payload_flags = json.loads(capsys.readouterr().out)
    ids_flags = {row["dataset_id"] for row in payload_flags["recordings"]}
    assert ids_flags == {local_id, upload_id}

    # 2. Environment variables (LOCAL_BAG_ROOTS with empty segments + DATASET_UPLOAD_DIR)
    monkeypatch.setenv("LOCAL_BAG_ROOTS", f"{os.pathsep}{local_mcap}{os.pathsep}")
    monkeypatch.setenv("DATASET_UPLOAD_DIR", str(upload_dir))
    code_env = cli.main(
        [
            "search",
            "--root",
            str(tmp_path),
            "--output",
            str(output_dir),
            "--json",
        ]
    )
    assert code_env == 0
    payload_env = json.loads(capsys.readouterr().out)
    ids_env = {row["dataset_id"] for row in payload_env["recordings"]}
    assert ids_env == {local_id, upload_id}
