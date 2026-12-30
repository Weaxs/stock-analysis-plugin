// Run with a staged npm tarball. Only the disposable profile sees the fixture.
import assert from "node:assert/strict";
import { execFileSync, spawn } from "node:child_process";
import { once } from "node:events";
import { copyFileSync, mkdtempSync, readFileSync, rmSync, unlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { chromium } from "playwright-core";

const tarball = resolve(process.argv[2]);
const home = mkdtempSync(join(tmpdir(), "stock-web-"));
const watchlist = join(home, "stock-analysis", "watchlist.json");
const digest = join(home, "digest.json");
const env = { ...process.env, DSH_HOME: home, STOCK_WATCHLIST_FILE: watchlist, STOCK_WATCHLIST_DIGEST_FILE: digest };
let server, browser;
try {
  writeFileSync(digest, JSON.stringify({
    expiresAt: "2099-01-01T00:00:00Z",
    identityVersion: 2,
    alerts: [{ symbol: "AAPL", kind: "risk", summary: "回款放缓", source: "测试季报", asOf: "2025-01-01T00:00:00Z" }],
  }));
  execFileSync("dsh", ["plugin", "--profile", "web", "add", tarball], { cwd: home, env, stdio: "inherit" });
  // Linux runners may lack xdg-user-dir or return HOME, both rejected by dsh.
  // Keep the actual default workspace inside this disposable test profile on all platforms.
  writeFileSync(join(home, "profiles/web/cordis.patch.yml"), JSON.stringify([
    { id: "workspace-controller", config: { documentsDirectory: join(home, "Documents") } },
  ]));
  const tools = join(home, "profiles/web/node_modules/@weaxs/dsh-stock-analysis/tools");
  for (const script of ["stock_data.py", "trading_calendar.py", "name_resolver.py", "value_data.py"]) {
    const target = join(tools, script);
    unlinkSync(target); // pnpm may hard-link files from its store.
    copyFileSync(new URL("./dsh_market_fixture.py", import.meta.url), target);
  }
  server = spawn("dsh", ["web", "--no-open", "--host", "127.0.0.1", "--port", "0"], { cwd: home, env });
  // The launch URL includes the local login token. Never echo it into CI logs.
  const url = await new Promise((resolve, reject) => {
    const timeout = setTimeout(() => reject(new Error("dsh web startup timed out")), 60000);
    const fail = () => { clearTimeout(timeout); reject(new Error("dsh web failed to start")); };
    server.once("error", fail);
    server.once("exit", fail);
    for (const stream of [server.stdout, server.stderr]) {
      let output = "";
      stream.on("data", chunk => {
        output = (output + chunk).slice(-8192);
        const match = output.match(/dsh web: (http:\/\/127\.0\.0\.1:\d+\/\S+)\s/);
        if (match) { clearTimeout(timeout); resolve(match[1]); }
      });
    }
  });
  browser = await chromium.launch({ channel: "chrome" });
  const page = await browser.newPage({ locale: "zh-CN" });
  page.setDefaultTimeout(45000); // Allow two idle polling cycles on busy runners.
  const errors = [];
  page.on("pageerror", error => errors.push(error.name));
  await page.goto(url).catch(() => { throw new Error("dsh web navigation failed"); });
  const panel = page.getByRole("button", { name: "股票仪表盘", exact: true });
  const frame = page.frameLocator('iframe[title="股票仪表盘"]');
  const row = frame.locator('#rows tr[data-symbol="AAPL"]');
  const symbols = () => JSON.parse(readFileSync(watchlist, "utf8")).symbols;
  for (const [name, action] of [["预览版说明", "继续"], ["开始使用", "关闭"]]) {
    await page.addLocatorHandler(page.getByRole("dialog", { name }), dialog =>
      dialog.getByRole("button", { name: action }).click());
  }
  // First launch creates the default workspace asynchronously. Let the host mount its composer first.
  const editor = page.locator('[contenteditable="true"]').first();
  await editor.waitFor();
  await page.evaluate(() => { document.documentElement.dataset.platform = "darwin"; });
  await panel.click();
  const dashboard = page.locator('iframe[title="股票仪表盘"]');
  const drag = dashboard.locator('..').locator(':scope > [data-window-drag]');
  await frame.locator("#refresh").waitFor();
  await frame.locator("#ribbon .breadth-bar").nth(2).waitFor();
  const ribbon = frame.locator("#ribbon");
  assert.equal(await ribbon.locator(".tile").count(), 11);
  assert.equal(await ribbon.locator(".spark").count(), 0);
  for (const width of [1062, 364]) {
    await ribbon.evaluate((node, width) => { node.parentElement.style.width = width + "px"; }, width);
    assert(await ribbon.evaluate(node => [node, ...node.querySelectorAll(".tile, .rgroup-head")]
      .every(el => el.scrollWidth <= el.clientWidth)), "all indices fit without horizontal scrolling");
    assert.deepEqual(await ribbon.locator(".rgroup:has(.breadth-bar)").evaluateAll(groups =>
      groups.map(group => group.querySelector(".tile").dataset.region)), ["cn", "hk", "us"]);
  }
  await ribbon.evaluate(node => node.parentElement.style.removeProperty("width"));
  // At the desktop sidebar width, dsh can give both surface layers the same color.
  const statsLayout = await frame.locator(".stats").evaluate(grid => {
    const panel = grid.closest(".panel");
    const copy = panel.cloneNode(true);
    copy.style.cssText = "width:415px;--surface:white;--surface-subtle:white;--text:black";
    document.body.append(copy);
    const cards = [...copy.querySelectorAll(".stats div")];
    const result = {
      columns: cards.filter(card => card.offsetTop === cards[0].offsetTop).length,
      distinct: getComputedStyle(cards[0]).backgroundColor !== getComputedStyle(copy).backgroundColor,
    };
    copy.remove();
    return result;
  });
  assert.deepEqual(statsLayout, { columns: 3, distinct: true });
  assert.equal(await drag.count(), 1, "dsh needs a drag region outside the iframe");
  await drag.waitFor();
  assert.equal(await drag.evaluate(el => getComputedStyle(el).webkitAppRegion), "drag");
  const region = await drag.boundingBox();
  const title = await frame.locator("h1").boundingBox();
  const actions = await frame.locator(".bar-actions").boundingBox();
  assert(region.y <= title.y && region.y + region.height >= title.y + title.height);
  assert(region.x <= title.x && region.x + region.width >= title.x + title.width);
  assert(region.x + region.width <= actions.x);

  await frame.locator('#market-tabs [data-region="us"]').click();
  await frame.locator('#market-tabs [data-region="us"][aria-selected="true"]').waitFor();
  await frame.locator("#add-toggle").click();
  await frame.locator("#symbol-input").fill("AAPL,BAD!");
  await frame.locator("#add-submit").click();
  await frame.locator("#add-message").filter({ hasText: "股票代码格式不正确" }).waitFor();
  await frame.locator("#symbol-input").fill("AAPL,520500");
  await frame.locator("#add-submit").click();
  await row.getByText("123.45", { exact: true }).waitFor();
  const etf = frame.locator('#rows tr[data-symbol="520500"]');
  await etf.locator("[data-expand]").click();
  const etfDetail = frame.locator('[data-detail="520500"]');
  await etfDetail.getByText("更多", { exact: true }).click();
  assert.equal(await etfDetail.locator("[data-fundamentals]").count(), 0);
  await etfDetail.locator("[data-remove]").click();
  await etf.waitFor({ state: "detached" });
  assert.deepEqual(symbols(), ["AAPL"]);
  await frame.locator("body").evaluate(() => {
    for (const key of Object.keys(localStorage)) if (key.endsWith(":snapshot") && key.startsWith("stock-dashboard:")) localStorage.removeItem(key);
  });
  await page.reload();
  await editor.waitFor();
  await panel.click();
  await frame.locator('#market-tabs [data-region="us"][aria-selected="true"]').waitFor();
  await row.getByText("123.45", { exact: true }).waitFor();
  await frame.getByRole("button", { name: /新增风险.*回款放缓/ }).click();
  const detail = frame.locator('[data-detail="AAPL"]');
  await detail.getByText(/测试季报/).waitFor();
  await detail.locator("[data-fundamentals]").click();
  const chart = frame.getByRole("region", { name: /(?:^| )AAPL · 财务与日历$/ });
  await chart.getByRole("button", { name: "公告 K 线", exact: true }).click();
  const links = chart.getByRole("link");
  await links.nth(2).waitFor();
  await chart.getByRole("button", { name: "2026-03-20 公告" }).click();
  assert.equal(await links.count(), 1);
  assert.match(await links.innerText(), /Morning report/);
  await chart.getByRole("button", { name: "2026-03-23 公告" }).click();
  assert.equal(await links.count(), 1);
  assert.match(await links.innerText(), /After close/);
  assert.equal(await links.getAttribute("href"), "https://www.sec.gov/Archives/pm.htm");
  await chart.getByRole("button", { name: /全部公告/ }).click();
  assert.equal(await links.count(), 3);
  // Both notices were published on Friday. The after-close release belongs to Monday.
  const eventRequests = [];
  const blockedResponses = [];
  let releaseOld;
  const oldCalculations = new Promise(resolve => { releaseOld = resolve; });
  await page.route("**/api/research?**", async route => {
    const { events } = route.request().postDataJSON();
    eventRequests.push(events);
    const json = {
      retrospective: false, price_basis: "fixture", benchmark: "^GSPC", pead_summary: { by_surprise_bucket: {} },
      events: events.map(({ date, session }, input_index) => ({
        input_index, event_date: date, effective_date: session || date, windows: [],
      })),
    };
    if (events.length !== 3 && events.length !== 4) return route.fulfill({ json });
    const response = oldCalculations.then(async () => {
      try {
        await route.fulfill({ json });
      } catch (error) {
        if (!route.request().failure()) throw error;
      }
      // Aborted requests have no response. Otherwise wait until the browser has the body.
      await (await route.request().response())?.finished();
    });
    blockedResponses.push(response);
    return response;
  });
  for (const [title, effective] of [["Morning report", "2026-03-20"], ["After close", "2026-03-23"]]) {
    await chart.getByRole("button", { name: "公告 K 线", exact: true }).click();
    await chart.locator(".fin-metric").filter({ hasText: title }).getByRole("button", { name: "事件研究 →" }).click();
    await chart.getByRole("heading", { name: `披露 2026-03-20 · 生效 ${effective}` }).waitFor();
  }
  assert.deepEqual(eventRequests.at(-1).map(e => e.session || e.date), ["2026-03-20", "2026-03-23"]);
  // The latest calculation must replace the two blocked calls, retaining all five inputs.
  try {
    for (const date of ["2026-03-24", "2026-03-25", "2026-03-26"]) {
      const sent = page.waitForRequest(r => r.url().includes("view=events") && r.postDataJSON().events.at(-1).date === date,
        { timeout: 5000 });
      await chart.getByLabel("披露日期").fill(date);
      await chart.getByRole("button", { name: "加入事件并计算" }).click();
      await sent;
    }
    await chart.getByRole("heading", { name: /披露 2026-03-26/ }).waitFor({ timeout: 5000 });
    assert.equal(eventRequests.at(-1).length, 5);
  } finally {
    releaseOld();
    await Promise.all(blockedResponses);
  }
  assert.equal(blockedResponses.length, 2);
  await chart.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  assert.equal(await chart.getByRole("heading", { name: /^披露 / }).count(), 5);
  await chart.getByRole("button", { name: "返回" }).click();
  await frame.locator("#heatmap").click();
  const heatmap = frame.getByRole("dialog", { name: "自选热力图" });
  await heatmap.getByText(/美股 · Technology/).waitFor();
  assert.match(await heatmap.locator(".heat-tile").innerText(), /[+]1[.]50%/);
  await heatmap.getByRole("button", { name: "关闭" }).click();
  const more = detail.getByText("更多", { exact: true });
  await more.click();
  await detail.locator("[data-settings]").click();
  await frame.locator("#group-name").fill("核心");
  await frame.locator("#price-above").fill("120");
  await frame.getByRole("button", { name: "保存", exact: true }).click();
  await row.getByText("#核心").waitFor();
  await more.click();
  await detail.locator("[data-remove]").click();
  await row.waitFor({ state: "detached" });
  assert.deepEqual(symbols(), []);
  await frame.locator("#watch-undo button").click();
  await row.getByText("123.45", { exact: true }).waitFor();
  assert.deepEqual(symbols(), ["AAPL"]);
  await row.locator("[data-analyze]").click();
  await page.locator('[contenteditable="true"]').filter({ hasText: "AAPL" }).first().waitFor();
  await panel.click();
  await frame.locator("#digest-action").click();
  const draft = page.locator('[contenteditable="true"]').filter({ hasText: "watchlist-digest" }).first();
  await draft.waitFor();
  assert.match(await draft.innerText(), /stock-analysis.*AAPL/s, "preserves the previous unsent question");
  assert.deepEqual(errors, []);
  console.log("PASS installed dsh web sidebar, market switch, validation, quote, reload, notice filters, heatmap, remove, undo, preferences and draft handoff");
} finally {
  await browser?.close();
  if (server?.pid && server.exitCode === null && !server.signalCode) {
    const exit = once(server, "exit");
    server.kill();
    await exit;
  }
  rmSync(home, { recursive: true, force: true });
}
