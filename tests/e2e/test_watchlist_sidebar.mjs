// Run after building both adapters. All requests stay inside Playwright.
import assert from "node:assert/strict";
import { chromium } from "playwright-core";

const browser = await chromium.launch({ channel: "chrome" });
try {
  for (const host of ["dsh", "roam"]) {
    const page = await browser.newPage({ colorScheme: host === "roam" ? "dark" : "light" });
    page.setDefaultTimeout(5000);
    const errors = [];
    page.on("pageerror", e => errors.push(e.message));
    await page.addInitScript(() => {
      if (location.search === "?sidebar=1") window.fetch = parent.mockFetch;
    });
    await page.route("**/*", route => {
      const path = new URL(route.request().url()).pathname;
      if (path === "/") return route.fulfill({ contentType: "text/html", body: '<iframe style="width:320px;height:650px"></iframe>' });
      if (path === "/dashboard.js") return route.fulfill({ path: "pi/roam/dist/dashboard.js" });
      if (["/index.html", "/app.js", "/style.css"].includes(path)) return route.fulfill({ path: `dsh/dist/web${path}` });
      return route.abort();
    });
    await page.goto("https://stock.test/");
    await page.evaluate(async host => {
      const iframe = document.querySelector("iframe");
      const symbols = new Set();
      window.messages = [];
      const notify = msg => window.messages.push(msg);
      const api = async (url, init) => {
        if (url.endsWith("/watchlist")) {
          const { op, symbols: list } = JSON.parse(init.body);
          for (const symbol of list) op === "add" ? symbols.add(symbol) : symbols.delete(symbol);
          return Response.json({});
        }
        if (!url.includes("/snapshot?")) throw Error(url);
        return Response.json({ market: { region: "cn", indices: [] }, pending: 0,
          watchlist: [...symbols].map(symbol => ({ symbol, region: "cn", quote: {
            name: "贵州茅台", price: 1482, change_pct: 1.23,
          } })),
        });
      };
      const module = host === "roam" ? await import("/dashboard.js") : null;
      iframe.onload = () => {
        const frame = iframe.contentWindow;
        if (module) module.mount(frame, api, notify);
        frame.postMessage({ type: "stock-analysis:theme", draft: true }, location.origin);
      };
      if (module) iframe.srcdoc = module.html.replace("<html ", '<html data-sidebar="true" ');
      else {
        window.addEventListener("message", e => notify(e.data));
        window.mockFetch = api;
        iframe.src = "/index.html?sidebar=1";
      }
    }, host);
    const frame = page.frameLocator("iframe");
    await frame.locator(".empty").waitFor();
    assert.equal(await frame.locator(".market").isVisible(), false);
    await frame.locator("#add-toggle").click();
    await frame.locator("#symbol-input").fill("600519");
    await frame.locator("#add-submit").click();
    const row = frame.locator('[data-symbol="600519"]');
    await row.waitFor();
    assert.match(await row.innerText(), /1,?482/);
    assert.match(await row.innerText(), /1\.23%/);
    await row.locator("[data-analyze]").click();
    await frame.locator("#open-dashboard").click();
    await page.waitForFunction(() => window.messages.length === 2);
    const messages = await page.evaluate(() => window.messages);
    assert.deepEqual(messages.map(m => m.type), ["stock-analysis:ask-agent", "stock-analysis:open-dashboard"]);
    assert.match(messages[0].prompt, /600519/);
    await row.locator("[data-expand]").click();
    if (process.env.SIDEBAR_CAPTURE) await page.locator("iframe").screenshot({ path: `${process.env.SIDEBAR_CAPTURE}/${host}.png` });
    for (const width of [260, 360, 520]) {
      await page.locator("iframe").evaluate((node, width) => { node.style.width = `${width}px`; }, width);
      assert(await frame.locator("html").evaluate(root => root.scrollWidth <= root.clientWidth), `${host} ${width}px`);
    }
    await frame.locator("[data-remove]").click();
    await frame.locator(".empty").waitFor();
    await frame.locator("#watch-undo button").click();
    await row.waitFor();
    assert.deepEqual(errors, []);
    await page.close();
    console.log(`${host} watchlist sidebar passed`);
  }
} finally {
  await browser.close();
}
