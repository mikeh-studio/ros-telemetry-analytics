"""Export bounded incident clips from ROS recordings as standalone MCAP streams."""

from __future__ import annotations

import heapq
import inspect
import io
import math
import os
import re
import struct
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import lz4.frame
import yaml
import zstandard
from mcap.data_stream import ReadDataStream
from mcap.reader import SeekingReader
from mcap.reader import make_reader as make_mcap_reader
from mcap.records import Channel as McapChannel
from mcap.records import Header as McapHeader
from mcap.records import Opcode as McapOpcode
from mcap.records import Schema as McapSchema
from mcap.writer import Writer as McapWriter

from ros_telemetry_analytics.discovery import discover_bags
from ros_telemetry_analytics.reader import open_bag

MCAP_MAGIC = b"\x89MCAP0\r\n"
_SKIP_CHUNK_BYTES = 65_536
_MAX_METADATA_RECORD_BYTES = 16 * 1024 * 1024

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


def _mcap_source_metadata(source_path: Path) -> tuple[list[Path], str | None]:
    if source_path.is_file():
        return [source_path], None
    resolved_dir = source_path.resolve()
    # Use only the files declared by rosbag2. A partial list would silently
    # drop messages and a directory scan could mix in unrelated recordings.
    try:
        payload = yaml.safe_load((resolved_dir / "metadata.yaml").read_text(encoding="utf-8"))
        info = payload["rosbag2_bagfile_information"]
        paths = info["relative_file_paths"]
    except (yaml.YAMLError, KeyError, TypeError) as exc:
        raise ValueError("Invalid MCAP directory metadata") from exc
    if not isinstance(paths, list) or not paths:
        raise ValueError("Missing MCAP segment list")

    raw_mode = str(info.get("compression_mode") or "").strip().lower()
    compression_mode = raw_mode if raw_mode and raw_mode != "none" else None
    raw_format = str(info.get("compression_format") or "").strip().lower()
    compression_format = raw_format or None
    if compression_mode is not None:
        if compression_mode not in {"file", "message"}:
            raise ValueError(f"Unsupported rosbag2 compression mode: {compression_mode!r}")
        if compression_format != "zstd":
            raise ValueError(f"Unsupported rosbag2 compression format: {compression_format!r}")

    segments: dict[Path, None] = {}
    for relative in paths:
        if not isinstance(relative, str) or Path(relative).is_absolute():
            raise ValueError("Invalid relative MCAP segment path")
        segment = (resolved_dir / relative).resolve()
        lower_name = segment.name.lower()
        valid_suffix = (
            lower_name.endswith(".mcap.zstd") or lower_name.endswith(".mcap")
            if compression_mode == "file"
            else lower_name.endswith(".mcap")
        )
        if not segment.is_relative_to(resolved_dir) or not valid_suffix:
            raise ValueError("Invalid MCAP segment location or format")
        if not segment.is_file() or segment in segments:
            raise ValueError("Missing or duplicate MCAP segment")
        segments[segment] = None
    return list(segments), compression_mode


class _FullReadStream:
    """Stream adapter that loops until `size` bytes are read or true EOF is reached."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            return self._inner.read()
        if size == 0:
            return b""
        first = self._inner.read(size)
        if not first or len(first) == size:
            return first
        chunks = [first]
        remaining = size - len(first)
        while remaining > 0:
            chunk = self._inner.read(remaining)
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)

    def seekable(self) -> bool:
        return bool(getattr(self._inner, "seekable", lambda: False)())

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        return self._inner.seek(offset, whence)


class _CountingReader:
    """Stream adapter that enforces full reads and tracks exact bytes consumed."""

    def __init__(self, inner: Any, *, max_bytes: int | None = None) -> None:
        self._inner = _FullReadStream(inner)
        self.bytes_read = 0
        self._max_bytes = max_bytes

    def read(self, size: int = -1) -> bytes:
        data = self._inner.read(size)
        self.bytes_read += len(data)
        if self._max_bytes is not None and self.bytes_read > self._max_bytes:
            raise ValueError(
                f"Decompressed MCAP chunk exceeded declared uncompressed size ({self._max_bytes})"
            )
        return data

    def seekable(self) -> bool:
        return False


class _LimitedReader:
    """File-like reader capped to exactly `limit` bytes from an underlying stream."""

    def __init__(self, inner: Any, limit: int) -> None:
        self._inner = inner
        self.remaining = limit

    def read(self, size: int = -1) -> bytes:
        if self.remaining <= 0:
            return b""
        to_read = self.remaining if (size is None or size < 0) else min(size, self.remaining)
        if to_read == 0:
            return b""
        data = self._inner.read(to_read)
        self.remaining -= len(data)
        return data

    def seekable(self) -> bool:
        return False


def _read_exact(stream: Any, size: int) -> bytes:
    if size == 0:
        return b""
    data = stream.read(size)
    if len(data) != size:
        raise ValueError("Unexpected EOF while reading MCAP stream")
    return data


def _skip_exact(stream: Any, size: int) -> None:
    if size <= 0:
        return
    if getattr(stream, "seekable", lambda: False)():
        stream.seek(size, os.SEEK_CUR)
        return
    remaining = size
    while remaining > 0:
        chunk = stream.read(min(remaining, _SKIP_CHUNK_BYTES))
        if not chunk:
            raise ValueError("Unexpected EOF while skipping MCAP record")
        remaining -= len(chunk)


def _decompress_zstd_bounded(
    payload: bytes,
    *,
    decompressor: zstandard.ZstdDecompressor,
    max_bytes: int,
) -> bytes:
    if max_bytes < 0:
        raise ClipLimitError("Exported MCAP clip exceeds maximum size budget")
    if not payload:
        raise ValueError("Failed to decompress ROS 2 message payload: empty zstd frame")
    try:
        params = zstandard.get_frame_parameters(payload)
    except zstandard.ZstdError as exc:
        raise ValueError(f"Failed to decompress ROS 2 message payload: {exc}") from exc
    if params.content_size != zstandard.CONTENTSIZE_UNKNOWN and params.content_size > max_bytes:
        raise ClipLimitError(f"Exported MCAP clip exceeds maximum size budget of {max_bytes} bytes")
    try:
        with decompressor.stream_reader(io.BytesIO(payload), read_across_frames=True) as reader:
            output = reader.read(max_bytes + 1)
    except zstandard.ZstdError as exc:
        raise ValueError(f"Failed to decompress ROS 2 message payload: {exc}") from exc
    if len(output) > max_bytes:
        raise ClipLimitError(f"Exported MCAP clip exceeds maximum size budget of {max_bytes} bytes")
    # Verify every frame in the payload terminated cleanly in O(N) time using bounded slices.
    view = memoryview(payload)
    pos = 0
    total = len(view)
    try:
        while pos < total:
            dobj = decompressor.decompressobj()
            while pos < total and not dobj.eof:
                end = min(pos + 4096, total)
                chunk = bytes(view[pos:end])
                dobj.decompress(chunk)
                if dobj.eof:
                    consumed = len(chunk) - len(dobj.unused_data)
                    if consumed <= 0:
                        raise ValueError(
                            "Failed to decompress ROS 2 message payload: stalled zstd frame"
                        )
                    pos += consumed
                else:
                    pos = end
            if not dobj.eof:
                raise ValueError(
                    "Failed to decompress ROS 2 message payload: incomplete zstd frame"
                )
    except zstandard.ZstdError as exc:
        raise ValueError(f"Failed to decompress ROS 2 message payload: {exc}") from exc
    return output


def _decompress_zstd_stream_bounded(
    limited_stream: _LimitedReader,
    *,
    decompressor: zstandard.ZstdDecompressor,
    max_bytes: int,
) -> bytes:
    """Decompress a single ROS 2 message from a bounded sub-stream with memory & EOF checks."""
    if max_bytes < 0:
        raise ClipLimitError("Exported MCAP clip exceeds maximum size budget")
    # Cap raw compressed bytes read into memory to prevent unbounded allocation.
    raw_cap = max(max_bytes + 65_536, 131_072)
    if limited_stream.remaining <= raw_cap:
        raw_payload = _read_exact(limited_stream, limited_stream.remaining)
        return _decompress_zstd_bounded(
            raw_payload,
            decompressor=decompressor,
            max_bytes=max_bytes,
        )
    # Oversized compressed payload: stream-decompress directly up to max_bytes + 1.
    try:
        with decompressor.stream_reader(
            _FullReadStream(limited_stream), read_across_frames=True
        ) as reader:
            output = reader.read(max_bytes + 1)
    except zstandard.ZstdError as exc:
        raise ValueError(f"Failed to decompress ROS 2 message payload: {exc}") from exc
    if len(output) > max_bytes:
        raise ClipLimitError(f"Exported MCAP clip exceeds maximum size budget of {max_bytes} bytes")
    if limited_stream.remaining > 0:
        raise ValueError("Failed to decompress ROS 2 message payload: trailing compressed bytes")
    return output


def _summary_supports_seeking(reader: Any) -> bool:
    if not isinstance(reader, SeekingReader):
        return False
    try:
        summary = reader.get_summary()
    except Exception:
        return False
    if summary is None or not summary.chunk_indexes:
        return False
    schemas = summary.schemas or {}
    channels = summary.channels or {}
    for channel in channels.values():
        if channel.schema_id != 0 and channel.schema_id not in schemas:
            return False
    return True


def _iter_seeking_messages(
    reader: SeekingReader,
    *,
    topics: set[str] | None,
    clip_start_ns: int,
    clip_end_ns: int,
):
    params = inspect.signature(reader.iter_messages).parameters
    if "starting_at" in params and "ending_before" in params:
        return reader.iter_messages(
            topics=topics,
            starting_at=clip_start_ns,
            ending_before=clip_end_ns + 1,
            log_time_order=True,
        )
    return reader.iter_messages(
        topics=topics,
        start_time=clip_start_ns,
        end_time=clip_end_ns + 1,
        log_time_order=True,
    )


def _scan_mcap_records_stream(
    stream: Any,
    *,
    file_idx: int,
    clip_start_ns: int,
    clip_end_ns: int,
    topics: set[str] | None,
    compression_mode: str | None,
    decompressor: zstandard.ZstdDecompressor | None,
    max_bytes: int,
    budget_state: list[int],
    schemas: dict[int, McapSchema],
    schema_sizes: dict[int, int],
    schema_keys: dict[int, tuple[str, str, bytes]],
    local_schemas_by_key: dict[tuple[str, str, bytes], tuple[McapSchema, tuple[str, str, bytes]]],
    promoted_schema_ids: set[int],
    oversized_schemas: set[int],
    channels: dict[int, McapChannel],
    channel_sizes: dict[int, int],
    channel_keys: dict[int, tuple[int, str, int, str, tuple[tuple[str, str], ...]]],
    local_channels_by_key: dict[
        tuple[int, str, int, str, tuple[tuple[str, str], ...]],
        tuple[McapChannel, tuple[int, str, int, str, tuple[tuple[str, str], ...]]],
    ],
    promoted_channel_ids: set[int],
    retained_schemas: dict[tuple[str, str, bytes], McapSchema],
    retained_channels: dict[tuple[int, str, int, str, tuple[tuple[str, str], ...]], McapChannel],
    retained_schema_budget: list[int],
    retained_channel_budget: list[int],
    local_schema_budget: list[int],
    local_channel_budget: list[int],
    items: list[tuple[int, int, int, Any, Any, bytes, int, int, bool]],
    msg_counter: list[int],
    profile_holder: list[str],
    in_chunk: bool = False,
) -> bool:
    """Stream-scan MCAP records without materializing out-of-window payloads or whole chunks."""
    max_schema_bytes = min(max(max_bytes * 4, 256 * 1024), _MAX_METADATA_RECORD_BYTES)
    max_channel_bytes = min(max(max_bytes * 4, 256 * 1024), _MAX_METADATA_RECORD_BYTES)
    while True:
        prefix = stream.read(9)
        if not prefix:
            return False
        if len(prefix) < 9:
            raise ValueError("Truncated MCAP record header")
        opcode, length = struct.unpack("<BQ", prefix)

        if opcode == McapOpcode.DATA_END:
            if length < 4 or length > _MAX_METADATA_RECORD_BYTES:
                raise ValueError("Invalid MCAP DATA_END record length")
            _read_exact(stream, length)
            return True

        if opcode == McapOpcode.HEADER:
            if length > _MAX_METADATA_RECORD_BYTES:
                raise ValueError("MCAP Header record exceeds size limit")
            body = _read_exact(stream, length)
            header = McapHeader.read(ReadDataStream(io.BytesIO(body)))
            if not profile_holder[0] and header.profile:
                profile_holder[0] = header.profile
            continue

        if opcode == McapOpcode.SCHEMA:
            if length < 2:
                raise ValueError("Invalid MCAP Schema record length")
            sid_bytes = _read_exact(stream, 2)
            sid = struct.unpack("<H", sid_bytes)[0]
            if sid in schemas or sid in oversized_schemas:
                _skip_exact(stream, length - 2)
                continue
            if length > min(max_bytes, max_schema_bytes):
                # Skip oversized schemas before allocating; fail only if used by a selected msg.
                _skip_exact(stream, length - 2)
                oversized_schemas.add(sid)
                continue
            rest = _read_exact(stream, length - 2)
            schema = McapSchema.read(ReadDataStream(io.BytesIO(sid_bytes + rest)))
            schema_key = (schema.name, schema.encoding, bytes(schema.data))
            cached_schema = retained_schemas.get(schema_key)
            if cached_schema is not None:
                schemas[schema.id] = cached_schema
                promoted_schema_ids.add(schema.id)
            elif schema_key in local_schemas_by_key:
                local_schema, canonical_key = local_schemas_by_key[schema_key]
                schemas[schema.id] = local_schema
                schema_keys[schema.id] = canonical_key
                schema_sizes[schema.id] = length
            elif retained_schema_budget[0] + local_schema_budget[0] + length > max_schema_bytes:
                oversized_schemas.add(schema.id)
            else:
                local_schema_budget[0] += length
                local_schemas_by_key[schema_key] = (schema, schema_key)
                schemas[schema.id] = schema
                schema_keys[schema.id] = schema_key
                schema_sizes[schema.id] = length
            continue

        if opcode == McapOpcode.CHANNEL:
            if length < 2:
                raise ValueError("Invalid MCAP Channel record length")
            cid_bytes = _read_exact(stream, 2)
            cid = struct.unpack("<H", cid_bytes)[0]
            if cid in channels:
                _skip_exact(stream, length - 2)
                continue
            if length > max_channel_bytes:
                raise ClipLimitError(
                    f"MCAP channel metadata exceeds bounded scan limit ({max_channel_bytes} bytes)"
                )
            rest = _read_exact(stream, length - 2)
            channel = McapChannel.read(ReadDataStream(io.BytesIO(cid_bytes + rest)))
            ch_meta = tuple(sorted((str(k), str(v)) for k, v in (channel.metadata or {}).items()))
            ch_key = (
                int(channel.id),
                channel.topic,
                int(channel.schema_id),
                channel.message_encoding,
                ch_meta,
            )
            cached_channel = retained_channels.get(ch_key)
            if cached_channel is not None:
                channels[channel.id] = cached_channel
                promoted_channel_ids.add(channel.id)
            elif ch_key in local_channels_by_key:
                local_channel, canonical_ch_key = local_channels_by_key[ch_key]
                channels[channel.id] = local_channel
                channel_keys[channel.id] = canonical_ch_key
                channel_sizes[channel.id] = length
            else:
                if (
                    retained_channel_budget[0] + local_channel_budget[0] + length
                    > max_channel_bytes
                ):
                    raise ClipLimitError(
                        "MCAP channel metadata exceeds bounded scan limit "
                        f"({max_channel_bytes} bytes)"
                    )
                local_channel_budget[0] += length
                local_channels_by_key[ch_key] = (channel, ch_key)
                channels[channel.id] = channel
                channel_keys[channel.id] = ch_key
                channel_sizes[channel.id] = length
            continue

        if opcode == McapOpcode.MESSAGE:
            if length < 22:
                raise ValueError("Invalid MCAP Message record length")
            msg_hdr = _read_exact(stream, 22)
            channel_id, sequence, log_time, publish_time = struct.unpack("<HIQQ", msg_hdr)
            payload_len = length - 22

            if log_time < clip_start_ns or log_time > clip_end_ns:
                _skip_exact(stream, payload_len)
                continue

            channel = channels.get(channel_id)
            if channel is None:
                raise ValueError(f"MCAP message references unknown channel id {channel_id}")

            if topics is not None and channel.topic not in topics:
                _skip_exact(stream, payload_len)
                continue

            if channel.schema_id != 0:
                if channel.schema_id in oversized_schemas:
                    raise ClipLimitError(
                        f"Exported MCAP clip exceeds maximum size budget of {max_bytes} bytes"
                    )
                schema = schemas.get(channel.schema_id)
                if schema is None:
                    raise ValueError(
                        f"MCAP channel {channel.topic!r} references missing schema id "
                        f"{channel.schema_id}"
                    )
                if channel.schema_id not in promoted_schema_ids:
                    schema_key = schema_keys[channel.schema_id]
                    if schema_key in retained_schemas:
                        schema = retained_schemas[schema_key]
                        schemas[channel.schema_id] = schema
                    else:
                        s_len = schema_sizes.get(channel.schema_id, len(schema.data))
                        if retained_schema_budget[0] + s_len > max_schema_bytes:
                            raise ClipLimitError(
                                "Exported MCAP clip exceeds maximum size budget of "
                                f"{max_bytes} bytes"
                            )
                        retained_schemas[schema_key] = schema
                        retained_schema_budget[0] += s_len
                        local_schema_budget[0] = max(0, local_schema_budget[0] - s_len)
                    promoted_schema_ids.add(channel.schema_id)
            else:
                schema = None

            if channel_id not in promoted_channel_ids:
                ch_key = channel_keys[channel_id]
                if ch_key in retained_channels:
                    channel = retained_channels[ch_key]
                    channels[channel_id] = channel
                else:
                    c_len = channel_sizes.get(channel_id, 64)
                    if retained_channel_budget[0] + c_len > max_channel_bytes:
                        raise ClipLimitError(
                            "MCAP channel metadata exceeds bounded scan limit "
                            f"({max_channel_bytes} bytes)"
                        )
                    retained_channels[ch_key] = channel
                    retained_channel_budget[0] += c_len
                    local_channel_budget[0] = max(0, local_channel_budget[0] - c_len)
                promoted_channel_ids.add(channel_id)

            remaining = max_bytes - budget_state[0]
            if remaining < 0:
                raise ClipLimitError(
                    f"Exported MCAP clip exceeds maximum size budget of {max_bytes} bytes"
                )

            if compression_mode == "message" and decompressor is not None:
                limited = _LimitedReader(stream, payload_len)
                payload = _decompress_zstd_stream_bounded(
                    limited,
                    decompressor=decompressor,
                    max_bytes=remaining,
                )
            else:
                if payload_len > remaining:
                    raise ClipLimitError(
                        f"Exported MCAP clip exceeds maximum size budget of {max_bytes} bytes"
                    )
                payload = _read_exact(stream, payload_len)

            budget_state[0] += len(payload) + 32
            if budget_state[0] > max_bytes:
                raise ClipLimitError(
                    f"Exported MCAP clip exceeds maximum size budget of {max_bytes} bytes"
                )

            items.append(
                (
                    int(log_time),
                    file_idx,
                    msg_counter[0],
                    schema,
                    channel,
                    payload,
                    int(publish_time),
                    int(sequence),
                    False,
                )
            )
            msg_counter[0] += 1
            continue

        if opcode == McapOpcode.CHUNK and not in_chunk:
            if length < 40:
                raise ValueError("Invalid MCAP Chunk record length")
            hdr32 = _read_exact(stream, 32)
            _start_t, _end_t, uncomp_size, _uncomp_crc, comp_len = struct.unpack("<QQQII", hdr32)
            if comp_len > 64 or 32 + comp_len + 8 > length:
                raise ValueError("Invalid MCAP Chunk compression header")
            compression = _read_exact(stream, comp_len).decode("utf-8")
            records_len = struct.unpack("<Q", _read_exact(stream, 8))[0]
            consumed_hdr = 32 + comp_len + 8
            if consumed_hdr + records_len > length:
                raise ValueError("Invalid MCAP Chunk records length")

            chunk_raw = _LimitedReader(stream, records_len)
            if compression == "":
                counting_chunk = _CountingReader(chunk_raw, max_bytes=uncomp_size)
                _scan_mcap_records_stream(
                    counting_chunk,
                    file_idx=file_idx,
                    clip_start_ns=clip_start_ns,
                    clip_end_ns=clip_end_ns,
                    topics=topics,
                    compression_mode=compression_mode,
                    decompressor=decompressor,
                    max_bytes=max_bytes,
                    budget_state=budget_state,
                    schemas=schemas,
                    schema_sizes=schema_sizes,
                    schema_keys=schema_keys,
                    local_schemas_by_key=local_schemas_by_key,
                    promoted_schema_ids=promoted_schema_ids,
                    oversized_schemas=oversized_schemas,
                    channels=channels,
                    channel_sizes=channel_sizes,
                    channel_keys=channel_keys,
                    local_channels_by_key=local_channels_by_key,
                    promoted_channel_ids=promoted_channel_ids,
                    retained_schemas=retained_schemas,
                    retained_channels=retained_channels,
                    retained_schema_budget=retained_schema_budget,
                    retained_channel_budget=retained_channel_budget,
                    local_schema_budget=local_schema_budget,
                    local_channel_budget=local_channel_budget,
                    items=items,
                    msg_counter=msg_counter,
                    profile_holder=profile_holder,
                    in_chunk=True,
                )
                if counting_chunk.bytes_read != uncomp_size:
                    raise ValueError(
                        f"Truncated or mismatched MCAP chunk: expected {uncomp_size} bytes, "
                        f"got {counting_chunk.bytes_read}"
                    )
            elif compression == "zstd":
                chunk_decomp = zstandard.ZstdDecompressor()
                with chunk_decomp.stream_reader(
                    _FullReadStream(chunk_raw), read_across_frames=True
                ) as zstd_reader:
                    counting_chunk = _CountingReader(zstd_reader, max_bytes=uncomp_size)
                    _scan_mcap_records_stream(
                        counting_chunk,
                        file_idx=file_idx,
                        clip_start_ns=clip_start_ns,
                        clip_end_ns=clip_end_ns,
                        topics=topics,
                        compression_mode=compression_mode,
                        decompressor=decompressor,
                        max_bytes=max_bytes,
                        budget_state=budget_state,
                        schemas=schemas,
                        schema_sizes=schema_sizes,
                        schema_keys=schema_keys,
                        local_schemas_by_key=local_schemas_by_key,
                        promoted_schema_ids=promoted_schema_ids,
                        oversized_schemas=oversized_schemas,
                        channels=channels,
                        channel_sizes=channel_sizes,
                        channel_keys=channel_keys,
                        local_channels_by_key=local_channels_by_key,
                        promoted_channel_ids=promoted_channel_ids,
                        retained_schemas=retained_schemas,
                        retained_channels=retained_channels,
                        retained_schema_budget=retained_schema_budget,
                        retained_channel_budget=retained_channel_budget,
                        local_schema_budget=local_schema_budget,
                        local_channel_budget=local_channel_budget,
                        items=items,
                        msg_counter=msg_counter,
                        profile_holder=profile_holder,
                        in_chunk=True,
                    )
                    if counting_chunk.bytes_read != uncomp_size:
                        raise ValueError(
                            f"Truncated or mismatched zstd MCAP chunk: expected {uncomp_size} "
                            f"bytes, got {counting_chunk.bytes_read}"
                        )
            elif compression == "lz4":
                with lz4.frame.LZ4FrameFile(_FullReadStream(chunk_raw), mode="rb") as lz4_reader:
                    counting_chunk = _CountingReader(lz4_reader, max_bytes=uncomp_size)
                    _scan_mcap_records_stream(
                        counting_chunk,
                        file_idx=file_idx,
                        clip_start_ns=clip_start_ns,
                        clip_end_ns=clip_end_ns,
                        topics=topics,
                        compression_mode=compression_mode,
                        decompressor=decompressor,
                        max_bytes=max_bytes,
                        budget_state=budget_state,
                        schemas=schemas,
                        schema_sizes=schema_sizes,
                        schema_keys=schema_keys,
                        local_schemas_by_key=local_schemas_by_key,
                        promoted_schema_ids=promoted_schema_ids,
                        oversized_schemas=oversized_schemas,
                        channels=channels,
                        channel_sizes=channel_sizes,
                        channel_keys=channel_keys,
                        local_channels_by_key=local_channels_by_key,
                        promoted_channel_ids=promoted_channel_ids,
                        retained_schemas=retained_schemas,
                        retained_channels=retained_channels,
                        retained_schema_budget=retained_schema_budget,
                        retained_channel_budget=retained_channel_budget,
                        local_schema_budget=local_schema_budget,
                        local_channel_budget=local_channel_budget,
                        items=items,
                        msg_counter=msg_counter,
                        profile_holder=profile_holder,
                        in_chunk=True,
                    )
                    if counting_chunk.bytes_read != uncomp_size:
                        raise ValueError(
                            f"Truncated or mismatched lz4 MCAP chunk: expected {uncomp_size} "
                            f"bytes, got {counting_chunk.bytes_read}"
                        )
            else:
                raise ValueError(f"Unsupported MCAP chunk compression: {compression!r}")

            if chunk_raw.remaining > 0:
                _skip_exact(chunk_raw, chunk_raw.remaining)
            trailing = length - consumed_hdr - records_len
            if trailing > 0:
                _skip_exact(stream, trailing)
            continue

        _skip_exact(stream, length)


def _scan_mcap_stream_bounded(
    stream: Any,
    *,
    file_idx: int,
    clip_start_ns: int,
    clip_end_ns: int,
    topics: set[str] | None,
    compression_mode: str | None,
    decompressor: zstandard.ZstdDecompressor | None,
    max_bytes: int,
    budget_state: list[int],
    interned_schemas: dict[tuple[str, str, bytes], McapSchema],
    interned_channels: dict[tuple[int, str, int, str, tuple[tuple[str, str], ...]], McapChannel],
    schema_budget_state: list[int],
    channel_budget_state: list[int],
) -> tuple[str, list[tuple[int, int, int, Any, Any, bytes, int, int, bool]]]:
    """Single-pass bounded scan for unindexed, non-repeated-schema, or .mcap.zstd streams."""
    wrapped = _FullReadStream(stream)
    schemas: dict[int, McapSchema] = {}
    schema_sizes: dict[int, int] = {}
    schema_keys: dict[int, tuple[str, str, bytes]] = {}
    local_schemas_by_key: dict[
        tuple[str, str, bytes], tuple[McapSchema, tuple[str, str, bytes]]
    ] = {}
    promoted_schema_ids: set[int] = set()
    oversized_schemas: set[int] = set()
    channels: dict[int, McapChannel] = {}
    channel_sizes: dict[int, int] = {}
    channel_keys: dict[int, tuple[int, str, int, str, tuple[tuple[str, str], ...]]] = {}
    local_channels_by_key: dict[
        tuple[int, str, int, str, tuple[tuple[str, str], ...]],
        tuple[McapChannel, tuple[int, str, int, str, tuple[tuple[str, str], ...]]],
    ] = {}
    promoted_channel_ids: set[int] = set()
    local_schema_budget = [0]
    local_channel_budget = [0]
    items: list[tuple[int, int, int, Any, Any, bytes, int, int, bool]] = []
    msg_counter = [0]
    profile_holder = [""]

    try:
        magic = _read_exact(wrapped, len(MCAP_MAGIC))
        if magic != MCAP_MAGIC:
            raise ValueError("Invalid MCAP magic header")
        saw_data_end = _scan_mcap_records_stream(
            wrapped,
            file_idx=file_idx,
            clip_start_ns=clip_start_ns,
            clip_end_ns=clip_end_ns,
            topics=topics,
            compression_mode=compression_mode,
            decompressor=decompressor,
            max_bytes=max_bytes,
            budget_state=budget_state,
            schemas=schemas,
            schema_sizes=schema_sizes,
            schema_keys=schema_keys,
            local_schemas_by_key=local_schemas_by_key,
            promoted_schema_ids=promoted_schema_ids,
            oversized_schemas=oversized_schemas,
            channels=channels,
            channel_sizes=channel_sizes,
            channel_keys=channel_keys,
            local_channels_by_key=local_channels_by_key,
            promoted_channel_ids=promoted_channel_ids,
            retained_schemas=interned_schemas,
            retained_channels=interned_channels,
            retained_schema_budget=schema_budget_state,
            retained_channel_budget=channel_budget_state,
            local_schema_budget=local_schema_budget,
            local_channel_budget=local_channel_budget,
            items=items,
            msg_counter=msg_counter,
            profile_holder=profile_holder,
        )
        if not saw_data_end:
            raise ValueError("Truncated MCAP data section: missing DATA_END record")
    except zstandard.ZstdError as exc:
        raise ValueError(f"Failed to decompress MCAP segment: {exc}") from exc

    items.sort(key=lambda item: (item[0], item[1], item[2]))
    return profile_holder[0], items


def _export_mcap_direct(
    source_path: Path,
    writer: McapWriter,
    *,
    buffer: _BoundedBytesIO,
    clip_start_ns: int,
    clip_end_ns: int,
    max_bytes: int,
    topics: set[str] | None,
) -> tuple[int, set[str]]:
    mcap_files, compression_mode = _mcap_source_metadata(source_path)
    decompressor = zstandard.ZstdDecompressor() if compression_mode is not None else None

    schema_ids: dict[tuple[str, str, bytes], int] = {}
    channel_ids: dict[tuple[int, str, int, str, tuple[tuple[str, str], ...]], int] = {}
    exported_topics: set[str] = set()
    message_count = 0

    with ExitStack() as stack:
        segment_sources: list[tuple[str, Any]] = []
        profile = ""
        budget_state = [0]
        interned_schemas: dict[tuple[str, str, bytes], McapSchema] = {}
        interned_channels: dict[
            tuple[int, str, int, str, tuple[tuple[str, str], ...]], McapChannel
        ] = {}
        schema_budget_state = [0]
        channel_budget_state = [0]

        for file_idx, path in enumerate(mcap_files):
            if compression_mode == "file" and path.name.lower().endswith(".zstd"):
                assert decompressor is not None
                with (
                    path.open("rb") as raw_stream,
                    decompressor.stream_reader(raw_stream, read_across_frames=True) as zstd_stream,
                ):
                    seg_profile, buffered = _scan_mcap_stream_bounded(
                        zstd_stream,
                        file_idx=file_idx,
                        clip_start_ns=clip_start_ns,
                        clip_end_ns=clip_end_ns,
                        topics=topics,
                        compression_mode=None,
                        decompressor=None,
                        max_bytes=max_bytes,
                        budget_state=budget_state,
                        interned_schemas=interned_schemas,
                        interned_channels=interned_channels,
                        schema_budget_state=schema_budget_state,
                        channel_budget_state=channel_budget_state,
                    )
                if not profile and seg_profile:
                    profile = seg_profile
                segment_sources.append(("buffered", buffered))
                continue

            raw_stream = path.open("rb")
            keep_open = False
            try:
                reader = make_mcap_reader(raw_stream)
                if _summary_supports_seeking(reader):
                    if not profile:
                        header = reader.get_header()
                        profile = header.profile or ""
                    stack.enter_context(raw_stream)
                    keep_open = True
                    segment_sources.append(("seeking", reader))
                else:
                    raw_stream.seek(0)
                    seg_profile, buffered = _scan_mcap_stream_bounded(
                        raw_stream,
                        file_idx=file_idx,
                        clip_start_ns=clip_start_ns,
                        clip_end_ns=clip_end_ns,
                        topics=topics,
                        compression_mode=compression_mode,
                        decompressor=decompressor,
                        max_bytes=max_bytes,
                        budget_state=budget_state,
                        interned_schemas=interned_schemas,
                        interned_channels=interned_channels,
                        schema_budget_state=schema_budget_state,
                        channel_budget_state=channel_budget_state,
                    )
                    if not profile and seg_profile:
                        profile = seg_profile
                    segment_sources.append(("buffered", buffered))
            finally:
                if not keep_open:
                    raw_stream.close()

        writer.start(profile=profile or "ros2", library="ros-telemetry-analytics")

        if topics is not None and len(topics) == 0:
            return 0, set()

        needs_msg_decompress = compression_mode == "message" and decompressor is not None

        def _seeking_stream(file_idx: int, reader: SeekingReader):
            for msg_idx, (schema, channel, message) in enumerate(
                _iter_seeking_messages(
                    reader,
                    topics=topics,
                    clip_start_ns=clip_start_ns,
                    clip_end_ns=clip_end_ns,
                )
            ):
                yield (
                    int(message.log_time),
                    file_idx,
                    msg_idx,
                    schema,
                    channel,
                    bytes(message.data),
                    int(message.publish_time),
                    int(message.sequence),
                    needs_msg_decompress,
                )

        iterators = [
            _seeking_stream(idx, src) if kind == "seeking" else iter(src)
            for idx, (kind, src) in enumerate(segment_sources)
        ]

        if len(iterators) == 1:
            merged = iterators[0]
        else:
            merged = heapq.merge(
                *iterators,
                key=lambda item: (item[0], item[1], item[2]),
            )

        for (
            log_time,
            _file_idx,
            _msg_idx,
            schema,
            channel,
            raw_payload,
            publish_time,
            sequence,
            decompress_now,
        ) in merged:
            if log_time < clip_start_ns or log_time > clip_end_ns:
                continue
            if topics is not None and channel.topic not in topics:
                continue
            if decompress_now:
                assert decompressor is not None
                remaining = max_bytes - buffer.tell()
                payload = _decompress_zstd_bounded(
                    raw_payload,
                    decompressor=decompressor,
                    max_bytes=remaining,
                )
            else:
                payload = raw_payload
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
                data=payload,
                publish_time=publish_time,
                sequence=sequence,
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
            buffer=buffer,
            clip_start_ns=clip_start_ns,
            clip_end_ns=clip_end_ns,
            max_bytes=max_bytes,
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
