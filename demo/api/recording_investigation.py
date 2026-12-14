"""Prepared evidence reads and explicit background recording rebuilds."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from functools import lru_cache
from pathlib import Path
from threading import Lock
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Query, Response

from demo.api.evidence_preparation import EvidencePreparation
from ros_telemetry_analytics import investigations as evidence
from ros_telemetry_analytics.clip_export import ClipLimitError, export_incident_clip


def router(
    root: Path,
    output: Path,
    *,
    upload_dir: Path | Callable[[], Path | None] | None = None,
    local_roots: Callable[[], Sequence[Path]] | Sequence[Path] = (),
    read_only: bool | Callable[[], bool] = False,
    allow_frozen_bundle: bool | Callable[[], bool] = False,
) -> APIRouter:
    routes = APIRouter(prefix="/api/investigations", tags=["recorded evidence"])
    preparation_lock = Lock()
    preparation: EvidencePreparation | None = None

    def _is_read_only() -> bool:
        return bool(read_only() if callable(read_only) else read_only)

    def _allow_frozen_bundle() -> bool:
        return bool(allow_frozen_bundle() if callable(allow_frozen_bundle) else allow_frozen_bundle)

    def _current_upload_dir() -> Path | None:
        resolved = upload_dir() if callable(upload_dir) else upload_dir
        return Path(resolved) if resolved is not None else None

    def _current_local_roots() -> tuple[Path, ...]:
        resolved = local_roots() if callable(local_roots) else local_roots
        return tuple(Path(item) for item in resolved)

    def _dynamic_kwargs() -> dict[str, Any]:
        kwargs: dict[str, Any] = {}
        current_upload = _current_upload_dir()
        current_roots = _current_local_roots()
        if current_upload is not None:
            kwargs["upload_dir"] = current_upload
        if current_roots:
            kwargs["local_roots"] = current_roots
        return kwargs

    def _bundle_kwargs() -> dict[str, Any]:
        kwargs = _dynamic_kwargs()
        if _allow_frozen_bundle():
            kwargs["allow_frozen_bundle"] = True
        return kwargs

    def _preparation() -> EvidencePreparation:
        nonlocal preparation
        current_upload = _current_upload_dir()
        current_roots = _current_local_roots()
        with preparation_lock:
            if preparation is None:
                kwargs: dict[str, Any] = {}
                if current_upload is not None:
                    kwargs["upload_dir"] = current_upload
                if current_roots:
                    kwargs["local_roots"] = current_roots
                preparation = EvidencePreparation(root, output, **kwargs)
            elif callable(upload_dir) or callable(local_roots):
                with preparation.lock:
                    if preparation.active is None:
                        if callable(upload_dir) and hasattr(preparation, "upload_dir"):
                            preparation.upload_dir = current_upload
                        if callable(local_roots) and hasattr(preparation, "local_roots"):
                            preparation.local_roots = current_roots
            return preparation

    @routes.post("/{dataset_id}/preparation", status_code=202)
    def prepare(dataset_id: str, x_requested_with: str | None = Header(default=None)):
        if _is_read_only():
            raise HTTPException(
                403, "Recording analysis rebuilds are disabled in public demo mode."
            )
        if x_requested_with != "ROS-Workbench":
            raise HTTPException(403, "Rebuild requires the ROS Workbench request header")
        return _preparation().start(dataset_id)

    @routes.get("/{dataset_id}/preparation")
    def preparation_status(dataset_id: str):
        if _is_read_only():
            return {"status": "idle", "read_only": True}
        return _preparation().status(dataset_id)

    def load(dataset_id: str, analysis_id: str | None = None):
        try:
            return evidence.load_bundle(root, output, dataset_id, analysis_id, **_bundle_kwargs())
        except KeyError as exc:
            raise HTTPException(404, "Unknown recording or incomplete evidence") from exc
        except FileNotFoundError as exc:
            raise HTTPException(
                404, "Recording evidence is not prepared or source is missing"
            ) from exc
        except (ValueError, OSError) as exc:
            raise HTTPException(409, str(exc)) from exc

    @lru_cache(maxsize=16)
    def cached_interval(
        directory: str,
        metadata_json: str,
        start: float,
        end: float,
        topic: str | None,
        field: str | None,
    ):
        return evidence.interval(
            Path(directory), json.loads(metadata_json), start, end, topic, field
        )

    def _resolve_source_path(dataset_id: str, metadata: dict[str, Any]) -> Path | None:
        spec = evidence.resolve_specs(root, **_dynamic_kwargs()).get(dataset_id)
        raw_input = spec.get("input") if isinstance(spec, dict) else None
        if raw_input is None:
            raw_input = metadata.get("source_input")
        if not raw_input:
            return None
        input_path = Path(raw_input)
        return input_path if input_path.is_absolute() else (root / input_path)

    @routes.get("")
    def collection():
        return evidence.collection(root, output, **_bundle_kwargs())

    @routes.get("/{dataset_id}")
    def detail(dataset_id: str):
        directory, metadata = load(dataset_id)
        payload = evidence.public_metadata(directory, metadata)
        payload["continuity_checks"] = evidence.rows(
            directory / metadata["analysis_path"] / "vslam_quality.parquet"
        )[:200]
        source_path = _resolve_source_path(dataset_id, metadata)
        payload["clip_export_available"] = bool(source_path is not None and source_path.exists())
        return evidence.clean(payload)

    @routes.get("/{dataset_id}/interval")
    def interval(
        dataset_id: str,
        analysis_id: str = Query(min_length=32, max_length=32),
        start_s: float = Query(ge=0, allow_inf_nan=False),
        end_s: float = Query(gt=0, allow_inf_nan=False),
        topic: str | None = Query(default=None, max_length=512),
        field: str | None = Query(default=None, max_length=64),
    ):
        directory, metadata = load(dataset_id, analysis_id)
        try:
            return cached_interval(
                str(directory), json.dumps(metadata, sort_keys=True), start_s, end_s, topic, field
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @routes.get("/{dataset_id}/incidents")
    def incidents(
        dataset_id: str,
        analysis_id: str = Query(min_length=32, max_length=32),
        offset: int = Query(default=0, ge=0),
        limit: int = Query(default=50, ge=1, le=100),
        start_s: float | None = Query(default=None, ge=0, allow_inf_nan=False),
        end_s: float | None = Query(default=None, gt=0, allow_inf_nan=False),
    ):
        directory, metadata = load(dataset_id, analysis_id)
        try:
            return evidence.incident_list(directory, metadata, offset, limit, start_s, end_s)
        except (ValueError, OSError, KeyError) as exc:
            raise HTTPException(
                409 if isinstance(exc, (OSError, KeyError)) else 400, str(exc)
            ) from exc

    @routes.get("/{dataset_id}/incidents/{incident_id}")
    def incident(
        dataset_id: str,
        incident_id: str,
        analysis_id: str = Query(min_length=32, max_length=32),
        member_offset: int = Query(default=0, ge=0),
        member_limit: int = Query(default=50, ge=1, le=100),
    ):
        directory, metadata = load(dataset_id, analysis_id)
        try:
            return evidence.incident_detail(
                directory, metadata, incident_id, member_offset, member_limit
            )
        except KeyError as exc:
            raise HTTPException(404, "Unknown recording incident") from exc
        except (ValueError, OSError) as exc:
            raise HTTPException(409, str(exc)) from exc

    @routes.get("/{dataset_id}/incidents/{incident_id}/clip")
    def incident_clip(
        dataset_id: str,
        incident_id: str,
        analysis_id: str = Query(min_length=32, max_length=32),
        pad_s: float = Query(default=2.0, ge=0.0, le=30.0, allow_inf_nan=False),
    ):
        directory, metadata = load(dataset_id, analysis_id)
        try:
            detail_payload = evidence.incident_detail(directory, metadata, incident_id, 0, 1)
        except KeyError as exc:
            raise HTTPException(404, "Unknown recording incident") from exc
        except (ValueError, OSError) as exc:
            raise HTTPException(409, str(exc)) from exc

        source_path = _resolve_source_path(dataset_id, metadata)
        if source_path is None:
            raise HTTPException(404, "Recording source is missing")

        try:
            if "start_timestamp_ns" in detail_payload and "end_timestamp_ns" in detail_payload:
                start_ns = int(detail_payload["start_timestamp_ns"])
                end_ns = int(detail_payload["end_timestamp_ns"])
            elif (
                "origin_ns" in metadata
                and "start_s" in detail_payload
                and "end_s" in detail_payload
            ):
                origin_ns = int(metadata["origin_ns"])
                start_ns = origin_ns + round(float(detail_payload["start_s"]) * 1_000_000_000)
                end_ns = origin_ns + round(float(detail_payload["end_s"]) * 1_000_000_000)
            else:
                raise ValueError("Incident is missing timestamp bounds")
            if start_ns > end_ns:
                start_ns, end_ns = end_ns, start_ns
            clip = export_incident_clip(source_path, start_ns, end_ns, pad_s=pad_s)
        except ClipLimitError as exc:
            raise HTTPException(413, str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(404, "Recording source is missing") from exc
        except (ValueError, OSError) as exc:
            raise HTTPException(409, str(exc)) from exc

        safe_stem = (
            re.sub(r"[^A-Za-z0-9._-]+", "_", f"{dataset_id}_{incident_id}").strip("._-")
            or "incident_clip"
        )
        safe_filename = f"{safe_stem}.mcap"
        return Response(
            content=clip.data,
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": f'attachment; filename="{safe_filename}"',
                "X-Clip-Start-Ns": str(clip.clip_start_ns),
                "X-Clip-End-Ns": str(clip.clip_end_ns),
                "X-Clip-Message-Count": str(clip.message_count),
            },
        )

    return routes
