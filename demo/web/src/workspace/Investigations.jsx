import { useEffect, useState, useRef } from "react";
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
  const signals = [
    { name: "Mean intensity", field: 1, limit: 20, digits: 2 },
    { name: "Sharpness", field: 2, limit: 2, digits: 3 },
    {
      name: "Frame interval",
      field: 3,
      limit: threshold,
      digits: 2,
      unit: " ms",
    },
  ];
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
            {...signal}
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
              <th scope="col">Threshold</th>
            </tr>
          </thead>
          <tbody>
            {signals.map(({ name, field, limit, digits, unit = "" }) => (
              <tr key={field}>
                <th scope="row">{name}</th>
                <td>
                  {row[field].toFixed(digits)}
                  {unit}
                </td>
                <td>
                  {limit}
                  {unit}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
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
export function Localization({ data, dataset }) {
  const { focus, replay, alert, overlap, start, threshold } = data;
  const [i, set] = useState(focus),
    [playing, play] = useState(false),
    [zoom, toggle] = useState(true),
    [speed, rate] = useState(1);
  const last = replay.length - 1,
    row = replay[i],
    t = row[0];
  const scene = useRef(null);
  function jump(time) {
    seek(nearest(replay, time));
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
        <div className="status">
          <span>
            Detector <b>{row[7] ? "Alert" : "Quiet"}</b>
          </span>
          <span>
            Sample label <b>{row[8] ? "Failure" : "Nominal"}</b>
          </span>
        </div>
        <Trace
          event={data}
          rows={replay}
          index={i}
          name="Position error"
          digits={3}
          field={5}
          unit=" m"
          select={seek}
        />
        <Trace
          event={data}
          rows={replay}
          index={i}
          name="Particle spread"
          field={6}
          limit={threshold}
          unit=" m"
          select={seek}
        />
      </section>
      <aside>
        <h2>Why the failure was missed</h2>
        <p>
          One alert covered three failures. The evaluator matched it to the
          first at {overlap[0].start.toFixed(2)} s. Each alert can count only
          once.
        </p>
        <EventBands t={t} event={data} />
        <h3>Replay events</h3>
        <div className="moments">
          {[
            [alert.start, "Alert begins", "First failure matched"],
            [start, "Selected failure", "No separate match"],
            [overlap[2].start, "Third failure", "Same alert continues"],
            [alert.end, "Alert ends", "End of grouped alert"],
          ].map(([time, title, sub], j) => (
            <button
              key={time}
              aria-pressed={Math.abs(t - time) < 0.001}
              className={j === 1 ? "missed" : ""}
              onClick={() => jump(time)}
            >
              <b>{time.toFixed(2)} s</b>
              <span>
                {title}
                <small>{sub}</small>
              </span>
              <ArrowRight />
            </button>
          ))}
        </div>
        <h3>How scoring works</h3>
        <p>
          Particle spread and changes in estimated pose trigger alerts. The
          evaluator uses ground truth to measure position error. An alert can be
          active during a failure that scores as missed.
        </p>
        <Source dataset={dataset} run={data.item} />
      </aside>
    </div>
  );
}
