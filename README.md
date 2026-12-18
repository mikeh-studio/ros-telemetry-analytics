# <img src="docs/images/ros-workbench-logo.svg" alt="" width="32" height="32" align="absmiddle" /> ROS Telemetry Analytics

Offline-first ROS bag triage and CI regression workbench. Find suspicious
intervals in `.mcap`, `.bag`, and `.db3` recordings, inspect deterministic
evidence and source samples, export bounded `.mcap` incident clips, and catch
run-to-run regressions in CI—without requiring a ROS runtime, Docker, Kafka,
or Flink.

The goal is to help you decide **where to investigate next**, with the evidence
and its limits visible. A warning does not establish a physical root cause.

## 30-second offline quickstart

Python 3.11+ on macOS or Linux; no ROS installation, CUDA, simulator, or Docker
required:

```bash
git clone https://github.com/mikeh-studio/ros-telemetry-analytics.git
cd ros-telemetry-analytics
make setup
```

### 1. Local offline Workbench (`ros-telemetry serve`)

Build the web UI once (auto-detected from `demo/web/dist`), then point the
workbench at any folder of `.mcap`, `.bag`, or `.db3` recordings:

```bash
npm --prefix demo/web ci && npm --prefix demo/web run build
.venv/bin/ros-telemetry serve ./my-bags
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). The workbench starts in
**Offline mode** directly on the **Recording** tab:

- Pick any discovered recording from `./my-bags` or upload a `.mcap`, `.bag`,
  or `.db3` file in the browser (256 MiB per file by default).
- Click **Analyze recording** to extract topic signals, detect timing/sensor
  anomalies, and generate deterministic rule-based incident explanations—no LLM,
  API key, or replay stack required.
- Inspect aligned plots, source image/scan previews, observations, uncertainty,
  and suggested next checks.
- Click **Download clip (.mcap)** to export a bounded `.mcap` slice around the
  incident (default ±2 s padding) for Foxglove or Rerun, or **Copy time range**
  for tickets and logs.

### 2. Deterministic CI regression diff (`ros-telemetry diff`)

Compare a baseline and candidate recording (raw `.mcap`/`.bag`/`.db3`/ROS 2
directory or previously analyzed bag directories):

```bash
.venv/bin/ros-telemetry diff \
  --baseline run_a.mcap \
  --candidate run_b.mcap \
  --output diff_out
```

Writes `diff_out/diff.json` ([`schemas/bag-diff-v1.schema.json`](schemas/bag-diff-v1.schema.json))
and a PR-ready `diff_out/diff_report.md`, and exits with a deterministic status
code for CI gates:

- `0` — `PASS` (no missing topics, rate/gap regressions, new anomaly groups, or degraded domain metrics)
- `1` — `REGRESSION`
- `2` — `INVALID` (unreadable input, invalid threshold, or missing artifacts)

### 3. Batch directory QA (`ros-telemetry analyze`)

Analyze a directory of recordings into inspectable Parquet tables and Markdown
reports—including decoded `CompressedImage` (JPEG/PNG) brightness/sharpness
checks and header-vs-receive timestamp skew checks (`header_receive_skew_p95_ms`,
`header_receive_skew_max_abs_ms`, `header_stamp_skew`):

```bash
.venv/bin/ros-telemetry analyze --input ./my-bags --output data/bronze
# Or using configs/pipeline.yaml (inputs under data/raw/):
make analyze
```

Start with `data/bronze/latest_report.md`. Each recording also writes
`summary.json`, `bag_report.md`, and structured Parquet evidence in
`data/bronze/bags/<bag-id>/`.

## ROS Workbench workspaces

**ROS Workbench** brings five focused views into one local interface:

- **Recording (default in offline mode):** analyze local, uploaded, or
  registered recordings; inspect deterministic incident explanations, plots,
  source samples, and the **TF Tree & QoS Audit** panel (frame graph, static vs.
  dynamic edges, ROS 2 QoS/clock checks); and export bounded `.mcap` incident
  clips.
- **Corpus:** search across all prepared recordings by free text, topic, warning
  type, severity, or domain metric threshold (`ros-telemetry search` on CLI) and
  jump straight to matching incidents.
- **Compare:** compare two prepared recordings side by side for topic rate/gap
  deltas, semantic incident-group counts and per-minute rates, comparability
  warnings, and domain metric shifts, with one-click Markdown export.
- **Telemetry (optional streaming stack):** replay a mission through Kafka and
  Flink to inspect event-time topic delivery, gaps, and checkpoint recovery.
- **Localization:** compare an AMCL failure detector with published reference
  trajectories and labels to understand missed events and false alarms.

| Workspace    | Available immediately                             | Additional input                          |
| ------------ | ------------------------------------------------- | ----------------------------------------- |
| Recording    | Offline analysis for local & uploaded recordings  | Optional installed public recordings      |
| Corpus       | Cross-recording search across prepared bundles    | Two or more prepared recordings           |
| Compare      | Side-by-side recording & incident comparison      | Two or more prepared recordings           |
| Telemetry    | Optional streaming overlay (synthetic warehouse)  | Optional uploaded or installed recordings |
| Localization | Availability guidance                             | Compatible saved detector evaluation      |

Navigation is archived from the active UI pending compatible paired navigation
evidence. Its offline evaluator, fixtures, and viewer source remain available;
see the [archived navigation guide](docs/navigation-regression.md).

<img src="docs/images/telemetry-desktop.png" alt="ROS Workbench desktop view with mission timeline and topic health" width="800">

_ROS Workbench in streaming replay mode._

## Docker Compose

### Default: lean offline Workbench (`api` + `web`)

```bash
mkdir -p data/investigations data/raw/local
docker compose up --build
```

Starts only the `api` (with `WORKBENCH_MODE=offline` and `./data/raw/local`
mounted read-only as `LOCAL_BAG_ROOTS`) and `web` containers—no Kafka, Flink,
or replayer required. Open [http://localhost:3000](http://localhost:3000) to
upload recordings or analyze bags placed in `data/raw/local`.

### Optional: full streaming replay stack (Kafka + Flink + Replayer)

```bash
mkdir -p data/investigations
docker compose -f compose.yaml -f compose.streaming.yaml up --build
```

Adds Apache Kafka 4.1, Apache Flink 2.2, and the MCAP replayer for the
streaming telemetry workflow and [reliability case study](docs/reliability-case-study.md).
Open [http://localhost:3000](http://localhost:3000), switch to **Telemetry**,
and run the built-in warehouse mission (1×, 5×, or 1× camera-dropout).

Both Compose configurations bind published ports (`3000`, `8000`, and `8081`
when streaming is enabled) to `127.0.0.1` only without authentication. See the
[local demo security boundary](docs/workbench.md#local-demo-security-boundary)
before changing network access or upload limits.

### Hosted read-only demo

Serve pre-built investigation bundles and the saved localization evaluation in
read-only mode (uploads and analysis rebuilds disabled):

```bash
# Local preview of hosted read-only mode
.venv/bin/ros-telemetry serve --public-demo

# Single non-root container (serves built SPA + API on port 8000)
docker build -f Dockerfile.hosted -t ros-workbench-demo . && docker run -p 8000:8000 ros-workbench-demo
```

## Guides

| Use case                                            | Guide                                                                                           |
| --------------------------------------------------- | ----------------------------------------------------------------------------------------------- |
| Investigate recordings, incidents, and clip exports | [Recording investigations](docs/recording-investigations.md)                                    |
| Run ROS Workbench (offline mode & streaming replay) | [ROS Workbench](docs/workbench.md)                                                              |
| Configure batch checks and inspect Parquet outputs  | [Bag analysis](docs/bag-analysis.md)                                                            |
| Evaluate localization detection                     | [Localization evaluation](docs/localization-evaluation.md)                                      |
| Connect live ROS 2 topics                           | [Optional gateway and simulation](docs/live-ros2.md)                                            |
| Understand implementation and validation limits     | [Architecture](docs/architecture.md) · [Reliability case study](docs/reliability-case-study.md) |

**Status: Alpha.** Intended for engineering triage, CI regression checks, and
dataset QA, not safety-critical control or certification. Rate and gap checks
use recorded receive timestamps (header-vs-receive skew is reported separately
for stamped domains); they do not establish hardware clock synchronization or
sensor accuracy. Live ROS 2 integration has separate runtime requirements; its
tested scope is in the [reliability case study](docs/reliability-case-study.md).

Browse the [documentation index](docs/README.md) for every guide.

## Repository map

| Path                                           | Purpose                                                                |
| ---------------------------------------------- | ---------------------------------------------------------------------- |
| `src/ros_telemetry_analytics/`                 | Python ingestion, analysis, diff, clip export, evaluators, and CLI     |
| `demo/api/`, `demo/replayer/`, `demo/gateway/` | Local API/workbench server, optional replayer, and ROS 2 gateway       |
| `demo/web/`                                    | Workbench UI, component tests, and Playwright/CLI contract checks      |
| `streaming/flink-job/`                         | Optional Java Flink event-time streaming job and tests                 |
| `configs/`, `schemas/`                         | Runtime profiles and versioned JSON data contracts                     |
| `tests/`, `scripts/`                           | Python tests, preparation tools, and integration evaluations           |
| `docs/`, [`examples/`](examples/README.md)     | Guides and screenshots; runnable fixtures and saved experiment results |
| `data/`                                        | Ignored runtime outputs and downloads                                  |

## Development

```bash
make setup
make format
make lint
make test
npm --prefix demo/web ci
npm --prefix demo/web test
make test-contract
npm --prefix demo/web run build
```

See [contributing](CONTRIBUTING.md) for test expectations and
[validation datasets](docs/validation-data.md) for optional public recordings.
Report vulnerabilities through [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE) for source code. Recordings and other third-party inputs retain
their own licenses.
