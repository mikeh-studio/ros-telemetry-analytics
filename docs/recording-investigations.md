# Recording investigations

The **Recording** tab runs completely offline—without Kafka, Flink, or replay—on
any local recording exposed through `ros-telemetry serve`, any `.mcap`/`.bag`/`.db3`
file uploaded in the browser, or any of the seven audited public recordings (see
the [dataset audit](#dataset-audit)). It provides versioned evidence,
deterministic incident explanations, interval selection, three aligned plots with
a shared recorded-time cursor, bounded image/scan previews, bounded `.mcap`
incident clip exports, event details, and topic coverage.

## Generated incident explanations

Choose a prepared recording, then select an entry under **Detected incidents**.
The explanation shows measured observations, linked evidence, untested possible
explanations, explicit limitations, and next checks. Select an **Inspect** button
to focus the corresponding signal or original detector evidence. The source
previews identify whether they fall inside the incident or provide surrounding
context. Moving the cursor does not change the explanation.

Explanations run entirely offline using deterministic rules. Supported families
are image brightness/sharpness, recorded delivery gaps (including separately
labeled reference coverage), and command/odometry disagreement. Other detector
types remain visible with a factual fallback. No warnings means no configured
warnings were detected, not that the recording is known to be healthy.

Only compatible same-topic image warnings that overlap the original seed can
merge, with a ten-second maximum combined span. Other detector episodes remain
separate. Configured counterpart streams can appear as inspection context;
grouping and temporal overlap do not establish a common cause. Motion explanations
retain the actual odometry selection, nearest-sample offsets, both speed
thresholds, and frame limitations.

**Reviewed examples** remain separate human-authored case notes. Selecting
a reviewed case or manually submitting a new interval clears the selected
generated explanation. Browser uploads (`upload:*`) and local recordings
(`local:*`) open in a neutral `not_analyzed` state and can be analyzed directly
from the page by clicking **Analyze recording**—no separate CLI step required.
Once an incident is selected, click **Download clip (.mcap)** to export a
bounded `.mcap` slice (default ±2 s padding) for Foxglove or Rerun, or click
**Copy time range** to copy relative seconds and nanosecond bounds. For
run-to-run baseline vs. candidate regression checks in CI, use
[`ros-telemetry diff`](#run-to-run-regression-diff-in-ci); live-stream
incident explanation remains separate from offline recording bundles.

Click **Rebuild evidence** after upgrading: old bundles are stale by
design when analysis or explanation rules change (the scoped recipe signature
hashes only analysis-affecting modules, profile bytes, and explanation rules).
New UUID directories isolate each build; page rebuilds retain the current and
one previous completed analysis. The packaged catalog is
`src/ros_telemetry_analytics/default_incident_explanations.yaml`, with validated
repository overrides in `configs/incident_explanations.yaml`. These rules do not
change the detector thresholds in analysis profiles.

Each prepared bundle (`bundle_schema_version: 2`, `analysis_engine_version: 8`)
adds `events.parquet` (canonical 15-column schema), `event_evidence.parquet`,
`incidents.json`, `tf_qos_audit.json`, `connections.parquet`, and
`domain_records/clock.parquet`, all covered by a per-artifact SHA-256 manifest
verified by `ValidatedBundle` before cached explanations, comparisons, or corpus
queries are served. Complete event membership is retained before any UI limits.
Incident summaries and original warnings are paginated; the panel exposes exact
counts, rule versions, source identity, and bounded source-sample examples.

Read-only endpoints:

- `GET /api/investigations/search?q=...&topic=...&event_type=...&metric=...&op=...&threshold=...&limit=50`
  queries the Polars-normalized cross-recording corpus index (`CorpusIndex`)
  strictly across registered/allowlisted bundles (CLI equivalent:
  `ros-telemetry search`).
- `GET /api/investigations/compare?baseline=...&candidate=...` and
  `GET /api/investigations/compare/markdown?...` compare two prepared bundles
  using the path-free `schemas/investigation-comparison-v1.schema.json` contract
  with semantic incident-group deltas and per-minute rate normalization.
- `GET /api/investigations/{dataset_id}/tf-qos?analysis_id=...` returns the
  validated `schemas/tf-qos-audit-v1.schema.json` TF topology, ROS 2 QoS
  applicability/policy audit, and `/clock` epoch summary.
- `GET /api/investigations/{dataset_id}/incidents?analysis_id=...&offset=0&limit=50`
  lists incident summaries (maximum 100 per page). Optional `start_s`/`end_s`
  filter overlapping incidents without regrouping them.
- `GET /api/investigations/{dataset_id}/incidents/{incident_id}?analysis_id=...&member_offset=0&member_limit=50`
  returns the explanation and a page of original warnings (maximum 100 per page).
- `GET /api/investigations/{dataset_id}/incidents/{incident_id}/clip?analysis_id=...&pad_s=2`
  streams a standalone `.mcap` clip of the incident interval plus symmetric
  padding (`0–30 s`, default `2 s`) directly from the source recording, preserving
  ROS 1 / ROS 2 schemas and encodings. Duration is capped at 120 s and payload
  size at 64 MiB (HTTP `413` if exceeded); response headers include
  `X-Clip-Start-Ns`, `X-Clip-End-Ns`, and `X-Clip-Message-Count`.
- The existing interval route accepts `topic` and `field` to retrieve a specific
  supporting signal before the display-series limit is applied.

The [2026-09-22 validation snapshot](../examples/results/incident_explanation_validation_20260922_b031c10089ab4ed3b7477ac75cf8011c.json)
records 317,443 messages across seven recordings, 270 warnings represented as
261 incidents, unchanged domain-detector outputs against previous preparations,
and three source-backed case checks. Freiburg 1 XYZ had no configured warnings;
unsupported/missing-evidence behavior is covered with synthetic tests rather than
invented real-data examples.

The synthetic browser flows (`e2e/offline-triage.spec.js` and
`e2e/recording-incidents.spec.js`) need no downloaded recordings or streaming
services. To additionally run the local prepared-data check, set
`RECORDING_INCIDENTS_LIVE=1`, `RECORDING_INCIDENTS_API` to the local API URL,
and `WORKBENCH_BASE_URL` to the frontend URL, then run:

```bash
npm --prefix demo/web run test:e2e -- offline-triage.spec.js recording-incidents.spec.js
```

## Review now

Open ROS Workbench, choose **Recording**, then select:

1. **TUM VI · Room 4 → Can image usefulness fall while frame delivery stays steady?** The 100.8–105 s window shows dark/low-texture image content with steady frame delivery. Inspect the six source images and compare a nominal interval near the start.
2. **TUM VI · Room 4 → Is this delivery warning on a sensor or on reference tracking?** The 44–47 s window shows a 483.334 ms reference-pose gap alongside continuing camera/IMU delivery. This limits evaluation coverage; it does not establish sensor failure.
3. **LILocBench · Dynamics 0 → Does a command-without-motion warning establish a physical failure?** The 64.5–67.5 s window shows a short command/odometry disagreement, scan context, and the surrounding turning transition. Switch motion signals to `angular_z` to explore the alternative explanation.

Annotations are in [recording_cases.yaml](../configs/recording_cases.yaml), separate from generated events. They are bound to both the source SHA-256 and the exact prepared analysis ID. Manually choosing another interval leaves the curated case and returns to exploration.

## Reproduce locally

Use the repository Python environment with its `demo` dependencies installed. Downloads are public recordings subject to the source terms listed in the manifest; raw data and derived evidence stay gitignored.

```bash
.venv/bin/python scripts/fetch_comparison_data.py
.venv/bin/python scripts/prepare_investigations.py
.venv/bin/python scripts/audit_dataset_inventory.py
```

The download command fetches only the four comparison bags and three LILocBench reference trajectories; it does not replace existing files. It rejects HTML, validates expected sizes where recorded and bag magic, and saves acquisition receipts. Existing local TUM RGB-D XYZ, TUM VI Room 4 and LILocBench Dynamics are prerequisites for the complete seven-recording pack. Their source URLs are in the existing public dataset manifest. Missing recordings remain explicitly unavailable.

To prepare one recording: append its registered ID, for example `tum_vi_room4_512`. Preparation publishes a new UUID directory and updates `latest.json` only after successful extraction and source checks. Previous evidence remains intact. To update only reviewed annotation text after editing the YAML, run `.venv/bin/python scripts/curate_investigations.py`.

For offline triage without Docker, Kafka, or Flink, build the frontend once and
launch the single-process offline server (which sets `WORKBENCH_MODE=offline`
and serves both the API and UI on `http://127.0.0.1:8000`):

```bash
npm --prefix demo/web ci && npm --prefix demo/web run build
.venv/bin/ros-telemetry serve ./my-bags
```

During frontend development, omit the build step and run Vite alongside the
offline API (`npm --prefix demo/web run dev -- --host 127.0.0.1`). With Docker,
the default `docker compose up --build` starts the lean offline Workbench (`api`
+ `web` with `WORKBENCH_MODE=offline`); add `-f compose.streaming.yaml` only
when you also want Kafka, Flink, and mission replay. The API mounts
`data/investigations` writable for analysis and rebuilds; original recordings
remain read-only. Stop local servers before starting Compose on the same ports.

## Run-to-run regression diff in CI

Compare a baseline recording against a candidate recording (raw `.mcap`, `.bag`,
`.db3`, ROS 2 directory, or previously analyzed bag directories):

```bash
.venv/bin/ros-telemetry diff \
  --baseline run_a.mcap \
  --candidate run_b.mcap \
  --output diff_out \
  --rate-drop-ratio 0.2 \
  --gap-increase-ratio 1.5
```

- Outputs `diff_out/diff.json` ([`schemas/bag-diff-v1.schema.json`](../schemas/bag-diff-v1.schema.json))
  and a PR-ready `diff_out/diff_report.md`, and prints a concise JSON status
  summary to stdout.
- Evaluates missing topics, per-topic rate drops, max-gap increases, topic
  health status regressions, new or increased anomaly groups, and degraded
  domain metrics (including `CompressedImage` quality metrics and
  `header_receive_skew_p95_ms` / `header_receive_skew_max_abs_ms`).
- Deterministic CI exit codes:
  - `0` — `PASS`
  - `1` — `REGRESSION`
  - `2` — `INVALID` (unreadable input, invalid threshold, or missing artifacts)

## Dataset audit

The 2026-09-21 audit admitted seven recordings: 317,443 source messages, zero
extraction errors and 96/96 reconciled previews. Coverage is partial by message
type: camera calibration and marker topics and LILocBench joint states are
timing-only. “Ready” means the evidence bundle is usable for its stated purpose,
not that every signal is healthy.

| Recording | Seconds | Messages | Use |
| --- | ---: | ---: | --- |
| TUM RGB-D Freiburg 1 XYZ | 30.429 | 25,626 | Candidate RGB/depth control; not certified fault-free |
| TUM VI Room 4 | 111.405 | 39,743 | Image usefulness and reference coverage |
| LILocBench Dynamics 0 | 159.978 | 30,577 | Scan and command/odometry observations |
| LILocBench Static 0 | 598.794 | 110,812 | Static-environment comparison |
| LILocBench Changed environment | 435.989 | 85,117 | Changed-scene comparison without failure labels |
| TUM RGB-D Sitting XYZ | 42.797 | 15,227 | Slower foreground-motion comparison |
| TUM RGB-D Walking XYZ | 29.067 | 10,341 | Faster foreground-motion comparison |

Findings that change how results should be read:

| Finding | What to do |
| --- | --- |
| TUM VI image `frame_id` holds exposure nanoseconds (a documented [source convention](https://cvg.cit.tum.de/_media/spezial/bib/schubert2018vidataset.pdf)) | Group image histories by topic; don't read changing values as frame changes. |
| The LILocBench command stream has no documented periodic rate | The investigation profile drops the assumed 43 Hz rate, taking Dynamics 0 from 2,475 combined events to 3. The general profile stays available for comparison. |
| TUM VI reference gaps occur while camera and IMU delivery continue | Label them as reference coverage limits, not sensor outages. |
| Image darkness and sharpness depend on view, exposure and texture | Treat them as investigation cues, not malfunction labels. |
| TUHH has repeated timestamps and conflicting labels | Keep source-file and segment boundaries; never resolve conflicts by dropping duplicates. |
| Freiburg 1 XYZ `/tf` has a 51.327 ms maximum gap (7.164× the mean interval) | A mixed TF stream has no single rate contract; check transform-pair coverage before using it as a localization reference. |

LILocBench reference trajectories (3,194, 11,929 and 8,700 poses) have finite
values and increasing timestamps, but their coordinate alignment is not yet
validated, so they are not detector inputs. Machine-readable scorecards are in
[dataset_audit_results.json](../examples/results/dataset_audit_results.json); the
[notebook](../examples/dataset_audit.ipynb) reproduces the count reconciliation.

## Shared workbench

Select the recording once above all three tabs. Switching tabs does not select another recording or start a replay.

- **Telemetry:** readiness, replay controls and topic-delivery history. Browsing another recording leaves an active replay running but hides its metrics from the new selection.
- **Recording:** prepared incidents, reviewed examples, interval plots and source samples; works without Kafka/Flink.
- **Localization:** a separately identified saved evaluation. Mismatched or changed evaluation identities are rejected.

Availability separates dataset support, prepared analysis and runtime services; “Ready” does not mean fault-free. Uploaded and local recordings appear as `not_analyzed` until you click **Analyze recording** in the **Recording** tab (they do not automatically receive saved localization evaluations). In offline mode (`WORKBENCH_MODE=offline`), the **Telemetry** tab is hidden, the header displays an **Offline mode** badge, SSE/Flink polling is suppressed, and any saved or `?view=health` URL coerces to **Recording**.

The recording menu supports keyboard selection and dismissal. Provenance lives under About this recording; upload remains global. Equal-width tabs stay left aligned, replay controls wrap at narrow widths, and topic rows retain full paths and observed/expected measurements.

Raw recordings are observations, not physical-failure labels. Warehouse Run 17 is a synthetic timing demo, and TUHH keeps its separate simulation evaluation.

## Evidence contract and validation

- Read-only endpoints: `/api/investigations`, `/{dataset_id}`, `/{dataset_id}/interval?analysis_id=...&start_s=...&end_s=...`, `/{dataset_id}/incidents`, `/{dataset_id}/incidents/{incident_id}`, and `/{dataset_id}/incidents/{incident_id}/clip?analysis_id=...&pad_s=2`. Only server-resolved IDs are accepted (registered datasets, `upload:<filename>`, and `local:<bag_id>`); arbitrary client source paths are never accepted, and bundle directories are isolated via validated single-segment storage keys.
- Source identity, content digest, recipe signature and exact analysis ID are checked. Digest checks are cached by file stat identity, including ctime. Stale or changed evidence is rejected; publication is atomic per recording.
- JSON source nanoseconds are strings. Plots use relative seconds. Odometry twist is labeled with its child frame; unstamped command frames stay unspecified.
- Interval responses cap series at 60, time buckets at 240 per series, events at 200 with complete counts, and previews to prepared samples. Each bucket retains min/max/mean/count; empty buckets are not interpolated. The API caches 16 recent interval responses. Moving the cursor does not reread bags or fetch more evidence.
- Preview images are at most 256 pixels on the long edge. Mono16 display divides by 257; depth uses a fixed 0–5 m display scale. Scan previews retain at most 360 beams and label stride, source time and sensor frame. These are sampled views, not continuous playback or fused maps.
- Reviewed cases and nominal intervals use the same recorded-time axis independently of replay speed. This phase does not synchronize the offline cursor with a running replay.

## Rebuild evidence from the page

Select any registered, uploaded (`upload:*`), or local (`local:*`) recording
whose source is present and click **Analyze recording** (when unanalyzed) or
**Rebuild evidence** (when refreshing existing evidence). Unanalyzed recordings
show a neutral empty state rather than an error alert. Clicking the button
starts background analysis, shows the current stage, and reloads results
automatically on success. Reopening the page reconnects to a running job.
Failures leave previous bundles intact and allow retry. There is no terminal
step for this flow.

`POST /api/investigations/{dataset_id}/preparation` requires `X-Requested-With: ROS-Workbench` and starts a job (202); `GET` on the same path reports idle, running, completed, or failed. Repeated requests for the running recording reuse its job; another recording receives 409 until the worker is free. Unknown IDs return 404 and missing sources return 409. Reviewed cases are attached for registered recordings after analysis; an annotation failure is reported separately from successfully rebuilt evidence.

Analysis runs in a separate Python process so its parsing loops do not hold the API interpreter lock. An OS file lock serializes rebuilds; job status is stored on disk. Interrupted jobs are reported on the next status check and can be retried. Incomplete staging directories are cleaned after worker exit or when the next rebuild acquires the lock. The published bundle remains available until its replacement is complete. Each successful API rebuild keeps the current bundle and one previous version; older completed versions are removed.

Create `data/investigations` as your host user before starting Compose (`mkdir -p data/investigations`). When the API runs as root, the child uses that folder's UID/GID so Linux bind-mount files remain host-owned. Existing root-owned output may need a one-time ownership repair: `sudo chown -R "$(id -u):$(id -g)" data/investigations`. This does not change ownership of the API's other volumes.

Keep the default single API worker. The child shares the container's CPU and memory budget: process isolation removes interpreter-lock contention, but is not a resource quota or a durable job queue. If the API dies before recording completion, status reports an interrupted attempt even if publication finished; retry is safe. The CLI remains available for batch preparation; do not run it concurrently with a page rebuild.

## Reading the Recording tab

The tab opens with **Recording analysis** and a task instruction: select an incident or choose a time range to inspect signals and source samples. **Detected incidents** are grouped rule-based warnings, not confirmed failures. **Reviewed examples** are optional saved intervals with human-reviewed notes. **Signals and samples** identifies the shared time-range controls and plots.

Evidence status describes explanation support, not confidence in a cause: **Evidence available**, **Limited evidence**, or **Explanation unavailable**. Measurements, possible explanations, uncertainty, and next checks remain separate. Chart aggregation is summarized in the inline plot legend inside the scrubber bar, and source identifiers remain available under **Analysis coverage and source details**.
