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
