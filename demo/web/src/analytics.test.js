// @vitest-environment-options {"url":"https://ros.mikeyh.com/?dataset=example&incident=123"}
import { expect, it } from "vitest";
import { startAnalytics } from "./analytics";

it("queues one GA4 page view without recording parameters across repeated starts", () => {
  startAnalytics();
  startAnalytics();

  const tags = document.querySelectorAll('script[src^="https://www.googletagmanager.com/"]');
  expect(tags).toHaveLength(1);
  expect(tags[0].src).toBe("https://www.googletagmanager.com/gtag/js?id=G-6GEFY7B3VR");
  expect(tags[0].async).toBe(true);
  expect(window.dataLayer.map((command) => [...command])).toEqual([
    ["js", expect.any(Date)],
    ["config", "G-6GEFY7B3VR", expect.objectContaining({
      page_location: "https://ros.mikeyh.com/",
    })],
  ]);
});
