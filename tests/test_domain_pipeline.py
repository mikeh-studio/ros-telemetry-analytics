from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import polars as pl
import pytest
from rosbags.typesys import Stores, get_typestore

from ros_telemetry_analytics.config import (
    AnalyticsConfig,
    DomainAnalyticsConfig,
    PipelineConfig,
)
from ros_telemetry_analytics.domain import DOMAIN_RECORD_PATHS
from ros_telemetry_analytics.pipeline import run_pipeline


def _messages() -> list[tuple[str, object, int]]:
    typestore = get_typestore(Stores.ROS2_HUMBLE)
    types = typestore.types
    Time = types["builtin_interfaces/msg/Time"]
    Header = types["std_msgs/msg/Header"]
    Vector3 = types["geometry_msgs/msg/Vector3"]
    Point = types["geometry_msgs/msg/Point"]
    Quaternion = types["geometry_msgs/msg/Quaternion"]
    Pose = types["geometry_msgs/msg/Pose"]
    PoseWithCovariance = types["geometry_msgs/msg/PoseWithCovariance"]
    Twist = types["geometry_msgs/msg/Twist"]
    TwistWithCovariance = types["geometry_msgs/msg/TwistWithCovariance"]
    Odometry = types["nav_msgs/msg/Odometry"]
    Imu = types["sensor_msgs/msg/Imu"]
    Transform = types["geometry_msgs/msg/Transform"]
    TransformStamped = types["geometry_msgs/msg/TransformStamped"]
    TFMessage = types["tf2_msgs/msg/TFMessage"]
    KeyValue = types["diagnostic_msgs/msg/KeyValue"]
    DiagnosticStatus = types["diagnostic_msgs/msg/DiagnosticStatus"]
    DiagnosticArray = types["diagnostic_msgs/msg/DiagnosticArray"]
    Image = types["sensor_msgs/msg/Image"]
    CompressedImage = types["sensor_msgs/msg/CompressedImage"]
    LaserScan = types["sensor_msgs/msg/LaserScan"]
    PointField = types["sensor_msgs/msg/PointField"]
    PointCloud2 = types["sensor_msgs/msg/PointCloud2"]

    def header(timestamp_ns: int, frame_id: str):
        return Header(Time(timestamp_ns // 1_000_000_000, timestamp_ns % 1_000_000_000), frame_id)

    zero_vector = Vector3(0.0, 0.0, 0.0)
    identity = Quaternion(0.0, 0.0, 0.0, 1.0)
    covariance_36 = np.zeros(36, dtype=np.float64)
    covariance_9 = np.zeros(9, dtype=np.float64)

    odometry = []
    for index, position_x in enumerate((0.0, 2.0)):
        timestamp = index * 1_000_000_000
        odometry.append(
            (
                "/odom",
                Odometry(
                    header(timestamp, "map"),
                    "base_link",
                    PoseWithCovariance(
                        Pose(Point(position_x, 0.0, 0.0), identity),
                        covariance_36,
                    ),
                    TwistWithCovariance(Twist(zero_vector, zero_vector), covariance_36),
                ),
                timestamp,
            )
        )

    imu = Imu(
        header(0, "imu_link"),
        identity,
        covariance_9,
        Vector3(11.0, 0.0, 0.0),
        covariance_9,
        Vector3(35.0, 0.0, 0.0),
        covariance_9,
    )
    command = Twist(Vector3(1.0, 0.0, 0.0), zero_vector)
    transform = TransformStamped(
        header(0, "map"),
        "base_link",
        Transform(Vector3(0.0, 0.0, 0.0), identity),
    )
    diagnostics = DiagnosticArray(
        header(0, "base_link"),
        [
            DiagnosticStatus(
                1,
                "motor",
                "warm",
                "motor-1",
                [KeyValue("temperature_c", "80")],
            )
        ],
    )
    pixels = np.array([10, 10, 10, 10], dtype=np.uint8)
    image = Image(header(0, "camera"), 2, 2, "mono8", 0, 2, pixels)
    mono16_pixels = np.array([0, 65_535, 32_768, 16_384], dtype="<u2").view(np.uint8)
    mono16_image = Image(header(0, "camera"), 2, 2, "mono16", 0, 4, mono16_pixels)
    depth_pixels = np.array([1.0, 2.0, np.nan, 0.0], dtype="<f4").view(np.uint8)
    depth_image = Image(header(0, "camera"), 2, 2, "32FC1", 0, 8, depth_pixels)
    compressed_image = CompressedImage(
        header(0, "camera"),
        "jpeg",
        np.array([255, 216, 255, 217], dtype=np.uint8),
    )
    laser_scan = LaserScan(
        header(0, "laser"),
        -1.0,
        1.0,
        0.5,
        0.01,
        0.1,
        0.1,
        10.0,
        np.array([1.0, 2.0, np.inf, 0.05], dtype=np.float32),
        np.array([], dtype=np.float32),
    )
    point_fields = [
        PointField(name, offset, PointField.FLOAT32, 1)
        for name, offset in (("x", 0), ("y", 4), ("z", 8))
    ]
    point_cloud = PointCloud2(
        header(0, "lidar"),
        1,
        2,
        point_fields,
        False,
        12,
        24,
        np.zeros(24, dtype=np.uint8),
        True,
    )
    return [
        *odometry,
        ("/imu", imu, 0),
        ("/cmd_vel", command, 0),
        ("/tf", TFMessage([transform]), 0),
        ("/diagnostics", diagnostics, 0),
        ("/camera/image_raw", image, 0),
        ("/camera/image_raw", image, 100_000_000),
        ("/camera/mono16", mono16_image, 0),
        ("/camera/depth", depth_image, 0),
        ("/camera/image/compressed", compressed_image, 0),
        ("/scan", laser_scan, 0),
        ("/points", point_cloud, 0),
    ]


def test_pipeline_deserializes_payloads_and_publishes_domain_summary(
    tmp_path: Path,
    write_serialized_bag,
) -> None:
    write_serialized_bag(tmp_path / "input" / "navigation", _messages())
    config = PipelineConfig(
        input_roots=(tmp_path / "input",),
        output_root=tmp_path / "output",
        excluded_directory_names=frozenset(),
        parquet_batch_size=2,
        analytics=AnalyticsConfig(rate_rules=()),
    )

    manifest = run_pipeline(config)

    assert manifest["processed_count"] == 1
    bag_id = manifest["results"][0]["bag_id"]
    bag_output = config.output_root / "bags" / bag_id
    for dataset in (
        "odometry",
        "imu",
        "commands",
        "transforms",
        "diagnostics",
        "images",
        "laser_scans",
        "point_clouds",
    ):
        assert pl.read_parquet(bag_output / "domain_records" / f"{dataset}.parquet").height
    assert pl.read_parquet(bag_output / "domain_records" / "extraction_errors.parquet").is_empty()

    images = pl.read_parquet(bag_output / "domain_records" / "images.parquet")
    mono16 = images.filter(pl.col("topic") == "/camera/mono16").row(0, named=True)
    assert mono16["mean_intensity"] == pytest.approx(111.5625, abs=0.01)
    assert mono16["sharpness_score"] is not None
    depth = images.filter(pl.col("topic") == "/camera/depth").row(0, named=True)
    assert depth["mean_depth_m"] == pytest.approx(1.5)
    assert depth["valid_pixel_fraction"] == pytest.approx(0.5)
    compressed = images.filter(pl.col("topic") == "/camera/image/compressed").row(0, named=True)
    assert compressed["encoding"] == "jpeg"
    assert compressed["data_bytes"] == 4
    assert compressed["height"] == compressed["width"] == compressed["step"] == 0
    assert compressed["mean_intensity"] is None
    assert compressed["content_hash"]

    scan = pl.read_parquet(bag_output / "domain_records" / "laser_scans.parquet").row(0, named=True)
    assert scan["beam_count"] == 4
    assert scan["valid_range_count"] == 2
    assert scan["valid_range_fraction"] == pytest.approx(0.5)
    cloud = pl.read_parquet(bag_output / "domain_records" / "point_clouds.parquet").row(
        0, named=True
    )
    assert cloud["point_count"] == 2
    assert cloud["has_xyz"] is True
    assert cloud["payload_complete"] is True

    coverage = pl.read_parquet(bag_output / "analysis_coverage.parquet")
    assert set(coverage.get_column("analysis_status")) == {"full"}
    assert coverage.get_column("analyzed_message_count").sum() == len(_messages())

    summary = json.loads((bag_output / "summary.json").read_text())
    events = pl.read_parquet(bag_output / "anomaly_events.parquet")
    assert summary["domain_analysis"]["status"] == "warn"
    assert {
        "command_without_motion",
        "diagnostic_status",
        "duplicate_frames",
        "high_acceleration",
        "high_angular_velocity",
        "pose_jump",
    }.issubset(set(events.get_column("event_type")))
    report = (bag_output / "bag_report.md").read_text()
    assert "# Robot Bag Analysis" in report
    assert "distance_traveled" in report
    assert "minimum_valid_range_fraction" in report
    assert "mean_point_count" in report


def test_disabled_domain_writer_publishes_complete_empty_contract(
    tmp_path: Path,
    write_serialized_bag,
) -> None:
    write_serialized_bag(tmp_path / "input" / "disabled", _messages())
    config = PipelineConfig(
        input_roots=(tmp_path / "input",),
        output_root=tmp_path / "output",
        excluded_directory_names=frozenset(),
        parquet_batch_size=2,
        analytics=AnalyticsConfig(
            rate_rules=(),
            domain=DomainAnalyticsConfig(enabled=False),
        ),
    )

    manifest = run_pipeline(config)

    assert manifest["processed_count"] == 1
    bag_id = manifest["results"][0]["bag_id"]
    bag_output = config.output_root / "bags" / bag_id
    for relative_path in DOMAIN_RECORD_PATHS.values():
        path = bag_output / relative_path
        assert path.is_file()
        assert pl.read_parquet(path).is_empty()
    assert pl.read_parquet(bag_output / "domain_metrics.parquet").is_empty()
    assert pl.read_parquet(bag_output / "anomaly_events.parquet").is_empty()
    summary = json.loads((bag_output / "summary.json").read_text())
    assert summary["domain_analysis"]["status"] == "disabled"


def _encode_filtered_png(pixels: np.ndarray, filter_type: int = 0) -> bytes:
    import struct
    import zlib

    if pixels.ndim == 2:
        height, width = pixels.shape
        channels = 1
        color_type = 0
        raw_rows = [pixels[y].tobytes() for y in range(height)]
    else:
        height, width, channels = pixels.shape
        color_type = 2 if channels == 3 else 6
        raw_rows = [pixels[y].tobytes() for y in range(height)]

    encoded_rows = []
    prev = bytes(width * channels)
    for row in raw_rows:
        if filter_type == 0:
            filtered = row
        elif filter_type == 1:
            filtered = bytes(
                (row[i] - (row[i - channels] if i >= channels else 0)) & 0xFF
                for i in range(len(row))
            )
        elif filter_type == 2:
            filtered = bytes((row[i] - prev[i]) & 0xFF for i in range(len(row)))
        elif filter_type == 3:
            filtered = bytes(
                (row[i] - (((row[i - channels] if i >= channels else 0) + prev[i]) >> 1)) & 0xFF
                for i in range(len(row))
            )
        else:
            from ros_telemetry_analytics.domain import _paeth_predictor

            filtered = bytes(
                (
                    row[i]
                    - _paeth_predictor(
                        row[i - channels] if i >= channels else 0,
                        prev[i],
                        prev[i - channels] if i >= channels else 0,
                    )
                )
                & 0xFF
                for i in range(len(row))
            )
        encoded_rows.append(bytes([filter_type]) + filtered)
        prev = row

    def chunk(kind: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + kind
            + payload
            + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(b"".join(encoded_rows)))
        + chunk(b"IEND", b"")
    )


def test_compressed_image_decoder_handles_png_filters_pillow_path_and_corrupt(
    tmp_path: Path,
    write_serialized_bag,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys
    from types import ModuleType, SimpleNamespace

    from ros_telemetry_analytics.domain import decode_compressed_image

    # Exercise all 5 PNG filter types and grayscale/RGB/RGBA via pure-Python fallback.
    gray = np.array([[10, 40, 80], [20, 60, 120]], dtype=np.uint8)
    for filter_type in range(5):
        png_bytes = _encode_filtered_png(gray, filter_type=filter_type)
        decoded = decode_compressed_image(SimpleNamespace(format="png", data=png_bytes))
        assert decoded is not None
        arr, enc = decoded
        assert enc == "mono8"
        assert np.array_equal(arr, gray)

    rgba = np.array(
        [[[10, 20, 30, 255], [40, 50, 60, 128]], [[70, 80, 90, 255], [100, 110, 120, 0]]],
        dtype=np.uint8,
    )
    decoded_rgba = decode_compressed_image(
        SimpleNamespace(format="png", data=_encode_filtered_png(rgba, filter_type=1))
    )
    assert decoded_rgba is not None
    assert decoded_rgba[1] == "rgb8"
    assert np.array_equal(decoded_rgba[0], rgba[:, :, :3])

    # Unsupported / corrupt payloads return None cleanly.
    assert decode_compressed_image(SimpleNamespace(format="h264", data=b"\x00\x00\x01")) is None
    assert decode_compressed_image(SimpleNamespace(format="jpeg", data=b"")) is None

    # Exercise Pillow decoding path (JPEG, corrupt, bounds, and 16-bit "I" mode).
    class FakeDecompressionBombError(Exception):
        pass

    class FakePILImage:
        def __init__(
            self,
            array: np.ndarray,
            mode: str,
            *,
            width: int | None = None,
            height: int | None = None,
            fail_on_load: bool = False,
        ) -> None:
            self._array = array
            self.mode = mode
            self.height = int(array.shape[0]) if height is None else height
            self.width = int(array.shape[1]) if width is None else width
            self._fail_on_load = fail_on_load

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def load(self) -> None:
            if self._fail_on_load:
                raise AssertionError("img.load() must not be called for oversized images")
            return None

        def convert(self, target: str) -> np.ndarray:
            return self._array

        def __array__(self, dtype=None):
            return np.asarray(self._array, dtype=dtype)

    fake_rgb = np.array([[[30, 60, 90], [120, 150, 180]]], dtype=np.uint8)
    fake_i32 = np.array([[0, 32_768, 65_535]], dtype=np.int32)
    fake_pil = ModuleType("PIL")
    fake_pil_image = ModuleType("PIL.Image")
    fake_pil_image.DecompressionBombError = FakeDecompressionBombError

    def fake_open(stream):
        payload = stream.read()
        if payload == b"\xff\xd8valid-jpeg\xff\xd9":
            return FakePILImage(fake_rgb, "RGB")
        if payload == b"\xff\xd8gray-jpeg\xff\xd9":
            return FakePILImage(gray, "L")
        if payload == b"\x89PNG-16bit-I":
            return FakePILImage(fake_i32, "I")
        if payload == b"\x89PNG-huge":
            return FakePILImage(gray, "L", width=10_000, height=10_000, fail_on_load=True)
        if payload == b"\x89PNG-bomb":
            raise FakeDecompressionBombError("image exceeds pixel limit")
        raise ValueError("corrupt image")

    fake_pil_image.open = fake_open
    fake_pil.Image = fake_pil_image
    with monkeypatch.context() as mp:
        mp.setitem(sys.modules, "PIL", fake_pil)
        mp.setitem(sys.modules, "PIL.Image", fake_pil_image)
        jpeg_decoded = decode_compressed_image(
            SimpleNamespace(format="jpeg", data=b"\xff\xd8valid-jpeg\xff\xd9")
        )
        assert jpeg_decoded is not None
        assert jpeg_decoded[1] == "rgb8"
        assert np.array_equal(jpeg_decoded[0], fake_rgb)
        gray_decoded = decode_compressed_image(
            SimpleNamespace(format="jpeg", data=b"\xff\xd8gray-jpeg\xff\xd9")
        )
        assert gray_decoded is not None
        assert gray_decoded[1] == "mono8"
        i16_decoded = decode_compressed_image(
            SimpleNamespace(format="png", data=b"\x89PNG-16bit-I")
        )
        assert i16_decoded is not None
        assert i16_decoded[1] == "mono8"
        assert i16_decoded[0].dtype == np.uint8
        assert np.array_equal(i16_decoded[0], np.array([[0, 127, 255]], dtype=np.uint8))
        assert decode_compressed_image(SimpleNamespace(format="png", data=b"\x89PNG-huge")) is None
        assert decode_compressed_image(SimpleNamespace(format="png", data=b"\x89PNG-bomb")) is None
        assert decode_compressed_image(SimpleNamespace(format="jpeg", data=b"bad")) is None

    # Exercise pure-Python PNG zlib bomb protection (oversized decompressed stream rejected).
    import struct
    import zlib

    def _chunk(kind: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + kind
            + payload
            + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)
        )

    bomb_png = (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 0, 0, 0, 0))
        + _chunk(b"IDAT", zlib.compress(b"\x00" * 1024))
        + _chunk(b"IEND", b"")
    )
    with monkeypatch.context() as mp:
        mp.setitem(sys.modules, "PIL", None)
        assert decode_compressed_image(SimpleNamespace(format="png", data=bomb_png)) is None

    # End-to-end pipeline populates stats for valid CompressedImage and stays safe on H.264.
    typestore = get_typestore(Stores.ROS2_HUMBLE)
    types = typestore.types
    Header = types["std_msgs/msg/Header"]
    Time = types["builtin_interfaces/msg/Time"]
    CompressedImage = types["sensor_msgs/msg/CompressedImage"]

    valid_png = _encode_filtered_png(gray, filter_type=0)
    messages = [
        (
            "/camera/png/compressed",
            CompressedImage(
                Header(Time(1, 0), "camera"),
                "png",
                np.frombuffer(valid_png, dtype=np.uint8).copy(),
            ),
            1_000_000_000,
        ),
        (
            "/camera/h264/compressed",
            CompressedImage(
                Header(Time(1, 0), "camera"),
                "h264",
                np.frombuffer(b"\x00\x00\x00\x01\x67bad", dtype=np.uint8).copy(),
            ),
            1_000_000_000,
        ),
    ]
    write_serialized_bag(tmp_path / "input" / "compressed_run", messages)
    config = PipelineConfig(
        input_roots=(tmp_path / "input",),
        output_root=tmp_path / "output",
        excluded_directory_names=frozenset(),
        parquet_batch_size=10,
        analytics=AnalyticsConfig(rate_rules=()),
    )
    manifest = run_pipeline(config)
    bag_output = config.output_root / "bags" / manifest["results"][0]["bag_id"]
    assert pl.read_parquet(bag_output / "domain_records" / "extraction_errors.parquet").is_empty()
    images = pl.read_parquet(bag_output / "domain_records" / "images.parquet")
    valid_row = images.filter(pl.col("topic") == "/camera/png/compressed").row(0, named=True)
    assert valid_row["height"] == 2
    assert valid_row["width"] == 3
    assert valid_row["mean_intensity"] == pytest.approx(55.0)
    assert valid_row["sharpness_score"] is not None and valid_row["sharpness_score"] > 0
    h264_row = images.filter(pl.col("topic") == "/camera/h264/compressed").row(0, named=True)
    assert h264_row["height"] == 0 and h264_row["width"] == 0
    assert h264_row["mean_intensity"] is None and h264_row["sharpness_score"] is None
