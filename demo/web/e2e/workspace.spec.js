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
  const initial = await time.inputValue();
  await page.getByLabel("Next sample", { exact: true }).click();
  await expect(time).not.toHaveValue(initial);
  await page.getByRole("button", { name: /Selected failure/ }).click();
  await expect(time).toHaveAttribute("aria-valuetext", /33\.05/);
  await page.getByRole("button", { name: "Play replay" }).click();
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
