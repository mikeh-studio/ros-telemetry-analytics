from __future__ import annotations

import json
import sqlite3
import tempfile
from collections import Counter
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pyarrow as pa
import pyarrow.parquet as pq
import yaml
from mcap.reader import make_reader as make_mcap_reader
from rosbags.highlevel import AnyReader
from rosbags.typesys import Stores, get_typestore

from ros_telemetry_analytics.config import DomainAnalyticsConfig
from ros_telemetry_analytics.discovery import _source_files
from ros_telemetry_analytics.domain import DomainRecordWriter
from ros_telemetry_analytics.models import BagSource

DEFAULT_TYPESTORE = get_typestore(Stores.ROS2_HUMBLE)
MESSAGE_INDEX_SCHEMA = pa.schema(
    [
        ("bag_id", pa.string()),
        ("sequence", pa.int64()),
        ("topic", pa.string()),
        ("message_type", pa.string()),
        ("timestamp_ns", pa.int64()),
    ]
)

CONNECTIONS_SCHEMA = pa.schema(
    [
        ("bag_id", pa.string()),
        ("connection_id", pa.int64()),
        ("topic", pa.string()),
        ("message_type", pa.string()),
        ("source_format", pa.string()),
        ("serialization_format", pa.string()),
        ("message_encoding", pa.string()),
        ("schema_encoding", pa.string()),
        ("offered_qos_profiles_json", pa.string()),
        ("qos_parse_status", pa.string()),
        ("caller_id", pa.string()),
        ("latching", pa.bool_()),
    ]
)

_QOS_RELIABILITY_CODES = {
    0: "SYSTEM_DEFAULT",
    1: "RELIABLE",
    2: "BEST_EFFORT",
    3: "UNKNOWN",
    4: "BEST_AVAILABLE",
}
_QOS_DURABILITY_CODES = {
    0: "SYSTEM_DEFAULT",
    1: "TRANSIENT_LOCAL",
    2: "VOLATILE",
    3: "UNKNOWN",
    4: "BEST_AVAILABLE",
}
_QOS_HISTORY_CODES = {
    0: "SYSTEM_DEFAULT",
    1: "KEEP_LAST",
    2: "KEEP_ALL",
    3: "UNKNOWN",
}
_QOS_LIVELINESS_CODES = {
    0: "SYSTEM_DEFAULT",
    1: "AUTOMATIC",
    2: "MANUAL_BY_NODE",
    3: "MANUAL_BY_TOPIC",
    4: "UNKNOWN",
    5: "BEST_AVAILABLE",
}


def _normalize_qos_enum(value: Any, codes: dict[int, str], prefix: str) -> str:
    if value is None or isinstance(value, bool):
        return "UNKNOWN"
    valid_names = set(codes.values())
    if hasattr(value, "name") and isinstance(value.name, str):
        candidate = value.name.strip().upper().replace("-", "_")
        if candidate in valid_names:
            return candidate
    if isinstance(value, int):
        return codes.get(value, "UNKNOWN")
    if isinstance(value, str):
        cleaned = value.strip()
        if not cleaned:
            return "UNKNOWN"
        if cleaned.isdigit():
            return codes.get(int(cleaned), "UNKNOWN")
        upper = cleaned.upper().replace("-", "_")
        if upper.startswith(prefix):
            upper = upper[len(prefix) :]
        if upper in valid_names:
            return upper
    return "UNKNOWN"


def _normalize_qos_depth(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.isdigit():
            return int(stripped)
    return None


def _is_qos_object(value: Any) -> bool:
    return any(
        hasattr(value, attr)
        for attr in ("reliability", "durability", "history", "depth", "liveliness")
    )


def parse_qos_profiles(raw: Any) -> tuple[list[dict[str, Any]], str]:
    """Parse ROS 2 offered QoS profiles from YAML strings, dicts, or rosbags Qos objects."""
    if raw is None:
        return [], "empty"
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped or stripped == "[]":
            return [], "empty"
        try:
            parsed = yaml.safe_load(stripped)
        except yaml.YAMLError:
            return [], "parse_error"
        if parsed is None or parsed == []:
            return [], "empty"
        if isinstance(parsed, dict):
            items: list[Any] = [parsed]
        elif isinstance(parsed, list):
            items = parsed
        else:
            return [], "parse_error"
    elif isinstance(raw, dict):
        items = [raw]
    elif _is_qos_object(raw):
        items = [raw]
    elif isinstance(raw, (list, tuple)):
        if not raw:
            return [], "empty"
        items = list(raw)
    else:
        return [], "parse_error"

    profiles: list[dict[str, Any]] = []
    for item in items:
        if isinstance(item, dict):
            reliability = _normalize_qos_enum(
                item.get("reliability"),
                _QOS_RELIABILITY_CODES,
                "RMW_QOS_POLICY_RELIABILITY_",
            )
            durability = _normalize_qos_enum(
                item.get("durability"),
                _QOS_DURABILITY_CODES,
                "RMW_QOS_POLICY_DURABILITY_",
            )
            history = _normalize_qos_enum(
                item.get("history"),
                _QOS_HISTORY_CODES,
                "RMW_QOS_POLICY_HISTORY_",
            )
            liveliness = _normalize_qos_enum(
                item.get("liveliness"),
                _QOS_LIVELINESS_CODES,
                "RMW_QOS_POLICY_LIVELINESS_",
            )
            depth = _normalize_qos_depth(item.get("depth"))
        elif _is_qos_object(item):
            reliability = _normalize_qos_enum(
                getattr(item, "reliability", None),
                _QOS_RELIABILITY_CODES,
                "RMW_QOS_POLICY_RELIABILITY_",
            )
            durability = _normalize_qos_enum(
                getattr(item, "durability", None),
                _QOS_DURABILITY_CODES,
                "RMW_QOS_POLICY_DURABILITY_",
            )
            history = _normalize_qos_enum(
                getattr(item, "history", None),
                _QOS_HISTORY_CODES,
                "RMW_QOS_POLICY_HISTORY_",
            )
            liveliness = _normalize_qos_enum(
                getattr(item, "liveliness", None),
                _QOS_LIVELINESS_CODES,
                "RMW_QOS_POLICY_LIVELINESS_",
            )
            depth = _normalize_qos_depth(getattr(item, "depth", None))
        else:
            return [], "parse_error"

        profiles.append(
            {
                "reliability": reliability,
                "durability": durability,
                "history": history,
                "depth": depth,
                "liveliness": liveliness,
            }
        )

    if not profiles:
        return [], "empty"
    if all(
        p["reliability"] == "UNKNOWN"
        and p["durability"] == "UNKNOWN"
        and p["history"] == "UNKNOWN"
        and p["liveliness"] == "UNKNOWN"
        and p["depth"] is None
        for p in profiles
    ):
        return profiles, "unknown"
    return profiles, "parsed"


def _topic_metadata(
    name: str,
    message_type: str,
    serialization_format: str,
    offered_qos_profiles: str,
    message_count: int,
) -> dict[str, Any]:
    return {
        "topic_metadata": {
            "name": name,
            "type": message_type,
            "serialization_format": serialization_format or "cdr",
            "offered_qos_profiles": offered_qos_profiles or "",
        },
        "message_count": message_count,
    }


def _metadata_document(
    source_path: Path,
    storage_identifier: str,
    topics: list[dict[str, Any]],
    message_count: int,
    start_time_ns: int,
    end_time_ns: int,
) -> dict[str, Any]:
    duration_ns = max(0, end_time_ns - start_time_ns)
    file_info = {
        "path": source_path.name,
        "starting_time": {"nanoseconds_since_epoch": start_time_ns},
        "duration": {"nanoseconds": duration_ns},
        "message_count": message_count,
    }
    return {
        "rosbag2_bagfile_information": {
            "version": 5,
            "storage_identifier": storage_identifier,
            "duration": {"nanoseconds": duration_ns},
            "starting_time": {"nanoseconds_since_epoch": start_time_ns},
            "message_count": message_count,
            "topics_with_message_count": topics,
            "compression_format": "",
            "compression_mode": "",
            "relative_file_paths": [source_path.name],
            "files": [file_info],
        }
    }


def _sqlite_metadata(source_path: Path) -> dict[str, Any]:
    uri = f"file:{quote(str(source_path))}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as connection:
        topic_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(topics)").fetchall()
        }
        required = {"id", "name", "type", "serialization_format"}
        if not required.issubset(topic_columns):
            raise ValueError(f"{source_path} is not a recognized ROS2 SQLite bag")

        select_columns = ["id", "name", "type", "serialization_format"]
        if "offered_qos_profiles" in topic_columns:
            select_columns.append("offered_qos_profiles")
        topic_rows = connection.execute(
            f"SELECT {', '.join(select_columns)} FROM topics ORDER BY id"
        ).fetchall()
        counts = dict(
            connection.execute(
                "SELECT topic_id, COUNT(*) FROM messages GROUP BY topic_id"
            ).fetchall()
        )
        message_count, start_time, end_time = connection.execute(
            "SELECT COUNT(*), COALESCE(MIN(timestamp), 0), "
            "COALESCE(MAX(timestamp), 0) FROM messages"
        ).fetchone()

    topics = []
    for row in topic_rows:
        topic_id, name, message_type, serialization_format, *rest = row
        topics.append(
            _topic_metadata(
                name=name,
                message_type=message_type,
                serialization_format=serialization_format,
                offered_qos_profiles=rest[0] if rest else "",
                message_count=int(counts.get(topic_id, 0)),
            )
        )
    return _metadata_document(
        source_path,
        "sqlite3",
        topics,
        int(message_count),
        int(start_time),
        int(end_time),
    )


def _mcap_metadata(source_path: Path) -> dict[str, Any]:
    with source_path.open("rb") as input_file:
        reader = make_mcap_reader(input_file)
        summary = reader.get_summary()

        if summary and summary.statistics:
            channels = summary.channels
            schemas = summary.schemas
            statistics = summary.statistics
            channel_counts = statistics.channel_message_counts
            message_count = statistics.message_count
            start_time = statistics.message_start_time
            end_time = statistics.message_end_time
        else:
            channels = dict(summary.channels) if summary else {}
            schemas = dict(summary.schemas) if summary else {}
            channel_counts: Counter[int] = Counter()
            message_count = 0
            start_time = 0
            end_time = 0
            for schema, channel, message in reader.iter_messages():
                channels[channel.id] = channel
                if schema is not None:
                    schemas[schema.id] = schema
                channel_counts[channel.id] += 1
                message_count += 1
                start_time = (
                    message.log_time if message_count == 1 else min(start_time, message.log_time)
                )
                end_time = max(end_time, message.log_time)

    topics = []
    for channel_id, channel in sorted(channels.items(), key=lambda item: (item[1].topic, item[0])):
        schema = schemas.get(channel.schema_id)
        topics.append(
            _topic_metadata(
                name=channel.topic,
                message_type=schema.name if schema else "unknown",
                serialization_format=channel.message_encoding or "cdr",
                offered_qos_profiles=channel.metadata.get("offered_qos_profiles", ""),
                message_count=int(channel_counts.get(channel_id, 0)),
            )
        )
    return _metadata_document(
        source_path,
        "mcap",
        topics,
        int(message_count),
        int(start_time),
        int(end_time),
    )


@contextmanager
def _reader_path(source: BagSource) -> Iterator[Path]:
    if source.path.is_dir() or source.path.suffix.lower() == ".bag":
        yield source.path
        return

    if source.path.suffix.lower() not in {".db3", ".mcap"}:
        raise ValueError(f"Unsupported bag source: {source.path}")

    metadata = (
        _sqlite_metadata(source.path)
        if source.path.suffix.lower() == ".db3"
        else _mcap_metadata(source.path)
    )
    with tempfile.TemporaryDirectory(prefix="ros-telemetry-reader-") as temp_dir:
        wrapper_dir = Path(temp_dir)
        wrapped_file = wrapper_dir / source.path.name
        try:
            wrapped_file.symlink_to(source.path)
        except OSError as exc:
            raise RuntimeError(
                "Standalone ROS2 files require symbolic-link support; "
                "provide the original bag directory instead"
            ) from exc
        (wrapper_dir / "metadata.yaml").write_text(
            yaml.safe_dump(metadata, sort_keys=False),
            encoding="utf-8",
        )
        yield wrapper_dir


@contextmanager
def open_bag(source: BagSource) -> Iterator[AnyReader]:
    """Open any supported bag source, synthesizing ROS2 metadata when necessary."""
    with _reader_path(source) as reader_path:
        typestore = None if source.format == "rosbag1" else DEFAULT_TYPESTORE
        with AnyReader([reader_path], default_typestore=typestore) as reader:
            yield reader


def _serialize_qos_profiles(profiles: list[dict[str, Any]]) -> str:
    return json.dumps(profiles, sort_keys=True, separators=(",", ":"))


def _declared_bag_segments(source_path: Path, suffix: str) -> list[Path]:
    """Return declared ROS 2 bag segment files matching suffix without sweeping sibling files."""
    if source_path.is_file():
        return [source_path] if source_path.suffix.lower() == suffix else []
    resolved_root = source_path.resolve()
    metadata_path = resolved_root / "metadata.yaml"
    if metadata_path.is_file():
        try:
            payload = yaml.safe_load(metadata_path.read_text(encoding="utf-8")) or {}
            info = payload.get("rosbag2_bagfile_information", {})
            declared = info.get("relative_file_paths") if isinstance(info, dict) else None
        except (OSError, yaml.YAMLError, AttributeError):
            declared = None
        if isinstance(declared, list):
            segments: list[Path] = []
            seen: set[Path] = set()
            for relative in declared:
                if not isinstance(relative, str):
                    continue
                name = Path(relative).name
                if not name or name in {".", ".."}:
                    continue
                # Match rosbags DirectoryReader.open(), which resolves metadata entries by basename.
                candidate = (resolved_root / name).resolve()
                if (
                    candidate.is_relative_to(resolved_root)
                    and candidate.is_file()
                    and candidate.suffix.lower() == suffix
                    and candidate not in seen
                ):
                    seen.add(candidate)
                    segments.append(candidate)
            return segments
    return sorted(
        file_path for file_path in _source_files(source_path) if file_path.suffix.lower() == suffix
    )


def _mcap_connection_rows(
    source: BagSource,
    fallback_qos: dict[tuple[str, str], Any],
) -> list[dict[str, Any]]:
    files = _declared_bag_segments(source.path, ".mcap")
    rows: list[dict[str, Any]] = []
    seen: set[tuple[int, str, str, str, str]] = set()
    for file_path in files:
        with file_path.open("rb") as input_file:
            reader = make_mcap_reader(input_file)
            summary = reader.get_summary()
            if summary and summary.channels:
                channels = dict(summary.channels)
                schemas = dict(summary.schemas)
            else:
                channels = {}
                schemas = {}
                for schema, channel, _message in reader.iter_messages():
                    channels[channel.id] = channel
                    if schema is not None:
                        schemas[schema.id] = schema
        for channel_id, channel in sorted(channels.items()):
            schema = schemas.get(channel.schema_id)
            message_type = schema.name if schema else "unknown"
            message_encoding = channel.message_encoding or "cdr"
            schema_encoding = schema.encoding if schema and schema.encoding else ""
            raw_qos = channel.metadata.get("offered_qos_profiles") if channel.metadata else None
            if raw_qos is None or (isinstance(raw_qos, str) and not raw_qos.strip()):
                fallback = fallback_qos.get((channel.topic, message_type))
                profiles, status = parse_qos_profiles(fallback)
            else:
                profiles, status = parse_qos_profiles(raw_qos)
            qos_json = _serialize_qos_profiles(profiles)
            dedupe_key = (int(channel_id), channel.topic, message_type, qos_json, status)
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            rows.append(
                {
                    "bag_id": source.bag_id,
                    "connection_id": int(channel_id),
                    "topic": channel.topic,
                    "message_type": message_type,
                    "source_format": source.format,
                    "serialization_format": message_encoding,
                    "message_encoding": message_encoding,
                    "schema_encoding": schema_encoding,
                    "offered_qos_profiles_json": qos_json,
                    "qos_parse_status": status,
                    "caller_id": None,
                    "latching": None,
                }
            )
    return rows


def _sqlite_connection_rows(
    source: BagSource,
    fallback_qos: dict[tuple[str, str], Any],
) -> list[dict[str, Any]]:
    files = _declared_bag_segments(source.path, ".db3")
    rows: list[dict[str, Any]] = []
    seen: set[tuple[int, str, str, str, str]] = set()
    for file_path in files:
        uri = f"file:{quote(str(file_path))}?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as connection:
            topic_columns = {
                row[1] for row in connection.execute("PRAGMA table_info(topics)").fetchall()
            }
            if not {"id", "name", "type", "serialization_format"}.issubset(topic_columns):
                continue
            select_columns = ["id", "name", "type", "serialization_format"]
            if "offered_qos_profiles" in topic_columns:
                select_columns.append("offered_qos_profiles")
            topic_rows = connection.execute(
                f"SELECT {', '.join(select_columns)} FROM topics ORDER BY id"
            ).fetchall()
        for row in topic_rows:
            topic_id, name, message_type, serialization_format, *rest = row
            raw_qos = rest[0] if rest else None
            if raw_qos is None or (isinstance(raw_qos, str) and not raw_qos.strip()):
                fallback = fallback_qos.get((name, message_type))
                profiles, status = parse_qos_profiles(fallback)
            else:
                profiles, status = parse_qos_profiles(raw_qos)
            qos_json = _serialize_qos_profiles(profiles)
            dedupe_key = (int(topic_id), name, message_type, qos_json, status)
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            fmt = serialization_format or "cdr"
            rows.append(
                {
                    "bag_id": source.bag_id,
                    "connection_id": int(topic_id),
                    "topic": name,
                    "message_type": message_type,
                    "source_format": source.format,
                    "serialization_format": fmt,
                    "message_encoding": fmt,
                    "schema_encoding": "ros2msg",
                    "offered_qos_profiles_json": qos_json,
                    "qos_parse_status": status,
                    "caller_id": None,
                    "latching": None,
                }
            )
    return rows


def _extract_connections(source: BagSource, reader: AnyReader) -> list[dict[str, Any]]:
    if source.format == "rosbag1":
        rows: list[dict[str, Any]] = []
        for connection in reader.connections:
            ext = getattr(connection, "ext", None)
            caller_id = getattr(ext, "callerid", None)
            latching_raw = getattr(ext, "latching", None)
            rows.append(
                {
                    "bag_id": source.bag_id,
                    "connection_id": int(connection.id),
                    "topic": connection.topic,
                    "message_type": connection.msgtype,
                    "source_format": source.format,
                    "serialization_format": "ros1",
                    "message_encoding": "ros1",
                    "schema_encoding": "ros1msg",
                    "offered_qos_profiles_json": "[]",
                    "qos_parse_status": "not_applicable",
                    "caller_id": str(caller_id) if caller_id is not None else None,
                    "latching": bool(latching_raw) if latching_raw is not None else None,
                }
            )
        return rows

    fallback_qos: dict[tuple[str, str], Any] = {}
    for connection in reader.connections:
        ext = getattr(connection, "ext", None)
        offered = getattr(ext, "offered_qos_profiles", None)
        if offered:
            key = (connection.topic, connection.msgtype)
            if key not in fallback_qos:
                fallback_qos[key] = offered

    if source.format == "rosbag2_mcap":
        mcap_rows = _mcap_connection_rows(source, fallback_qos)
        if mcap_rows:
            return mcap_rows
    elif source.format == "rosbag2_sqlite3":
        sqlite_rows = _sqlite_connection_rows(source, fallback_qos)
        if sqlite_rows:
            return sqlite_rows

    fallback_rows: list[dict[str, Any]] = []
    for connection in reader.connections:
        ext = getattr(connection, "ext", None)
        serialization_format = str(getattr(ext, "serialization_format", None) or "cdr")
        profiles, status = parse_qos_profiles(getattr(ext, "offered_qos_profiles", None))
        fallback_rows.append(
            {
                "bag_id": source.bag_id,
                "connection_id": int(connection.id),
                "topic": connection.topic,
                "message_type": connection.msgtype,
                "source_format": source.format,
                "serialization_format": serialization_format,
                "message_encoding": serialization_format,
                "schema_encoding": "",
                "offered_qos_profiles_json": _serialize_qos_profiles(profiles),
                "qos_parse_status": status,
                "caller_id": None,
                "latching": None,
            }
        )
    return fallback_rows


def _write_batch(writer: pq.ParquetWriter, rows: list[dict[str, Any]]) -> None:
    writer.write_table(pa.Table.from_pylist(rows, schema=MESSAGE_INDEX_SCHEMA))


def scan_bag(
    source: BagSource,
    output_dir: Path,
    batch_size: int,
    domain_config: DomainAnalyticsConfig | None = None,
) -> dict[str, Any]:
    """Scan a bag once, streaming its message index and topic manifest to Parquet."""
    output_dir.mkdir(parents=True, exist_ok=True)
    index_path = output_dir / "message_index.parquet"
    manifest_path = output_dir / "topic_manifest.parquet"
    connections_path = output_dir / "connections.parquet"
    topic_counts: Counter[tuple[str, str]] = Counter()
    topic_bounds: dict[tuple[str, str], list[int]] = {}
    connection_rows: list[dict[str, Any]] = []
    rows: list[dict[str, Any]] = []
    message_count = 0
    writer = pq.ParquetWriter(index_path, MESSAGE_INDEX_SCHEMA, compression="zstd")
    domain_writer = (
        DomainRecordWriter(output_dir, source.bag_id, domain_config, batch_size)
        if domain_config is not None
        else None
    )

    try:
        with open_bag(source) as reader:
            connection_rows = _extract_connections(source, reader)
            for connection in reader.connections:
                topic_counts[(connection.topic, connection.msgtype)] += 0
            for sequence, (connection, timestamp, rawdata) in enumerate(reader.messages()):
                key = (connection.topic, connection.msgtype)
                topic_counts[key] += 1
                if key not in topic_bounds:
                    topic_bounds[key] = [timestamp, timestamp]
                else:
                    topic_bounds[key][0] = min(topic_bounds[key][0], timestamp)
                    topic_bounds[key][1] = max(topic_bounds[key][1], timestamp)
                rows.append(
                    {
                        "bag_id": source.bag_id,
                        "sequence": sequence,
                        "topic": connection.topic,
                        "message_type": connection.msgtype,
                        "timestamp_ns": timestamp,
                    }
                )
                if domain_writer is not None:
                    domain_writer.process(reader, connection, sequence, timestamp, rawdata)
                message_count += 1
                if len(rows) >= batch_size:
                    _write_batch(writer, rows)
                    rows.clear()
            if rows:
                _write_batch(writer, rows)
    finally:
        try:
            writer.close()
        finally:
            if domain_writer is not None:
                domain_writer.close(topic_counts)

    manifest_rows = []
    for (topic, message_type), count in sorted(topic_counts.items()):
        bounds = topic_bounds.get((topic, message_type))
        first_timestamp, last_timestamp = bounds if bounds else (None, None)
        manifest_rows.append(
            {
                "bag_id": source.bag_id,
                "topic": topic,
                "message_type": message_type,
                "message_count": count,
                "first_timestamp_ns": first_timestamp,
                "last_timestamp_ns": last_timestamp,
            }
        )
    manifest_schema = pa.schema(
        [
            ("bag_id", pa.string()),
            ("topic", pa.string()),
            ("message_type", pa.string()),
            ("message_count", pa.int64()),
            ("first_timestamp_ns", pa.int64()),
            ("last_timestamp_ns", pa.int64()),
        ]
    )
    pq.write_table(
        pa.Table.from_pylist(manifest_rows, schema=manifest_schema),
        manifest_path,
        compression="zstd",
    )
    pq.write_table(
        pa.Table.from_pylist(connection_rows, schema=CONNECTIONS_SCHEMA),
        connections_path,
        compression="zstd",
    )
    return {"message_count": message_count, "topic_count": len(manifest_rows)}
