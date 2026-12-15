from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
import logging
import os
import re
import sys
from pathlib import Path

import yaml

from ros_telemetry_analytics.assets import download_asset, load_asset_config
from ros_telemetry_analytics.config import DEFAULT_CONFIG_PATH, load_pipeline_config
from ros_telemetry_analytics.diff import compare_recordings
from ros_telemetry_analytics.discovery import discover_bags
from ros_telemetry_analytics.localization_eval import (
    LocalizationEvalConfig,
    evaluate_localization_files,
)
from ros_telemetry_analytics.localization_study import run_localization_study
from ros_telemetry_analytics.navigation_regression import evaluate_navigation_file
from ros_telemetry_analytics.pipeline import run_pipeline
from ros_telemetry_analytics.public_suite import run_public_robotics_suite


def _path(value: str) -> Path:
    return Path(value).expanduser()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ros-telemetry",
        description="Discover and analyze ROS bag telemetry without a ROS installation.",
    )
    parser.add_argument("--verbose", action="store_true", help="Enable detailed logs.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    discover = subparsers.add_parser("discover", help="List canonical ROS bag inputs.")
    discover.add_argument("--config", type=_path, default=DEFAULT_CONFIG_PATH)
    discover.add_argument("--input", type=_path, action="append", dest="inputs")

    analyze = subparsers.add_parser("analyze", help="Discover, ingest, and analyze all bags.")
    analyze.add_argument("--config", type=_path, default=DEFAULT_CONFIG_PATH)
    analyze.add_argument("--input", type=_path, action="append", dest="inputs")
    analyze.add_argument("--output", type=_path)
    analyze.add_argument("--force", action="store_true", help="Reprocess unchanged bags.")
    analyze.add_argument(
        "--fail-fast",
        action="store_true",
        help="Stop after the first bag failure.",
    )

    assets = subparsers.add_parser("download", help="Download configured NVIDIA sample assets.")
    selection = assets.add_mutually_exclusive_group(required=True)
    selection.add_argument("--asset", help="Configured asset key to download.")
    selection.add_argument("--all", action="store_true", help="Download every configured asset.")

    localization = subparsers.add_parser(
        "evaluate-localization",
        help="Evaluate an observable-only localization detector against TUHH labels.",
    )
    localization.add_argument(
        "--input",
        type=_path,
        action="append",
        dest="inputs",
        required=True,
        help="Extracted TUHH processed Parquet member; repeat for multiple members.",
    )
    localization.add_argument("--output", type=_path, required=True)
    localization.add_argument("--particle-spread-threshold-m", type=float, default=0.4)
    localization.add_argument("--pose-jump-threshold-m", type=float, default=0.5)
    localization.add_argument("--event-merge-gap-ms", type=float, default=500.0)
    localization.add_argument("--event-tolerance-ms", type=float, default=100.0)
    localization.add_argument("--recovery-hold-ms", type=float, default=0.0)
    localization.add_argument("--heading-spread-threshold-rad", type=float)

    study = subparsers.add_parser(
        "study-localization", help="Compare detectors with a frozen environment-held-out split."
    )
    study.add_argument("--input-dir", type=_path, required=True)
    study.add_argument("--output", type=_path, required=True)
    study.add_argument("--manifest", type=_path, default=Path("configs/localization_study.json"))

    public_suite = subparsers.add_parser(
        "validate-public-robotics",
        help="Run installed public robotics dataset profiles.",
    )
    public_suite.add_argument("--manifest", type=_path)
    public_suite.add_argument("--force", action="store_true")
    navigation = subparsers.add_parser(
        "evaluate-navigation", help="Score and compare paired simulator navigation evidence."
    )
    navigation.add_argument("--input", type=_path, required=True)
    navigation.add_argument("--output", type=_path, required=True)

    serve = subparsers.add_parser(
        "serve",
        help="Launch the offline ROS recording triage workbench without Kafka or Flink.",
    )
    serve.add_argument(
        "paths",
        nargs="*",
        type=_path,
        help="Optional bag files or directories to expose in the workbench.",
    )
    serve.add_argument(
        "--input",
        type=_path,
        action="append",
        dest="inputs",
        help="Bag file or directory to expose in the workbench; repeat for multiple roots.",
    )
    serve.add_argument(
        "--output",
        type=_path,
        default=Path("data/investigations"),
        help="Directory for prepared investigation bundles (default: data/investigations).",
    )
    serve.add_argument(
        "--upload-dir",
        type=_path,
        default=Path("data/uploads"),
        help="Directory for browser-uploaded recordings (default: data/uploads).",
    )
    serve.add_argument(
        "--host",
        default="127.0.0.1",
        help="Host interface to bind (default: 127.0.0.1).",
    )
    serve.add_argument(
        "--port",
        type=int,
        default=8000,
        help="Port to listen on (default: 8000).",
    )
    serve.add_argument(
        "--static-dir",
        type=_path,
        default=None,
        help="Built frontend directory containing index.html (auto-detects demo/web/dist).",
    )
    serve.add_argument(
        "--public-demo",
        action="store_true",
        help=(
            "Run in read-only public demo mode "
            "(disables uploads and analysis rebuilds; serves pre-built bundles)."
        ),
    )

    diff_parser = subparsers.add_parser(
        "diff",
        help="Compare baseline and candidate ROS recordings or analyzed bag directories.",
    )
    diff_parser.add_argument("--baseline", type=_path, required=True)
    diff_parser.add_argument("--candidate", type=_path, required=True)
    diff_parser.add_argument("--output", type=_path, default=None)
    diff_parser.add_argument("--config", type=_path, default=None)
    diff_parser.add_argument("--rate-drop-ratio", type=float, default=0.2)
    diff_parser.add_argument("--gap-increase-ratio", type=float, default=1.5)
    diff_parser.add_argument("--min-gap-increase-ms", type=float, default=25.0)
    return parser


def _serve(args: argparse.Namespace) -> int:
    if not 1 <= args.port <= 65535:
        logging.error("Port must be between 1 and 65535, got %s", args.port)
        return 2

    repo_root = Path(__file__).resolve().parents[2]
    app_root = repo_root if (repo_root / "demo").is_dir() else Path.cwd().resolve()
    resolved_static: Path | None = None
    if args.static_dir is not None:
        resolved_static = args.static_dir.resolve()
        if not (resolved_static / "index.html").is_file():
            logging.error("Static UI directory does not contain index.html: %s", resolved_static)
            return 2
    else:
        default_dist = app_root / "demo/web/dist"
        if (default_dist / "index.html").is_file():
            resolved_static = default_dist.resolve()

    try:
        import fastapi  # noqa: F401
        import uvicorn
    except ImportError:
        print(
            "The workbench server requires the optional demo dependencies. "
            "Install them with: pip install 'ros-telemetry-analytics[demo]'",
            file=sys.stderr,
        )
        return 2

    os.environ["WORKBENCH_MODE"] = "offline"
    if args.public_demo:
        os.environ["WORKBENCH_PUBLIC_DEMO"] = "1"
    os.environ["INVESTIGATIONS_DIR"] = str(args.output.resolve())
    os.environ["DATASET_UPLOAD_DIR"] = str(args.upload_dir.resolve())
    raw_inputs = [*(args.paths or ()), *(args.inputs or ())]
    if raw_inputs:
        os.environ["LOCAL_BAG_ROOTS"] = os.pathsep.join(str(path.resolve()) for path in raw_inputs)
    if resolved_static is not None:
        os.environ["WORKBENCH_STATIC_DIR"] = str(resolved_static)
    else:
        os.environ.pop("WORKBENCH_STATIC_DIR", None)

    if (app_root / "demo").is_dir() and str(app_root) not in sys.path:
        sys.path.insert(0, str(app_root))
        importlib.invalidate_caches()

    try:
        app_spec = importlib.util.find_spec("demo.api.app")
    except (ModuleNotFoundError, ValueError):
        app_spec = None
    if app_spec is None:
        print(
            "Could not import 'demo.api.app'. Run 'ros-telemetry serve' from the "
            "repository root or ensure the 'demo' package is on PYTHONPATH.",
            file=sys.stderr,
        )
        return 2

    uvicorn.run("demo.api.app:app", host=args.host, port=args.port)
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(message)s",
    )

    if args.command == "serve":
        return _serve(args)

    if args.command == "diff":
        try:
            diff_result = compare_recordings(
                args.baseline,
                args.candidate,
                config_path=args.config,
                output_dir=args.output,
                rate_drop_ratio_warn=args.rate_drop_ratio,
                gap_increase_ratio_warn=args.gap_increase_ratio,
                min_gap_increase_ms=args.min_gap_increase_ms,
            )
        except (
            ValueError,
            OSError,
            yaml.YAMLError,
            KeyError,
            TypeError,
            OverflowError,
            re.error,
        ) as error:
            logging.error("Recording diff failed: %s", error)
            print(
                json.dumps(
                    {"status": "INVALID", "reasons": [str(error)], "counts": {}},
                    indent=2,
                )
            )
            return 2
        print(
            json.dumps(
                {key: diff_result[key] for key in ("status", "reasons", "counts")},
                indent=2,
            )
        )
        return {"PASS": 0, "REGRESSION": 1, "INVALID": 2}.get(diff_result["status"], 2)

    if args.command == "evaluate-navigation":
        try:
            summary = evaluate_navigation_file(args.input, args.output)
        except (ValueError, KeyError, TypeError, OSError, RecursionError, OverflowError) as error:
            logging.error("Navigation evaluation failed: %s", error)
            return 2
        print(
            json.dumps(
                {key: summary[key] for key in ("status", "evidence_kind", "counts", "reasons")},
                indent=2,
            )
        )
        return {"PASS": 0, "REGRESSION": 1, "INVALID": 2, "INCONCLUSIVE": 3}[summary["status"]]

    if args.command == "download":
        assets = load_asset_config()
        selected = list(assets) if args.all else [args.asset]
        unknown = [name for name in selected if name not in assets]
        if unknown:
            raise SystemExit(f"Unknown asset(s): {', '.join(unknown)}")
        for name in selected:
            output = download_asset(name, assets[name])
            print(f"{name}: {output}")
        return 0

    if args.command == "evaluate-localization":
        summary = evaluate_localization_files(
            args.inputs,
            args.output,
            LocalizationEvalConfig(
                particle_spread_warn_m=args.particle_spread_threshold_m,
                pose_jump_warn_m=args.pose_jump_threshold_m,
                event_merge_gap_ms=args.event_merge_gap_ms,
                event_tolerance_ms=args.event_tolerance_ms,
                recovery_hold_ms=args.recovery_hold_ms,
                heading_spread_warn_rad=args.heading_spread_threshold_rad,
            ),
        )
        print(json.dumps(summary, indent=2))
        return 0

    if args.command == "study-localization":
        summary = run_localization_study(args.input_dir, args.output, args.manifest)
        print(json.dumps(summary["aggregates"], indent=2))
        return 0

    if args.command == "validate-public-robotics":
        kwargs = {"force": args.force}
        if args.manifest is not None:
            kwargs["manifest_path"] = args.manifest
        summary = run_public_robotics_suite(**kwargs)
        print(json.dumps(summary, indent=2))
        return 1 if summary["failed_count"] else 0

    config = load_pipeline_config(
        args.config,
        input_roots=args.inputs,
        output_root=getattr(args, "output", None),
    )
    if args.command == "discover":
        sources = discover_bags(config.input_roots, config.excluded_directory_names)
        print(json.dumps([source.to_dict() for source in sources], indent=2))
        return 0

    manifest = run_pipeline(config, force=args.force, fail_fast=args.fail_fast)
    print(json.dumps(manifest, indent=2))
    return 1 if manifest["failed_count"] or manifest["discovered_count"] == 0 else 0
