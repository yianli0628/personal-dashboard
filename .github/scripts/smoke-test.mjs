import { chromium } from "playwright";

const siteUrl = process.env.SITE_URL;
if (!siteUrl) throw new Error("SITE_URL was not provided");

const browser = await chromium.launch({ headless: true });
const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
const pageErrors = [];

page.on("pageerror", error => pageErrors.push(error.message));

try {
  const response = await page.goto(siteUrl, { waitUntil: "domcontentloaded", timeout: 60000 });
  if (!response?.ok()) {
    throw new Error(`Homepage returned HTTP ${response?.status() ?? "no response"}`);
  }

  const dataUrl = new URL("data.json", siteUrl).toString();
  const dataResponse = await page.request.get(dataUrl, { timeout: 30000 });
  if (!dataResponse.ok()) throw new Error(`data.json returned HTTP ${dataResponse.status()}`);

  const data = await dataResponse.json();
  if (!data.generated_at || !data.market || !data.gold || !data.news) {
    throw new Error("data.json is missing required dashboard fields");
  }

  await page.waitForFunction(() => {
    const status = document.querySelector("#status")?.textContent ?? "";
    return status && !status.includes("正在讀取") && !status.includes("重新讀取");
  }, { timeout: 30000 });

  for (const selector of ["#stock", "#index", "#goldUsd", "#worldNews", "#twNews", "#techNews", "#aiOverview"]) {
    if (!(await page.locator(selector).count())) throw new Error(`Missing dashboard element: ${selector}`);
  }

  const stockValue = (await page.locator("#stock").innerText()).trim();
  if (!stockValue || stockValue === "—") throw new Error("Taiwan stock value did not render");

  const firstStock = page.locator(".stock-tile[data-code]").first();
  if (await firstStock.count()) {
    await firstStock.click();
    if (!(await firstStock.evaluate(el => el.classList.contains("selected")))) {
      throw new Error("Stock selection interaction did not update the selected state");
    }
  }

  await page.locator('.layer-nav a[href="#aiAnalysis"]').click();
  await page.locator("#aiAnalysis").waitFor({state:"visible"});
  await page.locator('.layer-nav a[href="#marketHome"]').click();
  await page.locator("#marketHome").waitFor({state:"visible"});
  const refresh = page.locator("#refreshBtn");
  await refresh.click();
  await page.waitForFunction(() => !document.querySelector("#refreshBtn")?.disabled, { timeout: 30000 });

  // Check source-date and retrieval-time labels next to each formal closing quote.
  const verifyQuoteMeta = async () => {
    const metas = page.locator("#stockSourceTime, #indexSourceTime, #watchlist .stock-tile[data-code] .quote-meta");
    const expected = 2 + await page.locator("#watchlist .stock-tile[data-code]").count();
    if (await metas.count() !== expected) throw new Error("Missing per-card source/time label");
    for (const meta of await metas.all()) {
      if (!(await meta.isVisible())) throw new Error("Quote source/time label is hidden");
      const label = await meta.innerText();
      if (!label.includes("證交所") || !label.includes("資料抓取：")) throw new Error("Quote source/time label is incomplete: " + label);
      if (!label.includes("收盤日期待確認") && !/\d{4}\/\d{2}\/\d{2} 收盤/.test(label)) throw new Error("Closing date label has invalid format: " + label);
      if (!(await meta.evaluate(el => el.scrollWidth <= el.clientWidth + 1))) throw new Error("Quote source/time label overflows its card");
    }
  };
  await verifyQuoteMeta();
  await page.setViewportSize({ width: 390, height: 844 });
  await verifyQuoteMeta();

  // Guard the entire layout, not just individual cards: an encoded RSS error can be thousands of pixels wide.
  const assertNoHorizontalOverflow = async (target, context) => {
    const dims = await target.evaluate(() => ({
      viewport: document.documentElement.clientWidth,
      page: document.documentElement.scrollWidth,
      body: document.body.scrollWidth,
      scale: window.visualViewport?.scale ?? 1
    }));
    if (dims.page > dims.viewport + 1 || dims.body > dims.viewport + 1 || dims.scale < .99) {
      throw new Error(context + " horizontally overflows: " + JSON.stringify(dims));
    }
    return dims;
  };
  await page.setViewportSize({ width: 1440, height: 1000 });
  await assertNoHorizontalOverflow(page, "Desktop");

  // A realistic iPhone-sized touch viewport, with a deterministic, extra-long RSS URL fixture.
  const mobileContext = await browser.newContext({
    viewport: { width: 390, height: 844 }, screen: { width: 390, height: 844 },
    isMobile: true, hasTouch: true, deviceScaleFactor: 3
  });
  const mobile = await mobileContext.newPage();
  mobile.on("pageerror", error => pageErrors.push(error.message));
  const longWarning = "Google News RSS unavailable: https://news.google.com/rss/search?q=" + "%E5%9C%8B".repeat(300) + " (503); fallback used";
  const fixture = { ...data, source_health: { ...data.source_health, warnings: [longWarning] } };
  await mobile.route(url => url.pathname.endsWith("/data.json"), route => route.fulfill({ json: fixture }));
  await mobile.goto(siteUrl, {waitUntil:"domcontentloaded", timeout:60000});
  await mobile.locator("#sourceDiagnostics").waitFor({state:"visible",timeout:30000});
  const diagnostics = mobile.locator("#sourceDiagnostics");
  if (await diagnostics.evaluate(el => el.open)) throw new Error("Technical diagnostics must be collapsed by default");
  if ((await mobile.locator("#updated").innerText()).includes(longWarning)) throw new Error("Long raw URL leaked into summary");
  const mobileDims = await assertNoHorizontalOverflow(mobile, "Mobile collapsed diagnostics");
  await diagnostics.locator("summary").click();
  if (!(await diagnostics.evaluate(el => el.open))) throw new Error("Diagnostic disclosure failed");
  if (!(await mobile.locator("#sourceDiagnosticList").innerText()).includes(longWarning)) throw new Error("Full diagnostic was not preserved");
  await assertNoHorizontalOverflow(mobile, "Mobile expanded diagnostics");
  for (const id of ["deepAnalysis","aiAnalysis","marketHome"]) {
    await mobile.locator('.layer-nav a[href="#' + id + '"]').click();
    await mobile.locator("#"+id).waitFor({state:"visible"});
    await mobile.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    await assertNoHorizontalOverflow(mobile, "Mobile " + id);
  }
  await mobileContext.close();

  if (pageErrors.length) throw new Error("Browser JavaScript errors: " + pageErrors.join(" | "));

  console.log(JSON.stringify({
    result: "passed",
    site: siteUrl,
    data_generated_at: data.generated_at,
    stock_value: stockValue,
    stock_selection: "passed",
    manual_refresh: "passed",
    quote_source_time_desktop_and_mobile: "passed",
    full_page_mobile_overflow_long_error_fixture: "passed",
    mobile_viewport: mobileDims,
    browser_page_errors: pageErrors.length
  }, null, 2));
} finally {
  await browser.close();
}
