import { expect, test } from "@playwright/test";

const sittingId = "tum_rgbd_sitting_xyz";
const walkingId = "tum_rgbd_walking_xyz";
const sittingAnalysisId = "a".repeat(32);
const walkingAnalysisId = "b".repeat(32);
const sittingInc1 = "1".repeat(64);
const walkingInc1 = "2".repeat(64);
const walkingInc2 = "3".repeat(64);

function makeBundleDetail(datasetId, name, analysisId, incidentCount) {
  return {
    dataset_id: datasetId,
    name,
    analysis_id: analysisId,
    role: "curated",
    purpose: "Curated benchmark recording",
    source: "https://example.test/tum",
    license: "CC-BY",
    source_bytes: 1024,
    source_sha256: "f".repeat(64),
    integrity: "local_baseline_match",
    created_at: "2026-12-17T00:00:00Z",
    status: "ready",
    origin_ns: "1700000000000000000",
    end_ns: "1700000030000000000",
    duration_s: 30,
    message_count: 10000,
    incident_count: incidentCount,
    explanation_version: "recording-explanations-v1",
    explanation_status_counts: {
      supported: incidentCount,
      unsupported: 0,
      insufficient_evidence: 0,
    },
    coverage: [
      {
        topic: "/camera/rgb/image_color",
        message_type: "sensor_msgs/msg/Image",
        analysis_status: "full",
        detail: "All messages analyzed",
        analyzed_message_count: 900,
        message_count: 900,
        extraction_error_count: 0,
      },
    ],
    reference_topics: [],
    temporal_profile: [],
    header_profile: [],
    topic_health: [
      {
        topic: "/camera/rgb/image_color",
        message_count: 900,
        observed_rate_hz: 30,
        gap_threshold_s: 0.05,
        gap_event_count: 2,
        max_inter_message_gap_s: 0.14,
        status: "warn",
      },
    ],
    relationships: [],
    continuity_checks: [],
    preview_count: 0,
    verified_previews: 0,
    extraction_errors: 0,
    interpretation: "Recorded observations and configured warnings.",
    events: [],
    event_count: 0,
    events_truncated: false,
    metrics: [],
    metric_count: 0,
    cases: [],
    clip_export_available: false,
    qos_applicability: "not_applicable",
    tf_qos_summary: {
      tf_frame_count: 3,
      tf_edge_count: 2,
      tf_component_count: 1,
      tf_warning_count: 1,
      qos_warning_count: 0,
      clock_warning_count: 0,
      total_warning_count: 1,
    },
  };
}

function makeIncidentDetail(incidentId, analysisId, title, startS, endS) {
  return {
    incident_id: incidentId,
    analysis_id: analysisId,
    title,
    family: "recorded_gap",
    topics: ["/camera/rgb/image_color"],
    start_s: startS,
    end_s: endS,
    member_count: 1,
    explanation_status: "supported",
    severity: "warn",
    source_sha256: "f".repeat(64),
    catalog_version: "recording-explanations-v1",
    grouping_version: "recording-overlap-v1",
    grouping_reason: "Recorded gap window.",
    display_start_s: Math.max(0, startS - 1),
    display_end_s: Math.min(30, endS + 1),
    focus_s: startS,
    plot_hints: [{ topic: "/camera/rgb/image_color", field: "inter_message_gap_ms" }],
    observations: [
      {
        rule_id: "recorded_gap",
        text: "Recorded interval exceeded threshold.",
        evidence_refs: ["evt-1"],
      },
    ],
    evidence: [
      {
        id: "evt-1",
        topic: "/camera/rgb/image_color",
        field: "inter_message_gap_ms",
        start_timestamp_ns: "1700000010000000000",
        end_timestamp_ns: "1700000012000000000",
        clock: "recorded_receive",
        availability: "available",
        reason: "Gap boundary samples",
        parameters: { sample_count: 2, threshold_ms: 50 },
      },
    ],
    possibilities: [{ text: "Recorder scheduling jitter", status: "untested" }],
    limits: ["Cause not established from bag alone."],
    next_checks: [],
    member_events: [
      {
        event_id: "evt-1",
        topic: "/camera/rgb/image_color",
        event_type: "recorded_gap",
        start_s: startS,
        end_s: endS,
        observed_value: 140,
        threshold: 50,
        unit: "ms",
        detail: "Gap exceeded threshold.",
      },
    ],
    member_offset: 0,
    next_member_offset: null,
  };
}

async function mockTier1Api(page) {
  await page.addInitScript(() => {
    window.__copiedMarkdown = null;
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: {
        writeText: async (text) => {
          window.__copiedMarkdown = text;
        },
      },
    });
  });

  await page.route("**/api/**", (route) => {
    const url = new URL(route.request().url());
    const pathname = url.pathname;

    if (pathname.endsWith("/health")) {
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

    if (pathname.endsWith("/datasets")) {
      return route.fulfill({
        status: 200,
        json: {
          default_dataset_id: sittingId,
          datasets: [
            {
              dataset_id: sittingId,
              name: "TUM RGB-D Sitting",
              source: "curated",
              file_format: "rosbag1",
              selectable: true,
              capabilities: {
                recordings: "ready",
                localization: "not_prepared",
                health: "unavailable",
              },
            },
            {
              dataset_id: walkingId,
              name: "TUM RGB-D Walking",
              source: "curated",
              file_format: "rosbag1",
              selectable: true,
              capabilities: {
                recordings: "ready",
                localization: "not_prepared",
                health: "unavailable",
              },
            },
          ],
        },
      });
    }

    if (pathname.endsWith("/investigations/search")) {
      const eventType = url.searchParams.get("event_type");
      const allIncidents = [
        {
          dataset_id: walkingId,
          dataset_name: "TUM RGB-D Walking",
          analysis_id: walkingAnalysisId,
          incident_id: walkingInc2,
          title: "Camera delivery gap at 14.5s",
          family: "recorded_gap",
          severity: "warn",
          start_s: 14.5,
          end_s: 15.2,
          topic: "/camera/rgb/image_color",
          event_type: "recorded_gap",
          domain: "timing",
        },
        {
          dataset_id: sittingId,
          dataset_name: "TUM RGB-D Sitting",
          analysis_id: sittingAnalysisId,
          incident_id: sittingInc1,
          title: "Brief frame sharpness dip",
          family: "image_content",
          severity: "warn",
          start_s: 5.0,
          end_s: 6.0,
          topic: "/camera/rgb/image_color",
          event_type: "low_sharpness",
          domain: "image",
        },
      ];
      const incidents = eventType
        ? allIncidents.filter((item) => item.event_type === eventType)
        : allIncidents;
      return route.fulfill({
        status: 200,
        json: {
          summary: {
            recording_count: 2,
            total_duration_s: 71.87,
            total_incidents: 2,
            matching_recording_count: incidents.length,
            matching_incident_count: incidents.length,
            top_event_types: [
              { event_type: "recorded_gap", count: 1 },
              { event_type: "low_sharpness", count: 1 },
            ],
            available_topics: ["/camera/rgb/image_color", "/tf"],
            available_event_types: ["recorded_gap", "low_sharpness"],
            available_metrics: ["mean_intensity", "minimum_sharpness"],
          },
          recordings: [
            {
              dataset_id: walkingId,
              name: "TUM RGB-D Walking",
              role: "curated",
              status: "ready",
              analysis_id: walkingAnalysisId,
              duration_s: 29.07,
              message_count: 10341,
              total_incident_count: 2,
              matching_incident_count: incidents.filter((i) => i.dataset_id === walkingId).length,
              matched_metrics: [],
              top_incidents: incidents.filter((i) => i.dataset_id === walkingId),
            },
          ],
          incidents,
        },
      });
    }

    if (pathname.endsWith("/investigations/compare/markdown")) {
      return route.fulfill({
        status: 200,
        contentType: "text/markdown; charset=utf-8",
        body: "# Recording Comparison\n\n- Baseline: TUM RGB-D Sitting\n- Candidate: TUM RGB-D Walking\n",
      });
    }

    if (pathname.endsWith("/investigations/compare")) {
      return route.fulfill({
        status: 200,
        json: {
          schema_version: 1,
          comparison_version: 1,
          status: "PASS",
          reasons: [],
          comparability: {
            comparable: true,
            duration_ratio: 0.68,
            shared_topic_ratio: 1.0,
            warnings: ["Recording durations differ (42.8s vs 29.1s); compare per-minute rates."],
          },
          baseline: {
            dataset_id: sittingId,
            name: "TUM RGB-D Sitting",
            analysis_id: sittingAnalysisId,
            bag_id: "sitting_bag",
            status: "ready",
            duration_s: 42.8,
            message_count: 15227,
            topic_count: 6,
            anomaly_count: 0,
            incident_count: 1,
          },
          candidate: {
            dataset_id: walkingId,
            name: "TUM RGB-D Walking",
            analysis_id: walkingAnalysisId,
            bag_id: "walking_bag",
            status: "ready",
            duration_s: 29.1,
            message_count: 10341,
            topic_count: 6,
            anomaly_count: 0,
            incident_count: 2,
          },
          thresholds: {
            rate_drop_ratio_warn: 0.2,
            gap_increase_ratio_warn: 1.5,
            min_gap_increase_ms: 25,
          },
          counts: {
            missing_topics: 0,
            added_topics: 0,
            matched_topics: 1,
            regressed_topics: 0,
            baseline_anomalies: 0,
            candidate_anomalies: 0,
            new_anomaly_groups: 0,
            resolved_anomaly_groups: 0,
            baseline_incidents: 1,
            candidate_incidents: 2,
            incident_count_delta: 1,
            new_incident_groups: 1,
            resolved_incident_groups: 0,
            matched_domain_metrics: 1,
            degraded_domain_metrics: 0,
          },
          topics: {
            missing: [],
            added: [],
            matched: [
              {
                topic: "/camera/rgb/image_color",
                baseline_rate_hz: 30.0,
                candidate_rate_hz: 29.8,
                rate_delta_ratio: -0.0067,
                baseline_max_gap_ms: 95.0,
                candidate_max_gap_ms: 110.0,
                gap_ratio: 1.158,
                baseline_status: "warn",
                candidate_status: "warn",
                regressed: false,
                reasons: [],
              },
            ],
          },
          anomalies: { new: [], resolved: [], changed: [] },
          incidents: {
            groups: [
              {
                family: "recorded_gap",
                event_type: "recorded_gap",
                domain: "timing",
                topic: "/camera/rgb/image_color",
                severity: "warn",
                change: "increased",
                baseline_count: 1,
                candidate_count: 2,
                count_delta: 1,
                baseline_rate_per_min: 1.4,
                candidate_rate_per_min: 4.12,
                rate_delta_per_min: 2.72,
                baseline_sample: {
                  incident_id: sittingInc1,
                  title: "Sitting gap",
                  start_s: 5.0,
                  end_s: 6.0,
                },
                candidate_sample: {
                  incident_id: walkingInc2,
                  title: "Camera delivery gap at 14.5s",
                  start_s: 14.5,
                  end_s: 15.2,
                },
              },
            ],
          },
          domain_metrics: {
            degraded: [],
            matched: [
              {
                domain: "image",
                topic: "/camera/rgb/image_color",
                metric_name: "mean_intensity",
                unit: "0-255",
                baseline_value: 118.4,
                candidate_value: 112.1,
                delta: -6.3,
                baseline_status: "ok",
                candidate_status: "ok",
                status_degraded: false,
              },
            ],
          },
        },
      });
    }

    if (pathname.endsWith("/tf-qos")) {
      const isWalking = pathname.includes(walkingId);
      return route.fulfill({
        status: 200,
        json: {
          schema_version: 1,
          audit_schema_version: 1,
          dataset_id: isWalking ? walkingId : sittingId,
          analysis_id: isWalking ? walkingAnalysisId : sittingAnalysisId,
          bag_id: isWalking ? "walking_bag" : "sitting_bag",
          source_format: "rosbag1",
          tf_graph: {
            available: true,
            nodes: [
              { frame_id: "world", is_root: true, component_id: 0, in_degree: 0, out_degree: 1 },
              { frame_id: "kinect", is_root: false, component_id: 0, in_degree: 1, out_degree: 1 },
              {
                frame_id: "openni_rgb_optical_frame",
                is_root: false,
                component_id: 0,
                in_degree: 1,
                out_degree: 0,
              },
            ],
            edges: [
              {
                parent_frame: "world",
                child_frame: "kinect",
                kind: "dynamic",
                topics: ["/tf"],
                message_types: ["tf/msg/tfMessage"],
                sample_count: 3000,
                rate_hz: 100.0,
                p95_gap_ms: 11.2,
                max_gap_ms: 680.0,
                header_skew_p95_ms: 2.4,
                coverage_gap_count: 1,
                coverage_gaps: [{ start_s: 12.4, end_s: 13.08, gap_ms: 680.0 }],
                has_parent_conflict: false,
              },
              {
                parent_frame: "kinect",
                child_frame: "openni_rgb_optical_frame",
                kind: "static",
                topics: ["/tf_static"],
                message_types: ["tf2_msgs/msg/TFMessage"],
                sample_count: 1,
                rate_hz: null,
                p95_gap_ms: null,
                max_gap_ms: null,
                header_skew_p95_ms: null,
                coverage_gap_count: 0,
                coverage_gaps: [],
                has_parent_conflict: false,
              },
            ],
            roots: ["world"],
            component_count: 1,
            cycle_count: 0,
            parent_conflicts: [],
            reference_transform_topics: [],
            static_edge_count: 1,
            dynamic_edge_count: 1,
          },
          qos_audit: {
            applicability: "not_applicable",
            summary_label: "ROS 1 · DDS QoS not applicable",
            topics: [
              {
                topic: "/tf",
                message_types: ["tf/msg/tfMessage"],
                connection_count: 1,
                qos_parse_status: "not_applicable",
                profiles: [],
                latching: false,
                warning_count: 0,
              },
            ],
          },
          clock_audit: {
            has_clock_topic: false,
            clock_topic: null,
            sample_count: 0,
            epoch_count: 0,
            backward_jump_count: 0,
            rate_hz: null,
            mixed_header_stamp_topics: [],
          },
          findings: [
            {
              rule_id: "tf_coverage_gap",
              category: "tf",
              severity: "warn",
              applicability: "applicable",
              evidence_status: "observed",
              topic: "/tf",
              title: "TF coverage gap on world -> kinect",
              detail: "Observed 680 ms silence on dynamic TF edge.",
              observed_policy: null,
              expected_policy: null,
              limitations: "Lookup demand is not recorded in the bag.",
              recommended_check: "Inspect broadcaster CPU load around 12.4s.",
              start_s: 12.4,
              end_s: 13.08,
            },
          ],
          summary: {
            tf_frame_count: 3,
            tf_edge_count: 2,
            tf_component_count: 1,
            tf_warning_count: 1,
            qos_warning_count: 0,
            clock_warning_count: 0,
            total_warning_count: 1,
          },
        },
      });
    }

    if (pathname.endsWith("/interval")) {
      const isWalking = pathname.includes(walkingId);
      return route.fulfill({
        status: 200,
        json: {
          analysis_id: isWalking ? walkingAnalysisId : sittingAnalysisId,
          start_s: 0,
          end_s: 30,
          events: [],
          event_count: 0,
          events_truncated: false,
          series: [
            {
              topic: "/camera/rgb/image_color",
              field: "inter_message_gap_ms",
              unit: "ms",
              frame: "openni_rgb_optical_frame",
              points: [
                { t: 5, min: 30, max: 35, value: 33, count: 10 },
                { t: 14.5, min: 140, max: 140, value: 140, count: 1 },
              ],
            },
          ],
          series_count: 1,
          series_truncated: false,
          sampling: "240 buckets",
          previews: [],
          preview_policy: "Fixed samples",
        },
      });
    }

    if (pathname.includes(`/investigations/${walkingId}/incidents/${walkingInc2}`)) {
      return route.fulfill({
        status: 200,
        json: makeIncidentDetail(
          walkingInc2,
          walkingAnalysisId,
          "Camera delivery gap at 14.5s",
          14.5,
          15.2,
        ),
      });
    }

    if (pathname.includes(`/investigations/${walkingId}/incidents/${walkingInc1}`)) {
      return route.fulfill({
        status: 200,
        json: makeIncidentDetail(walkingInc1, walkingAnalysisId, "First walking gap", 2.0, 2.5),
      });
    }

    if (pathname.includes(`/investigations/${sittingId}/incidents/${sittingInc1}`)) {
      return route.fulfill({
        status: 200,
        json: makeIncidentDetail(sittingInc1, sittingAnalysisId, "Sitting gap", 5.0, 6.0),
      });
    }

    if (pathname.endsWith(`/investigations/${walkingId}/incidents`)) {
      return route.fulfill({
        status: 200,
        json: {
          analysis_id: walkingAnalysisId,
          incidents: [
            {
              incident_id: walkingInc1,
              title: "First walking gap",
              family: "recorded_gap",
              topics: ["/camera/rgb/image_color"],
              start_s: 2.0,
              end_s: 2.5,
              member_count: 1,
              explanation_status: "supported",
              severity: "warn",
            },
            {
              incident_id: walkingInc2,
              title: "Camera delivery gap at 14.5s",
              family: "recorded_gap",
              topics: ["/camera/rgb/image_color"],
              start_s: 14.5,
              end_s: 15.2,
              member_count: 1,
              explanation_status: "supported",
              severity: "warn",
            },
          ],
          total_count: 2,
          returned_count: 2,
          offset: 0,
          next_offset: null,
        },
      });
    }

    if (pathname.endsWith(`/investigations/${sittingId}/incidents`)) {
      return route.fulfill({
        status: 200,
        json: {
          analysis_id: sittingAnalysisId,
          incidents: [
            {
              incident_id: sittingInc1,
              title: "Sitting gap",
              family: "recorded_gap",
              topics: ["/camera/rgb/image_color"],
              start_s: 5.0,
              end_s: 6.0,
              member_count: 1,
              explanation_status: "supported",
              severity: "warn",
            },
          ],
          total_count: 1,
          returned_count: 1,
          offset: 0,
          next_offset: null,
        },
      });
    }

    if (pathname.endsWith(`/investigations/${walkingId}`)) {
      return route.fulfill({
        status: 200,
        json: makeBundleDetail(walkingId, "TUM RGB-D Walking", walkingAnalysisId, 2),
      });
    }

    if (pathname.endsWith(`/investigations/${sittingId}`)) {
      return route.fulfill({
        status: 200,
        json: makeBundleDetail(sittingId, "TUM RGB-D Sitting", sittingAnalysisId, 1),
      });
    }

    return route.fulfill({ status: 404, json: { detail: `Unhandled mock path ${pathname}` } });
  });
}

test("Corpus search, Compare presets, deep-link incident handoff, and TF/QoS audit work end-to-end", async ({
  page,
}) => {
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await mockTier1Api(page);

  await page.goto("/");
  await expect(page.getByRole("tab", { name: "Recording" })).toBeVisible();
  await expect(page.getByRole("tab", { name: "Corpus" })).toBeVisible();
  await expect(page.getByRole("tab", { name: "Compare" })).toBeVisible();

  // 1. Open Corpus Search, filter by recorded_gap chip, and deep-link to incident #2 on Walking.
  await page.getByRole("tab", { name: "Corpus" }).click();
  await expect(page.getByRole("heading", { name: /Corpus Search/i })).toBeVisible();
  await page.getByRole("button", { name: /recorded_gap/i }).click();
  await expect(page.getByText("Camera delivery gap at 14.5s")).toBeVisible();
  await page.getByRole("button", { name: /Open in Recording/i }).first().click();

  // Verify Recording tab opens on Walking with incident #2 selected (not auto-first incident #1).
  await expect(page.getByRole("tab", { name: "Recording" })).toHaveAttribute(
    "aria-selected",
    "true",
  );
  await expect(
    page
      .getByRole("article", { name: "Incident explanation" })
      .getByRole("heading", { name: "Camera delivery gap at 14.5s" }),
  ).toBeVisible();

  // 2. Expand TF Tree & QoS Audit inside Recording and verify ROS 1 neutral label + graph SVG + gap jump.
  await page.getByRole("button", { name: /TF tree, ROS 2 QoS/i }).click();
  await expect(page.getByText("ROS 1 · DDS QoS not applicable").first()).toBeVisible();
  await expect(page.getByRole("group", { name: /TF transform graph/i })).toBeVisible();
  await page.getByRole("button", { name: /Inspect TF edge world to kinect/i }).click();
  await page.getByRole("button", { name: /Jump to 12\.4/i }).click();

  // 3. Open Compare tab, verify curated preset, comparability warning, and Copy Markdown report.
  await page.getByRole("tab", { name: "Compare" }).click();
  await expect(page.getByRole("heading", { name: /Compare Recordings/i })).toBeVisible();
  await expect(page.getByText(/compare per-minute rates/i)).toBeVisible();
  await page.getByRole("button", { name: /Copy Markdown report/i }).click();
  await expect.poll(() => page.evaluate(() => window.__copiedMarkdown)).toContain(
    "TUM RGB-D Walking",
  );

  expect(errors).toEqual([]);
});

test("Tier 1 views stay responsive on 390px mobile viewport without page overflow", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await mockTier1Api(page);
  await page.goto("/");

  for (const tabName of ["Corpus", "Compare", "Recording"]) {
    await page.getByRole("tab", { name: tabName }).click();
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow).toBeLessThanOrEqual(2);
  }
});
