from __future__ import annotations

import asyncio
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import polars as pl
import yaml
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from starlette.datastructures import MutableHeaders
from starlette.middleware.gzip import DEFAULT_EXCLUDED_CONTENT_TYPES
from starlette.routing import get_route_path

from demo.api import localization_investigation, recording_investigation
from demo.api.consumer import ProjectionConsumer
from demo.api.store import ProjectionStore
from demo.common.config import load_streaming_config
from demo.common.datasets import DEFAULT_DATASET_ID, dataset_catalog, safe_upload_name
from ros_telemetry_analytics.discovery import discover_bags
from ros_telemetry_analytics.reader import open_bag

ROOT = Path(os.environ.get("DEMO_ROOT", Path(__file__).resolve().parents[2])).resolve()
CONFIG = load_streaming_config(ROOT / "configs/streaming_demo.yaml")
STORE = ProjectionStore(
    Path(os.environ.get("PROJECTION_DB_PATH", ROOT / "demo-state/projection.db")),
    Path(os.environ.get("DEMO_OUTPUT_ROOT", ROOT / "data/demo-output")),
)
REPLAYER_URL = os.environ.get("REPLAYER_URL", "http://replayer:8001")
FLINK_URL = os.environ.get("FLINK_URL", "http://flink-jobmanager:8081")
LOCALIZATION_EVAL_DIR = Path(
    os.environ.get("LOCALIZATION_EVAL_DIR", ROOT / "data/evaluations/latest")
).resolve()
LOCALIZATION_TRAJECTORY_LIMIT = 600
FIXTURE = ROOT / CONFIG.demo.fixture_path
UPLOAD_DIR = Path(os.environ.get("DATASET_UPLOAD_DIR", ROOT / "data/uploads")).resolve()
MAX_UPLOAD_BYTES = int(os.environ.get("DATASET_UPLOAD_MAX_BYTES", 256 * 1024**2))
if MAX_UPLOAD_BYTES <= 0:
    raise ValueError("DATASET_UPLOAD_MAX_BYTES must be a positive integer")
VALID_WORKBENCH_MODES = frozenset({"offline", "streaming"})
TRUTHY_ENV_VALUES = frozenset({"1", "true", "yes", "on"})


def _content_security_policy(*, analytics: bool = False) -> str:
    tag = " https://www.googletagmanager.com" if analytics else ""
    endpoints = f"{tag} https://*.google-analytics.com" if analytics else ""
    return (
        f"default-src 'self'; img-src 'self' data:{endpoints}; style-src 'self' 'unsafe-inline'; "
        f"script-src 'self'{tag}; connect-src 'self'{endpoints}; font-src 'self' data:; "
        "object-src 'none'; base-uri 'self'; frame-ancestors 'none'"
    )


SECURITY_HEADERS: tuple[tuple[str, str], ...] = (
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "no-referrer"),
    ("Permissions-Policy", "camera=(), microphone=(), geolocation=()"),
    ("Content-Security-Policy", _content_security_policy()),
)
DOCS_PATHS = frozenset({"/docs", "/docs/oauth2-redirect", "/redoc"})
PUBLIC_DEMO_HIDDEN_PATHS = DOCS_PATHS | {"/openapi.json"}
GZIP_MINIMUM_BYTES = 1024
# Level 6 is close to level 9 on JSON at a fraction of the CPU. MCAP clip downloads
# (application/octet-stream) are already compressed, so leave them alone.
GZIP_COMPRESS_LEVEL = 6
GZIP_EXCLUDED_CONTENT_TYPES = (*DEFAULT_EXCLUDED_CONTENT_TYPES, "application/octet-stream")
IMMUTABLE_ASSET_CACHE = "public, max-age=31536000, immutable"
STATIC_FILE_CACHE = "public, max-age=3600"
DOCS_CSP = (
    "default-src 'self'; img-src 'self' data: https://fastapi.tiangolo.com; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "connect-src 'self'; font-src 'self' data: https://cdn.jsdelivr.net; "
    "object-src 'none'; base-uri 'self'; frame-ancestors 'none'"
)


def public_demo_mode() -> bool:
    return os.environ.get("WORKBENCH_PUBLIC_DEMO", "").strip().lower() in TRUTHY_ENV_VALUES


def workbench_mode() -> str:
    if public_demo_mode():
        return "offline"
    mode = os.environ.get("WORKBENCH_MODE", "streaming").strip().lower() or "streaming"
    if mode not in VALID_WORKBENCH_MODES:
        raise ValueError(
            f"Unsupported WORKBENCH_MODE {mode!r}; expected one of: offline, streaming"
        )
    return mode


def local_bag_roots() -> tuple[Path, ...]:
    raw = os.environ.get("LOCAL_BAG_ROOTS", "")
    roots: list[Path] = []
    seen: set[Path] = set()
    for entry in raw.split(os.pathsep):
        cleaned = entry.strip()
        if not cleaned:
            continue
        resolved = Path(cleaned).expanduser().resolve()
        if resolved not in seen:
            seen.add(resolved)
            roots.append(resolved)
    return tuple(roots)


def _investigations_dir() -> Path:
    return Path(os.environ.get("INVESTIGATIONS_DIR", ROOT / "data/investigations")).resolve()


def _static_ui_dir() -> Path | None:
    raw = os.environ.get("WORKBENCH_STATIC_DIR", "").strip()
    if not raw:
        return None
    candidate = Path(raw).expanduser().resolve()
    if candidate.is_dir() and (candidate / "index.html").is_file():
        return candidate
    return None


def _require_streaming_mode() -> None:
    if workbench_mode() == "offline":
        raise HTTPException(
            status_code=409,
            detail="Replay streaming is disabled in offline mode.",
        )


def _evenly_spaced_indices(length: int, count: int) -> list[int]:
    if length <= 0 or count <= 0:
        return []
    if count == 1:
        return [0]
    return [round(index * (length - 1) / (count - 1)) for index in range(count)]


def _bounded_localization_trajectory(
    samples: pl.DataFrame,
    limit: int = LOCALIZATION_TRAJECTORY_LIMIT,
) -> tuple[pl.DataFrame, int]:
    """Downsample a trajectory without dropping failure-state transitions."""

    if samples.height <= limit:
        return samples, 1

    priority_indices = {0, samples.height - 1}
    for column in ("label_failure", "detector_failure"):
        values = samples.get_column(column).to_list()
        for index in range(1, len(values)):
            if values[index] != values[index - 1]:
                priority_indices.update((index - 1, index))

    if len(priority_indices) >= limit:
        priority = sorted(priority_indices)
        selected = {priority[index] for index in _evenly_spaced_indices(len(priority), limit)}
    else:
        selected = set(priority_indices)
        for index in _evenly_spaced_indices(samples.height, limit):
            selected.add(index)
            if len(selected) == limit:
                break
        if len(selected) < limit:
            for index in range(samples.height):
                selected.add(index)
                if len(selected) == limit:
                    break

    indices = sorted(selected)
    stride = max(1, (samples.height + limit - 1) // limit)
    return samples.gather(indices), stride


class EventHub:
    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()

    async def publish(self, event: dict[str, Any]) -> None:
        for queue in tuple(self._subscribers):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            queue.put_nowait(event)

    async def subscribe(self) -> AsyncIterator[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=100)
        self._subscribers.add(queue)
        try:
            while True:
                try:
                    yield await asyncio.wait_for(queue.get(), timeout=15)
                except TimeoutError:
                    yield {"type": "heartbeat"}
        finally:
            self._subscribers.discard(queue)


HUB = EventHub()
VERIFYING_RUNS: set[str] = set()


async def _verify_summary_files(run_id: str) -> None:
    try:
        for _attempt in range(60):
            result = await asyncio.to_thread(STORE.verify_completion, run_id)
            if result["verified"]:
                await HUB.publish({"type": "completed", "run_id": run_id, "completion": result})
                return
            await asyncio.sleep(1)
        await HUB.publish(
            {
                "type": "completion_failed",
                "run_id": run_id,
                "detail": (
                    "Summary files did not satisfy the dataset topic contract within 60 seconds"
                ),
            }
        )
    finally:
        VERIFYING_RUNS.discard(run_id)


def _schedule_summary_verification(run_id: str) -> None:
    if run_id in VERIFYING_RUNS:
        return
    VERIFYING_RUNS.add(run_id)
    asyncio.create_task(
        _verify_summary_files(run_id),
        name=f"verify-summary-{run_id}",
    )


async def _resume_pending_summary_verification() -> None:
    current = await asyncio.to_thread(STORE.snapshot)
    run = current.get("run") or {}
    if (
        current.get("run_id")
        and run.get("payload", {}).get("status") == "summary_ready"
        and not current.get("completion", {}).get("verified", False)
    ):
        _schedule_summary_verification(str(current["run_id"]))


async def _on_projected(event: dict[str, Any]) -> None:
    await HUB.publish(event)
    payload = event.get("payload", {})
    if (
        event.get("stream_kind") == "metric"
        and payload.get("metric_type") == "run_status"
        and payload.get("payload", {}).get("status") == "summary_ready"
    ):
        run_id = str(payload["run_id"])
        _schedule_summary_verification(run_id)


CONSUMER = ProjectionConsumer(
    bootstrap_servers=os.environ.get("KAFKA_BOOTSTRAP_SERVERS", CONFIG.kafka.bootstrap_servers),
    store=STORE,
    on_projected=_on_projected,
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    if not public_demo_mode():
        UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    if workbench_mode() == "offline":
        yield
        return
    await CONSUMER.start()
    await _resume_pending_summary_verification()
    yield
    await CONSUMER.stop()


def _cors_config() -> dict[str, Any]:
    explicit = os.environ.get("WEB_ORIGIN")
    if explicit:
        return {"allow_origins": [explicit]}
    if public_demo_mode():
        return {"allow_origins": []}
    if workbench_mode() == "offline":
        return {
            "allow_origins": ["http://localhost:3000", "http://127.0.0.1:3000"],
            "allow_origin_regex": r"^http://(localhost|127\.0\.0\.1)(:\d+)?$",
        }
    return {"allow_origins": ["http://localhost:3000", "http://127.0.0.1:3000"]}


class SecurityHeadersMiddleware:
    def __init__(self, asgi_app: Any) -> None:
        self.app = asgi_app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        # Match the way the router sees the path: without any root_path prefix,
        # and with a trailing slash ignored.
        path = get_route_path(scope).rstrip("/") or "/"
        if path in PUBLIC_DEMO_HIDDEN_PATHS and public_demo_mode():
            # Interactive API docs load third-party scripts; keep them off the hosted demo.
            response = JSONResponse({"detail": "Not Found"}, status_code=404)
            await response(scope, receive, self._send_with_headers(send, None))
            return
        csp_override = DOCS_CSP if path in DOCS_PATHS else None

        await self.app(scope, receive, self._send_with_headers(send, csp_override))

    @staticmethod
    def _send_with_headers(send: Any, csp_override: str | None) -> Any:
        async def send_with_headers(message: dict[str, Any]) -> None:
            if message.get("type") == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS:
                    if name == "Content-Security-Policy" and csp_override is not None:
                        headers.setdefault(name, csp_override)
                    else:
                        headers.setdefault(name, value)
            await send(message)

        return send_with_headers


app = FastAPI(title="ROS Workbench API", lifespan=lifespan)
# Server-sent events, fonts and images stay uncompressed (Starlette's defaults).
app.add_middleware(
    GZipMiddleware,
    minimum_size=GZIP_MINIMUM_BYTES,
    compresslevel=GZIP_COMPRESS_LEVEL,
    exclude_content_types=GZIP_EXCLUDED_CONTENT_TYPES,
)
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(
    CORSMiddleware,
    **_cors_config(),
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
    expose_headers=[
        "Content-Disposition",
        "X-Clip-Start-Ns",
        "X-Clip-End-Ns",
        "X-Clip-Message-Count",
    ],
)


app.include_router(
    recording_investigation.router(
        ROOT,
        _investigations_dir(),
        upload_dir=lambda: None if public_demo_mode() else UPLOAD_DIR,
        local_roots=lambda: () if public_demo_mode() else local_bag_roots(),
        read_only=public_demo_mode,
        allow_frozen_bundle=public_demo_mode,
    )
)


class StartRequest(BaseModel):
    rate: int = Field(default=1)
    scenario: str | None = None
    dataset_id: str = Field(default=DEFAULT_DATASET_ID, min_length=1, max_length=255)
    run_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$",
    )


async def _replayer_post(path: str, query: dict[str, str | int] | None = None) -> dict[str, Any]:
    suffix = f"?{urllib.parse.urlencode(query)}" if query else ""

    def call() -> dict[str, Any]:
        request = urllib.request.Request(f"{REPLAYER_URL}{path}{suffix}", method="POST")
        try:
            timeout = 120 if path == "/start" else 10
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8")
            raise HTTPException(status_code=exc.code, detail=detail) from exc
        except urllib.error.URLError as exc:
            raise HTTPException(status_code=503, detail="Replay service is unavailable") from exc

    return await asyncio.to_thread(call)


@app.get("/healthz")
@app.get("/api/health")
async def health() -> JSONResponse:
    mode = workbench_mode()
    public_demo = public_demo_mode()
    if mode == "offline":
        return JSONResponse(
            status_code=200,
            content={
                "status": "ready",
                "mode": "offline",
                "read_only": public_demo,
                "public_demo": public_demo,
                "services": {"projection_api": "ready"},
                "source": "offline_recordings",
            },
        )

    def probe(url: str) -> bool:
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                return 200 <= response.status < 300
        except (urllib.error.URLError, TimeoutError):
            return False

    def flink_job_probe() -> bool:
        try:
            with urllib.request.urlopen(f"{FLINK_URL}/jobs/overview", timeout=2) as response:
                payload = json.loads(response.read().decode("utf-8"))
            return any(job.get("state") == "RUNNING" for job in payload.get("jobs", []))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            return False

    replayer_ready, flink_ready, flink_job_ready = await asyncio.gather(
        asyncio.to_thread(probe, f"{REPLAYER_URL}/healthz"),
        asyncio.to_thread(probe, f"{FLINK_URL}/overview"),
        asyncio.to_thread(flink_job_probe),
    )
    services = {
        "kafka": "ready" if CONSUMER.healthy else "unknown",
        "flink": "ready" if flink_ready else "unknown",
        "flink_job": "ready" if flink_job_ready else "unknown",
        "projection_api": "ready",
        "replayer": "ready" if replayer_ready else "unknown",
    }
    ready = all(value == "ready" for value in services.values())
    return JSONResponse(
        status_code=200 if ready else 503,
        content={
            "status": "ready" if ready else "starting",
            "mode": "streaming",
            "read_only": public_demo,
            "public_demo": public_demo,
            "services": services,
            "source": "recorded_replay",
        },
    )


@app.get("/api/runs/current/snapshot")
async def snapshot(run_id: str | None = Query(default=None)) -> dict[str, Any]:
    if public_demo_mode() or (workbench_mode() == "offline" and not STORE.database_path.exists()):
        return STORE.empty_snapshot()
    return await asyncio.to_thread(STORE.snapshot, run_id)


@app.get("/api/runs/current")
async def current_run() -> dict[str, Any]:
    if public_demo_mode() or (workbench_mode() == "offline" and not STORE.database_path.exists()):
        current = STORE.empty_snapshot()
    else:
        current = await asyncio.to_thread(STORE.snapshot)
    return {
        "run_id": current["run_id"],
        "run": current["run"],
        "source": current["source"],
        "completion": current["completion"],
    }


def _resolve_investigation_specs(
    root: Path,
    *,
    upload_dir: Path | None = None,
    local_roots: Sequence[Path] = (),
) -> dict[str, dict[str, Any]]:
    resolver = getattr(recording_investigation.evidence, "resolve_specs", None)
    if resolver is not None:
        return resolver(root, upload_dir=upload_dir, local_roots=tuple(local_roots))
    if (root / "configs/investigations.yaml").is_file():
        return recording_investigation.evidence.specs(root)
    return {}


def _prepared_catalog(
    root: Path,
    output: Path,
    *,
    upload_dir: Path | None = None,
    local_roots: Sequence[Path] = (),
    allow_frozen_bundle: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    specs = _resolve_investigation_specs(root, upload_dir=upload_dir, local_roots=local_roots)
    records: list[dict[str, Any]] = []
    for dataset_id, spec in specs.items():
        row: dict[str, Any] = {
            "dataset_id": dataset_id,
            "name": spec.get("name", dataset_id),
            "role": spec.get("role"),
            "purpose": spec.get("purpose"),
            "source_url": spec.get("source"),
            "license": spec.get("license"),
            "reference_topics": spec.get("reference_topics", []),
            "_bundle_loaded": True,
        }
        try:
            load_kwargs: dict[str, Any] = {
                "upload_dir": upload_dir,
                "local_roots": tuple(local_roots),
                "spec": spec,
            }
            if allow_frozen_bundle:
                load_kwargs["allow_frozen_bundle"] = True
            _, metadata = recording_investigation.evidence.load_bundle(
                root,
                output,
                dataset_id,
                **load_kwargs,
            )
            for key in (
                "status",
                "analysis_id",
                "duration_s",
                "integrity",
                "preview_count",
                "coverage",
                "created_at",
                "interpretation",
            ):
                if key in metadata:
                    row[key] = metadata[key]
        except FileNotFoundError:
            input_value = spec.get("input")
            source_path = None
            if input_value:
                candidate = Path(input_value)
                source_path = candidate if candidate.is_absolute() else root / candidate
            row["status"] = (
                "not_analyzed"
                if (source_path is not None and source_path.exists())
                else "not_installed"
            )
        except (OSError, ValueError, KeyError):
            row["status"] = "stale"
        records.append(row)
    return records, specs


def _is_synthetic_streaming_fixture(dataset: Any) -> bool:
    return (
        dataset.dataset_id == DEFAULT_DATASET_ID
        or dataset.role == "controlled_demo"
        or dataset.source == "built_in"
    )


def _recordings_capability(dataset: Any, item: dict[str, Any]) -> str:
    status = item.get("status")
    if status is not None:
        return str(status)
    if _is_synthetic_streaming_fixture(dataset):
        return "unsupported"
    if dataset.dataset_id.startswith(("upload:", "local:")) or dataset.source in {
        "user_upload",
        "local_filesystem",
    }:
        if dataset.selectable:
            return "not_analyzed"
        return "not_installed" if dataset.status == "not_installed" else "unsupported"
    if dataset.status == "not_installed":
        return "not_installed"
    return "unsupported"


def _select_default_dataset_id(rows: Sequence[dict[str, Any]], *, mode: str) -> str:
    preferred = os.environ.get("WORKBENCH_DEFAULT_DATASET", "").strip()
    if preferred:
        preferred_match = next(
            (
                row["dataset_id"]
                for row in rows
                if row.get("dataset_id") == preferred
                and row.get("catalog_visible") is not False
                and (
                    (row.get("capabilities") or {}).get("recordings") in {"ready", "limited"}
                    or (row.get("capabilities") or {}).get("localization") == "ready"
                )
            ),
            None,
        )
        if preferred_match is not None:
            return str(preferred_match)
    if mode == "offline":
        visible = [row for row in rows if row.get("catalog_visible") is not False]
        for capability_status in ("ready", "limited", "not_analyzed", "stale"):
            match = next(
                (
                    row["dataset_id"]
                    for row in visible
                    if (row.get("capabilities") or {}).get("recordings") == capability_status
                ),
                None,
            )
            if match is not None:
                return str(match)
        localization_match = next(
            (
                row["dataset_id"]
                for row in visible
                if str(row.get("dataset_id", "")).startswith("localization:")
                and (row.get("capabilities") or {}).get("localization") == "ready"
            ),
            None,
        )
        if localization_match is not None:
            return str(localization_match)
        return DEFAULT_DATASET_ID
    return str(
        next(
            (
                row["dataset_id"]
                for row in rows
                if row.get("selectable")
                and (row.get("capabilities") or {}).get("recordings") == "ready"
            ),
            DEFAULT_DATASET_ID,
        )
    )


@app.get("/api/datasets")
async def datasets() -> dict[str, Any]:
    mode = workbench_mode()
    public_demo = public_demo_mode()
    roots = () if public_demo else local_bag_roots()
    effective_upload_dir = None if public_demo else UPLOAD_DIR
    catalog = await asyncio.to_thread(
        dataset_catalog,
        root=ROOT,
        fixture_path=FIXTURE,
        upload_dir=(
            effective_upload_dir
            if effective_upload_dir is not None
            else ROOT / ".public-demo-uploads-disabled"
        ),
        local_roots=roots,
    )
    if public_demo:
        catalog = [
            item for item in catalog if item.source not in {"user_upload", "local_filesystem"}
        ]
    output = _investigations_dir()
    prepared, specs = await asyncio.to_thread(
        _prepared_catalog,
        ROOT,
        output,
        upload_dir=effective_upload_dir,
        local_roots=roots,
        allow_frozen_bundle=public_demo,
    )
    rows = await asyncio.to_thread(
        workbench_catalog,
        catalog,
        prepared,
        specs=specs,
        upload_dir=effective_upload_dir,
        local_roots=roots,
        allow_frozen_bundle=public_demo,
    )
    return {
        "default_dataset_id": _select_default_dataset_id(rows, mode=mode),
        "datasets": rows,
    }


def workbench_catalog(
    catalog,
    prepared,
    *,
    specs: dict[str, dict[str, Any]] | None = None,
    upload_dir: Path | None = None,
    local_roots: Sequence[Path] = (),
    allow_frozen_bundle: bool | None = None,
):
    """Join inspectable sources without conflating replay admission with evidence readiness."""
    evidence = {row["dataset_id"]: row for row in prepared}
    resolved_specs = (
        specs
        if specs is not None
        else _resolve_investigation_specs(ROOT, upload_dir=upload_dir, local_roots=local_roots)
    )
    output = _investigations_dir()
    public_demo = public_demo_mode()
    frozen_allowed = public_demo if allow_frozen_bundle is None else allow_frozen_bundle
    offline = workbench_mode() == "offline"
    result = []
    for dataset in catalog:
        if public_demo and dataset.source in {"user_upload", "local_filesystem"}:
            continue
        row = dataset.public_dict()
        if offline and _is_synthetic_streaming_fixture(dataset):
            row["catalog_visible"] = False
        item = dict(evidence.get(dataset.dataset_id, {}))
        bundle_loaded = bool(item.pop("_bundle_loaded", False))
        spec = resolved_specs.get(dataset.dataset_id, {})
        item.setdefault("source_url", spec.get("source"))
        item.setdefault("license", spec.get("license"))
        item.setdefault("reference_topics", spec.get("reference_topics", []))
        if (
            item.get("status") in {"ready", "limited"}
            and not bundle_loaded
            and "coverage" not in item
        ):
            try:
                load_kwargs: dict[str, Any] = {}
                if upload_dir is not None:
                    load_kwargs["upload_dir"] = upload_dir
                if local_roots:
                    load_kwargs["local_roots"] = tuple(local_roots)
                if frozen_allowed:
                    load_kwargs["allow_frozen_bundle"] = True
                if dataset.dataset_id in resolved_specs:
                    load_kwargs["spec"] = resolved_specs[dataset.dataset_id]
                _, metadata = recording_investigation.evidence.load_bundle(
                    ROOT, output, dataset.dataset_id, **load_kwargs
                )
                item.update(
                    {key: metadata.get(key) for key in ("coverage", "created_at", "interpretation")}
                )
            except (OSError, ValueError, KeyError):
                item["status"] = "stale"
        row.update(
            {
                key: item[key]
                for key in (
                    "purpose",
                    "source_url",
                    "license",
                    "reference_topics",
                    "coverage",
                    "created_at",
                    "integrity",
                    "interpretation",
                )
                if key in item
            }
        )
        if item.get("duration_s") is not None:
            row["mission_duration_ms"] = item["duration_s"] * 1000
        is_local = dataset.source == "local_filesystem" or dataset.dataset_id.startswith("local:")
        if is_local:
            row["selectable"] = False
        row["capabilities"] = {
            "health": (
                "unsupported" if is_local else ("ready" if dataset.selectable else dataset.status)
            ),
            "recordings": _recordings_capability(dataset, item),
            "localization": "unsupported",
        }
        if public_demo:
            if item.get("status") in {"ready", "limited"}:
                row["status"] = item["status"]
            if _is_synthetic_streaming_fixture(dataset):
                row["catalog_visible"] = False
            elif (
                row["capabilities"]["recordings"] in {"ready", "limited"}
                or row["capabilities"]["localization"] == "ready"
            ):
                row["catalog_visible"] = True
            else:
                row["catalog_visible"] = False
        result.append(row)
    meta = localization_investigation.metadata(LOCALIZATION_EVAL_DIR)
    if meta.get("status") == "available":
        evaluation_id = meta["evaluation_id"]
        is_tuhh = meta.get("dataset") == "tuhh_robot_localization_failure_prediction_v1"
        try:
            manifest = (
                yaml.safe_load((ROOT / "configs/public_test_datasets.yaml").read_text()) or {}
            )
            origin = (
                manifest.get("datasets", {}).get("tuhh_robot_localization_failure_prediction", {})
                if is_tuhh
                else {}
            )
        except (OSError, yaml.YAMLError):
            origin = {}
        result.append(
            {
                "dataset_id": f"localization:{evaluation_id}",
                "evaluation_id": evaluation_id,
                "name": "TUHH · Saved localization evaluation"
                if is_tuhh
                else "Saved localization evaluation",
                "description": (
                    "Prepared localization estimates, reference evidence and labels "
                    "for detector review. Ground truth is scoring-only."
                ),
                "purpose": "Inspect detected failures, missed failures and false alarms",
                "role": "simulation_evaluation" if is_tuhh else "evaluation_bundle",
                "source_url": origin.get("source_page"),
                "license": origin.get("license"),
                "interpretation": (
                    "Only the listed prepared runs are loaded. Ground truth and "
                    "published labels are evaluation-only; observations do not establish "
                    "physical cause."
                ),
                "source": "saved_evaluation",
                "status": "ready",
                "selectable": False,
                "catalog_visible": True,
                "file_format": "parquet",
                "mission_duration_ms": meta.get("duration_ms"),
                "runs": meta.get("runs", []),
                "recordings": meta.get("recordings", []),
                "capabilities": {
                    "health": "unsupported",
                    "recordings": "unsupported",
                    "localization": "ready",
                },
            }
        )
    return result


@app.post("/api/datasets/upload", status_code=201)
async def upload_dataset(
    request: Request,
    filename: str = Query(min_length=1, max_length=255),
) -> dict[str, Any]:
    if public_demo_mode():
        raise HTTPException(
            status_code=403,
            detail="Uploads are disabled in public demo mode.",
        )
    try:
        safe_name = safe_upload_name(filename)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            if not content_length.isascii() or not content_length.isdecimal():
                raise ValueError("Content-Length must contain only decimal digits")
            declared_size = int(content_length)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid Content-Length") from exc
        if declared_size > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="Recording exceeds the upload size limit")

    destination = UPLOAD_DIR / safe_name
    stem, suffix = destination.stem, destination.suffix
    counter = 2
    while destination.exists():
        destination = UPLOAD_DIR / f"{stem}-{counter}{suffix}"
        counter += 1
    temporary = UPLOAD_DIR / f".upload-{uuid.uuid4().hex}-{destination.name}"
    size = 0
    try:
        with temporary.open("xb") as output:
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail="Recording exceeds the upload size limit",
                    )
                output.write(chunk)
        if size == 0:
            raise HTTPException(status_code=422, detail="Uploaded recording is empty")

        def validate() -> None:
            sources = discover_bags([temporary])
            if len(sources) != 1:
                raise ValueError("Upload must contain one ROS recording")
            with open_bag(sources[0]) as reader:
                if next(iter(reader.messages()), None) is None:
                    raise ValueError("Uploaded recording contains no messages")

        await asyncio.to_thread(validate)
        temporary.replace(destination)
    except HTTPException:
        raise
    except Exception as exc:
        detail = f"Recording could not be opened: {exc}"
        raise HTTPException(status_code=422, detail=detail) from exc
    finally:
        temporary.unlink(missing_ok=True)

    catalog = await asyncio.to_thread(
        dataset_catalog,
        root=ROOT,
        fixture_path=FIXTURE,
        upload_dir=UPLOAD_DIR,
        local_roots=local_bag_roots(),
    )
    resolved_destination = destination.resolve()
    dataset = next(
        (
            item
            for item in catalog
            if item.path == destination
            or (item.path is not None and item.path.resolve() == resolved_destination)
        ),
        None,
    )
    if dataset is None:
        raise HTTPException(
            status_code=500,
            detail="Uploaded recording could not be indexed in the catalog",
        )
    payload = dataset.public_dict()
    payload["capabilities"] = {
        "health": "ready" if dataset.selectable else dataset.status,
        "recordings": "not_analyzed" if dataset.selectable else "unsupported",
        "localization": "unsupported",
    }
    return payload


@app.get("/api/localization/evaluation")
async def localization_evaluation(dataset_id: str | None = None) -> dict[str, Any]:
    """Return a bounded view of the latest offline localization evaluation."""

    def load() -> dict[str, Any]:
        identity = (
            localization_investigation.metadata(LOCALIZATION_EVAL_DIR) if dataset_id else None
        )
        if dataset_id and (
            identity.get("status") != "available"
            or dataset_id != f"localization:{identity.get('evaluation_id')}"
        ):
            raise HTTPException(
                409, "No matching localization evaluation. Refresh the dataset catalog."
            )
        summary_path = LOCALIZATION_EVAL_DIR / "localization_eval.json"
        samples_path = LOCALIZATION_EVAL_DIR / "localization_samples.parquet"
        matches_path = LOCALIZATION_EVAL_DIR / "localization_event_matches.parquet"
        missing = [
            path.name for path in (summary_path, samples_path, matches_path) if not path.is_file()
        ]
        if missing:
            return {
                "status": "unavailable",
                "detail": "Run ros-telemetry evaluate-localization to publish an evaluation.",
                "missing_artifacts": missing,
            }
        try:
            summary = json.loads(summary_path.read_text(encoding="utf-8"))
            samples = pl.read_parquet(
                samples_path,
                columns=[
                    "timestamp_ns",
                    "segment_id",
                    "ground_truth_x",
                    "ground_truth_y",
                    "estimated_x",
                    "estimated_y",
                    "position_error_m",
                    "label_failure",
                    "detector_failure",
                ],
            )
            trajectory, stride = _bounded_localization_trajectory(samples)
            minimum_timestamp = int(samples.get_column("timestamp_ns").min())
            trajectory = trajectory.with_columns(
                ((pl.col("timestamp_ns") - minimum_timestamp) / 1_000_000).alias("elapsed_ms")
            )
            matches = pl.read_parquet(matches_path).head(100)
        except (OSError, ValueError, json.JSONDecodeError, pl.exceptions.PolarsError) as exc:
            return {"status": "error", "detail": f"Localization evaluation is unreadable: {exc}"}
        if dataset_id and localization_investigation.metadata(LOCALIZATION_EVAL_DIR).get(
            "evaluation_id"
        ) != identity.get("evaluation_id"):
            raise HTTPException(
                409, "Evaluation changed while loading. Refresh the dataset catalog."
            )
        summary["input_files"] = [Path(path).name for path in summary.get("input_files", [])]
        return {
            "status": "available",
            "summary": summary,
            "trajectory": trajectory.to_dicts(),
            "event_matches": matches.to_dicts(),
            "dataset_id": dataset_id,
            "investigation": identity or localization_investigation.metadata(LOCALIZATION_EVAL_DIR),
            "trajectory_stride": stride,
            "trajectory_sample_count": trajectory.height,
            "evaluation_start_timestamp_ns": minimum_timestamp,
        }

    return await asyncio.to_thread(load)


@app.get("/api/localization/interval")
async def localization_interval(case_id: str, evaluation_id: str) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(
            localization_investigation.interval, LOCALIZATION_EVAL_DIR, case_id, evaluation_id
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=422, detail=f"Invalid evaluation evidence: {exc}") from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (OSError, ValueError, pl.exceptions.PolarsError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/events")
@app.get("/api/runs/current/events")
async def events(request: Request) -> StreamingResponse:
    _require_streaming_mode()

    async def stream() -> AsyncIterator[str]:
        initial = await asyncio.to_thread(STORE.snapshot)
        yield f"event: snapshot\ndata: {json.dumps(initial, separators=(',', ':'))}\n\n"
        async for event in HUB.subscribe():
            if await request.is_disconnected():
                return
            event_type = str(event.get("stream_kind", event.get("type", "update")))
            yield f"event: {event_type}\ndata: {json.dumps(event, separators=(',', ':'))}\n\n"

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/replay/start")
async def start_run(request: StartRequest) -> dict[str, Any]:
    _require_streaming_mode()
    if request.rate not in CONFIG.demo.supported_rates:
        raise HTTPException(status_code=422, detail="Replay rate must be 1 or 5")
    if request.scenario and request.rate != 1:
        raise HTTPException(status_code=422, detail="Fault injection is available only at 1x")
    query: dict[str, str | int] = {
        "rate": request.rate,
        "dataset_id": request.dataset_id,
    }
    if request.scenario:
        query["scenario"] = request.scenario
    if request.run_id:
        query["run_id"] = request.run_id
    return await _replayer_post("/start", query)


@app.post("/api/replay/pause")
async def pause_run() -> dict[str, Any]:
    _require_streaming_mode()
    return await _replayer_post("/pause")


@app.post("/api/replay/resume")
async def resume_run() -> dict[str, Any]:
    _require_streaming_mode()
    return await _replayer_post("/resume")


@app.post("/api/replay/restart")
async def restart_run() -> dict[str, Any]:
    _require_streaming_mode()
    return await _replayer_post("/restart")


@app.post("/api/scenarios/camera-dropout")
async def camera_dropout() -> dict[str, Any]:
    _require_streaming_mode()
    return await _replayer_post("/scenarios/camera-dropout")


@app.get("/api/flink/summary")
async def flink_summary() -> dict[str, Any]:
    def unknown_summary() -> dict[str, Any]:
        return {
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
        }

    if workbench_mode() == "offline":
        return {**unknown_summary(), "projection_lag": None}

    def fetch() -> dict[str, Any]:
        def get_json(path: str) -> dict[str, Any] | list[dict[str, Any]]:
            with urllib.request.urlopen(f"{FLINK_URL}{path}", timeout=3) as response:
                return json.loads(response.read().decode("utf-8"))

        try:
            overview = get_json("/jobs/overview")
            assert isinstance(overview, dict)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            return unknown_summary()
        jobs = overview.get("jobs", [])
        job = jobs[0] if jobs else None
        if job is None:
            return unknown_summary()
        job_id = str(job["jid"])
        checkpoint_summary = None
        records_in = None
        records_out = None
        watermark = None
        source_lag = None
        events_processed = None
        accepted_late_events = None
        duplicate_events = None
        too_late_events = None
        restart_count = None

        def parse_metric_int(item: Any, aggregate: str) -> int | None:
            if not isinstance(item, dict):
                return None
            value = item.get("value", item.get(aggregate))
            if value is None:
                return None
            try:
                return int(float(value))
            except (TypeError, ValueError, OverflowError):
                return None

        def aggregated_metric(values: Any, aggregate: str) -> int | None:
            if not isinstance(values, list) or not values:
                return None
            return parse_metric_int(values[0], aggregate)

        def vertex_metrics(
            vertex_id: str,
            requests: Sequence[tuple[str, str]],
        ) -> dict[str, int | None]:
            results: dict[str, int | None] = {suffix: None for suffix, _ in requests}
            available = get_json(f"/jobs/{job_id}/vertices/{vertex_id}/subtasks/metrics")
            if not isinstance(available, list):
                return results
            available_ids = [
                str(item["id"])
                for item in available
                if isinstance(item, dict) and item.get("id") is not None
            ]
            grouped: dict[str, list[tuple[str, str]]] = {}
            for suffix, aggregate in requests:
                metric_id = next(
                    (candidate for candidate in available_ids if candidate.endswith(suffix)),
                    None,
                )
                if metric_id is not None:
                    grouped.setdefault(aggregate, []).append((suffix, metric_id))
            for aggregate, pairs in grouped.items():
                unique_ids = list(dict.fromkeys(metric_id for _, metric_id in pairs))
                encoded = ",".join(urllib.parse.quote(metric_id) for metric_id in unique_ids)
                values = get_json(
                    f"/jobs/{job_id}/vertices/{vertex_id}/subtasks/metrics"
                    f"?get={encoded}&agg={aggregate}"
                )
                if not isinstance(values, list):
                    continue
                by_id = {
                    str(item["id"]): parse_metric_int(item, aggregate)
                    for item in values
                    if isinstance(item, dict) and item.get("id") is not None
                }
                if (
                    not by_id
                    and len(unique_ids) == 1
                    and len(values) == 1
                    and isinstance(values[0], dict)
                ):
                    by_id[unique_ids[0]] = parse_metric_int(values[0], aggregate)
                for suffix, metric_id in pairs:
                    results[suffix] = by_id.get(metric_id)
            return results

        def job_metric_value(suffix: str, aggregate: str) -> int | None:
            available = get_json(f"/jobs/{job_id}/metrics")
            if not isinstance(available, list):
                return None
            metric_id = next(
                (str(item["id"]) for item in available if str(item.get("id", "")).endswith(suffix)),
                None,
            )
            if metric_id is None:
                return None
            values = get_json(
                f"/jobs/{job_id}/metrics?get={urllib.parse.quote(metric_id)}&agg={aggregate}"
            )
            return aggregated_metric(values, aggregate)

        try:
            checkpoints = get_json(f"/jobs/{job_id}/checkpoints")
            assert isinstance(checkpoints, dict)
            completed = checkpoints.get("latest", {}).get("completed")
            checkpoint_summary = (
                {
                    "id": completed.get("id"),
                    "status": completed.get("status", "COMPLETED"),
                    "completed_at_ms": completed.get("latest_ack_timestamp"),
                    "age_ms": max(
                        0,
                        int(time.time() * 1_000) - int(completed.get("latest_ack_timestamp", 0)),
                    ),
                    "duration_ms": completed.get("end_to_end_duration"),
                }
                if completed
                else None
            )
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            pass
        try:
            detail = get_json(f"/jobs/{job_id}")
            assert isinstance(detail, dict)
            vertices = detail.get("vertices", [])
            records_in = sum(
                int(vertex.get("metrics", {}).get("read-records", 0)) for vertex in vertices
            )
            records_out = sum(
                int(vertex.get("metrics", {}).get("write-records", 0)) for vertex in vertices
            )
            topic_vertex = next(
                (
                    vertex
                    for vertex in vertices
                    if "stateful-topic-health" in vertex.get("name", "")
                ),
                None,
            )
            if topic_vertex:
                topic_values = vertex_metrics(
                    topic_vertex["id"],
                    (
                        ("currentInputWatermark", "min"),
                        ("robot_telemetry.events_processed", "sum"),
                        ("robot_telemetry.accepted_late_events", "sum"),
                        ("robot_telemetry.duplicate_events", "sum"),
                        ("robot_telemetry.too_late_events", "sum"),
                    ),
                )
                watermark = topic_values["currentInputWatermark"]
                events_processed = topic_values["robot_telemetry.events_processed"]
                accepted_late_events = topic_values["robot_telemetry.accepted_late_events"]
                duplicate_events = topic_values["robot_telemetry.duplicate_events"]
                too_late_events = topic_values["robot_telemetry.too_late_events"]
            source_vertex = next(
                (
                    vertex
                    for vertex in vertices
                    if "telemetry-kafka-source" in vertex.get("name", "")
                ),
                None,
            )
            if source_vertex:
                source_lag = vertex_metrics(
                    source_vertex["id"],
                    (("records-lag-max", "max"),),
                )["records-lag-max"]
            restart_count = job_metric_value("numRestarts", "max")
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, ValueError):
            pass
        return {
            "status": "available",
            "job": job,
            "consumer_lag": source_lag,
            "watermark_ms": watermark,
            "checkpoints": checkpoint_summary,
            "restarts": restart_count,
            "records_in": records_in,
            "records_out": records_out,
            "events_processed": events_processed,
            "accepted_late_events": accepted_late_events,
            "duplicate_events": duplicate_events,
            "too_late_events": too_late_events,
        }

    result = await asyncio.to_thread(fetch)
    result["projection_lag"] = CONSUMER.projection_lag()
    return result


def mount_static_ui(target_app: FastAPI, static_dir: Path | None = None) -> bool:
    """Serve a built frontend bundle and SPA fallback without shadowing API routes."""
    directory = (
        static_dir.resolve()
        if static_dir is not None and static_dir.is_dir() and (static_dir / "index.html").is_file()
        else _static_ui_dir()
    )
    if directory is None:
        return False
    index_file = directory / "index.html"

    @target_app.get("/{full_path:path}", include_in_schema=False)
    async def serve_spa(full_path: str, request: Request) -> FileResponse:
        if full_path == "api" or full_path.startswith("api/") or full_path == "healthz":
            raise HTTPException(status_code=404, detail="Not Found")
        if full_path:
            candidate = (directory / full_path).resolve()
            if (
                candidate.is_relative_to(directory)
                and candidate.is_file()
                and candidate != index_file
            ):
                # Vite fingerprints everything under assets/, so those never change in place.
                fingerprinted = candidate.is_relative_to(directory / "assets")
                cache = IMMUTABLE_ASSET_CACHE if fingerprinted else STATIC_FILE_CACHE
                return FileResponse(candidate, headers={"Cache-Control": cache})
        # The SPA shell names the current asset hashes, so always revalidate it.
        headers = {"Cache-Control": "no-cache"}
        if public_demo_mode() and request.url.hostname == "ros.mikeyh.com":
            headers["Content-Security-Policy"] = _content_security_policy(analytics=True)
        return FileResponse(index_file, headers=headers)

    return True


mount_static_ui(app)
