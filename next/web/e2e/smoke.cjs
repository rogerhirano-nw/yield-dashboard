// Browser smoke test: open every view of the built app against a running API
// (CI: tests/next_fixture.py database) and fail on a JavaScript error, a
// failed /api call, or a view that renders next to nothing.
//   BASE=http://127.0.0.1:8000 node e2e/smoke.cjs
const { chromium } = require("playwright");

const BASE = process.env.BASE || "http://127.0.0.1:8000";
const VIEWS = ["", "?view=magnite", "?view=magnite&sub=dsp", "?view=magnite&sub=site", "?view=site", "?view=pubmatic", "?view=opensincera",
  "?view=tools", "?view=configure"];

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1400, height: 900 } });
  const problems = [];
  page.on("pageerror", (e) => problems.push(`JS error: ${e.message}`));
  page.on("response", (r) => {
    if (r.url().includes("/api/") && r.status() >= 400) problems.push(`${r.status()} ${r.url()}`);
  });
  for (const v of VIEWS) {
    const before = problems.length;
    await page.goto(`${BASE}/${v}`, { waitUntil: "networkidle" });
    await page.waitForTimeout(300);
    const text = (await page.locator("main").first().innerText().catch(() => "")).trim();
    if (text.length < 80) problems.push(`${v || "campaigns"}: renders only ${text.length} characters`);
    if (/Loading…\s*$/.test(text)) problems.push(`${v || "campaigns"}: stuck on Loading…`);
    console.log(`${problems.length === before ? "ok  " : "FAIL"} ${v || "?view=campaigns"} (${text.length} chars)`);
  }
  // Open the first Direct line's drawer: it loads its detail on demand.
  await page.goto(`${BASE}/`, { waitUntil: "networkidle" });
  const row = page.locator("details summary").first();
  if (await row.count()) {
    await row.click();
    await page.waitForLoadState("networkidle");
    console.log("ok   drawer opened");
  } else {
    problems.push("campaigns: no table rows");
  }
  await browser.close();
  if (problems.length) {
    console.error("\n" + problems.join("\n"));
    process.exit(1);
  }
})();
