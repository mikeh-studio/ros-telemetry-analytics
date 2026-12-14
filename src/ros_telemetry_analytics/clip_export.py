"""Export bounded incident clips from ROS recordings as standalone MCAP streams."""

from __future__ import annotations

import heapq
import io
import math
import re
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from mcap.reader import make_reader as make_mcap_reader
from mcap.writer import Writer as McapWriter

from ros_telemetry_analytics.discovery import discover_bags
from ros_telemetry_analytics.reader import open_bag

NS_PER_SECOND = 1_000_000_000
MAX_PAD_SECONDS = 30.0
DEFAULT_MAX_DURATION_S = 120.0
DEFAULT_MAX_BYTES = 64 * 1024 * 1024


class ClipLimitError(Exception):
    """Raised when a requested clip exceeds configured duration or byte limits."""


@dataclass(frozen=True)
class ClipResult:
    """Serialized MCAP clip bytes and bounded window metadata."""

    data: bytes
    message_count: int
    topic_count: int
    clip_start_ns: int
    clip_end_ns: int
    filename: str


class _BoundedBytesIO(io.BytesIO):
    """In-memory binary stream that aborts writes before exceeding max_bytes."""

    def __init__(self, max_bytes: int) -> None:
        super().__init__()
        self._max_bytes = max_bytes

    def write(self, b: Any) -> int:
        view = memoryview(b)
        if self.tell() + view.nbytes > self._max_bytes:
            raise ClipLimitError(
                f"Exported MCAP clip exceeds maximum size budget of {self._max_bytes} bytes"
            )
        return super().write(view)


def _schema_bytes(connection: Any) -> bytes:
    msgdef = getattr(connection, "msgdef", None)
    data = getattr(msgdef, "data", None) if msgdef is not None else None
    if isinstance(data, bytes):
        return data
    if isinstance(data, str):
        return data.encode("utf-8")
    return b""


def _schema_name(msgtype: str, *, is_ros1: bool) -> str:
    if is_ros1:
        return msgtype.replace("/msg/", "/")
    return msgtype


def _schema_encoding(connection: Any, *, is_ros1: bool, synthesized: bool) -> str:
    if is_ros1:
        return "ros1msg"
    if not synthesized:
        msgdef_format = getattr(getattr(connection, "msgdef", None), "format", None)
        if getattr(msgdef_format, "name", None) == "IDL":
            return "ros2idl"
    return "ros2msg"


def _resolve_schema(connection: Any, reader: Any, *, is_ros1: bool) -> tuple[str, str, bytes]:
    schema_name = _schema_name(connection.msgtype, is_ros1=is_ros1)
    schema_data = _schema_bytes(connection)
    synthesized = False
    if not schema_data:
        typestore = getattr(reader, "typestore", None)
        if typestore is not None:
            try:
                generated = typestore.generate_msgdef(
                    connection.msgtype,
                    ros_version=1 if is_ros1 else 2,
                )
                if generated and generated[0]:
                    schema_data = generated[0].encode("utf-8")
                    synthesized = True
            except Exception:
                schema_data = b""
    schema_encoding = _schema_encoding(connection, is_ros1=is_ros1, synthesized=synthesized)
    return schema_name, schema_encoding, schema_data


def _message_encoding(connection: Any, source_format: str) -> str:
    if source_format == "rosbag1":
        return "ros1"
    ext = getattr(connection, "ext", None)
    serialization = getattr(ext, "serialization_format", None) if ext is not None else None
    return str(serialization) if serialization else "cdr"


def _channel_metadata(connection: Any, source_format: str) -> dict[str, str]:
    if source_format == "rosbag1":
        ext = getattr(connection, "ext", None)
        metadata: dict[str, str] = {}
        callerid = getattr(ext, "callerid", None) if ext is not None else None
        latching = getattr(ext, "latching", None) if ext is not None else None
        if callerid:
            metadata["callerid"] = str(callerid)
        if latching is not None:
            metadata["latching"] = "1" if latching else "0"
        return metadata
    return {}


def _safe_filename(stem: str, clip_start_ns: int, clip_end_ns: int) -> str:
    safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._-") or "recording"
    return f"{safe_stem}_clip_{clip_start_ns}_{clip_end_ns}.mcap"


def _mcap_source_files(source_path: Path) -> list[Path]:
    if source_path.is_file():
        return [source_path]
    resolved_dir = source_path.resolve()
    metadata_path = source_path / "metadata.yaml"
    if metadata_path.is_file():
        try:
            payload = yaml.safe_load(metadata_path.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError):
            payload = {}
        if isinstance(payload, dict):
            info = payload.get("rosbag2_bagfile_information")
            rel_paths = info.get("relative_file_paths") if isinstance(info, dict) else None
            if isinstance(rel_paths, list):
                referenced: list[Path] = []
                for rel in rel_paths:
                    if not isinstance(rel, str) or not rel:
                        continue
                    candidate = (resolved_dir / rel).resolve()
                    if (
                        candidate.is_relative_to(resolved_dir)
                        and candidate.is_file()
                        and candidate.suffix.lower() == ".mcap"
                    ):
                        referenced.append(candidate)
                if referenced:
                    return referenced
    return sorted(
        (path for path in resolved_dir.rglob("*.mcap") if path.is_file()),
        key=lambda path: str(path),
    )


def _export_mcap_direct(
    source_path: Path,
    writer: McapWriter,
    *,
    clip_start_ns: int,
    clip_end_ns: int,
    topics: set[str] | None,
) -> tuple[int, set[str]]:
    mcap_files = _mcap_source_files(source_path)
    if not mcap_files:
        writer.start(profile="ros2", library="ros-telemetry-analytics")
        return 0, set()

    schema_ids: dict[tuple[str, str, bytes], int] = {}
    channel_ids: dict[tuple[int, str, int, str, tuple[tuple[str, str], ...]], int] = {}
    exported_topics: set[str] = set()
    message_count = 0

    with ExitStack() as stack:
        readers = []
        profile = ""
        for path in mcap_files:
            stream = stack.enter_context(path.open("rb"))
            reader = make_mcap_reader(stream)
            if not profile:
                header = reader.get_header()
                profile = header.profile or ""
            readers.append(reader)

        writer.start(profile=profile or "ros2", library="ros-telemetry-analytics")

        if topics is not None and len(topics) == 0:
            return 0, set()

        def _file_stream(file_idx: int, reader: Any):
            for msg_idx, (schema, channel, message) in enumerate(
                reader.iter_messages(
                    topics=topics,
                    start_time=clip_start_ns,
                    end_time=clip_end_ns + 1,
                    log_time_order=True,
                )
            ):
                yield (int(message.log_time), file_idx, msg_idx, schema, channel, message)

        if len(readers) == 1:
            merged = _file_stream(0, readers[0])
        else:
            merged = heapq.merge(
                *(_file_stream(idx, reader) for idx, reader in enumerate(readers)),
                key=lambda item: (item[0], item[1], item[2]),
            )

        for log_time, _file_idx, _msg_idx, schema, channel, message in merged:
            if log_time < clip_start_ns or log_time > clip_end_ns:
                continue
            if topics is not None and channel.topic not in topics:
                continue
            if schema is not None:
                schema_data = bytes(schema.data)
                schema_key = (schema.name, schema.encoding, schema_data)
                schema_id = schema_ids.get(schema_key)
                if schema_id is None:
                    schema_id = writer.register_schema(
                        name=schema.name,
                        encoding=schema.encoding,
                        data=schema_data,
                    )
                    schema_ids[schema_key] = schema_id
            else:
                schema_id = 0

            metadata = {str(k): str(v) for k, v in (channel.metadata or {}).items()}
            channel_key = (
                int(channel.id),
                channel.topic,
                schema_id,
                channel.message_encoding,
                tuple(sorted(metadata.items())),
            )
            channel_id = channel_ids.get(channel_key)
            if channel_id is None:
                channel_id = writer.register_channel(
                    topic=channel.topic,
                    message_encoding=channel.message_encoding,
                    schema_id=schema_id,
                    metadata=metadata,
                )
                channel_ids[channel_key] = channel_id

            writer.add_message(
                channel_id=channel_id,
                log_time=log_time,
                data=bytes(message.data),
                publish_time=int(message.publish_time),
                sequence=int(message.sequence),
            )
            exported_topics.add(channel.topic)
            message_count += 1

    return message_count, exported_topics


def export_incident_clip(
    source_path: Path,
    start_ns: int,
    end_ns: int,
    *,
    pad_s: float = 2.0,
    max_duration_s: float = DEFAULT_MAX_DURATION_S,
    max_bytes: int = DEFAULT_MAX_BYTES,
    topics: set[str] | None = None,
) -> ClipResult:
    """Stream messages from a ROS recording window into a standalone MCAP byte stream."""
    if isinstance(start_ns, bool) or not isinstance(start_ns, int):
        raise ValueError("start_ns must be an integer")
    if isinstance(end_ns, bool) or not isinstance(end_ns, int):
        raise ValueError("end_ns must be an integer")
    if start_ns > end_ns:
        raise ValueError(f"start_ns ({start_ns}) must be <= end_ns ({end_ns})")

    if isinstance(pad_s, bool) or not isinstance(pad_s, (int, float)) or not math.isfinite(pad_s):
        raise ValueError("pad_s must be a finite number")
    if not 0.0 <= float(pad_s) <= MAX_PAD_SECONDS:
        raise ValueError(f"pad_s must be between 0.0 and {MAX_PAD_SECONDS}, got {pad_s}")

    if (
        isinstance(max_duration_s, bool)
        or not isinstance(max_duration_s, (int, float))
        or not math.isfinite(max_duration_s)
        or float(max_duration_s) <= 0.0
    ):
        raise ValueError("max_duration_s must be a finite number > 0")

    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes <= 0:
        raise ValueError("max_bytes must be a positive integer")

    pad_ns = round(float(pad_s) * NS_PER_SECOND)
    clip_start_ns = max(0, start_ns - pad_ns) if start_ns >= 0 else start_ns - pad_ns
    clip_end_ns = end_ns + pad_ns
    duration_s = (clip_end_ns - clip_start_ns) / NS_PER_SECOND
    if duration_s > float(max_duration_s):
        raise ClipLimitError(
            f"Requested clip duration {duration_s:.3f}s exceeds limit of {max_duration_s:.3f}s"
        )

    resolved_source = Path(source_path).expanduser()
    if not resolved_source.exists():
        raise FileNotFoundError(f"Recording source does not exist: {source_path}")

    sources = discover_bags([resolved_source])
    if len(sources) != 1:
        raise ValueError(f"Expected exactly 1 ROS recording at {source_path}, found {len(sources)}")
    source = sources[0]

    chunk_size = min(1024 * 1024, max(4096, max_bytes // 4))
    buffer = _BoundedBytesIO(max_bytes)
    writer = McapWriter(buffer, chunk_size=chunk_size)

    if source.format == "rosbag2_mcap":
        message_count, exported_topics = _export_mcap_direct(
            source.path,
            writer,
            clip_start_ns=clip_start_ns,
            clip_end_ns=clip_end_ns,
            topics=topics,
        )
    else:
        is_ros1 = source.format == "rosbag1"
        profile = "ros1" if is_ros1 else "ros2"
        writer.start(profile=profile, library="ros-telemetry-analytics")

        schema_ids: dict[tuple[str, str, bytes], int] = {}
        channel_ids: dict[tuple[Any, str, str, str, tuple[tuple[str, str], ...]], int] = {}
        channel_sequences: dict[int, int] = {}
        exported_topics = set()
        message_count = 0

        with open_bag(source) as reader:
            if topics is not None:
                selected_connections = [conn for conn in reader.connections if conn.topic in topics]
            else:
                selected_connections = list(reader.connections)

            if selected_connections:
                stream = reader.messages(
                    connections=selected_connections,
                    start=clip_start_ns,
                    stop=clip_end_ns + 1,
                )
                for connection, timestamp, rawdata in stream:
                    if timestamp < clip_start_ns or timestamp > clip_end_ns:
                        continue
                    message_encoding = _message_encoding(connection, source.format)
                    metadata = _channel_metadata(connection, source.format)
                    channel_key = (
                        getattr(connection, "id", None),
                        connection.topic,
                        connection.msgtype,
                        message_encoding,
                        tuple(sorted(metadata.items())),
                    )
                    channel_id = channel_ids.get(channel_key)
                    if channel_id is None:
                        schema_name, schema_encoding, schema_data = _resolve_schema(
                            connection, reader, is_ros1=is_ros1
                        )
                        if schema_data:
                            schema_key = (schema_name, schema_encoding, schema_data)
                            schema_id = schema_ids.get(schema_key)
                            if schema_id is None:
                                schema_id = writer.register_schema(
                                    name=schema_name,
                                    encoding=schema_encoding,
                                    data=schema_data,
                                )
                                schema_ids[schema_key] = schema_id
                        else:
                            schema_id = 0
                        channel_id = writer.register_channel(
                            topic=connection.topic,
                            message_encoding=message_encoding,
                            schema_id=schema_id,
                            metadata=metadata,
                        )
                        channel_ids[channel_key] = channel_id
                        channel_sequences[channel_id] = 0

                    payload = bytes(rawdata)
                    writer.add_message(
                        channel_id=channel_id,
                        log_time=int(timestamp),
                        data=payload,
                        publish_time=int(timestamp),
                        sequence=channel_sequences[channel_id],
                    )
                    channel_sequences[channel_id] += 1
                    exported_topics.add(connection.topic)
                    message_count += 1

    writer.finish()
    data = buffer.getvalue()
    stem = source.path.stem if source.container == "file" else source.path.name
    filename = _safe_filename(stem, clip_start_ns, clip_end_ns)
    return ClipResult(
        data=data,
        message_count=message_count,
        topic_count=len(exported_topics),
        clip_start_ns=clip_start_ns,
        clip_end_ns=clip_end_ns,
        filename=filename,
    )
