from __future__ import annotations

import json
import os
from pathlib import Path

import numpy as np
import polars as pl
import pytest
import yaml
from rosbags.rosbag2 import StoragePlugin
from rosbags.typesys import Stores, get_typestore

from ros_telemetry_analytics import incident_explanations as explanations
from ros_telemetry_analytics import investigations as evidence
from ros_telemetry_analytics.bundle_contract import (
    BUNDLE_SCHEMA_VERSION,
    REQUIRED_ARTIFACT_KEYS,
    ValidatedBundle,
    resolve_analysis_dir,
    validate_bundle_artifacts,
)


def _image_msg(stamp_sec: int, intensity: int = 80, frame: str = "camera"):
    types = get_typestore(Stores.ROS2_HUMBLE).types
    return types["sensor_msgs/msg/Image"](
        types["std_msgs/msg/Header"](types["builtin_interfaces/msg/Time"](stamp_sec, 0), frame),
        2,
        2,
        "mono8",
        0,
        2,
        np.full(4, intensity, dtype=np.uint8),
    )


def _build_test_bundle(
    tmp_path: Path,
    write_serialized_bag,
    *,
    dataset_id: str = "test_ds",
    intensities: list[int] | None = None,
) -> tuple[Path, Path, dict]:
    intensities = intensities or [80, 90, 100, 110, 120]
    messages = [
        ("/camera", _image_msg(idx + 1, value), (idx + 1) * 100_000_000)
        for idx, value in enumerate(intensities)
    ]
    bag = write_serialized_bag(
        tmp_path / f"bag_{dataset_id}",
        messages,
        storage_plugin=StoragePlugin.MCAP,
    )
    source = next(bag.glob("*.mcap"))
    configs = tmp_path / "configs"
    configs.mkdir(exist_ok=True)
    (configs / "profile.yaml").write_text(
        """pipeline:
  project_root: ..
analytics:
  expected_rates:
    - pattern: ^/camera$
      expected_rate_hz: 10
  domain_analyzers:
    enabled: true
""",
        encoding="utf-8",
    )
    manifest_path = configs / "investigations.yaml"
    existing = (
        yaml.safe_load(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    )
    datasets = dict(existing.get("datasets") or {})
    datasets[dataset_id] = {
        "name": f"Recording {dataset_id}",
        "input": str(source.relative_to(tmp_path)),
        "profile": "configs/profile.yaml",
        "role": "real_recording",
        "purpose": "bundle contract test",
        "source": "https://example.test",
        "license": "test",
    }
    manifest_path.write_text(yaml.safe_dump({"datasets": datasets}), encoding="utf-8")
    output = tmp_path / "bundles"
    metadata = evidence.build_bundle(tmp_path, dataset_id, output)
    return tmp_path, output, metadata


def test_v2_bundle_manifest_and_load_validated_bundle(tmp_path: Path, write_serialized_bag) -> None:
    root, output, metadata = _build_test_bundle(tmp_path, write_serialized_bag)

    assert metadata["bundle_schema_version"] == BUNDLE_SCHEMA_VERSION == 2
    assert metadata["bag_id"]
    assert metadata["source_format"] == "rosbag2_mcap"
    assert metadata["qos_applicability"] == "unknown"
    assert isinstance(metadata["tf_qos_summary"], dict)
    assert set(REQUIRED_ARTIFACT_KEYS).issubset(metadata["artifacts"])
    assert "summary" in metadata["artifacts"]
    assert "vslam_quality" in metadata["artifacts"]
    assert "connections" in metadata["artifacts"]
    assert "clock" in metadata["artifacts"]
    assert "transforms" in metadata["artifacts"]

    for key, entry in metadata["artifacts"].items():
        assert entry["schema_version"] == 1
        assert isinstance(entry["sha256"], str) and len(entry["sha256"]) == 64
        assert not Path(entry["path"]).is_absolute()
        assert entry["required"] == (key in REQUIRED_ARTIFACT_KEYS)

    bundle = evidence.load_validated_bundle(root, output, "test_ds")
    assert isinstance(bundle, ValidatedBundle)
    assert bundle.dataset_id == "test_ds"
    assert bundle.analysis_id == metadata["analysis_id"]
    assert bundle.bag_id == metadata["bag_id"]
    assert bundle.bundle_schema_version == 2
    assert bundle.analysis_dir == resolve_analysis_dir(bundle.directory, bundle.metadata)
    assert set(REQUIRED_ARTIFACT_KEYS).issubset(bundle.artifacts)
    assert all(path.is_file() for path in bundle.artifacts.values())


@pytest.mark.parametrize("artifact_key", ["topic_health", "domain_metrics", "tf_qos_audit"])
def test_tampered_v2_artifact_with_same_row_count_fails_load_bundle(
    tmp_path: Path,
    write_serialized_bag,
    artifact_key: str,
) -> None:
    root, output, metadata = _build_test_bundle(tmp_path, write_serialized_bag)
    bundle = evidence.load_validated_bundle(root, output, "test_ds")
    target = bundle.artifacts[artifact_key]
    original_stat = target.stat()

    if artifact_key == "topic_health":
        frame = pl.read_parquet(target)
        assert frame.height > 0
        # Preserve exact row count and schema while mutating a numeric value.
        mutated = frame.with_columns((pl.col("message_count") + 1).alias("message_count"))
        mutated.write_parquet(target, compression="zstd")
    elif artifact_key == "domain_metrics":
        frame = pl.read_parquet(target)
        assert frame.height > 0
        mutated = frame.with_columns((pl.col("value") + 1.0).alias("value"))
        mutated.write_parquet(target, compression="zstd")
    else:
        payload = json.loads(target.read_text(encoding="utf-8"))
        payload["summary"]["total_warning_count"] += 1
        target.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    # Even if mtime is restored, stat identity + SHA-256 must detect the tamper.
    os.utime(target, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))

    with pytest.raises(ValueError, match="artifact changed"):
        evidence.load_bundle(root, output, "test_ds")


def test_bundle_contract_rejects_path_escape_and_missing_required_keys(
    tmp_path: Path,
    write_serialized_bag,
) -> None:
    root, output, metadata = _build_test_bundle(tmp_path, write_serialized_bag)
    directory, _ = evidence.load_bundle(root, output, "test_ds")

    with pytest.raises(ValueError, match="location"):
        resolve_analysis_dir(directory, {"analysis_path": "/etc/passwd"})
    with pytest.raises(ValueError, match="location"):
        resolve_analysis_dir(directory, {"analysis_path": "../escape"})
    with pytest.raises(ValueError, match="location"):
        resolve_analysis_dir(directory, {"analysis_path": "."})

    bad_artifacts = dict(metadata)
    bad_artifacts["artifacts"] = {
        k: v for k, v in metadata["artifacts"].items() if k != "tf_qos_audit"
    }
    with pytest.raises(ValueError, match="missing required"):
        validate_bundle_artifacts(directory, bad_artifacts, evidence.sha256)

    escaped_entry = dict(metadata)
    escaped_entry["artifacts"] = {
        **metadata["artifacts"],
        "tf_qos_audit": {
            "path": "../outside.json",
            "schema_version": 1,
            "sha256": "0" * 64,
            "required": True,
        },
    }
    with pytest.raises(ValueError, match="location"):
        validate_bundle_artifacts(directory, escaped_entry, evidence.sha256)

    # Pointing a known artifact key at another valid file inside the bundle directory MUST fail!
    decoy_path = directory / "incidents.json"
    swapped_entry = dict(metadata)
    swapped_entry["artifacts"] = {
        **metadata["artifacts"],
        "topic_health": {
            "path": "incidents.json",
            "schema_version": 1,
            "sha256": evidence.sha256(decoy_path),
            "required": True,
        },
    }
    with pytest.raises(ValueError, match="location"):
        validate_bundle_artifacts(directory, swapped_entry, evidence.sha256)


def test_legacy_v1_bundle_still_loads_and_computes_audit_fallback(
    tmp_path: Path,
    write_serialized_bag,
) -> None:
    root, output, metadata = _build_test_bundle(tmp_path, write_serialized_bag)
    directory, _ = evidence.load_bundle(root, output, "test_ds")

    # Simulate a legacy v1 metadata.json without v2 bundle manifest or tf_qos_audit.json.
    legacy = {
        k: v
        for k, v in metadata.items()
        if k not in {"bundle_schema_version", "artifacts", "tf_qos_summary", "qos_applicability"}
    }
    (directory / "tf_qos_audit.json").unlink()
    evidence.write_json(directory / "metadata.json", legacy)

    loaded_dir, loaded_meta = evidence.load_bundle(root, output, "test_ds")
    assert loaded_dir == directory
    assert loaded_meta.get("bundle_schema_version", 1) == 1

    fallback_audit = evidence.tf_qos_audit_document(loaded_dir, loaded_meta)
    assert fallback_audit["schema_version"] == 1
    assert fallback_audit["dataset_id"] == "test_ds"


def test_empty_and_nonempty_events_parquet_share_canonical_schema_for_concat(
    tmp_path: Path,
    write_serialized_bag,
) -> None:
    # Bundle 1: uniform bright, sharp frames -> zero anomaly events
    root, output, _ = _build_test_bundle(
        tmp_path,
        write_serialized_bag,
        dataset_id="clean_ds",
        intensities=[100, 100, 100, 100, 100],
    )
    # Use distinct high-contrast patterned frames with matching header stamps so 0 events fire.
    clean_types = get_typestore(Stores.ROS2_HUMBLE).types
    sharp_msgs = [
        (
            "/camera",
            clean_types["sensor_msgs/msg/Image"](
                clean_types["std_msgs/msg/Header"](
                    clean_types["builtin_interfaces/msg/Time"](0, (idx + 1) * 100_000_000),
                    "camera",
                ),
                2,
                2,
                "mono8",
                0,
                2,
                np.array([40 + idx * 5, 200 - idx * 5, 200, 40], dtype=np.uint8),
            ),
            (idx + 1) * 100_000_000,
        )
        for idx in range(5)
    ]
    clean_bag = write_serialized_bag(
        tmp_path / "bag_zero_events",
        sharp_msgs,
        storage_plugin=StoragePlugin.MCAP,
    )
    clean_source = next(clean_bag.glob("*.mcap"))
    manifest_path = root / "configs" / "investigations.yaml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["datasets"]["zero_events"] = {
        "name": "Clean recording",
        "input": str(clean_source.relative_to(root)),
        "profile": "configs/profile.yaml",
        "role": "real_recording",
        "purpose": "zero events test",
        "source": "https://example.test",
        "license": "test",
    }
    manifest_path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
    evidence.build_bundle(root, "zero_events", output)

    # Bundle 2: dark frames -> non-empty anomaly events
    _build_test_bundle(
        tmp_path,
        write_serialized_bag,
        dataset_id="dark_events",
        intensities=[0, 0, 0, 100, 100],
    )

    zero_bundle = evidence.load_validated_bundle(root, output, "zero_events")
    dark_bundle = evidence.load_validated_bundle(root, output, "dark_events")

    empty_df = pl.read_parquet(zero_bundle.artifacts["events"])
    nonempty_df = pl.read_parquet(dark_bundle.artifacts["events"])

    assert empty_df.height == 0
    assert nonempty_df.height > 0
    assert dict(empty_df.schema) == explanations.EVENTS_PARQUET_SCHEMA
    assert dict(nonempty_df.schema) == explanations.EVENTS_PARQUET_SCHEMA

    combined = pl.concat([empty_df, nonempty_df])
    assert combined.height == nonempty_df.height
    assert dict(combined.schema) == explanations.EVENTS_PARQUET_SCHEMA
