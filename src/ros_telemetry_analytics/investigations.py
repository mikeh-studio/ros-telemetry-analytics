"""Versioned offline investigations. Generated evidence stays separate from annotations."""

from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
import struct
import time
import uuid
import zlib
from collections.abc import Sequence
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
import yaml

from ros_telemetry_analytics import incident_explanations as explanations
from ros_telemetry_analytics.bundle_contract import (
    BUNDLE_SCHEMA_VERSION,
    ValidatedBundle,
    build_artifact_manifest,
    resolve_analysis_dir,
    validate_bundle_artifacts,
)
from ros_telemetry_analytics.config import PACKAGED_CONFIG_PATH, load_pipeline_config
from ros_telemetry_analytics.discovery import BAG_SUFFIXES, _source_files, discover_bags
from ros_telemetry_analytics.domain import (
    _image_statistics,
    decode_compressed_image,
    is_compressed_image,
)
from ros_telemetry_analytics.pipeline import run_pipeline
from ros_telemetry_analytics.reader import open_bag
from ros_telemetry_analytics.tf_qos_audit import AUDIT_SCHEMA_VERSION, run_tf_qos_audit

MANIFEST = "configs/investigations.yaml"
ANALYSIS_MODULES = (
    "analysis.py",
    "bundle_contract.py",
    "config.py",
    "domain.py",
    "domain_analysis.py",
    "incident_explanations.py",
    "incident_grouping.py",
    "investigations.py",
    "pipeline.py",
    "reader.py",
    "tf_qos_audit.py",
)
_SAFE_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_DYNAMIC_PREFIXES = frozenset({"upload", "local"})
# Only these numeric fields can be requested or rendered as evidence.
FIELDS = {
    "images": {
        "mean_intensity": "0–255",
        "sharpness_score": "score",
        "valid_pixel_fraction": "ratio",
        "mean_depth_m": "m",
    },
    "laser_scans": {"valid_range_fraction": "ratio", "mean_valid_range": "m"},
    "odometry": {"linear_x": "m/s", "linear_y": "m/s", "angular_z": "rad/s"},
    "commands": {"linear_x": "m/s", "linear_y": "m/s", "angular_z": "rad/s"},
    "imu": {"angular_velocity_z": "rad/s", "linear_acceleration_x": "m/s²"},
}


def clean(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: clean(v) for k, v in value.items()}
    if isinstance(value, list):
        return [clean(v) for v in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_text(json.dumps(clean(value), indent=2, allow_nan=False) + "\n")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


@lru_cache(maxsize=256)
def checked_digest(path: str, size: int, mtime_ns: int, ctime_ns: int, inode: int) -> str:
    # Stat identity invalidates the cache, including edits that restore mtime.
    return sha256(Path(path))


@lru_cache(maxsize=2048)
def _checked_artifact_digest(path: str, size: int, mtime_ns: int, ctime_ns: int, inode: int) -> str:
    # Separate artifact cache so bundle artifact checks never evict raw source digests.
    return sha256(Path(path))


def _checked_file_digest(path: Path) -> str:
    stat = path.stat()
    return _checked_artifact_digest(
        str(path), stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino
    )


def _source_sha256(path: Path) -> str:
    if path.is_file():
        return sha256(path)
    digest = hashlib.sha256()
    root = path.resolve()
    for file_path in _source_files(path):
        relative = str(file_path.relative_to(root))
        digest.update(relative.encode("utf-8"))
        digest.update(b"\x00")
        digest.update(sha256(file_path).encode("ascii"))
        digest.update(b"\n")
    return digest.hexdigest()


def _checked_source_digest(path: Path) -> str:
    if path.is_file():
        stat = path.stat()
        return checked_digest(
            str(path), stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino
        )
    digest = hashlib.sha256()
    root = path.resolve()
    for file_path in _source_files(path):
        stat = file_path.stat()
        relative = str(file_path.relative_to(root))
        file_digest = checked_digest(
            str(file_path), stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino
        )
        digest.update(relative.encode("utf-8"))
        digest.update(b"\x00")
        digest.update(file_digest.encode("ascii"))
        digest.update(b"\n")
    return digest.hexdigest()


def storage_key(dataset_id: str) -> str:
    """Return a single-segment, filesystem-safe directory name for dataset_id."""
    if not isinstance(dataset_id, str) or not dataset_id:
        raise ValueError("Dataset identifier must be a non-empty string")
    if (
        "\x00" in dataset_id
        or "/" in dataset_id
        or "\\" in dataset_id
        or ".." in dataset_id
        or dataset_id.startswith(".")
    ):
        raise ValueError(f"Unsafe dataset identifier: {dataset_id!r}")
    if _SAFE_KEY_RE.fullmatch(dataset_id):
        return dataset_id
    prefix, sep, rest = dataset_id.partition(":")
    if not sep or prefix not in _DYNAMIC_PREFIXES or not rest or rest.startswith("."):
        raise ValueError(f"Unsupported dataset identifier: {dataset_id!r}")
    stem = Path(rest).stem or rest
    safe_stem = re.sub(r"[^A-Za-z0-9_-]+", "_", stem).strip("._-")[:48] or "recording"
    suffix = hashlib.sha256(dataset_id.encode("utf-8")).hexdigest()[:12]
    key = f"{prefix}__{safe_stem}__{suffix}"
    if not _SAFE_KEY_RE.fullmatch(key) or ".." in key:
        raise ValueError(f"Could not derive safe storage key for {dataset_id!r}")
    return key


def _bundle_dir(output: Path, dataset_id: str) -> Path:
    key = storage_key(dataset_id)
    base = output.resolve()
    target = output / key
    if target.is_symlink():
        raise ValueError("Invalid dataset storage location")
    resolved = target.resolve()
    if not resolved.is_relative_to(base) or resolved == base:
        raise ValueError("Invalid dataset storage location")
    return target


def _profile_path(root: Path, spec: dict[str, Any]) -> Path:
    profile = spec.get("profile")
    if profile is None:
        return PACKAGED_CONFIG_PATH
    path = Path(profile)
    return path if path.is_absolute() else root / path


def _source_path(root: Path, spec: dict[str, Any]) -> Path:
    path = Path(spec["input"])
    return path if path.is_absolute() else root / path


def specs(root: Path) -> dict[str, dict[str, Any]]:
    manifest = root / MANIFEST
    if not manifest.exists():
        return {}
    data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
    datasets = data.get("datasets")
    return dict(datasets) if isinstance(datasets, dict) else {}


def resolve_specs(
    root: Path,
    *,
    upload_dir: Path | None = None,
    local_roots: Sequence[Path] = (),
) -> dict[str, dict[str, Any]]:
    resolved: dict[str, dict[str, Any]] = dict(specs(root))
    if upload_dir is not None and upload_dir.is_dir():
        upload_root = upload_dir.resolve()
        for path in sorted(upload_dir.iterdir(), key=lambda item: item.name):
            if path.name.startswith(".") or not path.is_file():
                continue
            if path.suffix.lower() not in BAG_SUFFIXES:
                continue
            resolved_path = path.resolve()
            if not resolved_path.is_relative_to(upload_root):
                continue
            dataset_id = f"upload:{path.name}"
            try:
                storage_key(dataset_id)
            except ValueError:
                continue
            resolved[dataset_id] = {
                "name": path.stem,
                "input": str(resolved_path),
                "profile": None,
                "role": "user_upload",
                "purpose": "Uploaded recording",
                "source": "user_upload",
                "license": "not recorded",
                "reference_topics": [],
            }
    if local_roots:
        valid_roots: list[Path] = []
        for item in local_roots:
            root_path = Path(item).expanduser()
            if not root_path.exists():
                continue
            if root_path.is_file() and root_path.suffix.lower() not in BAG_SUFFIXES:
                continue
            valid_roots.append(root_path)
        if valid_roots:
            seen_paths: set[Path] = set()
            try:
                sources = discover_bags(valid_roots, on_error=lambda _path, _exc: None)
            except (ValueError, OSError):
                sources = []
                for root_path in valid_roots:
                    try:
                        for source in discover_bags([root_path], on_error=lambda _path, _exc: None):
                            canonical = source.path.resolve()
                            if canonical not in seen_paths:
                                seen_paths.add(canonical)
                                sources.append(source)
                    except (ValueError, OSError):
                        continue
            else:
                deduped = []
                for source in sources:
                    canonical = source.path.resolve()
                    if canonical not in seen_paths:
                        seen_paths.add(canonical)
                        deduped.append(source)
                sources = deduped
            for source in sources:
                dataset_id = f"local:{source.bag_id}"
                try:
                    storage_key(dataset_id)
                except ValueError:
                    continue
                resolved[dataset_id] = {
                    "name": source.path.stem if source.container == "file" else source.path.name,
                    "input": str(source.path),
                    "profile": None,
                    "role": "local_recording",
                    "purpose": "Local recording",
                    "source": "local_filesystem",
                    "license": "not recorded",
                    "reference_topics": [],
                }
    return resolved


def recipe_signature(root: Path, spec: dict[str, Any]) -> str:
    normalized_spec = {
        "profile": spec.get("profile"),
        "reference_topics": list(spec.get("reference_topics", [])),
        "image_frame_semantics": spec.get("image_frame_semantics", "coordinate_frame"),
        "preview_focus_s": list(spec.get("preview_focus_s", [])),
    }
    digest = hashlib.sha256(json.dumps(normalized_spec, sort_keys=True).encode())
    digest.update(_profile_path(root, spec).read_bytes())
    digest.update(json.dumps(explanations.catalog(root), sort_keys=True).encode())
    # Include only analysis-affecting modules so unrelated CLI/eval edits keep bundles valid.
    module_dir = Path(__file__).parent
    for name in ANALYSIS_MODULES:
        path = module_dir / name
        digest.update(name.encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def rows(path: Path) -> list[dict]:
    return pl.read_parquet(path).to_dicts()


def _encode_png(pixels: np.ndarray) -> str:
    h, w, channels = pixels.shape
    stride = max(1, math.ceil(max(h, w) / 256))
    bounded = pixels[::stride, ::stride, : min(channels, 3)]
    ph, pw, pc = bounded.shape
    raw = b"".join(b"\x00" + row.tobytes() for row in bounded)

    def chunk(kind: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + kind
            + payload
            + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)
        )

    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", pw, ph, 8, 0 if pc == 1 else 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )
    return "data:image/png;base64," + base64.b64encode(png).decode()


def png_preview(message: Any) -> str | None:
    """Bounded RGB/grayscale PNG, honoring row stride, channel order, and compressed frames."""
    if is_compressed_image(message):
        decoded = decode_compressed_image(message)
        if decoded is None:
            return None
        array, _encoding = decoded
        if array.ndim == 2:
            pixels = array[:, :, None]
        elif array.ndim == 3 and array.shape[2] in {1, 3, 4}:
            pixels = array[:, :, : min(array.shape[2], 3)]
        else:
            return None
        if min(pixels.shape[0], pixels.shape[1]) <= 0:
            return None
        return _encode_png(pixels)

    encoding = str(message.encoding).lower()
    channels = {"mono8": 1, "8uc1": 1, "rgb8": 3, "bgr8": 3, "rgba8": 4, "bgra8": 4}.get(encoding)
    pixel_bytes = {"mono16": 2, "16uc1": 2, "32fc1": 4}.get(encoding, channels)
    if pixel_bytes is None:
        return None
    h, w, step = int(message.height), int(message.width), int(message.step)
    if min(h, w) <= 0 or step < w * pixel_bytes:
        return None
    data = np.asarray(message.data, dtype=np.uint8)
    if data.size < h * step:
        return None
    active = np.ascontiguousarray(data[: h * step].reshape(h, step)[:, : w * pixel_bytes])
    if encoding in {"mono16", "16uc1", "32fc1"}:
        byte_order = ">" if int(getattr(message, "is_bigendian", 0)) else "<"
        dtype = byte_order + ("f4" if encoding == "32fc1" else "u2")
        values = np.frombuffer(active, dtype=dtype).reshape(h, w).astype(float)
        if encoding == "mono16":
            values /= 257
        else:
            # ROS depth: uint16 millimeters or float32 meters. Fixed 0–5 m scale.
            values *= 255 / (5 if encoding == "32fc1" else 5000)
        pixels = np.nan_to_num(values, nan=0, posinf=0, neginf=0).clip(0, 255).astype(np.uint8)
        pixels = pixels[:, :, None]
    else:
        pixels = active.reshape(h, w, channels)
    if encoding in {"bgr8", "bgra8"}:
        pixels = pixels[:, :, :3][:, :, ::-1]
    return _encode_png(pixels)


def previews(
    source: Any, directory: Path, origin: int, focus_times: tuple[float, ...] = ()
) -> list[dict]:
    selected: dict[int, dict] = {}
    for domain, metric in (("images", "sharpness_score"), ("laser_scans", "valid_range_fraction")):
        frame = pl.read_parquet(directory / f"domain_records/{domain}.parquet")
        for group in frame.partition_by("topic", maintain_order=True):
            metric = "sharpness_score" if domain == "images" else "valid_range_fraction"
            ordered = group.sort("timestamp_ns")
            # Actual evidence around the minimum, plus temporal controls.
            valid = ordered.filter(pl.col(metric).is_not_null() & pl.col(metric).is_finite())
            if not valid.height and domain == "images":
                valid = ordered.filter(pl.col("valid_pixel_fraction").is_not_null())
                metric = "valid_pixel_fraction"
            if not valid.height:
                continue
            worst = valid.sort(metric).row(0, named=True)
            nearest = (
                ordered.with_columns(
                    (pl.col("timestamp_ns") - worst["timestamp_ns"]).abs().alias("distance")
                )
                .sort("distance")
                .head(1)
                .row(0, named=True)
            )
            targets = [
                ordered.row(i, named=True) for i in {0, ordered.height // 2, ordered.height - 1}
            ]
            targets.append(nearest)
            for delta in (-1_000_000_000, 1_000_000_000):
                target = (
                    ordered.with_columns(
                        (pl.col("timestamp_ns") - worst["timestamp_ns"] - delta).abs().alias("d")
                    )
                    .sort("d")
                    .row(0, named=True)
                )
                targets.append(target)
            for focus in focus_times:
                for delta in (-1, 0, 1):
                    stamp = origin + round((focus + delta) * 1e9)
                    targets.append(
                        ordered.with_columns(
                            (pl.col("timestamp_ns") - stamp).abs().alias("distance")
                        )
                        .sort("distance")
                        .row(0, named=True)
                    )
            for row in targets:
                selected[row["sequence"]] = {"domain": domain, "record": row}
    result = []
    if not selected:
        return result
    with open_bag(source) as reader:
        for sequence, (connection, timestamp, raw) in enumerate(reader.messages()):
            if sequence > max(selected):
                break
            if sequence not in selected:
                continue
            selection = selected[sequence]
            record = selection["record"]
            item = {
                "id": str(sequence),
                "topic": connection.topic,
                "frame_id": record["frame_id"],
                "timestamp_ns": str(timestamp),
                "t": (timestamp - origin) / 1e9,
                "kind": selection["domain"],
            }
            try:
                message = reader.deserialize(raw, connection.msgtype)
                if selection["domain"] == "images":
                    compressed = is_compressed_image(message)
                    item["image"] = png_preview(message)
                    encoding = (
                        str(message.format or "") if compressed else str(message.encoding or "")
                    )
                    item["encoding"] = encoding
                    item["preview_scale"] = (
                        "Decoded compressed 8-bit display"
                        if compressed
                        else (
                            "Depth: black 0 m/invalid, white ≥5 m"
                            if encoding.lower() in {"16uc1", "32fc1"}
                            else "8-bit display; mono16 divided by 257"
                        )
                    )
                    statistics = _image_statistics(message)
                    item["verified"] = statistics[-1] == record["content_hash"]
                    item["mean_intensity"] = statistics[1]
                    item["sharpness_score"] = statistics[2]
                    item["mean_depth_m"] = statistics[3]
                    item["valid_pixel_fraction"] = statistics[4]
                    # Compare every extracted feature, in addition to payload identity.
                    for name, value in zip(
                        (
                            "mean_intensity",
                            "sharpness_score",
                            "mean_depth_m",
                            "valid_pixel_fraction",
                        ),
                        statistics[1:5],
                        strict=True,
                    ):
                        item["verified"] &= value == record[name]
                    if item["image"] is None:
                        item["detail"] = "Preview encoding unsupported; scalar analysis retained."
                else:
                    ranges = np.asarray(message.ranges)
                    valid = (
                        np.isfinite(ranges)
                        & (ranges >= message.range_min)
                        & (ranges <= message.range_max)
                    )
                    item["verified"] = int(valid.sum()) == record["valid_range_count"]
                    item["valid_range_fraction"] = float(valid.mean()) if ranges.size else 0
                    stride = max(1, math.ceil(len(ranges) / 360))
                    item["points"] = [
                        [
                            float(
                                ranges[i]
                                * math.cos(message.angle_min + i * message.angle_increment)
                            ),
                            float(
                                ranges[i]
                                * math.sin(message.angle_min + i * message.angle_increment)
                            ),
                        ]
                        for i in range(0, len(ranges), stride)
                        if valid[i]
                    ]
                    item["range_max_m"] = float(message.range_max)
                    item["sample_stride"] = stride
            except Exception as exc:
                item["verified"] = False
                item["detail"] = f"Preview failed: {type(exc).__name__}: {exc}"
            result.append(item)
    return result


def temporal_profile(directory: Path, references: list[str]) -> list[dict]:
    index = pl.read_parquet(directory / "message_index.parquet")
    result = []
    for frame in index.partition_by("topic", maintain_order=True):
        stamps = frame.sort("sequence")["timestamp_ns"].to_numpy()
        differences = np.diff(stamps)
        positive = differences[differences > 0]
        result.append(
            {
                "topic": frame["topic"][0],
                "message_count": len(stamps),
                "reference_context": frame["topic"][0] in references,
                "repeated_log_stamps": int((differences == 0).sum()),
                "backward_log_stamps": int((differences < 0).sum()),
                "median_interval_ms": float(np.median(positive) / 1e6) if positive.size else None,
                "max_interval_ms": float(positive.max() / 1e6) if positive.size else None,
            }
        )
    return result


def header_profile(directory: Path, image_frame_semantics: str = "coordinate_frame") -> list[dict]:
    output = []
    for path in sorted((directory / "domain_records").glob("*.parquet")):
        frame = pl.read_parquet(path)
        if not frame.height or "source_timestamp_ns" not in frame.columns:
            continue
        keys = [key for key in ("topic", "frame_id", "child_frame_id") if key in frame.columns]
        if path.stem == "images" and image_frame_semantics == "exposure_ns":
            keys = ["topic"]
        for group in frame.partition_by(keys, maintain_order=True):
            stamps = group.sort("sequence")["source_timestamp_ns"].to_list()
            pairs = [
                (a, b)
                for a, b in zip(stamps, stamps[1:], strict=False)
                if a is not None and b is not None
            ]
            output.append(
                {
                    "domain": path.stem,
                    **{key: group[key][0] for key in keys},
                    "records": group.height,
                    "missing": sum(x is None for x in stamps),
                    "zero": sum(x == 0 for x in stamps),
                    "repeated": sum(a == b for a, b in pairs),
                    "backward": sum(b < a for a, b in pairs),
                }
            )
    return output


def build_bundle(
    root: Path,
    dataset_id: str,
    output: Path,
    *,
    upload_dir: Path | None = None,
    local_roots: Sequence[Path] = (),
) -> dict:
    spec = resolve_specs(root, upload_dir=upload_dir, local_roots=local_roots)[dataset_id]
    dataset_dir = _bundle_dir(output, dataset_id)
    source_path = _source_path(root, spec)
    if not source_path.exists():
        return {"dataset_id": dataset_id, "name": spec["name"], "status": "not_installed"}
    started = time.monotonic()
    recipe = recipe_signature(root, spec)
    (source,) = discover_bags([source_path])
    digest = _source_sha256(source.path)
    if spec.get("recorded_sha256") and spec["recorded_sha256"] != digest:
        raise ValueError(f"Recorded checksum mismatch for {dataset_id}")
    if spec.get("bytes") and spec["bytes"] != source.size_bytes:
        raise ValueError(f"Expected size mismatch for {dataset_id}")
    analysis_id = uuid.uuid4().hex
    destination = dataset_dir / analysis_id
    destination.mkdir(parents=True, exist_ok=False)
    config = load_pipeline_config(
        _profile_path(root, spec), input_roots=[source.path], output_root=destination / "analysis"
    )
    result = run_pipeline(config, force=True)
    if result["failed_count"] or result["discovered_count"] != 1:
        raise ValueError(f"Analysis failed: {result['results']}")
    directory = Path(result["results"][0]["output_path"])
    index = pl.read_parquet(directory / "message_index.parquet")
    if index.height == 0:
        raise ValueError("Recording contains no messages")
    origin_raw = index["timestamp_ns"].min()
    end_raw = index["timestamp_ns"].max()
    if origin_raw is None or end_raw is None:
        raise ValueError("Recording contains no messages")
    origin = int(origin_raw)
    end = int(end_raw)
    coverage = rows(directory / "analysis_coverage.parquet")
    preview = previews(source, directory, origin, tuple(spec.get("preview_focus_s", [])))
    # Ensure results correspond to a stable source snapshot.
    (current,) = discover_bags([source_path])
    if current.fingerprint != source.fingerprint:
        raise ValueError("Source changed during analysis; no bundle published")
    if recipe != recipe_signature(root, spec):
        raise ValueError("Analysis code changed during preparation; rerun this recording")
    extraction_errors = sum(row["extraction_error_count"] for row in coverage)
    if sum(row["message_count"] for row in coverage) != index.height:
        raise ValueError("Coverage message counts do not reconcile with the message index")
    metadata = {
        "schema_version": 1,
        "bundle_schema_version": BUNDLE_SCHEMA_VERSION,
        "dataset_id": dataset_id,
        "name": spec["name"],
        "analysis_id": analysis_id,
        "bag_id": result["results"][0]["bag_id"],
        "source_format": source.format,
        "role": spec["role"],
        "purpose": spec["purpose"],
        "source": spec["source"],
        "license": spec["license"],
        "source_input": spec["input"],
        "source_bytes": source.size_bytes,
        "source_sha256": digest,
        "source_fingerprint": source.fingerprint,
        "integrity": "local_baseline_match" if spec.get("recorded_sha256") else "local_digest_only",
        "recipe_signature": recipe,
        "created_at": datetime.now(UTC).isoformat(),
        "status": "limited"
        if extraction_errors or any(not p["verified"] for p in preview)
        else "ready",
        "analysis_path": str(directory.relative_to(destination)),
        "origin_ns": str(origin),
        "end_ns": str(end),
        "duration_s": (end - origin) / 1e9,
        "message_count": index.height,
        "coverage": coverage,
        "reference_topics": spec.get("reference_topics", []),
        "temporal_profile": temporal_profile(directory, spec.get("reference_topics", [])),
        "image_frame_semantics": spec.get("image_frame_semantics", "coordinate_frame"),
        "header_profile": header_profile(
            directory, spec.get("image_frame_semantics", "coordinate_frame")
        ),
        "topic_health": rows(directory / "topic_health.parquet"),
        "relationships": rows(directory / "relationship_health.parquet"),
        "preview_count": len(preview),
        "verified_previews": sum(p["verified"] for p in preview),
        "extraction_errors": extraction_errors,
        "elapsed_s": time.monotonic() - started,
        "interpretation": (
            "Recorded observations and configured warnings; not confirmed physical failures."
        ),
    }
    document = explanations.build_incidents(
        root, destination, metadata, event_records(destination, metadata)
    )
    write_json(destination / "incidents.json", document)
    audit = run_tf_qos_audit(
        directory,
        metadata,
        reference_topics=spec.get("reference_topics", []),
    )
    write_json(destination / "tf_qos_audit.json", audit)
    metadata["tf_qos_summary"] = audit["summary"]
    metadata["qos_applicability"] = audit["qos_audit"]["applicability"]
    metadata["incident_artifacts"] = {
        name: sha256(destination / name) for name in explanations.ARTIFACTS
    }
    metadata["incident_count"] = len(document["incidents"])
    metadata["explanation_version"] = document["catalog_version"]
    metadata["explanation_status_counts"] = {
        status: sum(i["explanation_status"] == status for i in document["incidents"])
        for status in ("supported", "unsupported", "insufficient_evidence")
    }
    write_json(destination / "previews.json", preview)
    metadata["artifacts"] = build_artifact_manifest(destination, metadata["analysis_path"], sha256)
    if recipe != recipe_signature(root, spec):
        raise ValueError("Analysis recipe changed while preparing incidents")
    (current,) = discover_bags([source_path])
    if current.fingerprint != source.fingerprint:
        raise ValueError("Source changed while preparing incidents")
    write_json(destination / "metadata.json", metadata)
    # A dataset pointer publishes only after all of its artifacts are available.
    write_json(dataset_dir / "latest.json", {"analysis_id": analysis_id})
    return metadata


def load_bundle(
    root: Path,
    output: Path,
    dataset_id: str,
    analysis_id: str | None = None,
    *,
    upload_dir: Path | None = None,
    local_roots: Sequence[Path] = (),
    allow_frozen_bundle: bool = False,
    spec: dict[str, Any] | None = None,
) -> tuple[Path, dict]:
    if spec is None:
        spec = resolve_specs(root, upload_dir=upload_dir, local_roots=local_roots).get(dataset_id)
    if spec is None:
        raise KeyError("Unknown investigation dataset")
    dataset_dir = _bundle_dir(output, dataset_id)
    pointer = json.loads((dataset_dir / "latest.json").read_text())
    current_id = pointer["analysis_id"]
    if analysis_id is not None and analysis_id != current_id:
        raise ValueError("Analysis changed; reopen the recording")
    if len(current_id) != 32 or any(c not in "0123456789abcdef" for c in current_id):
        raise ValueError("Invalid analysis identity")
    directory = dataset_dir / current_id
    metadata = json.loads((directory / "metadata.json").read_text())
    if metadata.get("dataset_id") != dataset_id or metadata.get("analysis_id") != current_id:
        raise ValueError("Evidence identity mismatch")
    resolve_analysis_dir(directory, metadata)
    source_path = _source_path(root, spec)
    if not (allow_frozen_bundle and not source_path.exists()):
        sources = discover_bags([source_path])
        if (
            len(sources) != 1
            or metadata["source_fingerprint"] != sources[0].fingerprint
            or metadata["recipe_signature"] != recipe_signature(root, spec)
        ):
            raise ValueError("Evidence is stale; prepare this recording again")
        if _checked_source_digest(sources[0].path) != metadata["source_sha256"]:
            raise ValueError("Source bytes changed; prepare this recording again")
    else:
        if metadata.get("recipe_signature") != recipe_signature(root, spec):
            raise ValueError("Evidence is stale; prepare this recording again")
        spec_input = spec.get("input")
        if spec_input and metadata.get("source_input") != spec_input:
            raise ValueError("Evidence source registration changed; prepare this recording again")
        expected_sha = spec.get("recorded_sha256")
        if expected_sha and metadata.get("source_sha256") != expected_sha:
            raise ValueError("Evidence source checksum changed; prepare this recording again")
        expected_bytes = spec.get("bytes")
        if expected_bytes is not None and metadata.get("source_bytes") != expected_bytes:
            raise ValueError("Evidence source size changed; prepare this recording again")
    if set(metadata.get("incident_artifacts", {})) != set(explanations.ARTIFACTS):
        raise ValueError("Incident evidence is not prepared; prepare this recording again")
    for name, expected in metadata["incident_artifacts"].items():
        artifact = directory / name
        if _checked_file_digest(artifact) != expected:
            raise ValueError("Incident artifact changed; prepare this recording again")
    validate_bundle_artifacts(directory, metadata, _checked_file_digest)
    return directory, metadata


def load_validated_bundle(
    root: Path,
    output: Path,
    dataset_id: str,
    analysis_id: str | None = None,
    *,
    upload_dir: Path | None = None,
    local_roots: Sequence[Path] = (),
    allow_frozen_bundle: bool = False,
    spec: dict[str, Any] | None = None,
) -> ValidatedBundle:
    directory, metadata = load_bundle(
        root,
        output,
        dataset_id,
        analysis_id,
        upload_dir=upload_dir,
        local_roots=local_roots,
        allow_frozen_bundle=allow_frozen_bundle,
        spec=spec,
    )
    analysis_dir = resolve_analysis_dir(directory, metadata)
    artifacts = validate_bundle_artifacts(directory, metadata, _checked_file_digest)
    return ValidatedBundle(
        dataset_id=metadata["dataset_id"],
        analysis_id=metadata["analysis_id"],
        bag_id=metadata.get("bag_id"),
        directory=directory,
        analysis_dir=analysis_dir,
        metadata=metadata,
        artifacts=artifacts,
        bundle_schema_version=int(metadata.get("bundle_schema_version", 1)),
    )


def tf_qos_audit_document(directory: Path, metadata: dict[str, Any]) -> dict[str, Any]:
    """Read and validate tf_qos_audit.json for a loaded bundle (with v1 fallback)."""
    audit_path = directory / "tf_qos_audit.json"
    if audit_path.is_file():
        document = json.loads(audit_path.read_text(encoding="utf-8"))
        if not isinstance(document, dict):
            raise ValueError("Invalid TF/QoS audit document")
        if (
            document.get("schema_version") != 1
            or document.get("audit_schema_version") != AUDIT_SCHEMA_VERSION
            or document.get("dataset_id") != metadata.get("dataset_id")
            or document.get("analysis_id") != metadata.get("analysis_id")
        ):
            raise ValueError("TF/QoS audit identity mismatch")
        return document
    if int(metadata.get("bundle_schema_version", 1)) >= 2:
        raise ValueError("TF/QoS audit artifact missing; prepare this recording again")
    return run_tf_qos_audit(
        resolve_analysis_dir(directory, metadata),
        metadata,
        reference_topics=metadata.get("reference_topics", []),
    )


def collection(
    root: Path,
    output: Path,
    *,
    upload_dir: Path | None = None,
    local_roots: Sequence[Path] = (),
    allow_frozen_bundle: bool = False,
) -> dict:
    records = []
    for dataset_id, spec in resolve_specs(
        root, upload_dir=upload_dir, local_roots=local_roots
    ).items():
        row = {
            "dataset_id": dataset_id,
            "name": spec["name"],
            "role": spec["role"],
            "purpose": spec["purpose"],
        }
        try:
            _, metadata = load_bundle(
                root,
                output,
                dataset_id,
                upload_dir=upload_dir,
                local_roots=local_roots,
                allow_frozen_bundle=allow_frozen_bundle,
                spec=spec,
            )
            row.update(
                {
                    key: metadata[key]
                    for key in ("status", "analysis_id", "duration_s", "integrity", "preview_count")
                }
            )
        except FileNotFoundError:
            row["status"] = "not_analyzed" if _source_path(root, spec).exists() else "not_installed"
        except (OSError, ValueError, KeyError):
            row["status"] = "stale"
        records.append(row)
    return {"datasets": records}


def event_records(directory: Path, metadata: dict) -> list[dict]:
    if (directory / "events.parquet").exists():
        return rows(directory / "events.parquet")
    analysis = directory / metadata["analysis_path"]
    events = rows(analysis / "anomaly_events.parquet")
    index = pl.read_parquet(analysis / "message_index.parquet")
    for health in metadata.get("topic_health", []):
        threshold = health["gap_threshold_s"]
        if threshold is None or health["gap_event_count"] == 0:
            continue
        stamps = index.filter(pl.col("topic") == health["topic"])["timestamp_ns"].sort().to_list()
        for a, b in zip(stamps, stamps[1:], strict=False):
            if (b - a) / 1e9 > threshold:
                reference = health["topic"] in metadata["reference_topics"]
                events.append(
                    {
                        "topic": health["topic"],
                        "domain": "timing",
                        "severity": "warn",
                        "start_timestamp_ns": a,
                        "end_timestamp_ns": b,
                        "event_type": "reference_gap" if reference else "recorded_gap",
                        "observed_value": (b - a) / 1e6,
                        "threshold": threshold * 1000,
                        "unit": "ms",
                        "detail": "Recorded interval exceeds configured rate-based threshold. "
                        + (
                            "Reference coverage limitation."
                            if reference
                            else "Cause not established."
                        ),
                    }
                )
    events.sort(key=lambda e: e["start_timestamp_ns"])
    for event in events:
        for key in ("start_timestamp_ns", "end_timestamp_ns"):
            event[key] = str(event[key])
        event["start_s"] = (int(event["start_timestamp_ns"]) - int(metadata["origin_ns"])) / 1e9
        event["end_s"] = (int(event["end_timestamp_ns"]) - int(metadata["origin_ns"])) / 1e9
    return events


def public_metadata(directory: Path, metadata: dict) -> dict:
    analysis = directory / metadata["analysis_path"]
    events = event_records(directory, metadata)
    annotations_path = directory / "annotations.json"
    annotations = json.loads(annotations_path.read_text()) if annotations_path.exists() else {}
    cases = (
        annotations.get("cases", [])
        if annotations.get("analysis_id") == metadata["analysis_id"]
        else []
    )
    metrics = rows(analysis / "domain_metrics.parquet")
    metadata = dict(metadata)
    metadata["topic_health"] = [
        {k: str(v) if k.endswith("timestamp_ns") and v is not None else v for k, v in row.items()}
        for row in metadata.get("topic_health", [])
    ]
    return {
        **{
            k: v
            for k, v in metadata.items()
            if k not in {"analysis_path", "source_input", "artifacts"}
        },
        "events": events[:200],
        "event_count": len(events),
        "events_truncated": len(events) > 200,
        "metrics": metrics[:200],
        "metric_count": len(metrics),
        "cases": cases,
    }


def bounded_points(
    times: list[int],
    values: list[float | None],
    origin: int,
    start_s: float,
    end_s: float,
    limit: int = 240,
) -> list[dict]:
    """Time buckets preserve extrema and empty buckets; never imply raw point fidelity."""
    if not times:
        return []
    width = max((end_s - start_s) / limit, 1e-9)
    bins: dict[int, list[float]] = {}
    for stamp, value in zip(times, values, strict=True):
        t = (stamp - origin) / 1e9
        if start_s <= t <= end_s and value is not None and math.isfinite(value):
            bucket = min(limit - 1, int((t - start_s) / width))
            bins.setdefault(bucket, []).append(float(value))
    return [
        {
            "t": start_s + i * width,
            "end_s": start_s + (i + 1) * width,
            "min": min(bins[i]) if i in bins else None,
            "max": max(bins[i]) if i in bins else None,
            "value": sum(bins[i]) / len(bins[i]) if i in bins else None,
            "count": len(bins.get(i, [])),
        }
        for i in range(limit)
    ]


def interval(
    directory: Path,
    metadata: dict,
    start_s: float,
    end_s: float,
    topic: str | None = None,
    field: str | None = None,
) -> dict:
    duration = metadata["duration_s"]
    if not (
        math.isfinite(start_s)
        and math.isfinite(end_s)
        and 0 <= start_s < end_s
        and start_s <= duration
        and end_s <= duration + 0.001
    ):
        raise ValueError("Interval must be inside this recording")
    origin = int(metadata["origin_ns"])
    lo, hi = origin + round(start_s * 1e9), origin + round(end_s * 1e9)
    analysis = directory / metadata["analysis_path"]
    topics = {row["topic"] for row in metadata["coverage"]}
    if topic is not None and topic not in topics:
        raise ValueError("Unknown topic")
    allowed_fields = {name for fields in FIELDS.values() for name in fields} | {
        "inter_message_gap_ms"
    }
    if field is not None and field not in allowed_fields:
        raise ValueError("Unknown signal field")
    selected_field = field
    series = []
    for domain, fields in FIELDS.items():
        frame = pl.read_parquet(analysis / f"domain_records/{domain}.parquet")
        frame = frame.filter(pl.col("timestamp_ns").is_between(lo, hi))
        if topic is not None:
            frame = frame.filter(pl.col("topic") == topic)
        exposure = domain == "images" and metadata.get("image_frame_semantics") == "exposure_ns"
        keys = ["topic"] if exposure else ["topic", "frame_id"]
        if domain == "odometry":
            keys.append("child_frame_id")
        for group in frame.partition_by(keys, maintain_order=True):
            group = group.sort("timestamp_ns")
            for field, unit in fields.items():
                if group[field].drop_nulls().len() == 0:
                    continue
                series.append(
                    {
                        "topic": group["topic"][0],
                        "frame": "header.frame_id is exposure (ns)"
                        if exposure
                        else (
                            group["child_frame_id"][0]
                            if domain == "odometry"
                            else group["frame_id"][0]
                        ),
                        "field": field,
                        "unit": unit,
                        "domain": domain,
                        "points": bounded_points(
                            group["timestamp_ns"].to_list(),
                            group[field].to_list(),
                            origin,
                            start_s,
                            end_s,
                        ),
                    }
                )
    index = pl.read_parquet(analysis / "message_index.parquet")
    if topic is not None:
        index = index.filter(pl.col("topic") == topic)
    for group in index.partition_by("topic", maintain_order=True):
        times = group.sort("timestamp_ns")["timestamp_ns"].to_list()
        values = [(b - a) / 1e6 for a, b in zip(times, times[1:], strict=False)]
        series.append(
            {
                "topic": group["topic"][0],
                "frame": "recorded receive time",
                "field": "inter_message_gap_ms",
                "unit": "ms",
                "domain": "timing",
                "points": bounded_points(times[1:], values, origin, start_s, end_s),
            }
        )
    events = [
        e
        for e in event_records(directory, metadata)
        if e["end_s"] >= start_s
        and e["start_s"] <= end_s
        and (topic is None or e["topic"] == topic)
    ]
    preview = json.loads((directory / "previews.json").read_text())
    if selected_field is not None:
        series = [s for s in series if s["field"] == selected_field]
    return {
        "analysis_id": metadata["analysis_id"],
        "start_s": start_s,
        "end_s": end_s,
        "events": events[:200],
        "event_count": len(events),
        "events_truncated": len(events) > 200,
        "series": clean(series[:60]),
        "series_count": len(series),
        "series_truncated": len(series) > 60,
        "sampling": "240 time buckets per series; min/max and mean; empty buckets are gaps",
        "previews": [
            p
            for p in preview
            if start_s <= p["t"] <= end_s and (topic is None or p["topic"] == topic)
        ],
        "preview_policy": (
            "Fixed source samples around feature minima and temporal controls; not every frame."
        ),
    }


@lru_cache(maxsize=16)
def _incident_document(directory: str, metadata_json: str, artifact_digest: str) -> dict:
    metadata = json.loads(metadata_json)
    path = Path(directory)
    document = json.loads((path / "incidents.json").read_text())
    explanations.validate(document, rows(path / "events.parquet"), metadata)
    return document


def incident_document(directory: Path, metadata: dict) -> dict:
    # Call only after load_bundle has verified source, recipe and artifact digests.
    return _incident_document(
        str(directory),
        json.dumps(metadata, sort_keys=True),
        metadata["incident_artifacts"]["incidents.json"],
    )


def incident_list(
    directory: Path,
    metadata: dict,
    offset: int = 0,
    limit: int = 50,
    start_s: float | None = None,
    end_s: float | None = None,
) -> dict:
    if offset < 0 or not 1 <= limit <= 100:
        raise ValueError("Invalid incident pagination")
    if (start_s is None) != (end_s is None):
        raise ValueError("Both interval bounds are required")
    if start_s is not None and not (
        math.isfinite(start_s)
        and math.isfinite(end_s)
        and 0 <= start_s < end_s <= metadata["duration_s"]
    ):
        raise ValueError("Invalid incident interval")
    document = incident_document(directory, metadata)
    incidents = [
        i
        for i in document["incidents"]
        if start_s is None or (i["end_s"] >= start_s and i["start_s"] <= end_s)
    ]
    keys = {
        "incident_id",
        "title",
        "family",
        "topics",
        "start_s",
        "end_s",
        "member_count",
        "explanation_status",
        "severity",
    }
    page = [{k: v for k, v in i.items() if k in keys} for i in incidents[offset : offset + limit]]
    return {
        "analysis_id": metadata["analysis_id"],
        "incidents": page,
        "total_count": len(incidents),
        "returned_count": len(page),
        "offset": offset,
        "next_offset": offset + limit if offset + limit < len(incidents) else None,
    }


def incident_detail(
    directory: Path,
    metadata: dict,
    incident_id: str,
    member_offset: int = 0,
    member_limit: int = 50,
) -> dict:
    if member_offset < 0 or not 1 <= member_limit <= 100:
        raise ValueError("Invalid member pagination")
    document = incident_document(directory, metadata)
    incident = next((i for i in document["incidents"] if i["incident_id"] == incident_id), None)
    if incident is None:
        raise KeyError("Unknown recording incident")
    all_ids = incident["member_event_ids"]
    ids = set(all_ids[member_offset : member_offset + member_limit])
    refs = [e for e in incident["evidence"] if e.get("event_id") in ids or "event_id" not in e]
    ref_ids = {e["id"] for e in refs}
    return {
        **{k: v for k, v in document.items() if k != "incidents"},
        **{
            k: v
            for k, v in incident.items()
            if k not in {"member_event_ids", "observations", "evidence"}
        },
        "evidence": refs,
        "observations": [o for o in incident["observations"] if set(o["evidence_refs"]) <= ref_ids],
        "member_events": [e for e in rows(directory / "events.parquet") if e["event_id"] in ids],
        "member_offset": member_offset,
        "next_member_offset": member_offset + member_limit
        if member_offset + member_limit < len(all_ids)
        else None,
    }
