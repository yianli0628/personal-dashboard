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
  // Test live-click behavior deterministically without making paid/real upstream requests on every deployment.
  const origin=new URL(siteUrl).origin;
  const apiUrl="https://lcy-market-quotes-api.fruitylens64.chatgpt.site/api/quotes";
  const sampleTime=new Date().toISOString();
  const testClose=Number(data.market.stock.close)+1;
  const manualFixture={schema_version:1,checked_at:sampleTime,successful:["TWSE daily","TWSE index","gold","FX","Yahoo TSM","TAIFEX"],errors:[],cached:false,
    market:{...data.market,stock:{...data.market.stock,close:testClose},date:data.market.date,updated_at:sampleTime,index_updated_at:sampleTime,watchlist:(data.market.watchlist||[]).map(x=>({...x,date:data.market.date,updated_at:sampleTime}))},
    gold:{...data.gold,usd_oz:Number(data.gold.usd_oz)+1,updated_at:sampleTime,checked_at:sampleTime}
  };
  let calls=0;
  await page.route(apiUrl,route=>{calls++;return route.fulfill({json:manualFixture,headers:{"Access-Control-Allow-Origin":origin}});});
  await page.route(url=>url.origin===origin&&url.pathname.endsWith("/data.json"),route=>route.fulfill({json:data}));
  const refresh = page.locator("#refreshBtn");
  await refresh.click();
  await page.waitForFunction(() => !document.querySelector("#refreshBtn")?.disabled, { timeout: 30000 });
  if(calls!==1)throw new Error("Manual refresh did not query the market API exactly once");
  if(!(await page.locator("#manualQuoteStatus").innerText()).includes("已重新查詢行情來源"))throw new Error("Manual refresh status missing");
  const currentClose=await page.locator("#stock").innerText();
  if(Number(currentClose.replace(/[, ]/g,""))!==testClose)throw new Error("Fresh market quote did not render");
  await page.evaluate(()=>loadData());
  if(Number((await page.locator("#stock").innerText()).replace(/[, ]/g,""))!==testClose)throw new Error("Scheduled snapshot overwrote a fresher manual quote");
  if(calls!==1)throw new Error("Routine snapshot polling called the live API");
  await page.unroute(apiUrl);
  await page.route(apiUrl,route=>route.fulfill({status:503,json:{error:"simulated upstream failure"},headers:{"Access-Control-Allow-Origin":origin}}));
  await refresh.click();
  await page.waitForFunction(() => !document.querySelector("#refreshBtn")?.disabled,{timeout:30000});
  if(!(await page.locator("#manualQuoteStatus").innerText()).includes("查詢失敗")||Number((await page.locator("#stock").innerText()).replace(/[, ]/g,""))!==testClose)throw new Error("Manual refresh failure did not retain valid quote");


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
  const verifyHotNews = async (target, expectedCount = null) => {
    await target.locator("#hotNewsSection").waitFor({state:"visible"});
    const result = await target.locator("#hotNews li[data-category]").evaluateAll(rows => rows.map(row=>({
      cat:row.dataset.category, published:Number(row.dataset.published),
      link:row.querySelector("a")?.href, title:row.querySelector("a")?.textContent,
      meta:row.querySelector(".news-meta")?.textContent
    })));
    if(result.length>5 || (expectedCount!==null && result.length!==expectedCount)) throw new Error("Hot news count is wrong: "+result.length);
    if(new Set(result.map(x=>x.link)).size!==result.length || new Set(result.map(x=>x.title)).size!==result.length) throw new Error("Duplicate hot news");
    if(result.some((x,i)=>!x.link?.startsWith("https://")||!x.title||!x.meta?.includes("台灣時間")||!Number.isFinite(x.published)||(i>0&&x.published>result[i-1].published))) throw new Error("Hot news source/time/order invalid");
    return result;
  };
  await verifyHotNews(page);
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
  const sample=(title,path,published)=>({title,source:"測試媒體",link:"https://example.com/"+path,published});
  const fixtureNews={...data.news,
    world:[sample("國際焦點","world1","2027-01-02 09:10 UTC"),sample("重複焦點","shared","2027-01-02 09:00 UTC"),sample("國際其他","world2","2027-01-02 08:50 UTC")],
    taiwan:[sample("重複焦點","shared","2027-01-02 09:00 UTC"),sample("台灣焦點","taiwan1","2027-01-02 08:40 UTC")],
    technology:[sample("科技焦點","tech1","2027-01-02 09:20 UTC"),sample("科技次焦點","tech2","2027-01-02 09:15 UTC"),sample("科技其他","tech3","2027-01-02 08:30 UTC")]
  };
  const fixture = { ...data, news:fixtureNews, source_health: { ...data.source_health, warnings: [longWarning] } };
  await mobile.route(url => url.pathname.endsWith("/data.json"), route => route.fulfill({ json: fixture }));
  await mobile.goto(siteUrl, {waitUntil:"domcontentloaded", timeout:60000});
  await mobile.locator("#sourceDiagnostics").waitFor({state:"visible",timeout:30000});
  const diagnostics = mobile.locator("#sourceDiagnostics");
  if (await diagnostics.evaluate(el => el.open)) throw new Error("Technical diagnostics must be collapsed by default");
  if ((await mobile.locator("#updated").innerText()).includes(longWarning)) throw new Error("Long raw URL leaked into summary");
  const mobileHot=await verifyHotNews(mobile,5);
  if(new Set(mobileHot.map(x=>x.cat)).size!==3)throw new Error("Hot news must cover all available categories");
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
  await mobile.route(apiUrl,route=>route.fulfill({json:manualFixture,headers:{"Access-Control-Allow-Origin":origin}}));
  await mobile.locator("#refreshBtn").click();
  await mobile.waitForFunction(()=>!document.querySelector("#refreshBtn")?.disabled,{timeout:30000});
  if(!(await mobile.locator("#manualQuoteStatus").innerText()).includes("已重新查詢行情來源"))throw new Error("Mobile manual quote refresh failed");
  if(Number((await mobile.locator("#stock").innerText()).replace(/[, ]/g,""))!==testClose)throw new Error("Mobile fresh quote missing");
  await assertNoHorizontalOverflow(mobile,"Mobile manual quote status");
  await mobileContext.close();

  if (pageErrors.length) throw new Error("Browser JavaScript errors: " + pageErrors.join(" | "));

  console.log(JSON.stringify({
    result: "passed",
    site: siteUrl,
    data_generated_at: data.generated_at,
    stock_value: stockValue,
    stock_selection: "passed",
    manual_refresh: "passed",
    live_api_manual_success_failure_and_polling: "passed",
    manual_live_mobile: "passed",
    quote_source_time_desktop_and_mobile: "passed",
    hot_news_desktop_and_mobile: "passed",
    full_page_mobile_overflow_long_error_fixture: "passed",
    mobile_viewport: mobileDims,
    browser_page_errors: pageErrors.length
  }, null, 2));
} finally {
  await browser.close();
}
