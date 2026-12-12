import { expect, test } from "@playwright/test";

const uploadDatasetId = "upload:field_run.mcap";
const readyDatasetId = "local:baseline_run";
const analysisId = "d".repeat(32);
const incidentId = "e".repeat(64);
const originNs = "1700000000000000000";

const incidentSummary = {
  incident_id: incidentId,
  title: "Image content warning",
  topics: ["/camera/image_raw/compressed"],
  start_s: 1.5,
  end_s: 3.25,
  member_count: 1,
  explanation_status: "supported",
};

const incidentDetail = {
  ...incidentSummary,
  analysis_id: analysisId,
  source_sha256: "f".repeat(64),
  catalog_version: "recording-explanations-v1",
  grouping_version: "recording-overlap-v1",
  grouping_reason: "Single warning episode on /camera/image_raw/compressed.",
  display_start_s: 0,
  display_end_s: 6,
  focus_s: 1.5,
  plot_hints: [{ topic: "/camera/image_raw/compressed", field: "mean_intensity" }],
  observations: [
    {
      rule_id: "dark_frames",
      text: "Three analyzed compressed frames had mean intensity below 20.",
      evidence_refs: ["event"],
    },
  ],
  evidence: [
    {
      id: "event",
      topic: "/camera/image_raw/compressed",
      field: "mean_intensity",
      start_timestamp_ns: "1700000001500000000",
      end_timestamp_ns: "1700000003250000000",
      clock: "recorded_receive",
      availability: "available",
      reason: "Structured detector provenance",
      parameters: { sample_count: 3, threshold: 20 },
    },
  ],
  possibilities: [{ text: "Sudden lighting change or lens obstruction", status: "untested" }],
  limits: ["Camera hardware failure is not established."],
  next_checks: [
    {
      text: "Inspect the exported MCAP clip in Foxglove or Rerun.",
      reason: "Verify scene lighting across the incident window",
      evidence_refs: [],
    },
  ],
  member_events: [
    {
      event_id: "evt-1",
      topic: "/camera/image_raw/compressed",
      event_type: "dark_frames",
      start_s: 1.5,
      end_s: 3.25,
      observed_value: 8.4,
      threshold: 20,
      unit: "0–255",
      detail: "Mean intensity fell below threshold.",
    },
  ],
  member_offset: 0,
  next_member_offset: null,
};

test("offline triage mode opens on Recording, analyzes an unanalyzed upload, and exposes incident clip export", async ({
  page,
}) => {
  const errors = [];
  const apiRequests = [];
  const preparationPosts = [];
  const clipRequests = [];
  let analyzed = false;
  let prepPollsAfterStart = 0;

  page.on("pageerror", (error) => errors.push(error.message));
  page.on("console", (message) => {
    if (
      message.type() === "error" &&
      /same key|unique.*key/.test(message.text())
    ) {
      errors.push(message.text());
    }
  });

  await page.addInitScript(() => {
    window.__eventSourceUrls = [];
    window.__copiedTimeRange = null;
    window.EventSource = class {
      constructor(url) {
        window.__eventSourceUrls.push(String(url));
      }
      addEventListener() {}
      close() {}
    };
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: {
        writeText: async (text) => {
          window.__copiedTimeRange = text;
        },
      },
    });
  });

  await page.route("**/api/**", (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const decodedPath = decodeURIComponent(url.pathname);
    apiRequests.push({
      method: request.method(),
      pathname: url.pathname,
      decodedPath,
      search: url.search,
    });

    if (url.pathname.endsWith("/health")) {
      return route.fulfill({
        status: 200,
        json: {
          status: "ready",
          mode: "offline",
          services: { projection_api: "ready" },
          source: "offline_recordings",
        },
      });
    }

    if (url.pathname.endsWith("/datasets")) {
      return route.fulfill({
        status: 200,
        json: {
          default_dataset_id: readyDatasetId,
          datasets: [
            {
              dataset_id: readyDatasetId,
              name: "baseline_run",
              source: "local_filesystem",
              file_format: "rosbag2_mcap",
              selectable: true,
              capabilities: {
                recordings: "not_analyzed",
                health: "ready",
                localization: "not_prepared",
              },
            },
            {
              dataset_id: uploadDatasetId,
              name: "field_run",
              source: "user_upload",
              file_format: "rosbag2_mcap",
              selectable: true,
              capabilities: {
                recordings: analyzed ? "ready" : "not_analyzed",
                health: "ready",
                localization: "not_prepared",
              },
            },
            {
              dataset_id: "localization:eval_1",
              name: "TUHH · Saved localization evaluation",
              source: "evaluation",
              selectable: false,
              capabilities: {
                recordings: "unsupported",
                health: "unsupported",
                localization: "ready",
              },
            },
          ],
        },
      });
    }

    if (url.pathname.endsWith("/localization/evaluation")) {
      return route.fulfill({
        status: 200,
        json: {
          dataset_id: "localization:eval_1",
          status: "available",
          evaluation_id: "eval_1",
          trajectory: [],
          metrics: {},
          events: [],
        },
      });
    }

    if (
      decodedPath.endsWith(
        `/investigations/${uploadDatasetId}/incidents/${incidentId}/clip`,
      )
    ) {
      clipRequests.push({
        pathname: url.pathname,
        search: url.search,
      });
      return route.fulfill({
        status: 200,
        contentType: "application/octet-stream",
        headers: {
          "content-disposition": 'attachment; filename="field_run_incident.mcap"',
        },
        body: Buffer.from("MCAP0"),
      });
    }

    if (decodedPath.endsWith(`/investigations/${uploadDatasetId}/preparation`)) {
      if (request.method() === "POST") {
        preparationPosts.push({
          pathname: url.pathname,
          header: request.headers()["x-requested-with"],
        });
        prepPollsAfterStart = 0;
        return route.fulfill({
          status: 202,
          json: {
            status: "running",
            stage: "Extracting topic signals",
          },
        });
      }
      if (preparationPosts.length === 0) {
        return route.fulfill({
          status: 200,
          json: { status: "idle" },
        });
      }
      prepPollsAfterStart += 1;
      if (prepPollsAfterStart === 1) {
        return route.fulfill({
          status: 200,
          json: {
            status: "running",
            stage: "Building incident explanations",
          },
        });
      }
      analyzed = true;
      return route.fulfill({
        status: 200,
        json: {
          status: "completed",
          analysis_id: analysisId,
        },
      });
    }

    if (decodedPath.endsWith(`/investigations/${readyDatasetId}/preparation`)) {
      return route.fulfill({
        status: 200,
        json: { status: "idle" },
      });
    }

    if (
      decodedPath.endsWith(
        `/investigations/${uploadDatasetId}/incidents/${incidentId}`,
      )
    ) {
      return route.fulfill({ status: 200, json: incidentDetail });
    }

    if (decodedPath.endsWith(`/investigations/${uploadDatasetId}/incidents`)) {
      return route.fulfill({
        status: 200,
        json: {
          analysis_id: analysisId,
          incidents: [incidentSummary],
          total_count: 1,
          returned_count: 1,
          next_offset: null,
        },
      });
    }

    if (decodedPath.endsWith(`/investigations/${uploadDatasetId}/interval`)) {
      return route.fulfill({
        status: 200,
        json: {
          analysis_id: analysisId,
          events: [],
          event_count: 0,
          previews: [],
          series: [
            {
              topic: "/camera/image_raw/compressed",
              field: "mean_intensity",
              unit: "0–255",
              frame: "camera_optical",
              domain: "images",
              points: [{ t: 2.0, count: 3, min: 6, max: 12, value: 8.4 }],
            },
          ],
        },
      });
    }

    if (decodedPath.endsWith(`/investigations/${uploadDatasetId}`)) {
      if (!analyzed) {
        return route.fulfill({
          status: 404,
          json: { detail: "Recording evidence is not prepared or source is missing" },
        });
      }
      return route.fulfill({
        status: 200,
        json: {
          dataset_id: uploadDatasetId,
          analysis_id: analysisId,
          origin_ns: originNs,
          duration_s: 12,
          message_count: 240,
          preview_count: 0,
          verified_previews: 0,
          extraction_errors: 0,
          incident_count: 1,
          cases: [],
          reference_topics: [],
          coverage: [],
          topic_health: [],
          integrity: "local_digest_only",
          source_sha256: "f".repeat(64),
          clip_export_available: true,
        },
      });
    }

    return route.fulfill({ status: 200, json: {} });
  });

  // 1 & 2. Offline health -> opens directly on Recording, hides Telemetry, survives hard reload.
  await page.goto("/");

  await expect(page.locator(".offline-badge")).toHaveText("Offline mode");
  await expect(
    page.getByRole("tab", { name: "Recording", exact: true }),
  ).toHaveAttribute("aria-selected", "true");
  await expect(
    page.getByRole("tab", { name: "Telemetry", exact: true }),
  ).toHaveCount(0);
  await expect(
    page.getByRole("tab", { name: "Localization", exact: true }),
  ).toBeVisible();

  await page.reload();
  await expect(
    page.getByRole("tab", { name: "Recording", exact: true }),
  ).toHaveAttribute("aria-selected", "true");

  // 3. Picker shows capability badges and auto-switches to Localization when picking localization eval.
  await page.getByRole("combobox", { name: "Dataset", exact: true }).click();
  await expect(
    page.getByRole("option").filter({ hasText: "field_run" }),
  ).toContainText("Not analyzed");
  const locOption = page
    .getByRole("option")
    .filter({ hasText: "TUHH · Saved localization evaluation" });
  await expect(locOption).toContainText("Localization");
  await locOption.click();
  await expect(
    page.getByRole("tab", { name: "Localization", exact: true }),
  ).toHaveAttribute("aria-selected", "true");

  // 4. Select the unanalyzed uploaded recording -> auto-switches back to Recording, inline CTA, POST prep.
  await page.getByRole("combobox", { name: "Dataset", exact: true }).click();
  await page.getByRole("option").filter({ hasText: "field_run" }).click();
  await expect(
    page.getByRole("tab", { name: "Recording", exact: true }),
  ).toHaveAttribute("aria-selected", "true");

  await expect(
    page.getByRole("heading", { name: "Recording not analyzed yet" }),
  ).toBeVisible();
  await expect(page.getByRole("alert")).toHaveCount(0);

  const analyzeButton = page.getByRole("button", {
    name: "Analyze recording",
    exact: true,
  });
  await expect(analyzeButton).toBeVisible();
  await expect(analyzeButton).toBeEnabled();
  await analyzeButton.click();

  // Wait for preparation POST, polling, and auto-selected incident explanation to appear.
  const incidentButton = page.getByRole("button", {
    name: /Image content warning/,
  });
  await expect(incidentButton).toBeVisible({ timeout: 10_000 });
  expect(preparationPosts).toHaveLength(1);
  expect(preparationPosts[0].header).toBe("ROS-Workbench");
  expect(prepPollsAfterStart).toBeGreaterThanOrEqual(2);

  // 5. First incident auto-selects -> verify fail-safe Download clip (.mcap) button and Copy time range.
  const explanation = page.getByRole("article", {
    name: "Incident explanation",
  });
  await expect(explanation).toBeVisible();
  await expect(explanation).toContainText(
    "Camera hardware failure is not established.",
  );

  const clipButton = explanation.getByRole("button", {
    name: "Download clip (.mcap)",
    exact: true,
  });
  await expect(clipButton).toBeVisible();
  await clipButton.click();
  await expect.poll(() => clipRequests.length).toBe(1);
  expect(clipRequests[0].pathname).toBe(
    `/api/investigations/${encodeURIComponent(uploadDatasetId)}/incidents/${incidentId}/clip`,
  );
  expect(clipRequests[0].search).toBe(`?analysis_id=${analysisId}&pad_s=2`);

  const copyButton = explanation.getByRole("button", {
    name: "Copy time range",
    exact: true,
  });
  await expect(copyButton).toBeVisible();
  await copyButton.click();
  await expect(explanation.getByText("Copied time range")).toBeVisible();
  const copied = await page.evaluate(() => window.__copiedTimeRange);
  expect(copied).toBe(
    "1.500s–3.250s (1700000001500000000–1700000003250000000 ns)",
  );

  // Confirm zero streaming/Flink requests or EventSource connections occurred in offline mode.
  expect(
    apiRequests.some((req) => req.pathname.includes("/api/flink/summary")),
  ).toBe(false);
  expect(
    apiRequests.some((req) =>
      req.pathname.includes("/api/runs/current/events"),
    ),
  ).toBe(false);
  const eventSourceUrls = await page.evaluate(() => window.__eventSourceUrls);
  expect(eventSourceUrls).toEqual([]);
  expect(errors).toEqual([]);
});

test("public demo mode hides upload and rebuild controls while keeping full triage interactive", async ({
  page,
}) => {
  const errors = [];
  const apiRequests = [];
  const demoDatasetId = "demo:field_run";

  page.on("pageerror", (error) => errors.push(error.message));
  page.on("console", (message) => {
    if (
      message.type() === "error" &&
      /same key|unique.*key/.test(message.text())
    ) {
      errors.push(message.text());
    }
  });

  await page.addInitScript(() => {
    window.__eventSourceUrls = [];
    window.__copiedTimeRange = null;
    window.EventSource = class {
      constructor(url) {
        window.__eventSourceUrls.push(String(url));
      }
      addEventListener() {}
      close() {}
    };
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: {
        writeText: async (text) => {
          window.__copiedTimeRange = text;
        },
      },
    });
  });

  await page.route("**/api/**", (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const decodedPath = decodeURIComponent(url.pathname);
    apiRequests.push({
      method: request.method(),
      pathname: url.pathname,
      decodedPath,
      search: url.search,
    });

    if (url.pathname.endsWith("/health")) {
      return route.fulfill({
        status: 200,
        json: {
          status: "ready",
          mode: "offline",
          read_only: true,
          public_demo: true,
          services: { projection_api: "ready" },
          source: "offline_recordings",
        },
      });
    }

    if (url.pathname.endsWith("/datasets")) {
      return route.fulfill({
        status: 200,
        json: {
          default_dataset_id: demoDatasetId,
          datasets: [
            {
              dataset_id: demoDatasetId,
              name: "Public Demo Field Run",
              source: "public_dataset",
              file_format: "rosbag2_mcap",
              license: "CC-BY-4.0",
              selectable: false,
              capabilities: {
                recordings: "ready",
                health: "unsupported",
                localization: "unsupported",
              },
            },
          ],
        },
      });
    }

    if (
      decodedPath.endsWith(
        `/investigations/${demoDatasetId}/incidents/${incidentId}`,
      )
    ) {
      return route.fulfill({ status: 200, json: incidentDetail });
    }

    if (decodedPath.endsWith(`/investigations/${demoDatasetId}/incidents`)) {
      return route.fulfill({
        status: 200,
        json: {
          analysis_id: analysisId,
          incidents: [incidentSummary],
          total_count: 1,
          returned_count: 1,
          next_offset: null,
        },
      });
    }

    if (decodedPath.endsWith(`/investigations/${demoDatasetId}/interval`)) {
      return route.fulfill({
        status: 200,
        json: {
          analysis_id: analysisId,
          events: [],
          event_count: 0,
          previews: [],
          series: [
            {
              topic: "/camera/image_raw/compressed",
              field: "mean_intensity",
              unit: "0–255",
              frame: "camera_optical",
              domain: "images",
              points: [{ t: 2.0, count: 3, min: 6, max: 12, value: 8.4 }],
            },
          ],
        },
      });
    }

    if (decodedPath.endsWith(`/investigations/${demoDatasetId}`)) {
      return route.fulfill({
        status: 200,
        json: {
          dataset_id: demoDatasetId,
          analysis_id: analysisId,
          origin_ns: originNs,
          duration_s: 12,
          message_count: 240,
          preview_count: 0,
          verified_previews: 0,
          extraction_errors: 0,
          incident_count: 1,
          cases: [],
          reference_topics: [],
          coverage: [],
          topic_health: [],
          integrity: "local_digest_only",
          source_sha256: "f".repeat(64),
          clip_export_available: false,
        },
      });
    }

    return route.fulfill({ status: 404, json: { detail: "Unexpected route" } });
  });

  await page.goto("/");

  // Header shows Read-only demo badge instead of Offline mode, and hides dead tabs & write controls.
  await expect(page.locator(".demo-badge")).toHaveText("Read-only demo");
  await expect(page.locator(".offline-badge")).toHaveCount(0);
  await expect(
    page.getByRole("tab", { name: "Recording", exact: true }),
  ).toHaveAttribute("aria-selected", "true");
  await expect(
    page.getByRole("tab", { name: "Telemetry", exact: true }),
  ).toHaveCount(0);
  await expect(
    page.getByRole("tab", { name: "Localization", exact: true }),
  ).toHaveCount(0);
  await expect(
    page.getByRole("button", { name: /upload recording/i }),
  ).toHaveCount(0);
  await expect(
    page.getByRole("button", { name: /rebuild evidence/i }),
  ).toHaveCount(0);
  await expect(
    page.getByRole("button", { name: /analyze recording/i }),
  ).toHaveCount(0);

  // About drawer shows provenance while hiding Refresh catalog.
  await page
    .getByRole("button", { name: "About this recording", exact: true })
    .click();
  await expect(page.locator("#recording-details")).toContainText("CC-BY-4.0");
  await expect(
    page.getByRole("button", { name: /refresh.*catalog/i }),
  ).toHaveCount(0);

  // First incident auto-selects with full triage explanation, Copy time range, and clip unavailability notice.
  const explanation = page.getByRole("article", {
    name: "Incident explanation",
  });
  await expect(explanation).toBeVisible();
  await expect(explanation).toContainText(
    "Three analyzed compressed frames had mean intensity below 20.",
  );
  await expect(
    explanation.getByText("Source bag unavailable for clip export"),
  ).toBeVisible();
  await expect(
    explanation.getByRole("button", { name: "Download clip (.mcap)" }),
  ).toHaveCount(0);

  const copyButton = explanation.getByRole("button", {
    name: "Copy time range",
    exact: true,
  });
  await expect(copyButton).toBeVisible();
  await copyButton.click();
  await expect(explanation.getByText("Copied time range")).toBeVisible();
  const copied = await page.evaluate(() => window.__copiedTimeRange);
  expect(copied).toBe(
    "1.500s–3.250s (1700000001500000000–1700000003250000000 ns)",
  );

  // Inspect evidence ref and Reset to full recording remain interactive.
  await explanation
    .getByRole("button", {
      name: /Inspect \/camera\/image_raw\/compressed/,
    })
    .click();
  await expect(
    page.getByText("Inspecting /camera/image_raw/compressed · mean_intensity"),
  ).toBeVisible();
  await page
    .getByRole("button", { name: "Reset to full recording", exact: true })
    .click();
  await expect(
    page.getByRole("slider", { name: "Recorded time cursor" }),
  ).toHaveAttribute("max", "12");

  // Confirm zero /preparation, /upload, or streaming requests occurred.
  expect(
    apiRequests.some((req) => req.pathname.includes("/preparation")),
  ).toBe(false);
  expect(apiRequests.some((req) => req.pathname.includes("/upload"))).toBe(
    false,
  );
  expect(
    apiRequests.some((req) => req.pathname.includes("/api/flink/summary")),
  ).toBe(false);
  const eventSourceUrls = await page.evaluate(() => window.__eventSourceUrls);
  expect(eventSourceUrls).toEqual([]);
  expect(errors).toEqual([]);
});
