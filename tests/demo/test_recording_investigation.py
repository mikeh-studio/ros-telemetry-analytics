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

                received = False
                disconnected = asyncio.Event()

                async def receive():
                    nonlocal received
                    if not received:
                        received = True
                        return {"type": "http.request", "body": b"", "more_body": False}
                    await disconnected.wait()
                    return {"type": "http.disconnect"}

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
    assert client.get("/api/investigations/test").json() == {
        **metadata,
        "continuity_checks": [],
        "clip_export_available": False,
    }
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

            received = False
            disconnected = asyncio.Event()

            async def receive():
                nonlocal received
                if not received:
                    received = True
                    return {"type": "http.request", "body": b"", "more_body": False}
                await disconnected.wait()
                return {"type": "http.disconnect"}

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


def test_incident_clip_endpoint_exports_mcap_and_maps_errors(
    tmp_path: Path, monkeypatch, write_serialized_bag
):
    import io

    from mcap.reader import make_reader
    from rosbags.rosbag2 import StoragePlugin
    from rosbags.typesys import Stores, get_typestore

    from ros_telemetry_analytics.clip_export import ClipLimitError
    from ros_telemetry_analytics.discovery import discover_bags
    from ros_telemetry_analytics.reader import open_bag

    typestore = get_typestore(Stores.ROS2_HUMBLE)
    StringMsg = typestore.types["std_msgs/msg/String"]
    base_ns = 10_000_000_000
    bag_dir = write_serialized_bag(
        tmp_path / "sample_mcap",
        [("/chatter", StringMsg(data=f"msg-{i}"), base_ns + i * 1_000_000_000) for i in range(6)],
        StoragePlugin.MCAP,
    )
    source_mcap = next(bag_dir.glob("*.mcap"))

    analysis_id = "a" * 32
    metadata = {
        "analysis_id": analysis_id,
        "analysis_path": "analysis",
        "origin_ns": str(base_ns),
        "source_input": str(source_mcap),
    }

    def fake_load(root, output, dataset_id, req_analysis_id=None, **_kwargs):
        if dataset_id == "unknown":
            raise KeyError(dataset_id)
        if req_analysis_id != analysis_id:
            raise ValueError("Analysis changed")
        return tmp_path, metadata

    def fake_incident_detail(directory, meta, incident_id, member_offset, member_limit):
        if incident_id == "missing":
            raise KeyError("Unknown recording incident")
        if incident_id == "from-seconds":
            return {
                "incident_id": incident_id,
                "start_s": 2.0,
                "end_s": 3.0,
            }
        return {
            "incident_id": incident_id,
            "start_timestamp_ns": str(base_ns + 2_000_000_000),
            "end_timestamp_ns": str(base_ns + 3_000_000_000),
            "start_s": 2.0,
            "end_s": 3.0,
        }

    monkeypatch.setattr(evidence, "load_bundle", fake_load)
    monkeypatch.setattr(evidence, "incident_detail", fake_incident_detail)
    monkeypatch.setattr(
        evidence,
        "resolve_specs",
        lambda *_args, **_kwargs: {
            "sample": {"input": str(source_mcap)},
            "missing_file": {"input": str(tmp_path / "gone.mcap")},
        },
    )

    app = FastAPI()
    app.include_router(router(tmp_path, tmp_path / "evidence"))

    def get(path: str, params=None):
        async def call():
            messages = []

            received = False
            disconnected = asyncio.Event()

            async def receive():
                nonlocal received
                if not received:
                    received = True
                    return {"type": "http.request", "body": b"", "more_body": False}
                await disconnected.wait()
                return {"type": "http.disconnect"}

            async def send(message):
                messages.append(message)

            await app(
                {
                    "type": "http",
                    "http_version": "1.1",
                    "method": "GET",
                    "scheme": "http",
                    "path": path,
                    "raw_path": path.encode(),
                    "query_string": urlencode(params or {}).encode(),
                    "headers": [],
                    "client": ("test", 123),
                    "server": ("test", 80),
                    "root_path": "",
                },
                receive,
                send,
            )
            raw_headers = {
                key.decode("latin1").lower(): value.decode("latin1")
                for key, value in messages[0].get("headers", [])
            }
            return SimpleNamespace(
                status_code=messages[0]["status"],
                headers=raw_headers,
                content=b"".join(m.get("body", b"") for m in messages),
            )

        return asyncio.run(call())

    resp = get(
        "/api/investigations/sample/incidents/inc-1/clip",
        params={"analysis_id": analysis_id, "pad_s": 1.0},
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/octet-stream"
    assert resp.headers["content-disposition"] == 'attachment; filename="sample_inc-1.mcap"'
    assert resp.headers["x-clip-start-ns"] == str(base_ns + 1_000_000_000)
    assert resp.headers["x-clip-end-ns"] == str(base_ns + 4_000_000_000)
    assert resp.headers["x-clip-message-count"] == "4"

    mcap_reader = make_reader(io.BytesIO(resp.content))
    assert len(list(mcap_reader.iter_messages())) == 4

    exported_file = tmp_path / "downloaded_clip.mcap"
    exported_file.write_bytes(resp.content)
    (source,) = discover_bags([exported_file])
    with open_bag(source) as bag_reader:
        assert [
            bag_reader.deserialize(raw, conn.msgtype).data
            for conn, _ts, raw in bag_reader.messages()
        ] == ["msg-1", "msg-2", "msg-3", "msg-4"]

    # Fallback to origin_ns + start_s/end_s when start_timestamp_ns is absent
    resp_s = get(
        "/api/investigations/sample/incidents/from-seconds/clip",
        params={"analysis_id": analysis_id, "pad_s": 0.0},
    )
    assert resp_s.status_code == 200
    assert resp_s.headers["x-clip-message-count"] == "2"

    # Error mappings: 404 unknown dataset/incident/missing source, 409 stale, 422 invalid pad_s
    assert (
        get(
            "/api/investigations/unknown/incidents/inc-1/clip",
            params={"analysis_id": analysis_id},
        ).status_code
        == 404
    )
    assert (
        get(
            "/api/investigations/sample/incidents/missing/clip",
            params={"analysis_id": analysis_id},
        ).status_code
        == 404
    )
    assert (
        get(
            "/api/investigations/missing_file/incidents/inc-1/clip",
            params={"analysis_id": analysis_id},
        ).status_code
        == 404
    )
    assert (
        get(
            "/api/investigations/sample/incidents/inc-1/clip",
            params={"analysis_id": "b" * 32},
        ).status_code
        == 409
    )
    assert (
        get(
            "/api/investigations/sample/incidents/inc-1/clip",
            params={"analysis_id": analysis_id, "pad_s": 31.0},
        ).status_code
        == 422
    )

    # ClipLimitError -> 413
    monkeypatch.setattr(
        recording_investigation,
        "export_incident_clip",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(ClipLimitError("clip too large")),
    )
    assert (
        get(
            "/api/investigations/sample/incidents/inc-1/clip",
            params={"analysis_id": analysis_id},
        ).status_code
        == 413
    )


def test_investigation_detail_reports_clip_export_availability(tmp_path: Path, monkeypatch):
    present_bag = tmp_path / "present.mcap"
    present_bag.write_bytes(b"bag-bytes")
    missing_bag = tmp_path / "absent.mcap"
    relative_present = tmp_path / "rel" / "nested.bag"
    relative_present.parent.mkdir()
    relative_present.write_bytes(b"rel-bytes")

    metadata_by_id = {
        "from_spec_present": {"analysis_id": "a" * 32, "analysis_path": "analysis"},
        "from_spec_absent": {"analysis_id": "b" * 32, "analysis_path": "analysis"},
        "from_metadata_present": {
            "analysis_id": "c" * 32,
            "analysis_path": "analysis",
            "source_input": "rel/nested.bag",
        },
        "from_metadata_absent": {
            "analysis_id": "d" * 32,
            "analysis_path": "analysis",
            "source_input": str(missing_bag),
        },
    }

    monkeypatch.setattr(
        evidence,
        "load_bundle",
        lambda root, output, dataset_id, analysis_id=None, **_kwargs: (
            tmp_path,
            metadata_by_id[dataset_id],
        ),
    )
    monkeypatch.setattr(evidence, "public_metadata", lambda _dir, meta: dict(meta))
    monkeypatch.setattr(evidence, "rows", lambda _path: [])
    monkeypatch.setattr(
        evidence,
        "resolve_specs",
        lambda *_args, **_kwargs: {
            "from_spec_present": {"input": str(present_bag)},
            "from_spec_absent": {"input": str(missing_bag)},
        },
    )

    app = FastAPI()
    app.include_router(router(tmp_path, tmp_path / "evidence"))

    def get_json(path: str):
        async def call():
            messages = []

            received = False
            disconnected = asyncio.Event()

            async def receive():
                nonlocal received
                if not received:
                    received = True
                    return {"type": "http.request", "body": b"", "more_body": False}
                await disconnected.wait()
                return {"type": "http.disconnect"}

            async def send(message):
                messages.append(message)

            await app(
                {
                    "type": "http",
                    "http_version": "1.1",
                    "method": "GET",
                    "scheme": "http",
                    "path": path,
                    "raw_path": path.encode(),
                    "query_string": b"",
                    "headers": [],
                    "client": ("test", 123),
                    "server": ("test", 80),
                    "root_path": "",
                },
                receive,
                send,
            )
            return messages[0]["status"], json.loads(b"".join(m.get("body", b"") for m in messages))

        return asyncio.run(call())

    status, payload = get_json("/api/investigations/from_spec_present")
    assert status == 200
    assert payload["clip_export_available"] is True

    status, payload = get_json("/api/investigations/from_spec_absent")
    assert status == 200
    assert payload["clip_export_available"] is False

    status, payload = get_json("/api/investigations/from_metadata_present")
    assert status == 200
    assert payload["clip_export_available"] is True

    status, payload = get_json("/api/investigations/from_metadata_absent")
    assert status == 200
    assert payload["clip_export_available"] is False


def test_read_only_and_frozen_bundle_router_behavior(
    tmp_path: Path, monkeypatch, write_serialized_bag
):
    import numpy as np
    import yaml
    from rosbags.rosbag2 import StoragePlugin
    from rosbags.typesys import Stores, get_typestore

    types = get_typestore(Stores.ROS2_HUMBLE).types

    def make_image(stamp: int):
        return types["sensor_msgs/msg/Image"](
            types["std_msgs/msg/Header"](types["builtin_interfaces/msg/Time"](stamp, 0), "camera"),
            2,
            2,
            "mono8",
            0,
            2,
            np.array([10, 30, 50, 90], dtype=np.uint8),
        )

    bag_dir = write_serialized_bag(
        tmp_path / "recording",
        [("/camera", make_image(i), i * 1_000_000_000) for i in range(4)],
        storage_plugin=StoragePlugin.MCAP,
    )
    source = next(bag_dir.glob("*.mcap"))
    configs = tmp_path / "configs"
    configs.mkdir()
    (configs / "profile.yaml").write_text(
        "pipeline:\n  project_root: ..\nanalytics:\n  domain_analyzers:\n    enabled: true\n",
        encoding="utf-8",
    )
    (configs / "investigations.yaml").write_text(
        yaml.safe_dump(
            {
                "datasets": {
                    "frozen_demo": {
                        "name": "Frozen Demo",
                        "input": str(source.relative_to(tmp_path)),
                        "profile": "configs/profile.yaml",
                        "role": "real_recording",
                        "purpose": "Frozen bundle test",
                        "source": "https://example.test/data",
                        "license": "test",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    output = tmp_path / "evidence"
    evidence.build_bundle(tmp_path, "frozen_demo", output)
    source.unlink()

    start_calls: list[str] = []
    monkeypatch.setattr(
        EvidencePreparation,
        "start",
        lambda self, dataset_id: start_calls.append(dataset_id) or {"status": "running"},
    )

    app = FastAPI()
    app.include_router(
        router(
            tmp_path,
            output,
            read_only=lambda: True,
            allow_frozen_bundle=lambda: True,
        )
    )

    def request(method: str, path: str, headers=None):
        async def call():
            messages = []

            received = False
            disconnected = asyncio.Event()

            async def receive():
                nonlocal received
                if not received:
                    received = True
                    return {"type": "http.request", "body": b"", "more_body": False}
                await disconnected.wait()
                return {"type": "http.disconnect"}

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
                    "query_string": b"",
                    "headers": headers or [],
                    "client": ("test", 123),
                    "server": ("test", 80),
                    "root_path": "",
                },
                receive,
                send,
            )
            return messages[0]["status"], json.loads(b"".join(m.get("body", b"") for m in messages))

        return asyncio.run(call())

    # POST preparation is blocked with 403 even with X-Requested-With header.
    prep_status, prep_body = request(
        "POST",
        "/api/investigations/frozen_demo/preparation",
        headers=[(b"x-requested-with", b"ROS-Workbench")],
    )
    assert prep_status == 403
    assert "public demo mode" in prep_body["detail"].lower()
    assert start_calls == []

    # GET preparation returns idle + read_only immediately without touching disk.
    def fail_prep(*_args, **_kwargs):
        raise AssertionError("GET /preparation must not instantiate EvidencePreparation")

    monkeypatch.setattr(recording_investigation, "EvidencePreparation", fail_prep)
    get_prep_status, get_prep_body = request("GET", "/api/investigations/frozen_demo/preparation")
    assert get_prep_status == 200
    assert get_prep_body == {"status": "idle", "read_only": True}

    # Frozen bundle loads cleanly via collection and detail without raw bag on disk.
    col_status, col_body = request("GET", "/api/investigations")
    assert col_status == 200
    assert col_body["datasets"][0]["dataset_id"] == "frozen_demo"
    assert col_body["datasets"][0]["status"] == "ready"

    detail_status, detail_body = request("GET", "/api/investigations/frozen_demo")
    assert detail_status == 200
    assert detail_body["dataset_id"] == "frozen_demo"
    assert detail_body["clip_export_available"] is False


def test_tier1_compare_search_and_tf_qos_routes(tmp_path: Path, write_serialized_bag):
    import numpy as np
    from rosbags.rosbag2 import StoragePlugin
    from rosbags.typesys import Stores, get_typestore

    types = get_typestore(Stores.ROS2_HUMBLE).types

    def make_image(stamp: int, intensity: int):
        return types["sensor_msgs/msg/Image"](
            types["std_msgs/msg/Header"](types["builtin_interfaces/msg/Time"](stamp, 0), "camera"),
            2,
            2,
            "mono8",
            0,
            2,
            np.array([intensity, intensity + 5, intensity + 10, intensity + 20], dtype=np.uint8),
        )

    bag_a_dir = write_serialized_bag(
        tmp_path / "run_a_dir",
        [("/camera/image_raw", make_image(i, 80), i * 1_000_000_000) for i in range(6)],
        storage_plugin=StoragePlugin.MCAP,
    )
    bag_b_dir = write_serialized_bag(
        tmp_path / "run_b_dir",
        [("/camera/image_raw", make_image(i, 5), i * 1_000_000_000) for i in range(6)],
        storage_plugin=StoragePlugin.MCAP,
    )
    bag_a = next(bag_a_dir.glob("*.mcap"))
    bag_b = next(bag_b_dir.glob("*.mcap"))

    configs_dir = tmp_path / "configs"
    configs_dir.mkdir(parents=True, exist_ok=True)
    default_pipeline = (
        Path(__file__).resolve().parents[2]
        / "src"
        / "ros_telemetry_analytics"
        / "default_pipeline.yaml"
    )
    (configs_dir / "pipeline.yaml").write_text(
        default_pipeline.read_text(encoding="utf-8"), encoding="utf-8"
    )
    (configs_dir / "investigations.yaml").write_text(
        json.dumps(
            {
                "datasets": {
                    "run_a": {
                        "name": "Run A",
                        "role": "Primary",
                        "purpose": "Baseline test bag",
                        "source": "synthetic",
                        "license": "MIT",
                        "profile": "configs/pipeline.yaml",
                        "input": str(bag_a.relative_to(tmp_path)),
                    },
                    "run_b": {
                        "name": "Run B",
                        "role": "Candidate",
                        "purpose": "Candidate test bag",
                        "source": "synthetic",
                        "license": "MIT",
                        "profile": "configs/pipeline.yaml",
                        "input": str(bag_b.relative_to(tmp_path)),
                    },
                    "unprepared_run": {
                        "name": "Unprepared",
                        "role": "Candidate",
                        "purpose": "Registered but not yet analyzed",
                        "source": "synthetic",
                        "license": "MIT",
                        "profile": "configs/pipeline.yaml",
                        "input": str(bag_b.relative_to(tmp_path)),
                    },
                }
            }
        ),
        encoding="utf-8",
    )

    output_dir = tmp_path / "investigations"
    meta_a = evidence.build_bundle(tmp_path, "run_a", output_dir)
    meta_b = evidence.build_bundle(tmp_path, "run_b", output_dir)

    # Remove raw bags and verify everything works cleanly in read-only public demo mode.
    bag_a.unlink()
    bag_b.unlink()

    app = FastAPI()
    app.include_router(
        router(
            tmp_path,
            output_dir,
            read_only=True,
            allow_frozen_bundle=True,
        )
    )

    def request(method: str, path: str, params: dict | None = None):
        async def call():
            messages = []
            received = False
            disconnected = asyncio.Event()

            async def receive():
                nonlocal received
                if not received:
                    received = True
                    return {"type": "http.request", "body": b"", "more_body": False}
                await disconnected.wait()
                return {"type": "http.disconnect"}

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
                    "headers": [],
                    "client": ("test", 123),
                    "server": ("test", 80),
                    "root_path": "",
                },
                receive,
                send,
            )
            raw = b"".join(m.get("body", b"") for m in messages)
            headers = dict(messages[0].get("headers", []))
            return messages[0]["status"], raw, headers

        return asyncio.run(call())

    # 1. Literal /search route works and is not shadowed by /{dataset_id}.
    status, raw, _ = request("GET", "/api/investigations/search")
    assert status == 200
    search_body = json.loads(raw)
    assert search_body["summary"]["recording_count"] == 2
    assert {r["dataset_id"] for r in search_body["recordings"]} == {"run_a", "run_b"}

    # Invalid metric op returns 400.
    bad_status, _, _ = request(
        "GET",
        "/api/investigations/search",
        {"metric": "mean_intensity", "op": "eq", "threshold": 1},
    )
    assert bad_status == 400

    # 2. Literal /compare and /compare/markdown routes work and stay strictly path-free.
    cmp_status, cmp_raw, _ = request(
        "GET", "/api/investigations/compare", {"baseline": "run_a", "candidate": "run_b"}
    )
    assert cmp_status == 200
    cmp_body = json.loads(cmp_raw)
    assert cmp_body["schema_version"] == 1
    assert cmp_body["baseline"]["dataset_id"] == "run_a"
    assert cmp_body["candidate"]["dataset_id"] == "run_b"
    assert str(tmp_path) not in cmp_raw.decode("utf-8")

    md_status, md_raw, md_headers = request(
        "GET", "/api/investigations/compare/markdown", {"baseline": "run_a", "candidate": "run_b"}
    )
    assert md_status == 200
    assert b"text/markdown" in md_headers.get(b"content-type", b"")
    md_text = md_raw.decode("utf-8")
    assert "Run A" in md_text and "Run B" in md_text
    assert str(tmp_path) not in md_text

    # Compare status codes: self -> 422, unknown -> 404, registered unprepared -> 409.
    assert (
        request("GET", "/api/investigations/compare", {"baseline": "run_a", "candidate": "run_a"})[
            0
        ]
        == 422
    )
    assert (
        request(
            "GET",
            "/api/investigations/compare",
            {"baseline": "run_a", "candidate": "does_not_exist"},
        )[0]
        == 404
    )
    assert (
        request(
            "GET",
            "/api/investigations/compare",
            {"baseline": "run_a", "candidate": "unprepared_run"},
        )[0]
        == 409
    )

    # 3. /{dataset_id}/tf-qos returns v2 tf_qos_audit.json and validates analysis_id.
    tf_status, tf_raw, _ = request(
        "GET", "/api/investigations/run_a/tf-qos", {"analysis_id": meta_a["analysis_id"]}
    )
    assert tf_status == 200
    tf_body = json.loads(tf_raw)
    assert tf_body["dataset_id"] == "run_a"
    assert tf_body["analysis_id"] == meta_a["analysis_id"]
    assert tf_body["qos_audit"]["applicability"] in {"applicable", "unknown"}
    assert (
        request("GET", "/api/investigations/run_a/tf-qos", {"analysis_id": meta_b["analysis_id"]})[
            0
        ]
        == 409
    )
    assert request("GET", "/api/investigations/unknown_ds/tf-qos")[0] == 404

    # 4. Exact compare threshold preservation (no silent round(..., 6) truncation of 1e-7).
    tiny_status, tiny_raw, _ = request(
        "GET",
        "/api/investigations/compare",
        {"baseline": "run_a", "candidate": "run_b", "gap_increase_ratio": "1e-7"},
    )
    assert tiny_status == 200
    tiny_body = json.loads(tiny_raw)
    assert tiny_body["thresholds"]["gap_increase_ratio_warn"] == 1e-7

    # 5. Optional analysis_id pinning on /compare and /compare/markdown returns 200 on match
    # and 409 on mismatch (stale comparison export after rebuild).
    pinned_params = {
        "baseline": "run_a",
        "candidate": "run_b",
        "baseline_analysis_id": meta_a["analysis_id"],
        "candidate_analysis_id": meta_b["analysis_id"],
    }
    assert request("GET", "/api/investigations/compare", pinned_params)[0] == 200
    pinned_md_status, pinned_md_raw, _ = request(
        "GET", "/api/investigations/compare/markdown", pinned_params
    )
    assert pinned_md_status == 200
    pinned_md_text = pinned_md_raw.decode("utf-8")
    assert "Run A" in pinned_md_text and "Run B" in pinned_md_text

    stale_baseline_params = {
        **pinned_params,
        "baseline_analysis_id": "0" * 32,
    }
    stale_candidate_params = {
        **pinned_params,
        "candidate_analysis_id": "0" * 32,
    }
    assert request("GET", "/api/investigations/compare", stale_baseline_params)[0] == 409
    assert request("GET", "/api/investigations/compare", stale_candidate_params)[0] == 409
    assert request("GET", "/api/investigations/compare/markdown", stale_baseline_params)[0] == 409
    assert request("GET", "/api/investigations/compare/markdown", stale_candidate_params)[0] == 409


def test_corrupt_bundle_errors_return_409_and_never_leak_filesystem_paths(
    tmp_path: Path, monkeypatch, write_serialized_bag
):
    import numpy as np
    from rosbags.rosbag2 import StoragePlugin
    from rosbags.typesys import Stores, get_typestore

    types = get_typestore(Stores.ROS2_HUMBLE).types

    def make_image(stamp: int, intensity: int):
        return types["sensor_msgs/msg/Image"](
            types["std_msgs/msg/Header"](types["builtin_interfaces/msg/Time"](stamp, 0), "camera"),
            2,
            2,
            "mono8",
            0,
            2,
            np.array([intensity, intensity + 5, intensity + 10, intensity + 20], dtype=np.uint8),
        )

    bag_a_dir = write_serialized_bag(
        tmp_path / "corrupt_a_dir",
        [("/camera/image_raw", make_image(i, 80), i * 1_000_000_000) for i in range(4)],
        storage_plugin=StoragePlugin.MCAP,
    )
    bag_b_dir = write_serialized_bag(
        tmp_path / "corrupt_b_dir",
        [("/camera/image_raw", make_image(i, 60), i * 1_000_000_000) for i in range(4)],
        storage_plugin=StoragePlugin.MCAP,
    )
    bag_a = next(bag_a_dir.glob("*.mcap"))
    bag_b = next(bag_b_dir.glob("*.mcap"))

    configs_dir = tmp_path / "configs"
    configs_dir.mkdir(parents=True, exist_ok=True)
    default_pipeline = (
        Path(__file__).resolve().parents[2]
        / "src"
        / "ros_telemetry_analytics"
        / "default_pipeline.yaml"
    )
    (configs_dir / "pipeline.yaml").write_text(
        default_pipeline.read_text(encoding="utf-8"), encoding="utf-8"
    )
    (configs_dir / "investigations.yaml").write_text(
        json.dumps(
            {
                "datasets": {
                    "run_a": {
                        "name": "Run A",
                        "role": "Primary",
                        "purpose": "Baseline",
                        "source": "synthetic",
                        "license": "MIT",
                        "profile": "configs/pipeline.yaml",
                        "input": str(bag_a.relative_to(tmp_path)),
                    },
                    "run_b": {
                        "name": "Run B",
                        "role": "Candidate",
                        "purpose": "Candidate",
                        "source": "synthetic",
                        "license": "MIT",
                        "profile": "configs/pipeline.yaml",
                        "input": str(bag_b.relative_to(tmp_path)),
                    },
                }
            }
        ),
        encoding="utf-8",
    )

    output_dir = tmp_path / "investigations"
    meta_a = evidence.build_bundle(tmp_path, "run_a", output_dir)
    meta_b = evidence.build_bundle(tmp_path, "run_b", output_dir)
    dir_a = output_dir / "run_a" / meta_a["analysis_id"]
    dir_b = output_dir / "run_b" / meta_b["analysis_id"]

    # Corrupt topic_health.parquet inside run_b and force load_bundle to return the bundle
    # so cached_compare hits the corrupt parquet directly and raises ValueError.
    corrupt_health = dir_b / meta_b["analysis_path"] / "topic_health.parquet"
    corrupt_health.write_bytes(b"not a parquet file")
    # Corrupt tf_qos_audit.json in run_a to non-object JSON.
    (dir_a / "tf_qos_audit.json").write_text("[]", encoding="utf-8")

    monkeypatch.setattr(
        evidence,
        "load_bundle",
        lambda _root, _out, dataset_id, _aid=None, **_kw: (
            (dir_a, meta_a) if dataset_id == "run_a" else (dir_b, meta_b)
        ),
    )

    app = FastAPI()
    app.include_router(router(tmp_path, output_dir, read_only=True, allow_frozen_bundle=True))

    def request_get(path: str, params: dict | None = None):
        async def call():
            messages = []
            received = False
            disconnected = asyncio.Event()

            async def receive():
                nonlocal received
                if not received:
                    received = True
                    return {"type": "http.request", "body": b"", "more_body": False}
                await disconnected.wait()
                return {"type": "http.disconnect"}

            async def send(message):
                messages.append(message)

            await app(
                {
                    "type": "http",
                    "http_version": "1.1",
                    "method": "GET",
                    "scheme": "http",
                    "path": path,
                    "raw_path": path.encode(),
                    "query_string": urlencode(params or {}).encode(),
                    "headers": [],
                    "client": ("test", 123),
                    "server": ("test", 80),
                    "root_path": "",
                },
                receive,
                send,
            )
            return messages[0]["status"], b"".join(m.get("body", b"") for m in messages).decode(
                "utf-8"
            )

        return asyncio.run(call())

    # Corrupt parquet during /compare -> HTTP 409 (NOT 422) and zero filesystem paths in body!
    cmp_status, cmp_text = request_get(
        "/api/investigations/compare", {"baseline": "run_a", "candidate": "run_b"}
    )
    assert cmp_status == 409
    assert str(tmp_path) not in cmp_text
    assert "/" not in json.loads(cmp_text)["detail"]

    # Corrupt tf_qos_audit.json during /tf-qos -> HTTP 409 and zero filesystem paths in body!
    tf_status, tf_text = request_get(
        "/api/investigations/run_a/tf-qos", {"analysis_id": meta_a["analysis_id"]}
    )
    assert tf_status == 409
    assert str(tmp_path) not in tf_text

    # Simulated OSError with absolute path on /tf-qos -> HTTP 409 and no path leak!
    monkeypatch.setattr(
        evidence,
        "tf_qos_audit_document",
        lambda *_a, **_k: (_ for _ in ()).throw(
            PermissionError(13, "Permission denied", str(dir_a / "tf_qos_audit.json"))
        ),
    )
    os_status, os_text = request_get(
        "/api/investigations/run_a/tf-qos", {"analysis_id": meta_a["analysis_id"]}
    )
    assert os_status == 409
    assert str(tmp_path) not in os_text
    assert "Permission denied" not in os_text
