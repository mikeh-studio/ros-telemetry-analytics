from pathlib import Path

import pytest

from demo.common.datasets import (
    dataset_catalog,
    resolve_dataset,
    safe_upload_name,
)


def test_catalog_exposes_ready_and_unavailable_public_datasets(tmp_path: Path) -> None:
    fixture = tmp_path / "warehouse.mcap"
    fixture.write_bytes(b"fixture")
    public_bag = tmp_path / "public" / "dynamics_0.bag"
    public_bag.parent.mkdir()
    public_bag.write_bytes(b"public")
    manifest = tmp_path / "datasets.yaml"
    manifest.write_text(
        f"""
datasets:
  lilocbench_dynamics_0:
    public_robotics_suite: true
    local_artifact: {public_bag}
    format: rosbag1
    bytes: 6
    notes: [Small dynamic mission.]
  large_archive_example:
    public_robotics_suite: true
    local_artifact: {tmp_path / "missing.tar"}
    format: rosbag1_in_tar
    notes: [Large opt-in archive.]
""",
        encoding="utf-8",
    )

    catalog = dataset_catalog(
        root=tmp_path,
        fixture_path=fixture,
        upload_dir=tmp_path / "uploads",
        manifest_path=manifest,
    )

    by_id = {dataset.dataset_id: dataset for dataset in catalog}
    assert by_id["warehouse_run_17"].selectable is True
    assert by_id["lilocbench_dynamics_0"].status == "ready"
    assert by_id["large_archive_example"].status == "not_installed"
    assert by_id["large_archive_example"].selectable is False


def test_resolve_dataset_rejects_unavailable_and_unknown_entries(tmp_path: Path) -> None:
    fixture = tmp_path / "warehouse.mcap"
    fixture.write_bytes(b"fixture")
    manifest = tmp_path / "datasets.yaml"
    manifest.write_text(
        """
datasets:
  missing_archive_example:
    public_robotics_suite: true
    local_artifact: missing.zip
    format: rosbag2_sqlite3_in_zip
""",
        encoding="utf-8",
    )
    kwargs = {
        "root": tmp_path,
        "fixture_path": fixture,
        "upload_dir": tmp_path / "uploads",
        "manifest_path": manifest,
    }

    with pytest.raises(ValueError, match="not ready"):
        resolve_dataset("missing_archive_example", **kwargs)
    with pytest.raises(ValueError, match="Unknown dataset"):
        resolve_dataset("path-traversal", **kwargs)


@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        ("mission run.mcap", "mission_run.mcap"),
        ("../robot.bag", "robot.bag"),
        ("telemetry.DB3", "telemetry.db3"),
        ("run..2.mcap", "run.2.mcap"),
        ("a...b..c.bag", "a.b.c.bag"),
    ],
)
def test_safe_upload_name(filename: str, expected: str) -> None:
    from ros_telemetry_analytics.investigations import storage_key

    sanitized = safe_upload_name(filename)
    assert sanitized == expected
    assert ".." not in sanitized
    assert storage_key(f"upload:{sanitized}").startswith("upload__")


def test_safe_upload_name_rejects_archives() -> None:
    with pytest.raises(ValueError, match="supported ROS recording"):
        safe_upload_name("recording.zip")


def test_curated_collection_has_roles_and_hides_deferred_downloads(tmp_path):
    import yaml

    configs = tmp_path / "configs"
    configs.mkdir()
    (tmp_path / "small.bag").write_bytes(b"recording")
    (configs / "investigations.yaml").write_text(
        yaml.safe_dump(
            {
                "datasets": {
                    "small": {
                        "name": "Real sample",
                        "input": "small.bag",
                        "purpose": "Scan comparison",
                        "role": "real_recording",
                        "bytes": 9,
                    },
                    "later": {
                        "name": "Deferred",
                        "input": "missing.bag",
                        "purpose": "Later",
                        "role": "real_recording",
                    },
                }
            }
        )
    )
    catalog = dataset_catalog(
        root=tmp_path, fixture_path=tmp_path / "demo.mcap", upload_dir=tmp_path / "uploads"
    )
    by_id = {d.dataset_id: d for d in catalog}
    assert by_id["small"].selectable and by_id["small"].catalog_visible
    assert not by_id["later"].catalog_visible
    assert by_id["warehouse_run_17"].role == "controlled_demo"
    assert "1×1" in by_id["warehouse_run_17"].description


def test_investigation_profile_does_not_assume_periodic_commands():
    from ros_telemetry_analytics.config import load_pipeline_config

    root = Path(__file__).resolve().parents[2]
    config = load_pipeline_config(root / "configs/public_robotics/lilocbench_investigation.yaml")
    assert config.analytics.expected_rate("/dingo_velocity_controller/cmd_vel") is None
    assert config.analytics.expected_rate("/laser_scan_front/scan") == 15


def test_catalog_discovers_local_roots_and_handles_missing_configs(tmp_path: Path) -> None:
    local_dir = tmp_path / "bags"
    local_dir.mkdir()
    mcap = local_dir / "mission_alpha.mcap"
    mcap.write_bytes(b"mcap-bytes")
    ros2_dir = local_dir / "ros2_capture"
    ros2_dir.mkdir()
    (ros2_dir / "metadata.yaml").write_text(
        "rosbag2_bagfile_information:\n  storage_identifier: sqlite3\n",
        encoding="utf-8",
    )
    (ros2_dir / "ros2_capture_0.db3").write_bytes(b"sqlite-bytes")

    catalog = dataset_catalog(
        root=tmp_path / "empty_root",
        fixture_path=tmp_path / "missing_fixture.mcap",
        upload_dir=tmp_path / "missing_uploads",
        local_roots=[local_dir, tmp_path / "nonexistent_dir"],
    )

    local_entries = [item for item in catalog if item.source == "local_filesystem"]
    assert len(local_entries) == 2
    by_path = {item.path: item for item in local_entries}

    mcap_entry = by_path[mcap.resolve()]
    assert mcap_entry.dataset_id.startswith("local:")
    assert mcap_entry.role == "local_recording"
    assert mcap_entry.file_format == "rosbag2_mcap"
    assert mcap_entry.status == "ready"
    assert mcap_entry.selectable is True
    assert mcap_entry.size_bytes == len(b"mcap-bytes")

    dir_entry = by_path[ros2_dir.resolve()]
    assert dir_entry.dataset_id.startswith("local:")
    assert dir_entry.role == "local_recording"
    assert dir_entry.file_format == "rosbag2_sqlite3"
    assert dir_entry.status == "ready"
    assert dir_entry.selectable is True

    resolved = resolve_dataset(
        mcap_entry.dataset_id,
        root=tmp_path / "empty_root",
        fixture_path=tmp_path / "missing_fixture.mcap",
        upload_dir=tmp_path / "missing_uploads",
        local_roots=[local_dir],
    )
    assert resolved.path == mcap.resolve()


def test_uploaded_catalog_ignores_symlinks_escaping_upload_dir(tmp_path: Path) -> None:
    outside = tmp_path / "outside.mcap"
    outside.write_bytes(b"secret-bag")
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    inside = upload_dir / "valid.mcap"
    inside.write_bytes(b"inside-bag")
    escaped_link = upload_dir / "escape.mcap"
    escaped_link.symlink_to(outside)

    catalog = dataset_catalog(
        root=tmp_path / "empty_root",
        fixture_path=tmp_path / "missing_fixture.mcap",
        upload_dir=upload_dir,
    )
    upload_ids = {item.dataset_id for item in catalog if item.source == "user_upload"}
    assert "upload:valid.mcap" in upload_ids
    assert "upload:escape.mcap" not in upload_ids
