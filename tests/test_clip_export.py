from __future__ import annotations

import io
import os
from pathlib import Path

import pytest
from mcap.reader import make_reader
from rosbags.rosbag1 import Writer as Ros1Writer
from rosbags.rosbag2 import StoragePlugin
from rosbags.typesys import Stores, get_typestore

from ros_telemetry_analytics.clip_export import ClipLimitError, export_incident_clip
from ros_telemetry_analytics.discovery import discover_bags
from ros_telemetry_analytics.reader import open_bag


def test_export_incident_clip_ros2_mcap_round_trip(tmp_path: Path, write_serialized_bag) -> None:
    typestore = get_typestore(Stores.ROS2_HUMBLE)
    StringMsg = typestore.types["std_msgs/msg/String"]

    base_ns = 10_000_000_000
    messages = [
        ("/chatter", StringMsg(data=f"chatter-{i}"), base_ns + i * 1_000_000_000) for i in range(10)
    ] + [
        ("/status", StringMsg(data=f"status-{i}"), base_ns + i * 1_000_000_000 + 500_000_000)
        for i in range(10)
    ]
    bag_dir = write_serialized_bag(tmp_path / "ros2_mcap_bag", messages, StoragePlugin.MCAP)
    mcap_file = next(bag_dir.glob("*.mcap"))

    # Window [14s, 15s] with pad_s=1.0 -> [13s, 16s]
    clip = export_incident_clip(
        mcap_file,
        start_ns=base_ns + 4_000_000_000,
        end_ns=base_ns + 5_000_000_000,
        pad_s=1.0,
    )

    assert clip.clip_start_ns == base_ns + 3_000_000_000
    assert clip.clip_end_ns == base_ns + 6_000_000_000
    assert clip.topic_count == 2
    # /chatter at 13, 14, 15, 16 (4 msgs); /status at 13.5, 14.5, 15.5 (3 msgs)
    assert clip.message_count == 7
    assert clip.filename.endswith(".mcap")

    # Verify with mcap.reader.make_reader
    reader = make_reader(io.BytesIO(clip.data))
    assert reader.get_header().profile == "ros2"
    summary = reader.get_summary()
    assert summary is not None
    assert summary.statistics is not None
    assert summary.statistics.message_count == 7
    mcap_records = list(reader.iter_messages())
    assert len(mcap_records) == 7
    for schema, channel, message in mcap_records:
        assert schema is not None
        assert schema.encoding == "ros2msg"
        assert b"string data" in schema.data
        assert channel.message_encoding == "cdr"
        assert clip.clip_start_ns <= message.log_time <= clip.clip_end_ns

    # Verify with open_bag (rosbags AnyReader)
    exported_path = tmp_path / "exported.mcap"
    exported_path.write_bytes(clip.data)
    (source,) = discover_bags([exported_path])
    with open_bag(source) as bag_reader:
        decoded = [
            (
                conn.topic,
                ts,
                bag_reader.deserialize(raw, conn.msgtype).data,
            )
            for conn, ts, raw in bag_reader.messages()
        ]
    assert len(decoded) == 7
    assert ("/chatter", base_ns + 3_000_000_000, "chatter-3") in decoded
    assert ("/chatter", base_ns + 6_000_000_000, "chatter-6") in decoded
    assert ("/status", base_ns + 4_500_000_000, "status-4") in decoded
    assert all(text != "chatter-2" and text != "chatter-7" for _, _, text in decoded)


def test_export_incident_clip_ros2_sqlite_round_trip(tmp_path: Path, write_serialized_bag) -> None:
    typestore = get_typestore(Stores.ROS2_HUMBLE)
    StringMsg = typestore.types["std_msgs/msg/String"]

    base_ns = 5_000_000_000
    bag_dir = write_serialized_bag(
        tmp_path / "ros2_db3_bag",
        [("/odom_note", StringMsg(data=f"o-{i}"), base_ns + i * 500_000_000) for i in range(6)],
        StoragePlugin.SQLITE3,
    )

    clip = export_incident_clip(
        bag_dir,
        start_ns=base_ns + 1_000_000_000,
        end_ns=base_ns + 1_500_000_000,
        pad_s=0.5,
    )
    assert clip.message_count == 4  # 0.5s, 1.0s, 1.5s, 2.0s offsets

    exported_path = tmp_path / "from_db3.mcap"
    exported_path.write_bytes(clip.data)
    (source,) = discover_bags([exported_path])
    with open_bag(source) as bag_reader:
        texts = [
            bag_reader.deserialize(raw, conn.msgtype).data
            for conn, _ts, raw in bag_reader.messages()
        ]
    assert texts == ["o-1", "o-2", "o-3", "o-4"]


def test_export_incident_clip_ros1_bag_uses_ros1_profile(tmp_path: Path) -> None:
    typestore = get_typestore(Stores.ROS1_NOETIC)
    StringMsg = typestore.types["std_msgs/msg/String"]
    bag_path = tmp_path / "legacy.bag"
    base_ns = 20_000_000_000

    with Ros1Writer(bag_path) as writer:
        conn = writer.add_connection("/chatter", "std_msgs/msg/String", typestore=typestore)
        for i in range(5):
            raw = typestore.serialize_ros1(StringMsg(data=f"ros1-{i}"), "std_msgs/msg/String")
            writer.write(conn, base_ns + i * 1_000_000_000, raw)

    clip = export_incident_clip(
        bag_path,
        start_ns=base_ns + 1_000_000_000,
        end_ns=base_ns + 2_000_000_000,
        pad_s=0.0,
    )
    assert clip.message_count == 2
    assert clip.topic_count == 1

    reader = make_reader(io.BytesIO(clip.data))
    assert reader.get_header().profile == "ros1"
    summary = reader.get_summary()
    assert summary is not None
    records = list(reader.iter_messages())
    assert len(records) == 2
    for schema, channel, message in records:
        assert schema is not None
        assert schema.name == "std_msgs/String"
        assert schema.encoding == "ros1msg"
        assert b"string data" in schema.data
        assert channel.message_encoding == "ros1"
        assert typestore.deserialize_ros1(message.data, "std_msgs/msg/String").data in {
            "ros1-1",
            "ros1-2",
        }


def test_export_incident_clip_topic_filter_and_zero_clamp(
    tmp_path: Path, write_serialized_bag
) -> None:
    typestore = get_typestore(Stores.ROS2_HUMBLE)
    StringMsg = typestore.types["std_msgs/msg/String"]
    bag_dir = write_serialized_bag(
        tmp_path / "filtered_bag",
        [
            ("/a", StringMsg(data="a"), 500_000_000),
            ("/b", StringMsg(data="b"), 600_000_000),
        ],
        StoragePlugin.MCAP,
    )

    clip = export_incident_clip(
        bag_dir,
        start_ns=500_000_000,
        end_ns=600_000_000,
        pad_s=2.0,
        topics={"/a"},
    )
    assert clip.clip_start_ns == 0
    assert clip.message_count == 1
    assert clip.topic_count == 1

    empty_clip = export_incident_clip(
        bag_dir,
        start_ns=500_000_000,
        end_ns=600_000_000,
        pad_s=0.0,
        topics={"/missing"},
    )
    assert empty_clip.message_count == 0
    assert empty_clip.topic_count == 0
    reader = make_reader(io.BytesIO(empty_clip.data))
    assert list(reader.iter_messages()) == []


def test_export_incident_clip_enforces_duration_and_byte_limits(
    tmp_path: Path, write_serialized_bag
) -> None:
    typestore = get_typestore(Stores.ROS2_HUMBLE)
    ByteArrayMsg = typestore.types["std_msgs/msg/ByteMultiArray"]
    Layout = typestore.types["std_msgs/msg/MultiArrayLayout"]
    import numpy as np

    payloads = [
        (
            "/blob",
            ByteArrayMsg(
                layout=Layout(dim=[], data_offset=0),
                data=np.frombuffer(os.urandom(8192), dtype=np.uint8),
            ),
            1_000_000_000 + i * 100_000_000,
        )
        for i in range(10)
    ]
    bag_dir = write_serialized_bag(tmp_path / "large_bag", payloads, StoragePlugin.MCAP)

    with pytest.raises(ClipLimitError, match="duration"):
        export_incident_clip(
            bag_dir,
            start_ns=1_000_000_000,
            end_ns=125_000_000_000,
            pad_s=0.0,
            max_duration_s=120.0,
        )

    with pytest.raises(ClipLimitError, match="size budget"):
        export_incident_clip(
            bag_dir,
            start_ns=1_000_000_000,
            end_ns=2_000_000_000,
            pad_s=0.0,
            max_bytes=4096,
        )


def test_export_incident_clip_validates_arguments(tmp_path: Path) -> None:
    missing = tmp_path / "nope.mcap"
    with pytest.raises(FileNotFoundError):
        export_incident_clip(missing, 0, 1_000_000_000)

    with pytest.raises(ValueError, match="start_ns"):
        export_incident_clip(missing, 2_000_000_000, 1_000_000_000)

    with pytest.raises(ValueError, match="pad_s"):
        export_incident_clip(missing, 0, 1_000_000_000, pad_s=-1.0)

    with pytest.raises(ValueError, match="pad_s"):
        export_incident_clip(missing, 0, 1_000_000_000, pad_s=31.0)


def test_export_incident_clip_synthesizes_missing_schema_handles_idl_and_preserves_connections(
    tmp_path: Path, monkeypatch, write_serialized_bag
) -> None:
    from types import SimpleNamespace

    from rosbags.interfaces import MessageDefinition, MessageDefinitionFormat

    from ros_telemetry_analytics import clip_export

    typestore = get_typestore(Stores.ROS2_HUMBLE)
    StringMsg = typestore.types["std_msgs/msg/String"]
    base_ns = 10_000_000_000
    bag_dir = write_serialized_bag(
        tmp_path / "ros2_db3_no_msgdef",
        [("/chatter", StringMsg(data="hello"), base_ns)],
        StoragePlugin.SQLITE3,
    )
    # Strip message_definitions from metadata.yaml to simulate older ROS 2 Humble/Foxy bags.
    metadata_path = bag_dir / "metadata.yaml"
    import yaml

    meta = yaml.safe_load(metadata_path.read_text(encoding="utf-8"))
    info = meta["rosbag2_bagfile_information"]
    info["version"] = 5
    info.pop("message_definitions", None)
    metadata_path.write_text(yaml.safe_dump(meta), encoding="utf-8")

    clip = export_incident_clip(bag_dir, start_ns=base_ns, end_ns=base_ns, pad_s=0.0)
    assert clip.message_count == 1
    reader = make_reader(io.BytesIO(clip.data))
    records = list(reader.iter_messages())
    assert len(records) == 1
    schema, _channel, _msg = records[0]
    assert schema is not None
    assert schema.encoding == "ros2msg"
    assert b"string data" in schema.data

    # Test IDL encoding, unknown msgtype fallback to schema_id=0, and distinct callerid channels.
    raw_string = typestore.serialize_cdr(StringMsg(data="hi"), "std_msgs/msg/String")
    conn_idl = SimpleNamespace(
        id=1,
        topic="/idl_topic",
        msgtype="custom_msgs/msg/Sample",
        msgdef=MessageDefinition(MessageDefinitionFormat.IDL, "module custom_msgs {};"),
        ext=SimpleNamespace(serialization_format="cdr"),
    )
    conn_unknown = SimpleNamespace(
        id=2,
        topic="/unknown_topic",
        msgtype="nonexistent_pkg/msg/Missing",
        msgdef=MessageDefinition(MessageDefinitionFormat.NONE, ""),
        ext=SimpleNamespace(serialization_format="cdr"),
    )

    class FakeReader:
        def __init__(self, connections, msgs):
            self.connections = connections
            self._msgs = msgs
            self.typestore = typestore

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def messages(self, **_kwargs):
            return iter(self._msgs)

    monkeypatch.setattr(
        clip_export,
        "open_bag",
        lambda _source: FakeReader(
            [conn_idl, conn_unknown],
            [(conn_idl, base_ns, raw_string), (conn_unknown, base_ns, raw_string)],
        ),
    )
    fake_clip = export_incident_clip(bag_dir, start_ns=base_ns, end_ns=base_ns, pad_s=0.0)
    fake_reader = make_reader(io.BytesIO(fake_clip.data))
    by_topic = {
        channel.topic: (schema, channel) for schema, channel, _ in fake_reader.iter_messages()
    }
    assert by_topic["/idl_topic"][0] is not None
    assert by_topic["/idl_topic"][0].encoding == "ros2idl"
    assert by_topic["/unknown_topic"][0] is None
    assert by_topic["/unknown_topic"][1].schema_id == 0

    # Test ROS 1 distinct /tf publishers with different callerids keep separate channels.
    monkeypatch.undo()
    ros1_ts = get_typestore(Stores.ROS1_NOETIC)
    Ros1String = ros1_ts.types["std_msgs/msg/String"]
    ros1_bag = tmp_path / "two_callers.bag"
    with Ros1Writer(ros1_bag) as writer:
        c1 = writer.add_connection(
            "/tf", "std_msgs/msg/String", typestore=ros1_ts, callerid="/pub_a"
        )
        c2 = writer.add_connection(
            "/tf", "std_msgs/msg/String", typestore=ros1_ts, callerid="/pub_b"
        )
        raw1 = ros1_ts.serialize_ros1(Ros1String(data="a"), "std_msgs/msg/String")
        raw2 = ros1_ts.serialize_ros1(Ros1String(data="b"), "std_msgs/msg/String")
        writer.write(c1, base_ns, raw1)
        writer.write(c2, base_ns + 1000, raw2)

    tf_clip = export_incident_clip(ros1_bag, start_ns=base_ns, end_ns=base_ns + 2000, pad_s=0.0)
    tf_reader = make_reader(io.BytesIO(tf_clip.data))
    summary = tf_reader.get_summary()
    assert summary is not None
    assert len(summary.channels) == 2
    caller_ids = {ch.metadata.get("callerid") for ch in summary.channels.values()}
    assert caller_ids == {"/pub_a", "/pub_b"}


def test_export_incident_clip_preserves_mcap_publish_time_and_sequence(tmp_path: Path) -> None:
    import yaml
    from mcap.writer import Writer as McapWriter

    typestore = get_typestore(Stores.ROS2_HUMBLE)
    StringMsg = typestore.types["std_msgs/msg/String"]
    payload_a = bytes(typestore.serialize_cdr(StringMsg(data="msg-100"), "std_msgs/msg/String"))
    payload_b = bytes(typestore.serialize_cdr(StringMsg(data="msg-200"), "std_msgs/msg/String"))
    base_ns = 50_000_000_000

    # 1. Standalone .mcap file with distinct publish_time and non-zero sequence number
    single_mcap = tmp_path / "custom_seq.mcap"
    with single_mcap.open("wb") as stream:
        writer = McapWriter(stream)
        writer.start(profile="ros2", library="test-writer")
        schema_id = writer.register_schema(
            name="std_msgs/msg/String",
            encoding="ros2msg",
            data=b"string data\n",
        )
        channel_id = writer.register_channel(
            topic="/chatter",
            message_encoding="cdr",
            schema_id=schema_id,
            metadata={"offered_qos_profiles": "reliable"},
        )
        writer.add_message(
            channel_id=channel_id,
            log_time=base_ns,
            data=payload_a,
            publish_time=base_ns - 3000,
            sequence=100,
        )
        writer.add_message(
            channel_id=channel_id,
            log_time=base_ns + 5_000_000_000,
            data=payload_b,
            publish_time=base_ns + 5_000_000_000 - 4000,
            sequence=200,
        )
        writer.finish()

    clip = export_incident_clip(single_mcap, start_ns=base_ns, end_ns=base_ns, pad_s=0.0)
    assert clip.message_count == 1
    assert clip.topic_count == 1
    records = list(make_reader(io.BytesIO(clip.data)).iter_messages())
    assert len(records) == 1
    schema, channel, message = records[0]
    assert schema is not None and schema.name == "std_msgs/msg/String"
    assert channel.metadata == {"offered_qos_profiles": "reliable"}
    assert message.log_time == base_ns
    assert message.publish_time == base_ns - 3000
    assert message.sequence == 100

    # 2. ROS 2 MCAP directory with multiple split files merged in monotonic log_time order
    bag_dir = tmp_path / "split_mcap_bag"
    bag_dir.mkdir()
    part_a = bag_dir / "split_mcap_bag_0.mcap"
    part_b = bag_dir / "split_mcap_bag_1.mcap"
    for part, log_t, pub_t, seq, data in (
        (part_a, base_ns + 2_000, base_ns - 1_000, 102, payload_b),
        (part_b, base_ns, base_ns - 3_000, 100, payload_a),
    ):
        with part.open("wb") as stream:
            writer = McapWriter(stream)
            writer.start(profile="ros2", library="test-writer")
            sid = writer.register_schema(
                name="std_msgs/msg/String",
                encoding="ros2msg",
                data=b"string data\n",
            )
            cid = writer.register_channel(
                topic="/chatter",
                message_encoding="cdr",
                schema_id=sid,
                metadata={"offered_qos_profiles": "reliable"},
            )
            writer.add_message(
                channel_id=cid,
                log_time=log_t,
                data=data,
                publish_time=pub_t,
                sequence=seq,
            )
            writer.finish()

    (bag_dir / "metadata.yaml").write_text(
        yaml.safe_dump(
            {
                "rosbag2_bagfile_information": {
                    "version": 5,
                    "storage_identifier": "mcap",
                    "relative_file_paths": [part_a.name, part_b.name],
                }
            }
        ),
        encoding="utf-8",
    )

    dir_clip = export_incident_clip(bag_dir, start_ns=base_ns, end_ns=base_ns + 10_000, pad_s=0.0)
    assert dir_clip.message_count == 2
    dir_records = list(make_reader(io.BytesIO(dir_clip.data)).iter_messages())
    assert [(m.log_time, m.publish_time, m.sequence) for _, _, m in dir_records] == [
        (base_ns, base_ns - 3_000, 100),
        (base_ns + 2_000, base_ns - 1_000, 102),
    ]

    part_b.rename(bag_dir / "unrelated.mcap")
    with pytest.raises(ValueError, match="Missing or duplicate MCAP segment"):
        export_incident_clip(bag_dir, base_ns, base_ns + 10_000, pad_s=0.0)


def test_export_incident_clip_decompresses_message_and_file_compressed_ros2_mcap(
    tmp_path: Path,
) -> None:
    import yaml
    import zstandard
    from mcap.writer import Writer as McapWriter

    typestore = get_typestore(Stores.ROS2_HUMBLE)
    string_type = typestore.types["std_msgs/msg/String"]
    base_ns = 1_700_000_000_000_000_000
    msg_payload = bytes(
        typestore.serialize_cdr(string_type(data="hello-compressed"), "std_msgs/msg/String")
    )
    compressed_payload = zstandard.ZstdCompressor().compress(msg_payload)

    # 1. ROS 2 MCAP directory with compression_mode: message (zstd)
    msg_dir = tmp_path / "msg_compressed_bag"
    msg_dir.mkdir()
    msg_seg = msg_dir / "msg_compressed_bag_0.mcap"
    with msg_seg.open("wb") as stream:
        writer = McapWriter(stream)
        writer.start(profile="ros2", library="test-writer")
        sid = writer.register_schema(
            name="std_msgs/msg/String",
            encoding="ros2msg",
            data=b"string data\n",
        )
        cid = writer.register_channel(
            topic="/chatter",
            message_encoding="cdr",
            schema_id=sid,
        )
        writer.add_message(
            channel_id=cid,
            log_time=base_ns,
            data=compressed_payload,
            publish_time=base_ns - 2500,
            sequence=77,
        )
        writer.finish()

    (msg_dir / "metadata.yaml").write_text(
        yaml.safe_dump(
            {
                "rosbag2_bagfile_information": {
                    "version": 5,
                    "storage_identifier": "mcap",
                    "compression_mode": "message",
                    "compression_format": "zstd",
                    "relative_file_paths": [msg_seg.name],
                }
            }
        ),
        encoding="utf-8",
    )

    msg_clip = export_incident_clip(msg_dir, base_ns, base_ns, pad_s=0.0)
    assert msg_clip.message_count == 1
    msg_records = list(make_reader(io.BytesIO(msg_clip.data)).iter_messages())
    assert len(msg_records) == 1
    _, _, exported_msg = msg_records[0]
    assert exported_msg.publish_time == base_ns - 2500
    assert exported_msg.sequence == 77
    decoded = typestore.deserialize_cdr(exported_msg.data, "std_msgs/msg/String")
    assert decoded.data == "hello-compressed"

    # 2. ROS 2 MCAP directory with compression_mode: file (zstd -> .mcap.zstd)
    file_dir = tmp_path / "file_compressed_bag"
    file_dir.mkdir()
    raw_buf = io.BytesIO()
    writer = McapWriter(raw_buf)
    writer.start(profile="ros2", library="test-writer")
    sid = writer.register_schema(
        name="std_msgs/msg/String",
        encoding="ros2msg",
        data=b"string data\n",
    )
    cid = writer.register_channel(
        topic="/chatter",
        message_encoding="cdr",
        schema_id=sid,
    )
    file_payload = bytes(
        typestore.serialize_cdr(string_type(data="hello-file-compressed"), "std_msgs/msg/String")
    )
    writer.add_message(
        channel_id=cid,
        log_time=base_ns + 1_000,
        data=file_payload,
        publish_time=base_ns - 500,
        sequence=88,
    )
    writer.finish()

    zstd_seg = file_dir / "file_compressed_bag_0.mcap.zstd"
    zstd_seg.write_bytes(zstandard.ZstdCompressor().compress(raw_buf.getvalue()))
    (file_dir / "metadata.yaml").write_text(
        yaml.safe_dump(
            {
                "rosbag2_bagfile_information": {
                    "version": 5,
                    "storage_identifier": "mcap",
                    "compression_mode": "file",
                    "compression_format": "zstd",
                    "relative_file_paths": [zstd_seg.name],
                }
            }
        ),
        encoding="utf-8",
    )

    file_clip = export_incident_clip(file_dir, base_ns, base_ns + 5_000, pad_s=0.0)
    assert file_clip.message_count == 1
    file_records = list(make_reader(io.BytesIO(file_clip.data)).iter_messages())
    assert len(file_records) == 1
    _, _, exported_file_msg = file_records[0]
    assert exported_file_msg.publish_time == base_ns - 500
    assert exported_file_msg.sequence == 88
    decoded_file = typestore.deserialize_cdr(exported_file_msg.data, "std_msgs/msg/String")
    assert decoded_file.data == "hello-file-compressed"


def test_export_incident_clip_handles_unindexed_and_non_repeated_schema_mcaps_bounded(
    tmp_path: Path,
) -> None:
    import tracemalloc

    from mcap.writer import Writer as McapWriter

    typestore = get_typestore(Stores.ROS2_HUMBLE)
    string_type = typestore.types["std_msgs/msg/String"]
    base_ns = 1_700_000_000_000_000_000
    payload = bytes(
        typestore.serialize_cdr(string_type(data="no-repeat-schema"), "std_msgs/msg/String")
    )

    # 1. MCAP written with repeat_schemas=False (summary omits schemas)
    no_repeat_mcap = tmp_path / "no_repeat_schemas.mcap"
    with no_repeat_mcap.open("wb") as stream:
        writer = McapWriter(stream, repeat_schemas=False)
        writer.start(profile="ros2", library="test-writer")
        sid = writer.register_schema(
            name="std_msgs/msg/String",
            encoding="ros2msg",
            data=b"string data\n",
        )
        cid = writer.register_channel(
            topic="/chatter",
            message_encoding="cdr",
            schema_id=sid,
        )
        writer.add_message(
            channel_id=cid,
            log_time=base_ns,
            data=payload,
            publish_time=base_ns - 1234,
            sequence=55,
        )
        writer.finish()

    clip = export_incident_clip(no_repeat_mcap, base_ns, base_ns, pad_s=0.0)
    assert clip.message_count == 1
    records = list(make_reader(io.BytesIO(clip.data)).iter_messages())
    assert len(records) == 1
    schema, _, message = records[0]
    assert schema is not None and schema.name == "std_msgs/msg/String"
    assert message.publish_time == base_ns - 1234
    assert message.sequence == 55
    assert typestore.deserialize_cdr(message.data, "std_msgs/msg/String").data == "no-repeat-schema"

    # 2. Unindexed (unchunked) large MCAP must fail fast on max_bytes without buffering the file
    unindexed_mcap = tmp_path / "unindexed_large.mcap"
    chunk_payload = b"X" * 16_384
    with unindexed_mcap.open("wb") as stream:
        writer = McapWriter(stream, use_chunking=False)
        writer.start(profile="ros2", library="test-writer")
        sid = writer.register_schema(
            name="std_msgs/msg/String",
            encoding="ros2msg",
            data=b"string data\n",
        )
        cid = writer.register_channel(
            topic="/big",
            message_encoding="cdr",
            schema_id=sid,
        )
        for i in range(256):  # ~4 MiB total
            writer.add_message(
                channel_id=cid,
                log_time=base_ns + i * 1_000_000,
                data=chunk_payload,
                publish_time=base_ns + i * 1_000_000,
                sequence=i,
            )
        writer.finish()

    tracemalloc.start()
    try:
        with pytest.raises(ClipLimitError, match="maximum size budget"):
            export_incident_clip(
                unindexed_mcap,
                base_ns,
                base_ns + 500_000_000,
                pad_s=0.0,
                max_bytes=8192,
            )
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 1_000_000  # strictly bounded well below the 4 MiB file size


def test_export_incident_clip_bounds_chunks_concatenated_zstd_truncated_frames_and_missing_schemas(
    tmp_path: Path,
) -> None:
    import struct
    import tracemalloc

    import yaml
    import zstandard
    from mcap.records import Opcode
    from mcap.writer import CompressionType
    from mcap.writer import Writer as McapWriter

    comp = zstandard.ZstdCompressor()

    # 1. Concatenated zstd frames + 4 MiB out-of-window message (both chunked and unchunked)
    for chunking in (True, False):
        bag_dir = tmp_path / f"concat_zstd_{chunking}"
        bag_dir.mkdir()
        seg = bag_dir / "seg.mcap.zstd"
        (bag_dir / "metadata.yaml").write_text(
            yaml.safe_dump(
                {
                    "rosbag2_bagfile_information": {
                        "version": 5,
                        "storage_identifier": "mcap",
                        "compression_mode": "file",
                        "compression_format": "zstd",
                        "relative_file_paths": [seg.name],
                    }
                }
            ),
            encoding="utf-8",
        )
        raw_buf = io.BytesIO()
        writer = McapWriter(raw_buf, use_chunking=chunking, compression=CompressionType.ZSTD)
        writer.start(profile="ros2")
        cid = writer.register_channel("/thing", "cdr", 0)
        writer.add_message(cid, 1, b"x" * (4 * 1024 * 1024), 1, 1)
        writer.add_message(cid, 2, b"hello", 2, 2)
        writer.finish()
        raw = raw_buf.getvalue()
        mid = len(raw) // 2
        seg.write_bytes(comp.compress(raw[:mid]) + comp.compress(raw[mid:]))

        tracemalloc.start()
        try:
            clip = export_incident_clip(bag_dir, 2, 2, max_bytes=8192, pad_s=0.0)
            _cur, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert clip.message_count == 1
        assert peak < 1_000_000

    # 2. Truncated Zstandard message frame must be rejected (not silently truncated)
    trunc_dir = tmp_path / "trunc_msg_bag"
    trunc_dir.mkdir()
    trunc_seg = trunc_dir / "trunc_0.mcap"
    truncated_zstd = comp.compress(b"123456789")[:-1]
    with trunc_seg.open("wb") as stream:
        writer = McapWriter(stream)
        writer.start(profile="ros2")
        cid = writer.register_channel("/chatter", "cdr", 0)
        writer.add_message(cid, 100, truncated_zstd, 100, 1)
        writer.finish()
    (trunc_dir / "metadata.yaml").write_text(
        yaml.safe_dump(
            {
                "rosbag2_bagfile_information": {
                    "version": 5,
                    "storage_identifier": "mcap",
                    "compression_mode": "message",
                    "compression_format": "zstd",
                    "relative_file_paths": [trunc_seg.name],
                }
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="incomplete zstd frame|Failed to decompress"):
        export_incident_clip(trunc_dir, 100, 100, pad_s=0.0)

    # 3. Missing nonzero schema ID in unchunked MCAP must fail instead of writing schema_id=0
    missing_schema_mcap = tmp_path / "missing_schema.mcap"
    buf = io.BytesIO()
    buf.write(b"\x89MCAP0\r\n")
    # Header record (profile="ros2", library="")
    hdr_body = struct.pack("<I", 4) + b"ros2" + struct.pack("<I", 0)
    buf.write(struct.pack("<BQ", Opcode.HEADER, len(hdr_body)) + hdr_body)
    # Channel record referencing missing schema_id=99
    topic_b = b"/bad"
    enc_b = b"cdr"
    ch_body = (
        struct.pack("<HH", 1, 99)
        + struct.pack("<I", len(topic_b))
        + topic_b
        + struct.pack("<I", len(enc_b))
        + enc_b
        + struct.pack("<I", 0)
    )
    buf.write(struct.pack("<BQ", Opcode.CHANNEL, len(ch_body)) + ch_body)
    # Message record on channel 1
    msg_body = struct.pack("<HIQQ", 1, 1, 100, 100) + b"abc"
    buf.write(struct.pack("<BQ", Opcode.MESSAGE, len(msg_body)) + msg_body)
    buf.write(struct.pack("<BQ", Opcode.DATA_END, 4) + struct.pack("<I", 0))
    buf.write(struct.pack("<BQ", Opcode.FOOTER, 20) + struct.pack("<QQI", 0, 0, 0))
    buf.write(b"\x89MCAP0\r\n")
    missing_schema_mcap.write_bytes(buf.getvalue())

    with pytest.raises(ValueError, match="missing schema id 99"):
        export_incident_clip(missing_schema_mcap, 100, 100, pad_s=0.0)

    # 4. Overlapping message-compressed segments decompress lazily after heapq.merge
    multi_dir = tmp_path / "multi_msg_compressed"
    multi_dir.mkdir()
    rel_paths: list[str] = []
    big_compressed = comp.compress(b"B" * (512 * 1024))
    small_compressed = comp.compress(b"ok")
    for idx in range(16):
        seg_name = f"seg_{idx:02d}.mcap"
        rel_paths.append(seg_name)
        with (multi_dir / seg_name).open("wb") as stream:
            writer = McapWriter(stream)
            writer.start(profile="ros2")
            cid = writer.register_channel("/data", "cdr", 0)
            writer.add_message(
                cid,
                1000 + idx,
                small_compressed if idx == 0 else big_compressed,
                1000 + idx,
                idx,
            )
            writer.finish()
    (multi_dir / "metadata.yaml").write_text(
        yaml.safe_dump(
            {
                "rosbag2_bagfile_information": {
                    "version": 5,
                    "storage_identifier": "mcap",
                    "compression_mode": "message",
                    "compression_format": "zstd",
                    "relative_file_paths": rel_paths,
                }
            }
        ),
        encoding="utf-8",
    )
    tracemalloc.start()
    try:
        clip = export_incident_clip(multi_dir, 1000, 1000, max_bytes=16_384, pad_s=0.0)
        _cur, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert clip.message_count == 1
    assert peak < 1_000_000  # must not eagerly decompress all 16 segments (8 MiB)


def test_export_incident_clip_rejects_truncated_data_chunks_multi_zstd_and_bounds_schemas_and_fds(
    tmp_path: Path,
) -> None:
    import resource
    import struct
    import tracemalloc

    import yaml
    import zstandard
    from mcap.records import Opcode
    from mcap.writer import CompressionType
    from mcap.writer import Writer as McapWriter

    comp = zstandard.ZstdCompressor()

    # 1. Truncated unindexed MCAP (missing DATA_END) must raise ValueError.
    trunc_mcap = tmp_path / "truncated_data.mcap"
    buf = io.BytesIO()
    buf.write(b"\x89MCAP0\r\n")
    hdr_body = struct.pack("<I", 4) + b"ros2" + struct.pack("<I", 0)
    buf.write(struct.pack("<BQ", Opcode.HEADER, len(hdr_body)) + hdr_body)
    topic_b, enc_b = b"/ch", b"cdr"
    ch_body = (
        struct.pack("<HH", 1, 0)
        + struct.pack("<I", len(topic_b))
        + topic_b
        + struct.pack("<I", len(enc_b))
        + enc_b
        + struct.pack("<I", 0)
    )
    buf.write(struct.pack("<BQ", Opcode.CHANNEL, len(ch_body)) + ch_body)
    msg_body = struct.pack("<HIQQ", 1, 1, 100, 100) + b"first"
    buf.write(struct.pack("<BQ", Opcode.MESSAGE, len(msg_body)) + msg_body)
    trunc_mcap.write_bytes(buf.getvalue())
    with pytest.raises(ValueError, match="missing DATA_END"):
        export_incident_clip(trunc_mcap, 100, 100, pad_s=0.0)

    # 2. Truncated zstd MCAP chunk (declared uncompressed_size > actual bytes) must raise.
    trunc_chunk_mcap = tmp_path / "truncated_chunk.mcap"
    cbuf = io.BytesIO()
    cbuf.write(b"\x89MCAP0\r\n")
    cbuf.write(struct.pack("<BQ", Opcode.HEADER, len(hdr_body)) + hdr_body)
    # Chunk declares 106 uncompressed bytes, but compressed payload is an empty zstd frame (0 bytes)
    empty_zstd = comp.compress(b"")
    comp_name = b"zstd"
    chunk_body = (
        struct.pack("<QQQII", 100, 100, 106, 0, len(comp_name))
        + comp_name
        + struct.pack("<Q", len(empty_zstd))
        + empty_zstd
    )
    cbuf.write(struct.pack("<BQ", Opcode.CHUNK, len(chunk_body)) + chunk_body)
    cbuf.write(struct.pack("<BQ", Opcode.DATA_END, 4) + struct.pack("<I", 0))
    cbuf.write(struct.pack("<BQ", Opcode.FOOTER, 20) + struct.pack("<QQI", 0, 0, 0))
    cbuf.write(b"\x89MCAP0\r\n")
    trunc_chunk_mcap.write_bytes(cbuf.getvalue())
    with pytest.raises(ValueError, match="Truncated or mismatched zstd MCAP chunk"):
        export_incident_clip(trunc_chunk_mcap, 100, 100, pad_s=0.0)

    # 3. Concatenated zstd message frame where second frame is truncated must be rejected
    concat_trunc_dir = tmp_path / "concat_trunc_msg"
    concat_trunc_dir.mkdir()
    concat_seg = concat_trunc_dir / "seg_0.mcap"
    bad_concat = comp.compress(b"abc") + comp.compress(b"def")[:-1]
    with concat_seg.open("wb") as stream:
        writer = McapWriter(stream)
        writer.start(profile="ros2")
        cid = writer.register_channel("/ch", "cdr", 0)
        writer.add_message(cid, 100, bad_concat, 100, 1)
        writer.finish()
    (concat_trunc_dir / "metadata.yaml").write_text(
        yaml.safe_dump(
            {
                "rosbag2_bagfile_information": {
                    "version": 5,
                    "storage_identifier": "mcap",
                    "compression_mode": "message",
                    "compression_format": "zstd",
                    "relative_file_paths": [concat_seg.name],
                }
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="incomplete zstd frame|Failed to decompress"):
        export_incident_clip(concat_trunc_dir, 100, 100, pad_s=0.0)

    # 4. Twelve 1 MiB unrelated schemas in a file-compressed MCAP must not allocate 12 MiB
    many_schemas_dir = tmp_path / "many_schemas"
    many_schemas_dir.mkdir()
    many_seg = many_schemas_dir / "seg.mcap.zstd"
    sbuf = io.BytesIO()
    sw = McapWriter(sbuf, use_chunking=False, compression=CompressionType.ZSTD)
    sw.start(profile="ros2")
    big_schema = b"A" * (1024 * 1024)
    for idx in range(12):
        sw.register_schema(f"pkg/msg/Big{idx}", "ros2msg", big_schema)
    cid = sw.register_channel("/tiny", "cdr", 0)
    sw.add_message(cid, 100, b"hello", 100, 1)
    sw.finish()
    many_seg.write_bytes(comp.compress(sbuf.getvalue()))
    (many_schemas_dir / "metadata.yaml").write_text(
        yaml.safe_dump(
            {
                "rosbag2_bagfile_information": {
                    "version": 5,
                    "storage_identifier": "mcap",
                    "compression_mode": "file",
                    "compression_format": "zstd",
                    "relative_file_paths": [many_seg.name],
                }
            }
        ),
        encoding="utf-8",
    )
    tracemalloc.start()
    try:
        clip = export_incident_clip(many_schemas_dir, 100, 100, max_bytes=8192, pad_s=0.0)
        _cur, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert clip.message_count == 1
    assert peak < 1_000_000

    # 5. Closing file-compressed segments immediately avoids FD exhaustion across 40 segments
    fd_dir = tmp_path / "many_zstd_segments"
    fd_dir.mkdir()
    tiny_buf = io.BytesIO()
    tw = McapWriter(tiny_buf, use_chunking=False)
    tw.start(profile="ros2")
    tcid = tw.register_channel("/hello", "cdr", 0)
    tw.add_message(tcid, 100, b"hi", 100, 1)
    tw.finish()
    compressed_tiny = comp.compress(tiny_buf.getvalue())
    seg_names = [f"seg_{i:02d}.mcap.zstd" for i in range(40)]
    for name in seg_names:
        (fd_dir / name).write_bytes(compressed_tiny)
    (fd_dir / "metadata.yaml").write_text(
        yaml.safe_dump(
            {
                "rosbag2_bagfile_information": {
                    "version": 5,
                    "storage_identifier": "mcap",
                    "compression_mode": "file",
                    "compression_format": "zstd",
                    "relative_file_paths": seg_names,
                }
            }
        ),
        encoding="utf-8",
    )
    import gc

    gc.collect()
    probe_fd = os.open(os.devnull, os.O_RDONLY)
    os.close(probe_fd)
    soft_fd, hard_fd = resource.getrlimit(resource.RLIMIT_NOFILE)
    target_limit = min(soft_fd, probe_fd + 16)
    try:
        if soft_fd > target_limit:
            resource.setrlimit(resource.RLIMIT_NOFILE, (target_limit, hard_fd))
        fd_clip = export_incident_clip(fd_dir, 100, 101, pad_s=0.0)
    finally:
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft_fd, hard_fd))
    assert fd_clip.message_count == 40


def test_export_incident_clip_interns_schemas_separates_channel_budget_and_checks_data_end(
    tmp_path: Path,
) -> None:
    import struct
    import tracemalloc

    import yaml
    import zstandard
    from mcap.records import Opcode
    from mcap.writer import Writer as McapWriter

    comp = zstandard.ZstdCompressor()

    # 1. Cross-segment identical 500 KB schemas are interned across 20 file-compressed segments
    shared_dir = tmp_path / "shared_schemas"
    shared_dir.mkdir()
    big_schema = b"X" * (500 * 1024)
    seg_names: list[str] = []
    for idx in range(20):
        buf = io.BytesIO()
        w = McapWriter(buf, use_chunking=False)
        w.start(profile="ros2")
        sid = w.register_schema("pkg/msg/Shared", "ros2msg", big_schema)
        cid = w.register_channel("/shared", "cdr", sid)
        w.add_message(cid, 100 + idx, b"ok", 100 + idx, idx)
        w.finish()
        name = f"seg_{idx:02d}.mcap.zstd"
        seg_names.append(name)
        (shared_dir / name).write_bytes(comp.compress(buf.getvalue()))
    (shared_dir / "metadata.yaml").write_text(
        yaml.safe_dump(
            {
                "rosbag2_bagfile_information": {
                    "version": 5,
                    "storage_identifier": "mcap",
                    "compression_mode": "file",
                    "compression_format": "zstd",
                    "relative_file_paths": seg_names,
                }
            }
        ),
        encoding="utf-8",
    )
    tracemalloc.start()
    try:
        shared_clip = export_incident_clip(shared_dir, 100, 120, max_bytes=1024 * 1024, pad_s=0.0)
        _cur, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert shared_clip.message_count == 20
    assert peak < 3 * 1024 * 1024  # nowhere near 20 * 500 KB = 10 MB

    # 2. Unrelated schemas preceding channel & repeated schema IDs do not block valid clip
    ordered_mcap = tmp_path / "schemas_before_channel.mcap"
    obuf = io.BytesIO()
    obuf.write(b"\x89MCAP0\r\n")
    hdr_body = struct.pack("<I", 4) + b"ros2" + struct.pack("<I", 0)
    obuf.write(struct.pack("<BQ", Opcode.HEADER, len(hdr_body)) + hdr_body)

    def _schema_rec(sid: int, name: bytes, data: bytes) -> bytes:
        enc = b"ros2msg"
        body = (
            struct.pack("<H", sid)
            + struct.pack("<I", len(name))
            + name
            + struct.pack("<I", len(enc))
            + enc
            + struct.pack("<I", len(data))
            + data
        )
        return struct.pack("<BQ", Opcode.SCHEMA, len(body)) + body

    for i in range(1, 35):
        obuf.write(_schema_rec(i, f"pkg/msg/Unrelated{i}".encode(), b"Z" * 10_000))
    # Valid schema id 99 repeated twice (must not evict itself or charge twice)
    s99 = _schema_rec(99, b"pkg/msg/Used", b"A" * 4000)
    obuf.write(s99)
    obuf.write(s99)
    topic_b, enc_b = b"/used", b"cdr"
    ch_body = (
        struct.pack("<HH", 1, 99)
        + struct.pack("<I", len(topic_b))
        + topic_b
        + struct.pack("<I", len(enc_b))
        + enc_b
        + struct.pack("<I", 0)
    )
    obuf.write(struct.pack("<BQ", Opcode.CHANNEL, len(ch_body)) + ch_body)
    msg_body = struct.pack("<HIQQ", 1, 1, 100, 100) + b"hi"
    obuf.write(struct.pack("<BQ", Opcode.MESSAGE, len(msg_body)) + msg_body)
    obuf.write(struct.pack("<BQ", Opcode.DATA_END, 4) + struct.pack("<I", 0))
    obuf.write(struct.pack("<BQ", Opcode.FOOTER, 20) + struct.pack("<QQI", 0, 0, 0))
    obuf.write(b"\x89MCAP0\r\n")
    ordered_mcap.write_bytes(obuf.getvalue())

    clip = export_incident_clip(ordered_mcap, 100, 100, max_bytes=8192, pad_s=0.0)
    assert clip.message_count == 1

    # 3. Truncated DATA_END (header present, 4-byte CRC missing) must be rejected
    trunc_de_mcap = tmp_path / "trunc_data_end.mcap"
    tbuf = io.BytesIO()
    tbuf.write(b"\x89MCAP0\r\n")
    tbuf.write(struct.pack("<BQ", Opcode.HEADER, len(hdr_body)) + hdr_body)
    ch0 = (
        struct.pack("<HH", 1, 0)
        + struct.pack("<I", len(topic_b))
        + topic_b
        + struct.pack("<I", len(enc_b))
        + enc_b
        + struct.pack("<I", 0)
    )
    tbuf.write(struct.pack("<BQ", Opcode.CHANNEL, len(ch0)) + ch0)
    tbuf.write(struct.pack("<BQ", Opcode.MESSAGE, len(msg_body)) + msg_body)
    tbuf.write(struct.pack("<BQ", Opcode.DATA_END, 4))  # missing 4-byte CRC!
    trunc_de_mcap.write_bytes(tbuf.getvalue())
    with pytest.raises(ValueError, match="Unexpected EOF"):
        export_incident_clip(trunc_de_mcap, 100, 100, pad_s=0.0)

    # 4. Unrelated 20 MiB schema under default 64 MiB limit is skipped before allocation
    huge_schema_dir = tmp_path / "huge_unrelated_schema"
    huge_schema_dir.mkdir()
    huge_seg = huge_schema_dir / "seg.mcap.zstd"
    hbuf = io.BytesIO()
    hw = McapWriter(hbuf, use_chunking=False)
    hw.start(profile="ros2")
    hw.register_schema("pkg/msg/Huge", "ros2msg", b"H" * (20 * 1024 * 1024))
    hcid = hw.register_channel("/small", "cdr", 0)
    hw.add_message(hcid, 100, b"ok", 100, 1)
    hw.finish()
    huge_seg.write_bytes(comp.compress(hbuf.getvalue()))
    (huge_schema_dir / "metadata.yaml").write_text(
        yaml.safe_dump(
            {
                "rosbag2_bagfile_information": {
                    "version": 5,
                    "storage_identifier": "mcap",
                    "compression_mode": "file",
                    "compression_format": "zstd",
                    "relative_file_paths": [huge_seg.name],
                }
            }
        ),
        encoding="utf-8",
    )
    tracemalloc.start()
    try:
        huge_clip = export_incident_clip(huge_schema_dir, 100, 100, pad_s=0.0)
        _cur, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert huge_clip.message_count == 1
    assert peak < 2 * 1024 * 1024  # skipped before reading 20 MiB body

    # 5. Identical 140 KB channel across two segments succeeds under 8 KiB (unused) & 200 KB (used)
    dup_ch_dir = tmp_path / "dup_big_channel"
    dup_ch_dir.mkdir()
    big_meta = {"blob": "M" * (140 * 1024)}
    dup_names: list[str] = []
    for idx in range(2):
        dbuf = io.BytesIO()
        dw = McapWriter(dbuf, use_chunking=False)
        dw.start(profile="ros2")
        dcid = dw.register_channel("/meta", "cdr", 0, metadata=big_meta)
        ocid = dw.register_channel("/other", "cdr", 0)
        dw.add_message(dcid, 100 + idx, b"hi", 100 + idx, idx)
        dw.add_message(ocid, 200 + idx, b"ok", 200 + idx, idx)
        dw.finish()
        name = f"seg_{idx}.mcap.zstd"
        dup_names.append(name)
        (dup_ch_dir / name).write_bytes(comp.compress(dbuf.getvalue()))
    (dup_ch_dir / "metadata.yaml").write_text(
        yaml.safe_dump(
            {
                "rosbag2_bagfile_information": {
                    "version": 5,
                    "storage_identifier": "mcap",
                    "compression_mode": "file",
                    "compression_format": "zstd",
                    "relative_file_paths": dup_names,
                }
            }
        ),
        encoding="utf-8",
    )
    assert export_incident_clip(dup_ch_dir, 200, 200, max_bytes=8192, pad_s=0.0).message_count == 1
    assert (
        export_incident_clip(dup_ch_dir, 100, 101, max_bytes=200_000, pad_s=0.0).message_count == 2
    )

    # 6. Unused schemas from segment 1 are freed before scanning segment 2
    two_seg_dir = tmp_path / "release_unused_schemas"
    two_seg_dir.mkdir()
    two_names: list[str] = []
    for seg_idx in range(2):
        sbuf = io.BytesIO()
        sw = McapWriter(sbuf, use_chunking=False)
        sw.start(profile="ros2")
        for i in range(19):
            sw.register_schema(
                f"pkg/msg/Unused_{seg_idx}_{i}",
                "ros2msg",
                f"{seg_idx}-{i}-".encode() + b"U" * 7000,
            )
        if seg_idx == 1:
            used_sid = sw.register_schema("pkg/msg/Selected", "ros2msg", b"S" * 4000)
            used_cid = sw.register_channel("/selected", "cdr", used_sid)
            sw.add_message(used_cid, 200, b"ok", 200, 1)
        sw.finish()
        name = f"seg_{seg_idx}.mcap.zstd"
        two_names.append(name)
        (two_seg_dir / name).write_bytes(comp.compress(sbuf.getvalue()))
    (two_seg_dir / "metadata.yaml").write_text(
        yaml.safe_dump(
            {
                "rosbag2_bagfile_information": {
                    "version": 5,
                    "storage_identifier": "mcap",
                    "compression_mode": "file",
                    "compression_format": "zstd",
                    "relative_file_paths": two_names,
                }
            }
        ),
        encoding="utf-8",
    )
    two_clip = export_incident_clip(two_seg_dir, 200, 200, max_bytes=8192, pad_s=0.0)
    assert two_clip.message_count == 1

    # 7. Identical 7 KB schemas under 40 distinct IDs within one segment share one budget charge
    dup_ids_mcap = tmp_path / "identical_schemas_distinct_ids.mcap"
    ibuf = io.BytesIO()
    ibuf.write(b"\x89MCAP0\r\n")
    ibuf.write(struct.pack("<BQ", Opcode.HEADER, len(hdr_body)) + hdr_body)
    same_body = b"D" * 7000
    for sid in range(1, 41):
        ibuf.write(_schema_rec(sid, b"pkg/msg/Same", same_body))
    ch40 = (
        struct.pack("<HH", 1, 40)
        + struct.pack("<I", len(topic_b))
        + topic_b
        + struct.pack("<I", len(enc_b))
        + enc_b
        + struct.pack("<I", 0)
    )
    ibuf.write(struct.pack("<BQ", Opcode.CHANNEL, len(ch40)) + ch40)
    ibuf.write(struct.pack("<BQ", Opcode.MESSAGE, len(msg_body)) + msg_body)
    ibuf.write(struct.pack("<BQ", Opcode.DATA_END, 4) + struct.pack("<I", 0))
    ibuf.write(struct.pack("<BQ", Opcode.FOOTER, 20) + struct.pack("<QQI", 0, 0, 0))
    ibuf.write(b"\x89MCAP0\r\n")
    dup_ids_mcap.write_bytes(ibuf.getvalue())

    assert (
        export_incident_clip(dup_ids_mcap, 100, 100, max_bytes=8192, pad_s=0.0).message_count == 1
    )

    # 8. 60 identical 500 KB schemas under distinct IDs stay bounded in memory (canonical key reuse)
    many_dup_ids_mcap = tmp_path / "many_identical_large_schemas.mcap"
    mbuf = io.BytesIO()
    mw = McapWriter(mbuf, use_chunking=False, repeat_schemas=False, repeat_channels=False)
    mw.start(profile="ros2")
    for _ in range(60):
        mw.register_schema("pkg/msg/SameLarge", "ros2msg", b"D" * (512 * 1024))
    mcid = mw.register_channel("/used", "cdr", 1)
    mw.add_message(mcid, 100, b"hi", 100, 1)
    mw.finish()
    many_dup_ids_mcap.write_bytes(mbuf.getvalue())

    tracemalloc.start()
    try:
        dup_large_clip = export_incident_clip(
            many_dup_ids_mcap, 100, 100, max_bytes=1024 * 1024, pad_s=0.0
        )
        _cur, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert dup_large_clip.message_count == 1
    assert peak < 6 * 1024 * 1024  # nowhere near 60 * 512 KB = 30 MB
