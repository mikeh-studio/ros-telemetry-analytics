from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import polars as pl
import pytest
from rosbags.rosbag1 import Writer as Rosbag1Writer
from rosbags.rosbag2 import StoragePlugin
from rosbags.typesys import Stores, get_typestore

from ros_telemetry_analytics.discovery import discover_bags
from ros_telemetry_analytics.reader import _mcap_metadata, scan_bag

MESSAGES = [
    ("/camera/left/image_raw", "sensor_msgs/msg/Image", 1_000_000),
    ("/camera/right/image_raw", "sensor_msgs/msg/Image", 2_000_000),
    ("/tf", "tf2_msgs/msg/TFMessage", 3_000_000),
]


@pytest.mark.parametrize(
    ("storage_plugin", "suffix"),
    [(StoragePlugin.SQLITE3, ".db3"), (StoragePlugin.MCAP, ".mcap")],
)
def test_scan_supports_ros2_directory_and_standalone_file(
    tmp_path: Path,
    write_bag,
    storage_plugin: StoragePlugin,
    suffix: str,
) -> None:
    bag_dir = write_bag(tmp_path / "bag", MESSAGES, storage_plugin)
    directory_source = discover_bags([bag_dir])[0]
    directory_output = tmp_path / "directory-output"

    result = scan_bag(directory_source, directory_output, batch_size=2)

    assert result == {"message_count": 3, "topic_count": 3}
    assert pl.read_parquet(directory_output / "message_index.parquet").height == 3

    bag_file = next(bag_dir.glob(f"*{suffix}"))
    standalone_source = discover_bags([bag_file])[0]
    standalone_output = tmp_path / "standalone-output"
    standalone_result = scan_bag(standalone_source, standalone_output, batch_size=2)

    assert standalone_result == result
    assert pl.read_parquet(standalone_output / "topic_manifest.parquet")["message_count"].sum() == 3


def test_scan_supports_ros1_bag(tmp_path: Path) -> None:
    bag_path = tmp_path / "legacy.bag"
    typestore = get_typestore(Stores.ROS1_NOETIC)
    with Rosbag1Writer(bag_path) as writer:
        connection = writer.add_connection(
            "/camera/image_raw",
            "sensor_msgs/msg/Image",
            typestore=typestore,
        )
        writer.write(connection, 1_000_000, b"raw-message")

    source = discover_bags([bag_path])[0]
    result = scan_bag(source, tmp_path / "ros1-output", batch_size=10)

    assert source.format == "rosbag1"
    assert result == {"message_count": 1, "topic_count": 1}


def test_scan_preserves_zero_message_connections(tmp_path: Path, write_bag) -> None:
    bag_dir = write_bag(
        tmp_path / "bag",
        MESSAGES[:1],
        empty_topics=[("/camera/right/image_raw", "sensor_msgs/msg/Image")],
    )

    source = discover_bags([bag_dir])[0]
    output = tmp_path / "output"
    result = scan_bag(source, output, batch_size=10)
    manifest = pl.read_parquet(output / "topic_manifest.parquet")

    assert result == {"message_count": 1, "topic_count": 2}
    right = manifest.filter(pl.col("topic") == "/camera/right/image_raw").row(0, named=True)
    assert right["message_count"] == 0
    assert right["first_timestamp_ns"] is None


def test_mcap_metadata_falls_back_when_summary_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    channel = SimpleNamespace(
        id=7,
        topic="/camera/image_raw",
        schema_id=3,
        message_encoding="cdr",
        metadata={},
    )
    schema = SimpleNamespace(id=3, name="sensor_msgs/msg/Image")
    message = SimpleNamespace(log_time=12_000_000)

    class ReaderWithoutSummary:
        def get_summary(self):
            return None

        def iter_messages(self):
            return iter([(schema, channel, message)])

    monkeypatch.setattr(
        "ros_telemetry_analytics.reader.make_mcap_reader",
        lambda _input_file: ReaderWithoutSummary(),
    )
    source = tmp_path / "no-summary.mcap"
    source.touch()

    metadata = _mcap_metadata(source)

    assert metadata["rosbag2_bagfile_information"]["message_count"] == 1
    topic = metadata["rosbag2_bagfile_information"]["topics_with_message_count"][0]
    assert topic["message_count"] == 1
    assert topic["topic_metadata"]["name"] == "/camera/image_raw"


@pytest.mark.parametrize(
    ("storage_plugin", "suffix"),
    [(StoragePlugin.MCAP, ".mcap"), (StoragePlugin.SQLITE3, ".db3")],
)
def test_scan_reads_qos_connections_only_from_declared_bag_segments(
    tmp_path: Path,
    write_bag,
    storage_plugin: StoragePlugin,
    suffix: str,
) -> None:
    primary_dir = write_bag(
        tmp_path / "primary_bag",
        [("/camera/image_raw", "sensor_msgs/msg/Image", 1_000_000)],
        storage_plugin=storage_plugin,
    )
    extra_dir = write_bag(
        tmp_path / "extra_bag",
        [("/unrelated", "std_msgs/msg/String", 2_000_000)],
        storage_plugin=storage_plugin,
    )
    extra_file = next(extra_dir.glob(f"*{suffix}"))
    # Place an undeclared sibling segment inside primary_dir (not listed in metadata.yaml).
    (primary_dir / f"undeclared_sibling{suffix}").write_bytes(extra_file.read_bytes())

    source = discover_bags([primary_dir])[0]
    output = tmp_path / "output"
    scan_bag(source, output, batch_size=10)

    connections = pl.read_parquet(output / "connections.parquet")
    connection_topics = set(connections["topic"].to_list())
    assert "/camera/image_raw" in connection_topics
    assert "/unrelated" not in connection_topics


@pytest.mark.parametrize(
    ("storage_plugin", "suffix"),
    [(StoragePlugin.MCAP, ".mcap"), (StoragePlugin.SQLITE3, ".db3")],
)
def test_scan_resolves_metadata_segment_by_basename_matching_rosbags(
    tmp_path: Path,
    write_bag,
    storage_plugin: StoragePlugin,
    suffix: str,
) -> None:
    import yaml

    active_dir = write_bag(
        tmp_path / "active_bag",
        [("/active", "std_msgs/msg/String", 1_000_000)],
        storage_plugin=storage_plugin,
    )
    nested_dir = write_bag(
        tmp_path / "nested_bag",
        [("/nested_other", "std_msgs/msg/String", 2_000_000)],
        storage_plugin=storage_plugin,
    )
    active_file = next(active_dir.glob(f"*{suffix}"))
    nested_file = next(nested_dir.glob(f"*{suffix}"))

    # Place a nested archive/<basename> with different topics while keeping active_file
    # at bag root, and rewrite metadata.yaml to declare "archive/<basename>".
    archive_dir = active_dir / "archive"
    archive_dir.mkdir()
    (archive_dir / active_file.name).write_bytes(nested_file.read_bytes())

    metadata_path = active_dir / "metadata.yaml"
    meta = yaml.safe_load(metadata_path.read_text(encoding="utf-8"))
    meta["rosbag2_bagfile_information"]["relative_file_paths"] = [f"archive/{active_file.name}"]
    metadata_path.write_text(yaml.safe_dump(meta, sort_keys=False), encoding="utf-8")

    source = discover_bags([active_dir])[0]
    output = tmp_path / "output"
    scan_bag(source, output, batch_size=10)

    index_topics = set(pl.read_parquet(output / "message_index.parquet")["topic"].to_list())
    connection_topics = set(pl.read_parquet(output / "connections.parquet")["topic"].to_list())
    assert index_topics == {"/active"}
    assert connection_topics == {"/active"}
    assert "/nested_other" not in connection_topics
