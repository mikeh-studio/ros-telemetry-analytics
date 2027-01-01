// TUHH's published labels (Knitt et al., section 4.2, equation 14).
// These limits explain the saved labels. They are independent of detector settings.
export const POSITION_LIMIT = 0.4;
export const HEADING_LIMIT = 0.4;
const DARK_LIMIT = 20;
const DETAIL_LIMIT = 2;

export const origins = {
  dataset: "TUHH rule",
  study: "Tested in 21 runs",
  setting: "Workbench setting",
};

export function formatLimit(limit) {
  const rounded = limit.toFixed(3);
  return Number(rounded) === limit ? rounded : String(limit);
}

// Avoid displaying a value on the wrong side of a boundary after rounding.
export function reading(value, limit, digits = 3) {
  if (!Number.isFinite(value)) return "Unavailable";
  const text = value.toFixed(digits);
  if (Math.sign(Number(text) - limit) !== Math.sign(value - limit)) {
    const precise = value.toFixed(digits + 2);
    return Math.sign(Number(precise) - limit) === Math.sign(value - limit)
      ? precise
      : String(value);
  }
  return text;
}

export function cameraMetrics({ threshold, expectedRate }) {
  const timing =
    expectedRate > 0
      ? `At ${expectedRate} fps, frames are due every ${+(1000 / expectedRate).toFixed(2)} ms. The limit allows ${+((threshold * expectedRate) / 1000).toFixed(2)} times that interval for timing variation.`
      : "The configured gap limit allows for variation in frame timing.";
  return [
    {
      name: "Mean intensity",
      field: 1,
      limit: DARK_LIMIT,
      digits: 2,
      rule: "Dark below",
      calculation:
        "Average brightness from 0 to 255. Sample every other pixel in every other row and divide each 16-bit value by 257 before averaging.",
      rules: [
        [
          `Dark below ${DARK_LIMIT}`,
          "setting",
          "This flags roughly the darkest 8% of the brightness scale. Dim lighting alone can cause a warning.",
        ],
      ],
    },
    {
      name: "Sharpness",
      field: 2,
      limit: DETAIL_LIMIT,
      digits: 3,
      rule: "Low detail below",
      calculation:
        "Find the mean absolute change in brightness between adjacent samples in each direction. Average the horizontal and vertical results.",
      rules: [
        [
          `Low detail below ${DETAIL_LIMIT}`,
          "setting",
          "Changes under two brightness levels suggest few edges. A plain surface can score this low even in focus.",
        ],
      ],
    },
    {
      name: "Frame interval",
      field: 3,
      limit: threshold,
      digits: 2,
      unit: " ms",
      rule: "Gap above",
      calculation:
        "Subtract the previous frame’s receive time from this one on the same camera. Convert the difference to milliseconds.",
      rules: [[`Gap above ${threshold} ms`, "setting", timing]],
    },
  ];
}

export function imageFinding(row) {
  const dark = row[1] < DARK_LIMIT,
    soft = row[2] < DETAIL_LIMIT;
  if (dark && soft)
    return "Brightness and edge detail are low. Dim lighting or a plain surface can cause both warnings.";
  if (dark) return "Brightness is low. Dim lighting can cause this warning.";
  if (soft)
    return "There is little edge detail. Motion or a plain surface can cause this warning.";
  return "Brightness and edge detail are within the review limits.";
}

export function localizationMetrics(thresholds) {
  const {
    particle_spread_warn_m: spread,
    pose_jump_warn_m: jump,
    event_merge_gap_ms,
    recovery_hold_ms: hold,
    heading_spread_warn_rad: heading,
  } = thresholds;
  const gap = event_merge_gap_ms / 1000;
  // Only attribute the published comparison to the studied configuration.
  // See examples/localization_study.md for the six held-out runs.
  const studied =
    (spread === 0.4 || spread === 0.36) &&
    jump === 0.5 &&
    !hold &&
    !heading &&
    gap === 0.5 &&
    thresholds.event_tolerance_ms === 100;
  const origin = studied ? "study" : "setting";
  const spreadReason = studied
    ? "Lowering the limit from 0.400 m to 0.360 m caught more failures but raised false alarms per hour by 47% on six held-out runs."
    : "The saved evaluation uses this limit to flag uncertainty in the estimated position.";
  const positionLimit = formatLimit(POSITION_LIMIT);
  const headingLimit = formatLimit(HEADING_LIMIT);
  const spreadLimit = formatLimit(spread);
  return {
    studied,
    position: {
      name: "Position error",
      field: 5,
      digits: 3,
      limit: POSITION_LIMIT,
      unit: " m",
      rule: "Failure ≥",
      calculation:
        "Distance from the estimated position to ground truth. Square the x and y errors, add them and take the square root.",
      rules: [
        [
          `Failure ≥ ${positionLimit} m`,
          "dataset",
          "TUHH chose this tolerance for the simulation. The detector has no access to ground truth.",
        ],
      ],
    },
    spread: {
      name: "Particle spread",
      field: 6,
      digits: 3,
      limit: spread,
      unit: " m",
      rule: "Alert above",
      calculation:
        "Each particle is a possible position. Take the square root of the weighted mean squared distance from their weighted center.",
      rules: [[`Alert above ${spreadLimit} m`, origin, spreadReason]],
    },
    label: {
      name: "Dataset label",
      calculation:
        "Reaching either limit marks a failure. TUHH compares the estimate to the simulated position and direction. Heading error is the absolute angle difference.",
      rules: [
        [`Position ≥ ${positionLimit} m`, "dataset"],
        [`Heading ≥ ${headingLimit} rad`, "dataset"],
      ],
    },
    detector: {
      name: "Detector",
      calculation:
        (heading ? "Any signal" : "Either signal") +
        " above its limit triggers an alert. Pose jump measures the distance between successive position estimates." +
        (hold ? ` Alerts persist for ${hold} ms after a crossing.` : ""),
      rules: [
        [`Spread > ${spreadLimit} m`, origin],
        [`Pose jump > ${formatLimit(jump)} m`, "setting"],
        ...(heading
          ? [[`Heading spread > ${formatLimit(heading)} rad`, "setting"]]
          : []),
      ],
    },
    scoring: {
      name: "Event scoring",
      calculation:
        "The evaluator pairs as many alerts and failures as possible, using each once. It favors closer start times when several pairings are possible.",
      rules: [
        [
          `Merge gaps ≤ ${gap} s`,
          "setting",
          "Brief interruptions stay in one event. Alerts and failures are grouped separately.",
        ],
      ],
    },
  };
}
