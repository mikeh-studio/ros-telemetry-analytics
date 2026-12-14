from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import yaml

from ros_telemetry_analytics.discovery import BAG_SUFFIXES, discover_bags

DEFAULT_DATASET_ID = "warehouse_run_17"
PUBLIC_DATASET_MANIFEST = Path("configs/public_test_datasets.yaml")
SUPPORTED_UPLOAD_SUFFIXES = frozenset(BAG_SUFFIXES)

DISPLAY_NAMES = {
    "tum_rgbd_freiburg1_xyz": "TUM RGB-D · Freiburg 1 XYZ",
    "tum_vi_room4_512": "TUM VI · Room 4 512",
    "lilocbench_dynamics_0": "LILocBench · Dynamics 0",
}


@dataclass(frozen=True)
class ReplayDataset:
    dataset_id: str
    name: str
    description: str
    source: str
    file_format: str
    path: Path | None
    status: str
    size_bytes: int | None = None
    mission_duration_ms: int | None = None
    topic_count: int | None = None
    uploaded: bool = False
    supports_camera_dropout: bool = False
    role: str = "unclassified"
    catalog_visible: bool = True

    @property
    def selectable(self) -> bool:
        return self.status == "ready" and self.path is not None

    def public_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload.pop("path")
        payload["selectable"] = self.selectable
        return payload


def safe_upload_name(filename: str) -> str:
    name = Path(filename).name
    raw_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(name).stem)
    stem = re.sub(r"\.{2,}", ".", raw_stem).strip("._-") or "recording"
    suffix = Path(name).suffix.lower()
    if suffix not in SUPPORTED_UPLOAD_SUFFIXES:
        supported = ", ".join(sorted(SUPPORTED_UPLOAD_SUFFIXES))
        raise ValueError(f"Upload a supported ROS recording ({supported})")
    return f"{stem}{suffix}"


def _resolve(root: Path, value: str | Path) -> Path:
    path = Path(value).expanduser()
    return path.resolve() if path.is_absolute() else (root / path).resolve()


def _manifest_catalog(root: Path, manifest_path: Path) -> list[ReplayDataset]:
    try:
        manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return []

    results: list[ReplayDataset] = []
    for dataset_id, metadata in manifest.get("datasets", {}).items():
        if not (
            metadata.get("public_robotics_suite")
            or dataset_id in {"tum_rgbd_freiburg1_xyz", "tum_vi_room4_512"}
        ):
            continue

        configured_path = metadata.get("local_path") or metadata.get("local_artifact")
        path = _resolve(root, configured_path) if configured_path else None
        status = "not_installed"
        size_bytes: int | None = None
        file_format = str(metadata.get("format", "rosbag"))
        if path is not None and path.is_file():
            size_bytes = path.stat().st_size
            expected_size = metadata.get("bytes")
            if path.suffix.lower() not in SUPPORTED_UPLOAD_SUFFIXES:
                status = "needs_extraction"
            elif expected_size is not None and size_bytes != int(expected_size):
                status = "invalid"
            else:
                status = "ready"

        notes = metadata.get("notes") or []
        description = str(notes[0]) if notes else str(metadata.get("workflow", "Public ROS data"))
        results.append(
            ReplayDataset(
                dataset_id=str(dataset_id),
                name=DISPLAY_NAMES.get(str(dataset_id), str(dataset_id).replace("_", " ").title()),
                description=description,
                source="public_dataset",
                role="real_recording",
                catalog_visible=bool(metadata.get("catalog_visible", True)),
                file_format=file_format,
                path=path if status == "ready" else None,
                status=status,
                size_bytes=size_bytes or metadata.get("bytes"),
            )
        )
    return results


def _uploaded_catalog(upload_dir: Path) -> list[ReplayDataset]:
    if not upload_dir.is_dir():
        return []
    resolved_upload_dir = upload_dir.resolve()
    results: list[ReplayDataset] = []
    for path in sorted(upload_dir.iterdir(), key=lambda item: item.name.lower()):
        if (
            path.name.startswith(".")
            or not path.is_file()
            or path.suffix.lower() not in SUPPORTED_UPLOAD_SUFFIXES
        ):
            continue
        try:
            resolved_path = path.resolve()
        except OSError:
            continue
        if not resolved_path.is_relative_to(resolved_upload_dir):
            continue
        try:
            sources = discover_bags([path])
        except (OSError, ValueError):
            sources = []
        status = "ready" if len(sources) == 1 and path.stat().st_size > 0 else "invalid"
        results.append(
            ReplayDataset(
                dataset_id=f"upload:{path.name}",
                name=path.stem.replace("_", " ").replace("-", " ").strip().title(),
                description="User-uploaded ROS recording stored in the local Docker volume.",
                source="user_upload",
                role="user_upload",
                file_format=BAG_SUFFIXES[path.suffix.lower()],
                path=path if status == "ready" else None,
                status=status,
                size_bytes=path.stat().st_size,
                uploaded=True,
            )
        )
    return results


def _local_catalog(local_roots: Sequence[Path]) -> list[ReplayDataset]:
    valid_roots: list[Path] = []
    for root in local_roots:
        candidate = Path(root).expanduser()
        if not candidate.exists():
            continue
        if candidate.is_file() and candidate.suffix.lower() not in SUPPORTED_UPLOAD_SUFFIXES:
            continue
        valid_roots.append(candidate)
    if not valid_roots:
        return []
    try:
        sources = discover_bags(valid_roots)
    except (OSError, ValueError):
        sources = []
        for candidate in valid_roots:
            try:
                sources.extend(discover_bags([candidate], on_error=lambda _path, _exc: None))
            except (OSError, ValueError):
                continue
    results: list[ReplayDataset] = []
    seen_ids: set[str] = set()
    for source in sources:
        dataset_id = f"local:{source.bag_id}"
        if dataset_id in seen_ids:
            continue
        seen_ids.add(dataset_id)
        label_source = source.path.stem if source.path.is_file() else source.path.name
        name = label_source.replace("_", " ").replace("-", " ").strip().title() or source.bag_id
        results.append(
            ReplayDataset(
                dataset_id=dataset_id,
                name=name,
                description="Local ROS recording discovered from configured local bag roots.",
                source="local_filesystem",
                role="local_recording",
                file_format=source.format,
                path=source.path,
                status="ready",
                size_bytes=source.size_bytes,
            )
        )
    return results


def dataset_catalog(
    *,
    root: Path,
    fixture_path: Path,
    upload_dir: Path,
    manifest_path: Path | None = None,
    local_roots: Sequence[Path] = (),
) -> list[ReplayDataset]:
    manifest_path = manifest_path or root / PUBLIC_DATASET_MANIFEST
    built_in = ReplayDataset(
        dataset_id=DEFAULT_DATASET_ID,
        name="Warehouse Run 17 · Controlled demo",
        description="Synthetic 90-second timing demo: repeated payloads, zero header stamps, "
        "constant 1×1 image. Not suitable for sensor-quality or motion-realism evaluation.",
        role="controlled_demo",
        source="built_in",
        file_format="rosbag2_mcap",
        path=fixture_path if fixture_path.is_file() else None,
        status="ready" if fixture_path.is_file() else "not_installed",
        size_bytes=fixture_path.stat().st_size if fixture_path.is_file() else None,
        mission_duration_ms=90_000,
        topic_count=4,
        supports_camera_dropout=True,
    )
    public = {item.dataset_id: item for item in _manifest_catalog(root, manifest_path)}
    curated_path = root / "configs/investigations.yaml"
    if curated_path.is_file():
        try:
            curated = (yaml.safe_load(curated_path.read_text(encoding="utf-8")) or {}).get(
                "datasets"
            ) or {}
        except (OSError, yaml.YAMLError):
            curated = {}
        for dataset_id, spec in curated.items():
            path = root / spec["input"]
            installed = path.is_file()
            valid = installed and path.stat().st_size > 0
            if spec.get("bytes"):
                valid = valid and path.stat().st_size == spec["bytes"]
            elif dataset_id in public:
                # Preserve existing manifest admission/size checks when enriching its labels.
                valid = valid and public[dataset_id].selectable
            public[dataset_id] = ReplayDataset(
                dataset_id=dataset_id,
                name=spec["name"],
                description=spec["purpose"],
                source="public_dataset",
                file_format="rosbag1",
                path=path if valid else None,
                status="ready" if valid else "invalid" if installed else "not_installed",
                size_bytes=path.stat().st_size if installed else None,
                role=spec["role"],
                catalog_visible=valid,
            )
    return [
        built_in,
        *public.values(),
        *_uploaded_catalog(upload_dir),
        *_local_catalog(local_roots),
    ]


def resolve_dataset(
    dataset_id: str,
    *,
    root: Path,
    fixture_path: Path,
    upload_dir: Path,
    manifest_path: Path | None = None,
    local_roots: Sequence[Path] = (),
) -> ReplayDataset:
    datasets = dataset_catalog(
        root=root,
        fixture_path=fixture_path,
        upload_dir=upload_dir,
        manifest_path=manifest_path,
        local_roots=local_roots,
    )
    dataset = next((item for item in datasets if item.dataset_id == dataset_id), None)
    if dataset is None:
        raise ValueError(f"Unknown dataset: {dataset_id}")
    if not dataset.selectable:
        raise ValueError(f"Dataset {dataset.name} is not ready ({dataset.status})")
    return dataset
