# ROS Workbench

[Back to README](../README.md)

ROS Workbench is an offline-first local interface for ROS bag triage, with an
optional Kafka/Flink streaming stack for recorded mission replay and live ROS 2
telemetry.

Select a recording once, then use **Recording**, **Corpus**, **Compare**, **Telemetry**, or
**Localization**:

- **Recording (default in offline mode):** analyze local folders, browser
  uploads, or installed public datasets; inspect deterministic incident
  explanations, synchronized plots, source previews, and the **TF Tree & QoS
  Audit** panel (frame graph, static vs. dynamic edges, ROS 2 QoS/clock audit);
  and export bounded `.mcap` incident clips.
- **Corpus (workspace view):** search and filter across all prepared recordings
  using a normalized Polars analytical index (free-text search, topic, warning
  type, severity, and numeric domain metric thresholds) and jump directly to the
  matching recording incident.
- **Compare (workspace view):** compare any two prepared recordings side by side
  for topic rate/gap deltas, semantic incident-group counts and per-minute rates,
  comparability warnings, and domain metric shifts, with one-click Markdown
  export for PRs and bug reports.
- **Telemetry (optional streaming overlay):** replay a selectable recording
  through Kafka and Flink to inspect event-time topic delivery, gaps, and
  checkpoint recovery.
- **Localization:** inspect prepared AMCL failure-detector evaluations against
  reference trajectories and labels.

Navigation is archived from the active UI; its offline evaluator and viewer
source remain available for future integration. Availability is shown separately
for each active tab. See the [recording guide](recording-investigations.md) for
the **Analyze recording**, **Rebuild evidence**, and clip export flows.

## Start ROS Workbench

### Option 1: Single-process offline mode (no Docker, no Kafka/Flink)

Build the frontend bundle once (`demo/web/dist`), then point `ros-telemetry serve`
at any local folder of `.mcap`, `.bag`, or `.db3` recordings:

```bash
make setup
npm --prefix demo/web ci && npm --prefix demo/web run build
.venv/bin/ros-telemetry serve ./my-bags
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). The API runs with
`WORKBENCH_MODE=offline`: the header shows an **Offline mode** badge, the app
opens directly on **Recording**, and SSE/Flink polling is disabled. Uploading a
file in the browser automatically selects it and opens **Recording** so you can
click **Analyze recording** immediately.

### Option 2: Lean Docker Compose (default, offline mode)

```bash
mkdir -p data/investigations data/raw/local
docker compose up --build
```

Starts only `api` (`WORKBENCH_MODE=offline`, mounting `./data/raw/local`
read-only as `LOCAL_BAG_ROOTS`) and `web`. Open
[http://localhost:3000](http://localhost:3000).

### Option 3: Optional streaming replay stack (Kafka + Flink + Replayer)

```bash
mkdir -p data/investigations
docker compose -f compose.yaml -f compose.streaming.yaml up --build
```

Starts Kafka 4.1, Flink 2.2, the MCAP replayer, FastAPI projection (`WORKBENCH_MODE=streaming`),
and the React UI, including the deterministic 90-second warehouse MCAP mission
for `robot-17`. Then open:

- ROS Workbench: [http://localhost:3000](http://localhost:3000)
- Projection API: [http://localhost:8000/api/runs/current/snapshot](http://localhost:8000/api/runs/current/snapshot)
- Flink dashboard: [http://localhost:8081](http://localhost:8081)

## Offline triage and CI diffs

In offline mode, pick any local recording (`LOCAL_BAG_ROOTS`), uploaded file
(`upload:*`), or installed public dataset, then click **Analyze recording** in
the **Recording** tab. Once preparation finishes, select any detected incident
to inspect deterministic observations, linked plots, and source samples, click
**Download clip (.mcap)** to export a bounded `.mcap` slice (default ±2 s
padding) for Foxglove or Rerun, or click **Copy time range** to copy both
relative seconds and nanosecond bounds.

For automated CI regression gates between two runs (raw bags or analyzed
directories), run `ros-telemetry diff`:

```bash
.venv/bin/ros-telemetry diff \
  --baseline run_a.mcap \
  --candidate run_b.mcap \
  --output diff_out
```

This writes `diff_out/diff.json` ([`schemas/bag-diff-v1.schema.json`](../schemas/bag-diff-v1.schema.json))
and `diff_out/diff_report.md`, and returns exit code `0` (`PASS`), `1`
(`REGRESSION`), or `2` (`INVALID`).

## Local demo security boundary

Both `ros-telemetry serve` and Docker Compose are intended for one trusted
local operator. `ros-telemetry serve` binds `127.0.0.1:8000` by default;
Compose binds the web (`3000`), API (`8000`), and—when the streaming overlay is
enabled—Flink management (`8081`) ports to `127.0.0.1`, including when the live
gateway and simulation overlays are used. Container services still listen on
their internal network so the stack can communicate.

The API and Flink endpoints have no authentication or authorization. Loopback
binding limits host network exposure; it does not protect against untrusted
local processes or browser-origin attacks. CORS is not an authentication or
CSRF boundary. Do not expose this stack through public bindings, tunnels, port
forwarding, or a shared proxy without adding authentication and authorization
for data, uploads, replay controls, and management routes. Restrict Flink job
submission and management to trusted operators: submitted jobs can execute code.

Uploads are capped at 256 MiB (268435456 bytes) per request, including streaming
requests without a Content-Length header. Oversized streams are rejected and
their partial file is removed. To deliberately allow a larger local recording,
set a positive byte limit before creating the API container, for example:

```bash
DATASET_UPLOAD_MAX_BYTES=536870912 docker compose up --build
```

This per-request limit does not cap total stored data or concurrent work.
Shared use also requires per-user storage quotas, request/concurrency limits,
and an upload retention policy. Monitor the persistent `dataset-uploads`
volume even for local use. Existing running containers must be recreated to
apply changed port bindings or upload settings.

## Replay recordings (streaming overlay)

Start the streaming overlay (`docker compose -f compose.yaml -f compose.streaming.yaml up --build`)
and choose an available dataset in **Telemetry** before starting a 1x or 5x
replay. The catalog lists the TUM and LILocBench datasets in
`configs/public_test_datasets.yaml`; datasets that have not been downloaded or
extracted remain visible but disabled. Uploads accept one
direct `.bag`, `.mcap`, or `.db3` recording at a time and persist in the local
`dataset-uploads` Docker volume (or `--upload-dir` under `ros-telemetry serve`).
Uploaded recordings can be both analyzed offline in **Recording** and replayed
in **Telemetry** when the streaming stack is running. The built-in warehouse
mission also supports the 1x camera-dropout scenario for exercising late
arrivals, gap detection, and recovery. The streaming overlay includes:

- independent Kafka, Flink, projection, and replayer readiness
- bounded out-of-orderness, allowed lateness, idle-partition detection, and
  sliding event-time windows
- checkpointed Flink state and exactly-once Kafka sinks
- persistent replay epochs and transactional SQLite projection offsets
- independently verified per-topic summary files

The main **Monitored Topics** view lists the topics observed in the selected
run, with a short explanation of their role, delivery health, and incident onset
when available. Selecting a signal opens its longer explanation and inspection
details. Topics with rate monitoring disabled show their latest retained update
instead of a rate target. Delivery health does not establish sensor accuracy.

Gateway streams live in a separate, collapsible **Telemetry Pipeline** section.
Delivery faults open it automatically and display a notice above the robot
signals. Initial connection/readiness checks keep health unconfirmed without
opening the fault panel; confirmed service failures and disconnections still
open it immediately. Gateway events show observed time, type, affected topic, severity when
reported, and available attributes; silence is not treated as a rate fault.
Event evidence uses the existing sampled projection (first accepted observation
per topic per second, retaining up to 180 samples per topic), so it is not a
complete event log. Earlier events do not establish that a fault remains active.
All streams remain included in monitoring, incident evidence, and summary
verification; the grouping changes their presentation.

For public recordings and uploads, cadence baselines count all messages in
representative active source-time windows, preserving batches and coincident
timestamps while excluding long outages. Recognized continuous sensor and
robot-state types stay monitored
when they stop early or become irregular; static transforms and known event
types are exempt. Custom or unknown message types need sustained regular
cadence across most of the recording and may have cadence monitoring disabled.
These inferred expectations are estimates: on-demand sensor streams and
recordings dominated by missing samples need an explicit sensor profile for
reliable thresholds. Per-upload profiles are not yet supported; the built-in
warehouse mission uses its declared configuration.

Exercise TaskManager checkpoint recovery during an active mission:

```bash
./scripts/demo_recovery.sh
```

Compare a completed clean run with the batch-analysis oracle:

```bash
docker compose exec api \
  python scripts/compare_demo_oracle.py <run-id> --root /app
```

For live gateway and Nav2 configuration, see [Live ROS 2](live-ros2.md).
See [`docs/architecture.md`](../docs/architecture.md) for the
data flow, [`configs/streaming_demo.yaml`](../configs/streaming_demo.yaml) for
runtime values, and [`schemas/`](../schemas/) for versioned JSON contracts.

The browser regression tests (`e2e/offline-triage.spec.js`,
`e2e/recording-incidents.spec.js`, and `e2e/signal-groups.spec.js`) use mocked
API fixtures and can run against a local Vite server with Chromium or WebKit,
without Docker, Kafka, or Flink:

```bash
cd demo/web
npx playwright install webkit
# Start npm run dev in another terminal.
WORKBENCH_BROWSER=webkit npm run test:e2e -- e2e/offline-triage.spec.js e2e/signal-groups.spec.js
```

These browser fixtures validate presentation and interaction; they do not replace
a live ROS/Kafka/Flink end-to-end run.

## Localization investigation

Choose the **Localization** tab to inspect the separate saved evaluation.
**Telemetry** also includes a direct entry point.
Switching tabs preserves the selected event, filter, and playback cursor, and
pauses investigation playback when leaving it. The tab controls support
Left/Right arrows and Home/End for keyboard navigation.
The recording name, duration, configuration fingerprint, and detector version
(if recorded) identify the evidence. Aggregate scores and recorded thresholds
are under **Evaluation results and detector configuration**.

Filter detected events, missed events, or false alarms, then select a case.
Previous/next event controls traverse the selected category. Each case loads
full-resolution samples spanning its labeled and matched detector interval,
with up to five seconds of context on either side. The interval stays within
one run, source file, and segment; the faint route shows a sampled overview of
that same segment. This playback clock is independent of mission replay.

Play/pause, speed, looping, sample stepping, and the time slider control both
position markers and the evidence charts. Clicking an evidence chart also sets
the shared time cursor. Missing samples and recording boundaries break plotted
lines; position markers disappear within gaps. Duplicate timestamps remain
available through sample stepping. Position error and published failure labels
are evaluation-only; particle spread, pose jumps, detector scores, and alert
state are operational signals. Heading spread appears when configured.

**Why this outcome?** reports the saved event match, threshold crossings,
detection delay, and recovery timing. It does not infer a physical cause or
rerun the detector. Missing inputs are disclosed. Event-matching and recovery
settings can explain why a crossing does not produce a matched event.

The read-only `/api/localization/interval` endpoint requires the case ID and
evaluation fingerprint from `/api/localization/evaluation`. It rejects stale
evaluation selections and intervals exceeding 25,000 samples instead of silently
downsampling investigative evidence. Older evaluations without the necessary
artifacts retain their saved overview and scores, with an explicit notice that
detailed investigation is unavailable.

## Navigation comparisons

Navigation is archived from the active UI. The [archived guide](navigation-regression.md)
documents the retained evaluator and viewer source.

All three views share the header, full-width tab bar and visual styles. Recording
selection and upload live below the tabs for Telemetry, Recording and Localization.
Switching views retains the recording
selection. The active view is reflected in the URL for reloads and direct links.
