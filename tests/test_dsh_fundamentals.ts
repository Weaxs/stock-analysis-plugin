import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createDashboard } from "../dashboard/handler.js";
import { writeWatchlist } from "../dashboard/watchlist-store.js";

const home = mkdtempSync(join(tmpdir(), "dashboard-fundamentals-"));
const watchlistFile = join(home, "watchlist.json");
writeWatchlist(watchlistFile, ["AAPL", "sh600519", "sz600519", "sh000001", "005930.KS"]);
let klineOverride: string | undefined;
let mixedCurrencies = false;
const handler = createDashboard({
  watchlistFile,
  async runPy(script, args) {
    if (args[0] === "kline") return klineOverride ?? JSON.stringify(["2026-03-20","2026-03-23"].map(date =>
      ({date,open:10,high:11,low:9,close:10,adjusted:"none",source:"fixture"})));
    if (args[0] === "announcements") return JSON.stringify({source:"sec_edgar", truncated:true, announcements:[
      {date:"2026-03-20", title:"After hours", acceptance_datetime:"2026-03-20T20:15:00Z", session_date:"2026-03-23", document_url:"https://www.sec.gov/Archives/test.htm"},
      {date:"2026-03-21", title:"Weekend", filing_url:"javascript:alert(1)"},
      {date:"2026-03-24", title:"Pending"},
      {date:"2026-03-23", title:"Beyond calendar", published_at:"2026-03-23T17:30:00+08:00"},
    ]});
    if (args[0] === "stock_info") return JSON.stringify({ sector:"Technology", industry:"Consumer Electronics", description:"private" });
    if (args[0] === "resolve_stock_sectors" && args[1] === "600519") return JSON.stringify({ sectors:[
      {board_type:"concept",name:"贵州板块",source:"efinance"},
      {board_type:"industry",name:"食品饮料",source:"eastmoney"},
    ]});
    const flag = (name: string) => args[args.indexOf(name) + 1];
    if (args[0] === "earnings_calendar") {
      assert.equal(script, "value_data.py");
      if (flag("--symbol") === "600519") {
        const report_date = flag("--report-date");
        assert.match(report_date, /^\d{4}-(03-31|06-30|09-30|12-31)$/);
        return JSON.stringify({ source: "eastmoney", report_date, disclosures: [{ actual_date: report_date, scheduled_date: "2000-01-01" }] });
      }
      assert.equal(flag("--symbol"), "AAPL");
      return JSON.stringify({ source: "yfinance", disclosures: [{ scheduled_date: "2027-03-01", confirmation: "provider_only" }] });
    }
    if (args[0] === "dividends") {
      assert.equal(script, "value_data.py");
      assert.equal(flag("--mode"), "calendar");
      if (flag("--symbol") === "600519") return '{"error":"private provider detail"}';
      return JSON.stringify({ source: "yfinance", as_of: "2027-02-14", calendar: [], upcoming: [
        { ex_date: "2027-02-14", payment_date: "2027-02-20" },
        { ex_date: "2027-02-01", payment_date: "2027-02-15" },
      ] });
    }
    if (args[0] === "valuation_history") {
      assert.equal(script, "value_data.py");
      assert.deepEqual(args, ["valuation_history", "AAPL", "--years", "5"]);
      return JSON.stringify({
        source: "sec_companyfacts+yfinance", sampling: "weekly", share_basis: "weighted_diluted_shares", history: [{ date: "2024-03-01", pb: 3 }],
        metrics: {
          pe_ttm: { current: -10, percentile: null, samples: 0, bands: {} },
          pb: { current: 3, percentile: 82.6, samples: 155, bands: { "10": 1, "25": 1.5, "50": 2, "75": 2.8, "90": 4 }, window_start: "2021-03-01", window_end: "2024-03-01" },
        },
      });
    }
    if (args[0] === "financials") {
      assert.equal(script, "stock_data.py");
      assert.deepEqual(args, ["financials", "AAPL", "--periods", "5", "--annual"]);
      return JSON.stringify({
        roe: 0.9, gross_margin: 0.5, currency: "USD",
        periods: [
          { period_end: "2025-09-30 00:00:00", net_income: 132175000000, gross_margin: 12, net_profit_margin: 0 },
          { period_end: "2023-09-30", currency: mixedCurrencies ? "HKD" : "USD", net_income: -25000000, gross_margin: null, net_profit_margin: -5 },
          { period_end: "2022-09-30", gross_margin: 10, net_profit_margin: 2 },
        ],
      });
    }
    throw new Error("unexpected " + args);
  },
});
const request = (symbol: string, view: string, method = "GET") => handler.api("/api/fundamentals", method, new URLSearchParams({ symbol, view }), async () => "");
try {
  assert.deepEqual((await request("sh600519","sector")).value, {name:"食品饮料", kind:"行业", source:"eastmoney"});
  assert.equal((await request("sz600519","sector")).status, 400, "a nondefault prefix must not resolve to another listing");
  assert.equal((await request("sz600519","notices")).status, 400);
  assert.equal((await request("005930.KS","sector")).status, 200);
  assert.deepEqual((await request("AAPL","sector")).value, {name:"Technology", kind:"行业", source:"yfinance"});
  assert.equal((await request("MSFT","sector")).status,404);
  const chart = await request("AAPL","notices");
  assert.equal(chart.status,200);
  const { notices, bars, warnings } = chart.value as any;
  assert.equal(bars.length,2);
  assert.deepEqual(notices.map((n:any)=>n.barDate),["2026-03-23","2026-03-23",null,null]);
  assert.equal(notices[0].url,"https://www.sec.gov/Archives/test.htm");
  assert.equal(notices[1].url,null);
  assert.match(warnings.join(" "),/截断/);
  assert.match(warnings.join(" "),/交易日历/);
  klineOverride = JSON.stringify([bars[0], { ...bars[1], date:"2026-03-25" }]);
  const gap = (await request("AAPL","notices")).value as any;
  assert.equal(gap.notices[0].barDate, null, "a known session must not move to the next candle");
  assert.equal(gap.notices[0].sessionDate, "2026-03-23");
  assert.equal(gap.notices[1].barDate, "2026-03-25", "date-only fallback can use the next candle");
  for (klineOverride of ["[]", "[null]", '[{"date":"2026-03-20"}]', '{"error":"private"}', "bad JSON"]) {
    const partial = await request("AAPL","notices");
    assert.equal(partial.status, 200);
    const value = partial.value as any;
    assert.deepEqual(value.bars, []);
    assert.equal(value.notices[0].url, notices[0].url);
    assert(value.notices.every((n: any) => n.barDate === null));
    assert.match(value.warnings.join(" "), /日 K/);
    assert.doesNotMatch(JSON.stringify(value), /private/);
  }
  klineOverride = undefined;
  const calendar = await request("AAPL", "calendar");
  assert.equal(calendar.status, 200);
  assert.deepEqual((calendar.value as { events: {date:string}[] }).events.map(e => e.date), ["2027-02-14", "2027-02-15", "2027-02-20", "2027-03-01"]);
  assert.match(JSON.stringify(calendar.value), /待核实/);
  const cn = JSON.stringify((await request("sh600519", "calendar")).value);
  assert.match(cn, /已披露/);
  assert.match(cn, /分红日历暂不可用/);
  assert.doesNotMatch(cn, /2000-01-01|private provider/);
  assert.match(JSON.stringify((await request("005930.KS", "calendar")).value), /不支持/);
  assert.notEqual((await request("sh000001", "calendar")).status, 200);
  assert.notEqual((await request("MSFT", "calendar")).status, 200);
  assert.equal((await request("AAPL", "calendar", "POST")).status, 405);
  assert.equal((await request("AAPL", "unknown")).status, 400);
  const valuation = await request("AAPL", "valuation");
  assert.equal(valuation.status, 200);
  assert.match(JSON.stringify(valuation.value), /weighted_diluted_shares/);
  assert.match(JSON.stringify(valuation.value), /"percentile":82.6/);
  assert.match(JSON.stringify(valuation.value), /"percentile":null/);
  assert.doesNotMatch(JSON.stringify(valuation.value), /"history":/);
  assert.equal((await request("005930.KS", "valuation")).status, 400);
  const financials = await request("AAPL", "financials");
  assert.equal(financials.status, 200);
  const data = financials.value as { periods: {date: string; net_profit_margin: number | null}[] };
  assert.deepEqual(data.periods.map(row => row.date), ["2022-09-30", "2023-09-30", "2024", "2025-09-30"]);
  assert.deepEqual(data.periods.map(row => row.net_profit_margin), [2, -5, null, 0]);
  assert.match(JSON.stringify(data), /"net_income":132175000000/);
  assert.match(JSON.stringify(data), /"currency":"USD"/);
  assert.doesNotMatch(JSON.stringify(data), /0\.9|0\.5/);
  mixedCurrencies = true;
  const mixed = await request("AAPL", "financials");
  assert.match(JSON.stringify(mixed.value), /币种缺失或不一致/);
  assert.doesNotMatch(JSON.stringify(mixed.value), /132175000000|-25000000/);
  mixedCurrencies = false;
  if (process.argv.includes("--browser")) {
    const { chromium } = await import("playwright-core");
    const { build } = await import("esbuild");
    const bundle = await build({ entryPoints: ["dashboard/web/fundamentals.ts"], bundle: true, write: false, globalName: "dashboard" });
    const browser = await chromium.launch({ channel: "chrome" });
    try {
      const page = await browser.newPage({ viewport: { width: 320, height: 560 } });
      page.setDefaultTimeout(3000);
      await page.route("http://dashboard.local/**", async route => {
        const url = new URL(route.request().url());
        if (url.pathname === "/") return route.fulfill({ contentType: "text/html", body: '<!doctype html><body><div class="app">行情主页</div></body>' });
        const result = await handler.api(url.pathname, "GET", url.searchParams, async () => "");
        await route.fulfill({ status: result.status, json: result.value });
      });
      await page.goto("http://dashboard.local/");
      await page.addStyleTag({ path: "dashboard/web/style.css" });
      await page.addScriptTag({ content: bundle.outputFiles[0].text + '\ndashboard.showFundamentals("AAPL");' });
      const subpage = page.getByRole("region", { name: /(?:^| )AAPL · 财务与日历$/ });
      await subpage.getByText("除权除息", { exact: true }).waitFor();
      assert.equal(await page.locator(".app").isHidden(), true, "main dashboard hides while fundamentals subpage is open");
      await subpage.getByText("派息日").first().waitFor();
      await subpage.getByText("估值分位").click();
      await subpage.getByText(/82.6%/).waitFor();
      await subpage.getByText(/加权平均稀释股数/).waitFor();
      await subpage.getByText(/分位不可用/).waitFor();
      await subpage.getByText("财务趋势").click();
      await subpage.getByText(/2024—/).first().waitFor();
      assert.match(await subpage.innerText(), /缺失/);
      assert.match(await subpage.innerText(), /USD/);
      assert.equal(await subpage.locator('svg line[stroke="currentColor"]').count(), 1, "missing years break the line");
      assert.ok(await subpage.locator(".fin-labels strong").evaluateAll(labels =>
        labels.every(label => label.getBoundingClientRect().height < 23)), "compact values on mobile");
      assert.equal(
        await subpage.locator(".fin-tabs button").first().evaluate(el => getComputedStyle(el).minWidth),
        "0px",
        "mobile @media rule overrides desktop tab min-width",
      );
      assert.ok(await subpage.evaluate(el => el.scrollWidth <= el.clientWidth));
      await page.setViewportSize({ width: 1280, height: 420 });
      await subpage.getByRole("button", { name: "公告 K 线", exact: true }).click();
      await subpage.getByRole("button", { name: "放大公告 K 线" }).click();
      const zoom = page.getByRole("dialog", { name: "公告 K 线", exact: true });
      await zoom.getByRole("button", { name: "2026-03-23 公告" }).click();
      await page.locator("dialog.chart-dialog").waitFor({ state: "detached" });
      const selected = subpage.getByRole("link", { name: /After hours/ });
      await selected.waitFor();
      assert.ok(await selected.evaluate(link => {
        const rect = link.getBoundingClientRect();
        return rect.top >= document.querySelector(".fin-page-head")!.getBoundingClientRect().bottom && rect.bottom <= innerHeight;
      }), "the selected announcement must be in view after zoom closes");
      assert.equal(await subpage.locator(".notice-range strong").innerText(), "2026-03-23");
      await subpage.getByRole("button", { name: "返回" }).click();
      await subpage.waitFor({ state: "detached" });
      assert.equal(await page.locator(".app").isVisible(), true, "clicking back restores main dashboard");
      await page.evaluate(() => (window as unknown as { dashboard: { showFundamentals: (s: string) => void } }).dashboard.showFundamentals("AAPL"));
      await subpage.waitFor({ state: "visible" });
      await page.keyboard.press("Escape");
      await subpage.waitFor({ state: "detached" });
      assert.equal(await page.locator(".app").isVisible(), true, "Escape returns to main dashboard");
      // Reload while a subpage history entry is active, reopen, and verify a single browser Back closes it
      await page.evaluate(() => (window as unknown as { dashboard: { showFundamentals: (s: string) => void } }).dashboard.showFundamentals("AAPL"));
      await subpage.waitFor({ state: "visible" });
      await page.reload();
      await page.addStyleTag({ path: "dashboard/web/style.css" });
      await page.addScriptTag({ content: bundle.outputFiles[0].text + '\ndashboard.showFundamentals("AAPL");' });
      await subpage.waitFor({ state: "visible" });
      await page.goBack();
      await subpage.waitFor({ state: "detached" });
      assert.equal(await page.locator(".app").isVisible(), true, "single Back closes reopened subpage after reload");
    } finally {
      await browser.close();
    }
  }
  console.log("PASS dashboard fundamentals calendar, valuation and annual trends");
} finally {
  handler.dispose();
  rmSync(home, { recursive: true, force: true });
}
