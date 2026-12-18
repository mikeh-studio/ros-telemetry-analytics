"""Prepared evidence reads and explicit background recording rebuilds."""

from __future__ import annotations

import json
import logging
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
from ros_telemetry_analytics.corpus_index import CorpusIndex, search_corpus
from ros_telemetry_analytics.diff import (
    COMPARISON_VERSION,
    compare_bundles,
    render_comparison_markdown,
)

LOGGER = logging.getLogger(__name__)


def _sanitize_error(exc: Exception, fallback: str) -> str:
    LOGGER.warning("%s: %s: %s", fallback, type(exc).__name__, exc)
    if (
        isinstance(exc, OSError)
        or getattr(exc, "filename", None)
        or getattr(exc, "filename2", None)
    ):
        return fallback
    message = str(exc).strip()
    if not message or "/" in message or "\\" in message or "\n" in message or "\r" in message:
        return fallback
    return message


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
    corpus_index = CorpusIndex()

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
            raise HTTPException(
                409,
                _sanitize_error(
                    exc, "Recording evidence is stale or invalid; prepare this recording again"
                ),
            ) from exc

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

    @lru_cache(maxsize=64)
    def cached_compare(
        baseline_id: str,
        baseline_analysis_id: str,
        baseline_dir: str,
        candidate_id: str,
        candidate_analysis_id: str,
        candidate_dir: str,
        comparison_version: int,
        rate_drop_ratio: float,
        gap_increase_ratio: float,
        min_gap_increase_ms: float,
    ) -> dict[str, Any]:
        del baseline_id, baseline_analysis_id, candidate_id, candidate_analysis_id
        del comparison_version
        b_dir = Path(baseline_dir)
        c_dir = Path(candidate_dir)
        b_meta = json.loads((b_dir / "metadata.json").read_text(encoding="utf-8"))
        c_meta = json.loads((c_dir / "metadata.json").read_text(encoding="utf-8"))
        b_incidents = evidence.incident_document(b_dir, b_meta)
        c_incidents = evidence.incident_document(c_dir, c_meta)
        return compare_bundles(
            b_dir,
            b_meta,
            c_dir,
            c_meta,
            baseline_incidents=b_incidents,
            candidate_incidents=c_incidents,
            rate_drop_ratio_warn=rate_drop_ratio,
            gap_increase_ratio_warn=gap_increase_ratio,
            min_gap_increase_ms=min_gap_increase_ms,
        )

    def _load_for_compare(
        dataset_id: str, analysis_id: str | None = None
    ) -> tuple[Path, dict[str, Any]]:
        specs = evidence.resolve_specs(root, **_dynamic_kwargs())
        spec = specs.get(dataset_id)
        if spec is None:
            raise HTTPException(404, f"Unknown recording dataset: {dataset_id}")
        try:
            return evidence.load_bundle(
                root, output, dataset_id, analysis_id, spec=spec, **_bundle_kwargs()
            )
        except ValueError as exc:
            if analysis_id is not None and "Analysis changed" in str(exc):
                raise HTTPException(
                    409,
                    detail=(
                        "Analysis changed for this recording; "
                        "reload the comparison before exporting."
                    ),
                    headers={"X-Error-Code": "analysis_changed"},
                ) from exc
            raise HTTPException(
                409, f"Recording evidence for {dataset_id} is not prepared or is stale"
            ) from exc
        except (FileNotFoundError, OSError, KeyError) as exc:
            raise HTTPException(
                409, f"Recording evidence for {dataset_id} is not prepared or is stale"
            ) from exc

    def _run_compare(
        baseline: str,
        candidate: str,
        rate_drop_ratio: float,
        gap_increase_ratio: float,
        min_gap_increase_ms: float,
        *,
        baseline_analysis_id: str | None = None,
        candidate_analysis_id: str | None = None,
    ) -> dict[str, Any]:
        if baseline == candidate:
            raise HTTPException(422, "Baseline and candidate must be different recordings")
        # Always enforce registration, allowlist and freshness before consulting the cache.
        b_dir, b_meta = _load_for_compare(baseline, baseline_analysis_id)
        c_dir, c_meta = _load_for_compare(candidate, candidate_analysis_id)
        try:
            result = cached_compare(
                baseline,
                str(b_meta["analysis_id"]),
                str(b_dir),
                candidate,
                str(c_meta["analysis_id"]),
                str(c_dir),
                COMPARISON_VERSION,
                float(rate_drop_ratio),
                float(gap_increase_ratio),
                float(min_gap_increase_ms),
            )
        except (ValueError, FileNotFoundError, OSError, KeyError) as exc:
            raise HTTPException(
                409,
                _sanitize_error(
                    exc,
                    "Comparison could not be computed from the prepared recording bundles",
                ),
            ) from exc
        return evidence.clean(result)

    @routes.get("")
    def collection():
        return evidence.collection(root, output, **_bundle_kwargs())

    # Register literal collection-level routes BEFORE /{dataset_id} so FastAPI
    # never matches "search" or "compare" as a dataset identifier.
    @routes.get("/search")
    def search(
        q: str | None = Query(default=None, max_length=256),
        topic: str | None = Query(default=None, max_length=512),
        event_type: str | None = Query(default=None, max_length=128),
        family: str | None = Query(default=None, max_length=128),
        severity: str | None = Query(default=None, max_length=32),
        domain: str | None = Query(default=None, max_length=64),
        metric: str | None = Query(default=None, max_length=128),
        op: str | None = Query(default=None, max_length=8),
        threshold: float | None = Query(default=None, allow_inf_nan=False),
        limit: int = Query(default=50, ge=1, le=100),
    ):
        snapshot = corpus_index.load_for_workspace(root, output, **_bundle_kwargs())
        try:
            payload = search_corpus(
                snapshot,
                q=q,
                topic=topic,
                event_type=event_type,
                family=family,
                severity=severity,
                domain=domain,
                metric=metric,
                op=op,
                threshold=threshold,
                limit=limit,
            )
        except ValueError as exc:
            raise HTTPException(
                400, _sanitize_error(exc, "Invalid corpus search parameters")
            ) from exc
        return evidence.clean(payload)

    @routes.get("/compare")
    def compare(
        baseline: str = Query(min_length=1, max_length=256),
        candidate: str = Query(min_length=1, max_length=256),
        baseline_analysis_id: str | None = Query(default=None, min_length=32, max_length=32),
        candidate_analysis_id: str | None = Query(default=None, min_length=32, max_length=32),
        rate_drop_ratio: float = Query(default=0.2, ge=0.0, le=1.0, allow_inf_nan=False),
        gap_increase_ratio: float = Query(default=1.5, gt=0.0, le=100.0, allow_inf_nan=False),
        min_gap_increase_ms: float = Query(default=25.0, ge=0.0, le=60000.0, allow_inf_nan=False),
    ):
        return _run_compare(
            baseline,
            candidate,
            rate_drop_ratio,
            gap_increase_ratio,
            min_gap_increase_ms,
            baseline_analysis_id=baseline_analysis_id,
            candidate_analysis_id=candidate_analysis_id,
        )

    @routes.get("/compare/markdown")
    def compare_markdown(
        baseline: str = Query(min_length=1, max_length=256),
        candidate: str = Query(min_length=1, max_length=256),
        baseline_analysis_id: str | None = Query(default=None, min_length=32, max_length=32),
        candidate_analysis_id: str | None = Query(default=None, min_length=32, max_length=32),
        rate_drop_ratio: float = Query(default=0.2, ge=0.0, le=1.0, allow_inf_nan=False),
        gap_increase_ratio: float = Query(default=1.5, gt=0.0, le=100.0, allow_inf_nan=False),
        min_gap_increase_ms: float = Query(default=25.0, ge=0.0, le=60000.0, allow_inf_nan=False),
    ):
        comparison = _run_compare(
            baseline,
            candidate,
            rate_drop_ratio,
            gap_increase_ratio,
            min_gap_increase_ms,
            baseline_analysis_id=baseline_analysis_id,
            candidate_analysis_id=candidate_analysis_id,
        )
        return Response(
            content=render_comparison_markdown(comparison),
            media_type="text/markdown; charset=utf-8",
        )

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

    @routes.get("/{dataset_id}/tf-qos")
    def tf_qos_audit(
        dataset_id: str,
        analysis_id: str | None = Query(default=None, min_length=32, max_length=32),
    ):
        directory, metadata = load(dataset_id, analysis_id)
        try:
            audit = evidence.tf_qos_audit_document(directory, metadata)
        except FileNotFoundError as exc:
            raise HTTPException(404, "TF/QoS audit is not prepared for this recording") from exc
        except (ValueError, OSError, KeyError) as exc:
            raise HTTPException(
                409,
                _sanitize_error(
                    exc, "TF/QoS audit is unavailable or invalid; prepare this recording again"
                ),
            ) from exc
        return evidence.clean(audit)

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
            raise HTTPException(
                400, _sanitize_error(exc, "Invalid interval query parameters")
            ) from exc
        except OSError as exc:
            raise HTTPException(
                409,
                _sanitize_error(
                    exc, "Recording interval data is unavailable; prepare this recording again"
                ),
            ) from exc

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
        except (OSError, KeyError) as exc:
            raise HTTPException(
                409,
                _sanitize_error(
                    exc, "Recording incident evidence is unavailable; prepare this recording again"
                ),
            ) from exc
        except ValueError as exc:
            raise HTTPException(
                400, _sanitize_error(exc, "Invalid incident query or evidence")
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
            raise HTTPException(
                409,
                _sanitize_error(
                    exc, "Recording incident detail is unavailable; prepare this recording again"
                ),
            ) from exc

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
            raise HTTPException(
                409,
                _sanitize_error(
                    exc, "Recording incident detail is unavailable; prepare this recording again"
                ),
            ) from exc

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
            raise HTTPException(
                413, _sanitize_error(exc, "Requested clip exceeds export limits")
            ) from exc
        except FileNotFoundError as exc:
            raise HTTPException(404, "Recording source is missing") from exc
        except (ValueError, OSError) as exc:
            raise HTTPException(
                409,
                _sanitize_error(
                    exc, "Incident clip could not be exported from the recording source"
                ),
            ) from exc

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
