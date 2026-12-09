import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode

from fastapi import FastAPI

from demo.api import recording_investigation
from demo.api.evidence_preparation import EvidencePreparation
from demo.api.recording_investigation import router
from ros_telemetry_analytics import investigations as evidence


def test_read_only_api_identity_and_interval_errors(tmp_path: Path, monkeypatch):
    app = FastAPI()
    app.include_router(router(tmp_path, tmp_path / "evidence"))
    metadata = {"analysis_id": "a" * 32, "analysis_path": "analysis"}

    def load(root, output, dataset_id, analysis_id=None):
        if dataset_id == "unknown":
            raise KeyError(dataset_id)
        if dataset_id == "missing":
            raise FileNotFoundError()
        if analysis_id and analysis_id != metadata["analysis_id"]:
            raise ValueError("Analysis changed")
        return tmp_path, metadata

    monkeypatch.setattr(evidence, "load_bundle", load)
    monkeypatch.setattr(evidence, "collection", lambda *args: {"datasets": []})
    monkeypatch.setattr(evidence, "public_metadata", lambda *args: dict(metadata))
    monkeypatch.setattr(evidence, "rows", lambda path: [])

    def interval(directory, metadata, start, end, topic, field=None):
        if end <= start:
            raise ValueError("Invalid interval")
        return {"analysis_id": metadata["analysis_id"], "series": []}

    monkeypatch.setattr(evidence, "interval", interval)

    class Client:
        def request(self, method, path, params=None, headers=None):
            async def call():
                messages = []

                async def receive():
                    return {"type": "http.request", "body": b"", "more_body": False}

                async def send(message):
                    messages.append(message)

                await app(
                    {
                        "type": "http",
                        "http_version": "1.1",
                        "method": method,
                        "scheme": "http",
                        "path": path,
                        "raw_path": path.encode(),
                        "query_string": urlencode(params or {}).encode(),
                        "headers": headers or [],
                        "client": ("test", 123),
                        "server": ("test", 80),
                        "root_path": "",
                    },
                    receive,
                    send,
                )
                return SimpleNamespace(
                    status_code=messages[0]["status"],
                    json=lambda: json.loads(b"".join(m.get("body", b"") for m in messages)),
                )

            return asyncio.run(call())

        def get(self, path, params=None):
            return self.request("GET", path, params)

        def post(self, path):
            return self.request("POST", path)

    client = Client()
    assert client.get("/api/investigations").json() == {"datasets": []}
    assert client.get("/api/investigations/test").json() == {**metadata, "continuity_checks": []}
    assert client.get("/api/investigations/unknown").status_code == 404
    assert client.get("/api/investigations/missing").status_code == 404
    path = "/api/investigations/test/interval"
    query = {"analysis_id": "a" * 32, "start_s": 0, "end_s": 1}
    assert client.get(path, params=query).status_code == 200
    assert client.get(path, params={**query, "analysis_id": "b" * 32}).status_code == 409
    assert client.get(path, params={**query, "start_s": 2}).status_code == 400
    assert client.get(path, params={**query, "start_s": -1}).status_code == 422
    assert client.post("/api/investigations/test").status_code == 405

    calls = []
    monkeypatch.setattr(
        EvidencePreparation,
        "start",
        lambda self, dataset_id: calls.append(dataset_id) or {"status": "running"},
    )
    preparation = "/api/investigations/test/preparation"
    assert client.post(preparation).status_code == 403
    assert (
        client.request("POST", preparation, headers=[(b"content-type", b"text/plain")]).status_code
        == 403
    )
    assert calls == []
    assert (
        client.request(
            "POST", preparation, headers=[(b"x-requested-with", b"ROS-Workbench")]
        ).status_code
        == 202
    )
    assert calls == ["test"]


def test_router_forwards_upload_dir_and_dynamic_local_roots(tmp_path: Path, monkeypatch):
    upload_dir = tmp_path / "uploads"
    root_a = tmp_path / "bags_a"
    root_b = tmp_path / "bags_b"
    current_roots = [root_a]

    prep_calls: list[dict] = []

    class FakePreparation:
        def __init__(self, root: Path, output: Path, *, upload_dir=None, local_roots=()):
            self.root = root
            self.output = output
            self.upload_dir = upload_dir
            self.local_roots = local_roots
            self.active = None
            from threading import Lock

            self.lock = Lock()
            prep_calls.append({"init": (root, output, upload_dir, tuple(local_roots))})

        def start(self, dataset_id: str) -> dict:
            prep_calls.append(
                {
                    "start": dataset_id,
                    "upload_dir": self.upload_dir,
                    "local_roots": tuple(self.local_roots),
                }
            )
            return {"status": "running"}

        def status(self, dataset_id: str) -> dict:
            prep_calls.append(
                {
                    "status": dataset_id,
                    "upload_dir": self.upload_dir,
                    "local_roots": tuple(self.local_roots),
                }
            )
            return {"status": "idle"}

    monkeypatch.setattr(recording_investigation, "EvidencePreparation", FakePreparation)

    metadata = {"analysis_id": "a" * 32, "analysis_path": "analysis"}
    load_calls: list[dict] = []
    collection_calls: list[dict] = []

    def fake_load(root, output, dataset_id, analysis_id=None, *, upload_dir=None, local_roots=()):
        load_calls.append(
            {
                "dataset_id": dataset_id,
                "analysis_id": analysis_id,
                "upload_dir": upload_dir,
                "local_roots": tuple(local_roots),
            }
        )
        return tmp_path, metadata

    def fake_collection(root, output, *, upload_dir=None, local_roots=()):
        collection_calls.append({"upload_dir": upload_dir, "local_roots": tuple(local_roots)})
        return {"datasets": []}

    monkeypatch.setattr(evidence, "load_bundle", fake_load)
    monkeypatch.setattr(evidence, "collection", fake_collection)
    monkeypatch.setattr(evidence, "public_metadata", lambda *_args: dict(metadata))
    monkeypatch.setattr(evidence, "rows", lambda _path: [])
    monkeypatch.setattr(
        evidence,
        "interval",
        lambda *_args: {"analysis_id": metadata["analysis_id"], "series": []},
    )
    monkeypatch.setattr(
        evidence,
        "incident_list",
        lambda *_args: {"analysis_id": metadata["analysis_id"], "incidents": []},
    )
    monkeypatch.setattr(
        evidence,
        "incident_detail",
        lambda *_args: {"analysis_id": metadata["analysis_id"], "incident_id": "inc-1"},
    )

    app = FastAPI()
    app.include_router(
        router(
            tmp_path,
            tmp_path / "evidence",
            upload_dir=upload_dir,
            local_roots=lambda: tuple(current_roots),
        )
    )

    def request(method: str, path: str, params=None, headers=None):
        async def call():
            messages = []

            async def receive():
                return {"type": "http.request", "body": b"", "more_body": False}

            async def send(message):
                messages.append(message)

            await app(
                {
                    "type": "http",
                    "http_version": "1.1",
                    "method": method,
                    "scheme": "http",
                    "path": path,
                    "raw_path": path.encode(),
                    "query_string": urlencode(params or {}).encode(),
                    "headers": headers or [],
                    "client": ("test", 123),
                    "server": ("test", 80),
                    "root_path": "",
                },
                receive,
                send,
            )
            return SimpleNamespace(
                status_code=messages[0]["status"],
                json=lambda: json.loads(b"".join(m.get("body", b"") for m in messages)),
            )

        return asyncio.run(call())

    assert request("GET", "/api/investigations").status_code == 200
    assert collection_calls == [{"upload_dir": upload_dir, "local_roots": (root_a,)}]

    assert request("GET", "/api/investigations/upload:mission.mcap").status_code == 200
    assert (
        request(
            "GET",
            "/api/investigations/local:bag__1234/interval",
            params={"analysis_id": "a" * 32, "start_s": 0, "end_s": 1},
        ).status_code
        == 200
    )
    assert (
        request(
            "GET",
            "/api/investigations/local:bag__1234/incidents",
            params={"analysis_id": "a" * 32},
        ).status_code
        == 200
    )
    assert (
        request(
            "GET",
            "/api/investigations/local:bag__1234/incidents/inc-1",
            params={"analysis_id": "a" * 32},
        ).status_code
        == 200
    )
    assert len(load_calls) == 4
    assert all(call["upload_dir"] == upload_dir for call in load_calls)
    assert all(call["local_roots"] == (root_a,) for call in load_calls)

    assert (
        request(
            "POST",
            "/api/investigations/local:bag__1234/preparation",
            headers=[(b"x-requested-with", b"ROS-Workbench")],
        ).status_code
        == 202
    )
    current_roots.append(root_b)
    assert request("GET", "/api/investigations/local:bag__1234/preparation").status_code == 200
    assert prep_calls[0]["init"][2:] == (upload_dir, (root_a,))
    assert prep_calls[1] == {
        "start": "local:bag__1234",
        "upload_dir": upload_dir,
        "local_roots": (root_a,),
    }
    assert prep_calls[2] == {
        "status": "local:bag__1234",
        "upload_dir": upload_dir,
        "local_roots": (root_a, root_b),
    }
