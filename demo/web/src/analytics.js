const MEASUREMENT_ID = "G-6GEFY7B3VR";

export function startAnalytics() {
  if (window.location.origin !== "https://ros.mikeyh.com" || window.gtag) return;

  window.dataLayer = window.dataLayer || [];
  window.gtag = function () {
    window.dataLayer.push(arguments);
  };
  window.gtag("js", new Date());
  // Let GA4 send the initial page view once, without recording deep-link parameters.
  window.gtag("config", MEASUREMENT_ID, {
    page_location: window.location.origin + window.location.pathname,
    allow_google_signals: false,
    allow_ad_personalization_signals: false,
  });

  const script = document.createElement("script");
  script.async = true;
  script.src = `https://www.googletagmanager.com/gtag/js?id=${MEASUREMENT_ID}`;
  document.head.appendChild(script);
}
