"""Versioned investigation bundle contract and artifact integrity verification."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

BUNDLE_SCHEMA_VERSION = 2

REQUIRED_ARTIFACT_KEYS = (
    "summary",
    "topic_manifest",
    "topic_health",
    "domain_metrics",
    "anomaly_events",
    "vslam_quality",
    "events",
    "event_evidence",
    "incidents",
    "tf_qos_audit",
)

OPTIONAL_ARTIFACT_KEYS = (
    "connections",
    "clock",
    "transforms",
)


@dataclass(frozen=True)
class ValidatedBundle:
    dataset_id: str
    analysis_id: str
    bag_id: str | None
    directory: Path
    analysis_dir: Path
    metadata: dict[str, Any]
    artifacts: dict[str, Path]
    bundle_schema_version: int


def _normalize_rel_path(raw_path: Any, *, label: str) -> Path:
    if not isinstance(raw_path, str) or not raw_path or "\x00" in raw_path:
        raise ValueError(f"Invalid {label} location")
    rel = Path(raw_path)
    if rel.is_absolute() or ".." in rel.parts:
        raise ValueError(f"Invalid {label} location")
    return rel


def _resolve_contained(directory: Path, raw_path: Any, *, label: str) -> Path:
    rel = _normalize_rel_path(raw_path, label=label)
    base = directory.resolve()
    candidate = directory / rel
    if candidate.is_symlink():
        raise ValueError(f"Invalid {label} location")
    resolved = candidate.resolve()
    if not resolved.is_relative_to(base) or resolved == base:
        raise ValueError(f"Invalid {label} location")
    return resolved


def resolve_analysis_dir(directory: Path, metadata: dict[str, Any]) -> Path:
    """Resolve and validate metadata['analysis_path'] strictly inside the bundle directory."""
    if not isinstance(metadata, dict) or "analysis_path" not in metadata:
        raise ValueError("Invalid evidence location")
    return _resolve_contained(directory, metadata["analysis_path"], label="evidence")


def _artifact_relative_paths(analysis_rel: str) -> tuple[dict[str, str], dict[str, str]]:
    rel_prefix = _normalize_rel_path(analysis_rel, label="evidence").as_posix().rstrip("/")
    required = {
        "summary": f"{rel_prefix}/summary.json",
        "topic_manifest": f"{rel_prefix}/topic_manifest.parquet",
        "topic_health": f"{rel_prefix}/topic_health.parquet",
        "domain_metrics": f"{rel_prefix}/domain_metrics.parquet",
        "anomaly_events": f"{rel_prefix}/anomaly_events.parquet",
        "vslam_quality": f"{rel_prefix}/vslam_quality.parquet",
        "events": "events.parquet",
        "event_evidence": "event_evidence.parquet",
        "incidents": "incidents.json",
        "tf_qos_audit": "tf_qos_audit.json",
    }
    optional = {
        "connections": f"{rel_prefix}/connections.parquet",
        "clock": f"{rel_prefix}/domain_records/clock.parquet",
        "transforms": f"{rel_prefix}/domain_records/transforms.parquet",
    }
    return required, optional


def build_artifact_manifest(
    directory: Path,
    analysis_rel: str,
    sha256_fn: Callable[[Path], str],
) -> dict[str, dict[str, Any]]:
    """Build a SHA-256 artifact manifest for all required and present optional bundle files."""
    required_paths, optional_paths = _artifact_relative_paths(analysis_rel)
    manifest: dict[str, dict[str, Any]] = {}
    for key in REQUIRED_ARTIFACT_KEYS:
        rel_posix = required_paths[key]
        artifact_path = _resolve_contained(directory, rel_posix, label=f"bundle artifact {key}")
        if not artifact_path.is_file():
            raise ValueError(f"Required bundle artifact missing: {key} ({rel_posix})")
        manifest[key] = {
            "path": rel_posix,
            "schema_version": 1,
            "sha256": sha256_fn(artifact_path),
            "required": True,
        }
    for key in OPTIONAL_ARTIFACT_KEYS:
        rel_posix = optional_paths[key]
        artifact_path = _resolve_contained(directory, rel_posix, label=f"bundle artifact {key}")
        if artifact_path.is_file():
            manifest[key] = {
                "path": rel_posix,
                "schema_version": 1,
                "sha256": sha256_fn(artifact_path),
                "required": False,
            }
    return manifest


def validate_bundle_artifacts(
    directory: Path,
    metadata: dict[str, Any],
    digest_fn: Callable[[Path], str],
) -> dict[str, Path]:
    """Validate bundle artifact containment and SHA-256 integrity.

    For v2+ bundles, verifies every required key is declared and every declared artifact
    exists inside `directory` with a matching digest. For legacy v1 bundles, returns
    validated paths for existing files without failing on missing v2 manifest fields.
    """
    bundle_version = metadata.get("bundle_schema_version", 1)
    if isinstance(bundle_version, bool) or not isinstance(bundle_version, int):
        raise ValueError("Invalid bundle_schema_version")

    resolve_analysis_dir(directory, metadata)

    required_paths, optional_paths = _artifact_relative_paths(metadata["analysis_path"])
    expected_rel_paths = {**required_paths, **optional_paths}

    if bundle_version < 2:
        existing: dict[str, Path] = {}
        for key, rel_posix in expected_rel_paths.items():
            artifact_path = _resolve_contained(directory, rel_posix, label=f"bundle artifact {key}")
            if artifact_path.is_file():
                existing[key] = artifact_path
        return existing

    artifacts = metadata.get("artifacts")
    if not isinstance(artifacts, dict):
        raise ValueError("Bundle artifact manifest missing; prepare this recording again")
    missing_required = [key for key in REQUIRED_ARTIFACT_KEYS if key not in artifacts]
    if missing_required:
        raise ValueError(
            "Bundle artifact manifest missing required entries "
            f"({', '.join(missing_required)}); prepare this recording again"
        )

    validated: dict[str, Path] = {}
    for key, entry in artifacts.items():
        if not isinstance(key, str) or not key or not isinstance(entry, dict):
            raise ValueError("Invalid bundle artifact manifest entry")
        raw_path = entry.get("path")
        expected_digest = entry.get("sha256")
        if not isinstance(expected_digest, str) or not expected_digest:
            raise ValueError(f"Invalid bundle artifact digest for {key}")
        artifact_path = _resolve_contained(directory, raw_path, label=f"bundle artifact {key}")
        if key in expected_rel_paths:
            expected_path = _resolve_contained(
                directory, expected_rel_paths[key], label=f"bundle artifact {key}"
            )
            if raw_path != expected_rel_paths[key] or artifact_path != expected_path:
                raise ValueError(f"Invalid bundle artifact {key} location")
        if not artifact_path.is_file():
            raise ValueError(f"Bundle artifact missing: {key}; prepare this recording again")
        actual_digest = digest_fn(artifact_path)
        if actual_digest != expected_digest:
            raise ValueError(f"Bundle artifact changed: {key}; prepare this recording again")
        validated[key] = artifact_path
    return validated
