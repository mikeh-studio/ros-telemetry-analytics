import MetricHelp from "./MetricHelp";
import {
  cameraMetrics,
  imageFinding,
  localizationMetrics,
  reading,
  formatLimit,
  POSITION_LIMIT,
  HEADING_LIMIT,
} from "./metrics";
import { useEffect, useState, useRef, useMemo } from "react";
import {
  ArrowRight,
  ArrowUpRight,
  Play,
  Pause,
  ArrowCounterClockwise,
  SkipBack,
  SkipForward,
} from "@phosphor-icons/react";
import { Trace, MapView, nearest, EventBands, TimeRange } from "./Plots";

function Frames({ cameras, cam = 0, pick, active = 1 }) {
  const { samples, rows } = cameras[cam];
  return (
    <div className="frames">
      {samples.map(({ src, index }, i) => {
        const label = rows[index][0].toFixed(3) + " s";
        const body = (
          <>
            <img src={src} alt={"Camera " + cam + " at " + label} />
            <span>{label}</span>
          </>
        );
        return (
          <button
            key={i}
            onClick={() => pick(i)}
            aria-label={"Inspect frame at " + label}
            aria-pressed={active === i}
          >
            {body}
          </button>
        );
      })}
    </div>
  );
}
export function CameraCase({ data: { cameras, study }, dataset }) {
  const [cam, setCam] = useState(0),
    [pos, setPos] = useState(cameras[0].samples[1].index);
  const { rows, samples } = cameras[cam],
    index = Math.min(pos, rows.length - 1);
  const row = rows[index];
  const signals = cameraMetrics(cameras[cam]);
  const active = samples.findIndex((s) => s.index === index);
  function switchCamera(c) {
    setPos(
      active === -1
        ? nearest(cameras[c].rows, rows[index][0])
        : cameras[c].samples[active].index,
    );
    setCam(c);
  }
  return (
    <div className="investigate">
      <section className="surface photos">
        <div className="row">
          <h2>Saved frames</h2>
          <div className="switch">
            {[0, 1].map((i) => (
              <button
                key={i}
                aria-pressed={i === cam}
                onClick={() => switchCamera(i)}
              >
                cam{i}
              </button>
            ))}
          </div>
        </div>
        <Frames
          cameras={cameras}
          cam={cam}
          pick={(i) => setPos(samples[i].index)}
          active={active}
        />
        <p className="hint">
          Times between saved frames mark the start of each measurement bucket.
        </p>
        {signals.map((signal) => (
          <Trace
            key={signal.field}
            metric={signal}
            select={setPos}
            rows={rows}
            index={index}
          />
        ))}
      </section>
      <aside>
        <h2>{active === -1 ? "Measurement bucket" : "Selected frame"}</h2>
        <div className="reading">
          <strong>/cam{cam}/image_raw</strong>
          <b>{row[0].toFixed(3)} s</b>
        </div>
        <table className="metrics" aria-label="Selected camera measurements">
          <thead>
            <tr>
              <th scope="col">Signal</th>
              <th scope="col">Value</th>
              <th scope="col">Flag if</th>
            </tr>
          </thead>
          <tbody>
            {signals.map((signal) => {
              const { name, field, limit, digits, unit = "" } = signal;
              return (
                <tr key={field}>
                  <th scope="row">
                    <span className="withHelp">
                      {name}
                      <span className="stackedHelp">
                        <MetricHelp
                          metric={signal}
                          value={reading(row[field], limit, digits) + unit}
                        />
                      </span>
                    </span>
                  </th>
                  <td>
                    {reading(row[field], limit, digits)}
                    {unit}
                  </td>
                  <td>
                    {field === 3 ? "> " : "< "}
                    {limit}
                    {unit}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
        <p className="finding">{imageFinding(row)}</p>
        <details>
          <summary>Original cam0 finding</summary>
          <p>{study.observation}</p>
          <p>{study.conclusion}</p>
          <p>{study.limits}</p>
          <p>{study.next_check}</p>
        </details>
        <Source dataset={dataset} />
      </aside>
    </div>
  );
}
function Source({ dataset, run }) {
  return (
    <div className="source">
      {dataset.source_url && (
        <a href={dataset.source_url} target="_blank" rel="noreferrer">
          {dataset.name} <ArrowUpRight />
        </a>
      )}
      <p>
        {run
          ? "Run " + run.run_id + " · segment " + run.segment_id
          : "Saved previews · 8-bit display"}
        <br />
        {dataset.license}
      </p>
    </div>
  );
}
function labelReason(sample) {
  if (!sample.label_failure)
    return Number.isFinite(sample.heading_error_rad)
      ? "Both below limits"
      : "Nominal in dataset";
  const position = sample.position_error_m >= POSITION_LIMIT;
  const heading = Math.abs(sample.heading_error_rad) >= HEADING_LIMIT;
  if (position && heading) return "Position and heading";
  if (position) return `Position ≥ ${formatLimit(POSITION_LIMIT)} m`;
  if (heading) return `Heading ≥ ${formatLimit(HEADING_LIMIT)} rad`;
  return "Failure in dataset";
}

function detectorReason(sample, thresholds) {
  if (!sample.detector_failure) return "Within limits";
  const {
    particle_spread_warn_m: spread,
    pose_jump_warn_m: jump,
    heading_spread_warn_rad: heading,
  } = thresholds;
  const reasons = [];
  if (sample.particle_position_spread_m > spread)
    reasons.push(["Spread", `${formatLimit(spread)} m`]);
  if (sample.estimated_pose_jump_m > jump)
    reasons.push(["Pose jump", `${formatLimit(jump)} m`]);
  if (heading && sample.particle_heading_spread_rad > heading)
    reasons.push(["Heading spread", `${formatLimit(heading)} rad`]);
  if (reasons.length === 1) return reasons[0].join(" > ");
  if (reasons.length) return reasons.map(([name]) => name).join(" + ");
  return thresholds.recovery_hold_ms ? "Recovery hold" : "Saved alert";
}

function ReplayStatus({ sample, metrics, thresholds }) {
  const label = sample.label_failure,
    alert = sample.detector_failure;
  const measured = (value, limit, unit = "m") =>
    Number.isFinite(value) ? reading(value, limit) + " " + unit : "Unavailable";
  const heading = sample.heading_error_rad;
  return (
    <div className="status">
      <div>
        <span className="withHelp">
          Dataset label
          <MetricHelp
            metric={metrics.label}
            readings={[
              measured(sample.position_error_m, POSITION_LIMIT),
              measured(
                Number.isFinite(heading) ? Math.abs(heading) : NaN,
                HEADING_LIMIT,
                "rad",
              ),
            ]}
          />
        </span>
        <b className={label ? "failure" : ""}>
          {label ? "Failure" : "Nominal"}
        </b>
        <span className="cause">{labelReason(sample)}</span>
      </div>
      <div>
        <span className="withHelp">
          Detector
          <MetricHelp
            metric={metrics.detector}
            readings={[
              measured(
                sample.particle_position_spread_m,
                thresholds.particle_spread_warn_m,
              ),
              measured(
                sample.estimated_pose_jump_m,
                thresholds.pose_jump_warn_m,
              ),
              measured(
                sample.particle_heading_spread_rad,
                thresholds.heading_spread_warn_rad,
                "rad",
              ),
            ]}
          />
        </span>
        <b className={alert ? "alarming" : ""}>{alert ? "Alert" : "Quiet"}</b>
        <span className="cause">{detectorReason(sample, thresholds)}</span>
      </div>
    </div>
  );
}

// Describe the whole recording or the missed event, independent of the cursor.
export function GuideSummary({ data }) {
  if (data.cameras) {
    const { threshold } = data.cameras[0];
    const longest = Math.max(...data.cameras.map((c) => c.maxGap));
    if (!data.cameras.every((c) => c.threshold === threshold))
      return "Neither camera exceeded its configured frame interval limit.";
    return (
      <>
        The longest gap across both cameras was{" "}
        <strong>{reading(longest, threshold, 2)} ms</strong>,{" "}
        {longest < threshold ? "below" : longest > threshold ? "above" : "at"}{" "}
        the {threshold} ms limit.
      </>
    );
  }
  const { samples, focus, start, overlap, thresholds } = data;
  const onset = samples[focus];
  const error = onset.position_error_m;
  const spreadAlert =
    onset.detector_failure &&
    onset.particle_position_spread_m > thresholds.particle_spread_warn_m;
  return (
    <>
      At <strong>{start.toFixed(3)} s</strong>,{" "}
      {error >= POSITION_LIMIT ? (
        <>
          position error reached{" "}
          <strong>{reading(error, POSITION_LIMIT)} m</strong>,{" "}
          {error > POSITION_LIMIT ? "above" : "at"} the{" "}
          {formatLimit(POSITION_LIMIT)} m limit.
        </>
      ) : (
        `the dataset marked a failure (${labelReason(onset)}).`
      )}{" "}
      Each alert counts once. The{" "}
      {spreadAlert ? "spread alert" : "grouped alert"} matched the first failure
      at {overlap[0].start.toFixed(3)} s.
    </>
  );
}

const BEFORE_FAILURE = "Before second failure";
const FAILURE_START = "Second failure starts";

export function Localization({ data, dataset }) {
  const { focus, replay, samples, thresholds } = data;
  const metrics = useMemo(() => localizationMetrics(thresholds), [thresholds]);
  const [i, set] = useState(focus),
    [playing, play] = useState(false),
    [zoom, toggle] = useState(true),
    [speed, rate] = useState(1);
  const last = replay.length - 1,
    t = replay[i][0];
  const scene = useRef(null);
  function jump(index) {
    seek(index);
    if (scene.current.getBoundingClientRect().top < 0)
      scene.current.scrollIntoView({ block: "start" });
  }
  const seek = (index) => {
    play(false);
    set(index);
  };
  useEffect(() => {
    if (!playing) return;
    const clock = performance.now(),
      initial = replay[i][0];
    let req;
    const tick = (now) => {
      const cursor = initial + (speed * (now - clock)) / 1000;
      set(nearest(replay, cursor));
      if (cursor >= replay[last][0]) play(false);
      else req = requestAnimationFrame(tick);
    };
    req = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(req);
  }, [playing, speed]);
  return (
    <div className="investigate">
      <section ref={scene} className="surface replay">
        <div className="row">
          <h2>Trajectory replay</h2>
          <div className="switch">
            <button aria-pressed={zoom} onClick={() => toggle(true)}>
              Interval
            </button>
            <button aria-pressed={!zoom} onClick={() => toggle(false)}>
              Segment
            </button>
          </div>
        </div>
        <ReplayStatus
          sample={samples[i]}
          metrics={metrics}
          thresholds={thresholds}
        />
        <MapView event={data} index={i} zoom={zoom} />
        <div className="player">
          <button aria-label="Restart replay" onClick={() => seek(0)}>
            <ArrowCounterClockwise />
          </button>
          <button
            aria-label="Previous sample"
            disabled={!i}
            onClick={() => seek(i - 1)}
          >
            <SkipBack />
          </button>
          <button
            className="play"
            aria-label={playing ? "Pause replay" : "Play replay"}
            onClick={() => {
              if (i === last) set(0);
              play(!playing);
            }}
          >
            {playing ? <Pause weight="fill" /> : <Play weight="fill" />}
          </button>
          <button
            aria-label="Next sample"
            disabled={i === last}
            onClick={() => seek(i + 1)}
          >
            <SkipForward />
          </button>
          <select
            value={speed}
            onChange={(e) => rate(+e.target.value)}
            aria-label="Playback speed"
          >
            {[0.25, 0.5, 1, 2].map((v) => (
              <option key={v} value={v}>
                {v}×
              </option>
            ))}
          </select>
          <b>{t.toFixed(3)} s</b>
        </div>
        <TimeRange
          className="scrub"
          rows={replay}
          index={i}
          select={seek}
          event={data}
          aria-label="Replay time"
          aria-valuetext={t.toFixed(3) + " seconds"}
        />
        {focus > 0 && (
          <div
            className="onsetPair"
            role="group"
            aria-label="Compare the second failure"
          >
            {[focus - 1, focus].map((sample) => (
              <button
                key={sample}
                aria-pressed={i === sample}
                onClick={() => seek(sample)}
              >
                {sample === focus ? FAILURE_START : BEFORE_FAILURE}
                <b>{replay[sample][0].toFixed(3)} s</b>
              </button>
            ))}
          </div>
        )}
        <Trace
          event={data}
          rows={replay}
          index={i}
          metric={metrics.position}
          select={seek}
        />
        <Trace
          event={data}
          rows={replay}
          index={i}
          metric={metrics.spread}
          select={seek}
        />
      </section>
      <aside>
        <FailureExplanation
          data={data}
          index={i}
          jump={jump}
          scoring={metrics.scoring}
          studied={metrics.studied}
        />
        <Source dataset={dataset} run={data.item} />
      </aside>
    </div>
  );
}

function FailureExplanation({ data, index, jump, scoring, studied }) {
  const { replay, samples, focus, peak, start, end, overlap, thresholds } =
    data;
  const events = [
    [data.first, "First failure matched"],
    ...(focus > 0 ? [[focus - 1, BEFORE_FAILURE]] : []),
    [focus, FAILURE_START],
    [
      peak,
      "Peak position error",
      reading(samples[peak].position_error_m, POSITION_LIMIT) + " m",
    ],
    [data.third, "Third failure missed"],
    [data.lastAlert, "Alert ends"],
  ];
  const gap = thresholds.event_merge_gap_ms / 1000;
  return (
    <>
      <h2 className="withHelp">
        Event scoring
        <MetricHelp metric={scoring} />
      </h2>
      <EventBands t={replay[index][0]} event={data} />
      <div className="eventKey">
        <span>Grouped alert</span>
        <span>Matched</span>
        <span>Missed</span>
      </div>
      <div className="moments">
        {events.map(([sample, title, value]) => (
          <button
            key={title}
            aria-pressed={index === sample}
            className={
              focus > 0 && (title === FAILURE_START || title === BEFORE_FAILURE)
                ? "onsetJump"
                : ""
            }
            onClick={() => jump(sample)}
          >
            <b>{replay[sample][0].toFixed(3)} s</b>
            <span>
              {title}
              {value && <small> {value}</small>}
            </span>
            <ArrowRight />
          </button>
        ))}
      </div>
      <details className="grouping">
        <summary>How events are matched</summary>
        <p>
          Workbench groups alerts and failures separately, joining gaps up to{" "}
          {gap} s.{" "}
          {data.pause > 0 &&
            `The alert includes a quiet period of about ${+data.pause.toFixed(3)} s. `}
          The gaps between failures were {(start - overlap[0].end).toFixed(3)} s
          and {(overlap[2].start - end).toFixed(3)} s.
        </p>
        <p>
          The shaded interval covers the second failure from {start.toFixed(3)}{" "}
          to {end.toFixed(3)} s. It can include brief returns to nominal.
        </p>
      </details>
      <details>
        <summary>Where the limits come from</summary>
        <p>
          <strong>Dataset-defined.</strong> TUHH chose the position and heading
          tolerances for its simulation. The detector uses neither error.
        </p>
        {studied && (
          <p>
            <strong>Experiment-evaluated.</strong> A 21-run study compared
            spread limits. The pose jump limit stayed fixed at 0.500 m.
          </p>
        )}
        <p>
          <strong>Configurable heuristic.</strong> Workbench uses settings for
          sudden pose changes and brief gaps between events.
        </p>
      </details>
    </>
  );
}
