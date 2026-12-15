from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]


def _merge_compose(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = {
        **base,
        "services": {name: dict(cfg) for name, cfg in base.get("services", {}).items()},
        "volumes": {**base.get("volumes", {}), **overlay.get("volumes", {})},
    }
    for name, cfg in overlay.get("services", {}).items():
        if name not in merged["services"]:
            merged["services"][name] = dict(cfg)
            continue
        target = dict(merged["services"][name])
        for key, value in cfg.items():
            if key in {"environment", "depends_on"} and isinstance(value, dict):
                target[key] = {**target.get(key, {}), **value}
            elif key == "volumes" and isinstance(value, list):
                target[key] = [*target.get(key, []), *value]
            else:
                target[key] = value
        merged["services"][name] = target
    return merged


def test_compose_exposes_offline_first_workbench_contract() -> None:
    compose_text = (ROOT / "compose.yaml").read_text(encoding="utf-8")
    compose = yaml.safe_load(compose_text)
    services = compose["services"]

    assert compose["name"] == "ros-telemetry-analytics"
    assert set(services) == {"api", "web"}
    assert services["api"]["environment"]["WORKBENCH_MODE"] == "offline"
    assert services["api"]["environment"]["LOCAL_BAG_ROOTS"] == "/app/data/raw/local"
    assert services["api"]["ports"] == ["127.0.0.1:8000:8000"]
    assert services["web"]["ports"] == ["127.0.0.1:3000:80"]
    for service in services.values():
        for mapping in service.get("ports", []):
            assert str(mapping).startswith("127.0.0.1:")
    assert "demo-state:/app/demo-state" in services["api"]["volumes"]
    assert "dataset-uploads:/app/data/uploads" in services["api"]["volumes"]
    assert "./data/evaluations:/app/data/evaluations:ro" in services["api"]["volumes"]
    assert "./data/investigations:/app/data/investigations" in services["api"]["volumes"]
    assert (
        "./data/raw/public_datasets:/app/data/raw/public_datasets:ro" in services["api"]["volumes"]
    )
    assert "./data/raw/local:/app/data/raw/local:ro" in services["api"]["volumes"]
    assert set(compose["volumes"]) == {"dataset-uploads", "demo-state"}
    assert "/var/run/docker.sock" not in compose_text


def test_compose_streaming_overlay_exposes_one_command_demo_contract() -> None:
    base = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))
    streaming_text = (ROOT / "compose.streaming.yaml").read_text(encoding="utf-8")
    streaming = yaml.safe_load(streaming_text)
    compose = _merge_compose(base, streaming)
    services = compose["services"]

    assert set(services) == {
        "kafka-storage-init",
        "kafka",
        "kafka-init",
        "flink-storage-init",
        "flink-jobmanager",
        "flink-taskmanager",
        "replayer",
        "api",
        "web",
    }
    assert streaming["services"]["api"]["environment"]["WORKBENCH_MODE"] == "streaming"
    assert services["api"]["environment"]["WORKBENCH_MODE"] == "streaming"
    assert services["api"]["environment"]["KAFKA_BOOTSTRAP_SERVERS"] == "kafka:9092"
    assert services["api"]["environment"]["REPLAYER_URL"] == "http://replayer:8001"
    assert services["api"]["environment"]["FLINK_URL"] == "http://flink-jobmanager:8081"
    assert services["web"]["ports"] == ["127.0.0.1:3000:80"]
    assert services["api"]["ports"] == ["127.0.0.1:8000:8000"]
    assert services["flink-jobmanager"]["ports"] == ["127.0.0.1:8081:8081"]
    for service in services.values():
        for mapping in service.get("ports", []):
            assert str(mapping).startswith("127.0.0.1:")
    assert (
        services["api"]["depends_on"]["kafka-init"]["condition"] == "service_completed_successfully"
    )
    assert services["api"]["depends_on"]["flink-taskmanager"]["condition"] == "service_started"
    assert services["api"]["depends_on"]["replayer"]["condition"] == "service_healthy"
    assert (
        services["kafka"]["depends_on"]["kafka-storage-init"]["condition"]
        == "service_completed_successfully"
    )
    assert services["kafka"]["environment"]["KAFKA_LOG_DIRS"] == "/tmp/kraft-combined-logs"
    assert services["kafka"]["environment"]["CLUSTER_ID"]
    assert "kafka-data:/tmp/kraft-combined-logs" in services["kafka"]["volumes"]
    assert (
        "chown -R appuser:appuser /tmp/kraft-combined-logs"
        in services["kafka-storage-init"]["command"]
    )
    assert (
        "file:///checkpoints"
        in compose["services"]["flink-jobmanager"]["environment"]["FLINK_PROPERTIES"]
    )
    assert (
        services["flink-jobmanager"]["depends_on"]["flink-storage-init"]["condition"]
        == "service_completed_successfully"
    )
    assert services["flink-storage-init"]["user"] == "root"
    assert (
        "chown -R flink:flink /checkpoints /opt/demo-output"
        in services["flink-storage-init"]["command"]
    )
    assert "demo-output:/opt/demo-output" in services["flink-taskmanager"]["volumes"]
    assert "demo-data:/app/data/demo:ro" in services["api"]["volumes"]
    assert "demo-output:/app/data/demo-output:ro" in services["api"]["volumes"]
    assert {"kafka-data", "flink-checkpoints", "demo-data", "demo-output"} <= set(
        streaming["volumes"]
    )
    init_script = services["kafka-init"]["command"][-1]
    assert "create_topic telemetry.events.v1 4" in init_script
    for topic in [
        "telemetry.metrics.v1",
        "telemetry.anomalies.v1",
        "telemetry.late.v1",
        "telemetry.dead-letter.v1",
    ]:
        assert f"create_topic {topic} 1" in init_script
    assert "/var/run/docker.sock" not in streaming_text


def test_container_versions_and_entrypoints_are_pinned() -> None:
    streaming_compose_text = (ROOT / "compose.streaming.yaml").read_text(encoding="utf-8")
    flink_dockerfile = (ROOT / "streaming/flink-job/Dockerfile").read_text(encoding="utf-8")
    pom = (ROOT / "streaming/flink-job/pom.xml").read_text(encoding="utf-8")
    job = (
        ROOT
        / "streaming/flink-job/src/main/java/io/github/mikehstudio/rostelemetry"
        / "TelemetryStreamingJob.java"
    ).read_text(encoding="utf-8")

    assert "apache/kafka:4.1.2" in streaming_compose_text
    assert "FROM flink:2.2.1-java17" in flink_dockerfile
    assert "maven:3.9.11-eclipse-temurin-17" in flink_dockerfile
    assert "RUN mvn --batch-mode verify" in flink_dockerfile
    assert "verify package" not in flink_dockerfile
    assert "<flink.version>2.2.1</flink.version>" in pom
    assert "<flink.kafka.version>5.0.0-2.2</flink.kafka.version>" in pom
    assert "DeliveryGuarantee.EXACTLY_ONCE" in job
    assert ".setTransactionalIdPrefix(" in job
    assert '"transaction.timeout.ms"' in job
    for identity in ["metrics-v1", "anomalies-v1", "late-v1", "dead-letter-v1"]:
        assert identity in job
    assert "KAFKA_TRANSACTION_MAX_TIMEOUT_MS: 900000" in streaming_compose_text


def test_optional_compose_overlays_do_not_publish_additional_ports() -> None:
    for filename in ("compose.live.yaml", "compose.simulation.yaml"):
        compose = yaml.safe_load((ROOT / filename).read_text(encoding="utf-8"))
        for service in compose["services"].values():
            assert not service.get("ports")
            assert "network_mode" not in service


def test_ci_scripts_docs_and_hosted_dockerfile_match_compose_and_health_contracts() -> None:
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    smoke_steps = ci["jobs"]["compose-smoke"]["steps"]
    compose_runs = [
        step["run"] for step in smoke_steps if "docker compose" in str(step.get("run", ""))
    ]
    assert compose_runs
    for command in compose_runs:
        assert "-f compose.yaml -f compose.streaming.yaml" in command

    recovery_script = (ROOT / "scripts/demo_recovery.sh").read_text(encoding="utf-8")
    for line in recovery_script.splitlines():
        if "docker compose" in line:
            assert "-f compose.yaml -f compose.streaming.yaml" in line

    live_doc = (ROOT / "docs/live-ros2.md").read_text(encoding="utf-8")
    for line in live_doc.splitlines():
        if "docker compose" in line:
            assert "-f compose.yaml -f compose.streaming.yaml" in line

    hosted_dockerfile = (ROOT / "Dockerfile.hosted").read_text(encoding="utf-8")
    assert "/api/health" in hosted_dockerfile
    assert "/healthz" not in hosted_dockerfile


def test_hosted_build_ignores_and_dockerfile_allowlist_only_curated_investigations() -> None:
    manifest = yaml.safe_load((ROOT / "configs/investigations.yaml").read_text(encoding="utf-8"))
    curated_keys = sorted((manifest.get("datasets") or {}).keys())
    assert curated_keys

    for ignore_name in (".dockerignore", ".gcloudignore"):
        lines = [
            line.strip()
            for line in (ROOT / ignore_name).read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        assert "data/investigations/*" in lines
        assert "data/investigations/.preparation*" not in lines
        negations = [
            line.removeprefix("!data/investigations/")
            for line in lines
            if line.startswith("!data/investigations/")
        ]
        assert sorted(negations) == curated_keys
        # Wildcard ignore excludes private upload__/local__ bundles and preparation metadata.
        for private_entry in ("upload__secret__abc123", "local__run__def456", ".preparation.json"):
            assert f"!data/investigations/{private_entry}" not in lines

    hosted_dockerfile = (ROOT / "Dockerfile.hosted").read_text(encoding="utf-8")
    assert "configs/investigations.yaml" in hosted_dockerfile
    assert "/app/data/investigations" in hosted_dockerfile
    assert "Unexpected non-curated investigation entries" in hosted_dockerfile

    gitignore_lines = [
        line.strip() for line in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    ]
    assert "data/uploads/" in gitignore_lines
