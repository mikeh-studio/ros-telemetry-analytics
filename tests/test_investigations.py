from __future__ import annotations

import base64
import json
import os
import struct
import subprocess
import sys
import zlib
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import yaml
from rosbags.rosbag2 import StoragePlugin
from rosbags.typesys import Stores, get_typestore

from ros_telemetry_analytics import investigations as evidence


def image(stamp: int, frame: str = "camera"):
    types = get_typestore(Stores.ROS2_HUMBLE).types
    return types["sensor_msgs/msg/Image"](
        types["std_msgs/msg/Header"](types["builtin_interfaces/msg/Time"](stamp, 0), frame),
        2,
        2,
        "mono8",
        0,
        2,
        np.array([10, 30, 50, 90], dtype=np.uint8),
    )


@pytest.fixture
def prepared(tmp_path, write_serialized_bag):
    bag = write_serialized_bag(
        tmp_path / "recording",
        [("/camera", image(i, str(1000 + i)), i * 1_000_000_000) for i in range(5)],
        storage_plugin=StoragePlugin.MCAP,
    )
    source = next(bag.glob("*.mcap"))
    configs = tmp_path / "configs"
    configs.mkdir()
    (configs / "profile.yaml").write_text(
        "pipeline:\n  project_root: ..\nanalytics:\n  domain_analyzers:\n    enabled: true\n"
    )
    spec = {
        "name": "Test recording",
        "input": str(source.relative_to(tmp_path)),
        "profile": "configs/profile.yaml",
        "role": "real_recording",
        "purpose": "test",
        "source": "https://example.test/data",
        "license": "test",
        "image_frame_semantics": "exposure_ns",
    }
    (configs / "investigations.yaml").write_text(yaml.safe_dump({"datasets": {"test": spec}}))
    output = tmp_path / "evidence"
    metadata = evidence.build_bundle(tmp_path, "test", output)
    return tmp_path, output, metadata, source


def test_source_to_preview_and_interval_reconcile(prepared):
    root, output, metadata, _ = prepared
    directory, loaded = evidence.load_bundle(root, output, "test")
    assert loaded["message_count"] == 5
    assert loaded["verified_previews"] == loaded["preview_count"] > 0
    assert len(loaded["header_profile"]) == 1  # Exposure values must not fragment the clock check.
    public = evidence.public_metadata(directory, loaded)
    assert public["cases"] == []
    assert "source_input" not in public
    interval = evidence.interval(directory, metadata, 0, 4)
    series = next(s for s in interval["series"] if s["field"] == "mean_intensity")
    assert sum(p["count"] for p in series["points"]) == 5
    assert max(p["max"] for p in series["points"] if p["count"]) == 45
    assert series["frame"] == "header.frame_id is exposure (ns)"
    assert all(isinstance(p["timestamp_ns"], str) for p in interval["previews"])
    assert evidence.collection(root, output)["datasets"][0]["status"] == "ready"


def test_stale_and_cross_dataset_identity_rejected(prepared):
    root, output, metadata, source = prepared
    with pytest.raises(KeyError):
        evidence.load_bundle(root, output, "../test")
    with pytest.raises(ValueError, match="Analysis changed"):
        evidence.load_bundle(root, output, "test", "f" * 32)
    directory, _ = evidence.load_bundle(root, output, "test")
    changed = {**metadata, "analysis_path": "../../outside"}
    evidence.write_json(directory / "metadata.json", changed)
    with pytest.raises(ValueError, match="location"):
        evidence.load_bundle(root, output, "test")
    evidence.write_json(directory / "metadata.json", {**metadata, "dataset_id": "other"})
    with pytest.raises(ValueError, match="identity mismatch"):
        evidence.load_bundle(root, output, "test")
    evidence.write_json(directory / "metadata.json", metadata)
    stat = source.stat()
    with source.open("r+b") as stream:
        stream.seek(-1, 2)
        original = stream.read(1)
        stream.seek(-1, 2)
        stream.write(bytes([original[0] ^ 1]))
    os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    with pytest.raises(ValueError, match="Source bytes changed"):
        evidence.load_bundle(root, output, "test")
    assert evidence.collection(root, output)["datasets"][0]["status"] == "stale"


def test_annotations_bound_to_analysis_and_intervals_validated(prepared):
    root, output, metadata, _ = prepared
    directory, _ = evidence.load_bundle(root, output, "test")
    evidence.write_json(
        directory / "annotations.json", {"analysis_id": "old", "cases": [{"id": "old"}]}
    )
    assert evidence.public_metadata(directory, metadata)["cases"] == []
    evidence.write_json(
        directory / "annotations.json",
        {"analysis_id": metadata["analysis_id"], "cases": [{"id": "new"}]},
    )
    assert evidence.public_metadata(directory, metadata)["cases"] == [{"id": "new"}]
    for lo, hi in [(-1, 1), (1, 1), (0, 5), (0, float("nan"))]:
        with pytest.raises(ValueError, match="Interval"):
            evidence.interval(directory, metadata, lo, hi)
    with pytest.raises(ValueError, match="topic"):
        evidence.interval(directory, metadata, 0, 4, "/missing")


def test_buckets_preserve_short_spikes_and_empty_time():
    points = evidence.bounded_points([0, 1, 2, 9_000_000_000], [1, 99, 1, 3], 0, 0, 10, 10)
    assert points[0] == {"t": 0, "end_s": 1, "min": 1, "max": 99, "value": 101 / 3, "count": 3}
    assert points[1]["count"] == 0 and points[1]["value"] is None
    assert points[9]["max"] == 3
    assert evidence.bounded_points([], [], 0, 0, 1) == []


def decode_png(uri):
    raw = base64.b64decode(uri.split(",")[1])
    assert raw[:8] == b"\x89PNG\r\n\x1a\n"
    offset = 8
    chunks = {}
    while offset < len(raw):
        size = struct.unpack(">I", raw[offset : offset + 4])[0]
        chunks[raw[offset + 4 : offset + 8]] = raw[offset + 8 : offset + 8 + size]
        offset += size + 12
    return chunks[b"IHDR"], zlib.decompress(chunks[b"IDAT"])


def test_png_stride_channel_order_depth_and_bounds():
    message = SimpleNamespace(
        encoding="bgr8",
        height=1,
        width=2,
        step=8,
        data=np.array([1, 2, 3, 4, 5, 6, 88, 99], dtype=np.uint8),
    )
    _, pixels = decode_png(evidence.png_preview(message))
    assert pixels == bytes([0, 3, 2, 1, 6, 5, 4])
    message.encoding = "mono16"
    message.width = 2
    message.step = 4
    message.is_bigendian = 1
    message.data = np.array([0, 65535], dtype=">u2").view(np.uint8)
    _, pixels = decode_png(evidence.png_preview(message))
    assert pixels == bytes([0, 0, 255])
    message.encoding = "32FC1"
    message.is_bigendian = 0
    message.step = 8
    message.data = np.array([float("nan"), 5], dtype="<f4").view(np.uint8)
    assert decode_png(evidence.png_preview(message))[1] == bytes([0, 0, 255])
    message.encoding = "unsupported"
    assert evidence.png_preview(message) is None
    message.encoding = "mono8"
    message.width = 513
    message.height = 257
    message.step = 513
    message.data = np.zeros(513 * 257, dtype=np.uint8)
    header, _ = decode_png(evidence.png_preview(message))
    assert max(struct.unpack(">II", header[:8])) <= 256


def test_missing_source_and_recipe_changes(prepared):
    root, output, _, source = prepared
    profile = root / "configs/profile.yaml"
    profile.write_text(profile.read_text() + "\n# changed\n")
    with pytest.raises(ValueError, match="stale"):
        evidence.load_bundle(root, output, "test")
    source.unlink()
    assert evidence.build_bundle(root, "test", output)["status"] == "not_installed"


def test_isolated_worker_publishes_loadable_recording(prepared):
    root, output, old, _ = prepared
    process = subprocess.run(
        [
            sys.executable,
            "-m",
            "demo.api.evidence_worker",
            "--root",
            str(root),
            "--output",
            str(output),
            "--dataset",
            "test",
        ],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        check=False,
    )
    assert process.returncode == 0, process.stderr
    result = json.loads(process.stdout.splitlines()[-1])
    assert result["status"] == "completed"
    directory, metadata = evidence.load_bundle(root, output, "test")
    assert metadata["analysis_id"] != old["analysis_id"]
    assert metadata["message_count"] == 5
    assert evidence.interval(directory, metadata, 0, 4)["previews"]
    assert (output / "test" / old["analysis_id"]).exists()
    assert not list((output / "test").glob(".rebuild-*"))


def _make_png_bytes(pixels: np.ndarray) -> bytes:
    """Encode an 8-bit grayscale (H, W) or RGB (H, W, 3) array as uncompressed-filter PNG."""
    if pixels.ndim == 2:
        height, width = pixels.shape
        color_type = 0
        rows = pixels
    else:
        height, width, channels = pixels.shape
        color_type = 2 if channels == 3 else 6
        rows = pixels
    raw = b"".join(b"\x00" + row.tobytes() for row in rows)

    def chunk(kind: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + kind
            + payload
            + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def compressed_image(stamp: int, fmt: str, payload: bytes, frame: str = "camera"):
    types = get_typestore(Stores.ROS2_HUMBLE).types
    return types["sensor_msgs/msg/CompressedImage"](
        types["std_msgs/msg/Header"](types["builtin_interfaces/msg/Time"](stamp, 0), frame),
        fmt,
        np.frombuffer(payload, dtype=np.uint8).copy(),
    )


def test_storage_key_accepts_safe_ids_and_rejects_traversal():
    assert evidence.storage_key("tum_rgbd_freiburg1_xyz") == "tum_rgbd_freiburg1_xyz"
    upload_key = evidence.storage_key("upload:sample.mcap")
    assert upload_key.startswith("upload__sample__")
    assert "/" not in upload_key and ":" not in upload_key and ".." not in upload_key
    assert upload_key == evidence.storage_key("upload:sample.mcap")
    local_key = evidence.storage_key("local:run_01__deadbeef")
    assert local_key.startswith("local__run_01__deadbeef__")
    for bad in (
        "",
        ".hidden",
        "../escape",
        "a/b",
        "a\\b",
        "a..b",
        "bad\x00id",
        "upload:",
        "upload:../escape.mcap",
        "upload:nested/sample.mcap",
        "upload:.dotfile.mcap",
        "local:sub\\bag",
        "other:prefix",
    ):
        with pytest.raises(ValueError):
            evidence.storage_key(bad)


def test_dynamic_upload_and_local_preparation_and_traversal_rejection(
    tmp_path, write_serialized_bag
):
    root = tmp_path / "workspace"
    root.mkdir()
    assert evidence.specs(root) == {}

    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    local_root = tmp_path / "local_bags"
    local_root.mkdir()
    output = tmp_path / "evidence"

    # Single-file upload bag
    upload_bag_dir = write_serialized_bag(
        tmp_path / "upload_stage",
        [("/camera", image(i), i * 1_000_000_000) for i in range(4)],
        storage_plugin=StoragePlugin.MCAP,
    )
    upload_mcap = upload_dir / "sample.mcap"
    upload_mcap.write_bytes(next(upload_bag_dir.glob("*.mcap")).read_bytes())

    # Symlink escape in upload_dir must be ignored during discovery.
    outside = tmp_path / "outside.mcap"
    outside.write_bytes(upload_mcap.read_bytes())
    (upload_dir / "escape.mcap").symlink_to(outside)

    # Local ROS 2 directory bag
    write_serialized_bag(
        local_root / "field_run",
        [("/camera", image(i), i * 1_000_000_000) for i in range(4)],
        storage_plugin=StoragePlugin.MCAP,
    )

    resolved = evidence.resolve_specs(root, upload_dir=upload_dir, local_roots=(local_root,))
    assert "upload:sample.mcap" in resolved
    assert "upload:escape.mcap" not in resolved
    local_ids = [key for key in resolved if key.startswith("local:")]
    assert len(local_ids) == 1
    local_id = local_ids[0]
    assert resolved["upload:sample.mcap"]["profile"] is None
    assert resolved[local_id]["profile"] is None

    # Before build, collection reports "not_analyzed".
    before = {
        row["dataset_id"]: row["status"]
        for row in evidence.collection(
            root, output, upload_dir=upload_dir, local_roots=(local_root,)
        )["datasets"]
    }
    assert before["upload:sample.mcap"] == "not_analyzed"
    assert before[local_id] == "not_analyzed"

    # Build and load both dynamic datasets.
    for dataset_id in ("upload:sample.mcap", local_id):
        meta = evidence.build_bundle(
            root, dataset_id, output, upload_dir=upload_dir, local_roots=(local_root,)
        )
        assert meta["status"] == "ready"
        assert meta["verified_previews"] == meta["preview_count"] > 0
        directory, loaded = evidence.load_bundle(
            root, output, dataset_id, upload_dir=upload_dir, local_roots=(local_root,)
        )
        assert loaded["dataset_id"] == dataset_id
        assert (directory / "metadata.json").is_file()

    after = {
        row["dataset_id"]: row["status"]
        for row in evidence.collection(
            root, output, upload_dir=upload_dir, local_roots=(local_root,)
        )["datasets"]
    }
    assert after["upload:sample.mcap"] == "ready"
    assert after[local_id] == "ready"

    # Traversal IDs are rejected with KeyError.
    with pytest.raises(KeyError):
        evidence.load_bundle(
            root, output, "upload:../escape.mcap", upload_dir=upload_dir, local_roots=(local_root,)
        )
    with pytest.raises(KeyError):
        evidence.build_bundle(
            root, "upload:../escape.mcap", output, upload_dir=upload_dir, local_roots=(local_root,)
        )

    # Symlink escape in output storage directory is rejected.
    symlink_output = tmp_path / "symlink_evidence"
    symlink_output.mkdir()
    escaped_dir = tmp_path / "escaped_target"
    escaped_dir.mkdir()
    (symlink_output / evidence.storage_key("upload:sample.mcap")).symlink_to(escaped_dir)
    with pytest.raises(ValueError, match="storage location"):
        evidence.build_bundle(root, "upload:sample.mcap", symlink_output, upload_dir=upload_dir)


def test_recipe_signature_ignores_unrelated_modules_and_tracks_analysis_changes(
    tmp_path, monkeypatch
):
    fake_pkg = tmp_path / "pkg"
    fake_pkg.mkdir()
    for name in (
        *evidence.ANALYSIS_MODULES,
        "cli.py",
        "assets.py",
        "navigation_regression.py",
        "localization_eval.py",
        "localization_study.py",
    ):
        (fake_pkg / name).write_text(f"# {name}\n", encoding="utf-8")

    monkeypatch.setattr(evidence, "__file__", str(fake_pkg / "investigations.py"))
    profile = tmp_path / "profile.yaml"
    profile.write_text("analytics:\n  domain_analyzers:\n    enabled: true\n", encoding="utf-8")
    spec = {
        "name": "Sample",
        "input": "sample.mcap",
        "profile": "profile.yaml",
        "reference_topics": ["/tf"],
    }

    baseline = evidence.recipe_signature(tmp_path, spec)

    # Editing unrelated modules MUST NOT invalidate recipe_signature.
    for unrelated in (
        "cli.py",
        "assets.py",
        "navigation_regression.py",
        "localization_eval.py",
        "localization_study.py",
    ):
        (fake_pkg / unrelated).write_text(f"# modified {unrelated}\n", encoding="utf-8")
    assert evidence.recipe_signature(tmp_path, spec) == baseline

    # Editing an analysis module MUST invalidate recipe_signature.
    (fake_pkg / "domain.py").write_text("# modified domain.py\n", encoding="utf-8")
    after_domain = evidence.recipe_signature(tmp_path, spec)
    assert after_domain != baseline

    # Editing the profile MUST invalidate recipe_signature.
    profile.write_text("analytics:\n  domain_analyzers:\n    enabled: false\n", encoding="utf-8")
    assert evidence.recipe_signature(tmp_path, spec) != after_domain

    # Default profile (profile=None) hashes packaged default_pipeline.yaml cleanly.
    none_sig = evidence.recipe_signature(tmp_path, {"profile": None})
    assert isinstance(none_sig, str) and len(none_sig) == 64


def test_compressed_image_preview_reconciles_and_unsupported_codec_is_safe(
    tmp_path, write_serialized_bag
):
    rgb = np.array(
        [
            [[20, 40, 60], [80, 100, 120]],
            [[140, 160, 180], [200, 220, 240]],
        ],
        dtype=np.uint8,
    )
    png_bytes = _make_png_bytes(rgb)
    messages = [
        ("/cam/compressed", compressed_image(i, "png", png_bytes), i * 1_000_000_000)
        for i in range(4)
    ] + [
        ("/cam/h264", compressed_image(i, "h264", b"\x00\x00\x00\x01\x67bad"), i * 1_000_000_000)
        for i in range(4)
    ]
    bag = write_serialized_bag(
        tmp_path / "compressed_recording",
        messages,
        storage_plugin=StoragePlugin.MCAP,
    )
    source = next(bag.glob("*.mcap"))
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    (upload_dir / "compressed.mcap").write_bytes(source.read_bytes())

    output = tmp_path / "evidence"
    metadata = evidence.build_bundle(
        tmp_path, "upload:compressed.mcap", output, upload_dir=upload_dir
    )
    assert metadata["status"] == "ready"
    assert metadata["extraction_errors"] == 0
    assert metadata["preview_count"] > 0
    assert metadata["verified_previews"] == metadata["preview_count"]

    directory, loaded = evidence.load_bundle(
        tmp_path, output, "upload:compressed.mcap", upload_dir=upload_dir
    )
    iv = evidence.interval(directory, loaded, 0, 3)
    preview = next(p for p in iv["previews"] if p["topic"] == "/cam/compressed")
    assert preview["verified"] is True
    assert preview["encoding"] == "png"
    assert preview["image"] is not None
    header, _ = decode_png(preview["image"])
    assert struct.unpack(">II", header[:8]) == (2, 2)
    assert preview["mean_intensity"] == pytest.approx(130.0)
    assert preview["sharpness_score"] is not None and preview["sharpness_score"] > 0

    # Unsupported codec preview returns None cleanly.
    unsupported = compressed_image(0, "h264", b"\x00\x00\x00\x01\x67bad")
    assert evidence.png_preview(unsupported) is None


def test_frozen_bundle_loads_without_raw_bag_and_still_verifies_integrity(prepared):
    root, output, metadata, source = prepared
    directory, _ = evidence.load_bundle(root, output, "test")

    # While raw source exists, allow_frozen_bundle=True still checks source digest.
    stat = source.stat()
    original_bytes = source.read_bytes()
    tampered = bytearray(original_bytes)
    tampered[-1] ^= 1
    source.write_bytes(bytes(tampered))
    os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    with pytest.raises(ValueError, match="Source bytes changed"):
        evidence.load_bundle(root, output, "test", allow_frozen_bundle=True)
    source.write_bytes(original_bytes)
    os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns))

    # Remove the raw source bag to simulate a hosted frozen container.
    source.unlink()

    # Default mode rejects missing raw bag.
    with pytest.raises(FileNotFoundError):
        evidence.load_bundle(root, output, "test")
    assert evidence.collection(root, output)["datasets"][0]["status"] == "not_installed"

    # Frozen mode loads cleanly without the raw bag.
    loaded_dir, loaded_meta = evidence.load_bundle(root, output, "test", allow_frozen_bundle=True)
    assert loaded_dir == directory
    assert loaded_meta["analysis_id"] == metadata["analysis_id"]
    assert (
        evidence.collection(root, output, allow_frozen_bundle=True)["datasets"][0]["status"]
        == "ready"
    )

    # Tampering with an incident artifact is still rejected in frozen mode.
    incidents_path = directory / "incidents.json"
    original_incidents = incidents_path.read_text(encoding="utf-8")
    incidents_path.write_text(original_incidents + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Incident artifact changed"):
        evidence.load_bundle(root, output, "test", allow_frozen_bundle=True)
    assert (
        evidence.collection(root, output, allow_frozen_bundle=True)["datasets"][0]["status"]
        == "stale"
    )
    incidents_path.write_text(original_incidents, encoding="utf-8")

    # Changing the recipe/profile is still rejected in frozen mode.
    profile = root / "configs/profile.yaml"
    profile.write_text(
        profile.read_text(encoding="utf-8") + "\n# recipe-change\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="stale"):
        evidence.load_bundle(root, output, "test", allow_frozen_bundle=True)


def test_build_bundle_rejects_empty_bag_and_double_dot_local_slug_is_valid(
    tmp_path: Path, write_serialized_bag
) -> None:
    from ros_telemetry_analytics.discovery import discover_bags

    # Zero-message bag raises ValueError("Recording contains no messages") instead of TypeError.
    empty_bag = write_serialized_bag(
        tmp_path / "empty_recording",
        [],
        storage_plugin=StoragePlugin.MCAP,
    )
    source = next(empty_bag.glob("*.mcap"))
    configs = tmp_path / "configs"
    configs.mkdir()
    (configs / "investigations.yaml").write_text(
        yaml.safe_dump(
            {
                "datasets": {
                    "empty_bag": {
                        "name": "Empty Bag",
                        "input": str(source.relative_to(tmp_path)),
                        "role": "real_recording",
                        "purpose": "Empty recording guard test",
                        "source": "https://example.test",
                        "license": "test",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Recording contains no messages"):
        evidence.build_bundle(tmp_path, "empty_bag", tmp_path / "evidence")

    # Filenames with consecutive dots collapse cleanly so local:<bag_id> passes storage_key().
    dotted = tmp_path / "local" / "run..2.mcap"
    dotted.parent.mkdir()
    dotted.write_bytes(b"placeholder")
    (discovered,) = discover_bags([dotted])
    assert ".." not in discovered.bag_id
    assert evidence.storage_key(f"local:{discovered.bag_id}").startswith("local__")


def test_frozen_bundle_rejects_mutated_source_registration_checksum_and_size(prepared) -> None:
    root, output, metadata, source = prepared
    manifest_path = root / "configs/investigations.yaml"
    original_manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    source.unlink()

    # Baseline frozen load succeeds with matching spec.
    _, loaded = evidence.load_bundle(root, output, "test", allow_frozen_bundle=True)
    assert loaded["analysis_id"] == metadata["analysis_id"]

    # 1. Mutating spec["input"] rejects the frozen bundle.
    mutated_input = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    mutated_input["datasets"]["test"]["input"] = "recording/different.mcap"
    manifest_path.write_text(yaml.safe_dump(mutated_input), encoding="utf-8")
    with pytest.raises(ValueError, match="source registration changed"):
        evidence.load_bundle(root, output, "test", allow_frozen_bundle=True)

    # 2. Mutating spec["recorded_sha256"] rejects the frozen bundle.
    mutated_sha = yaml.safe_load(yaml.safe_dump(original_manifest))
    mutated_sha["datasets"]["test"]["recorded_sha256"] = "0" * 64
    manifest_path.write_text(yaml.safe_dump(mutated_sha), encoding="utf-8")
    with pytest.raises(ValueError, match="source checksum changed"):
        evidence.load_bundle(root, output, "test", allow_frozen_bundle=True)

    # 3. Mutating spec["bytes"] rejects the frozen bundle.
    mutated_bytes = yaml.safe_load(yaml.safe_dump(original_manifest))
    mutated_bytes["datasets"]["test"]["bytes"] = int(metadata["source_bytes"]) + 1
    manifest_path.write_text(yaml.safe_dump(mutated_bytes), encoding="utf-8")
    with pytest.raises(ValueError, match="source size changed"):
        evidence.load_bundle(root, output, "test", allow_frozen_bundle=True)

    # Restoring matching checksum and size passes again.
    restored = yaml.safe_load(yaml.safe_dump(original_manifest))
    restored["datasets"]["test"]["recorded_sha256"] = metadata["source_sha256"]
    restored["datasets"]["test"]["bytes"] = metadata["source_bytes"]
    manifest_path.write_text(yaml.safe_dump(restored), encoding="utf-8")
    _, reloaded = evidence.load_bundle(root, output, "test", allow_frozen_bundle=True)
    assert reloaded["analysis_id"] == metadata["analysis_id"]


def test_collection_resolves_specs_once_and_skips_unsupported_local_files(
    tmp_path: Path, monkeypatch, write_serialized_bag
) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    local_dir = tmp_path / "local_bags"
    local_dir.mkdir()
    for name in ("run_a", "run_b", "run_c"):
        write_serialized_bag(
            local_dir / name,
            [("/camera", image(i), i * 1_000_000_000) for i in range(2)],
            storage_plugin=StoragePlugin.MCAP,
        )
    notes_file = tmp_path / "README.txt"
    notes_file.write_text("not a ros bag", encoding="utf-8")
    missing_path = tmp_path / "does_not_exist.mcap"

    # Passing unsupported .txt and missing paths alongside valid bag root returns only valid bags.
    specs = evidence.resolve_specs(root, local_roots=(notes_file, missing_path, local_dir))
    local_ids = sorted(key for key in specs if key.startswith("local:"))
    assert len(local_ids) == 3

    # collection() should call resolve_specs() exactly once (not once per dataset).
    resolve_calls = 0
    original_resolve_specs = evidence.resolve_specs

    def counting_resolve_specs(*args, **kwargs):
        nonlocal resolve_calls
        resolve_calls += 1
        return original_resolve_specs(*args, **kwargs)

    monkeypatch.setattr(evidence, "resolve_specs", counting_resolve_specs)
    result = evidence.collection(root, tmp_path / "evidence", local_roots=(notes_file, local_dir))
    assert len(result["datasets"]) == 3
    assert resolve_calls == 1


def test_resolve_specs_deduplicates_overlapping_parent_and_nested_local_roots(
    tmp_path: Path, write_serialized_bag
) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    parent_dir = tmp_path / "recordings"
    nested_dir = parent_dir / "nested"
    nested_dir.mkdir(parents=True)
    bag_path = write_serialized_bag(
        nested_dir / "run_one",
        [("/camera", image(i), i * 1_000_000_000) for i in range(2)],
        storage_plugin=StoragePlugin.MCAP,
    )

    specs = evidence.resolve_specs(root, local_roots=(parent_dir, nested_dir))
    local_entries = [
        (dataset_id, spec) for dataset_id, spec in specs.items() if dataset_id.startswith("local:")
    ]
    assert len(local_entries) == 1
    assert Path(local_entries[0][1]["input"]).resolve() == bag_path.resolve()


def test_compressed_mcap_segments_participate_in_source_fingerprint_and_digest(
    tmp_path: Path,
) -> None:
    import io

    import yaml
    import zstandard
    from mcap.writer import Writer as McapWriter

    from ros_telemetry_analytics.discovery import discover_bags

    comp = zstandard.ZstdCompressor()
    bag_dir = tmp_path / "zstd_bag"
    bag_dir.mkdir()
    seg = bag_dir / "zstd_bag_0.mcap.zstd"
    (bag_dir / "metadata.yaml").write_text(
        yaml.safe_dump(
            {
                "rosbag2_bagfile_information": {
                    "version": 5,
                    "storage_identifier": "mcap",
                    "compression_mode": "file",
                    "compression_format": "zstd",
                    "relative_file_paths": [seg.name],
                }
            }
        ),
        encoding="utf-8",
    )

    def _write_seg(payload: bytes) -> None:
        buf = io.BytesIO()
        writer = McapWriter(buf)
        writer.start(profile="ros2")
        cid = writer.register_channel("/ch", "cdr", 0)
        writer.add_message(cid, 1_000_000_000, payload, 1_000_000_000, 1)
        writer.finish()
        seg.write_bytes(comp.compress(buf.getvalue()))

    _write_seg(b"first-payload")
    fp1 = discover_bags([bag_dir])[0].fingerprint
    sha1 = evidence._source_sha256(bag_dir)

    _write_seg(b"second-payload-longer")
    fp2 = discover_bags([bag_dir])[0].fingerprint
    sha2 = evidence._source_sha256(bag_dir)

    assert fp1 != fp2
    assert sha1 != sha2


def test_bundle_artifact_validation_does_not_evict_source_digest_cache(
    tmp_path: Path, write_serialized_bag, monkeypatch: pytest.MonkeyPatch
) -> None:
    configs = tmp_path / "configs"
    configs.mkdir()
    (configs / "profile.yaml").write_text(
        "pipeline:\n  project_root: ..\nanalytics:\n  domain_analyzers:\n    enabled: true\n",
        encoding="utf-8",
    )
    datasets: dict[str, dict] = {}
    sources: dict[str, Path] = {}
    for idx in range(3):
        bag_dir = write_serialized_bag(
            tmp_path / f"rec_{idx}",
            [("/camera", image(i + idx, str(1000 + i)), i * 1_000_000_000) for i in range(4)],
            storage_plugin=StoragePlugin.MCAP,
        )
        source = next(bag_dir.glob("*.mcap"))
        ds_id = f"rec_{idx}"
        sources[ds_id] = source.resolve()
        datasets[ds_id] = {
            "name": f"Recording {idx}",
            "input": str(source.relative_to(tmp_path)),
            "profile": "configs/profile.yaml",
            "role": "real_recording",
            "purpose": "cache separation test",
            "source": "https://example.test/data",
            "license": "test",
            "image_frame_semantics": "exposure_ns",
        }
    (configs / "investigations.yaml").write_text(
        yaml.safe_dump({"datasets": datasets}), encoding="utf-8"
    )
    output = tmp_path / "evidence"
    for ds_id in datasets:
        evidence.build_bundle(tmp_path, ds_id, output)

    evidence.checked_digest.cache_clear()
    evidence._checked_artifact_digest.cache_clear()

    real_sha256 = evidence.sha256
    hashed_paths: list[Path] = []

    def spy_sha256(path: Path) -> str:
        hashed_paths.append(path.resolve())
        return real_sha256(path)

    monkeypatch.setattr(evidence, "sha256", spy_sha256)

    # First load hashes each raw source once plus all v2 bundle artifacts (39+ artifact files).
    for ds_id in datasets:
        evidence.load_bundle(tmp_path, output, ds_id)

    source_set = set(sources.values())
    first_pass_sources = [p for p in hashed_paths if p in source_set]
    first_pass_artifacts = [p for p in hashed_paths if p not in source_set]
    assert set(first_pass_sources) == source_set
    assert len(first_pass_artifacts) >= 30

    # Second load must hit the dedicated source digest cache (0 raw source re-hashes).
    hashed_paths.clear()
    for ds_id in datasets:
        evidence.load_bundle(tmp_path, output, ds_id)
    assert [p for p in hashed_paths if p in source_set] == []
    assert hashed_paths == []

    # Even if the artifact cache is cleared, raw source digests stay warm in checked_digest.
    evidence._checked_artifact_digest.cache_clear()
    hashed_paths.clear()
    for ds_id in datasets:
        evidence.load_bundle(tmp_path, output, ds_id)
    assert [p for p in hashed_paths if p in source_set] == []
    assert len(hashed_paths) >= 30
