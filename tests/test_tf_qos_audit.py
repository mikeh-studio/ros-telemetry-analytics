from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import jsonschema
import polars as pl
import yaml
from mcap.writer import Writer as McapWriter
from rosbags.interfaces import (
    Qos,
    QosDurability,
    QosHistory,
    QosLiveliness,
    QosReliability,
    QosTime,
)
from rosbags.rosbag1 import Writer as Rosbag1Writer
from rosbags.rosbag2 import StoragePlugin
from rosbags.rosbag2 import Writer as Rosbag2Writer
from rosbags.typesys import Stores, get_types_from_msg, get_typestore

from ros_telemetry_analytics import investigations as evidence
from ros_telemetry_analytics.config import AnalyticsConfig, DomainAnalyticsConfig, RateRule
from ros_telemetry_analytics.discovery import discover_bags
from ros_telemetry_analytics.domain_analysis import _graph_component_count, _graph_cycle_count
from ros_telemetry_analytics.pipeline import PipelineConfig, run_pipeline
from ros_telemetry_analytics.reader import parse_qos_profiles, scan_bag
from ros_telemetry_analytics.tf_qos_audit import AUDIT_SCHEMA_VERSION, run_tf_qos_audit

SCHEMA_PATH = Path(__file__).resolve().parents[1] / "schemas" / "tf-qos-audit-v1.schema.json"
AUDIT_VALIDATOR = jsonschema.Draft202012Validator(
    json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
)


def _assert_valid_audit(document: dict[str, Any]) -> None:
    errors = list(AUDIT_VALIDATOR.iter_errors(document))
    assert not errors, [f"{list(e.path)}: {e.message}" for e in errors]


def _ros2_qos(
    *,
    reliability: QosReliability = QosReliability.RELIABLE,
    durability: QosDurability = QosDurability.VOLATILE,
    history: QosHistory = QosHistory.KEEP_LAST,
    depth: int = 10,
    liveliness: QosLiveliness = QosLiveliness.AUTOMATIC,
) -> Qos:
    inf = QosTime(9223372036, 854775807)
    return Qos(
        history=history,
        depth=depth,
        reliability=reliability,
        durability=durability,
        deadline=inf,
        lifespan=inf,
        liveliness=liveliness,
        liveliness_lease_duration=inf,
        avoid_ros_namespace_conventions=False,
    )


def _make_header(typestore, stamp_ns: int, frame_id: str):
    types = typestore.types
    sec, nanosec = divmod(stamp_ns, 1_000_000_000)
    header_cls = types["std_msgs/msg/Header"]
    stamp = types["builtin_interfaces/msg/Time"](sec, nanosec)
    if "seq" in getattr(header_cls, "__annotations__", {}):
        return header_cls(0, stamp, frame_id)
    return header_cls(stamp, frame_id)


def _tf_msg(
    typestore,
    pairs: list[tuple[str, str, int, float]],
    *,
    ros1_tf: bool = False,
):
    types = typestore.types
    transforms = []
    for parent, child, stamp_ns, tx in pairs:
        transforms.append(
            types["geometry_msgs/msg/TransformStamped"](
                _make_header(typestore, stamp_ns, parent),
                child,
                types["geometry_msgs/msg/Transform"](
                    types["geometry_msgs/msg/Vector3"](tx, 0.0, 0.0),
                    types["geometry_msgs/msg/Quaternion"](0.0, 0.0, 0.0, 1.0),
                ),
            )
        )
    msg_type = "tf/msg/tfMessage" if ros1_tf else "tf2_msgs/msg/TFMessage"
    return types[msg_type](transforms)


def _clock_msg(typestore, clock_ns: int):
    types = typestore.types
    sec, nanosec = divmod(clock_ns, 1_000_000_000)
    return types["rosgraph_msgs/msg/Clock"](types["builtin_interfaces/msg/Time"](sec, nanosec))


def _scan_msg(typestore, stamp_ns: int):
    import numpy as np

    types = typestore.types
    sec, nanosec = divmod(stamp_ns, 1_000_000_000)
    return types["sensor_msgs/msg/LaserScan"](
        types["std_msgs/msg/Header"](types["builtin_interfaces/msg/Time"](sec, nanosec), "laser"),
        -1.0,
        1.0,
        0.5,
        0.01,
        0.1,
        0.1,
        10.0,
        np.array([1.0, 1.5, 2.0, 2.5, 3.0], dtype=np.float32),
        np.array([], dtype=np.float32),
    )


def test_parse_qos_profiles_variants() -> None:
    numeric_yaml = """
- history: 1
  depth: 10
  reliability: 1
  durability: 1
  liveliness: 1
"""
    profiles, status = parse_qos_profiles(numeric_yaml)
    assert status == "parsed"
    assert profiles == [
        {
            "reliability": "RELIABLE",
            "durability": "TRANSIENT_LOCAL",
            "history": "KEEP_LAST",
            "depth": 10,
            "liveliness": "AUTOMATIC",
        }
    ]

    string_yaml = """
- history: keep_last
  depth: 5
  reliability: best_effort
  durability: volatile
  liveliness: manual_by_topic
"""
    profiles, status = parse_qos_profiles(string_yaml)
    assert status == "parsed"
    assert profiles == [
        {
            "reliability": "BEST_EFFORT",
            "durability": "VOLATILE",
            "history": "KEEP_LAST",
            "depth": 5,
            "liveliness": "MANUAL_BY_TOPIC",
        }
    ]

    assert parse_qos_profiles("") == ([], "empty")
    assert parse_qos_profiles(None) == ([], "empty")
    assert parse_qos_profiles("[]") == ([], "empty")
    assert parse_qos_profiles(":::not: [valid yaml") == ([], "parse_error")
    assert parse_qos_profiles("12345") == ([], "parse_error")
    unknown_profiles, unknown_status = parse_qos_profiles([{"reliability": "mystery"}])
    assert unknown_status == "unknown"
    assert unknown_profiles[0]["reliability"] == "UNKNOWN"


def test_ros1_bag_qos_not_applicable_latching_preserved_and_tf_message_type(
    tmp_path: Path,
) -> None:
    bag_path = tmp_path / "ros1_robot.bag"
    ts = get_typestore(Stores.ROS1_NOETIC)
    ts.register(
        get_types_from_msg(
            "geometry_msgs/TransformStamped[] transforms\n",
            "tf2_msgs/msg/TFMessage",
        )
    )
    ts.register(
        get_types_from_msg(
            "geometry_msgs/TransformStamped[] transforms\n",
            "tf/msg/tfMessage",
        )
    )
    with Rosbag1Writer(bag_path) as writer:
        c_tf_static = writer.add_connection(
            "/tf_static",
            "tf2_msgs/msg/TFMessage",
            typestore=ts,
            callerid="/static_pub",
            latching=1,
        )
        c_tf = writer.add_connection(
            "/tf",
            "tf/msg/tfMessage",
            typestore=ts,
            callerid="/odom_pub",
            latching=0,
        )
        c_ref = writer.add_connection(
            "/vrpn_client/raw_transform",
            "geometry_msgs/msg/TransformStamped",
            typestore=ts,
            callerid="/vrpn",
            latching=0,
        )
        static_msg = _tf_msg(ts, [("base_link", "imu_link", 0, 0.1)], ros1_tf=False)
        writer.write(
            c_tf_static,
            1_000_000_000,
            ts.serialize_ros1(static_msg, "tf2_msgs/msg/TFMessage"),
        )
        for i in range(4):
            t_ns = 1_000_000_000 + i * 100_000_000
            dyn_msg = _tf_msg(ts, [("odom", "base_link", t_ns, float(i) * 0.1)], ros1_tf=True)
            writer.write(c_tf, t_ns, ts.serialize_ros1(dyn_msg, "tf/msg/tfMessage"))
            ref_msg = _tf_msg(ts, [("world_mocap", "rig", t_ns, 1.0)], ros1_tf=False).transforms[0]
            writer.write(
                c_ref,
                t_ns,
                ts.serialize_ros1(ref_msg, "geometry_msgs/msg/TransformStamped"),
            )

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
                    "ros1_test": {
                        "name": "ROS 1 test",
                        "input": bag_path.name,
                        "profile": "configs/profile.yaml",
                        "role": "real_recording",
                        "purpose": "ros1 qos/tf test",
                        "source": "https://example.test",
                        "license": "test",
                        "reference_topics": ["/vrpn_client/raw_transform"],
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    output = tmp_path / "bundles"
    metadata = evidence.build_bundle(tmp_path, "ros1_test", output)
    bundle = evidence.load_validated_bundle(tmp_path, output, "ros1_test")
    audit = evidence.tf_qos_audit_document(bundle.directory, bundle.metadata)
    _assert_valid_audit(audit)

    assert metadata["source_format"] == "rosbag1"
    assert metadata["qos_applicability"] == "not_applicable"
    assert audit["qos_audit"]["applicability"] == "not_applicable"
    assert audit["qos_audit"]["summary_label"] == "ROS 1 · DDS QoS not applicable"
    assert audit["summary"]["qos_warning_count"] == 0
    assert not any(f["category"] == "qos" for f in audit["findings"])

    topics = {row["topic"]: row for row in audit["qos_audit"]["topics"]}
    assert topics["/tf_static"]["latching"] is True
    assert topics["/tf_static"]["qos_parse_status"] == "not_applicable"
    assert topics["/tf"]["latching"] is False

    # Reference transform topic must be excluded so robot TF remains a single connected component.
    tf_graph = audit["tf_graph"]
    assert tf_graph["reference_transform_topics"] == ["/vrpn_client/raw_transform"]
    assert tf_graph["component_count"] == 1
    assert tf_graph["static_edge_count"] == 1
    assert tf_graph["dynamic_edge_count"] == 1
    edge_by_pair = {(e["parent_frame"], e["child_frame"]): e for e in tf_graph["edges"]}
    assert ("world_mocap", "rig") not in edge_by_pair
    assert edge_by_pair[("odom", "base_link")]["message_types"] == ["tf/msg/tfMessage"]
    assert edge_by_pair[("base_link", "imu_link")]["kind"] == "static"
    assert edge_by_pair[("base_link", "imu_link")]["rate_hz"] is None
    assert edge_by_pair[("base_link", "imu_link")]["header_skew_p95_ms"] is None

    connections = pl.read_parquet(bundle.artifacts["connections"])
    static_conn = connections.filter(pl.col("topic") == "/tf_static").row(0, named=True)
    assert static_conn["caller_id"] == "/static_pub"
    assert static_conn["latching"] is True


def test_ros2_mcap_numeric_string_mixed_qos_and_clock_and_tf_findings(tmp_path: Path) -> None:
    mcap_path = tmp_path / "ros2_mixed.mcap"
    ts = get_typestore(Stores.ROS2_HUMBLE)

    qos_volatile_numeric = """- history: 1
  depth: 10
  reliability: 1
  durability: 2
  deadline:
    sec: 9223372036
    nsec: 854775807
  lifespan:
    sec: 9223372036
    nsec: 854775807
  liveliness: 1
  liveliness_lease_duration:
    sec: 9223372036
    nsec: 854775807
  avoid_ros_namespace_conventions: false
"""
    qos_best_effort_string = """- history: keep_last
  depth: 5
  reliability: best_effort
  durability: volatile
  deadline:
    sec: 9223372036
    nsec: 854775807
  lifespan:
    sec: 9223372036
    nsec: 854775807
  liveliness: automatic
  liveliness_lease_duration:
    sec: 9223372036
    nsec: 854775807
  avoid_ros_namespace_conventions: false
"""
    qos_shallow_reliable = """- history: 1
  depth: 1
  reliability: 1
  durability: 2
  deadline:
    sec: 9223372036
    nsec: 854775807
  lifespan:
    sec: 9223372036
    nsec: 854775807
  liveliness: 1
  liveliness_lease_duration:
    sec: 9223372036
    nsec: 854775807
  avoid_ros_namespace_conventions: false
"""

    with mcap_path.open("wb") as stream:
        writer = McapWriter(stream)
        writer.start(profile="ros2")
        s_tf = writer.register_schema(
            name="tf2_msgs/msg/TFMessage",
            encoding="ros2msg",
            data=ts.generate_msgdef("tf2_msgs/msg/TFMessage", ros_version=2)[0].encode("utf-8"),
        )
        s_scan = writer.register_schema(
            name="sensor_msgs/msg/LaserScan",
            encoding="ros2msg",
            data=ts.generate_msgdef("sensor_msgs/msg/LaserScan", ros_version=2)[0].encode("utf-8"),
        )
        s_clock = writer.register_schema(
            name="rosgraph_msgs/msg/Clock",
            encoding="ros2msg",
            data=ts.generate_msgdef("rosgraph_msgs/msg/Clock", ros_version=2)[0].encode("utf-8"),
        )
        s_str = writer.register_schema(
            name="std_msgs/msg/String", encoding="ros2msg", data=b"string data\n"
        )

        # /tf_static with VOLATILE durability (triggers qos_volatile_static_topic)
        ch_tf_static = writer.register_channel(
            topic="/tf_static",
            message_encoding="cdr",
            schema_id=s_tf,
            metadata={"offered_qos_profiles": qos_volatile_numeric},
        )
        # /tf dynamic channel
        ch_tf = writer.register_channel(
            topic="/tf",
            message_encoding="cdr",
            schema_id=s_tf,
            metadata={"offered_qos_profiles": qos_volatile_numeric},
        )
        # /scan with RELIABLE + KEEP_LAST(1) and timing gap -> qos_reliable_shallow_sensor_gaps
        ch_scan = writer.register_channel(
            topic="/scan",
            message_encoding="cdr",
            schema_id=s_scan,
            metadata={"offered_qos_profiles": qos_shallow_reliable},
        )
        # /clock with a backward jump (triggers clock_backward_jump, epoch_count == 2)
        ch_clock = writer.register_channel(
            topic="/clock",
            message_encoding="cdr",
            schema_id=s_clock,
            metadata={"offered_qos_profiles": qos_best_effort_string},
        )
        # Duplicate MCAP channels on /mixed_topic with different QoS -> qos_mixed_profiles
        ch_mixed_1 = writer.register_channel(
            topic="/mixed_topic",
            message_encoding="cdr",
            schema_id=s_str,
            metadata={"offered_qos_profiles": qos_volatile_numeric},
        )
        ch_mixed_2 = writer.register_channel(
            topic="/mixed_topic",
            message_encoding="cdr",
            schema_id=s_str,
            metadata={"offered_qos_profiles": qos_best_effort_string},
        )

        pending: list[tuple[int, int, bytes]] = []

        # Write /tf_static disconnected component: camera_mount -> camera_optical
        static_raw = ts.serialize_cdr(
            _tf_msg(ts, [("camera_mount", "camera_optical", 0, 0.2)]),
            "tf2_msgs/msg/TFMessage",
        )
        pending.append((1_000_000_000, ch_tf_static, static_raw))

        # Write /tf with:
        # - odom -> base_link (with a 1.1s coverage gap!)
        # - ekf -> base_link overlapping temporally with odom -> base_link (parent conflict!)
        # - non-overlapping parent change: a1 -> sensor_aux then a2 -> sensor_aux
        tf_times = [
            1_000_000_000,
            1_100_000_000,
            1_200_000_000,
            2_300_000_000,  # 1.1s gap (> 0.5s and > 3 * 0.1s)
            2_400_000_000,
        ]
        for idx, t_ns in enumerate(tf_times):
            pairs = [("odom", "base_link", t_ns, idx * 0.1)]
            if idx in {1, 2}:
                pairs.append(("ekf", "base_link", t_ns, idx * 0.1))
            if idx == 0:
                pairs.append(("a1", "sensor_aux", t_ns, 0.0))
            if idx == 4:
                pairs.append(("a2", "sensor_aux", t_ns, 0.0))
            raw = ts.serialize_cdr(_tf_msg(ts, pairs), "tf2_msgs/msg/TFMessage")
            pending.append((t_ns, ch_tf, raw))

        # Write /scan at 10 Hz with a 0.6s gap AND mixed zero + non-zero header stamps!
        scan_stamps = [
            (1_000_000_000, 0),  # zero header stamp!
            (1_100_000_000, 1_100_000_000),
            (1_200_000_000, 1_200_000_000),
            (1_800_000_000, 1_800_000_000),  # 0.6s gap (> 1.5 * 0.1s threshold)
            (1_900_000_000, 1_900_000_000),
        ]
        for log_ns, hdr_ns in scan_stamps:
            raw = ts.serialize_cdr(_scan_msg(ts, hdr_ns), "sensor_msgs/msg/LaserScan")
            pending.append((log_ns, ch_scan, raw))

        # Write /clock with backward jump (10s -> 11s -> 2s -> 3s)
        clock_points = [
            (1_000_000_000, 10_000_000_000),
            (1_500_000_000, 11_000_000_000),
            (2_000_000_000, 2_000_000_000),
            (2_500_000_000, 3_000_000_000),
        ]
        for log_ns, clk_ns in clock_points:
            raw = ts.serialize_cdr(_clock_msg(ts, clk_ns), "rosgraph_msgs/msg/Clock")
            pending.append((log_ns, ch_clock, raw))

        msg_raw = ts.serialize_cdr(ts.types["std_msgs/msg/String"]("hello"), "std_msgs/msg/String")
        pending.append((1_000_000_000, ch_mixed_1, msg_raw))
        pending.append((1_500_000_000, ch_mixed_2, msg_raw))

        for log_ns, ch_id, raw in sorted(pending, key=lambda item: (item[0], item[1])):
            writer.add_message(channel_id=ch_id, log_time=log_ns, data=raw, publish_time=log_ns)
        writer.finish()

    configs = tmp_path / "configs"
    configs.mkdir()
    (configs / "profile.yaml").write_text(
        """pipeline:
  project_root: ..
analytics:
  expected_rates:
    - pattern: ^/scan$
      expected_rate_hz: 10.0
  domain_analyzers:
    enabled: true
""",
        encoding="utf-8",
    )
    (configs / "investigations.yaml").write_text(
        yaml.safe_dump(
            {
                "datasets": {
                    "ros2_mcap": {
                        "name": "ROS 2 MCAP Audit",
                        "input": mcap_path.name,
                        "profile": "configs/profile.yaml",
                        "role": "real_recording",
                        "purpose": "full audit test",
                        "source": "https://example.test",
                        "license": "test",
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    output = tmp_path / "bundles"
    metadata = evidence.build_bundle(tmp_path, "ros2_mcap", output)
    bundle = evidence.load_validated_bundle(tmp_path, output, "ros2_mcap")
    audit = evidence.tf_qos_audit_document(bundle.directory, bundle.metadata)
    _assert_valid_audit(audit)

    assert metadata["qos_applicability"] == "applicable"
    assert audit["audit_schema_version"] == AUDIT_SCHEMA_VERSION == 1

    # Verify clock.parquet epochs and clock_audit
    clock_df = pl.read_parquet(bundle.artifacts["clock"])
    assert clock_df["clock_epoch"].to_list() == [0, 0, 1, 1]
    assert audit["clock_audit"]["has_clock_topic"] is True
    assert audit["clock_audit"]["clock_topic"] == "/clock"
    assert audit["clock_audit"]["sample_count"] == 4
    assert audit["clock_audit"]["epoch_count"] == 2
    assert audit["clock_audit"]["backward_jump_count"] == 1
    assert "/scan" in audit["clock_audit"]["mixed_header_stamp_topics"]

    # Verify TF graph counts match domain_analysis helpers
    edge_pairs = {(e["parent_frame"], e["child_frame"]) for e in audit["tf_graph"]["edges"]}
    assert audit["tf_graph"]["component_count"] == _graph_component_count(edge_pairs)
    assert audit["tf_graph"]["cycle_count"] == _graph_cycle_count(edge_pairs)
    assert audit["tf_graph"]["component_count"] >= 2

    conflicts = {c["child_frame"]: c for c in audit["tf_graph"]["parent_conflicts"]}
    assert conflicts["base_link"]["temporally_overlapping"] is True
    assert conflicts["sensor_aux"]["temporally_overlapping"] is False

    # Verify all expected diagnostic rules fired
    findings_by_rule = {f["rule_id"]: f for f in audit["findings"]}
    expected_rules = {
        "tf_disconnected_components",
        "tf_parent_conflict",
        "tf_parent_change",
        "tf_coverage_gap",
        "qos_volatile_static_topic",
        "qos_mixed_profiles",
        "qos_reliable_shallow_sensor_gaps",
        "clock_backward_jump",
        "clock_mixed_header_stamps",
    }
    assert expected_rules.issubset(findings_by_rule)
    assert findings_by_rule["tf_parent_conflict"]["severity"] == "warn"
    assert findings_by_rule["tf_parent_change"]["severity"] == "info"
    assert findings_by_rule["tf_coverage_gap"]["start_s"] is not None
    assert findings_by_rule["tf_coverage_gap"]["end_s"] is not None
    assert findings_by_rule["clock_backward_jump"]["start_s"] is not None

    # Every QoS finding must state subscriber-side limitation honestly
    for finding in audit["findings"]:
        if finding["category"] == "qos":
            assert finding["observed_policy"]
            assert finding["expected_policy"]
            assert "subscriber" in finding["limitations"].lower()
            assert finding["recommended_check"]

    # Check warning summary counts exclude info findings (tf_parent_change)
    warn_or_err = [f for f in audit["findings"] if f["severity"] in {"warn", "error"}]
    assert audit["summary"]["total_warning_count"] == len(warn_or_err)
    assert audit["summary"]["qos_warning_count"] == 3
    assert audit["summary"]["clock_warning_count"] == 2


def test_ros2_sqlite_db3_qos_and_missing_qos_unknown_and_tf_cycle(tmp_path: Path) -> None:
    ts = get_typestore(Stores.ROS2_HUMBLE)

    # 1. SQLite3 bag with mixed QoS profiles on /map and a TF cycle (a -> b -> a)
    bag_dir = tmp_path / "db3_bag"
    with Rosbag2Writer(bag_dir, version=9, storage_plugin=StoragePlugin.SQLITE3) as writer:
        c_map = writer.add_connection(
            "/map",
            "std_msgs/msg/String",
            typestore=ts,
            offered_qos_profiles=[
                _ros2_qos(durability=QosDurability.VOLATILE, depth=5),
                _ros2_qos(durability=QosDurability.TRANSIENT_LOCAL, depth=1),
            ],
        )
        c_tf = writer.add_connection(
            "/tf",
            "tf2_msgs/msg/TFMessage",
            typestore=ts,
            offered_qos_profiles=[_ros2_qos()],
        )
        writer.write(
            c_map,
            1_000_000_000,
            ts.serialize_cdr(ts.types["std_msgs/msg/String"]("m"), "std_msgs/msg/String"),
        )
        cycle_msg = _tf_msg(
            ts,
            [
                ("frame_a", "frame_b", 1_000_000_000, 0.0),
                ("frame_b", "frame_a", 1_000_000_000, 0.0),
            ],
        )
        writer.write(
            c_tf,
            1_000_000_000,
            ts.serialize_cdr(cycle_msg, "tf2_msgs/msg/TFMessage"),
        )

    db3_file = next(bag_dir.glob("*.db3"))
    pipeline_cfg = PipelineConfig(
        input_roots=(db3_file,),
        output_root=tmp_path / "pipeline_out",
        excluded_directory_names=frozenset(),
        parquet_batch_size=100,
        analytics=AnalyticsConfig(
            rate_rules=(RateRule(r"^/scan$", 10.0),),
            domain=DomainAnalyticsConfig(enabled=True),
        ),
    )
    run_result = run_pipeline(pipeline_cfg)
    assert run_result["processed_count"] == 1
    analysis_dir = Path(run_result["results"][0]["output_path"])

    audit = run_tf_qos_audit(
        analysis_dir,
        {
            "dataset_id": "db3_standalone",
            "analysis_id": "a" * 32,
            "bag_id": run_result["results"][0]["bag_id"],
            "source_format": "rosbag2_sqlite3",
            "origin_ns": "1000000000",
        },
    )
    _assert_valid_audit(audit)
    assert audit["qos_audit"]["applicability"] == "applicable"
    rule_ids = {f["rule_id"] for f in audit["findings"]}
    assert "qos_volatile_static_topic" in rule_ids
    assert "qos_mixed_profiles" in rule_ids
    assert "tf_cycle" in rule_ids
    cycle_finding = next(f for f in audit["findings"] if f["rule_id"] == "tf_cycle")
    assert cycle_finding["severity"] == "error"
    assert audit["tf_graph"]["cycle_count"] >= 1

    # 2. SQLite3 bag with empty QoS profiles -> applicability == "unknown"
    empty_qos_dir = tmp_path / "db3_empty_qos"
    with Rosbag2Writer(empty_qos_dir, version=9, storage_plugin=StoragePlugin.SQLITE3) as writer:
        conn = writer.add_connection("/chatter", "std_msgs/msg/String", typestore=ts)
        writer.write(
            conn,
            1_000_000_000,
            ts.serialize_cdr(ts.types["std_msgs/msg/String"]("hi"), "std_msgs/msg/String"),
        )
    empty_db3 = next(empty_qos_dir.glob("*.db3"))
    # Clear offered_qos_profiles in SQLite topics table to simulate missing QoS metadata.
    with sqlite3.connect(empty_db3) as conn_sql:
        conn_sql.execute("UPDATE topics SET offered_qos_profiles = ''")
        conn_sql.commit()

    src = discover_bags([empty_db3])[0]
    scan_out = tmp_path / "scan_empty_qos"
    scan_bag(src, scan_out, batch_size=10, domain_config=DomainAnalyticsConfig(enabled=True))
    unknown_audit = run_tf_qos_audit(
        scan_out,
        {
            "dataset_id": "db3_unknown",
            "analysis_id": "b" * 32,
            "bag_id": src.bag_id,
            "source_format": src.format,
            "origin_ns": "1000000000",
        },
    )
    _assert_valid_audit(unknown_audit)
    assert unknown_audit["qos_audit"]["applicability"] == "unknown"
    assert unknown_audit["summary"]["qos_warning_count"] == 0


def test_parse_qos_profiles_single_namedtuple_qos_object() -> None:
    single = _ros2_qos(
        reliability=QosReliability.BEST_EFFORT,
        durability=QosDurability.TRANSIENT_LOCAL,
        history=QosHistory.KEEP_LAST,
        depth=7,
        liveliness=QosLiveliness.AUTOMATIC,
    )
    assert isinstance(single, tuple)
    profiles, status = parse_qos_profiles(single)
    assert status == "parsed"
    assert profiles == [
        {
            "reliability": "BEST_EFFORT",
            "durability": "TRANSIENT_LOCAL",
            "history": "KEEP_LAST",
            "depth": 7,
            "liveliness": "AUTOMATIC",
        }
    ]


def test_qos_shallow_sensor_uses_mean_rate_hz_for_non_standard_topic_name(tmp_path: Path) -> None:
    analysis_dir = tmp_path / "analysis"
    analysis_dir.mkdir()
    shallow_profile = json.dumps(
        [
            {
                "reliability": "RELIABLE",
                "durability": "VOLATILE",
                "history": "KEEP_LAST",
                "depth": 1,
                "liveliness": "AUTOMATIC",
            }
        ]
    )
    pl.DataFrame(
        [
            {
                "bag_id": "bag1",
                "connection_id": 1,
                "topic": "/velodyne_packets",
                "message_type": "velodyne_msgs/msg/VelodyneScan",
                "source_format": "rosbag2_mcap",
                "serialization_format": "cdr",
                "message_encoding": "cdr",
                "schema_encoding": "ros2msg",
                "offered_qos_profiles_json": shallow_profile,
                "qos_parse_status": "parsed",
                "caller_id": None,
                "latching": None,
            }
        ]
    ).write_parquet(analysis_dir / "connections.parquet")
    pl.DataFrame(
        [
            {
                "bag_id": "bag1",
                "topic": "/velodyne_packets",
                "message_count": 250,
                "mean_rate_hz": 25.0,
                "gap_event_count": 3,
                "max_inter_message_gap_s": 0.2,
                "status": "warn",
            }
        ]
    ).write_parquet(analysis_dir / "topic_health.parquet")

    audit = run_tf_qos_audit(
        analysis_dir,
        {
            "dataset_id": "velodyne_ds",
            "analysis_id": "1" * 32,
            "bag_id": "bag1",
            "source_format": "rosbag2_mcap",
            "origin_ns": "1000000000",
        },
    )
    _assert_valid_audit(audit)
    matches = [f for f in audit["findings"] if f["rule_id"] == "qos_reliable_shallow_sensor_gaps"]
    assert len(matches) == 1
    assert matches[0]["topic"] == "/velodyne_packets"
    assert "25.0 Hz" in matches[0]["detail"]


def test_qos_mixed_profiles_ignores_unknown_placeholder_connection(tmp_path: Path) -> None:
    analysis_dir = tmp_path / "analysis"
    analysis_dir.mkdir()
    parsed_profile = json.dumps(
        [
            {
                "reliability": "RELIABLE",
                "durability": "VOLATILE",
                "history": "KEEP_LAST",
                "depth": 10,
                "liveliness": "AUTOMATIC",
            }
        ]
    )
    unknown_profile = json.dumps(
        [
            {
                "reliability": "UNKNOWN",
                "durability": "UNKNOWN",
                "history": "UNKNOWN",
                "depth": None,
                "liveliness": "UNKNOWN",
            }
        ]
    )
    pl.DataFrame(
        [
            {
                "bag_id": "bag1",
                "connection_id": 1,
                "topic": "/telemetry",
                "message_type": "std_msgs/msg/String",
                "source_format": "rosbag2_mcap",
                "serialization_format": "cdr",
                "message_encoding": "cdr",
                "schema_encoding": "ros2msg",
                "offered_qos_profiles_json": parsed_profile,
                "qos_parse_status": "parsed",
                "caller_id": None,
                "latching": None,
            },
            {
                "bag_id": "bag1",
                "connection_id": 2,
                "topic": "/telemetry",
                "message_type": "std_msgs/msg/String",
                "source_format": "rosbag2_mcap",
                "serialization_format": "cdr",
                "message_encoding": "cdr",
                "schema_encoding": "ros2msg",
                "offered_qos_profiles_json": unknown_profile,
                "qos_parse_status": "unknown",
                "caller_id": None,
                "latching": None,
            },
        ]
    ).write_parquet(analysis_dir / "connections.parquet")

    audit = run_tf_qos_audit(
        analysis_dir,
        {
            "dataset_id": "mixed_unknown_ds",
            "analysis_id": "2" * 32,
            "bag_id": "bag1",
            "source_format": "rosbag2_mcap",
            "origin_ns": "1000000000",
        },
    )
    _assert_valid_audit(audit)
    topic_row = next(t for t in audit["qos_audit"]["topics"] if t["topic"] == "/telemetry")
    assert topic_row["qos_parse_status"] == "mixed"
    assert len(topic_row["profiles"]) == 1
    assert not any(f["rule_id"] == "qos_mixed_profiles" for f in audit["findings"])


def test_legacy_v1_source_format_fallback_and_non_dict_audit_guard(tmp_path: Path) -> None:
    import pytest

    # 1. Recover rosbag1 from summary.json when metadata & connections lack source_format
    analysis_ros1 = tmp_path / "legacy_ros1"
    analysis_ros1.mkdir()
    (analysis_ros1 / "summary.json").write_text(
        json.dumps({"bag_id": "legacy_bag", "source_format": "rosbag1"}),
        encoding="utf-8",
    )
    audit_ros1 = run_tf_qos_audit(
        analysis_ros1,
        {"dataset_id": "legacy_ros1", "analysis_id": "3" * 32, "origin_ns": "0"},
    )
    _assert_valid_audit(audit_ros1)
    assert audit_ros1["source_format"] == "rosbag1"
    assert audit_ros1["qos_audit"]["applicability"] == "not_applicable"
    assert audit_ros1["qos_audit"]["summary_label"] == "ROS 1 · DDS QoS not applicable"

    # 2. Unknown source_format must NOT claim "ROS 2 ..."
    analysis_unknown = tmp_path / "legacy_unknown"
    analysis_unknown.mkdir()
    audit_unknown = run_tf_qos_audit(
        analysis_unknown,
        {"dataset_id": "legacy_unknown", "analysis_id": "4" * 32, "origin_ns": "0"},
    )
    _assert_valid_audit(audit_unknown)
    assert audit_unknown["source_format"] == "unknown"
    assert audit_unknown["qos_audit"]["applicability"] == "unknown"
    assert (
        audit_unknown["qos_audit"]["summary_label"]
        == "Source format unknown · QoS metadata unavailable"
    )

    # 3. Non-dict JSON in tf_qos_audit.json raises ValueError cleanly
    bundle_dir = tmp_path / "bad_audit_bundle"
    bundle_dir.mkdir()
    (bundle_dir / "tf_qos_audit.json").write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid TF/QoS audit document"):
        evidence.tf_qos_audit_document(
            bundle_dir,
            {"dataset_id": "bad", "analysis_id": "5" * 32, "bundle_schema_version": 2},
        )


def test_relative_tf_static_and_multiclock_per_topic_stats(tmp_path: Path) -> None:
    import pytest

    analysis_dir = tmp_path / "multi_clock_analysis"
    domain_dir = analysis_dir / "domain_records"
    domain_dir.mkdir(parents=True)

    # Relative "tf_static" edge in transforms.parquet + VOLATILE QoS in connections.parquet
    pl.DataFrame(
        [
            {
                "bag_id": "bag1",
                "sequence": 0,
                "topic": "tf_static",
                "timestamp_ns": 1_000_000_000,
                "source_timestamp_ns": 0,
                "frame_id": "base_link",
                "child_frame_id": "lidar_link",
            }
        ]
    ).write_parquet(domain_dir / "transforms.parquet")
    pl.DataFrame(
        [
            {
                "bag_id": "bag1",
                "connection_id": 1,
                "topic": "tf_static",
                "message_type": "tf2_msgs/msg/TFMessage",
                "source_format": "rosbag2_mcap",
                "serialization_format": "cdr",
                "message_encoding": "cdr",
                "schema_encoding": "ros2msg",
                "offered_qos_profiles_json": json.dumps(
                    [
                        {
                            "reliability": "RELIABLE",
                            "durability": "VOLATILE",
                            "history": "KEEP_LAST",
                            "depth": 1,
                            "liveliness": "AUTOMATIC",
                        }
                    ]
                ),
                "qos_parse_status": "parsed",
                "caller_id": None,
                "latching": None,
            }
        ]
    ).write_parquet(analysis_dir / "connections.parquet")

    # Multi-clock:
    # - /robot_b/clock: 3 samples at 2 Hz (t=1.0, 1.5, 2.0), monotonic -> 0 jumps
    # - /robot_a/clock: 3 samples at 10 Hz (t=1.0, 1.1, 1.2), 1 backward jump
    #   (tie broken alphabetically to /robot_a/clock)
    # - /robot_c/clock: 2 samples at 1 Hz (t=1.0, 2.0), 1 backward jump
    pl.DataFrame(
        [
            {
                "bag_id": "bag1",
                "sequence": 0,
                "topic": "/robot_b/clock",
                "timestamp_ns": 1_000_000_000,
                "clock_ns": 10_000_000_000,
                "clock_epoch": 0,
            },
            {
                "bag_id": "bag1",
                "sequence": 1,
                "topic": "/robot_a/clock",
                "timestamp_ns": 1_000_000_000,
                "clock_ns": 5_000_000_000,
                "clock_epoch": 0,
            },
            {
                "bag_id": "bag1",
                "sequence": 2,
                "topic": "/robot_a/clock",
                "timestamp_ns": 1_100_000_000,
                "clock_ns": 6_000_000_000,
                "clock_epoch": 0,
            },
            {
                "bag_id": "bag1",
                "sequence": 3,
                "topic": "/robot_a/clock",
                "timestamp_ns": 1_200_000_000,
                "clock_ns": 1_000_000_000,  # backward jump on /robot_a/clock
                "clock_epoch": 1,
            },
            {
                "bag_id": "bag1",
                "sequence": 4,
                "topic": "/robot_b/clock",
                "timestamp_ns": 1_500_000_000,
                "clock_ns": 11_000_000_000,
                "clock_epoch": 0,
            },
            {
                "bag_id": "bag1",
                "sequence": 5,
                "topic": "/robot_b/clock",
                "timestamp_ns": 2_000_000_000,
                "clock_ns": 12_000_000_000,
                "clock_epoch": 0,
            },
            {
                "bag_id": "bag1",
                "sequence": 6,
                "topic": "/robot_c/clock",
                "timestamp_ns": 1_000_000_000,
                "clock_ns": 20_000_000_000,
                "clock_epoch": 0,
            },
            {
                "bag_id": "bag1",
                "sequence": 7,
                "topic": "/robot_c/clock",
                "timestamp_ns": 2_000_000_000,
                "clock_ns": 15_000_000_000,  # backward jump on /robot_c/clock
                "clock_epoch": 1,
            },
        ]
    ).write_parquet(domain_dir / "clock.parquet")

    audit = run_tf_qos_audit(
        analysis_dir,
        {
            "dataset_id": "multi_clock_ds",
            "analysis_id": "6" * 32,
            "bag_id": "bag1",
            "source_format": "rosbag2_mcap",
            "origin_ns": "1000000000",
        },
    )
    _assert_valid_audit(audit)

    # Relative "tf_static" is recognized as static TF edge AND flagged for VOLATILE static QoS
    assert audit["tf_graph"]["static_edge_count"] == 1
    assert audit["tf_graph"]["dynamic_edge_count"] == 0
    assert audit["tf_graph"]["edges"][0]["kind"] == "static"
    assert any(
        f["rule_id"] == "qos_volatile_static_topic" and f["topic"] == "tf_static"
        for f in audit["findings"]
    )

    # Deterministic primary clock topic (/robot_a/clock beats /robot_b/clock on 3-sample tie)
    clk = audit["clock_audit"]
    assert clk["has_clock_topic"] is True
    assert clk["clock_topic"] == "/robot_a/clock"
    assert clk["sample_count"] == 3
    assert clk["rate_hz"] == pytest.approx(10.0)
    assert clk["backward_jump_count"] == 1
    assert clk["epoch_count"] == 2

    # Separate backward jump findings emitted per topic (and none for monotonic /robot_b/clock)
    jump_findings = {
        f["topic"]: f for f in audit["findings"] if f["rule_id"] == "clock_backward_jump"
    }
    assert set(jump_findings.keys()) == {"/robot_a/clock", "/robot_c/clock"}


def test_mixed_static_and_dynamic_tf_samples_are_separated_per_kind(tmp_path: Path) -> None:
    import pytest

    analysis_dir = tmp_path / "mixed_tf_analysis"
    domain_dir = analysis_dir / "domain_records"
    domain_dir.mkdir(parents=True)

    # 1 /tf_static sample at t=0s + 4 regular 10 Hz /tf samples starting at t=10s
    # on map -> base_link.
    origin_ns = 1_000_000_000
    rows = [
        {
            "bag_id": "bag_mixed",
            "sequence": 0,
            "topic": "/tf_static",
            "timestamp_ns": origin_ns,
            "source_timestamp_ns": 0,
            "frame_id": "map",
            "child_frame_id": "base_link",
        }
    ]
    for i in range(4):
        ts_ns = origin_ns + 10_000_000_000 + i * 100_000_000
        rows.append(
            {
                "bag_id": "bag_mixed",
                "sequence": i + 1,
                "topic": "/tf",
                "timestamp_ns": ts_ns,
                "source_timestamp_ns": ts_ns,
                "frame_id": "map",
                "child_frame_id": "base_link",
            }
        )
    pl.DataFrame(rows).write_parquet(domain_dir / "transforms.parquet")

    audit = run_tf_qos_audit(
        analysis_dir,
        {
            "dataset_id": "mixed_tf_ds",
            "analysis_id": "7" * 32,
            "bag_id": "bag_mixed",
            "source_format": "rosbag2_mcap",
            "origin_ns": str(origin_ns),
        },
    )
    _assert_valid_audit(audit)

    tf_graph = audit["tf_graph"]
    assert tf_graph["static_edge_count"] == 1
    assert tf_graph["dynamic_edge_count"] == 1
    assert len(tf_graph["edges"]) == 2
    assert tf_graph["component_count"] == 1
    assert tf_graph["cycle_count"] == 0
    assert tf_graph["parent_conflicts"] == []

    edges_by_kind = {e["kind"]: e for e in tf_graph["edges"]}
    assert set(edges_by_kind.keys()) == {"static", "dynamic"}

    static_edge = edges_by_kind["static"]
    assert static_edge["topics"] == ["/tf_static"]
    assert static_edge["sample_count"] == 1
    assert static_edge["rate_hz"] is None
    assert static_edge["p95_gap_ms"] is None
    assert static_edge["max_gap_ms"] is None
    assert static_edge["header_skew_p95_ms"] is None
    assert static_edge["coverage_gap_count"] == 0
    assert static_edge["coverage_gaps"] == []

    dynamic_edge = edges_by_kind["dynamic"]
    assert dynamic_edge["topics"] == ["/tf"]
    assert dynamic_edge["sample_count"] == 4
    assert dynamic_edge["rate_hz"] == pytest.approx(10.0)
    assert dynamic_edge["coverage_gap_count"] == 0
    assert dynamic_edge["coverage_gaps"] == []
    assert not any(f["rule_id"] == "tf_coverage_gap" for f in audit["findings"])

    nodes_by_id = {n["frame_id"]: n for n in tf_graph["nodes"]}
    assert nodes_by_id["map"]["out_degree"] == 1
    assert nodes_by_id["base_link"]["in_degree"] == 1


def test_large_tf_graph_keeps_all_nodes_consistent_with_edges(tmp_path: Path) -> None:
    analysis_dir = tmp_path / "large_tf_analysis"
    domain_dir = analysis_dir / "domain_records"
    domain_dir.mkdir(parents=True)

    # 520 frames (root_frame + 519 child frames) -> exceeds old 500-node cap!
    origin_ns = 1_000_000_000
    rows = [
        {
            "bag_id": "bag_large",
            "sequence": i,
            "topic": "/tf_static",
            "timestamp_ns": origin_ns,
            "source_timestamp_ns": 0,
            "frame_id": "root_frame",
            "child_frame_id": f"child_{i:04d}",
        }
        for i in range(519)
    ]
    pl.DataFrame(rows).write_parquet(domain_dir / "transforms.parquet")

    audit = run_tf_qos_audit(
        analysis_dir,
        {
            "dataset_id": "large_tf_ds",
            "analysis_id": "8" * 32,
            "bag_id": "bag_large",
            "source_format": "rosbag2_mcap",
            "origin_ns": str(origin_ns),
        },
    )
    _assert_valid_audit(audit)

    tf_graph = audit["tf_graph"]
    node_ids = {node["frame_id"] for node in tf_graph["nodes"]}
    assert len(tf_graph["nodes"]) == 520
    assert len(node_ids) == 520
    assert audit["summary"]["tf_frame_count"] == 520
    for edge in tf_graph["edges"]:
        assert edge["parent_frame"] in node_ids
        assert edge["child_frame"] in node_ids
    for root_id in tf_graph["roots"]:
        assert root_id in node_ids
