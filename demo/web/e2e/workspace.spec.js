import { expect, test } from "@playwright/test";

// Run against the read-only app with the prepared Room 4 and TUHH bundles.
test("guided investigations open the same evidence in the full tools", async ({
  page,
}) => {
  test.skip(
    !process.env.WORKBENCH_PUBLIC_E2E,
    "Requires the prepared public demo",
  );
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const writes = [];
  page.on("request", (req) => {
    if (req.url().includes("/api/") && req.method() !== "GET")
      writes.push(req.url());
  });
  await page.goto("/");
  const camera = page.getByRole("link", {
    name: "Open Camera image degradation",
  });
  const missed = page.getByRole("link", {
    name: "Open Missed localization failure",
  });
  await expect(camera).toBeVisible();
  await expect(missed).toBeVisible();
  const favorite = page.getByRole("button", {
    name: "Favorite TUM VI · Room 4",
  });
  await favorite.click();
  await page.getByRole("link", { name: "Favorites" }).click();
  await expect(page.locator(".entry")).toHaveCount(1);
  await page.reload();
  await expect(favorite).toHaveAttribute("aria-pressed", "true");
  await page.goBack();
  await camera.click();
  await expect(page.getByLabel("Inspect frame at 102.903 s")).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  await page.getByRole("button", { name: "cam1", exact: true }).click();
  await expect(page.locator(".reading")).toContainText("/cam1/image_raw");
  await page.locator(".frames button").last().click();
  const selected = page.locator(".frames button[aria-pressed=true] span");
  await expect(page.locator(".reading")).toContainText(
    await selected.innerText(),
  );
  const measurements = page.getByRole("table", {
    name: "Selected camera measurements",
  });
  await expect(
    measurements.locator("tbody tr").first().locator("td").first(),
  ).toHaveText(await page.locator(".trace b").first().innerText());
  await expect(page.locator(".titlebar")).toContainText(
    "51.73 ms, below the 75 ms limit",
  );
  const tip = page.getByRole("tooltip");
  const explain = (name) =>
    page.getByRole("button", { name: "Explain " + name, exact: true });
  await expect(measurements.getByRole("button")).toHaveCount(0);
  await explain("Frame interval").hover();
  await expect(tip).toContainText("Workbench setting");
  await expect(tip).toContainText("1.5 times");
  await page.keyboard.press("Escape");
  await expect(tip).toBeHidden();
  await expect(page.getByText(/The sampled cam0 image/)).toBeHidden();
  await page.getByLabel("Mean intensity time").press("ArrowLeft");
  await expect(
    page.getByRole("heading", { name: "Measurement bucket" }),
  ).toBeVisible();
  await expect(selected).toHaveCount(0);
  await page.getByRole("button", { name: "Open full recording" }).click();
  await expect(page.getByLabel("Reviewed examples")).toHaveValue(
    "image-usefulness",
  );
  await expect(
    page.getByRole("slider", { name: "Recorded time cursor" }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Workspace home" }).click();
  await page.keyboard.press("Control+k");
  await page.getByLabel("Search by name or signal").fill("missed");
  await page.keyboard.press("Enter");
  const time = page.getByRole("slider", { name: "Replay time" });
  await expect(time).toBeVisible();
  await expect(time).toHaveAttribute("aria-valuetext", "33.050 seconds");
  await expect(page.locator(".status")).toContainText("Position ≥ 0.400 m");
  await page.getByRole("button", { name: /Before second failure/ }).click();
  await expect(page.locator(".status")).toContainText("Nominal");
  await expect(page.locator(".status")).toContainText("Spread > 0.400 m");
  await page.getByRole("button", { name: /Peak position error/ }).click();
  await expect(time).toHaveAttribute("aria-valuetext", "34.550 seconds");
  await page.getByLabel("Previous sample", { exact: true }).click();
  await expect(time).toHaveAttribute("aria-valuetext", "34.533 seconds");
  const initial = await time.inputValue();
  await page.getByLabel("Next sample", { exact: true }).click();
  await expect(time).not.toHaveValue(initial);
  await page.getByRole("button", { name: /Second failure starts/ }).click();
  await expect(time).toHaveAttribute("aria-valuetext", /33\.05/);
  await page.keyboard.press("Tab");
  await explain("Position error").focus();
  await expect(tip).toContainText("TUHH rule");
  await page.keyboard.press("Escape");
  await explain("Particle spread").click();
  await expect(tip).toContainText("Tested in 21 runs");
  await expect(tip).toContainText("47%");
  await explain("Detector").click();
  await expect(tip).toContainText("0.424 m");
  await expect(tip).toContainText("0.130 m");
  await expect(tip).not.toContainText("47%");
  await expect(tip).toContainText("Workbench setting");
  await page.getByRole("button", { name: "Play replay" }).click();
  await expect(tip).toBeHidden();
  await page.getByRole("button", { name: "Pause replay" }).click();
  await page.getByRole("button", { name: "Segment", exact: true }).click();
  await page.getByRole("button", { name: "All localization events" }).click();
  await expect(page.locator(".investigation-case-title")).toContainText(
    /Missed.*33\.05/i,
  );
  await page.getByRole("button", { name: "Workspace home" }).click();
  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByRole("button", { name: "Open navigation" }).click();
  await page.getByRole("link", { name: "TUM VI", exact: true }).click();
  await expect(page.locator(".entry")).toHaveCount(1);
  await page.locator(".identity a").click();
  await missed.click();
  for (const width of [320, 390, 768, 1024]) {
    await page.setViewportSize({ width, height: 844 });
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    ).toBe(true);
  }
  await page.setViewportSize({ width: 320, height: 690 });
  const position = page.getByLabel("Position error time");
  await page.getByRole("button", { name: /Before second failure/ }).click();
  await expect(time).toHaveAttribute("aria-valuetext", "33.033 seconds");
  const chartTop = () =>
    position.evaluate((el) => el.getBoundingClientRect().top + window.scrollY);
  const before = await chartTop();
  await page.getByRole("button", { name: /Second failure starts/ }).click();
  await expect(time).toHaveAttribute("aria-valuetext", "33.050 seconds");
  expect(await chartTop()).toBe(before);
  await page.getByLabel("Restart replay").click();
  await position.scrollIntoViewIfNeeded();
  const rect = await position.boundingBox();
  const [start, end] = await position.evaluate((el) => [
    Number(el.min),
    Number(el.max),
  ]);
  await page.mouse.click(
    rect.x + 4 + ((rect.width - 8) * (32.45 - start)) / (end - start),
    rect.y + rect.height / 2,
  );
  await expect(time).toHaveAttribute("aria-valuetext", "32.450 seconds");
  await expect(page.locator(".status")).toContainText("Failure");
  await position.press("ArrowLeft");
  const previous = await position.getAttribute("aria-valuetext");
  await position.press("ArrowLeft");
  await expect(time).toHaveAttribute("aria-valuetext", "32.433 seconds");
  await expect(position).not.toHaveAttribute("aria-valuetext", previous);
  await page.goto("/?view=camera");
  await measurements
    .getByRole("button", { name: "Explain Frame interval" })
    .click();
  await expect(tip).toContainText("1.5 times");
  expect(errors).toEqual([]);
  expect(writes).toEqual([]);
});

test("Back and Forward restore the dataset for each analysis", async ({
  page,
}) => {
  test.skip(
    !process.env.WORKBENCH_PUBLIC_E2E,
    "Requires the prepared public demo",
  );
  await page.goto("/");
  const home = page.getByRole("button", { name: "Workspace home" });
  await page
    .getByRole("link", { name: "Open Camera image degradation" })
    .click();
  await page.getByRole("button", { name: "Open full recording" }).click();
  const reviewed = page.getByLabel("Reviewed examples");
  await expect(reviewed).toHaveValue("image-usefulness");
  await home.click();
  await page
    .getByRole("main")
    .getByRole("button", { name: "TUHH · Warehouse", exact: true })
    .click();
  await expect(page.getByRole("tab", { name: "Localization" })).toHaveAttribute(
    "aria-selected",
    "true",
  );
  await page.goBack();
  await expect(
    page.getByRole("heading", { name: /Dataset catalog/ }),
  ).toBeVisible();
  await page.goBack();
  await expect(reviewed).toHaveValue("image-usefulness");
  await page.goForward();
  await expect(
    page.getByRole("heading", { name: /Dataset catalog/ }),
  ).toBeVisible();
  await page.goForward();
  await expect(page.locator(".investigation-case-title")).toBeVisible();
  await home.click();
  await page.getByRole("link", { name: "Recording tools" }).click();
  await expect(
    page.getByRole("slider", { name: "Recorded time cursor" }),
  ).toBeVisible();
});

test("loading both investigations keeps the mobile catalog in place", async ({
  page,
}) => {
  test.skip(
    !process.env.WORKBENCH_PUBLIC_E2E,
    "Requires the prepared public demo",
  );
  await page.setViewportSize({ width: 390, height: 844 });
  let release;
  const waiting = new Promise((resolve) => {
    release = resolve;
  });
  await page.route(
    /api\/(investigations\/tum_vi_room4_512|localization\/evaluation)/,
    async (route) => {
      await waiting;
      await route.continue();
    },
  );
  await page.goto("/", { waitUntil: "domcontentloaded" });
  const catalog = page.locator(".catalog");
  await expect(page.locator(".skeleton")).toHaveCount(2);
  await page.evaluate(() => document.fonts.ready);
  const before = await catalog.boundingBox();
  release();
  await expect(page.locator("a.recommendation")).toHaveCount(2);
  expect((await catalog.boundingBox()).y).toBeCloseTo(before.y, 0);
});

test.describe("Workspace controls", () => {
  test.beforeEach(async ({ page }) => {
    // Exercise the controls in CI without requiring any recording bundles.
    const datasets = Array.from({ length: 18 }, (_, i) => ({
      dataset_id: "recording-" + i,
      name: "Field run " + i,
      source: "public_dataset",
      capabilities: {
        recordings: "ready",
        localization: "unsupported",
        health: "unsupported",
      },
    }));
    await page.route("**/api/**", (route) => {
      const path = new URL(route.request().url()).pathname;
      if (path === "/api/health")
        return route.fulfill({
          json: {
            status: "ready",
            mode: "offline",
            public_demo: true,
            read_only: true,
          },
        });
      if (path === "/api/datasets")
        return route.fulfill({
          json: { default_dataset_id: datasets[0].dataset_id, datasets },
        });
      return route.fulfill({ status: 404, json: {} });
    });
    await page.goto("/");
    await expect(
      page.getByRole("heading", { name: /Dataset catalog/ }),
    ).toBeVisible();
  });

  test("dismissing the mobile drawer keeps the catalog scroll position", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 390, height: 640 });
    await page
      .getByRole("button", { name: "Field run 16", exact: true })
      .scrollIntoViewIfNeeded();
    const before = await page.evaluate(() => window.scrollY);
    expect(before).toBeGreaterThan(0);
    const toggle = page.getByRole("button", { name: "Open navigation" });
    await toggle.click();
    await page
      .getByRole("button", { name: "Close menu" })
      .click({ position: { x: 340, y: 270 } });
    await expect(
      page.getByRole("navigation", { name: "Workspace" }),
    ).toBeHidden();
    expect(await page.evaluate(() => window.scrollY)).toBe(before);
    await expect(toggle).toBeFocused();
  });

  test("Help keeps keyboard focus and restores it on Escape", async ({
    page,
  }) => {
    const help = page.getByRole("button", { name: "Workspace help" });
    await help.press("Enter");
    const modal = page.getByRole("dialog", { name: "About this workspace" });
    await expect(modal).toBeVisible();
    await page.keyboard.press("Tab");
    await expect(
      modal.getByRole("button", { name: "Close dialog" }),
    ).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(help).toBeFocused();
  });

  test("the search shortcut accepts typing immediately from Help", async ({
    page,
  }) => {
    await page.getByRole("button", { name: "Workspace help" }).click();
    await expect(
      page.getByRole("heading", { name: "About this workspace" }),
    ).toBeVisible();
    await page.keyboard.press("Control+k");
    const search = page.getByLabel("Search by name or signal");
    await expect(search).toBeFocused({ timeout: 1500 });
    await page.keyboard.type("run 16");
    await expect(
      page.getByRole("dialog").getByRole("button", { name: "Field run 16" }),
    ).toBeVisible();
  });
});

test("phone event picker and keyboard cursor follow the selected evidence", async ({
  page,
}) => {
  test.skip(
    !process.env.WORKBENCH_PUBLIC_E2E,
    "Requires the prepared public demo",
  );
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  await page
    .getByRole("link", { name: "Open Missed localization failure" })
    .click();
  await page.getByRole("button", { name: "All localization events" }).click();
  const picker = page.getByRole("combobox", { name: "Jump to event" });
  const heading = page.locator(".investigation-case-title");
  await expect(heading).toContainText(/Missed.*33.05/);
  const initial = await picker.inputValue();
  await picker.selectOption({ index: 0 });
  await expect(heading).not.toContainText(/Missed.*33.05/);
  await picker.selectOption(initial);
  await expect(heading).toContainText(/Missed.*33.05/);
  await page.getByRole("button", { name: "Workspace home" }).click();
  await page
    .getByRole("button", { name: "TUM VI · Room 4", exact: true })
    .click();
  const plot = page.locator(".recording-plot").first();
  const value = plot.locator(".signal-reading");
  await expect(value).toBeVisible();
  const cursor = page.getByRole("slider", { name: "Recorded time cursor" });
  await cursor.press("Home");
  const time = await cursor.getAttribute("aria-valuetext");
  await cursor.press("ArrowRight");
  await expect(cursor).not.toHaveAttribute("aria-valuetext", time);
  const svg = plot.locator("svg");
  await expect
    .poll(() =>
      svg.evaluate((el) => Math.abs(el.clientWidth - el.viewBox.baseVal.width)),
    )
    .toBeLessThan(1);
});
