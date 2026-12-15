# Documentation

Start with the [project overview and quickstart](../README.md).

## Use the workbench

- [ROS Workbench](workbench.md): offline-first triage (`ros-telemetry serve`, `WORKBENCH_MODE=offline`, lean `compose.yaml`), optional streaming replay (`compose.streaming.yaml`), and saved evaluations.
- [Recording investigations](recording-investigations.md): on-demand analysis of local/uploaded recordings, deterministic incident explanations, bounded `.mcap` clip exports, `ros-telemetry diff`, and the dataset audit.
- [Bag analysis](bag-analysis.md): batch commands (`analyze`, `discover`), `CompressedImage`/skew checks, supported formats, and output contracts.
- [Localization evaluation](localization-evaluation.md): detector studies and interpretation limits.
- [Archived Navigation regression](navigation-regression.md): offline paired scoring, evidence contracts and remaining simulator work.
- [Live ROS 2](live-ros2.md): gateway setup, simulation and repeatable fault experiments.

## Understand and validate

- [Architecture](architecture.md): offline-first workbench, dynamic investigation registry, `diff`/`clip_export` contracts, optional streaming replay semantics, and boundaries.
- [Reliability case study](reliability-case-study.md): experiment results, failures that changed the design, evaluation rules and remaining gaps.
- [Validation datasets](validation-data.md): optional public inputs and reproducibility.

The [examples index](../examples/README.md) separates runnable fixtures, notebooks and
sample reports from saved experiment results. Saved results describe the run that
produced them, not the current checkout. Generated recordings and analysis outputs
belong under ignored `data/` paths.

For repository maintenance, see [contributing](../CONTRIBUTING.md), [security](../SECURITY.md), the [changelog](../CHANGELOG.md), and [license](../LICENSE).
