// Exercise the installed bundle shape with a minimal Roam host, no providers or user profile.
import assert from "node:assert/strict";
import { build } from "esbuild";
import { execFileSync, spawn } from "node:child_process";
import { EventEmitter } from "node:events";
import { createRequire } from "node:module";
import { mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { runInNewContext } from "node:vm";
import { resolvePython } from "../scripts/venv-python.mjs";

const dir = mkdtempSync(join(tmpdir(), "roam-dashboard-"));
const dist = join(dir, "pi/roam/dist");
const require = createRequire(import.meta.url);
const file = join(dir, "watchlist.json");
const market = {};
const origin = "https://roam.test";
const opened = [];
const delivered = [];
const frame = { postMessage: (message, target) => {
  assert.equal(target, origin);
  delivered.push(message);
} };
const mountFrame = view => view.onLoad({ currentTarget: { contentWindow: frame } });
const sdk = {
  untilAborted: () => new Promise(() => {}),
  defineFacet: fn => fn, admitOwner: Symbol("owner"), BACKGROUND_CONTEXT: {},
  withAbortSignal: signal => ({ abortSignal: signal }),
  appView: (_, view) => { component = view.component; }, useHeld: () => ({ kind: "ready", held: { plain } }),
  useLinks: () => ({ open: (target, destination) => opened.push([target, destination]) }),
  plugin: name => ({ sidePart: id => `${name}.${id}` }),
  SessionParts: Symbol("SessionParts"), sidePart: part => part,
  composerPart: (_, part) => { composer = part.component; },
};
const children = [];
const inputFiles = { ...require("node:fs/promises") };
const modules = {
  "node:os": { ...require("node:os"), homedir: () => dir },
  "node:fs/promises": inputFiles,
  "node:child_process": {
    spawn(_python, args) {
      assert.ok(args[0].startsWith(join(realpathSync(dir), "tools", "/")));
      if (args[0].endsWith("stateless_analysis.py") && args[1] === "dcf") {
        return spawn(resolvePython(process.cwd()), [join(process.cwd(), "tools", "stateless_analysis.py"), ...args.slice(1)]);
      }
      const child = Object.assign(new EventEmitter(), { pid: children.length + 1, stdout: new EventEmitter() });
      if (args[0].endsWith("name_resolver.py") && args[2] === "018147") {
        queueMicrotask(() => { child.stdout.emit("data", Buffer.from("[]")); child.emit("close", 0); });
        return child;
      }
      if (args[0].endsWith("trading_calendar.py") && args[1] === "events") {
        const body = JSON.stringify({
          start_date: "2026-12-29", end_date: "2027-01-04", total_events: 0,
          days: [{ date: "2026-12-29", day: 29, weekday: "二", is_today: true, count: 0 }],
          events: [], warnings: [], argv: args.slice(1),
        });
        queueMicrotask(() => { child.stdout.emit("data", Buffer.from(body)); child.emit("close", 0); });
        return child;
      }
      if (args[0].endsWith("stock_data.py") && args[1] === "income_flow") {
        const body = JSON.stringify({
          symbol: args[2], freq: "annual", currency: "USD", source: "yfinance", warnings: [],
          periods: [{ date: "2025-09-27", label: "2025 年报", revenue: 100, net_income: 25, can_sankey: true }],
        });
        queueMicrotask(() => { child.stdout.emit("data", Buffer.from(body)); child.emit("close", 0); });
        return child;
      }
      children.push(child);
      return child;
    },
  },
  "@earendil-works/chord/plugins": { pluginFile: name => join(dist, name) },
  "@earendil-works/pi-roam/v1": sdk, "@earendil-works/pi-roam/v1/web": sdk,
  "@earendil-works/pi-roam/v1/server": sdk,
  "@earendil-works/pi-roam/v1/web/transcript": sdk,
  react: { useEffect: effect => { dispose = effect(); } },
  "./plugin.ts": { Market: market, stock: { messages: () => ({ message() {} }), app: id => id, id: name => name } },
  "./dashboard.js": { mount: (_, fetch, callback) => { request = fetch; notify = callback; } },
};
let plain, request, component, sidebar, composer, dispose, notify;
async function facet(entry, env = { STOCK_WATCHLIST_FILE: file }) {
  const result = await build({ entryPoints: [join(dist, entry)], tsconfigRaw: {}, format: "cjs", write: false });
  const module = {};
  runInNewContext(result.outputFiles[0].text, {
    module, require: name => modules[name] ?? require(name), URL, AbortController,
    AbortSignal, Buffer, setTimeout, clearTimeout,
    process: { on() {}, kill(pid) { children[-pid - 1].killed = true; children[-pid - 1].emit("close", null); }, env },
    React: { createElement: (type, props) => typeof type === "function" ? type(props ?? {}) : props },
    location: { origin }, Response,
  });
  return module.exports.default;
}

try {
  execFileSync(process.execPath, ["pi/roam/build.mjs", dist]);
  const pkg = JSON.parse(readFileSync("package.json", "utf8"));
  assert.deepEqual(pkg.chord.plugins, ["pi/roam/dist"]);
  assert.equal(JSON.parse(readFileSync(join(dist, "plugin.json"), "utf8")).version, pkg.version);
  assert.equal(JSON.parse(readFileSync(join(dist, "package.json"), "utf8")).peerDependencies["@earendil-works/pi-roam"], "^1.11.0");
  writeFileSync(file, JSON.stringify({ version: 1, symbols: ["AAPL"] }));
  const server = await facet("server.ts");
  server({ serve(contract, implement, options) {
    assert.equal(contract, market);
    assert.equal(options.admit, sdk.admitOwner);
    plain = implement({}, {}, {}, { onLive() {} });
  } });
  modules["./dashboard.js"].html = (await import(pathToFileURL(join(dist, "dashboard.js")))).html;
  const web = await facet("web.tsx");
  web({}, { contribute(key, value) { if (key === sdk.SessionParts) [sidebar] = value; } });
  assert.doesNotMatch(component().srcDoc, /data-sidebar="true"/);
  mountFrame(component());
  assert.equal(delivered.length, 0);
  const response = await request("./api/watchlist", {});
  assert.deepEqual(await response.json(), { symbols: ["AAPL"] });
  writeFileSync(file, JSON.stringify({ version: 1, symbols: ["AAPL", "018147"] }));
  const unclassified = await request("./api/research?symbol=018147&view=quality", { method: "POST", body: "{}" });
  assert.equal(unclassified.status, 409);
  assert.equal(children.length, 0, "a cold Roam facet cannot dispatch unclassified funds to stock research");
  writeFileSync(file, JSON.stringify({ version: 1, symbols: ["AAPL"] }));
  const research = await request("./api/research?symbol=MSFT&view=quality", { method: "POST", body: "{}" });
  assert.equal(research.status, 404);
  assert.match((await research.json()).error, /自选/);
  const otherModel = await request("./api/research?symbol=AAPL&view=dcf", {
    method: "POST", body: JSON.stringify({ mode: "sotp" }),
  });
  assert.equal(otherModel.status, 400);

  // A stalled temporary directory must not keep either research slot past the API deadline.
  const { mkdtemp, rm } = inputFiles;
  const timeout = AbortSignal.timeout;
  const deadline = new AbortController();
  const release = Promise.withResolvers();
  const cleaned = Promise.withResolvers();
  let waiting = 0, removed = 0;
  const responses = [];
  const stall = async prefix => {
    waiting++;
    await release.promise;
    return mkdtemp(prefix);
  };
  inputFiles.mkdtemp = stall;
  AbortSignal.timeout = ms => ms === 42_000 ? deadline.signal : timeout(ms);
  const stalled = [1, 2].map(() => request("./api/research?symbol=AAPL&view=quality", { method: "POST", body: "{}" })
    .then(r => responses.push(r.status)));
  try {
    await new Promise(setImmediate);
    assert.equal(waiting, 2);
    deadline.abort();
    await new Promise(setImmediate);
    assert.deepEqual(responses, [504, 504]);
    AbortSignal.timeout = timeout;
    inputFiles.mkdtemp = mkdtemp;
    const next = await request("./api/research?symbol=AAPL&view=dcf", { method: "POST", body: "{}" });
    assert.equal(next.status, 422, "new calculation can run while the old filesystem calls are stalled");
    inputFiles.mkdtemp = stall;
    for (let i = 0; i < 6; i++) {
      const controller = new AbortController();
      const pending = request("./api/research?symbol=AAPL&view=quality", {
        method: "POST", body: "{}", signal: controller.signal,
      });
      await new Promise(setImmediate);
      controller.abort();
      assert.equal((await pending).status, 499);
    }
    assert.equal(waiting, 4, "repeated cancellations must not leave unlimited input operations in flight");
  } finally {
    AbortSignal.timeout = timeout;
    inputFiles.mkdtemp = mkdtemp;
    inputFiles.rm = async (...args) => {
      await rm(...args);
      if (++removed === waiting) cleaned.resolve();
    };
    release.resolve();
  }
  await Promise.all([...stalled, cleaned.promise]);
  inputFiles.rm = rm;
  assert.equal(children.length, 0, "a late temporary file must be cleaned up without starting Python");

  // The built web facet must pass the body through Roam RPC and into the Python CLI.
  const price = ((11.5 + 13.464 / 0.06) / 1.1 + 8 - 12 - 1) / 10;
  const model = await request("./api/research?symbol=AAPL&view=dcf", { method: "POST", body: JSON.stringify({
    currency: "USD", units: "million", base_revenue: 100, diluted_shares: 10, current_price: price, reverse: true,
    cash: 8, debt: 12, minority_interests: 1, revenue_growth: [0.1], operating_margin: [0.2], tax_rate: [0.25],
    wacc: [0.1], terminal_wacc: 0.08, terminal_growth: 0.02, terminal_roic: 0.1, sales_to_capital: 2,
  }) });
  assert.equal(model.status, 200);
  const { valuation, reverse_dcf } = await model.json();
  assert.ok(Math.abs(valuation.value_per_share - price) < 1e-9);
  assert.equal(reverse_dcf.status, "unique");
  assert.ok(Math.abs(reverse_dcf.growth_rates[0] - 0.1) < 1e-9);
  assert.equal(sidebar.token, "weaxs.stock.watchlist");
  const where = { session: "session", conversation: "main" };
  const pane = sidebar.component(where);
  assert.match(pane.srcDoc, /<html data-sidebar="true"/);
  mountFrame(pane);
  assert.deepEqual(await (await request("./api/watchlist", {})).json(), { symbols: ["AAPL"] });
  assert.equal(delivered.pop().draft, true);
  notify({ type: "stock-analysis:open-dashboard" });
  assert.deepEqual(structuredClone(opened), [[{ kind: "workspace", workspace: where.session }, { kind: "app", app: "dashboard" }]]);
  const ask = { type: "stock-analysis:ask-agent", prompt: "研究 AAPL" };
  composer({ where: { ...where, conversation: "other" }, insert: assert.fail });
  const other = dispose;
  const actions = [];
  composer({ where, insert: prompt => actions.push(prompt), focus: () => actions.push("focus") });
  notify(ask);
  assert.deepEqual(actions, [ask.prompt, "focus"]);
  dispose();
  notify(ask);
  assert.deepEqual(structuredClone(delivered.pop()), { type: "stock-analysis:copy", prompt: ask.prompt });
  other();
  const held = sdk.useHeld;
  sdk.useHeld = () => ({ kind: "denied" });
  assert.ok(!sidebar.component(where)?.srcDoc);
  sdk.useHeld = held;
  const legacy = await facet("web.tsx");
  sdk.sidePart = undefined;
  component = undefined;
  legacy({}, { contribute: key => assert.notEqual(key, sdk.SessionParts) });
  assert.ok(component().srcDoc);
  const invalid = await request("./api/snapshot?region=invalid", {});
  assert.equal(invalid.status, 400);
  const calPost = await request("./api/calendar", { method: "POST", body: "{}" });
  assert.equal(calPost.status, 405);
  const calGet = await request("./api/calendar?days=7", {});
  assert.equal(calGet.status, 200);
  assert.equal((await calGet.json()).start_date, "2026-12-29");
  const sankeyGet = await request("./api/fundamentals?symbol=AAPL&view=sankey&freq=annual", {});
  assert.equal(sankeyGet.status, 200);
  assert.equal((await sankeyGet.json()).symbol, "AAPL");
  const badWrite = await request("./api/watchlist", { method: "POST", body: "{}" });
  assert.equal(badWrite.status, 400);

  // Fill the four worker slots, then abort both queued and running searches.
  const controllers = Array.from({ length: 5 }, () => new AbortController());
  const searches = controllers.map(({ signal }) => request("./api/search?q=AAPL", { signal }));
  assert.equal(children.length, 4);
  controllers[4].abort();
  controllers[0].abort();
  assert.equal(children[0].killed, true, "aborted process must close");
  for (const child of children.slice(1)) child.emit("close", 0);
  const results = await Promise.all(searches);
  assert.equal(results[0].status, 499);
  assert.equal(results[4].status, 499);
  assert.equal(children.length, 4, "cancelled queued search must never spawn");

  const post = (body, signal) => request("./api/watchlist", { method: "POST", body, signal });
  const malformed = await post("{");
  assert.equal(malformed.status, 400);
  assert.match((await malformed.json()).error, /JSON/);
  const controller = new AbortController();
  mkdirSync(file + ".lock");
  const pending = post(JSON.stringify({ op: "remove", symbols: ["AAPL"] }), controller.signal);
  await new Promise(resolve => setTimeout(resolve, 5));
  controller.abort();
  rmSync(file + ".lock", { recursive: true });
  assert.equal((await pending).status, 499);
  assert.deepEqual(await (await request("./api/watchlist", {})).json(), { symbols: ["AAPL"] });
  writeFileSync(file, "{");
  const corrupt = await request("./api/watchlist", {});
  assert.equal(corrupt.status, 500);
  assert.match((await corrupt.json()).error, /自选股文件已损坏/);

  // Use the default Roam path and stop its background refresh after the write.
  const lifetime = Promise.withResolvers();
  sdk.untilAborted = () => lifetime.promise;
  const defaultServer = await facet("server.ts", {});
  defaultServer({ serve(_contract, implement) {
    plain = implement({}, {}, {}, { onLive(start) { start({}); } });
  } });
  try {
    mountFrame(component());
    const added = await post(JSON.stringify({ op: "add", symbols: ["MSFT"] }));
    assert.equal(added.status, 200);
    const saved = join(dir, ".pi", "stock-analysis", "watchlist.json");
    assert.deepEqual(JSON.parse(readFileSync(saved, "utf8")).symbols, ["MSFT"]);
  } finally {
    lifetime.resolve();
  }
} finally {
  rmSync(dir, { recursive: true, force: true });
}
