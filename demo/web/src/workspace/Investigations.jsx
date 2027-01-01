import MetricHelp from "./MetricHelp";
import {
  cameraMetrics,
  imageFinding,
  localizationMetrics,
  reading,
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
import { Trace, MapView, nearest, EventBands } from "./Plots";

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
  const { rows, samples, maxGap, threshold } = cameras[cam],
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
          The charts include measurements between saved images. Those times mark
          the start of each time bucket.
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
                      <MetricHelp metric={signal} />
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
        <p>
          {imageFinding(row)} The frame interval was{" "}
          {reading(row[3], threshold, 2)} ms, within the {threshold} ms limit.
        </p>
        <h3>Frame delivery</h3>
        <p>
          On cam{cam}, the longest interval in the recording was{" "}
          {maxGap.toFixed(2)} ms. No gap crossed the {threshold} ms threshold.
        </p>
        <h3>How to read the warning</h3>
        <p>
          These thresholds flag frames for review. A dark or soft image can
          reflect lighting, motion or a plain surface. The measurements alone
          cannot establish a camera fault.
        </p>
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
      ? "Both errors within limits"
      : "Nominal in the saved labels";
  const reasons = [];
  if (sample.position_error_m >= POSITION_LIMIT) reasons.push("Position error");
  if (Math.abs(sample.heading_error_rad) >= HEADING_LIMIT)
    reasons.push("Heading error");
  return reasons.length
    ? reasons.join(" + ") + " at or above limit"
    : "Failure in the saved labels";
}

function detectorReason(sample, thresholds) {
  if (!sample.detector_failure) return "Signals within limits";
  const reasons = [];
  if (sample.particle_position_spread_m > thresholds.particle_spread_warn_m)
    reasons.push("Spread");
  if (sample.estimated_pose_jump_m > thresholds.pose_jump_warn_m)
    reasons.push("Pose jump");
  if (
    thresholds.heading_spread_warn_rad &&
    sample.particle_heading_spread_rad > thresholds.heading_spread_warn_rad
  )
    reasons.push("Heading spread");
  if (reasons.length) return reasons.join(" + ") + " above limit";
  return thresholds.recovery_hold_ms
    ? "Recovery hold"
    : "Alert in the saved evaluation";
}

function ReplayStatus({ sample, metrics, thresholds }) {
  const label = sample.label_failure,
    alert = sample.detector_failure;
  const heading = sample.heading_error_rad;
  return (
    <div className="status">
      <div>
        <span className="withHelp">
          Dataset label
          <MetricHelp
            metric={metrics.label}
            readings={[
              "Position error " +
                reading(sample.position_error_m, POSITION_LIMIT) +
                " m",
              Number.isFinite(heading)
                ? "Heading error " +
                  reading(Math.abs(heading), HEADING_LIMIT) +
                  " rad"
                : "Heading error unavailable",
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
              "Particle spread " +
                reading(
                  sample.particle_position_spread_m,
                  thresholds.particle_spread_warn_m,
                ) +
                " m",
              Number.isFinite(sample.estimated_pose_jump_m)
                ? "Pose jump " +
                  reading(
                    sample.estimated_pose_jump_m,
                    thresholds.pose_jump_warn_m,
                  ) +
                  " m"
                : "Pose jump unavailable",
            ]}
          />
        </span>
        <b className={alert ? "alarming" : ""}>{alert ? "Alert" : "Quiet"}</b>
        <span className="cause">{detectorReason(sample, thresholds)}</span>
      </div>
    </div>
  );
}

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
        <input
          className="scrub"
          type="range"
          min={0}
          max={last}
          value={i}
          aria-label="Replay time"
          aria-valuetext={t.toFixed(3) + " seconds"}
          onChange={(e) => seek(+e.target.value)}
        />
        <ReplayStatus
          sample={samples[i]}
          metrics={metrics}
          thresholds={thresholds}
        />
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
        />
        <Source dataset={dataset} run={data.item} />
      </aside>
    </div>
  );
}

// The event explanation stays at the failure onset as the sample cursor moves.
function FailureExplanation({ data, index, jump, scoring }) {
  const { replay, samples, focus, peak, start, end, overlap, thresholds } =
    data;
  const onset = samples[focus];
  const prior = samples[focus - 1];
  const first = overlap[0].start;
  const alreadyAlert = prior?.detector_failure && onset.detector_failure;
  const events = [
    [data.first, "First failure", "Matched to the grouped alert"],
    ...(prior
      ? [
          [
            focus - 1,
            "Previous sample",
            `${prior.detector_failure ? "Alert active" : "Detector quiet"}, ${prior.label_failure ? "failure" : "nominal"} label`,
          ],
        ]
      : []),
    [
      focus,
      "Second failure starts",
      onset.detector_failure
        ? "Alert active, no separate match"
        : "No separate match",
    ],
    [
      peak,
      "Peak position error",
      reading(samples[peak].position_error_m, POSITION_LIMIT) +
        " m during the second failure",
    ],
    [data.third, "Third failure starts", "Same grouped alert"],
    [data.lastAlert, "Last alert sample", "End of the grouped alert"],
  ];
  const gap = thresholds.event_merge_gap_ms / 1000;
  return (
    <>
      <h2 className="withHelp">
        Why it counts as missed
        <MetricHelp metric={scoring} />
      </h2>
      <p>
        At <strong>{start.toFixed(3)} s</strong>, the position estimate was{" "}
        <strong>{reading(onset.position_error_m, POSITION_LIMIT)} m</strong>{" "}
        from the true position.{" "}
        {onset.position_error_m >= POSITION_LIMIT
          ? `That ${onset.position_error_m > POSITION_LIMIT ? "exceeds" : "reaches"} TUHH’s ${POSITION_LIMIT.toFixed(3)} m failure threshold.`
          : labelReason(onset) + "."}{" "}
        {alreadyAlert &&
        prior.particle_position_spread_m > thresholds.particle_spread_warn_m
          ? "Particle spread had already triggered an alert."
          : alreadyAlert
            ? "An alert was already active."
            : detectorReason(onset, thresholds) + "."}
      </p>
      <p>
        One grouped alert overlapped three failures. Each alert can count only
        once. It matched the first failure at {first.toFixed(3)} s, leaving the
        other two unmatched.
      </p>
      <EventBands t={replay[index][0]} event={data} />
      <div className="eventKey">
        <span>Grouped alert</span>
        <span>Matched</span>
        <span>Missed</span>
      </div>
      <h3>Compare samples</h3>
      <div className="moments">
        {events.map(([sample, title, sub]) => (
          <button
            key={title}
            aria-pressed={index === sample}
            className={sample === focus ? "missed" : ""}
            onClick={() => jump(sample)}
          >
            <b>{replay[sample][0].toFixed(3)} s</b>
            <span>
              {title}
              <small>{sub}</small>
            </span>
            <ArrowRight />
          </button>
        ))}
      </div>
      <details className="grouping">
        <summary>Why one alert and three failures?</summary>
        <p>
          The evaluator joins gaps up to {gap} s separately for alerts and
          failure labels.{" "}
          {data.pause > 0 &&
            `The detector went quiet for about ${+data.pause.toFixed(3)} s within this alert. `}
          The gaps between the three failures were{" "}
          {(start - overlap[0].end).toFixed(3)} s and{" "}
          {(overlap[2].start - end).toFixed(3)} s.
        </p>
        <p>
          The shaded interval runs from {start.toFixed(3)} to {end.toFixed(3)}{" "}
          s. Short gaps can include nominal samples.
        </p>
      </details>
    </>
  );
}
