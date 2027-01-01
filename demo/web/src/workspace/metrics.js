// TUHH's published labels (Knitt et al., section 4.2, equation 14).
// These limits explain the saved labels. They are independent of detector settings.
export const POSITION_LIMIT = 0.4;
export const HEADING_LIMIT = 0.4;
const DARK_LIMIT = 20;
const DETAIL_LIMIT = 2;

export const origins = {
  dataset: "Dataset-defined",
  study: "Experiment-evaluated",
  setting: "Configurable heuristic",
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
      ? `At ${expectedRate} frames per second, a frame is due every ${+(1000 / expectedRate).toFixed(2)} ms. Workbench allows ${+((threshold * expectedRate) / 1000).toFixed(2)} times that interval for timing variation.`
      : "Workbench uses the gap limit configured for this camera to allow for timing variation.";
  return [
    {
      name: "Mean intensity",
      field: 1,
      limit: DARK_LIMIT,
      digits: 2,
      rule: "Dark below",
      meaning: "Average image brightness, from 0 (black) to 255 (white).",
      calculation:
        "Sample every other pixel in every other row. Divide each 16-bit value by 257, then average.",
      rules: [
        [
          `Why below ${DARK_LIMIT}?`,
          "setting",
          "This is about 8% of the brightness scale. Workbench flags very dark frames for review. A dim scene alone can trigger it.",
        ],
      ],
    },
    {
      name: "Sharpness",
      field: 2,
      limit: DETAIL_LIMIT,
      digits: 3,
      rule: "Low detail below",
      meaning:
        "How much brightness changes between neighboring pixels. Larger changes suggest stronger edges.",
      calculation:
        "Find the mean absolute change across sampled pixels horizontally and vertically. Average those two results.",
      rules: [
        [
          `Why below ${DETAIL_LIMIT}?`,
          "setting",
          "An average change below two brightness levels suggests very little edge detail. A plain surface can score this low even in sharp focus.",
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
      meaning: "Time between consecutive frames received from the same camera.",
      calculation:
        "Subtract the previous frame’s recorded receive time from the current one and convert to milliseconds.",
      rules: [[`Why above ${threshold} ms?`, "setting", timing]],
    },
  ];
}

export function imageFinding(row) {
  const dark = row[1] < DARK_LIMIT,
    soft = row[2] < DETAIL_LIMIT;
  if (dark && soft) return "The image is dark and has little edge detail.";
  if (dark) return "The image is dark.";
  if (soft) return "The image has little edge detail.";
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
    ? "In a 21-run study, lowering the limit from 0.400 m to 0.360 m caught more failures but raised false alarms per hour by 47% on six held-out runs."
    : "This saved evaluation uses a spread limit to flag uncertainty in the estimated position.";
  const positionLimit = POSITION_LIMIT.toFixed(3);
  const spreadLimit = formatLimit(spread);
  return {
    position: {
      name: "Position error",
      field: 5,
      digits: 3,
      limit: POSITION_LIMIT,
      unit: " m",
      rule: "Failure ≥",
      meaning:
        "How far the estimated position is from the robot’s true position in the simulation.",
      calculation:
        "Square the differences in x and y, add them, then take the square root.",
      rules: [
        [
          `Why ${positionLimit} m?`,
          "dataset",
          `TUHH chose this tolerance for its simulation. At ${positionLimit} m or more, the dataset marks a failure. The detector never sees this error.`,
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
      meaning:
        "Each particle represents a possible robot position. Spread measures how far apart those positions are.",
      calculation:
        "Take the weighted average of squared distances from the particles’ weighted center, then take the square root.",
      rules: [
        [
          `Why ${spreadLimit} m?`,
          origin,
          `Spread above ${spreadLimit} m triggers an alert. ${spreadReason}`,
        ],
      ],
    },
    label: {
      name: "Dataset label",
      meaning:
        "TUHH compares the robot’s estimate with its true position and direction in the simulation.",
      calculation: `A sample fails if position error is ≥ ${positionLimit} m or heading error is ≥ ${HEADING_LIMIT.toFixed(3)} rad (about 23°). Heading error is the absolute difference in direction.`,
      rules: [
        [
          "Why these limits?",
          "dataset",
          "TUHH chose both limits for this simulation. Workbench uses the published labels so every detector faces the same test.",
        ],
      ],
    },
    detector: {
      name: "Detector",
      meaning:
        "The robot can raise an alert without knowing its true position.",
      calculation:
        "Any condition below triggers an alert. Pose jump is the distance between consecutive estimated positions." +
        (hold ? ` Alerts persist for ${hold} ms after the last crossing.` : ""),
      rules: [
        [`Spread > ${spreadLimit} m`, origin, spreadReason],
        [
          `Pose jump > ${formatLimit(jump)} m`,
          "setting",
          "This setting flags sudden shifts." +
            (studied
              ? " The study kept it fixed while testing spread limits."
              : ""),
        ],
        ...(heading
          ? [
              [
                `Heading spread > ${heading} rad`,
                "setting",
                "This setting flags disagreement about the robot’s direction.",
              ],
            ]
          : []),
      ],
    },
    scoring: {
      name: "Event scoring",
      meaning:
        "A failure counts as missed if it has no alert of its own, even when an earlier alert overlaps it.",
      calculation:
        "Group alerts and failures separately. Match each alert to at most one failure, maximizing matches and then favoring closer start times.",
      rules: [
        [
          `Why ${gap} s?`,
          "setting",
          `Workbench joins gaps of up to ${gap} s so brief interruptions don’t split an event.`,
        ],
      ],
    },
  };
}
