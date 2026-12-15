"""Serialize isolated evidence rebuilds for the local API (macOS/Linux)."""

from __future__ import annotations

import fcntl
import json
import logging
import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from threading import Lock, Thread
from typing import Any

from fastapi import HTTPException

from demo.api.evidence_worker import cleanup_staging
from ros_telemetry_analytics import investigations as evidence

logger = logging.getLogger(__name__)


def _summarize_worker_stderr(stderr_text: str) -> str:
    lines = [line.strip() for line in stderr_text.splitlines() if line.strip()]
    if not lines:
        return ""
    summary = " ".join(lines[-1].split())
    summary = "".join(ch for ch in summary if ch.isprintable())
    return summary[:200]


def _source_path(root: Path, spec: dict[str, Any]) -> Path:
    path = Path(spec["input"])
    return path if path.is_absolute() else root / path


class EvidencePreparation:
    def __init__(
        self,
        root: Path,
        output: Path,
        *,
        upload_dir: Path | None = None,
        local_roots: Sequence[Path] = (),
    ):
        self.root = root
        self.output = output
        self.upload_dir = upload_dir
        self.local_roots = tuple(local_roots)
        self.lock = Lock()
        self.active: str | None = None

    def _specs(self) -> dict[str, dict[str, Any]]:
        if self.upload_dir is None and not self.local_roots:
            return evidence.specs(self.root)
        return evidence.resolve_specs(
            self.root,
            upload_dir=self.upload_dir,
            local_roots=self.local_roots,
        )

    def _job(self, dataset_id: str) -> Path:
        key = evidence.storage_key(dataset_id)
        base = self.output.resolve()
        candidate = self.output / f".preparation-{key}.json"
        if candidate.is_symlink() or not candidate.resolve().is_relative_to(base):
            raise ValueError("Invalid preparation job location")
        return candidate

    def _read(self, dataset_id: str) -> dict:
        try:
            return json.loads(self._job(dataset_id).read_text())
        except FileNotFoundError:
            return {"status": "idle"}

    def _claim(self):
        self.output.mkdir(parents=True, exist_ok=True)
        handle = (self.output / ".preparation.lock").open("a")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            handle.close()
            return None
        return handle

    def status(self, dataset_id: str) -> dict:
        if dataset_id not in self._specs():
            raise HTTPException(404, "Unknown recording")
        with self.lock:
            result = self._read(dataset_id)
            if result["status"] == "running" and self.active != dataset_id:
                handle = self._claim()
                if handle is not None:
                    with handle:
                        # Recheck after acquiring the lock; a worker may just have finished.
                        result = self._read(dataset_id)
                        if result["status"] == "running":
                            result = {
                                "status": "failed",
                                "error": "Rebuild was interrupted. Try again.",
                            }
                            evidence.write_json(self._job(dataset_id), result)
                            cleanup_staging(self.output)
            return result

    def start(self, dataset_id: str) -> dict:
        spec = self._specs().get(dataset_id)
        if spec is None:
            raise HTTPException(404, "Unknown recording")
        if not _source_path(self.root, spec).exists():
            raise HTTPException(409, "Recording source is not installed")
        with self.lock:
            if self.active == dataset_id:
                return self._read(dataset_id)
            handle = self._claim() if self.active is None else None
            if handle is None:
                raise HTTPException(
                    409, "Another recording is rebuilding. Try again when it finishes."
                )
            self.active = dataset_id
            result = {"status": "running", "stage": "Analyzing recording"}
            try:
                evidence.write_json(self._job(dataset_id), result)
                Thread(target=self._run, args=(dataset_id, handle), daemon=True).start()
            except Exception:
                handle.close()
                self.active = None
                evidence.write_json(
                    self._job(dataset_id), {"status": "failed", "error": "Could not start rebuild"}
                )
                raise
            return result

    def _run(self, dataset_id: str, handle) -> None:
        result = {"status": "failed", "error": "Could not rebuild evidence. Try again."}
        try:
            # Match bind-mount ownership on Linux, without changing the API's shared volumes.
            identity = {}
            if os.geteuid() == 0:
                owner = self.output.stat()
                identity = {"user": owner.st_uid, "group": owner.st_gid, "extra_groups": []}
            command = [
                sys.executable,
                "-m",
                "demo.api.evidence_worker",
                "--root",
                str(self.root),
                "--output",
                str(self.output),
                "--dataset",
                dataset_id,
            ]
            if self.upload_dir is not None:
                command.extend(["--upload-dir", str(self.upload_dir)])
            for local_root in self.local_roots:
                command.extend(["--local-root", str(local_root)])
            process = subprocess.run(
                command,
                cwd=Path(__file__).resolve().parents[2],
                capture_output=True,
                text=True,
                # The child keeps the lock if the API dies, preventing overlapping cleanup.
                pass_fds=(handle.fileno(),),
                check=False,
                **identity,
            )
            stderr_text = (getattr(process, "stderr", None) or "").strip()
            stdout_text = (getattr(process, "stdout", None) or "").strip()
            parsed = False
            if stdout_text:
                try:
                    result = json.loads(stdout_text.splitlines()[-1])
                    parsed = True
                except json.JSONDecodeError:
                    logger.error(
                        "Evidence worker emitted non-JSON stdout for %s: %s",
                        dataset_id,
                        stdout_text[-500:],
                    )
            if process.returncode != 0:
                if stderr_text:
                    logger.error("Evidence worker stderr for %s:\n%s", dataset_id, stderr_text)
                if not parsed or result.get("status") != "failed":
                    summary = _summarize_worker_stderr(stderr_text)
                    result = {
                        "status": "failed",
                        "error": (
                            f"Evidence worker exited unexpectedly: {summary}"
                            if summary
                            else "Evidence worker exited unexpectedly. Try again."
                        ),
                    }
        except Exception:
            logger.exception("Evidence worker failed for %s", dataset_id)
        finally:
            try:
                cleanup_staging(self.output)
            except OSError:
                logger.exception("Could not remove interrupted rebuild files")
            with self.lock:
                try:
                    evidence.write_json(self._job(dataset_id), result)
                finally:
                    self.active = None
                    handle.close()
