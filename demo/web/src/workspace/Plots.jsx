import MetricHelp from "./MetricHelp";
import { reading, formatLimit } from "./metrics";
import { useRef, useLayoutEffect } from "react";

export const nearest = (rows, t) =>
  rows.reduce(
    (best, p, i) =>
      Math.abs(p[0] - t) < Math.abs(rows[best][0] - t) ? i : best,
    0,
  );
// Plot and scrub on the same clock, including when timestamps repeat.
// Snap within two pixels so a single-sample event can be selected by touch.
export function timeIndex(rows, time, width, event) {
  if (time <= rows[0][0]) return 0;
  if (time >= rows.at(-1)[0]) return rows.length - 1;
  if (event && width > 0) {
    const marks = [
      event.first,
      event.focus,
      event.peak,
      event.third,
      event.lastAlert,
    ];
    const distance = (i) => Math.abs(rows[i][0] - time);
    const mark = marks.reduce((a, b) => (distance(a) <= distance(b) ? a : b));
    if (distance(mark) * width <= 2 * (rows.at(-1)[0] - rows[0][0]))
      return mark;
  }
  return nearest(rows, time);
}

export function TimeRange({ rows, index, select, event, ...props }) {
  return (
    <input
      {...props}
      type="range"
      min={rows[0][0]}
      max={rows.at(-1)[0]}
      step="any"
      value={rows[index][0]}
      onChange={(e) => {
        const input = e.currentTarget;
        select(timeIndex(rows, input.valueAsNumber, input.clientWidth, event));
      }}
      onKeyDown={(e) => {
        // Move by sample even if two samples share their elapsed time.
        const step = {
          ArrowLeft: -1,
          ArrowDown: -1,
          ArrowRight: 1,
          ArrowUp: 1,
        }[e.key];
        if (!step) return;
        e.preventDefault();
        select(Math.max(0, Math.min(index + step, rows.length - 1)));
      }}
    />
  );
}

const amber = "#f3c064",
  cyan = "#63c4bd",
  rose = "#ff8c93",
  white = "#eeeff4";
export function Plot({ paint, label }) {
  const canvas = useRef(null);
  const redraw = useRef(null);
  useLayoutEffect(() => {
    const el = canvas.current;
    function draw() {
      const { width: w, height: h } = el.getBoundingClientRect();
      if (!w || !h) return;
      const d = window.devicePixelRatio || 1;
      el.width = Math.round(w * d);
      el.height = Math.round(h * d);
      const ctx = el.getContext("2d");
      if (!ctx) return;
      ctx.scale(d, d);
      const line = (pairs, color, width = 1, dash = []) => {
        ctx.beginPath();
        ctx.strokeStyle = color;
        ctx.lineWidth = width;
        ctx.setLineDash(dash);
        pairs.forEach(([x, y], i) => (i ? ctx.lineTo(x, y) : ctx.moveTo(x, y)));
        ctx.lineJoin = "round";
        ctx.stroke();
        ctx.setLineDash([]);
      };
      const dot = (x, y, c, r = 4) => {
        ctx.beginPath();
        ctx.arc(x, y, r, 0, 2 * Math.PI);
        ctx.fillStyle = c;
        ctx.fill();
        ctx.strokeStyle = "#090909";
        ctx.lineWidth = 1.4;
        ctx.stroke();
      };
      paint({ w, h, ctx, line, dot });
    }
    redraw.current = draw;
    draw();
  }, [paint]);
  useLayoutEffect(() => {
    if (typeof ResizeObserver === "undefined") return;
    const obs = new ResizeObserver(() => redraw.current());
    obs.observe(canvas.current);
    return () => obs.disconnect();
  }, []);
  return <canvas ref={canvas} role="img" aria-label={label} />;
}

export function Trace({ rows, index, metric, select, event }) {
  const { field, name, limit, digits, unit = "", rule } = metric;
  const labelLimit = event && field === 5;
  const value = reading(rows[index][field], limit, digits);
  const current = rows[index],
    last = rows.at(-1)[0],
    first = rows[0][0];
  const paint = ({ w, h, ctx, line, dot }) => {
    const max =
      Math.max(...rows.map((r) => r[field]), limit || 0, 0.0001) * 1.08;
    const x = (t) => 4 + ((w - 8) * (t - first)) / (last - first);
    const y = (n) => h - 4 - ((h - 8) * n) / max;
    if (event) {
      const { start, end } = event;
      ctx.fillStyle = "#ff88881c";
      ctx.fillRect(x(start), 0, x(end) - x(start), h);
    }
    for (let j = 0; j <= 6; j++)
      line(
        [
          [x(first + ((last - first) * j) / 6), 0],
          [x(first + ((last - first) * j) / 6), h],
        ],
        "#29292b",
      );
    for (let j = 0; j <= 2; j++)
      line(
        [
          [0, y((max * j) / 2)],
          [w, y((max * j) / 2)],
        ],
        "#29292b",
      );
    if (limit)
      line(
        [
          [0, y(limit)],
          [w, y(limit)],
        ],
        labelLimit ? rose : "#bc9b60",
        1,
        [5, 4],
      );
    line(
      rows.map((r) => [x(r[0]), y(r[field])]),
      cyan,
      1.8,
    );
    line(
      [
        [x(current[0]), 0],
        [x(current[0]), h],
      ],
      white,
      1,
    );
    dot(x(current[0]), y(current[field]), white, 4.4);
  };
  return (
    <div className="trace">
      <div className="row">
        <span>
          <span className="withHelp">
            {name}
            <MetricHelp metric={metric} value={value + unit} />
          </span>{" "}
          <b>
            {value}
            {unit}
          </b>
        </span>
        <small className={labelLimit ? "labelLimit" : ""}>
          {rule} {event ? formatLimit(limit) : limit}
          {unit}
        </small>
      </div>
      <div className="graph">
        <Plot
          label={name + " at " + current[0].toFixed(3) + " seconds"}
          paint={paint}
        />
        {select && (
          <TimeRange
            rows={rows}
            index={index}
            select={select}
            event={event}
            aria-label={name + " time"}
            aria-valuetext={current[0].toFixed(3) + " seconds, " + value + unit}
          />
        )}
      </div>
      <div className="axis">
        <span>{first.toFixed(2)} s</span>
        <span>{current[0].toFixed(3)} s</span>
        <span>{last.toFixed(2)} s</span>
      </div>
    </div>
  );
}

export function MapView({ index, zoom = false, mini = false, event }) {
  const { replay, route, start, end } = event;
  const current = replay[index];
  const paint = ({ w, h, ctx, line, dot }) => {
    const paths = zoom ? replay : route;
    const xs = paths.flatMap((p) => [p[1], p[3]]),
      ys = paths.flatMap((p) => [p[2], p[4]]);
    const west = Math.min(...xs),
      east = Math.max(...xs),
      north = Math.max(...ys),
      south = Math.min(...ys);
    const s = Math.min(
      (w - (mini ? 12 : 32)) / (east - west),
      (h - (mini ? 9 : 28)) / (north - south),
    );
    const x = (v) => w / 2 + (v - (west + east) / 2) * s,
      y = (v) => h / 2 - (v - (north + south) / 2) * s;
    const step = zoom ? 0.5 : 1;
    for (let i = -30; i <= 15; i += step) {
      line(
        [
          [x(i), 0],
          [x(i), h],
        ],
        "#232326",
      );
      line(
        [
          [0, y(i)],
          [w, y(i)],
        ],
        "#232326",
      );
    }
    const path = (points, k, color, width) =>
      line(
        points.map((p) => [x(p[k]), y(p[k + 1])]),
        color,
        width,
      );
    path(paths, 1, "#babdc7", 1.6);
    path(paths, 3, amber, 1.7);
    path(
      replay.filter((p) => p[0] >= start && p[0] <= end),
      3,
      rose,
      4.5,
    );
    const a = x(current[1]),
      b = y(current[2]),
      c = x(current[3]),
      d = y(current[4]);
    line(
      [
        [a, b],
        [c, d],
      ],
      white,
      1,
      [3, 2],
    );
    dot(a, b, white, 5);
    ctx.fillStyle = amber;
    ctx.fillRect(c - 4.5, d - 4.5, 9, 9);
    ctx.strokeStyle = "black";
    ctx.strokeRect(c - 4.5, d - 4.5, 9, 9);
    if (mini) return;
    line(
      [
        [14, h - 17],
        [14, h - 12],
        [14 + s * step, h - 12],
        [14 + s * step, h - 17],
      ],
      "#b6b7bd",
    );
    ctx.fillStyle = "#c9cad0";
    ctx.font = "11px monospace";
    ctx.fillText(step + " m", 15, h - 22);
  };
  return (
    <div className="map">
      <div className="mapplot">
        <Plot
          paint={paint}
          label="TUHH ground truth and AMCL trajectories with missed interval highlighted"
        />
      </div>
      <div className="legend">
        <span>Ground truth</span>
        <span>AMCL estimate</span>
        <span>Missed interval</span>
      </div>
    </div>
  );
}

export function EventBands({ t, event }) {
  const { alerts, labels, replay } = event;
  const first = replay[0][0],
    last = replay.at(-1)[0];
  const paint = ({ ctx, w, line, dot }) => {
    const x = (time) => 65 + ((w - 72) * (time - first)) / (last - first);
    ctx.font = "11px monospace";
    for (const [j, label] of ["Alerts", "Failures"].entries()) {
      ctx.fillStyle = "#c9c9d0";
      ctx.fillText(label, 0, 17 + j * 24);
      ctx.fillStyle = "#27272b";
      ctx.fillRect(65, 7 + j * 24, w - 72, 12);
    }
    function block(a, b, y, c) {
      ctx.fillStyle = c;
      ctx.fillRect(x(a), y, Math.max(2, x(b) - x(a)), 12);
    }
    const visible = (e) => e.end >= first && e.start <= last;
    for (const a of alerts.filter(visible))
      block(Math.max(first, a.start), Math.min(last, a.end), 7, amber);
    for (const a of labels.filter(visible)) {
      if (a.start === a.end) continue;
      block(
        Math.max(first, a.start),
        Math.min(last, a.end),
        31,
        a.detected ? cyan : rose,
      );
    }
    line(
      [
        [x(t), 1],
        [x(t), 48],
      ],
      white,
      1.6,
    );
    for (const a of labels.filter(visible)) {
      if (a.start === a.end) dot(x(a.start), 37, a.detected ? cyan : rose, 4.5);
    }
    ctx.fillStyle = "#c9c9d0";
    ctx.fillText(first.toFixed(2) + " s", 65, 62);
    ctx.textAlign = "right";
    ctx.fillText(last.toFixed(2) + " s", w - 7, 62);
  };
  return (
    <div className="bands">
      <Plot
        label="Grouped alerts and labeled failures. One alert overlaps three failures."
        paint={paint}
      />
    </div>
  );
}

export function Spark({ rows, field, index, color }) {
  const paint = ({ w, h, line, dot, ctx }) => {
    const values = rows.map((r) => r[field]),
      max = Math.max(...values),
      min = Math.min(...values);
    const first = rows[0][0],
      span = rows.at(-1)[0] - first;
    const pts = values.map((v, i) => [
      ((rows[i][0] - first) * (w - 2)) / span + 1,
      h - 5 - ((h - 10) * (v - min)) / (max - min || 1),
    ]);
    const [x, y] = pts[index];
    ctx.beginPath();
    ctx.moveTo(1, h);
    pts.forEach(([a, b]) => ctx.lineTo(a, b));
    ctx.lineTo(w, h);
    ctx.fillStyle = color + "12";
    ctx.fill();
    line(pts, color, 1.5);
    line(
      [
        [x, 1],
        [x, h],
      ],
      color,
      1,
      [2, 2],
    );
    dot(x, y, color, 3.7);
  };
  return (
    <Plot
      label={
        (field === 1 ? "Mean intensity" : "Position error") +
        " at " +
        rows[index][0].toFixed(3) +
        " seconds"
      }
      paint={paint}
    />
  );
}
